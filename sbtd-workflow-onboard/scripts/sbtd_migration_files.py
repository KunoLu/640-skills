"""Safe filesystem primitives for the SBTD batch-migration runtime.

The migration planner/phase orchestrator owns manifest authorization and
operation attribution. This module owns the physical side: canonical absolute
paths, nofollow regular-file reads, real type detection, complete directory
state (every entry and empty directory included, no cache exclusions),
verified private storage, and compare-before-write commits.

Directory state follows the PRD wire format: the complete entry array
(every entry and empty directory, no cache exclusions), globally sorted by
relative POSIX path, with streamed file checksums and null directory
checksums; the directory digest is the SHA-256 of that array's canonical
JSON. Hashing and copying stream in chunks, so large binary attachments
are never read whole; only ``read_file`` materializes bytes for callers
that must parse content.

Honest limits, by design:

- Directory copies are entry-by-entry. A failed directory install or backup
  is reported as partial; multi-file atomicity is never claimed.
- Directory replacement happens only behind a caller-supplied backup that
  is complete, current and inside a verified private directory; a differing
  existing directory without such a backup is a conflict, never a silent
  delete of unrelated paths.
- Privacy uses real platform semantics: POSIX ownership and mode, with
  native ACL proof for bound Darwin cleanup, or in-process Win32 owner
  and DACL proof. A chmod is never treated as ACL evidence.
- Windows staging directories are created with a protected DACL. Other
  private directory creation assumes a trusted, single-controller parent.
- Callers take the original target backup (``backup_reference``) before
  ``install_reference`` changes anything, and keep manifest authorization.

Errors are sanitized ``ContractError`` failures: fixed rule text, never
rejected values or private path content.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import functools
import hashlib
import json
import os
import secrets
import stat
import sys
import tempfile
import types
from collections.abc import Callable, Iterator, Mapping
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn

from onboard_contracts import ContractError, canonical_json_bytes
import sbtd_retirement_permissions as _retirement_permissions
from sbtd_project import TaskDataError, open_regular_file

__all__ = [
    "RetainedObjectError",
    "assert_private_file",
    "backup_reference",
    "bind_replacement_backup",
    "directory_snapshot",
    "discard_withdrawn_directory",
    "install_reference",
    "preflight_posix_permissions",
    "preflight_windows_permissions",
    "read_file",
    "remove_reference",
    "rename_directory_exclusive",
    "rename_entry_exclusive",
    "replacement_custody_path",
    "require_custody_outside_checkout",
    "require_private_directory",
    "require_windows_replacement_custody",
    "restore_directory_reference",
    "save_document",
    "snapshot",
    "snapshot_with_mode",
    "withdraw_directory_reference",
    "write_file",
]

INSTALLER_WRITE_CONTRACT = 3

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CHUNK = 1024 * 1024
_STATE_KEYS = {"type", "checksum"}
_REFERENCE_KEYS = {"path", "state"}
_HEX_DIGITS = frozenset("0123456789abcdef")
_ABSENT = {"type": "absent", "checksum": None}
if TYPE_CHECKING:
    CreatedEntry = tuple[Path, str, str | None]

_DisposalGuard = Callable[[], contextlib.AbstractContextManager[Callable[[], None]]]
_NO_DISPOSAL_GUARD = contextlib.nullcontext()


class RetainedObjectError(ContractError):
    """A failed cutover retained an unexpected object, not a trusted backup."""

    _message = "a cutover needs explicit reconciliation of its recorded retained paths"

    def __init__(self, path: Path, *other_paths: Path) -> None:
        super().__init__(
            "foreign-content-conflict",
            self._message,
            exit_code=5,
        )
        self.retained_refs: list[dict[str, Any]] = []
        for retained in (path, *other_paths):
            try:
                state = snapshot(retained)
            except (ContractError, OSError, RuntimeError):
                state = None
            self.retained_refs.append({"path": str(retained), "state": state})


def _fail(code: str, message: str, *, exit_code: int = 2) -> NoReturn:
    raise ContractError(code, message, exit_code=exit_code)


# ---------------------------------------------------------------------------
# Canonical paths, type detection and safe reads
# ---------------------------------------------------------------------------


def _is_reparse(info: os.stat_result) -> bool:
    return bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _canonical(path: Path) -> Path:
    """Require a physical absolute path without resolving untrusted links."""
    candidate = Path(path)
    if not candidate.is_absolute() or ".." in candidate.parts:
        _fail("unsafe-path", "migration paths must be canonical and absolute")
    current = Path(candidate.anchor)
    for index, part in enumerate(candidate.parts[1:]):
        current = current / part
        info = _lstat(current)
        if info is None:
            continue
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
            _fail(
                "unsafe-path", "migration paths do not follow symbolic or reparse links"
            )
        if index < len(candidate.parts) - 2 and not stat.S_ISDIR(info.st_mode):
            _fail("unsafe-path", "a migration parent is not a directory")
    return candidate


def _lstat(path: Path) -> os.stat_result | None:
    """lstat where genuine absence is distinct from every real error."""
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        _fail("read-failed", "path cannot be inspected")


def _require_absent_cleanup_destination(path: Path) -> None:
    # Canonicalize parents, not the final component: even a dangling symlink
    # occupies this name. Never follow or record it as our write baseline.
    target = Path(path)
    if not target.is_absolute() or target.name in {"", ".."}:
        _fail("unsafe-path", "cleanup recovery requires an absolute destination")
    _canonical(target.parent)
    if _lstat(target) is not None:
        raise FileExistsError("the cleanup recovery destination is occupied")


def _read_regular(path: Path) -> bytes:
    """Nofollow regular-file read; only for callers that need the bytes."""
    try:
        with open_regular_file(path, "migration file") as handle:
            return handle.read()
    except TaskDataError:
        _fail("read-failed", "file cannot be read safely")


def _hash_stream(handle: Any) -> str:
    digest = hashlib.sha256()
    while chunk := handle.read(_CHUNK):
        digest.update(chunk)
    return digest.hexdigest()


def _hash_file(path: Path) -> str:
    """Streaming SHA-256 of one nofollow regular file."""
    try:
        with open_regular_file(path, "migration file") as handle:
            return _hash_stream(handle)
    except TaskDataError:
        _fail("read-failed", "file cannot be read safely")


def _entry_at(parent: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _require_same_observation(
    before: os.stat_result | None, after: os.stat_result | None, *, identity_only: bool = False
) -> None:
    if before is None and after is None:
        return
    if (
        before is None or after is None
        or not os.path.samestat(before, after)
        or not identity_only and (
            before.st_mode, before.st_uid, before.st_gid, before.st_nlink,
            before.st_size, before.st_mtime_ns, before.st_ctime_ns,
            getattr(before, "st_file_attributes", None),
        ) != (
            after.st_mode, after.st_uid, after.st_gid, after.st_nlink,
            after.st_size, after.st_mtime_ns, after.st_ctime_ns,
            getattr(after, "st_file_attributes", None),
        )
    ):
        _fail("state-conflict", "the resource changed during its read-only observation")


def _search_directory_flags() -> int:
    search = getattr(os, "O_SEARCH", None)
    if search is None:
        # Darwin's O_SEARCH is O_EXEC | O_DIRECTORY; Python may omit it.
        search = 0x40000000 if sys.platform == "darwin" else getattr(os, "O_PATH", os.O_RDONLY)
    return search | os.O_DIRECTORY | os.O_NOFOLLOW


@contextlib.contextmanager
def _open_observed_at(
    parent: int, name: str, info: os.stat_result, *, ancestor: bool = False
) -> Iterator[int]:
    directory = stat.S_ISDIR(info.st_mode)
    if not (directory or stat.S_ISREG(info.st_mode)):
        _fail("unsafe-path", "a historical resource contains a link or special entry")
    flags = _search_directory_flags() if ancestor else os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if directory:
        flags |= os.O_DIRECTORY
    fd = os.open(name, flags, dir_fd=parent)
    try:
        _require_same_observation(info, os.fstat(fd), identity_only=ancestor)
        yield fd
        _require_same_observation(info, os.fstat(fd), identity_only=ancestor)
        _require_same_observation(info, _entry_at(parent, name), identity_only=ancestor)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _open_windows_observed(
    path: Path, info: os.stat_result, *, read_bytes: bool,
) -> Iterator[tuple[int, int]]:
    if not info.st_ino:
        _fail("read-failed", "Windows object identity could not be observed")
    access = _retirement_permissions._READ_ATTRIBUTES
    if read_bytes:
        access |= _retirement_permissions._READ_DATA
    with _win32_open_entry(_canonical(path), access, directory=stat.S_ISDIR(info.st_mode)) as (handle, fd):
        opened = os.fstat(fd)
        _require_same_observation(info, opened, identity_only=True)
        if _is_reparse(opened) or stat.S_IFMT(opened.st_mode) != stat.S_IFMT(info.st_mode):
            _fail("state-conflict", "the Windows object changed before observation")
        # Windows st_ctime can report creation time instead of metadata changes.
        change_time = _retirement_permissions._basic_information(handle).ChangeTime
        if not change_time:
            _fail("read-failed", "Windows object change time could not be observed")
        yield fd, change_time
        if _retirement_permissions._basic_information(handle).ChangeTime != change_time:
            _fail("state-conflict", "the Windows object changed during observation")
        _require_same_observation(opened, os.fstat(fd))
        _require_same_observation(info, _lstat(_canonical(path)))


def _contained(path: Path, root: Path) -> bool:
    return path.is_relative_to(root)


def _bytes_checksum(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ---------------------------------------------------------------------------
# Complete directory state (one walk shared by both snapshot interfaces)
# ---------------------------------------------------------------------------


def _list_children(directory: Path | int) -> list[os.DirEntry]:
    try:
        with os.scandir(directory) as listing:
            children = list(listing)
    except OSError:
        _fail("read-failed", "directory entries cannot be listed")
    children.sort(key=lambda entry: os.fsencode(entry.name))
    return children


def _scan_into(
    directory: Path | int,
    prefix: str,
    entries: list[dict[str, Any]] | None,
    observed: dict[str, tuple[os.stat_result, int | None]] | None = None,
    member: Callable[[int, str, os.stat_result], None] | None = None,
) -> None:
    for child in _list_children(directory):
        name = child.name
        relative = name if not prefix else f"{prefix}/{name}"
        try:
            if isinstance(directory, int):
                info = _entry_at(directory, name)
            elif observed is not None:
                # DirEntry.stat on Windows does not provide fresh file IDs.
                info = _lstat(Path(child.path))
            else:
                info = child.stat(follow_symlinks=False)
        except OSError:
            _fail("read-failed", "directory entry cannot be inspected")
        if info is None:
            _fail("state-conflict", "directory entry disappeared during observation")
        if _is_reparse(info) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            _fail("unsafe-path", "directory contains a link or special entry")
        change_time = checksum = None
        if observed is not None and not isinstance(directory, int):
            hash_bytes = entries is not None and stat.S_ISREG(info.st_mode)
            with _open_windows_observed(Path(child.path), info, read_bytes=hash_bytes) as (fd, change_time):
                if hash_bytes:
                    with os.fdopen(fd, "rb", closefd=False) as handle:
                        checksum = _hash_stream(handle)
        if observed is not None:
            if entries is None:
                previous = observed.pop(relative, None)
                if previous is None or previous[1] != change_time:
                    _fail("state-conflict", "directory entries changed during observation")
                _require_same_observation(previous[0], info)
            else:
                observed[relative] = info, change_time
        if stat.S_ISDIR(info.st_mode):
            if entries is not None:
                entries.append({"path": relative, "type": "directory", "checksum": None})
            if isinstance(directory, int):
                with _open_observed_at(directory, name, info) as fd:
                    if member is not None and entries is not None:
                        member(fd, relative, info)
                    _scan_into(fd, relative, entries, observed, member)
            else:
                _scan_into(Path(child.path), relative, entries, observed)
        else:
            if entries is None:
                continue
            if isinstance(directory, int):
                with _open_observed_at(directory, name, info) as fd:
                    if member is not None:
                        member(fd, relative, info)
                    with os.fdopen(fd, "rb", closefd=False) as handle:
                        checksum = _hash_stream(handle)
            elif observed is None:
                checksum = _hash_file(Path(child.path))
            assert checksum is not None
            entries.append(
                {
                    "path": relative,
                    "type": "file",
                    "checksum": checksum,
                }
            )


def _recheck_directory_members(
    root: Path | int, observed: dict[str, tuple[os.stat_result, int | None]],
    *, preserve_observations: bool = True,
) -> None:
    try:
        # Compare every named observation without re-reading approved bytes.
        pending = observed.copy() if preserve_observations else observed
        _scan_into(root, "", None, pending)
        if pending:
            _fail("state-conflict", "directory entries changed during observation")
    except RecursionError:
        _fail("unsafe-path", "directory tree is deeper than the traversal limit")


def _scan_directory(
    root: Path | int, *, recheck_windows: bool = False,
    member: Callable[[int, str, os.stat_result], None] | None = None,
    observations: dict[str, tuple[os.stat_result, int | None]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """One walk producing the PRD flat wire digest and every canonical entry.

    The directory checksum is the SHA-256 of the canonical JSON of the
    complete entry array, globally sorted by relative POSIX path. Directory
    entries carry a null checksum; file entries carry the streamed content
    digest. Every entry and empty directory is included, nothing is
    excluded and there is no cross-call cache.
    """
    entries: list[dict[str, Any]] = []
    try:
        observed = observations
        if observed is None and (isinstance(root, int) or recheck_windows):
            observed = {}
        _scan_into(root, "", entries, observed, member)
        if observed is not None:
            _recheck_directory_members(root, observed, preserve_observations=observations is not None)
    except RecursionError:
        _fail("unsafe-path", "directory tree is deeper than the traversal limit")
    entries.sort(key=lambda entry: entry["path"])
    checksum = hashlib.sha256(canonical_json_bytes(entries)).hexdigest()
    return checksum, entries


# ---------------------------------------------------------------------------
# Contract state validation
# ---------------------------------------------------------------------------


def _expect_state(value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail("invalid-argument", "state must be a mapping with type and checksum")
    if set(value) - _STATE_KEYS or not _STATE_KEYS.issubset(value):
        _fail("invalid-argument", "state must carry exactly type and checksum")
    kind = value["type"]
    checksum = value["checksum"]
    if kind not in ("absent", "file", "directory"):
        _fail("invalid-argument", "state type is not absent, file or directory")
    if kind == "absent":
        if checksum is not None:
            _fail("invalid-argument", "absent state cannot carry a checksum")
    elif not (
        isinstance(checksum, str)
        and len(checksum) == 64
        and _HEX_DIGITS.issuperset(checksum)
    ):
        _fail("invalid-argument", "state checksum is not a lowercase SHA-256 digest")
    return {"type": kind, "checksum": checksum}


def _reference(source_ref: object) -> tuple[Path, dict[str, Any]]:
    if not isinstance(source_ref, Mapping):
        _fail("invalid-argument", "reference must be a mapping with path and state")
    if set(source_ref) - _REFERENCE_KEYS or not _REFERENCE_KEYS.issubset(source_ref):
        _fail("invalid-argument", "reference must carry exactly path and state")
    path = source_ref["path"]
    if not isinstance(path, str) or not path:
        _fail("invalid-argument", "reference path must be a non-empty string")
    state = _expect_state(source_ref["state"])
    if state["type"] == "absent":
        _fail("invalid-argument", "reference state must describe a present object")
    return Path(path), state


# ---------------------------------------------------------------------------
# Public read interfaces
# ---------------------------------------------------------------------------


def snapshot(path: Path) -> dict[str, Any]:
    """Contract state for one path: absent, file or directory.

    Genuine absence returns the absent state; inspection errors raise. Links
    and special files are never reported as absent. The directory branch
    reuses the same complete walk as ``directory_snapshot``; file hashing
    streams, so large binaries are never read whole.
    """
    target = _canonical(path)
    info = _lstat(target)
    if info is None:
        return dict(_ABSENT)
    if stat.S_ISREG(info.st_mode):
        return {"type": "file", "checksum": _hash_file(target)}
    if stat.S_ISDIR(info.st_mode):
        checksum, _ = _scan_directory(target)
        return {"type": "directory", "checksum": checksum}
    _fail("unsafe-path", "path is a link or special file, not absent")


def _observation_read_failed(
    error: OSError | ContractError, *, unsafe_directory_contents: bool = False,
) -> bool:
    if isinstance(error, ContractError):
        # An unsupported descendant need not erase stable root metadata.
        return error.code == "read-failed" or (
            unsafe_directory_contents and error.code in {"unsafe-path", "malformed-unicode"}
        )
    return error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)


def snapshot_with_mode(
    path: Path, *, mode_only_for: str | None = None, expected_type: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Observe contract bytes and POSIX mode of the same no-follow object.

    If requested, an object of the specified type may return only its
    independently rechecked mode when its contents cannot be observed safely.
    A stable, different type whose content could not be read returns
    ``(None, None)`` only when the caller supplies ``expected_type``.
    """
    target = _canonical(path)
    if os.name != "posix":
        info = _lstat(target)
        if info is None:
            _require_same_observation(None, _lstat(_canonical(target)))
            return dict(_ABSENT), None
        if stat.S_ISDIR(info.st_mode):
            kind = "directory"
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            kind = "file"
        else:
            _fail("unsafe-path", "a historical resource has an unsafe or ambiguous identity")
        type_drift = expected_type is not None and kind != expected_type
        try:
            with _open_windows_observed(target, info, read_bytes=kind == "file") as (fd, _):
                if kind == "directory":
                    try:
                        checksum, _ = _scan_directory(target, recheck_windows=True)
                    except ContractError as error:
                        if error.code != "state-conflict" or not type_drift:
                            raise
                        return None, None  # The opened root is still rechecked.
                else:
                    with os.fdopen(fd, "rb", closefd=False) as handle:
                        checksum = _hash_stream(handle)
        except (OSError, ContractError) as error:
            if not info.st_ino or not type_drift or not _observation_read_failed(
                error, unsafe_directory_contents=kind == "directory",
            ):
                raise
            _require_same_observation(info, _lstat(_canonical(target)))
            return None, None
        return {"type": kind, "checksum": checksum}, None  # Windows st_mode cannot prove a DACL.
    with contextlib.ExitStack() as stack:
        parent = os.open(target.anchor, _search_directory_flags())
        stack.callback(os.close, parent)
        for name in target.parts[1:-1]:
            info = _entry_at(parent, name)
            if info is None:
                _require_same_observation(None, _entry_at(parent, name))
                return dict(_ABSENT), None
            if not stat.S_ISDIR(info.st_mode):
                _fail("unsafe-path", "a historical resource parent is not a real directory")
            parent = stack.enter_context(_open_observed_at(parent, name, info, ancestor=True))
        info = _entry_at(parent, target.name)
        if info is None:
            _require_same_observation(None, _entry_at(parent, target.name))
            return dict(_ABSENT), None
        if stat.S_ISDIR(info.st_mode):
            kind = "directory"
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            kind = "file"
        else:
            _fail("unsafe-path", "a historical resource has an unsafe or ambiguous identity")
        mode = f"{stat.S_IMODE(info.st_mode):04o}"
        type_drift = expected_type is not None and kind != expected_type
        try:
            with _open_observed_at(parent, target.name, info) as fd:
                if kind == "directory":
                    try:
                        checksum, _ = _scan_directory(fd)
                    except ContractError as error:
                        if error.code != "state-conflict" or not (type_drift or kind == mode_only_for):
                            raise
                        # Exiting normally rechecks the opened root independently of the children.
                        return None, None if type_drift else mode
                else:
                    with os.fdopen(fd, "rb", closefd=False) as handle:
                        checksum = _hash_stream(handle)
        except (OSError, ContractError) as error:
            if not (type_drift or kind == mode_only_for) or not _observation_read_failed(
                error, unsafe_directory_contents=kind == "directory",
            ):
                raise
            _require_same_observation(info, _entry_at(parent, target.name))
            if type_drift:
                return None, None
            return None, mode
        return {"type": kind, "checksum": checksum}, mode


