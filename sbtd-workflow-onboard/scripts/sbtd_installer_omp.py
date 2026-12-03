"""Consume the installer menu's preflight at the exact OMP destination checked."""
from __future__ import annotations

import base64
import ctypes
import errno
import hashlib
import json
import os
import secrets
import stat
import sys
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from functools import cache, partial
from pathlib import Path

if __name__ == "__main__" and getattr(sys.flags, "safe_path", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from onboard_contracts import ContractError
from sbtd_migration_files import _entry_at, _is_reparse, _lstat, _search_directory_flags
from sbtd_project import TaskDataError, open_regular_file


INSTALLER_OMP_WRITE_CONTRACT = 2
_WINDOWS_TRAVERSE = 0x0020


class DestinationChanged(RuntimeError):
    pass


class RulesMirrorError(RuntimeError):
    pass


class RulesScopeChanged(DestinationChanged):
    def __init__(self) -> None:
        super().__init__("the approved first-run OMP destination changed")


def _identity(info: os.stat_result | None, *, directory: bool) -> list[int] | None:
    if info is None:
        return None
    matches_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not info.st_ino or not matches_type(info.st_mode) or _is_reparse(info):
        raise DestinationChanged
    return [info.st_dev, info.st_ino]


def resolve_destination(target: Path) -> Path:
    """Bind the nearest existing entry before appending an absent suffix."""
    target = target.absolute()
    prefix = target
    while (info := _lstat(prefix)) is None:
        if prefix.name in {"", ".."}:
            raise DestinationChanged
        prefix = prefix.parent
    try:
        physical = prefix.resolve(strict=True)
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
            info = prefix.stat()
        measured = physical.lstat()
    except (OSError, RuntimeError):
        raise DestinationChanged from None
    if not os.path.samestat(info, measured):
        raise DestinationChanged
    return physical / target.relative_to(prefix)


def destination_identity(path: Path) -> list[list[int] | None]:
    """Seal the physical directory chain, including where absence starts."""
    return [
        *(_identity(_lstat(parent), directory=True) for parent in reversed(path.parents)),
        _identity(_lstat(path), directory=False),
    ]


@dataclass
class RulesMirrorPlan:
    """First-run approval carried by the installer, never by a stored receipt."""

    target: str
    physical: str
    identities: list[list[int] | None]
    action: str
    agents_target: str
    skills_root: str

    @classmethod
    def from_token(cls, token: str) -> RulesMirrorPlan:
        return cls(*_decode_binding(token))

    def token(self) -> str:
        return _encode_binding([
            self.target, self.physical, self.identities, self.action, self.agents_target, self.skills_root,
        ])

    def require_scope(self, action: str, agents_target: Path, skills_root: Path) -> None:
        if (action, str(agents_target), str(skills_root)) != (self.action, self.agents_target, self.skills_root):
            raise RulesScopeChanged

    def require_destination(
        self, target: Path, physical: Path, observed: list[list[int] | None],
    ) -> None:
        if (
            str(target) != self.target or str(physical) != self.physical
            or observed != self.identities or observed[-1] is not None
            or _lstat(physical.with_name("AGENTS.md")) is not None
        ):
            raise RulesScopeChanged

    def require_current(self) -> None:
        target = Path(self.target)
        try:
            physical = resolve_destination(target)
        except DestinationChanged as error:
            raise RulesScopeChanged from error
        self.require_destination(target, physical, destination_identity(physical))

    def prepare_setup_parent(self, directory: Path) -> None:
        """Exclusively create only the part of this setup mkdir needed by MCP."""
        path = Path(self.physical)
        for child in (path, path.parent):
            parent = child.parent
            count = len(parent.parts)
            if directory.parts[:count] != parent.parts:
                continue
            self.require_current()
            if self.identities[count - 1] is None:
                try:
                    with ExitStack() as stack:
                        _, created = _pin_parent(child, self.identities[:count], stack)
                        self.identities[:count] = created
                        self.require_current()
                except DestinationChanged as error:
                    raise RulesScopeChanged from error
            return


def verify_file(fd: int, expected: list[int] | None) -> None:
    if _identity(os.fstat(fd), directory=False) != expected:
        raise DestinationChanged


def destination_token(
    path: Path, identity: list[list[int] | None], raw: bytes | None, *, rules_source: Path | None = None,
) -> str:
    checksum = None if raw is None else hashlib.sha256(raw).hexdigest()
    return _encode_binding([str(path), identity, checksum, str(rules_source) if rules_source is not None else None])


def _encode_binding(binding: list) -> str:
    # PowerShell 5.1 does not pass embedded JSON quotes reliably as native arguments.
    return base64.urlsafe_b64encode(json.dumps([INSTALLER_OMP_WRITE_CONTRACT, binding]).encode()).decode()


def _decode_binding(token: str) -> list:
    version, binding = json.loads(base64.urlsafe_b64decode(token))
    if version != INSTALLER_OMP_WRITE_CONTRACT:
        raise ValueError("the OMP installer proof uses a different write contract")
    return binding


def print_destination_preflight(
    path: Path, identity: list[list[int] | None], raw: bytes | None, *,
    powershell: bool = False, rules_source: Path | None = None,
) -> None:
    print(destination_token(path, identity, raw, rules_source=rules_source))
    if powershell and raw is not None:
        # Only the PowerShell consumer needs the inspected bytes for native JSON merging.
        print("omp-json:" + base64.b64encode(raw).decode())


def _rename_posix_parent(stage_fd: int, parent_fd: int, name: str) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
        rename, exclusive = libc.renameatx_np, 0x4  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename, exclusive = libc.renameat2, 1  # RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, "exclusive directory publication is unavailable")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    entry = os.fsencode(name)
    if rename(stage_fd, entry, parent_fd, entry, exclusive):
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise DestinationChanged
        raise OSError(code, os.strerror(code))


def _create_posix_parent(parent_fd: int, name: str, stack: ExitStack) -> int:
    # mkdir cannot return a descriptor. Bind the candidate inside a private
    # scratch directory on the same filesystem, then expose it without replacement.
    stage = ".sbtd-omp-parent-" + secrets.token_hex(16)
    os.mkdir(stage, 0o700, dir_fd=parent_fd)
    stage_fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        stage_info = os.fstat(stage_fd)
        if stage_info.st_uid != os.geteuid() or stage_info.st_mode & 0o077:
            raise DestinationChanged
        if sys.platform == "darwin":
            from sbtd_migration_files import _require_darwin_acl_absent

            _require_darwin_acl_absent(stage_fd)
        try:
            os.mkdir(name, dir_fd=stage_fd)
            fd = os.open(name, _search_directory_flags(), dir_fd=stage_fd)
            stack.callback(os.close, fd)
            created = os.fstat(fd)
            try:
                _rename_posix_parent(stage_fd, parent_fd, name)
            finally:
                remaining = _entry_at(stage_fd, name)
                if remaining is not None and os.path.samestat(created, remaining):
                    os.rmdir(name, dir_fd=stage_fd)
            return fd
        finally:
            remaining = _entry_at(parent_fd, stage)
            if remaining is not None and os.path.samestat(stage_info, remaining):
                os.rmdir(stage, dir_fd=parent_fd)
    finally:
        os.close(stage_fd)


@cache
def _windows_parent_creator():
    from ctypes import wintypes as w

    class UnicodeString(ctypes.Structure):
        _fields_ = [("length", w.USHORT), ("capacity", w.USHORT), ("buffer", w.LPWSTR)]

    class ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("length", w.ULONG), ("root", w.HANDLE), ("name", ctypes.POINTER(UnicodeString)),
            ("flags", w.ULONG), ("security", ctypes.c_void_p), ("quality", ctypes.c_void_p),
        ]

    create = ctypes.WinDLL("ntdll").NtCreateFile
    create.restype = w.LONG
    create.argtypes = (
        ctypes.POINTER(w.HANDLE), w.ULONG, ctypes.POINTER(ObjectAttributes), ctypes.c_void_p,
        ctypes.c_void_p, w.ULONG, w.ULONG, w.ULONG, w.ULONG, ctypes.c_void_p, w.ULONG,
    )

    def create_parent(parent: int, name: str) -> int:
        native = ctypes.create_unicode_buffer(name)
        capacity = ctypes.sizeof(native)
        path = UnicodeString(capacity - ctypes.sizeof(w.WCHAR), capacity, ctypes.cast(native, w.LPWSTR))
        # Do not follow a reparse point that occupied the name after preflight.
        attributes = ObjectAttributes(ctypes.sizeof(ObjectAttributes), parent, ctypes.pointer(path), 0x1040)
        handle = w.HANDLE()
        io_status = (ctypes.c_void_p * 2)()  # IO_STATUS_BLOCK: status union, ULONG_PTR information.
        status = create(
            ctypes.byref(handle), _WINDOWS_TRAVERSE | 0x00100080,  # SYNCHRONIZE | FILE_READ_ATTRIBUTES
            ctypes.byref(attributes), io_status, None, 0,
            3, 2, 0x21,  # Share read/write, FILE_CREATE, DIRECTORY_FILE | SYNCHRONOUS_IO_NONALERT.
            None, 0,
        )
        if status & 0xffffffff == 0xc0000035:  # STATUS_OBJECT_NAME_COLLISION
            raise DestinationChanged
        if status:
            raise OSError(f"could not create an OMP parent directory (NTSTATUS 0x{status & 0xffffffff:08x})")
        return handle.value

    return create_parent


