"""Shared host deployment resources without Graft generation.

The public installer owns confirmation and dispatch. This module seals the
selected host's authorized rules and Skills, preserves approved project
AGENTS, and authenticates the migration-init context. It does not append
another host. Sealed Graft operations are refused before any write.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

import onboard_contracts as contracts
from sbtd_migration import _LEGACY_TREE, _check_stage_publication, _prepare_target_parents
from sbtd_migration_files import (
    _canonical,
    _lstat,
    _require_same_observation,
    backup_reference,
    bind_replacement_backup,
    directory_snapshot,
    install_reference,
    read_file,
    replacement_custody_path,
    require_private_directory,
    save_document,
    snapshot,
    write_file,
)
from sbtd_skill_layout import copy_skill_tree, layout_path, skill_layout

INSTALLER_WRITE_CONTRACT = 3

_PACKAGE = Path(__file__).resolve().parents[1]
_ABSENT = {"type": "absent", "checksum": None}
_LEGACY_KINDS = frozenset({"build-graft", "configure-graft"})
_LEGACY_SELECTORS = frozenset(
    {"graft-agents", "graft-mcp", "graft-hooks", "graft-omp-mcp"}
)
_UNSUPPORTED = (
    "unsupported-in-rc.3",
    "a sealed plan still contains Graft operations; regenerate the plan",
)
_LAUNCHER_DEPENDENCY = (
    "retirement-required",
    "replacing the installed Onboard would strand a bound Graft registration",
)
APPROVED_AGENTS = "approved-agents"


def _fail(code: str, message: str, exit_code: int = 2) -> NoReturn:
    raise contracts.ContractError(code, message, exit_code=exit_code)

_SKILL_PROJECTION_PREFIX = ".sbtd-skill-projection-"


def _installation_change(
    source_path: Path, source: Mapping[str, Any], directory: bool,
) -> dict[str, Any]:
    """Physical source binding, plus a projection only when publication renames entries."""
    change: dict[str, Any] = {
        "kind": "copy-directory" if directory else "copy-file",
        "source_ref": dict(source),
    }
    if directory:
        binding = _skill_projection_binding(source_path, source["state"])
        if binding is not None:
            change["projection"] = binding
    return change


def _skill_projection_binding(
    source_path: Path, source_state: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Encode the package self. Decode a skill taken from inside that package."""
    layout = skill_layout(source_path, _PACKAGE)
    if layout == "physical":
        return None
    observed, entries = directory_snapshot(source_path)
    if observed != source_state:
        _fail("state-conflict", "the Skill source changed while its projection was sealed")
    renamed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        path = entry["path"]
        if entry["type"] == "file":
            path = layout_path(path, layout)
        elif layout_path(entry["path"], layout) != entry["path"]:
            _fail("semantic-violation", "packaged Skill entries conflict")
        if path in seen:
            _fail("semantic-violation", "packaged Skill entries conflict")
        seen.add(path)
        renamed.append({"path": path, "type": entry["type"], "checksum": entry["checksum"]})
    renamed.sort(key=lambda item: item["path"])
    checksum = hashlib.sha256(contracts.canonical_json_bytes(renamed)).hexdigest()
    if checksum == observed["checksum"]:
        return None
    return {"layout": layout, "state": {"type": "directory", "checksum": checksum}}


def _require_sealed_projection(change: Mapping[str, Any]) -> None:
    projection = change["projection"]
    if change["kind"] != "copy-directory":
        _fail("unsupported-operation", "a Skill projection requires a directory copy")
    source_ref = change["source_ref"]
    source = Path(source_ref["path"])
    if snapshot(source) != source_ref["state"]:
        _fail("state-conflict", "install source changed since its recorded state")
    if _skill_projection_binding(source, source_ref["state"]) != projection:
        _fail("ownership-conflict", "the sealed Skill projection is not the source layout")


def _install_projected_reference(
    change: Mapping[str, Any],
    target: Path,
    before: Mapping[str, Any],
    *,
    scope: Path,
    private_root: Path,
    **install_kwargs: Any,
) -> None:
    """Publish a sealed projection from a private stage. Physical copies stay in install_reference."""
    projection = change.get("projection")
    if projection is None:
        install_reference(change["source_ref"], target, before, scope=scope, **install_kwargs)
        return
    if before == projection["state"]:
        return
    private = require_private_directory(private_root, create=True)
    stage = Path(tempfile.mkdtemp(prefix=_SKILL_PROJECTION_PREFIX, dir=private))
    try:
        tree = stage / "tree"
        copy_skill_tree(Path(change["source_ref"]["path"]), tree, projection["layout"])
        observed = snapshot(tree)
        if observed != projection["state"]:
            _fail(
                "preservation-failed",
                "the packaged Skill projection differs from its sealed binding",
                3,
            )
        install_reference(
            {"path": str(tree), "state": observed},
            target,
            before,
            scope=scope,
            **install_kwargs,
        )
    finally:
        shutil.rmtree(stage)


def graft_operation(operation: Mapping[str, Any]) -> bool:
    """True for a sealed Graft kind or selector. Does not read or write."""
    change = operation.get("change")
    kind = change.get("kind") if isinstance(change, Mapping) else None
    return kind in _LEGACY_KINDS or operation.get("selector") in _LEGACY_SELECTORS


