"""Read-only coverage for withdrawing launchers after separately approved retirements."""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any, Collection, Mapping, Sequence

from onboard_contracts import ContractError
from sbtd_migration_files import _canonical, _is_reparse, read_file, require_private_directory, snapshot_with_mode
from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE
from sbtd_upgrade_paths import path_contains, paths_overlap, same_file_entry

_HOSTS = frozenset({"codex", "omp"})
_HINT = "Keep the Skill. Bind each affected domain's completed retirement with --retirement-binding PLAN RECEIPT; explicitly select other known domains for observation."


def live_launchers(target: Path) -> tuple[Path, ...]:
    """Inspect only a directory entry that this operation would recursively remove."""
    try:
        info = target.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return ()
    if (stat.S_ISLNK(info.st_mode) or _is_reparse(info)) and target.name.casefold() == "sbtd-workflow-onboard":
        raise ContractError("launcher-scope-unproven", "a linked Onboard Skill cannot prove launcher absence")
    if not stat.S_ISDIR(info.st_mode) or _is_reparse(info):
        return ()
    name = Path(LEGACY_LAUNCHER_RELATIVE).name.casefold()
    launchers = []
    pending = [target]
    while pending:
        parent = pending.pop()
        with os.scandir(_canonical(parent)) as children:
            for child in children:
                entry = Path(child.path)
                info = child.stat(follow_symlinks=False)
                linked = stat.S_ISLNK(info.st_mode) or _is_reparse(info)
                if linked and child.name.casefold() == "scripts" and parent.name.casefold() == "sbtd-workflow-onboard":
                    raise ContractError("launcher-scope-unproven", "a linked Onboard scripts directory cannot prove launcher absence")
                if stat.S_ISDIR(info.st_mode) and not linked:
                    pending.append(entry)
                elif child.name.casefold() == name:
                    launchers.append(entry)
    return tuple(sorted(launchers, key=str))


def _stamps(launchers: Sequence[Path]) -> list[dict[str, Any]]:
    from sbtd_retirement import _file_identity

    rows = []
    for path in launchers:
        identity = _file_identity(path)
        if identity is None:
            raise ContractError("launcher-scope-unproven", "the selected launcher is not a proven regular file")
        state, mode = snapshot_with_mode(path, expected_type="file")
        if state is None or state["type"] != "file" or _file_identity(path) != identity:
            raise ContractError("state-conflict", "the selected launcher changed during inspection")
        rows.append({"path": str(path), "identity": identity, "state": state, "mode": mode})
    return rows


def _domain_context(scope: Mapping[str, Any], environ: Mapping[str, str]) -> tuple[Path, Mapping[str, str]]:
    from sbtd_cleanup_legacy import _domain_paths, _home
    from sbtd_omp_sources import _checked_profile, omp_config_root

    home = _home(environ)
    host = scope["host"]
    role = f"{host}-mcp"
    primary_name = next((row["path"] for row in scope["configs"] if row["role"] == role), None)
    if primary_name is None:
        raise ContractError("launcher-scope-unproven", "a selected launcher domain lacks its primary configuration")
    primary = Path(primary_name)
    context = dict(environ)
    if host == "codex":
        context["CODEX_HOME"] = str(primary.parent)
    else:
        # A named, explicitly supplied receipt can select a different profile
        # under the same bounded root. Never list or search profile directories.
        config_root = omp_config_root(home, environ)
        if primary.is_relative_to(config_root):
            parts = primary.relative_to(config_root).parts
            profile = "" if parts == ("agent", "mcp.json") else (
                _checked_profile(parts[1])
                if len(parts) == 4 and parts[0] == "profiles" and parts[2:] == ("agent", "mcp.json") else None
            )
            if profile is not None:
                context["OMP_PROFILE"] = profile
                context.pop("PI_CODING_AGENT_DIR", None)
    expected = _domain_paths(host, home, context)
    configs = scope["configs"]
    if len(configs) != len(expected) or any(
        not any(row["role"] == value["role"] and same_file_entry(Path(row["path"]), Path(value["path"]))
                for row in configs)
        for value in expected
    ):
        raise ContractError("launcher-scope-unproven", "the exact selected launcher domain is not proven")
    return home, context


