"""Join read-only retirement discovery to ordinary Onboard plan and reset.

This module never discovers another host account. Only reset can consume the
separate digest of the displayed installation targets and retirement actions.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Mapping

from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_migration_files import require_private_directory
from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE


def _private_path(value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute() or path.resolve() != path or not path.exists():
        raise ValueError("retirement inputs must use existing absolute physical paths")
    return path


def _reset_retirement_view(selections, evidence, *, environ):
    from sbtd_cleanup_legacy import _inspect_graft, _retirement
    from sbtd_upgrade_hosts import _registration_observations

    report = _inspect_graft(selections, evidence, inspect_omp_alternate=True)
    module = _retirement()
    if not isinstance(report, dict):
        raise ContractError("invalid-document", "retirement discovery did not return an object")
    host = selections["host"]
    paths: set[Path] = set()
    if host in {"codex", "omp"}:
        primary = next((Path(row["path"]) for row in selections["configs"]
                        if row["role"] == "omp-mcp"), None)
        configs, paths = _registration_observations(
            host, primary, [Path(root) for root in selections["projects"]], environ=environ,
        )
        explicit_configs = {Path(row["path"]) for row in selections["configs"]}
        configs = [row for row in configs if Path(row["path"]) not in explicit_configs]
        if configs:
            observation = module.inspect_retirement(
                selections={**selections, "host": None, "configs": configs, "projects": []},
                evidence=[],
            )
            if observation.get("items") or observation.get("errors"):
                report = module.merge_reports([report, observation])
    view = module.render_candidates(report, purpose="reset")
    if not isinstance(view, dict):
        raise ContractError("invalid-document", "retirement discovery did not return an object")
    return report, view, paths


def preview(
    args, *, action, operations, skills_root: Path, home: Path, environ, plan_entries,
    other_directory_targets=(), developer_plan=None,
):
    """Return disclosure, execution data, and suppressed operation indexes. No writes."""
    try:
        from sbtd_cleanup_legacy import _domain_paths, _retirement_view, _safe_path

        roots = []
        # A non-reset preflight does not inspect excluded project rules.
        # Reset still checks them for separately authorized retirement.
        if action == "reset" or not getattr(args, "skip_project_agents", False):
            roots = list(dict.fromkeys(
                _safe_path(Path(value.strip()).expanduser())
                for value in (getattr(args, "projects_root", None) or "").split(",") if value.strip()
            ))
        platform = (getattr(args, "platform", None) or "").strip().lower().replace("_", "-")
        host = {"codex": "codex", "oh-my-pi": "omp", "omp": "omp"}.get(platform)
        vault = _private_path(getattr(args, "retirement_backup_root", None))
        descriptor = _private_path(getattr(args, "retirement_evidence", None))
        if vault is not None:
            require_private_directory(vault)
        if descriptor is not None and (vault is None or not descriptor.is_relative_to(vault)):
            raise ValueError("retirement evidence must be inside the selected private backup root")
        write_targets = {
            index: op.target.resolve()
            for index, op in enumerate(operations) if not op.same_location
        }
        directories = {
            path for index, path in write_targets.items() if operations[index].kind == "dir"
        }
        directories.update(path.resolve() for path in other_directory_targets)
        if vault is not None and any(
            vault.is_relative_to(target) or target.is_relative_to(vault)
            for target in directories.union(write_targets.values())
        ):
            raise ValueError("retirement backup root overlaps an installation target")
        configs = _domain_paths(host, home, environ)
        onboard_target = (skills_root / "sbtd-workflow-onboard").resolve()
        replaced = sorted(
            str(target / LEGACY_LAUNCHER_RELATIVE)
            for target in directories
            if action == "reset" and (
                target == onboard_target or os.path.lexists(target / LEGACY_LAUNCHER_RELATIVE)
            )
        )
        selections = {"host": host, "configs": configs, "projects": [str(p) for p in roots],
                      "vault": str(vault) if vault else None, "retiring_launchers": replaced}
        evidence = [{"kind": "descriptor", "path": str(descriptor)}] if descriptor else []
        observed_paths: set[Path] = set()
        if action == "reset":
            report, render, observed_paths = _reset_retirement_view(selections, evidence, environ=environ)
        else:
            report, render = _retirement_view(
                selections, evidence, purpose="check" if action == "check" else "plan",
            )
        candidates = render["candidates"] if action == "reset" else []
        # A proven project fence is a selective write. Installing a whole
        # template afterwards would destroy both the user's rules and rollback.
        project_rules = {root / "AGENTS.md" for root in roots}
        config_paths = {Path(item["path"]) for item in configs if os.path.lexists(item["path"])}
        if host == "omp":
            config_paths.update(
                path for config in configs
                if os.path.lexists(path := Path(config["path"]).with_name(".mcp.json"))
            )
        watched = config_paths | observed_paths | {Path(item["path"]) for item in report["items"]}
        watched_targets = {path.resolve() for path in watched}
        watched_files = watched | {path for path in project_rules if os.path.lexists(path)}
        directory_overlaps = [
            {"installationTarget": str(target), "retirementPath": str(path)}
            for target in sorted(directories)
            for path in sorted(watched_files)
            if action == "reset" and path.resolve().is_relative_to(target)
        ]
        fences = {
            path.resolve() for candidate in candidates
            if candidate["role"] == "agents-fence" and (path := Path(candidate["path"])) in project_rules
        }
        # Bind and omit the same operations, even when deduplication kept a
        # global template spelling for a physical project AGENTS.md target.
        suppressed = {
            index for index, target in write_targets.items()
            if operations[index].kind == "file" and target in fences
        }
        unsafe_overlap = action == "reset" and (
            bool(directory_overlaps) or any(
                target in watched_targets and index not in suppressed
                for index, target in write_targets.items()
            )
        )
        stop = bool(report["status"] == "blocked" or render["stop"] or unsafe_overlap)
        reason = render.get("stop_reason")
        if unsafe_overlap:
            reason = "Another installation would overwrite a preserved retirement target. Exclude that target and preview again."
        if candidates and vault is None:
            stop, reason = True, "Select an existing private --retirement-backup-root before confirming retirement."
        if host is None and any(os.path.lexists(launcher) for launcher in replaced):
            stop, reason = True, "Select the affected Codex or OMP domain explicitly before replacing an existing legacy launcher."
        execution = None
        plan_id = None
        if candidates and not stop:
            from sbtd_cleanup_legacy import plan_reset_retirement

            inputs = dict(selections=selections, evidence=evidence, vault=vault, report=report, environ=environ)
            preview_plan = plan_reset_retirement(**inputs)
            if preview_plan["status"] == "blocked":
                stop, reason = True, "The retirement-only plan is blocked. No reset writes are authorized."
            else:
                execution = (inputs, preview_plan["plan_id"])
                binding = {
                    "retirementPlan": preview_plan["plan_id"],
                    "installation": [row for index, row in enumerate(plan_entries) if index not in suppressed],
                    "directoryInstallation": sorted(map(str, directories)),
                }
                if developer_plan is not None:
                    binding["developerPlan"] = developer_plan
                plan_id = hashlib.sha256(canonical_json_bytes(binding)).hexdigest()
        public = {**report, "blocked": stop, "reason": reason, "globalEffects": render["global_effects"],
                  "targetsToRetire": [str(c["path"]) for c in candidates],
                  "directoryOverlaps": directory_overlaps,
                  "skipTemplateWrites": sorted({str(write_targets[index]) for index in suppressed}),
                  "confirmationId": plan_id}
        return public, execution, suppressed
    except (ContractError, ValueError, OSError, RuntimeError) as error:
        return {"status": "blocked", "blocked": True, "items": [], "reason": getattr(error, "code", "unsafe-retirement-input"),
                "nextStep": "Preserve existing files; check the selected physical paths and private evidence."}, None, set()


def apply_reset(public, execution, confirmation):
    """Recompute the sealed retirement-only plan before ordinary writes."""
    if public["blocked"] or execution is None or confirmation != public["confirmationId"]:
        return {"status": "blocked", "writes": False,
                "reason": "Supply the exact displayed --confirm-retirement with --yes."}, 2
    from sbtd_cleanup_legacy import plan_reset_retirement

    inputs, retirement_id = execution
    try:
        result = plan_reset_retirement(**inputs, confirm=retirement_id)
    except (ContractError, ValueError, OSError, RuntimeError) as error:
        return {"status": "failed", "writes": None, "reason": getattr(error, "code", "retirement-failed"),
                "nextStep": "Preserve the private vault. Ordinary reset writes have not started."}, 3
    if result["status"] not in ("cleaned", "retired", "nothing-to-clean"):
        return result, 2 if result["status"] == "blocked" else 3
    return result, 0


def print_report(payload: Mapping[str, Any]) -> None:
    report = payload.get("graftRetirement")
    if not isinstance(report, dict):
        return
    status = "blocked" if report.get("blocked") else report["status"]
    print(f"Legacy retirement: {status}")
    retiring = set(report.get("targetsToRetire", [])) if not report.get("blocked") else set()
    for item in report.get("items", []):
        status = item.get("status")
        detail = f"; ownership: {item['verification']}" if status == "dangling" else ""
        action = item.get("action") if item["path"] in retiring else "preserve"
        print(f"- {item['path']!r}: {item['entry']!r}: {action} ({status}{detail})")
    for error in report.get("errors", []):
        print(f"- {error['path']!a}: {error['code']}: {error['reason']}")
    for overlap in report.get("directoryOverlaps", []):
        print(f"- {overlap['retirementPath']!r}: overlaps installation directory {overlap['installationTarget']!r}")
    for path in report.get("skipTemplateWrites", []):
        print(f"- {path}: retire only the proven fence; do not install a replacement template")
    if report.get("globalEffects"):
        print("Global host configuration changes affect other projects using that host domain.")
    for entry in report.get("manual", []):
        where = f" (working directory: {entry['cwd']})" if entry.get("cwd") else ""
        print(f"  Manual only; inspect {entry['path']} first{where}: {entry['command']}")
    if report.get("reason"):
        print(f"  {report['reason']}")
    if report.get("nextStep"):
        print(f"  {report['nextStep']}")
    if report.get("confirmationId"):
        print(f"  Confirm these targets with --confirm-retirement {report['confirmationId']} and --yes.")
