"""Native Windows file permissions for scoped retirement and recovery only.

Regular-file evidence binds basic attributes and a self-relative owner/group
and DACL descriptor. Keep it in private evidence; replay only on an
operation-owned, unpublished file.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import hashlib
import os
import stat
import struct
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NoReturn

from onboard_contracts import ContractError
from sbtd_project import TaskDataError, _reject_windows_reparse_points

INSTALLER_WRITE_CONTRACT = 3

_READ_CONTROL = 0x00020000
_WRITE_DAC = 0x00040000
_WRITE_OWNER = 0x00080000
_DELETE = 0x00010000
_READ_DATA = 0x0001
_FILE_TRAVERSE = 0x0020
_GENERIC_WRITE = 0x40000000
_READ_ATTRIBUTES = 0x0080
_READ_EA = 0x0008
_SHARE_ALL = 7
_OPEN_EXISTING = 3
_OPEN_REPARSE_POINT = 0x00200000
_BACKUP_SEMANTICS = 0x02000000
_OWNER_INFORMATION = 1
_GROUP_INFORMATION = 2
_DACL_INFORMATION = 4
# Non-audit SACL qualifiers: integrity, attributes, policy, trust label, access filter.
_ACCESS_QUALIFIERS = 0x10 | 0x20 | 0x40 | 0x80 | 0x100
_DACL_PRESENT = 0x0004
_DACL_AUTO_INHERIT_REQ = 0x0100
_DACL_AUTO_INHERITED = 0x0400
_SELF_RELATIVE = 0x8000
_DACL_CONTROL = 0x950F  # self-relative, defaulted, present, inheritance, protection
_SACL_CONTROL = 0x2A30
_FILE_INFORMATION_BASIC = 0
_FILE_INFORMATION_RENAME = 3
_FILE_STREAM_INFO = 7
_NT_FILE_EA_INFORMATION = 7  # FILE_INFORMATION_CLASS, not FILE_INFO_BY_HANDLE_CLASS
_FILE_ID_INFO = 18
_FILE_INFORMATION_DISPOSITION_EX = 21
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_EFFECTIVE_TOKEN = ctypes.c_void_p(-6)  # GetCurrentThreadEffectiveToken(), a query-only pseudo-handle
_TOKEN_USER = 1
_SD = struct.Struct("<BBHIIII")
_ACL = struct.Struct("<BBHHH")
_ACE = struct.Struct("<BBH")
_MAX_DESCRIPTOR = 1 << 17
_FILE_PERMISSION_TAG = b"sbtd-win32-file-permissions-v2\x00"
_FILE_PERMISSION_HEADER = struct.Struct(f"<{len(_FILE_PERMISSION_TAG)}sI")
_FILE_ATTRIBUTES = (
    stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
    | stat.FILE_ATTRIBUTE_ARCHIVE | stat.FILE_ATTRIBUTE_NORMAL | stat.FILE_ATTRIBUTE_NOT_CONTENT_INDEXED
)

WINDOWS_STAGE_PRIVACY_CODE = "windows-staging-privacy-unproven"
WINDOWS_STAGE_PRIVACY_REASON = "Windows staging privacy cannot be proved; preserve the originals and use a disjoint plan."
_STAGED_METADATA_ACCESS = _READ_ATTRIBUTES | _READ_CONTROL | 0x00100000  # SYNCHRONIZE
_DescriptorParts = tuple[int, bytes, bytes, bytes]
_StagePrincipals = tuple[bytes, frozenset[bytes]]


def _unproved(message: str) -> NoReturn:
    raise ContractError("permissions-unproven", message, exit_code=3)


def _sid_end(raw: bytes, offset: int, limit: int) -> int:
    if not _SD.size <= offset <= limit - 8 or offset % 4:
        _unproved("Windows security descriptor contains an invalid SID offset")
    count = raw[offset + 1]
    end = offset + 8 + 4 * count
    if raw[offset] != 1 or count > 15 or end > limit:
        _unproved("Windows security descriptor contains an unsupported SID")
    return end


def _parts(raw: bytes, *, native: bool = False) -> tuple[int, bytes, bytes, bytes]:
    if not isinstance(raw, bytes) or not _SD.size <= len(raw) <= _MAX_DESCRIPTOR:
        _unproved("Windows security descriptor is missing or malformed")
    revision, reserved, control, owner, group, sacl, dacl = _SD.unpack_from(raw)
    if revision != 1 or reserved or not control & _SELF_RELATIVE:
        _unproved("Windows security descriptor is not supported self-relative data")
    if native:
        # The OS returns only requested SACL qualifiers, not audit entries.
        if sacl:
            if not _SD.size <= sacl <= len(raw) - _ACL.size:
                _unproved("Windows access qualifiers could not be inspected")
            if _ACL.unpack_from(raw, sacl)[3]:
                _unproved("Windows file has an unsupported system access qualifier")
            sacl = 0
        control &= ~_SACL_CONTROL
    if sacl or control & ~_DACL_CONTROL:
        _unproved("Windows security descriptor control flags are not supported")
    if not control & _DACL_PRESENT:
        _unproved("Windows file has an absent DACL")
    if not dacl:
        _unproved("Windows file has a null DACL")
    if not _SD.size <= dacl <= len(raw) - _ACL.size or dacl % 4:
        _unproved("Windows security descriptor contains an invalid DACL offset")
    acl_revision, zero, size, count, zero2 = _ACL.unpack_from(raw, dacl)
    limit = dacl + size
    if acl_revision not in {2, 4} or zero or zero2 or size < _ACL.size or limit > len(raw):
        _unproved("Windows file has an unsupported DACL header")
    if not count:
        _unproved("Windows file has an empty DACL")
    owner_end = _sid_end(raw, owner, len(raw))
    group_end = _sid_end(raw, group, len(raw))
    spans = sorted({(owner, owner_end), (group, group_end), (dacl, limit)})
    if any(end > next_start for (_, end), (next_start, _) in zip(spans, spans[1:])):
        _unproved("Windows security descriptor components overlap")
    start = cursor = dacl + _ACL.size
    for _ in range(count):
        if cursor > limit - 16:
            _unproved("Windows DACL entry is truncated")
        kind, flags, ace_size = _ACE.unpack_from(raw, cursor)
        end = cursor + ace_size
        if kind not in {0, 1} or flags & ~0x1F or end > limit:
            _unproved("Windows DACL contains an unsupported access rule")
        # Basic allow/deny ACEs: four-byte header, DWORD mask, then one SID.
        if _sid_end(raw, cursor + 8, end) != end:
            _unproved("Windows DACL entry contains unsupported trailing data")
        cursor = end
    # Ignore ACL allocation slack and descriptor offsets, not ACE flags or order.
    acl = _ACL.pack(acl_revision, 0, cursor - dacl, count, 0) + raw[start:cursor]
    return control, raw[owner:owner_end], raw[group:group_end], acl


def _pack(control: int, owner: bytes, group: bytes, acl: bytes) -> bytes:
    a = _SD.size
    b = a + len(owner)
    c = b + len(group)
    return _SD.pack(1, 0, control, a, b, 0, c) + owner + group + acl


def _require_file_attributes(attributes: int) -> None:
    if attributes & stat.FILE_ATTRIBUTE_ENCRYPTED:
        _unproved("retirement cannot preserve Windows file encryption")
    normal = stat.FILE_ATTRIBUTE_NORMAL
    if not attributes or attributes & ~_FILE_ATTRIBUTES or (attributes & normal and attributes != normal):
        _unproved("retirement cannot preserve unsupported Windows file attributes")


def _pack_file_permissions(attributes: int, descriptor: bytes) -> bytes:
    return _FILE_PERMISSION_HEADER.pack(_FILE_PERMISSION_TAG, attributes) + descriptor


def _file_permission_parts(raw: bytes, *, private_replay: bool = False) -> tuple[int, bytes]:
    if not isinstance(raw, bytes) or not raw.startswith(_FILE_PERMISSION_TAG):
        _unproved("Windows retirement evidence does not bind native file attributes")
    if len(raw) < _FILE_PERMISSION_HEADER.size:
        _unproved("Windows native file permission evidence is truncated")
    _, attributes = _FILE_PERMISSION_HEADER.unpack_from(raw)
    _require_file_attributes(attributes)
    parts = _parts(raw[_FILE_PERMISSION_HEADER.size:])
    if private_replay:
        _require_private_replay_acl(parts)
    return attributes, _pack(*parts)


def _stage_principals() -> _StagePrincipals:
    from sbtd_migration_files import _win32 as privacy_api, _win32_well_known_sids

    if os.name != "nt":
        _unproved("native Windows staging privacy is unavailable on this platform")
    try:
        with _current_user_sid() as user, _win32_well_known_sids() as trusted:
            length = privacy_api().GetLengthSid
            owner = ctypes.string_at(user, length(user))
            return owner, frozenset((owner, *(ctypes.string_at(sid, length(sid)) for sid in trusted)))
    except (OSError, ctypes.ArgumentError):
        raise ContractError(WINDOWS_STAGE_PRIVACY_CODE, WINDOWS_STAGE_PRIVACY_REASON) from None


def _require_private_replay_acl(parts: _DescriptorParts, principals: _StagePrincipals | None = None) -> None:
    user, trusted = _stage_principals() if principals is None else principals
    _, owner, _, acl = parts
    if owner != user:
        raise ContractError(WINDOWS_STAGE_PRIVACY_CODE, "Windows file owner cannot be replayed while keeping staging private")
    cursor = _ACL.size
    while cursor < len(acl):
        kind, _, size = _ACE.unpack_from(acl, cursor)
        end = cursor + size
        mask, = struct.unpack_from("<I", acl, cursor + _ACE.size)
        # Never infer safety from deny ordering or the parent directory.
        # Inherit-only grants can reach a child in a staged directory tree.
        if kind == 0 and mask & ~_STAGED_METADATA_ACCESS and acl[cursor + 8:end] not in trusted:
            raise ContractError(WINDOWS_STAGE_PRIVACY_CODE, WINDOWS_STAGE_PRIVACY_REASON)
        cursor = end


def require_private_file_replay(raw: bytes) -> None:
    """Prove the captured file DACL cannot expose staged content or let others alter it."""
    _file_permission_parts(raw, private_replay=True)


def digest(raw: bytes) -> str:
    """Stable proof of basic attributes, owner, group and supported DACL semantics."""
    return hashlib.sha256(_pack_file_permissions(*_file_permission_parts(raw))).hexdigest()


@functools.cache
def _win32() -> Any:
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    pointer = ctypes.c_void_p
    out = ctypes.POINTER(pointer)

    def bind(dll: Any, name: str, result: Any, *arguments: Any) -> Any:
        function = getattr(dll, name)
        function.restype = result
        function.argtypes = arguments
        return function

    class RenameInformation(ctypes.Structure):
        _fields_ = [
            ("Flags", w.DWORD), ("RootDirectory", w.HANDLE),
            ("FileNameLength", w.DWORD), ("FileName", w.WCHAR * 1),
        ]

    class BasicInformation(ctypes.Structure):
        _fields_ = [
            ("CreationTime", ctypes.c_longlong), ("LastAccessTime", ctypes.c_longlong),
            ("LastWriteTime", ctypes.c_longlong), ("ChangeTime", ctypes.c_longlong),
            ("Attributes", w.DWORD),
        ]

    return types.SimpleNamespace(
        CreateFile=bind(kernel, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD,
                        pointer, w.DWORD, w.DWORD, w.HANDLE),
        CloseHandle=bind(kernel, "CloseHandle", w.BOOL, w.HANDLE),
        FinalName=bind(kernel, "GetFinalPathNameByHandleW", w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD),
        GetFileInformation=bind(kernel, "GetFileInformationByHandleEx", w.BOOL, w.HANDLE,
                                ctypes.c_int, pointer, w.DWORD),
        QueryInformation=bind(ntdll, "NtQueryInformationFile", w.LONG, w.HANDLE,
                              pointer, pointer, w.ULONG, ctypes.c_int),
        LocalFree=bind(kernel, "LocalFree", pointer, pointer),
        GetTokenInformation=bind(security, "GetTokenInformation", w.BOOL, w.HANDLE,
                                 ctypes.c_int, pointer, w.DWORD, ctypes.POINTER(w.DWORD)),
        IsValidSid=bind(security, "IsValidSid", w.BOOL, pointer),
        EqualSid=bind(security, "EqualSid", w.BOOL, pointer, pointer),
        GetSecurity=bind(security, "GetSecurityInfo", w.DWORD, w.HANDLE, ctypes.c_int,
                         w.DWORD, out, out, out, out, out),
        SecurityLength=bind(security, "GetSecurityDescriptorLength", w.DWORD, pointer),
        BackupWrite=bind(kernel, "BackupWrite", w.BOOL, w.HANDLE, pointer, w.DWORD,
                         ctypes.POINTER(w.DWORD), w.BOOL, w.BOOL, out),
        SetFileInformation=bind(kernel, "SetFileInformationByHandle", w.BOOL, w.HANDLE,
                                ctypes.c_int, pointer, w.DWORD),
        RenameInformation=RenameInformation,
        BasicInformation=BasicInformation,
    )


@contextlib.contextmanager
def _current_user_sid() -> Iterator[ctypes.c_void_p]:
    """Keep the effective token's user SID buffer alive without changing the token."""
    api = _win32()
    size = ctypes.c_ulong()
    api.GetTokenInformation(_EFFECTIVE_TOKEN, _TOKEN_USER, None, 0, ctypes.byref(size))
    if size.value < ctypes.sizeof(ctypes.c_void_p):
        raise OSError("Windows token user size could not be read")
    buffer = ctypes.create_string_buffer(size.value)
    if not api.GetTokenInformation(_EFFECTIVE_TOKEN, _TOKEN_USER, buffer, size, ctypes.byref(size)):
        raise OSError("Windows token user could not be read")
    sid = ctypes.c_void_p.from_buffer(buffer)
    if not sid.value or not api.IsValidSid(sid):
        raise OSError("Windows token user SID is invalid")
    yield sid


