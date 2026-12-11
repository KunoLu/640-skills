"""Confirmed, project-scoped legacy cleanup with private plans and backups.

These documents have their own schema version; they are not migration contract
objects. A digest binds the displayed plan, never substitutes for scope/identity
validation. Plan writes only its private evidence, not cleanup targets.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn

import onboard_contracts as contracts
from sbtd_cleanup_targets import (
    RETIRED_SKILL_NAMES,
    _codex_home,
    _gitnexus_launch_args,
    _gitnexus_names,
    _home as _legacy_cleanup_home,
    _legacy_server_table,
    detect_mcp_targets,
    detect_project_targets,
    detect_skill_targets,
    legacy_mcp_locations,
    remove_json_server_key,
    remove_marker_blocks,
    remove_toml_server_table,
    strict_json_object,
)
from sbtd_launcher_retirement import require_fixed_omp_agent_directory
from sbtd_migration_files import (
    _DarwinCutoverObservation,
    _canonical,
    _is_reparse,
    _lstat,
    _posix_tree_permissions,
    _require_same_observation,
    _preflight_posix_tree_permissions,
    _require_plain_linux_file_acl,
    _require_private_darwin_parents,
    _restore_posix_directory,
    _snapshot_darwin_observed,
    _snapshot_darwin_file_provenance,
    _snapshot_posix_tree_permissions,
    _tree_entries,
    assert_private_file,
    backup_reference,
    preflight_posix_permissions,
    preflight_windows_permissions,
    read_file,
    remove_reference,
    require_private_directory,
    save_document,
    snapshot,
    write_file,
)
from sbtd_retirement import (
    RETIRED_SKILL_SCOPE,
    inspect_retired_skills,
    published_retired_skill_fingerprints,
)
from sbtd_project import TaskDataError
from sbtd_retirement_permissions import WINDOWS_STAGE_PRIVACY_CODE, WINDOWS_STAGE_PRIVACY_REASON
from sbtd_upgrade_paths import _directory_case_sensitive, path_contains, paths_overlap, same_directory

INSTALLER_WRITE_CONTRACT = 3


def _fail(code: str, message: str) -> NoReturn:
    raise contracts.ContractError(code, message, exit_code=2)

_SELECTION_KEYS = {"host", "configs", "projects", "vault", "retiring_launchers"}
_RESET_OBSERVATION_KEYS = {"replacement_roots", "observation_roots"}
_EVIDENCE_KEYS = {
    "descriptor": frozenset({"kind", "path"}),
    "operation-results": frozenset({"kind", "path"}),
    "manifest-deployment": frozenset({"kind", "manifest", "deployment"}),
    "upgrade-plan-apply": frozenset({"kind", "plan", "receipt"}),
}
_COMPARE_SKIP = {
    "before", "trellis", "graft", "vendor_modes_before", "vendor_owners_before",
    "posix_tree_permissions_before",
}
_GITNEXUS_KEYS = frozenset({"gitnexus", "gitnexus-mcp"})
_LEGACY_ONLY_NOTICE = "Graft retirement inspection is blocked; only the displayed legacy cleanup is in scope."
_PRESERVED_MCP_OVERLAP = (
    "Legacy GitNexus cleanup selects a preserved Graft registration. "
    "Keep the registration and resolve its ownership before planning again."
)
_PRESERVED_REGISTRATION_OVERLAP = (
    "A recursive cleanup or vendor operation overlaps a preserved registration file. "
    "Keep the registration and preview a disjoint cleanup."
)
_OMP_RETIREMENT_SCOPE_UNPROVEN = (
    "OMP retirement cannot prove the effective configuration for the selected sessions. "
    "Keep the registration and preview again without unproven configuration overlays."
)
_ROLLBACK_LAUNCHER_OVERLAP = (
    "Cleanup would remove a live Graft launcher needed for rollback. Preview disjoint cleanup."
)
_PRESERVED_LAUNCHER_OVERLAP = (
    "A preserved registration still depends on a launcher in the cleanup footprint, "
    "or its dependency cannot be ruled out. Preview disjoint cleanup."
)
_REFRESH_CLEANUP_RECEIPT = (
    "A later cleanup receipt supersedes this attempt. Use the refreshed cumulative receipt."
)
_UNPROVEN_CLEANUP_RECEIPT_ORDER = (
    "Cleanup receipt history is ambiguous or incomplete. Preserve the private receipts and reconcile before continuing."
)
_WINDOWS_VENDOR_OVERLAP = (
    "Windows vendor cleanup would write a retirement file without preserving its ACL. "
    "Retire the Graft entry separately, then generate a fresh cleanup plan. "
    "If reset is blocked, preserve the targets and private evidence; do not bypass reset."
)
_WINDOWS_MIXED_CLEANUP = (
    "Windows mixed cleanup cannot prove rollback for ordinary targets without native ACL evidence. "
    "Keep the private evidence and preview the recoverable retirement apart from ordinary targets. "
    "Do not bypass a blocked reset or cleanup."
)
_VENDOR_MODE_UNPROVEN = (
    "Vendor cleanup lacks bound per-target mode evidence. Generate a fresh plan, "
    "or preserve the backups and reconcile the old receipt before retry or rollback."
)
_VENDOR_OVERLAP_UNPROVEN = (
    "The vendor footprint overlaps another cleanup target without a bound transition for that target. "
    "Separate those cleanup targets and plan again."
)
_WINDOWS_ROLLBACK_ACL_UNPROVEN = (
    "Windows rollback requires bound native ACL evidence for every restored target. "
    "Preserve the private backups for manual reconciliation."
)
_POSIX_OWNER_UNPROVEN = (
    "POSIX file replay requires bound owner and group. Preserve the private backups for reconciliation."
)
_POSIX_TREE_UNPROVEN = (
    "POSIX directory replay requires proven owner, group and mode for every entry. "
    "Preserve the originals and private backups."
)
_DARWIN_METADATA_UNPROVEN = (
    "Cleanup cannot prove that native metadata, including resource forks, can be preserved. "
    "Keep the originals and preview again after resolving the metadata."
)
_CLOSED_EXECUTION = (
    "Rollback closed this cleanup plan or an overlapping target. "
    "Preview and confirm a fresh plan after proven rollback."
)
_CLEANUP_BUSY = "This private cleanup plan is locked. Wait for the other writer; inspect any abandoned lock before retrying."
_RETIREMENT_JOURNAL_PENDING = (
    "Retirement was measured but its per-target journal was not saved. "
    "Preserve the private receipt and retry this confirmed plan with --cleanup-receipt."
)
_ROLLBACK_LAUNCHER_CONFLICT = (
    "A registration's Graft launcher availability changed or cannot be proved. "
    "Keep the registration retired and preserve its private original."
)
_PREFLIGHT_REFUSALS = {
    "vendor-mode-unproven": _VENDOR_MODE_UNPROVEN,
    "vendor-overlap-unproven": _VENDOR_OVERLAP_UNPROVEN,
    "windows-retirement-vendor-overlap": _WINDOWS_VENDOR_OVERLAP,
    "windows-mixed-cleanup-acl-unproven": _WINDOWS_MIXED_CLEANUP,
    "windows-rollback-acl-unproven": _WINDOWS_ROLLBACK_ACL_UNPROVEN,
    "cleanup-plan-closed": _CLOSED_EXECUTION,
    "cleanup-plan-busy": _CLEANUP_BUSY,
    "cleanup-lock-unavailable": "The private cleanup plan lock is unavailable; preserve the plan and any lock.",
    "retirement-cleanup-overlap": _PRESERVED_MCP_OVERLAP,
    "registration-cleanup-overlap": _PRESERVED_REGISTRATION_OVERLAP,
    "omp-retirement-scope-unproven": _OMP_RETIREMENT_SCOPE_UNPROVEN,
    "cleanup-receipt-stale": _REFRESH_CLEANUP_RECEIPT,
    "cleanup-receipt-order-unproven": _UNPROVEN_CLEANUP_RECEIPT_ORDER,
    "cleanup-receipt-required": "Retry this confirmed cleanup plan with the latest --cleanup-receipt.",
    "launcher-dependency-conflict": _ROLLBACK_LAUNCHER_CONFLICT,
    "preserved-launcher-overlap": _PRESERVED_LAUNCHER_OVERLAP,
    "rollback-launcher-overlap": _ROLLBACK_LAUNCHER_OVERLAP,
    "posix-ownership-unproven": "POSIX owner, group or mode cannot be replayed without elevation.",
    "posix-owner-unproven": _POSIX_OWNER_UNPROVEN,
    "posix-tree-permissions-unproven": _POSIX_TREE_UNPROVEN,
    "tree-permissions-unproven": _DARWIN_METADATA_UNPROVEN,
    "privacy-unproven": "Native retirement evidence or staging could not be proven private. Preserve the originals.",
    WINDOWS_STAGE_PRIVACY_CODE: WINDOWS_STAGE_PRIVACY_REASON,
    "linux-file-acl-unproven": "Linux POSIX ACLs cannot be preserved or proved absent. Preserve the originals.",
    "descendant-modes-unproven": "Directory rollback lacks bound descendant modes; preserve the private backups.",
    "legacy-cleanup-rollback-unproven": "Historical cleanup receipts only support forward retry. Preserve the private backups.",
}


def _retirement():
    try:
        import sbtd_retirement as retirement
    except ImportError:
        _fail("runtime-unavailable", "retirement discovery is unavailable")
    return retirement


def _history_names() -> frozenset[str]:
    from sbtd_retirement_paths import HISTORY_DIRS

    return frozenset(HISTORY_DIRS)

def _owned_path(value: object) -> Path:
    if not isinstance(value, str) or not value.strip():
        _fail("invalid-path", "retirement paths must be absolute")
    path = Path(value).expanduser()
    if not path.is_absolute():
        _fail("invalid-path", "retirement paths must be absolute")
    return _safe_path(path)



def _mode_text(path: Path) -> str | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
        return None
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        return None
    return f"{stat.S_IMODE(info.st_mode):04o}"


def _posix_owner(value: Any) -> tuple[int, int]:
    if (
        not isinstance(value, list) or len(value) != 2
        or any(type(member) is not int or member < 0 for member in value)
    ):
        _fail("posix-owner-unproven", _POSIX_OWNER_UNPROVEN)
    return value[0], value[1]


def _posix_live_file(path: Path, mode: str | None, owner: Any = None) -> os.stat_result:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or (mode is not None and f"{stat.S_IMODE(info.st_mode):04o}" != mode)
        or (owner is not None and (info.st_uid, info.st_gid) != _posix_owner(owner))
    ):
        _fail("state-conflict", "the live file mode or owner changed before staging")
    return info


def _descendant_modes_digest(root: Path) -> str:
    modes = {}
    for relative, _, member in _tree_entries(_safe_path(root)):
        mode = _mode_text(member)
        if mode is None:
            _fail("state-conflict", "a directory member changed during mode collection")
        modes[relative] = mode
    return _digest(modes)


def _contract_object(value: Any) -> dict[str, Any] | None:
    """Canonical JSON object, or None when the value is not contract JSON.

    A discovery double that is not a dict is not an authority source and must
    not be embedded in a sealed plan.
    """
    if type(value) is not dict:
        return None
    try:
        raw = contracts.canonical_json_bytes(value)
    except contracts.ContractError:
        return None
    parsed = json.loads(raw)
    if type(parsed) is not dict:
        return None
    return parsed


def _home(environ: Mapping[str, str]) -> Path:
    if os.name == "nt":
        return _resolved(Path(environ.get("USERPROFILE") or environ.get("HOME") or Path.home()))
    return _resolved(Path(environ.get("HOME") or Path.home()))


def _protected_homes(home: Path, environ: Mapping[str, str]) -> tuple[Path, ...]:
    return home, _resolved(_legacy_cleanup_home(environ))


def _omp_launch_environment(home: Path, environ: Mapping[str, str]) -> dict[str, str]:
    paths = {"USERPROFILE" if os.name == "nt" else "HOME": str(home)}
    for name in ("HOME", "USERPROFILE"):
        if value := environ.get(name):
            if Path(value).is_absolute():
                paths[name] = value
            else:
                paths.pop(name, None)
    return paths



def _canonical_report(value: Mapping[str, Any]) -> bytes:
    return contracts.canonical_json_bytes(value)


def _evidence_bindings(
    evidence: Sequence[Mapping[str, Any]], vault: Path | None
) -> list[dict[str, Any]]:
    if not evidence:
        return []
    if vault is None:
        _fail("invalid-argument", "retirement evidence requires a private vault")
    bound = []
    for item in evidence:
        if not isinstance(item, Mapping):
            _fail("invalid-argument", "retirement evidence must be a binding")
        kind = item.get("kind")
        documents = _EVIDENCE_KEYS.get(kind)
        allowed = documents
        if documents is not None and kind != "descriptor" and "backup_copies" in item:
            allowed = documents | {"backup_copies"}
        if documents is None or allowed is None or set(item) != allowed:
            _fail("invalid-argument", "retirement evidence binding is not a known kind")
        copied = {key: item[key] for key in sorted(allowed)}
        for key in documents - {"kind"}:
            path = _safe_path(Path(copied[key]))
            if not path.is_relative_to(vault):
                _fail(
                    "scope-conflict",
                    "retirement evidence must stay inside the private vault",
                )
            copied[key] = str(path)
        bound.append(copied)
    return bound


def _inspect_selections(
    selections: Mapping[str, Any], vault: Path | None
) -> dict[str, Any]:
    if (
        not isinstance(selections, Mapping) or not _SELECTION_KEYS <= selections.keys()
        or selections.keys() - _SELECTION_KEYS - _RESET_OBSERVATION_KEYS
    ):
        _fail("invalid-argument", "retirement selections are not the closed domain")
    host = selections["host"]
    if host not in {"codex", "omp", None}:
        _fail("invalid-argument", "retirement host is not a current domain")
    configs = selections["configs"]
    projects = selections["projects"]
    launchers = selections["retiring_launchers"]
    observations = selections.get("observation_roots", projects)
    if (
        not isinstance(configs, list)
        or not isinstance(projects, list)
        or not isinstance(launchers, list)
        or not isinstance(observations, list)
    ):
        _fail("invalid-argument", "retirement selections are not the closed domain")
    copied_configs = []
    for item in configs:
        if (
            not isinstance(item, Mapping)
            or set(item) != {"role", "path"}
            or item["role"] not in {"codex-mcp", "codex-hooks", "omp-mcp"}
        ):
            _fail("invalid-argument", "retirement config is not a current domain")
        copied_configs.append(
            {"role": item["role"], "path": str(_owned_path(item["path"]))}
        )
    return {
        "host": host,
        "configs": copied_configs,
        "projects": list(dict.fromkeys(str(_owned_path(item)) for item in projects)),
        "vault": None if vault is None else str(vault),
        "retiring_launchers": [str(_owned_path(item)) for item in launchers],
        **({"replacement_roots": _bound_replacement_roots(selections["replacement_roots"], vault)}
           if "replacement_roots" in selections else {}),
        **({"observation_roots": list(dict.fromkeys(str(_owned_path(item)) for item in observations))}
           if "observation_roots" in selections else {}),
    }


def _inspect_graft(
    selections: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]],
    *,
    environ: Mapping[str, str] | None = None,
    allow_observer_overlap: bool = False,
    allow_unavailable_toml: bool = False,
) -> dict[str, Any]:
    module = _retirement()
    host = selections["host"]
    if host in {"codex", "omp"} and environ is not None and selections.get(f"{host}_environ") is None:
        selections = {**selections, f"{host}_environ": _omp_launch_environment(_home(environ), environ)}
    cwds = selections["projects"]
    projects = [Path(root) for root in cwds]
    configs = [
        {"codex_cwds": cwds, **row} if host == "codex" and row["role"].startswith("codex-")
        else {"omp_cwds": cwds, **row} if host == "omp" and row["role"] == "omp-mcp"
        else row
        for row in selections["configs"]
    ]
    reports = []
    observation = {"allow_unavailable_toml": True} if allow_unavailable_toml else {}
    if configs and projects:
        # An absent config has no footprint to overlap a project. Keep the
        # selected path sealed so a newly present overlap still blocks apply.
        if not allow_observer_overlap:
            for config in configs:
                path = Path(config["path"])
                if _lstat(path) is not None and any(path_contains(path, root) for root in projects):
                    _fail("scope-conflict", "a selected retirement config overlaps a project")
        reports.extend([
            module.inspect_retirement(selections={**selections, "configs": configs, "projects": []},
                                      evidence=list(evidence), **observation),
            module.inspect_retirement(selections={**selections, "configs": []}, evidence=list(evidence)),
        ])
    else:
        reports.append(module.inspect_retirement(selections={**selections, "configs": configs},
                                                 evidence=list(evidence), **observation))
    if len(reports) == 1:
        return reports[0]
    merged = module.merge_reports(reports)
    # Each scope uses the same descriptor. Splitting an inspection does not
    # turn it into multiple evidence sources.
    descriptors = merged.pop("evidence_descriptors", [])
    if descriptors:
        if any(descriptor != descriptors[0] for descriptor in descriptors[1:]):
            _fail("state-conflict", "retirement evidence changed during inspection")
        merged["evidence_descriptor"] = descriptors[0]
    merged["retiring_launchers"] = selections["retiring_launchers"]
    return merged


def _graft_identity(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Full sealed-vs-fresh authority document.

    desired, backup_ref, id, evidence paths and every other field are part of
    the comparison. Cleanup does not recompute those fields, so none are
    dropped. write_authority is read from the candidate; it is never injected.
    """
    if not isinstance(candidate, Mapping):
        _fail("invalid-document", "a retirement candidate is not an object")
    copied = _contract_object(dict(candidate))
    if copied is None:
        _fail("invalid-document", "retirement candidate is not canonical contract JSON")
    if copied.get("write_authority") is not True:
        _fail("ownership-conflict", "retirement candidate has no write authority")
    for key in ("path", "action", "before", "entries"):
        if key not in copied:
            _fail("invalid-document", "retirement candidate is missing a bound field")
    if not isinstance(copied["entries"], list):
        _fail("invalid-document", "a retirement candidate has no entry list")
    return copied


def _actionable_graft(view: Mapping[str, Any]) -> list[dict[str, Any]]:
    if view.get("stop"):
        return []
    raw = view.get("candidates") or []
    if not isinstance(raw, list):
        _fail("invalid-document", "retirement candidates are not a list")
    found: dict[str, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, Mapping) or item.get("write_authority") is not True:
            continue
        path = str(item.get("path"))
        if Path(path).name in _history_names():
            _fail("scope-conflict", "historical graft data is not a cleanup candidate")
        if path in found:
            _fail("scope-conflict", "retirement returned two candidates for one path")
        found[path] = dict(item)
    return [found[key] for key in sorted(found)]