def _completed_pair(pair: Sequence[str], environ: Mapping[str, str]) -> dict[str, Any]:
    from sbtd_cleanup_legacy import (
        _actionable_graft, _all_candidates, _allowed_graft_paths, _blocked, _bound_cleanup_artifact,
        _bound_reset_selections, _completed_cleanup_transitions, _safe_path,
    )
    from sbtd_retirement import _watch

    try:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 or any(not isinstance(p, str) for p in pair):
            raise ContractError("binding-violation", "supply an exact retirement plan and receipt pair")
        plan_path, receipt_path = map(Path, pair)
        vault = require_private_directory(_safe_path(plan_path.parent))
        if str(plan_path) != pair[0] or str(receipt_path) != pair[1] or receipt_path.parent != vault:
            raise ContractError("private-scope", "retirement pairs must use canonical paths in one private vault")
        plan, plan_ref = _bound_cleanup_artifact(plan_path, vault, "plan")
        receipt, receipt_ref = _bound_cleanup_artifact(receipt_path, vault, "receipt")
        payload = plan["payload"]
        selection = payload["selections"]
        view = payload["graftRetirement"]["view"]
        candidates = _all_candidates(plan)
        if (
            payload["purpose"] != "retirement-reset" or payload["backup_root"] != str(vault)
            or payload["projects"] or payload.get("stop") or _blocked(payload)
            or view["purpose"] != "reset" or view["stop"] is not False
            or not isinstance(payload.get("retirement_home"), str)
            or selection["host"] not in _HOSTS or selection["retiring_launchers"] or selection.get("replacement_roots")
            or not candidates or candidates != _actionable_graft(view)
            or any(candidate["kind"] != "graft-retire" for candidate in candidates)
            or not {candidate["path"] for candidate in candidates} <= _allowed_graft_paths(selection)
        ):
            raise ContractError("binding-violation", "bind a separately confirmed single-domain retirement-only plan")
        scope = {key: selection[key] for key in ("host", "configs", "projects")}
        _, context = _domain_context(scope, environ)
        _bound_reset_selections(plan, context, vault)
        completed = _completed_cleanup_transitions(plan, receipt, receipt_path, vault)
        config_roles = {row["path"]: row["role"] for row in scope["configs"]}
        proved = set()
        for target, transition in completed["transitions"].items():
            if (role := config_roles.get(target)) is None:
                continue
            candidate, row = transition["candidate"], transition["row"]
            backup = row["backup_ref"]
            entries = {entry["entry"] for entry in candidate["entries"]}
            recognized, _ = _watch(read_file(Path(backup["path"]), backup["state"]), role, set())
            proved.update(launcher for entry, launcher in recognized if entry in entries)
        if not proved:
            raise ContractError("binding-violation", "the receipt does not retire a proven launcher registration")
        return {**scope, "plan_ref": plan_ref, "receipt_ref": receipt_ref, "proved": sorted(proved),
                "retired_paths": sorted(completed["transitions"])}
    except (AttributeError, KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError) as error:
        raise ContractError("binding-violation", "the selected retirement pair cannot be inspected safely") from error


def _scope_key(scope: Mapping[str, Any]) -> tuple[str, tuple[tuple[str, str], ...]]:
    return scope["host"], tuple(sorted((row["role"], row["path"]) for row in scope["configs"]))


def _inspect_scope(
    scope: Mapping[str, Any], target: Path, paths: tuple[Path, ...], environ: Mapping[str, str],
    *, allowed_paths: Collection[str] = (),
) -> tuple[set[str], list[str], str]:
    from sbtd_onboard_retirement import _launch_context, _observe_registrations
    from sbtd_retirement import _points_at_retiring, _retiring_paths, inspect_retirement

    home, context = _domain_context(scope, environ)
    if scope.get("home", str(home)) != str(home):
        raise ContractError("launcher-scope-unproven", "the selected launcher account changed")
    explicit, observed, watched = _observe_registrations(
        scope, home=home, environ=context, replacing_launcher=scope["host"] == "omp",
    )
    watched.update(row["path"] for row in explicit)
    if any(path_contains(Path(name), target) for name in watched):
        raise ContractError("scope-conflict", "the Skill contains a bound host configuration")
    report = inspect_retirement(selections={
        "configs": [*explicit, *observed], "retiring_launchers": list(map(str, paths)),
        "replacement_roots": [str(target)], **_launch_context(scope["host"], home, context),
    })
    if report["status"] == "blocked":
        raise ContractError("launcher-scope-unproven", "a bound launcher domain cannot be inspected safely")
    retiring = _retiring_paths(list(map(str, paths)))
    inline: set[str] = set()
    for item in report["items"]:
        launcher = item["launcher"]
        if launcher is None:
            if item["at_risk"]:
                raise ContractError("launcher-scope-unproven", _HINT)
        elif _points_at_retiring(launcher["path"], retiring, replacement_roots=(target,)):
            if item["path"] not in allowed_paths or not item["recognized"]:
                raise ContractError("launcher-dependency", _HINT)
            inline.add(item["path"])
    return inline, sorted(watched), str(home)


