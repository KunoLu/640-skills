"""Native tree preservation for explicitly bound v2 migration cleanup only."""

from __future__ import annotations

import contextlib
import ctypes
import functools
import hashlib
import json
import os
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn

import sbtd_migration_files as files
import sbtd_retirement_permissions as win
from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_project import _reject_json_duplicates

INSTALLER_WRITE_CONTRACT = 3


# Ordinary NTFS attributes that FileBasicInfo can faithfully replay. DIRECTORY
# is determined by the created object, not assigned as a mutable attribute.
_SUPPORTED_ATTRIBUTES = 0x000020B7  # NOT_CONTENT_INDEXED, NORMAL, ARCHIVE, DIRECTORY, SYSTEM, HIDDEN, READONLY
_DIRECTORY = 0x10
_READONLY = 1
_CREATE_NEW = 1
_WRITE_ATTRIBUTES = 0x100
_FILE_CASE_SENSITIVE_INFO = 23
_ROOT = "."
_EMPTY_HASH = hashlib.sha256(b"").hexdigest()
_Stamp = tuple[int, int, int, int, int, int]
_CutoverEntries = dict[Path, tuple[_Stamp, str, str]]


def _fail(message: str, *, code: str = "tree-permissions-unproven") -> NoReturn:
    raise ContractError(code, message)


@functools.cache
def _tree_win32() -> Any:
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    def bind(name: str, result: Any, *arguments: Any) -> Any:
        function = getattr(kernel, name)
        function.restype = result
        function.argtypes = arguments
        return function

    return SimpleNamespace(
        drive_type=bind("GetDriveTypeW", w.UINT, w.LPCWSTR),
        volume_info=bind("GetVolumeInformationByHandleW", w.BOOL, w.HANDLE, w.LPWSTR, w.DWORD,
                         w.LPDWORD, w.LPDWORD, w.LPDWORD, w.LPWSTR, w.DWORD),
        first_stream=bind("FindFirstStreamW", w.HANDLE, w.LPCWSTR, ctypes.c_int, ctypes.c_void_p, w.DWORD),
        close_search=bind("FindClose", w.BOOL, w.HANDLE),
    )


@contextlib.contextmanager
def _parents(root: Path) -> Iterator[str]:
    if os.name != "nt" or root == root.parent:
        _fail("Windows cleanup requires one explicit directory on a local NTFS volume")
    api = _tree_win32()
    if api.drive_type(root.anchor) != 3:  # DRIVE_FIXED, not a mapped network path
        _fail("Windows cleanup requires one explicit directory on a local NTFS volume")
    with contextlib.ExitStack() as stack:
        for ancestor in reversed(root.parents):
            # Allow ordinary reads/writes but not replacement of a selected parent.
            parent, _ = stack.enter_context(win._file(ancestor, share=3, directory=True))
        filesystem = ctypes.create_unicode_buffer(16)
        if not api.volume_info(parent, None, 0, None, None, None, filesystem, len(filesystem)) or filesystem.value != "NTFS":
            _fail("Windows cleanup requires native NTFS permission proof")
        yield win._file_identity(parent)[:16]


def _ordinary_directory(path: Path, handle: int) -> None:
    win._require_no_extended_attributes(handle)
    flags = ctypes.c_uint32()
    if not win._win32().GetFileInformation(
        handle, _FILE_CASE_SENSITIVE_INFO, ctypes.byref(flags), ctypes.sizeof(flags),
    ) or flags.value:
        _fail("Windows directory case-sensitivity flags cannot be replayed")
    # NTFS directories have no unnamed $DATA stream, so only EOF proves there
    # is no named stream. Keep the directory pinned during the path-based query.
    api = _tree_win32()
    data = ctypes.create_string_buffer(608)  # WIN32_FIND_STREAM_DATA
    search = api.first_stream(win._native_path(path), 0, data, 0)
    if search not in (None, win._INVALID_HANDLE):
        api.close_search(search)
        _fail("Windows cleanup cannot preserve directory data streams")
    if ctypes.get_last_error() != 38:  # ERROR_HANDLE_EOF
        _fail("Windows directory data streams could not be proved absent")