def directory_snapshot(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Directory state plus the exact canonical entries behind its digest.

    Each entry is ``{"path", "type", "checksum"}`` where ``path`` is a POSIX
    path relative to the directory root (join it with the root for safe
    reads), ``type`` is file or directory, and ``checksum`` is the streamed
    file content digest or null for directories. Entries are globally
    sorted by path, include empty directories and exclude nothing; the root
    checksum is the SHA-256 of their canonical JSON. Genuine absence
    returns the absent state and no entries; links, special entries and
    file targets raise.
    """
    target = _canonical(path)
    info = _lstat(target)
    if info is None:
        return dict(_ABSENT), []
    if stat.S_ISREG(info.st_mode):
        _fail("invalid-argument", "directory_snapshot target is a file")
    if not stat.S_ISDIR(info.st_mode):
        _fail("unsafe-path", "directory_snapshot target is a link or special file")
    checksum, entries = _scan_directory(target)
    return {"type": "directory", "checksum": checksum}, entries


def read_file(
    path: Path, expected: Mapping[str, Any] | None = None, *, darwin_private_root: Path | None = None,
) -> bytes:
    """Read a safe regular file, optionally binding its bytes and Darwin privacy."""
    if darwin_private_root is None or sys.platform != "darwin":
        content = _read_regular(_canonical(path))
    else:
        with _open_private_darwin_file(path, darwin_private_root) as handle:
            content = handle.read()
    if expected is not None:
        reference = _expect_state(expected)
        if reference["type"] != "file":
            _fail("invalid-argument", "expected state must describe a file")
        if reference["checksum"] != _bytes_checksum(content):
            _fail("state-conflict", "file content differs from its expected state")
    return content


def _bind_windows_reference(path: Path, expected: Mapping[str, Any]) -> Callable[[], None]:
    """Verify retained Windows bytes once, then recheck names and native stamps."""
    target, state = _canonical(path), _expect_state(expected)
    info = _lstat(target)
    if info is None:
        if state != _ABSENT:
            _fail("state-conflict", "a retained Windows resource is unavailable")

        def recheck_absence() -> None:
            _require_same_observation(None, _lstat(_canonical(target)))

        return recheck_absence
    directory = stat.S_ISDIR(info.st_mode)
    if state["type"] != ("directory" if directory else "file") or not (directory or stat.S_ISREG(info.st_mode)):
        _fail("state-conflict", "a retained Windows resource has a different type")
    observations = {} if directory else None
    with _open_windows_observed(target, info, read_bytes=not directory) as (fd, stamp):
        if directory:
            checksum, _ = _scan_directory(target, observations=observations)
        else:
            with os.fdopen(fd, "rb", closefd=False) as stream:
                checksum = _hash_stream(stream)
        if checksum != state["checksum"]:
            _fail("state-conflict", "a retained Windows resource differs from its expected bytes")

    def recheck() -> None:
        with _open_windows_observed(target, info, read_bytes=False) as (_, current_stamp):
            if current_stamp != stamp:
                _fail("state-conflict", "a retained Windows resource changed after validation")
            if observations is not None:
                _recheck_directory_members(target, observations)

    return recheck


# ---------------------------------------------------------------------------
# Private storage and scopes
# ---------------------------------------------------------------------------


# Windows privacy proof, in process through the Win32 security API. The
# directory is opened without following reparse points, bound to the
# object the path names at check time, and its security descriptor read
# from that handle. Nothing is cached between calls.
_TRUSTED_SID_STRINGS = ("S-1-5-18", "S-1-5-32-544")  # SYSTEM, Administrators
_READ_CONTROL = 0x00020000
_WRITE_DAC = 0x00040000
_WRITE_OWNER = 0x00080000
_WRITE_ATTRIBUTES = 0x00000100
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_ALL = 0x00000007
_CREATE_NEW = 1
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_DACL_PROTECTED = 0x1000
_ACL_REVISION = 2
_ACL_SIZE_INFORMATION_CLASS = 2
_ACCESS_ALLOWED_ACE_TYPE = 0
_OBJECT_AND_CONTAINER_INHERIT = 0x01 | 0x02
_FILE_ALL_ACCESS = 0x001F01FF


@functools.cache
def _win32() -> Any:
    """Typed Win32 bindings; only built on Windows, never on other hosts."""
    import msvcrt
    from ctypes import wintypes as w

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    void = ctypes.c_void_p
    out = ctypes.POINTER(ctypes.c_void_p)

    def bind(library: Any, name: str, restype: Any, *argtypes: Any) -> Any:
        function = getattr(library, name)
        function.restype = restype
        function.argtypes = argtypes
        return function

    class AceHeader(ctypes.Structure):
        _fields_ = [
            ("AceType", ctypes.c_ubyte),
            ("AceFlags", ctypes.c_ubyte),
            ("AceSize", w.WORD),
        ]

    class AclSizeInformation(ctypes.Structure):
        _fields_ = [
            ("AceCount", w.DWORD),
            ("AclBytesInUse", w.DWORD),
            ("AclBytesFree", w.DWORD),
        ]

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", void), ("inherit_handle", w.BOOL)]

    return types.SimpleNamespace(
        msvcrt=msvcrt,
        AceHeader=AceHeader,
        AclSizeInformation=AclSizeInformation,
        SecurityAttributes=SecurityAttributes,
        CreateDirectoryW=bind(kernel32, "CreateDirectoryW", w.BOOL, w.LPCWSTR, void),
        CreateFileW=bind(
            kernel32,
            "CreateFileW",
            w.HANDLE,
            w.LPCWSTR,
            w.DWORD,
            w.DWORD,
            void,
            w.DWORD,
            w.DWORD,
            w.HANDLE,
        ),
        CloseHandle=bind(kernel32, "CloseHandle", w.BOOL, w.HANDLE),
        LocalFree=bind(kernel32, "LocalFree", void, void),
        GetSecurityInfo=bind(
            advapi32,
            "GetSecurityInfo",
            w.DWORD,
            w.HANDLE,
            ctypes.c_int,
            w.DWORD,
            out,
            out,
            out,
            out,
            out,
        ),
        GetSecurityDescriptorControl=bind(
            advapi32, "GetSecurityDescriptorControl", w.BOOL, void,
            ctypes.POINTER(ctypes.c_ushort), w.LPDWORD,
        ),
        SetSecurityInfo=bind(
            advapi32,
            "SetSecurityInfo",
            w.DWORD,
            w.HANDLE,
            ctypes.c_int,
            w.DWORD,
            void,
            void,
            void,
            void,
        ),
        ConvertStringSidToSidW=bind(
            advapi32, "ConvertStringSidToSidW", w.BOOL, w.LPCWSTR, out
        ),
        IsValidSid=bind(advapi32, "IsValidSid", w.BOOL, void),
        EqualSid=bind(advapi32, "EqualSid", w.BOOL, void, void),
        GetLengthSid=bind(advapi32, "GetLengthSid", w.DWORD, void),
        IsValidAcl=bind(advapi32, "IsValidAcl", w.BOOL, void),
        GetAclInformation=bind(
            advapi32, "GetAclInformation", w.BOOL, void, void, w.DWORD, ctypes.c_int
        ),
        GetAce=bind(advapi32, "GetAce", w.BOOL, void, w.DWORD, out),
        InitializeAcl=bind(advapi32, "InitializeAcl", w.BOOL, void, w.DWORD, w.DWORD),
        AddAccessAllowedAceEx=bind(
            advapi32,
            "AddAccessAllowedAceEx",
            w.BOOL,
            void,
            w.DWORD,
            w.DWORD,
            w.DWORD,
            void,
        ),
    )


_WIN32_FAILURES = (OSError, ValueError, TypeError, ctypes.ArgumentError)


def _win32_check(succeeded: Any) -> None:
    if not succeeded:
        raise OSError("windows security call failed")


@contextlib.contextmanager
def _win32_open_entry(path: Path, access: int, *, directory: bool) -> Iterator[tuple[int, int]]:
    api = _win32()
    flags = _FILE_FLAG_OPEN_REPARSE_POINT | (_FILE_FLAG_BACKUP_SEMANTICS if directory else 0)
    handle = api.CreateFileW(
        str(path),
        access,
        _FILE_SHARE_ALL,
        None,
        _OPEN_EXISTING,
        flags,
        None,
    )
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError()
    try:
        descriptor = api.msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        api.CloseHandle(handle)
        raise
    try:
        yield handle, descriptor
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def _win32_directory(path: Path, access: int) -> Iterator[int]:
    """Handle to exactly the real directory ``path`` names right now."""
    expected = os.lstat(path)
    with _win32_open_entry(path, access, directory=True) as (handle, descriptor):
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(opened.st_mode)
            or getattr(opened, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
            or not os.path.samestat(opened, expected)
        ):
            raise OSError("opened object is not the named real directory")
        yield handle


@contextlib.contextmanager
def _win32_well_known_sids() -> Iterator[list[Any]]:
    api = _win32()
    sids: list[Any] = []
    try:
        for text in _TRUSTED_SID_STRINGS:
            sid = ctypes.c_void_p()
            _win32_check(api.ConvertStringSidToSidW(text, ctypes.byref(sid)))
            sids.append(sid)
        yield sids
    finally:
        for sid in sids:
            api.LocalFree(sid)


def _win32_acl_private(
    handle: int, me: Any, trusted: list[Any], *, protected: bool = False, owner_full_control: bool = False,
) -> bool:
    api = _win32()
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    status = api.GetSecurityInfo(
        handle,
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    try:
        if status != 0:
            return False
        if protected or owner_full_control:
            control, revision = ctypes.c_ushort(), ctypes.c_ulong()
            if not (
                api.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision))
                and control.value & _DACL_PROTECTED
            ):
                return False
        if not owner.value or not api.IsValidSid(owner) or not api.EqualSid(owner, me):
            return False
        # A NULL DACL grants everyone everything.
        if not dacl.value or not api.IsValidAcl(dacl):
            return False
        size = api.AclSizeInformation()
        _win32_check(
            api.GetAclInformation(
                dacl,
                ctypes.byref(size),
                ctypes.sizeof(size),
                _ACL_SIZE_INFORMATION_CLASS,
            )
        )
        if owner_full_control and size.AceCount != 1:
            return False
        for index in range(size.AceCount):
            ace = ctypes.c_void_p()
            _win32_check(api.GetAce(dacl, index, ctypes.byref(ace)))
            header = api.AceHeader.from_address(ace.value)
            if header.AceType != _ACCESS_ALLOWED_ACE_TYPE:
                return False
            # ACCESS_ALLOWED_ACE: header, access mask, then the SID.
            mask = ace.value + ctypes.sizeof(header)
            sid = ctypes.c_void_p(mask + 4)
            if not api.IsValidSid(sid):
                return False
            if owner_full_control:
                return (
                    header.AceFlags == 0
                    and ctypes.c_uint32.from_address(mask).value == _FILE_ALL_ACCESS
                    and bool(api.EqualSid(sid, me))
                )
            if not any(api.EqualSid(sid, candidate) for candidate in (me, *trusted)):
                return False
        return True
    finally:
        if descriptor.value:
            api.LocalFree(descriptor)


def _private_windows_file_acl_proven(handle: int) -> bool:
    try:
        with _retirement_permissions._current_user_sid() as me, _win32_well_known_sids() as trusted:
            return _win32_acl_private(handle, me, trusted)
    except (ContractError,) + _WIN32_FAILURES:
        return False


@contextlib.contextmanager
def _open_private_windows_file(
    path: Path, access: int = 0, *, share: int = _FILE_SHARE_ALL,
) -> Iterator[tuple[int, int]]:
    """Prove file privacy on the handle used for reads or guarded withdrawal."""
    target = _canonical(path)
    proven = False
    try:
        with _retirement_permissions._file(target, access, share=share) as (handle, fd):
            proven = _private_windows_file_acl_proven(handle)
            if proven:
                yield handle, fd
                return
    except (ContractError,) + _WIN32_FAILURES:
        if proven:
            raise
    _fail("privacy-unproven", "Windows evidence file access is not proven private")


def assert_private_file(path: Path) -> None:
    """Prove private Windows evidence on the file itself, not only its parent."""
    with _open_private_windows_file(path):
        pass


@contextlib.contextmanager
def _hold_private_windows_evidence(
    vault: Path, paths: tuple[Path, ...], *, publishing_receipt: bool = False,
    protected_files: bool = False,
) -> Iterator[Callable[[], None]]:
    """Bind private evidence names and native metadata through a guarded operation."""
    vault = _canonical(vault)
    if any(path == vault or not path.is_relative_to(vault) for path in paths):
        _fail("scope-violation", "Windows evidence must be inside its private vault")
    parents = dict.fromkeys(
        parent for path in paths for parent in reversed(path.parents) if parent.is_relative_to(vault)
    )
    native = _retirement_permissions
    with contextlib.ExitStack() as held:
        user = held.enter_context(native._current_user_sid())
        trusted = held.enter_context(_win32_well_known_sids())
        observations = []

        def private(handle: int, directory: bool) -> bool:
            if protected_files and not directory:
                return _win32_acl_private(handle, user, [], owner_full_control=True)
            return _win32_acl_private(handle, user, trusted)

        for path in chain(parents, paths):
            directory = path in parents
            named = _canonical(path)
            # Publishing a new sibling needs FILE_ADD_FILE on the vault. Keep the
            # vault name pinned; evidence files and all other parents stay read-shared only.
            share = _FILE_SHARE_READ
            if publishing_receipt and path == vault:
                share |= _FILE_SHARE_WRITE
            if protected_files and directory:
                # Pin a known directory name without enumerating it or reading extended attributes.
                entry = native._file(named, native._FILE_TRAVERSE, share=share, directory=True, read_ea=False)
            else:
                entry = native._file(named, native._READ_DATA, share=share, directory=directory)
            handle, fd = held.enter_context(entry)
            info = os.fstat(fd)
            _require_same_observation(info, _lstat(named), identity_only=True)
            stamp = native._basic_information(handle).ChangeTime
            if not stamp or not private(handle, directory):
                _fail("privacy-unproven", "Windows evidence access is not proven private")
            observations.append((named, handle, info, stamp))

        def recheck() -> None:
            for path, handle, info, _ in observations:
                if not private(handle, path in parents):
                    _fail("privacy-unproven", "Windows evidence access is no longer proven private")
                _require_same_observation(info, _lstat(_canonical(path)), identity_only=True)
            # Sharing denies data writes and deletion, not metadata changes.
            for _, handle, _, stamp in observations:
                if native._basic_information(handle).ChangeTime != stamp:
                    _fail("state-conflict", "Windows evidence metadata changed during validation")

        yield recheck


class _RetainedWindowsJournalError(RetainedObjectError):
    _message = "preserve the private Windows journal's .original sibling and reconcile it with any live checkpoint before retrying"


def _require_empty_windows_original_slot(target: Path) -> Path:
    # A crash can leave the original here even when the journal name is absent.
    held = target.with_name(target.name + ".original")
    if _lstat(held) is not None:
        raise _RetainedWindowsJournalError(held)
    return held


def _read_private_windows_file(path: Path) -> bytes | None:
    present = _lstat(_canonical(path)) is not None
    _require_empty_windows_original_slot(path)
    if not present:
        return None
    try:
        with (
            _open_private_windows_file(path, _retirement_permissions._READ_DATA, share=_FILE_SHARE_READ) as (_, fd),
            os.fdopen(fd, "rb", closefd=False) as stream,
        ):
            _require_empty_windows_original_slot(path)
            return stream.read()
    except OSError:
        _fail("read-failed", "Windows evidence file cannot be read safely")


def _windows_acl_proven(path: Path) -> bool:
    """True only when the directory's own ACL proves a trusted private scope.

    The owner must be the current user and every ACE an allow for the
    current user, SYSTEM or Administrators. Any other ACE type, a NULL
    DACL, or anything unreadable fails closed.
    """
    try:
        with (
            _win32_directory(path, _READ_CONTROL) as handle,
            _retirement_permissions._current_user_sid() as me,
            _win32_well_known_sids() as trusted,
        ):
            return _win32_acl_private(handle, me, trusted)
    except _WIN32_FAILURES:
        return False


@contextlib.contextmanager
def _windows_private_creation(*, inheritable: bool = True) -> Iterator[tuple[Any, Any]]:
    """Supply an explicit owner and protected DACL at native creation."""
    api, permissions = _win32(), _retirement_permissions
    with permissions._current_user_sid() as user:
        sid = ctypes.string_at(user, api.GetLengthSid(user))
        size = permissions._ACL.size + 8 + len(sid)
        acl = ctypes.create_string_buffer(size)
        _win32_check(api.InitializeAcl(acl, size, _ACL_REVISION))
        _win32_check(api.AddAccessAllowedAceEx(
            acl, _ACL_REVISION, _OBJECT_AND_CONTAINER_INHERIT if inheritable else 0, _FILE_ALL_ACCESS, user,
        ))
        # Leave the primary group to the kernel; it does not grant access.
        control = permissions._SELF_RELATIVE | permissions._DACL_PRESENT | _DACL_PROTECTED
        header_size = permissions._SD.size
        header = permissions._SD.pack(1, 0, control, header_size, 0, 0, header_size + len(sid))
        descriptor = ctypes.create_string_buffer(header + sid + acl.raw)
        attributes = api.SecurityAttributes(ctypes.sizeof(api.SecurityAttributes), ctypes.addressof(descriptor), 0)
        yield attributes, user


@contextlib.contextmanager
def _create_private_windows_file(path: Path) -> Iterator[tuple[int, int]]:
    """Create without overwrite and prove privacy on the same handle used for bytes."""
    api, permissions = _win32(), _retirement_permissions
    access = _READ_CONTROL | permissions._DELETE | permissions._READ_DATA | permissions._GENERIC_WRITE
    retained = False
    try:
        with _windows_private_creation(inheritable=False) as (attributes, user):
            handle = api.CreateFileW(
                permissions._native_path(_canonical(path)), access, 0,
                ctypes.byref(attributes), _CREATE_NEW, _FILE_FLAG_OPEN_REPARSE_POINT, None,
            )
            if handle in (None, permissions._INVALID_HANDLE):
                if ctypes.get_last_error() in {80, 183}:
                    raise FileExistsError("the private Windows file name is occupied")
                _fail("privacy-unproven", "a protected Windows file could not be created")
            fd = None
            try:
                try:
                    if not _win32_acl_private(handle, user, [], protected=True):
                        _fail("privacy-unproven", "the new Windows file is not proven private")
                    fd = api.msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
                except _WIN32_FAILURES:
                    _fail("privacy-unproven", "the new Windows file could not be verified safely")
                yield handle, fd
            except BaseException:
                try:
                    readonly = fd is not None and not os.fstat(fd).st_mode & stat.S_IWUSR
                    permissions._delete_handle(handle, read_only=readonly)
                except OSError:
                    retained = True
                raise
            finally:
                if fd is None:
                    api.CloseHandle(handle)
                else:
                    os.close(fd)
    finally:
        if retained:
            raise RetainedObjectError(path) from None


def _windows_create_private_directory(path: Path, attributes: Any) -> None:
    if not _win32().CreateDirectoryW(_retirement_permissions._native_path(path), ctypes.byref(attributes)):
        if ctypes.get_last_error() in {80, 183}:
            raise FileExistsError("the private Windows directory name is occupied")
        _fail("privacy-unproven", "a protected Windows directory could not be created")


def _windows_make_private(path: Path) -> bool:
    """Own a directory this run just created and give it a protected DACL.

    The DACL holds a single inheritable FullControl allow for the current
    user and inherits nothing from the parent.
    """
    try:
        with (
            _win32_directory(path, _READ_CONTROL | _WRITE_DAC | _WRITE_OWNER) as handle,
            _retirement_permissions._current_user_sid() as me,
        ):
            api = _win32()
            # ACL header + ACCESS_ALLOWED_ACE (its SidStart overlaps the SID).
            size = (8 + 8 + api.GetLengthSid(me) + 3) & ~3
            acl = ctypes.create_string_buffer(size)
            _win32_check(api.InitializeAcl(acl, size, _ACL_REVISION))
            _win32_check(
                api.AddAccessAllowedAceEx(
                    acl,
                    _ACL_REVISION,
                    _OBJECT_AND_CONTAINER_INHERIT,
                    _FILE_ALL_ACCESS,
                    me,
                )
            )
            status = api.SetSecurityInfo(
                handle,
                _SE_FILE_OBJECT,
                _OWNER_SECURITY_INFORMATION
                | _DACL_SECURITY_INFORMATION
                | _PROTECTED_DACL_SECURITY_INFORMATION,
                me,
                None,
                acl,
                None,
            )
            return status == 0
    except _WIN32_FAILURES:
        return False


def require_private_directory(path: Path, *, create: bool = False, darwin_acl: bool = False) -> Path:
    """Verified private directory, or explicit creation and privatization of one.

    The path itself must always be a real directory, never a link. POSIX
    proof uses current-user ownership plus mode bits with no group/other
    access, plus native ACL absence on Darwin when ``darwin_acl`` is set.
    Windows proof reads the directory's security descriptor through a handle
    bound to that directory (``_windows_acl_proven``): the owner must
    be the current user and every ACE an allow for the current user,
    SYSTEM or Administrators; anything unreadable or unknown fails closed.
    ACLs are only ever set on a directory this call created itself, never
    on pre-existing paths. Other platforms fail closed; a chmod is never
    treated as ACL evidence.
    """
    target = _canonical(path)
    info = _lstat(target)
    created = False
    if info is None:
        if not create:
            _fail("privacy-unproven", "private directory does not exist")
        try:
            os.mkdir(target, 0o700)
        except FileExistsError:
            pass
        except OSError:
            _fail("write-failed", "private directory cannot be created")
        else:
            created = True
        info = _lstat(target)
        if info is None:
            _fail("write-failed", "private directory cannot be created")
    if not stat.S_ISDIR(info.st_mode):
        _fail("privacy-unproven", "private path is not a real directory")
    if os.name == "posix":
        if stat.S_IMODE(info.st_mode) & 0o077:
            _fail("privacy-unproven", "private directory grants group or other access")
        if info.st_uid != os.geteuid():
            _fail(
                "privacy-unproven", "private directory is not owned by the current user"
            )
        if darwin_acl and sys.platform == "darwin":
            try:
                fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    _require_same_observation(info, os.fstat(fd))
                    _require_darwin_acl_absent(fd)
                    _require_same_observation(info, _lstat(_canonical(target)))
                finally:
                    os.close(fd)
            except OSError:
                _fail("privacy-unproven", "a private Darwin directory could not be opened for ACL proof")
    elif os.name == "nt":
        if created and not _windows_make_private(target):
            _fail("write-failed", "new private directory could not be privatized")
        if not _windows_acl_proven(target):
            _fail(
                "privacy-unproven",
                "private directory access control cannot be proven private",
            )
    else:
        _fail(
            "privacy-unproven",
            "private directory privacy cannot be proven on this platform",
        )
    return target


def _prove_private_darwin_directory(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        _fail("privacy-unproven", "a Darwin vault directory needs private ownership and mode")
    _require_darwin_acl_absent(fd)
    return info


class _HeldDarwinPath(NamedTuple):
    path: Path
    fd: int
    recheck: Callable[[], None]


@contextlib.contextmanager
def _open_private_darwin_directory(
    directory: Path, private_root: Path | _HeldDarwinPath, *, stored_members: bool = False,
) -> Iterator[tuple[int, Callable[[], None]]]:
    """Hold the nofollow chain from the exact vault to the operation's parent."""
    if isinstance(private_root, _HeldDarwinPath):
        held, root = private_root, private_root.path
    else:
        held, root = None, _canonical(private_root)
    if not directory.is_relative_to(root) or ".." in directory.parts:
        _fail("scope-violation", "the private directory must be inside its Darwin vault")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with contextlib.ExitStack() as stack:
        chain: list[tuple[Path | str, int | None, int]] = []

        def open_directory(name: Path | str, parent: int | None) -> int:
            try:
                fd = os.open(name, flags, dir_fd=parent)
            except OSError:
                _fail("privacy-unproven", "a Darwin vault directory could not be opened safely")
            stack.callback(os.close, fd)
            chain.append((name, parent, fd))
            return fd

        fd = held.fd if held is not None else open_directory(root, None)
        for name in directory.relative_to(root).parts:
            fd = open_directory(name, fd)

        def observe(member: int) -> os.stat_result:
            if not stored_members:
                return _prove_private_darwin_directory(member)
            info = os.fstat(member)
            _prove_private_darwin_member(member, info)
            return info

        def recheck() -> None:
            try:
                observations = [observe(member) for _, _, member in chain]
                for (name, parent, _), info in zip(chain, observations):
                    _require_same_observation(info, os.stat(name, dir_fd=parent, follow_symlinks=False))
                if held is not None:
                    held.recheck()
            except OSError:
                _fail("privacy-unproven", "the Darwin vault directory chain could not be rechecked")

        recheck()
        yield fd, recheck


@contextlib.contextmanager
def _hold_private_darwin_directory(
    directory: Path, identity: os.stat_result, private_root: Path | _HeldDarwinPath,
) -> Iterator[_HeldDarwinPath]:
    with _open_private_darwin_directory(directory, private_root) as (fd, recheck):
        _require_same_observation(identity, os.fstat(fd), identity_only=True)
        yield _HeldDarwinPath(directory, fd, recheck)


def _require_private_darwin_parents(path: Path, private_root: Path) -> None:
    with _open_private_darwin_directory(path.parent, private_root):
        pass


def _mkdir_private_darwin(
    path: Path, private_root: Path | _HeldDarwinPath, *, exist_ok: bool = False,
) -> os.stat_result:
    with _open_private_darwin_directory(path.parent, private_root) as (parent, recheck):
        try:
            os.mkdir(path.name, 0o700, dir_fd=parent)
        except FileExistsError:
            if not exist_ok:
                raise
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except OSError:
            _fail("privacy-unproven", "the Darwin backup directory could not be opened safely")
        try:
            info = _prove_private_darwin_directory(fd)
            recheck()
            _require_same_observation(info, _entry_at(parent, path.name))
            return info
        finally:
            os.close(fd)


def _prove_private_darwin_member(fd: int, info: os.stat_result) -> None:
    if info.st_uid != os.geteuid() or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
        _fail("privacy-unproven", "private Darwin evidence needs current ownership and singly linked files")
    _require_darwin_acl_absent(fd)


@contextlib.contextmanager
def _create_private_darwin_file(
    path: Path, private_root: Path | _HeldDarwinPath,
) -> Iterator[tuple[int, Callable[[], None]]]:
    """Create without overwrite; prove the chain and the fd that receives bytes."""
    with _open_private_darwin_directory(path.parent, private_root) as (parent, recheck_parent):
        fd = os.open(
            path.name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent,
        )
        try:
            def recheck() -> None:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                    _fail("privacy-unproven", "a fresh Darwin backup file needs private mode")
                _prove_private_darwin_member(fd, info)
                recheck_parent()
                _require_same_observation(info, _entry_at(parent, path.name))

            recheck()
            yield fd, recheck
        except (OSError, ContractError, TaskDataError):
            # Never unlink an occupant or discard bytes once privacy is uncertain.
            try:
                own = os.fstat(fd)
                if own.st_size == 0 and own.st_nlink == 1:
                    _require_same_observation(own, _entry_at(parent, path.name))
                    os.unlink(path.name, dir_fd=parent)
            except (OSError, ContractError):
                pass
            raise
        finally:
            os.close(fd)


@contextlib.contextmanager
def _open_private_darwin_file(path: Path, private_root: Path | _HeldDarwinPath) -> Iterator[Any]:
    """Use the same nofollow file descriptor for native privacy and bytes."""
    target = _canonical(path)
    try:
        with _open_private_darwin_directory(
            target.parent, private_root, stored_members=isinstance(private_root, _HeldDarwinPath),
        ) as (parent, recheck):
            info = _entry_at(parent, target.name)
            if info is None or not stat.S_ISREG(info.st_mode):
                _fail("privacy-unproven", "private Darwin evidence must be a regular file")
            with _open_observed_at(parent, target.name, info) as fd, os.fdopen(fd, "rb", closefd=False) as handle:
                _prove_private_darwin_member(fd, info)
                recheck()
                yield handle
                _prove_private_darwin_member(fd, os.fstat(fd))
                recheck()
    except OSError:
        _fail("privacy-unproven", "the private Darwin file could not be observed safely")


def _snapshot_private_darwin_file(path: Path, private_root: Path) -> dict[str, Any]:
    with _open_private_darwin_file(path, private_root) as handle:
        return {"type": "file", "checksum": _hash_stream(handle)}


@contextlib.contextmanager
def _open_darwin_observation_parent(
    path: Path, private_root: Path | None,
) -> Iterator[tuple[int, Callable[[], None] | None]]:
    if private_root is not None:
        with _open_private_darwin_directory(path.parent, private_root) as bound:
            yield bound
        return

    with contextlib.ExitStack() as stack:
        parent = os.open(path.anchor, _search_directory_flags())
        stack.callback(os.close, parent)
        for name in path.parts[1:-1]:
            info = _entry_at(parent, name)
            if info is None or not stat.S_ISDIR(info.st_mode):
                _fail("unsafe-path", "a vendor resource parent is not a real directory")
            parent = stack.enter_context(_open_observed_at(parent, name, info, ancestor=True))
        yield parent, None


class _DarwinCutoverObservation(NamedTuple):
    path: Path
    private_root: Path | None
    root: os.stat_result
    children: dict[str, list[tuple[str, str, os.stat_result]]]

    def recheck(self) -> None:
        """Recheck only the known names, not the bytes or a new directory listing."""
        def check(parent: int, name: str, relative: str, expected: os.stat_result) -> None:
            current = _entry_at(parent, name)
            if current is None or not os.path.samestat(expected, current):
                _fail("state-conflict", "the resource changed during its read-only observation")
            if self.private_root is None and not stat.S_ISDIR(current.st_mode):
                _require_same_observation(expected, current)
                return
            with _open_observed_at(parent, name, current) as fd:
                if self.private_root is not None:
                    _prove_private_darwin_member(fd, current)
                # A directory's own stamp detects new names; each known member
                # is also checked because leaf writes do not update ancestors.
                _require_same_observation(expected, current)
                for child_name, child_relative, child_info in self.children.get(relative, ()):
                    check(fd, child_name, child_relative, child_info)

        try:
            with _open_darwin_observation_parent(self.path, self.private_root) as (parent, recheck):
                check(parent, self.path.name, "", self.root)
                if recheck is not None:
                    recheck()
        except OSError:
            if self.private_root is not None:
                _fail("privacy-unproven", "the private Darwin backup could not be rechecked safely")
            _fail("read-failed", "the Darwin vendor resource could not be rechecked safely")


def _snapshot_darwin_observed(
    path: Path, *, private_root: Path | None = None,
    observations: list[_DarwinCutoverObservation] | None = None,
) -> dict[str, Any]:
    target = _canonical(path)
    children: dict[str, list[tuple[str, str, os.stat_result]]] | None = {} if observations is not None else None

    def record(fd: int, relative: str, info: os.stat_result) -> None:
        if private_root is not None:
            _prove_private_darwin_member(fd, info)
        if children is not None:
            container, _, name = relative.rpartition("/")
            children.setdefault(container, []).append((name, relative, info))

    try:
        with _open_darwin_observation_parent(target, private_root) as (parent, recheck):
            info = _entry_at(parent, target.name)
            if info is None and private_root is None:
                return dict(_ABSENT)
            if info is None or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                if private_root is not None:
                    _fail("privacy-unproven", "the private Darwin backup is not a regular file or directory")
                _fail("unsafe-path", "path is a link or special file, not absent")
            with _open_observed_at(parent, target.name, info) as fd:
                # Original modes are allowed only behind the proven private chain.
                if recheck is not None:
                    _prove_private_darwin_member(fd, info)
                    recheck()
                if stat.S_ISDIR(info.st_mode):
                    kind = "directory"
                    checksum, _ = _scan_directory(fd, member=record)
                else:
                    kind = "file"
                    with os.fdopen(fd, "rb", closefd=False) as handle:
                        checksum = _hash_stream(handle)
                if recheck is not None:
                    recheck()
    except OSError:
        if private_root is not None:
            _fail("privacy-unproven", "the private Darwin backup could not be observed safely")
        _fail("read-failed", "the Darwin vendor resource could not be observed safely")
    if observations is not None and children is not None:
        observations.append(_DarwinCutoverObservation(target, private_root, info, children))
    return {"type": kind, "checksum": checksum}


def _snapshot_private_darwin_backup(path: Path, private_root: Path) -> dict[str, Any]:
    return _snapshot_darwin_observed(path, private_root=private_root)


def _scope_root(scope: Path) -> Path:
    resolved = _canonical(scope)
    info = _lstat(resolved)
    if info is None or not stat.S_ISDIR(info.st_mode):
        _fail("scope-violation", "scope is not an existing directory")
    return resolved


def _target_in_scope(path: Path, scope: Path) -> Path:
    root = _scope_root(scope)
    target = _canonical(path)
    if target == root:
        _fail("invalid-argument", "operation target is the scope root")
    if not _contained(target, root):
        _fail("scope-violation", "target resolves outside the authorized scope")
    return target


# ---------------------------------------------------------------------------
# Streaming copies with metadata preservation
# ---------------------------------------------------------------------------


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _apply_metadata(source: Path, target: Path | int, *, preserve_mode: bool = True) -> None:
    info = source.lstat()
    try:
        if preserve_mode:
            if isinstance(target, int):
                os.fchmod(target, stat.S_IMODE(info.st_mode))
            else:
                os.chmod(target, stat.S_IMODE(info.st_mode))
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    except OSError:
        _fail("write-failed", "original file metadata cannot be preserved")


def _copy_file_fresh(
    source: Path, target: Path, *, windows_private: bool = False,
    darwin_private_root: Path | _HeldDarwinPath | None = None, preserve_mode: bool = True,
    darwin_source: _HeldDarwinPath | None = None,
) -> str:
    """Create a streamed copy and return the checksum of bytes we wrote."""
    created = False
    digest = hashlib.sha256()
    try:
        reader = (
            open_regular_file(source, "migration file") if darwin_source is None
            else _open_private_darwin_file(source, darwin_source)
        )
        with reader as source_handle, contextlib.ExitStack() as writer:
            recheck = None
            if windows_private:
                _, descriptor = writer.enter_context(_create_private_windows_file(target))
            elif darwin_private_root is not None:
                descriptor, recheck = writer.enter_context(_create_private_darwin_file(target, darwin_private_root))
            else:
                descriptor = os.open(
                    target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600,
                )
                created = True
            with os.fdopen(
                descriptor, "wb", buffering=-1 if recheck is None else 0,
                closefd=not windows_private and recheck is None,
            ) as target_handle:
                while chunk := source_handle.read(_CHUNK):
                    if recheck is not None:
                        recheck()
                    written = target_handle.write(chunk)
                    if written != len(chunk):
                        _fail("write-failed", "copy did not accept the complete chunk")
                    digest.update(chunk)
                target_handle.flush()
                os.fsync(target_handle.fileno())
            if recheck is None:
                _apply_metadata(source, target)
            else:
                recheck()
                _apply_metadata(source, descriptor, preserve_mode=preserve_mode)
        return digest.hexdigest()
    except (TaskDataError, ContractError, OSError) as error:
        if created:
            try:
                remove_reference(
                    target,
                    {"type": "file", "checksum": digest.hexdigest()},
                    scope=target.parent,
                )
            except (ContractError, OSError):
                raise RetainedObjectError(target) from None
        if isinstance(error, ContractError):
            raise
        if isinstance(error, TaskDataError):
            _fail("read-failed", "file cannot be read safely")
        _fail(
            "write-failed",
            "copy could not be completed without overwriting unknown content",
        )


def _tree_entries(root: Path) -> list[tuple[str, str, Path]]:
    entries: list[tuple[str, str, Path]] = []
    stack = [root]
    while stack:
        current = stack.pop()
        for child in _list_children(current):
            try:
                info = child.stat(follow_symlinks=False)
            except OSError:
                _fail("read-failed", "directory entry cannot be inspected")
            child_path = Path(child.path)
            relative = child_path.relative_to(root).as_posix()
            if _is_reparse(info):
                _fail("unsafe-path", "directory contains a link or special entry")
            if stat.S_ISDIR(info.st_mode):
                entries.append((relative, "directory", child_path))
                stack.append(child_path)
            elif stat.S_ISREG(info.st_mode):
                entries.append((relative, "file", child_path))
            else:
                _fail("unsafe-path", "directory contains a link or special entry")
    entries.sort(key=lambda item: item[0])
    return entries


def _posix_metadata(info: os.stat_result) -> list[int]:
    return [info.st_uid, info.st_gid, info.st_mode]


def _posix_tree_permissions(root: Path) -> dict[str, list[int]]:
    root = _canonical(root)
    observed = {}
    for relative, kind, path in [(".", "directory", root), *_tree_entries(root)]:
        info = _lstat(path)
        matches_kind = stat.S_ISDIR if kind == "directory" else stat.S_ISREG
        if info is None or not matches_kind(info.st_mode) or _is_reparse(info):
            _fail("state-conflict", "a directory member changed during permission observation")
        observed[relative] = _posix_metadata(info)
    return observed


_DARWIN_PROVENANCE = b"com.apple.provenance"
_DARWIN_SHOW_COMPRESSION = 0x0020


@functools.cache
def _darwin_metadata_readers() -> tuple[Any, Any, Any, Any]:
    native = ctypes.CDLL(None, use_errno=True)
    get_acl, free, list_xattrs = native.acl_get_fd, native.acl_free, native.flistxattr
    get_acl.argtypes, get_acl.restype = [ctypes.c_int], ctypes.c_void_p
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_int
    list_xattrs.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    list_xattrs.restype = ctypes.c_ssize_t
    get_xattr = native.fgetxattr
    get_xattr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    get_xattr.restype = ctypes.c_ssize_t
    return get_acl, free, list_xattrs, get_xattr


def _darwin_acl_absent(fd: int) -> bool:
    get_acl, free, _, _ = _darwin_metadata_readers()
    ctypes.set_errno(0)
    acl = get_acl(fd)
    if not acl:
        return ctypes.get_errno() == errno.ENOENT
    free(acl)
    return False


def _require_darwin_acl_absent(fd: int) -> None:
    try:
        if _darwin_acl_absent(fd):
            return
    except (AttributeError, OSError, TypeError):
        pass
    _fail("privacy-unproven", "Darwin ACL absence could not be proved for a private object")


def _require_plain_posix_permissions(fd: int, info: os.stat_result) -> str | None:
    """Reject unsupported metadata; bind Darwin's read-only provenance label if present."""
    if getattr(info, "st_flags", 0):
        _fail("tree-permissions-unproven", "directory file flags cannot be replayed by cleanup recovery")
    try:
        if sys.platform == "darwin":
            _, _, list_xattrs, get_xattr = _darwin_metadata_readers()
            if _darwin_acl_absent(fd):
                # Include normally hidden compression metadata. Never write a
                # provenance label: accept only exact ordinary creation/readback.
                size = list_xattrs(fd, None, 0, _DARWIN_SHOW_COMPRESSION)
                if size == 0:
                    return None
                if size > 0:
                    name = _DARWIN_PROVENANCE + b"\0"
                    if size == len(name):
                        listed = ctypes.create_string_buffer(size)
                        if list_xattrs(fd, listed, size, _DARWIN_SHOW_COMPRESSION) == size and listed.raw == name:
                            count = get_xattr(fd, _DARWIN_PROVENANCE, None, 0, 0, 0)
                            if 0 < count <= 4096:  # bound a small kernel annotation, never copy it
                                label = ctypes.create_string_buffer(count)
                                if get_xattr(fd, _DARWIN_PROVENANCE, label, count, 0, 0) == count:
                                    return hashlib.sha256(label.raw).hexdigest()
                    _fail("tree-permissions-unproven", "extended attributes or resource forks cannot be copied; preserve the directory")
        elif sys.platform.startswith("linux"):
            if os.listxattr(fd):
                _fail("tree-permissions-unproven", "extended attributes cannot be copied; preserve the directory")
            # A successful unprivileged listing omits names such as trusted.*.
            # Copying only the visible primary stream cannot preserve an original.
            _fail("tree-permissions-unproven", "Linux cleanup cannot prove privileged extended attributes absent; preserve the directory")
    except (AttributeError, OSError, TypeError):
        pass
    _fail("tree-permissions-unproven", "native access metadata cannot be proved or faithfully replayed; preserve the directory")


def _require_plain_linux_acl(fd: int, *, directory: bool) -> None:
    attributes = ("system.posix_acl_access", "system.posix_acl_default") if directory else ("system.posix_acl_access",)
    for name in attributes:
        try:
            os.getxattr(fd, name)
        except OSError as error:
            if error.errno == errno.ENODATA:
                continue
            _fail("linux-file-acl-unproven", "Linux POSIX ACL absence cannot be proved")
        except AttributeError:
            _fail("linux-file-acl-unproven", "Linux POSIX ACL absence cannot be proved")
        _fail("linux-file-acl-unproven", "an extended POSIX access or default ACL cannot be preserved by cleanup")


def _require_plain_linux_file_acl(path: Path, observed: os.stat_result | None = None) -> None:
    """Prove the named POSIX access ACL is absent, not just absent from a listing."""
    _require_plain_linux_entry_acl(path, observed, directory=False)


def _require_plain_linux_entry_acl(path: Path, observed: os.stat_result | None, *, directory: bool) -> None:
    target = _canonical(path)
    info = observed if observed is not None else _lstat(target)
    regular = stat.S_ISDIR if directory else stat.S_ISREG
    if not sys.platform.startswith("linux") or info is None or not regular(info.st_mode):
        _fail("linux-file-acl-unproven", "Linux POSIX ACL absence cannot be proved")
    try:
        parent = os.open(target.parent, _search_directory_flags())
        try:
            with _open_observed_at(parent, target.name, info) as fd:
                _require_plain_linux_acl(fd, directory=directory)
        finally:
            os.close(parent)
    except OSError:
        _fail("linux-file-acl-unproven", "Linux POSIX ACL absence cannot be proved")


def _darwin_provenance_at(
    parent: int, name: str, info: os.stat_result, *, checksum: str | None = None,
) -> str | None:
    try:
        with _open_observed_at(parent, name, info) as fd:
            if checksum is not None:
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    if _hash_stream(stream) != checksum:
                        _fail("state-conflict", "file content differs from its preserved original")
            return _require_plain_posix_permissions(fd, os.fstat(fd))
    except OSError:
        _fail("tree-permissions-unproven", "the original's native metadata could not be rechecked")


def _darwin_member_provenance(
    path: Path, info: os.stat_result, *, checksum: str | None = None,
) -> str | None:
    try:
        parent = os.open(path.parent, _search_directory_flags())
    except OSError:
        _fail("tree-permissions-unproven", "the original's native metadata parent could not be opened")
    try:
        return _darwin_provenance_at(parent, path.name, info, checksum=checksum)
    finally:
        os.close(parent)


def _snapshot_darwin_file_provenance(
    path: Path, state: Mapping[str, Any], *, allow_hardlinks: bool = False,
) -> str | None:
    """Bind plain Darwin metadata and exact original bytes on one non-link object."""
    if sys.platform != "darwin" or state["type"] != "file":
        _fail("invalid-argument", "native Darwin file evidence requires a file state on Darwin")
    target = _canonical(path)
    info = _lstat(target)
    if info is None or not stat.S_ISREG(info.st_mode) or not info.st_nlink or (info.st_nlink != 1 and not allow_hardlinks):
        _fail("state-conflict", "the expected Darwin original is not a safe regular file")
    return _darwin_member_provenance(target, info, checksum=state["checksum"])


def _remove_darwin_directory(path: Path, info: os.stat_result, expected_mark: str | None) -> None:
    parent = os.open(path.parent, _search_directory_flags())
    try:
        if _darwin_provenance_at(parent, path.name, info) != expected_mark:
            _fail("state-conflict", "directory provenance changed before removal")
        os.rmdir(path.name, dir_fd=parent)  # An added child prevents removal.
    finally:
        os.close(parent)


def _posix_directory_identity(info: os.stat_result) -> str:
    if not info.st_ino:
        _fail("tree-permissions-unproven", "directory identity could not be proved")
    return f"{info.st_dev:x}:{info.st_ino:x}"


def _darwin_tree_member_identity(info: os.stat_result) -> str:
    birth = getattr(info, "st_birthtime_ns", None)
    if birth is None and hasattr(info, "st_birthtime"):
        birth = int(info.st_birthtime * 1_000_000_000)
    if not birth or birth < 0 or not info.st_ino:
        _fail("tree-permissions-unproven", "Darwin tree member identity could not be proved")
    return f"{info.st_dev:x}:{info.st_ino:x}:{birth:x}"


def _check_darwin_tree_member_identity(
    info: os.stat_result, identities: Mapping[str, str] | None, relative: str,
) -> None:
    if identities is not None and _darwin_tree_member_identity(info) != identities[relative]:
        _fail("state-conflict", "a cleanup directory member's identity changed before removal")


def _posix_directory_removal_access(
    fd: int, info: os.stat_result, uid: int, groups: set[int],
) -> bool:
    shift = 6 if uid == info.st_uid else 3 if info.st_gid in groups else 0
    # Require ordinary write/search rights even if this process has privileges
    # that could bypass them; do not rely on the vendor inheriting a bypass.
    if (info.st_mode >> shift) & 0o3 != 0o3 or os.fstatvfs(fd).f_flag & os.ST_RDONLY:
        return False
    if os.access not in os.supports_dir_fd:
        return False
    if os.access in os.supports_effective_ids:
        return os.access(".", os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True)
    if os.getuid() != uid or os.getgid() != os.getegid():
        return False
    return os.access(".", os.W_OK | os.X_OK, dir_fd=fd)


def _snapshot_posix_tree_permissions(
    path: Path, *, for_withdrawal: bool = False, expected_identity: str | None = None,
    member_identities: dict[str, str] | None = None,
    require_plain_linux_acl: bool = False,
) -> tuple[dict[str, Any], dict[str, list[int]], dict[str, str]]:
    """Bind tree bytes, permissions and optional live identities on the same opened members."""
    if os.name != "posix":
        _fail("tree-permissions-unproven", "native directory ACL replay is not proven on this platform; preserve the directory")
    if require_plain_linux_acl and not sys.platform.startswith("linux"):
        _fail("invalid-argument", "Linux POSIX ACL observation requires a Linux filesystem")
    target = _canonical(path)
    permissions: dict[str, list[int]] = {}
    provenance: dict[str, str] = {}
    with contextlib.ExitStack() as stack:
        parent = os.open(target.anchor, _search_directory_flags())
        stack.callback(os.close, parent)
        for name in target.parts[1:-1]:
            entry = _entry_at(parent, name)
            if entry is None or not stat.S_ISDIR(entry.st_mode):
                _fail("unsafe-path", "the cleanup directory parent is not a real directory")
            parent = stack.enter_context(_open_observed_at(parent, name, entry, ancestor=True))
        info = _entry_at(parent, target.name)
        if info is None or not stat.S_ISDIR(info.st_mode):
            _fail("state-conflict", "the cleanup directory is absent or no longer a real directory")
        device = os.fstat(parent).st_dev
        if expected_identity is not None and _posix_directory_identity(info) != expected_identity:
            _fail("state-conflict", "the previously restored cleanup directory has a different identity")
        uid = os.geteuid()
        groups = {os.getegid(), *os.getgroups()} if for_withdrawal else set()
        writable: dict[str, bool] = {}

        def require_removal_access(parent_mode: int, parent_uid: int, child_uid: int, allowed: bool) -> None:
            if not allowed or (parent_mode & stat.S_ISVTX and uid not in (parent_uid, child_uid)):
                _fail("tree-permissions-unproven", "directory removal access or sticky ownership cannot be proved; preserve the directory")

        if for_withdrawal:
            parent_info = os.fstat(parent)
            fd = stack.enter_context(_open_observed_at(parent, ".", parent_info))
            _require_plain_posix_permissions(fd, parent_info)
            require_removal_access(
                parent_info.st_mode, parent_info.st_uid, info.st_uid,
                _posix_directory_removal_access(fd, parent_info, uid, groups),
            )

        def record(fd: int, relative: str, entry: os.stat_result) -> None:
            if require_plain_linux_acl:
                # Standalone cleanup proves POSIX access/default ACLs only.
                # It does not satisfy the full metadata proof for migration v2.
                _require_plain_linux_acl(fd, directory=stat.S_ISDIR(entry.st_mode))
            else:
                if entry.st_dev != device or stat.S_ISREG(entry.st_mode) and entry.st_nlink != 1:
                    _fail("tree-permissions-unproven", "mounted or hardlinked members cannot be faithfully restored")
                mark = _require_plain_posix_permissions(fd, entry)
                if mark is not None:
                    provenance[relative] = mark
            permissions[relative] = _posix_metadata(entry)
            if member_identities is not None:
                member_identities[relative] = _darwin_tree_member_identity(os.fstat(fd))
            if for_withdrawal:
                if relative != ".":
                    container = relative.rpartition("/")[0] or "."
                    owner, _, mode = permissions[container]
                    require_removal_access(mode, owner, entry.st_uid, writable[container])
                if stat.S_ISDIR(entry.st_mode):
                    writable[relative] = _posix_directory_removal_access(fd, entry, uid, groups)

        with _open_observed_at(parent, target.name, info) as fd:
            record(fd, ".", info)
            checksum, _ = _scan_directory(fd, member=record)
    return {"type": "directory", "checksum": checksum}, permissions, provenance


def _apply_windows_backup_metadata(source_fd: int, handle: int, fd: int) -> None:
    """Preserve mode and timestamps without reopening or replaying an ACL."""
    win = _retirement_permissions
    api = win._win32()
    source = win._basic_information(_win32().msvcrt.get_osfhandle(source_fd))
    info = api.BasicInformation()
    info.LastAccessTime, info.LastWriteTime = source.LastAccessTime, source.LastWriteTime
    readonly = stat.FILE_ATTRIBUTE_READONLY
    attributes = os.fstat(fd).st_file_attributes & ~(stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_NORMAL | readonly)
    info.Attributes = (attributes | (source.Attributes & readonly)) or stat.FILE_ATTRIBUTE_NORMAL
    if not api.SetFileInformation(handle, win._FILE_INFORMATION_BASIC, ctypes.byref(info), ctypes.sizeof(info)):
        _fail("write-failed", "original Windows package metadata cannot be preserved")


def _copy_private_windows_tree(source: Path, target: Path, volume: int) -> dict[str, os.stat_result]:
    """Stream into exclusive native creations; retain identities for readback."""
    win = _retirement_permissions
    created: dict[str, os.stat_result] = {}

    def remember(relative: str, fd: int, *, directory: bool) -> None:
        info = os.fstat(fd)
        if not info.st_ino or info.st_dev != volume or _is_reparse(info) or not (
            stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        ):
            _fail("privacy-unproven", "the opened Windows backup member is not a proven local object")
        created[relative] = info

    def copy_member(entry: Path, output: Path, relative: str) -> None:
        info = entry.lstat()
        directory = stat.S_ISDIR(info.st_mode)
        if _is_reparse(info) or not (directory or stat.S_ISREG(info.st_mode)):
            _fail("unsafe-path", "the Windows package source contains an unsafe entry")
        with _open_windows_observed(entry, info, read_bytes=not directory) as (incoming, _):
            if directory:
                _windows_create_private_directory(output, attributes)
                with win._file(output, win._READ_DATA | _WRITE_ATTRIBUTES, share=3, directory=True) as (handle, fd):
                    remember(relative, fd, directory=True)
                    if not _win32_acl_private(handle, user, [], protected=True):
                        _fail("privacy-unproven", "a new Windows package backup directory is not private")
                    for child in _list_children(entry):
                        name = child.name if relative == "." else f"{relative}/{child.name}"
                        copy_member(Path(child.path), output / child.name, name)
                    _apply_windows_backup_metadata(incoming, handle, fd)
            else:
                with _create_private_windows_file(output) as (handle, fd):
                    remember(relative, fd, directory=False)
                    while chunk := os.read(incoming, _CHUNK):
                        if os.write(fd, chunk) != len(chunk):
                            _fail("write-failed", "the private Windows package backup write was incomplete")
                    os.fsync(fd)
                    _apply_windows_backup_metadata(incoming, handle, fd)

    with _windows_private_creation(inheritable=False) as (attributes, user):
        copy_member(source, target, ".")
    return created


def _mkdir_copy_directory(path: Path, darwin_root: Path | _HeldDarwinPath | None) -> os.stat_result | None:
    try:
        if darwin_root is not None:
            return _mkdir_private_darwin(path, darwin_root)
        if os.name == "nt":
            # Python's 0o700 uses OWNER RIGHTS, not the user SID required for later custody.
            return _create_private_windows_tree_directory(path)
        os.mkdir(path, 0o700)
    except OSError:
        _fail("write-failed", "directory copy target cannot be created")
    return None


def _copy_tree_fresh(
    source: Path, target: Path, created: list[CreatedEntry] | None, *, observe_root: bool = False,
    darwin_private_root: Path | None = None,
) -> os.stat_result | None:
    """Entry-by-entry tree copy into a fresh target; not atomic and never so claimed."""
    identity = _mkdir_copy_directory(target, darwin_private_root)
    if created is not None:
        created.append((target, "directory", None))
    if observe_root and identity is None:
        identity = _lstat(target)
    _populate_tree(source, target, created, darwin_private_root=darwin_private_root, darwin_root_identity=identity)
    return identity


def _populate_tree(
    source: Path,
    target: Path,
    created: list[CreatedEntry] | None,
    *,
    preserve_root_metadata: bool = True,
    preserve_mode: bool = True,
    darwin_private_root: Path | _HeldDarwinPath | None = None,
    darwin_root_identity: os.stat_result | None = None,
    darwin_source: _HeldDarwinPath | None = None,
) -> None:
    """Populate an existing empty target with the complete source tree."""
    entries = _tree_entries(source)
    directories = [(source, target, darwin_root_identity)]
    for relative, kind, entry in entries:
        destination = target / relative
        if kind == "directory":
            identity = _mkdir_copy_directory(destination, darwin_private_root)
            if created is not None:
                created.append((destination, "directory", None))
            directories.append((entry, destination, identity))
        else:
            checksum = _copy_file_fresh(
                entry, destination, darwin_private_root=darwin_private_root, preserve_mode=preserve_mode,
                darwin_source=darwin_source,
            )
            if created is not None:
                created.append((destination, "file", checksum))
    # Directory metadata last, children before parents, so populating the
    # tree cannot disturb preserved timestamps.
    for source_dir, target_dir, identity in reversed(directories):
        if target_dir == target and not preserve_root_metadata:
            continue
        if darwin_private_root is None:
            _apply_metadata(source_dir, target_dir)
        else:
            with _open_private_darwin_directory(target_dir, darwin_private_root) as (fd, _):
                _require_same_observation(identity, os.fstat(fd), identity_only=True)
                _apply_metadata(source_dir, fd, preserve_mode=preserve_mode)


def _remove_created(created: list[CreatedEntry]) -> bool:
    """Rollback only unchanged written bytes; retain changed or unknown entries."""
    complete = True
    for path, kind, checksum in reversed(created):
        try:
            if kind == "file":
                remove_reference(
                    path, {"type": "file", "checksum": checksum}, scope=path.parent
                )
            else:
                os.rmdir(path)
        except FileNotFoundError:
            continue
        except RetainedObjectError:
            raise
        except (ContractError, OSError):
            complete = False
    return complete


def _fresh_sibling(parent: Path, prefix: str) -> Path:
    """A unique currently-absent sibling name for a controlled rename."""
    holder = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    os.rmdir(holder)
    return holder


def rename_directory_exclusive(source: Path, target: Path) -> None:
    """Move a directory without replacing even an empty concurrent occupant."""
    rename_entry_exclusive(source, target)


def rename_entry_exclusive(source: Path, target: Path) -> None:
    """Move an entry without clobbering any concurrent destination."""
    if os.name == "nt":
        os.rename(source, target)  # Windows rename refuses an existing destination.
        return
    _rename_posix_entry(source, target)


def _rename_posix_entry(
    source: Path, target: Path, *, from_fd: int | None = None, to_fd: int | None = None, exchange: bool = False,
) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    args = (os.fsencode(source), os.fsencode(target))
    if sys.platform == "darwin" and (from_fd is not None or to_fd is not None) and hasattr(libc, "renameatx_np"):
        rename = libc.renameatx_np
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        result = rename(-2 if from_fd is None else from_fd, args[0], -2 if to_fd is None else to_fd, args[1],
                        0x2 if exchange else 0x4)  # RENAME_SWAP / RENAME_EXCL
    elif sys.platform == "darwin" and from_fd is None and to_fd is None and hasattr(libc, "renamex_np"):
        rename = libc.renamex_np
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        result = rename(*args, 0x2 if exchange else 0x4)
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename = libc.renameat2
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        result = rename(-100 if from_fd is None else from_fd, args[0], -100 if to_fd is None else to_fd, args[1],
                        2 if exchange else 1)  # RENAME_EXCHANGE / RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, "required native rename operation is unavailable")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _retired_sibling(target: Path, retired: Path) -> Path:
    if retired.parent != target.parent or retired == target or not retired.name.startswith(".sbtd-recovery-retired-"):
        _fail("invalid-argument", "invalid recovery retirement path")
    if _lstat(retired) is not None:
        raise RetainedObjectError(retired)
    return retired


def withdraw_directory_reference(
    target: Path, expected: Mapping[str, Any], *, scope: Path, retired_path: Path,
    on_commit: Callable[[], None] | None = None,
    expected_live: os.stat_result | None = None,
) -> None:
    """Withdraw a verified directory; report publication before discarding it."""
    target = _target_in_scope(target, scope)
    before = _expect_state(expected)
    retired = _retired_sibling(target, retired_path)
    identity = expected_live if expected_live is not None else target.lstat()
    if before["type"] != "directory" or snapshot(target) != before:
        _fail("state-conflict", "the directory changed before recovery removal")
    if expected_live is not None:
        _require_same_observation(expected_live, _lstat(target))
    rename_directory_exclusive(target, retired)
    try:
        captured = retired.lstat()
        if not os.path.samestat(identity, captured):
            if expected_live is None:
                raise RetainedObjectError(retired)
            # Restore a raced-in directory without displacing a new public name.
            rename_directory_exclusive(retired, target)
        else:
            if on_commit is not None:
                if snapshot(retired) != before or _lstat(target) is not None:
                    raise RetainedObjectError(retired)
                _require_same_observation(captured, _lstat(retired))
                on_commit()
            discard_withdrawn_directory(
                retired, before, scope=scope, expected_live=captured if expected_live is not None else None,
            )
            return
    except (OSError, ContractError) as error:
        if isinstance(error, RetainedObjectError):
            raise
        raise RetainedObjectError(retired) from error
    _fail("state-conflict", "a replacement directory was preserved at its original path")


def discard_withdrawn_directory(
    path: Path, expected: Mapping[str, Any], *, scope: Path, expected_live: os.stat_result | None = None,
) -> None:
    """Dispose of a private stage or set-aside directory, never a live install.

    Verify the complete tree first. Pin read-only directories by descriptor
    so failure restores the same inode, not a new occupant of its path.
    """
    root = _target_in_scope(path, scope)

    def guard(*, identity_only: bool = False) -> None:
        if expected_live is not None:
            _require_same_observation(expected_live, _lstat(root), identity_only=identity_only)

    guard()
    observed, entries = directory_snapshot(root)
    if observed != expected or observed["type"] != "directory":
        raise RetainedObjectError(root)
    guard()
    with contextlib.ExitStack() as restore:
        if os.name == "posix":
            dirs = [root, *(root / e["path"] for e in entries if e["type"] == "directory")]
            for directory in dirs:
                info = _canonical(directory).lstat()
                if info.st_mode & stat.S_IWUSR:
                    continue
                guard(identity_only=True)
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                restore.callback(os.close, fd)
                if info.st_uid != os.geteuid() or not os.path.samestat(info, os.fstat(fd)):
                    raise RetainedObjectError(root)
                mode = stat.S_IMODE(info.st_mode)
                os.fchmod(fd, mode | stat.S_IWUSR)
                restore.callback(os.fchmod, fd, mode)
        remove_reference(
            root, expected, scope=scope,
            before_withdrawal=functools.partial(guard, identity_only=True) if expected_live is not None else None,
        )


def _remove_staging(
    staging: Path, created: list[CreatedEntry], *, expected_identity: os.stat_result | None = None,
) -> None:
    entries: list[dict[str, Any]] = [
        {"path": path.relative_to(staging).as_posix(), "type": kind, "checksum": checksum}
        for path, kind, checksum in created
    ]
    entries.sort(key=lambda entry: entry["path"])
    expected = {"type": "directory", "checksum": hashlib.sha256(canonical_json_bytes(entries)).hexdigest()}
    try:
        info = _lstat(staging) if expected_identity is not None else None
        _require_same_observation(expected_identity, info, identity_only=True)
        discard_withdrawn_directory(staging, expected, scope=staging.parent, expected_live=info)
        return
    except (ContractError, OSError):
        pass
    raise RetainedObjectError(staging)


def _verified_replacement_backup(
    backup_ref: Mapping[str, Any] | None,
    before: dict[str, Any],
    destination: Path,
) -> Path:
    """Proven complete private backup of exactly the expected before-state."""
    if backup_ref is None:
        _fail(
            "state-conflict",
            "existing directory differs from the source and no backup was supplied",
        )
    backup_path, backup_state = _reference(backup_ref)
    if backup_state != before:
        _fail(
            "state-conflict",
            "replacement backup does not match the expected before-state",
        )
    backup = _canonical(backup_path)
    if snapshot(backup) != backup_state:
        _fail("state-conflict", "replacement backup changed since its recorded state")
    require_private_directory(backup.parent)
    if backup.is_relative_to(destination) or destination.is_relative_to(backup):
        _fail("invalid-argument", "replacement backup overlaps its target")
    return backup


@contextlib.contextmanager
def _open_replacement_tree(path: Path) -> Iterator[tuple[Path | int, os.stat_result, int | None]]:
    if os.name == "nt":
        info = _lstat(_canonical(path))
        if info is None or not stat.S_ISDIR(info.st_mode):
            _fail("original-unavailable", "the bound package tree is unavailable", exit_code=3)
        with _open_windows_observed(path, info, read_bytes=False) as (_, change_time):
            yield path, info, change_time
        return
    with _open_darwin_observation_parent(path, None) as (parent, _):
        info = _entry_at(parent, path.name)
        if info is None or not info.st_ino or not stat.S_ISDIR(info.st_mode):
            _fail("original-unavailable", "the bound package tree is unavailable", exit_code=3)
        with _open_observed_at(parent, path.name, info) as fd:
            yield fd, info, None


def _windows_member_digest(observed: Mapping[str, tuple[os.stat_result, int | None]]) -> str:
    """Commit to the volume, file ID, type and native ChangeTime at every relative name."""
    rows = {}
    for name, (info, stamp) in observed.items():
        if not info.st_ino or not stamp:
            _fail("preservation-failed", "Windows package member identity is unavailable", exit_code=3)
        rows[name] = [info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), stamp]
    return _bytes_checksum(canonical_json_bytes(rows))