def _create_windows_parent(parent: int, name: str, stack: ExitStack) -> tuple[int, int]:
    import msvcrt
    from sbtd_retirement_permissions import _win32

    # Exclusive creation returns the object and denies delete sharing in the same call.
    handle = _windows_parent_creator()(parent, name)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _win32().CloseHandle(handle)
        raise
    stack.callback(os.close, fd)
    return handle, fd


def _pin_parent(path, identities, stack):
    parent_fd = parent_handle = None
    pinned = []
    if os.name == "nt":
        from sbtd_retirement_permissions import _file as windows_file

    for directory, expected in zip(reversed(path.parents), identities, strict=True):
        entry = directory.name if parent_fd is not None else directory
        info = _entry_at(parent_fd, directory.name) if parent_fd is not None else _lstat(directory)
        if _identity(info, directory=True) != expected:
            raise DestinationChanged
        if os.name == "nt":
            if expected is None:
                parent_handle, fd = _create_windows_parent(parent_handle, directory.name, stack)
            else:
                parent_handle, fd = stack.enter_context(
                    windows_file(directory, _WINDOWS_TRAVERSE, share=3, directory=True)
                )
        elif expected is None:
            fd = _create_posix_parent(parent_fd, directory.name, stack)
        else:
            fd = os.open(entry, _search_directory_flags(), dir_fd=parent_fd)
            stack.callback(os.close, fd)
        measured = _identity(os.fstat(fd), directory=True)
        if expected is None:
            named = _entry_at(parent_fd, directory.name) if parent_fd is not None else _lstat(directory)
            if _identity(named, directory=True) != measured:
                raise DestinationChanged
        elif measured != expected:
            raise DestinationChanged
        if os.name != "nt":
            parent_fd = fd
        pinned.append(measured)
    return parent_fd, pinned


