"""Read-only host discovery and receipt-bound global instruction updates."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import secrets
import stat
import sys
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sbtd_retirement_permissions as windows_permissions
from onboard_contracts import (
    ContractError,
    _rules_paths_conflict,
    load_document,
    seal_document,
    validate_document,
)
from sbtd_installer_omp import DestinationChanged, _pin_parent, destination_identity
from sbtd_migration_files import (
    _canonical,
    _lstat,
    _require_plain_linux_file_acl,
    _require_same_observation,
    _snapshot_darwin_file_provenance,
    assert_private_file,
    backup_reference,
    read_file,
    remove_reference,
    require_private_directory,
    save_document,
    snapshot_with_mode,
    write_file,
)
from sbtd_upgrade_paths import same_directory

INSTALLER_WRITE_CONTRACT = 3

RULE_NAMES = {"codex": "AGENTS.md", "oh-my-pi": "AGENTS.md", "antigravity": "AGENTS.md",
              "claude": "CLAUDE.md", "kimi": "AGENTS.md"}
_PROHIBITED_GEMINI_RULES = (
    ".gemini/GEMINI.md", ".gemini/config/GEMINI.md",
    ".gemini/AGENTS.md", ".gemini/config/mcp_config.json",
)
# Exact released templates, not markers or a heuristic based on document contents.
KNOWN_RULES = frozenset({
    "d897ec732d1e3e162bf6bc78b402a2b38f10c3b8ff5eb85e69d32f0659de3a96",  # v2.2.0-rc.2
    "8a1b912a43151d5e1402ecd74d6e0aafe9ef784bcc9b337c69e3f9d3cbcc9ffb",  # v2.2.0
    "bb30484a3aecad5cd22908556095d9853073408c1fc16a51cc907aec41c5ab67",  # v2.3.0-rc.1
})
_ERRORS = (ContractError, DestinationChanged, OSError)


def absolute_path(raw: str, home: Path) -> Path:
    path = Path(raw)
    if path.parts[:1] == ("~",):
        return home.joinpath(*path.parts[1:])
    return path.absolute()


def native_root(platform: str, home: Path, environ: Mapping[str, str]) -> tuple[Path, str]:
    if platform == "oh-my-pi":
        from sbtd_omp_sources import active_omp_agent_dir

        settings = active_omp_agent_dir(home=home, environ=environ)
        source = "default"
        if settings["profile"] is not None:
            source = "OMP_PROFILE" if environ.get("OMP_PROFILE") else "PI_PROFILE"
        elif settings["override"]:
            source = "PI_CODING_AGENT_DIR"
        if environ.get("PI_CONFIG_DIR") and not settings["override"]:
            source = "PI_CONFIG_DIR" if source == "default" else source + "+PI_CONFIG_DIR"
        agent_dir = settings["agent_dir"]
        assert isinstance(agent_dir, Path)
        return agent_dir, source
    if platform == "antigravity":
        return home / ".gemini" / "config", "default"
    variable, directory = {
        "codex": ("CODEX_HOME", ".codex"), "claude": ("CLAUDE_CONFIG_DIR", ".claude"),
        "kimi": ("KIMI_CODE_HOME", ".kimi-code"),
    }[platform]
    raw = environ.get(variable, "").strip()
    if not raw:
        return home / directory, "default"
    root = absolute_path(raw, home)
    if platform == "codex" and (
        "orca" in environ.get("CODEX_HOME_SOURCE", "").lower()
        or any("orca" in part.lower().lstrip(".").replace("-", " ").split() for part in root.parts)
        or any(environ.get(key) for key in ("ORCA_CODEX_HOME", "ORCA_WORKTREE_ID", "ORCA_WORKSPACE_ID"))
    ):
        return root, "CODEX_HOME (Orca-managed)"
    return root, variable


def _root_identity(root: Path) -> list[list[int]] | None:
    _canonical(root)
    identity = destination_identity(root, directory=True)
    if identity[-1] is None:
        return None
    if any(part is None for part in identity):
        raise DestinationChanged("native configuration root changed during discovery")
    return [part for part in identity if part is not None]


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _stamp(info: os.stat_result | None) -> list[int] | None:
    if info is None:
        return None
    if not stat.S_ISREG(info.st_mode) or not info.st_ino or info.st_nlink != 1:
        raise ContractError("unsafe-path", "global rules require a regular file with exactly one link")
    return [info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _state(path: Path) -> tuple[dict[str, Any], list[int] | None]:
    _canonical(path)
    before = _stamp(_lstat(path))
    if before is None:
        return {"type": "absent", "checksum": None}, None
    state, _ = snapshot_with_mode(path, expected_type="file")
    if state is None or state["type"] != "file" or _stamp(_lstat(_canonical(path))) != before:
        raise DestinationChanged("rules changed during inspection")
    return state, before


def _access(
    path: Path, state: dict[str, Any], info: os.stat_result, *, replay: bool = True,
) -> tuple[dict[str, Any], bytes | None]:
    """Capture permissions and prove privacy when the original must be replayed."""
    access: dict[str, Any] = {"mode": f"{stat.S_IMODE(info.st_mode):04o}"}
    descriptor = None
    if os.name == "nt":
        descriptor = windows_permissions.capture(path)
        if replay:
            windows_permissions.require_private_file_replay(descriptor)
        access["windows_acl_digest"] = windows_permissions.digest(descriptor)
    else:
        access["posix_owner"] = [info.st_uid, info.st_gid]
        if sys.platform == "darwin":
            access["darwin_provenance"] = _snapshot_darwin_file_provenance(path, state)
        elif sys.platform.startswith("linux"):
            _require_plain_linux_file_acl(path, info)
    _require_same_observation(info, _lstat(_canonical(path)))
    return access, descriptor


@dataclass(frozen=True)
class RulesTarget:
    platform: str
    path: Path
    source: str
    state: str
    action: str
    before: dict[str, Any] | None = None
    stamp: list[int] | None = None
    parent: list[list[int]] | None = None
    reason: str | None = None
    access: dict[str, Any] | None = None

    def report(self) -> dict[str, Any]:
        return {"platform": self.platform, "path": str(self.path), "source": self.source,
                "state": self.state, "action": self.action,
                "sha256": self.before["checksum"] if self.before else None, "reason": self.reason}


@dataclass
class RulesPlan:
    content: bytes
    targets: list[RulesTarget]
    warnings: list[str]
    root: Path | None
    root_identity: list[list[int]] | None

    @property
    def blocked(self) -> bool:
        return any(row.action == "blocked" for row in self.targets)

    @property
    def writes(self) -> list[RulesTarget]:
        return [row for row in self.targets if row.action == "write"]

    def report(self) -> dict[str, Any]:
        return {"blocked": self.blocked, "targets": [row.report() for row in self.targets],
                "warnings": self.warnings}

    def require_root(self) -> None:
        if self.root is not None and (self.root_identity is None or _root_identity(self.root) != self.root_identity):
            raise DestinationChanged("the selected native configuration root changed; initialize or preview again")


def _warnings(path: Path, label: str) -> list[str]:
    try:
        info = _lstat(_canonical(path))
        if info is not None and stat.S_ISREG(info.st_mode) and info.st_size:
            return [f"{path}: {label}. Disk placement does not prove new-session loading."]
    except _ERRORS:
        return [f"{path}: could not inspect possible rules shadowing or accumulation without following links."]
    return []


def skill_warnings(home: Path, names: tuple[str, ...]) -> list[str]:
    warnings = []
    for root in (home / ".gemini/antigravity-cli/skills", home / ".gemini/skills"):
        try:
            if _root_identity(root) is None:
                continue
            for name in names:
                if _lstat(root / name) is not None:
                    warnings.append(f"{root / name}: higher-priority Antigravity Skill may shadow the configured copy.")
        except _ERRORS:
            warnings.append(f"{root}: possible Antigravity Skill shadowing; unsafe path was not followed.")
    return warnings


def _require_no_linux_default_acl(parent: Path) -> None:
    try:
        os.getxattr(parent, "system.posix_acl_default", follow_symlinks=False)
    except OSError as error:
        if error.errno == errno.ENODATA:
            return
        raise ContractError("unsafe-path", "cannot prove absence of a default POSIX ACL") from error
    raise ContractError("unsafe-path", "the rules parent has a default POSIX ACL")


def _target(platform: str, path: Path, source: str, checksum: str, *, selected: bool, sync: bool) -> RulesTarget:
    try:
        parent = _root_identity(path.parent)
        if parent is None:
            raise DestinationChanged("the rule file's parent must already exist")
        state, stamp = _state(path)
        if stamp is None and sys.platform.startswith("linux"):
            _require_no_linux_default_acl(path.parent)
    except _ERRORS as error:
        return RulesTarget(platform, path, source, "unsafe", "blocked" if selected else "preserved", reason=str(error))
    observed = state["checksum"]
    if observed == checksum:
        classification, action = "identical", "skipped-already-valid"
    elif observed is None or observed in KNOWN_RULES:
        classification = "missing" if observed is None else "known-template"
        action = "write" if selected or sync or observed is not None else "needs-sync"
    else:
        classification = "custom"
        action = "write" if selected or sync else "needs-sync"
    access = None
    if action != "skipped-already-valid" and stamp is not None:
        try:
            info = _lstat(path)
            if info is None or _stamp(info) != stamp:
                raise DestinationChanged("rules changed while observing their permissions")
            access, _ = _access(path, state, info)
        except _ERRORS as error:
            return RulesTarget(platform, path, source, "unsafe", "blocked" if selected else "preserved", reason=str(error))
    return RulesTarget(platform, path, source, classification, action, state, stamp, parent, access=access)


def _rule_path_key(path: Path) -> tuple[str, ...]:
    parts = (part.rstrip(" .") for part in path.parts) if os.name == "nt" else path.parts
    return tuple(unicodedata.normalize("NFD", part).casefold() for part in parts)


def discover(
    content: bytes, *, platform: str, home: Path, environ: Mapping[str, str],
    explicit: str | None = None, sync: bool = False,
) -> RulesPlan:
    warnings: list[str] = []
    targets: list[RulesTarget] = []
    root: Path | None = None
    try:
        root, source = native_root(platform, home, environ)
        identity = _root_identity(root)
    except _ERRORS as error:
        targets.append(RulesTarget(platform, root or home, "platform", "unsafe", "blocked", reason=str(error)))
        return RulesPlan(content, targets, warnings, root, None)
    if identity is None:
        targets.append(RulesTarget(platform, root / RULE_NAMES[platform], source, "missing-root", "blocked",
                                   reason=f"Start or initialize {platform} first; native configuration root is missing: {root}"))
        return RulesPlan(content, targets, warnings, root, None)
    checksum = _digest(content)
    if explicit is not None:
        path = absolute_path(explicit, home)
        try:
            # Only HOME and the selected path may be resolved. Never inspect a
            # denylisted destination to compare it with an unrelated target.
            physical_home = home.resolve()
            prohibited = tuple(
                _rule_path_key(root / relative)
                for root in (home, physical_home) for relative in _PROHIBITED_GEMINI_RULES
            )

            def conflicts(key: tuple[str, ...]) -> bool:
                return any(key[:len(other)] == other or other[:len(key)] == key for other in prohibited)

            forbidden = conflicts(_rule_path_key(path))
            if not forbidden:
                _canonical(path)
                if os.name == "nt":
                    # Windows can also expose existing entries under DOS short names.
                    forbidden = conflicts(_rule_path_key(path.resolve()))
        except _ERRORS + (RuntimeError,) as error:
            targets.append(RulesTarget("explicit", path, "argument", "unsafe", "blocked", reason=str(error)))
            return RulesPlan(content, targets, warnings, root, identity)
        targets.append(
            RulesTarget("explicit", path, "argument", "unsafe", "blocked", reason="not a native rule destination")
            if forbidden else _target("explicit", path, "argument", checksum, selected=True, sync=False)
        )
        return RulesPlan(content, targets, warnings, root, identity)
    for host in (platform, *(name for name in RULE_NAMES if name != platform)):
        try:
            host_root, origin = (root, source) if host == platform else native_root(host, home, environ)
            if host != platform and _root_identity(host_root) is None:
                continue
        except _ERRORS as error:
            warnings.append(f"{host}: unsafe native configuration root was not followed ({error}).")
            continue
        path = host_root / RULE_NAMES[host]
        row = _target(host, path, origin, checksum, selected=host == platform, sync=sync)
        try:
            if row.state != "unsafe" and any(
                _rules_paths_conflict(path, previous.path) for previous in targets if previous.state != "unsafe"
            ):
                continue
        except _ERRORS as error:
            row = RulesTarget(host, path, origin, "unsafe", "preserved", reason=str(error))
        targets.append(row)
        if host == "codex":
            warnings.extend(_warnings(host_root / "AGENTS.override.md", "may shadow AGENTS.md"))
        elif host == "antigravity":
            for name in ("AGENTS.md", "GEMINI.md", "config/GEMINI.md"):
                warnings.extend(_warnings(home / ".gemini" / name, "may accumulate with config/AGENTS.md"))
    return RulesPlan(content, targets, warnings, root, identity)


def print_plan(report: dict[str, Any]) -> None:
    print("Global rules (disk placement only; verify loading in a new host session):")
    for row in report["targets"]:
        print(f"- {row['platform']}: {row['path']} [{row['source']}; {row['state']}; {row['action']}]")
        if row["reason"]:
            print(f"  {row['reason']}")
    for warning in report["warnings"]:
        print(f"- Warning: {warning}")


def _publish(
    path: Path, raw: bytes, before: dict[str, Any], stamp: list[int] | None,
    parents: list[list[int]], access: dict[str, Any] | None, *, guard: Callable[[], None],
) -> tuple[list[int], dict[str, Any]]:
    with ExitStack() as stack:
        _pin_parent(path, parents, stack)

        def require_parent() -> None:
            if _root_identity(path.parent) != parents:
                raise DestinationChanged("rules parent changed after preview")

        def require_current() -> None:
            guard()
            require_parent()
            if _state(path) != (before, stamp):
                raise DestinationChanged("rules changed after preview")
            if stamp is None and sys.platform.startswith("linux"):
                _require_no_linux_default_acl(path.parent)

        require_current()
        options: dict[str, Any] = {}
        if access is not None:
            info = _lstat(path)
            if info is None or _stamp(info) != stamp:
                raise DestinationChanged("rules changed before preparing the native write")
            observed, descriptor = _access(path, before, info)
            if observed != access:
                raise DestinationChanged("rules permissions changed after preview")
            mode = int(access["mode"], 8)
            if os.name == "nt":
                options.update(
                    windows_permissions=descriptor, windows_mode=mode,
                    expected_windows_mode=mode, expected_windows_digest=access["windows_acl_digest"],
                    expected_windows_identity=windows_permissions.file_identity(path),
                )
            else:
                options.update(
                    expected_posix_identity=info, posix_mode=mode, posix_owner=tuple(access["posix_owner"]),
                    before_cutover=require_current,
                    require_plain_linux_acl=sys.platform.startswith("linux"),
                )
                if sys.platform == "darwin":
                    options["expected_darwin_provenance"] = (access["darwin_provenance"],)

        installed = {"type": "file", "checksum": _digest(raw)}
        published: list[os.stat_result | str] = []

        def verify_publication() -> tuple[list[int], dict[str, Any]]:
            require_parent()
            if not published:
                raise DestinationChanged("the native write did not report a publication witness")
            witness = published[0]
            info = _lstat(_canonical(path))
            measured = _stamp(info)
            if info is None or measured is None:
                raise DestinationChanged("published rules disappeared")
            if isinstance(witness, str):
                if windows_permissions.file_identity(path) != witness:
                    raise DestinationChanged("published rules identity changed")
            else:
                _require_same_observation(witness, info)
            if _state(path) != (installed, measured):
                raise DestinationChanged("published rules changed")
            # A newly created file has no original descriptor to replay.
            retained, _ = _access(path, installed, info, replay=access is not None)
            if access is not None and retained != access:
                raise DestinationChanged("published rules did not preserve permissions")
            return measured, retained

        @contextmanager
        def preserve_original() -> Iterator[Callable[[], None]]:
            # Native POSIX exchange keeps the replaced entry until proof.
            yield verify_publication

        if access is not None and os.name == "posix":
            options["before_dispose"] = preserve_original
        write_file(
            path, raw, before, scope=path.parent, before_publish=require_current,
            on_commit=published.append, **options,
        )
        return verify_publication()


def _read_private(path: Path, vault: Path, expected: dict[str, Any] | None = None) -> bytes:
    _state(path)  # Reject links or special files, including an altered backup.
    if os.name == "nt":
        assert_private_file(path)
    return read_file(path, expected, darwin_private_root=vault)


def apply(plan: RulesPlan, home: Path, guard: Callable[[Path], None]) -> tuple[Path | None, list[dict[str, Any]]]:
    writes = plan.writes
    if not writes:
        return None, []
    if plan.blocked:
        raise DestinationChanged("global rules plan is blocked")
    vault_root = home / ".sbtd-global-agents"
    if any(row.path == vault_root or row.path.is_relative_to(vault_root) for row in writes):
        raise ContractError("scope-conflict", "cannot install global rules inside the private vault")
    plan.require_root()
    require_private_directory(vault_root, create=True, darwin_acl=True)
    batch = secrets.token_hex(16)
    vault = require_private_directory(vault_root / batch, create=True, darwin_acl=True)
    rows = [{"platform": row.platform, "target": str(row.path), "before": row.before,
             "parent": row.parent, "access": row.access} for row in writes]
    receipt = vault / "receipt.json"
    document = seal_document("global_rules_receipt", {"batch": batch, "targets": rows,
                                                     "sha256": _digest(plan.content)})
    save_document(receipt, document, private_root=vault, darwin_acl=True)
    results: list[dict[str, Any]] = []
    for index, row in enumerate(writes):
        result = {"target": str(row.path), "status": "failed", "backup": None}
        results.append(result)
        assert row.before is not None and row.parent is not None
        try:
            plan.require_root()
            guard(row.path)
            if _root_identity(row.path.parent) != row.parent or _state(row.path) != (row.before, row.stamp):
                raise DestinationChanged("rules or parent changed after preview")
            if row.stamp is not None:
                backup = vault / f"{index}.original"
                backup_reference({"path": str(row.path), "state": row.before}, backup,
                                 private_root=vault, require_absent=True, darwin_acl=True)
                result["backup"] = str(backup)
            def require_approval(path: Path = row.path) -> None:
                plan.require_root()
                guard(path)

            committed, access = _publish(
                row.path, plan.content, row.before, row.stamp, row.parent, row.access, guard=require_approval,
            )
            proof = {"schema_version": 1, "receipt_id": document["receipt_id"], "index": index,
                     "stamp": committed, "access": access}
            validate_document(proof, "global_rules_write")
            save_document(vault / f"{index}.written.json", proof, private_root=vault, darwin_acl=True)
            result["status"] = "written"
        except _ERRORS as error:
            result["reason"] = str(error)
            error_receipt = {"schema_version": 1, "receipt_id": document["receipt_id"], "index": index,
                             "error": str(error) or type(error).__name__}
            try:
                validate_document(error_receipt, "global_rules_write")
                save_document(vault / f"{index}.uncertain.json", error_receipt, private_root=vault, darwin_acl=True)
            except _ERRORS as evidence_error:
                result["reason"] += f"; failure evidence could not be saved: {evidence_error}"
            # An absent proof is deliberately not inferred from matching live bytes.
            break
    return receipt, results


def rollback(receipt: Path, home: Path) -> list[dict[str, Any]]:
    vault = receipt.parent
    vault_root = home / ".sbtd-global-agents"
    if receipt.name != "receipt.json" or not same_directory(vault.parent, vault_root):
        raise ContractError("scope-conflict", "select an original receipt.json in the current user's private rules vault")
    require_private_directory(vault_root, darwin_acl=True)
    require_private_directory(vault, darwin_acl=True)
    document = load_document(_read_private(receipt, vault), "global_rules_receipt")
    payload = document["payload"]
    if payload["batch"] != vault.name:
        raise ContractError("scope-conflict", "receipt does not belong to this vault directory")
    installed = {"type": "file", "checksum": payload["sha256"]}
    results = []
    for index, row in reversed(list(enumerate(payload["targets"]))):
        path = Path(row["target"])
        result = {"target": str(path), "status": "conflict"}
        results.append(result)
        try:
            proof_path = vault / f"{index}.written.json"
            uncertain_path = vault / f"{index}.uncertain.json"
            if _lstat(uncertain_path) is not None or _lstat(proof_path) is None:
                result.update(status="unproven", reason="No unambiguous committed write proof; preserve the live file and backup.")
                if _lstat(uncertain_path) is not None:
                    uncertain = load_document(_read_private(uncertain_path, vault), "global_rules_write")
                    if uncertain.get("error") and uncertain["receipt_id"] == document["receipt_id"] and uncertain["index"] == index:
                        result["reason"] += f" Recorded failure: {uncertain['error']}"
                continue
            proof = load_document(_read_private(proof_path, vault), "global_rules_write")
            if "stamp" not in proof or proof["receipt_id"] != document["receipt_id"] or proof["index"] != index:
                raise DestinationChanged("committed write proof does not belong to this target")
            if path == vault_root or path.is_relative_to(vault_root):
                raise DestinationChanged("receipt target overlaps the private vault")
            if _root_identity(path.parent) != row["parent"] or _state(path) != (installed, proof["stamp"]):
                raise DestinationChanged("the live rule file or parent has drifted since this installation")
            live = path.lstat()
            if _stamp(live) != proof["stamp"]:
                raise DestinationChanged("the live rule file has drifted since this installation")
            access, _ = _access(path, installed, live, replay=row["access"] is not None)
            if access != proof["access"] or row["access"] is not None and row["access"] != access:
                raise DestinationChanged("the live rule permissions have drifted since this installation")

            def require_rollback_authority(
                proof_path: Path = proof_path, uncertain_path: Path = uncertain_path,
                proof: dict[str, Any] = proof,
            ) -> None:
                if (
                    _lstat(uncertain_path) is not None
                    or load_document(_read_private(receipt, vault), "global_rules_receipt") != document
                    or load_document(_read_private(proof_path, vault), "global_rules_write") != proof
                ):
                    raise DestinationChanged("the rules rollback evidence changed")

            if row["before"]["type"] == "absent":
                with ExitStack() as stack:
                    _pin_parent(path, row["parent"], stack)
                    remove_reference(
                        path, installed, scope=path.parent, expected_live=live,
                        before_withdrawal=require_rollback_authority,
                    )
            else:
                raw = _read_private(vault / f"{index}.original", vault, row["before"])
                _publish(
                    path, raw, installed, proof["stamp"], row["parent"], access,
                    guard=require_rollback_authority,
                )
            result["status"] = "restored"
        except _ERRORS as error:
            result["reason"] = str(error)
    return results


def run_rollback(args: Any, home: Path) -> int:
    report: dict[str, Any] = {"mode": "rollback-global-agents", "receipt": args.receipt}
    try:
        if not args.yes:
            raise ContractError("confirmation-required", "rollback requires --yes after reviewing the receipt")
        report["results"] = rollback(absolute_path(args.receipt, home), home)
        report["status"] = "partial" if any(row["status"] != "restored" for row in report["results"]) else "success"
    except _ERRORS as error:
        report.update(status="blocked", reason=str(error))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Global rules rollback: {report['status']}")
        for row in report.get("results", []):
            print(f"- {row['target']}: {row['status']} {row.get('reason', '')}")
        if report.get("reason"):
            print(report["reason"])
    return 0 if report["status"] == "success" else 2