def _bind_replacement_tree(
    path: Path, state: Mapping[str, Any], *, created: Mapping[str, os.stat_result] | None = None,
    windows_seal: dict[str, Any] | None = None,
) -> tuple[os.stat_result, Callable[[], None]]:
    observed: dict[str, tuple[os.stat_result, int | None]] = {}
    with _open_replacement_tree(path) as (root, identity, change_time):
        checksum, _ = _scan_directory(root, observations=observed)
        if state != {"type": "directory", "checksum": checksum}:
            _fail("original-unavailable", "the exact package tree is unavailable", exit_code=3)
        for info, _ in observed.values():
            if not info.st_ino or info.st_dev != identity.st_dev or (
                stat.S_ISREG(info.st_mode) and info.st_nlink != 1
            ):
                _fail("preservation-failed", "package custody requires local, singly linked members", exit_code=3)
        if os.name == "nt":
            # Same-volume renames preserve ACLs; a private parent alone cannot
            # protect a directly addressable member with a broader DACL.
            with _retirement_permissions._current_user_sid() as user, _win32_well_known_sids() as trusted:
                if created is not None and len(created) != len(observed) + 1:
                    _fail("state-conflict", "the Windows package backup membership changed during creation")
                for relative, expected in chain(
                    ((".", identity),), ((name, observation[0]) for name, observation in observed.items()),
                ):
                    if created is not None:
                        _require_same_observation(created.get(relative), expected, identity_only=True)
                    member = _canonical(path / relative)
                    with _win32_open_entry(member, _READ_CONTROL, directory=stat.S_ISDIR(expected.st_mode)) as (handle, fd):
                        _require_same_observation(expected, os.fstat(fd), identity_only=True)
                        if not _win32_acl_private(
                            handle, user, trusted if created is None else [], protected=created is not None,
                        ):
                            _fail("privacy-unproven", "a Windows package member does not have private access")
            _recheck_directory_members(root, observed)
            if windows_seal is not None:
                if not change_time:
                    _fail("preservation-failed", "Windows package change times are unavailable", exit_code=3)
                # Relative names survive the move. The root's own ChangeTime does not.
                windows_seal.update(
                    root_change_time=change_time,
                    members_sha256=_windows_member_digest(observed),
                )

    def recheck() -> None:
        with _open_replacement_tree(path) as (current, info, stamp):
            _require_same_observation(identity, info)
            if stamp != change_time:
                _fail("state-conflict", "the bound package tree changed since observation")
            _recheck_directory_members(current, observed)

    return identity, recheck


