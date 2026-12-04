"""Read-only coverage for withdrawing launchers after separately approved retirements."""
from __future__ import annotations

import os
import stat
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Collection, Mapping, Sequence

from onboard_contracts import ContractError
from sbtd_migration_files import _canonical, _is_reparse, _lstat, read_file, require_private_directory, snapshot_with_mode
from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE
from sbtd_upgrade_paths import path_contains, paths_overlap, relative_to_directory, same_directory, same_file_entry

INSTALLER_WRITE_CONTRACT = 3

_HOSTS = frozenset({"codex", "omp"})
_HOME_SELECTORS = ("HOME", "USERPROFILE")
_OMP_SOURCE_SELECTORS = frozenset({
    "PI_CONFIG_DIR", "OMP_PROFILE", "PI_PROFILE", "PI_CODING_AGENT_DIR",
    "CLAUDE_CONFIG_DIR", "NODE_ENV", "XDG_DATA_HOME", "PI_CONFIG_FILES",
})
_HINT = "Keep the Skill. Bind each affected domain's completed retirement with --retirement-binding PLAN RECEIPT; explicitly select other known domains for observation."


def live_launchers(target: Path) -> tuple[Path, ...]:
    """Inspect only a directory entry that this operation would recursively remove."""
    try:
        info = target.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return ()
    if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
        raise ContractError("launcher-scope-unproven", "a linked replacement target cannot prove launcher absence")
    if not stat.S_ISDIR(info.st_mode):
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
                if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
                    # An arbitrary link can hide a registered launcher alias, regardless of its name.
                    raise ContractError("launcher-scope-unproven", "a link inside a replacement target cannot prove launcher absence")
                if stat.S_ISDIR(info.st_mode):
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


def require_fixed_omp_agent_directory(environ: Mapping[str, str]) -> None:
    """A relative override can resolve to a different agent in each session."""
    from sbtd_omp_sources import _profile

    override = environ.get("PI_CODING_AGENT_DIR", "")
    if override.strip() and not Path(override).is_absolute() and _profile(environ) is None:
        raise ContractError(
            "launcher-scope-unproven",
            "Select an absolute PI_CODING_AGENT_DIR before retiring or withdrawing an OMP launcher.",
        )