def legacy_graft_operations(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    found: list[Mapping[str, Any]] = []
    for project in payload.get("projects", ()):
        for operation in project.get("private_operations", ()):
            if graft_operation(operation):
                found.append(operation)
    for operation in payload.get("shared_operations", ()):
        if graft_operation(operation):
            found.append(operation)
    return found


def _deployment_platform(declaration: Mapping[str, Any], *, shared: bool) -> str:
    expected_mode = "init" if shared else "init-projects"
    if declaration["mode"] != expected_mode:
        _fail("scope-conflict", "the deployment mode does not match its operation set")
    platform = declaration["platform"]
    if platform not in {"codex", "omp"}:
        _fail(
            "invalid-argument", "the deployment platform must be explicitly supported"
        )
    if not shared and declaration["inputs"]:
        _fail("scope-conflict", "project-only deployment does not discover host inputs")
    if platform == "codex" and declaration["inputs"]:
        _fail(
            "scope-conflict",
            "the sealed deployment does not match the Codex producer",
        )
    return platform


def validate_archived_graft_declarations(
    payload: Mapping[str, Any], *, observe_only: bool = False,
) -> None:
    """Read-only structural check. Does not write and does not grant execution.

    Project graphs and fences bind the frozen policy. Shared configuration
    binds the recorded host scope and discovery paths, not the current host.
    """
    declaration = payload["deployment"]
    if declaration is None:
        _fail(
            "semantic-violation",
            "deployment operations require an explicit deployment declaration",
        )
    shared = [
        operation for operation in payload["shared_operations"]
        if operation["phase"] == "deploy"
    ]
    platform = _deployment_platform(declaration, shared=bool(shared))
    operations = legacy_graft_operations(payload)
    if not operations:
        _fail(
            "semantic-violation",
            "archived Graft validation requires the sealed Graft deploy set",
        )
    policy = contracts.archived_graft_policy_for(payload)
    for operation in operations:
        if operation.get("phase") != "deploy":
            _fail(
                "semantic-violation",
                "Graft generation is restricted to deployment",
            )
        if operation.get("change", {}).get("source_ref") != policy:
            _fail(
                "ownership-conflict",
                "a generated deployment policy was altered",
            )
    for project in payload.get("projects", ()):
        expected = {
            (str(Path(project["root"]) / "graft"), "build-graft", "whole-resource"),
        }
        if project.get("agents_no_touch") is None:
            expected.add(
                (
                    str(Path(project["root"]) / "AGENTS.md"),
                    "configure-graft",
                    "graft-agents",
                )
            )
        actual = [
            (
                operation.get("target"),
                (operation.get("change") or {}).get("kind"),
                operation.get("selector"),
            )
            for operation in project.get("private_operations", ())
            if operation.get("phase") == "deploy"
        ]
        if len(actual) != len(expected) or set(actual) != expected:
            _fail(
                "semantic-violation",
                "the complete private deployment set is missing or altered",
            )
    if not shared:
        if payload["shared_operations"]:
            _fail("scope-conflict", "project-only deployment cannot consume a shared-HOME batch")
        return
    roots = sorted(project["root"] for project in payload["projects"])
    if any(operation["dependent_projects"] != roots for operation in shared):
        _fail(
            "scope-conflict", "shared deployment requires the complete selected batch"
        )
    codex = platform == "codex"
    mcp_selector = "graft-mcp" if codex else "graft-omp-mcp"
    mcp, hooks = [], []
    for operation in shared:
        if not graft_operation(operation):
            continue
        selector = operation["selector"]
        if operation["change"]["kind"] == "configure-graft":
            if selector == mcp_selector:
                mcp.append(operation["target"])
                continue
            if codex and selector == "graft-hooks":
                hooks.append(operation["target"])
                continue
        _fail("scope-conflict", "shared Graft resources do not match the sealed platform")
    if len(mcp) != 1:
        _fail(
            "semantic-violation",
            f"shared {'Codex' if codex else 'OMP'} deployment requires one complete MCP resource",
        )
    codex_home = contracts.archived_codex_home(payload)
    omp_homes = {
        Path(record["path"]) for record in payload["shared_roots"]
        if record["kind"] == "omp-home"
    }
    if codex:
        if mcp[0] != str(codex_home / "config.toml"):
            _fail("scope-conflict", "the MCP resource must bind one sealed Codex HOME")
        if len(hooks) > 1 or (hooks and hooks[0] != str(codex_home / "hooks.json")):
            _fail("scope-conflict", "at most one hook resource may bind the sealed Codex HOME")
    else:
        # The rules mirror and MCP reader could bind separate agent dirs.
        # rc.2 could also coalesce the selected OMP root with Codex HOME.
        target = Path(mcp[0])
        if target.name != "mcp.json" or (
            target.parent.parent != codex_home
            and not any(target.parent.is_relative_to(home) for home in omp_homes)
        ):
            _fail("scope-conflict", "the MCP resource leaves the sealed OMP agent directory")
        inputs = {Path(reference["path"]): reference["state"]["type"] for reference in declaration["inputs"]}
        if any(
            inputs.get(target.with_name(name)) not in {"file", "absent"}
            for name in ("config.yml", "config.yaml", ".mcp.json")
        ) or any(
            inputs.get(target.with_name(name)) != "absent" for name in (".env", "settings.json")
        ):
            _fail("scope-conflict", "the archived OMP inputs must bind the selected MCP siblings")
        for root in map(Path, roots):
            # rc.2 snapshotted these even when the corresponding provider was disabled.
            if any(inputs.get(root / relative) not in {"file", "absent"} for relative in (
                ".codex/config.toml", ".claude/.mcp.json", ".claude/mcp.json", ".claude/settings.json",
                ".omp/config.yml", ".omp/config.yaml", ".omp/settings.json", ".omp/mcp.json", ".omp/.mcp.json",
            )):
                _fail("scope-conflict", "the archived OMP inputs do not cover every selected project's sources")
        # Profile, XDG, Claude overrides and project ancestry can move or
        # coalesce the probes. rc.2 always sealed at least one, all absent.
        registry_states = {
            state for path, state in inputs.items()
            if path.parts[-2:] == ("plugins", "installed_plugins.json")
        }
        if registry_states != {"absent"}:
            _fail("scope-conflict", "the archived OMP inputs must bind absent plugin registries")
    # Check the recorded rules and installation sources without reading an old package.
    package = Path(policy["path"]).parent.parent
    tuple(contracts.archived_installation_references(payload, package, observe_only=observe_only))


def reject_legacy_execution(payload: Mapping[str, Any]) -> None:
    """Refuse Graft deployment before any write. Does not grant write authority."""
    if legacy_graft_operations(payload):
        _fail(*_UNSUPPORTED)


def approved_agents_selector(body: bytes) -> str:
    """Selector seals the pause-stripped body digest. Not a vault path."""
    return APPROVED_AGENTS + ":" + hashlib.sha256(body).hexdigest()


def _is_approved_agents(operation: Mapping[str, Any]) -> bool:
    selector = operation.get("selector")
    return isinstance(selector, str) and selector.startswith(APPROVED_AGENTS + ":")


def _declare_approved_agents(
    payload: Mapping[str, Any],
    private: dict[str, list[dict[str, Any]]],
    *,
    check_live: bool,
    live_candidate_roots: set[str] | None,
) -> Mapping[str, Any]:
    """Seal approvals and return the authenticated original project declarations."""
    if payload.get("followup") is not None:
        return payload
    from sbtd_migration_plan import (
        _routing_rows,
        approved_agents_provenance,
        project_approved_body,
    )

    origin, bodies = approved_agents_provenance(
        {"payload": payload}, live_candidate_roots=live_candidate_roots,
    )
    if not bodies:
        return origin["payload"]
    projects = {project["root"]: project for project in payload["projects"]}
    for _place, root, operation in _routing_rows(origin["payload"]):
        if operation["ownership"].get("role") != "demo-project":
            continue
        target = operation["target"]
        body = bodies.get(target)
        if body is None:
            continue
        project = projects.get(str(root))
        if project is None:
            _fail(
                "scope-conflict",
                "an approved project AGENTS root is outside the batch",
            )
        if project.get("agents_no_touch") is not None:
            _fail(
                "scope-conflict",
                "an untouched AGENTS file cannot take an approved deployment",
            )
        candidate = operation["change"]["source_ref"]
        if project_approved_body(candidate) != body:
            _fail(
                "candidate-conflict",
                "the approved projection does not match its signed candidate",
            )
        selector = approved_agents_selector(body)
        resource = contracts.resource_id("markdown", target)
        apply_here = [
            item
            for item in project["private_operations"]
            if item["phase"] == "apply"
            and item["target"] == target
            and item["selector"] == "approved-routing-replacement"
        ]
        if apply_here:
            if len(apply_here) != 1:
                _fail(
                    "semantic-violation",
                    "approved project AGENTS has conflicting apply operations",
                )
            requirement = {
                "kind": "phase-after",
                "phase": "apply",
                "resource_id": resource,
            }
        else:
            requirement = {"kind": "state", "state": dict(candidate["state"])}
            if check_live and snapshot(Path(target)) != candidate["state"]:
                _fail(
                    "state-conflict",
                    "approved project AGENTS is not the paused candidate",
                )
        private[str(root)].append(
            {
                "phase": "deploy",
                "resource_id": resource,
                "operation_id": contracts.operation_id("deploy", resource, selector),
                "owner_kind": "markdown",
                "target": target,
                "selector": selector,
                "change": {"kind": "ensure-file-block", "source_ref": dict(candidate)},
                "ownership": {
                    "kind": "approved-candidate",
                    "reference": dict(candidate),
                    "approval_ref": copy.deepcopy(
                        operation["ownership"]["approval_ref"]
                    ),
                    "role": "demo-project",
                },
                "before_requirement": requirement,
                "dependent_projects": [str(root)],
            }
        )
    return origin["payload"]


def _project_agents_present(target: Path) -> bool:
    info = _lstat(_canonical(target))
    if info is not None and not stat.S_ISREG(info.st_mode):
        _fail("target-conflict", "the project AGENTS target is not a regular file")
    return info is not None


def _blank_marker_result(
    operation: Mapping[str, Any], applied: Mapping[str, Any] | None,
) -> bool:
    from sbtd_migration import _marker_bounds

    ownership = operation["ownership"]
    requirement = operation["before_requirement"]
    if (
        operation["phase"] != "apply" or operation["owner_kind"] != "markdown"
        or operation["selector"] != "trellis-block" or operation["change"] != {"kind": "remove"}
        or ownership["kind"] != "managed-marker" or ownership["marker"] != "TRELLIS"
        or requirement["kind"] != "state" or requirement["state"]["type"] != "file"
        or ownership["reference"] != {"path": operation["target"], "state": requirement["state"]}
    ):
        return False
    original = ownership["reference"]
    completed = applied is not None and applied["status"] == "succeeded"
    if completed:
        original = applied["backup_ref"]
        if (
            original is None or applied["before"] != requirement["state"]
            or original["state"] != requirement["state"]
            or applied["operation_ids"] != [operation["operation_id"]]
        ):
            _fail("original-unavailable", "the marker removal lacks its exact retained original", 3)
    try:
        text = read_file(Path(original["path"]), original["state"]).decode("utf-8")
        left, right = _marker_bounds(text, "TRELLIS")
    except (UnicodeError, ValueError):
        _fail("invalid-config", "the original project AGENTS marker cannot be inspected")
    remaining = text[:left] + text[right:]
    if remaining.strip():
        return False
    if completed and applied["after"] != {"type": "file", "checksum": hashlib.sha256(remaining.encode()).hexdigest()}:
        _fail("state-conflict", "the applied project AGENTS differs from its proven blank marker result")
    return True


def _declare_project_agents(
    payload: Mapping[str, Any],
    private: dict[str, list[dict[str, Any]]],
    *,
    check_live: bool,
    applied: Mapping[str, Mapping[str, Any]] | None = None,
    projects: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    origin = _declare_approved_agents(
        payload, private, check_live=check_live,
        live_candidate_roots=None if projects is None else {project["root"] for project in projects},
    )
    from sbtd_migration_plan import _operation, _project_template_reference, _state_requirement

    inherited = {
        result["resource_id"]: result for result in (payload.get("successor") or {}).get("apply_results", ())
    }
    original_operations = {project["root"]: project["private_operations"] for project in origin["projects"]}
    source = None
    followup = payload.get("followup") is not None
    for project in payload["projects"] if projects is None else projects:
        root = project["root"]
        target = Path(root) / "AGENTS.md"
        present = _project_agents_present(target)
        if followup or private[root] or project.get("agents_no_touch") is not None:
            continue
        operations = [op for op in project["private_operations"] if op["target"] == str(target)]
        resource = contracts.resource_id("markdown", str(target))
        before_operations = [
            op for op in original_operations.get(root, ())
            if op["target"] == str(target) and op["phase"] != "deploy"
        ]
        if before_operations or resource in inherited:
            outcome = inherited.get(resource) or (applied or {}).get(resource)
            if len(before_operations) != 1 or not _blank_marker_result(before_operations[0], outcome):
                continue
            requirement = {"kind": "phase-after", "phase": "apply", "resource_id": resource}
        else:
            # A declaration seals absence; after the write only undeclared
            # targets need a fresh presence decision.
            if (check_live or not operations) and present:
                continue
            requirement = _state_requirement(_ABSENT)
        if source is None:
            source = _project_template_reference(None)
        private[root].append(_operation(
            "deploy", "markdown", target, "project-rules",
            {"kind": "copy-file", "source_ref": source},
            {"kind": "template-source", "reference": source},
            requirement, [root],
        ))


def _approved_agents_body(operation: Mapping[str, Any]) -> bytes:
    from sbtd_migration_plan import project_approved_body

    body = project_approved_body(operation["change"]["source_ref"])
    if operation["selector"] != approved_agents_selector(body):
        _fail(
            "candidate-conflict",
            "the sealed projection digest does not match the signed candidate",
        )
    return body


def _approved_agents_after(operation: Mapping[str, Any]) -> dict[str, str]:
    """Expected file state from the authenticated projection digest."""
    return {"type": "file", "checksum": operation["selector"].removeprefix(APPROVED_AGENTS + ":")}


@contextmanager
def _deployment_backup_parents(backup: Path, vault: Path) -> Iterator[None]:
    require_private_directory(vault)
    if os.name != "nt":
        _prepare_target_parents(backup, vault)
        yield
        return

    from sbtd_migration_files import (
        _win32_acl_private, _win32_well_known_sids,
        _windows_create_private_directory, _windows_private_creation,
    )
    from sbtd_retirement_permissions import _file as windows_file

    target = _canonical(backup)
    if target == vault or not target.is_relative_to(vault):
        _fail("scope-conflict", "deployment backup must remain inside the private vault")
    # Hold each verified directory without delete sharing until the backup is written.
    with ExitStack() as held:
        attributes, user = held.enter_context(_windows_private_creation())
        trusted = held.enter_context(_win32_well_known_sids())
        for current in reversed(target.parents):
            if not current.is_relative_to(vault):
                continue
            created = current != vault and _lstat(current) is None
            if created:
                _windows_create_private_directory(current, attributes)
            handle, _ = held.enter_context(windows_file(current, share=3, directory=True))
            if not _win32_acl_private(handle, user, [] if created else trusted, protected=created):
                _fail("privacy-unproven", "deployment backup directory access cannot be proven private")
        yield


def execute_resource(
    operation: Mapping[str, Any],
    *,
    expected: Mapping[str, Any],
    root: Path,
    private_root: Path,
    backup_path: Path,
    before_withdrawal: Callable[[], None] | None = None,
    before_publish: Callable[[], None] | None = None,
    guard_replacement_backup: bool = False,
) -> dict[str, Any]:
    """One observed resource result; caller persists cumulative stage evidence."""
    if graft_operation(operation):
        _fail(*_UNSUPPORTED)
    result: dict[str, Any] = {
        "phase": "deploy",
        "resource_id": operation["resource_id"],
        "operation_ids": [operation["operation_id"]],
        "dependent_projects": list(operation["dependent_projects"]),
        "status": "blocked",
        "backup_ref": None,
        "before": None,
        "after": None,
        "error": "resource execution has not begun",
    }
    target = Path(operation["target"])
    started = False
    cutover_finished = False
    approved = _is_approved_agents(operation)
    approved_after = None
    published: os.stat_result | None = None
    goal = None

    def on_commit(observation: os.stat_result | str) -> None:
        nonlocal published
        if not isinstance(observation, os.stat_result) or not observation.st_ino:
            _fail("preservation-failed", "deployment publication has no stable object identity", 3)
        published = observation

    try:
        before = snapshot(target)
        result.update(before=before, after=before)
        if before != expected:
            _fail("state-conflict", "the deployment resource changed before execution")
        kind = operation["change"]["kind"]
        body = None
        if approved:
            body = _approved_agents_body(operation)
            approved_after = _approved_agents_after(operation)
            live = b"" if before["type"] == "absent" else read_file(target, before)
        elif kind not in {"copy-file", "copy-directory"}:
            _fail("unsupported-operation", "the deployment operation is not supported")
        goal = approved_after if approved else contracts.published_copy_state(operation["change"])
        if not approved and operation["change"].get("projection") is not None:
            _require_sealed_projection(operation["change"])
        root_info = _lstat(_canonical(root))
        if root_info is None:
            root.mkdir(parents=True, mode=0o700)
        elif not stat.S_ISDIR(root_info.st_mode):
            _fail("unsafe-path", "the deployment write scope is not a real directory")
        if private_root.is_relative_to(root):
            _prepare_target_parents(private_root, root)
            require_private_directory(private_root, create=True)
        replacement_backup = None
        expected_live = _canonical(target).lstat() if guard_replacement_backup else None
        if before["type"] != "absent":
            with _deployment_backup_parents(backup_path, private_root):
                result["backup_ref"] = backup_reference(
                    {"path": str(target), "state": before},
                    backup_path,
                    private_root=private_root,
                    darwin_acl=guard_replacement_backup,
                    windows_private_tree=guard_replacement_backup,
                )
                if expected_live is not None:
                    replacement_backup = bind_replacement_backup(
                        result["backup_ref"], private_root=private_root, target=target, expected_live=expected_live,
                    )
        if snapshot(target) != before:
            _fail(
                "state-conflict",
                "the deployment resource changed while retaining its original",
            )
        started = True
        if body is not None:
            if before["type"] == "absent" or live != body:
                _prepare_target_parents(target, root)
                write_file(target, body, before, scope=root, before_publish=before_publish, on_commit=on_commit)
        else:
            _prepare_target_parents(target, root)
            _install_projected_reference(
                operation["change"],
                target,
                before,
                scope=root,
                private_root=private_root,
                backup_ref=result.get("backup_ref"),
                preserve_existing_mode=operation["selector"] == "project-rules" and before["type"] == "file",
                before_withdrawal=before_withdrawal,
                before_publish=before_publish,
                on_commit=on_commit,
                replacement_backup=replacement_backup,
            )
        cutover_finished = True
        after = snapshot(target)
        if after != goal:
            _fail("state-conflict", "the deployment output differs from its approved state")
        if after != before or published is not None:
            if published is None:
                _fail("preservation-failed", "deployment produced no native publication witness", 3)
            _require_same_observation(published, _lstat(_canonical(target)))
        result.update(status="succeeded", after=after, error=None)
    except (contracts.ContractError, OSError, RuntimeError) as error:
        result["status"] = "failed" if started else "blocked"
        result["error"] = (
            "deployment resource execution failed"
            if started
            else "deployment resource precondition failed"
        )
        if isinstance(error, contracts.ContractError) and error.code == _LAUNCHER_DEPENDENCY[0]:
            result["error"] = _LAUNCHER_DEPENDENCY[1]
        elif guard_replacement_backup and isinstance(error, contracts.ContractError) and error.code in {
            "cross-volume-custody", "private-scope",
        }:
            result["error"] = error.message
        retained = getattr(error, "retained_refs", None)
        if published is not None:
            result["publication"] = {"state": goal, "identity": contracts._stage_publication_identity(published)}
            if not cutover_finished:
                disposal = error.code if isinstance(error, contracts.ContractError) else "operation-io-failed"
                if retained:
                    disposal += "; retained=" + contracts.canonical_json_bytes(retained).decode("utf-8")
                result["disposal_error"] = disposal
        elif retained:
            result["error"] += "; retained=" + contracts.canonical_json_bytes(retained).decode("utf-8")
        try:
            after = snapshot(target)
            if published is not None and after == goal:
                _require_same_observation(published, _lstat(_canonical(target)))
            # An exception-path observation diagnoses drift; it does not prove a write.
            result["after"] = (
                None if approved and after not in (result["before"], approved_after)
                else after
            )
        except (contracts.ContractError, OSError, RuntimeError):
            result["after"] = None
    return result





def _sealed_agent_platform(platform: str) -> str:
    if platform == "codex":
        return "codex"
    if platform == "omp":
        return "oh-my-pi"
    _fail("invalid-argument", "the deployment platform must be explicitly supported")



def _directory_entry(path: Path) -> Path:
    return path.parent.resolve() / path.name


def _same_entry(left: Path, right: Path) -> bool:
    if left == right:
        return True
    try:
        return _directory_entry(left) == _directory_entry(right)
    except OSError:
        return False



def _sealed_rule_targets(payload: Mapping[str, Any]) -> list[Path]:
    return [
        Path(operation["target"])
        for operation in payload.get("shared_operations", ())
        if operation.get("phase") == "deploy" and operation.get("selector") == "global-rules"
    ]


def _require_override_matches_sealed_batch(args: Any, payload: Mapping[str, Any]) -> None:
    """An override is valid only when it names a target the sealed batch already owns."""
    from onboard import expand_path

    provided_rules = getattr(args, "global_agents_path", None)
    if provided_rules is not None:
        expanded = expand_path(provided_rules)
        if expanded is None or not any(
            _same_entry(expanded, target) for target in _sealed_rule_targets(payload)
        ):
            _fail(
                "scope-conflict",
                "installation scope options must match the sealed deployment batch",
            )
    provided_skills = getattr(args, "global_skills_dir", None)
    if provided_skills is None:
        return
    expanded = expand_path(provided_skills)
    skills = {
        Path(record["path"])
        for record in payload["shared_roots"]
        if record["kind"] == "skills"
    }
    skills.update(
        Path(record["skills_root"])
        for record in payload["shared_roots"]
        if isinstance(record.get("skills_root"), str)
    )
    skills.update(
        Path(operation["target"]).parent
        for operation in payload.get("shared_operations", ())
        if operation.get("phase") == "deploy"
        and isinstance(operation.get("change"), Mapping)
        and operation["change"].get("kind") == "copy-directory"
    )
    if expanded is None or not any(_same_entry(expanded, target) for target in skills):
        _fail(
            "scope-conflict",
            "installation scope options must match the sealed deployment batch",
        )




def _installation_templates(
    roots: Sequence[str], *, platform: str = "codex"
) -> list[Any]:
    """Reuse authorized installer selection. Do not append another host."""
    from argparse import Namespace

    from onboard import build_operations

    agent = _sealed_agent_platform(platform)
    operations = build_operations(
        "init",
        Namespace(
            projects_root=",".join(roots),
            skip_project_agents=False,
            platform=agent,
            global_agents_path=None,
            global_skills_dir=None,
            sync_detected_hosts=False,
            _sealed_deployment=True,
        ),
    )
    project_targets = {
        str(Path(item) / name) for item in roots for name in ("AGENTS.md", ".gitignore")
    }
    return [
        operation
        for operation in operations
        if str(operation.target) not in project_targets
        and not operation.same_location
        and (operation.kind != "file" or operation.label == f"global rules {agent}")
    ]


def _require_deploy_targets_outside_history(roots: Iterable[str], targets: Iterable[Path]) -> None:
    from sbtd_retirement_paths import HISTORY_DIRS
    from sbtd_upgrade_paths import paths_overlap

    history = [Path(root) / name for root in roots for name in HISTORY_DIRS]
    for target in targets:
        if any(target.is_relative_to(path) or paths_overlap(target, path) for path in history):
            _fail("scope-conflict", "a deployment target overlaps a retained graph path")


def attach_deployment(
    payload: dict[str, Any],
    *,
    project_only: bool,
    hooks_authorized: bool,
    platform: str = "codex",
    successor_pauses: Mapping[str, str] | None = None,
    followup_deployed: Mapping[str, Any] | None = None,
) -> None:
    """Declare every write before the migration manifest is sealed."""
    from onboard import user_home
    from sbtd_migration_plan import (
        _ignore_operation,
        _requires_local_protection,
        _retains_historical_graph,
    )

    if platform not in {"codex", "omp"}:
        _fail(
            "invalid-argument", "the deployment platform must be explicitly supported"
        )
    if hooks_authorized:
        _fail(*_UNSUPPORTED)
    roots = sorted(project["root"] for project in payload["projects"])
    if project_only and payload["shared_operations"]:
        _fail(
            "scope-conflict",
            "project-only deployment cannot consume a shared-HOME batch",
        )
    templates = None
    discovery = None
    if not project_only:
        templates = _installation_templates(roots, platform=platform)
        if platform == "omp":
            from sbtd_omp_sources import discover_omp_sources

            discovery = discover_omp_sources(
                [Path(root) for root in roots], home=user_home(), environ=os.environ
            )
    reject_legacy_execution(payload)
    private: dict[str, list[dict[str, Any]]] = {
        project["root"]: [] for project in payload["projects"]
    }
    shared: list[dict[str, Any]] = []
    payload["deployment"] = {
        "mode": "init-projects" if project_only else "init",
        "platform": platform,
        "inputs": list(discovery["inputs"]) if discovery is not None else [],
    }
    _declare_project_agents(payload, private, check_live=True)
    original = payload.get("successor") is None and payload.get("followup") is None
    for project in payload["projects"]:
        operations = project["private_operations"]
        operations.extend(private[project["root"]])
        root = Path(project["root"])
        if (
            (original and (not project_only or _retains_historical_graph(root)))
            or _requires_local_protection(operations)
        ) and not any(operation["owner_kind"] == "gitignore" for operation in operations):
            protection = _ignore_operation(root)
            if protection is not None:
                operations.insert(0, protection)
    if templates is not None:
        kind = "codex-home" if platform == "codex" else "omp-home"
        for operation in templates:
            if operation.kind != "file":
                continue
            scope_path = (
                operation.target.parent if platform == "codex" else operation.target.parent.parent
            )
            if not any(
                record["path"] == str(scope_path) for record in payload["shared_roots"]
            ):
                payload["shared_roots"].append(
                    {
                        "kind": kind,
                        "path": str(scope_path),
                        "dependent_projects": roots,
                    }
                )
        if platform == "omp" and payload.get("followup") is not None:
            from sbtd_global_agents import native_root

            # Followup can replace a launcher still used by Codex. Keep
            # its registration scope sealed without declaring a Codex write.
            codex_home, _ = native_root("codex", user_home(), os.environ)
            if not any(_same_entry(Path(record["path"]), codex_home) for record in payload["shared_roots"]):
                payload["shared_roots"].append(
                    {"kind": "codex-home", "path": str(codex_home), "dependent_projects": roots}
                )
        obsolete_skills_roots = [
            record
            for record in payload["shared_roots"]
            if record["kind"] == "skills"
            and any(
                Path(record["path"]).is_relative_to(Path(scope["path"]))
                and scope["dependent_projects"] == record["dependent_projects"]
                for scope in payload["shared_roots"]
                if scope["kind"] in {"codex-home", "omp-home"}
            )
        ]
        if any(
            record["dependent_projects"] != roots for record in obsolete_skills_roots
        ):
            _fail(
                "scope-conflict",
                "an existing skills root has different project dependencies",
            )
        if obsolete_skills_roots:
            for record in obsolete_skills_roots:
                strict_covering = [
                    scope
                    for scope in payload["shared_roots"]
                    if scope["kind"] in {"codex-home", "omp-home"}
                    and scope["dependent_projects"] == record["dependent_projects"]
                    and scope["path"] != record["path"]
                    and Path(record["path"]).is_relative_to(Path(scope["path"]))
                ]
                if len(strict_covering) == 1:
                    # The absorbed Skills root survives as sealed logical
                    # metadata on its covering home root; an already-sealed
                    # location keeps authority over a re-resolution.
                    strict_covering[0].setdefault("skills_root", record["path"])
            payload["shared_roots"] = [
                record
                for record in payload["shared_roots"]
                if record not in obsolete_skills_roots
            ]
        for skills_root in dict.fromkeys(
            operation.target.parent for operation in templates if operation.kind == "dir"
        ):
            if any(
                Path(skills_root).is_relative_to(Path(record["path"]))
                and record["dependent_projects"] == roots
                for record in payload["shared_roots"]
            ):
                continue
            payload["shared_roots"].append(
                {
                    "kind": "skills",
                    "path": str(skills_root),
                    "dependent_projects": roots,
                }
            )
        earlier_by_target = {
            operation["target"]: operation
            for operation in payload["shared_operations"]
            if operation["phase"] == "apply"
            and operation["selector"] == "pause-legacy-routing"
        }
        _require_deploy_targets_outside_history(roots, (item.target for item in templates))
        for selected in templates:
            target = selected.target
            source = {"path": str(selected.source), "state": snapshot(selected.source)}
            before = snapshot(target)
            directory = selected.kind == "dir"
            change = _installation_change(selected.source, source, directory)
            published = contracts.published_copy_state(change)
            earlier = earlier_by_target.get(str(target))
            paused_predecessor = (
                None if successor_pauses is None else successor_pauses.get(str(target))
            )
            owner_kind = "directory" if directory else "markdown"
            selector = "whole-resource" if directory else "global-rules"
            resource = contracts.resource_id(owner_kind, str(target))
            followup_after = (
                None if followup_deployed is None else followup_deployed.get(resource)
            )
            if earlier is None and paused_predecessor is None:
                if followup_after is not None:
                    # A followup batch replaces only what its proven
                    # predecessor deployment owns, from that exact outcome.
                    if before != followup_after:
                        _fail(
                            "state-conflict",
                            "a completed batch outcome no longer matches the "
                            "current state",
                        )
                elif before not in (_ABSENT, source["state"], published):
                    _fail(
                        "ownership-conflict",
                        "an installation target has unrecognized customized content",
                    )
            if earlier is not None:
                requirement = {
                    "kind": "phase-after",
                    "phase": "apply",
                    "resource_id": resource,
                }
            elif paused_predecessor is not None:
                if paused_predecessor != resource:
                    _fail(
                        "ownership-conflict",
                        "a paused predecessor does not own the installation target",
                    )
                requirement = {
                    "kind": "phase-after",
                    "phase": "apply",
                    "resource_id": resource,
                }
            else:
                requirement = {"kind": "state", "state": before}
            if (
                not directory
                and earlier is None
                and paused_predecessor is None
                and followup_after is None
                and before == source["state"]
            ):
                # First setup does not rewrite or back up an already matching file.
                # Pause and followup refs stay, even when the current bytes match.
                continue
            shared.append(
                {
                    "phase": "deploy",
                    "resource_id": resource,
                    "operation_id": contracts.operation_id(
                        "deploy", resource, selector
                    ),
                    "owner_kind": owner_kind,
                    "target": str(target),
                    "selector": selector,
                    "change": change,
                    "ownership": {"kind": "template-source", "reference": source},
                    "before_requirement": requirement,
                    "dependent_projects": roots,
                }
            )
    _require_deploy_targets_outside_history(
        roots,
        (
            Path(op["target"]) for project in payload["projects"]
            for op in project["private_operations"] if op["phase"] == "deploy"
        ),
    )
    payload["shared_operations"].extend(shared)
    payload["shared_roots"].sort(key=lambda record: record["path"])
    for project in payload["projects"]:
        project["shared_operation_ids"] = sorted(
            operation["operation_id"]
            for operation in payload["shared_operations"]
            if project["root"] in operation["dependent_projects"]
        )
    if not project_only and not any(
        operation["phase"] == "deploy"
        for operation in contracts._manifest_operations(payload)
    ):
        payload["deployment"] = None


def _declared_operations(
    payload: Mapping[str, Any],
) -> dict[tuple[str, str], Mapping[str, Any]]:
    return {
        (operation["phase"], operation["resource_id"]): operation
        for operation in (
            *(
                operation
                for project in payload["projects"]
                for operation in project["private_operations"]
            ),
            *payload["shared_operations"],
        )
    }


def _proven_input_outcome(
    operations: Mapping[tuple[str, str], Mapping[str, Any]],
    stage_results: Mapping[str, Mapping[str, Any]] | None,
    path: str,
    sealed_state: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Chain one sealed input through its bound successful stage outcomes.

    Returns the receipt-proven outcome once at least one bound stage result
    claims the input path, or None when no bound stage touches it. A claimed
    input with a broken chain (duplicate, failed, partial or untracked
    outcome, mutated retained original) keeps the exact drift rejection.
    """
    proven = sealed_state
    bound = False
    for phase in ("apply", "deploy", "cleanup"):
        matched = []
        for resource_id, result in ((stage_results or {}).get(phase) or {}).items():
            operation = operations.get((phase, resource_id))
            if operation is not None and operation["target"] == path:
                matched.append(result)
        if not matched:
            continue
        bound = True
        result = matched[0]
        backup = result["backup_ref"]
        if (
            len(matched) != 1
            or result["status"] != "succeeded"
            or result["before"] != proven
            or result["after"] is None
            or (
                proven["type"] != "absent"
                and (
                    backup is None
                    or snapshot(Path(backup["path"])) != backup["state"]
                )
            )
        ):
            _fail(
                "state-conflict",
                "the sealed OMP configuration sources have drifted",
            )
        proven = result["after"]
    return proven if bound else None


def _require_proven_input_changes(
    payload: Mapping[str, Any],
    sealed: Sequence[Mapping[str, Any]],
    discovered: Sequence[Mapping[str, Any]],
    stage_results: Mapping[str, Mapping[str, Any]] | None,
) -> None:
    """Recognize only input changes proven by bound successful stage results.

    Between planning and deployment a bound stage may legitimately change a
    sealed configuration input; an approved apply removal is the known case.
    Every differing input must chain from its sealed state through succeeded
    receipt outcomes to the live state, with the retained original still
    intact. The input path set itself is closed: new or vanished paths,
    unbound or partial outcomes and mutated originals keep the drift
    rejection.
    """
    sealed_states = {entry["path"]: entry["state"] for entry in sealed}
    live_states = {entry["path"]: entry["state"] for entry in discovered}
    if not stage_results or sealed_states.keys() != live_states.keys():
        _fail("state-conflict", "the sealed OMP configuration sources have drifted")
    operations = _declared_operations(payload)
    for path, sealed_state in sealed_states.items():
        if sealed_state == live_states[path]:
            continue
        if _proven_input_outcome(operations, stage_results, path, sealed_state) != (
            live_states[path]
        ):
            _fail(
                "state-conflict",
                "the sealed OMP configuration sources have drifted",
            )


def _require_current_omp_inputs(
    payload: Mapping[str, Any], stage_results: Mapping[str, Mapping[str, Any]] | None,
    *,
    projects: Sequence[Mapping[str, Any]] | None = None,
    input_scopes: dict[str | None, set[str]] | None = None,
) -> None:
    """Capture scope in preflight; use it only for partial receipt publication."""
    declaration = payload["deployment"]
    if declaration is None or (declaration["mode"], declaration["platform"]) != ("init", "omp"):
        return
    from onboard import user_home
    from sbtd_omp_sources import discover_omp_sources

    sealed = declaration["inputs"]
    roots = [Path(project["root"]) for project in (payload["projects"] if projects is None else projects)]
    if projects is None:
        input_paths = {entry["path"] for entry in sealed}
    else:
        assert input_scopes is not None
        input_paths = input_scopes[None].union(*(input_scopes[project["root"]] for project in projects))
        sealed = [entry for entry in sealed if entry["path"] in input_paths]
    discovered = discover_omp_sources(
        roots, home=user_home(), environ=os.environ, input_paths=input_paths,
        input_scopes=input_scopes if projects is None else None,
    )["inputs"]
    if sealed != discovered:
        _require_proven_input_changes(payload, sealed, discovered, stage_results)


def _cleanup_safe_input_drift(
    payload: Mapping[str, Any],
    sealed: Sequence[Mapping[str, Any]],
    discovered: Sequence[Mapping[str, Any]],
    stage_results: Mapping[str, Mapping[str, Any]] | None,
    *,
    excluded_cleanup_targets: Collection[Path] = (),
) -> list[dict[str, Any]]:
    """Recognize only drift provably irrelevant to the cleanup phase.

    Cleanup never redeploys, so a sealed deployment-discovery input whose
    bytes changed since planning need not block legacy retirement — but only
    when the input is deterministically proven to take no part in this
    cleanup. This is never a lexical-disjointness waiver; an input is
    ignored only after every cleanup dependency is shown independent of it:

    - Tool and host choice: cleanup executes only the characterized
      retirement kinds below. A project legacy tree is retired exclusively
      by ``sbtd_trellis_uninstall``: its planner/executor never imports or
      consults OMP runtime configuration, binds an absolute
      ``@mindfoldhq/trellis`` CLI of a supported version plus the verified
      Node executable on a scrubbed child environment, never runs a command
      taken from the plan, and confines every vendor effect to the selected
      project root through the validated relative-path adapter
      (``_join_root`` rejects anything escaping the root) and the sealed
      footprint gate. Global skill retirement writes exactly its validated
      operation target via ``remove_reference`` after preserving the
      verified original. No OMP input byte selects or steers either path.
    - Scope and ownership: every declared operation target (including every
      retained asset), the exact selected project roots, the private backup
      vault and every ownership/source reference are sealed in the payload
      and re-validated by the caller; a drifted input must not
      overlap any of them in either direction, so it cannot be a cleanup
      target, a retained asset, a backup or recovery input, or an
      ownership anchor. The input path set stays closed: new or vanished
      paths change the discovery scope and keep the rejection.
    - Vendor footprint: for each pending characterized ``.trellis``
      retirement the *actual current* vendor footprint is derived with the
      same read-only ``prepare_trellis_uninstall`` planner the executor
      uses, and every resource path it carries is protected exactly — a
      drifted input the vendor would delete, scrub or prune out from under
      is influencing and keeps the rejection, while unrelated project-level
      settings outside the real footprint stay accepted. A retirement
      already proven cleaned by a bound succeeded result whose target is
      still absent runs no vendor plan, so it contributes no footprint; an
      unavailable vendor produces no effects and is reported blocked by the
      executor instead. Project roots themselves stay protected only by
      exact identity: the vendor footprint, not coarse root descent,
      decides which project-local paths participate.
      An unresolved v2 target is never re-planned for publication or
      recovery; its sealed footprint is that target, still protected above.
    - Plan, backup and recovery: the cleanup plan derives from the sealed
      operations and the bound verification candidates, backups and stage
      receipts — never from deployment-discovery inputs; receipt-proven
      input changes keep their historical chained acceptance here.
    - Live binding checks stay live: discovery is re-derived from the current
      environment, and the canonical installation targets must still match
      the sealed writes. Only byte equality of irrelevant inputs is waived.

    Acceptance is limited to inputs whose sealed and live states are both
    ordinary files or genuine absence; a forged non-file sealed state or
    any unknown type keeps the exact historical drift rejection, and live
    links, specials and directories already fail inside source discovery,
    so no state transition becomes a generic waiver. Anything unproven
    keeps that rejection. Returns the ignored deployment-only input
    entries, sorted by path.
    """
    sealed_states = {entry["path"]: entry["state"] for entry in sealed}
    live_states = {entry["path"]: entry["state"] for entry in discovered}
    if sealed_states.keys() != live_states.keys():
        _fail("state-conflict", "the sealed OMP configuration sources have drifted")
    declared = [
        operation
        for project in payload["projects"]
        for operation in project["private_operations"]
    ] + list(payload["shared_operations"])
    operations = _declared_operations(payload)
    roots = [Path(project["root"]) for project in payload["projects"]]
    protected = [Path(operation["target"]) for operation in declared]
    protected.append(Path(payload["backup_root"]))
    for operation in declared:
        for field in (
            operation["ownership"].get("reference"),
            operation["change"].get("source_ref"),
        ):
            if isinstance(field, Mapping) and isinstance(field.get("path"), str):
                protected.append(Path(field["path"]))
    retirements: list[tuple[Mapping[str, Any], Path]] = []
    for operation in declared:
        if operation["phase"] != "cleanup":
            continue
        if (
            operation["change"] != {"kind": "remove"}
            or operation["owner_kind"] != "directory"
            or operation["selector"] != "whole-resource"
        ):
            _fail(
                "scope-conflict",
                "the cleanup dependency scope carries an unknown target kind",
            )
        target = Path(operation["target"])
        if target.name == _LEGACY_TREE and target.parent in roots and target not in excluded_cleanup_targets:
            retirements.append((operation, target))
    if retirements:
        from sbtd_trellis_uninstall import prepare_trellis_uninstall

        cleanup_results = (stage_results or {}).get("cleanup") or {}
        for operation, target in retirements:
            prior = cleanup_results.get(operation["resource_id"])
            if (
                prior is not None
                and prior["status"] == "succeeded"
                and prior["after"] == _ABSENT
                and snapshot(target) == _ABSENT
            ):
                # Proven already cleaned: the retry runs no vendor plan for
                # this tree, so it contributes no footprint to protect.
                continue
            prepared = prepare_trellis_uninstall(target.parent)
            plan = prepared["payload"]
            if plan["status"] != "ready":
                # An unavailable vendor mutates nothing; the executor
                # reports the blocked retirement instead of validating it.
                continue
            protected.extend(Path(resource["path"]) for resource in plan["resources"])
    ignored: list[dict[str, Any]] = []
    for path in sorted(sealed_states):
        sealed_state = sealed_states[path]
        live_state = live_states[path]
        if sealed_state == live_state:
            continue
        proven = _proven_input_outcome(operations, stage_results, path, sealed_state)
        if proven is not None:
            if proven != live_state:
                _fail(
                    "state-conflict",
                    "the sealed OMP configuration sources have drifted",
                )
            continue
        if (
            sealed_state["type"] not in {"file", "absent"}
            or live_state["type"] not in {"file", "absent"}
        ):
            _fail(
                "state-conflict",
                "the sealed OMP configuration sources have drifted",
            )
        candidate = Path(path)
        if any(candidate == root for root in roots) or any(
            candidate.is_relative_to(scope) or scope.is_relative_to(candidate)
            for scope in protected
        ):
            _fail(
                "state-conflict",
                "the sealed OMP configuration sources have drifted",
            )
        ignored.append(
            {"path": path, "sealed_state": sealed_state, "live_state": live_state}
        )
    return ignored


def _check_project_agents_declarations(
    payload: Mapping[str, Any], applied: Mapping[str, Mapping[str, Any]] | None,
    *,
    projects: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    expected: dict[str, list[dict[str, Any]]] = {
        project["root"]: [] for project in payload["projects"]
    }
    _declare_project_agents(payload, expected, check_live=False, applied=applied, projects=projects)
    for project in payload["projects"] if projects is None else projects:
        actual = [
            operation
            for operation in project["private_operations"]
            if operation["phase"] == "deploy"
        ]
        if actual != expected[project["root"]]:
            _fail(
                "semantic-violation",
                "the project AGENTS deployment set was changed",
            )


def _check_installation_prestate(
    payload: Mapping[str, Any],
    operation: Mapping[str, Any],
    successor_embedded: Mapping[str, Any],
    followup_owned: Mapping[str, Any],
) -> None:
    target, resource = operation["target"], operation["resource_id"]
    paused = [
        earlier
        for earlier in payload["shared_operations"]
        if earlier["phase"] == "apply"
        and earlier["target"] == target
        and earlier["selector"] == "pause-legacy-routing"
    ]
    requirement = operation["before_requirement"]
    if paused or successor_embedded.get(resource) is not None:
        if len(paused) > 1 or requirement != {
            "kind": "phase-after",
            "phase": "apply",
            "resource_id": resource,
        }:
            _fail(
                "ownership-conflict",
                "global routing must follow its exact paused predecessor",
            )
    elif followup_owned.get(resource) is not None:
        # A followup batch can replace only the proven predecessor outcome.
        if requirement != {"kind": "state", "state": followup_owned[resource]}:
            _fail(
                "ownership-conflict",
                "a followup replacement must start from the exact "
                "predecessor deployment outcome",
            )
    elif requirement["kind"] != "state" or requirement["state"] not in (
        _ABSENT,
        operation["change"]["source_ref"]["state"],
        contracts.published_copy_state(operation["change"]),
    ):
        _fail(
            "ownership-conflict",
            "an installation target has unrecognized customized content",
        )


def validate_deployment_declarations(
    payload: Mapping[str, Any],
    *,
    followup_deployed: Mapping[str, Any] | None = None,
    stage_results: Mapping[str, Mapping[str, Any]] | None = None,
    cleanup_only: bool = False,
    readonly_legacy: bool = False,
    archived_observation: bool = False,
    archived_no_touch_package: Path | None = None,
    excluded_cleanup_targets: Collection[Path] = (),
) -> list[dict[str, Any]] | None:
    """Re-derive the closed deploy write set without trusting a resealed list.

    With ``cleanup_only`` the caller is the migration cleanup phase, which
    never redeploys: every structural, ownership and live host-binding check
    below still runs, but sealed OMP discovery inputs that drifted may be
    accepted by ``_cleanup_safe_input_drift`` only when provably irrelevant
    to the cleanup scope. The ignored deployment-only input entries are
    then returned, sorted by path; every other caller keeps the historical
    proven-change rule and a None return.
    """


    ignored: list[dict[str, Any]] = []
    roots = sorted(project["root"] for project in payload["projects"])
    successor = payload.get("successor")
    successor_embedded = (
        {}
        if successor is None
        else {result["resource_id"]: result for result in successor["apply_results"]}
    )
    followup_owned = (
        {}
        if payload.get("followup") is None or followup_deployed is None
        else followup_deployed
    )
    all_deploy = [
        operation
        for project in payload["projects"]
        for operation in project["private_operations"]
        if operation["phase"] == "deploy"
    ] + [
        operation
        for operation in payload["shared_operations"]
        if operation["phase"] == "deploy"
    ]
    shared_deploy = [
        operation
        for operation in payload["shared_operations"]
        if operation["phase"] == "deploy"
    ]
    declaration = payload["deployment"]
    if declaration is None:
        if all_deploy:
            _fail(
                "semantic-violation",
                "deployment operations require an explicit deployment declaration",
            )
        return ignored if cleanup_only else None
    if not all_deploy and not contracts._is_zero_write_project_deployment(payload):
        _fail(
            "semantic-violation",
            "a deployment declaration requires declared deployment operations",
        )
    legacy = legacy_graft_operations(payload)
    if legacy and readonly_legacy:
        validate_archived_graft_declarations(payload, observe_only=archived_observation and not cleanup_only)
        for operation in shared_deploy:
            if not graft_operation(operation):
                _check_installation_prestate(payload, operation, successor_embedded, followup_owned)
        if cleanup_only and shared_deploy:
            # Re-prove the active host boundary without rebuilding the old
            # installation from today's templates.
            from onboard import user_home
            from sbtd_global_agents import native_root

            if declaration["platform"] == "codex":
                active, _source = native_root("codex", user_home(), os.environ)
                if not any(
                    scope["kind"] == "codex-home" and _same_entry(Path(scope["path"]), active)
                    for scope in payload["shared_roots"]
                ):
                    _fail("scope-conflict", "deployment must bind the current active Codex HOME")
            else:
                from sbtd_omp_sources import discover_omp_sources

                discovered = discover_omp_sources(
                    [Path(root) for root in roots], home=user_home(), environ=os.environ,
                )
                mcp = next(operation for operation in shared_deploy if operation["selector"] == "graft-omp-mcp")
                if mcp["target"] != discovered["target"]:
                    _fail("scope-conflict", "the MCP resource leaves the active OMP profile")
                if declaration["inputs"] != discovered["inputs"]:
                    ignored = _cleanup_safe_input_drift(
                        payload, declaration["inputs"], discovered["inputs"], stage_results,
                        excluded_cleanup_targets=excluded_cleanup_targets,
                    )
        return ignored if cleanup_only else None
    platform = _deployment_platform(declaration, shared=bool(shared_deploy))
    if legacy:
        reject_legacy_execution(payload)
    _require_deploy_targets_outside_history(roots, (Path(op["target"]) for op in all_deploy))
    # Even a zero-write deployment cannot omit a signed or required template install.
    _check_project_agents_declarations(payload, (stage_results or {}).get("apply"))
    shared = shared_deploy
    if not shared:
        if payload["shared_operations"]:
            _fail(
                "scope-conflict",
                "shared legacy operations require their declared deployment",
            )
        if not all_deploy:
            from sbtd_migration_plan import _check_agents_no_touch_untouched

            for project in payload["projects"]:
                _check_agents_no_touch_untouched(project, archived_package=archived_no_touch_package)
        return ignored if cleanup_only else None
    if any(operation["dependent_projects"] != roots for operation in shared):
        _fail(
            "scope-conflict", "shared deployment requires the complete selected batch"
        )
    if cleanup_only and platform == "omp":
        from onboard import user_home
        from sbtd_omp_sources import discover_omp_sources

        discovered = discover_omp_sources(
            [Path(root) for root in roots], home=user_home(), environ=os.environ,
        )["inputs"]
        if declaration["inputs"] != discovered:
            ignored = _cleanup_safe_input_drift(payload, declaration["inputs"], discovered, stage_results)
    else:
        _require_current_omp_inputs(payload, stage_results)
    templates = {
        str(operation.target): operation
        for operation in _installation_templates(roots, platform=platform)
    }
    copied = {operation["target"]: operation for operation in shared}
    optional_identical = {
        path
        for path, selected in templates.items()
        if selected.kind == "file"
        and snapshot(selected.target) == snapshot(selected.source)
        and not any(
            operation["phase"] == "apply"
            and operation["selector"] == "pause-legacy-routing"
            and operation["target"] == path
            for operation in payload["shared_operations"]
        )
        and successor_embedded.get(contracts.resource_id("markdown", path)) is None
        and followup_owned.get(contracts.resource_id("markdown", path)) is None
    }
    if set(copied) - set(templates) or set(templates) - set(copied) - optional_identical:
        _fail(
            "semantic-violation",
            "the complete canonical installation deployment set was changed",
        )
    for target, operation in copied.items():
        selected = templates[target]
        directory = selected.kind == "dir"
        source = {"path": str(selected.source), "state": snapshot(selected.source)}
        change = _installation_change(selected.source, source, directory)
        if (
            operation["change"] != change
            or operation["selector"]
            != ("whole-resource" if directory else "global-rules")
            or operation["ownership"]
            != {"kind": "template-source", "reference": source}
        ):
            _fail(
                "ownership-conflict",
                "an installation deployment source is not canonical",
            )
        _check_installation_prestate(payload, operation, successor_embedded, followup_owned)
    return ignored if cleanup_only else None


@dataclass(frozen=True)
class DeploymentContext:
    manifest_path: Path
    output_path: Path
    manifest: dict[str, Any]
    applied: dict[str, Any]
    previous: dict[str, Any] | None
    started_at: str
    expected_before: dict[str, Mapping[str, Any]]
    manifest_raw: bytes
    apply_raw: bytes
    context_paths: tuple[Path, Path]
    smoke_dirs: dict[str, Path]
    smoke_git: Path
    no_touch_refs: tuple[Mapping[str, Any], ...] = ()
    omp_input_scopes: dict[str | None, set[str]] | None = None


def _require_output_clear_of_missing(
    output_path: Path, payload: Mapping[str, Any]
) -> None:
    """Keep new evidence off a reconciled record's missing historical path.

    Reconciled deployment evidence cites the historical receipt it observed
    absent; that path stays reserved for the truthful record, so no later
    evidence output may equal it or overlap it in either direction.
    """
    reconciliation = payload.get("reconciliation")
    if reconciliation is None:
        return
    missing = Path(reconciliation["missing_deployment_evidence"]["path"])
    if contracts._publication_paths_overlap(str(output_path), str(missing)):
        _fail(
            "private-scope",
            "deployment evidence must not overlap the cited missing historical receipt",
        )


def _deployment_protected_paths(
    manifest: Mapping[str, Any],
    applied: Mapping[str, Any],
    previous: Mapping[str, Any] | None = None,
) -> set[Path]:
    from sbtd_migration import _result_index, _source_backup_paths

    payload = manifest["payload"]
    protected = {
        Path(reference["path"])
        for reference in contracts._manifest_input_references(payload)
    }
    protected.update(Path(project["root"]) for project in payload["projects"])
    codex_homes = {
        Path(record["path"]) for record in payload["shared_roots"] if record["kind"] == "codex-home"
    }
    declaration = payload["deployment"]
    if declaration is not None and declaration["mode"] == "init":
        from onboard import user_home
        from sbtd_global_agents import native_root

        agent = "oh-my-pi" if declaration["platform"] == "omp" else "codex"
        selected, _source = native_root(agent, user_home(), os.environ)
        if agent == "codex":
            codex_homes.add(selected)
        else:
            protected.update((selected / "mcp.json", selected / ".mcp.json"))
            from sbtd_omp_sources import active_omp_paths

            # Reserve both active registration paths without reading host configuration.
            target = active_omp_paths(home=user_home(), environ=os.environ)["target"]
            assert isinstance(target, Path)
            protected.update((target, target.with_name(".mcp.json")))
            if payload.get("followup") is not None:
                codex_home, _ = native_root("codex", user_home(), os.environ)
                codex_homes.add(codex_home)
        for rules in _sealed_rule_targets(payload):
            if rules.name != "AGENTS.md":
                continue
            if any(_same_entry(rules, Path(home) / "AGENTS.md") for home in codex_homes):
                codex_homes.add(rules.parent)
            else:
                protected.update((rules.with_name("mcp.json"), rules.with_name(".mcp.json")))
    if (bound := _bound_retirement_domains(payload)) is not None:
        _, bound_codex, target = bound
        codex_homes.add(str(bound_codex))
        protected.update((target, target.with_name(".mcp.json")))
        plan_id = payload["followup"]["retirement"]["plan_id"]
        protected.add(Path(payload["backup_root"]) / f"cleanup-legacy-lock-{plan_id}")
    if payload.get("followup") is not None:
        previous_codex, previous_omp = _followup_predecessor_domains(payload)
        codex_homes.update(previous_codex)
        for target in previous_omp:
            protected.update((target, target.with_name(".mcp.json")))
    protected.update(Path(home) / name for home in codex_homes for name in ("config.toml", "hooks.json"))
    routing = payload["routing_approvals"]
    if routing is not None:
        protected.add(Path(routing["path"]))
    if previous is not None and (reconciliation := previous["payload"].get("reconciliation")):
        protected.update(
            Path(reconciliation[key]["path"])
            for key in ("manifest_ref", "apply_receipt_ref", "missing_deployment_evidence")
        )
    protected.update(_source_backup_paths(manifest).values())
    stage_root = Path(payload["backup_root"]) / manifest["manifest_id"]
    for operation in contracts._manifest_operations(payload):
        target = Path(operation["target"])
        backup = stage_root / operation["phase"] / operation["resource_id"]
        protected.update((target, backup))
        if payload.get("followup") is not None and _package_copy_target(operation) is not None:
            # Both layouts own the whole holder (original, binding.json and future members).
            # Reserve the names before probing volumes or creating any backup.
            protected.add(replacement_custody_path(backup).parent)
            protected.add(replacement_custody_path(backup, local_target=target).parent)
    results = [*_result_index(applied).values(), *_result_index(previous).values()]
    successor = payload.get("successor")
    if successor is not None:
        protected.add(Path(successor["manifest_ref"]["path"]))
        protected.add(Path(successor["apply_receipt_ref"]["path"]))
        from sbtd_migration_plan import _verify_successor_predecessor

        predecessor, _receipt = _verify_successor_predecessor(manifest)
        protected.update(_source_backup_paths(predecessor).values())
        results.extend(successor["apply_results"])
    for result in results:
        if result["backup_ref"] is not None:
            protected.add(Path(result["backup_ref"]["path"]))
    return protected


def _require_disjoint_evidence_path(path: Path, reserved: Iterable[Path]) -> None:
    if any(contracts._publication_paths_overlap(str(path), str(other)) for other in reserved):
        _fail("private-scope", "a deployment evidence path overlaps a declared or reserved object")


def _require_project_only_evidence_name(path: Path, private: Path) -> None:
    # Reserve host registration names without resolving any unselected host paths.
    if any(
        part.casefold() in {"config.toml", "hooks.json", "mcp.json", ".mcp.json"}
        for part in path.relative_to(private).parts
    ):
        _fail("private-scope", "a deployment evidence path overlaps a reserved host registration name")


def _check_smoke_directories(paths: Iterable[Path]) -> None:
    for path in paths:
        if _lstat(_canonical(path)) is not None:
            require_private_directory(path)


def _preflight_smoke_evidence_paths(
    private_root: Path, manifest_id: str, roots: Iterable[str], *, reserved: Iterable[Path]
) -> dict[str, Path]:
    """Check the complete smoke write scope without creating directories."""
    parent = private_root / "deployment-smoke"
    # Bind one directory to each batch/project without adding path depth on Windows.
    paths = {
        root: parent / hashlib.sha256(f"{manifest_id}\0{root}".encode("utf-8")).hexdigest()
        for root in roots
    }
    reserved_paths = tuple(reserved)
    for path in paths.values():
        _require_disjoint_evidence_path(path, reserved_paths)
    _check_smoke_directories((parent, *paths.values()))
    return paths


def load_deployment_context(
    manifest_path: Path,
    apply_path: Path,
    output_path: Path,
    *,
    previous_path: Path | None,
    mode: str,
    roots: Sequence[Path],
    hooks_authorized: bool,
) -> DeploymentContext:
    """All context and actual-state checks precede every deployment write."""
    from sbtd_migration import (
        _check_source_backups,
        _private_document,
        _protected_followup_ancestry,
        _result_index,
        _validate_context,
    )

    if mode not in {"init", "init-projects"}:
        _fail(
            "scope-conflict",
            "migration deployment is supported only by init and init-projects",
        )
    manifest, manifest_raw = _private_document(manifest_path, "manifest", for_execution=True)
    reject_legacy_execution(manifest["payload"])
    applied, apply_raw = _private_document(apply_path, "apply_receipt")
    previous = None
    documents = {"apply_receipt": applied}
    raw_documents = {"manifest": manifest_raw, "apply_receipt": apply_raw}
    if previous_path is not None:
        previous, previous_raw = _private_document(previous_path, "deployment_evidence")
        documents["deployment_evidence"] = previous
        raw_documents["deployment_evidence"] = previous_raw
    contracts.validate_declared_bindings(manifest, documents, raw_documents)
    contracts._bind_success_gate(applied, {"applied", "already-complete"})
    started_at = datetime.now(timezone.utc).isoformat()
    if any(
        contracts._parse_timestamp(document["payload"]["finished_at"])
        > contracts._parse_timestamp(started_at)
        for document in documents.values()
    ):
        _fail(
            "state-conflict",
            "the deployment clock predates its completed input evidence",
        )
    private = require_private_directory(manifest_path.parent)
    if (
        not output_path.is_absolute()
        or output_path.resolve() != output_path
        or output_path == private
        or not output_path.is_relative_to(private)
        or output_path in {manifest_path, apply_path, previous_path}
    ):
        _fail(
            "private-scope",
            "deployment evidence requires a new path inside the manifest directory",
        )
    if previous is not None:
        _require_output_clear_of_missing(output_path, previous["payload"])
    declared_roots = {project["root"] for project in manifest["payload"]["projects"]}
    if {str(root) for root in roots} != declared_roots or len(roots) != len(
        declared_roots
    ):
        _fail(
            "scope-conflict",
            "deployment roots must exactly match the confirmed migration batch",
        )
    from sbtd_deployment_smoke import require_project_smoke_roots

    require_project_smoke_roots(roots)
    operations = [
        operation
        for project in manifest["payload"]["projects"]
        for operation in project["private_operations"]
        if operation["phase"] == "deploy"
    ] + [
        operation
        for operation in manifest["payload"]["shared_operations"]
        if operation["phase"] == "deploy"
    ]
    if not operations and not contracts._is_zero_write_project_deployment(manifest["payload"]):
        _fail(
            "missing-deployment-plan",
            "this manifest contains no declared deployment operations",
        )
    if mode == "init-projects" and manifest["payload"]["shared_operations"]:
        _fail(
            "scope-conflict",
            "project-only deployment cannot execute shared-HOME operations",
        )
    declaration = manifest["payload"]["deployment"]
    if declaration is None or declaration["mode"] != mode:
        _fail("scope-conflict", "the init entry must match the sealed deployment scope")
    if hooks_authorized:
        _fail(*_UNSUPPORTED)
    if mode == "init-projects":
        _require_project_only_evidence_name(output_path, private)
    from sbtd_deployment_smoke import require_project_git_scopes
    smoke_git = require_project_git_scopes(roots)
    managed = _deployment_protected_paths(manifest, applied, previous)
    protected = _protected_followup_ancestry(manifest)
    evidence_inputs = {manifest_path, apply_path}
    if previous_path is not None:
        evidence_inputs.add(previous_path)
    stage_outputs = (
        {Path(ref["path"]) for ref in contracts._immutable_stage_references(previous["payload"])}
        if previous is not None
        else set()
    )
    reserved = managed | evidence_inputs | {path for path, _ in protected}
    _require_disjoint_evidence_path(
        output_path,
        reserved | stage_outputs | {private / "deployment-smoke"},
    )
    smoke_dirs = _preflight_smoke_evidence_paths(
        private,
        manifest["manifest_id"],
        declared_roots,
        reserved=reserved | {output_path},
    )
    require_private_directory(output_path.parent)
    if snapshot(output_path) != _ABSENT:
        _fail("state-conflict", "the deployment evidence target already exists")
    try:
        no_touch_refs = _validate_context(
            manifest_path, manifest, previous=applied, deployment=previous, git=smoke_git,
        )
        _check_source_backups(manifest)
    except contracts.ContractError as error:
        if error.code != "approved-routing-drift":
            raise
        _fail("state-conflict", error.message)
    applied_results, prior_results = _result_index(applied), _result_index(previous)
    _check_deployment_apply_originals(manifest, applied_results)
    resolution = contracts.resolution_stage_results(
        manifest["payload"], {"apply": applied_results}
    )
    expected_before: dict[str, Mapping[str, Any]] = {}
    for operation in operations:
        result = prior_results.get(operation["resource_id"])
        if result is not None and result["status"] == "succeeded":
            expected = result["after"]
        else:
            expected = contracts._expected_before(
                operation["before_requirement"], resolution
            )
            if result is not None and (
                result["before"] is None
                or result["after"] != result["before"]
                or result["before"] != expected
            ):
                _fail(
                    "state-conflict",
                    "a partially written resource needs explicit recovery",
                )
        if expected is None or snapshot(Path(operation["target"])) != expected:
            _fail("state-conflict", "a declared deployment resource has drifted")
        expected_before[operation["resource_id"]] = expected
        if result is not None and result["backup_ref"] is not None:
            reference = result["backup_ref"]
            if snapshot(Path(reference["path"])) != reference["state"]:
                _fail(
                    "original-unavailable",
                    "a prior deployment original is unavailable",
                    3,
                )
    omp_input_scopes = None
    if len(roots) > 1 and (mode, declaration["platform"]) == ("init", "omp"):
        omp_input_scopes = {}
        _require_current_omp_inputs(
            manifest["payload"], {"apply": applied_results, "deploy": prior_results},
            input_scopes=omp_input_scopes,
        )
    return DeploymentContext(
        manifest_path,
        output_path,
        manifest,
        applied,
        previous,
        started_at,
        expected_before,
        manifest_raw,
        apply_raw,
        (manifest_path, apply_path),
        smoke_dirs,
        smoke_git,
        no_touch_refs,
        omp_input_scopes,
    )


def _assemble_deployment_evidence(
    context: DeploymentContext,
    results: Mapping[str, Mapping[str, Any]],
    reports: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    failed_smokes: set[str],
    reconciliation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble and fully validate one cumulative evidence document, unsaved.

    This is the pure assembly/validation portion of save_deployment_evidence:
    same project statuses, same payload, same seals and binding checks, but no
    filesystem write. Reconciliation provenance is immutable through a retry
    chain: a fresh current-state record supplies its metadata exactly once, a
    retry of an already reconciled record carries the identical metadata
    forward, and the two can never disagree or silently appear/disappear.
    When reconciliation provenance is present, the raw manifest/apply bytes
    are bound explicitly so the metadata can never point at other inputs.
    """
    from sbtd_migration_verify import validate_deployment_reports

    prior_reconciliation = (
        None
        if context.previous is None
        else context.previous["payload"].get("reconciliation")
    )
    if (
        reconciliation is not None
        and prior_reconciliation is not None
        and reconciliation != prior_reconciliation
    ):
        _fail(
            "provenance-conflict",
            "reconciliation provenance cannot change across a deployment retry",
        )
    effective_reconciliation = (
        reconciliation if reconciliation is not None else prior_reconciliation
    )
    prior_reports = (
        {
            project["root"]: project["report_refs"]
            for project in context.previous["payload"]["projects"]
        }
        if prior_reconciliation is not None
        else {}
    )
    manifest = context.manifest
    projects: list[dict[str, Any]] = []
    shared_operations = [
        operation
        for operation in manifest["payload"]["shared_operations"]
        if operation["phase"] == "deploy"
    ]
    finished = datetime.now(timezone.utc).isoformat()
    window: dict[str, Any] = {
        "manifest_id": manifest["manifest_id"],
        "apply_id": context.applied["apply_id"],
        "started_at": context.started_at,
        "finished_at": finished,
        "previous_deployment_id": context.previous["deployment_id"]
        if context.previous
        else None,
    }
    if effective_reconciliation is not None:
        window["reconciliation"] = copy.deepcopy(dict(effective_reconciliation))
    for declared in manifest["payload"]["projects"]:
        root = declared["root"]
        private_operations = [
            operation
            for operation in declared["private_operations"]
            if operation["phase"] == "deploy"
        ]
        required = private_operations + [
            operation
            for operation in shared_operations
            if root in operation["dependent_projects"]
        ]
        resource_ids = {operation["resource_id"] for operation in required}
        statuses = {
            results[resource]["status"]
            for resource in resource_ids
            if resource in results
        }
        complete = resource_ids <= results.keys() and statuses <= {"succeeded"}
        status = (
            "failed"
            if "failed" in statuses or root in failed_smokes
            else ("blocked" if not complete else "not-verified")
        )
        private_ids = {operation["resource_id"] for operation in private_operations}
        project = {
            "root": root,
            "source_ref": declared["source_ref"],
            "head": declared["head"],
            "status": status,
            "reason": (
                "deployment resource execution failed"
                if "failed" in statuses
                else "project smoke failed"
                if root in failed_smokes
                else "deployment is incomplete"
                if not complete
                else "no project validation report is bound to this deployment"
            ),
            "nextStep": (
                "Preserve private evidence and resolve the recorded failure before retrying."
                if not complete or "failed" in statuses or root in failed_smokes
                else "Bind a genuine validation report before treating this deployment as accepted."
            ),
            "private_results": [
                dict(results[rid]) for rid in sorted(private_ids) if rid in results
            ],
            "shared_operation_ids": sorted(
                operation["operation_id"]
                for operation in shared_operations
                if root in operation["dependent_projects"]
                and operation["resource_id"] in results
            ),
            "report_refs": list(reports.get(root, ())),
        }
        if complete and project["report_refs"] and root not in failed_smokes:
            try:
                validate_deployment_reports(
                    window,
                    project,
                    epoch_started=context.applied["payload"]["finished_at"]
                    if context.previous
                    else None,
                    context_paths=context.context_paths,
                    context_bytes=(context.manifest_raw, context.apply_raw),
                    verified_manifest=(
                        manifest
                        if project["report_refs"] == prior_reports.get(root)
                        else None
                    ),
                )
            except contracts.ContractError:
                project.update(
                    status="failed",
                    reason="the actual deployment reports did not pass acceptance",
                )
            else:
                project.update(status="succeeded", reason="", nextStep="")
        projects.append(project)
    shared_ids = {operation["resource_id"] for operation in shared_operations}
    payload = {
        **window,
        "projects": projects,
        "shared_results": [
            dict(results[rid]) for rid in sorted(shared_ids) if rid in results
        ],
        "status": contracts._aggregate(
            [project["status"] for project in projects],
            ("failed", "blocked", "not-verified"),
            "succeeded",
            None,
        ),
    }
    evidence = contracts.seal_document("deployment_evidence", payload)
    contracts.validate_cumulative(context.previous, evidence, "deployment_evidence")
    if effective_reconciliation is not None:
        contracts.validate_declared_bindings(
            manifest,
            {"apply_receipt": context.applied, "deployment_evidence": evidence},
            {"manifest": context.manifest_raw, "apply_receipt": context.apply_raw},
        )
    else:
        contracts.validate_declared_bindings(
            manifest,
            {"apply_receipt": context.applied, "deployment_evidence": evidence},
        )
    return evidence


def _stage_results_for_projects(
    results: Mapping[str, Mapping[str, Any]], roots: set[str] | None,
) -> Mapping[str, Mapping[str, Any]]:
    if roots is None:
        return results
    return {
        rid: row for rid, row in results.items()
        if not roots.isdisjoint(row["dependent_projects"])
    }


def _check_deployment_source_backups(
    manifest: Mapping[str, Any], projects: Sequence[Mapping[str, Any]] | None,
) -> None:
    from sbtd_migration import _check_source_backups

    if projects is not None:
        # Restrict only the live readback, not the sealed document or bindings.
        manifest = {**manifest, "payload": {**manifest["payload"], "projects": projects}}
    _check_source_backups(manifest)


def _check_deployment_apply_originals(
    manifest: Mapping[str, Any], applied_results: Mapping[str, Mapping[str, Any]],
    *,
    project_roots: set[str] | None = None,
) -> Mapping[str, Any] | None:
    from sbtd_migration import _check_stage_backups, _result_index

    _check_stage_backups({"apply": _stage_results_for_projects(applied_results, project_roots)})
    if manifest["payload"].get("successor") is not None:
        from sbtd_migration_plan import _verify_successor_predecessor

        predecessor, previous_apply = _verify_successor_predecessor(manifest)
        projects = None if project_roots is None else [
            project for project in predecessor["payload"]["projects"]
            if project["root"] in project_roots
        ]
        _check_deployment_source_backups(predecessor, projects)
        _check_stage_backups({"apply": _stage_results_for_projects(_result_index(previous_apply), project_roots)})
        return predecessor
    return None


def _check_deployment_ignore_protection(payload: Mapping[str, Any]) -> None:
    from sbtd_migration_plan import (
        _ignore_operation,
        _require_followup_ignore_protection,
        _require_successor_ignore_protection,
        _requires_local_protection,
        _retains_historical_graph,
    )

    projects = payload["projects"]
    roots = (Path(project["root"]) for project in projects)
    if payload.get("followup") is not None:
        _require_followup_ignore_protection(roots)
    elif payload.get("successor") is not None:
        _require_successor_ignore_protection(payload)
    else:
        for root, project in zip(roots, projects):
            if (
                payload["deployment"]["mode"] == "init" or _requires_local_protection(project["private_operations"])
                or _retains_historical_graph(root)
            ) and _ignore_operation(root) is not None:
                _fail("state-conflict", "required project ignore protection is no longer present")


def _check_project_smoke_eligibility(
    payload: Mapping[str, Any], applied: Mapping[str, Mapping[str, Any]],
    *,
    projects: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    from sbtd_deployment_smoke import require_retained_batch_trees

    _check_project_agents_declarations(payload, applied, projects=projects)
    if projects is not None:
        payload = {**payload, "projects": projects}
    for project in payload["projects"]:
        if not any(op["phase"] == "deploy" for op in project["private_operations"]):
            if not _project_agents_present(Path(project["root"]) / "AGENTS.md"):
                _fail("state-conflict", "a project AGENTS file without a deployment operation is missing")
    require_retained_batch_trees(payload)
    _check_deployment_ignore_protection(payload)


def _require_apply_outcomes(
    manifest: Mapping[str, Any],
    applied_results: Mapping[str, Mapping[str, Any]],
    observed: Mapping[str, Mapping[str, Any]],
    *,
    origin: Mapping[str, Any] | None = None,
    project_roots: set[str] | None = None,
    for_evidence: bool = False,
) -> None:
    """Keep apply outcomes unless a bound deployment superseded them."""
    payload = manifest["payload"]
    if origin is None and payload.get("successor") is not None:
        from sbtd_migration_plan import _verify_successor_predecessor

        origin, _ = _verify_successor_predecessor(manifest)
    resolution = contracts.resolution_stage_results(payload, {"apply": applied_results})
    batches = (payload, origin["payload"]) if origin is not None and origin is not manifest else (payload,)
    for batch in batches:
        for operation in contracts._manifest_operations(batch):
            if operation["phase"] != "apply":
                continue
            if project_roots is not None and project_roots.isdisjoint(operation["dependent_projects"]):
                continue
            rid = operation["resource_id"]
            deployment = observed.get(rid, {})
            if deployment.get("status") == "succeeded":
                continue
            result = resolution["apply"].get(rid)
            if result is None or result["status"] != "succeeded" or result["after"] is None:
                _fail("state-conflict", "a declared apply resource lacks a complete successful receipt outcome")
            target = Path(operation["target"])
            if for_evidence and (publication := deployment.get("publication")) is not None:
                if deployment["status"] != "failed" or deployment["before"] != result["after"]:
                    _fail("state-conflict", "a failed deployment publication is not bound to its applied predecessor")
                after = deployment["after"]
                if after == publication["state"]:
                    _check_stage_publication(target, publication)
                elif after is not None and snapshot(target) != after:
                    _fail("state-conflict", "a failed deployment's measured outcome changed before receipt publication")
                # Its witness explains why the previous apply state may no
                # longer hold. Unknown current state stays unknown, not owned.
                continue
            if snapshot(target) != result["after"]:
                _fail("state-conflict", "an applied resource no longer matches its receipt outcome")


def _require_deployment_inputs_unchanged(context: DeploymentContext) -> None:
    if (
        read_file(context.context_paths[0]) != context.manifest_raw
        or read_file(context.context_paths[1]) != context.apply_raw
    ):
        _fail("state-conflict", "the bound manifest or apply receipt changed during deployment")


def _no_touch_references_for_projects(
    context: DeploymentContext, project_roots: set[str] | None,
) -> Iterable[Mapping[str, Any]]:
    references = context.no_touch_refs
    if project_roots is None or not references:
        return references
    payload = context.manifest["payload"]
    required_paths = {
        proof[key]["path"]
        for project in payload["projects"]
        if project["root"] in project_roots and (proof := project.get("agents_no_touch")) is not None
        for key in ("target", "template")
    }
    # A successful operation can also depend on the file through a sealed
    # directory source, such as the complete Onboard Skill.
    source_trees = set()
    for operation in contracts._manifest_operations(payload):
        if project_roots.isdisjoint(operation["dependent_projects"]):
            continue
        source = operation["change"].get("source_ref")
        if source is None:
            continue
        if source["state"]["type"] == "directory":
            source_trees.add(source["path"])
        else:
            required_paths.add(source["path"])
    # Keep the live references from preflight; archived templates are not live inputs.
    return (
        reference for reference in references
        if reference["path"] in required_paths
        or any(contracts._sealed_path_contains(tree, reference["path"]) for tree in source_trees)
    )


def save_deployment_evidence(
    context: DeploymentContext,
    results: Mapping[str, Mapping[str, Any]],
    reports: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    failed_smokes: set[str],
) -> dict[str, Any]:
    """Seal one observed cumulative deployment, preserving all prior successes.

    The proposed result is fully validated before the single write: a retry
    of reconciled evidence can never claim its cited missing historical
    path, and no invalid result is ever persisted.
    """
    evidence = _assemble_deployment_evidence(
        context, results, reports, failed_smokes=failed_smokes
    )
    _require_output_clear_of_missing(context.output_path, evidence["payload"])
    result = contracts.validate_deployment_result(
        {"path": str(context.output_path), "evidence": evidence}
    )
    from sbtd_deployment_smoke import require_project_smoke_revisions
    from sbtd_migration import (
        _check_reference,
        _check_stage_backups,
        _require_reconciliation_provenance,
        _result_index,
    )
    from sbtd_migration_plan import _lock_followup_retirement, _refresh_followup_retirement

    manifest = context.manifest
    payload = manifest["payload"]
    evidence_projects = evidence["payload"]["projects"]
    succeeded = {project["root"] for project in evidence_projects if project["status"] == "succeeded"}
    # Partial execution keeps every observed row. Revalidate acceptance for
    # successful projects and their dependencies; reconciliation stays batch-wide.
    project_roots = (
        succeeded if 0 < len(succeeded) < len(evidence_projects)
        and evidence["payload"].get("reconciliation") is None else None
    )
    projects = None if project_roots is None else [
        project for project in payload["projects"] if project["root"] in project_roots
    ]
    provenance = _require_reconciliation_provenance(manifest, evidence)
    applied_results = _result_index(context.applied)
    origin = None
    checked_results = _stage_results_for_projects(results, project_roots)
    # A failed first attempt is not evidence of a write: another process can
    # occupy the target. Only owned changes or retained backups need a ledger.
    preserve_failed_writes = not provenance and not succeeded and any(
        row.get("backup_ref") or row.get("publication")
        or (row["status"] == "succeeded" and row["before"] != row["after"])
        for row in results.values()
    )
    if provenance or succeeded:
        _check_deployment_source_backups(manifest, projects)
        origin = _check_deployment_apply_originals(manifest, applied_results, project_roots=project_roots)
        _check_stage_backups({"deploy": checked_results})
    if not preserve_failed_writes:
        _check_project_smoke_eligibility(payload, applied_results, projects=projects)
    if provenance or succeeded:
        for operation in contracts._manifest_operations(payload):
            if operation["phase"] != "deploy":
                continue
            observed = checked_results.get(operation["resource_id"])
            if observed is None or observed["status"] != "succeeded":
                continue
            _check_reference({"path": operation["target"], "state": observed["after"]})
        if succeeded:
            require_project_smoke_revisions(payload["projects"] if projects is None else projects, git=context.smoke_git)
            _require_apply_outcomes(
                manifest, applied_results, results, origin=origin, for_evidence=True, project_roots=project_roots,
            )
        for project in evidence_projects:
            if project_roots is not None and project["root"] not in project_roots:
                continue
            for reference in project["report_refs"]:
                _check_reference(reference)
    if succeeded:
        _require_current_omp_inputs(
            payload, {"apply": applied_results, "deploy": results}, projects=projects,
            input_scopes=context.omp_input_scopes if projects is not None else None,
        )
    for reference in provenance:
        _check_reference(reference)
    if not preserve_failed_writes:
        for reference in _no_touch_references_for_projects(context, project_roots):
            _check_reference(reference)
    with _lock_followup_retirement(payload):
        predecessor_refs = _refresh_followup_retirement(manifest)
        _require_followup_retirement_open(payload)
        if succeeded:
            _require_published_followup_profile_clear(payload, results)
            _require_windows_deployment_custody(manifest, checked_results, evidence["payload"])
        _require_deployment_inputs_unchanged(context)
        if successor := payload.get("successor"):
            _check_reference(successor["manifest_ref"])
            _check_reference(successor["apply_receipt_ref"])
        for reference in predecessor_refs:
            _check_reference(reference)
        save_document(
            context.output_path, evidence, private_root=context.manifest_path.parent
        )
    return result




def collect_project_smoke(
    root: Path,
    evidence_dir: Path,
    *,
    context_paths: tuple[Path, Path],
    git: Path,
) -> list[dict[str, Any]]:
    """Fresh local check. Empty refs are failure, not success."""
    from sbtd_deployment_smoke import run_project_smoke

    refs = run_project_smoke(root, evidence_dir, context_paths=context_paths, git=git)
    if not isinstance(refs, list) or len(refs) != 2:
        _fail(
            "report-acceptance",
            "project smoke did not return its JSON report and summary",
            3,
        )
    checked: list[dict[str, Any]] = []
    for ref in refs:
        if not isinstance(ref, Mapping) or "path" not in ref or "state" not in ref:
            _fail("report-acceptance", "a smoke report reference is incomplete", 3)
        path = Path(ref["path"])
        if path == evidence_dir or not path.is_relative_to(evidence_dir):
            _fail("private-scope", "a smoke report left its evidence directory")
        if snapshot(path) != ref["state"]:
            _fail("state-conflict", "a smoke report does not match its reference")
        checked.append({"path": str(path), "state": dict(ref["state"])})
    report, summary = (Path(item["path"]) for item in checked)
    if report.suffix != ".json" or summary != report.with_suffix(".md"):
        _fail(
            "report-acceptance",
            "project smoke did not return its JSON report and same-stem summary",
            3,
        )
    return checked


def _completed_roots(
    projects: Sequence[Mapping[str, Any]],
    operations: Sequence[Mapping[str, Any]],
    results: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    completed: list[str] = []
    for project in projects:
        root = project["root"]
        required = [
            operation["resource_id"]
            for operation in operations
            if operation["phase"] == "deploy"
            and (
                root in operation["dependent_projects"]
                or any(
                    item["resource_id"] == operation["resource_id"]
                    for item in project.get("private_operations", ())
                    if item.get("phase") == "deploy"
                )
            )
        ]
        if all(
            results.get(resource_id, {}).get("status") == "succeeded"
            for resource_id in required
        ):
            completed.append(root)
    return completed


def _drifted_roots(
    operations: Iterable[Mapping[str, Any]],
    results: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    failed: set[str] = set()
    for operation in operations:
        if operation.get("phase") != "deploy":
            continue
        result = results.get(operation["resource_id"])
        if result is None or result.get("status") != "succeeded":
            continue
        expected = _approved_agents_after(operation) if _is_approved_agents(operation) else result["after"]
        try:
            unchanged = result["after"] == expected and snapshot(Path(operation["target"])) == expected
        except (contracts.ContractError, OSError, RuntimeError, ValueError):
            unchanged = False
        if not unchanged:
            failed.update(operation["dependent_projects"])
    return failed


def run_completed_smokes(
    projects: Sequence[Mapping[str, Any]],
    operations: Sequence[Mapping[str, Any]],
    results: Mapping[str, Mapping[str, Any]],
    *,
    evidence_dirs: Mapping[str, Path],
    context_paths: tuple[Path, Path],
    git: Path,
    previous_reports: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], set[str]]:
    """Fresh smoke for completed roots only. Successful fresh refs replace prior refs.

    Previous artifacts remain immutable and reserved by cumulative evidence validation.
    """
    reports: dict[str, list[dict[str, Any]]] = {
        root: [dict(ref) for ref in refs]
        for root, refs in (previous_reports or {}).items()
    }
    failed = _drifted_roots((op for op in operations if _is_approved_agents(op)), results)
    for root in _completed_roots(projects, operations, results):
        if root in failed:
            continue
        evidence_dir = evidence_dirs[root]
        try:
            require_private_directory(evidence_dir.parent, create=True)
            require_private_directory(evidence_dir, create=True)
            fresh = collect_project_smoke(
                Path(root), evidence_dir, context_paths=context_paths, git=git,
            )
        except (contracts.ContractError, OSError, RuntimeError, ValueError, ImportError):
            failed.add(root)
            continue
        reports[root] = fresh
    failed.update(_drifted_roots(operations, results))
    return reports, failed


def _bound_retirement_domains(payload: Mapping[str, Any]) -> tuple[Path, Path, Path] | None:
    """Return the standalone account and exact Codex HOME and OMP registration."""
    bound = (payload.get("followup") or {}).get("retirement")
    if bound is None:
        return None
    from sbtd_cleanup_legacy import _bound_cleanup_artifact
    from sbtd_project import TaskDataError

    try:
        plan, reference = _bound_cleanup_artifact(
            Path(bound["plan_ref"]["path"]), Path(payload["backup_root"]), "plan",
        )
    except TaskDataError:
        _fail("binding-violation", "the bound cleanup plan cannot be inspected safely")
    if reference != bound["plan_ref"] or plan["plan_id"] != bound["plan_id"]:
        _fail("binding-violation", "the bound cleanup plan has changed")
    try:
        sealed = plan["payload"]
        home = Path(sealed["home"])
        codex, omp = sealed["graftRetirement"]["selections"]
        codex_configs = {row["role"]: Path(row["path"]) for row in codex["configs"]}
        codex_mcp = codex_configs["codex-mcp"]
        config, = omp["configs"]
        primary = Path(config["path"])
        if (
            sealed["purpose"] != "cleanup-legacy" or codex["host"] != "codex" or omp["host"] != "omp"
            or codex_mcp.name != "config.toml" or codex_configs["codex-hooks"] != codex_mcp.with_name("hooks.json")
            or config["role"] != "omp-mcp" or primary.name != "mcp.json"
            or not all(path.is_absolute() for path in (home, codex_mcp, primary))
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        _fail("binding-violation", "the cleanup plan does not bind exact host registrations")
    return home, codex_mcp.parent, primary


def _require_followup_retirement_open(payload: Mapping[str, Any]) -> None:
    if bound := (payload.get("followup") or {}).get("retirement"):
        from sbtd_cleanup_legacy import _require_open_execution

        _require_open_execution(Path(payload["backup_root"]), bound["plan_id"])


def _require_launcher_registrations_clear(
    selections: Mapping[str, Any], replacement_roots: Sequence[Path],
    *, launcher_was_live: bool,
) -> None:
    from sbtd_retirement import _points_at_retiring, inspect_retirement

    report = inspect_retirement(
        selections={**selections, "replacement_roots": list(map(str, replacement_roots))},
        launcher_was_live=launcher_was_live,
    )
    if report["status"] == "blocked" or any(
        item["at_risk"] if item["launcher"] is None else _points_at_retiring(
            item["launcher"]["path"], set(), replacement_roots=replacement_roots,
        )
        for item in report["items"]
    ):
        _fail(*_LAUNCHER_DEPENDENCY)


def _recorded_omp_environment(primary: Path, home: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """Reconstruct a recorded selection without treating an arbitrary directory as a profile."""
    from sbtd_omp_sources import _checked_profile

    agent = primary.parent
    selected = {**environ, "OMP_PROFILE": "", "PI_PROFILE": "", "PI_CODING_AGENT_DIR": str(agent)}
    # PI_CONFIG_DIR is relative to home. Only the exact agent override can
    # select a directory on another Windows drive or UNC share.
    if agent.drive.casefold() != home.drive.casefold() or agent.name.casefold() != "agent":
        return selected
    config_root = agent.parent
    if config_root.parent.name.casefold() == "profiles":
        try:
            profile = _checked_profile(config_root.name)
        except contracts.ContractError:
            profile = None
        if (
            profile is not None and profile == config_root.name
            and agent.name == "agent" and config_root.parent.name == "profiles"
        ):
            selected.update(OMP_PROFILE=profile, PI_CODING_AGENT_DIR="")
        # Even an override with a non-profile name is not the default agent
        # of the intermediate profiles/<name> directory.
        config_root = config_root.parent.parent
    selected["PI_CONFIG_DIR"] = os.path.relpath(config_root, home)
    return selected


def _require_followup_omp_profiles_clear(
    roots: Sequence[str], recorded: Sequence[Path], replacement_roots: Sequence[Path],
    *, home: Path, replacing_launcher: bool, launcher_was_live: bool,
) -> None:
    """Observe active OMP and exact recorded agents without enumerating profiles."""
    from sbtd_onboard_retirement import _launch_context, _observe_registrations
    from sbtd_omp_sources import active_omp_paths
    from sbtd_upgrade_paths import same_file_entry

    try:
        active = active_omp_paths(home=home, environ=os.environ)["target"]
        assert isinstance(active, Path)
        profiles: list[tuple[Path, Mapping[str, str]]] = [(active, os.environ)]
        for primary in recorded:
            _canonical(primary)
            if any(same_file_entry(primary, selected) for selected, _ in profiles):
                continue
            environ = _recorded_omp_environment(primary, home, os.environ)
            selected = active_omp_paths(home=home, environ=environ)["target"]
            assert isinstance(selected, Path)
            if not same_file_entry(primary, selected):
                _fail("scope-conflict", "the exact OMP profile cannot be selected safely")
            profiles.append((primary, environ))
        for primary, environ in profiles:
            explicit, observed, _paths = _observe_registrations(
                {
                    "host": "omp", "projects": roots,
                    "configs": [
                        {"path": str(path), "role": "omp-mcp"}
                        for path in (primary, primary.with_name(".mcp.json"))
                    ],
                },
                home=home, environ=environ, replacing_launcher=replacing_launcher,
            )
            _require_launcher_registrations_clear(
                {"configs": [*explicit, *observed], **_launch_context("omp", home, environ)},
                replacement_roots,
                launcher_was_live=launcher_was_live,
            )
    except (contracts.ContractError, OSError, RuntimeError, ValueError) as error:
        if isinstance(error, contracts.ContractError) and error.code == _LAUNCHER_DEPENDENCY[0]:
            raise
        _fail("retirement-required", "the selected OMP profile's launcher dependencies could not be observed safely")


def _replacement_launcher_may_be_live(root: Path) -> bool:
    from sbtd_retirement import _walk
    from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE

    return _walk(root / LEGACY_LAUNCHER_RELATIVE) != "absent"


def _package_copy_target(operation: Mapping[str, Any]) -> Path | None:
    if operation["phase"] == "deploy" and operation["change"]["kind"] == "copy-directory":
        target = Path(operation["target"])
        if target.name == "sbtd-workflow-onboard":
            return target
    return None


def _replacement_package_target(operation: Mapping[str, Any], before: Mapping[str, Any]) -> Path | None:
    target = _package_copy_target(operation)
    if target is not None and before["type"] == "directory" and before != contracts.published_copy_state(operation["change"]):
        return target
    return None


def _completed_package_replacements(
    payload: Mapping[str, Any], results: Mapping[str, Mapping[str, Any]],
) -> Iterator[tuple[Path, Mapping[str, Any]]]:
    for operation in payload["shared_operations"]:
        row = results.get(operation["resource_id"])
        if row is not None and row["status"] == "succeeded":
            if (target := _replacement_package_target(operation, row["before"])) is not None:
                yield target, row


def _require_windows_deployment_custody(
    manifest: Mapping[str, Any], results: Mapping[str, Mapping[str, Any]], evidence: Mapping[str, Any],
    *, report_producers: Collection[str] | None = None,
) -> None:
    payload = manifest["payload"]
    if os.name != "nt" or payload.get("followup") is None or legacy_graft_operations(payload):
        return
    from sbtd_migration_files import require_windows_replacement_custody
    from sbtd_migration import runtime_versions

    if (observation := evidence.get("reconciliation")) is not None:
        # Later consumers may run another authorized version. The observation does not change.
        custody_required = payload["tool_versions"] == observation["runtime_versions"]
    else:
        custody_required = report_producers is None or runtime_versions()["onboard"] in report_producers

    vault = Path(payload["backup_root"])
    for target, row in _completed_package_replacements(payload, results):
        backup = row["backup_ref"]
        path = Path(backup["path"])
        if path != vault / manifest["manifest_id"] / "deploy" / row["resource_id"]:
            _fail("binding-violation", "the private package original is not this deployment's retained backup", 3)
        # Older receipts without native evidence retain their original claim.
        # If either custody holder exists, it is evidence to prove, not infer.
        if not custody_required and all(
            _lstat(_canonical(original.parent)) is None
            for original in (replacement_custody_path(path), replacement_custody_path(path, local_target=target))
        ):
            continue
        require_windows_replacement_custody(backup, private_root=vault, target=target)


def _require_published_followup_profile_clear(
    payload: Mapping[str, Any], results: Mapping[str, Mapping[str, Any]],
) -> None:
    """Recheck the same selected host domains after launcher withdrawal."""
    if payload.get("followup") is None or legacy_graft_operations(payload):
        return
    from sbtd_migration import _check_reference

    replaced = []
    launcher_was_live = False
    for target, row in _completed_package_replacements(payload, results):
        replaced.append(target)
        if not launcher_was_live:
            # A resumed or observed cutover has the exact pre-withdrawal tree.
            original = row["backup_ref"]
            _check_reference(original, 3)
            launcher_was_live = _replacement_launcher_may_be_live(Path(original["path"]))
    if replaced:
        _require_followup_launcher_dependencies_clear(
            payload, replaced, after_withdrawal=True, launcher_was_live=launcher_was_live,
        )


def _followup_predecessor_domains(payload: Mapping[str, Any]) -> tuple[set[str], list[Path]]:
    """Read exact rc.2 paths, including an OMP mirror coalesced into Codex HOME."""
    from sbtd_upgrade_paths import same_file_entry

    reference = payload["followup"]["manifest_ref"]
    predecessor = contracts.load_document(read_file(Path(reference["path"]), reference["state"]), "manifest")["payload"]
    codex_homes = {
        scope["path"] for scope in predecessor["shared_roots"] if scope["kind"] == "codex-home"
    }
    rules = [Path(home) / "AGENTS.md" for home in codex_homes]
    recorded_omp = []
    for op in predecessor["shared_operations"]:
        if op["phase"] != "deploy" or op["selector"] != "global-rules":
            continue
        mirror = Path(op["target"])
        if any(same_file_entry(mirror, codex_rules) for codex_rules in rules):
            continue
        if mirror.name != "AGENTS.md":
            _fail("retirement-required", "the recorded OMP rules do not identify an exact agent directory")
        recorded_omp.append(mirror.with_name("mcp.json"))
    return codex_homes, recorded_omp


def _require_followup_launcher_dependencies_clear(
    payload: Mapping[str, Any],
    replacement_roots: Sequence[Path],
    *,
    after_withdrawal: bool = False,
    launcher_was_live: bool = False,
) -> bool:
    if not replacement_roots:
        return False
    from onboard import user_home
    from sbtd_cleanup_legacy import _omp_launch_environment
    from sbtd_global_agents import native_root
    from sbtd_upgrade_hosts import _registration_observations
    from sbtd_upgrade_paths import same_directory, same_file_entry

    live_replacement = launcher_was_live or any(_replacement_launcher_may_be_live(root) for root in replacement_roots)
    codex_homes, recorded_omp = _followup_predecessor_domains(payload)
    codex_homes.update(scope["path"] for scope in payload["shared_roots"] if scope["kind"] == "codex-home")
    for rules in _sealed_rule_targets(payload):
        if rules.name != "AGENTS.md":
            continue
        if any(same_file_entry(rules, Path(item) / "AGENTS.md") for item in codex_homes):
            codex_homes.add(str(rules.parent))
            continue
        recorded_omp.append(rules.with_name("mcp.json"))
    roots = [project["root"] for project in payload["projects"]]
    home = user_home()
    active_codex, _ = native_root("codex", home, os.environ)
    codex_homes.add(str(active_codex))
    if bound := _bound_retirement_domains(payload):
        bound_home, codex_home, primary = bound
        if not same_directory(bound_home, home):
            _fail("scope-conflict", "the bound host domains are outside the selected account")
        codex_homes.add(str(codex_home))
        recorded_omp.append(primary)
    configs = [
        {"path": str(Path(home) / name), "role": role, "codex_cwds": roots}
        for home in sorted(codex_homes)
        for name, role in (("config.toml", "codex-mcp"), ("hooks.json", "codex-hooks"))
    ]
    launch_environment = _omp_launch_environment(home, os.environ)
    codex_project_configs, _ = _registration_observations(
        "codex", None, [Path(root) for root in roots], home=home, environ=os.environ,
    )
    # Codex and OMP can consume the same TOML file with different launch semantics.
    _require_launcher_registrations_clear(
        {"host": "codex", "configs": [*configs, *codex_project_configs], "codex_environ": launch_environment},
        replacement_roots,
        launcher_was_live=live_replacement,
    )
    _require_followup_omp_profiles_clear(
        roots, recorded_omp, replacement_roots, home=home,
        replacing_launcher=after_withdrawal or live_replacement, launcher_was_live=live_replacement,
    )
    return live_replacement


def _require_live_selected_root(payload: Mapping[str, Any]) -> None:
    """Selected native root must still exist and own the sealed rules target."""
    declaration = payload.get("deployment")
    if not isinstance(declaration, Mapping) or declaration.get("mode") != "init":
        return
    import sbtd_global_agents as global_rules
    from onboard import user_home

    agent = _sealed_agent_platform(str(declaration["platform"]))
    try:
        root, _source = global_rules.native_root(agent, user_home(), os.environ)
        info = _lstat(_canonical(root))
    except (contracts.ContractError, OSError):
        _fail(
            "scope-conflict",
            f"Start or initialize {agent} first; the selected native configuration root is not usable",
        )
    if info is None or not stat.S_ISDIR(info.st_mode):
        _fail(
            "scope-conflict",
            f"Start or initialize {agent} first; native configuration root is missing: {root}",
        )
    authorized = root / global_rules.RULE_NAMES[agent]
    sealed = _sealed_rule_targets(payload)
    if sealed and not any(_same_entry(target, authorized) for target in sealed):
        _fail("scope-conflict", "the sealed rules target is not the selected host")


def execute_migration_deployment(
    context: DeploymentContext,
) -> tuple[dict[str, Any], int]:
    """Execute only the sealed deploy closure and save truthful cumulative results."""
    from sbtd_deployment_smoke import (
        require_project_smoke_roots,
        require_retained_batch_trees,
    )
    from sbtd_migration import (
        _check_reference,
        _check_source_backups,
        _result_index,
        runtime_versions,
    )
    from sbtd_migration_plan import (
        _lock_followup_retirement,
        _refresh_followup_retirement,
    )

    manifest = context.manifest
    payload = manifest["payload"]
    reject_legacy_execution(payload)
    _require_live_selected_root(payload)
    projects = payload["projects"]
    followup = payload.get("followup") is not None
    require_project_smoke_roots(Path(project["root"]) for project in projects)
    operations = [
        operation
        for project in projects
        for operation in project["private_operations"]
        if operation["phase"] == "deploy"
    ] + [
        operation
        for operation in manifest["payload"]["shared_operations"]
        if operation["phase"] == "deploy"
    ]
    prior = _result_index(context.previous)
    previous_payload = context.previous["payload"] if context.previous else {}
    reconciliation = previous_payload.get("reconciliation")
    carry_observer_reports = (
        reconciliation is not None
        and reconciliation["runtime_versions"]["onboard"] != runtime_versions()["onboard"]
    )
    if carry_observer_reports and any(
        prior.get(operation["resource_id"], {}).get("status") != "succeeded"
        for operation in operations
    ):
        _fail(
            "provenance-conflict",
            "a different observer cannot retry unfinished reconciled deployment writes",
        )
    _require_deployment_inputs_unchanged(context)
    _require_deploy_targets_outside_history(
        (project["root"] for project in projects), (Path(op["target"]) for op in operations),
    )
    _require_disjoint_evidence_path(context.output_path, context.smoke_dirs.values())
    _check_smoke_directories((
        context.manifest_path.parent / "deployment-smoke", *context.smoke_dirs.values()
    ))
    require_private_directory(context.output_path.parent)
    if snapshot(context.output_path) != _ABSENT:
        _fail("state-conflict", "the deployment evidence target already exists")
    # Recheck every authenticated candidate and its projection before the
    # first resource can create directories, retain originals, or write.
    for operation in operations:
        if _is_approved_agents(operation):
            _check_reference(operation["ownership"]["approval_ref"])
            _approved_agents_body(operation)
    results = {resource: dict(value) for resource, value in prior.items()}
    scopes = {
        operation["resource_id"]: Path(project["root"])
        for project in projects
        for operation in project["private_operations"]
        if operation["phase"] == "deploy"
    }
    for operation in manifest["payload"]["shared_operations"]:
        if operation["phase"] != "deploy":
            continue
        candidates = [
            Path(record["path"])
            for record in manifest["payload"]["shared_roots"]
            if Path(operation["target"]).is_relative_to(Path(record["path"]))
        ]
        if len(candidates) != 1:
            _fail(
                "scope-conflict",
                "a shared deployment target has no unique approved root",
            )
        scopes[operation["resource_id"]] = candidates[0]
    if not carry_observer_reports:
        from sbtd_deployment_smoke import require_project_git_scopes, require_project_smoke_runtime

        require_project_git_scopes((Path(project["root"]) for project in projects), git=context.smoke_git)
        require_project_smoke_runtime(context.manifest_path.parent, git=context.smoke_git)
    _refresh_followup_retirement(manifest)
    pending = [
        operation for operation in operations
        if prior.get(operation["resource_id"], {}).get("status") != "succeeded"
    ]
    replacements = {
        target for operation in pending
        if followup and (target := _replacement_package_target(
            operation, context.expected_before[operation["resource_id"]],
        )) is not None
    }
    _require_followup_launcher_dependencies_clear(payload, sorted(replacements, key=str))
    live_withdrawal = False

    def require_publication_clear(replacement: Path | None = None, *, withdrawing: bool = False) -> None:
        nonlocal live_withdrawal
        predecessor_refs = _refresh_followup_retirement(manifest) if followup else ()
        if not followup:
            require_retained_batch_trees(payload)
            _check_deployment_ignore_protection(payload)
            _check_source_backups(manifest)
            origin = _check_deployment_apply_originals(manifest, applied_results)
            _require_apply_outcomes(manifest, applied_results, results, origin=origin)
        _require_current_omp_inputs(payload, {"apply": applied_results, "deploy": results})
        for reference in context.no_touch_refs:
            _check_reference(reference)
        _require_followup_retirement_open(payload)
        if replacement is not None:
            observed_launcher = _require_followup_launcher_dependencies_clear(
                payload, (replacement,), after_withdrawal=not withdrawing,
                launcher_was_live=not withdrawing and live_withdrawal,
            )
            if withdrawing:
                live_withdrawal = observed_launcher
        _require_deployment_inputs_unchanged(context)
        for reference in predecessor_refs:
            _check_reference(reference)

    applied_results = _result_index(context.applied)
    _check_project_smoke_eligibility(payload, applied_results)
    _check_source_backups(manifest)
    _check_deployment_apply_originals(manifest, applied_results)
    _require_apply_outcomes(manifest, applied_results, prior)
    for reference in context.no_touch_refs:
        _check_reference(reference)
    _require_followup_retirement_open(payload)
    vault = Path(manifest["payload"]["backup_root"])
    # Keep the cleanup lock through the native conditional commit, not just
    # the guard callback. Release it before smoke and reacquire for evidence.
    with _lock_followup_retirement(payload) if pending else nullcontext():
        for operation in pending:
            resource = operation["resource_id"]
            old = prior.get(resource)
            target = Path(operation["target"])
            result = execute_resource(
                operation,
                expected=context.expected_before[resource],
                root=scopes[resource],
                private_root=vault,
                backup_path=vault / manifest["manifest_id"] / "deploy" / resource,
                before_publish=partial(require_publication_clear, target) if target in replacements else require_publication_clear,
                before_withdrawal=(
                    partial(require_publication_clear, target, withdrawing=True)
                    if target in replacements else require_publication_clear
                ),
                guard_replacement_backup=target in replacements,
            )
            if old is not None and old["backup_ref"] is not None:
                result["backup_ref"] = old["backup_ref"]
            results[resource] = result
            if result["status"] != "succeeded":
                break
    previous_reports = {
        project["root"]: list(project["report_refs"])
        for project in previous_payload.get("projects", ())
    }
    if carry_observer_reports:
        # The immutable reconciliation already records its observer. Recheck
        # current outcomes without replacing its reports with another producer.
        reports = previous_reports
        failed_smokes = _drifted_roots(operations, results)
    else:
        reports, failed_smokes = run_completed_smokes(
            projects,
            operations,
            results,
            evidence_dirs=context.smoke_dirs,
            previous_reports=previous_reports,
            context_paths=context.context_paths,
            git=context.smoke_git,
        )
    try:
        production = save_deployment_evidence(
            context, results, reports, failed_smokes=failed_smokes
        )
    except (contracts.ContractError, OSError, RuntimeError, ValueError):
        return {
            "status": "failed",
            "deploymentEvidence": None,
            "reason": "deployment evidence could not be safely saved; observed writes are retained",
            "operationResults": list(results.values()),
            "nextStep": "Preserve originals and inspect observed results; do not infer a usable receipt.",
        }, 5
    status = production["evidence"]["payload"]["status"]
    return {
        "status": status,
        "deploymentEvidence": production,
        "projects": production["evidence"]["payload"]["projects"],
        "operationResults": list(results.values()),
    }, {"succeeded": 0, "not-verified": 3, "blocked": 2, "failed": 5}[status]


def run_migration_init(mode: str, args: Any) -> int:
    """Dedicated existing-init context, before unrelated installer side effects."""
    from onboard import resolve_project_roots
    from sbtd_migration import _argument_path

    payload: dict[str, Any] = {"mode": mode, "deploymentEvidence": None}
    try:
        if (
            getattr(args, "graft_retire_legacy", False)
            or getattr(args, "graft_legacy_bindings", None)
        ):
            _fail(
                "scope-conflict",
                "legacy MCP retirement requires a new explicit installation plan, not a sealed historical deployment",
            )
        if mode != "init-projects" and getattr(args, "no_mcp", False):
            _fail(
                "scope-conflict",
                "sealed deployment cannot omit its declared host wiring",
            )
        if not args.yes:
            _fail(
                "confirmation-required",
                "migration deployment requires its own explicit confirmation",
            )
        selected_platform = getattr(args, "platform", None)
        if selected_platform == "oh-my-pi":
            selected_platform = "omp"
        if selected_platform not in {None, "codex", "omp"}:
            _fail(
                "scope-conflict",
                "this deployment context supports only its declared host",
            )
        if getattr(args, "developer", None) is not None:
            _fail(
                "scope-conflict",
                "deployment cannot create an undeclared developer identity",
            )
        if getattr(args, "skip_project_agents", False):
            _fail(
                "scope-conflict",
                "deployment cannot omit a declared project instruction resource",
            )
        if getattr(args, "sync_detected_hosts", False):
            _fail("scope-conflict", "--sync-detected-hosts is not allowed for a sealed deployment batch")
        if mode == "init-projects" and any(
            getattr(args, name, None) is not None
            for name in ("global_agents_path", "global_skills_dir")
        ):
            _fail(
                "scope-conflict",
                "installation scope options must match the sealed deployment batch",
            )
        context = load_deployment_context(
            _argument_path(args.migration_manifest),
            _argument_path(args.migration_apply_receipt),
            _argument_path(args.deployment_evidence_out),
            previous_path=_argument_path(args.previous_deployment_evidence)
            if args.previous_deployment_evidence
            else None,
            mode=mode,
            roots=resolve_project_roots(args),
            hooks_authorized=bool(getattr(args, "graft_hooks", False)),
        )
        if mode != "init-projects":
            _require_override_matches_sealed_batch(args, context.manifest["payload"])
        if (
            selected_platform is not None
            and selected_platform
            != context.manifest["payload"]["deployment"]["platform"]
        ):
            _fail(
                "scope-conflict",
                "the selected host must match the sealed deployment manifest",
            )
        _require_live_selected_root(context.manifest["payload"])
        production, code = execute_migration_deployment(context)
        payload.update(production)
    except contracts.ContractError as error:
        code = error.exit_code
        payload.update(
            status="blocked" if code == 2 else "failed",
            reason=str(error),
            nextStep="Resolve the migration precondition without modifying preserved originals.",
        )
        if error.code == _UNSUPPORTED[0]:
            payload.update(code=error.code, nextStep="Regenerate the plan with migration --phase plan.")
        elif error.code == _LAUNCHER_DEPENDENCY[0]:
            payload.update(
                code=error.code,
                nextStep=(
                    "Use separately confirmed cleanup-legacy with trusted evidence and a private vault. "
                    "Then regenerate the migration plan with --followup-retirement-plan and --followup-retirement-receipt."
                ),
            )
    except (OSError, RuntimeError, ValueError, ImportError):
        code = 5
        payload.update(
            status="failed",
            reason="the installed deployment runtime could not safely complete",
            nextStep="Preserve originals and inspect the private execution evidence.",
        )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    else:
        print("Host deployment: " + str(payload["status"]))
        if "code" in payload:
            print(f"Next step: {payload['nextStep']}")
        print(
            "Detailed artifacts remain private; use --json only with authorized private storage."
        )
    return code