def bind_launcher_retirements(
    pairs: Sequence[Sequence[str]], *, targets: Sequence[Path], environ: Mapping[str, str],
    selected: Sequence[Mapping[str, Any]] = (), allowed_paths: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Seal exact selected scopes, live launchers, and independently completed receipts."""
    targets = tuple(dict.fromkeys(targets))
    live = [(target, paths) for target in targets if (paths := live_launchers(target))]
    if not live and not pairs:
        return []
    scopes = {_scope_key(scope): dict(scope) for scope in selected if scope["host"] in _HOSTS}
    receipts = {}
    for pair in pairs:
        proof = _completed_pair(pair, environ)
        key = _scope_key(proof)
        if key in receipts:
            raise ContractError("binding-violation", "bind one completed retirement pair per exact domain")
        receipts[key] = proof
        if key not in scopes:
            scopes[key] = {key: proof[key] for key in ("host", "configs", "projects")}
        else:
            scopes[key]["projects"] = sorted(set(scopes[key]["projects"]) | set(proof["projects"]))
    # Either released onboarding writer could have used any selected Skills tree.
    # Neither an installation location nor an omitted host is negative evidence.
    if not _HOSTS <= {scope["host"] for scope in scopes.values()}:
        raise ContractError("launcher-scope-unproven", _HINT)
    result = []
    used = set()
    for target, paths in sorted(live, key=lambda item: str(item[0])):
        stamps = _stamps(paths)
        domains = []
        inline_domains = set()
        proved_count = 0
        for key, scope in sorted(scopes.items()):
            proof = receipts.get(key)
            bound = None
            if proof is not None:
                matches = [str(path) for path in paths if any(
                    same_file_entry(path, Path(previous)) for previous in proof["proved"]
                )]
                if matches:
                    used.add(key)
                    proved_count += 1
                    vault = Path(proof["plan_ref"]["path"]).parent
                    if paths_overlap(vault, target) or any(
                        path_contains(Path(name), target) for name in proof["retired_paths"]
                    ):
                        raise ContractError("scope-conflict", "the Skill contains its retirement evidence or target")
                    bound = {name: proof[name] for name in ("plan_ref", "receipt_ref", "retired_paths")}
                    bound["launchers"] = matches
            inline, watched, home = _inspect_scope(
                scope, target, paths, environ, allowed_paths=allowed_paths if bound is None else (),
            )
            if any(row["path"] in inline for row in scope["configs"]):
                inline_domains.add(key)
            domains.append({**scope, "retirement": bound, "watched": watched, "home": home})
        if len(inline_domains) > 1 or inline_domains and proved_count:
            raise ContractError("launcher-dependency", _HINT)
        if _stamps(paths) != stamps:
            raise ContractError("state-conflict", "a selected launcher changed during scope inspection")
        result.append({"target": str(target), "launchers": stamps, "domains": domains})
    if used != receipts.keys():
        raise ContractError("binding-violation", "a supplied retirement pair does not prove the selected launcher")
    return result


def require_launcher_retirements(
    bindings: Sequence[Mapping[str, Any]], *, target: Path, environ: Mapping[str, str],
) -> None:
    """Recheck the exact covered launcher and live scopes at actual withdrawal."""
    expected = next((row for row in bindings if row["target"] == str(target)), None)
    paths = live_launchers(target)
    if expected is None:
        if paths:
            raise ContractError("launcher-scope-unproven", _HINT)
        return
    if _stamps(paths) != expected["launchers"]:
        raise ContractError("state-conflict", "the selected launcher differs from the confirmed withdrawal")
    for domain in expected["domains"]:
        if (retirement := domain["retirement"]) is not None:
            proof = _completed_pair([retirement[key]["path"] for key in ("plan_ref", "receipt_ref")], environ)
            if _scope_key(proof) != _scope_key(domain) or any(
                proof[key] != retirement[key] for key in ("plan_ref", "receipt_ref", "retired_paths")
            ) or any(not any(same_file_entry(Path(path), Path(previous)) for previous in proof["proved"])
                     for path in retirement["launchers"]):
                raise ContractError("binding-violation", "the approved launcher retirement no longer matches its scope")
        _inspect_scope(domain, target, paths, environ)
    if _stamps(live_launchers(target)) != expected["launchers"]:
        raise ContractError("state-conflict", "a selected launcher changed before withdrawal")