class _BoundReplacementBackup(NamedTuple):
    path: Path
    state: dict[str, Any]
    target: Path
    live: os.stat_result
    custody: Path
    private_root: Path
    parents: tuple[tuple[Path, os.stat_result], ...]
    recheck_tree: Callable[[], None]

    def recheck_parents(self) -> None:
        for parent, identity in self.parents:
            require_private_directory(parent, darwin_acl=True)
            _require_same_observation(identity, _lstat(_canonical(parent)), identity_only=True)

    def recheck(self) -> None:
        self.recheck_parents()
        self.recheck_tree()


def _require_replacement_backup_scope(path: Path, private_root: Path, target: Path) -> Path:
    if path == private_root or not path.is_relative_to(private_root):
        _fail("scope-violation", "the package backup must be inside its private vault")
    locator_holder = replacement_custody_path(path).parent
    if any(candidate.is_relative_to(target) or target.is_relative_to(candidate) for candidate in (path, locator_holder)):
        _fail("invalid-argument", "the package backup and its custody must be disjoint from the target")
    return locator_holder


def bind_replacement_backup(
    backup_ref: Mapping[str, Any], *, private_root: Path, target: Path, expected_live: os.stat_result,
) -> _BoundReplacementBackup:
    """Bind a complete copy and all its members before guarded package replacement."""
    path, state = _reference(backup_ref)
    path, private_root, target = _canonical(path), _canonical(private_root), _canonical(target)
    _require_replacement_backup_scope(path, private_root, target)
    if not expected_live.st_ino or not stat.S_ISDIR(expected_live.st_mode):
        _fail("preservation-failed", "the live package has no stable directory identity", exit_code=3)
    parents = tuple(
        (parent, require_private_directory(parent, darwin_acl=True).lstat())
        for parent in reversed(path.parents) if parent.is_relative_to(private_root)
    )
    custody = _replacement_original_slot(path, target, expected_live.st_dev, parents[-1][1].st_dev)
    _, check_tree = _bind_replacement_tree(path, state)
    bound = _BoundReplacementBackup(path, state, target, expected_live, custody, private_root, parents, check_tree)
    bound.recheck_parents()
    _require_same_observation(expected_live, _lstat(target))
    return bound


def replacement_custody_path(backup: Path, *, local_target: Path | None = None) -> Path:
    """Derive either native original slot from the approved target and backup."""
    if local_target is None:
        return backup.with_name(f"{backup.name}.withdrawn") / "original"
    key = _bytes_checksum(canonical_json_bytes([str(backup), str(local_target)]))
    return local_target.parent / f".sbtd-package-withdrawn-{key[:32]}" / "original"


def require_windows_replacement_custody(
    backup_ref: Mapping[str, Any], *, private_root: Path, target: Path,
) -> None:
    """Read back a guarded replacement's private copy and exact withdrawn Windows tree."""
    if os.name != "nt":
        _fail("invalid-argument", "Windows package custody requires native Windows observations")
    path, state = _reference(backup_ref)
    path, private_root, target = _canonical(path), _canonical(private_root), _canonical(target)
    locator = _require_replacement_backup_scope(path, private_root, target) / "binding.json"
    proof = locator.with_name("member-proof.json")
    if _lstat(_canonical(proof)) is None:
        _fail("binding-violation", "Windows package custody has no withdrawal-time member proof")
    slots = {str(slot): slot for slot in (replacement_custody_path(path), replacement_custody_path(path, local_target=target))}
    with _hold_private_windows_evidence(private_root, (locator, proof)) as recheck_locator:
        raw = _read_private_windows_file(locator)
        try:
            name = json.loads(raw)["held_ref"]["path"] if raw is not None else None
        except (ValueError, TypeError, KeyError, RecursionError):
            _fail("binding-violation", "the private package custody locator is invalid")
        if not isinstance(name, str) or name not in slots:
            _fail("binding-violation", "the private package custody locator names an unapproved original")
        original = slots[name]
        if original.parent != locator.parent:
            require_custody_outside_checkout(target.parent)
        holder = require_private_directory(original.parent).lstat()
        observed_seal: dict[str, Any] = {}
        measured, recheck_held = _bind_replacement_tree(original, state, windows_seal=observed_seal)
        if not holder.st_ino or measured.st_dev != holder.st_dev:
            _fail("state-conflict", "the private package custody holder no longer binds the original")
        if raw is None or raw != canonical_json_bytes({
            "schema_version": 1, "target": str(target),
            "backup_ref": {"path": str(path), "state": state},
            "held_ref": {"path": name, "state": state},
            "identity": [measured.st_dev, measured.st_ino],
            "holder_identity": [holder.st_dev, holder.st_ino],
        }):
            _fail("binding-violation", "the private package custody locator no longer matches the original")
        if _read_private_windows_file(proof) != canonical_json_bytes({
            "schema_version": 1, "binding_sha256": _bytes_checksum(raw), **observed_seal,
        }):
            _fail("binding-violation", "the withdrawn Windows package differs from its recorded native members")
        _, recheck_backup = _bind_replacement_tree(path, state)
        recheck_held()
        recheck_backup()
        _require_same_observation(holder, require_private_directory(original.parent).lstat())
        recheck_locator()


def require_custody_outside_checkout(parent: Path) -> None:
    """Refuse target-local custody wherever ordinary Git could discover a checkout."""
    parent = _canonical(parent)
    if any(name in os.environ for name in ("GIT_DIR", "GIT_WORK_TREE")) or any(
        _lstat(path / ".git") is not None for path in chain((parent,), parent.parents)
    ):
        _fail("private-scope", "target-local custody is not proven safe from Git")


def _replacement_original_slot(backup: Path, target: Path, live_device: int, vault_device: int) -> Path:
    if live_device == vault_device:
        return replacement_custody_path(backup)
    if target.parent.lstat().st_dev != live_device:
        _fail("cross-volume-custody", "the live package cannot be withdrawn to a holder on its own filesystem")
    require_custody_outside_checkout(target.parent)
    return replacement_custody_path(backup, local_target=target)


def _create_replacement_holder(holder: Path) -> None:
    if os.name == "nt":
        with _windows_private_creation() as (attributes, _):
            _windows_create_private_directory(holder, attributes)
    else:
        holder.mkdir(mode=0o700)