def _attach_graft(
    groups: Sequence[list[dict[str, Any]]], graft_candidates: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    targets = [item for group in groups for item in group]
    standalone = []
    for graft in graft_candidates:
        path = str(graft["path"])
        existing = next((item for item in targets if _same_entry(Path(item["path"]), Path(path))), None)
        if existing is None:
            standalone.append(dict(graft, kind="graft-retire", path=path))
            continue
        if "graft" in existing:
            _fail("scope-conflict", "retirement returned two candidates for one cleanup entry")
        if graft.get("action") == "remove-file":
            _fail(
                "unsupported-operation",
                "a created retirement file cannot share another cleanup edit",
            )
        # Keep the retirement proof's exact path and ID, even when the write
        # target uses another spelling of the same directory entry.
        existing["graft"] = dict(graft)
    return standalone


def _descriptor_evidence(value: str | None, vault: Path) -> list[dict[str, str]]:
    if not value:
        return []
    path = _safe_path(Path(value).expanduser())
    if not path.is_relative_to(vault):
        _fail(
            "scope-conflict",
            "retirement evidence must stay inside the private vault",
        )
    return [{"kind": "descriptor", "path": str(path)}]


def _domain_paths(
    host: str | None, home: Path, environ: Mapping[str, str],
) -> list[dict[str, str]]:
    if host == "codex":
        domain = _codex_home(home, environ)
        return [{"role": role, "path": str(domain / name)} for role, name in (
            ("codex-mcp", "config.toml"), ("codex-hooks", "hooks.json"),
        )]
    if host == "omp":
        from sbtd_omp_sources import active_omp_paths

        try:
            active = active_omp_paths(home=home, environ=environ)
        except RuntimeError as error:
            raise contracts.ContractError("invalid-path", "cannot resolve the selected OMP agent", exit_code=2) from error
        override = environ.get("PI_CODING_AGENT_DIR", "")
        if not active["profile"] and override.strip():
            lexical = Path(override).expanduser().absolute()
            physical = _resolved(lexical)
            if physical == active["agent_dir"] and physical != lexical:
                _fail("invalid-path", "retirement cannot follow a linked OMP agent directory")
        return [{"role": "omp-mcp", "path": str(active["target"])}]
    return []


def _cleanup_selections(
    roots: Sequence[Path], vault: Path, environ: Mapping[str, str]
) -> list[dict[str, Any]]:
    projects = [str(root) for root in roots]
    home = _home(environ)
    selections = []
    for host in ("codex", "omp"):
        bound = []
        for item in _domain_paths(host, home, environ):
            path = Path(item["path"])
            if item["role"] == "codex-hooks":
                # Only observe the hook entry; retirement reports an unsafe leaf without following it.
                _canonical(path.parent)
            else:
                _safe_path(path)
            bound.append({"role": item["role"], "path": str(path)})
        selections.append(
            {
                "host": host,
                "configs": bound,
                "projects": list(projects),
                "vault": str(vault),
                "retiring_launchers": [],
            }
        )
    return selections


def _merged_graft(
    selections: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    *,
    environ: Mapping[str, str],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Use the same merged inspection and stop rules for plan and apply."""
    module = _retirement()
    reports = []
    for item in selections:
        copied = _contract_object(_inspect_graft(item, evidence, environ=environ))
        if copied is None:
            _fail("invalid-document", "retirement inspection is not canonical contract JSON")
        reports.append(copied)
    merged = _contract_object(module.merge_reports(reports))
    if merged is None:
        _fail("invalid-document", "merged retirement inspection is not canonical contract JSON")
    view = _contract_object(module.render_candidates(merged, purpose="cleanup"))
    if view is None:
        _fail("invalid-document", "retirement candidate view is not canonical contract JSON")
    sealed = {"reports": reports, "selections": selections, "merged": merged}
    return sealed, view, _actionable_graft(view)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def _digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(contracts.canonical_json_bytes(payload)).hexdigest()


def _resolved(path: Path) -> Path:
    try:
        return path.resolve()
    except RuntimeError as error:
        raise contracts.ContractError("invalid-path", "cleanup cannot resolve a selected path", exit_code=2) from error


def _safe_path(path: Path) -> Path:
    try:
        _canonical(path)
    except contracts.ContractError as error:
        if error.code != "unsafe-path":
            raise
        _fail("invalid-path", "cleanup requires a canonical path without links")
    if path != _resolved(path):
        _fail("invalid-path", "cleanup paths must be absolute canonical paths")
    return path


def _entry_identity(path: Path) -> str | tuple[int, int, str]:
    # Detectors supply fixed leaf names. Compare their directory namespaces,
    # never the file inode: replacing a hardlink changes only its own entry.
    try:
        parent = path.parent.lstat()
    except OSError:
        return str(path)
    if stat.S_ISDIR(parent.st_mode) and parent.st_ino and not _is_reparse(parent):
        return parent.st_dev, parent.st_ino, path.name
    return str(path)


def _same_entry(first: Path, second: Path) -> bool:
    left, right = _entry_identity(first), _entry_identity(second)
    if left == right:
        return True
    if not isinstance(left, tuple) or not isinstance(right, tuple) or left[:2] != right[:2]:
        return False
    first_info, second_info = _lstat(first), _lstat(second)
    if first_info is None or second_info is None or not os.path.samestat(first_info, second_info):
        return False
    # Distinct hardlink names are independent entries, even when they share bytes.
    return (
        stat.S_ISDIR(first_info.st_mode) or first_info.st_nlink == 1
        or (first.name.casefold() == second.name.casefold()
            and _directory_case_sensitive(first.parent) is False)
    )


def _cleanup_paths_overlap(first: Path, second: Path) -> bool:
    return (
        _same_entry(first, second)
        or path_contains(first.parent, second) or path_contains(second.parent, first)
    )


def _roots(roots: Sequence[Path], vault: Path | None, homes: Sequence[Path]) -> list[Path]:
    result: dict[str, Path] = {}
    for root in roots:
        # Windows Path equality folds even names in case-sensitive directories.
        name = str(root)
        if name in result:
            continue
        _safe_path(root)
        if (
            not root.is_dir() or root == Path(root.anchor)
            or any(name == str(home) or same_directory(root, home) for home in homes)
        ):
            _fail("scope-conflict", "select a project, not HOME or a filesystem root")
        if vault is not None and paths_overlap(root, vault):
            _fail(
                "scope-conflict", "backup directory must be outside selected projects"
            )
        if any(paths_overlap(root, other) for other in result.values()):
            _fail(
                "scope-conflict",
                "cleanup project roots must be distinct and non-nested",
            )
        result[name] = root
    if not result:
        _fail("scope-conflict", "cleanup requires explicitly selected project roots")
    return list(result.values())


def _all_candidates(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    payload = plan["payload"]
    candidates = [
        item for project in payload["projects"] for item in project["candidates"]
    ]
    for kind in ("skills", "mcp"):
        candidates.extend(payload["shared"][kind]["candidates"])
    graft = payload.get("graftRetirement")
    if graft is not None:
        if not isinstance(graft, Mapping) or not isinstance(graft.get("candidates"), list):
            _fail("invalid-document", "retirement candidates are not a list")
        for item in graft["candidates"]:
            if not isinstance(item, Mapping) or item.get("kind") != "graft-retire":
                _fail("scope-conflict", "a retirement candidate contains another cleanup kind")
            candidates.append(item)
    return candidates

def _graft_candidate(candidate: Mapping[str, Any]) -> Mapping[str, Any] | None:
    return candidate if candidate.get("kind") == "graft-retire" else candidate.get("graft")


def _windows_mixed_cleanup(candidates: Sequence[Mapping[str, Any]]) -> bool:
    if os.name != "nt":
        return False
    recoverable = {
        _graft_candidate(item) is not None or "windows_tree_before" in item for item in candidates
    }
    return len(recoverable) > 1


def _windows_vendor_overlap(plan: Mapping[str, Any]) -> bool:
    if os.name != "nt":
        return False
    candidates = _all_candidates(plan)
    retirement = {Path(item["path"]) for item in candidates if _graft_candidate(item) is not None}
    if not retirement:
        return False
    return any(
        _cleanup_paths_overlap(path, resource)
        for item in candidates if item["kind"] == "trellis-uninstall"
        for resource in (Path(row["path"]) for row in item["trellis"]["payload"]["resources"])
        for path in retirement
    )



def _unbound_vendor_overlap(plan: Mapping[str, Any]) -> bool:
    candidates = _all_candidates(plan)
    for candidate in candidates:
        if candidate["kind"] != "trellis-uninstall":
            continue
        footprint = _vendor_resources(candidate)
        for target in candidates:
            path = target["path"]
            if path in footprint:
                resource = footprint[path]
                if _graft_candidate(target) is not None and (
                    target["kind"] == "graft-retire"
                    or resource["expected_after"]["type"] != "file"
                    or resource["before"] != target["before"]
                ):
                    return True
            elif any(_cleanup_paths_overlap(Path(path), Path(other)) for other in footprint):
                return True
    return False


def _blocked_graft_paths(view: Mapping[str, Any]) -> set[Path] | None:
    paths = [item.get("path") for item in view.get("blocked", [])]
    if not paths or any(not isinstance(path, str) or not Path(path).is_absolute() for path in paths):
        return None
    return {Path(path) for path in paths}


def _hardlinked_gitnexus_commands(candidate: Mapping[str, Any], path: Path) -> bool:
    keys = candidate["keys"]
    if not keys or not _GITNEXUS_KEYS.issuperset(keys):
        return False
    info = _lstat(path)
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_nlink <= 1:
        return False
    raw = read_file(path, candidate["before"])
    servers = _legacy_server_table(raw, candidate["format"])
    return all(
        isinstance(server := servers.get(key), Mapping) and _gitnexus_launch_args(server) is not None
        for key in keys
    )


def _vendor_codex_leaf_safe(
    path: Path, role: str, resource: Mapping[str, Any], resources: Mapping[str, Mapping[str, Any]],
    root: Path, environ: Mapping[str, str], *, removed_hooks: set[tuple[str, str]] | None = None,
) -> bool:
    """The pinned vendor owns these direct transitions, never a registration by name."""
    if resource["before"]["type"] != "file" or resource["kind"] not in {"vendor-delete", "vendor-scrub"}:
        return False
    module = _retirement()
    raw = read_file(path, resource["before"])
    try:
        recognized, pointed = module._watch(
            raw, role, set(), observe_named=True, codex_cwds=(str(root),),
            codex_environ=_omp_launch_environment(_home(environ), environ),
        )
        if recognized or pointed:
            return False
        if role == "codex-mcp":
            document = module._toml_document(raw)
            # The vendor strips fallback assignments by line, even inside
            # multiline strings. Don't allow a scrub to rewrite those bytes.
            if module._servers(document, omp=False) or b'"""' in raw or b"'''" in raw:
                return False
            fallback = document.get("project_doc_fallback_filenames", ["AGENTS.md"])
            if fallback != ["AGENTS.md"]:
                return False
            if resource["kind"] == "vendor-scrub":
                return True
            return (
                document.keys() <= {"agents", "project_doc_fallback_filenames"}
                and module._same_value(document.get("agents", {"max_depth": 1}), {"max_depth": 1})
            )
        document = module._json_document(raw)
        if resource["kind"] == "vendor-delete" and document.keys() != {"hooks"}:
            return False
        # The released hook scrubber matches any manifest suffix. Only an
        # exact published Trellis handler may itself be removed.
        scripts = {
            "UserPromptSubmit": ".codex/hooks/inject-workflow-state.py",
            "SubagentStart": ".codex/hooks/inject-subagent-context.py",
        }
        deletions = [
            effect["relative"] for effect in resources.values()
            if effect["kind"] == "vendor-delete"
        ]
        found = False
        for event, groups in module._hook_groups(document).items():
            for group in groups:
                handlers = group.get("hooks", [])
                allowed_group = (
                    set(group) == {"hooks"} if event == "UserPromptSubmit" else
                    set(group) == {"matcher", "hooks"}
                    and group.get("matcher") == "^(?:trellis-implement|trellis-check|trellis-research)$"
                )
                for handler in handlers:
                    command = next((handler[key] for key in ("command", "bash", "powershell")
                                    if isinstance(handler.get(key), str)), "")
                    tail = command.split()[-1].strip("\"'") if command.strip() else ""
                    matched = any(tail == name or tail.endswith("/" + name) for name in deletions)
                    if matched:
                        script = scripts.get(event)
                        if (
                            not script or tail != script or not allowed_group
                            or command not in (f"python -X utf8 {script}", f"python3 -X utf8 {script}")
                            or not module._same_value(handler, {"type": "command", "command": command, "timeout": 15})
                        ):
                            return False
                        if removed_hooks is not None:
                            removed_hooks.add((module._hook_entry(event, command), str(root / script)))
                        found = True
                    elif resource["kind"] == "vendor-delete":
                        return False
        return found
    except contracts.ContractError as error:
        if error.code == "invalid-config":
            return False
        raise


def _registration_footprint_overlap(
    plan: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    environ: Mapping[str, str],
    view: Mapping[str, Any],
) -> bool:
    footprint = []
    for item in candidates:
        if item["kind"] == "trellis-uninstall":
            resources = _vendor_resources(item)
            footprint.extend((Path(path), item, resource, resources) for path, resource in resources.items())
        elif item["kind"] in {"skill-directory", "directory-remove"}:
            footprint.append((Path(item["path"]), item, None, None))
    if not footprint:
        return False

    home = _home(environ)
    paths = {
        str(path) for _, path, _, _ in legacy_mcp_locations(environ, profile_targets=()) if path.is_absolute()
    }
    paths.update(
        item["path"] for item in view.get("preserved", [])
        if item.get("role") != "agents-fence" and isinstance(item.get("path"), str)
    )
    for host in ("codex", "omp"):
        for config in _domain_paths(host, home, environ):
            paths.add(config["path"])
            if config["role"] == "omp-mcp":
                paths.add(str(Path(config["path"]).with_name(".mcp.json")))
    roots = [Path(project["root"]) for project in plan["payload"]["projects"]]
    shared = paths.copy()
    project_codex = {}
    for root in roots:
        project_codex.update({
            str(root / ".codex/config.toml"): ("codex-mcp", root),
            str(root / ".codex/hooks.json"): ("codex-hooks", root),
        })
        paths.update(str(root / name) for name in (
            ".claude/.mcp.json", ".claude/mcp.json", ".omp/mcp.json", ".omp/.mcp.json", "mcp.json", ".mcp.json",
        ))
    # rc.2 also reads .claude.json inside an override. Neither Claude
    # fallback nor a disabled source becomes writable because it is observed.
    if override := environ.get("CLAUDE_CONFIG_DIR", "").strip():
        directory = Path(override).expanduser()
        for base in (Path.cwd(), *roots):
            # rc.2 resolves links before walking '..' in an inherited provider path.
            resolved = _resolved(base / directory)
            shared.update(str(resolved / name) for name in (".claude.json", "mcp.json"))
    else:
        shared.update(str(path) for path in (home / ".claude.json", home / ".claude/mcp.json"))

    shared.update(str(_resolved(Path(path))) for path in tuple(shared))
    checked = set()
    for name in paths | project_codex.keys() | shared:
        path = Path(name)
        # Alias resolution is observation only and never supplies a target.
        for location in dict.fromkeys((str(path), str(_resolved(path.parent) / path.name), str(_resolved(path)))):
            location = Path(location)
            if _lstat(location) is None:
                continue
            for target, item, resource, resources in footprint:
                if path_contains(target.parent, location):
                    return True
                nested = path_contains(location.parent, target)
                if not nested and not _same_entry(location, target):
                    continue
                if name in shared or str(location) in shared or str(location) != name or name not in project_codex:
                    return True
                role, root = project_codex[name]
                leaf = resource
                if resource is None or item["root"] != str(root):
                    return True
                if nested:
                    # Trellis 0.6.17 only rmdir's this managed parent after
                    # its direct removals. It cannot consume preserved data.
                    if resource["kind"] != "vendor-prune-dir" or str(target) != str(root / ".codex"):
                        return True
                    leaf = resources.get(name)
                    if leaf is None or leaf["kind"] != "vendor-delete":
                        return True
                key = name, item["trellis"]["prepared_id"]
                if leaf["path"] != name:
                    return True
                if key not in checked:
                    if not _vendor_codex_leaf_safe(path, role, leaf, resources, root, environ):
                        return True
                    checked.add(key)
    return False


def _unproven_mcp_removal(
    plan: Mapping[str, Any], environ: Mapping[str, str],
    done: Mapping[str, Any], progressed: Mapping[str, Any], *, target: str | None = None,
) -> bool:
    """Observe every known producer for the exact entry, not its first legacy label."""
    payload = plan["payload"]
    pending = [
        item for item in payload["shared"]["mcp"]["candidates"]
        if item["path"] not in done and (target is None or item["path"] == target)
    ]
    if not pending:
        return False
    home = _home(environ)
    locations = legacy_mcp_locations(environ, profile_targets=(Path(item["path"]) for item in pending))
    names = {Path(item["path"]).name for item in pending}
    roles_by_entry = {}
    for role, path, _, _ in locations:
        if path.name not in names:
            continue
        try:
            _canonical(path)
        except contracts.ContractError as error:
            if error.code != "unsafe-path":
                raise
            continue
        roles_by_entry.setdefault(_entry_identity(path), set()).add(role)

    module = _retirement()
    roots = tuple(Path(project["root"]) for project in payload["projects"])
    codex_cwds = tuple(map(str, roots))
    launch_environ = _omp_launch_environment(home, environ)
    for item in pending:
        path = Path(item["path"])
        roles = roles_by_entry.get(_entry_identity(path), {item["host"]})
        advance = progressed.get(item["path"])
        source = path if advance is None else Path(advance["backup_ref"]["path"])
        servers = _legacy_server_table(read_file(source, item["before"]), item["format"])
        graft = _graft_candidate(item)
        owned = {entry["entry"] for entry in graft["entries"]} if graft is not None else set()
        toml = item["format"] == "toml"
        for key in item["keys"]:
            if key in owned:
                continue
            server = servers.get(key)
            if not isinstance(server, dict) or module._mcp_launcher(key, server, omp=not toml):
                return True
            if (launch_args := _gitnexus_launch_args(server)) is not None:
                # GitNexus arguments after its own executable are data. Keep
                # interpreter loader operands and the command itself visible.
                server = {**server, "args": launch_args}
            if toml:
                if not module._mcp_remote(server, omp_json=False):
                    launcher, unknown = module._codex_dependency(
                        module._codex_mcp_operands(server, launch_environ),
                        set(), launch_environ, cwds=codex_cwds, cwd=server.get("cwd"),
                        replacement_roots=(), observe_named=True,
                    )
                    if launcher is not None or unknown:
                        return True
                if not _same_entry(path, home / ".codex/config.toml"):
                    continue
            observation = module._OmpObservation(launch_environ, roots, path.parent, native_codex=False)
            # A shared entry may also be native. The Claude loader ignores its declared cwd.
            cwd_roles = [False] if roles != {"claude"} else []
            if "claude" in roles:
                cwd_roles.append(True)
            for ignore_cwd in cwd_roles:
                launcher, unknown = module._omp_dependency(
                    server, set(), observation, inherited_codex=toml, replacement_roots=(),
                    session_cwds=roots, ignore_cwd=ignore_cwd,
                )
                if launcher is not None or unknown:
                    return True
    return False


def _cleanup_removals(pending: Sequence[Mapping[str, Any]]) -> list[tuple[Path, str, bool]]:
    removals = []
    for item in pending:
        if item["kind"] == "trellis-uninstall":
            removals.extend(
                (Path(name), resource["before"]["type"], resource["kind"] != "vendor-prune-dir")
                for name, resource in _vendor_resources(item).items()
                if resource["expected_after"]["type"] == "absent"
            )
        elif item["kind"] in {"directory-remove", "skill-directory"} or (
            item["kind"] == "graft-retire" and item.get("action") == "remove-file"
        ):
            removals.append((Path(item["path"]), item["before"]["type"], True))
    return removals


def _launcher_in_cleanup(launcher: str, removals: Sequence[tuple[Path, str, bool]]) -> bool:
    for spelling in _retirement()._launcher_paths(launcher) | {launcher, os.path.normpath(launcher)}:
        path = Path(spelling)
        if any(
            _same_entry(path, target) or (kind == "directory" and recursive and path_contains(path.parent, target))
            for target, kind, recursive in removals
        ):
            return True
    return False


def _vendor_removes_this_hook(
    row: Mapping[str, Any], pending: Sequence[Mapping[str, Any]], environ: Mapping[str, str],
) -> bool:
    """The dependency is not preserved if the same vendor plan removes its exact handler."""
    if row["role"] != "codex-hooks":
        return False
    for item in pending:
        if item["kind"] != "trellis-uninstall":
            continue
        root = Path(item["root"])
        hooks = root / ".codex/hooks.json"
        if str(hooks) != row["path"]:
            continue
        resources = _vendor_resources(item)
        leaf = resources.get(str(hooks))
        removed: set[tuple[str, str]] = set()
        if leaf and _vendor_codex_leaf_safe(hooks, "codex-hooks", leaf, resources, root, environ, removed_hooks=removed):
            return (row["entry"], str(Path(row["launcher"]["path"]))) in removed
    return False


def _cleanup_removes_preserved_launcher(
    plan: Mapping[str, Any], removals: Sequence[tuple[Path, str, bool]], environ: Mapping[str, str],
    pending: Sequence[Mapping[str, Any]],
) -> bool:
    from sbtd_launcher_retirement import live_launchers
    from sbtd_onboard_retirement import _launch_context, _observe_registrations

    module = _retirement()
    directories = tuple(path for path, kind, recursive in removals if kind == "directory" and recursive)
    names = [launcher for path in directories for launcher in live_launchers(path)]
    names.extend(
        path for path, kind, _recursive in removals
        if kind == "file" and path.name.casefold() == module._LAUNCHER_NAME.casefold()
        and module.launcher_availability_matches(str(path), "present")
    )
    # A retained registration may reach a differently named file through an alias.
    footprints = [str(path) for path, kind, recursive in removals if kind == "file" or recursive]
    home = _home(environ)
    roots = [Path(project["root"]) for project in plan["payload"]["projects"]]
    exact = list(map(str, names))
    for host in ("codex", "omp"):
        selection = {
            "host": host, "configs": _domain_paths(host, home, environ), "projects": list(map(str, roots)),
        }
        tolerate_omp_settings = host == "omp" and not names and not any(
            path_contains(Path(config["path"]).parent, directory)
            for config in selection["configs"] for directory in directories
        )
        explicit, observed, _ = _observe_registrations(
            selection, home=home, environ=environ, replacing_launcher=host == "omp" and bool(names),
            allow_unknown_omp_settings=tolerate_omp_settings,
        )
        report = module.inspect_retirement(selections={
            "configs": [*explicit, *observed],
            "retiring_launchers": exact,
            "replacement_roots": footprints,
            **_launch_context(host, home, environ),
        })
        # An opaque observation does not make a disjoint legacy-only cleanup unsafe.
        # A proven footprint intersection is checked even without a named launcher.
        if any(error["code"] in {"launch-cwd-unproven", "launch-entry-unproven"} for error in report["errors"]):
            return True
        if (names and report["status"] == "blocked") or any(
            (bool(names) and row["at_risk"]) if row["launcher"] is None
            else (row["launcher"]["presence"] != "absent" and _launcher_in_cleanup(row["launcher"]["path"], removals)
                  and not _vendor_removes_this_hook(row, pending, environ))
            for row in report["items"]
        ):
            return True
    return False


def _cleanup_retirement_conflict(
    plan: Mapping[str, Any], pending: Sequence[Mapping[str, Any]],
    done: Mapping[str, Any], progressed: Mapping[str, Any], environ: Mapping[str, str],
) -> str | None:
    for item in pending:
        graft = _graft_candidate(item)
        if graft is not None and graft.get("role") == "omp-mcp":
            from sbtd_upgrade_hosts import _require_static_omp_session

            roots = [Path(project["root"]) for project in plan["payload"]["projects"]]
            try:
                _require_static_omp_session(Path(graft["path"]), roots, _home(environ), environ)
            except (contracts.ContractError, OSError):
                return "omp-retirement-scope-unproven"
    removals = _cleanup_removals([
        item for item in pending if (advance := progressed.get(item["path"])) is None
        or advance["after"]["type"] != "absent"
    ])
    if not removals:
        return None
    # Proven retirements still need their original dependencies for rollback.
    for candidate in _all_candidates(plan):
        if _graft_candidate(candidate) is None:
            continue
        name = candidate["path"]
        completed = done.get(name)
        original = completed if completed and completed["status"] == "succeeded" else progressed.get(name)
        for launcher, availability in _candidate_launchers(plan, candidate, original):
            if availability == "present" and _launcher_in_cleanup(launcher, removals):
                return "rollback-launcher-overlap"
    if _cleanup_removes_preserved_launcher(plan, removals, environ, pending):
        return "preserved-launcher-overlap"
    return None


def _cleanup_retirement_block(
    plan: Mapping[str, Any], view: Mapping[str, Any], environ: Mapping[str, str],
    *, done: Mapping[str, Any] | None = None, progressed: Mapping[str, Any] | None = None,
) -> str | None:
    candidates = _all_candidates(plan)
    if _unproven_mcp_removal(plan, environ, done or {}, progressed or {}):
        return _PRESERVED_MCP_OVERLAP
    pending = [item for item in candidates if item["path"] not in (done or {})]
    if _registration_footprint_overlap(plan, pending, environ, view):
        return _PRESERVED_REGISTRATION_OVERLAP
    if conflict := _cleanup_retirement_conflict(plan, pending, done or {}, progressed or {}, environ):
        return _PREFLIGHT_REFUSALS[conflict]
    if not view.get("stop"):
        return None
    reason = view.get("stop_reason") or "Retirement inspection is blocked."
    blocked = _blocked_graft_paths(view)
    if (
        os.name == "nt" or plan["payload"]["graftRetirement"].get("evidence")
        or not candidates or blocked is None
        or any(_graft_candidate(item) is not None for item in candidates)
    ):
        return reason
    for item in candidates:
        path = Path(item["path"])
        footprint = [path]
        if item["kind"] == "trellis-uninstall":
            footprint.extend(Path(target) for target in _vendor_resources(item))
        for target in footprint:
            for unsafe in blocked:
                same_entry = item["kind"] == "mcp-server-remove" and _same_entry(unsafe, target)
                if not _cleanup_paths_overlap(unsafe, target):
                    continue
                # A hardlink cannot establish Graft ownership. Atomic
                # replacement leaves other names untouched, but the key being
                # removed still needs independent GitNexus command evidence.
                if os.name == "posix" and same_entry and _hardlinked_gitnexus_commands(item, path):
                    continue
                return reason
    return None


def _check_candidate_paths(
    plan: Mapping[str, Any], vault: Path, *, targets: Collection[str] | None = None,
) -> None:
    seen: list[Path] = []
    for candidate in _all_candidates(plan):
        if targets is not None and candidate["path"] not in targets:
            continue
        path = _safe_path(Path(candidate["path"]))
        if _cleanup_paths_overlap(path, vault):
            _fail("scope-conflict", "backup directory overlaps a cleanup target")
        if any(_cleanup_paths_overlap(path, other) for other in seen):
            _fail("scope-conflict", "cleanup targets must be distinct and non-nested")
        seen.append(path)


def _blocked(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for group in [*payload["projects"], *payload["shared"].values()]
        for item in group["blocked"]
    ]


def _detect_cleanup_skills(skills_root: Path) -> dict[str, Any]:
    legacy = detect_skill_targets(skills_root, retired=RETIRED_SKILL_NAMES)
    published = inspect_retired_skills(skills_root)
    if os.name == "nt":
        from sbtd_cleanup_upgrade import observe_cleanup_tree

        ready = []
        for item in published["candidates"]:
            try:
                item["windows_tree_before"] = observe_cleanup_tree(
                    Path(item["path"]),
                    item["before"],
                    for_withdrawal=True,
                )
                ready.append(item)
            except (contracts.ContractError, OSError):
                published["blocked"].append(
                    {
                        "kind": item["kind"],
                        "name": item["name"],
                        "path": item["path"],
                        "reason": "Windows tree permissions cannot be preserved and replayed; preserved",
                    }
                )
        published["candidates"] = ready
    return {key: legacy[key] + published[key] for key in ("candidates", "blocked")}


def _seal_candidates(detected: Mapping[str, Any]) -> dict[str, Any]:
    candidates = []
    for item in detected["candidates"]:
        sealed = dict(item)
        if "before" not in sealed:
            sealed["before"] = snapshot(Path(item["path"]))
        if os.name == "posix" and sealed["before"]["type"] == "directory":
            resources = _vendor_resources(sealed) if sealed["kind"] == "trellis-uninstall" else {item["path"]: sealed}
            sealed["posix_tree_permissions_before"] = {
                path: _posix_tree_permissions(Path(path))
                for path, resource in resources.items() if resource["before"]["type"] == "directory"
            }
        candidates.append(sealed)
    return {"candidates": candidates, "blocked": detected["blocked"]}


def _observe_cleanup_darwin_metadata(
    target: Path, state: Mapping[str, Any], *, for_withdrawal: bool, allow_hardlinks: bool = True,
) -> str | dict[str, Any] | None:
    if state["type"] == "file":
        return _snapshot_darwin_file_provenance(target, state, allow_hardlinks=allow_hardlinks)
    if state["type"] == "directory":
        current, permissions, provenance = _snapshot_posix_tree_permissions(
            target, for_withdrawal=for_withdrawal,
        )
        if current != state:
            _fail("state-conflict", "cleanup tree differs from the sealed byte state")
        return _cleanup_darwin_tree_mark(permissions, provenance)
    _fail("state-conflict", "cleanup has no original native metadata to preserve")


def _cleanup_darwin_tree_mark(permissions: Mapping[str, list[int]], provenance: Mapping[str, str]) -> dict[str, Any]:
    return {
        "provenance": provenance,
        # A private copy need not share the original's owner. Replay uses
        # the original's separately sealed owner and group.
        "mode_digest": _digest({name: stat.S_IMODE(value[2]) for name, value in permissions.items()}),
    }


def _seal_cleanup_darwin_metadata(candidates: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    marks = {}
    for item in candidates:
        resources = (
            _vendor_resources(item) if item["kind"] == "trellis-uninstall"
            else {item["path"]: item}
        )
        for name, resource in resources.items():
            if resource["before"]["type"] == "absent":
                continue  # No original exists to copy or restore.
            mark = _observe_cleanup_darwin_metadata(
                Path(name), resource["before"], for_withdrawal=True,
            )
            if name in marks and marks[name] != mark:
                _fail("state-conflict", "overlapping cleanup operations disagree on native metadata")
            marks[name] = mark
    return marks


def _bound_cleanup_darwin_metadata(
    plan: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]], *, legacy_retry: bool = False,
) -> Mapping[str, Any] | None:
    if sys.platform != "darwin":
        return None
    payload = plan["payload"]
    if "darwin_metadata_before" not in payload and (legacy_retry or not candidates):
        return None
    marks = payload.get("darwin_metadata_before")
    if not isinstance(marks, Mapping) or marks.keys() != _cleanup_effect_paths(candidates):
        _fail("tree-permissions-unproven", _DARWIN_METADATA_UNPROVEN)
    return marks


def _check_cleanup_darwin_metadata(
    target: Path, state: Mapping[str, Any], marks: Mapping[str, Any] | None, *,
    source: str | None = None, for_withdrawal: bool = True, backup: bool = False,
) -> Any:
    if sys.platform != "darwin" or state["type"] == "absent":
        return None
    key = str(target) if source is None else source
    observed = _observe_cleanup_darwin_metadata(
        target, state, for_withdrawal=for_withdrawal, allow_hardlinks=not backup,
    )
    if marks is not None and (key not in marks or observed != marks[key]):
        _fail("backup-conflict" if backup else "tree-permissions-unproven", _DARWIN_METADATA_UNPROVEN)
    return observed


def _cleanup_file_options(marks: Mapping[str, Any] | None, path: str) -> dict[str, Any]:
    if sys.platform.startswith("linux"):
        return {"require_plain_linux_acl": True}
    return {} if marks is None else {"expected_darwin_provenance": (marks[path],)}


def _check_linux_cleanup_acl(path: Path, state: Mapping[str, Any]) -> None:
    if not sys.platform.startswith("linux"):
        return
    if state["type"] == "file":
        _require_plain_linux_file_acl(path)
    elif state["type"] == "directory":
        observed, _, _ = _snapshot_posix_tree_permissions(path, require_plain_linux_acl=True)
        if observed != state:
            _fail("state-conflict", "the cleanup tree changed during POSIX ACL observation")


def _check_linux_cleanup_acls(
    candidates: Sequence[Mapping[str, Any]], *, done: Collection[str] = (),
    progressed: Mapping[str, Any] | None = None,
) -> bool:
    """Prove access/default ACL absence, not the broader Linux v2 metadata contract."""
    if not sys.platform.startswith("linux"):
        return False
    checked: set[str] = set()
    for item in candidates:
        if item["path"] in done:
            continue
        resources = _vendor_resources(item) if item["kind"] == "trellis-uninstall" else {item["path"]: item}
        for path, resource in resources.items():
            advance = (progressed or {}).get(path)
            state = advance["after"] if advance is not None else resource["before"]
            if path not in checked and state["type"] != "absent":
                _check_linux_cleanup_acl(Path(path), state)
                checked.add(path)
    return bool(checked)


def plan_cleanup_legacy(
    roots: Sequence[Path],
    backup_root: Path,
    *,
    skills_root: Path,
    environ: Mapping[str, str],
    retirement_evidence: str | None = None,
) -> tuple[dict[str, Any], int]:
    vault = require_private_directory(_safe_path(backup_root), darwin_acl=True)
    home = _home(environ)
    selected = _roots(roots, vault, _protected_homes(home, environ))
    # Standalone cleanup always inspects the selected OMP domain.
    require_fixed_omp_agent_directory(environ)
    selections = _cleanup_selections(selected, vault, environ)
    _safe_path(skills_root)
    projects = []
    for root in selected:
        detected = detect_project_targets(root)
        ready = []
        for candidate in detected["candidates"]:
            if candidate["kind"] == "trellis-uninstall":
                from sbtd_trellis_uninstall import prepare_trellis_uninstall

                try:
                    candidate["trellis"] = prepare_trellis_uninstall(
                        root, environ=environ
                    )
                    if candidate["trellis"]["payload"]["status"] != "ready":
                        detected["blocked"].append(
                            {
                                "path": candidate["path"],
                                "kind": candidate["kind"],
                                "reason": candidate["trellis"]["payload"].get(
                                    "unavailable_code", "uninstall-unavailable"
                                ),
                            }
                        )
                        continue
                    resources = _vendor_resources(candidate)
                    candidate["vendor_modes_before"] = {
                        path: _mode_text(Path(path)) for path in resources
                    }
                    _vendor_modes(candidate["vendor_modes_before"], resources)
                    if os.name == "posix":
                        candidate["vendor_owners_before"] = {}
                        for path in _vendor_file_replays(resources):
                            observed = _posix_live_file(Path(path), candidate["vendor_modes_before"][path])
                            candidate["vendor_owners_before"][path] = [observed.st_uid, observed.st_gid]
                except (contracts.ContractError, OSError, ValueError) as error:
                    detected["blocked"].append(
                        {
                            "path": candidate["path"],
                            "kind": candidate["kind"],
                            "reason": getattr(error, "code", "uninstall-unavailable"),
                        }
                    )
                    continue
            ready.append(candidate)
        detected["candidates"] = ready
        projects.append(dict(_seal_candidates(detected), root=str(root)))
    shared = {
        "skills": _seal_candidates(_detect_cleanup_skills(skills_root)),
        "mcp": _seal_candidates(detect_mcp_targets(environ=environ)),
    }
    evidence = _descriptor_evidence(retirement_evidence, vault)
    _report, view, grafts = _merged_graft(selections, evidence, environ=environ)
    if view.get("stop_reason") == WINDOWS_STAGE_PRIVACY_REASON:
        refused, code = _rejection("plan", WINDOWS_STAGE_PRIVACY_REASON)
        return {**refused, "graftRetirement": view, "writes": False}, code
    standalone = _attach_graft(
        [project["candidates"] for project in projects]
        + [shared["skills"]["candidates"], shared["mcp"]["candidates"]],
        grafts,
    )
    payload = {
        "purpose": "cleanup-legacy",
        "created_at": _now(),
        "backup_root": str(vault),
        "home": str(home),
        "skills_root": str(skills_root),
        "projects": projects,
        "shared": shared,
        "graftRetirement": {
            "selections": _report["selections"],
            "evidence": evidence,
            "report": _report,
            "view": view,
            "candidates": _seal_candidates({"candidates": standalone, "blocked": []})[
                "candidates"
            ],
        },
    }
    plan = {"schema_version": 1, "payload": payload}
    _check_candidate_paths(plan, vault)
    candidates = _all_candidates(plan)
    retirement_block = None
    if _windows_vendor_overlap(plan):
        retirement_block = _WINDOWS_VENDOR_OVERLAP
    elif _windows_mixed_cleanup(candidates):
        retirement_block = _WINDOWS_MIXED_CLEANUP
    elif _unbound_vendor_overlap(plan):
        retirement_block = _VENDOR_OVERLAP_UNPROVEN
    elif any(item["reason"] == "vendor-mode-unproven" for item in _blocked(payload)):
        retirement_block = _VENDOR_MODE_UNPROVEN
    else:
        try:
            if sys.platform == "darwin":
                payload["darwin_metadata_before"] = _seal_cleanup_darwin_metadata(candidates)
            elif _check_linux_cleanup_acls(candidates):
                payload["linux_plain_acls"] = True
        except contracts.ContractError as error:
            if error.code not in {"tree-permissions-unproven", "linux-file-acl-unproven"}:
                raise
            retirement_block = _PREFLIGHT_REFUSALS[error.code]
        if retirement_block is None:
            retirement_block = _cleanup_retirement_block(plan, view, environ)
        if retirement_block is not None:
            payload["graftRetirement"]["blocked"] = True
    if retirement_block is None:
        try:
            _require_no_unfinished_rollback(vault, _cleanup_effect_paths(candidates))
        except contracts.ContractError as error:
            if error.code != "cleanup-plan-closed":
                raise
            retirement_block = _CLOSED_EXECUTION
    status = (
        "blocked"
        if _blocked(payload) or retirement_block is not None
        else ("planned" if candidates else "nothing-to-clean")
    )
    plan["plan_id"] = _digest(payload)
    notice = retirement_block
    if notice is None:
        if any(
            item.get("name") in published_retired_skill_fingerprints()
            for item in shared["skills"]["blocked"]
        ):
            notice = (
                "A retired Skill target blocks the batch. If a conflicting Skill is "
                "your own, preserve the whole directory outside the selected Skills "
                "root, then review and confirm a fresh cleanup plan."
            )
        elif view.get("stop") and status == "planned":
            notice = _LEGACY_ONLY_NOTICE
    destination = vault / f"cleanup-legacy-plan-{plan['plan_id']}.json"
    save_document(destination, plan, private_root=vault, darwin_acl=True)
    return {
        "mode": "cleanup-legacy",
        "phase": "plan",
        "status": status,
        "outsideClosedSet": "not-inspected",
        **({"reason": notice} if notice else {}),
        "plan_id": plan["plan_id"],
        "projects": [{"root": str(root), "status": status} for root in selected],
        "cleanup_legacy": {"plan": plan, "plan_path": str(destination)},
    }, 2 if status == "blocked" else 0


def _read_document_bytes(path: Path, *, vault: Path | None = None, darwin_acl: bool = False) -> bytes:
    _safe_path(path)
    if darwin_acl and sys.platform == "darwin":
        return read_file(path, darwin_private_root=path.parent if vault is None else vault)
    require_private_directory(path.parent)
    if os.name == "nt":
        if vault is not None:
            for parent in path.parents[1:]:
                if not parent.is_relative_to(vault):
                    break
                require_private_directory(parent)
        assert_private_file(path)
    return read_file(path)


def _decode_document(raw: bytes, id_key: str) -> dict[str, Any]:
    document = strict_json_object(raw)
    if (
        type(document.get("schema_version")) is not int
        or document["schema_version"] != 1
        or set(document) != {"schema_version", "payload", id_key}
    ):
        _fail("invalid-document", "unsupported cleanup document")
    if not isinstance(document["payload"], dict) or document[id_key] != _digest(
        document["payload"]
    ):
        _fail(
            "binding-violation",
            "cleanup document content does not match its identifier",
        )
    return document


def _read_document(
    path: Path, id_key: str, *, vault: Path | None = None, darwin_acl: bool = False,
) -> dict[str, Any]:
    return _decode_document(_read_document_bytes(path, vault=vault, darwin_acl=darwin_acl), id_key)


@contextmanager
def _cleanup_execution_lock(vault: Path, key: str) -> Iterator[None]:
    """Exclusive creation serializes writers without taking over stale locks."""
    if not _retirement()._is_sha256(key):
        _fail("binding-violation", "cleanup lock requires a sealed plan identity")
    lock = vault / f"cleanup-legacy-lock-{key}"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        _fail("cleanup-plan-busy", _CLEANUP_BUSY)
    except OSError:
        _fail("cleanup-lock-unavailable", "the private cleanup plan lock cannot be created")
    owned = None
    try:
        try:
            owned = os.fstat(descriptor)
            if not owned.st_ino or not stat.S_ISREG(owned.st_mode) or not os.path.samestat(owned, lock.lstat()):
                _fail("cleanup-lock-unavailable", "the private cleanup lock identity is unavailable")
        except OSError:
            _fail("cleanup-lock-unavailable", "the private cleanup lock identity cannot be read")
        yield
    finally:
        try:
            os.close(descriptor)
            current = lock.lstat()
            if owned is not None and owned.st_ino and os.path.samestat(owned, current):
                lock.unlink()
        except OSError:
            # Never remove another writer's lock or turn a published result
            # into a false no-write response. An unreleased lock blocks retries.
            pass


@contextmanager
def _locked_cleanup_plan(
    plan_path: Path, confirmation: str | None, phase: str, *,
    before_lock: Callable[[Mapping[str, Any], Path], None] | None = None,
) -> Iterator[tuple[dict[str, Any], Path]]:
    plan = _read_document(plan_path, "plan_id", darwin_acl=True)
    vault = require_private_directory(plan_path.parent)
    if str(vault) != plan["payload"]["backup_root"]:
        _fail("scope-conflict", "plan moved from its declared private evidence directory")
    if confirmation != plan["plan_id"]:
        _fail(
            "confirmation-required",
            "confirm the sealed plan_id; a composed confirmation digest is not a rollback id"
            if phase == "rollback" else "confirm this plan_id before cleanup",
        )
    key = _rollback_key(plan)
    if before_lock is not None:
        if _lstat(vault / f"cleanup-legacy-lock-{key}") is not None:
            _fail("cleanup-plan-busy", _CLEANUP_BUSY)
        before_lock(plan, vault)
    with _cleanup_execution_lock(vault, key):
        if not _retirement()._same_value(_read_document(plan_path, "plan_id", darwin_acl=True), plan):
            _fail("binding-violation", "cleanup plan changed while acquiring its lock")
        yield plan, vault


_CLEANUP_PREFLIGHT_ERRORS = (
    contracts.ContractError, TaskDataError, OSError, ValueError, KeyError, RuntimeError, TypeError,
)


def _rollback_paths(vault: Path, plan_id: str) -> tuple[Path, Path]:
    stem = f"cleanup-legacy-rollback-{plan_id}"
    return vault / f"{stem}.intent.json", vault / f"{stem}.json"


def _require_open_execution(vault: Path, plan_id: str) -> None:
    if any(_lstat(path) is not None for path in _rollback_paths(vault, plan_id)):
        _fail("cleanup-plan-closed", _CLOSED_EXECUTION)


def _cleanup_effect_paths(candidates: Sequence[Mapping[str, Any]]) -> set[str]:
    paths = {item["path"] for item in candidates}
    for item in candidates:
        if item["kind"] == "trellis-uninstall":
            paths.update(resource["path"] for resource in item["trellis"]["payload"]["resources"])
    return paths


def _read_rollback_pair(
    intent_path: Path, completion_path: Path, vault: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    intent = _read_document(intent_path, "intent_id", vault=vault, darwin_acl=True)
    binding = intent["payload"]
    required = {"plan_id", "cleanup_receipt_id"}
    if (
        not required <= binding.keys() or binding.keys() - required - {"targets"}
        or any(
            not isinstance(binding[key], str) or len(binding[key]) != 64
            or any(char not in "0123456789abcdef" for char in binding[key])
            for key in required
        )
    ):
        _fail("binding-violation", "rollback intent does not bind a plan and receipt")
    if "targets" in binding:
        targets = binding["targets"]
        if not isinstance(targets, list) or any(
            not isinstance(path, str) or not Path(path).is_absolute()
            or str(Path(path)) != path or ".." in Path(path).parts
            for path in targets
        ) or targets != sorted(set(targets)):
            _fail("binding-violation", "rollback intent does not bind canonical targets")
    if _lstat(completion_path) is None:
        return intent, None
    completed = _read_document(completion_path, "rollback_id", vault=vault, darwin_acl=True)
    if completed["payload"] != {**binding, "intent_id": intent["intent_id"]}:
        _fail("binding-violation", "rollback completion does not match its plan and intent")
    return intent, completed


def _require_no_unfinished_rollback(vault: Path, targets: set[str]) -> None:
    if not targets:
        return
    for intent_path in vault.iterdir():
        name = intent_path.name
        if not name.startswith("cleanup-legacy-rollback-") or not name.endswith(".intent.json"):
            continue
        completion_path = intent_path.with_name(name.removesuffix(".intent.json") + ".json")
        intent, completed = _read_rollback_pair(intent_path, completion_path, vault)
        if completed is not None:
            continue
        binding = intent["payload"]
        affected = binding.get("targets")
        if affected is None:
            # An older intent did not bind a restore set. Keep its whole sealed
            # footprint closed rather than infer which writes made it to disk.
            prior = _read_document(
                vault / f"cleanup-legacy-plan-{binding['plan_id']}.json", "plan_id", vault=vault, darwin_acl=True,
            )
            if (
                prior["plan_id"] != binding["plan_id"] or prior["payload"]["backup_root"] != str(vault)
                or _rollback_paths(vault, _rollback_key(prior))[0] != intent_path
            ):
                _fail("binding-violation", "rollback intent does not match its sealed plan")
            affected = _cleanup_effect_paths(_all_candidates(prior))
        if any(_cleanup_paths_overlap(Path(path), Path(target)) for path in affected for target in targets):
            _fail("cleanup-plan-closed", _CLOSED_EXECUTION)


def _reset_scope_id(payload: Mapping[str, Any]) -> str:
    # A restored file can have a new identity. That must not hide an
    # unfinished rollback, but identity still binds the confirmed plan.
    graft = payload["graftRetirement"]
    view = graft["view"]

    def without_identity(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return [
            {key: value for key, value in item.items() if key != "identity_before"}
            for item in candidates
        ]

    return _digest({
        **payload,
        "graftRetirement": {
            **graft,
            "candidates": without_identity(graft["candidates"]),
            "view": {**view, "candidates": without_identity(view["candidates"])},
        },
    })


def _rollback_key(plan: Mapping[str, Any]) -> str:
    payload = plan["payload"]
    return _reset_scope_id(payload) if payload.get("purpose") == "retirement-reset" else plan["plan_id"]


def _reset_plan_id(payload: dict[str, Any], vault: Path) -> str:
    # Keep unchanged failed attempts retryable. Only a proven rollback rolls
    # the same sealed scope forward; its earlier confirmations remain closed.
    payload.pop("previous_rollback_id", None)
    while True:
        scope_id = _reset_scope_id(payload)
        intent_path, completion_path = _rollback_paths(vault, scope_id)
        if _lstat(completion_path) is None:
            _require_open_execution(vault, scope_id)
            return _digest(payload)
        intent, completed = _read_rollback_pair(intent_path, completion_path, vault)
        if completed is None:
            _fail("cleanup-plan-closed", _CLOSED_EXECUTION)
        prior_id = intent["payload"]["plan_id"]
        prior = _read_document(
            vault / f"cleanup-legacy-plan-{prior_id}.json", "plan_id", vault=vault, darwin_acl=True,
        )
        if (
            prior["plan_id"] != prior_id
            or prior["payload"].get("purpose") != "retirement-reset"
            or _reset_scope_id(prior["payload"]) != scope_id
        ):
            _fail("binding-violation", "rollback completion does not match its sealed reset scope")
        payload["previous_rollback_id"] = completed["rollback_id"]


def _render(candidate: Mapping[str, Any], raw: bytes, *, vault: Path) -> bytes:
    graft = _graft_candidate(candidate)
    if graft is not None:
        raw = _retirement().render_candidate_bytes(raw, graft, vault=vault)
    if candidate["kind"] == "marker-blocks":
        return remove_marker_blocks(raw)
    if candidate["kind"] == "graft-retire":
        return raw
    if candidate["kind"] != "mcp-server-remove":
        _fail("unsupported-operation", "candidate is not a supported file edit")
    remove = (
        remove_toml_server_table
        if candidate["format"] == "toml"
        else remove_json_server_key
    )
    for key in candidate["keys"]:
        raw = remove(raw, key)
    return raw


def _goal(candidate: Mapping[str, Any], backup: Mapping[str, Any], *, vault: Path) -> dict[str, Any]:
    if candidate["kind"] == "graft-retire":
        # This is the same desired state sealed and rechecked before apply.
        return dict(candidate["desired"])
    if candidate.get("action") == "remove-file" or candidate["kind"] in {
        "directory-remove",
        "skill-directory",
        "trellis-uninstall",
    }:
        return {"type": "absent", "checksum": None}
    raw = read_file(Path(backup["path"]), backup["state"], darwin_private_root=vault)
    return {
        "type": "file",
        "checksum": hashlib.sha256(_render(candidate, raw, vault=vault)).hexdigest(),
    }


def _validate_cleanup_paths(
    plan: Mapping[str, Any], vault: Path, environ: Mapping[str, str],
    *, targets: Collection[str] | None = None, legacy_retry: bool = False,
) -> None:
    """Bind write paths without selecting candidates from current contents."""
    # Apply must also prove the session scope for plans without a Graft block.
    if targets is None:
        require_fixed_omp_agent_directory(environ)
    payload = plan["payload"]
    home = _home(environ)
    homes = _protected_homes(home, environ)
    # rc.2 sealed HOME before USERPROFILE; neither root may be a project.
    if all(payload["home"] != str(expected) for expected in (homes if legacy_retry else (home,))):
        _fail("scope-conflict", "cleanup HOME changed since the plan")
    roots = []
    for project in payload["projects"]:
        root = Path(project["root"])
        scope = {
            "trellis-uninstall": str(root / ".trellis"),
            "directory-remove": str(root / ".gitnexus"),
            "marker-blocks": str(root / "AGENTS.md"),
        }
        selected = [item for item in project["candidates"] if targets is None or item["path"] in targets]
        if targets is None or selected or scope["marker-blocks"] in targets:
            roots.append(root)
        for item in selected:
            if scope.get(item["kind"]) != item["path"] or (
                item["kind"] == "trellis-uninstall" and item["root"] != str(root)
            ):
                _fail("scope-conflict", "project cleanup path or operation is not allowed")
    if targets is None or roots:
        _roots(roots, vault, homes)
    skills = [
        item for item in payload["shared"]["skills"]["candidates"]
        if targets is None or item["path"] in targets
    ]
    if targets is None or skills:
        # The confirmed plan owns this selection; ambient settings cannot redirect it.
        skills_root = _safe_path(Path(payload["skills_root"]))
        published = published_retired_skill_fingerprints()
        for item in skills:
            if (
                item["kind"] != "skill-directory"
                or (
                    item["name"] not in RETIRED_SKILL_NAMES
                    and item.get("fingerprint") not in published.get(item["name"], ())
                )
                or Path(item["path"]) != skills_root / item["name"]
                or (
                    "windows_tree_before" in item
                    and (os.name != "nt" or item["name"] not in published)
                )
                or (item["name"] in published and os.name == "nt" and not item.get("windows_tree_before"))
            ):
                _fail("scope-conflict", "unknown shared Skill deletion")
    mcp = [
        item for item in payload["shared"]["mcp"]["candidates"]
        if targets is None or item["path"] in targets
    ]
    if mcp:
        locations = {
            (host, str(path), fmt) for host, path, fmt, _ in legacy_mcp_locations(
                environ, profile_targets=(Path(item["path"]) for item in mcp),
            )
        }
        for item in mcp:
            if item["kind"] != "mcp-server-remove" or (item["host"], item["path"], item["format"]) not in locations:
                _fail("scope-conflict", "legacy MCP target is outside the selected environment")
    _check_candidate_paths(plan, vault, targets=targets)


def _validate_scope(
    plan: Mapping[str, Any],
    done: Mapping[str, Any],
    progressed: Mapping[str, Any],
    environ: Mapping[str, str],
    *,
    legacy_retry: bool = False,
    rehearse_permissions: bool = False,
    darwin_metadata: Mapping[str, Any] | None = None,
) -> None:
    payload = plan["payload"]
    if payload.get("purpose") == "retirement-reset":
        _validate_retirement(plan, done, environ, darwin_metadata=darwin_metadata)
        return
    vault = require_private_directory(Path(payload["backup_root"]))
    _validate_cleanup_paths(plan, vault, environ, legacy_retry=legacy_retry)
    blocked = _blocked(payload)
    if any(item["reason"] == "vendor-mode-unproven" for item in blocked):
        _fail("vendor-mode-unproven", _VENDOR_MODE_UNPROVEN)
    if blocked:
        _fail(
            "blocked-target", "resolve blocked cleanup targets and generate a new plan"
        )
    if _windows_vendor_overlap(plan):
        _fail("windows-retirement-vendor-overlap", _WINDOWS_VENDOR_OVERLAP)
    if not legacy_retry and _unbound_vendor_overlap(plan):
        _fail("vendor-overlap-unproven", _VENDOR_OVERLAP_UNPROVEN)

    def compare(sealed, detected):
        if detected["blocked"]:
            _fail("blocked-target", "current target inspection is blocked")

        def selected_identity(item):
            return {
                key: value for key, value in item.items()
                if key not in _COMPARE_SKIP or key == "before" and "fingerprint" in item
            }

        remaining = {
            item["path"]: selected_identity(item)
            for item in sealed
            if item["path"] not in done and item["path"] not in progressed
        }
        # A receipt-proven vendor transition fully explains why a pending
        # candidate no longer matches its sealed detection; every other path
        # keeps the exact sealed comparison, and the pending path is still
        # held to its recorded transition state below.
        if remaining != {
            item["path"]: selected_identity(item)
            for item in detected["candidates"]
            if item["path"] not in progressed
        }:
            _fail(
                "scope-conflict",
                "cleanup candidates differ from current scoped detection",
            )

    for project in payload["projects"]:
        compare(project["candidates"], detect_project_targets(Path(project["root"])))
    compare(
        payload["shared"]["skills"]["candidates"],
        _detect_cleanup_skills(Path(payload["skills_root"])),
    )
    compare(payload["shared"]["mcp"]["candidates"], detect_mcp_targets(environ=environ))
    for candidate in _all_candidates(plan):
        path = candidate["path"]
        # Pending targets sit at their sealed before-state, or exactly at the
        # expected_after a successful vendor transition recorded for them.
        completed = done.get(path)
        if completed is not None:
            _retired_matches(
                completed, check_mode=not legacy_retry or "mode_after" in completed,
                darwin_metadata=darwin_metadata,
            )
            continue
        if candidate["kind"] == "trellis-uninstall":
            _preflight_vendor(
                candidate, vault, legacy_retry=legacy_retry, rehearse_permissions=rehearse_permissions,
                darwin_metadata=darwin_metadata,
            )
        advance = progressed.get(path)
        allowed = advance["after"] if advance is not None else candidate["before"]
        if snapshot(Path(path)) != allowed:
            _fail("state-conflict", "cleanup target changed after plan or prior receipt")
    _recheck_graft(
        plan, purpose="cleanup", done=done, progressed=progressed, environ=environ,
        darwin_metadata=darwin_metadata,
    )


def _graft_index(plan: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    index = {}
    for item in _all_candidates(plan):
        graft = _graft_candidate(item)
        if graft is not None:
            path = graft.get("path")
            if not isinstance(path, str) or graft.get("before") != item["before"] or (
                path != item["path"] and
                not _same_entry(_safe_path(Path(path)), _safe_path(Path(item["path"])))
            ):
                _fail("binding-violation", "a composed retirement target differs from its cleanup entry or state")
            index[path] = _graft_identity(graft)
    return index




def _bound_launchers(launchers: Any, vault: Path, config_paths: set[str]) -> list[str]:
    if not isinstance(launchers, list):
        _fail("invalid-document", "retirement launchers are not a list")
    bound = []
    for item in launchers:
        path = _safe_path(Path(item))
        text = str(path)
        if text != item:
            _fail("scope-conflict", "retirement launcher path is not canonical")
        if path.is_relative_to(vault) or vault.is_relative_to(path):
            _fail("scope-conflict", "retirement launcher overlaps the private vault")
        if text in config_paths:
            _fail("scope-conflict", "a config target cannot be disguised as a launcher")
        bound.append(text)
    return bound


def _bound_replacement_roots(roots: Any, vault: Path | None) -> list[str]:
    if not isinstance(roots, list):
        _fail("invalid-document", "retirement replacement roots are not a list")
    bound = []
    for item in roots:
        path = _owned_path(item)
        if str(path) != item or (vault is not None and _cleanup_paths_overlap(path, vault)):
            _fail("scope-conflict", "a retirement replacement root is not canonical or overlaps the private vault")
        bound.append(str(path))
    return bound


def _bound_projects(projects: Any, vault: Path | None, homes: Sequence[Path]) -> list[str]:
    if not isinstance(projects, list):
        _fail("invalid-document", "retirement projects are not a list")
    if not projects:
        return []
    roots = []
    for item in projects:
        path = _safe_path(Path(item))
        if str(path) != item:
            _fail("scope-conflict", "retirement project path is not canonical")
        roots.append(path)
    return [str(root) for root in _roots(roots, vault, homes)]


def _bound_reset_selections(
    plan: Mapping[str, Any], environ: Mapping[str, str], vault: Path
) -> dict[str, Any]:
    """Reject an untrusted reset plan whose domain is not the active environment."""
    payload = plan["payload"]
    stored = payload.get("selections")
    graft = payload.get("graftRetirement") or {}
    if (
        not isinstance(stored, dict) or stored != graft.get("selections")
        or not _SELECTION_KEYS <= stored.keys() or stored.keys() - _SELECTION_KEYS - _RESET_OBSERVATION_KEYS
    ):
        _fail("binding-violation", "retirement selections are not bound to the plan")
    if stored.get("vault") != str(vault):
        _fail("scope-conflict", "retirement vault is not the active private vault")
    host = stored.get("host")
    if host not in (None, "codex", "omp"):
        _fail("scope-conflict", "retirement host is not the active domain")
    home = _home(environ)
    if "retirement_home" in payload and payload["retirement_home"] != str(home):
        _fail("scope-conflict", "standalone retirement HOME differs from the selected account")
    if "retirement_context" in payload:
        from sbtd_launcher_retirement import retirement_source_context

        if payload["retirement_context"] != retirement_source_context(host, home, environ):
            _fail("scope-conflict", "standalone retirement source context changed")
    active = {
        item["role"]: item["path"] for item in _domain_paths(host, home, environ)
    }
    configs = stored.get("configs")
    if not isinstance(configs, list):
        _fail("invalid-document", "retirement configs are not a list")
    seen: set[str] = set()
    for item in configs:
        if not isinstance(item, Mapping) or set(item) != {"role", "path"}:
            _fail("invalid-document", "retirement config is not a current domain")
        role = item["role"]
        if role not in active or role in seen:
            _fail("scope-conflict", "retirement config is outside the active host domain")
        seen.add(role)
        if item["path"] != str(_safe_path(Path(active[role]))):
            _fail("scope-conflict", "retirement config path is not the active domain target")
    projects = _bound_projects(stored.get("projects"), vault, _protected_homes(home, environ))
    if projects != stored.get("projects"):
        _fail("scope-conflict", "retirement project selection is not the active domain")
    if "observation_roots" in stored and (
        _bound_projects(stored["observation_roots"], vault, _protected_homes(home, environ)) != stored["observation_roots"]
        or not set(projects) <= set(stored["observation_roots"])
    ):
        _fail("scope-conflict", "retirement observation roots do not cover the selected writable projects")
    reserved = set(active.values())
    if "omp-mcp" in active:
        reserved.add(str(Path(active["omp-mcp"]).with_name(".mcp.json")))
    launchers = _bound_launchers(stored.get("retiring_launchers"), vault, reserved)
    if launchers != stored.get("retiring_launchers"):
        _fail("scope-conflict", "retirement launcher selection is not canonical")
    if "replacement_roots" in stored:
        _bound_replacement_roots(stored["replacement_roots"], vault)
    return stored


def _bound_cleanup_selections(
    plan: Mapping[str, Any], environ: Mapping[str, str], vault: Path
) -> list[dict[str, Any]]:
    payload = plan["payload"]
    expected = _cleanup_selections(
        [Path(project["root"]) for project in payload["projects"]], vault, environ
    )
    graft = payload.get("graftRetirement") or {}
    report_selections = (graft.get("report") or {}).get("selections")
    if graft.get("selections") != expected or (
        report_selections is not None and report_selections != expected
    ):
        _fail("scope-conflict", "retirement selections do not match the active domain")
    return expected


def _allowed_graft_paths(selections: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> set[str]:
    groups = [selections] if isinstance(selections, Mapping) else list(selections)
    allowed = set()
    for item in groups:
        allowed.update(config["path"] for config in item.get("configs") or [])
        allowed.update(str(Path(root) / "AGENTS.md") for root in item.get("projects") or [])
    return allowed


def _assert_graft_domain(plan: Mapping[str, Any], allowed: set[str]) -> None:
    for path in _graft_index(plan):
        if path not in allowed:
            _fail("scope-conflict", "retirement target is outside the active domain")


def _assert_graft_backups(plan: Mapping[str, Any], vault: Path) -> None:
    for item in _all_candidates(plan):
        graft = _graft_candidate(item)
        if not isinstance(graft, Mapping) or graft.get("backup_ref") is None:
            continue
        backup = graft["backup_ref"]
        if not isinstance(backup, Mapping) or set(backup) != {"path", "state"}:
            _fail("binding-violation", "retirement original is not a backup reference")
        path = _safe_path(Path(backup["path"]))
        if not path.is_relative_to(vault) or path == Path(str(graft.get("path"))):
            _fail("scope-conflict", "retirement original is outside the private vault")
        if snapshot(path) != backup["state"]:
            _fail("backup-conflict", "retirement original does not match its recorded state")


def _recheck_graft(
    plan: Mapping[str, Any],
    *,
    purpose: str,
    done: Mapping[str, Any],
    progressed: Mapping[str, Any] | None = None,
    environ: Mapping[str, str],
    darwin_metadata: Mapping[str, Any] | None = None,
) -> None:
    """Compare the sealed candidate to a fresh inspection. Do not adopt the fresh one."""
    payload = plan["payload"]
    sealed = payload.get("graftRetirement")
    # An older plan cannot gain retirement writes, but a legacy deletion still
    # cannot remove a dangling registration from an already selected target.
    if sealed is None:
        if _graft_index(plan):
            _fail("binding-violation", "retirement candidates require a sealed inspection")
        if _unproven_mcp_removal(plan, environ, done, progressed or {}):
            _fail("retirement-cleanup-overlap", _PRESERVED_MCP_OVERLAP)
        pending = [item for item in _all_candidates(plan) if item["path"] not in done]
        if _registration_footprint_overlap(plan, pending, environ, {}):
            _fail("registration-cleanup-overlap", _PRESERVED_REGISTRATION_OVERLAP)
        if conflict := _cleanup_retirement_conflict(plan, pending, done, progressed or {}, environ):
            _fail(conflict, _PREFLIGHT_REFUSALS[conflict])
        return
    if not isinstance(sealed, dict):
        _fail("invalid-document", "retirement block is not an object")
    sealed_view = sealed.get("view") or {}
    if purpose == "cleanup" and (
        sealed.get("blocked") or (os.name == "nt" and sealed_view.get("stop"))
    ):
        _fail("blocked-target", "the sealed retirement inspection is blocked")
    vault = require_private_directory(Path(payload["backup_root"]))
    if purpose == "reset":
        selections = [_bound_reset_selections(plan, environ, vault)]
        allowed = _allowed_graft_paths(selections[0])
    else:
        selections = _bound_cleanup_selections(plan, environ, vault)
        allowed = _allowed_graft_paths(selections)
    evidence = sealed.get("evidence") or []
    if not isinstance(evidence, list):
        _fail("invalid-document", "retirement evidence is not a list")
    evidence = _evidence_bindings(evidence, vault)
    _assert_graft_domain(plan, allowed)
    _assert_graft_backups(plan, vault)
    for item in _all_candidates(plan):
        path = item["path"]
        if _graft_candidate(item) is not None and path in done:
            _preflight_restore_row(
                done[path], item, vault, allowed, rehearse_permissions=False, darwin_metadata=darwin_metadata,
            )
    if purpose == "reset":
        from sbtd_onboard_retirement import _onboard_retirement_view

        _report, view, _ = _onboard_retirement_view(selections[0], evidence, environ=environ)
        candidates = _actionable_graft(view)
        if view.get("stop"):
            _fail("blocked-target", "retirement inspection is blocked")
    else:
        _report, view, candidates = _merged_graft(selections, evidence, environ=environ)
        reason = _cleanup_retirement_block(plan, view, environ, done=done, progressed=progressed)
        if reason == _PRESERVED_MCP_OVERLAP:
            _fail("retirement-cleanup-overlap", reason)
        if reason == _PRESERVED_REGISTRATION_OVERLAP:
            _fail("registration-cleanup-overlap", reason)
        if reason == _OMP_RETIREMENT_SCOPE_UNPROVEN:
            _fail("omp-retirement-scope-unproven", reason)
        if reason == _ROLLBACK_LAUNCHER_OVERLAP:
            _fail("rollback-launcher-overlap", reason)
        if reason == _PRESERVED_LAUNCHER_OVERLAP:
            _fail("preserved-launcher-overlap", reason)
        if reason is not None:
            _fail("blocked-target", reason)
        original_blocked = _blocked_graft_paths(sealed_view)
        if view.get("stop"):
            live_blocked = _blocked_graft_paths(view)
            if original_blocked is None or live_blocked is None or not (
                live_blocked <= original_blocked if done else live_blocked == original_blocked
            ):
                _fail("scope-conflict", "the blocked retirement scope changed after confirmation")
        elif sealed_view.get("stop") and not done:
            _fail("scope-conflict", "the blocked retirement scope changed after confirmation")
    skip = done.keys() | (progressed or {}).keys()
    skip |= {
        graft["path"] for item in _all_candidates(plan)
        if item["path"] in skip and (graft := _graft_candidate(item)) is not None
    }
    fresh = {
        str(candidate["path"]): _graft_identity(candidate)
        for candidate in candidates
        if candidate["path"] not in skip
    }
    sealed_index = {
        path: identity
        for path, identity in _graft_index(plan).items()
        if path not in skip
    }
    if sealed_index != fresh:
        _fail("scope-conflict", "retirement candidates differ from current inspection")


def _validate_retirement_plan(plan: Mapping[str, Any], vault: Path) -> None:
    payload = plan["payload"]
    if payload.get("stop") or payload["projects"] or any(
        payload["shared"][kind]["candidates"] or payload["shared"][kind]["blocked"]
        for kind in ("skills", "mcp")
    ):
        _fail("blocked-target", "a retirement-only plan cannot carry other cleanup")
    if payload.get("backup_root") != str(vault):
        _fail("scope-conflict", "retirement plan differs from the selected vault")
    if plan["plan_id"] != _reset_plan_id(dict(payload), vault):
        _fail("binding-violation", "reset execution is not bound to the current rollback history")


def _validate_retirement(
    plan: Mapping[str, Any], done: Mapping[str, Any], environ: Mapping[str, str],
    *, darwin_metadata: Mapping[str, Any] | None,
) -> None:
    vault = require_private_directory(Path(plan["payload"]["backup_root"]))
    _validate_retirement_plan(plan, vault)
    _check_candidate_paths(plan, vault)
    _recheck_graft(plan, purpose="reset", done=done, environ=environ, darwin_metadata=darwin_metadata)
    for candidate in _all_candidates(plan):
        if candidate["path"] not in done and snapshot(Path(candidate["path"])) != candidate["before"]:
            _fail("state-conflict", "retirement target changed after the plan")


def _vendor_resources(candidate: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    from sbtd_trellis_uninstall import _bound_resource_path, _checked_state

    prepared = candidate["trellis"]
    payload = prepared["payload"]
    root = _safe_path(Path(candidate["root"]))
    if (
        payload.get("root") != str(root)
        or payload.get("status") != "ready"
        or prepared.get("prepared_id") != _digest(payload)
        or not isinstance(payload.get("resources"), list)
    ):
        _fail("binding-violation", "vendor preparation is not bound to the project")
    resources = {}
    paths: set[Path] = set()
    ids = set()
    for resource in payload["resources"]:
        if not isinstance(resource, Mapping):
            _fail("binding-violation", "a prepared vendor resource is malformed")
        path = _safe_path(_bound_resource_path(root, resource))
        identity = resource.get("resource_id")
        if path in paths or not isinstance(identity, str) or identity in ids:
            _fail("binding-violation", "prepared vendor resources repeat a path or identifier")
        kind = resource.get("kind")
        before = _checked_state(resource.get("before"))
        after = _checked_state(resource.get("expected_after"))
        if (
            (kind == "vendor-trellis-dir") != (str(path) == candidate["path"])
            or kind not in {"vendor-delete", "vendor-scrub", "vendor-trellis-dir", "vendor-prune-dir"}
            or before["type"] == "absent"
            or (kind in {"vendor-trellis-dir", "vendor-prune-dir"} and before["type"] != "directory")
            or (kind == "vendor-scrub" and before["type"] != "file")
            or after["type"] != ("file" if kind == "vendor-scrub" else "absent")
        ):
            _fail("binding-violation", "a prepared vendor resource has an unsupported transition")
        resources[str(path)] = resource
        paths.add(path)
        ids.add(identity)
    if candidate["path"] not in resources:
        _fail("binding-violation", "vendor preparation omits the selected .trellis directory")
    return resources


def _vendor_modes(
    modes: Any, resources: Mapping[str, Mapping[str, Any]], *, state: str = "before",
) -> Mapping[str, str | None]:
    if not isinstance(modes, Mapping) or modes.keys() != resources.keys():
        _fail("vendor-mode-unproven", _VENDOR_MODE_UNPROVEN)
    for path, mode in modes.items():
        if resources[path][state]["type"] == "absent":
            valid = mode is None
        else:
            valid = isinstance(mode, str) and len(mode) == 4 and all(char in "01234567" for char in mode)
        if not valid:
            _fail("vendor-mode-unproven", _VENDOR_MODE_UNPROVEN)
    return modes


def _vendor_file_replays(resources: Mapping[str, Mapping[str, Any]]) -> list[str]:
    # A pruned directory restores its own children; only direct file replays use write_file.
    directories = [
        Path(path) for path, resource in resources.items() if resource["before"]["type"] == "directory"
    ]
    return [
        path for path, resource in resources.items() if resource["before"]["type"] == "file"
        and not any(Path(path).is_relative_to(directory) for directory in directories)
    ]


def _vendor_owners(
    candidate: Mapping[str, Any], resources: Mapping[str, Mapping[str, Any]], *, legacy_retry: bool,
) -> Mapping[str, list[int]]:
    if os.name != "posix":
        return {}
    owners = candidate.get("vendor_owners_before")
    if owners is None and legacy_retry:
        return {}
    if not isinstance(owners, Mapping) or set(owners) != set(_vendor_file_replays(resources)):
        _fail("posix-owner-unproven", _POSIX_OWNER_UNPROVEN)
    for owner in owners.values():
        _posix_owner(owner)
    return owners


def _bound_tree_permissions(
    candidate: Mapping[str, Any], resources: Mapping[str, Mapping[str, Any]] | None = None,
    *, legacy_retry: bool = False,
) -> Mapping[str, Mapping[str, list[int]]]:
    if os.name != "posix":
        return {}
    if resources is None:
        resources = {candidate["path"]: candidate}
    directories = {path for path, resource in resources.items() if resource["before"]["type"] == "directory"}
    bound = candidate.get("posix_tree_permissions_before")
    if not directories or (bound is None and legacy_retry):
        return {}
    if not isinstance(bound, dict) or bound.keys() != directories:
        _fail("posix-tree-permissions-unproven", _POSIX_TREE_UNPROVEN)
    for members in bound.values():
        if not isinstance(members, dict) or "." not in members or any(
            not isinstance(value, list) or len(value) != 3
            or any(type(part) is not int or part < 0 for part in value)
            or not (stat.S_ISDIR(value[2]) or stat.S_ISREG(value[2]))
            or (relative == "." and not stat.S_ISDIR(value[2]))
            for relative, value in members.items()
        ):
            _fail("posix-tree-permissions-unproven", _POSIX_TREE_UNPROVEN)
    return bound


def _check_tree_permissions(path: Path, expected: Mapping[str, list[int]]) -> None:
    if _posix_tree_permissions(path) != expected:
        _fail("state-conflict", "a cleanup directory's owner, group or mode changed")


def _vendor_backup_path(vault: Path, candidate: Mapping[str, Any], index: int) -> Path:
    return vault / candidate["trellis"]["prepared_id"] / "resources" / f"{index:03d}"


def _preflight_vendor(
    candidate: Mapping[str, Any], vault: Path, *, legacy_retry: bool = False,
    require_backups: bool = False,
    rehearse_permissions: bool = False,
    descendant_modes: Mapping[str, str] | None = None,
    composed: Mapping[str, Mapping[str, Any]] | None = None,
    darwin_metadata: Mapping[str, Any] | None = None,
    before_live: Callable[[], None] | None = None,
    backup_observations: list[_DarwinCutoverObservation] | None = None,
    live_observations: list[_DarwinCutoverObservation] | None = None,
) -> None:
    resources = _vendor_resources(candidate)
    mode_bound = not (legacy_retry and "vendor_modes_before" not in candidate)
    modes = _vendor_modes(candidate.get("vendor_modes_before"), resources) if mode_bound else {}
    owners = _vendor_owners(candidate, resources, legacy_retry=legacy_retry)
    tree_permissions = _bound_tree_permissions(candidate, resources, legacy_retry=legacy_retry)
    if owners and not mode_bound:
        _fail("vendor-mode-unproven", _VENDOR_MODE_UNPROVEN)
    # Finish every recursive original read before checking the live footprint.
    for index, (path, resource) in enumerate(resources.items()):
        backup = _vendor_backup_path(vault, candidate, index)
        if require_backups or os.path.lexists(backup):
            original = {
                "before": resource["before"], "mode_before": modes.get(path),
                "backup_ref": {"path": str(backup), "state": resource["before"]},
            }
            if descendant_modes is not None and path in descendant_modes:
                original["descendant_modes_digest_before"] = descendant_modes[path]
            _preflight_backup(
                original, vault, Path(path), check_mode=mode_bound, darwin_metadata=darwin_metadata,
                observations=backup_observations,
            )
    if before_live is not None:
        before_live()
    for path, resource in resources.items():
        target = Path(path)
        # The live descriptor walk is POSIX; only its private-vault checks are Darwin-specific.
        observed = (
            snapshot(target) if live_observations is None else
            _snapshot_darwin_observed(target, observations=live_observations)
        )
        if observed != resource["before"] or (mode_bound and _mode_text(target) != modes[path]):
            _fail("state-conflict", "a vendor target changed after its pre-state was recorded")
        if path in tree_permissions:
            _check_tree_permissions(target, tree_permissions[path])
        _check_cleanup_darwin_metadata(target, resource["before"], darwin_metadata)
        _check_linux_cleanup_acl(target, resource["before"])
        if descendant_modes is not None and path in descendant_modes:
            if _descendant_modes_digest(target) != descendant_modes[path]:
                _fail("state-conflict", "a vendor target's descendant modes changed before execution")
        if path in owners:
            _posix_live_file(target, modes[path], owners[path])
            if rehearse_permissions:
                preflight_posix_permissions(
                    target, _posix_owner(owners[path]), int(modes[path], 8),
                    **_cleanup_file_options(darwin_metadata, path),
                )
        if composed is not None and path in composed:
            _retirement()._candidate_stat(composed[path], target)


def _vendor_transitions(
    candidate: Mapping[str, Any], row: Mapping[str, Any], vault: Path, *, legacy_retry: bool = False,
    darwin_metadata: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per-path effects of a succeeded vendor uninstall, bound to the plan.
    The receipt's vendor outcome proves a transition only when it is bound to
    the plan's sealed prepared resources: identical roots and prepared
    identity, a successful zero vendor exit, exact per-resource identity
    (resource id, kind, relative path, derived successful status) and
    ``before``/``expected_after`` states, an immutable original backup inside
    the private vault for every resource, and no unlisted, duplicated or
    omitted path or resource identifier.
    """
    outcome = row.get("vendor")
    prepared = candidate["trellis"]
    if (
        not isinstance(outcome, Mapping)
        or outcome.get("status") != "removed"
        or type(outcome.get("exit")) is not int
        or outcome.get("exit") != 0
        or outcome.get("prepared_id") != prepared.get("prepared_id")
        or outcome.get("root") != candidate["root"]
    ):
        _fail("binding-violation", "receipt vendor outcome is not bound to the plan")
    if not isinstance(outcome.get("results"), list):
        _fail("binding-violation", "receipt vendor results must be a list")
    resources = _vendor_resources(candidate)
    mode_bound = not (
        legacy_retry and "vendor_modes_before" not in candidate and "vendor_modes_after" not in row
    )
    modes_before = _vendor_modes(candidate.get("vendor_modes_before"), resources) if mode_bound else {}
    modes_after = (
        _vendor_modes(row.get("vendor_modes_after"), resources, state="expected_after") if mode_bound else {}
    )
    owners = _vendor_owners(candidate, resources, legacy_retry=legacy_retry)
    # Forward retry may retain an old receipt with mode-only evidence.
    tree_permissions = _bound_tree_permissions(candidate, resources, legacy_retry=True)
    descendant_modes = row.get("vendor_descendant_modes_before", {})
    if not isinstance(descendant_modes, Mapping) or (
        "vendor_descendant_modes_before" in row
        and descendant_modes.keys() != {
            path for path, resource in resources.items() if resource["before"]["type"] == "directory"
        }
    ) or descendant_modes.get(candidate["path"]) != row.get("descendant_modes_digest_before"):
        _fail("binding-violation", "vendor descendant mode evidence does not match the prepared footprint")
    backup_paths = {
        path: _vendor_backup_path(vault, candidate, index)
        for index, path in enumerate(resources)
    }
    transitions: dict[str, dict[str, Any]] = {}
    seen_ids = set()
    for result in outcome["results"]:
        if not isinstance(result, Mapping):
            _fail("binding-violation", "a receipt vendor result is malformed")
        path = result.get("path")
        resource = resources.get(path)
        if resource is None or path in transitions:
            _fail(
                "binding-violation",
                "receipt vendor outcome lists an unbound or repeated path",
            )
        expected_after = resource.get("expected_after")
        if not isinstance(expected_after, Mapping):
            _fail("binding-violation", "a prepared vendor resource is malformed")
        successful = "removed" if expected_after.get("type") == "absent" else "scrubbed"
        if (
            result.get("resource_id") != resource.get("resource_id")
            or result.get("resource_id") in seen_ids
            or result.get("kind") != resource.get("kind")
            or result.get("relative") != resource.get("relative")
            or result.get("status") != successful
            or result.get("before") != resource["before"]
            or result.get("after") != expected_after
        ):
            _fail(
                "binding-violation",
                "receipt vendor result differs from the prepared transition",
            )
        seen_ids.add(result["resource_id"])
        backup = result.get("backup_ref")
        if not isinstance(backup, Mapping) or backup.get("path") != str(backup_paths[path]):
            _fail("binding-violation", "vendor backup is not bound to the prepared resource")
        transition = {
            "path": path,
            "before": resource["before"],
            "after": result["after"],
            "backup_ref": backup,
        }
        if mode_bound:
            transition.update(mode_before=modes_before[path], mode_after=modes_after[path])
        owner = owners.get(path)
        if owner is not None:
            transition.update(posix_owner=owner, posix_owner_after=owner if expected_after["type"] == "file" else None)
        if "identity_after" in result:
            identity = result["identity_after"]
            if (
                not mode_bound or not isinstance(identity, list) or len(identity) != 4
                or any(type(value) is not int for value in identity) or not identity[1]
                or expected_after["type"] != "file" or result.get("mode_after") != modes_after[path]
                or owner is None or result.get("posix_owner_after") != owner
            ):
                _fail("binding-violation", "vendor transition has invalid file identity evidence")
            transition["identity_after"] = identity
        if path in descendant_modes:
            transition["descendant_modes_digest_before"] = descendant_modes[path]
        if path in tree_permissions:
            transition["posix_tree_permissions_before"] = tree_permissions[path]
        _preflight_backup(transition, vault, Path(path), check_mode=mode_bound, darwin_metadata=darwin_metadata)
        transitions[path] = transition
    if len(transitions) != len(resources):
        _fail("binding-violation", "receipt vendor outcome omits a prepared path")
    return {path: transitions[path] for path in resources}


def _retirement_options(
    item: Mapping[str, Any], plan_id: str, index: int, vault: Path,
    advance: Mapping[str, Any] | None = None, *, darwin_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    path = Path(item["path"])
    graft = _graft_candidate(item)
    backup_path = (
        vault / plan_id / "cleanup" / f"{index:03d}" if advance is None
        else Path(advance["backup_ref"]["path"])
    )
    return {
        "scope": path.parent,
        "vault": vault,
        "expected": {
            **item["before"], "mode": graft["mode"],
            **({"windows_acl_digest": graft["windows_acl_digest"]} if os.name == "nt" else {}),
            **({"posix_owner": graft["posix_owner"]} if os.name == "posix" else {}),
            **({"darwin_provenance": darwin_metadata[str(path)]} if darwin_metadata is not None else {}),
        },
        "receipt_path": vault / plan_id / "retirement" / f"{index:03d}.json",
        "backup_path": backup_path,
        "plan_id": plan_id,
    }


def _composed_retirement(
    item: Mapping[str, Any], options: Mapping[str, Any], advance: Mapping[str, Any] | None,
    *, publish: bool = False, completion: Mapping[str, Any] | None = None,
    before_write: Callable[[], None] | None = None,
) -> dict[str, Any] | None:
    module = _retirement()
    receipt, vault = options["receipt_path"], options["vault"]
    intent, completed, saved = module._journal(receipt, vault, completion)
    if not publish and intent is None and completed is None:
        return None
    target = Path(item["path"])
    graft = _graft_candidate(item)
    original = read_file(options["backup_path"], item["before"], darwin_private_root=vault)
    content = _render(item, original, vault=vault)
    desired = {"type": "file", "checksum": hashlib.sha256(content).hexdigest()}
    # The original Graft proof keeps its spelling; the journal binds the
    # actual cleanup entry and the combined output under the same plan.
    candidate = {**graft, "path": item["path"], "target": item["path"], "desired": desired}
    binding = module._candidate_binding(
        candidate, target, options["scope"], vault, options["expected"], receipt,
        options["backup_path"], options["plan_id"],
    )
    identity = graft["identity_before"]
    publication = binding
    if advance is not None:
        identity = advance.get("identity_after")
        if (
            os.name != "posix" or identity is None
            or advance.get("posix_owner") != binding["posix_owner"]
            or advance.get("posix_owner_after") != binding["posix_owner"]
        ):
            _fail("state-conflict", "vendor transition does not prove the publication identity and owner")
        publication = {
            "before": advance["after"], "mode_before": advance["mode_after"],
            "posix_owner": advance["posix_owner_after"],
        }
        binding["publication"] = publication
        binding["mode_after"] = publication["mode_before"]
        if "darwin_provenance" in binding:
            publication = {**publication, "darwin_provenance": binding["darwin_provenance"]}
    if intent is not None and intent["identity_before"] != identity:
        _fail("binding-violation", "composed retirement intent does not match the approved file identity")
    if advance is not None and intent is not None and completed is None:
        if not module._same_value(intent["transition"], binding):
            _fail("binding-violation", "retirement intent does not match the sealed plan resource")
        if not module._original_matches(target, publication, identity):
            module._interrupted(receipt)
        module._verified_backup(binding, vault, target)
        outcome = {"result": "retryable-before", "writes": 0}
    else:
        outcome = module._outcome(target, receipt, vault, binding, intent, completed, saved)
    if not publish or (outcome is not None and outcome["result"] == "skipped-complete"):
        return outcome
    observed = module._candidate_stat({"identity_before": identity}, target)
    if not module._original_matches(target, publication, identity):
        _fail("state-conflict", "composed retirement original changed before publication")
    retained = module._verified_backup(binding, vault, target)
    intent_path = module._intent_path(receipt)
    if intent is None:
        intent = {"schema": module._INTENT_SCHEMA, "transition": binding, "identity_before": identity}
        document = module._record(intent, "intent_id")
        save_document(intent_path, document, private_root=vault, darwin_acl=True)
        if not module._same_value(module._optional_document(intent_path, vault), document):
            _fail("binding-violation", "saved retirement intent differs from the sealed transition")
    measured = None

    def on_commit(observation: os.stat_result | str) -> None:
        nonlocal measured
        measured = module._committed_retirement(intent, observation, receipt, vault, save_document)

    try:
        if not module._original_matches(target, publication, identity):
            module._interrupted(receipt)
        mode = publication["mode_before"]
        guard = module._publication_guard(target, observed, mode, binding.get("windows_acl_digest"))
        if os.name == "nt":
            guard.update(windows_permissions=retained, windows_mode=int(mode, 8), on_commit=on_commit)
        elif os.name == "posix":
            guard.update(posix_owner=_posix_owner(publication["posix_owner"]), on_commit=on_commit)
        guard.update(module._native_file_write_options(binding))
        guard.update(module._retirement_guards(intent, receipt, vault, lambda: measured))
        if before_write is not None:
            guard["before_publish"] = before_write
        write_file(target, content, publication["before"], scope=options["scope"], **guard)
        if measured is None:
            _fail("retirement-interrupted", "retirement has no native publication witness")
        body = measured["completion_body"]
        if not module._matches_after(target, body):
            _fail("state-conflict", "composed retirement did not preserve its intended bytes and permissions")
    except (contracts.ContractError, OSError) as error:
        if measured is not None:
            details = {**(getattr(error, "details", None) or {}), "writes": 1, "retirement_outcome": measured}
            if isinstance(error, contracts.ContractError):
                error.details = details
                raise
            raise contracts.ContractError(
                "operation-failed", "retirement publication succeeded but cleanup failed",
                exit_code=3, details=details,
            ) from error
        writes = 0 if module._original_matches(target, publication, identity) else None
        details = {**(getattr(error, "details", None) or {}), "writes": writes, "retirement_intent": str(intent_path)}
        if isinstance(error, contracts.ContractError):
            error.details = details
            raise
        raise contracts.ContractError(
            "operation-failed", "composed retirement could not prove its outcome", exit_code=3, details=details,
        ) from error
    return measured


def _completed_retirement(
    item: Mapping[str, Any], outcome: Mapping[str, Any], options: Mapping[str, Any], index: int,
) -> dict[str, Any]:
    return {
        "resource_id": f"cleanup-{index:03d}",
        "kind": item["kind"],
        "path": item["path"],
        "status": "succeeded",
        "writes": True,
        "retirement_plan_id": options["plan_id"],
        "retirement_receipt": str(options["receipt_path"]),
        **{key: outcome[key] for key in ("before", "after", "mode_before", "mode_after", "backup_ref")},
        **{key: outcome[key] for key in (
            "retirement_completion", "windows_acl_digest", "windows_acl_digest_after",
            "windows_identity_after", "posix_identity_after",
            "posix_owner", "posix_owner_after",
        ) if key in outcome},
    }


def _retirement_writes(results: Mapping[str, Mapping[str, Any]]) -> bool | None:
    effects = {
        row.get("writes", True if row["status"] == "succeeded" else None)
        for row in results.values()
    }
    return True if True in effects else None if None in effects else False


def _bound_cleanup_artifact(path: Path, vault: Path, kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
    prefix = f"cleanup-legacy-{kind}-"
    document_id = path.name.removeprefix(prefix).removesuffix(".json")
    if not _retirement()._is_sha256(document_id) or path != vault / f"{prefix}{document_id}.json":
        _fail("scope-conflict", "use the canonical cleanup document in the selected private vault")
    if os.name == "posix":
        info = _lstat(path)
        if (
            info is None or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o077
        ):
            _fail("privacy-unproven", "standalone retirement evidence must be a private regular file")
    raw = _read_document_bytes(path, vault=vault, darwin_acl=True)
    id_key = f"{kind}_id"
    document = _decode_document(raw, id_key)
    if document[id_key] != document_id or raw != contracts.canonical_json_bytes(document):
        _fail("binding-violation", "standalone retirement evidence differs from its canonical document")
    return document, {"path": str(path), "state": {"type": "file", "checksum": hashlib.sha256(raw).hexdigest()}}


def _cleanup_timestamp(value: Any) -> tuple[datetime, str]:
    if not isinstance(value, str) or not contracts._is_timestamp(value):
        _fail("invalid-document", "standalone retirement evidence has an invalid timestamp")
    return contracts._parse_timestamp(value)


def _latest_cleanup_receipt(vault: Path, plan_id: str) -> tuple[str, Path, str] | None:
    latest = None
    latest_finished = None
    tied = False
    successors: dict[str | None, tuple[str, Path, str]] = {}
    for path in vault.glob("cleanup-legacy-receipt-*.json"):
        if not _retirement()._is_sha256(path.stem.removeprefix("cleanup-legacy-receipt-")):
            continue
        receipt, _ = _bound_cleanup_artifact(path, vault, "receipt")
        payload = receipt["payload"]
        if payload.get("plan_id") != plan_id:
            continue
        finished = _cleanup_timestamp(payload["finished_at"])
        entry = receipt["receipt_id"], path, payload["status"]
        if "previous_receipt_id" in payload:
            previous_id = payload["previous_receipt_id"]
            if (
                (previous_id is not None and not _retirement()._is_sha256(previous_id))
                or previous_id in successors
            ):
                _fail("cleanup-receipt-order-unproven", _UNPROVEN_CLEANUP_RECEIPT_ORDER)
            successors[previous_id] = entry
        elif latest_finished is None or finished > latest_finished:
            latest, latest_finished, tied = entry, finished, False
        elif finished == latest_finished:
            tied = True

    # Historical receipts have no links. Only an unambiguous historical head
    # can anchor a new chain; linked attempts never sort by their clock values.
    previous_id = latest[0] if latest is not None else None
    while previous_id in successors:
        latest = successors.pop(previous_id)
        previous_id = latest[0]
    if tied or successors:
        _fail("cleanup-receipt-order-unproven", _UNPROVEN_CLEANUP_RECEIPT_ORDER)
    return latest


def _require_latest_cleanup_receipt(
    vault: Path, path: Path, plan_id: str, receipt_id: str,
) -> None:
    latest = _latest_cleanup_receipt(vault, plan_id)
    if latest is None or latest[0] != receipt_id or latest[1] != path:
        _fail("cleanup-receipt-stale", "use the latest completed standalone cleanup receipt")


def _recorded_cleanup_rows(
    plan: Mapping[str, Any], receipt: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    recorded = receipt["payload"]
    if recorded["plan_id"] != plan["plan_id"] or recorded["status"] not in {"cleaned", "failed"}:
        _fail("binding-violation", "cleanup receipt belongs to a different plan or has an invalid status")
    started = _cleanup_timestamp(recorded["started_at"])
    if started > _cleanup_timestamp(recorded["finished_at"]) or (
        "created_at" in plan["payload"] and _cleanup_timestamp(plan["payload"]["created_at"]) > started
    ):
        _fail("binding-violation", "cleanup receipt timestamps are not ordered")
    by_path = {item["path"]: (index, item) for index, item in enumerate(candidates)}
    rows = {}
    if len(by_path) != len(candidates) or not isinstance(recorded["results"], list):
        _fail("binding-violation", "cleanup receipt does not bind distinct plan targets")
    for row in recorded["results"]:
        match = by_path.get(row["path"])
        if match is None or row["path"] in rows:
            _fail("binding-violation", "receipt contains an unbound cleanup result")
        index, candidate = match
        if (
            row["resource_id"] != f"cleanup-{index:03d}" or row["kind"] != candidate["kind"]
            or row["before"] != candidate["before"] or row["status"] not in {"succeeded", "failed"}
            or row.get("windows_tree_before") != candidate.get("windows_tree_before")
            or row["status"] == "succeeded" and _retirement()._state(row["after"]) is None
        ):
            _fail("binding-violation", "receipt contains an incomplete or unbound cleanup result")
        rows[row["path"]] = row
    if recorded["status"] == "cleaned" and (
        rows.keys() != by_path.keys() or any(row["status"] != "succeeded" for row in rows.values())
    ):
        _fail("binding-violation", "completed receipt does not cover the entire cleanup plan")
    return rows


def _completed_cleanup_transitions(
    plan: Mapping[str, Any], receipt: Mapping[str, Any], receipt_path: Path, vault: Path,
) -> dict[str, Any]:
    """Prove durable direct retirements; callers bind canonical documents and authority."""
    required = receipt["payload"]
    if required["status"] != "cleaned":
        _fail("binding-violation", "standalone retirement requires a completed apply receipt for this plan")
    candidates = _all_candidates(plan)
    darwin_metadata = _bound_cleanup_darwin_metadata(plan, candidates)
    rows = _recorded_cleanup_rows(plan, receipt, candidates)
    rollback_key = _rollback_key(plan)
    _require_open_execution(vault, rollback_key)
    _require_latest_cleanup_receipt(vault, receipt_path, plan["plan_id"], receipt["receipt_id"])
    paths = set(_rollback_paths(vault, rollback_key))
    transitions = {}
    module = _retirement()
    for index, candidate in enumerate(candidates):
        if candidate["kind"] != "graft-retire":
            continue
        options = _retirement_options(candidate, plan["plan_id"], index, vault, darwin_metadata=darwin_metadata)
        journal = options["receipt_path"]
        row = rows[candidate["path"]]
        # A measured completion must be in its own durable journal.
        outcome = module.reconcile_candidate(candidate, **options)
        if (
            outcome is None or outcome["result"] != "skipped-complete" or outcome["receipt_path"] != str(journal)
            or contracts.canonical_json_bytes(row) != contracts.canonical_json_bytes(
                _completed_retirement(candidate, outcome, options, index)
            )
        ):
            _fail("binding-violation", "standalone receipt does not match the durable retirement completion")
        backup = options["backup_path"]
        require_private_directory(backup.parent)
        paths.update({journal, module._intent_path(journal), backup})
        if os.name == "nt":
            paths.add(backup.with_name(backup.name + ".windows-acl"))
        transitions[candidate["path"]] = {"candidate": candidate, "row": row}
    _require_open_execution(vault, rollback_key)
    return {"transitions": transitions, "evidence_paths": tuple(sorted(map(str, paths)))}


def inspect_standalone_retirement(
    plan_path: Path,
    receipt_path: Path,
    *,
    vault: Path,
    environ: Mapping[str, str],
    expected_roots: Collection[str],
    expected_targets: Collection[str],
) -> dict[str, Any]:
    """Read executed standalone transitions, not authority to apply or restore them.

    The caller supplies trusted scope and must bind the returned transitions to its
    historical provenance. Do not inspect ancillary cleanup targets or load descriptors.
    """
    try:
        vault = require_private_directory(_safe_path(vault))
        if plan_path.parent != vault or receipt_path.parent != vault:
            _fail("scope-conflict", "standalone cleanup artifacts must stay in the selected vault")
        plan, plan_ref = _bound_cleanup_artifact(plan_path, vault, "plan")
        receipt, receipt_ref = _bound_cleanup_artifact(receipt_path, vault, "receipt")
        plan_id = plan["plan_id"]
        sealed, recorded = plan["payload"], receipt["payload"]
        if sealed["purpose"] != "cleanup-legacy" or sealed["backup_root"] != str(vault):
            _fail("scope-conflict", "the evidence is not standalone cleanup in this vault")
        created_at, finished_at = sealed["created_at"], recorded["finished_at"]
        roots = tuple(project["root"] for project in sealed["projects"])
        if not roots or len(roots) != len(set(roots)) or set(roots) != set(expected_roots):
            _fail("scope-conflict", "standalone retirement project scope differs from the historical batch")
        if sealed["home"] != str(_home(environ)):
            _fail("scope-conflict", "standalone retirement HOME differs from the selected account")
        graft = sealed["graftRetirement"]
        view, selections = graft["view"], graft["selections"]
        if (
            graft.get("blocked") or _blocked(sealed) or view["purpose"] != "cleanup" or view["stop"] is not False
            or graft["report"]["selections"] != selections
            or [selection["host"] for selection in selections] != ["codex", "omp"]
            or any(
                tuple(selection["projects"]) != roots or selection["vault"] != str(vault)
                or selection["retiring_launchers"] != [] or selection.get("replacement_roots")
                for selection in selections
            )
        ):
            _fail("scope-conflict", "standalone retirement was not sealed in the selected domain")
        candidates = _all_candidates(plan)
        direct = {item["path"]: item for item in candidates if item["kind"] == "graft-retire"}
        proposed = {item["path"]: item for item in _actionable_graft(view)}
        if (
            not direct or direct != proposed or any(item.get("graft") is not None for item in candidates)
            or not direct.keys() <= set(expected_targets)
            or not direct.keys() <= _allowed_graft_paths(selections)
        ):
            _fail("scope-conflict", "standalone retirement targets differ from the historical scope")
        return {
            "plan_id": plan_id, "receipt_id": receipt["receipt_id"], "roots": roots,
            "created_at": created_at, "finished_at": finished_at,
            "plan_ref": plan_ref, "receipt_ref": receipt_ref,
            **_completed_cleanup_transitions(plan, receipt, receipt_path, vault),
        }
    except (AttributeError, KeyError, OSError, RuntimeError, TaskDataError, TypeError, ValueError) as error:
        raise contracts.ContractError(
            "binding-violation", "standalone retirement evidence cannot be inspected safely", exit_code=2,
        ) from error


def _previous_receipt(
    path: Path | None, plan: Mapping[str, Any], vault: Path, environ: Mapping[str, str],
    *, legacy_retry: bool = False, require_receipt_scope: bool = False,
    darwin_metadata: Mapping[str, Any] | None = None,
    witnesses: dict[str, Mapping[str, Any]] | None = None,
):
    candidates = _all_candidates(plan)
    by_path = {item["path"]: item for item in candidates}
    results = {}
    previous = None
    if path is not None:
        if not _safe_path(path).is_relative_to(vault):
            _fail("scope-conflict", "cleanup receipt is outside the plan vault")
        previous = _read_document(path, "receipt_id", vault=vault, darwin_acl=not legacy_retry)
        results = _recorded_cleanup_rows(plan, previous, candidates)
    completed_only = require_receipt_scope or (previous is not None and previous["payload"]["status"] == "cleaned")
    if not completed_only and any(_graft_candidate(item) is not None for item in candidates):
        _assert_graft_domain(plan, _bound_graft_paths(plan, environ, vault))
    done = {}
    progressed: dict[str, dict[str, Any]] = {}
    vendor_rows = {}
    for index, candidate in enumerate(candidates):
        target = candidate["path"]
        row = results.get(target)
        standalone = candidate["kind"] == "graft-retire"
        graft = _graft_candidate(candidate)
        if graft is not None and completed_only:
            journal = vault / plan["plan_id"] / "retirement" / f"{index:03d}.json"
            _canonical(journal.parent)
            if (
                (row is None or row["status"] == "failed" and row.get("writes", False) is False
                 and not row.get("retirement_completion"))
                and _lstat(journal) is None and _lstat(_retirement()._intent_path(journal)) is None
            ):
                graft = None
            elif graft["path"] not in _bound_graft_paths(plan, environ, vault, targets={target}):
                _fail("scope-conflict", "retirement target is outside the active domain")
        if graft is not None and not (
            standalone and row is not None and row["status"] == "succeeded" and "retirement_plan_id" not in row
        ):
            advance = progressed.get(target)
            options = _retirement_options(
                candidate, plan["plan_id"], index, vault, advance, darwin_metadata=darwin_metadata,
            )
            completion = row.get("retirement_completion") if row else None
            try:
                if standalone:
                    outcome = _retirement().reconcile_candidate(candidate, **options, retirement_completion=completion)
                else:
                    outcome = _composed_retirement(candidate, options, advance, completion=completion)
            except contracts.ContractError as error:
                if error.code == "retirement-interrupted" and any(
                    "retirement_plan_id" in completed for completed in done.values()
                ):
                    error.details = {**(error.details or {}), "writes": 1}
                raise
            if outcome is not None and outcome["result"] == "skipped-complete":
                if require_receipt_scope and (row is None or row["status"] != "succeeded"):
                    _fail("cleanup-receipt-stale", _REFRESH_CLEANUP_RECEIPT)
                measured = _completed_retirement(candidate, outcome, options, index)
                if row is not None and row.get("retirement_completion") is not None:
                    # Reconciliation already matched the embedded copy to any
                    # durable receipt. Preserve the original receipt row.
                    measured["retirement_completion"] = row["retirement_completion"]
                if witnesses is not None:
                    witnesses[target] = measured.get("retirement_completion") or _retirement()._record(
                        outcome["completion_body"], "receipt_id",
                    )
                if row is not None and "publication_error" in row:
                    # A verified withdrawal publishes absence, not a new inode.
                    removed = standalone and graft["action"] == "remove-file" and measured["after"]["type"] == "absent"
                    if (
                        not (removed or {"windows_identity_after", "posix_identity_after"} & measured.keys())
                        or not isinstance(row["publication_error"], str)
                    ):
                        _fail("binding-violation", "retirement disposal error has no verified publication")
                    measured.update({
                        key: row[key] for key in ("publication_error", "retained_refs") if key in row
                    })
                if row is not None and row["status"] == "succeeded" and row != measured:
                    _fail("binding-violation", "cleanup receipt does not match the measured retirement")
                row = results[target] = measured
            elif row is not None and row["status"] == "succeeded":
                _fail("binding-violation", "cleanup receipt has no measured retirement")
            elif row is not None and (
                row.get("writes") is True
                or ("writes" in row and row["writes"] is None and outcome is None)
            ):
                _fail("retirement-interrupted", "cleanup requires a measured retirement outcome")
        if row is None:
            continue
        backup = row["backup_ref"]
        if backup and (not require_receipt_scope or row["status"] == "succeeded"):
            _preflight_backup(
                row, vault, Path(target),
                check_mode=not legacy_retry or row.get("mode_before") is not None,
                darwin_metadata=darwin_metadata,
            )
        if row["status"] == "succeeded":
            advance = progressed.get(row["path"])
            # The first apply saves all originals before the vendor writes.
            # A resumed operation can instead reuse the vendor's bound original.
            expected_backups = {str(vault / plan["plan_id"] / "cleanup" / f"{index:03d}")}
            if advance is not None:
                expected_backups.add(advance["backup_ref"]["path"])
            if (
                (not standalone or "retirement_plan_id" in row)
                and (not backup or backup["path"] not in expected_backups)
            ):
                _fail("binding-violation", "cleanup receipt backup is not bound to this plan operation")
            if require_receipt_scope and candidate["kind"] == "mcp-server-remove" and backup:
                raw = read_file(Path(backup["path"]), row["before"], darwin_private_root=vault)
                servers = _legacy_server_table(raw, candidate["format"])
                if candidate["keys"] != _gitnexus_names(servers, "gitnexus"):
                    _fail("binding-violation", "restore keys do not match the retained legacy configuration")
            if require_receipt_scope and candidate["kind"] == "skill-directory" and backup:
                from sbtd_cleanup_targets import skill_identity_error

                if skill_identity_error(Path(backup["path"]), candidate["name"]) is not None:
                    _fail("binding-violation", "restore Skill identity does not match the retained original")
            if not backup or row["after"] != _goal(candidate, backup, vault=vault):
                _fail(
                    "binding-violation",
                    "receipt success does not prove the intended result",
                )
            if advance is not None and "mode_before" in advance and row.get("mode_before") != advance["mode_before"]:
                _fail("binding-violation", "cleanup result does not bind the pre-vendor mode")
            if advance is not None and "posix_owner" in advance and row.get("posix_owner") != advance["posix_owner"]:
                _fail("binding-violation", "cleanup result does not bind the pre-vendor owner")
            if (
                advance is not None and "descendant_modes_digest_before" in advance
                and row.get("descendant_modes_digest_before") != advance["descendant_modes_digest_before"]
            ):
                _fail("binding-violation", "cleanup result does not bind the pre-vendor descendant modes")
            done[row["path"]] = row
            progressed.pop(row["path"], None)
            if candidate["kind"] == "trellis-uninstall":
                transitions = _vendor_transitions(
                    candidate, row, vault, legacy_retry=legacy_retry, darwin_metadata=darwin_metadata,
                )
                vendor_rows[row["path"]] = transitions
                for resource_path, transition in transitions.items():
                    if resource_path == row["path"]:
                        if any(row.get(key) != transition[key] for key in ("after", "mode_before", "mode_after") if key in transition):
                            _fail("binding-violation", "cleanup result does not match the vendor directory transition")
                        continue
                    if resource_path in done or resource_path in progressed:
                        _fail("binding-violation", "another cleanup result already covers this vendor target")
                    other = by_path.get(resource_path)
                    if other is not None and transition["before"] != other["before"]:
                        _fail("binding-violation", "vendor transition does not match the sealed candidate")
                    if other is not None and _graft_candidate(other) is not None and "identity_after" not in transition:
                        _fail("state-conflict", "vendor outcome does not prove the composed file identity")
                    progressed[resource_path] = transition
        else:
            advance = progressed.get(row["path"])
            allowed = (
                advance["after"] if advance is not None else row["before"]
            )
            if row["after"] != allowed:
                _fail(
                    "partial-cleanup",
                    "partial cleanup requires reconciliation before retry",
                )
        vendor = row.get("vendor")
        if vendor is None or row["status"] == "succeeded":
            continue
        if (
            not isinstance(vendor, Mapping)
            or not isinstance(vendor.get("results"), list)
            or any(not isinstance(resource, Mapping) for resource in vendor["results"])
        ):
            _fail("binding-violation", "failed vendor evidence is malformed")
        if vendor["status"] == "partial" or any(
            resource["after"] != resource["before"] for resource in vendor["results"]
        ):
            _fail(
                "partial-cleanup",
                "vendor side effects require reconciliation before retry",
            )
    for transition in progressed.values():
        _retired_matches(transition, check_mode="mode_after" in transition, darwin_metadata=darwin_metadata)
    return results, done, progressed, vendor_rows, previous


def _bound_measured_retirement(
    row: Mapping[str, Any], document: Mapping[str, Any], vault: Path, plan_id: str,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    intent, completed, durable = _retirement()._journal(Path(row["retirement_receipt"]), vault, document)
    if (
        intent is None or completed is None or completed["plan_id"] != plan_id
        or completed["target"] != row["path"]
    ):
        _fail("binding-violation", "embedded retirement completion no longer matches its intent and effect")
    return intent, completed, durable


def _persist_measured_retirements(
    receipt_path: Path | None, previous: Mapping[str, Any] | None, done: Mapping[str, Any],
    vault: Path, *, explicit: bool,
) -> None:
    """Publish only the exact completions reconciled against intent, backups and current effects."""
    measured = [row for row in done.values() if row.get("retirement_completion") is not None]
    if not measured:
        return
    if receipt_path is None or previous is None:
        _fail("binding-violation", "embedded retirement proof has no cumulative receipt")
    saved, _ = _bound_cleanup_artifact(receipt_path, vault, "receipt")
    module = _retirement()
    if not module._same_value(saved, previous):
        _fail("binding-violation", "the cumulative retirement receipt changed")

    def verify_completion(row: Mapping[str, Any]) -> bool:
        target = Path(row["path"])
        _, completed, durable = _bound_measured_retirement(
            row, row["retirement_completion"], vault, previous["payload"]["plan_id"],
        )
        module._verified_backup(completed, vault, target)
        if not module._matches_after(target, completed):
            _fail("binding-violation", "the measured retirement effect changed before journal publication")
        return durable

    missing = [row for row in measured if not verify_completion(row)]
    if missing and not explicit:
        _fail("retirement-journal-pending", _RETIREMENT_JOURNAL_PENDING)
    for row in missing:
        try:
            save_document(Path(row["retirement_receipt"]), row["retirement_completion"], private_root=vault, darwin_acl=True)
            if not verify_completion(row):
                _fail("retirement-journal-pending", _RETIREMENT_JOURNAL_PENDING)
        except (contracts.ContractError, OSError) as error:
            raise contracts.ContractError(
                "retirement-journal-pending", _RETIREMENT_JOURNAL_PENDING, exit_code=2,
            ) from error


def _rejection(phase: str, reason: str, code: int = 2):
    return {
        "mode": "cleanup-legacy",
        "phase": phase,
        "status": "blocked" if code == 2 else "failed",
        "plan_id": None,
        "projects": [],
        "reason": reason,
        "nextStep": "Preserve backups; reconcile the failure before retrying.",
        "cleanup_legacy": {},
    }, code


def _preflight_ordinary_posix_file(
    path: Path, advance: Mapping[str, Any] | None, *, legacy_retry: bool,
    darwin_metadata: Mapping[str, Any] | None,
) -> tuple[str, list[int]] | None:
    native_options = _cleanup_file_options(darwin_metadata, str(path))
    if advance is not None and advance["after"]["type"] == "absent":
        mode, owner = advance.get("mode_before"), advance.get("posix_owner")
        if not legacy_retry or mode is not None or owner is not None:
            preflight_posix_permissions(
                path, _posix_owner(owner), int(mode, 8), **native_options,
            )
        elif native_options:
            preflight_posix_permissions(path, None, None, **native_options)
        # An rc.2 transition without metadata permits forward creation, not permission replay.
        return None
    observed = _posix_live_file(
        path, advance.get("mode_after") if advance is not None else None,
        advance.get("posix_owner_after") if advance is not None else None,
    )
    mode = stat.S_IMODE(observed.st_mode)
    owner = (observed.st_uid, observed.st_gid)
    preflight_posix_permissions(path, owner, mode, **native_options)
    return f"{mode:04o}", list(owner)


def _cleanup_apply_result(plan, receipt, destination, *, writes=False, retained=None):
    status = receipt["payload"]["status"]
    payload = plan["payload"]
    envelope = {
        "mode": "cleanup-legacy",
        "phase": "apply",
        "status": status,
        "plan_id": plan["plan_id"],
        "projects": [{"root": p["root"], "status": status} for p in payload["projects"]],
        "cleanup_legacy": {"receipt": receipt, "receipt_path": str(destination)},
    }
    if retained:
        envelope["cleanup_legacy"]["retained_refs"] = retained
    if payload.get("purpose") == "retirement-reset":
        envelope["writes"] = writes
        envelope["purpose"] = "retirement-reset"
        envelope["retirement_plan_id"] = plan["plan_id"]
        envelope["receipt_path"] = str(destination)
    elif ((payload.get("graftRetirement") or {}).get("view") or {}).get("stop"):
        envelope["graftRetirement"] = {"status": "blocked", "scope": "legacy-only"}
        envelope["reason"] = _LEGACY_ONLY_NOTICE
    if status == "failed" and any("publication_error" in row for row in receipt["payload"]["results"]):
        envelope["writes"] = writes
        envelope["reason"] = (
            "Retirement was measured, but its final proof or disposal failed. "
            "Preserve the originals and retry this confirmed plan with --cleanup-receipt."
        )
    elif status == "failed" and any(row.get("retirement_completion") is not None for row in receipt["payload"]["results"]):
        envelope["writes"] = writes
        envelope["reason"] = _RETIREMENT_JOURNAL_PENDING
    return envelope, 0 if status == "cleaned" else 3


def _cleanup_apply_receipt(
    plan: Mapping[str, Any], vault: Path, receipt_path: Path | None,
) -> Path | None:
    if receipt_path is not None:
        return receipt_path
    latest = _latest_cleanup_receipt(vault, plan["plan_id"])
    if latest is None:
        return None
    _, path, status = latest
    if status != "cleaned":
        _fail("cleanup-receipt-required", _PREFLIGHT_REFUSALS["cleanup-receipt-required"])
    return path


def _preflight_darwin_apply(
    plan: Mapping[str, Any], vault: Path, candidates: Sequence[Mapping[str, Any]],
    done: Mapping[str, Any], progressed: Mapping[str, Any], sealed: Mapping[str, Any] | None,
) -> tuple[Mapping[str, Any] | None, dict[str, Any]]:
    """Prove native originals without a lock, staging write or manufactured history."""
    if sys.platform != "darwin":
        return None, {}
    current = {}
    retry_trees = {}
    for index, item in enumerate(candidates):
        path = item["path"]
        if path in done:
            current[path] = _retired_matches(done[path], check_mode=False, darwin_metadata=sealed)
            continue
        advance = progressed.get(path)
        if advance is not None:
            mark = _preflight_backup(
                advance, vault, Path(path), check_mode="mode_before" in advance, darwin_metadata=sealed,
            )
            _check_cleanup_darwin_metadata(Path(path), advance["after"], {path: mark}, for_withdrawal=False)
            current[path] = mark
            continue
        vendor = item["kind"] == "trellis-uninstall"
        resources = _vendor_resources(item) if vendor else {path: item}
        for vendor_index, (name, resource) in enumerate(resources.items()):
            target = Path(name)
            before = resource["before"]
            if sealed is None and not vendor and before["type"] == "directory":
                # Observation for this removal only, never historical replay authority.
                state, permissions, provenance = _snapshot_posix_tree_permissions(target, for_withdrawal=True)
                if state != before:
                    _fail("state-conflict", "pending cleanup directory changed since planning")
                mark = _cleanup_darwin_tree_mark(permissions, provenance)
                retry_trees[name] = permissions, provenance
            else:
                mark = _check_cleanup_darwin_metadata(target, before, sealed)
            if name in current and current[name] != mark:
                _fail("state-conflict", "overlapping cleanup operations disagree on native metadata")
            current[name] = mark
            backup = (
                _vendor_backup_path(vault, item, vendor_index) if vendor
                else vault / plan["plan_id"] / "cleanup" / f"{index:03d}"
            )
            if _lstat(_canonical(backup)) is not None:
                _preflight_backup({
                    "before": before, "mode_before": _mode_text(target),
                    "backup_ref": {"path": str(backup), "state": before},
                }, vault, target, darwin_metadata=current)
    return sealed if sealed is not None else current, retry_trees


def _check_cleanup_apply_before_lock(
    plan: Mapping[str, Any], vault: Path, receipt_path: Path | None, environ: Mapping[str, str],
) -> None:
    candidates = _all_candidates(plan)
    reset = plan["payload"].get("purpose") == "retirement-reset"
    _require_open_execution(vault, _rollback_key(plan))
    receipt_path = _cleanup_apply_receipt(plan, vault, receipt_path)
    legacy_retry = receipt_path is not None and "graftRetirement" not in plan["payload"]
    if reset:
        _validate_retirement_plan(plan, vault)
        _check_candidate_paths(plan, vault)
    else:
        _validate_cleanup_paths(plan, vault, environ, legacy_retry=legacy_retry)
        if not legacy_retry and _unbound_vendor_overlap(plan):
            _fail("vendor-overlap-unproven", _VENDOR_OVERLAP_UNPROVEN)
        if any(item["reason"] == "vendor-mode-unproven" for item in _blocked(plan["payload"])):
            _fail("vendor-mode-unproven", _VENDOR_MODE_UNPROVEN)
    marks = _bound_cleanup_darwin_metadata(plan, candidates, legacy_retry=legacy_retry)
    _, done, progressed, _, _ = _previous_receipt(
        receipt_path, plan, vault, environ, legacy_retry=legacy_retry, darwin_metadata=marks,
    )
    pending = [item for item in candidates if item["path"] not in done]
    if os.name == "nt":
        for item in pending:
            if (graft := _graft_candidate(item)) is not None:
                _retirement().capture_windows_permissions(Path(item["path"]), graft["windows_acl_digest"])
    if not reset and (conflict := _cleanup_retirement_conflict(plan, pending, done, progressed, environ)):
        _fail(conflict, _PREFLIGHT_REFUSALS[conflict])
    _check_linux_cleanup_acls(candidates, done=done, progressed=progressed)
    _preflight_darwin_apply(plan, vault, candidates, done, progressed, marks)


def _apply_preflight_rejection(error: BaseException) -> tuple[dict[str, Any], int]:
    if getattr(error, "code", None) == "retirement-interrupted":
        envelope, code = _rejection("apply", "retirement outcome is unproven; preserve the private vault")
        details = getattr(error, "details", None) or {}
        envelope["writes"] = True if details.get("writes") == 1 else None
        if details.get("retirement_intent"):
            envelope["cleanup_legacy"]["retirement_intent"] = details["retirement_intent"]
        return envelope, code
    if isinstance(error, contracts.ContractError) and error.code == "launcher-scope-unproven":
        return _rejection("apply", error.message)
    return _rejection("apply", _PREFLIGHT_REFUSALS.get(
        getattr(error, "code", None), "cleanup confirmation, scope, identity or evidence validation failed",
    ))


def apply_cleanup_legacy(
    plan_path: Path,
    *,
    confirm_cleanup: str | None,
    cleanup_receipt_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], int]:
    """Apply or resume one independently confirmed private cleanup plan."""
    environ = dict(os.environ) if environ is None else environ
    try:
        def before_lock(plan: Mapping[str, Any], vault: Path) -> None:
            _check_cleanup_apply_before_lock(plan, vault, cleanup_receipt_path, environ)

        with _locked_cleanup_plan(plan_path, confirm_cleanup, "apply", before_lock=before_lock) as (plan, vault):
            return _apply_cleanup_locked(plan, vault, cleanup_receipt_path, environ)
    except _CLEANUP_PREFLIGHT_ERRORS as error:
        return _apply_preflight_rejection(error)


def _apply_cleanup_locked(
    plan: Mapping[str, Any], vault: Path, cleanup_receipt_path: Path | None,
    environ: Mapping[str, str],
) -> tuple[dict[str, Any], int]:
    preflighted_files: dict[str, tuple[str, list[int]]] = {}
    witnesses: dict[str, Mapping[str, Any]] = {}
    explicit_receipt = cleanup_receipt_path is not None
    try:
        _require_open_execution(vault, _rollback_key(plan))
        candidates = _all_candidates(plan)
        _require_no_unfinished_rollback(vault, _cleanup_effect_paths(candidates))
        cleanup_receipt_path = _cleanup_apply_receipt(plan, vault, cleanup_receipt_path)
        # rc.2 cleanup had byte/state receipts, with no modes and no Graft
        # retirement scope. Resume only that already-sealed, non-Graft work.
        legacy_retry = cleanup_receipt_path is not None and "graftRetirement" not in plan["payload"]
        sealed_metadata = _bound_cleanup_darwin_metadata(plan, candidates, legacy_retry=legacy_retry)
        results, done, progressed, _vendor_rows, previous = _previous_receipt(
            cleanup_receipt_path, plan, vault, environ, legacy_retry=legacy_retry, darwin_metadata=sealed_metadata,
            witnesses=witnesses,
        )
        if previous is not None:
            if explicit_receipt:
                _require_latest_cleanup_receipt(vault, cleanup_receipt_path, plan["plan_id"], previous["receipt_id"])
            if len(done) == len(candidates) and (
                previous["payload"]["status"] == "cleaned"
                or any("retirement_completion" in row or "publication_error" in row for row in done.values())
            ):
                saved, _ = _bound_cleanup_artifact(cleanup_receipt_path, vault, "receipt")
                if not _retirement()._same_value(saved, previous) or done != results:
                    _fail("binding-violation", "existing cleanup receipt does not prove the same completed transaction")
                _validate_completed_scope(plan, done, vault, environ, legacy_retry=legacy_retry)
                allowed = _bound_graft_paths(plan, environ, vault, targets=done)
                for candidate in candidates:
                    row = done[candidate["path"]]
                    if _graft_candidate(candidate) is not None:
                        _preflight_restore_row(
                            row, candidate, vault, allowed, rehearse_permissions=False, darwin_metadata=sealed_metadata,
                        )
                    else:
                        _retired_matches(
                            row, check_mode=not legacy_retry or "mode_after" in row, darwin_metadata=sealed_metadata,
                        )
                _require_open_execution(vault, _rollback_key(plan))
                _persist_measured_retirements(
                    cleanup_receipt_path, previous, done, vault, explicit=explicit_receipt,
                )
                if saved["payload"]["status"] == "cleaned" and not any(
                    row.get("retirement_completion") is not None for row in done.values()
                ):
                    return _cleanup_apply_result(plan, saved, cleanup_receipt_path)
                return _publish_cleanup_result(
                    plan, vault, _now(), "cleaned", results, witnesses=witnesses, reconciled=done,
                    previous_receipt_id=previous["receipt_id"],
                )
        darwin_metadata, retry_tree_proofs = _preflight_darwin_apply(
            plan, vault, candidates, done, progressed, sealed_metadata,
        )
        _check_linux_cleanup_acls(candidates, done=done, progressed=progressed)
        _validate_scope(
            plan, done, progressed, environ, legacy_retry=legacy_retry, rehearse_permissions=True,
            darwin_metadata=darwin_metadata,
        )
        if len(done) < len(candidates) and _windows_mixed_cleanup(candidates):
            _fail("windows-mixed-cleanup-acl-unproven", _WINDOWS_MIXED_CLEANUP)
        for item in candidates:
            path = item["path"]
            if os.name != "posix" or path in done:
                continue
            graft = _graft_candidate(item)
            if item["before"]["type"] == "file" and graft is None:
                replay = _preflight_ordinary_posix_file(
                    Path(path), progressed.get(path), legacy_retry=legacy_retry, darwin_metadata=darwin_metadata,
                )
                if replay is not None:
                    preflighted_files[path] = replay
            elif graft is not None and (native_options := _cleanup_file_options(darwin_metadata, path)):
                preflight_posix_permissions(
                    Path(path), _posix_owner(graft["posix_owner"]), int(graft["mode"], 8),
                    **native_options,
                )
            if item["before"]["type"] != "directory":
                continue
            resources = _vendor_resources(item) if item["kind"] == "trellis-uninstall" else None
            for member, expected in _bound_tree_permissions(item, resources, legacy_retry=legacy_retry).items():
                advance = progressed.get(member)
                if advance is not None:
                    if advance.get("posix_tree_permissions_before") != expected:
                        _fail("state-conflict", "the vendor transition does not bind the original directory permissions")
                else:
                    _check_tree_permissions(Path(member), expected)
                    _preflight_posix_tree_permissions(
                        Path(member), expected,
                        provenance=None if darwin_metadata is None else darwin_metadata[member]["provenance"],
                        require_plain_linux_acl=sys.platform.startswith("linux"),
                    )
        _persist_measured_retirements(cleanup_receipt_path, previous, done, vault, explicit=explicit_receipt)
    except _CLEANUP_PREFLIGHT_ERRORS as error:
        if getattr(error, "code", None) == "retirement-journal-pending":
            envelope, code = _rejection("apply", _RETIREMENT_JOURNAL_PENDING)
            envelope["writes"] = True
            envelope["plan_id"] = plan["plan_id"]
            envelope["cleanup_legacy"]["receipt_path"] = str(cleanup_receipt_path)
            return envelope, code
        return _apply_preflight_rejection(error)
    from sbtd_migration import _prepare_backup_parent

    reset = plan["payload"].get("purpose") == "retirement-reset"
    started = _now()
    status = "cleaned"
    backups: dict[str, dict[str, Any]] = {}
    modes_before = {}
    owners_before: dict[str, list[int]] = {}
    descendant_modes_before: dict[str, str] = {}
    vendor_descendant_modes: dict[str, dict[str, str]] = {}
    # Preserve every original before the vendor can edit another candidate (AGENTS).
    try:
        darwin_acl = sys.platform == "darwin"
        for index, item in enumerate(candidates):
            if item["path"] in done:
                continue
            advance = progressed.get(item["path"])
            if advance is not None:
                # The original is already preserved by the succeeded vendor
                # run; reuse that immutable backup instead of demanding the
                # target still match its sealed before-state.
                backups[item["path"]] = advance["backup_ref"]
                modes_before[item["path"]] = advance.get("mode_before")
                if "posix_owner" in advance:
                    owners_before[item["path"]] = advance["posix_owner"]
                if "descendant_modes_digest_before" in advance:
                    descendant_modes_before[item["path"]] = advance["descendant_modes_digest_before"]
                continue
            destination = vault / plan["plan_id"] / "cleanup" / f"{index:03d}"
            _check_cleanup_darwin_metadata(Path(item["path"]), item["before"], darwin_metadata)
            _check_linux_cleanup_acl(Path(item["path"]), item["before"])
            _prepare_backup_parent(destination, vault, darwin_acl=darwin_acl)
            graft = _graft_candidate(item)
            mode = _mode_text(Path(item["path"]))
            if mode is None or (graft is not None and mode != graft.get("mode")):
                _fail("state-conflict", "cleanup could not bind the original mode before backing up")
            if os.name == "posix" and item["before"]["type"] == "file":
                if graft is not None:
                    owner = graft["posix_owner"]
                else:
                    preflighted_mode, owner = preflighted_files[item["path"]]
                    if mode != preflighted_mode:
                        _fail("state-conflict", "the live file mode changed after permission preflight")
                observed = _posix_live_file(Path(item["path"]), mode, owner)
                owners_before[item["path"]] = [observed.st_uid, observed.st_gid]
            if item["before"]["type"] == "directory" and item["path"] not in descendant_modes_before:
                descendant_modes_before[item["path"]] = _descendant_modes_digest(Path(item["path"]))
            if item["kind"] == "trellis-uninstall":
                digests = {}
                for path, resource in _vendor_resources(item).items():
                    if resource["before"]["type"] != "directory":
                        continue
                    if path not in descendant_modes_before:
                        descendant_modes_before[path] = _descendant_modes_digest(Path(path))
                    digests[path] = descendant_modes_before[path]
                vendor_descendant_modes[item["path"]] = digests
            windows_tree = item.get("windows_tree_before")
            if graft is not None:
                backup = _retirement().backup_candidate(graft, destination=destination, vault=vault)
                if os.name == "nt":
                    retained = _retirement().retained_windows_permissions(
                        backup, graft.get("windows_acl_digest"), vault=vault,
                    )
                    preflight_windows_permissions(Path(item["path"]), retained)
                elif item["kind"] != "graft-retire" and darwin_metadata is None:
                    preflight_posix_permissions(Path(item["path"]), _posix_owner(graft["posix_owner"]), int(mode, 8))
            elif windows_tree is not None:
                from sbtd_cleanup_upgrade import check_cleanup_tree, create_cleanup_original

                target = Path(item["path"])
                if _lstat(destination) is None:
                    backup = create_cleanup_original(
                        target, destination, item["before"], windows_tree, private_root=vault,
                    )
                else:
                    check_cleanup_tree(target, item["before"], windows_tree, for_withdrawal=True)
                    backup = {"path": str(destination), "state": item["before"]}
            else:
                backup = backup_reference(
                    {"path": item["path"], "state": item["before"]},
                    destination,
                    private_root=vault,
                    darwin_acl=darwin_acl,
                )
            backups[item["path"]] = backup
            modes_before[item["path"]] = mode
            _preflight_backup({
                "before": item["before"], "mode_before": mode, "backup_ref": backup,
                **({"windows_tree_before": windows_tree} if windows_tree is not None else {}),
                **({"descendant_modes_digest_before": descendant_modes_before[item["path"]]}
                   if item["path"] in descendant_modes_before else {}),
            }, vault, Path(item["path"]), darwin_metadata=darwin_metadata)
    except (contracts.ContractError, TaskDataError, OSError) as error:
        envelope, code = _rejection(
            "apply", "backup preservation failed; no cleanup execution started", 3
        )
        if retained := getattr(error, "retained_refs", None):
            envelope["cleanup_legacy"]["retained_refs"] = retained
        if reset:
            envelope["writes"] = _retirement_writes(results)
        return envelope, code
    current_states = {
        item["path"]: (
            progressed[item["path"]]["after"]
            if item["path"] in progressed
            else item["before"]
        )
        for item in candidates
    }
    current_modes = {
        path: progressed[path]["mode_after"] if path in progressed else mode
        for path, mode in modes_before.items()
        if path not in progressed or "mode_after" in progressed[path]
    }

    def recheck_write_scope(item: Mapping[str, Any]) -> None:
        if reset:
            return
        try:
            if conflict := _cleanup_retirement_conflict(plan, [item], results, progressed, environ):
                _fail(conflict, _PREFLIGHT_REFUSALS[conflict])
            if item["kind"] == "mcp-server-remove":
                if _unproven_mcp_removal(plan, environ, done, progressed, target=item["path"]):
                    _fail("retirement-cleanup-overlap", _PRESERVED_MCP_OVERLAP)
            elif _registration_footprint_overlap(plan, [item], environ, {}):
                _fail("registration-cleanup-overlap", _PRESERVED_REGISTRATION_OVERLAP)
        except (RuntimeError, TypeError, ValueError) as error:
            raise contracts.ContractError(
                "scope-conflict", "cleanup could not recheck the selected registration scope", exit_code=2,
            ) from error

    retained = None
    for index, item in enumerate(candidates):
        if item["path"] in done:
            continue
        path = Path(item["path"])
        graft = _graft_candidate(item)
        native = os.name == "nt" and graft is not None
        row = {
            "resource_id": f"cleanup-{index:03d}",
            "kind": item["kind"],
            "path": str(path),
            "status": "failed",
            "before": item["before"],
            "after": None,
            "mode_before": modes_before[str(path)],
            "mode_after": None,
            "backup_ref": backups[str(path)],
        }
        if str(path) in owners_before:
            row["posix_owner"] = owners_before[str(path)]
        if str(path) in descendant_modes_before:
            row["descendant_modes_digest_before"] = descendant_modes_before[str(path)]
        if "windows_tree_before" in item:
            row["windows_tree_before"] = item["windows_tree_before"]
        if native:
            row["windows_acl_digest"] = graft["windows_acl_digest"]
        standalone = item["kind"] == "graft-retire"
        if graft is not None:
            row["writes"] = False

        def recheck_backup() -> None:
            _preflight_backup(
                row, vault, path, check_mode=not legacy_retry or row.get("mode_before") is not None,
                darwin_metadata=darwin_metadata,
            )
            if row["before"]["type"] == "directory":
                recheck_write_scope(item)

        try:
            if snapshot(path) != current_states[str(path)] or (
                str(path) in current_modes and _mode_text(path) != current_modes[str(path)]
            ):
                _fail("state-conflict", "target bytes or mode changed during cleanup")
            if (
                current_states[str(path)]["type"] == "directory"
                and str(path) in descendant_modes_before
                and _descendant_modes_digest(path) != descendant_modes_before[str(path)]
            ):
                _fail("state-conflict", "target descendant modes changed during cleanup")
            if graft is not None:
                # The intent uses the verified original, even after a vendor transition.
                advance = progressed.get(str(path))
                options = _retirement_options(
                    item, plan["plan_id"], index, vault, advance, darwin_metadata=darwin_metadata,
                )
                _prepare_backup_parent(options["receipt_path"], vault)
                row["writes"] = None
                if standalone:
                    recheck_write_scope(item)
                    outcome = _retirement().apply_candidate(item, **options)
                else:
                    outcome = _composed_retirement(
                        item, options, advance, publish=True, before_write=lambda: recheck_write_scope(item),
                    )
                results[str(path)] = _completed_retirement(item, outcome, options, index)
                witnesses[str(path)] = outcome.get("retirement_completion") or _retirement()._record(
                    outcome["completion_body"], "receipt_id",
                )
                if outcome.get("retirement_completion") is not None:
                    status = "failed"
                    break
                continue
            if item["kind"] == "trellis-uninstall":
                from sbtd_trellis_uninstall import (
                    _bind_darwin_vendor_backup,
                    execute_trellis_uninstall,
                )

                row["vendor_descendant_modes_before"] = vendor_descendant_modes[str(path)]
                vendor_paths = _vendor_resources(item)
                composed = {
                    other["path"]: other["graft"] for other in candidates
                    if "graft" in other and other["path"] in vendor_paths
                }

                darwin_vendor = sys.platform == "darwin"
                live_observations: list[_DarwinCutoverObservation] | None = [] if sys.platform.startswith("linux") else None
                backup_observations: list[_DarwinCutoverObservation] = []

                def verify_vendor_footprint() -> _DarwinCutoverObservation | None:
                    original = _bind_darwin_vendor_backup(
                        row["backup_ref"], vault, code="backup-conflict",
                        message="the private cleanup original changed before vendor execution",
                    ) if darwin_vendor else None
                    if live_observations is not None:
                        live_observations.clear()
                        backup_observations.clear()
                        _preflight_backup(
                            row, vault, path, darwin_metadata=darwin_metadata, observations=backup_observations,
                        )
                    _preflight_vendor(
                        item, vault, legacy_retry=legacy_retry, require_backups=True,
                        descendant_modes=row["vendor_descendant_modes_before"], composed=composed,
                        darwin_metadata=darwin_metadata,
                        before_live=(lambda: recheck_write_scope(item)) if live_observations is not None else None,
                        backup_observations=backup_observations if live_observations is not None else None,
                        live_observations=live_observations,
                    )
                    return original

                def before_vendor() -> None:
                    if live_observations is None:
                        recheck_write_scope(item)
                    if not darwin_vendor:
                        verify_vendor_footprint()

                def before_vendor_launch() -> None:
                    assert live_observations is not None
                    recheck_write_scope(item)
                    # The copies may retain the originals' modes. Their enclosing vault must still be private.
                    private_dirs = {vault}
                    for backup in backup_observations:
                        parent = backup.path.parent
                        while parent not in private_dirs:
                            private_dirs.add(parent)
                            parent = parent.parent
                    for directory in private_dirs:
                        require_private_directory(directory)
                    for backup in backup_observations:
                        backup.recheck()
                    for observation in live_observations:
                        observation.recheck()

                outcome = execute_trellis_uninstall(
                    Path(item["root"]), item["trellis"], vault, environ=environ,
                    before_execute=before_vendor,
                    **({"before_launch": before_vendor_launch} if live_observations is not None else {}),
                    **({"verify_darwin_footprint": verify_vendor_footprint} if darwin_vendor else {}),
                    **({"identity_paths": frozenset(composed)} if composed else {}),
                )
                row["vendor"] = outcome
                if outcome["status"] != "removed":
                    _fail("uninstall-failed", "vendor uninstall did not complete")
                if "vendor_modes_before" in item:
                    observed_modes = {
                        resource["path"]: resource["mode_after"] for resource in outcome["results"]
                        if resource["path"] in composed and "mode_after" in resource
                    }
                    row["vendor_modes_after"] = {
                        path: observed_modes[path] if path in observed_modes else _mode_text(Path(path))
                        for path in item["vendor_modes_before"]
                    }
                transitions = _vendor_transitions(
                    item, row, vault, legacy_retry=legacy_retry, darwin_metadata=darwin_metadata,
                )
                if any("identity_after" not in transitions[p] for p in composed):
                    _fail("state-conflict", "vendor outcome does not prove the composed file identity")
                for resource_path, transition in transitions.items():
                    mode_bound = "mode_after" in transition
                    _retired_matches(transition, check_mode=mode_bound, darwin_metadata=darwin_metadata)
                    if resource_path in current_states:
                        progressed[resource_path] = transition
                        current_states[resource_path] = transition["after"]
                        if mode_bound:
                            current_modes[resource_path] = transition["mode_after"]
                        else:
                            current_modes.pop(resource_path, None)
            elif "windows_tree_before" in item:
                from sbtd_cleanup_upgrade import remove_cleanup_tree

                remove_cleanup_tree(
                    path, item["before"], item["windows_tree_before"], row["backup_ref"],
                    scope=path.parent, private_root=vault, before_withdrawal=recheck_backup,
                )
            elif item["kind"] in {"directory-remove", "skill-directory"}:
                expected = item.get("posix_tree_permissions_before", {}).get(str(path))
                provenance = None if darwin_metadata is None else darwin_metadata[str(path)]["provenance"]
                if str(path) in retry_tree_proofs:
                    expected, provenance = retry_tree_proofs[str(path)]
                remove_reference(
                    path, current_states[str(path)], scope=path.parent,
                    **({"expected_posix_tree_permissions": expected}
                       if expected is not None and current_states[str(path)]["type"] == "directory" else {}),
                    **({"expected_posix_tree_provenance": provenance}
                       if provenance is not None and current_states[str(path)]["type"] == "directory" else {}),
                    before_withdrawal=recheck_backup,
                    **({"require_plain_linux_acl": True}
                       if sys.platform.startswith("linux") and current_states[str(path)]["type"] == "directory" else {}),
                )
            else:
                original = read_file(Path(backups[str(path)]["path"]), item["before"], darwin_private_root=vault)
                file_options = {}
                live_mode = current_modes.get(str(path))
                if os.name == "posix":
                    owner = row.get("posix_owner")
                    if current_states[str(path)]["type"] == "file":
                        preflighted_mode, preflighted_owner = preflighted_files[str(path)]
                        file_options["expected_posix_identity"] = _posix_live_file(
                            path, live_mode if live_mode is not None else preflighted_mode,
                            owner if owner is not None else preflighted_owner,
                        )
                    elif not legacy_retry or owner is not None or row["mode_before"] is not None:
                        file_options.update(posix_owner=_posix_owner(owner), posix_mode=int(row["mode_before"], 8))
                if native_options := _cleanup_file_options(darwin_metadata, str(path)):
                    file_options.update(native_options, before_publish=recheck_backup)
                content = _render(item, original, vault=vault)
                recheck_write_scope(item)
                write_file(
                    path,
                    content,
                    current_states[str(path)],
                    scope=path.parent,
                    **file_options,
                )
            row["after"] = snapshot(path)
            row["mode_after"] = (
                None if row["after"]["type"] == "absent" else _mode_text(path)
            )
            if row["after"] != _goal(item, backups[str(path)], vault=vault):
                _fail(
                    "post-state-conflict",
                    "cleanup result differs from the intended state",
                )
            _check_cleanup_darwin_metadata(path, row["after"], darwin_metadata, for_withdrawal=False)
            _check_linux_cleanup_acl(path, row["after"])
            if "posix_owner" in row and row["after"]["type"] == "file":
                _posix_live_file(path, row["mode_after"], row["posix_owner"])
                row["posix_owner_after"] = row["posix_owner"]
            row["status"] = "succeeded"
        except (contracts.ContractError, TaskDataError, OSError, ValueError) as error:
            row["error"] = getattr(error, "code", "operation-failed")
            retained = getattr(error, "retained_refs", None)
            if retained:
                row["retained_refs"] = retained
            details = getattr(error, "details", None) or {}
            if graft is not None and (measured := details.get("retirement_outcome")) is not None:
                document = _retirement()._record(measured["completion_body"], "receipt_id")
                witnesses[str(path)] = document
                row = {
                    **_completed_retirement(item, measured, options, index),
                    # This measurement survives a lost per-target receipt, but
                    # never supplies the intent or authority needed for rollback.
                    "retirement_completion": document,
                    "publication_error": row["error"],
                    **({"retained_refs": retained} if retained else {}),
                }
                results[str(path)] = row
                status = "failed"
                break
            try:
                row["after"] = snapshot(path)
            except (contracts.ContractError, OSError):
                row["after"] = None
            if graft is not None and row["writes"] is None:
                if details.get("retirement_intent"):
                    row["retirement_intent"] = details["retirement_intent"]
                if "writes" in details:
                    row["writes"] = None if details["writes"] is None else bool(details["writes"])
                elif row["after"] == current_states[str(path)] and _mode_text(path) == current_modes.get(str(path)):
                    row["writes"] = False
            status = "failed"
        results[str(path)] = row
        if status == "failed":
            break
    return _publish_cleanup_result(
        plan, vault, started, status, results, witnesses=witnesses, reconciled=done,
        previous_receipt_id=previous["receipt_id"] if previous is not None else None,
        writes=_retirement_writes(results), retained=retained,
    )


def _cleanup_publication_rows(
    results: Mapping[str, Mapping[str, Any]], witnesses: Mapping[str, Mapping[str, Any]],
    reconciled: Collection[str], vault: Path, plan_id: str, proofs: ExitStack,
) -> list[Mapping[str, Any]]:
    if not witnesses:
        return list(results.values())
    module = _retirement()
    checks = {}
    for target, document in witnesses.items():
        row = results[target]
        if target not in reconciled and row.get("retirement_completion") is not None:
            continue  # Keep the witness and diagnostics for a new publication error.
        try:
            intent, completed, durable = _bound_measured_retirement(row, document, vault, plan_id)
            if not durable:
                continue
            journal, live = Path(row["retirement_receipt"]), Path(target)
            saved = {"receipt_path": str(journal), "completion_body": completed}
            guard = module._retirement_guards(
                intent, journal, vault, lambda saved=saved: saved, publishing_receipt=True,
            )["before_dispose"]
            recheck = proofs.enter_context(guard())
            observed = _lstat(live)
            if module._matches_after(live, completed):
                checks[target] = recheck, observed
        except (contracts.ContractError, TaskDataError, OSError):
            continue  # The measured copy remains evidence, not authority to write.

    rows = []
    for target, row in results.items():
        if target in checks:
            recheck, observed = checks[target]
            try:
                recheck()
                _require_same_observation(observed, _lstat(Path(target)))
            except (contracts.ContractError, OSError):
                pass
            else:
                if target in reconciled and ("retirement_completion" in row or "publication_error" in row):
                    row = {key: value for key, value in row.items()
                           if key not in {"retirement_completion", "publication_error", "retained_refs"}}
                rows.append(row)
                continue
        if target in witnesses and "retirement_completion" not in row:
            row = {**row, "retirement_completion": witnesses[target]}
        rows.append(row)
    return rows


def _publish_cleanup_result(
    plan: Mapping[str, Any], vault: Path, started: str, status: str,
    results: Mapping[str, Mapping[str, Any]], *, witnesses: Mapping[str, Mapping[str, Any]],
    reconciled: Collection[str], previous_receipt_id: str | None, writes: bool | None = False,
    retained: Any = None,
) -> tuple[dict[str, Any], int]:
    try:
        with ExitStack() as proofs:
            rows = _cleanup_publication_rows(results, witnesses, reconciled, vault, plan["plan_id"], proofs)
            if any(row.get("retirement_completion") is not None for row in rows):
                status = "failed"
            payload = {
                "plan_id": plan["plan_id"],
                "previous_receipt_id": previous_receipt_id,
                "started_at": started,
                "finished_at": _now(),
                "status": status,
                "results": rows,
            }
            receipt = {"schema_version": 1, "receipt_id": _digest(payload), "payload": payload}
            destination = vault / f"cleanup-legacy-receipt-{receipt['receipt_id']}.json"
            save_document(destination, receipt, private_root=vault, darwin_acl="graftRetirement" in plan["payload"])
    except (contracts.ContractError, TaskDataError, OSError):
        envelope, code = _rejection(
            "apply",
            "cleanup may have written targets; receipt persistence failed; preserve the private backup directory",
            3,
        )
        envelope["plan_id"] = plan["plan_id"]
        if retained:
            envelope["cleanup_legacy"]["retained_refs"] = retained
        if plan["payload"].get("purpose") == "retirement-reset" or any(
            _graft_candidate(item) is not None for item in _all_candidates(plan)
        ):
            envelope["writes"] = writes
        return envelope, code
    return _cleanup_apply_result(plan, receipt, destination, writes=writes, retained=retained)


def _argument_path(value: str) -> Path:
    if not value.strip():
        _fail("invalid-path", "cleanup path must not be empty")
    return _safe_path(Path(value).expanduser())


def _retirement_payload(
    selections: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]],
    report: Mapping[str, Any],
    view: Mapping[str, Any],
    candidates: list[dict[str, Any]],
    *,
    vault: Path | None,
    stop: bool,
) -> dict[str, Any]:
    return {
        "purpose": "retirement-reset",
        "backup_root": None if vault is None else str(vault),
        "selections": dict(selections),
        "evidence": list(evidence),
        "projects": [],
        "shared": {
            "skills": {"candidates": [], "blocked": []},
            "mcp": {"candidates": [], "blocked": []},
        },
        "graftRetirement": {
            "selections": dict(selections),
            "evidence": list(evidence),
            "report": report,
            "view": view,
            "candidates": candidates,
        },
        "stop": stop,
    }


def plan_reset_retirement(
    *,
    selections: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]] = (),
    vault: Path | None = None,
    report: Mapping[str, Any] | None = None,
    confirm: str | None = None,
    environ: Mapping[str, str] | None = None,
    standalone: bool = False,
    withdrawal_locks: ExitStack | None = None,
) -> dict[str, Any]:
    """Read-only preview, or recompute, persist, and apply a retirement-only plan."""
    from sbtd_onboard_retirement import _onboard_retirement_view

    environ = os.environ if environ is None else environ
    vault_path = None if vault is None else require_private_directory(_safe_path(Path(vault)), darwin_acl=True)
    bound = _evidence_bindings(evidence, vault_path)
    selected = _inspect_selections(selections, vault_path)
    if standalone or "observation_roots" in selected:
        home = _home(environ)
        observed = selected.get("observation_roots", selected["projects"])
        if _bound_projects(observed, vault_path, _protected_homes(home, environ)) != observed or not (
            set(selected["projects"]) <= set(observed)
        ):
            _fail("scope-conflict", "retirement observation roots do not cover the selected writable projects")
    fresh, view, _ = _onboard_retirement_view(selected, bound, environ=environ)
    if report is not None and _canonical_report(report) != _canonical_report(fresh):
        _fail("binding-violation", "retirement report does not match a fresh inspection")
    if view.get("stop_reason") == WINDOWS_STAGE_PRIVACY_REASON:
        return {
            "mode": "cleanup-legacy", "phase": "plan" if confirm is None else "apply",
            "purpose": "retirement-reset", "status": "blocked", "plan_id": None,
            "retirement_plan_id": None, "plan_path": None, "receipt_path": None, "receipt_id": None,
            "reason": WINDOWS_STAGE_PRIVACY_REASON, "graftRetirement": view, "writes": False,
        }
    stop = bool(view.get("stop"))
    grafts = [] if stop else _actionable_graft(view)
    sealed = [] if stop else _seal_candidates({
        "candidates": [
            dict(item, kind="graft-retire", path=str(item["path"])) for item in grafts
        ],
        "blocked": [],
    })["candidates"]
    if vault_path is not None:
        _require_no_unfinished_rollback(vault_path, _cleanup_effect_paths(sealed))
    payload = _retirement_payload(
        selected, bound, fresh, view, sealed, vault=vault_path, stop=stop
    )
    native_error = None
    try:
        if sys.platform == "darwin" and sealed:
            payload["darwin_metadata_before"] = _seal_cleanup_darwin_metadata(sealed)
        elif _check_linux_cleanup_acls(sealed):
            payload["linux_plain_acls"] = True
    except contracts.ContractError as error:
        if error.code not in {"tree-permissions-unproven", "linux-file-acl-unproven"}:
            raise
        native_error = error.code
        stop = payload["stop"] = True
    if standalone:
        from sbtd_launcher_retirement import retirement_source_context

        payload["retirement_home"] = str(home)
        payload["retirement_context"] = retirement_source_context(selected["host"], home, environ)
        if vault_path is not None:
            _bound_reset_selections({"payload": payload}, environ, vault_path)
    plan_id = _reset_plan_id(payload, vault_path) if sealed and vault_path is not None else _digest(payload)
    plan = {"schema_version": 1, "payload": payload, "plan_id": plan_id}
    status = "blocked" if stop else ("planned" if sealed else "nothing-to-clean")
    preview = {
        "mode": "cleanup-legacy",
        "phase": "plan",
        "purpose": "retirement-reset",
        "status": status,
        "plan_id": plan_id,
        "retirement_plan_id": plan_id,
        "plan": plan,
        "graftRetirement": view,
        "writes": False,
        **({"reason": _PREFLIGHT_REFUSALS[native_error]} if native_error is not None else {}),
    }
    if confirm is None:
        return preview
    if native_error is not None:
        _fail(native_error, _PREFLIGHT_REFUSALS[native_error])
    if confirm != plan_id:
        _fail("confirmation-required", "confirm the sealed retirement-only plan_id")
    if stop or vault_path is None:
        return {
            **preview,
            "phase": "apply",
            "status": "blocked",
            "plan_path": None,
            "receipt_path": None,
            "receipt_id": None,
        }
    destination = vault_path / f"cleanup-legacy-plan-{plan_id}.json"
    key = _rollback_key(plan)
    # Combined reset keeps this same lock through Skill withdrawal.
    with (ExitStack() if withdrawal_locks is None else nullcontext(withdrawal_locks)) as locks:
        locks.enter_context(_cleanup_execution_lock(vault_path, key))
        _require_open_execution(vault_path, key)
        if not os.path.lexists(destination):
            save_document(destination, plan, private_root=vault_path, darwin_acl=True)
        elif read_file(destination, darwin_private_root=vault_path) != _canonical_report(plan):
            _fail("binding-violation", "the saved retirement plan differs from the confirmed plan")
        if not sealed:
            return {
                **preview,
                "phase": "apply",
                "status": "nothing-to-clean",
                "plan_path": str(destination),
                "receipt_path": None,
                "receipt_id": None,
            }
        applied, _code = _apply_cleanup_locked(plan, vault_path, None, environ)
    evidence = applied.get("cleanup_legacy", {})
    receipt = evidence.get("receipt") or {}
    return {
        "mode": "cleanup-legacy",
        "phase": "apply",
        "purpose": "retirement-reset",
        "status": applied["status"],
        "plan_id": plan_id,
        "retirement_plan_id": plan_id,
        "plan_path": str(destination),
        "receipt_path": evidence.get("receipt_path"),
        "receipt_id": receipt.get("receipt_id"),
        "graftRetirement": view,
        "writes": applied.get("writes", False),
        **({"retained_refs": evidence["retained_refs"]} if "retained_refs" in evidence else {}),
        **({"reason": applied["reason"]} if "reason" in applied else {}),
    }


_CLEANUP_RESTORE_KINDS = frozenset({
    "marker-blocks",
    "directory-remove",
    "skill-directory",
    "trellis-uninstall",
    "mcp-server-remove",
})


def _retired_matches(
    row: Mapping[str, Any], *, native: bool = False, check_mode: bool = True,
    darwin_metadata: Mapping[str, Any] | None = None,
) -> Any:
    path = _safe_path(Path(row["path"]))
    if str(path) != row["path"]:
        _fail("binding-violation", "restore path is not canonical")
    if snapshot(path) != row["after"]:
        _fail("state-conflict", "retired target no longer matches its receipt")
    mark = _check_cleanup_darwin_metadata(path, row["after"], darwin_metadata, for_withdrawal=False)
    _check_linux_cleanup_acl(path, row["after"])
    if not check_mode:
        return mark
    owner = row.get("posix_owner")
    if "posix_owner" in row:
        _posix_owner(owner)
        if (
            os.name != "posix" or "posix_owner_after" not in row
            or row["posix_owner_after"] != (None if row["after"]["type"] == "absent" else owner)
        ):
            _fail("binding-violation", "cleanup receipt does not bind POSIX file ownership")
    if row["after"]["type"] == "absent":
        if "mode_after" not in row or row["mode_after"] is not None:
            _fail("binding-violation", "a removed target must record an absent mode")
        return
    if not isinstance(row.get("mode_after"), str):
        _fail("binding-violation", "a retired target must record its mode")
    if owner is not None:
        _posix_live_file(path, row["mode_after"], owner)
    elif _mode_text(path) != row["mode_after"]:
        _fail("state-conflict", "retired target mode does not match its receipt")
    if "identity_after" in row and _retirement()._file_identity(path) != row["identity_after"]:
        _fail("state-conflict", "vendor target identity does not match its measured transition")
    if native:
        from sbtd_retirement import capture_windows_permissions

        capture_windows_permissions(path, row.get("windows_acl_digest_after"))
    return mark


def _preflight_backup(
    row: Mapping[str, Any], vault: Path, live: Path, *, check_mode: bool = True,
    darwin_metadata: Mapping[str, Any] | None = None, embedded: bool = False,
    observations: list[_DarwinCutoverObservation] | None = None,
) -> Any:
    backup = row.get("backup_ref")
    if not isinstance(backup, Mapping) or "path" not in backup or "state" not in backup:
        _fail("backup-conflict", "restore has no trusted backup")
    backup_path = _safe_path(Path(backup["path"]))
    if not backup_path.is_relative_to(vault) or backup_path == live:
        _fail("scope-conflict", "restore backup is outside the private vault")
    if backup.get("state") != row["before"]:
        _fail("backup-conflict", "restore backup does not match the recorded original")
    if "windows_tree_before" in row:
        from sbtd_cleanup_upgrade import check_cleanup_original

        check_cleanup_original(backup, row["windows_tree_before"], private_root=vault)
        return None
    if observations is not None:
        observed = _snapshot_darwin_observed(backup_path, observations=observations)
        if observed != row["before"]:
            _fail("backup-conflict", "restore backup does not match the recorded original")
    elif (sys.platform != "darwin" or row["before"]["type"] == "absent") and snapshot(backup_path) != row["before"]:
        _fail("backup-conflict", "restore backup does not match the recorded original")
    mark = _check_cleanup_darwin_metadata(
        backup_path, row["before"], darwin_metadata, source=str(live), for_withdrawal=False, backup=True,
    )
    _check_linux_cleanup_acl(backup_path, row["before"])
    if "descendant_modes_digest_before" in row and (
        row["before"]["type"] != "directory"
        or _descendant_modes_digest(backup_path) != row["descendant_modes_digest_before"]
    ):
        _fail("state-conflict", "restore backup descendant modes do not match the recorded modes")
    if check_mode and row["before"]["type"] != "absent":
        mode = row.get("mode_before")
        if not isinstance(mode, str) or _mode_text(backup_path) != mode:
            _fail("state-conflict", "restore backup mode does not match the recorded mode")
    if sys.platform == "darwin" and row["before"]["type"] != "absent" and not embedded:
        _require_private_darwin_parents(backup_path, vault)
    return mark


def _preflight_retirement_receipt(
    row: Mapping[str, Any], candidate: Mapping[str, Any], vault: Path, target: Path,
) -> None:
    receipt_path = _safe_path(Path(row["retirement_receipt"]))
    if not receipt_path.is_relative_to(vault) or not receipt_path.is_file():
        _fail("scope-conflict", "retirement receipt is outside the private vault")
    payload = _read_document(receipt_path, "receipt_id", vault=vault, darwin_acl=True)["payload"]
    schema = getattr(_retirement(), "RECEIPT_SCHEMA", None)
    if (
        payload.get("schema") != schema
        or payload.get("target") != str(target)
        or payload.get("candidate_id") != candidate.get("id")
        or "plan_id" in payload
        or "intent_id" in payload
        or payload.get("action") != candidate.get("action")
    ):
        _fail("binding-violation", "retirement receipt target is not the restore path")
    if (
        payload.get("before") != row["before"]
        or payload.get("after") != row["after"]
        or payload.get("mode_before") != row.get("mode_before")
        or payload.get("mode_after") != row.get("mode_after")
    ):
        _fail("state-conflict", "retirement receipt does not match the cleanup row")
    if os.name == "nt" and any(payload.get(key) != row.get(key) for key in (
        "backup_ref", "windows_acl_digest", "windows_acl_digest_after",
    )):
        _fail("binding-violation", "the retirement receipt does not bind the same Windows ACL backup")
    backup = payload.get("backup_ref")
    if not isinstance(backup, Mapping) or "path" not in backup:
        _fail("backup-conflict", "retirement receipt has no trusted backup")
    backup_path = _safe_path(Path(backup["path"]))
    if not backup_path.is_relative_to(vault) or backup_path == target:
        _fail("scope-conflict", "retirement receipt backup is outside the private vault")
    if snapshot(backup_path) != row["before"]:
        _fail("backup-conflict", "retirement receipt backup does not match the recorded original")
    if row["before"]["type"] != "absent" and _mode_text(backup_path) != row.get("mode_before"):
        _fail("state-conflict", "retirement receipt backup mode does not match the recorded mode")


def _bound_graft_paths(
    plan: Mapping[str, Any], environ: Mapping[str, str], vault: Path,
    *, targets: Collection[str] | None = None,
) -> set[str]:
    payload = plan["payload"]
    if payload.get("purpose") == "retirement-reset":
        return _allowed_graft_paths(_bound_reset_selections(plan, environ, vault))
    if payload.get("graftRetirement") is None:
        return set()
    if targets is None:
        return _allowed_graft_paths(_bound_cleanup_selections(plan, environ, vault))
    grafts = [
        graft for item in _all_candidates(plan)
        if item["path"] in targets and (graft := _graft_candidate(item)) is not None
    ]
    if not grafts:
        return set()
    sealed = payload["graftRetirement"]
    selections = sealed["selections"]
    if (report_selections := sealed["report"].get("selections")) is not None and report_selections != selections:
        _fail("binding-violation", "retirement selections differ from their sealed report")
    allowed = set()
    module = _retirement()
    for host in ("codex", "omp"):
        relevant = {
            (role, graft["path"]) for graft in grafts
            if (role := module._host_role(graft)).startswith(f"{host}-")
        }
        if not relevant:
            continue
        stored = [selection for selection in selections if selection["host"] == host]
        if len(stored) != 1 or stored[0]["vault"] != str(vault):
            _fail("binding-violation", "restore does not bind the selected host domain")
        current = _domain_paths(host, _home(environ), environ)
        allowed.update(
            row["path"] for row in current
            if (row["role"], row["path"]) in relevant and row in stored[0]["configs"]
        )
    project_rules = {str(Path(project["root"]) / "AGENTS.md") for project in payload["projects"]}
    allowed.update(project_rules & _allowed_graft_paths(selections) & {
        graft["path"] for graft in grafts if module._host_role(graft) == "agents-fence"
    })
    return allowed


def _validate_completed_scope(
    plan: Mapping[str, Any], done: Mapping[str, Any], vault: Path, environ: Mapping[str, str],
    *, legacy_retry: bool = False,
) -> None:
    if plan["payload"].get("purpose") == "retirement-reset":
        _validate_retirement_plan(plan, vault)
        _check_candidate_paths(plan, vault, targets=done)
    else:
        _validate_cleanup_paths(plan, vault, environ, targets=done, legacy_retry=legacy_retry)
        if done and (plan["payload"].get("graftRetirement") or {}).get("blocked"):
            _fail("blocked-target", "the sealed retirement inspection is blocked")


def _preflight_restore_row(
    row: Mapping[str, Any],
    candidate: Mapping[str, Any],
    vault: Path,
    allowed: set[str],
    *,
    rehearse_permissions: bool = True,
    darwin_metadata: Mapping[str, Any] | None = None,
) -> None:
    path = _safe_path(Path(row["path"]))
    if str(path) != candidate["path"]:
        _fail("binding-violation", "restore path is not the sealed candidate")
    kind = candidate.get("kind")
    graft = _graft_candidate(candidate)
    native = os.name == "nt" and graft is not None
    native_tree = kind == "skill-directory" and "windows_tree_before" in candidate
    if "windows_tree_before" in candidate and (os.name != "nt" or not native_tree):
        _fail("binding-violation", "Windows tree proof belongs only to a published Skill retirement")
    if os.name == "nt" and not native and not native_tree:
        _fail("windows-rollback-acl-unproven", _WINDOWS_ROLLBACK_ACL_UNPROVEN)
    if row.get("retirement_receipt"):
        if graft is None or graft["path"] not in allowed:
            _fail(
                "binding-violation",
                "only a retirement-owned target inside the active domain can be restored from a retirement receipt",
            )
        if "retirement_plan_id" not in row:
            if kind != "graft-retire":
                _fail("binding-violation", "composed retirement has no plan-bound receipt")
            _preflight_retirement_receipt(row, candidate, vault, path)
        if row.get("mode_before") != graft.get("mode") or (
            kind == "graft-retire" and row.get("mode_after") != (
                None if row["after"]["type"] == "absent" else graft.get("mode")
            )
        ):
            _fail("binding-violation", "retirement receipt mode differs from the sealed candidate")
        if os.name == "posix" and row.get("posix_owner") != graft.get("posix_owner"):
            _fail("binding-violation", "retirement receipt owner differs from the sealed candidate")
    elif graft is not None:
        _fail("binding-violation", "retirement removal has no receipt")
    elif kind not in _CLEANUP_RESTORE_KINDS:
        _fail("scope-conflict", "rollback refused an unknown cleanup kind")
    if native:
        if graft["path"] not in allowed:
            _fail("scope-conflict", "the Windows retirement target is outside the active domain")
        digest = graft.get("windows_acl_digest")
        if (
            row.get("windows_acl_digest") != digest
            or "windows_acl_digest_after" not in row
            or row["windows_acl_digest_after"] != (None if row["after"]["type"] == "absent" else digest)
            or row.get("mode_before") != graft.get("mode")
            or row.get("mode_after") != (None if row["after"]["type"] == "absent" else row["mode_before"])
        ):
            _fail("binding-violation", "cleanup receipt does not match the sealed retirement permissions")
    _retired_matches(row, native=native, darwin_metadata=darwin_metadata)
    _preflight_backup(row, vault, path, darwin_metadata=darwin_metadata)
    if native:
        from sbtd_retirement import retained_windows_permissions

        retained = retained_windows_permissions(row["backup_ref"], digest, vault=vault)
        if rehearse_permissions:
            preflight_windows_permissions(path, retained)


def _candidate_launchers(
    plan: Mapping[str, Any], candidate: Mapping[str, Any], original_row: Mapping[str, Any] | None,
) -> tuple[tuple[str, str], ...]:
    """Bind launcher availability to every publisher entry in the live or retained original."""
    graft = _graft_candidate(candidate)
    if graft is None:
        return ()
    module = _retirement()
    role = module._host_role(graft)
    if role == "agents-fence":
        return ()
    report = plan["payload"]["graftRetirement"]["report"]
    if plan["payload"].get("purpose") == "cleanup-legacy":
        report = report["merged"]
    entries = {(entry["role"], entry["entry"]) for entry in graft["entries"]}
    source = candidate["path"] if original_row is None else original_row["backup_ref"]["path"]
    raw = read_file(Path(source), candidate["before"])
    recognized, _ = module._watch(raw, role, set())
    launchers = dict(recognized)
    matching = {}
    for item in report["items"]:
        if item["path"] != graft["path"] or item["write_authority"] is not True:
            continue
        entry = (item["role"], item["entry"])
        if entry in entries:
            if entry in matching:
                _fail("binding-violation", "the retirement report repeats a restored registration")
            matching[entry] = item
    if not entries or matching.keys() != entries:
        _fail("binding-violation", "restore registrations do not match the sealed retirement report")
    required = set()
    for (_, key), item in matching.items():
        published = item["launcher"]
        if (
            item["before"] != candidate["before"] or not isinstance(published, Mapping)
            or published.get("presence") not in {"absent", "present", "unknown"}
            or published.get("present") is not (published["presence"] == "present")
            or (item["status"] == "dangling") != (published["presence"] == "absent")
            or key not in launchers or published["path"] != launchers[key]
        ):
            _fail("binding-violation", "the retired registration does not bind the publisher's launcher")
        required.add((published["path"], published["presence"]))
    return tuple(sorted(required))


def _require_rollback_launchers(launchers: Sequence[tuple[str, str]]) -> None:
    module = _retirement()
    if any(not module.launcher_availability_matches(path, state) for path, state in launchers):
        _fail("launcher-dependency-conflict", _ROLLBACK_LAUNCHER_CONFLICT)


def _restore_retired(
    row: Mapping[str, Any], vault: Path, target: Path, *, native: bool,
    before_publish: Callable[[], None] | None = None,
    darwin_metadata: Mapping[str, Any] | None = None,
) -> None:
    path = _safe_path(target)
    if str(path) != row["path"]:
        _fail("binding-violation", "restore target is not the sealed plan path")
    _retired_matches(row, native=native, darwin_metadata=darwin_metadata)
    if row.get("retirement_receipt"):
        receipt_path = _safe_path(Path(row["retirement_receipt"]))
        intent_options = {}
        if "retirement_plan_id" in row:
            intent_options = {
                "plan_id": row["retirement_plan_id"],
                "backup_path": Path(row["backup_ref"]["path"]),
                "retirement_completion": row.get("retirement_completion"),
            }
        _retirement().restore_candidate(
            receipt_path,
            scope=path.parent,
            vault=vault,
            expected={
                "type": row["after"]["type"],
                "checksum": row["after"]["checksum"],
                "mode": row.get("mode_after"),
                **({"windows_acl_digest": row["windows_acl_digest_after"]} if native else {}),
                **({"posix_owner": row["posix_owner"]} if os.name == "posix" else {}),
                **({"darwin_provenance": darwin_metadata[str(path)]} if darwin_metadata is not None else {}),
            },
            target=path,
            **({"before_publish": before_publish} if before_publish is not None else {}),
            **intent_options,
        )
        return
    if "windows_tree_before" in row:
        from sbtd_cleanup_upgrade import (
            check_restored_cleanup_tree,
            restore_cleanup_tree,
        )

        proof = row["windows_tree_before"]
        restored_identity: list[str] = []

        def recheck() -> None:
            if before_publish is not None:
                before_publish()

        restore_cleanup_tree(
            row["backup_ref"], path, proof, scope=path.parent, private_root=vault,
            before_publish=recheck, on_commit=restored_identity.append,
        )
        if not restored_identity:
            _fail("post-state-conflict", "Windows rollback has no publication identity")
        check_restored_cleanup_tree(
            path, row["backup_ref"], proof, private_root=vault, expected_identity=restored_identity[0],
        )
        return
    if native:
        _fail("binding-violation", "Windows rollback requires a measured retirement receipt")

    def verify_backup() -> None:
        _preflight_backup(row, vault, path, darwin_metadata=darwin_metadata)

    if darwin_metadata is not None or row["before"]["type"] == "directory":
        verify_backup()
    if row["before"]["type"] == "directory":
        options = {} if darwin_metadata is None else {
            "provenance": darwin_metadata[str(path)]["provenance"], "before_publish": verify_backup,
            "darwin_private_root": vault,
        }
        if sys.platform.startswith("linux"):
            options.update(require_plain_linux_acl=True, before_publish=verify_backup)
        _restore_posix_directory(row["backup_ref"], path, row["posix_tree_permissions_before"], **options)
    elif row["before"]["type"] == "file":
        file_options = {
            "posix_mode": int(row["mode_before"], 8),
            "posix_owner": _posix_owner(row.get("posix_owner")),
        }
        if row["after"]["type"] == "file":
            file_options["expected_posix_identity"] = _posix_live_file(path, row["mode_after"], row["posix_owner_after"])
        if native_options := _cleanup_file_options(darwin_metadata, str(path)):
            verify_backup()
            file_options.update(native_options, before_publish=verify_backup)
        write_file(
            path,
            read_file(Path(row["backup_ref"]["path"]), row["before"], darwin_private_root=vault),
            row["after"],
            scope=path.parent,
            **file_options,
        )
    else:
        _fail("unsupported-operation", "rollback cannot restore this retired resource")
    _restored_matches(row, path, darwin_metadata=darwin_metadata)


def _restored_matches(
    row: Mapping[str, Any], path: Path, *, darwin_metadata: Mapping[str, Any] | None = None,
) -> None:
    if snapshot(path) != row["before"] or _mode_text(path) != row.get("mode_before"):
        _fail("post-state-conflict", "rollback did not restore the recorded bytes and mode")
    _check_cleanup_darwin_metadata(path, row["before"], darwin_metadata, for_withdrawal=False)
    _check_linux_cleanup_acl(path, row["before"])
    if "posix_owner" in row:
        _posix_live_file(path, row["mode_before"], row["posix_owner"])
    if row["before"]["type"] == "directory" and (
        _descendant_modes_digest(path) != row["descendant_modes_digest_before"]
    ):
        _fail("post-state-conflict", "rollback did not restore the recorded descendant modes")
    if "posix_tree_permissions_before" in row:
        _check_tree_permissions(path, row["posix_tree_permissions_before"])


def rollback_cleanup_legacy(
    plan_path: Path,
    *,
    confirm_cleanup: str | None,
    cleanup_receipt_path: Path,
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], int]:
    """Restore succeeded rows only after plan, domain, state and backup checks."""
    environ = dict(os.environ) if environ is None else environ
    try:
        def before_lock(plan: Mapping[str, Any], vault: Path) -> None:
            _prepare_cleanup_rollback(plan_path, plan, vault, cleanup_receipt_path, environ, rehearse=False)

        with _locked_cleanup_plan(plan_path, confirm_cleanup, "rollback", before_lock=before_lock) as (plan, vault):
            return _rollback_cleanup_locked(plan_path, plan, vault, cleanup_receipt_path, environ)
    except _CLEANUP_PREFLIGHT_ERRORS as error:
        return _rollback_preflight_rejection(error)


def _prepare_cleanup_rollback(
    plan_path: Path, plan: Mapping[str, Any], vault: Path, cleanup_receipt_path: Path,
    environ: Mapping[str, str], *, rehearse: bool,
):
    if "graftRetirement" not in plan["payload"]:
        _fail("legacy-cleanup-rollback-unproven", _PREFLIGHT_REFUSALS["legacy-cleanup-rollback-unproven"])
    rollback_key = _rollback_key(plan)
    _require_open_execution(vault, rollback_key)
    receipt_path = _safe_path(cleanup_receipt_path)
    if not receipt_path.is_relative_to(vault) or receipt_path == plan_path:
        _fail("scope-conflict", "cleanup receipt is outside the plan vault")
    candidates = _all_candidates(plan)
    darwin_metadata = _bound_cleanup_darwin_metadata(plan, candidates)
    _results, done, _progressed, vendor_rows, cleanup_receipt = _previous_receipt(
        receipt_path, plan, vault, environ, require_receipt_scope=True, darwin_metadata=darwin_metadata,
    )
    _validate_completed_scope(plan, done, vault, environ)
    _require_latest_cleanup_receipt(vault, receipt_path, plan["plan_id"], cleanup_receipt["receipt_id"])
    allowed = _bound_graft_paths(plan, environ, vault, targets=done)
    rows = []
    launchers_by_target = {}
    for candidate in candidates:
        row = done.get(candidate["path"])
        if row is None:
            continue
        sealed_target = _safe_path(Path(candidate["path"]))
        if str(sealed_target) != row["path"]:
            _fail("binding-violation", "receipt path is not the sealed plan target")
        _preflight_restore_row(
            row, candidate, vault, allowed, rehearse_permissions=rehearse, darwin_metadata=darwin_metadata,
        )
        if launchers := _candidate_launchers(plan, candidate, row):
            _require_rollback_launchers(launchers)
            launchers_by_target[sealed_target] = launchers
        native = os.name == "nt" and _graft_candidate(candidate) is not None
        if row["kind"] == "trellis-uninstall":
            for path, transition in vendor_rows[row["path"]].items():
                if path == row["path"]:
                    if "posix_tree_permissions_before" in transition:
                        row = dict(row, posix_tree_permissions_before=transition["posix_tree_permissions_before"])
                    rows.append((row, sealed_target, native))
                elif path not in done:
                    rows.append((transition, Path(path), False))
        else:
            if os.name == "posix" and row["before"]["type"] == "directory":
                tree_permissions = _bound_tree_permissions(candidate)[row["path"]]
                row = dict(row, posix_tree_permissions_before=tree_permissions)
            rows.append((row, sealed_target, native))
    if sys.platform.startswith("linux") and (
        rows and plan["payload"].get("linux_plain_acls") is not True
        and (plan["payload"].get("linux_plain_file_acls") is not True or any(
            row["before"]["type"] == "directory" for row, _, _ in rows
        ))
    ):
        _fail("linux-file-acl-unproven", _PREFLIGHT_REFUSALS["linux-file-acl-unproven"])
    directories = {}
    for row, target, _native in rows:
        if row["before"]["type"] != "directory" or "windows_tree_before" in row:
            continue
        if "descendant_modes_digest_before" not in row:
            _fail("descendant-modes-unproven", _PREFLIGHT_REFUSALS["descendant-modes-unproven"])
        permissions = row.get("posix_tree_permissions_before")
        if permissions is None:
            _fail("posix-tree-permissions-unproven", _POSIX_TREE_UNPROVEN)
        modes = {
            relative: f"{stat.S_IMODE(value[2]):04o}"
            for relative, value in permissions.items() if relative != "."
        }
        if (
            _digest(modes) != row["descendant_modes_digest_before"]
            or f"{stat.S_IMODE(permissions['.'][2]):04o}" != row.get("mode_before")
        ):
            _fail("binding-violation", "directory modes do not agree with sealed permission evidence")
        directories[target] = row
    restore = []
    covered = {}
    for row, target, native in reversed(rows):
        # An enclosing original restores every pruned descendant exactly once.
        parent = next((parent for parent in reversed(target.parents) if parent in directories), None)
        if parent is None:
            if not target.parent.is_dir():
                _fail("state-conflict", "a rollback parent directory is missing")
            restore.append((row, target, native))
            continue
        parent_row = directories[parent]
        relative = target.relative_to(parent)
        original = Path(parent_row["backup_ref"]["path"]) / relative
        parent_permissions = parent_row["posix_tree_permissions_before"]
        if row["before"]["type"] == "directory" and any(
            parent_permissions.get((relative / entry).as_posix()) != value
            for entry, value in row["posix_tree_permissions_before"].items()
        ):
            _fail("binding-violation", "nested directory permissions do not agree with the enclosing original")
        if "posix_owner" in row and parent_permissions.get(relative.as_posix()) != [
            *_posix_owner(row["posix_owner"]), stat.S_IFREG | int(row["mode_before"], 8),
        ]:
            _fail("binding-violation", "nested file permissions do not agree with the enclosing original")
        _preflight_backup({
            **row, "backup_ref": {"path": str(original), "state": row["before"]},
        }, vault, target, darwin_metadata=darwin_metadata, embedded=True)
        if target in launchers_by_target:
            _fail("scope-conflict", "the restore directory overlaps a retirement registration")
        covered.setdefault(parent, []).append((row, target))
    affected = {str(target) for _, target, _ in restore}
    _require_no_unfinished_rollback(vault, affected)
    if rehearse:
        for row, target, _native in restore:
            if os.name == "posix" and row["before"]["type"] == "file":
                preflight_posix_permissions(
                    target, _posix_owner(row.get("posix_owner")), int(row["mode_before"], 8),
                    **_cleanup_file_options(darwin_metadata, str(target)),
                )
            elif os.name == "posix" and row["before"]["type"] == "directory":
                _preflight_posix_tree_permissions(
                    target, row["posix_tree_permissions_before"],
                    provenance=None if darwin_metadata is None else darwin_metadata[str(target)]["provenance"],
                    require_plain_linux_acl=sys.platform.startswith("linux"),
                )
    return rollback_key, receipt_path, cleanup_receipt["receipt_id"], affected, restore, covered, launchers_by_target, darwin_metadata


def _rollback_preflight_rejection(error: BaseException) -> tuple[dict[str, Any], int]:
    code = getattr(error, "code", None)
    reason = (
        "retirement outcome is unproven; preserve the private vault" if code == "retirement-interrupted"
        else _PREFLIGHT_REFUSALS.get(code, "rollback confirmation, scope, identity or evidence validation failed")
    )
    envelope, status = _rejection("rollback", reason)
    if retained := getattr(error, "retained_refs", None):
        envelope["cleanup_legacy"]["retained_refs"] = retained
    return envelope, status


def _rollback_cleanup_locked(
    plan_path: Path, plan: Mapping[str, Any], vault: Path, cleanup_receipt_path: Path,
    environ: Mapping[str, str],
) -> tuple[dict[str, Any], int]:
    try:
        rollback_key, receipt_path, receipt_id, affected, restore, covered, launchers_by_target, darwin_metadata = (
            _prepare_cleanup_rollback(plan_path, plan, vault, cleanup_receipt_path, environ, rehearse=True)
        )
        evidence = {"receipt_path": str(receipt_path)}
        intent_path, completion_path = _rollback_paths(vault, rollback_key)
        binding = {
            "plan_id": plan["plan_id"], "cleanup_receipt_id": receipt_id, "targets": sorted(affected),
        }
        intent_id = _digest(binding)
        save_document(intent_path, {
            "schema_version": 1, "payload": binding, "intent_id": intent_id,
        }, private_root=vault, darwin_acl=True)
        evidence["rollback_intent_path"] = str(intent_path)
    except _CLEANUP_PREFLIGHT_ERRORS as error:
        return _rollback_preflight_rejection(error)
    try:
        for row, sealed_target, native in restore:
            launchers = launchers_by_target.get(sealed_target)
            _restore_retired(
                row, vault, sealed_target, native=native,
                darwin_metadata=darwin_metadata,
                **({"before_publish": lambda paths=launchers: _require_rollback_launchers(paths)} if launchers else {}),
            )
            for nested, path in covered.get(sealed_target, ()):
                _restored_matches(nested, path, darwin_metadata=darwin_metadata)
        completion = {**binding, "intent_id": intent_id}
        rollback_id = _digest(completion)
        save_document(completion_path, {
            "schema_version": 1, "payload": completion, "rollback_id": rollback_id,
        }, private_root=vault, darwin_acl=True)
        evidence.update(rollback_receipt_path=str(completion_path), rollback_receipt_id=rollback_id)
    except (contracts.ContractError, TaskDataError, OSError, ValueError) as error:
        envelope, code = _rejection(
            "rollback", _ROLLBACK_LAUNCHER_CONFLICT
            if getattr(error, "code", None) == "launcher-dependency-conflict"
            else "rollback completion is unproven; preserve the private backups", 3,
        )
        envelope["plan_id"] = plan["plan_id"]
        if retained := getattr(error, "retained_refs", None):
            evidence["retained_refs"] = retained
        envelope["cleanup_legacy"] = evidence
        return envelope, code
    status = "rolled-back" if restore else "nothing-to-rollback"
    return {
        "mode": "cleanup-legacy",
        "phase": "rollback",
        "status": status,
        **({"reason": "No completed cleanup targets needed restoration. The original plan is closed."}
           if not restore else {}),
        "plan_id": plan["plan_id"],
        "retirement_plan_id": plan["plan_id"]
        if plan["payload"].get("purpose") == "retirement-reset"
        else None,
        "projects": [
            {"root": project["root"], "status": status}
            for project in plan["payload"]["projects"]
        ],
        "cleanup_legacy": evidence,
    }, 0


def run_cleanup_legacy(args: Any) -> int:
    try:
        if args.phase == "plan":
            from onboard import resolve_global_skills_dir

            roots = [
                _argument_path(value.strip()) for value in args.projects_root.split(",")
            ]
            skills_root, _source = resolve_global_skills_dir(args.global_skills_dir, follow_links=False)
            envelope, code = plan_cleanup_legacy(
                roots,
                _argument_path(args.backup_root),
                skills_root=skills_root,
                environ=dict(os.environ),
                retirement_evidence=getattr(args, "retirement_evidence", None),
            )
        elif args.phase == "rollback":
            envelope, code = rollback_cleanup_legacy(
                _argument_path(args.plan),
                confirm_cleanup=args.confirm_cleanup,
                cleanup_receipt_path=_argument_path(args.cleanup_receipt),
                environ=dict(os.environ),
            )
        else:
            envelope, code = apply_cleanup_legacy(
                _argument_path(args.plan),
                confirm_cleanup=args.confirm_cleanup,
                cleanup_receipt_path=_argument_path(args.cleanup_receipt)
                if args.cleanup_receipt
                else None,
                environ=dict(os.environ),
            )
    except (
        contracts.ContractError,
        TaskDataError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ImportError,
        RuntimeError,
    ) as error:
        envelope, code = _rejection(
            args.phase,
            error.message if isinstance(error, contracts.ContractError) and error.code in {"launcher-scope-unproven", "invalid-path"}
            else "cleanup scope, dependencies or private evidence could not be validated",
        )
    if args.json:
        # Standalone cleanup envelope, not a migration-schema document.
        print(contracts.canonical_json_bytes(envelope).decode("utf-8"))
    else:
        print(f"Cleanup legacy {args.phase}: {envelope['status']}")
        if args.phase == "plan":
            print(RETIRED_SKILL_SCOPE)
            shared = envelope.get("cleanup_legacy", {}).get("plan", {}).get("payload", {}).get("shared", {})
            for item in shared.get("skills", {}).get("blocked", []):
                print(f"- Preserved {item['path']}: {item['reason']}")
        rollback_id = envelope.get("retirement_plan_id") or envelope.get("plan_id")
        receipt = envelope.get("receipt_path") or (
            envelope.get("cleanup_legacy") or {}
        ).get("receipt_path")
        if rollback_id and receipt:
            print(f"Rollback confirm is sealed plan_id {rollback_id}")
            print(f"Private receipt {receipt}")
        print(
            envelope.get(
                "reason",
                "Inspect private --json output before confirming any deletion.",
            )
        )
    return code
