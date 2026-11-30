"""Join read-only retirement discovery to ordinary Onboard plan and reset.

Discovery never enumerates accounts. Only a confirmed reset can retire selected
configuration; launcher withdrawal can also use separately completed receipts.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Mapping

from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_launcher_retirement import bind_launcher_retirements, live_launchers, retirement_source_context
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
    report = _inspect_graft(selected, evidence, allow_observer_overlap=True)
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
    if purpose == "reset" and any(
        candidate["role"] != "agents-fence" and path_contains(Path(candidate["path"]), Path(root))
        for candidate in view["candidates"] for root in selections["projects"]
    ):
        raise ContractError("scope-conflict", "a retirement write overlaps a selected project")
    return report, view, paths


def require_reset_launcher_dependencies_clear(target: Path, *, selections, home: Path, environ, bindings=None) -> None:
    """Observe only selected registrations, for one live withdrawal. Not a cross-process CAS."""
    if bindings is not None:
        from sbtd_launcher_retirement import require_launcher_retirements

        require_launcher_retirements(bindings, target=target, environ=environ)
        if any(row["target"] == str(target) for row in bindings):
            return
    from sbtd_cleanup_legacy import _retirement
    launchers = live_launchers(target)

    if not target.is_dir():
        return
    host = selections["host"]
    live_launcher = bool(launchers)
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
        "retiring_launchers": list(map(str, launchers)),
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
        from sbtd_cleanup_legacy import _bound_projects, _domain_paths, _protected_homes, _safe_path
        retirement_only = getattr(args, "retirement_only", False)
        pairs = getattr(args, "retirement_binding", None) or ()
        selected_domains = getattr(args, "retirement_domain", None) or ()
        withdrawing = not retirement_only and (action == "reset" or bool(pairs or selected_domains))

        # A non-reset preflight skips excluded project rules, not host registrations.
        include_rules = action == "reset" or not getattr(args, "skip_project_agents", False)
        platform = (getattr(args, "platform", None) or "").strip().lower().replace("_", "-")
        host = {"codex": "codex", "oh-my-pi": "omp", "omp": "omp"}.get(platform)
        selected_projects = list(dict.fromkeys(
            _safe_path(Path(value.strip()).expanduser())
            for value in (getattr(args, "projects_root", None) or "").split(",") if value.strip()
        )) if host is not None or include_rules or withdrawing else []
        roots = selected_projects if include_rules else []
        vault = _private_path(getattr(args, "retirement_backup_root", None))
        descriptor = _private_path(getattr(args, "retirement_evidence", None))
        if vault is not None:
            require_private_directory(vault)
        if descriptor is not None and (vault is None or not descriptor.is_relative_to(vault)):
            raise ValueError("retirement evidence must be inside the selected private backup root")
        if retirement_only:
            _bound_projects(list(map(str, roots)), vault, _protected_homes(home, environ))
        write_targets = {
            index: op.target.resolve()
            for index, op in enumerate(operations)
            if not op.same_location and not (
                action == "init" and op.kind == "dir"
                and plan_entries[index].get("plannedActionOnInit") == "skipped-already-valid"
            )
        }
        directory_effects = {
            **{operations[index].target: "install" for index in write_targets if operations[index].kind == "dir"},
            **(directory_effects or {}),
        }
        directories = tuple(sorted(directory_effects, key=str))
        if vault is not None and any(
            path_contains(vault, target) or path_contains(target, vault)
            for target in (*directories, *write_targets.values())
        ):
            raise ValueError("retirement backup root overlaps an installation target")
        configs = _domain_paths(host, home, environ)
        live = {str(path) for target in directories for path in live_launchers(target)} if withdrawing else set()
        replaced = sorted(live | {
            str(target / LEGACY_LAUNCHER_RELATIVE)
            for target in directories if action == "reset" and not retirement_only
            and target == skills_root / "sbtd-workflow-onboard"
        })
        selections = {"host": host, "configs": configs, "projects": [str(p) for p in roots],
                      "vault": str(vault) if vault else None, "retiring_launchers": replaced}
        if withdrawing:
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
        launcher_bindings = []
        guidance = None
        if retirement_only and host is None:
            stop, reason = True, "Select one Codex or OMP domain with --platform before retiring it."
        if not stop and withdrawing and (live or pairs):
            try:
                scopes = [
                    {"host": kind, "configs": _domain_paths(kind, home, environ), "projects": [],
                     "context": retirement_source_context(kind, home, environ)}
                    for kind in dict.fromkeys((host, *selected_domains)) if kind is not None
                ]
                launcher_bindings = bind_launcher_retirements(
                    pairs, targets=directories, environ=environ, selected=scopes,
                    allowed_paths={candidate["path"] for candidate in candidates},
                    projects=list(map(str, selected_projects)),
                )
                installation = (*directories, *(target for index, target in write_targets.items() if index not in suppressed))
                for binding in launcher_bindings:
                    for domain in binding["domains"]:
                        protected = list(map(Path, domain["watched"]))
                        if retirement := domain["retirement"]:
                            protected.extend(map(Path, retirement["retired_paths"]))
                            protected.append(Path(retirement["plan_ref"]["path"]).parent)
                        if any(path_contains(target, path) or path_contains(path, target)
                               for target in installation for path in protected):
                            raise ContractError("scope-conflict", "an installation write overlaps a bound retirement domain or vault")
            except ContractError as error:
                stop, reason, guidance = True, error.code, error.message
        plan_id = retirement_id = None
        confirmed_effects = []
        if (candidates or launcher_bindings) and not stop and not (baseline or retirement_only):
            stop, reason = True, "The selected installation baseline is unavailable. Preserve the targets and recheck the package."
        inputs = dict(selections=selections, evidence=evidence, vault=vault, report=report, environ=environ)
        if retirement_only:
            inputs["standalone"] = True
        if (candidates or launcher_bindings) and not stop:
            from onboard import check_skill_replacement_targets

            check_skill_replacement_targets(list(directory_effects))
            for path, effect in sorted(directory_effects.items(), key=lambda item: str(item[0])):
                before = snapshot(path)
                if effect == "install" and before["type"] != "absent":
                    effect = "replace"
                elif effect == "remove" and before["type"] == "absent":
                    effect = "skip-absent"
                confirmed_effects.append({"target": str(path), "effect": effect, "before": before})
            if candidates:
                from sbtd_cleanup_legacy import plan_reset_retirement

                preview_plan = plan_reset_retirement(**inputs)
                if preview_plan["status"] == "blocked":
                    stop, reason = True, "The retirement-only plan is blocked. No reset writes are authorized."
                else:
                    retirement_id = preview_plan["plan_id"]
            if not stop:
                binding = {
                    "retirementPlan": retirement_id,
                    "installation": [row for index, row in enumerate(plan_entries) if index not in suppressed],
                    "directoryInstallation": sorted(map(str, directories)),
                    "extraDirectoryEffects": confirmed_effects, "baseline": baseline,
                }
                if launcher_bindings:
                    binding["launcherRetirements"] = launcher_bindings
                if developer_plan is not None:
                    binding["developerPlan"] = developer_plan
                plan_id = hashlib.sha256(canonical_json_bytes(binding)).hexdigest()
        public = {**report, "blocked": stop, "reason": reason, "globalEffects": render["global_effects"],
                  "targetsToRetire": [str(c["path"]) for c in candidates],
                  "directoryOverlaps": directory_overlaps,
                  "skipTemplateWrites": sorted({str(write_targets[index]) for index in suppressed}),
                  "confirmationId": plan_id}
        if candidates or action == "reset":
            actions = {
                (candidate["path"], entry["role"], entry["entry"]): candidate["action"]
                for candidate in candidates for entry in candidate["entries"]
            } if not stop else {}
            public["items"] = [
                {**item, "action": actions.get((item["path"], item["role"], item["entry"]), "preserve")}
                for item in report["items"]
            ]
        if launcher_bindings:
            public["launcherRetirements"] = launcher_bindings
        if guidance:
            public["nextStep"] = guidance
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


def run_retirement_only(args, *, skills_root: Path, home: Path, environ) -> int:
    """Public single-domain retirement, with no installation or host process."""
    import json

    report, execution, _ = preview(
        args, action="reset", operations=(), plan_entries=(), skills_root=skills_root, home=home, environ=environ,
    )
    payload = {"mode": args.mode, "graftRetirement": report}
    code = 2 if report["blocked"] else 0
    if args.mode == "reset" and not code:
        if not args.yes or report["confirmationId"] is not None or args.confirm_retirement is not None:
            result, code = apply_reset(report, execution, args.confirm_retirement if args.yes else None)
            payload["retirementResult"] = result
        else:
            payload["retirementResult"] = {"status": "nothing-to-clean", "writes": False}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print_report(payload)
        if "retirementResult" in payload:
            print("Retirement: " + json.dumps(payload["retirementResult"], ensure_ascii=False))
    return code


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
        action = (item.get("action") or "preserve") if item["path"] in retiring else "preserve"
        print(f"- {item['path']!r}: {item['entry']!r}: {action} ({status}{detail})")
    for error in report.get("errors", []):
        print(f"- {error['path']!a}: {error['code']}: {error['reason']}")
    for overlap in report.get("directoryOverlaps", []):
        print(f"- {overlap['retirementPath']!r}: overlaps installation directory {overlap['installationTarget']!r}")
    for path in report.get("skipTemplateWrites", []):
        print(f"- {path}: retire only the proven fence; do not install a replacement template")
    for row in report.get("extraDirectoryEffects", []):
        print(f"- {row['target']!r}: {row['effect']} (before: {row['before']['type']})")
    for row in report.get("launcherRetirements", []):
        for launcher in row["launchers"]:
            print(f"- {launcher['path']!r}: withdraw after checking the selected domains")
        for domain in row["domains"]:
            receipt = domain["retirement"]
            scope = ", ".join(repr(config["path"]) for config in domain["configs"])
            state = repr(receipt["receipt_ref"]["path"]) if receipt else "check live registrations"
            print(f"  {domain['host']} ({scope}): {state}")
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