def retirement_source_context(host: str | None, home: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """Project the selected domain's source settings, not its process environment."""
    from sbtd_cleanup_legacy import _domain_paths
    from sbtd_omp_sources import active_omp_paths

    context = {key: value for key in _HOME_SELECTORS if (value := environ.get(key))}
    if any(not Path(value).is_absolute() or "\0" in value for value in context.values()):
        raise ContractError("launcher-scope-unproven", "launcher observation requires absolute account paths")
    for value in context.values():
        _canonical(Path(value))
    if os.name == "posix":
        context.setdefault("HOME", str(home))
    elif not context:
        context["USERPROFILE"] = str(home)
    if host == "codex":
        context["CODEX_HOME"] = str(Path(_domain_paths(host, home, environ)[0]["path"]).parent)
    elif host == "omp":
        require_fixed_omp_agent_directory(environ)
        active = active_omp_paths(home=home, environ=environ)
        context.update({
            key: value for key in ("CLAUDE_CONFIG_DIR", "NODE_ENV", "XDG_DATA_HOME")
            if (value := environ.get(key))
        })
        context["PI_CONFIG_DIR"] = environ.get("PI_CONFIG_DIR") or ".omp"
        profile, config_root = active["profile"], active["config_root"]
        assert isinstance(config_root, Path)
        context["OMP_PROFILE"] = profile if isinstance(profile, str) else ""
        if profile is None and not same_file_entry(active["target"], config_root / "agent" / "mcp.json"):
            context["PI_CODING_AGENT_DIR"] = str(active["agent_dir"])
            if value := environ.get("PI_PROFILE"):
                context["PI_PROFILE"] = value
        if environ.get("PI_CONFIG_FILES"):
            # Only the presence of an uninterpretable overlay is relevant.
            context["PI_CONFIG_FILES"] = "1"
    if any("\0" in value for value in context.values()):
        raise ContractError("launcher-scope-unproven", "the selected launcher context is invalid")
    return context


def launcher_domain_context(scope: Mapping[str, Any], environ: Mapping[str, str]) -> tuple[Path, Mapping[str, str]]:
    """Use a sealed context for receipt scopes; resolve explicit current selections separately."""
    from sbtd_cleanup_legacy import _domain_paths, _home
    from sbtd_omp_sources import _checked_profile, omp_config_root

    host = scope["host"]
    configs = scope["configs"]
    role = f"{host}-mcp"
    primary_name = next((row["path"] for row in configs if row["role"] == role), None)
    if primary_name is None:
        raise ContractError("launcher-scope-unproven", "a selected launcher domain lacks its primary configuration")
    primary = Path(primary_name)
    allowed = set(_HOME_SELECTORS) | ({"CODEX_HOME"} if host == "codex" else _OMP_SOURCE_SELECTORS)
    sealed = scope.get("context")
    if sealed is not None:
        if (
            not isinstance(sealed, dict) or set(sealed) - allowed
            or any(not isinstance(value, str) or "\0" in value for value in sealed.values())
            or not (sealed.get("HOME") or (os.name == "nt" and sealed.get("USERPROFILE")))
            or (host == "codex" and not Path(sealed.get("CODEX_HOME", "")).is_absolute())
            or ("PI_CODING_AGENT_DIR" in sealed and not Path(sealed["PI_CODING_AGENT_DIR"]).is_absolute())
            or any(name in sealed and not Path(sealed[name]).is_absolute() for name in _HOME_SELECTORS)
        ):
            raise ContractError("launcher-scope-unproven", "the sealed launcher account or source context is invalid")
        for name in _HOME_SELECTORS:
            if name in sealed:
                _canonical(Path(sealed[name]))
        context = sealed
        home = _home(context)
    else:
        home = _home(environ)
        context = {key: environ[key] for key in allowed if key in environ}
        if host == "codex":
            context["CODEX_HOME"] = str(primary.parent)
        elif host == "omp":
            # Normalize the selected entry only. An unrelated ambient override
            # cannot displace a physically identified native profile.
            physical = _canonical(primary).resolve()
            config_root = omp_config_root(home, context)
            for candidate in (physical, primary):
                parts = relative_to_directory(candidate, config_root)
                if not parts or parts[-1] != "mcp.json":
                    continue
                parent = tuple(part.casefold() for part in parts[:-1])
                if parent == ("agent",):
                    profile = ""
                elif len(parent) == 3 and parent[0] == "profiles" and parent[2] == "agent":
                    try:
                        profile = _checked_profile(parent[1])
                    except ContractError:
                        continue
                    if not profile:
                        continue
                else:
                    continue
                native = {**context, "OMP_PROFILE": profile, "PI_CODING_AGENT_DIR": ""}
                selected = Path(_domain_paths(host, home, native)[0]["path"])
                if same_file_entry(primary, selected):
                    context = native
                    break
            else:
                if (override := context.get("PI_CODING_AGENT_DIR", "")).strip():
                    override_path = Path(override).expanduser().absolute()
                    if str(override_path) != str(primary.parent) and not same_directory(primary.parent, override_path):
                        raise ContractError("launcher-scope-unproven", "the selected OMP override is not proven")
    expected = _domain_paths(host, home, context)
    if len(configs) != len(expected) or any(
        not any(row["role"] == value["role"] and same_file_entry(Path(row["path"]), Path(value["path"]))
                for row in configs)
        for value in expected
    ):
        raise ContractError("launcher-scope-unproven", "the exact selected launcher domain is not proven")
    return home, context


def _read_pair(pair: Sequence[str], environ: Mapping[str, str]) -> tuple[dict[str, Any], ...]:
    from sbtd_cleanup_legacy import (
        _actionable_graft, _all_candidates, _allowed_graft_paths, _blocked, _bound_cleanup_artifact,
        _bound_reset_selections, _recorded_cleanup_rows, _safe_path,
    )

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
            or not isinstance(payload.get("retirement_context"), dict)
            or selection["host"] not in _HOSTS or selection["retiring_launchers"] or selection.get("replacement_roots")
            or not candidates or candidates != _actionable_graft(view)
            or any(candidate["kind"] != "graft-retire" for candidate in candidates)
            or not {candidate["path"] for candidate in candidates} <= _allowed_graft_paths(selection)
        ):
            raise ContractError("binding-violation", "bind a separately confirmed single-domain retirement-only plan")
        scope = {key: selection[key] for key in ("host", "configs")}
        scope["projects"] = selection.get("observation_roots", selection["projects"])
        scope["context"] = payload["retirement_context"]
        _, context = launcher_domain_context(scope, environ)
        _bound_reset_selections(plan, context, vault)
        if receipt["payload"].get("status") != "cleaned":
            raise ContractError("binding-violation", "bind a completed receipt for the selected retirement plan")
        _recorded_cleanup_rows(plan, receipt, candidates)
        return scope, plan, receipt, plan_ref, receipt_ref
    except (AttributeError, KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError) as error:
        raise ContractError("binding-violation", "the selected retirement pair cannot be inspected safely") from error


