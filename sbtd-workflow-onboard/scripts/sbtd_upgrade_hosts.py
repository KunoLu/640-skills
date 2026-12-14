r"""Upgrade host domains without Graft installation or Graft process launch.

Planning is read-only. Codex uses only ``config_home/config.toml`` and the
explicit sibling ``hooks.json``. OMP uses the selected agent's ``mcp.json``
and observes its sibling ``.mcp.json`` without write authority. Effective
inherited and project registrations are read-only dependencies, not new
retirement targets. No account scan. Shell profiles are never rewritten.
The launcher file is not a required asset.

``verify_hosts(..., probe=True)`` spawns the selected Codex or OMP CLI in an
isolated fixture and checks that host's own protocol and Skills. It never
starts Graft, never puts ``graft`` on PATH, and never loads a retained
config that still registers the old server. That case is a refusal.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from decimal import Decimal, InvalidOperation
from functools import partial
from pathlib import Path
from typing import Any

import onboard_contracts as contracts
from onboard_contracts import ContractError
from sbtd_migration_files import (
    _canonical,
    _is_reparse,
    _lstat,
    _snapshot_darwin_file_provenance,
    backup_reference,
    read_file,
    require_private_directory,
    snapshot,
)
from sbtd_retirement_paths import HISTORY_DIRS, LEGACY_LAUNCHER_RELATIVE
from sbtd_upgrade_paths import (
    _directory_identity,
    alias_spelling,
    path_contains,
    relative_to_directory,
    same_directory,
)
from sbtd_upgrade_paths import same_file_entry as _same_file_entry

__all__ = [
    "build_host_resources",
    "plan_retirement",
    "render_resource",
    "verify_hosts",
]

INSTALLER_WRITE_CONTRACT = 3

_SUPPORTED = frozenset({"codex", "omp"})
_SHELLS = frozenset({"bash", "zsh", "powershell"})
_OWNER_KIND = "upgrade-retirement"
_DISCLOSURE = (
    "Removing a host configuration entry affects every project that uses "
    "this host account. The displayed plan is the confirmation for that "
    "global effect. Entries without write authority are not deleted by name."
)
_HOST_TIMEOUT = 150.0
_HOST_SHUTDOWN = 10.0
_HOST_LOAD_EVIDENCE_SCOPE = "isolated-host/selected-projection"
_LIVE_RELOAD = {"status": "unverified", "reason": "original-domain-not-authorized"}
_REMOVED_EXECUTABLES = frozenset({"graft", "sbtd-graft", Path(LEGACY_LAUNCHER_RELATIVE).name})
_RETIRED_REGISTRY_NAME = "@nanonets/graft"
_RETIRED_PACKAGE = re.compile(r"@nanonets/graft(?:@[^/\s\\]+)?\Z")


def validate_project(root: Path) -> dict[str, Any]:
    """Prove a selected project root is a real directory. Does not build a graph."""
    if _directory_or_absent(str(root)) != "directory":
        _fail("unsafe-path", "a selected project root does not exist")
    return {"root": str(root)}


def validate_runtime(node: Path, cli: Path) -> dict[str, Any]:
    """Probe-double seam. Does not launch a runtime or accept a Graft pin."""
    for item in (node, cli):
        if not isinstance(item, (str, Path)) or not os.path.isabs(str(item)):
            _fail("invalid-argument", "a runtime path must be absolute")
    return {"node": str(node), "cli": str(cli)}


class _ProbeError(Exception):
    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(reason)
        self.kind = kind
        self.reason = reason


def _spawn(argv: list[str], *, env: Mapping[str, str], cwd: str) -> subprocess.Popen[bytes]:
    if _argv_invokes_removed_runtime(argv, cwd=cwd) or (argv and _removed_executable(str(Path(argv[0]).resolve()))):
        raise _ProbeError("failed", "unsafe-registered-server")
    return subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=dict(env),
        cwd=cwd,
        start_new_session=os.name == "posix",
    )


def _which(name: str) -> str | None:
    return shutil.which(name)


def _executable_name(value: str) -> str:
    return re.sub(r"\.(?:exe|cmd|bat|ps1)$", "", re.split(r"[/\\]", value)[-1].casefold())


def _removed_executable(value: str) -> bool:
    if _executable_name(value) in _REMOVED_EXECUTABLES:
        return True
    path = "/" + value.replace("\\", "/").casefold().lstrip("/")
    return path.endswith((
        "/node_modules/@nanonets/graft/dist/bin/graft.js",
        "/node_modules/@nanonets/graft/dist/cli.js",
    ))


def _graft_package(value: str) -> bool:
    return _RETIRED_PACKAGE.fullmatch(value.casefold()) is not None


def _removed_operand(operand: object, cwds: Sequence[str] = ()) -> bool:
    retirement = _retirement()
    path = retirement._operand_path(operand)
    if path is None:
        return True
    if isinstance(operand, retirement._RegistryOperand):
        return path.casefold() == _RETIRED_REGISTRY_NAME
    if isinstance(operand, retirement._CwdRelativeOperand):
        if not cwds:
            return True
        for base in cwds:
            candidate = os.path.join(base, path)
            if not retirement._absolute_launch_path(candidate) or _removed_executable(os.path.normpath(candidate)):
                return True
        return False
    return _removed_executable(path) or _graft_package(path)


def _argv_invokes_removed_runtime(argv: Sequence[str], *, cwd: str | None = None) -> bool:
    bases = (cwd,) if cwd is not None and Path(cwd).is_absolute() else ()
    return any(_removed_operand(operand, bases) for operand in _retirement()._launch_operands(argv))


class _JsonLines:
    """Newline-delimited JSON-RPC client over one spawned process."""

    def __init__(self, proc: subprocess.Popen[bytes], timeout: float, *, require_jsonrpc: bool = False) -> None:
        self._proc = proc
        self._timeout = timeout
        self._require_jsonrpc = require_jsonrpc
        self._next = 0
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._outbox: queue.Queue[tuple[bytes, threading.Event, list[BaseException]] | None] = queue.Queue()
        self._writer_done = threading.Event()
        assert proc.stdout is not None
        self._reader = threading.Thread(target=self._pump, args=(proc.stdout,), daemon=True)
        self._reader.start()
        self._writer = threading.Thread(target=self._drain, daemon=True)
        self._writer.start()

    def _pump(self, stream: Any) -> None:
        try:
            for line in iter(stream.readline, b""):
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._lines.put(None)

    def _read_line(self, deadline: float) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _ProbeError("failed", "host-response-timeout")
        try:
            line = self._lines.get(timeout=remaining)
        except queue.Empty:
            raise _ProbeError("failed", "host-response-timeout") from None
        if line is None:
            raise _ProbeError("failed", "host-closed-unexpectedly")
        return line

    def _drain(self) -> None:
        while True:
            item = self._outbox.get()
            if item is None:
                self._writer_done.set()
                return
            data, done, errors = item
            try:
                assert self._proc.stdin is not None
                self._proc.stdin.write(data)
                self._proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                errors.append(exc)
            finally:
                done.set()

    def _write(self, payload: Mapping[str, Any], deadline: float) -> None:
        data = json.dumps(payload, allow_nan=False).encode("utf-8") + b"\n"
        done = threading.Event()
        errors: list[BaseException] = []
        self._outbox.put((data, done, errors))
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not done.wait(remaining):
            raise _ProbeError("failed", "host-response-timeout")
        if errors:
            raise _ProbeError("failed", "host-closed-unexpectedly") from None

    def call(self, method: str, params: Mapping[str, Any], *, key: str = "method") -> Any:
        self._next += 1
        request_id: Any = self._next if key == "method" else f"probe-{self._next}"
        payload = (
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
            if key == "method"
            else {"id": request_id, "type": method, **params}
        )
        deadline = time.monotonic() + self._timeout
        self._write(payload, deadline)
        while True:
            line = self._read_line(deadline).strip()
            if not line:
                continue
            try:
                message = json.loads(line, parse_float=Decimal)
            except (ValueError, InvalidOperation):
                continue
            # JSON Number echoes may use a different spelling, but bool is
            # not a Number and rounding must not turn a fractional ID into ours.
            id_types = (int, Decimal) if type(request_id) is int else (str,)
            if (
                not isinstance(message, dict)
                or type(message.get("id")) not in id_types
                or message["id"] != request_id
            ):
                continue
            if self._require_jsonrpc and message.get("jsonrpc") != "2.0":
                raise _ProbeError("failed", "host-invalid-envelope")
            if key != "method":
                if message.get("type") != "response" or message.get("command") != method:
                    continue
                if message.get("success") is not True:
                    raise _ProbeError("failed", "host-request-refused")
                return message.get("data")
            if "error" in message:
                error = message["error"]
                if "result" in message or not isinstance(error, Mapping):
                    raise _ProbeError("failed", "protocol-evidence-invalid")
                if type(error.get("code")) is int and error["code"] == -32601:
                    raise _ProbeError("unsupported", "host-method-unsupported")
                raise _ProbeError("failed", "host-request-refused")
            if message.get("success") is False:
                raise _ProbeError("failed", "host-request-refused")
            if "result" not in message:
                raise _ProbeError("failed", "protocol-evidence-invalid")
            return message["result"]

    def notify(self, method: str, params: Mapping[str, Any]) -> None:
        self._write(
            {"jsonrpc": "2.0", "method": method, "params": params},
            time.monotonic() + self._timeout,
        )

    @staticmethod
    def _close_pipe(stream: Any) -> None:
        if stream is not None and not getattr(stream, "closed", False):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def close(self) -> int:
        proc = self._proc
        self._outbox.put(None)
        graceful = self._writer_done.wait(0.5)
        if graceful:
            self._close_pipe(proc.stdin)
        else:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            code = proc.wait(timeout=_HOST_SHUTDOWN)
        except subprocess.TimeoutExpired:
            graceful = False
            try:
                proc.kill()
            except OSError:
                pass
            try:
                code = proc.wait(timeout=_HOST_SHUTDOWN)
            except subprocess.TimeoutExpired:
                code = proc.returncode if proc.returncode is not None else -1
        # Do not close a buffered stream while its thread holds the I/O lock.
        incomplete = False
        for worker, stream in ((self._writer, proc.stdin), (self._reader, proc.stdout)):
            worker.join(timeout=_HOST_SHUTDOWN)
            if worker.is_alive():
                incomplete = True
            else:
                self._close_pipe(stream)
        if incomplete:
            warnings.warn(
                "host probe cleanup incomplete; I/O workers have not stopped",
                RuntimeWarning,
                stacklevel=2,
            )
            return code or -1
        return code if graceful else (code or -1)


def _probe_env(base: Path, extra: Mapping[str, str]) -> dict[str, str]:
    home = base / "home"
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "TMPDIR": str(base),
        "TEMP": str(base),
        "TMP": str(base),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "LANG": "en_US.UTF-8",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "DO_NOT_TRACK": "1",
        "DNT": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "NODE_DISABLE_COMPILE_CACHE": "1",
    }
    if os.name == "nt":
        env["SystemRoot"] = os.environ.get("SystemRoot", r"C:\Windows")
        env["COMSPEC"] = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
    env.update(extra)
    return env


def _probe_fixture(prefix: str) -> tuple[Path, Path]:
    holder = Path(tempfile.mkdtemp(prefix=prefix)).resolve()
    try:
        return holder, require_private_directory(holder / "fixture", create=True)
    except BaseException:
        shutil.rmtree(holder, ignore_errors=True)
        raise


def _root_entries(source: Path) -> list[tuple[str, str]]:
    try:
        with os.scandir(source) as listing:
            children = list(listing)
    except OSError:
        _fail("read-failed", "directory entry cannot be inspected")
    entries: list[tuple[str, str]] = []
    for child in children:
        try:
            info = child.stat(follow_symlinks=False)
        except OSError:
            _fail("read-failed", "directory entry cannot be inspected")
        if stat.S_ISLNK(info.st_mode):
            kind = "link"
        elif _is_reparse(info):
            kind = "other"
        elif stat.S_ISDIR(info.st_mode):
            kind = "directory"
        elif stat.S_ISREG(info.st_mode):
            kind = "file"
        else:
            kind = "other"
        entries.append((child.name, kind))
    entries.sort(key=lambda entry: entry[0])
    return entries


def _link_outcome(entry: Mapping[str, Any], status: str) -> dict[str, Any]:
    payload = entry["payload"]
    return {
        "authorization_id": entry["authorization_id"],
        "host_id": payload["host_id"],
        "skill_name": payload["skill_name"],
        "skill_path": payload["skill_path"],
        "target": dict(payload["target"]),
        "state_checksum": payload["state"]["checksum"],
        "status": status,
    }


def _copy_windows_probe_reference(
    source_ref: Mapping[str, Any], destination: Path, *, private_root: Path, fixture: Path,
) -> dict[str, Any]:
    """Keep Windows OMP projection bytes inside proven native destinations."""
    import sbtd_migration_files as files
    import sbtd_retirement_permissions as windows

    source_path, state = files._reference(source_ref)
    source = _canonical(source_path)
    target = _canonical(destination)
    if not target.parent.is_relative_to(private_root) or not private_root.is_relative_to(fixture):
        _fail("scope-violation", "probe copy destination is outside its private fixture")
    if target.is_relative_to(source):
        _fail("invalid-argument", "probe copy destination overlaps its source")
    if snapshot(source) != state:
        _fail("state-conflict", "a selected probe copy source changed")

    try:
        with ExitStack() as stack:
            attributes, user = stack.enter_context(files._windows_private_creation(inheritable=False))
            trusted = stack.enter_context(files._win32_well_known_sids())
            directories: list[int] = []

            def prove(handle: int) -> None:
                try:
                    if files._win32_acl_private(handle, user, trusted, protected=True):
                        return
                except files._WIN32_FAILURES:
                    pass
                _fail("privacy-unproven", "a Windows probe copy destination is not proven private")

            def prove_directories() -> None:
                for handle in directories:
                    prove(handle)

            # Open with list access and omit delete sharing to hold the path.
            for parent in reversed(target.parents):
                handle, _ = stack.enter_context(windows._file(parent, windows._READ_DATA, share=3, directory=True))
                if parent.is_relative_to(fixture):
                    prove(handle)
                    directories.append(handle)

            def copy_member(entry: Path, output: Path, kind: str) -> None:
                if kind == "directory":
                    prove_directories()
                    files._windows_create_private_directory(output, attributes)
                    with windows._file(output, windows._READ_DATA, share=3, directory=True) as (handle, _):
                        prove(handle)
                        directories.append(handle)
                        try:
                            for name, member_kind in _root_entries(entry):
                                copy_member(entry / name, output / name, member_kind)
                            prove_directories()
                            files._apply_metadata(entry, output)
                        finally:
                            directories.pop()
                    return
                info = _lstat(entry)
                if kind != "file" or info is None or not stat.S_ISREG(info.st_mode) or _is_reparse(info):
                    _fail("unsafe-path", "a probe copy source contains an unsafe entry")
                with (
                    files._open_windows_observed(entry, info, read_bytes=True) as (incoming, _),
                    files._create_private_windows_file(output) as (handle, fd),
                ):
                    while chunk := os.read(incoming, files._CHUNK):
                        prove_directories()
                        prove(handle)
                        if os.write(fd, chunk) != len(chunk):
                            _fail("write-failed", "the private Windows probe write was incomplete")
                    os.fsync(fd)
                    written = os.fstat(fd)
                with windows._file(output, windows._READ_DATA, share=3) as (handle, fd):
                    files._require_same_observation(written, os.fstat(fd), identity_only=True)
                    prove(handle)
                    files._apply_metadata(entry, output)

            fresh = _lstat(target) is None
            if fresh:
                copy_member(source, target, state["type"])
            elif snapshot(target) != state:
                _fail("state-conflict", "probe copy destination already holds different content")
            else:
                with windows._file(
                    target, windows._READ_DATA, share=3, directory=state["type"] == "directory",
                ) as (handle, _):
                    prove(handle)
                    if state["type"] == "directory":
                        for _, kind, entry in files._tree_entries(target):
                            with windows._file(
                                entry, windows._READ_DATA, share=3, directory=kind == "directory",
                            ) as (member, _):
                                prove(member)
            if fresh and snapshot(target) != state:
                _fail("preservation-failed", "probe copy differs from its source state")
            prove_directories()
            return {"path": str(target), "state": state}
    except FileExistsError:
        _fail("state-conflict", "probe copy destination is occupied")
    except OSError:
        _fail("write-failed", "the private Windows probe copy could not be completed")


def _copy_mixed_root(
    source: Path,
    target: Path,
    pre: Sequence[tuple[str, str]],
    authorized: Mapping[str, Mapping[str, Any]],
    destinations: Path,
    outcomes: list[dict[str, Any]] | None,
    copy_reference: Callable[..., dict[str, Any]] | None,
) -> None:
    from sbtd_probe_links import _validate_live, materialize_authorized_skill

    if any(kind == "other" for _name, kind in pre):
        _fail("unsafe-path", "directory contains a link or special entry")
    plain: dict[str, dict[str, Any]] = {}
    payloads: dict[str, Mapping[str, Any]] = {}
    for name, kind in pre:
        child = source / name
        if kind == "link":
            payload = authorized[os.path.normpath(str(child))]["payload"]
            _validate_live(payload)
            payloads[name] = payload
        else:
            plain[name] = snapshot(child)
    try:
        if copy_reference is None:
            os.mkdir(target, 0o700)
        else:
            from sbtd_migration_files import (
                _windows_create_private_directory,
                _windows_private_creation,
            )

            with _windows_private_creation(inheritable=False) as (attributes, _):
                _windows_create_private_directory(target, attributes)
    except OSError:
        _fail("write-failed", "directory copy target cannot be created")
    for name, kind in pre:
        child = source / name
        if kind == "link":
            materialize_authorized_skill(
                payloads[name], destination=target / name, private_root=destinations,
                copy_reference=copy_reference,
            )
            if outcomes is not None:
                outcomes.append(
                    _link_outcome(authorized[os.path.normpath(str(child))], "materialized")
                )
        else:
            (copy_reference or backup_reference)(
                {"path": str(child), "state": plain[name]},
                target / name,
                private_root=destinations,
            )
    if _root_entries(source) != pre:
        _fail("state-conflict", "a selected Skills root changed during the probe copy")
    for name, state in plain.items():
        if snapshot(source / name) != state:
            _fail("state-conflict", "a selected Skill changed during the probe copy")
    for payload in payloads.values():
        _validate_live(payload)


def _copy_skill_roots(
    roots: Sequence[str],
    destinations: Path,
    *,
    link_authorizations: Sequence[Mapping[str, Any]] | None = None,
    outcomes: list[dict[str, Any]] | None = None,
    copy_reference: Callable[..., dict[str, Any]] | None = None,
) -> list[str]:
    destinations = require_private_directory(destinations, create=True)
    authorized: dict[str, Mapping[str, Any]] = {}
    for entry in link_authorizations or []:
        key = os.path.normpath(str(entry["payload"]["skill_path"]))
        if key in authorized:
            _fail("authorization-conflict", "duplicate link authorizations for one Skill path")
        authorized[key] = entry
    from sbtd_probe_links import _validate_live

    copies: list[str] = []
    for index, root in enumerate(roots):
        source = _canonical(Path(root))
        for entry in authorized.values():
            if Path(entry["payload"]["skill_path"]).parent == source:
                _validate_live(entry["payload"])
        info = _lstat(source)
        if info is None:
            _fail("skills-root-missing", "a selected Skills root is absent")
        if _is_reparse(info) or not stat.S_ISDIR(info.st_mode):
            _fail("unsafe-path", "a selected Skills root is not a safe directory")
        target = destinations / str(index)
        entries = _root_entries(source)
        linked = [name for name, kind in entries if kind == "link"]
        if not linked:
            state = snapshot(source)
            if state["type"] == "absent":
                _fail("state-conflict", "a selected Skills root disappeared during the probe copy")
            if state["type"] != "directory":
                _fail("unsafe-path", "a selected Skills root is not a safe directory")
            (copy_reference or backup_reference)(
                {"path": str(source), "state": state}, target, private_root=destinations
            )
        else:
            if any(os.path.normpath(str(source / name)) not in authorized for name in linked):
                _fail("unsafe-path", "a selected Skills root contains an unauthorized link")
            _copy_mixed_root(source, target, entries, authorized, destinations, outcomes, copy_reference)
        copies.append(str(target))
    return copies


def _expected_skill_names(roots: Sequence[str], *, required: Sequence[str] = ()) -> list[str]:
    names: set[str] = set()
    for root in roots:
        path = Path(root)
        if not path.is_dir():
            continue
        try:
            children = sorted(path.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir() and (child / "SKILL.md").is_file():
                names.add(child.name)
    if not set(required).issubset(names):
        _fail("skill-identity-unproven", "an authorized Skill is missing from the probe projection")
    return sorted(names)



def _fail(code: str, message: str) -> Any:
    raise ContractError(code, message)


def _is_abs(value: Any) -> bool:
    return isinstance(value, str) and os.path.isabs(value) and "\0" not in value


def _string_list(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or any(not _is_abs(item) for item in value):
        _fail("scope-conflict", f"scope {label} must be absolute path strings")
    return list(value)


def _posix_shell_path(value: str) -> str:
    """Git Bash form of a native path. A drive-letter colon splits POSIX PATH."""
    if value.startswith(("\\\\", "//")):
        return value.replace("\\", "/")
    if len(value) >= 2 and value[0].isalpha() and value[1] == ":":
        tail = value[2:].replace("\\", "/").lstrip("/").rstrip("/")
        drive = value[0].lower()
        return f"/{drive}/{tail}" if tail else f"/{drive}"
    return value


def _validate_bin(value: Any, shell: str = "") -> None:
    if (
        not isinstance(value, str)
        or not os.path.isabs(value)
        or any(char in value for char in ("\0", "\n", "\r"))
    ):
        _fail("invalid-argument", "a managed PATH entry needs a clean absolute bin")
    if os.name == "nt":
        if shell == "powershell" and ";" in value:
            _fail("unsafe-path", "the managed PATH entry cannot be represented in a PowerShell PATH")
        if shell in {"bash", "zsh"} and ":" in _posix_shell_path(value):
            _fail("unsafe-path", "the managed PATH entry cannot be represented in a POSIX shell PATH")
    elif ":" in value:
        _fail("unsafe-path", "the managed PATH entry cannot be represented in a POSIX PATH")



def _canonical_host_scope(scope: dict[str, Any]) -> dict[str, Any]:
    """Normalize decisions but retain the selected spelling for historical receipt IDs."""
    raw = scope["hosts"]
    hosts = _scope_hosts(scope)
    if len(raw) != len(hosts):
        _fail("invalid-scope", "normalized hosts do not match the selected hosts")
    aliases = {
        declared["config"]: host["config"]
        for declared, host in zip(raw, hosts)
        if declared["config"] != host["config"]
    }
    if not aliases:
        return scope
    decisions: dict[str, str] = {}
    for target, decision in _scope_decisions(scope).items():
        target = aliases.get(target, target)
        if decisions.setdefault(target, decision) != decision:
            _fail("decision-conflict", "different decisions name one selected host config")
    return {**scope, "decisions": decisions}


def _scope_hosts(
    scope: Mapping[str, Any], *, completed_targets: Sequence[str] = (),
) -> list[dict[str, Any]]:
    from sbtd_upgrade_inventory import normalize_host_platform

    raw = scope.get("hosts") or []
    if not isinstance(raw, list):
        _fail("scope-conflict", "scope hosts must be a list")
    top_roots = {os.path.normpath(item) for item in scope.get("skills_roots") or []}
    hosts: list[dict[str, Any]] = []
    ids: set[str] = set()
    for entry in raw:
        if not isinstance(entry, Mapping):
            _fail("scope-conflict", "a scope host entry is malformed")
        host_id = entry.get("id")
        platform = entry.get("platform")
        config_home = entry.get("config_home")
        config = entry.get("config")
        if (
            not isinstance(host_id, str)
            or not host_id
            or host_id in ids
            or not isinstance(platform, str)
            or not platform
            or not _is_abs(config_home)
            or not _is_abs(config)
        ):
            _fail("scope-conflict", "a scope host identity or config path is invalid")
        platform = normalize_host_platform(platform)
        ids.add(host_id)
        home_path = Path(config_home)
        config_path = Path(config)
        if platform != "codex" and relative_to_directory(config_path, home_path) is None:
            _fail("scope-conflict", "a scope host config must live inside its config_home")
        config_aliases: list[str] = []
        if platform in _SUPPORTED:
            canonical_config = (
                home_path / "config.toml" if platform == "codex" else config_path.with_name("mcp.json")
            )
            canonical_text = str(canonical_config)
            if config != canonical_text:
                if _same_file_entry(config_path, canonical_config):
                    config_aliases.append(config)
                elif not (
                    (
                        alias_spelling(config_path) == alias_spelling(canonical_config)
                        and same_directory(config_path, canonical_config)
                    )
                    or (
                        # The sealed selection proved the basename alias before removal.
                        canonical_text in completed_targets
                        and alias_spelling(Path(config_path.name)) == alias_spelling(Path(canonical_config.name))
                        and same_directory(config_path.parent, canonical_config.parent)
                        and all(_lstat(_canonical(path)) is None for path in (config_path, canonical_config))
                    )
                ):
                    _fail(
                        "scope-conflict",
                        "Codex config must be config_home/config.toml" if platform == "codex"
                        else "OMP config must be the selected agent's mcp.json",
                    )
            config = canonical_text
        skills_roots = _string_list(entry.get("skills_roots") or [], "host skills_roots")
        if any(os.path.normpath(item) not in top_roots for item in skills_roots):
            _fail("scope-conflict", "a scope host skills root is not a selected top-level root")
        runtime = entry.get("runtime")
        if not isinstance(runtime, Mapping) or set(runtime) != {"python", "node", "cli"}:
            _fail("scope-conflict", "a scope host runtime must name python/node/cli")
        executable = entry.get("executable")
        if executable is not None and not _is_abs(executable):
            _fail("scope-conflict", "a scope host executable must be absolute")
        onboard_root = entry.get("onboard_root")
        if onboard_root is not None and not _is_abs(onboard_root):
            _fail("scope-conflict", "a scope host onboard_root must be absolute")
        hosts.append(
            {
                "id": host_id,
                "platform": platform,
                "config_home": config_home,
                "config": config,
                "config_aliases": config_aliases,
                "skills_roots": skills_roots,
                "runtime": {key: runtime.get(key) for key in ("python", "node", "cli")},
                "project_roots": _string_list(entry.get("project_roots") or [], "host project_roots"),
                "executable": executable,
                "onboard_root": onboard_root,
            }
        )
    return hosts


def _scope_shell_profiles(scope: Mapping[str, Any]) -> list[dict[str, str]]:
    raw = scope.get("shell_profiles") or []
    if not isinstance(raw, list):
        _fail("scope-conflict", "scope shell_profiles must be a list")
    profiles: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, Mapping):
            _fail("scope-conflict", "a scope shell profile entry is malformed")
        path, shell, bin_dir = entry.get("path"), entry.get("shell"), entry.get("bin")
        if not _is_abs(path) or path in seen:
            _fail("scope-conflict", "scope shell profile paths must be unique absolutes")
        if shell not in _SHELLS:
            _fail("scope-conflict", "scope shell profiles are limited to bash/zsh/powershell")
        _validate_bin(bin_dir, shell)
        seen.add(path)
        profiles.append({"path": path, "shell": shell, "bin": bin_dir})
    return profiles


def _scope_decisions(scope: Mapping[str, Any]) -> dict[str, str]:
    raw = scope.get("decisions") or {}
    if not isinstance(raw, Mapping):
        _fail("scope-conflict", "scope decisions must be a mapping")
    decisions: dict[str, str] = {}
    for target, decision in raw.items():
        if not _is_abs(target) or decision not in {"replace", "preserve"}:
            _fail("scope-conflict", "a scope decision entry is malformed")
        decisions[target] = decision
    return decisions


def _package_root(package_root: Path | str | None) -> Path:
    root = Path(package_root) if package_root is not None else Path(__file__).resolve().parents[1]
    if not root.is_absolute():
        _fail("invalid-argument", "the package root must be absolute")
    return root


def _retirement():
    try:
        return importlib.import_module("sbtd_retirement")
    except ImportError as error:
        raise ContractError(
            "retirement-unavailable", "the retirement module is not importable"
        ) from error


def _protected_history(path: str, projects: Sequence[str]) -> bool:
    return any(path_contains(Path(path), Path(root) / name) for root in projects for name in HISTORY_DIRS)


def _regular_or_absent(path: str, *, directory_faults: set[str] | None = None) -> str:
    """Inspect only the path chain; verification can report a wrong-type directory."""
    info = _lstat(_canonical(Path(path)))
    if info is None:
        return "absent"
    if directory_faults is not None and stat.S_ISDIR(info.st_mode):
        directory_faults.add(path)
        return "directory"
    if not stat.S_ISREG(info.st_mode):
        _fail("unsafe-path", "a selected path is not a regular file")
    return "file"


def _directory_or_absent(path: str) -> str:
    info = _lstat(_canonical(Path(path)))
    if info is None:
        return "absent"
    if not stat.S_ISDIR(info.st_mode):
        _fail("unsafe-path", "a selected project root is not a directory")
    return "directory"


def _omp_settings_bytes(path: Path, inputs: set[str]) -> bytes | None:
    if _regular_or_absent(str(path)) == "absent":
        return None
    raw = read_file(path)
    inputs.add(str(path))
    return raw


def _omp_settings_file(path: Path, inputs: set[str]) -> dict[str, Any] | None:
    from sbtd_omp_sources import _omp_settings_document

    raw = _omp_settings_bytes(path, inputs)
    return _omp_settings_document(raw, path) if raw is not None else None


def _omp_provider_policy(*layers: Mapping[str, Any]) -> tuple[dict[str, set[str]], bool]:
    enabled_projects = True
    switches = {"enabled": set(), "disabled": set(), "disabled_extensions": set()}
    for layer in layers:
        for name, key in (
            ("enabledProviders", "enabled"), ("disabledProviders", "disabled"),
        ):
            if name not in layer:
                continue
            values = layer[name]
            if values is None:
                values = []
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                _fail("invalid-config", "OMP provider settings cannot be safely analyzed")
            switches[key] = set(values)
        mcp = layer.get("mcp", {})
        if isinstance(mcp, Mapping) and "enableProjectConfig" in mcp:
            value = mcp["enableProjectConfig"]
            if value is not None and type(value) is not bool:
                _fail("invalid-config", "OMP project MCP switch must be a boolean")
            enabled_projects = value is not False
    return switches, enabled_projects


def _omp_project_policy(
    base: Mapping[str, Any], project: Path, home: Path | None, inputs: set[str],
    *, include_cursor_settings: bool = False,
) -> tuple[dict[str, set[str]], bool]:
    from sbtd_omp_sources import _merge_omp_extension_settings, _omp_disabled_extensions

    # The native settings provider skips its project layer at HOME.
    native = [] if home is not None and same_directory(project, home) else [
        _omp_settings_file(project / ".omp" / name, inputs) or {}
        for name in ("settings.json", "config.yml")
    ]
    claude = _omp_settings_file(project / ".claude" / "settings.json", inputs) or {}
    # Cursor's settings have lower discovery priority than native and Claude.
    cursor = (_omp_settings_file(project / ".cursor" / "settings.json", inputs) or {}) if include_cursor_settings else {}
    switches, enabled_projects = _omp_provider_policy(base, *native, claude, cursor)
    disabled = switches["disabled"]
    if disabled & {"native", "claude", "cursor"}:
        # OMP filters disabled settings providers after resolving their switches.
        switches, enabled_projects = _omp_provider_policy(
            base, *([] if "native" in disabled else native),
            {} if "claude" in disabled else claude,
            {} if "cursor" in disabled else cursor,
        )
        switches["disabled"] = disabled
    if native and "native" not in disabled:
        project_extensions = _merge_omp_extension_settings(*native)
        switches["disabled_extensions"] = _omp_disabled_extensions(
            _merge_omp_extension_settings(base, project_extensions)
        )
    else:
        switches["disabled_extensions"] = _omp_disabled_extensions(base)
    return switches, enabled_projects


def _claude_registration_paths(
    primary: Path, fallback: Path, directory_faults: set[str] | None, *, watched: set[str] | None = None,
) -> list[Path]:
    """OMP uses the first Claude file with a nonempty server map."""
    paths = []
    for path in (primary, fallback):
        if watched is not None:
            watched.add(str(path))
        kind = _regular_or_absent(str(path), directory_faults=directory_faults)
        if kind == "absent":
            continue
        paths.append(path)
        if kind == "directory":
            break
        raw = read_file(path)
        retirement = _retirement()
        if retirement._servers(retirement._json_document(raw, omp=True), omp=True):
            break
    return paths


def _has_live_launcher(paths: Sequence[str]) -> bool:
    for path in paths:
        try:
            Path(path).lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            _fail("scope-conflict", "the selected legacy launcher cannot be inspected")
        return True
    return False


def _omp_scope_context(
    host: Mapping[str, Any], *, environ: Mapping[str, str] | None = None, for_probe: bool = False,
) -> tuple[Path | None, Mapping[str, str]]:
    from sbtd_cleanup_legacy import _home
    from sbtd_omp_sources import _checked_profile, active_omp_paths, omp_config_root
    config_home, target = Path(host["config_home"]), Path(host["config"])
    environ = os.environ if environ is None else environ
    home = _home(environ)
    root = omp_config_root(home, environ)
    raw_override = environ.get("PI_CODING_AGENT_DIR", "")
    override = Path(os.path.abspath(raw_override)) / "mcp.json" if raw_override.strip() else None
    target_parts, root_parts = target.parts, root.parts
    if target_parts[:len(root_parts)] == root_parts:
        parts = target_parts[len(root_parts):] or None
    else:
        parts = None
        try:
            identity = _directory_identity(root)
        except ContractError as error:
            if error.code not in {"unsafe-path", "read-failed"}:
                raise
            # The ambient alias candidate is optional, but the selected path is not.
            _canonical(target)
            if error.code == "unsafe-path":
                override = None
        else:
            if identity is not None:
                for parent in target.parents:
                    if _directory_identity(parent) == identity:
                        parts = target_parts[len(parent.parts):]
                        break
    # An explicit native profile wins. A failed case-folded shape is not proof;
    # only the exact active override can still prove that profile-like path.
    unmatched_profile = False
    if parts is not None and len(parts) == 4 and parts[-1] == "mcp.json":
        expected_dirs = ("profiles", "agent")
        actual_dirs = (parts[0].casefold(), parts[2].casefold())
        if actual_dirs == expected_dirs:
            try:
                profile = _checked_profile(parts[1].lower())
            except ContractError:
                profile = None
            if profile is not None and _same_file_entry(target, root / "profiles" / profile / "agent/mcp.json"):
                return home, {**environ, "OMP_PROFILE": profile, "PI_CODING_AGENT_DIR": ""}
            unmatched_profile = True
    if override is not None and alias_spelling(target) == alias_spelling(override):
        try:
            active = active_omp_paths(home=home, environ=environ)
            if _same_file_entry(target, active["target"]):
                return home, environ
        except ContractError:
            return None, {}
    if unmatched_profile:
        return None, {}
    if parts is not None and len(parts) == 2 and _same_file_entry(target, root / "agent/mcp.json"):
        return home, {**environ, "OMP_PROFILE": "", "PI_CODING_AGENT_DIR": ""}
    # Reproduce rc.2's explicit custom domain for the isolated probe only.
    # Do not carry ambient overrides into this account.
    if for_probe and config_home.name.casefold() != ".omp":
        home = config_home.parent
        explicit = {"PI_CONFIG_DIR": config_home.name}
        parts = tuple(part.lower() for part in relative_to_directory(target, config_home) or ())
        if len(parts) == 4 and parts[0] == "profiles" and parts[2:] == ("agent", "mcp.json"):
            explicit["OMP_PROFILE"] = parts[1]
        elif parts != ("agent", "mcp.json"):
            return None, {}
        _canonical(target)
        try:
            selected = active_omp_paths(home=home, environ=explicit)["target"]
            assert isinstance(selected, Path)
            if _same_file_entry(target, selected):
                return home, explicit
        except ContractError:
            return None, {}
        return None, {}
    # A different explicitly selected account supports the conventional layout
    # only. Never apply caller overrides to it or guess a custom root's HOME.
    physical_target = _canonical(target).resolve()
    parts = relative_to_directory(physical_target, config_home)
    if config_home.name.casefold() == ".omp" and parts and parts[-1] == "mcp.json":
        parent = tuple(part.casefold() for part in parts[:-1])
        if parent == ("agent",) and _same_file_entry(target, config_home / "agent/mcp.json"):
            return config_home.parent, {}
        if len(parent) == 3 and parent[0] == "profiles" and parent[2] == "agent":
            try:
                profile = _checked_profile(parent[1])
            except ContractError:
                return None, {}
            if profile and _same_file_entry(target, config_home / "profiles" / profile / "agent/mcp.json"):
                return config_home.parent, {"OMP_PROFILE": profile}
    return None, {}


def _codex_observation_context(
    host: Mapping[str, Any], receipt_domains: Sequence[Mapping[str, Any]], environ: Mapping[str, str],
) -> tuple[Path | None, Mapping[str, str]]:
    from sbtd_cleanup_legacy import _codex_home, _home
    from sbtd_launcher_retirement import (
        launcher_domain_context,
        retirement_source_context,
    )

    config = Path(host["config"])
    caller = _home(environ)
    active = _same_file_entry(config, _codex_home(caller, environ) / "config.toml")
    home = None
    current = {}
    if active:
        home = caller
        current = retirement_source_context("codex", home, environ)
    elif _same_file_entry(config, config.parent.parent / ".codex/config.toml"):
        # Only a conventional directory proves another account's home.
        home = config.parent.parent
        current = retirement_source_context("codex", home, {"CODEX_HOME": str(config.parent)})

    matched = None
    for domain in receipt_domains:
        if domain["host"] != "codex" or not any(
            row["role"] == "codex-mcp" and _same_file_entry(Path(row["path"]), config) for row in domain["configs"]
        ):
            continue
        sealed_home, sealed = launcher_domain_context(domain, environ)
        # An inactive conventional account can also seal the other OS home
        # selector, but not use it to redirect expansion into a different account.
        if active:
            conflict = current != sealed
        elif home is None:
            caller_paths = {str(caller)}
            caller_paths.update(path for key in ("HOME", "USERPROFILE") if (path := environ.get(key)) and Path(path).is_absolute())
            conflict = any(
                value == path or same_directory(Path(value), Path(path))
                for key in ("HOME", "USERPROFILE") if (value := sealed.get(key))
                for path in caller_paths
            )
        else:
            conflict = any(
                not same_directory(Path(sealed[key]), home) for key in ("HOME", "USERPROFILE") if key in sealed
            )
        if conflict or (matched is not None and matched[1] != sealed):
            _fail("launcher-scope-unproven", "the selected upgrade Codex context differs from its retirement receipt")
        matched = sealed_home, sealed
    return matched if matched is not None else (home, current)


def _probe_codex_context(host: Mapping[str, Any]) -> Mapping[str, str]:
    """Selected Codex account only. An unknown domain gets no ambient HOME."""
    from sbtd_cleanup_legacy import _omp_launch_environment

    environ = os.environ
    caller = (environ.get("USERPROFILE") if os.name == "nt" else None) or environ.get("HOME")
    if caller and Path(caller).is_absolute():
        home, context = _codex_observation_context(host, (), environ)
        return _omp_launch_environment(home, context) if home is not None else {}
    config = Path(host["config"])
    account = config.parent.parent
    return _omp_launch_environment(account, {}) if _same_file_entry(config, account / ".codex/config.toml") else {}


def _omp_observation_context(
    host: Mapping[str, Any], receipt_domains: Sequence[Mapping[str, Any]], environ: Mapping[str, str],
    *, replacing_launcher: bool = False,
) -> tuple[Path | None, Mapping[str, str]]:
    from sbtd_cleanup_legacy import _home
    from sbtd_launcher_retirement import (
        launcher_domain_context,
        retirement_source_context,
    )

    target = Path(host["config"])
    for domain in receipt_domains:
        if domain["host"] == "omp" and any(
            row["role"] == "omp-mcp" and _same_file_entry(Path(row["path"]), target) for row in domain["configs"]
        ):
            home, sealed = launcher_domain_context(domain, environ)
            if replacing_launcher:
                current_home, current = _omp_scope_context(host, environ=environ)
                # A receipt can supply another account's otherwise unknown context.
                # It cannot hide a conflicting or now-unproven current selection.
                if (current_home is not None or same_directory(home, _home(environ))) and (
                    current_home is None or retirement_source_context("omp", current_home, current) != sealed
                ):
                    _fail("launcher-scope-unproven", "the selected upgrade OMP context differs from its retirement receipt")
            return home, sealed
    return _omp_scope_context(host, environ=environ)


def upgrade_launcher_observation_domains(
    pairs: Sequence[Sequence[str]], *, environ: Mapping[str, str],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Pin explicit receipt scopes without requiring their retirements to remain live."""
    from sbtd_launcher_retirement import _read_pair

    domains = {}
    for pair in pairs:
        scope, _, _, plan_ref, receipt_ref = _read_pair(pair, environ)
        domains[pair[0], pair[1]] = {**scope, "plan_ref": plan_ref, "receipt_ref": receipt_ref}
    return domains