def _stamp(handle: int, fd: int) -> _Stamp:
    info = win._basic_information(handle)
    entry = os.fstat(fd)
    return entry.st_mode, entry.st_size, info.Attributes, info.CreationTime, info.LastWriteTime, info.ChangeTime


def _member(path: Path, handle: int, fd: int, volume: str) -> dict[str, Any]:
    start = _stamp(handle, fd)
    mode, _, attrs, *_ = start
    identity = win._file_identity(handle)
    if not identity.startswith(volume) or attrs & ~_SUPPORTED_ATTRIBUTES:
        _fail("Windows tree has unsupported attributes or crosses its selected volume")
    descriptor = win._read_handle(handle)
    if stat.S_ISDIR(mode):
        _ordinary_directory(path, handle)
        checksum = None
    else:
        win._require_preservable_file(handle)
        checksum = files._windows_handle_checksum(fd)
    if _stamp(handle, fd) != start or win._read_handle(handle) != descriptor:
        _fail("a Windows tree member changed during observation", code="state-conflict")
    return {"identity": identity, "mode": mode, "attrs": attrs, "descriptor": descriptor.hex(), "checksum": checksum}


def _state(members: Mapping[str, Any]) -> dict[str, Any]:
    entries = [
        {"path": relative, "type": "directory" if item["checksum"] is None else "file", "checksum": item["checksum"]}
        for relative, item in sorted(members.items()) if relative != _ROOT
    ]
    return {"type": "directory", "checksum": hashlib.sha256(canonical_json_bytes(entries)).hexdigest()}


def _digests(members: Mapping[str, Any]) -> dict[str, str]:
    return {
        relative: hashlib.sha256(canonical_json_bytes(["sbtd-windows-cleanup-entry-v1", relative, item])).hexdigest()
        for relative, item in members.items()
    }


def _collect(
    root: Path, *, private: bool = False, for_withdrawal: bool = False,
    cutover: _CutoverEntries | None = None,
) -> dict[str, Any]:
    root = files._canonical(root)
    members: dict[str, Any] = {}
    stamps: dict[str, _Stamp] = {}
    with _parents(root) as volume, contextlib.ExitStack() as stack:
        user = stack.enter_context(win._current_user_sid()) if private else None
        trusted = stack.enter_context(files._win32_well_known_sids()) if private else []

        def visit(path: Path, relative: str, *, directory: bool, check: bool) -> None:
            if check and for_withdrawal:
                # Measure access to the actual member, not just the empty
                # rehearsal copy. Close DELETE handles before enumeration.
                with win._file(path, win._DELETE | win._READ_DATA, share=1, directory=directory) as (handle, fd):
                    if stamps.get(relative) != _stamp(handle, fd) or members[relative]["identity"] != win._file_identity(handle):
                        _fail("a Windows tree member changed before withdrawal proof", code="state-conflict")
            with win._file(path, win._READ_DATA, share=1, directory=directory) as (handle, fd):
                stamp = _stamp(handle, fd)
                if private and not files._win32_acl_private(handle, user, trusted):
                    _fail("the original or staging entry is not private", code="privacy-unproven")
                if check:
                    if (
                        stamps.pop(relative, None) != stamp
                        or members[relative]["identity"] != win._file_identity(handle)
                        or members[relative]["descriptor"] != win._read_handle(handle).hex()
                    ):
                        _fail("a Windows tree member changed during observation", code="state-conflict")
                    # Adding an ADS need not touch the unnamed stream's data times.
                    if directory:
                        _ordinary_directory(path, handle)
                    else:
                        win._require_preservable_file(handle)
                else:
                    stamps[relative] = stamp
                    members[relative] = _member(path, handle, fd, volume)
                if directory:
                    for child in files._list_children(path):
                        info = child.stat(follow_symlinks=False)
                        if files._is_reparse(info) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                            _fail("the Windows tree contains a reparse point or special member")
                        name = child.name if relative == _ROOT else f"{relative}/{child.name}"
                        visit(Path(child.path), name, directory=stat.S_ISDIR(info.st_mode), check=check)
                if stamp != _stamp(handle, fd):
                    _fail("a Windows tree member changed during observation", code="state-conflict")
                if check and cutover is not None:
                    member = members[relative]
                    cutover[path] = stamp, member["identity"], member["descriptor"]

        try:
            visit(root, _ROOT, directory=True, check=False)
            visit(root, _ROOT, directory=True, check=True)
        except RecursionError:
            _fail("Windows tree depth exceeds permission proof limits")
        if stamps:
            _fail("Windows tree membership changed during observation", code="state-conflict")
    return members