def _completed_pair(pair: Sequence[str], environ: Mapping[str, str]) -> dict[str, Any]:
    from sbtd_cleanup_legacy import _completed_cleanup_transitions
    from sbtd_retirement import _watch

    try:
        scope, plan, receipt, plan_ref, receipt_ref = _read_pair(pair, environ)
        receipt_path = Path(receipt_ref["path"])
        completed = _completed_cleanup_transitions(plan, receipt, receipt_path, receipt_path.parent)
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


def _same_scope(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if left["host"] != right["host"] or len(left["configs"]) != len(right["configs"]):
        return False
    return all(
        any(a["role"] == b["role"] and same_file_entry(Path(a["path"]), Path(b["path"])) for b in right["configs"])
        for a in left["configs"]
    )


def bound_retirement_domains(
    pairs: Sequence[Sequence[str]], *, environ: Mapping[str, str],
) -> dict[tuple[str, tuple[tuple[str, str], ...]], dict[str, Any]]:
    """Load only explicitly supplied, independently completed retirement domains."""
    receipts = {}
    for pair in pairs:
        proof = _completed_pair(pair, environ)
        if any(_same_scope(proof, prior) for prior in receipts.values()):
            raise ContractError("binding-violation", "bind one completed retirement pair per exact domain")
        receipts[_scope_key(proof)] = proof
    return receipts


def _observe_domain(
    scope: Mapping[str, Any], environ: Mapping[str, str], *,
    launchers: Sequence[str], replacement_roots: Sequence[str],
    launcher_was_live: bool = False,
) -> tuple[dict[str, Any], set[str], Path]:
    from sbtd_onboard_retirement import _launch_context, _observe_registrations
    from sbtd_retirement import inspect_retirement

    home, context = launcher_domain_context(scope, environ)
    if scope.get("home", str(home)) != str(home):
        raise ContractError("launcher-scope-unproven", "the selected launcher account changed")
    explicit, observed, watched = _observe_registrations(
        scope, home=home, environ=context, replacing_launcher=scope["host"] == "omp" and bool(replacement_roots),
    )
    watched.update(row["path"] for row in explicit)
    watched.update(row["path"] for row in observed)
    report = inspect_retirement(selections={
        "configs": [*explicit, *observed], "retiring_launchers": list(launchers),
        "replacement_roots": list(replacement_roots), **_launch_context(scope["host"], home, context),
    }, launcher_was_live=launcher_was_live)
    return report, watched, home


def _match_domain_pair(domain: Mapping[str, Any], proof: Mapping[str, Any]) -> None:
    retirement = domain["retirement"]
    if (
        _scope_key(proof) != _scope_key(domain) or proof["context"] != domain.get("context")
        or not set(proof["projects"]) <= set(domain["projects"])
        or any(proof[key] != retirement[key] for key in ("plan_ref", "receipt_ref"))
    ):
        raise ContractError("binding-violation", "the approved launcher retirement no longer matches its scope")


def observe_launcher_domain(
    domain: Mapping[str, Any], *, environ: Mapping[str, str],
    launchers: Sequence[str] = (), replacement_roots: Sequence[str] = (),
) -> tuple[dict[str, Any], set[str]]:
    """Observe the sealed domain, including drifted registrations, without write or probe authority."""
    if (retirement := domain.get("retirement")) is not None:
        proof, _, _, plan_ref, receipt_ref = _read_pair(
            [retirement[key]["path"] for key in ("plan_ref", "receipt_ref")], environ,
        )
        _match_domain_pair(domain, {**proof, "plan_ref": plan_ref, "receipt_ref": receipt_ref})
    report, paths, _ = _observe_domain(domain, environ, launchers=launchers, replacement_roots=replacement_roots)
    return report, paths


def _inspect_scope(
    scope: Mapping[str, Any], target: Path, paths: tuple[Path, ...], environ: Mapping[str, str],
    *, allowed_paths: Collection[str] = (), launcher_was_live: bool = False,
) -> tuple[set[str], list[str], str]:
    from sbtd_retirement import _points_at_retiring, _retiring_paths

    launchers = list(map(str, paths))
    report, watched, home = _observe_domain(
        scope, environ, launchers=launchers, replacement_roots=(str(target),), launcher_was_live=launcher_was_live,
    )
    if any(path_contains(Path(name), target) for name in watched):
        raise ContractError("scope-conflict", "the Skill contains a bound host configuration")
    if report["status"] == "blocked":
        raise ContractError("launcher-scope-unproven", "a bound launcher domain cannot be inspected safely")
    retiring = _retiring_paths(launchers)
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
    projects: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Seal exact selected scopes, live launchers, and independently completed receipts."""
    # Windows Path equality folds distinct entries under case-sensitive parents.
    targets = tuple(Path(name) for name in dict.fromkeys(map(str, targets)))
    live = [(target, paths) for target in targets if (paths := live_launchers(target))]
    if not live and not pairs:
        return []
    receipts = bound_retirement_domains(pairs, environ=environ)
    scopes = {
        key: {name: proof[name] for name in ("host", "configs", "context", "projects")}
        for key, proof in receipts.items()
    }
    for scope in selected:
        if scope["host"] not in _HOSTS:
            continue
        # A completed exact pair proves the source context for this selected
        # config; no ambient account/override lookup may precede that match.
        key = next((key for key, prior in scopes.items() if _same_scope(scope, prior)), _scope_key(scope))
        prior = scopes.get(key)
        if key in receipts and scope.get("context") is None:
            active = prior["context"]
        else:
            home, context = launcher_domain_context(scope, environ)
            active = retirement_source_context(scope["host"], home, context)
        if prior is not None and prior["context"] != active:
            raise ContractError("launcher-scope-unproven", "a selected launcher domain has conflicting contexts")
        roots = set(prior["projects"] if prior is not None else ()) | set(scope["projects"])
        scopes[key] = {**(prior if prior is not None else scope), "context": active, "projects": sorted(roots)}
    # A receipt selects project working directories for observation, not writes.
    observed_projects = sorted(set(projects).union(*(scope["projects"] for scope in scopes.values())))
    for scope in scopes.values():
        scope["projects"] = observed_projects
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


def lock_launcher_retirements(
    bindings: Sequence[Mapping[str, Any]], targets: Collection[str], gates: ExitStack,
) -> None:
    """Hold exactly the bound plans' rollback locks for the selected withdrawals."""
    plan_refs = {
        reference["path"]: reference
        for binding in bindings if binding["target"] in targets
        for domain in binding["domains"] if (retirement := domain["retirement"]) is not None
        for reference in (retirement["plan_ref"],)
    }
    if not plan_refs:
        return
    from sbtd_cleanup_legacy import _bound_cleanup_artifact, _cleanup_execution_lock, _require_open_execution, _rollback_key

    keys: set[tuple[str, str]] = set()
    for name, reference in plan_refs.items():
        path = Path(name)
        vault = require_private_directory(path.parent)
        plan, actual = _bound_cleanup_artifact(path, vault, "plan")
        if actual != reference or plan["payload"].get("purpose") != "retirement-reset":
            raise ContractError("binding-violation", "the bound launcher retirement plan changed before locking")
        keys.add((str(vault), _rollback_key(plan)))
    # Rollback uses the reset scope key, which need not equal the plan ID.
    for name, key in sorted(keys):
        vault = Path(name)
        gates.enter_context(_cleanup_execution_lock(vault, key))
        _require_open_execution(vault, key)


def require_launcher_retirements(
    bindings: Sequence[Mapping[str, Any]], *, target: Path, environ: Mapping[str, str],
    after_withdrawal: bool = False,
) -> None:
    """Refresh exact domains, including after verified native custody withdrew the tree."""
    expected = next((row for row in bindings if row["target"] == str(target)), None)
    if after_withdrawal:
        if _lstat(_canonical(target)) is not None:
            raise ContractError("state-conflict", "the withdrawn Skill's public name is occupied")
        if expected is None:
            return
        # Only the cutover holding the verified original may use this branch.
        paths = tuple(Path(row["path"]) for row in expected["launchers"])
    else:
        paths = live_launchers(target)
    if expected is None:
        if paths:
            raise ContractError("launcher-scope-unproven", _HINT)
        return
    if not after_withdrawal and _stamps(paths) != expected["launchers"]:
        raise ContractError("state-conflict", "the selected launcher differs from the confirmed withdrawal")
    for domain in expected["domains"]:
        if (retirement := domain["retirement"]) is not None:
            proof = _completed_pair([retirement[key]["path"] for key in ("plan_ref", "receipt_ref")], environ)
            _match_domain_pair(domain, proof)
            if proof["retired_paths"] != retirement["retired_paths"] or any(
                not any(same_file_entry(Path(path), Path(previous)) for previous in proof["proved"])
                for path in retirement["launchers"]
            ):
                raise ContractError("binding-violation", "the approved launcher retirement no longer matches its scope")
        _inspect_scope(domain, target, paths, environ, launcher_was_live=after_withdrawal)
    if after_withdrawal:
        if _lstat(_canonical(target)) is not None:
            raise ContractError("state-conflict", "the withdrawn Skill's public name is occupied")
    elif _stamps(live_launchers(target)) != expected["launchers"]:
        raise ContractError("state-conflict", "a selected launcher changed before withdrawal")