@contextlib.contextmanager
def _hold_replacement_custody(
    backup: _BoundReplacementBackup,
) -> Iterator[tuple[int | None, Callable[[], None], bytes]]:
    original = backup.custody
    holder = original.parent
    locator_holder = replacement_custody_path(backup.path).parent
    locator = locator_holder / "binding.json"
    created = _lstat(_canonical(locator_holder)) is None
    if not created and _lstat(_canonical(locator)) is None:
        raise RetainedObjectError(locator_holder)
    if holder != locator_holder:
        if (_lstat(_canonical(holder)) is None) != created:
            raise RetainedObjectError(holder)
        if created:
            _create_replacement_holder(holder)
    if created:
        _create_replacement_holder(locator_holder)
    paths = (holder,) if holder == locator_holder else (holder, locator_holder)
    identities = tuple((path, require_private_directory(path, darwin_acl=True).lstat()) for path in paths)
    observed = identities[0][1]
    if not observed.st_ino or observed.st_dev != backup.live.st_dev:
        _fail("cross-volume-custody", "the private holder no longer shares a filesystem with the live package")
    with contextlib.ExitStack() as held:
        if os.name == "nt":
            # Open the whole private chain without delete sharing; the
            # separately bound backup itself can still be lost or changed.
            for parent, info in chain(backup.parents, identities):
                _, fd = held.enter_context(
                    _retirement_permissions._file(parent, _retirement_permissions._READ_DATA, share=3, directory=True),
                )
                _require_same_observation(info, os.fstat(fd), identity_only=True)
            holder_fd = None
        else:
            holder_fd = os.open(holder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            held.callback(os.close, holder_fd)
            _require_same_observation(observed, os.fstat(holder_fd), identity_only=True)
        document = {
            "schema_version": 1,
            "target": str(backup.target),
            "backup_ref": {"path": str(backup.path), "state": backup.state},
            "held_ref": {"path": str(original), "state": backup.state},
            "identity": [backup.live.st_dev, backup.live.st_ino],
            "holder_identity": [observed.st_dev, observed.st_ino],
        }
        payload = canonical_json_bytes(document)

        def recheck() -> None:
            backup.recheck_parents()
            if holder != locator_holder:
                require_custody_outside_checkout(holder.parent)
            for path, info in identities:
                require_private_directory(path, darwin_acl=True)
                _require_same_observation(info, _lstat(_canonical(path)), identity_only=True)
            if os.name == "nt":
                actual = _read_private_windows_file(locator)
            else:
                actual = read_file(locator, darwin_private_root=backup.private_root if sys.platform == "darwin" else None)
            if actual != payload:
                _fail("preservation-failed", "the package custody locator changed or is unavailable", exit_code=3)

        for path, _ in identities:
            with os.scandir(path) as entries:
                if any(item.name != locator.name or path != locator_holder for item in entries):
                    raise RetainedObjectError(path)
        if created:
            save_document(locator, document, private_root=backup.private_root, darwin_acl=True)
        recheck()
        yield holder_fd, recheck, payload


def _create_private_windows_tree_directory(path: Path) -> os.stat_result:
    with _windows_private_creation() as (attributes, user):
        _windows_create_private_directory(path, attributes)
        identity = path.lstat()
        try:
            with _win32_directory(path, _READ_CONTROL) as handle:
                if not _win32_acl_private(handle, user, [], protected=True):
                    _fail("privacy-unproven", "the new Windows directory is not private")
        except (ContractError,) + _WIN32_FAILURES:
            _release_removal_holder(path, identity)
            raise
    return identity


def _private_sibling(parent: Path, prefix: str, *, darwin_acl: bool = False) -> Path:
    if os.name == "nt":
        holder = parent / (prefix + secrets.token_hex(8))
        try:
            _create_private_windows_tree_directory(holder)
        except _WIN32_FAILURES:
            _fail("privacy-unproven", "a private Windows staging directory could not be proved")
        return holder

    holder = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    identity = holder.lstat() if darwin_acl and sys.platform == "darwin" else None
    try:
        require_private_directory(holder, darwin_acl=darwin_acl)
    except ContractError:
        if identity is not None:
            _release_removal_holder(holder, identity)
        else:
            try:
                holder.rmdir()
            except OSError:
                raise RetainedObjectError(holder) from None
        raise
    return holder


def _stage_tree(
    source: Path, expected: dict[str, Any], parent: Path, *, darwin_stage: _HeldDarwinPath | None = None,
    darwin_source: _HeldDarwinPath | None = None,
    observations: list[_DarwinCutoverObservation] | None = None,
) -> tuple[Path, list[CreatedEntry]]:
    staging = _private_sibling(parent, ".sbtd-migration-stage-") if darwin_stage is None else darwin_stage.path
    identity = None if darwin_stage is None else os.fstat(darwin_stage.fd)
    created: list[CreatedEntry] = []
    try:
        _populate_tree(
            source, staging, created, preserve_root_metadata=False,
            preserve_mode=darwin_stage is None or darwin_source is not None,
            darwin_private_root=darwin_stage, darwin_source=darwin_source,
        )
        if darwin_stage is not None:
            darwin_stage.recheck()
        observed = (
            snapshot(staging) if observations is None else
            _snapshot_darwin_observed(staging, private_root=staging.parent, observations=observations)
        )
        if observed != expected:
            _fail(
                "preservation-failed",
                "complete staged directory differs from its approved image",
                exit_code=3,
            )
    except ContractError:
        _remove_staging(staging, created, expected_identity=identity)
        raise
    return staging, created


@contextlib.contextmanager
def _stage_darwin_tree(
    source: _DarwinCutoverObservation, state: dict[str, Any], parent: Path,
) -> Iterator[tuple[Path, list[CreatedEntry], os.stat_result, Callable[[bool], None], Callable[[Path], None]]]:
    """Stage a generic tree with Darwin privacy, without native metadata replay."""
    holder_path = _private_sibling(parent, ".sbtd-migration-stage-", darwin_acl=True)
    holder_identity = holder_path.lstat()
    retain_holder = False
    try:
        with _hold_private_darwin_directory(holder_path, holder_identity, holder_path) as holder:
            staging = holder_path / "original"
            stage_identity = _mkdir_private_darwin(staging, holder)
            with _hold_private_darwin_directory(staging, stage_identity, holder) as candidate:
                assert source.private_root is not None
                observations: list[_DarwinCutoverObservation] = []
                with _open_private_darwin_directory(source.path.parent, source.private_root) as (src_parent, check_parent):
                    def check_source_root() -> None:
                        _require_same_observation(source.root, _entry_at(src_parent, source.path.name))
                        check_parent()

                    with _open_observed_at(src_parent, source.path.name, source.root) as src_fd:
                        _prove_private_darwin_member(src_fd, source.root)
                        staging, created = _stage_tree(
                            source.path, state, holder_path, darwin_stage=candidate,
                            darwin_source=_HeldDarwinPath(source.path, src_fd, check_source_root),
                            observations=observations,
                        )
                staged, = observations

                def prepare_publish(restore_root_mode: bool) -> None:
                    source.recheck()
                    candidate.recheck()
                    _require_same_observation(staged.root, os.fstat(candidate.fd))
                    # An absent install adopts the original root metadata. A
                    # generic replacement keeps the reserved writable mode.
                    if restore_root_mode:
                        os.utime(candidate.fd, ns=(source.root.st_atime_ns, source.root.st_mtime_ns))
                    if restore_root_mode or not source.root.st_mode & stat.S_IWUSR:
                        os.fchmod(candidate.fd, stat.S_IMODE(source.root.st_mode))
                    staged._replace(root=os.fstat(candidate.fd)).recheck()
                    holder.recheck()

                def verify_published(target: Path) -> None:
                    info = os.fstat(candidate.fd)
                    _require_same_observation(info, _lstat(_canonical(target)))
                    _prove_private_darwin_member(candidate.fd, info)

                    def prove_member(fd: int, relative: str, member: os.stat_result) -> None:
                        _prove_private_darwin_member(fd, member)

                    checksum, _ = _scan_directory(candidate.fd, member=prove_member)
                    if checksum != state["checksum"]:
                        _fail("preservation-failed", "published directory differs from the verified stage", exit_code=3)
                    _require_same_observation(info, os.fstat(candidate.fd))
                    _require_same_observation(info, _lstat(_canonical(target)))

                yield staging, created, stage_identity, prepare_publish, verify_published
    except RetainedObjectError as error:
        # A failed cutover can retain the withdrawn tree but leave this holder empty.
        # Never discard a reported stage or lose the first error to a second one.
        if not any(Path(ref["path"]).is_relative_to(holder_path) for ref in error.retained_refs):
            try:
                _release_removal_holder(holder_path, holder_identity)
            except RetainedObjectError as retained:
                error.retained_refs.extend(retained.retained_refs)
        retain_holder = True
        raise
    finally:
        if not retain_holder:
            _release_removal_holder(holder_path, holder_identity)


def _capture_and_remove_file(
    target: Path, before: Mapping[str, Any], *, holder: Path | None = None,
    expected_posix_identity: os.stat_result | None = None,
    expected_live: os.stat_result | None = None,
    check_captured: Callable[[Path, os.stat_result], bool] | None = None,
    before_cutover: Callable[[], None] | None = None,
    before_dispose: _DisposalGuard | None = None,
    on_commit: Callable[[], None] | None = None,
) -> None:
    """Capture the name before verification so a public-name swap is retained."""
    if expected_live is not None:
        if expected_posix_identity is not None:
            _require_same_observation(expected_live, expected_posix_identity)
        expected_posix_identity = expected_live
    if expected_posix_identity is not None:
        _require_same_observation(expected_posix_identity, _lstat(target))
    identity = _lstat(target) if on_commit is not None else None
    own_holder = holder is None
    if holder is None:
        holder = _private_sibling(
            target.parent, ".sbtd-migration-held-", darwin_acl=before_cutover is not None and sys.platform == "darwin",
        )
    holder_identity = holder.lstat() if before_cutover is not None else None
    held = holder / "original"
    if _lstat(held) is not None:
        raise RetainedObjectError(holder)
    try:
        if expected_live is not None:
            _require_same_observation(expected_live, _lstat(target))
        if before_cutover is None:
            os.rename(target, held)
        else:
            rename_entry_exclusive(target, held)
    except (ContractError, OSError) as error:
        if own_holder:
            if holder_identity is None:
                holder.rmdir()
            else:
                _release_removal_holder(holder, holder_identity)
        if isinstance(error, ContractError):
            raise
        _fail("write-failed", "the owned file could not be captured for removal")
    try:
        if expected_posix_identity is None:
            captured = _lstat(held) if on_commit is not None else None
            if on_commit is not None:
                _require_same_observation(identity, captured, identity_only=True)
            unchanged = snapshot(held) == before
            if on_commit is not None:
                _require_same_observation(captured, _lstat(held))
        else:
            held_info = _lstat(held)
            # Rename can change ctime. Check identity and mode first, then bind
            # the bytes to an unchanged observation of the held file.
            _require_same_observation(expected_posix_identity, held_info, identity_only=True)
            assert held_info is not None
            unchanged = (
                held_info.st_mode, held_info.st_uid, held_info.st_gid,
                held_info.st_nlink, held_info.st_size, held_info.st_mtime_ns,
            ) == (
                expected_posix_identity.st_mode, expected_posix_identity.st_uid, expected_posix_identity.st_gid,
                expected_posix_identity.st_nlink, expected_posix_identity.st_size, expected_posix_identity.st_mtime_ns,
            ) and (
                check_captured(held, held_info) if check_captured is not None
                else _hash_file(held) == before["checksum"]
            )
            _require_same_observation(held_info, _lstat(held))
    except ContractError:
        unchanged = False
    if not unchanged or _lstat(target) is not None:
        # A hard link restores the captured object without overwriting a new
        # public name. Once restored, discard only our extra link.
        captured = _lstat(held) if expected_live is not None else None
        try:
            os.link(held, target, follow_symlinks=False)
        except (OSError, NotImplementedError):
            raise RetainedObjectError(held) from None
        try:
            if expected_live is not None:
                _require_same_observation(captured, _lstat(held), identity_only=True)
                _require_same_observation(captured, _lstat(target), identity_only=True)
            held.unlink()
            if own_holder:
                holder.rmdir()
        except (ContractError, OSError):
            raise RetainedObjectError(holder) from None
        _fail(
            "foreign-content-conflict",
            "a replacement was restored without deleting its content",
        )
    if before_cutover is not None:
        try:
            before_cutover()
            _require_same_observation(held_info, _lstat(_canonical(held)))
            _require_same_observation(None, _lstat(_canonical(target)))
        except (ContractError, OSError) as error:
            try:
                _require_same_observation(held_info, _lstat(_canonical(held)), identity_only=True)
                rename_entry_exclusive(held, _canonical(target))
            except (ContractError, OSError):
                raise RetainedObjectError(held) from error
            try:
                _require_same_observation(held_info, _lstat(_canonical(target)), identity_only=True)
                if own_holder:
                    assert holder_identity is not None
                    _release_removal_holder(holder, holder_identity)
            except (ContractError, OSError):
                raise RetainedObjectError(target, holder) from error
            raise
    try:
        if on_commit is not None:
            on_commit()
            # Saving the witness can itself take time. On a late refusal, keep
            # the captured file and do not retract a witnessed withdrawal.
            if before_cutover is not None and before_dispose is None:
                before_cutover()
        with before_dispose() if before_dispose is not None else _NO_DISPOSAL_GUARD as recheck:
            if recheck is not None:
                recheck()
            if before_cutover is not None:
                _require_same_observation(None, _lstat(_canonical(target)))
                _require_same_observation(held_info, _lstat(_canonical(held)))
            elif expected_live is not None:
                _require_same_observation(held_info, _lstat(held))
            held.unlink()
            if own_holder and holder_identity is None:
                holder.rmdir()
    except (ContractError, OSError) as error:
        if before_cutover is not None:
            raise RetainedObjectError(held) from error
        if on_commit is not None or expected_live is not None:
            raise RetainedObjectError(holder) from error
        raise
    if own_holder and holder_identity is not None:
        _release_removal_holder(holder, holder_identity)


def _add_note(error: BaseException, note: str) -> None:
    if hasattr(error, "add_note"):
        error.add_note(note)
    else:  # Python 3.10: same attribute 3.11+ tracebacks render.
        error.__notes__ = [*getattr(error, "__notes__", []), note]


def _release_removal_holder(holder: Path, identity: os.stat_result) -> None:
    """Remove only the same empty directory we created, never unknown entries."""
    try:
        observed = _lstat(_canonical(holder))
    except ContractError:
        raise RetainedObjectError(holder) from None
    if observed is None or not os.path.samestat(identity, observed):
        raise RetainedObjectError(holder)
    try:
        holder.rmdir()
    except OSError:
        raise RetainedObjectError(holder) from None


def _capture_and_remove_plain_linux_file(
    target: Path, before: Mapping[str, Any], info: os.stat_result, *,
    holder: Path | None = None, before_cutover: Callable[[], None] | None = None,
    before_dispose: _DisposalGuard | None = None,
    on_commit: Callable[[], None] | None = None,
) -> None:
    _require_plain_linux_file_acl(target, info)

    def check_captured(held: Path, captured: os.stat_result) -> bool:
        _require_plain_linux_file_acl(held, captured)
        return _hash_file(held) == before["checksum"]

    _capture_and_remove_file(
        target, before, holder=holder, expected_live=info, check_captured=check_captured,
        before_cutover=before_cutover, before_dispose=before_dispose, on_commit=on_commit,
    )


def _remove_directory_files(
    target: Path, entries: list[dict[str, Any]], posix_tree: Mapping[str, list[int]] | None,
    posix_provenance: Mapping[str, str] | None,
    posix_identities: Mapping[str, str] | None,
    *, require_plain_linux_acl: bool = False,
) -> None:
    # Reuse only a same-parent, same-operation holder. ACLs are checked afresh
    # before every capture; no privacy result survives across files or calls.
    holder: Path | None = None
    identity: os.stat_result | None = None
    files = sorted(
        (entry for entry in entries if entry["type"] == "file"),
        key=lambda entry: (str(Path(entry["path"]).parent), entry["path"]),
    )
    try:
        for entry in files:
            member = _target_in_scope(target / entry["path"], target)
            info = member.lstat() if posix_identities is not None else None
            if info is not None:
                _check_darwin_tree_member_identity(info, posix_identities, entry["path"])
            if holder is None or holder.parent != member.parent:
                if holder is not None:
                    previous, holder = holder, None
                    assert identity is not None
                    _release_removal_holder(previous, identity)
                candidate = _private_sibling(member.parent, ".sbtd-migration-held-")
                try:
                    identity = candidate.lstat()
                except OSError:
                    raise RetainedObjectError(candidate) from None
                holder = candidate
            observed = _lstat(_canonical(holder))
            if observed is None or not os.path.samestat(identity, observed):
                raise RetainedObjectError(holder)
            require_private_directory(holder)
            if next(holder.iterdir(), None) is not None:
                raise RetainedObjectError(holder)
            state = {"type": "file", "checksum": entry["checksum"]}
            if posix_provenance is None and not require_plain_linux_acl and snapshot(member) != state:
                _fail(
                    "foreign-content-conflict",
                    "a captured entry changed during owned removal",
                )
            if posix_tree is not None:
                if info is None:
                    info = member.lstat()
                if _posix_metadata(info) != posix_tree[entry["path"]]:
                    _fail("state-conflict", "a directory member changed permissions before removal")
            if require_plain_linux_acl:
                if info is None:
                    info = member.lstat()
                _capture_and_remove_plain_linux_file(member, state, info, holder=holder)
            elif posix_provenance is None:
                _capture_and_remove_file(member, state, holder=holder, expected_posix_identity=info)
            else:
                assert info is not None
                mark = posix_provenance.get(entry["path"])
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _darwin_member_provenance(member, info) != mark:
                    _fail("foreign-content-conflict", "a directory member changed native metadata before capture")

                def check_captured(path: Path, captured: os.stat_result) -> bool:
                    return _darwin_member_provenance(path, captured, checksum=entry["checksum"]) == mark

                _capture_and_remove_file(
                    member, state, holder=holder, expected_posix_identity=info, check_captured=check_captured,
                )
    except RetainedObjectError:
        # Preserve the primary retained path (possibly holder/original) and
        # its evidence instead of replacing it with a failed rmdir diagnostic.
        holder = None
        raise
    except BaseException as primary:
        # Keep the in-flight error primary; a failed release is only a note.
        if holder is not None:
            assert identity is not None
            pending, holder = holder, None
            try:
                _release_removal_holder(pending, identity)
            except RetainedObjectError as retained:
                # Callers and receipts record retained_refs; surface the
                # retained holder and chain the original error as the cause.
                _add_note(
                    retained,
                    f"raised while handling original error: {primary!r}",
                )
                raise retained from primary
            except Exception as release_error:
                _add_note(
                    primary,
                    f"removal holder release also failed: {release_error!r}",
                )
        raise
    finally:
        if holder is not None:
            assert identity is not None
            _release_removal_holder(holder, identity)


def _check_posix_identity(
    info: os.stat_result | None, before: Mapping[str, Any], *, single_link: bool = False,
) -> None:
    if info is None:
        return
    if (
        os.name != "posix" or before["type"] != "file"
        or not isinstance(info, os.stat_result)
        or not stat.S_ISREG(info.st_mode) or info.st_nlink < 1 or not info.st_ino
    ):
        _fail("invalid-argument", "POSIX identity proof requires a regular file")
    if single_link and info.st_nlink != 1:
        _fail("invalid-argument", "POSIX removal identity proof requires a single-link regular file")


def remove_reference(
    path: Path, expected: Mapping[str, Any], *, scope: Path,
    expected_windows_digest: str | None = None,
    expected_windows_mode: int | None = None,
    expected_windows_identity: str | None = None,
    expected_posix_identity: os.stat_result | None = None,
    expected_live: os.stat_result | None = None,
    expected_posix_tree_permissions: Mapping[str, list[int]] | None = None,
    expected_posix_tree_provenance: Mapping[str, str] | None = None,
    expected_posix_tree_identities: Mapping[str, str] | None = None,
    expected_darwin_provenance: tuple[str | None] | None = None,
    require_plain_linux_acl: bool = False,
    before_withdrawal: Callable[[], None] | None = None,
    before_cutover: Callable[[], None] | None = None,
    before_dispose: _DisposalGuard | None = None,
    on_commit: Callable[[], None] | None = None,
) -> None:
    """Remove only the captured entries; concurrent additions are retained.

    Callers preserve the original first. The read-only ``before_withdrawal``
    guard runs after validation and before withdrawal.
    For an identity-bound file, ``before_cutover`` rechecks durable evidence
    after the final bytes check. A file's ``on_commit`` runs after verified
    withdrawal while the original is still held. Before disposal, hold and
    recheck the supplied completion proof. Without that proof callback the
    cutover guard, if supplied, runs again after the witness.
    This is a single-controller operation, not a cross-process transaction:
    partial removal is reported, never hidden.
    """
    target = _target_in_scope(path, scope)
    before = _expect_state(expected)
    if before_cutover is not None and (
        before["type"] != "file" or expected_posix_identity is None and expected_windows_identity is None
    ):
        _fail("invalid-argument", "a durable cutover guard requires an identity-bound file")
    if on_commit is not None and before["type"] != "file":
        _fail("invalid-argument", "a removal witness requires an existing file")
    if before_dispose is not None and (before_cutover is None or on_commit is None):
        _fail("invalid-argument", "a disposal proof requires an identity-bound removal witness")
    _check_posix_identity(expected_posix_identity, before, single_link=True)
    if expected_live is not None and (
        before["type"] != "file" or not isinstance(expected_live, os.stat_result)
        or not expected_live.st_ino or not stat.S_ISREG(expected_live.st_mode)
        or expected_windows_identity is not None
    ):
        _fail("invalid-argument", "a live file identity requires an ordinary file withdrawal")
    if require_plain_linux_acl and (
        not sys.platform.startswith("linux") or before["type"] not in {"file", "directory"}
        or (before["type"] == "file" and expected_posix_identity is None)
    ):
        _fail("invalid-argument", "Linux ACL validation requires a Linux tree or the approved file identity")
    if expected_darwin_provenance is not None and (
        sys.platform != "darwin" or before["type"] != "file" or expected_posix_identity is None
    ):
        _fail("invalid-argument", "Darwin file provenance requires the approved single-link original")
    if expected_posix_tree_permissions is not None and (os.name != "posix" or before["type"] != "directory"):
        _fail("invalid-argument", "POSIX tree permissions require an existing directory")
    if expected_posix_tree_provenance is not None and (
        sys.platform != "darwin" or expected_posix_tree_permissions is None
        or not expected_posix_tree_provenance.keys() <= expected_posix_tree_permissions.keys()
    ):
        _fail("invalid-argument", "Darwin tree provenance requires the exact bound directory members")
    if expected_posix_tree_identities is not None and (
        expected_posix_tree_provenance is None or expected_posix_tree_permissions is None
        or expected_posix_tree_identities.keys() != expected_posix_tree_permissions.keys()
    ):
        _fail("invalid-argument", "Darwin tree identities require the exact bound directory members")
    if expected_windows_digest is not None or expected_windows_mode is not None or expected_windows_identity is not None:
        if (
            os.name != "nt" or before["type"] != "file"
            or expected_windows_digest is None or expected_windows_mode is None or expected_windows_identity is None
        ):
            _fail("invalid-argument", "Windows removal requires the approved file ID, mode and ACL")
        _check_windows_mode(expected_windows_mode)
        _remove_windows_file(
            target, before["checksum"], expected_windows_digest, expected_windows_mode, expected_windows_identity,
            before_withdrawal=before_withdrawal, before_cutover=before_cutover, before_dispose=before_dispose,
            on_commit=on_commit,
        )
        return
    if before["type"] == "directory":
        current, entries = directory_snapshot(target)
    else:
        current, entries = snapshot(target), []
    if current != before:
        _fail("state-conflict", "owned removal target changed before execution")
    if before["type"] == "absent":
        return
    if expected_posix_tree_provenance is not None:
        member_ids = {} if expected_posix_tree_identities is not None else None
        observed = _snapshot_posix_tree_permissions(target, member_identities=member_ids)
        if (
            observed != (before, expected_posix_tree_permissions, expected_posix_tree_provenance)
            or member_ids != expected_posix_tree_identities
        ):
            _fail("state-conflict", "directory bytes, identity or native metadata changed before removal")
    elif (
        expected_posix_tree_permissions is not None and not require_plain_linux_acl
        and _posix_tree_permissions(target) != expected_posix_tree_permissions
    ):
        _fail("state-conflict", "directory permissions changed before removal")
    if before_withdrawal is not None:
        before_withdrawal()
        if before["type"] == "file" and snapshot(target) != before:
            _fail("state-conflict", "owned removal target changed before withdrawal")
    if require_plain_linux_acl and before["type"] == "directory":
        observed, permissions, _ = _snapshot_posix_tree_permissions(target, require_plain_linux_acl=True)
        if observed != before or expected_posix_tree_permissions is not None and permissions != expected_posix_tree_permissions:
            _fail("state-conflict", "directory bytes or permissions changed before removal")
    try:
        if before["type"] == "file":
            if require_plain_linux_acl:
                assert expected_posix_identity is not None
                if expected_live is not None:
                    _require_same_observation(expected_live, expected_posix_identity)
                _capture_and_remove_plain_linux_file(
                    target, before, expected_posix_identity, before_cutover=before_cutover,
                    before_dispose=before_dispose, on_commit=on_commit,
                )
            elif expected_darwin_provenance is not None:
                assert expected_posix_identity is not None
                mark, = expected_darwin_provenance
                if _darwin_member_provenance(target, expected_posix_identity) != mark:
                    _fail("state-conflict", "file provenance changed before removal")
                _capture_and_remove_file(
                    target, before, expected_posix_identity=expected_posix_identity,
                    expected_live=expected_live,
                    check_captured=lambda held, info: _darwin_member_provenance(held, info, checksum=before["checksum"]) == mark,
                    before_cutover=before_cutover, before_dispose=before_dispose, on_commit=on_commit,
                )
            else:
                _capture_and_remove_file(
                    target, before, expected_posix_identity=expected_posix_identity,
                    expected_live=expected_live, before_cutover=before_cutover, before_dispose=before_dispose,
                    on_commit=on_commit,
                )
            return
        if expected_posix_tree_identities is not None:
            _check_darwin_tree_member_identity(target.lstat(), expected_posix_tree_identities, ".")
        _remove_directory_files(
            target, entries, expected_posix_tree_permissions, expected_posix_tree_provenance, expected_posix_tree_identities,
            require_plain_linux_acl=require_plain_linux_acl,
        )
        directories = sorted(
            (entry for entry in entries if entry["type"] == "directory"),
            key=lambda entry: len(Path(entry["path"]).parts),
            reverse=True,
        )
        for entry in directories:
            member = _target_in_scope(target / entry["path"], target)
            info = _lstat(member)
            if info is None or not stat.S_ISDIR(info.st_mode):
                _fail(
                    "foreign-content-conflict",
                    "a captured directory changed during owned removal",
                )
            _check_darwin_tree_member_identity(info, expected_posix_tree_identities, entry["path"])
            if (
                expected_posix_tree_permissions is not None
                and _posix_metadata(info) != expected_posix_tree_permissions[entry["path"]]
            ):
                _fail("state-conflict", "a directory member changed permissions before removal")
            if require_plain_linux_acl:
                _require_plain_linux_entry_acl(member, info, directory=True)
            if expected_posix_tree_provenance is None:
                member.rmdir()
            else:
                _remove_darwin_directory(member, info, expected_posix_tree_provenance.get(entry["path"]))
        if expected_posix_tree_permissions is not None or require_plain_linux_acl:
            info = target.lstat()
            _check_darwin_tree_member_identity(info, expected_posix_tree_identities, ".")
            if expected_posix_tree_permissions is not None and _posix_metadata(info) != expected_posix_tree_permissions["."]:
                _fail("state-conflict", "directory permissions changed before removal")
        if require_plain_linux_acl:
            _require_plain_linux_entry_acl(target, info, directory=True)
        if expected_posix_tree_provenance is None:
            target.rmdir()
        else:
            _remove_darwin_directory(target, info, expected_posix_tree_provenance.get("."))
    except OSError:
        _fail(
            "foreign-content-conflict",
            "owned removal stopped; unapproved or unavailable entries were retained",
        )



def _report_publication(
    target: Path, identity: os.stat_result | None, on_commit: Callable[[os.stat_result], None],
) -> None:
    observed = _lstat(_canonical(target))
    if identity is None or observed is None or not observed.st_ino or not os.path.samestat(identity, observed):
        _fail("preservation-failed", "the published object's identity cannot be proved", exit_code=3)
    on_commit(observed)


def _replace_directory(
    source: Path,
    source_state: dict[str, Any],
    destination: Path,
    before: dict[str, Any],
    *,
    restore_root_mode: bool = False,
    retired_path: Path | None = None,
    expected_live: os.stat_result | None = None,
    before_withdrawal: Callable[[], None] | None = None,
    before_publish: Callable[[], None] | None = None,
    on_commit: Callable[[os.stat_result], None] | None = None,
    replacement_backup: _BoundReplacementBackup | None = None,
    darwin_source: _DarwinCutoverObservation | None = None,
) -> None:
    """Controlled directory replacement behind an already verified backup.

    The complete candidate is staged in the target's parent and read back
    first, the before-state is re-verified, and only then is the original
    set aside and the candidate moved in. Guarded launcher replacements keep
    the exact withdrawn tree in private custody; neither copy is discarded.
    No cross-process or multi-resource transaction is claimed.
    """
    parent = destination.parent
    if replacement_backup is not None:
        retired = replacement_backup.custody
    elif retired_path is not None:
        retired = _retired_sibling(destination, retired_path)
    else:
        retired = _fresh_sibling(parent, ".sbtd-migration-retired-")
    stage = (
        contextlib.nullcontext((*_stage_tree(source, source_state, parent), None, None, None))
        if darwin_source is None else _stage_darwin_tree(darwin_source, source_state, parent)
    )
    with stage as (staging, created, staged_identity, prepare_publish, verify_published), contextlib.ExitStack() as held:
        holder_fd = check_custody = recheck_live = None
        live_seal: dict[str, Any] | None = None
        captured_seal: dict[str, Any] | None = None
        locator_payload = None

        def move_original(*, restore: bool = False) -> None:
            if holder_fd is None:
                rename_directory_exclusive(*(retired, destination) if restore else (destination, retired))
            elif restore:
                _rename_posix_entry(Path(retired.name), destination, from_fd=holder_fd)
            else:
                _rename_posix_entry(destination, Path(retired.name), to_fd=holder_fd)

        def remove_stage() -> None:
            _remove_staging(staging, created, expected_identity=staged_identity)

        try:
            mode = None
            if darwin_source is None:
                mode = stat.S_IMODE(source.lstat().st_mode)
                staged_identity = staging.lstat()
            if snapshot(destination) != before:
                _fail(
                    "state-conflict",
                    "install target changed while the replacement was staged",
                )
            if before_withdrawal is not None:
                before_withdrawal()
            if replacement_backup is not None:
                assert expected_live is not None
                replacement_backup.recheck()
                holder_fd, check_custody, locator_payload = held.enter_context(_hold_replacement_custody(replacement_backup))
                if os.name == "nt":
                    live_seal = {}
                    identity, recheck_live = _bind_replacement_tree(destination, before, windows_seal=live_seal)
                    _require_same_observation(expected_live, identity)
                replacement_backup.recheck()
                if recheck_live is not None:
                    recheck_live()
                check_custody()
            if expected_live is not None:
                _require_same_observation(expected_live, _lstat(destination))
        except (ContractError, OSError, RuntimeError):
            remove_stage()
            raise
        try:
            move_original()
        except FileExistsError as exc:
            remove_stage()
            raise RetainedObjectError(retired) from exc
        except OSError as error:
            remove_stage()
            if replacement_backup is not None and error.errno == errno.EXDEV:
                _fail("cross-volume-custody", "the filesystem refused custody rename; the live package was preserved")
            _fail(
                "write-failed",
                "directory replacement could not set the original aside; the original was preserved",
            )
        captured = None
        check_captured = None

        def check_original_in_custody() -> None:
            if check_custody is not None:
                if check_captured is None:
                    _fail("original-unavailable", "the withdrawn package was not verified", exit_code=3)
                check_captured()
                check_custody()

        def check_recovery() -> None:
            assert replacement_backup is not None
            replacement_backup.recheck()
            check_original_in_custody()

        def report_unreturned_original(*, keep_stage: bool = False) -> NoReturn:
            paths = [retired]
            if _lstat(destination) is not None:
                paths.append(destination)
            if keep_stage:
                raise RetainedObjectError(*paths, staging)
            try:
                remove_stage()
            except RetainedObjectError as error:
                retained = RetainedObjectError(*paths)
                retained.retained_refs.extend(error.retained_refs)
                raise retained from error
            raise RetainedObjectError(*paths)

        def return_unpublished_original() -> None:
            try:
                check_original_in_custody()
                move_original(restore=True)
            except (ContractError, OSError, RuntimeError):
                report_unreturned_original(keep_stage=replacement_backup is not None)

        try:
            if expected_live is not None:
                captured = _lstat(retired)
                _require_same_observation(expected_live, captured, identity_only=True)
            if check_custody is not None:
                captured_seal = {} if live_seal is not None else None
                measured, check_captured = _bind_replacement_tree(retired, before, windows_seal=captured_seal)
                if captured_seal is not None and live_seal is not None and (
                    captured_seal["members_sha256"] != live_seal["members_sha256"]
                ):
                    check_captured = None  # Do not adopt changed members for compensation.
                    _fail("state-conflict", "Windows package members changed during withdrawal")
                _require_same_observation(captured, measured)
                check_custody()
                assert replacement_backup is not None
                replacement_backup.recheck()
            elif snapshot(retired) != before:
                _fail(
                    "foreign-content-conflict",
                    "the set-aside original changed during replacement",
                )
            if captured is not None:
                _require_same_observation(captured, _lstat(retired))
            if before_publish is not None:
                before_publish()
            if prepare_publish is not None:
                prepare_publish(restore_root_mode)
            if replacement_backup is not None:
                check_recovery()
        except (ContractError, OSError, RuntimeError):
            if _lstat(destination) is None:
                return_unpublished_original()
            elif _lstat(retired) is not None:
                report_unreturned_original()
            remove_stage()
            raise
        try:
            rename_directory_exclusive(staging, destination)
        except OSError:
            if _lstat(destination) is not None:
                raise RetainedObjectError(retired, staging, destination) from None
            return_unpublished_original()
            remove_stage()
            _fail(
                "write-failed",
                "directory replacement failed before commit; the original was restored",
            )
        if verify_published is not None:
            try:
                verify_published(destination)
            except (ContractError, OSError, RuntimeError) as error:
                raise RetainedObjectError(retired, destination) from error
        elif snapshot(destination) != source_state:
            damaged: Path | None = None
            try:
                damaged = _fresh_sibling(parent, ".sbtd-migration-damaged-")
                rename_directory_exclusive(destination, damaged)
                move_original(restore=True)
            except OSError:
                retained = [retired, destination]
                if damaged is not None:
                    retained.append(damaged)
                raise RetainedObjectError(*retained) from None
            raise RetainedObjectError(damaged)
        # Only the verified new inode takes the backup's mode on restore.
        if mode is not None and os.name == "posix" and (restore_root_mode or not mode & stat.S_IWUSR):
            try:
                fd = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    if not os.path.samestat(staged_identity, os.fstat(fd)):
                        raise RetainedObjectError(retired, destination)
                    os.fchmod(fd, mode)
                finally:
                    os.close(fd)
            except OSError as exc:
                raise RetainedObjectError(retired, destination) from exc
        if on_commit is not None:
            try:
                _report_publication(destination, staged_identity, on_commit)
            except (ContractError, OSError, RuntimeError) as error:
                raise RetainedObjectError(retired, destination) from error
        if check_custody is not None:
            # Neither proof can freeze a tree against another privileged
            # writer. Preserve the complete native original, not its residue.
            assert replacement_backup is not None and check_captured is not None
            try:
                if captured_seal is not None:
                    assert locator_payload is not None
                    proof = replacement_custody_path(replacement_backup.path).with_name("member-proof.json")
                    # Seal the withdrawal observation, never a new scan after publication.
                    save_document(proof, {
                        "schema_version": 1, "binding_sha256": _bytes_checksum(locator_payload), **captured_seal,
                    }, private_root=replacement_backup.private_root, before_publish=check_recovery)
                else:
                    check_recovery()
            except (ContractError, OSError, RuntimeError) as error:
                raise RetainedObjectError(retired) from error
            return
        # Recheck and remove only the captured old entries. A changed set-aside
        # tree is retained and reported; recursive deletion would erase new work.
        try:
            discard_withdrawn_directory(
                retired, before, scope=parent, expected_live=captured,
            )
        except (ContractError, OSError) as error:
            if isinstance(error, RetainedObjectError):
                raise
            raise RetainedObjectError(retired) from None


# ---------------------------------------------------------------------------
# Staged atomic file commits
# ---------------------------------------------------------------------------


def _verify_posix_permissions(
    info: os.stat_result | None, owner: tuple[int, int], mode: int,
) -> None:
    if (
        info is None or not stat.S_ISREG(info.st_mode)
        or (info.st_uid, info.st_gid) != owner or stat.S_IMODE(info.st_mode) != mode
    ):
        _fail("preservation-failed", "file owner, group or mode does not match the approved permissions", exit_code=3)


def _replay_posix_owner(fd: int, uid: int, gid: int) -> None:
    info = os.fstat(fd)
    if uid != os.geteuid() or info.st_uid != uid:
        _fail("posix-ownership-unproven", "the original owner cannot be replayed without elevation")
    if info.st_gid != gid:
        if gid != os.getegid() and gid not in os.getgroups():
            _fail("posix-ownership-unproven", "the original group cannot be replayed without elevation")
        try:
            os.fchown(fd, -1, gid)
        except OSError:
            _fail("posix-ownership-unproven", "the original group cannot be replayed")


def _replay_posix_metadata(
    fd: int, expected: list[int], *, before_mode: Callable[[], None] | None = None,
) -> None:
    uid, gid, mode = expected
    info = os.fstat(fd)
    if stat.S_IFMT(info.st_mode) != stat.S_IFMT(mode):
        _fail("state-conflict", "a staged directory member has the wrong type")
    if before_mode is not None and info.st_gid != gid:
        before_mode()
    _replay_posix_owner(fd, uid, gid)
    if before_mode is not None:
        before_mode()
    os.fchmod(fd, stat.S_IMODE(mode))
    if _posix_metadata(os.fstat(fd)) != expected:
        _fail("posix-ownership-unproven", "staged directory permissions differ from the approved permissions")


def _stage(
    parent: Path, content: bytes, *, mode: int | None = None, posix_owner: tuple[int, int] | None = None,
    darwin_acl: bool = False, darwin_stage: _HeldDarwinPath | None = None,
) -> str:
    if darwin_stage is not None:
        # Keep the file at its creation mode through the caller's publication gate.
        remaining = memoryview(content)
        while remaining:
            darwin_stage.recheck()
            try:
                written = os.write(darwin_stage.fd, remaining[:_CHUNK])
            except OSError:
                _fail("write-failed", "staged write cannot be prepared")
            if not written:
                _fail("write-failed", "staged write made no progress")
            remaining = remaining[written:]
        darwin_stage.recheck()
        return str(darwin_stage.path)
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=".sbtd-migration-", dir=parent)
    except OSError:
        _fail("write-failed", "staged write cannot be prepared")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            fd = handle.fileno()
            if darwin_acl:
                _require_darwin_acl_absent(fd)
            if posix_owner is not None:
                _replay_posix_owner(fd, *posix_owner)
            handle.write(content)
            handle.flush()
            if mode is not None:
                os.fchmod(fd, mode)
                if posix_owner is not None:
                    _verify_posix_permissions(os.fstat(fd), posix_owner, mode)
            os.fsync(fd)
    except ContractError:
        _unlink_quiet(Path(temporary))
        raise
    except OSError:
        _unlink_quiet(Path(temporary))
        _fail("write-failed", "staged write cannot be prepared")
    return temporary