def _recheck_cutover(
    root: Path, entries: _CutoverEntries, *, private_root: Path | None = None,
    opened_root: tuple[int, int] | None = None, hold: contextlib.ExitStack | None = None,
) -> None:
    if private_root is not None:
        _private_backup_path(root, private_root)
    with contextlib.ExitStack() as transient:
        stack = transient if hold is None else hold
        if opened_root is None:
            stack.enter_context(_parents(root))
        user = stack.enter_context(win._current_user_sid()) if private_root is not None else None
        trusted = stack.enter_context(files._win32_well_known_sids()) if private_root is not None else []
        # NTFS ChangeTime and directory stamps bind bytes and membership without
        # another content scan. Reprove streams and permissions on each handle.
        for path, (stamp, identity, descriptor) in entries.items():
            directory = stat.S_ISDIR(stamp[0])
            entry = (
                contextlib.nullcontext(opened_root) if opened_root is not None and path == root
                else win._file(path, win._READ_DATA, share=1, directory=directory)
            )
            if hold is not None:
                entry = contextlib.nullcontext(hold.enter_context(entry))
            with entry as (handle, fd):
                if private_root is not None and not files._win32_acl_private(handle, user, trusted):
                    _fail("the private original changed privacy before cutover", code="privacy-unproven")
                if directory:
                    _ordinary_directory(path, handle)
                else:
                    win._require_preservable_file(handle)
                if (
                    win._file_identity(handle) != identity
                    or win._read_handle(handle).hex() != descriptor
                    or _stamp(handle, fd) != stamp
                ):
                    _fail("a bound Windows cleanup entry changed before cutover", code="state-conflict")


def _require_private_replay(members: Mapping[str, Any]) -> None:
    principals = win._stage_principals()
    for item in members.values():
        try:
            descriptor = bytes.fromhex(item["descriptor"])
        except (KeyError, TypeError, ValueError):
            _fail("Windows staged permission evidence is malformed", code="binding-violation")
        win._require_private_replay_acl(win._parts(descriptor), principals)


