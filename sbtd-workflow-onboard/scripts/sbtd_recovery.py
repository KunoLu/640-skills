"""Manifest-scoped recovery planning and execution."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

import onboard_contracts as contracts
from sbtd_migration import (
    _argument_path,
    _check_cleanup_retained_assets,
    _check_reference,
    _check_source_backups,
    _check_stage_backups,
    _check_stage_publication,
    _now,
    _operations,
    _prepare_backup_parent,
    _private_document,
    _project_revision,
    _require_reconciliation_provenance,
    _receipt_persistence_failure,
    _resource_scope,
    _result_index,
    _summary_projects,
    _validate_context,
)
from sbtd_migration_files import (
    _canonical,
    _lstat,
    _require_absent_cleanup_destination,
    assert_private_file,
    backup_reference,
    install_reference,
    read_file,
    remove_reference,
    require_private_directory,
    save_document,
    snapshot,
    withdraw_directory_reference,
)
from sbtd_migration_plan import _lock_followup_retirement, _refresh_followup_retirement
from sbtd_project import TaskDataError

INSTALLER_WRITE_CONTRACT = 3

_STAGE_PHASES = ("apply", "deploy", "cleanup")
_INVERSE_PHASES = ("cleanup", "deploy", "apply")
_RECOVERY_EXIT = {"failed": 5, "blocked": 2}


def _fail(code: str, message: str, exit_code: int = 2) -> NoReturn:
    raise contracts.ContractError(code, message, exit_code=exit_code)


def _document_from_reference(
    reference: Mapping[str, Any], kind: str
) -> tuple[dict[str, Any], bytes]:
    raw = read_file(Path(reference["path"]), reference["state"])
    return contracts.load_document(raw, kind, for_execution=kind == "manifest"), raw


def _evidence_ref(path: Path) -> dict[str, Any]:
    return {"path": str(path), "state": snapshot(path)}


def _selected_roots(
    manifest: Mapping[str, Any], projects_root: str | None
) -> list[dict[str, Any]]:
    projects = manifest["payload"]["projects"]
    if projects_root is None:
        return list(projects)
    selected: list[Path] = []
    for value in projects_root.split(","):
        if not value.strip():
            _fail("invalid-path", "the selected project list contains an empty path")
        root = _argument_path(value.strip())
        if root not in selected:
            selected.append(root)
    selected_names = {str(root) for root in selected}
    known = {project["root"] for project in projects}
    if not selected_names <= known:
        _fail("scope-conflict", "recovery selects projects outside the manifest batch")
    return [project for project in projects if project["root"] in selected_names]


def _resource_maps(
    manifest: Mapping[str, Any],
) -> tuple[
    dict[str, set[str]], dict[str, tuple[str, str]], dict[str, list[Mapping[str, Any]]]
]:
    dependents: dict[str, set[str]] = {}
    identity: dict[str, tuple[str, str]] = {}
    operations: dict[str, list[Mapping[str, Any]]] = {}
    for operation in _operations(manifest):
        rid = operation["resource_id"]
        identity[rid] = (operation["owner_kind"], operation["target"])
        dependents.setdefault(rid, set()).update(operation["dependent_projects"])
        operations.setdefault(rid, []).append(operation)
    return dependents, identity, operations


def _initial_states(
    operations: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    initial: dict[str, Any] = {}
    for rid, group in operations.items():
        for operation in group:
            requirement = operation["before_requirement"]
            if requirement["kind"] == "state":
                initial.setdefault(rid, requirement["state"])
    return initial


def _resource_order(
    identity: Mapping[str, tuple[str, str]], resource_id: str
) -> tuple[bool, str]:
    owner_kind, target = identity[resource_id]
    return owner_kind != "gitignore", target


def _blocked_plan(
    manifest: Mapping[str, Any],
    projects: Sequence[Mapping[str, Any]],
    evidence: Mapping[str, Any],
    conflicts: Sequence[str],
    *,
    cleanup_only: bool = False,
) -> tuple[dict[str, Any], int]:
    payload = {
        "manifest_id": manifest["manifest_id"],
        "status": "blocked",
        "projects": [
            {
                "root": project["root"],
                "source_ref": project["source_ref"],
                "head": project["head"],
            }
            for project in projects
        ],
        "shared_operation_ids": [],
        "input_evidence": dict(evidence),
        "resources": [],
        "steps": [],
        "conflicts": list(conflicts),
        "risks": [],
        "target": "pre-cleanup" if cleanup_only else "pre-apply",
        "created_at": _now(),
    }
    plan = contracts.seal_document("recovery_plan", payload, schema_version=2 if cleanup_only else 1)
    projects_summary = [
        {
            "root": project["root"],
            "status": "blocked",
            "reason": "; ".join(conflicts),
            "nextStep": "Select the complete authorized dependency closure and re-plan.",
        }
        for project in projects
    ]
    return (
        contracts.make_envelope(
            "recovery",
            "plan",
            "blocked",
            projects_summary,
            "; ".join(conflicts),
            "Select the complete authorized dependency closure and re-plan.",
            plan,
            {"manifest_id": manifest["manifest_id"], "plan_id": plan["plan_id"]},
        ),
        2,
    )


def _transition_recovery_proof(
    manifest: Mapping[str, Any],
    paths: Mapping[str, Path | None],
    documents: dict[str, Any],
    raw_documents: dict[str, Any],
    *,
    explicit: tuple[Path | None, Path | None, Path | None] | None = None,
) -> tuple[Path, Callable[[], None], dict[str, Any]] | None:
    """Re-prove the exact native hop and all independent retained inputs."""
    cleanup = documents.get("cleanup_receipt")
    if cleanup is None or cleanup["schema_version"] != 2:
        if explicit is not None and any(path is not None for path in explicit):
            _fail("upgrade-lineage-conflict", "cleanup recovery upgrade inputs require a version 2 cleanup receipt")
        return None
    from sbtd_cleanup_upgrade import (
        check_cleanup_original, cleanup_transition_state, matches_pending_transition_receipt, validate_cleanup_upgrade,
    )
    from sbtd_migration import _PACKAGE

    # Only the original private batch checkpoint can cite new evidence
    # paths. Never follow references from a merely resealed receipt.
    vault = Path(manifest["payload"]["backup_root"])
    _, _, saved = cleanup_transition_state(vault, manifest["manifest_id"])
    cleanup_hash = contracts._raw_digest(raw_documents["cleanup_receipt"])
    resume = "recovery_plan" in documents and matches_pending_transition_receipt(
        saved, raw_documents.get("recovery_receipt"), manifest_id=manifest["manifest_id"],
        status="recovery-pending", cleanup_hash=cleanup_hash, plan_id=documents["recovery_plan"]["plan_id"],
    )
    if saved is None or saved.get("cleanup_hash") != cleanup_hash or (
        saved["status"] not in {"ready", "recovery"} and not resume
    ):
        _fail("cleanup-transition-closed", "recovery requires the exact latest checkpointed receipt")

    transition = cleanup["payload"]["cleanup_transition"]["payload"]
    permissions = {row["resource_id"]: row["permissions_before"] for row in transition["effects"]}
    originals = [
        (result["backup_ref"], permissions[rid])
        for rid, result in _result_index(cleanup).items()
        if result["status"] == "succeeded" and result["before"] != result["after"]
    ]
    refs = transition["evidence"]
    native = transition["upgrade_context"]
    verification_ref = refs["verification"]
    plan_ref, receipt_ref = native["plan_ref"], native["receipt_ref"]
    expected_paths = tuple(Path(ref["path"]) for ref in (verification_ref, plan_ref, receipt_ref))
    if explicit is not None and explicit != expected_paths:
        _fail("upgrade-lineage-conflict", "supply the exact private verification and native upgrade paths recorded by the transition")
    for kind in ("manifest", "apply_receipt", "deployment_evidence"):
        if paths.get(kind) is None or str(paths[kind]) != refs[kind]["path"]:
            _fail("binding-violation", "recovery inputs differ from the confirmed cleanup transition")
    verification, verification_raw = _document_from_reference(verification_ref, "verification")
    documents["verification"] = verification
    raw_documents["verification"] = verification_raw
    for ref in (plan_ref, receipt_ref):
        _check_reference(ref)
    context = validate_cleanup_upgrade(expected_paths[1], expected_paths[2], current_package=_PACKAGE)
    if context.provenance != native or dict(context.mechanical_after) != transition["after"]["state"]:
        _fail("upgrade-lineage-conflict", "the native upgrade no longer proves the retained package transition")
    checks = [refs[kind] for kind in ("manifest", "apply_receipt", "deployment_evidence", "verification")]
    cleanup_path = paths["cleanup_receipt"]
    assert cleanup_path is not None
    checks.append({
        "path": str(cleanup_path), "state": {
            "type": "file", "checksum": contracts._raw_digest(raw_documents["cleanup_receipt"]),
        },
    })

    def refresh() -> None:
        context.revalidate()
        _require_reconciliation_provenance(
            manifest, documents.get("deployment_evidence"), previous_package=context.previous_package,
        )
        for ref in checks:
            _check_reference(ref)
        _check_cleanup_retained_assets(verification, transition["after"])
        for project in manifest["payload"]["projects"]:
            root = _canonical(Path(project["root"]))
            if not root.is_dir() or _project_revision(root) != (project["source_ref"], project["head"]):
                _fail("revision-conflict", "a project revision changed during transition recovery")
        for original, proof in originals:
            check_cleanup_original(original, proof, private_root=vault)

    refresh()
    return context.previous_package, refresh, permissions


def plan_recovery(
    manifest_path: Path,
    *,
    apply_receipt_path: Path | None = None,
    deployment_evidence_path: Path | None = None,
    cleanup_receipt_path: Path | None = None,
    projects_root: str | None = None,
    verification_path: Path | None = None,
    cleanup_upgrade_plan_path: Path | None = None,
    cleanup_upgrade_receipt_path: Path | None = None,
) -> tuple[dict[str, Any], int]:
    """Read-only recovery plan for one manifest scope; caller owns saving."""
    manifest_path = Path(manifest_path)
    manifest, manifest_raw = _private_document(manifest_path, "manifest", for_execution=True)
    documents: dict[str, Any] = {}
    raw_documents = {"manifest": manifest_raw}
    input_paths = {
        "manifest": manifest_path,
        "apply_receipt": Path(apply_receipt_path)
        if apply_receipt_path is not None
        else None,
        "deployment_evidence": Path(deployment_evidence_path)
        if deployment_evidence_path is not None
        else None,
        "cleanup_receipt": Path(cleanup_receipt_path)
        if cleanup_receipt_path is not None
        else None,
    }
    for path, kind in (
        (apply_receipt_path, "apply_receipt"),
        (deployment_evidence_path, "deployment_evidence"),
        (cleanup_receipt_path, "cleanup_receipt"),
    ):
        if path is None:
            continue
        document, raw = _private_document(Path(path), kind)
        documents[kind] = document
        raw_documents[kind] = raw
    transition = _transition_recovery_proof(
        manifest, input_paths, documents, raw_documents,
        explicit=(verification_path, cleanup_upgrade_plan_path, cleanup_upgrade_receipt_path),
    )
    contracts.validate_declared_bindings(manifest, documents, raw_documents)
    from sbtd_deployment import reject_legacy_execution

    if transition is None:
        reject_legacy_execution(manifest["payload"])
    projects = _selected_roots(manifest, projects_root)
    if transition is not None:
        from sbtd_cleanup_upgrade import cleanup_transition_state

        if len(projects) != len(manifest["payload"]["projects"]):
            _fail("scope-conflict", "version 2 cleanup recovery requires the complete cleanup batch")
        _, _, state = cleanup_transition_state(Path(manifest["payload"]["backup_root"]), manifest["manifest_id"])
        if state != {
            "manifest_id": manifest["manifest_id"], "status": "ready",
            "cleanup_hash": contracts._raw_digest(raw_documents["cleanup_receipt"]),
        }:
            _fail("cleanup-transition-closed", "recovery requires the latest unclosed version 2 cleanup receipt")
    context_conflicts: list[str] = []
    try:
        _validate_context(
            manifest_path,
            manifest,
            previous=documents.get("apply_receipt"),
            deployment=documents.get("deployment_evidence"),
            cleanup=documents.get("cleanup_receipt"),
            for_recovery=True,
            cleanup_only=transition is not None,
            previous_package=None if transition is None else transition[0],
        )
    except contracts.ContractError as error:
        if error.code != "state-conflict":
            raise
        context_conflicts.append(
            "current resources differ from the supplied migration evidence chain"
        )
    stage_documents = {
        "apply": documents.get("apply_receipt"),
        "deploy": documents.get("deployment_evidence"),
        "cleanup": documents.get("cleanup_receipt"),
    }
    stage_results = {
        phase: _result_index(document)
        for phase, document in stage_documents.items()
        if document is not None
    }
    _check_stage_backups(stage_results)
    _check_source_backups(manifest)

    dependents, identity, operations = _resource_maps(manifest)
    initial = _initial_states(operations)
    selected = {project["root"] for project in projects}
    if transition is not None:
        cleanup_results = stage_results.get("cleanup", {})
        exclusions = contracts._cleanup_recovery_exclusions(documents["cleanup_receipt"])
        dependents = {
            rid: set(row["dependent_projects"]) for rid, row in cleanup_results.items()
            if row["status"] == "succeeded" and row["before"] != row["after"]
        }
        operations = {rid: [op for op in operations[rid] if op["phase"] == "cleanup"] for rid in dependents}
        stage_results = {"cleanup": cleanup_results}
    else:
        exclusions = {}
    required = {rid for rid, roots in dependents.items() if roots & selected}
    boundaries = {} if transition is not None else contracts._recovery_observation_boundaries(documents.get("deployment_evidence"), selected)
    observation_risks = [contracts._recovery_observation_risk(path) for path in sorted(identity[rid][1] for rid in boundaries)]
    required -= contracts._recovery_observation_exclusions(boundaries, stage_results.get("cleanup", {}))
    closure_conflicts = [
        f"{identity[rid][1]} requires dependents outside the selected recovery scope"
        for rid in sorted(required, key=lambda item: _resource_order(identity, item))
        if not dependents[rid] <= selected
    ]
    input_evidence = {
        kind: _evidence_ref(path) if path is not None else None
        for kind, path in input_paths.items()
    }
    if closure_conflicts:
        return _blocked_plan(manifest, projects, input_evidence, [*closure_conflicts, *observation_risks])
    if exclusions and (
        not required or any(
            contracts._publication_paths_overlap(identity[rid][1], path)
            for rid in required for path in exclusions
        )
    ):
        return _blocked_plan(manifest, projects, input_evidence, contracts._cleanup_recovery_risks(exclusions)[1:], cleanup_only=True)

    latest = {rid: initial.get(rid) for rid in required}
    latest.update({rid: row["after"] for rid, row in boundaries.items() if rid in required})
    required_steps: set[tuple[str, str]] = set()
    conflicts: list[str] = list(context_conflicts)
    for phase in _STAGE_PHASES:
        for rid, result in stage_results.get(phase, {}).items():
            if rid not in required:
                continue
            if rid in boundaries and phase != "cleanup":
                continue
            before = result["before"]
            after = result["after"]
            if before is None or after is None:
                conflicts.append(
                    f"{identity[rid][1]} has an unknown {phase} write state"
                )
                continue
            target = identity[rid][1]
            if not contracts._recovery_stage_state_proven(result):
                conflicts.append(f"{target} has an unattributed {phase} outcome; the failed observation is not write proof")
                continue
            if rid in boundaries and before != boundaries[rid]["after"]:
                conflicts.append(f"{target} has a cleanup original that differs from its deployment observation")
                continue
            if (publication := result.get("publication")) is not None:
                try:
                    _check_stage_publication(Path(target), publication)
                except (contracts.ContractError, OSError):
                    conflicts.append(f"{target} differs from its proven {phase} publication")
                    continue
            latest[rid] = after
            if before == after:
                continue
            if before["type"] != "absent" and result["backup_ref"] is None:
                conflicts.append(
                    f"{identity[rid][1]} lacks its retained {phase} original backup"
                )
                continue
            required_steps.add((phase, rid))
    resources = []
    for rid in sorted(required, key=lambda item: _resource_order(identity, item)):
        owner_kind, target = identity[rid]
        current = snapshot(Path(target))
        if latest[rid] is not None and current != latest[rid]:
            conflicts.append(f"{target} differs from its latest proven state")
        resources.append(
            {
                "resource_id": rid,
                "owner_kind": owner_kind,
                "target": target,
                "operation_ids": sorted(
                    operation["operation_id"] for operation in operations[rid]
                ),
                "dependent_projects": sorted(dependents[rid]),
                "state": current,
            }
        )
    if conflicts or (boundaries and not required_steps):
        return _blocked_plan(
            manifest, projects, input_evidence, [*conflicts, *observation_risks],
            cleanup_only=transition is not None,
        )

    steps: list[dict[str, Any]] = []
    previous_by_resource: dict[str, str] = {}
    shared_ids: set[str] = set()
    shared_resources = {
        operation["resource_id"]
        for operation in manifest["payload"]["shared_operations"]
    }
    for phase in _INVERSE_PHASES:
        for rid in sorted(required, key=lambda item: _resource_order(identity, item)):
            if (phase, rid) not in required_steps:
                continue
            result = stage_results[phase][rid]
            depends_on = (
                [previous_by_resource[rid]] if rid in previous_by_resource else []
            )
            step = {
                "step_id": contracts.recovery_step_id(
                    manifest["manifest_id"], phase, rid
                ),
                "phase": phase,
                "resource_id": rid,
                "operation_ids": sorted(result["operation_ids"]),
                "dependent_projects": sorted(result["dependent_projects"]),
                "depends_on": depends_on,
                "backup_ref": result["backup_ref"],
                "expected_current": result["after"],
                "restore_to": result["before"],
            }
            previous_by_resource[rid] = step["step_id"]
            if rid in shared_resources:
                shared_ids.update(step["operation_ids"])
            steps.append(step)
    payload = {
        "manifest_id": manifest["manifest_id"],
        "status": "planned",
        "projects": [
            {
                "root": project["root"],
                "source_ref": project["source_ref"],
                "head": project["head"],
            }
            for project in projects
        ],
        "shared_operation_ids": sorted(shared_ids),
        "input_evidence": input_evidence,
        "resources": resources,
        "steps": steps,
        "conflicts": [],
        "risks": observation_risks if transition is None else contracts._cleanup_recovery_risks(exclusions),
        "target": "pre-apply" if transition is None else "pre-cleanup",
        "created_at": _now(),
    }
    plan = contracts.seal_document("recovery_plan", payload, schema_version=1 if transition is None else 2)
    contracts.validate_declared_bindings(
        manifest,
        {**documents, "recovery_plan": plan},
        raw_documents,
    )
    projects_summary = [
        {
            "root": project["root"],
            "status": "planned",
            "reason": "",
            "nextStep": "Confirm this exact recovery plan before applying it.",
        }
        for project in projects
    ]
    envelope = contracts.make_envelope(
        "recovery",
        "plan",
        "planned",
        projects_summary,
        "; ".join(observation_risks),
        "Save only the recovery plan object in an authorized private directory; plan made no writes.",
        plan,
        {"manifest_id": manifest["manifest_id"], "plan_id": plan["plan_id"]},
    )
    if transition is None:
        _require_reconciliation_provenance(manifest, documents.get("deployment_evidence"))
        _refresh_followup_retirement(manifest)
    else:
        transition[1]()
    return envelope, 0


def _protection_ref(
    plan_path: Path, step: Mapping[str, Any], before: Mapping[str, Any], target: Path,
    *, darwin_acl: bool = False,
) -> Mapping[str, Any] | None:
    if before["type"] == "absent":
        return None
    destination = plan_path.parent / "protection" / step["step_id"]
    _prepare_backup_parent(destination, plan_path.parent, darwin_acl=darwin_acl)
    return backup_reference(
        {"path": str(target), "state": before},
        destination,
        private_root=plan_path.parent,
        darwin_acl=darwin_acl,
    )


def _execute_step(
    manifest: Mapping[str, Any],
    operation: Mapping[str, Any],
    plan_path: Path,
    step: Mapping[str, Any],
    *,
    before_transition_restore: Callable[[], None] | None = None,
    transition_permissions: Mapping[str, Any] | None = None,
    record_publication: Callable[[str], dict[str, Any]] | None = None,
    stage_publication: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    target = Path(operation["target"])
    if before_transition_restore is None:
        before = snapshot(target)
    else:
        _require_absent_cleanup_destination(target)
        before = step["expected_current"]
    result = {
        "step_id": step["step_id"],
        "resource_id": step["resource_id"],
        "phase": step["phase"],
        "operation_ids": list(step["operation_ids"]),
        "dependent_projects": list(step["dependent_projects"]),
        "status": "failed",
        "protection_ref": None,
        "before": before,
        "after": before,
        "error": None,
    }
    if before_transition_restore is not None:
        result.update(publication=None, disposal_error=None)
    try:
        change = operation.get("change") or {}
        if change.get("kind") in {"build-graft", "configure-graft"} or operation.get(
            "selector"
        ) in {"graft-agents", "graft-mcp", "graft-hooks", "graft-omp-mcp"}:
            _fail(
                "unsupported-in-rc.3",
                "a sealed plan still contains Graft operations; regenerate the plan",
            )
        if before != step["expected_current"]:
            _fail("state-conflict", "a recovery step target changed after planning")
        scope = _resource_scope(manifest, operation)
        published = (
            _check_stage_publication(target, stage_publication)
            if stage_publication is not None else None
        )
        followup = manifest["payload"].get("followup") is not None
        darwin_acl = sys.platform == "darwin" and followup
        protection = _protection_ref(plan_path, step, before, target, darwin_acl=darwin_acl)
        result["protection_ref"] = protection
        if protection is not None:
            _refresh_followup_retirement(manifest)

        def refresh_bound_write() -> None:
            if followup:
                _refresh_followup_retirement(manifest)
            if stage_publication is not None:
                _check_stage_publication(target, stage_publication)

        refresh = refresh_bound_write if followup or stage_publication is not None else None
        if step["restore_to"]["type"] == "absent":
            if published is not None and before["type"] == "directory":
                if refresh is not None:
                    refresh()
                retired = target.with_name(f".sbtd-recovery-retired-{step['step_id']}")
                withdraw_directory_reference(target, before, scope=scope, retired_path=retired, expected_live=published)
            else:
                remove_reference(target, before, scope=scope, before_withdrawal=refresh, expected_live=published)
        elif before_transition_restore is not None:
            from sbtd_cleanup_upgrade import restore_cleanup_tree

            assert transition_permissions is not None and record_publication is not None

            def before_publish() -> None:
                _require_absent_cleanup_destination(target)
                before_transition_restore()
                _require_absent_cleanup_destination(target)

            def on_commit(identity: str) -> None:
                publication = record_publication(identity)
                result.update(status="succeeded", after=step["restore_to"], publication=publication)

            restore_cleanup_tree(
                step["backup_ref"], target, transition_permissions,
                scope=scope, private_root=Path(manifest["payload"]["backup_root"]), before_publish=before_publish,
                on_commit=on_commit,
            )
            if result["publication"] is None:
                _fail("preservation-failed", "native directory publication did not produce its witness", 3)
            return result
        else:
            before_publish = refresh
            if step["restore_to"]["type"] == "directory":
                # The stage witness binds the original before withdrawal, not the empty public name.
                before_publish = partial(_refresh_followup_retirement, manifest) if followup else None
            install_reference(
                step["backup_ref"],
                target,
                before,
                scope=scope,
                backup_ref=protection,
                expected_live=published,
                before_withdrawal=refresh,
                before_publish=before_publish,
                darwin_private_root=Path(manifest["payload"]["backup_root"]) if darwin_acl else None,
            )
        result["after"] = snapshot(target)
        if result["after"] != step["restore_to"]:
            _fail(
                "post-state-conflict",
                "the recovery step outcome is not its planned post-state",
            )
        result["status"] = "succeeded"
    except (contracts.ContractError, TaskDataError, OSError, RuntimeError) as error:
        if result.get("publication") is not None:
            result["disposal_error"] = _recovery_error(error)
            return result
        if before_transition_restore is not None and isinstance(error, FileExistsError):
            # This foreign destination cannot become a cumulative baseline.
            raise
        try:
            result["after"] = snapshot(target)
        except (contracts.ContractError, TaskDataError, OSError, RuntimeError):
            result["after"] = None
        result["error"] = _recovery_error(error)
    return result


def _recovery_error(error: BaseException) -> str:
    code = error.code if isinstance(error, contracts.ContractError) else "operation-io-failed"
    retained = getattr(error, "retained_refs", None)
    if retained:
        code += "; retained=" + contracts.canonical_json_bytes(retained).decode("utf-8")
    return code


def _check_recovery_protections(receipt: Mapping[str, Any]) -> None:
    for result in receipt["payload"]["results"]:
        protection = result["protection_ref"]
        if (
            protection is not None
            and snapshot(Path(protection["path"])) != protection["state"]
        ):
            _fail(
                "original-unavailable",
                "a retained recovery protection object is incomplete or unavailable",
                3,
            )


def _recovery_projects(
    plan: Mapping[str, Any],
    results: Mapping[str, Mapping[str, Any]],
    previous: Mapping[str, Any] | None,
    global_error: str | None,
    *,
    unresolved: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    previous_projects = (
        {project["root"]: project for project in previous["payload"]["projects"]}
        if previous is not None
        else {}
    )
    projects = []
    for project in plan["payload"]["projects"]:
        root = project["root"]
        relevant = [
            step
            for step in plan["payload"]["steps"]
            if root in step["dependent_projects"]
        ]
        statuses = {
            results[step["step_id"]]["status"]
            for step in relevant
            if step["step_id"] in results
        }
        complete = all(step["step_id"] in results for step in relevant)
        unresolved_reason = None if unresolved is None else unresolved.get(root)
        disposal_blocked = any(
            results[step["step_id"]].get("disposal_error")
            for step in relevant
            if step["step_id"] in results
        )
        if "failed" in statuses:
            status = "failed"
        elif (
            unresolved_reason is not None
            or disposal_blocked
            or not complete
            or "blocked" in statuses
        ):
            status = "blocked"
        else:
            old = previous_projects.get(root)
            status = (
                "already-complete"
                if old and old["status"] in {"restored", "already-complete"}
                else "restored"
            )
        projects.append(
            {
                "root": root,
                "source_ref": project["source_ref"],
                "head": project["head"],
                "status": status,
                "reason": "a declared recovery step failed"
                if status == "failed"
                else (unresolved_reason or global_error or "not every planned recovery step completed")
                if status == "blocked"
                else "",
                "nextStep": "Inspect the retained private receipt and resolve the failure before retrying."
                if status in {"failed", "blocked"}
                else "",
            }
        )
    return projects


def _latest_succeeded_step_ids(
    steps: Sequence[Mapping[str, Any]],
    previous_results: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    """Plan order is cleanup, then deploy, then apply.

    An earlier inverse step's after is historical once a later step for the
    same resource has succeeded. Only that latest succeeded step is current.
    """
    latest: dict[str, str] = {}
    for step in steps:
        old = previous_results.get(step["step_id"])
        if old is not None and old["status"] == "succeeded":
            latest[step["resource_id"]] = step["step_id"]
    return set(latest.values())


def _check_failed_recovery_retry(row: Mapping[str, Any]) -> None:
    if (row["error"] or "").startswith(("foreign-content-conflict", "post-state-conflict")):
        _fail("unsafe-retry", "unapproved changed objects require explicit manual reconciliation")
    if row["before"] is None or row["before"] != row["after"]:
        _fail("unsafe-retry", "a partial or unknown recovery write requires manual reconciliation")


def apply_recovery(
    plan_path: Path,
    *,
    previous_receipt_path: Path | None = None,
    confirm_recovery: str | None = None,
) -> tuple[dict[str, Any], int]:
    with ExitStack() as gates:
        return _apply_recovery(
            plan_path, previous_receipt_path=previous_receipt_path,
            confirm_recovery=confirm_recovery, gates=gates,
        )


def _apply_recovery(
    plan_path: Path,
    *,
    previous_receipt_path: Path | None,
    confirm_recovery: str | None,
    gates: ExitStack,
) -> tuple[dict[str, Any], int]:
    """Execute or continue one confirmed manifest-scoped recovery plan."""
    plan_path = Path(plan_path)
    plan, plan_raw = _private_document(plan_path, "recovery_plan")
    if confirm_recovery != plan["plan_id"]:
        _fail(
            "confirmation-required",
            "recovery apply requires this plan's explicit confirmation",
        )
    contracts._bind_success_gate(plan, {"planned"})
    evidence = plan["payload"]["input_evidence"]
    manifest, manifest_raw = _document_from_reference(evidence["manifest"], "manifest")
    documents: dict[str, Any] = {"recovery_plan": plan}
    raw_documents = {
        "manifest": manifest_raw,
        "recovery_plan": plan_raw,
    }
    stage_documents: dict[str, Any] = {}
    for kind in ("apply_receipt", "deployment_evidence", "cleanup_receipt"):
        reference = evidence[kind]
        if reference is None:
            continue
        document, raw = _document_from_reference(reference, kind)
        documents[kind] = document
        raw_documents[kind] = raw
        stage_documents[kind] = document
    previous = None
    previous_raw = None
    if previous_receipt_path is not None:
        previous, previous_raw = _private_document(
            Path(previous_receipt_path), "recovery_receipt"
        )
        documents["recovery_receipt"] = previous
        raw_documents["recovery_receipt"] = previous_raw
        if contracts._parse_timestamp(
            previous["payload"]["finished_at"]
        ) > contracts._parse_timestamp(_now()):
            _fail(
                "future-evidence",
                "a previous receipt is later than the current operation",
            )
    transition = _transition_recovery_proof(
        manifest, {kind: Path(ref["path"]) for kind, ref in evidence.items() if ref is not None},
        documents, raw_documents,
    )
    contracts.validate_declared_bindings(manifest, documents, raw_documents)
    from sbtd_deployment import reject_legacy_execution

    if transition is None:
        reject_legacy_execution(manifest["payload"])
    manifest_dir = Path(evidence["manifest"]["path"]).parent
    if plan_path.parent != manifest_dir:
        _fail(
            "scope-conflict",
            "the recovery plan must remain beside its manifest in the authorized private directory",
        )
    no_touch_refs = _validate_context(
        plan_path,
        manifest,
        previous=stage_documents.get("apply_receipt"),
        deployment=stage_documents.get("deployment_evidence"),
        cleanup=stage_documents.get("cleanup_receipt"),
        recovery=previous,
        for_recovery=True,
        cleanup_only=transition is not None,
        previous_package=None if transition is None else transition[0],
    )
    stage_results = {
        "apply": _result_index(stage_documents.get("apply_receipt")),
        "deploy": _result_index(stage_documents.get("deployment_evidence")),
        "cleanup": _result_index(stage_documents.get("cleanup_receipt")),
    }
    stage_results = {
        phase: results for phase, results in stage_results.items() if results
    }
    _check_stage_backups(stage_results)
    _check_source_backups(manifest)
    if previous is not None:
        _check_recovery_protections(previous)
    operations = {
        operation["resource_id"]: operation for operation in _operations(manifest)
    }
    previous_results = (
        {result["step_id"]: result for result in previous["payload"]["results"]}
        if previous is not None
        else {}
    )
    results: dict[str, Mapping[str, Any]] = {
        step_id: dict(result) for step_id, result in previous_results.items()
    }
    latest_succeeded = _latest_succeeded_step_ids(
        plan["payload"]["steps"], previous_results
    )

    stage_publications = {
        (phase, rid): result["publication"]
        for phase, rows in stage_results.items()
        for rid, result in rows.items()
        if "publication" in result
    }

    for step in plan["payload"]["steps"] if transition is None else ():
        old = previous_results.get(step["step_id"])
        if old is not None and old["status"] == "succeeded":
            if step["step_id"] not in latest_succeeded:
                continue
            if (
                old["after"] is None
                or snapshot(Path(operations[step["resource_id"]]["target"]))
                != old["after"]
            ):
                _fail(
                    "retry-conflict",
                    "a previously restored resource no longer matches its outcome",
                )
            continue
        if old is not None:
            _check_failed_recovery_retry(old)
        publication = stage_publications.get((step["phase"], step["resource_id"]))
        if publication is not None:
            _check_stage_publication(Path(operations[step["resource_id"]]["target"]), publication)
    refresh = None
    transition_permissions: dict[str, Any] = {}
    unresolved: dict[str, str] = {}
    if transition is None:
        selected = {project["root"] for project in plan["payload"]["projects"]}
        boundaries = contracts._recovery_observation_boundaries(stage_documents.get("deployment_evidence"), selected)
        for rid, row in sorted(boundaries.items(), key=lambda item: operations[item[0]]["target"]):
            for root in selected.intersection(row["dependent_projects"]):
                unresolved.setdefault(root, contracts._recovery_observation_risk(operations[rid]["target"]))
        _require_reconciliation_provenance(
            manifest, stage_documents.get("deployment_evidence")
        )
        gates.enter_context(_lock_followup_retirement(manifest["payload"]))
        _refresh_followup_retirement(manifest)
    else:
        from sbtd_cleanup_upgrade import (
            check_restored_cleanup_tree,
            cleanup_transition_gate,
            cleanup_transition_state,
            matches_pending_transition_receipt,
            set_cleanup_transition_state,
        )

        vault = Path(manifest["payload"]["backup_root"])
        transition_permissions = transition[2]
        for path, roots in contracts._cleanup_recovery_exclusions(stage_documents["cleanup_receipt"]).items():
            for root in roots:
                unresolved[root] = contracts._cleanup_recovery_exclusion_reason(path)
        manifest_id = manifest["manifest_id"]
        cleanup_hash = contracts._raw_digest(raw_documents["cleanup_receipt"])
        gates.enter_context(cleanup_transition_gate(vault, manifest_id))
        journal, journal_state, saved = cleanup_transition_state(vault, manifest_id)
        expected = {"manifest_id": manifest_id, "status": "ready", "cleanup_hash": cleanup_hash}
        if previous_raw is not None:
            expected.update(
                status="recovery", plan_id=plan["plan_id"], recovery_hash=contracts._raw_digest(previous_raw),
            )
        pending_checkpoint = {"status": "recovery-pending", "cleanup_hash": cleanup_hash, "plan_id": plan["plan_id"]}
        previous_path = None if previous_receipt_path is None else Path(previous_receipt_path)
        finalizing = previous is not None and matches_pending_transition_receipt(
            saved, previous_raw, manifest_id=manifest_id, **pending_checkpoint,
        ) and previous_path == manifest_dir / f"recovery-{previous['receipt_id']}.json"
        if saved != expected and not finalizing:
            _fail("cleanup-transition-closed", "recovery cannot resume without its exact checkpointed receipt")
        transition[1]()
        plan_ref = {
            "path": str(plan_path), "state": {"type": "file", "checksum": contracts._raw_digest(plan_raw)},
        }
        _check_reference(plan_ref)
        previous_ref = None if previous_raw is None else {
            "path": str(previous_receipt_path), "state": {"type": "file", "checksum": contracts._raw_digest(previous_raw)},
        }
        if previous_ref is not None:
            _check_reference(previous_ref)

        def publication_path(step_id: str) -> Path:
            return contracts._recovery_publication_path(evidence["manifest"]["path"], plan["plan_id"], step_id)

        def check_targets(*, check_pending: bool = False, for_finalization: bool = False) -> None:
            require_private_directory(manifest_dir)
            for step in plan["payload"]["steps"]:
                row = results.get(step["step_id"])
                rid = step["resource_id"]
                target = Path(operations[rid]["target"])
                if row is not None and row["status"] == "succeeded":
                    publication = row["publication"]
                    if os.name == "nt":
                        assert_private_file(Path(publication["record_ref"]["path"]))
                    _check_reference(publication["record_ref"])
                    check_restored_cleanup_tree(
                        target, step["backup_ref"], transition_permissions[rid],
                        private_root=vault, expected_identity=publication["identity"],
                    )
                elif check_pending:
                    expected_current = step["expected_current"]
                    if row is not None:
                        if row["before"] != expected_current:
                            _fail("unsafe-retry", "a prior recovery attempt did not preserve the planned before-state")
                        if for_finalization:
                            if row["after"] is None:
                                _fail("state-conflict", "an unmeasured recovery outcome cannot finalize the pending receipt")
                            expected_current = row["after"]
                        else:
                            _check_failed_recovery_retry(row)
                    _check_reference({"path": str(target), "state": expected_current})
                    if _lstat(publication_path(step["step_id"])) is not None:
                        _fail("state-conflict", "an unaccounted recovery publication record requires reconciliation")

        if finalizing:
            assert previous is not None and previous_ref is not None and previous_receipt_path is not None
            _check_recovery_protections(previous)
            check_targets(check_pending=True, for_finalization=True)
            for reference in (*no_touch_refs, plan_ref, previous_ref):
                _check_reference(reference)
            status = previous["payload"]["status"]
            envelope = contracts.make_envelope(
                "recovery", "apply", status, _summary_projects(previous),
                previous["payload"]["reason"] or ("The checkpointed recovery is incomplete." if status in _RECOVERY_EXIT else ""),
                f"Previously saved receipt finalized without repeating recovery: {previous_receipt_path}.",
                previous, {"manifest_id": manifest_id, "plan_id": plan["plan_id"], "receipt_id": previous["receipt_id"]},
            )
            set_cleanup_transition_state(
                journal, journal_state, manifest_id, status="recovery", cleanup_hash=cleanup_hash,
                plan_id=plan["plan_id"], recovery_hash=previous_ref["state"]["checksum"],
            )
            return envelope, _RECOVERY_EXIT.get(status, 0)

        # Reject every changed pending target under the lock, without closing
        # the checkpoint or recording a foreign tree as this attempt's state.
        check_targets(check_pending=True)
        for reference in no_touch_refs:
            _check_reference(reference)
        state = set_cleanup_transition_state(journal, journal_state, manifest_id, **pending_checkpoint)

        def record_publication(step_id: str, target: str, identity: str) -> dict[str, Any]:
            _check_reference({"path": str(journal), "state": state})
            checkpoint = state["checksum"]
            record = contracts._recovery_publication_record(plan["plan_id"], step_id, target, identity, checkpoint)
            recorded = save_document(publication_path(step_id), record, private_root=manifest_dir)
            return {"record_ref": recorded, "checkpoint": checkpoint, "identity": identity}

        def refresh() -> None:
            transition[1]()
            _check_reference(plan_ref)
            _check_reference({"path": str(journal), "state": state})
            if previous_ref is not None:
                _check_reference(previous_ref)
            for reference in no_touch_refs:
                _check_reference(reference)
            check_targets()
    started = _now()
    global_error = None
    first_step = True
    try:
        for step in plan["payload"]["steps"]:
            old = previous_results.get(step["step_id"])
            if old is not None and old["status"] == "succeeded":
                # Publication already happened. A retained holder is not consent to continue.
                if old.get("disposal_error"):
                    global_error = "a directory was restored and verified, but its staging holder was retained"
                    unresolved.update({root: unresolved.get(root, global_error) for root in step["dependent_projects"]})
                    break
                continue
            if not first_step:
                _refresh_followup_retirement(manifest)
            first_step = False
            if refresh is not None:
                refresh()
            publication = stage_publications.get((step["phase"], step["resource_id"]))
            result = _execute_step(
                manifest,
                operations[step["resource_id"]],
                plan_path,
                step,
                **({
                    "before_transition_restore": refresh,
                    "transition_permissions": transition_permissions[step["resource_id"]],
                    "record_publication": partial(record_publication, step["step_id"], operations[step["resource_id"]]["target"]),
                } if refresh is not None else {}),
                **({"stage_publication": publication} if publication is not None else {}),
            )
            results[step["step_id"]] = result
            if result["status"] != "succeeded":
                global_error = "a recovery step failed; later steps were not attempted"
                break
            if result.get("disposal_error") is not None:
                global_error = "a directory was restored and verified, but its staging holder was retained"
                unresolved.update({root: unresolved.get(root, global_error) for root in step["dependent_projects"]})
                break
    except (contracts.ContractError, TaskDataError, OSError, RuntimeError) as error:
        if transition is not None and isinstance(error, FileExistsError):
            global_error = "a recovery destination is occupied; no write to it was attributed"
            if getattr(error, "retained_refs", None):
                global_error += "; " + _recovery_error(error)
        else:
            global_error = "recovery step execution failed"
    if global_error is None and unresolved:
        global_error = (
            "only independently proven writes were reversed; current-state deployment effects remain unresolved"
            if transition is None else
            "only independently proven removals were restored; unresolved cleanup was preserved"
        )
    projects = _recovery_projects(plan, results, previous, global_error, unresolved=unresolved)
    status = contracts._aggregate(
        [project["status"] for project in projects],
        ("failed", "blocked"),
        "restored",
        "already-complete",
    )
    completed = sorted(
        step_id
        for step_id, result in results.items()
        if result["status"] == "succeeded"
    )
    pending = sorted(
        step["step_id"]
        for step in plan["payload"]["steps"]
        if step["step_id"] not in completed
    )
    shared_results = []
    shared_resources = {
        operation["resource_id"]
        for operation in manifest["payload"]["shared_operations"]
    }
    for rid in sorted(shared_resources):
        step_ids = [
            step["step_id"]
            for step in plan["payload"]["steps"]
            if step["resource_id"] == rid and step["step_id"] in results
        ]
        if not step_ids:
            continue
        shared_results.append(
            {
                "resource_id": rid,
                "dependent_projects": sorted(dependents_for(manifest, rid)),
                "step_ids": step_ids,
            }
        )
    payload = {
        "plan_id": plan["plan_id"],
        "manifest_id": manifest["manifest_id"],
        "previous_receipt_id": previous["receipt_id"] if previous is not None else None,
        "input_evidence": evidence,
        "status": status,
        "projects": projects,
        "results": [
            results[step["step_id"]]
            for step in plan["payload"]["steps"]
            if step["step_id"] in results
        ],
        "shared_results": shared_results,
        "completed_step_ids": completed,
        "pending_step_ids": pending,
        "reason": global_error or "",
        "started_at": started,
        "finished_at": _now(),
        "runtime_readiness": "not-verified",
        "report_refs": [],
    }

    def seal_receipt() -> dict[str, Any]:
        document = contracts.seal_document("recovery_receipt", payload, schema_version=plan["schema_version"])
        contracts.validate_cumulative(previous, document, "recovery_receipt")
        contracts.validate_declared_bindings(
            manifest,
            {key: value for key, value in documents.items() if key != "recovery_receipt"}
            | {"recovery_receipt": document},
            {kind: raw for kind, raw in raw_documents.items() if kind != "recovery_receipt"},
        )
        return document

    receipt = seal_receipt()
    try:
        if refresh is None:
            _require_reconciliation_provenance(
                manifest, stage_documents.get("deployment_evidence")
            )
            _refresh_followup_retirement(manifest)
        else:
            refresh()
    except (contracts.ContractError, TaskDataError, OSError, RuntimeError) as error:
        if transition is None and not isinstance(error, contracts.ContractError):
            raise
        # Restoration has already happened. Preserve completed steps and
        # protections, but do not accept a result against stale provenance.
        provenance_error = "migration provenance changed before recovery receipt publication"
        global_error = (
            f"{global_error}; {provenance_error}" if global_error else provenance_error
        )
        for project in projects:
            if project["status"] in {"restored", "already-complete"}:
                project.update(
                    status="blocked",
                    reason=provenance_error,
                    nextStep="Preserve the measured results and resolve the cited source drift before retrying.",
                )
        status = contracts._aggregate(
            [project["status"] for project in projects],
            ("failed", "blocked"),
            "restored",
            "already-complete",
        )
        payload.update(status=status, reason=global_error, finished_at=_now())
        receipt = seal_receipt()
    destination = plan_path.parent / f"recovery-{receipt['receipt_id']}.json"
    saved_receipt = None
    try:
        if refresh is not None:
            receipt_checkpoint = set_cleanup_transition_state(
                journal, state, manifest_id, **pending_checkpoint, receipt_hash=contracts._digest(receipt),
            )
        saved_receipt = save_document(destination, receipt, private_root=plan_path.parent)
        if refresh is not None:
            _check_reference(saved_receipt)
            set_cleanup_transition_state(
                journal, receipt_checkpoint, manifest_id, status="recovery", cleanup_hash=cleanup_hash,
                plan_id=plan["plan_id"], recovery_hash=saved_receipt["state"]["checksum"],
            )
    except (contracts.ContractError, TaskDataError, OSError, RuntimeError) as error:
        reason, project_reason, next_step = _receipt_persistence_failure(
            error, phase="recovery", journal=journal if refresh is not None else None,
            receipt_path=destination if saved_receipt is not None else None,
        )
        summaries = []
        for project in projects:
            diagnostics = [
                result["error"]
                for result in results.values()
                if project["root"] in result["dependent_projects"] and result["error"]
            ]
            summaries.append(
                {
                    "root": project["root"],
                    "status": "failed",
                    "reason": project_reason + "; " + "; ".join(diagnostics),
                    "nextStep": "Preserve originals and all reported retained objects; do not claim automatic recovery.",
                }
            )
        return contracts.make_envelope(
            "recovery",
            "apply",
            "failed",
            summaries,
            reason,
            next_step,
            identifiers={
                "manifest_id": manifest["manifest_id"],
                "plan_id": plan["plan_id"],
                "receipt_id": None,
            },
        ), 5
    envelope = contracts.make_envelope(
        "recovery",
        "apply",
        status,
        _summary_projects(receipt),
        global_error or "",
        f"Cumulative receipt saved privately at {destination}.",
        receipt,
        {
            "manifest_id": manifest["manifest_id"],
            "plan_id": plan["plan_id"],
            "receipt_id": receipt["receipt_id"],
        },
    )
    return envelope, _RECOVERY_EXIT.get(status, 0)


def dependents_for(manifest: Mapping[str, Any], resource_id: str) -> set[str]:
    return {
        root
        for operation in _operations(manifest)
        if operation["resource_id"] == resource_id
        for root in operation["dependent_projects"]
    }


def run_recovery(args: Any) -> int:
    """The live CLI projects private recovery envelopes, never private logs."""
    envelope: dict[str, Any]
    rejection: str | None = None
    try:
        if args.phase == "plan":
            envelope, code = plan_recovery(
                _argument_path(args.manifest),
                apply_receipt_path=_argument_path(args.apply_receipt)
                if args.apply_receipt
                else None,
                deployment_evidence_path=_argument_path(args.deployment_evidence)
                if args.deployment_evidence
                else None,
                cleanup_receipt_path=_argument_path(args.cleanup_receipt)
                if args.cleanup_receipt
                else None,
                projects_root=args.projects_root,
                verification_path=_argument_path(args.verification) if getattr(args, "verification", None) else None,
                cleanup_upgrade_plan_path=_argument_path(args.cleanup_upgrade_plan)
                if getattr(args, "cleanup_upgrade_plan", None) else None,
                cleanup_upgrade_receipt_path=_argument_path(args.cleanup_upgrade_receipt)
                if getattr(args, "cleanup_upgrade_receipt", None) else None,
            )
        elif args.phase == "apply":
            envelope, code = apply_recovery(
                _argument_path(args.plan),
                previous_receipt_path=_argument_path(args.recovery_receipt)
                if args.recovery_receipt
                else None,
                confirm_recovery=args.confirm_recovery,
            )
        else:
            _fail(
                "unsupported-phase",
                "this recovery phase is not implemented by this entry point",
            )
    except contracts.ContractError as error:
        code = error.exit_code
        rejection = str(error)
    except ImportError:
        code = 2
        rejection = "the installed recovery runtime or its declared dependencies are unavailable"
    except (TaskDataError, OSError, RuntimeError, ValueError):
        code = 5
        rejection = "recovery could not safely finish its filesystem operation"
    if rejection is not None:
        envelope = {
            "mode": "recovery",
            "phase": args.phase,
            "status": "failed" if code in {3, 5} else "blocked",
            "manifest_id": None,
            "plan_id": None,
            "receipt_id": None,
            "projects": [],
            "reason": rejection,
            "nextStep": "Preserve originals and private evidence; resolve the failure before retrying.",
            "recovery": {},
        }
    if args.json:
        contracts.write_json_response(envelope)
    else:
        print(f"Recovery {args.phase}: {envelope['status']}")
        for number, project in enumerate(envelope["projects"], 1):
            print(f"Project {number}: {project['status']}")
        print(
            "Detailed references are private; use --json only with authorized private storage."
        )
    return code
