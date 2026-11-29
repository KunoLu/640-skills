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
from sbtd_migration_files import require_private_directory, snapshot
from sbtd_upgrade_paths import path_contains
from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE


def _private_path(value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute() or path.resolve() != path or not path.exists():
        raise ValueError("retirement inputs must use existing absolute physical paths")
    return path


def _observe_registrations(selections, *, home, environ, replacing_launcher, observation_roots=None):
    from sbtd_upgrade_hosts import _merge_registration_contexts, _registration_observations, _same_file_entry

    host = selections["host"]
    if host not in {"codex", "omp"}:
        return selections["configs"], [], set()
    roots = selections["projects"] if observation_roots is None else observation_roots
    primary = next((Path(row["path"]) for row in selections["configs"]
                    if row["role"] == "omp-mcp"), None)
    configs, paths = _registration_observations(
        host, primary, [Path(root) for root in roots], home=home, environ=environ,
        replacing_launcher=replacing_launcher,
    )
    explicit = [{f"{host}_cwds": roots, **row} for row in selections["configs"]]
    observed = []
    for row in configs:
        for owner in explicit:
            if row["role"] == owner["role"] and _same_file_entry(Path(row["path"]), Path(owner["path"])):
                _merge_registration_contexts(owner, row)
                break
        else:
            observed.append(row)
    return explicit, observed, paths


def _launch_context(host, home, environ):
    from sbtd_cleanup_legacy import _omp_launch_environment

    if host == "codex":
        return {"codex_environ": {
            name: value for name in ("HOME", "USERPROFILE")
            if (value := environ.get(name)) and Path(value).is_absolute() and "\x00" not in value
        }}
    if host == "omp":
        return {"omp_environ": _omp_launch_environment(home, environ)}
    return {}


def _onboard_retirement_view(selections, evidence, *, environ, home=None, purpose="reset", observation_roots=None):
    from sbtd_cleanup_legacy import _home, _inspect_graft, _retirement
    from sbtd_upgrade_hosts import _has_live_launcher

    host = selections["host"]
    if host == "omp" and home is None:
        home = _home(environ)
    context = _launch_context(host, home, environ)
    explicit, configs, paths = _observe_registrations(
        selections, home=home, environ=environ, observation_roots=observation_roots,
        replacing_launcher=(
            host == "omp" and purpose == "reset" and _has_live_launcher(selections["retiring_launchers"])
        ),
    )
    selected = {**selections, "configs": explicit, **context}
    report = _inspect_graft(selected, evidence, allow_observer_overlap=purpose != "reset")
    module = _retirement()
    if not isinstance(report, dict):
        raise ContractError("invalid-document", "retirement discovery did not return an object")
    if configs:
        observation = module.inspect_retirement(
            selections={**selected, "host": None, "configs": configs, "projects": []},
            evidence=[],
        )
        if observation.get("items") or observation.get("errors"):
            report = module.merge_reports([report, observation])
    view = module.render_candidates(report, purpose=purpose)
    if not isinstance(view, dict):
        raise ContractError("invalid-document", "retirement discovery did not return an object")
    return report, view, paths


def require_reset_launcher_dependencies_clear(target: Path, *, selections, home: Path, environ) -> None:
    """Observe only selected registrations, for one live withdrawal. Not a cross-process CAS."""
    from sbtd_cleanup_legacy import _retirement
    from sbtd_upgrade_hosts import _has_live_launcher

    if not target.is_dir():
        return
    host = selections["host"]
    live_launcher = _has_live_launcher([str(target / LEGACY_LAUNCHER_RELATIVE)])
    if host is None:
        if live_launcher:
            raise ContractError("scope-conflict", "select the affected Codex or OMP domain before replacing a live legacy launcher")
        return
    explicit, configs, watched = _observe_registrations(
        selections, home=home, environ=environ, replacing_launcher=host == "omp" and live_launcher,
    )
    watched.update(row["path"] for row in explicit)
    if any(path_contains(Path(name), target) for name in watched):
        raise ContractError("scope-conflict", "the Skill contains a selected host configuration")

    # No evidence or project rules: this read cannot grant new write authority.
    roots = (target,)
    module = _retirement()
    report = module.inspect_retirement(selections={
        "configs": [*explicit, *configs],
        "replacement_roots": [str(target)],
        **_launch_context(host, home, environ),
    })
    if report["status"] == "blocked":
        raise ContractError("scope-conflict", "selected registrations cannot be inspected safely")
    if any(
        item["at_risk"] if item["launcher"] is None else
        module._points_at_retiring(item["launcher"]["path"], set(), replacement_roots=roots)
        for item in report["items"]
    ):
        raise ContractError("launcher-dependency", "a selected registration still depends on a legacy launcher in this Skill; preview reset again")


def preview(
    args, *, action, operations, skills_root: Path, home: Path, environ, plan_entries,
    directory_effects=None, baseline=None, developer_plan=None, menu_target: Path | None = None,
):
    """Return disclosure, execution data, and suppressed operation indexes. No writes."""
    try:
        from sbtd_cleanup_legacy import _domain_paths, _safe_path

        # A non-reset preflight skips excluded project rules, not host registrations.
        include_rules = action == "reset" or not getattr(args, "skip_project_agents", False)
        platform = (getattr(args, "platform", None) or "").strip().lower().replace("_", "-")
        host = {"codex": "codex", "oh-my-pi": "omp", "omp": "omp"}.get(platform)
        selected_projects = list(dict.fromkeys(
            _safe_path(Path(value.strip()).expanduser())
            for value in (getattr(args, "projects_root", None) or "").split(",") if value.strip()
        )) if host is not None or include_rules else []
        roots = selected_projects if include_rules else []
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
        directory_effects = directory_effects or {}
        directory_names = {str(path) for index, path in write_targets.items() if operations[index].kind == "dir"}
        directory_names.update(str(path.resolve()) for path in directory_effects)
        directories = tuple(Path(name) for name in sorted(directory_names))
        if vault is not None and any(
            path_contains(vault, target) or path_contains(target, vault)
            for target in (*directories, *write_targets.values())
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
        if action == "reset":
            selections["replacement_roots"] = sorted(map(str, directories))
        evidence = [{"kind": "descriptor", "path": str(descriptor)}] if descriptor else []
        purpose = action if action in {"reset", "check"} else "plan"
        report, render, observed_paths = _onboard_retirement_view(
            selections, evidence, environ=environ, home=home, purpose=purpose,
            observation_roots=list(map(str, selected_projects)),
        )
        candidates = render["candidates"] if action == "reset" else []
        # A proven project fence is a selective write. Installing a whole
        # template afterwards would destroy both the user's rules and rollback.
        project_rules = [root / "AGENTS.md" for root in roots]
        watched = set(observed_paths) | {str(item["path"]) for item in (*configs, *report["items"])}
        if host == "omp":
            watched.update(str(Path(config["path"]).with_name(".mcp.json")) for config in configs)
        if menu_target is not None:
            watched.add(str(menu_target))
        watched_targets = [Path(name).resolve() for name in watched]
        if menu_target is not None:
            watched_targets.append(menu_target)
        watched_files = watched | {str(path) for path in project_rules if os.path.lexists(path)}
        directory_overlaps = [
            {"installationTarget": str(target), "retirementPath": name}
            for target in directories
            for name in sorted(watched_files)
            if action == "reset" and (
                path_contains(Path(name).resolve(), target)
                or name == str(menu_target) and path_contains(Path(name), target)
            )
        ]
        fences = {
            Path(candidate["path"]).resolve() for candidate in candidates
            if candidate["role"] == "agents-fence"
            and any(Path(candidate["path"]).samefile(rule) for rule in project_rules if rule.is_file())
        }
        # Bind and omit the same operations, even when deduplication kept a
        # global template spelling for a physical project AGENTS.md target.
        suppressed = {
            index for index, target in write_targets.items()
            if operations[index].kind == "file" and target.is_file()
            and any(target.samefile(fence) for fence in fences)
        }
        unsafe_overlap = action == "reset" and (
            bool(directory_overlaps) or any(
                any(path_contains(target, path) for path in watched_targets) and index not in suppressed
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
        plan_id = retirement_id = None
        confirmed_effects = []
        if candidates and not stop and not baseline:
            stop, reason = True, "The selected installation baseline is unavailable. Preserve the targets and recheck the package."
        inputs = dict(selections=selections, evidence=evidence, vault=vault, report=report, environ=environ)
        if candidates and not stop:
            from sbtd_cleanup_legacy import plan_reset_retirement
            from onboard import check_skill_replacement_targets

            check_skill_replacement_targets(list(directory_effects))
            for path, effect in sorted(directory_effects.items(), key=lambda item: str(item[0])):
                before = snapshot(path)
                if effect == "install" and before["type"] != "absent":
                    effect = "replace"
                elif effect == "remove" and before["type"] == "absent":
                    effect = "skip-absent"
                confirmed_effects.append({"target": str(path), "effect": effect, "before": before})

            preview_plan = plan_reset_retirement(**inputs)
            if preview_plan["status"] == "blocked":
                stop, reason = True, "The retirement-only plan is blocked. No reset writes are authorized."
            else:
                retirement_id = preview_plan["plan_id"]
                binding = {
                    "retirementPlan": preview_plan["plan_id"],
                    "installation": [row for index, row in enumerate(plan_entries) if index not in suppressed],
                    "directoryInstallation": sorted(map(str, directories)),
                    "extraDirectoryEffects": confirmed_effects, "baseline": baseline,
                }
                if developer_plan is not None:
                    binding["developerPlan"] = developer_plan
                plan_id = hashlib.sha256(canonical_json_bytes(binding)).hexdigest()
        public = {**report, "blocked": stop, "reason": reason, "globalEffects": render["global_effects"],
                  "targetsToRetire": [str(c["path"]) for c in candidates],
                  "directoryOverlaps": directory_overlaps,
                  "skipTemplateWrites": sorted({str(write_targets[index]) for index in suppressed}),
                  "confirmationId": plan_id}
        if confirmed_effects:
            public["extraDirectoryEffects"] = confirmed_effects
        if stop and not public.get("nextStep"):
            public["nextStep"] = (
                "Keep the original files. Review the selected scope and overlap first; for unproven "
                "retirement provide the matching trusted write receipt in a private vault, then preview again."
            )
        execution = (inputs, retirement_id) if action == "reset" and not stop else None
        return public, execution, suppressed
    except (ContractError, ValueError, OSError, RuntimeError) as error:
        if (action == "init" and not getattr(args, "projects_root", None)
                and isinstance(error, ContractError) and error.code == "toml-reader-unavailable"):
            return {"status": "unverified", "blocked": False, "items": [], "reason": error.code,
                    "nextStep": "Install the declared Python dependencies before inspecting or retiring registrations."}, None, set()
        return {"status": "blocked", "blocked": True, "items": [], "reason": getattr(error, "code", "unsafe-retirement-input"),
                "nextStep": "Preserve existing files; check the selected physical paths and private evidence."}, None, set()


def apply_reset(public, execution, confirmation):
    """Recompute the sealed retirement-only plan before ordinary writes."""
    if public["blocked"] or execution is None or execution[1] is None or confirmation != public["confirmationId"]:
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
    for row in report.get("extraDirectoryEffects", []):
        print(f"- {row['target']!r}: {row['effect']} (before: {row['before']['type']})")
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