def _native_path(path: Path) -> str:
    name = str(path)
    if (
        not path.is_absolute()
        or name.startswith(("\\\\?\\", "\\\\.\\"))
        or any(":" in part or "\x00" in part or part.endswith((".", " ")) for part in path.parts[1:])
    ):
        _unproved("Windows permissions require a canonical, unnamed-stream file path")
    return "\\\\?\\UNC\\" + name[2:] if name.startswith("\\\\") else "\\\\?\\" + name


@contextlib.contextmanager
def _file(
    path: Path, access: int = 0, *, share: int = _SHARE_ALL, directory: bool = False,
    read_ea: bool = True,
) -> Iterator[tuple[int, int]]:
    if os.name != "nt":
        _unproved("native Windows permissions are unavailable on this platform")
    import msvcrt

    native = _native_path(path)
    try:
        _reject_windows_reparse_points(path.parent, "retirement file parent")
    except (OSError, TaskDataError):
        _unproved("Windows file permissions cannot be inspected without following links")
    api = _win32()
    flags = _OPEN_REPARSE_POINT | (_BACKUP_SEMANTICS if directory else 0)
    desired = _READ_CONTROL | _READ_ATTRIBUTES | access
    if read_ea:
        desired |= _READ_EA
    handle = api.CreateFile(native, desired, share, None, _OPEN_EXISTING, flags, None)
    if handle in (None, _INVALID_HANDLE):
        _unproved("Windows file access could not be opened for permission proof")
    try:
        mode = os.O_RDWR if access & _GENERIC_WRITE else os.O_RDONLY
        fd = msvcrt.open_osfhandle(handle, mode | os.O_BINARY)
    except OSError:
        api.CloseHandle(handle)
        _unproved("Windows file handle could not be inspected")
    try:
        try:
            info = os.fstat(fd)
        except OSError:
            _unproved("Windows file identity could not be inspected")
        matches_type = stat.S_ISDIR if directory else stat.S_ISREG
        if (
            not matches_type(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not directory and info.st_nlink != 1
        ):
            _unproved("opened Windows directory has an unsafe type" if directory
                      else "opened Windows file is not a single-link regular file")
        size = api.FinalName(handle, None, 0, 0)
        if not size:
            _unproved("Windows file path identity could not be verified")
        name = ctypes.create_unicode_buffer(size)
        result = api.FinalName(handle, name, size, 0)
        if not 0 < result < size or os.path.normcase(name.value) != os.path.normcase(native):
            _unproved("Windows file handle does not resolve to the selected physical path")
        yield handle, fd
    finally:
        os.close(fd)


def _read_handle_parts(handle: int) -> tuple[int, bytes, bytes, bytes]:
    api = _win32()
    descriptor = ctypes.c_void_p()
    flags = _OWNER_INFORMATION | _GROUP_INFORMATION | _DACL_INFORMATION | _ACCESS_QUALIFIERS
    status = api.GetSecurity(handle, 1, flags, None, None, None, None, ctypes.byref(descriptor))
    try:
        if status or not descriptor.value:
            _unproved("Windows owner, group, DACL or access qualifiers cannot be inspected")
        size = api.SecurityLength(descriptor)
        if not _SD.size <= size <= _MAX_DESCRIPTOR:
            _unproved("Windows security descriptor length is invalid")
        return _parts(ctypes.string_at(descriptor, size), native=True)
    finally:
        if descriptor.value:
            api.LocalFree(descriptor)


def _read_handle(handle: int) -> bytes:
    return _pack(*_read_handle_parts(handle))


def _basic_information(handle: int) -> Any:
    api = _win32()
    info = api.BasicInformation()
    if not api.GetFileInformation(handle, _FILE_INFORMATION_BASIC, ctypes.byref(info), ctypes.sizeof(info)):
        _unproved("Windows file attributes could not be verified")
    return info


def _require_no_extended_attributes(handle: int) -> None:
    api = _win32()
    # FILE_EA_INFORMATION reports total extended-attribute bytes. The status
    # block consists of a pointer-sized status union and ULONG_PTR Information.
    io_status = (ctypes.c_size_t * 2)()
    size = ctypes.c_uint32()
    status = api.QueryInformation(handle, io_status, ctypes.byref(size), ctypes.sizeof(size),
                                  _NT_FILE_EA_INFORMATION)
    if status != 0 or io_status[1] != ctypes.sizeof(size) or size.value:
        _unproved("Windows extended attributes are unverified or cannot be preserved")


def _require_preservable_file(handle: int) -> int:
    """Prove basic attributes and absence of metadata our private backup cannot replay."""
    attributes = _basic_information(handle).Attributes
    _require_file_attributes(attributes)
    _require_no_extended_attributes(handle)
    # FILE_STREAM_INFO: next offset, name byte length, two LARGE_INTEGERs,
    # then a UTF-16 name. A short buffer or missing enumeration is not proof.
    buffer = ctypes.create_string_buffer(512)
    if not _win32().GetFileInformation(handle, _FILE_STREAM_INFO, buffer, ctypes.sizeof(buffer)):
        _unproved("Windows file streams could not be verified for retirement")
    following, name_bytes = struct.unpack_from("<II", buffer)
    default_name = "::$DATA".encode("utf-16-le")
    if following or name_bytes != len(default_name) or buffer.raw[24:24 + name_bytes] != default_name:
        _unproved("retirement cannot preserve additional Windows file streams")
    return attributes


def _file_identity(handle: int) -> str:
    # FILE_ID_INFO: ULONGLONG volume serial followed by FILE_ID_128.
    identity = (ctypes.c_ubyte * 24)()
    if not _win32().GetFileInformation(handle, _FILE_ID_INFO, identity, ctypes.sizeof(identity)):
        _unproved("Windows file ID could not be verified")
    volume, identifier = struct.unpack("<Q16s", identity)
    if identifier == bytes(16):
        _unproved("Windows file ID is unavailable")
    return f"{volume:016x}{identifier.hex()}"


def file_identity(path: Path) -> str:
    """Return the volume and 128-bit file ID of a no-follow retirement file."""
    with _file(path) as (handle, _):
        return _file_identity(handle)


def _capture_file_permissions(handle: int) -> bytes:
    attributes = _require_preservable_file(handle)
    descriptor = _read_handle(handle)
    if _basic_information(handle).Attributes != attributes:
        _unproved("Windows file attributes changed during permission observation")
    return _pack_file_permissions(attributes, descriptor)


def capture(path: Path) -> bytes:
    """Capture a replay candidate from an opened, no-follow Windows file."""
    with _file(path) as (handle, _):
        return _capture_file_permissions(handle)


def _apply_permissions(handle: int, fd: int, raw: bytes) -> None:
    if os.fstat(fd).st_size:
        _unproved("Windows permission replay requires an empty unpublished file")
    _replay_descriptor(handle, raw)


def _replay_descriptor(handle: int, raw: bytes) -> None:
    """Replay on an unpublished, operation-owned candidate only."""
    desired = _parts(raw)
    _require_private_replay_acl(desired)
    control, owner, group, acl = desired
    current = _read_handle_parts(handle)
    api = _win32()
    # A successful security write on a privileged runner is not ordinary replay.
    if owner != current[1]:
        _unproved("Windows file owner cannot be replayed within current user authority")
    if current == desired:
        return
    # Ask the file system to retain AUTO_INHERITED rather than clear it on
    # the security write. Exact readback below remains the authority.
    if control & _DACL_AUTO_INHERITED:
        control |= _DACL_AUTO_INHERIT_REQ
    descriptor = _pack(control, owner, group, acl)
    # One WIN32_STREAM_ID: BACKUP_SECURITY_DATA | STREAM_CONTAINS_SECURITY.
    stream = struct.pack("<IIQI", 3, 2, len(descriptor), 0) + descriptor
    context = ctypes.c_void_p()
    written = ctypes.c_ulong()
    try:
        if not api.BackupWrite(
            handle, stream, len(stream), ctypes.byref(written), False, True, ctypes.byref(context),
        ) or written.value != len(stream):
            _unproved("Windows file permissions could not be replayed without elevation")
    finally:
        if context.value:
            api.BackupWrite(handle, None, 0, ctypes.byref(written), True, True, ctypes.byref(context))
    if _read_handle_parts(handle) != desired:
        _unproved("Windows changed staged permission semantics during replay")


def _verify_staged(staged: Path, raw: bytes) -> None:
    # A previously granted handle would not prove the candidate can be reopened.
    with _file(staged, _READ_DATA) as (handle, _):
        if _capture_file_permissions(handle) != raw:
            _unproved("Windows staged file permissions or attributes differ on readback")


def stage_permissions(staged: Path, raw: bytes) -> None:
    """Apply and verify permissions on a caller-owned, private empty file."""
    attributes, descriptor = _file_permission_parts(raw, private_replay=True)
    with _file(staged, _GENERIC_WRITE | _WRITE_DAC | _WRITE_OWNER) as (handle, fd):
        _apply_permissions(handle, fd, descriptor)
        _set_file_attributes(handle, attributes)
        _verify_staged(staged, _pack_file_permissions(attributes, descriptor))


def _set_file_attributes(handle: int, attributes: int) -> None:
    current = _basic_information(handle).Attributes
    _require_file_attributes(current)
    if current == attributes:
        return
    api = _win32()
    info = api.BasicInformation()
    info.Attributes = attributes
    if not api.SetFileInformation(handle, _FILE_INFORMATION_BASIC, ctypes.byref(info), ctypes.sizeof(info)):
        _unproved("Windows staged file attributes could not be set")


def _rename_handle(handle: int, target: Path) -> None:
    """Rename an open file without replacing any existing destination."""
    api = _win32()
    name = _native_path(target).encode("utf-16-le")
    prefix = api.RenameInformation.FileName.offset
    size = max(ctypes.sizeof(api.RenameInformation), prefix + len(name) + 2)
    buffer = ctypes.create_string_buffer(size)  # ReplaceIfExists stays zero.
    info = api.RenameInformation.from_buffer(buffer)
    info.FileNameLength = len(name)
    ctypes.memmove(ctypes.addressof(info) + prefix, name, len(name))
    if not api.SetFileInformation(handle, _FILE_INFORMATION_RENAME, buffer, size):
        if ctypes.get_last_error() in {80, 183}:
            raise FileExistsError("Windows target appeared during publication")
        raise OSError("Windows file handle rename failed")


def _delete_handle(handle: int, *, read_only: bool) -> None:
    # Require POSIX disposition even for writable files. Legacy disposition
    # can keep a delete-pending name visible while metadata handles survive.
    flags = ctypes.c_uint32(0x03 | (0x10 if read_only else 0))
    if not _win32().SetFileInformation(
        handle, _FILE_INFORMATION_DISPOSITION_EX, ctypes.byref(flags), ctypes.sizeof(flags),
    ):
        raise OSError("Windows file handle deletion failed")