def _render(raw: bytes | None, name: str, server: dict) -> bytes:
    data = {} if raw is None else json.loads(raw.decode("utf-8-sig"))
    data.setdefault("mcpServers", {})[name] = server
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    return text.replace("\n", os.linesep).encode("utf-8")


def _publish(target: Path, token: str, render: Callable[[bytes | None], bytes]) -> Path | None:
    physical, identities, checksum, rules_source = _decode_binding(token)
    path = Path(physical)

    def require_current(expected):
        if str(resolve_destination(target)) != physical or destination_identity(path) != expected:
            raise DestinationChanged

    require_current(identities)
    expected_file = identities[-1]
    rules = path.with_name("AGENTS.md") if rules_source is not None else None
    if rules is not None:
        if expected_file is not None or _lstat(rules) is not None:
            raise DestinationChanged
        with open_regular_file(Path(rules_source), "OMP global rules template") as source:
            rules_bytes = source.read()
            rules_mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode) & 0o777
    if expected_file is None:
        # Recheck after rendering; the PowerShell payload can wait on stdin.
        payload = render(None)
        require_current(identities)
    with ExitStack() as stack:
        parent_fd, pinned = _pin_parent(path, identities[:-1], stack)
        entry = path.name if parent_fd is not None else path
        # Never truncate before checking both the object and the bytes.
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        if expected_file is None:
            require_current([*pinned, None])
            if rules is not None and _lstat(rules) is not None:
                raise DestinationChanged
            fd = os.open(entry, flags | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=parent_fd)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
        else:
            fd = os.open(entry, flags, dir_fd=parent_fd)
            with os.fdopen(fd, "r+b") as stream:
                verify_file(fd, expected_file)
                raw = stream.read()
                if hashlib.sha256(raw).hexdigest() != checksum:
                    raise DestinationChanged
                payload = render(raw)
                require_current(identities)
                stream.seek(0)
                stream.write(payload)
                stream.truncate()
        if rules is not None:
            # Keep the same pinned parent, and never replace a concurrent rules file.
            try:
                if (
                    str(resolve_destination(target.parent)) != str(rules.parent)
                    or destination_identity(rules) != [*pinned, None]
                ):
                    raise DestinationChanged
                entry = rules.name if parent_fd is not None else rules
                fd = os.open(entry, flags | os.O_CREAT | os.O_EXCL, rules_mode, dir_fd=parent_fd)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(rules_bytes)
            except (DestinationChanged, OSError) as error:
                raise RulesMirrorError(str(rules)) from error
    return rules


def _powershell_payload(_raw: bytes | None) -> bytes:
    return sys.stdin.buffer.read()


def _main() -> int:
    target, token, name, *server_args = sys.argv[1:]
    try:
        if server_args == ["--powershell"]:
            render = _powershell_payload
        else:
            command, arguments, environment = server_args
            server = {"type": "stdio", "command": command, "args": json.loads(arguments), "env": json.loads(environment)}
            render = partial(_render, name=name, server=server)
        rules = _publish(Path(target), token, render)
    except DestinationChanged:
        print("The MCP configuration changed after preflight. No configuration was written.", file=sys.stderr)
        return 2
    except RulesMirrorError as error:
        print(f"The MCP configuration was updated, but the OMP rules mirror could not be created at {error}.",
              file=sys.stderr)
        return 2
    except (ContractError, TaskDataError, OSError, TypeError, ValueError):
        print("The selected MCP configuration could not be safely updated.", file=sys.stderr)
        return 2
    print(f"wrote {name} MCP server to {target}")
    if rules is not None:
        print(f"wrote omp global AGENTS.md to {rules}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