def _stage_copy(
    source: Path, parent: Path, *, darwin_stage: _HeldDarwinPath | None = None,
    darwin_private_root: Path | None = None,
) -> str:
    """Stream one verified source file into a same-directory staging file."""
    if darwin_stage is not None:
        assert darwin_private_root is not None
        with (
            _open_private_darwin_file(source, darwin_private_root) as reader,
            os.fdopen(darwin_stage.fd, "wb", buffering=0, closefd=False) as writer,
        ):
            while chunk := reader.read(_CHUNK):
                darwin_stage.recheck()
                if writer.write(chunk) != len(chunk):
                    _fail("write-failed", "copy did not accept the complete chunk")
        return str(darwin_stage.path)
    temporary: str | None = None
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=".sbtd-migration-", dir=parent)
        with (
            open_regular_file(source, "migration file") as source_handle,
            os.fdopen(descriptor, "wb") as target_handle,
        ):
            while chunk := source_handle.read(_CHUNK):
                target_handle.write(chunk)
            target_handle.flush()
            os.fsync(target_handle.fileno())
    except TaskDataError:
        if temporary is not None:
            _unlink_quiet(Path(temporary))
        _fail("read-failed", "file cannot be read safely")
    except OSError:
        if temporary is not None:
            _unlink_quiet(Path(temporary))
        _fail("write-failed", "staged write cannot be prepared")
    return temporary  # type: ignore[return-value]


def _require_windows_checkpoint_candidate(handle: int, fd: int) -> None:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or _is_reparse(info) or info.st_nlink != 1:
        _fail("state-conflict", "the Windows checkpoint candidate is not a single-link regular file")
    try:
        with _retirement_permissions._current_user_sid() as user:
            # Privacy alone would also allow a DACL that prevents the next read.
            if _win32_acl_private(handle, user, [], owner_full_control=True):
                return
    except (ContractError,) + _WIN32_FAILURES:
        pass
    _fail("privacy-unproven", "the Windows checkpoint candidate is no longer proven private and readable")