def observe_tree(
    target: Path, *, for_withdrawal: bool = False, for_vendor: bool = False,
    cutover: _CutoverEntries | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Read-only tree binding, optionally proving live DELETE access without disposition."""
    members = _collect(target, for_withdrawal=for_withdrawal or for_vendor, cutover=cutover)
    _require_private_replay(members)
    if for_vendor and any(item["attrs"] & _READONLY for item in members.values()):
        _fail("Windows vendor cleanup cannot prove safe withdrawal of a read-only member")
    return _state(members), _digests(members)


def bind_vendor_tree(
    target: Path, state: Mapping[str, Any], permissions: Mapping[str, str],
) -> Callable[[], None]:
    entries: _CutoverEntries = {}
    live, observed_permissions = observe_tree(target, for_vendor=True, cutover=entries)
    if live != state or observed_permissions != permissions:
        _fail("the live Windows tree differs from the sealed cleanup", code="state-conflict")
    return lambda: _recheck_cutover(target, entries)


def _private_backup_path(path: Path, private_root: Path) -> Path:
    root = files.require_private_directory(private_root)
    path = files._canonical(path)
    # Path's Windows comparison folds case even below a case-sensitive parent.
    if len(path.parts) <= len(root.parts) or path.parts[:len(root.parts)] != root.parts:
        _fail("the native cleanup original leaves its private vault", code="scope-conflict")
    files.require_private_directory(path.parent)
    return path


def _sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".windows-tree.json")


def _verified_original(
    backup_ref: Mapping[str, Any], expected_permissions: Mapping[str, str], private_root: Path,
    *, cutover: _CutoverEntries | None = None,
) -> tuple[Path, dict[str, Any]]:
    source, state = files._reference(backup_ref)
    source = _private_backup_path(source, private_root)
    sidecar = files._canonical(_sidecar(source))
    try:
        with (
            win._file(sidecar, win._READ_DATA, share=1) as (handle, fd),
            win._current_user_sid() as user,
            files._win32_well_known_sids() as trusted,
        ):
            if not files._win32_acl_private(handle, user, trusted):
                _fail("the native descriptor evidence is not private", code="privacy-unproven")
            win._require_preservable_file(handle)
            stamp = _stamp(handle, fd) if cutover is not None else None
            with os.fdopen(fd, "rb", closefd=False) as stream:
                document = json.load(stream, object_pairs_hook=_reject_json_duplicates)
            win._require_preservable_file(handle)
            if not files._win32_acl_private(handle, user, trusted):
                _fail("the native descriptor evidence changed privacy while reading", code="privacy-unproven")
            if cutover is not None and stamp is not None:
                identity, descriptor = win._file_identity(handle), win._read_handle(handle).hex()
                if _stamp(handle, fd) != stamp:
                    _fail("the native descriptor evidence changed while reading", code="state-conflict")
                cutover[sidecar] = stamp, identity, descriptor
    except (ValueError, TypeError, RecursionError):
        _fail("the private native descriptor evidence is malformed", code="binding-violation")
    if (
        not isinstance(document, dict) or set(document) != {"members", "state"}
        or not isinstance(document["members"], dict) or document["state"] != state
        or _digests(document["members"]) != expected_permissions
    ):
        _fail("the private native descriptor evidence differs from the sealed cleanup", code="binding-violation")
    members = document["members"]
    _require_private_replay(members)
    backup_members = _collect(source, private=True, cutover=cutover)
    if _state(backup_members) != state or backup_members.keys() != members.keys() or any(
        item["checksum"] != members[relative]["checksum"] for relative, item in backup_members.items()
    ):
        _fail("the private original's bytes differ from the sealed cleanup", code="state-conflict")
    return source, members


def check_original(
    backup_ref: Mapping[str, Any], expected_permissions: Mapping[str, str], *, private_root: Path,
) -> None:
    _verified_original(backup_ref, expected_permissions, private_root)


def bind_original(
    backup_ref: Mapping[str, Any], expected_permissions: Mapping[str, str], *, private_root: Path,
) -> Callable[[], None]:
    entries: _CutoverEntries = {}
    source, _ = _verified_original(backup_ref, expected_permissions, private_root, cutover=entries)
    return lambda: _recheck_cutover(source, entries, private_root=private_root)


def _matches_replay(actual: Mapping[str, Any], expected: Mapping[str, Any]) -> bool:
    return actual.keys() == expected.keys() and all(
        item == {**expected[relative], "identity": item["identity"]} for relative, item in actual.items()
    )


def check_restored(
    target: Path, backup_ref: Mapping[str, Any], expected_permissions: Mapping[str, str], *,
    private_root: Path, expected_identity: str | None = None,
) -> None:
    _, expected = _verified_original(backup_ref, expected_permissions, private_root)
    observed = _collect(target)
    if (
        expected_identity is not None and observed[_ROOT]["identity"] != expected_identity
        or not _matches_replay(observed, expected)
    ):
        _fail("the previously restored Windows tree differs from the retained original", code="state-conflict")


def _delete_members(root: Path, members: Mapping[str, Any]) -> None:
    """Dispose of a rehearsal or failed replay stage, never a live original."""
    with _parents(root) as volume:
        # Dispose of all descendants before their parents, irrespective of
        # whether a filename sorts before the root marker.
        for relative in sorted(members, key=lambda name: 0 if name == _ROOT else 1 + name.count("/"), reverse=True):
            path = files._canonical(root / relative)
            item = members[relative]
            directory = item["checksum"] is None
            with win._file(path, win._DELETE | win._READ_DATA, share=1, directory=directory) as (handle, fd):
                if _member(path, handle, fd, volume) != item:
                    _fail("a Windows tree member changed before removal", code="state-conflict")
                win._delete_handle(handle, read_only=bool(item["attrs"] & _READONLY))
            if files._lstat(path) is not None:
                _fail("a removed Windows tree member still occupies its former name", code="state-conflict")


def remove_tree(
    target: Path, state: Mapping[str, Any], expected_permissions: Mapping[str, str], backup_ref: Mapping[str, Any], *,
    private_root: Path, custody: AbstractContextManager[tuple[Path, Path, Callable[[], None]]],
    before_withdrawal: Callable[[], None],
) -> None:
    target = files._canonical(target)
    live_entries: _CutoverEntries = {}
    members = _collect(target, for_withdrawal=True, cutover=live_entries)
    if _state(members) != state or _digests(members) != expected_permissions:
        _fail("the live Windows tree differs from the sealed cleanup", code="state-conflict")
    _require_private_replay(members)
    check_original_at_cutover = bind_original(backup_ref, expected_permissions, private_root=private_root)
    with (
        custody as (held, _, recheck_custody),
        _parents(held) as custody_volume,
        _parents(target) as volume,
        win._file(target, directory=True) as (anchor, _),
    ):
        if custody_volume != volume:
            _fail("Windows cleanup custody must be on the live NTFS volume")
        # Keep the file ID alive across readback without blocking a directory rename.
        original_id = win._file_identity(anchor)
        if original_id != members[_ROOT]["identity"]:
            _fail("the selected Windows tree changed before withdrawal", code="state-conflict")
        before_withdrawal()
        moved = False
        try:
            with win._file(target, win._DELETE | win._READ_DATA, share=1, directory=True) as (handle, fd):
                check_original_at_cutover()
                files.require_private_directory(held.parent)
                recheck_custody()
                _recheck_cutover(target, live_entries, opened_root=(handle, fd))
                # A late proof failure must leave a whole original, not a partially disposed tree.
                win._rename_handle(handle, held)
                moved = True
            try:
                if _collect(held) != members:
                    _fail("withdrawn Windows tree failed native readback", code="state-conflict")
            except (ContractError, OSError, RuntimeError):
                # Return the very tree we moved, not a copy of the earlier bytes.
                check_original_at_cutover()
                files.require_private_directory(held.parent)
                recheck_custody()
                with win._file(held, win._DELETE, share=1, directory=True) as (original, _):
                    if win._file_identity(original) != original_id:
                        _fail("the retained Windows tree changed identity", code="state-conflict")
                    win._rename_handle(original, target)  # Never replaces an occupied name.
                    moved = False
                raise
            check_original_at_cutover()
            recheck_custody()
            files.require_private_directory(held.parent)
            files._require_absent_cleanup_destination(target)
        except (ContractError, OSError, RuntimeError) as error:
            if moved:
                raise files.RetainedObjectError(held) from error
            raise


def _prove_private_creation(handle: int, user: Any) -> None:
    if not files._win32_acl_private(handle, user, []) or not win._read_handle_parts(handle)[0] & files._DACL_PROTECTED:
        _fail("the new Windows cleanup object is not private", code="privacy-unproven")


@contextlib.contextmanager
def _create_private_directory(
    path: Path, creation: tuple[Any, Any], *, created: list[Path] | None = None,
) -> Iterator[None]:
    attributes, user = creation
    files._windows_create_private_directory(path, attributes)
    # Record only a name this call created. FileExistsError never reaches here.
    if created is not None:
        created.append(path)
    with win._file(path, share=3, directory=True) as (handle, _):
        _prove_private_creation(handle, user)
        yield


def create_private_original_parent(path: Path, *, private_root: Path) -> None:
    """Exclusively create the empty v2 original container below its vault."""
    path = _private_backup_path(path, private_root)
    with _parents(path), files._windows_private_creation() as creation, _create_private_directory(path, creation):
        pass


def create_private_custody_parent(path: Path) -> os.stat_result:
    """Create the cross-volume hold with protected privacy before any move."""
    with _parents(path), files._windows_private_creation() as (attributes, user):
        files._windows_create_private_directory(path, attributes)
        try:
            with win._file(path, share=3, directory=True) as (handle, fd):
                _prove_private_creation(handle, user)
                return os.fstat(fd)
        except (ContractError, OSError, RuntimeError) as error:
            raise files.RetainedObjectError(path) from error


@contextlib.contextmanager
def _create_private_file(
    path: Path, creation: tuple[Any, Any], *, created: list[Path] | None = None,
) -> Iterator[int]:
    import msvcrt

    attributes, user = creation
    api = win._win32()
    handle = api.CreateFile(
        win._native_path(path), win._READ_CONTROL | win._READ_ATTRIBUTES | win._READ_EA | win._GENERIC_WRITE, 0,
        ctypes.byref(attributes), _CREATE_NEW, win._OPEN_REPARSE_POINT, None,
    )
    if handle in (None, win._INVALID_HANDLE):
        if ctypes.get_last_error() in {80, 183}:
            raise FileExistsError("the private Windows file name is occupied")
        _fail("a private Windows cleanup file could not be created", code="privacy-unproven")
    if created is not None:
        created.append(path)
    fd = None
    try:
        _prove_private_creation(handle, user)
        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        yield fd
    finally:
        if fd is None:
            api.CloseHandle(handle)
        else:
            os.close(fd)


def _populate_private_tree(
    source: Path | None, target: Path, members: Mapping[str, Any], *,
    created: list[Path] | None = None,
) -> None:
    children: dict[str, list[str]] = {}
    for relative in sorted(members.keys() - {_ROOT}):
        parent, _, _ = relative.rpartition("/")
        children.setdefault(parent or _ROOT, []).append(relative)

    def copy_directory(relative: str, creation: tuple[Any, Any]) -> None:
        path = target if relative == _ROOT else target / relative
        with _create_private_directory(
            path, creation, created=created if relative == _ROOT else None,
        ):
            for child in children.get(relative, ()):
                checksum = members[child]["checksum"]
                if checksum is None:
                    copy_directory(child, creation)
                    continue
                output = target / child
                with _create_private_file(output, creation) as fd:
                    if source is None:
                        continue
                    original = source / child
                    digest = hashlib.sha256()
                    with win._file(original, win._READ_DATA, share=1) as (_, incoming):
                        while chunk := os.read(incoming, files._CHUNK):
                            digest.update(chunk)
                            if os.write(fd, chunk) != len(chunk):
                                _fail("a private Windows backup write was incomplete", code="write-failed")
                    if digest.hexdigest() != checksum:
                        _fail("the Windows backup source changed before copying", code="state-conflict")
                    os.fsync(fd)
                files._apply_metadata(original, output)
            if source is not None:
                files._apply_metadata(source / relative, path)

    with files._windows_private_creation() as creation:
        copy_directory(_ROOT, creation)


def _save_private_proof(
    path: Path, document: Mapping[str, Any], *, created: list[Path] | None = None,
) -> None:
    with files._windows_private_creation() as creation, _create_private_file(path, creation, created=created) as fd:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(canonical_json_bytes(document))
            stream.flush()
            os.fsync(fd)


def _replay(staged: Path, initial: Mapping[str, Any], expected: Mapping[str, Any]) -> None:
    for relative, item in sorted(expected.items(), key=lambda pair: (pair[0] != _ROOT, pair[0])):
        path = staged / relative
        access = win._WRITE_DAC | win._WRITE_OWNER | _WRITE_ATTRIBUTES
        with win._file(path, access, share=1, directory=item["checksum"] is None) as (handle, _):
            if win._file_identity(handle) != initial[relative]["identity"]:
                _fail("the staged Windows member changed identity", code="state-conflict")
            win._replay_descriptor(handle, bytes.fromhex(item["descriptor"]))
            if win._basic_information(handle).Attributes != item["attrs"]:
                basic = win._win32().BasicInformation()
                basic.Attributes = (item["attrs"] & ~_DIRECTORY) or stat.FILE_ATTRIBUTE_NORMAL
                if not win._win32().SetFileInformation(handle, win._FILE_INFORMATION_BASIC, ctypes.byref(basic), ctypes.sizeof(basic)):
                    _fail("Windows tree attributes could not be replayed")


@contextlib.contextmanager
def _staging_parent(target: Path, private_root: Path, volume: str) -> Iterator[Path]:
    # Inspect only Git markers on the selected path's ancestors, not other trees.
    checkout = next((path for path in reversed(target.parents) if files._lstat(path / ".git") is not None), None)
    if checkout is not None and not private_root.is_relative_to(checkout):
        try:
            files.require_custody_outside_checkout(private_root)
        except ContractError as error:
            if error.code != "private-scope":
                raise
        else:
            with _parents(private_root / "tree") as vault_volume:
                if vault_volume == volume:
                    yield private_root
                    return
    parent = target.parent if checkout is None else checkout.parent
    files.require_custody_outside_checkout(parent)
    yield parent


def _stage_and_publish(
    target: Path, expected: Mapping[str, Any], *, source: Path | None, private_root: Path,
    before_publish: Callable[[], None] | None = None, on_commit: Callable[[str], None] | None = None,
    original_entries: _CutoverEntries | None = None,
) -> None:
    _require_private_replay(expected)
    with (
        _parents(target) as volume,
        _staging_parent(target, private_root, volume) as parent,
        contextlib.ExitStack() as held,
    ):
        holder = files._private_sibling(parent, ".sbtd-cleanup-windows-")
        holder_identity = holder.lstat()
        stage = holder / "tree"
        destination = target
        published = False
        owned: dict[str, Any] | None = None
        try:
            holder_handle, holder_fd = held.enter_context(win._file(holder, share=3, directory=True))
            if not os.path.samestat(holder_identity, os.fstat(holder_fd)) or win._file_identity(holder_handle)[:16] != volume:
                raise files.RetainedObjectError(holder)
            user = held.enter_context(win._current_user_sid())
            if source is None:
                # Rehearse the real cross-parent move and permissioned disposal
                # without publishing any original file contents under a trial name.
                expected = {
                    relative: {**item, "checksum": _EMPTY_HASH if item["checksum"] is not None else None}
                    for relative, item in expected.items()
                }
                destination = files._fresh_sibling(target.parent, ".sbtd-cleanup-proof-")
            files.require_custody_outside_checkout(parent)
            _prove_private_creation(holder_handle, user)
            _populate_private_tree(source, stage, expected)
            # Capture operation-owned content before touching its permissions.
            initial = _collect(stage, private=True)
            if _state(initial) != _state(expected):
                _fail("staged Windows tree differs from the sealed original", code="state-conflict")
            owned = initial
            _replay(stage, initial, expected)
            staged = _collect(stage)
            if not _matches_replay(staged, expected) or any(
                item["identity"] != initial[relative]["identity"] for relative, item in staged.items()
            ):
                _fail("Windows tree bytes or permissions changed during staged replay")
            owned = staged
            if before_publish is not None:
                before_publish()
                if _collect(stage) != owned:
                    _fail("staged Windows tree changed before publication", code="state-conflict")
                files.require_custody_outside_checkout(parent)
                _prove_private_creation(holder_handle, user)
            if files._lstat(destination) is not None:
                raise FileExistsError("the Windows tree publication name is occupied")
            with (
                win._file(stage, win._DELETE | win._READ_DATA, share=1, directory=True) as (handle, fd),
                contextlib.ExitStack() as publication,
            ):
                if _member(stage, handle, fd, volume) != owned[_ROOT]:
                    _fail("staged Windows tree root changed before publication", code="state-conflict")
                if source is not None:
                    if not original_entries:
                        _fail("restoration requires bound original evidence", code="binding-violation")
                    _recheck_cutover(source, original_entries, private_root=private_root, hold=publication)
                try:
                    win._rename_handle(handle, destination)
                except OSError:
                    if files._lstat(destination) is not None:
                        raise FileExistsError("the Windows tree publication name appeared") from None
                    raise
                published = True
            # Reopen and hold the public root through complete native readback
            # and witness delivery. The rename handle is closed for enumeration.
            with win._file(destination, win._READ_DATA, share=1, directory=True) as (handle, _):
                identity = win._file_identity(handle)
                if _collect(destination) != owned or identity != owned[_ROOT]["identity"]:
                    _fail("published Windows tree failed native identity and permission readback")
                if on_commit is not None:
                    on_commit(identity)
            if source is None:
                _delete_members(destination, owned)
        except (ContractError, OSError, RuntimeError) as error:
            if published:
                raise files.RetainedObjectError(destination) from error
            if source is not None and owned is not None:
                # Verified bytes may be the last complete copy. Keep the error
                # and public no-write outcome; this path is only for reconciliation.
                retained = files.RetainedObjectError(stage).retained_refs
                error.retained_refs = [*getattr(error, "retained_refs", ()), *retained]
                raise
            try:
                if owned is not None:
                    _delete_members(stage, owned)
                held.close()
                files._release_removal_holder(holder, holder_identity)
            except (ContractError, OSError, RuntimeError):
                retained = files.RetainedObjectError(holder)
                if not isinstance(error, FileExistsError):
                    raise retained from error
                # The cleanup failure cannot change which actor occupied the
                # public name. Preserve the no-publication signal for retry.
                error.retained_refs = retained.retained_refs
            raise
        else:
            try:
                held.close()
                files._release_removal_holder(holder, holder_identity)
            except files.RetainedObjectError:
                raise
            except (ContractError, OSError, RuntimeError) as error:
                raise files.RetainedObjectError(holder) from error


def create_original(
    target: Path, destination: Path, state: Mapping[str, Any], expected_permissions: Mapping[str, str], *,
    private_root: Path,
) -> dict[str, Any]:
    """Verify replay before acquiring a fresh, separately private original."""
    target = files._canonical(target)
    destination = _private_backup_path(destination, private_root)
    if destination.is_relative_to(target) or target.is_relative_to(destination):
        _fail("the native cleanup original overlaps the live target", code="scope-conflict")
    members = _collect(target)
    if _state(members) != state or _digests(members) != expected_permissions:
        _fail("the live Windows tree differs from the sealed preview", code="state-conflict")
    if files._lstat(destination) is not None or files._lstat(files._canonical(_sidecar(destination))) is not None:
        _fail("the native cleanup original must use a fresh private path", code="state-conflict")
    _stage_and_publish(target, members, source=None, private_root=private_root)
    # Rehearsal leftovers already ride on RetainedObjectError. A later partial
    # copy or sidecar is also operation-owned and is not a verified backup.
    created: list[Path] = []
    try:
        with _parents(destination):
            _populate_private_tree(target, destination, members, created=created)
            _save_private_proof(
                _sidecar(destination), {"state": state, "members": members}, created=created,
            )
        backup_ref = {"path": str(destination), "state": dict(state)}
        check_original(backup_ref, expected_permissions, private_root=private_root)
        if _collect(target) != members:
            _fail("the live Windows tree changed while its private original was prepared", code="state-conflict")
        return backup_ref
    except (ContractError, OSError, RuntimeError) as error:
        if created:
            refs = {ref["path"]: ref for ref in getattr(error, "retained_refs", ())}
            for ref in files.RetainedObjectError(*created).retained_refs:
                refs.setdefault(ref["path"], ref)
            # Keep the native failure code while carrying the same evidence
            # on ordinary IO errors as on a RetainedObjectError.
            setattr(error, "retained_refs", list(refs.values()))
        raise


def restore_tree(
    backup_ref: Mapping[str, Any], target: Path, expected_permissions: Mapping[str, str], *,
    private_root: Path, before_publish: Callable[[], None],
    on_commit: Callable[[str], None] | None = None,
) -> None:
    """Publish an absent tree and report its verified identity before stage disposal."""
    target = Path(target)
    if not target.name or target.name == "..":
        _fail("Windows cleanup recovery requires a normalized target name", code="scope-conflict")
    # Validate the parent without following a late occupant at the target itself.
    target = files._canonical(target.parent) / target.name
    win._native_path(target)
    original_entries: _CutoverEntries = {}
    source, members = _verified_original(backup_ref, expected_permissions, private_root, cutover=original_entries)
    if target.is_relative_to(source) or source.is_relative_to(target):
        _fail("the Windows cleanup target overlaps its original", code="scope-conflict")
    if files._lstat(target) is not None:
        raise FileExistsError("the Windows restoration target is occupied")

    def check() -> None:
        before_publish()
        check_original(backup_ref, expected_permissions, private_root=private_root)

    _stage_and_publish(
        target, members, source=source, private_root=private_root, before_publish=check, on_commit=on_commit,
        original_entries=original_entries,
    )
