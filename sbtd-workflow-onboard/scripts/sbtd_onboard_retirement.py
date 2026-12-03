"""Join read-only retirement discovery to ordinary Onboard plan and reset.

Discovery never enumerates accounts. Only a confirmed reset can retire selected
configuration; launcher withdrawal can also use separately completed receipts.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import functools
import hashlib
import os
import stat
import sys
from pathlib import Path
from typing import Any, Mapping

from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_launcher_retirement import (
    bind_launcher_retirements, live_launchers, require_fixed_omp_agent_directory, retirement_source_context,
)
from sbtd_migration_files import (
    _canonical, _entry_at, _hash_stream, _is_reparse, _lstat, _open_observed_at,
    _require_same_observation, _scan_directory, _search_directory_flags, _tree_entries, read_file,
    require_private_directory,
)
from sbtd_upgrade_paths import path_contains, paths_overlap
from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE

def _skill_seal(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()

@functools.cache
def _darwin_acl_reader():
    native = ctypes.CDLL(None, use_errno=True)
    get_acl, to_text, free = native.acl_get_fd, native.acl_to_text, native.acl_free
    get_acl.argtypes, get_acl.restype = [ctypes.c_int], ctypes.c_void_p
    to_text.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ssize_t)]
    to_text.restype = ctypes.c_void_p
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_int
    return get_acl, to_text, free


def _posix_acl_stamp(fd: int) -> str | list[str] | None:
    if sys.platform == "darwin":
        get_acl, to_text, free = _darwin_acl_reader()
        ctypes.set_errno(0)
        acl = get_acl(fd)
        if not acl:
            if ctypes.get_errno() == errno.ENOENT:
                return None
            raise ContractError("permissions-unproven", "the selected Skill's ACL cannot be inspected")
        try:
            count = ctypes.c_ssize_t()
            text = to_text(acl, ctypes.byref(count))
            try:
                if not text or count.value < 0:
                    raise ContractError("permissions-unproven", "the selected Skill's ACL cannot be encoded")
                return hashlib.sha256(ctypes.string_at(text, count.value)).hexdigest()
            finally:
                if text:
                    free(text)
        finally:
            free(acl)
    if sys.platform.startswith("linux"):
        result = []
        for name in ("system.posix_acl_access", "system.posix_acl_default"):
            try:
                result.append(hashlib.sha256(os.getxattr(fd, name)).hexdigest())
            except OSError as error:
                if error.errno not in {errno.ENODATA, errno.ENOTSUP}:
                    raise
                result.append("")
        return result
    raise ContractError("permissions-unproven", "cannot bind the selected Skill's native access metadata")


def _posix_skill_observation(path: Path, before: os.stat_result) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    security: dict[str, list[Any]] = {}

    def record(fd: int, relative: str, info: os.stat_result) -> None:
        security[relative] = [
            info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid, info.st_ctime_ns,
            getattr(info, "st_flags", 0), _posix_acl_stamp(fd),
        ]

    with contextlib.ExitStack() as stack:
        parent = os.open(path.anchor, _search_directory_flags())
        stack.callback(os.close, parent)
        for name in path.parts[1:-1]:
            info = _entry_at(parent, name)
            if info is None or not stat.S_ISDIR(info.st_mode):
                raise ContractError("state-conflict", "the selected Skill parent changed")
            parent = stack.enter_context(_open_observed_at(parent, name, info, ancestor=True))
        with _open_observed_at(parent, path.name, before) as fd:
            record(fd, ".", before)
            if stat.S_ISDIR(before.st_mode):
                checksum, _ = _scan_directory(fd, member=record)
                kind = "directory"
            else:
                with os.fdopen(fd, "rb", closefd=False) as handle:
                    checksum = _hash_stream(handle)
                kind = "file"
    return {"type": kind, "checksum": checksum}, security


def _windows_skill_observation(path: Path, before: os.stat_result) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    import sbtd_retirement_permissions as win

    directory = stat.S_ISDIR(before.st_mode)
    members = [(".", "directory" if directory else "file", path)]
    if directory:
        members.extend(_tree_entries(path))

    def observe(member: Path, kind: str, info: os.stat_result, *, read_bytes: bool) -> tuple[list[Any], str | None]:
        with win._file(member, win._READ_DATA if read_bytes else 0, directory=kind == "directory") as (handle, fd):
            _require_same_observation(info, os.fstat(fd), identity_only=True)
            basic = win._basic_information(handle)
            # Reset observes directories as well as files. Attributes are bound
            # separately; this is a canonical descriptor, not a file replay record.
            observed = [
                win._file_identity(handle), basic.ChangeTime, basic.Attributes,
                hashlib.sha256(win._read_handle(handle)).hexdigest(),
            ]
            checksum = None
            if read_bytes:
                with os.fdopen(fd, "rb", closefd=False) as source:
                    checksum = _hash_stream(source)
            return observed, checksum

    security = {}
    entries = []
    for relative, kind, member in members:
        info = before if relative == "." else member.lstat()
        value, checksum = observe(member, kind, info, read_bytes=kind == "file")
        security[relative] = value
        if relative != ".":
            entries.append({"path": relative, "type": kind, "checksum": checksum})
    for relative, kind, member in members:
        info = before if relative == "." else member.lstat()
        value, _ = observe(member, kind, info, read_bytes=False)
        if value != security[relative]:
            raise ContractError("state-conflict", "a selected Skill changed during access inspection")
    if directory and _tree_entries(path) != members[1:]:
        raise ContractError("state-conflict", "a selected Skill's membership changed during access inspection")
    state = {"type": "directory", "checksum": _skill_seal(entries)} if directory else {"type": "file", "checksum": checksum}
    return state, security


def confirmed_skill_state(path: Path) -> tuple[dict[str, Any], str | None]:
    """Observe native identity and access, without claiming backup or replay eligibility."""
    path = _canonical(path)
    before = _lstat(path)
    if before is None:
        return {"type": "absent", "checksum": None}, None
    if not before.st_ino or _is_reparse(before) or not (stat.S_ISDIR(before.st_mode) or stat.S_ISREG(before.st_mode)):
        raise ContractError("state-conflict", "a selected Skill has no verifiable regular identity")
    state, security = (
        _windows_skill_observation(path, before) if os.name == "nt" else _posix_skill_observation(path, before)
    )
    _require_same_observation(before, _lstat(_canonical(path)))
    return state, _skill_seal(security)


def project_agents_fenced(path: Path) -> bool:
    """Read a selected rules name without following links or claiming ownership."""
    from sbtd_retirement import has_legacy_fence

    path = _canonical(path)
    before = _lstat(path)
    if before is None:
        return False
    if not stat.S_ISREG(before.st_mode):
        raise ContractError("unsafe-path", "the selected project rules are not a regular file")
    raw = read_file(path)
    _require_same_observation(before, _lstat(_canonical(path)))
    return has_legacy_fence(raw)


def bound_project_rules(bindings) -> tuple[Path, ...]:
    roots = dict.fromkeys(
        root for binding in bindings for domain in binding["domains"] for root in domain["projects"]
    )
    return tuple(Path(root) / "AGENTS.md" for root in roots)


def _private_path(value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute() or path.resolve() != path or not path.exists():
        raise ValueError("retirement inputs must use existing absolute physical paths")
    return path


def _observe_registrations(
    selections, *, home, environ, replacing_launcher, observation_roots=None,
    mutating_directories=False, allow_unknown_omp_settings=False,
):
    from sbtd_upgrade_hosts import _merge_registration_contexts, _registration_observations, _same_file_entry

    host = selections["host"]
    if host not in {"codex", "omp"}:
        return selections["configs"], [], set()
    roots = observation_roots
    if roots is None:
        roots = selections.get("observation_roots", selections["projects"])
    if host == "omp" and roots and mutating_directories and not replacing_launcher:
        # The primary is resolved here, not at each selected session root.
        require_fixed_omp_agent_directory(environ)
    primary = next((Path(row["path"]) for row in selections["configs"]
                    if row["role"] == "omp-mcp"), None)
    configs, paths = _registration_observations(
        host, primary, [Path(root) for root in roots], home=home, environ=environ,
        replacing_launcher=replacing_launcher,
        allow_unknown_omp_settings=allow_unknown_omp_settings,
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


def _observation_domain_paths(domains, *, projects, home, environ) -> set[str]:
    from sbtd_cleanup_legacy import _domain_paths

    watched: set[str] = set()
    for host in dict.fromkeys(domains):
        configs = _domain_paths(host, home, environ)
        _, _, paths = _observe_registrations(
            {"host": host, "configs": configs, "projects": projects},
            home=home, environ=environ, replacing_launcher=False, mutating_directories=True,
        )
        watched.update(paths)
        watched.update(row["path"] for row in configs)
        if host == "omp":
            watched.update(str(Path(row["path"]).with_name(".mcp.json")) for row in configs)
    return watched


def require_reset_observation_domains_clear(
    target: Path, *, domains, selections, home: Path, environ,
) -> None:
    """Recheck explicit observation against a reset write, without retirement authority."""
    watched = _observation_domain_paths(
        domains, projects=selections.get("observation_roots", selections["projects"]),
        home=home, environ=environ,
    )
    physical = target.resolve()
    for name in watched:
        path = Path(name)
        if paths_overlap(target, path) or paths_overlap(physical, path.resolve()):
            raise ContractError("scope-conflict", "a reset write overlaps an explicitly selected host configuration")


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


def _onboard_retirement_view(
    selections, evidence, *, environ, home=None, purpose="reset", observation_roots=None,
    allow_unavailable_toml=False,
):
    from sbtd_cleanup_legacy import _home, _inspect_graft, _retirement
    from sbtd_upgrade_hosts import _has_live_launcher

    host = selections["host"]
    if host == "omp" and home is None:
        home = _home(environ)
    context = _launch_context(host, home, environ)
    explicit, configs, paths = _observe_registrations(
        selections, home=home, environ=environ, observation_roots=observation_roots,
        # A missing launcher does not make evidence-backed retirement safe from dynamic sources.
        replacing_launcher=(
            host == "omp" and purpose == "reset"
            and (bool(evidence) or _has_live_launcher(selections["retiring_launchers"]))
        ),
        mutating_directories=purpose == "reset" and bool(selections.get("replacement_roots")),
    )
    selected = {**selections, "configs": explicit, **context}
    selected.pop("observation_roots", None)  # Inspection's projects remain the writable fence scope.
    if purpose != "cleanup":
        roots = []
        for root in selected["projects"]:
            rules = Path(root) / "AGENTS.md"
            try:
                info = rules.lstat()
                if stat.S_ISREG(info.st_mode) and info.st_nlink > 1 and not project_agents_fenced(rules):
                    continue  # Ordinary replacement detaches this name; it is not a retirement candidate.
            except (ContractError, OSError):
                pass  # Let the regular inspection report unsafe files.
            roots.append(root)
        selected["projects"] = roots
    observation_options = {"allow_unavailable_toml": True} if allow_unavailable_toml else {}
    report = _inspect_graft(selected, evidence, allow_observer_overlap=True, **observation_options)
    module = _retirement()
    if not isinstance(report, dict):
        raise ContractError("invalid-document", "retirement discovery did not return an object")
    if configs:
        observation = module.inspect_retirement(
            selections={**selected, "host": None, "configs": configs, "projects": []},
            evidence=[], **observation_options,
        )
        if observation.get("items") or observation.get("errors") or observation.get("unverifiedConfigs"):
            report = module.merge_reports([report, observation])
    view = module.render_candidates(report, purpose=purpose)
    if not isinstance(view, dict):
        raise ContractError("invalid-document", "retirement discovery did not return an object")
    if purpose == "reset" and any(
        candidate["role"] != "agents-fence" and path_contains(Path(candidate["path"]), Path(root))
        for candidate in view["candidates"] for root in selections.get("observation_roots", selections["projects"])
    ):
        raise ContractError("scope-conflict", "a retirement write overlaps a selected project")
    return report, view, paths


def require_reset_launcher_dependencies_clear(
    target: Path, *, selections, home: Path, environ, bindings=None, ordinary_skill_links=None,
) -> None:
    """Observe only selected registrations, for one live withdrawal. Not a cross-process CAS."""
    link = (ordinary_skill_links or {}).get(str(target))
    if link is not None:
        _require_same_observation(link, _lstat(_canonical(target.parent) / target.name))
    elif bindings is not None:
        from sbtd_launcher_retirement import require_launcher_retirements

        require_launcher_retirements(bindings, target=target, environ=environ)
        if any(row["target"] == str(target) for row in bindings):
            return
    from sbtd_cleanup_legacy import _retirement
    launchers = () if link is not None else live_launchers(target)
    if link is None and not target.is_dir():
        return
    host = selections["host"]
    live_launcher = bool(launchers)
    if host is None:
        if live_launcher:
            raise ContractError("scope-conflict", "select the affected Codex or OMP domain before replacing a live legacy launcher")
        return
    explicit, configs, watched = _observe_registrations(
        selections, home=home, environ=environ, replacing_launcher=host == "omp" and live_launcher,
        mutating_directories=link is None,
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
    if link is not None:
        _require_same_observation(link, _lstat(_canonical(target.parent) / target.name))


def _rootless_codex_check_configs(home: Path, environ: Mapping[str, str]):
    """Observe only physical names; disclose rather than traverse a linked config."""
    from sbtd_retirement import _walk

    override = environ.get("CODEX_HOME")
    domain = Path(override).expanduser().absolute() if override else home / ".codex"
    configs = []
    unverified = []
    for role, filename in (("codex-mcp", "config.toml"), ("codex-hooks", "hooks.json")):
        path = domain / filename
        if _walk(path) == "unsafe":
            unverified.append({
                "path": str(path), "code": "linked-codex-config",
                "reason": "The linked configuration was not read; use a physical path for retirement.",
            })
        else:
            configs.append({"role": role, "path": str(path)})
    return configs, unverified


def _physical_project_roots(args) -> list[Path]:
    from sbtd_cleanup_legacy import _safe_path

    # Validate every spelling, then keep case-distinct Windows paths for
    # physical overlap checks.
    roots = {}
    for value in (getattr(args, "projects_root", None) or "").split(","):
        if value := value.strip():
            root = _safe_path(Path(value).expanduser())
            roots[str(root)] = root
    return list(roots.values())


def preview(
    args, *, action, operations, skills_root: Path, home: Path, environ, plan_entries,
    directory_effects=None, baseline=None, developer_plan=None, menu_target: Path | None = None,
):
    """Return disclosure, execution data, and suppressed operation indexes. No writes."""
    try:
        from sbtd_cleanup_legacy import _bound_projects, _domain_paths, _protected_homes
        retirement_only = getattr(args, "retirement_only", False)
        pairs = getattr(args, "retirement_binding", None) or ()
        selected_domains = getattr(args, "retirement_domain", None) or ()
        withdrawing = not retirement_only and (action == "reset" or bool(pairs or selected_domains))

        # Excluding a template does not exclude the project's registrations.
        include_rules = not getattr(args, "skip_project_agents", False)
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
        ordinary_skill_links = {}
        if action == "reset" and not (
            retirement_only or pairs or selected_domains or vault or getattr(args, "confirm_retirement", None)
        ):
            for index in write_targets:
                op = operations[index]
                if op.kind != "dir" or op.target.name.casefold() == "sbtd-workflow-onboard":
                    continue
                info = _lstat(_canonical(op.target.parent) / op.target.name)
                if info is not None and info.st_ino and stat.S_ISLNK(info.st_mode):
                    ordinary_skill_links[str(op.target)] = info
        live = {
            str(path) for target in directories if str(target) not in ordinary_skill_links
            for path in live_launchers(target)
        } if withdrawing else set()
        if live and ordinary_skill_links:
            raise ContractError("launcher-scope-unproven", "a linked Skill is not eligible for a combined launcher withdrawal")
        physical_projects = bool(retirement_only or pairs or selected_domains or live or getattr(args, "confirm_retirement", None))
        selected_projects = []
        if host is not None or include_rules or withdrawing:
            if physical_projects:
                selected_projects = _physical_project_roots(args)
            else:
                from onboard import resolve_project_roots

                selected_projects = resolve_project_roots(args)
        roots = selected_projects if include_rules else []
        if retirement_only:
            _bound_projects(list(map(str, selected_projects)), vault, _protected_homes(home, environ))
        linked_configs = []
        # An unbound rootless init has the same read-only discovery scope as check.
        if host == "codex" and action in {"check", "init"} and not (
            selected_projects or vault or descriptor or physical_projects or menu_target is not None
        ):
            configs, linked_configs = _rootless_codex_check_configs(home, environ)
            if not linked_configs:
                configs = _domain_paths(host, home, environ)
            elif action == "init":
                for item in linked_configs:
                    path = Path(item["path"])
                    physical = path.resolve()
                    if any(
                        path_contains(path, target) or path_contains(physical, target)
                        for target in (*directories, *write_targets.values())
                    ):
                        raise ContractError("scope-conflict", "ordinary installation overlaps an unverified Codex configuration")
        else:
            configs = _domain_paths(host, home, environ)
        replaced = sorted(live | {
            str(target / LEGACY_LAUNCHER_RELATIVE)
            for target in directories if action == "reset" and not retirement_only
            and target == skills_root / "sbtd-workflow-onboard"
        })
        selections = {"host": host, "configs": configs, "projects": [str(p) for p in roots],
                      "vault": str(vault) if vault else None, "retiring_launchers": replaced}
        if action == "reset" and not include_rules and selected_projects:
            selections["observation_roots"] = list(map(str, selected_projects))
        if withdrawing:
            selections["replacement_roots"] = sorted(map(str, directories))
        evidence = [{"kind": "descriptor", "path": str(descriptor)}] if descriptor else []
        purpose = action if action in {"reset", "check"} else "plan"
        report, render, observed_paths = _onboard_retirement_view(
            selections, evidence, environ=environ, home=home, purpose=purpose,
            observation_roots=list(map(str, selected_projects)),
            allow_unavailable_toml=action in {"check", "init"} and not withdrawing and not evidence,
        )
        candidates = render["candidates"] if action == "reset" else []
        if candidates and not physical_projects and _physical_project_roots(args) != selected_projects:
            raise ContractError("scope-conflict", "the selected retirement projects changed during preview")
        # A proven project fence is a selective write. Installing a whole
        # template afterwards would destroy both the user's rules and rollback.
        project_rules = [root / "AGENTS.md" for root in selected_projects]
        watched = set(observed_paths) | {str(item["path"]) for item in (*configs, *report["items"])}
        if host == "omp":
            watched.update(str(Path(config["path"]).with_name(".mcp.json")) for config in configs)
        if action == "reset" and selected_domains:
            # These paths only veto installation; they are not retirement candidates.
            watched.update(_observation_domain_paths(
                selected_domains, projects=list(map(str, selected_projects)), home=home, environ=environ,
            ))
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
                path_contains(Path(name), target) or path_contains(Path(name).resolve(), target)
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
                from onboard import _ResetSkillStateChanged, _preflight_project_agents

                try:
                    _preflight_project_agents(
                        [operations[index] for index in write_targets if index not in suppressed],
                        bound_project_rules(launcher_bindings),
                    )
                except _ResetSkillStateChanged as error:
                    raise ContractError("scope-conflict", "a rules write overlaps a protected bound project") from error
                # Protect complete project roots from replacement, not ordinary
                # requested file writes within a selected project.
                if any(
                    path_contains(Path(root), target)
                    for binding in launcher_bindings for domain in binding["domains"]
                    for root in domain["projects"] for target in directories
                ):
                    raise ContractError("scope-conflict", "a Skill replacement contains a bound retirement project")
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
                before, identity_permissions = confirmed_skill_state(path)
                if effect == "install" and before["type"] != "absent":
                    effect = "replace"
                elif effect == "remove" and before["type"] == "absent":
                    effect = "skip-absent"
                confirmed_effects.append({
                    "target": str(path), "effect": effect, "before": before, "identityPermissions": identity_permissions,
                })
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
        if linked_configs:
            public["unverifiedConfigs"] = [*linked_configs, *report.get("unverifiedConfigs", [])]
        if report.get("unverifiedConfigs") and not stop:
            public.update(
                status="unverified", reason="toml-reader-unavailable",
                nextStep="Install the declared Python dependencies before inspecting or retiring registrations.",
            )
        elif linked_configs and not stop:
            public.update(status="unverified", reason="linked-codex-config")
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
        if ordinary_skill_links:
            inputs["ordinary_skill_links"] = ordinary_skill_links
        execution = (inputs, retirement_id) if action == "reset" and not stop else None
        return public, execution, suppressed
    except (ContractError, ValueError, OSError, RuntimeError) as error:
        return {"status": "blocked", "blocked": True, "items": [], "reason": getattr(error, "code", "unsafe-retirement-input"),
                "nextStep": "Preserve existing files; check the selected physical paths and private evidence."}, None, set()


def apply_reset(public, execution, confirmation, *, withdrawal_locks: contextlib.ExitStack | None = None):
    """Recompute the sealed retirement plan and retain its lock for combined reset."""
    if public["blocked"] or execution is None or execution[1] is None or confirmation != public["confirmationId"]:
        return {"status": "blocked", "writes": False,
                "reason": "Supply the exact displayed --confirm-retirement with --yes."}, 2
    from sbtd_cleanup_legacy import plan_reset_retirement

    inputs, retirement_id = execution
    try:
        result = plan_reset_retirement(**inputs, confirm=retirement_id, withdrawal_locks=withdrawal_locks)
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
    for error in (*report.get("errors", []), *report.get("unverifiedConfigs", [])):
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