def selected_upgrade_launcher_domains(
    hosts: Sequence[Mapping[str, Any]], receipt_domains: Sequence[Mapping[str, Any]], *, environ: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Project explicitly selected host contexts for withdrawal, never for probing."""
    from sbtd_launcher_retirement import retirement_source_context

    selected = []
    for host in hosts:
        platform = host["platform"]
        if platform not in _SUPPORTED:
            continue
        config = Path(host["config"])
        domain = {
            "host": platform, "configs": [{"role": f"{platform}-mcp", "path": str(config)}],
            "projects": host["project_roots"],
        }
        if platform == "codex":
            domain["configs"].append({"role": "codex-hooks", "path": str(config.with_name("hooks.json"))})
            home, context = _codex_observation_context(host, receipt_domains, environ)
            if home is None:
                _fail("launcher-scope-unproven", "the selected upgrade Codex account is not proven")
            domain["context"] = context
        else:
            home, context = _omp_observation_context(host, receipt_domains, environ, replacing_launcher=True)
            if home is None:
                _fail("launcher-scope-unproven", "the selected upgrade OMP account is not proven")
            domain["context"] = retirement_source_context("omp", home, context)
        selected.append(domain)
    return selected


def _read_only_scope_hosts(
    scope: Mapping[str, Any], completed_targets: Sequence[str],
    faults: dict[str, tuple[str, str]],
) -> list[dict[str, Any]]:
    result = []
    ids = set()
    for entry in scope.get("hosts", []):
        if not isinstance(entry, Mapping) or not isinstance(entry.get("id"), str) or entry["id"] in ids:
            _fail("scope-conflict", "a scope host entry is malformed or duplicated")
        ids.add(entry["id"])
        config = entry.get("config")
        if not _is_abs(config):
            _fail("scope-conflict", "a scope host config path is invalid")
        try:
            result.extend(_scope_hosts({**scope, "hosts": [entry]}, completed_targets=completed_targets))
        except (ContractError, OSError) as error:
            faults[entry["id"]] = (config, error.code if isinstance(error, ContractError) else "read-failed")
    return result


def _require_static_omp_session(
    target: Path, projects: Sequence[Path], home: Path, environ: Mapping[str, str],
) -> tuple[Path, str | None]:
    """Prove the selected MCP domain without opening dotenv inputs."""
    from sbtd_launcher_retirement import require_fixed_omp_agent_directory
    from sbtd_omp_sources import active_omp_paths, omp_config_root

    if environ.get("PI_CONFIG_FILES"):
        _fail("invalid-config", "OMP configuration overlays cannot be safely analyzed")
    require_fixed_omp_agent_directory(environ)
    active = active_omp_paths(home=home, environ=environ)
    active_target = active["target"]
    assert isinstance(active_target, Path)
    if not _same_file_entry(target, active_target):
        _fail("scope-conflict", "the effective OMP MCP target is not proven")
    config_root = active["config_root"]
    assert isinstance(config_root, Path)

    # OMP refreshes its directories after loading dotenv. Check only entry
    # presence; neither dotenv contents nor destinations are trusted evidence.
    mode = environ.get("NODE_ENV") or "development"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", mode):
        _fail("invalid-config", "OMP dotenv sources cannot be safely analyzed")
    global_roots = (home, omp_config_root(home, environ), config_root, target.parent)
    project_names = (".env", ".env.local", *(
        f".env.{suffix}{local}"
        for suffix in dict.fromkeys((mode, "development", "production", "test"))
        for local in ("", ".local")
    ))
    if any(
        _lstat(_canonical(Path(root)) / ".env") is not None
        for root in dict.fromkeys(map(str, global_roots))
    ) or any(
        _lstat(root / name) is not None for root in map(_canonical, projects) for name in project_names
    ):
        _fail("invalid-config", "OMP dotenv sources cannot be safely analyzed")
    profile = active["profile"]
    assert profile is None or isinstance(profile, str)
    return config_root, profile


def _omp_plugin_root_for_replacement(
    target: Path, projects: Sequence[Path], home: Path, environ: Mapping[str, str],
) -> Path:
    config_root, profile = _require_static_omp_session(target, projects, home, environ)

    xdg = environ.get("XDG_DATA_HOME")
    if os.name == "posix" and xdg:
        if not _is_abs(xdg):
            _fail("invalid-config", "OMP plugin sources cannot be safely analyzed")
        xdg_root = Path(xdg) / "omp"
        if profile is not None:
            xdg_root /= Path("profiles") / profile
        if _directory_or_absent(str(xdg_root)) == "directory" and _same_file_entry(
            target, config_root / "agent" / "mcp.json",
        ):
            return xdg_root
    return config_root


def _claude_override_directories(
    home: Path, override: str, project: Path | None, *, require_cwd: bool,
) -> tuple[Path, ...]:
    directory = Path(override)
    if directory.is_absolute():
        return (directory,)
    if directory.anchor:
        _fail("invalid-config", "a Claude override cannot name a drive-relative path")
    released = ()
    if override.startswith("~"):
        # rc.2 expands ~ under the selected account. Native OMP resolves the
        # same spelling literally relative to each selected session cwd.
        relative = Path(*directory.parts[1:])
        if directory.parts[0] != "~" or relative.anchor or ".." in relative.parts:
            _fail("invalid-config", "a Claude home override must stay in its selected account")
        released = (home / relative,)
    if project is None:
        if require_cwd:
            _fail("invalid-config", "a relative Claude config override needs a selected project")
        return released
    native = Path(os.path.normpath(project / directory))
    if native.parts[:len(project.parts)] != project.parts:
        _fail("invalid-config", "a relative Claude config override leaves its selected project")
    return (*released, native) if native not in released else released


def _guard_omp_plugin_registries(
    project: Path | None, plugin_root: Path, home: Path, environ: Mapping[str, str],
    switches: Mapping[str, set[str]], *, enabled_projects: bool,
) -> None:
    from sbtd_omp_sources import (
        _user_enabled,
        _workspace_plugin_anchor,
        omp_config_root,
    )

    disabled = switches["disabled"]
    legacy = "claude-plugins" not in disabled
    portable = "agent-plugins" not in disabled
    if not legacy and not portable:
        return
    registry = Path("plugins") / "installed_plugins.json"
    candidates = {plugin_root / registry}
    if portable or any(_user_enabled(name, switches, environ) for name in ("claude", "claude-plugins")):
        override = environ.get("CLAUDE_CONFIG_DIR", "").strip()
        directories = (
            _claude_override_directories(home, override, project, require_cwd=not enabled_projects)
            if override else (home / ".claude",)
        )
        candidates.update(directory / registry for directory in directories)
    if project is not None and enabled_projects:
        anchor = _workspace_plugin_anchor(project, environ.get("PI_CONFIG_DIR") or ".omp")
        if anchor is not None:
            config_dir = omp_config_root(anchor, environ)
            if config_dir.is_relative_to(anchor):
                candidates.add(config_dir / registry)
    if any(_lstat(_canonical(path.parent) / path.name) is not None for path in sorted(candidates)):
        _fail("invalid-config", "OMP plugin MCP sources cannot be safely analyzed")


def _registration_observations(
    platform: str,
    omp_target: Path | None,
    projects: Sequence[Path],
    *,
    home: Path | None,
    environ: Mapping[str, str],
    replacing_launcher: bool = False,
    directory_faults: set[str] | None = None,
    for_probe: bool = False,
    allow_unknown_omp_settings: bool = False,
    watch_missing: bool = False,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Observe selected projects and the selected agent's user-provider scope."""
    # Setup guards also reserve selected names while an original is held aside.
    paths: set[str] = set()
    # Windows Path equality folds case even in case-sensitive directories.
    registrations: dict[str, dict[str, Any]] = {}
    disabled_extensions: set[str] = set()

    def add(path: Path, role: str, cwd: Path | None, *, local: bool = False, provider: str = "") -> None:
        key = str(path)
        if watch_missing:
            paths.add(key)
        row = registrations.setdefault(key, {
            "role": role, "path": key, **({"project_local": True} if local else {}),
        })
        if platform == "omp":
            if for_probe:
                # A registration is active if any selected session can use it.
                row.setdefault("probe_disabled_extensions", disabled_extensions.copy()).intersection_update(disabled_extensions)
            cwds = row.setdefault(f"omp_{provider}_cwds" if provider else "omp_cwds", [])
        else:
            cwds = row.setdefault("codex_cwds", [])
        if cwd is not None and str(cwd) not in cwds:
            cwds.append(str(cwd))

    if platform == "codex":
        for project in projects:
            add(project / ".codex" / "config.toml", "codex-mcp", project, local=True)
            add(project / ".codex" / "hooks.json", "codex-hooks", project, local=True)
    else:
        from sbtd_omp_sources import (
            _omp_disabled_extensions,
            _omp_user_settings,
            _user_enabled,
        )

        if omp_target is None:
            _fail("scope-conflict", "OMP observation requires the selected agent directory")
        plugin_root = None
        if replacing_launcher:
            if home is None or not home.is_absolute():
                _fail("scope-conflict", "the effective OMP account HOME is not proven")
            plugin_root = _omp_plugin_root_for_replacement(omp_target, projects, home, environ)
        try:
            base = _omp_user_settings(omp_target.parent, partial(_omp_settings_bytes, inputs=paths))
        except (ContractError, OSError):
            if not allow_unknown_omp_settings:
                raise
            base = None
        claude_sources: dict[tuple[str, str], list[Path]] = {}

        def add_claude(primary: Path, fallback: Path, cwd: Path | None, *, local: bool = False) -> None:
            pair = str(primary), str(fallback)
            if pair not in claude_sources:
                claude_sources[pair] = _claude_registration_paths(
                    primary, fallback, directory_faults, watched=paths if watch_missing else None,
                )
            for path in claude_sources[pair]:
                add(path, "omp-mcp", cwd, local=local, provider="claude")

        # Project overrides cannot deactivate the selected agent's global view.
        for project in (None, *projects):
            policy = None
            if base is not None:
                try:
                    if project is None:
                        switches, enabled_projects = _omp_provider_policy(base)
                        switches["disabled_extensions"] = _omp_disabled_extensions(base)
                        policy = switches, enabled_projects
                    else:
                        policy = _omp_project_policy(
                            base, project, home, paths, include_cursor_settings=replacing_launcher or for_probe,
                        )
                except (ContractError, OSError):
                    if not allow_unknown_omp_settings:
                        raise
            if policy is None:
                # An opaque policy cannot exclude dependencies in known sources.
                policy = _omp_provider_policy({"enabledProviders": ["*"]})
            switches, enabled_projects = policy
            disabled = switches["disabled"]
            disabled_extensions = switches["disabled_extensions"]
            if for_probe and home is None and any(
                _user_enabled(name, switches, environ) for name in ("codex", "claude", "cursor", "gemini")
            ):
                _fail("scope-conflict", "the enabled inherited OMP account HOME is not proven")
            if plugin_root is not None:
                assert home is not None
                _guard_omp_plugin_registries(
                    project, plugin_root, home, environ, switches,
                    enabled_projects=enabled_projects if project is not None else bool(projects),
                )
            if "native" not in disabled:
                if for_probe:
                    add(omp_target, "omp-mcp", project)
                add(omp_target.with_name(".mcp.json"), "omp-mcp", project)
            if home is not None and _user_enabled("codex", switches, environ):
                add(home / ".codex" / "config.toml", "codex-mcp", project)
            if home is not None and _user_enabled("claude", switches, environ):
                override = environ.get("CLAUDE_CONFIG_DIR", "").strip()
                if not override:
                    add_claude(home / ".claude.json", home / ".claude" / "mcp.json", project)
                else:
                    for directory in _claude_override_directories(
                        home, override, project,
                        require_cwd=not projects and (replacing_launcher or for_probe or not override.startswith("~")),
                    ):
                        add_claude(directory / ".claude.json", directory / "mcp.json", project)
            if home is not None and _user_enabled("cursor", switches, environ):
                add(home / ".cursor" / "mcp.json", "omp-mcp", project, provider="cursor")
            if home is not None and _user_enabled("gemini", switches, environ):
                add(home / ".gemini/settings.json", "omp-mcp", project, provider="gemini")
            if project is None or not enabled_projects:
                continue
            if "native" not in disabled:
                for name in ("mcp.json", ".mcp.json"):
                    add(project / ".omp" / name, "omp-mcp", project, local=True)
            if "mcp-json" not in disabled:
                for name in ("mcp.json", ".mcp.json"):
                    add(project / name, "omp-mcp", project, local=True)
            if "codex" not in disabled:
                add(project / ".codex" / "config.toml", "codex-mcp", project, local=True)
            # OMP v19 discovers Cursor's project file at cwd even without user-level opt-in.
            if "cursor" not in disabled:
                add(project / ".cursor" / "mcp.json", "omp-mcp", project, local=True, provider="cursor")
            if "gemini" not in disabled:
                add(project / ".gemini/settings.json", "omp-mcp", project, local=True, provider="gemini")
            if "claude" not in disabled:
                directory = project / ".claude"
                add_claude(directory / ".mcp.json", directory / "mcp.json", project, local=True)
    configs = [
        row for path, row in registrations.items()
        if _regular_or_absent(path, directory_faults=directory_faults) != "absent"
    ]
    paths.update(row["path"] for row in configs)
    return configs, paths


def _merge_registration_contexts(owner: dict[str, Any], observation: Mapping[str, Any]) -> None:
    for key in ("codex_cwds", "omp_cwds", "omp_claude_cwds", "omp_cursor_cwds", "omp_gemini_cwds"):
        if key in observation:
            owner[key] = sorted(set(owner.get(key, ())) | set(observation[key]))


def _selections(
    hosts: Sequence[Mapping[str, Any]],
    vault: str | None,
    retiring_launchers: Sequence[str],
    replacement_roots: Sequence[str],
    *,
    include_absent_configs: bool,
    directory_faults: set[str] | None,
    domain_faults: dict[str, tuple[str, str]] | None = None,
    receipt_domains: Sequence[Mapping[str, Any]] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
    selected: list[dict[str, Any]] = []
    observed: list[dict[str, Any]] = []
    configs_by_context: dict[tuple[str, tuple[tuple[str, str], ...]], dict[str, dict[str, Any]]] = {}
    config_paths: set[str] = set()
    footprint = {
        "retiring_launchers": list(retiring_launchers),
        **({"replacement_roots": list(replacement_roots)} if replacement_roots else {}),
    }
    replacing_launcher = any(host["platform"] == "omp" for host in hosts) and _has_live_launcher(retiring_launchers)
    for host in hosts:
        platform = host["platform"]
        home: Path | None = None
        environ: Mapping[str, str] = {}
        launch_environ: Mapping[str, str] = {}
        observed_path = host["config"]
        projects = []
        configs: list[dict[str, Any]] = []
        registrations: list[dict[str, Any]] = []
        paths: set[str] = set()
        try:
            from sbtd_cleanup_legacy import _omp_launch_environment

            if platform == "omp":
                home, environ = _omp_observation_context(
                    host, receipt_domains, os.environ, replacing_launcher=replacing_launcher,
                )
            else:
                home, environ = _codex_observation_context(host, receipt_domains, os.environ)
            if home is not None:
                launch_environ = _omp_launch_environment(home, environ)
            projects = [root for root in host["project_roots"] if _directory_or_absent(root) == "directory"]
            role = f"{platform}-mcp"
            kind = _regular_or_absent(observed_path, directory_faults=directory_faults)
            if kind != "absent" or include_absent_configs:
                cwd_key = "omp_cwds" if platform == "omp" else "codex_cwds"
                config = {"role": role, "path": observed_path, cwd_key: list(projects)}
                if kind == "file" and host["config_aliases"]:
                    config["aliases"] = host["config_aliases"]
                configs.append(config)
            if platform == "codex":
                observed_path = str(Path(host["config_home"]) / "hooks.json")
                if _regular_or_absent(observed_path, directory_faults=directory_faults) != "absent" or include_absent_configs:
                    configs.append({"role": "codex-hooks", "path": observed_path, "codex_cwds": list(projects)})
            observed_path = host["config"]
            registrations, paths = _registration_observations(
                platform, Path(host["config"]) if platform == "omp" else None,
                [Path(root) for root in projects], home=home, environ=environ, replacing_launcher=replacing_launcher,
                directory_faults=directory_faults,
            )
        except (ContractError, OSError) as error:
            if domain_faults is None:
                raise
            reason = error.code if isinstance(error, ContractError) else "read-failed"
            domain_faults[host["id"]] = (observed_path, reason)
        context_key = f"{platform}_environ"
        context = {context_key: launch_environ}
        config_paths.update(paths)
        key = context_key, tuple(sorted(launch_environ.items()))
        domain = configs_by_context.setdefault(key, {})
        for row in registrations:
            prior = domain.setdefault(row["path"], row)
            if prior is not row:
                _merge_registration_contexts(prior, row)
        if not configs and not projects:
            continue
        selected.append(
            {
                "host": platform,
                "configs": configs,
                "projects": projects,
                "vault": vault,
                **footprint,
                **context,
            }
        )
    explicit = [(selection, row) for selection in selected for row in selection["configs"]]
    for (context_key, values), domain in configs_by_context.items():
        context = {context_key: dict(values)}
        registrations = []
        for row in domain.values():
            for selection, owner in explicit:
                if row["role"] != owner["role"] or not _same_file_entry(Path(row["path"]), Path(owner["path"])):
                    continue
                if selection.setdefault(context_key, context[context_key]) != context[context_key]:
                    _fail("scope-conflict", "one selected config has conflicting launcher account contexts")
                _merge_registration_contexts(owner, row)
                break
            else:
                registrations.append(row)
        if registrations:
            observed.append({
                "configs": registrations,
                "vault": vault,
                **footprint,
                **context,
            })
    config_paths.update(row["path"] for _, row in explicit)
    return selected, observed, config_paths


def _require_launcher_bindings(
    hosts: Sequence[Mapping[str, Any]],
    launchers: Sequence[str],
    selections: Sequence[Mapping[str, Any]],
    reports: Sequence[Mapping[str, Any]],
    completed_originals: Mapping[str, Mapping[str, Any]],
) -> None:
    if not launchers:
        return
    installations = [Path(host["onboard_root"]) for host in hosts if host["onboard_root"] is not None]
    unbound: list[str] = []
    for value in launchers:
        launcher = Path(value)
        parent = _lstat(_canonical(launcher.parent))
        if parent is None or not stat.S_ISDIR(parent.st_mode):
            continue
        info = _lstat(_canonical(launcher))
        if info is None or not stat.S_ISREG(info.st_mode):
            continue
        if launcher.parent.name.casefold() == "scripts" and any(
            same_directory(launcher.parent.parent, installation) for installation in installations
        ):
            continue
        unbound.append(value)
    if not unbound:
        return
    module = _retirement()
    observed = {
        launcher["path"] for report in reports for item in report["items"]
        if isinstance(launcher := item.get("launcher"), Mapping) and _is_abs(launcher.get("path"))
    }
    # A completed retirement may have removed the only live observation.
    # Bind that selected domain from the original retained by this batch.
    for selection in selections:
        for config in selection["configs"]:
            if (original := completed_originals.get(config["path"])) is None:
                continue
            recognized, _ = module._watch(
                read_file(Path(original["path"]), original["state"]), config["role"], set(),
            )
            observed.update(launcher for _, launcher in recognized)
    for launcher in unbound:
        retiring = module._retiring_paths([launcher]) if observed else set()
        if not any(module._points_at_retiring(path, retiring) for path in observed):
            _fail("scope-conflict", "select an affected Codex or OMP host before replacing a live legacy launcher")


def _empty_disclosure() -> dict[str, Any]:
    return {
        "schema": "sbtd-retirement/1",
        "purpose": "upgrade",
        "stop": False,
        "stop_reason": None,
        "global_effects": [],
        "proof_gap": None,
        "disclosure": _DISCLOSURE,
        "candidates": [],
        "blocked": [],
        "preserved": [],
        "manual": [],
    }


def _merge_rendered(parts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    disclosure = _empty_disclosure()
    if not parts:
        return disclosure
    disclosure["schema"] = parts[0].get("schema", disclosure["schema"])
    gaps = [part.get("proof_gap") for part in parts if part.get("proof_gap")]
    disclosure["proof_gap"] = gaps[0] if gaps else None
    for key in ("candidates", "blocked", "preserved", "manual", "global_effects"):
        rows: list[Any] = []
        for part in parts:
            value = part.get(key) or []
            if not isinstance(value, list):
                _fail("invalid-inventory", f"retirement {key} must be a list")
            rows.extend(value)
        disclosure[key] = rows
    disclosure["stop"] = any(bool(part.get("stop")) for part in parts)
    reasons = [part.get("stop_reason") for part in parts if part.get("stop_reason")]
    disclosure["stop_reason"] = reasons[0] if reasons else None
    if disclosure["stop"] and not disclosure["blocked"]:
        _fail("blocked-resource", "retirement stop has no blocked items")
    return disclosure


def _item_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    path = item.get("path", item.get("target"))
    return {
        "id": item.get("id"),
        "role": item.get("role"),
        "entry": item.get("entry"),
        "path": path,
        "classification": item.get("classification"),
        "verification": item.get("verification"),
        "write_authority": item.get("write_authority"),
        "global_effect": item.get("global_effect"),
        "guidance": item.get("guidance"),
        "launcher": item.get("launcher"),
        "mode": item.get("mode"),
        "historical_mode": "unknown",
        "reason": item.get("reason"),
    }


def _public_rows(rows: Sequence[Any], *, candidates: bool = False) -> list[dict[str, Any]]:
    public: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, Mapping):
            _fail("invalid-inventory", "a retirement row is not an object")
        summary = _item_summary(item)
        # Leave reports that selected no retirement writes compatible with older plans.
        if candidates:
            summary.update({key: item[key] for key in ("windows_acl_digest", "posix_owner") if key in item})
        public.append(summary)
    return public


def plan_retirement(
    scope: Mapping[str, Any],
    vault: str | Path | None = None,
    *,
    evidence: Sequence[Mapping[str, Any]] | None = None,
    retiring_launchers: Sequence[str] = (),
    replacement_roots: Sequence[str] = (),
    completed_originals: Mapping[str, Mapping[str, Any]] | None = None,
    directory_faults: set[str] | None = None,
    domain_faults: dict[str, tuple[str, str]] | None = None,
    observed_hosts: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Read-only retirement disclosure and resources for one upgrade scope."""
    if not isinstance(scope, Mapping):
        _fail("scope-conflict", "the upgrade scope must be a JSON object")
    preserved = [Path(path) for path, decision in _scope_decisions(scope).items() if decision == "preserve"]
    _scope_shell_profiles(scope)
    bindings = list(evidence or [])
    if any(not _is_abs(path) for path in (*retiring_launchers, *replacement_roots)):
        _fail("unsafe-path", "retirement footprints must be explicit absolute paths")
    completed_originals = completed_originals or {}
    required_targets = sorted(completed_originals)
    if observed_hosts is None:
        observed_hosts = (
            _scope_hosts(scope, completed_targets=required_targets) if domain_faults is None
            else _read_only_scope_hosts(scope, required_targets, domain_faults)
        )
    hosts = [host for host in observed_hosts if host["platform"] in _SUPPORTED]
    receipt_domains = ()
    if hosts and retiring_launchers and scope.get("retirement_bindings"):
        receipt_domains = tuple(upgrade_launcher_observation_domains(
            scope["retirement_bindings"], environ=os.environ,
        ).values())
    # Keep evidence scoped to the selected domain after an authorized file removal.
    selections, observations, config_paths = _selections(
        hosts, vault, retiring_launchers, replacement_roots, include_absent_configs=bool(bindings),
        directory_faults=directory_faults, domain_faults=domain_faults,
        receipt_domains=receipt_domains,
    )
    projects = [root for selection in selections for root in selection["projects"]]
    if any(_protected_history(launcher, projects) for launcher in retiring_launchers):
        _fail("unsafe-path", "a retiring launcher overlaps a selected project's historical graph")
    if required_targets and domain_faults is None:
        if not bindings:
            _fail("plan-stale", "a completed retirement lacks its selected ownership evidence")
        selected = {config["path"] for selection in selections for config in selection["configs"]}
        selected.update(str(Path(root) / "AGENTS.md") for selection in selections for root in selection["projects"])
        if not selected.issuperset(required_targets):
            _fail("plan-stale", "a completed retirement is outside the selected host or project paths")
    if bindings and not selections and not domain_faults:
        _fail("scope-conflict", "retirement evidence requires a selected host config domain")
    if bindings and vault is None:
        _fail("scope-conflict", "retirement evidence requires the private backup root")
    module = _retirement()
    rendered_parts: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    for selection in selections:
        report = module.inspect_retirement(selections=selection, evidence=bindings)
        if not isinstance(report, dict):
            _fail("invalid-inventory", "retirement inspection must return an object")
        reports.append(report)
    for observation in observations:
        # Alternate, inherited and project configs contribute dependencies, never ownership.
        report = module.inspect_retirement(selections=observation, evidence=[])
        if not isinstance(report, dict):
            _fail("invalid-inventory", "retirement inspection must return an object")
        reports.append({**report, "manual": []} if reports else report)
    if directory_faults is None and not scope.get("retirement_bindings"):
        # Explicit pairs go through the shared receipt gate instead of requiring
        # a duplicate selected-host installation path. The engine must bind them
        # before granting any planned withdrawal.
        _require_launcher_bindings(hosts, retiring_launchers, selections, reports, completed_originals)
    for report in reports:
        rendered = module.render_candidates(report, purpose="upgrade")
        if not isinstance(rendered, dict):
            _fail("invalid-inventory", "retirement rendering must return an object")
        if any(
            _same_file_entry(Path(item["target"]), path)
            for item in rendered["candidates"] if isinstance(item, Mapping) and _is_abs(item.get("target"))
            for path in preserved
        ):
            _fail("decision-conflict", "a retirement candidate conflicts with an explicit preserve decision")
        rendered_parts.append(rendered)
    disclosure = _merge_rendered(rendered_parts)
    disclosure["candidates"] = _public_rows(disclosure["candidates"], candidates=True)
    disclosure["blocked"] = _public_rows(disclosure["blocked"])
    disclosure["preserved"] = _public_rows(disclosure["preserved"])
    unproven_targets: set[str] = set()
    resources = _resources(
        rendered_parts, reports, projects, directory_faults=directory_faults, unproven_targets=unproven_targets,
    )
    if unproven_targets:
        kept_candidates = []
        for row in disclosure["candidates"]:
            if row.get("path") in unproven_targets:
                disclosure["blocked"].append({
                    **row, "classification": "blocked", "verification": "unproven",
                    "write_authority": False, "reason": "tree-permissions-unproven",
                })
            else:
                kept_candidates.append(row)
        disclosure["candidates"] = kept_candidates
        disclosure["stop"] = True
        disclosure["stop_reason"] = disclosure["stop_reason"] or "tree-permissions-unproven"
        if directory_faults is not None:
            directory_faults.update(unproven_targets)
    if domain_faults is not None:
        config_faults = {
            error["path"]: error["code"]
            for report in reports for error in report.get("errors", [])
            if error.get("code") in {"read-failed", "unsafe-path"}
        }
        for host in hosts:
            config = host["config"]
            direct = (config, str(Path(host["config_home"]) / "hooks.json")) if host["platform"] == "codex" else (config,)
            for path in direct:
                if path in config_faults and path not in (directory_faults or ()):
                    domain_faults.setdefault(host["id"], (path, config_faults[path]))
    for path, reason in (domain_faults or {}).values():
        disclosure["stop"] = True
        disclosure["stop_reason"] = disclosure["stop_reason"] or reason
        disclosure["blocked"].append({
            "path": path, "classification": "blocked", "verification": "unproven",
            "write_authority": False, "global_effect": False, "reason": reason,
        })
    return {"disclosure": disclosure, "resources": resources, "config_paths": sorted(config_paths)}


def _candidate_fields(item: Mapping[str, Any], projects: Sequence[str]) -> dict[str, Any]:
    for key in ("id", "target", "path", "action", "write_authority"):
        if key not in item:
            _fail("invalid-inventory", "a retirement candidate is missing a required field")
    if item["path"] != item["target"] or not _is_abs(item["target"]):
        _fail("invalid-inventory", "a retirement candidate path is not its absolute target")
    if item["write_authority"] is not True:
        _fail("invalid-inventory", "a displayed candidate lacks write authority")
    if item["action"] not in {"edit", "remove-file"}:
        _fail("invalid-inventory", "a retirement candidate action is not recognized")
    if _protected_history(str(item["target"]), projects):
        _fail("scope-conflict", "historical graft data is not an upgrade deletion target")
    return {
        "id": item["id"],
        "target": item["target"],
        "path": item["path"],
        "action": item["action"],
        "role": item.get("role"),
        "entry": item.get("entry"),
        "mode": item.get("mode"),
        "before": item.get("before"),
        **({"windows_acl_digest": item["windows_acl_digest"]} if "windows_acl_digest" in item else {}),
        **({"posix_owner": item["posix_owner"]} if "posix_owner" in item else {}),
        "historical_mode": "unknown",
        "global_effect": bool(item.get("global_effect")),
        "write_authority": True,
    }


def _render_target_bytes(report: Mapping[str, Any], target: str, before: bytes) -> bytes:
    # Validate this file again without reopening siblings that may already be retired.
    current = {**report, "items": [
        item for item in report["items"] if isinstance(item, Mapping) and item.get("path") == target
    ]}
    rendered = _retirement().retirement_file_bytes(
        report=current, purpose="upgrade", target=target, before=before,
    )
    if not isinstance(rendered, (bytes, bytearray)):
        _fail("invalid-inventory", "retirement rendering must return bytes")
    return bytes(rendered)


def _resources(
    rendered_parts: Sequence[Mapping[str, Any]], reports: Sequence[Mapping[str, Any]], projects: Sequence[str],
    *, directory_faults: set[str] | None, unproven_targets: set[str] | None = None,
) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    report_for: dict[str, dict[str, Any]] = {}
    if len(rendered_parts) != len(reports):
        _fail("invalid-inventory", "rendered parts do not match their retirement reports")
    for rendered, report in zip(rendered_parts, reports):
        for raw in rendered.get("candidates") or []:
            if not isinstance(raw, Mapping):
                _fail("invalid-inventory", "a retirement candidate is not an object")
            item = _candidate_fields(raw, projects)
            grouped.setdefault(item["target"], []).append(item)
            report_for[item["target"]] = report
    resources: list[dict[str, Any]] = []
    for target, items in grouped.items():
        actions = {item["action"] for item in items}
        if len(actions) != 1:
            _fail("invalid-inventory", "one retirement target mixes edit and removal")
        action = next(iter(actions))
        path = Path(target)
        identity, observed = _retirement_file_identity(path)
        before = snapshot(path)
        if before["type"] != "file" or any(item["before"] != before for item in items):
            _fail("state-conflict", "retirement candidates no longer match the live file bytes")
        source = {"path": target, "state": before}
        base = {
            "id": contracts.resource_id(_OWNER_KIND, target),
            "kind": "retirement",
            "target": target,
            "source": source,
            "before": before,
            "host": {"platform": "retirement", "config": target},
        }
        details = {
            "action": action,
            "items": items,
            "report": report_for[target],
            "historical_mode": "unknown",
            "mode_before": _require_live_mode(path, items),
            "identity_before": identity,
        }
        if os.name == "nt":
            from sbtd_retirement_permissions import capture, digest

            sealed_acl = items[0].get("windows_acl_digest")
            if sealed_acl is None or any(item.get("windows_acl_digest") != sealed_acl for item in items):
                _fail("state-conflict", "retirement candidates do not bind one Windows ACL")
            if digest(capture(Path(target))) != sealed_acl:
                _fail("state-conflict", "retirement candidate Windows ACL is not the live ACL")
            details["windows_acl_digest"] = sealed_acl
        elif os.name == "posix":
            owner = [observed.st_uid, observed.st_gid]
            if any(item.get("posix_owner") != owner for item in items):
                _fail("state-conflict", "retirement candidates do not bind the live POSIX owner and group")
            details["posix_owner"] = owner
            if sys.platform == "darwin":
                try:
                    details["darwin_provenance"] = _snapshot_darwin_file_provenance(path, before)
                except ContractError as error:
                    if directory_faults is None or error.code != "tree-permissions-unproven":
                        raise
                    # Verification can still measure independent resources.
                    if unproven_targets is not None:
                        unproven_targets.add(target)
                    continue
        desired = (
            {"type": "absent", "checksum": None} if action == "remove-file" else
            {"type": "file", "checksum": hashlib.sha256(
                _render_target_bytes(report_for[target], target, read_file(path, before))
            ).hexdigest()}
        )
        current_identity, current = _retirement_file_identity(path)
        if current_identity != identity or (
            current.st_mode, current.st_uid, current.st_gid, current.st_mtime_ns, current.st_ctime_ns
        ) != (observed.st_mode, observed.st_uid, observed.st_gid, observed.st_mtime_ns, observed.st_ctime_ns):
            _fail("state-conflict", "retirement target changed while sealing its identity")
        resources.append(
            {
                **base,
                "desired": desired,
                "classification": "known-old",
                "decision": "replace",
                "details": details,
            }
        )
    if directory_faults is None and any(part.get("stop") for part in rendered_parts):
        seen: set[str] = set()
        for rendered in rendered_parts:
            for raw in rendered.get("blocked") or []:
                if not isinstance(raw, Mapping):
                    _fail("invalid-inventory", "a blocked retirement row is not an object")
                path = raw.get("path") or raw.get("target")
                if not _is_abs(path) or path in seen:
                    continue
                seen.add(str(path))
                if _protected_history(str(path), projects):
                    _fail("scope-conflict", "historical graft data is not an upgrade deletion target")
                before = snapshot(Path(path))
                resources.append(
                    {
                        "id": contracts.resource_id(_OWNER_KIND, str(path)),
                        "kind": "retirement",
                        "target": str(path),
                        "source": {"path": str(path), "state": before},
                        "before": before,
                        "desired": None,
                        "classification": "identity-conflict",
                        "decision": "blocked",
                        "details": {
                            "action": "block",
                            "items": [_item_summary(raw)],
                            "error_code": "retirement-unproven",
                            "guidance": raw.get("guidance"),
                            "historical_mode": "unknown",
                        },
                        "host": {"platform": "retirement", "config": str(path)},
                    }
                )
        if not any(resource["decision"] == "blocked" for resource in resources):
            _fail("blocked-resource", "retirement stop produced no blocked resource")
    return resources


def build_host_resources(
    scope: Mapping[str, Any], *, package_root: Path | str | None = None, completed_targets: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Validate host scope. Does not install or wire Graft."""
    if not isinstance(scope, Mapping):
        _fail("scope-conflict", "the upgrade scope must be a JSON object")
    _package_root(package_root)
    _scope_decisions(scope)
    _scope_hosts(scope, completed_targets=completed_targets)
    _scope_shell_profiles(scope)
    return []


def render_resource(
    resource: Mapping[str, Any], *, package_root: Path | str | None = None
) -> bytes:
    """Regenerate retirement edit bytes. ``remove-file`` is not a byte write."""
    del package_root
    if not isinstance(resource, Mapping) or resource.get("kind") != "retirement":
        _fail("unsupported-in-rc.3", "a sealed plan still contains Graft operations; regenerate the plan")
    details = resource.get("details")
    if not isinstance(details, Mapping) or details.get("action") != "edit":
        _fail("unsupported-operation", "remove-file retirement is not rendered as empty bytes")
    target = Path(str(resource.get("target")))
    return _render_target_bytes(details["report"], str(target), read_file(target, resource["before"]))


def _retirement_file_identity(path: Path) -> tuple[list[int] | str, os.stat_result]:
    """Use the same physical file identity as the native retirement primitive."""
    info = _lstat(_canonical(path))
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _fail("state-conflict", "retirement requires a single-link regular file")
    if os.name == "nt":
        from sbtd_retirement_permissions import file_identity

        return file_identity(path), info
    if not info.st_ino:
        _fail("state-conflict", "retirement requires a proven file identity")
    return [info.st_dev, info.st_ino], info


def _live_mode(path: Path) -> str | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return format(stat.S_IMODE(info.st_mode), "04o")


def _require_live_mode(path: Path, items: Sequence[Mapping[str, Any]]) -> str:
    """Bind the live mode; on Windows this is only the read-only attribute."""
    mode = _live_mode(path)
    if mode is None or any(item.get("mode") != mode for item in items):
        _fail("state-conflict", "retirement candidate mode does not match the live file")
    return mode


def _probe_registration_bytes(path: Path) -> bytes:
    return b"" if _regular_or_absent(str(path)) == "absent" else read_file(path)


def _omp_server_names(document: Mapping[str, Any], field: str) -> set[str]:
    names = document.get(field)
    if names is None:
        return set()
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        _fail("invalid-config", "OMP MCP enablement cannot be safely analyzed")
    return set(names)


def _registration_launches_removed_runtime(
    document: Mapping[str, Any], *, omp_json: bool, inherited_codex: bool = False,
    cursor: bool = False,
    disabled: set[str] | frozenset[str] = frozenset(), forced: set[str] | frozenset[str] = frozenset(),
    extensions: set[str] | frozenset[str] = frozenset(), omp_environ: Mapping[str, str] | None = None,
    codex_context: Mapping[str, str] | None = None,
    observation: Mapping[str, Any],
) -> bool:
    retirement = _retirement()
    context = codex_context or {}
    servers = retirement._servers(document, omp=omp_json)
    if inherited_codex and "mcp_servers" not in document:
        return False
    for name, entry in servers.items():
        if name in disabled or f"mcp:{name}" in extensions:
            continue
        if not isinstance(entry, Mapping):
            return True
        enabled = entry.get("enabled")
        if cursor and type(enabled) is not bool:
            enabled = None  # The released Cursor provider only forwards booleans.
        elif omp_json and isinstance(enabled, str):
            enabled = {"true": True, "1": True, "false": False, "0": False}.get(enabled.lower(), enabled)
        if enabled is not None and type(enabled) is not bool:
            return True
        if enabled is False and name not in forced:
            continue
        if (omp_json or inherited_codex) and retirement._mcp_remote(entry, omp_json=omp_json):
            continue
        command, args = entry.get("command", ""), entry.get("args", [])
        if not isinstance(command, str) or not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
            return True
        if retirement._mcp_launcher(name, entry, omp=omp_json):
            return True
        # Only a project-local source has an exhaustive set of session bases.
        # A shared OMP file can have both native and inherited interpretations.
        local = observation.get("project_local") is True
        if omp_json or inherited_codex:
            for key in ("omp_cwds", "omp_claude_cwds", "omp_cursor_cwds", "omp_gemini_cwds"):
                if key not in observation:
                    continue
                operands, declared = retirement._omp_registration_launch(
                    entry, omp_environ or {}, Path(observation["path"]).parent,
                    inherited_codex=inherited_codex, ignore_cwd=key != "omp_cwds", wrapper_args=False,
                )
                bases = retirement._launch_cwds(observation[key] if local else (), declared, {})
                if any(_removed_operand(op, bases) for op in operands):
                    return True
        else:
            bases = retirement._launch_cwds(observation.get("codex_cwds", ()) if local else (), entry.get("cwd"), context)
            operands = retirement._codex_mcp_operands(entry, context, wrapper_args=False)
            if any(_removed_operand(op, bases) for op in operands):
                return True
    return False


def _retained_server_would_launch(host: Mapping[str, Any]) -> bool:
    """Check effective registration files in the selected host and every selected project."""
    from sbtd_cleanup_legacy import _omp_launch_environment
    from sbtd_launcher_retirement import require_fixed_omp_agent_directory

    platform = host["platform"]
    config = Path(host["config"])
    projects = [Path(root) for root in host["project_roots"]]
    retirement = _retirement()
    try:
        if platform == "omp":
            home, environ = _omp_scope_context(host, for_probe=True)
            # A session-relative target is not proven by the updater's cwd.
            require_fixed_omp_agent_directory(environ if home is not None else os.environ)
            omp_environ = _omp_launch_environment(home, environ) if home is not None else {}
            active = retirement._json_document(_probe_registration_bytes(config), omp=True)
            disabled = _omp_server_names(active, "disabledServers")
            forced = _omp_server_names(active, "enabledServers")
            configs, _ = _registration_observations(
                "omp", config, projects, home=home, environ=environ, for_probe=True,
            )
            for row in configs:
                path = Path(row["path"])
                omp_json = row["role"] == "omp-mcp"
                if row["path"] == str(config):
                    document = active
                else:
                    raw = read_file(path)
                    document = retirement._json_document(raw, omp=True) if omp_json else retirement._toml_document(raw)
                if _registration_launches_removed_runtime(
                    document, omp_json=omp_json, inherited_codex=not omp_json, disabled=disabled,
                    cursor=bool({"omp_cursor_cwds", "omp_gemini_cwds"} & row.keys())
                    and not {"omp_cwds", "omp_claude_cwds"} & row.keys(),
                    forced=forced, extensions=row["probe_disabled_extensions"], omp_environ=omp_environ,
                    observation=row,
                ):
                    return True
            return False
        codex_context = _probe_codex_context(host)
        configs, _ = _registration_observations("codex", None, projects, home=None, environ={})
        for row in (
            {"path": str(config), "role": "codex-mcp"},
            {"path": str(config.with_name("hooks.json")), "role": "codex-hooks"},
            *configs,
        ):
            raw = _probe_registration_bytes(Path(row["path"]))
            if row["role"] == "codex-hooks":
                commands = retirement._hook_commands(retirement._json_document(raw))
                if any(
                    _removed_operand(value, row.get("codex_cwds", ()) if row.get("project_local") else ())
                    for values in commands.values() for command in values
                    for value in retirement._shell_operands(
                        command, cmd=os.name == "nt", shell_environ=codex_context,
                    )
                ):
                    return True
            elif _registration_launches_removed_runtime(
                retirement._toml_document(raw), omp_json=False, observation=row, codex_context=codex_context,
            ):
                return True
    except (ContractError, OSError):
        return True
    return False


def _proven_project_root(host: Mapping[str, Any]) -> Path | None:
    for root in host["project_roots"]:
        try:
            validate_project(Path(root))
        except ContractError:
            continue
        return Path(root)
    return None


def _parse_skills(payload: Any, copies: Sequence[str]) -> tuple[list[str], int]:
    entries = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(entries, list):
        raise _ProbeError("failed", "protocol-evidence-invalid")
    found: set[str] = set()
    errors = 0
    prefixes = [os.path.normpath(copy) + os.sep for copy in copies]

    def under(path: Any) -> bool:
        return isinstance(path, str) and any(
            os.path.normpath(path).startswith(prefix) for prefix in prefixes
        )

    def walk(value: Any) -> None:
        nonlocal errors
        if isinstance(value, Mapping):
            name = value.get("name")
            if isinstance(name, str) and under(value.get("path")):
                if value.get("enabled") is True:
                    found.add(name)
                else:
                    errors += 1
            if isinstance(value.get("message"), str) and under(value.get("path")):
                errors += 1
            for item in value.values():
                if isinstance(item, (Mapping, list)):
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(entries)
    return sorted(found), errors


def _omp_skill_names(payload: Any) -> list[str]:
    entries = payload.get("commands") if isinstance(payload, Mapping) else None
    if not isinstance(entries, list):
        raise _ProbeError("failed", "protocol-evidence-invalid")
    # The host reports command origin, not a path. The private projection
    # supplies the only Skills available to this process.
    return sorted({
        entry["name"].removeprefix("skill:")
        for entry in entries
        if isinstance(entry, Mapping) and entry.get("source") == "skill" and entry.get("enabled") is not False
        and isinstance(entry.get("name"), str) and entry["name"].startswith("skill:")
    })


_CODEX_FIXTURE_CONFIG = """\
check_for_update_on_startup = false
model = "probe-model"
model_provider = "probe-local"
approval_policy = "never"
sandbox_mode = "read-only"

[features]
plugins = false
daemon_auto_start = false

[model_providers.probe-local]
name = "probe-local-unreachable"
base_url = "http://127.0.0.1:9/v1"
env_key = "CODEX_PROBE_DUMMY_API_KEY"
wire_api = "responses"
"""

_OMP_FIXTURE_MODELS = """\
providers:
  loopback:
    baseUrl: "http://127.0.0.1:9/v1"
    auth: "none"
    api: "openai-completions"
    models:
      - id: "probe-model"
        contextWindow: 128000
        maxTokens: 8192
"""

_OMP_FIXTURE_CONFIG = """\
modelRoles:
  default: "loopback/probe-model"
startup:
  quiet: true
mcp:
  enableProjectConfig: false
  shared: false
skills:
  enablePiProject: false
  enableClaudeProject: false
  enableAgentsProject: false
  enableAgentsUser: false
tools:
  xdev: false
"""


def _host_links(
    host_id: str, authorizations: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    selected = []
    for item in authorizations:
        payload = item.get("payload") if isinstance(item, Mapping) else None
        if isinstance(payload, Mapping) and payload.get("host_id") == host_id:
            selected.append(item)
    return selected


def _probe_selected_host(
    host: Mapping[str, Any], authorizations: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Spawn the selected host in a clean fixture. Never load a retained server."""
    proven = _proven_project_root(host)
    if proven is None:
        raise _ProbeError("unavailable", "no-proven-project-root")
    if _retained_server_would_launch(host):
        raise _ProbeError("failed", "unsafe-registered-server")
    platform = host["platform"]
    binary = "codex" if platform == "codex" else "omp"
    executable = host.get("executable") or _which(binary)
    if not isinstance(executable, str) or not executable:
        raise _ProbeError("unavailable", "host-cli-not-found")
    try:
        path = Path(executable)
        if _removed_executable(executable) or (
            path.is_symlink() and _removed_executable(str(path.readlink()))
        ):
            raise _ProbeError("failed", "unsafe-registered-server")
        executable = str(path.resolve())
    except (OSError, RuntimeError, ValueError):
        raise _ProbeError("unavailable", "host-cli-unavailable") from None
    if _removed_executable(executable):
        raise _ProbeError("failed", "unsafe-registered-server")
    holder, fixture = _probe_fixture("sbtd-upgrade-host-")
    try:
        require_private_directory(fixture / "home", create=True)
        outcomes: list[dict[str, Any]] = []
        selected_links = _host_links(host["id"], authorizations)
        copy_reference = (
            partial(_copy_windows_probe_reference, fixture=fixture)
            if os.name == "nt" and platform == "omp" else None
        )
        copies = _copy_skill_roots(
            host["skills_roots"],
            fixture / "skills-roots",
            link_authorizations=selected_links,
            outcomes=outcomes,
            copy_reference=copy_reference,
        )
        if sorted(row["authorization_id"] for row in outcomes if row["status"] == "materialized") != sorted(
            item["authorization_id"] for item in selected_links
        ):
            _fail("skill-identity-unproven", "an authorized link was not materialized in the probe projection")
        expected = _expected_skill_names(
            copies,
            required=[item["payload"]["skill_name"] for item in selected_links],
        )
        if platform == "codex":
            codex_home = fixture / "codex-home"
            require_private_directory(codex_home, create=True)
            quoted = json.dumps(str(proven))
            config = (
                _CODEX_FIXTURE_CONFIG
                + f'\n[projects.{quoted}]\ntrust_level = "untrusted"\n'
            ).encode("utf-8")
            (codex_home / "config.toml").write_bytes(config)
            env = _probe_env(
                fixture,
                {"CODEX_HOME": str(codex_home), "CODEX_PROBE_DUMMY_API_KEY": "dummy"},
            )
            argv = [executable, "app-server", "--listen", "stdio://"]
        else:
            # Bound OMP's ancestor walk even when TMPDIR is inside a repository.
            require_private_directory(fixture / ".git", create=True)
            agent = fixture / "agent"
            require_private_directory(agent, create=True)
            (agent / "models.yml").write_text(_OMP_FIXTURE_MODELS, encoding="utf-8")
            (agent / "config.yml").write_text(_OMP_FIXTURE_CONFIG, encoding="utf-8")
            active_skills = require_private_directory(agent / "skills", create=True)
            for copy in copies:
                for name, kind in _root_entries(Path(copy)):
                    source = Path(copy) / name
                    if kind != "directory" or snapshot(source / "SKILL.md")["type"] != "file":
                        continue
                    target = active_skills / name
                    (copy_reference or backup_reference)(
                        {"path": str(source), "state": snapshot(source)},
                        target,
                        private_root=active_skills if copy_reference is not None else fixture,
                    )
            env = _probe_env(fixture, {
                "PI_CODING_AGENT_DIR": str(agent),
                "GIT_CEILING_DIRECTORIES": str(fixture.parent),
            })
            argv = [executable, "--mode", "rpc", "--no-ui", "--no-extensions", "--no-rules"]
        if _argv_invokes_removed_runtime(argv, cwd=str(fixture)):
            raise _ProbeError("failed", "unsafe-registered-server")
        try:
            proc = _spawn(argv, env=env, cwd=str(fixture))
        except OSError:
            raise _ProbeError("unavailable", "host-cli-unavailable") from None
        rpc = _JsonLines(proc, _HOST_TIMEOUT)
        try:
            if platform == "codex":
                rpc.call(
                    "initialize",
                    {
                        "clientInfo": {"name": "sbtd-upgrade-verify", "version": "1.0.0"},
                        "capabilities": {"experimentalApi": True},
                    },
                )
                rpc.notify("initialized", {})
                thread = rpc.call("thread/start", {"ephemeral": True, "cwd": str(proven)})
                thread_id = None
                if isinstance(thread, Mapping):
                    node = thread.get("thread")
                    if isinstance(node, Mapping):
                        thread_id = node.get("id")
                    thread_id = thread_id or thread.get("threadId")
                if not isinstance(thread_id, str):
                    raise _ProbeError("failed", "host-thread-unavailable")
                if copies:
                    rpc.call("skills/extraRoots/set", {"extraRoots": copies})
                listed = rpc.call(
                    "skills/list", {"cwds": [str(proven)], "forceReload": True}
                )
                found, errors = _parse_skills(listed, copies)
            else:
                rpc.call("negotiate_protocol", {"protocolVersion": 2}, key="type")
                commands = rpc.call("get_available_commands", {}, key="type")
                found = _omp_skill_names(commands)
                errors = 0
        finally:
            exit_code = rpc.close()
        return {
            "expected": expected,
            "found": found,
            "errors": errors,
            "exit": exit_code,
            "link_authorizations": outcomes,
        }
    finally:
        shutil.rmtree(holder, ignore_errors=True)



def _host_entry(
    host: Mapping[str, Any],
    *,
    probe: bool,
    authorizations: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    supported = host["platform"] in _SUPPORTED
    entry: dict[str, Any] = {
        "id": host["id"],
        "platform": host["platform"],
        "applicability": "supported" if supported else "unsupported",
        "disk": {"status": "not-applicable"},
        "runtime": {"status": "not-applicable"},
        "legacy": {"status": "not-applicable"},
    }
    if not supported:
        entry["status"] = "unsupported"
        entry["host"] = {"status": "not-applicable"}
        return entry
    config_paths = [host["config"]]
    if host["platform"] == "codex":
        config_paths.append(str(Path(host["config_home"]) / "hooks.json"))
    problems = []
    for path in config_paths:
        try:
            _regular_or_absent(path)
        except ContractError as error:
            problems.append({"path": path, "reason": error.code})
    if problems:
        entry["status"] = "blocked"
        entry["disk"] = {"status": "blocked", "problems": problems}
        entry["legacy"] = {"status": "unknown"}
        entry["host"] = {"status": "unverified"}
        return entry
    if not probe:
        entry["status"] = "unverified"
        entry["host"] = {"status": "unverified"}
        return entry
    try:
        evidence = _probe_selected_host(host, authorizations)
    except _ProbeError as error:
        load = {
            "status": error.kind,
            "reason": error.reason,
            "evidence_scope": _HOST_LOAD_EVIDENCE_SCOPE,
        }
        skills = {
            "status": error.kind,
            "reason": error.reason,
            "skills": [],
        }
        entry["status"] = "fail" if error.kind == "failed" else error.kind
        entry["host"] = {
            "status": "failed" if error.kind == "failed" else error.kind,
            "checks": {
                "binding": {"status": "not-applicable"},
                "protocol": {"status": error.kind, "reason": error.reason},
                "host_load": load,
                "skills": skills,
            },
            "live_reload": dict(_LIVE_RELOAD),
        }
        return entry
    except ContractError as error:
        entry["status"] = "fail"
        entry["host"] = {
            "status": "failed",
            "checks": {
                "binding": {"status": "not-applicable"},
                "protocol": {"status": "not-applicable"},
                "host_load": {
                    "status": "failed",
                    "reason": error.code,
                    "evidence_scope": _HOST_LOAD_EVIDENCE_SCOPE,
                },
                "skills": {"status": "failed", "reason": error.code, "skills": []},
            },
            "live_reload": dict(_LIVE_RELOAD),
        }
        return entry
    skills_ok = evidence["errors"] == 0 and evidence["found"] == evidence["expected"]
    protocol_ok = evidence["exit"] == 0
    skill_status: dict[str, Any] = {
        "status": "verified" if skills_ok else "failed",
        "skills": list(evidence["found"]),
    }
    if not skills_ok:
        skill_status["expected"] = list(evidence["expected"])
        skill_status["reason"] = "skills-evidence-mismatch"
    if evidence["link_authorizations"]:
        skill_status["link_authorizations"] = evidence["link_authorizations"]
    load_status = {
        "status": "verified" if protocol_ok and skills_ok else "failed",
        "evidence_scope": _HOST_LOAD_EVIDENCE_SCOPE,
        "exit": evidence["exit"],
    }
    if not protocol_ok:
        load_status["reason"] = "host-exit-nonzero"
    elif not skills_ok:
        load_status["reason"] = "skills-evidence-mismatch"
    failed = not protocol_ok or not skills_ok
    entry["status"] = "fail" if failed else "pass"
    entry["host"] = {
        "status": "failed" if failed else "verified",
        "checks": {
            "binding": {"status": "not-applicable"},
            "protocol": {"status": "verified" if protocol_ok else "failed"},
            "host_load": load_status,
            "skills": skill_status,
        },
        "live_reload": dict(_LIVE_RELOAD),
    }
    return entry


def verify_hosts(
    scope: Mapping[str, Any],
    *,
    package_root: Path | str | None = None,
    probe: bool = False,
    link_authorizations: Sequence[Mapping[str, Any]] | None = None,
    completed_targets: Sequence[str] = (),
) -> dict[str, Any]:
    """Selected-host protocol and Skills evidence. Never starts a removed server."""
    del package_root
    if link_authorizations and not probe:
        _fail("invalid-argument", "link authorizations are only meaningful for an explicit probe")
    authorizations = list(link_authorizations or [])
    result: dict[str, Any] = {"probe": bool(probe), "hosts": [], "shell_profiles": []}
    for host in _scope_hosts(scope, completed_targets=completed_targets):
        result["hosts"].append(
            _host_entry(host, probe=bool(probe), authorizations=authorizations)
        )
    for profile in _scope_shell_profiles(scope):
        try:
            absent = _regular_or_absent(profile["path"]) == "absent"
        except ContractError:
            absent = False
        result["shell_profiles"].append(
            {
                "path": profile["path"],
                "shell": profile["shell"],
                "applicability": "supported",
                "status": "unverified",
                "disk": {"status": "not-applicable"},
                "runtime": {"status": "not-applicable"},
                "host": {"status": "not-applicable"},
                "legacy": {"status": "absent" if absent else "unverified", "lines": []},
            }
        )
    return result