def _save_private_windows_file(
    target: Path, payload: bytes, *, expected: Mapping[str, Any] | None = None,
    before_publish: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Publish verified bytes on a protected handle; immutable by default.

    Expected-state writes require the caller's private writer lock. The two
    renames are not a single transaction; an interrupted cutover leaves the
    original in the reserved sibling until explicit reconciliation.
    """
    if os.name != "nt":
        _fail("privacy-unproven", "native Windows file privacy is unavailable")
    before = _expect_state(expected) if expected is not None else _ABSENT
    if before["type"] == "directory":
        _fail("invalid-argument", "a private Windows file cannot replace a directory")
    replace = before["type"] == "file"

    permissions = _retirement_permissions
    destination = _canonical(target)
    held = None
    if expected is not None:
        require_private_directory(destination.parent)
        held = _require_empty_windows_original_slot(destination)
        if (_lstat(destination) is not None) != replace:
            _fail("state-conflict", "the private Windows write target changed")
    guard = (
        _open_private_windows_file(destination, permissions._READ_DATA | permissions._DELETE, share=0)
        if replace else contextlib.nullcontext()
    )
    withdrawn = None
    try:
        with guard as original:
            if original is not None and _windows_handle_checksum(original[1]) != before["checksum"]:
                _fail("state-conflict", "the private Windows write target changed")
            checksum = _bytes_checksum(payload)
            stage = destination.with_name(".sbtd-migration-" + secrets.token_hex(16))
            post_publish_error: BaseException | None = None
            with _create_private_windows_file(stage) as (handle, fd):
                with os.fdopen(fd, "wb", closefd=False) as stream:
                    if stream.write(payload) != len(payload):
                        _fail("write-failed", "the private Windows file write was incomplete")
                    stream.flush()
                    os.fsync(fd)
                if _windows_handle_checksum(fd) != checksum:
                    _fail("preservation-failed", "the private Windows file differs on readback", exit_code=3)
                if before_publish is not None:
                    before_publish()
                if expected is not None:
                    require_private_directory(destination.parent)
                    _require_empty_windows_original_slot(destination)
                if original is not None:
                    assert held is not None
                    if not _private_windows_file_acl_proven(original[0]):
                        _fail("privacy-unproven", "the private Windows write target is no longer proven private")
                    if not os.fstat(original[1]).st_mode & stat.S_IWUSR:
                        _fail("write-failed", "the private Windows write target is read-only")
                    permissions._rename_handle(original[0], held)
                    withdrawn = held
                try:
                    if expected is not None:
                        _require_windows_checkpoint_candidate(handle, fd)
                    permissions._rename_handle(handle, destination)
                except BaseException:
                    if original is not None:
                        try:
                            permissions._rename_handle(original[0], destination)
                        except OSError:
                            pass  # Keep the original under its reserved name.
                        else:
                            withdrawn = None
                    raise
                if original is not None:
                    try:
                        if not _private_windows_file_acl_proven(original[0]):
                            _fail("privacy-unproven", "the withdrawn Windows original is no longer proven private")
                        # Zero desired access leaves the candidate's exclusive share mode intact.
                        published = Path(permissions._native_path(_canonical(destination)))
                        with _win32_open_entry(published, 0, directory=False) as (named, _):
                            if permissions._file_identity(named) != permissions._file_identity(handle):
                                _fail("state-conflict", "the published Windows checkpoint does not name the candidate")
                            _require_windows_checkpoint_candidate(handle, fd)
                            permissions._delete_handle(original[0], read_only=False)
                            withdrawn = None
                    except BaseException as error:
                        # Leave the public name alone. The original blocks reads and retries until reconciled.
                        post_publish_error = error
            if post_publish_error is not None:
                raise post_publish_error
    except BaseException as error:
        if withdrawn is not None:
            retained = _RetainedWindowsJournalError(withdrawn)
            if isinstance(error, RetainedObjectError):
                retained.retained_refs.extend(error.retained_refs)
            raise retained from None
        if isinstance(error, FileExistsError):
            _fail("state-conflict", "the private Windows file name is occupied and was preserved")
        if isinstance(error, OSError):
            _fail("write-failed", "the private Windows file could not be saved")
        raise
    return {"path": str(target), "state": {"type": "file", "checksum": checksum}}


def _check_windows_mode(mode: int | None) -> None:
    if mode is not None and (type(mode) is not int or not 0 <= mode <= 0o7777):
        _fail("invalid-argument", "Windows retirement mode is invalid")


def _windows_mode(path: Path) -> int:
    info = _lstat(path)
    if info is None or not stat.S_ISREG(info.st_mode):
        _fail("state-conflict", "Windows permission target is not an existing file")
    return stat.S_IMODE(info.st_mode)


def _windows_handle_checksum(fd: int) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    observed = hashlib.sha256()
    while chunk := os.read(fd, _CHUNK):
        observed.update(chunk)
    return observed.hexdigest()


def _require_windows_original(handle: int, fd: int, identity: str, mode: int, raw: bytes) -> None:
    permissions = _retirement_permissions
    info = os.fstat(fd)
    if (
        permissions._file_identity(handle) != identity
        or info.st_nlink != 1 or not stat.S_ISREG(info.st_mode) or _is_reparse(info)
        or stat.S_IMODE(info.st_mode) != mode or permissions._capture_file_permissions(handle) != raw
    ):
        _fail("state-conflict", "live Windows file identity, mode or permissions changed")


def _windows_disposal_cutoff(
    recheck: Callable[[], None] | None, held: Path, original: int, target: Path, candidate: int | None,
    verify_files: Callable[[], None],
) -> None:
    """Keep the observations used for permission proof across the final evidence callback."""
    if recheck is None:
        verify_files()
        return
    native = _retirement_permissions
    entries = ((held, original),) if candidate is None else ((held, original), (target, candidate))
    stamps = [native._basic_information(handle).ChangeTime for _, handle in entries]
    if not all(stamps):
        _fail("read-failed", "Windows disposal requires observable change times")
    verify_files()
    recheck()
    # ChangeTime detects drift but cannot substitute for the actual native descriptor.
    verify_files()
    for (path, handle), stamp in zip(entries, stamps):
        with _win32_open_entry(_canonical(path), 0, directory=False) as (named, _):
            if native._file_identity(named) != native._file_identity(handle):
                _fail("state-conflict", "a Windows disposal name no longer identifies its verified object")
        if native._basic_information(handle).ChangeTime != stamp:
            _fail("state-conflict", "Windows disposal metadata changed during the final evidence check")
    if candidate is None:
        _require_same_observation(None, _lstat(_canonical(target)))


@contextlib.contextmanager
def _hold_windows_original(
    target: Path, held: Path, checksum: str, raw: bytes, mode: int, identity: str,
) -> Iterator[tuple[int, int]]:
    """Move the verified original aside without releasing its exclusive handle."""
    permissions = _retirement_permissions
    with permissions._file(target, permissions._DELETE | permissions._READ_DATA, share=0) as (live, fd):
        if _windows_handle_checksum(fd) != checksum:
            _fail("state-conflict", "live Windows file bytes changed before publication")
        _require_windows_original(live, fd, identity, mode, raw)
        permissions._rename_handle(live, held)
        yield live, fd


def _windows_replay_stage(
    target: Path,
    content: bytes,
    raw: bytes,
    mode: int | None,
    *,
    before: dict[str, Any] | None = None,
    expected_identity: str | None = None,
    expected_mode: int | None = None,
    before_publish: Callable[[], None] | None = None,
    before_cutover: Callable[[], None] | None = None,
    before_dispose: _DisposalGuard | None = None,
    on_commit: Callable[[str], None] | None = None,
) -> None:
    if before is None and content:
        _fail("invalid-argument", "Windows permission probes must be empty")
    permissions = _retirement_permissions
    attributes, descriptor = permissions._file_permission_parts(raw, private_replay=True)
    raw = permissions._pack_file_permissions(attributes, descriptor)
    if mode is not None and bool(attributes & stat.FILE_ATTRIBUTE_READONLY) != (not mode & stat.S_IWUSR):
        _fail("state-conflict", "sealed Windows file mode and attributes disagree")
    checksum = _bytes_checksum(content)
    holder = _private_sibling(target.parent, ".sbtd-retirement-stage-")
    identity = holder.lstat()
    retained: list[Path] = []
    try:
        # Rehearse in the actual target parent, but never using the live name.
        destination = target if before is not None else target.with_name(holder.name + "-probe")
        if before is None and destination == target:
            _fail("state-conflict", "Windows permission probe name conflicts with its target")
        staged = holder / "candidate"
        try:
            os.close(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError:
            _fail("write-failed", "a private empty Windows candidate could not be created")
        opened = published = False
        guard_failure: OSError | None = None
        try:
            assert_private_file(staged)
            access = (
                permissions._DELETE | permissions._WRITE_DAC | permissions._WRITE_OWNER
                | permissions._READ_DATA | permissions._GENERIC_WRITE
            )
            with permissions._file(staged, access, share=1) as (handle, fd):
                opened = True
                try:
                    permissions._apply_permissions(handle, fd, descriptor)
                    os.lseek(fd, 0, os.SEEK_SET)
                    remaining = memoryview(content)
                    while remaining:
                        written = os.write(fd, remaining[:_CHUNK])
                        if not written:
                            _fail("write-failed", "Windows staged write made no progress")
                        remaining = remaining[written:]
                    # Data writes can set Archive; replay the recorded attributes after writing.
                    permissions._set_file_attributes(handle, attributes)
                    os.fsync(fd)
                    if _windows_handle_checksum(fd) != checksum:
                        _fail("preservation-failed", "Windows staged file bytes differ", exit_code=3)
                    permissions._verify_staged(staged, raw)
                    if mode is not None and _windows_mode(staged) != mode:
                        _fail("preservation-failed", "Windows staged read-only attribute differs", exit_code=3)
                    if before_publish is not None:
                        try:
                            before_publish()
                        except OSError as error:
                            guard_failure = error
                            raise
                    if permissions._capture_file_permissions(handle) != raw:
                        _fail("state-conflict", "staged Windows file permissions changed before publication")
                    candidate_identity = permissions._file_identity(handle)
                    held = holder / "original"
                    if before is not None and before["type"] == "file":
                        assert expected_identity is not None and expected_mode is not None
                        guard = _hold_windows_original(
                            target, held, before["checksum"], raw, expected_mode, expected_identity,
                        )
                    else:
                        guard = contextlib.nullcontext()
                    with guard as original:
                        try:
                            if before_cutover is not None:
                                try:
                                    before_cutover()
                                except OSError as error:
                                    guard_failure = error
                                    raise
                                assert original is not None and expected_identity is not None and expected_mode is not None
                                _require_windows_original(*original, expected_identity, expected_mode, raw)
                            if original is not None and permissions._capture_file_permissions(handle) != raw:
                                _fail("state-conflict", "staged Windows file permissions changed while verifying the original")
                            permissions._rename_handle(handle, _canonical(destination))
                        except BaseException:
                            if original is not None:
                                try:
                                    # The no-overwrite rename cannot displace a concurrent creator.
                                    permissions._rename_handle(original[0], target)
                                except OSError:
                                    retained.append(held)
                            raise
                        staged = destination  # Cleanup must follow the held handle to its new name.
                        published = before is not None
                        if original is not None:
                            retained.append(held)
                        if published:
                            retained.append(destination)
                        # Reopen the public name while the staging handle still denies writes and deletes.
                        with permissions._file(destination, permissions._READ_DATA) as (reopened, reopened_fd):
                            published_identity = permissions._file_identity(reopened)
                            if (
                                published_identity != candidate_identity
                                or _windows_handle_checksum(reopened_fd) != checksum
                                or (mode is not None and stat.S_IMODE(os.fstat(reopened_fd).st_mode) != mode)
                                or permissions._capture_file_permissions(reopened) != raw
                            ):
                                _fail("preservation-failed", "published Windows file readback differs", exit_code=3)
                        if published:
                            if on_commit is not None:
                                on_commit(published_identity)
                            # Subsequent errors concern retained originals, not the verified publication.
                            retained.remove(destination)
                        if original is not None:
                            live, live_fd = original
                            if before_cutover is not None and before_dispose is None:
                                before_cutover()
                            with before_dispose() if before_dispose is not None else _NO_DISPOSAL_GUARD as recheck:
                                def verify_files() -> None:
                                    if before_cutover is not None and permissions._capture_file_permissions(handle) != raw:
                                        _fail("state-conflict", "published Windows file permissions changed before original disposal")
                                    _require_windows_original(live, live_fd, expected_identity, expected_mode, raw)
                                _windows_disposal_cutoff(recheck, held, live, destination, handle, verify_files)
                                permissions._delete_handle(live, read_only=not expected_mode & stat.S_IWUSR)
                            retained.remove(held)
                finally:
                    if not published:
                        try:
                            permissions._delete_handle(handle, read_only=not os.fstat(fd).st_mode & stat.S_IWUSR)
                        except OSError:
                            retained.append(staged)
                            raise
            if before is None:
                try:
                    if _lstat(destination) is not None:
                        retained.append(destination)
                except ContractError:
                    retained.append(destination)
            else:
                retained.clear()
        except OSError as error:
            if error is guard_failure:
                raise
            if before is None:
                _fail("permissions-unproven", "exclusive Windows publication could not be proved", exit_code=3)
            if isinstance(error, FileExistsError):
                _fail("state-conflict", "target appeared during a no-overwrite Windows create")
            _fail("write-failed", "Windows file staging or publication failed")
        finally:
            if not opened:
                _unlink_quiet(staged)
    finally:
        # Record retained paths only after native sharing guards close.
        if all(path.parent != holder for path in retained):
            try:
                _release_removal_holder(holder, identity)
            except RetainedObjectError:
                if not retained:
                    raise
                retained.append(holder)
        if retained:
            raise RetainedObjectError(*retained) from None


def preflight_windows_permissions(target: Path, raw: bytes) -> None:
    """Prove native ACL replay and exclusive sibling publication without touching the target."""
    if os.name != "nt":
        _fail("invalid-argument", "native Windows replay requires Windows")
    _windows_replay_stage(_canonical(target), b"", raw, None)


def preflight_posix_permissions(
    target: Path, owner: tuple[int, int] | None, mode: int | None, *,
    expected_darwin_provenance: tuple[str | None] | None = None,
    require_plain_linux_acl: bool = False,
) -> None:
    """Rehearse ordinary file creation and any bound permissions before retirement."""
    if os.name != "posix":
        _fail("invalid-argument", "POSIX permission preflight requires a POSIX filesystem")
    if expected_darwin_provenance is not None and sys.platform != "darwin":
        _fail("invalid-argument", "Darwin provenance preflight requires a Darwin filesystem")
    if require_plain_linux_acl and not sys.platform.startswith("linux"):
        _fail("invalid-argument", "Linux POSIX ACL preflight requires a Linux filesystem")
    parent = _canonical(target).parent
    darwin_acl = sys.platform == "darwin"
    holder = _private_sibling(parent, ".sbtd-retirement-proof-", darwin_acl=darwin_acl)
    identity = holder.lstat()
    try:
        staged = Path(_stage(holder, b"", mode=mode, posix_owner=owner, darwin_acl=darwin_acl))
        try:
            if expected_darwin_provenance is not None and _darwin_member_provenance(
                staged, staged.lstat(),
            ) != expected_darwin_provenance[0]:
                _fail("tree-permissions-unproven", "ordinary file creation cannot reproduce the original Darwin provenance")
            if require_plain_linux_acl:
                _require_plain_linux_file_acl(staged)
        finally:
            staged.unlink()
    finally:
        _release_removal_holder(holder, identity)


def _preflight_posix_tree_permissions(
    target: Path, expected: Mapping[str, list[int]], *, provenance: Mapping[str, str] | None = None,
    require_plain_linux_acl: bool = False,
) -> None:
    """Rehearse permission replay and the actual rollback publication move."""
    parent = _canonical(target).parent
    holder = _private_sibling(
        parent, ".sbtd-retirement-proof-", darwin_acl=sys.platform == "darwin" and provenance is not None,
    )
    identity = holder.lstat()
    probe = holder / "entry"
    modes = {
        (tuple(value), provenance.get(member) if provenance is not None else None)
        for member, value in expected.items()
    }
    try:
        for (uid, gid, mode), mark in modes:
            permissions = [uid, gid, mode]
            published: tuple[Path, os.stat_result] | None = None
            directory = stat.S_ISDIR(mode)
            if directory:
                probe.mkdir(mode=0o700)
            try:
                flags = os.O_DIRECTORY | os.O_RDONLY if directory else os.O_CREAT | os.O_EXCL | os.O_WRONLY
                fd = os.open(probe, flags | os.O_NOFOLLOW, 0o600)
                try:
                    _replay_posix_metadata(fd, permissions)
                    if require_plain_linux_acl:
                        _require_plain_linux_acl(fd, directory=directory)
                    if provenance is not None and _require_plain_posix_permissions(fd, os.fstat(fd)) != mark:
                        _fail("tree-permissions-unproven", "fresh native objects do not reproduce the original provenance label")
                    if permissions == expected["."]:
                        # Rollback moves the fully permissioned root from
                        # inside its private holder into the target parent.
                        moved = _fresh_sibling(parent, ".sbtd-retirement-proof-")
                        probe_identity = os.fstat(fd)
                        rename_directory_exclusive(probe, moved)
                        published = moved, probe_identity
                        if provenance is not None and _require_plain_posix_permissions(fd, os.fstat(fd)) != mark:
                            _fail("tree-permissions-unproven", "exclusive publication changed the native provenance label")
                finally:
                    os.close(fd)
            finally:
                if published is not None:
                    _release_removal_holder(*published)
                elif directory:
                    probe.rmdir()
                else:
                    probe.unlink(missing_ok=True)
    except ContractError as error:
        if error.code != "posix-ownership-unproven":
            raise
        _fail("posix-tree-permissions-unproven", "directory ownership could not be replayed on the target filesystem")
    except OSError:
        _fail("posix-tree-permissions-unproven", "directory permissions or exclusive publication could not be proved")
    finally:
        _release_removal_holder(holder, identity)


def _replay_posix_tree_permissions(
    target: Path, expected: Mapping[str, list[int]], *,
    before_mode: Callable[[], None] | None = None, darwin_stage: _HeldDarwinPath | None = None,
) -> None:
    entries = [(".", "directory", target), *_tree_entries(target)]
    if {relative for relative, _, _ in entries} != expected.keys():
        _fail("state-conflict", "directory permission evidence differs from the staged footprint")
    # Children before parents; a restored root may permit less traversal.
    for relative, kind, member in reversed(entries):
        if darwin_stage is not None and relative == ".":
            # Keep the root private until the descendants have been verified.
            continue
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if kind == "directory":
            flags |= os.O_DIRECTORY
        if darwin_stage is None:
            fd = os.open(member, flags)
            try:
                _replay_posix_metadata(fd, expected[relative], before_mode=before_mode)
            finally:
                os.close(fd)
            continue
        with _open_private_darwin_directory(member.parent, darwin_stage) as (parent, recheck):
            fd = os.open(member.name, flags, dir_fd=parent)
            try:

                def guard() -> None:
                    info = os.fstat(fd)
                    _prove_private_darwin_member(fd, info)
                    if info.st_mode & 0o077:
                        _fail("privacy-unproven", "a staged Darwin tree member lost its private mode")
                    recheck()
                    _require_same_observation(info, _entry_at(parent, member.name))

                _replay_posix_metadata(fd, expected[relative], before_mode=guard)
            finally:
                os.close(fd)


def _restore_posix_directory(
    backup_ref: Mapping[str, Any], target: Path, expected: Mapping[str, list[int]],
    *, before_publish: Callable[[], None] | None = None, on_commit: Callable[[str], None] | None = None,
    provenance: Mapping[str, str] | None = None,
    require_plain_linux_acl: bool = False,
    darwin_private_root: Path | None = None,
) -> None:
    """Publish an absent cleanup directory only after private replay and readback."""
    source_path, state = _reference(backup_ref)
    source = _canonical(source_path)
    if before_publish is None:
        target = _canonical(target)
    else:
        _require_absent_cleanup_destination(target)
    darwin_acl = sys.platform == "darwin" and provenance is not None
    if not darwin_acl:
        require_private_directory(source.parent)
    occupied = _lstat(target) is not None
    if before_publish is not None and occupied:
        raise FileExistsError("the cleanup recovery destination is occupied")
    if os.name != "posix" or state["type"] != "directory" or occupied:
        _fail("state-conflict", "directory permission replay requires an absent POSIX target")
    replay_provenance = {} if require_plain_linux_acl else provenance
    holder = _private_sibling(target.parent, ".sbtd-retirement-stage-", darwin_acl=darwin_acl)
    identity = holder.lstat()
    retained = False
    try:
        with contextlib.ExitStack() as stack:
            held = candidate = recheck_source = stage_identity = None
            if darwin_acl:
                _, recheck_source = stack.enter_context(
                    _open_private_darwin_directory(source.parent, darwin_private_root or source.parent)
                )
                held = stack.enter_context(_hold_private_darwin_directory(holder, identity, holder))
                stage_path = holder / (".sbtd-migration-stage-" + secrets.token_hex(8))
                stage_identity = _mkdir_private_darwin(stage_path, held)
                candidate = stack.enter_context(_hold_private_darwin_directory(stage_path, stage_identity, held))
                staged, created = _stage_tree(source, state, holder, darwin_stage=candidate)
            else:
                staged, created = _stage_tree(source, state, holder)
            try:
                if candidate is not None:
                    if before_publish is not None:
                        before_publish()
                    assert recheck_source is not None
                    recheck_source()
                    candidate.recheck()
                    _apply_metadata(source, candidate.fd, preserve_mode=False)
                    _replay_posix_tree_permissions(staged, expected, darwin_stage=candidate)
                    candidate.recheck()
                else:
                    _apply_metadata(source, staged)
                    _replay_posix_tree_permissions(staged, expected)
                    if before_publish is not None:
                        before_publish()
                verify_publication = darwin_acl or before_publish is not None or require_plain_linux_acl
                if verify_publication:
                    staged_info = staged.lstat()
                    if held is not None:
                        _require_same_observation(stage_identity, staged_info, identity_only=True)
                    staged_identity = _posix_directory_identity(staged_info)
                    staged_state, staged_modes, staged_marks = _snapshot_posix_tree_permissions(
                        staged, expected_identity=staged_identity, require_plain_linux_acl=require_plain_linux_acl,
                    )
                    if candidate is None:
                        modes_match = staged_modes == expected
                    else:
                        modes_match = staged_modes.keys() == expected.keys() and all(
                            staged_modes[name] == mode for name, mode in expected.items() if name != "."
                        )
                    if staged_state != state or not modes_match or staged_marks != replay_provenance:
                        _fail("preservation-failed", "staged directory bytes or permissions differ from the pre-cleanup original", exit_code=3)
                    _require_same_observation(staged_info, _lstat(staged))
                if held is not None:
                    assert candidate is not None and recheck_source is not None
                    recheck_source()
                    _require_same_observation(staged_info, os.fstat(candidate.fd))
                    _replay_posix_metadata(candidate.fd, expected["."], before_mode=candidate.recheck)
                    _require_darwin_acl_absent(candidate.fd)
                    _require_same_observation(os.fstat(candidate.fd), _entry_at(held.fd, staged.name))
                    held.recheck()
                rename_directory_exclusive(staged, target)
            except BaseException as error:
                try:
                    _remove_staging(staged, created, expected_identity=stage_identity)
                except RetainedObjectError as leftover:
                    if before_publish is None or not isinstance(error, FileExistsError):
                        raise
                    retained = True
                    error.retained_refs = leftover.retained_refs
                raise
            if verify_publication:
                try:
                    published = target.lstat()
                    if _snapshot_posix_tree_permissions(
                        target, expected_identity=staged_identity, require_plain_linux_acl=require_plain_linux_acl,
                    ) != (state, expected, replay_provenance):
                        _fail("state-conflict", "published directory differs from the verified stage")
                    _require_same_observation(published, _lstat(target))
                    if on_commit is not None:
                        on_commit(_posix_directory_identity(published))
                except (ContractError, OSError, RuntimeError) as error:
                    raise RetainedObjectError(target, holder) from error
    except RetainedObjectError:
        retained = True
        raise
    except FileExistsError as error:
        if before_publish is not None and not retained:
            retained = True  # Dispose once without losing an observed no-write collision.
            try:
                _release_removal_holder(holder, identity)
            except RetainedObjectError as leftover:
                error.retained_refs = leftover.retained_refs
        raise
    finally:
        if not retained:
            _release_removal_holder(holder, identity)


def _remove_windows_file(
    target: Path, checksum: str, expected_digest: str, expected_mode: int, expected_identity: str,
    *, before_withdrawal: Callable[[], None] | None = None,
    before_cutover: Callable[[], None] | None = None,
    before_dispose: _DisposalGuard | None = None,
    on_commit: Callable[[], None] | None = None,
) -> None:
    permissions = _retirement_permissions
    raw = permissions.capture(target)
    if permissions.digest(raw) != expected_digest:
        _fail("state-conflict", "live Windows file permissions changed before removal")
    if _windows_mode(target) != expected_mode:
        _fail("state-conflict", "live Windows file mode changed before removal")
    _windows_replay_stage(target, b"", raw, expected_mode)
    if before_withdrawal is not None:
        before_withdrawal()
    holder = _private_sibling(target.parent, ".sbtd-migration-held-") if on_commit is not None else None
    identity = holder.lstat() if holder is not None else None
    held = holder / "original" if holder is not None else None
    withdrawn = False
    try:
        with contextlib.ExitStack() as stack:
            holder_handle = None
            if holder is not None:
                # Keep the holder's name bound without granting delete sharing.
                holder_handle, holder_fd = stack.enter_context(permissions._file(holder, share=0x03, directory=True))
                _require_same_observation(identity, os.fstat(holder_fd), identity_only=True)
            handle, fd = stack.enter_context(permissions._file(target, permissions._DELETE | permissions._READ_DATA, share=0))
            if _windows_handle_checksum(fd) != checksum:
                _fail("state-conflict", "retirement file bytes changed before Windows removal")
            if before_cutover is not None:
                before_cutover()
            _require_windows_original(handle, fd, expected_identity, expected_mode, raw)
            if on_commit is not None:
                assert holder_handle is not None and held is not None
                if not _private_windows_file_acl_proven(holder_handle):
                    _fail("privacy-unproven", "the Windows removal holder is no longer private")
                permissions._rename_handle(handle, _canonical(held))
                withdrawn = True
                try:
                    _require_same_observation(None, _lstat(_canonical(target)))
                except (ContractError, OSError):
                    # A collision leaves both names intact, never overwrites a new target.
                    permissions._rename_handle(handle, _canonical(target))
                    withdrawn = False
                    raise
                on_commit()
                if before_cutover is not None and before_dispose is None:
                    before_cutover()
                with before_dispose() if before_dispose is not None else _NO_DISPOSAL_GUARD as recheck:
                    def verify_files() -> None:
                        if not _private_windows_file_acl_proven(holder_handle):
                            _fail("privacy-unproven", "the Windows removal holder is no longer private")
                        with _win32_open_entry(_canonical(held), 0, directory=False) as (named, _):
                            if permissions._file_identity(named) != expected_identity:
                                _fail("state-conflict", "the Windows removal holder no longer names the original")
                        _require_same_observation(None, _lstat(_canonical(target)))
                        _require_windows_original(handle, fd, expected_identity, expected_mode, raw)
                    _windows_disposal_cutoff(recheck, held, handle, target, None, verify_files)
                    permissions._delete_handle(handle, read_only=not expected_mode & stat.S_IWUSR)
                withdrawn = False
            else:
                permissions._delete_handle(handle, read_only=not expected_mode & stat.S_IWUSR)
    except (ContractError, OSError) as error:
        if withdrawn:
            assert held is not None
            raise RetainedObjectError(held) from error
        if isinstance(error, OSError):
            _fail("write-failed", "the verified Windows file could not be removed")
        raise
    finally:
        if holder is not None and not withdrawn:
            assert identity is not None
            _release_removal_holder(holder, identity)
    if _lstat(_canonical(target)) is not None:
        _fail("preservation-failed", "Windows removal did not leave the target absent", exit_code=3)


def _verify_darwin_copy(fd: int, expected_checksum: str) -> os.stat_result:
    info = os.fstat(fd)
    _prove_private_darwin_member(fd, info)
    os.lseek(fd, 0, os.SEEK_SET)
    with os.fdopen(fd, "rb", closefd=False) as stream:
        if _hash_stream(stream) != expected_checksum:
            _fail("preservation-failed", "Darwin staged copy differs from its approved bytes", exit_code=3)
    _require_same_observation(info, os.fstat(fd))
    return info


def _commit_staged(
    target: Path,
    temporary: str,
    before: dict[str, Any],
    mode_source: Path | None,
    expected_checksum: str,
    *,
    expected_posix_identity: os.stat_result | None = None,
    expected_live: os.stat_result | None = None,
    staged_mode: int | None = None,
    staged_owner: tuple[int, int] | None = None,
    expected_darwin_provenance: tuple[str | None] | None = None,
    require_plain_linux_acl: bool = False,
    before_publish: Callable[[], None] | None = None,
    before_cutover: Callable[[], None] | None = None,
    on_commit: Callable[[os.stat_result], None] | None = None,
    swap_original: Callable[[], None] | None = None,
    darwin_stage: tuple[_HeldDarwinPath, _HeldDarwinPath] | None = None,
) -> None:
    """Atomic commit of a staged file against an expected before-state.

    An absent target uses a no-overwrite create. For an existing target,
    verify its expected state before atomic replacement; this is not CAS.
    Read the committed bytes back against ``expected_checksum``.
    """
    pending: str | None = temporary
    darwin_holder, darwin_file = darwin_stage if darwin_stage is not None else (None, None)
    mode_only_darwin = darwin_file is not None and staged_owner is None and staged_mode is not None
    try:
        if darwin_file is not None:
            darwin_file.recheck()
        if not mode_only_darwin and expected_darwin_provenance is None and _hash_file(Path(pending)) != expected_checksum:
            _fail(
                "preservation-failed",
                "staged candidate differs from its approved bytes; no publication occurred",
                exit_code=3,
            )
        if snapshot(target) != before:
            _fail("state-conflict", "target changed while the write was staged")
        if darwin_file is None:
            mode_info = None
            if staged_owner is not None:
                assert staged_mode is not None
                _verify_posix_permissions(_lstat(Path(pending)), staged_owner, staged_mode)
            elif mode_source is not None:
                mode_info = _lstat(mode_source)
            elif before["type"] == "file":
                mode_info = _lstat(target)
            if mode_info is not None:
                try:
                    os.chmod(pending, stat.S_IMODE(mode_info.st_mode))
                except OSError:
                    _fail(
                        "write-failed",
                        "file mode cannot be carried onto the staged write",
                    )
        if before_publish is not None:
            before_publish()
            if snapshot(target) != before:
                _fail("state-conflict", "target changed before file publication")
        if darwin_file is not None:
            darwin_file.recheck()
        staged_identity = (
            _lstat(Path(pending))
            if on_commit is not None or expected_darwin_provenance is not None or require_plain_linux_acl
            or before_cutover is not None else None
        )
        if expected_darwin_provenance is not None:
            mark, = expected_darwin_provenance
            if staged_identity is None or staged_identity.st_nlink != 1:
                _fail("state-conflict", "the staged Darwin file is not a fresh file")
            if staged_owner is not None and darwin_file is None:
                assert staged_mode is not None
                _verify_posix_permissions(staged_identity, staged_owner, staged_mode)
            if _darwin_member_provenance(Path(pending), staged_identity, checksum=expected_checksum) != mark:
                _fail("tree-permissions-unproven", "the staged file cannot reproduce the original Darwin provenance")
        if require_plain_linux_acl:
            if staged_identity is None or staged_identity.st_nlink != 1:
                _fail("state-conflict", "the staged Linux file is not a fresh file")
            _require_plain_linux_file_acl(Path(pending), staged_identity)
        try:
            absent = before["type"] == "absent"
            if not absent:
                # Check after staging, at the last possible point before rename.
                # POSIX replace does not provide a compare-and-swap syscall.
                if expected_posix_identity is not None:
                    if require_plain_linux_acl:
                        _require_plain_linux_file_acl(target, expected_posix_identity)
                        _require_same_observation(staged_identity, _lstat(Path(pending)))
                    if expected_darwin_provenance is not None and _darwin_member_provenance(
                        target, expected_posix_identity, checksum=before["checksum"],
                    ) != mark:
                        _fail("state-conflict", "the existing file's Darwin provenance changed before replacement")
                    _require_same_observation(expected_posix_identity, _lstat(_canonical(target)))
                if expected_live is not None:
                    _require_same_observation(expected_live, _lstat(_canonical(target)))
            if darwin_file is not None:
                assert darwin_holder is not None
                darwin_file.recheck()
                fd = darwin_file.fd
                if staged_identity is not None:
                    _require_same_observation(staged_identity, os.fstat(fd))
                if staged_owner is not None:
                    assert staged_mode is not None
                    _replay_posix_metadata(
                        fd, [*staged_owner, stat.S_IFREG | staged_mode], before_mode=darwin_file.recheck,
                    )
                elif mode_only_darwin:
                    assert staged_mode is not None
                    os.fchmod(fd, staged_mode)
                    if stat.S_IMODE(os.fstat(fd).st_mode) != staged_mode:
                        _fail("preservation-failed", "Darwin staged copy mode differs from its original", exit_code=3)
                staged_identity = _verify_darwin_copy(fd, expected_checksum) if mode_only_darwin else os.fstat(fd)
                os.fsync(fd)
                if before_cutover is not None:
                    before_cutover()
                _prove_private_darwin_member(fd, os.fstat(fd))
                _require_same_observation(staged_identity, _entry_at(darwin_holder.fd, darwin_file.path.name))
                if expected_posix_identity is not None:
                    _require_same_observation(expected_posix_identity, _lstat(target))
                if expected_live is not None:
                    _require_same_observation(expected_live, _lstat(_canonical(target)))
                darwin_holder.recheck()
            elif before_cutover is not None:
                before_cutover()
                # The durable evidence check may read another file. Bind the
                # final names to the observations whose bytes we just proved.
                _require_same_observation(staged_identity, _lstat(_canonical(Path(pending))))
                _require_same_observation(expected_posix_identity, _lstat(_canonical(target)))
            if swap_original is not None:
                # The slot must not be unlinked by the ordinary candidate cleanup,
                # even if execution is interrupted just after the kernel exchanges the names.
                pending = None
                swap_original()
            elif mode_only_darwin:
                assert darwin_file is not None and darwin_holder is not None
                if absent:
                    os.link(darwin_file.path.name, target, src_dir_fd=darwin_holder.fd, follow_symlinks=False)
                else:
                    os.replace(darwin_file.path.name, target, src_dir_fd=darwin_holder.fd)
                    pending = None
            elif absent:
                os.link(pending, target)
            else:
                os.replace(pending, target)
                pending = None
        except FileExistsError:
            _fail("state-conflict", "target appeared during a no-overwrite create")
        except OSError:
            _fail(
                "write-failed",
                "write commit failed; the original content was preserved",
            )
    finally:
        if pending is not None:
            if darwin_file is None:
                _unlink_quiet(Path(pending))
            else:
                assert darwin_holder is not None
                name = darwin_file.path.name
                try:
                    _require_same_observation(
                        os.fstat(darwin_file.fd), _entry_at(darwin_holder.fd, name), identity_only=True,
                    )
                    os.unlink(name, dir_fd=darwin_holder.fd)
                except (ContractError, OSError) as error:
                    raise RetainedObjectError(darwin_file.path) from error
    # Exchange changes ctime. Bind the published name before reading its bytes
    # and permissions, and forward that observation rather than taking a new baseline.
    readback = _lstat(_canonical(target)) if swap_original is not None else None
    if swap_original is not None:
        _require_same_observation(staged_identity, readback, identity_only=True)
    if expected_darwin_provenance is not None:
        try:
            published = _lstat(_canonical(target))
            _require_same_observation(staged_identity, published, identity_only=True)
            assert published is not None
            if published.st_nlink != 1 or _darwin_member_provenance(target, published, checksum=expected_checksum) != mark:
                _fail("preservation-failed", "the committed file differs from the staged Darwin provenance", exit_code=3)
        except (ContractError, OSError) as error:
            raise RetainedObjectError(target) from error
    elif mode_only_darwin:
        assert darwin_file is not None and staged_mode is not None
        try:
            published = _lstat(_canonical(target))
            _require_same_observation(staged_identity, published, identity_only=True)
            observed = _verify_darwin_copy(darwin_file.fd, expected_checksum)
            _require_same_observation(published, observed)
            _require_same_observation(observed, _lstat(target))
            if stat.S_IMODE(observed.st_mode) != staged_mode:
                _fail("preservation-failed", "published Darwin copy mode differs from its original", exit_code=3)
        except (ContractError, OSError) as error:
            raise RetainedObjectError(target) from error
    elif _hash_file(target) != expected_checksum:
        _fail(
            "preservation-failed",
            "committed content failed readback verification",
            exit_code=3,
        )
    if require_plain_linux_acl:
        try:
            published = _lstat(_canonical(target))
            _require_same_observation(staged_identity, published, identity_only=True)
            _require_plain_linux_file_acl(target, published)
        except (ContractError, OSError) as error:
            raise RetainedObjectError(target) from error
    if staged_owner is not None:
        assert staged_mode is not None
        _verify_posix_permissions(_lstat(target), staged_owner, staged_mode)
    if on_commit is not None:
        if readback is None:
            _report_publication(target, staged_identity, on_commit)
        else:
            _require_same_observation(readback, _lstat(_canonical(target)))
            on_commit(readback)


# ---------------------------------------------------------------------------
# Public mutation interfaces
# ---------------------------------------------------------------------------

def _backup_private_windows_tree(
    source: Path, target: Path, state: Mapping[str, Any], vault: Path, parent: os.stat_result, *, require_absent: bool,
) -> None:
    if target == vault:
        _fail("scope-violation", "the Windows package backup must be below its private vault")
    win = _retirement_permissions
    try:
        with contextlib.ExitStack() as held:
            user = held.enter_context(win._current_user_sid())
            trusted = held.enter_context(_win32_well_known_sids())
            handles = []
            # Keep the verified vault chain named while creating and reading back the backup.
            for directory in reversed(target.parents):
                if not directory.is_relative_to(vault):
                    continue
                handle, fd = held.enter_context(win._file(directory, win._READ_DATA, share=3, directory=True))
                info = os.fstat(fd)
                if not info.st_ino or not _win32_acl_private(handle, user, trusted):
                    _fail("privacy-unproven", "the Windows package backup parent is not proven private")
                _require_same_observation(parent if directory == target.parent else _lstat(directory), info, identity_only=True)
                handles.append(handle)
            existing = _lstat(target)
            if existing is not None and (require_absent or not stat.S_ISDIR(existing.st_mode)):
                _fail("state-conflict", "backup destination is occupied and was preserved")
            created = _copy_private_windows_tree(source, target, parent.st_dev) if existing is None else None
            try:
                identity, _ = _bind_replacement_tree(target, state, created=created)
            except ContractError as error:
                if error.code != "original-unavailable":
                    raise
                if existing is not None:
                    _fail("state-conflict", "backup destination already holds different content and was preserved")
                _fail("preservation-failed", "Windows package backup readback differs from the source state", exit_code=3)
            if existing is not None:
                _require_same_observation(existing, identity)
            if not all(_win32_acl_private(handle, user, trusted) for handle in handles):
                _fail("privacy-unproven", "the Windows package backup parent is no longer proven private")
    except FileExistsError:
        _fail("state-conflict", "backup destination is occupied and was preserved")
    except _WIN32_FAILURES:
        # Do not clean up an uncertain tree by pathname.
        _fail("write-failed", "the private Windows package backup could not be completed; preserve any partial copy")



def backup_reference(
    source_ref: Mapping[str, Any], destination: Path, *, private_root: Path, require_absent: bool = False,
    darwin_acl: bool = False, windows_private_tree: bool = False,
) -> dict[str, Any]:
    """Preserve one complete original inside a verified private root.

    The source must still match its recorded state. A present destination is
    reused only when reuse is allowed and it is already the same complete
    original (state and private containment proven); any other existing content is a conflict
    and is preserved, never overwritten. Fresh copies stream, preserve
    metadata inside the private ancestor and read back against the source
    state; originals and empty directories survive intact.
    Fresh Windows files and requested private tree backups prove privacy before copy.
    """
    source_path, source_state = _reference(source_ref)
    darwin_acl = darwin_acl and sys.platform == "darwin"
    windows_private = os.name == "nt" and source_state["type"] == "file"
    private = _canonical(private_root) if darwin_acl else require_private_directory(private_root)
    source = _canonical(source_path)
    if snapshot(source) != source_state:
        _fail("state-conflict", "backup source changed since its recorded state")
    target = _canonical(destination)
    if not _contained(target, private):
        _fail("scope-violation", "backup destination resolves outside the private root")
    if target.is_relative_to(source):
        _fail("invalid-argument", "backup destination overlaps its source")
    parent_info = _lstat(target.parent)
    if parent_info is None or not stat.S_ISDIR(parent_info.st_mode):
        _fail("write-failed", "backup destination parent is not an existing directory")
    if windows_private_tree and os.name == "nt" and source_state["type"] == "directory":
        _backup_private_windows_tree(source, target, source_state, private, parent_info, require_absent=require_absent)
        return {"path": str(target), "state": source_state}
    if darwin_acl:
        info = _lstat(target)
        if info is None:
            existing = _ABSENT
        elif require_absent or stat.S_ISREG(info.st_mode) != (source_state["type"] == "file"):
            _fail("state-conflict", "backup destination is occupied and was preserved")
        else:
            existing = _snapshot_private_darwin_backup(target, private)
    else:
        existing = snapshot(target)
    if existing["type"] != "absent":
        if not require_absent and existing == source_state:
            if windows_private:
                assert_private_file(target)
            return {"path": str(target), "state": existing}
        _fail(
            "state-conflict",
            "fresh backup destination is occupied and was preserved" if require_absent
            else "backup destination already holds different content and was preserved",
        )
    darwin_root = private if darwin_acl else None
    created: list[CreatedEntry] | None = None if darwin_acl else []
    try:
        if source_state["type"] == "file":
            checksum = _copy_file_fresh(
                source, target, darwin_private_root=darwin_root, windows_private=windows_private,
            )
            if created is not None:
                created.append((target, "file", checksum))
        else:
            _copy_tree_fresh(source, target, created, darwin_private_root=darwin_root)
    except ContractError as error:
        # A guarded Darwin write may already have lost its private chain.
        # Leave partial entries untrusted; do not clean them up by pathname.
        if created is None or (windows_private and (error.code == "privacy-unproven" or isinstance(error, RetainedObjectError))):
            raise
        if _remove_created(created):
            _fail(
                "write-failed",
                "backup copy failed before completion; the incomplete copy was removed",
            )
        _fail(
            "write-failed",
            "backup copy failed before completion; an incomplete copy may remain",
        )
    if windows_private:
        assert_private_file(target)
    readback = _snapshot_private_darwin_backup(target, private) if darwin_acl else snapshot(target)
    if readback != source_state:
        removed = created is not None and _remove_created(created)
        _fail(
            "preservation-failed",
            "backup readback does not match the source state"
            + (
                "; the incomplete copy was removed"
                if removed
                else "; an incomplete copy may remain"
            ),
            exit_code=3,
        )
    return {"path": str(target), "state": readback}


def write_file(
    path: Path, content: bytes, expected: Mapping[str, Any], *, scope: Path,
    expected_posix_identity: os.stat_result | None = None,
    posix_mode: int | None = None,
    posix_owner: tuple[int, int] | None = None,
    expected_darwin_provenance: tuple[str | None] | None = None,
    require_plain_linux_acl: bool = False,
    windows_permissions: bytes | None = None,
    expected_windows_digest: str | None = None,
    expected_windows_identity: str | None = None,
    expected_windows_mode: int | None = None,
    windows_mode: int | None = None,
    before_publish: Callable[[], None] | None = None,
    before_cutover: Callable[[], None] | None = None,
    before_dispose: _DisposalGuard | None = None,
    on_commit: Callable[[os.stat_result | str], None] | None = None,
) -> None:
    """Write one file inside ``scope`` against its expected before-state.

    An originally absent target is created without overwrite; an existing
    file is atomically replaced after rechecking its expected state. Scoped
    retirement binds the approved live file identity and replays owner, group
    and mode on POSIX. A POSIX restore to an absent name needs the original
    owner and group explicitly; the staging directory is not evidence.
    A read-only ``before_publish`` guard runs after staging and before the
    final target checks and publication.
    For an identity-bound file, ``before_cutover`` rechecks durable evidence
    after final byte verification. A held original needs its optional
    ``before_dispose`` proof rechecked at disposal, after the native witness.
    ``on_commit`` receives the verified published object's stat, or its
    native file ID for Windows permission replay, before original disposal.
    """
    if not isinstance(content, (bytes, bytearray)):
        _fail("invalid-argument", "write content must be bytes")
    payload = bytes(content)
    before = _expect_state(expected)
    if before["type"] == "directory":
        _fail("invalid-argument", "write_file cannot replace a directory")
    if before_cutover is not None and (
        before["type"] != "file" or expected_posix_identity is None and expected_windows_identity is None
    ):
        _fail("invalid-argument", "a durable cutover guard requires an identity-bound file")
    if before_dispose is not None and (before_cutover is None or on_commit is None):
        _fail("invalid-argument", "a disposal proof requires an identity-bound publication witness")
    _check_posix_identity(expected_posix_identity, before)
    if expected_darwin_provenance is not None and (
        sys.platform != "darwin" or before["type"] == "file" and expected_posix_identity is None
    ):
        _fail("invalid-argument", "Darwin replacement requires the approved original identity")
    if require_plain_linux_acl and (
        not sys.platform.startswith("linux") or before["type"] == "file" and expected_posix_identity is None
    ):
        _fail("invalid-argument", "Linux ACL validation requires a Linux file and the approved original identity")
    target = _target_in_scope(path, scope)
    if snapshot(target) != before:
        _fail("state-conflict", "write target changed before the authorized write")
    live_windows = (expected_windows_digest, expected_windows_identity, expected_windows_mode)
    if windows_permissions is not None or windows_mode is not None or any(item is not None for item in live_windows):
        if os.name != "nt" or windows_permissions is None or windows_mode is None:
            _fail("invalid-argument", "Windows retirement writes require a native descriptor and staged mode")
        _check_windows_mode(windows_mode)
        _check_windows_mode(expected_windows_mode)
        desired = _retirement_permissions.digest(windows_permissions)
        if before["type"] == "file":
            if any(item is None for item in live_windows):
                _fail("invalid-argument", "Windows replacement requires the approved file ID, mode and ACL")
            if desired != expected_windows_digest:
                _fail("state-conflict", "retained Windows permissions do not match the approved live digest")
            _windows_replay_stage(target, b"", windows_permissions, expected_windows_mode)
        elif any(item is not None for item in live_windows):
            _fail("invalid-argument", "an absent Windows target cannot have a live identity, mode or ACL")
        _windows_replay_stage(
            target, payload, windows_permissions, windows_mode, before=before,
            expected_identity=expected_windows_identity, expected_mode=expected_windows_mode,
            before_publish=before_publish, before_cutover=before_cutover, before_dispose=before_dispose,
            on_commit=on_commit,
        )
        return
    mode = None
    if expected_posix_identity is not None or posix_mode is not None or posix_owner is not None:
        if (
            os.name != "posix" or (before["type"] == "file" and expected_posix_identity is None)
            or (posix_mode is not None and (type(posix_mode) is not int or not 0 <= posix_mode <= 0o7777))
            or (posix_owner is not None and (
                not isinstance(posix_owner, tuple) or len(posix_owner) != 2
                or any(type(value) is not int or value < 0 for value in posix_owner)
            ))
        ):
            _fail("invalid-argument", "POSIX permission staging requires an absent or identity-bound POSIX file")
        if expected_posix_identity is not None:
            live_owner = (expected_posix_identity.st_uid, expected_posix_identity.st_gid)
            if posix_owner is not None and posix_owner != live_owner:
                _fail("state-conflict", "the live file owner or group differs from the retained owner")
            posix_owner = live_owner
        if posix_owner is None:
            _fail("posix-ownership-unrecorded", "POSIX restore requires a recorded original owner and group")
        if posix_mode is None and expected_posix_identity is None:
            _fail("invalid-argument", "POSIX restore requires a recorded original mode")
        mode = posix_mode if posix_mode is not None else stat.S_IMODE(expected_posix_identity.st_mode)
    if posix_owner is not None or expected_darwin_provenance is not None or require_plain_linux_acl:
        darwin_acl = sys.platform == "darwin"
        holder = _private_sibling(target.parent, ".sbtd-retirement-stage-", darwin_acl=darwin_acl)
        identity = holder.lstat()
        retained_original: Path | None = None
        try:
            with contextlib.ExitStack() as stack:
                darwin_stage = None
                if darwin_acl:
                    held = stack.enter_context(_hold_private_darwin_directory(holder, identity, holder))
                    candidate = holder / (".sbtd-migration-" + secrets.token_hex(8))
                    try:
                        fd, recheck = stack.enter_context(_create_private_darwin_file(candidate, held))
                    except OSError:
                        _fail("write-failed", "staged write cannot be prepared")
                    staged = _HeldDarwinPath(candidate, fd, recheck)
                    darwin_stage = held, staged
                    temporary = _stage(holder, payload, darwin_stage=staged)
                else:
                    temporary = _stage(holder, payload, mode=mode, posix_owner=posix_owner)
                swap = None
                witness = on_commit
                if before_dispose is not None:
                    assert expected_posix_identity is not None and on_commit is not None
                    stage = Path(temporary)
                    if darwin_stage is None:
                        holder_fd = os.open(holder, os.O_DIRECTORY | os.O_NOFOLLOW)
                        stack.callback(os.close, holder_fd)
                    else:
                        holder_fd = darwin_stage[0].fd
                    _require_same_observation(identity, os.fstat(holder_fd), identity_only=True)

                    def report_retained() -> None:
                        if retained_original is None:
                            return
                        try:
                            _require_same_observation(identity, _lstat(_canonical(holder)), identity_only=True)
                            entry = _entry_at(holder_fd, stage.name)
                            _require_same_observation(expected_posix_identity, entry, identity_only=True)
                            _require_same_observation(entry, _lstat(_canonical(stage)))
                            retained = RetainedObjectError(stage)
                            _require_same_observation(entry, _lstat(_canonical(stage)))
                            _require_same_observation(identity, _lstat(_canonical(holder)), identity_only=True)
                        except (ContractError, OSError):
                            _fail("foreign-content-conflict", "the original was not disposed; its location is unproved",
                                  exit_code=5)
                        raise retained

                    # Runs before the holder fd closes, even if the commit or disposal guard raises.
                    stack.callback(report_retained)

                    def swap() -> None:
                        nonlocal retained_original
                        retained_original = stage
                        _require_same_observation(identity, _lstat(holder), identity_only=True)
                        staged_info = _entry_at(holder_fd, stage.name)
                        try:
                            _rename_posix_entry(Path(stage.name), target, from_fd=holder_fd, exchange=True)
                        except OSError:
                            # A refused exchange leaves the candidate in its private slot.
                            _require_same_observation(staged_info, _entry_at(holder_fd, stage.name))
                            os.unlink(stage.name, dir_fd=holder_fd)
                            retained_original = None
                            raise

                    def witness(published: os.stat_result) -> None:
                        nonlocal retained_original
                        captured = _entry_at(holder_fd, stage.name)
                        _require_same_observation(expected_posix_identity, captured, identity_only=True)
                        assert captured is not None
                        # An exchange changes ctime; re-prove original metadata and bytes at the held name.
                        if (
                            captured.st_mode, captured.st_uid, captured.st_gid, captured.st_nlink, captured.st_mtime_ns
                        ) != (
                            expected_posix_identity.st_mode, expected_posix_identity.st_uid,
                            expected_posix_identity.st_gid, 1, expected_posix_identity.st_mtime_ns,
                        ):
                            _fail("state-conflict", "the captured retirement original changed")
                        with _open_observed_at(holder_fd, stage.name, captured) as fd:
                            with os.fdopen(fd, "rb", closefd=False) as stream:
                                if _hash_stream(stream) != before["checksum"]:
                                    _fail("state-conflict", "the captured retirement bytes changed")
                            if require_plain_linux_acl:
                                _require_plain_linux_acl(fd, directory=False)
                            if expected_darwin_provenance is not None and (
                                _require_plain_posix_permissions(fd, captured) != expected_darwin_provenance[0]
                            ):
                                _fail("state-conflict", "the captured retirement provenance changed")
                        _require_same_observation(published, _lstat(_canonical(target)))
                        on_commit(published)
                        with before_dispose() as recheck:
                            recheck()
                            _require_same_observation(published, _lstat(target))
                            _require_same_observation(identity, _lstat(holder), identity_only=True)
                            _require_same_observation(captured, _entry_at(holder_fd, stage.name))
                            os.unlink(stage.name, dir_fd=holder_fd)
                            retained_original = None

                _commit_staged(
                    target, temporary, before, None, _bytes_checksum(payload),
                    expected_posix_identity=expected_posix_identity, staged_mode=mode, staged_owner=posix_owner,
                    expected_darwin_provenance=expected_darwin_provenance,
                    require_plain_linux_acl=require_plain_linux_acl, darwin_stage=darwin_stage,
                    before_publish=before_publish, before_cutover=before_cutover, on_commit=witness, swap_original=swap,
                )
        finally:
            if retained_original is None:
                _release_removal_holder(holder, identity)
        return
    temporary = _stage(target.parent, payload)
    _commit_staged(
        target, temporary, before, None, _bytes_checksum(payload), before_publish=before_publish,
        on_commit=on_commit,
    )


def restore_directory_reference(
    backup_ref: Mapping[str, Any], target: Path, expected: Mapping[str, Any], *, scope: Path,
    retired_path: Path | None = None,
    expected_live: os.stat_result | None = None,
    on_commit: Callable[[os.stat_result], None] | None = None,
) -> None:
    """Replace the sealed installed tree with a verified private original.

    Recovery already owns a pre-upgrade backup. The installed tree, not
    that backup, is set aside and rechecked before it can be discarded.
    ``on_commit`` observes the verified publication before the old tree is discarded.
    """
    path, original = _reference(backup_ref)
    source = _canonical(path)
    destination = _target_in_scope(target, scope)
    before = _expect_state(expected)
    require_private_directory(source.parent)
    if (source.is_relative_to(destination) or destination.is_relative_to(source)
            or original["type"] != "directory" or before["type"] != "directory"):
        _fail("invalid-argument", "restore requires separate backup and target directories")
    if snapshot(source) != original:
        _fail("preservation-failed", "the private original differs from its recovery reference", exit_code=3)
    if snapshot(destination) != before:
        _fail("state-conflict", "the installed directory changed before restoration")
    _replace_directory(
        source, original, destination, before, restore_root_mode=True, retired_path=retired_path,
        expected_live=expected_live, on_commit=on_commit,
    )


def install_reference(
    source_ref: Mapping[str, Any],
    target: Path,
    expected: Mapping[str, Any],
    *,
    scope: Path,
    backup_ref: Mapping[str, Any] | None = None,
    expected_live: os.stat_result | None = None,
    before_withdrawal: Callable[[], None] | None = None,
    preserve_existing_mode: bool = False,
    before_publish: Callable[[], None] | None = None,
    on_commit: Callable[[os.stat_result], None] | None = None,
    darwin_private_root: Path | None = None,
    replacement_backup: _BoundReplacementBackup | None = None,
) -> None:
    """Install one verified source file or directory at ``target``.

    The complete source is re-verified against its reference first. File
    targets stage a streamed copy and commit atomically against
    ``expected`` after the optional ``before_publish`` guard. Directory
    targets are created entry-by-entry after the same guard (partial
    failure is reported honestly, never as atomic). An existing directory
    identical to the source is already installed; a differing one is
    replaced only behind ``backup_ref`` — a caller-taken complete backup
    whose state matches ``expected`` exactly and which lives inside a
    verified private directory — and otherwise refused, never silently
    deleting unrelated paths. The read-only ``before_withdrawal`` guard runs
    only for replacement, after staging and immediately before withdrawing
    the original directory. The replacement runs ``before_publish`` after
    verifying the set-aside original. If the guard refuses, the original is
    restored unless the public name is occupied. Multi-resource transactions
    are not claimed. With ``preserve_existing_mode``, replacing a file keeps
    its verified mode rather than adopting the source's mode.
    ``on_commit`` receives the verified published object's stat after
    readback, before disposal of any directory stage or set-aside original.
    ``expected_live`` binds replacement to the caller's validated live object.
    A bound ``replacement_backup`` keeps the whole withdrawn directory
    in deterministic private custody beside its separately verified copy.
    Darwin followup recovery supplies ``darwin_private_root`` to prove privacy
    during staging and publication without granting native metadata replay.
    """
    source_path, source_state = _reference(source_ref)
    source = _canonical(source_path)
    darwin_source = None
    if darwin_private_root is None:
        observed = snapshot(source)
    else:
        observations: list[_DarwinCutoverObservation] = []
        observed = _snapshot_darwin_observed(source, private_root=darwin_private_root, observations=observations)
        darwin_source, = observations
    if observed != source_state:
        _fail("state-conflict", "install source changed since its recorded state")
    before = _expect_state(expected)
    destination = _target_in_scope(target, scope)
    preserve_target_mode = preserve_existing_mode and before["type"] == "file"
    if before["type"] == "file" and (preserve_target_mode or darwin_source is not None) and expected_live is None:
        expected_live = _lstat(destination)
    if snapshot(destination) != before:
        _fail("state-conflict", "install target changed before the authorized install")
    if expected_live is not None:
        _require_same_observation(expected_live, _lstat(destination))
    if source_state["type"] == "file":
        if before["type"] == "directory":
            _fail("state-conflict", "a file cannot replace an existing directory")
        if darwin_source is not None:
            holder_path = _private_sibling(destination.parent, ".sbtd-migration-stage-", darwin_acl=True)
            holder_identity = holder_path.lstat()
            try:
                with _hold_private_darwin_directory(holder_path, holder_identity, holder_path) as holder:
                    candidate = holder_path / "original"
                    with _create_private_darwin_file(candidate, holder) as (fd, recheck):
                        staged = _HeldDarwinPath(candidate, fd, recheck)
                        temporary = _stage_copy(
                            source, holder_path, darwin_stage=staged, darwin_private_root=darwin_private_root,
                        )
                        info = expected_live if preserve_target_mode else darwin_source.root
                        assert info is not None
                        _commit_staged(
                            destination, temporary, before, None, source_state["checksum"],
                            expected_live=expected_live, staged_mode=stat.S_IMODE(info.st_mode),
                            darwin_stage=(holder, staged), before_publish=before_publish,
                            before_cutover=darwin_source.recheck, on_commit=on_commit,
                        )
            finally:
                _release_removal_holder(holder_path, holder_identity)
            return
        temporary = _stage_copy(source, destination.parent)
        _commit_staged(
            destination, temporary, before, None if preserve_target_mode else source,
            source_state["checksum"], before_publish=before_publish,
            expected_live=expected_live, on_commit=on_commit,
        )
        return
    if before["type"] == "file":
        _fail("state-conflict", "a directory cannot replace an existing file")
    if before["type"] == "directory":
        if before["checksum"] == source_state["checksum"]:
            return
        if destination.is_relative_to(source):
            _fail("invalid-argument", "install destination lies inside its source")
        if replacement_backup is None:
            _verified_replacement_backup(backup_ref, before, destination)
        elif (
            backup_ref != {"path": str(replacement_backup.path), "state": before}
            or replacement_backup.state != before
            or replacement_backup.target != destination
        ):
            _fail("preservation-failed", "package custody does not bind the declared backup", exit_code=3)
        if replacement_backup is not None:
            expected_live = replacement_backup.live
        _replace_directory(
            source, source_state, destination, before, expected_live=expected_live,
            before_withdrawal=before_withdrawal, before_publish=before_publish, on_commit=on_commit,
            replacement_backup=replacement_backup, darwin_source=darwin_source,
        )
        return
    if destination.is_relative_to(source):
        _fail("invalid-argument", "install destination lies inside its source")
    if darwin_source is not None:
        with _stage_darwin_tree(darwin_source, source_state, destination.parent) as stage:
            staging, created, identity, prepare_publish, verify_published = stage
            try:
                if before_publish is not None:
                    before_publish()
                prepare_publish(True)
                rename_directory_exclusive(staging, destination)
            except (ContractError, OSError, RuntimeError):
                _remove_staging(staging, created, expected_identity=identity)
                raise
            try:
                verify_published(destination)
                if on_commit is not None:
                    _report_publication(destination, identity, on_commit)
            except (ContractError, OSError, RuntimeError) as error:
                raise RetainedObjectError(destination) from error
        return
    staging, staged_entries = _stage_tree(source, source_state, destination.parent)
    created: list[CreatedEntry] = []
    failure: ContractError | OSError | RuntimeError | None = None
    try:
        if before_publish is not None:
            before_publish()
        if snapshot(destination) != before:
            _fail("state-conflict", "directory target changed before publication")
        # Reserve an absent name, then copy only from our complete verified
        # private stage. Rename could overwrite a competing empty directory.
        identity = _copy_tree_fresh(staging, destination, created, observe_root=on_commit is not None)
        _apply_metadata(source, destination)
        if snapshot(destination) != source_state:
            _fail(
                "preservation-failed",
                "installed directory changed during readback",
                exit_code=3,
            )
    except (ContractError, OSError, RuntimeError) as error:
        failure = error
    else:
        if on_commit is not None:
            try:
                _report_publication(destination, identity, on_commit)
            except (ContractError, OSError, RuntimeError) as error:
                raise RetainedObjectError(staging, destination) from error
    retained: list[Path] = []
    if failure is not None:
        try:
            if not _remove_created(created):
                retained.append(destination)
        except ContractError:
            retained.append(destination)
    try:
        _remove_staging(staging, staged_entries)
    except ContractError:
        retained.append(staging)
    if retained:
        raise RetainedObjectError(retained[0], *retained[1:])
    if failure is not None:
        raise failure


def save_document(
    path: Path, document: Mapping[str, Any], *, private_root: Path, darwin_acl: bool = False,
    before_publish: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Canonical-JSON atomic save of a new document inside a private root.

    Existing content is never overwritten: receipts stay immutable. The file
    is staged with fsync and read back, then committed without overwrite.
    Windows stages prove their own protected DACL before accepting bytes.
    An optional read-only guard runs after staging and before publication.
    """
    if not isinstance(document, Mapping):
        _fail("invalid-argument", "document must be a mapping")
    payload = canonical_json_bytes(document)
    darwin_acl = darwin_acl and sys.platform == "darwin"
    private = _canonical(private_root) if darwin_acl else require_private_directory(private_root)
    target = _canonical(path)
    if target == private or not _contained(target, private):
        _fail("scope-violation", "document path resolves outside the private root")
    parent_info = _lstat(target.parent)
    if parent_info is None or not stat.S_ISDIR(parent_info.st_mode):
        _fail("write-failed", "document parent is not an existing directory")
    if _lstat(target) is not None:
        _fail("state-conflict", "document already exists and was preserved")
    if os.name == "nt":
        if before_publish is not None:
            return _save_private_windows_file(target, payload, before_publish=before_publish)
        return _save_private_windows_file(target, payload)
    if darwin_acl:
        _require_private_darwin_parents(target, private)
    temporary = _stage(target.parent, payload, darwin_acl=darwin_acl)

    def check_private_stage() -> None:
        with _open_private_darwin_file(Path(temporary), private):
            pass
        if before_publish is not None:
            before_publish()

    _commit_staged(
        target, temporary, dict(_ABSENT), None, _bytes_checksum(payload),
        before_publish=check_private_stage if darwin_acl else before_publish,
    )
    return {
        "path": str(target),
        "state": {"type": "file", "checksum": _bytes_checksum(payload)},
    }
