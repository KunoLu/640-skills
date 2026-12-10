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
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import cache, partial
from pathlib import Path

if __name__ == "__main__" and getattr(sys.flags, "safe_path", sys.flags.isolated):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from onboard_contracts import ContractError
from sbtd_migration_files import _entry_at, _hash_stream, _is_reparse, _lstat, _search_directory_flags
from sbtd_project import TaskDataError, open_regular_file


INSTALLER_OMP_WRITE_CONTRACT = 6
_WINDOWS_TRAVERSE = 0x0020


class DestinationChanged(RuntimeError):
    pass


class RulesMirrorError(RuntimeError):
    pass


class RulesScopeChanged(DestinationChanged):
    def __init__(self, *, published: bool = False) -> None:
        self.published = published
        detail = " after publication into the held parent" if published else ""
        super().__init__("the approved first-run OMP destination changed" + detail)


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


def destination_identity(path: Path, *, directory: bool = False) -> list[list[int] | None]:
    """Seal the physical chain, including where absence starts."""
    return [
        *(_identity(_lstat(parent), directory=True) for parent in reversed(path.parents)),
        _identity(_lstat(path), directory=directory),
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
    skills_identities: list[list[int] | None] | None = None
    _setup_directories: dict[Path, list[int]] = field(default_factory=dict, init=False, repr=False)

    @classmethod
    def from_token(cls, token: str) -> RulesMirrorPlan:
        return cls(*_decode_binding(token))

    def token(self) -> str:
        return _encode_binding([
            self.target, self.physical, self.identities, self.action, self.agents_target, self.skills_root,
            self.skills_identities,
        ])

    def require_scope(self, action: str, agents_target: Path, skills_root: Path) -> None:
        if (action, str(agents_target), str(skills_root)) != (self.action, self.agents_target, self.skills_root):
            raise RulesScopeChanged

    def require_destination(
        self, target: Path, physical: Path, observed: list[list[int] | None],
    ) -> None:
        if (
            str(target) != self.target or physical != Path(self.physical)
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

    @property
    def _setup_root(self) -> Path:
        return Path(self.physical).parent.parent

    def covers_setup_target(self, target: Path) -> bool:
        from sbtd_upgrade_paths import path_contains

        root = self._setup_root
        if target.parts[:len(root.parts)] == root.parts or path_contains(target, root):
            return True
        physical = target.resolve()
        if str(physical) != str(target) and path_contains(physical, root):
            # An ordinary writer outside the bound tree must not create it through a link.
            raise RulesScopeChanged
        return False

    def _record_setup_directory(self, path: Path, identity: list[int]) -> None:
        self._setup_directories[path] = identity
        for parent in (self._setup_root, Path(self.physical).parent):
            if len(parent.parts) == len(path.parts) and _identity(_lstat(parent), directory=True) == identity:
                self.identities[len(parent.parts) - 1] = identity
                break

    def _approved_identities(self, paths: Sequence[Path]) -> list[list[int] | None]:
        approved = dict(zip(reversed(Path(self.physical).parents), self.identities[:-1], strict=True))
        approved.update(self._setup_directories)

        def approved_identity(path: Path) -> list[int] | None:
            if path in approved:
                return approved[path]
            # An alias can reuse only an inode already held for this setup.
            from sbtd_upgrade_paths import alias_spelling

            spelling = alias_spelling(path)
            for bound, expected in approved.items():
                if expected is not None and spelling == alias_spelling(bound):
                    if _identity(_lstat(path), directory=True) == expected:
                        return expected
            return None

        return [approved_identity(path) for path in paths]

    def bind_setup_skills(self) -> None:
        root = Path(self.skills_root)
        if not self.covers_setup_target(root):
            return
        # The setup writer can attest only directories it already pinned.
        identities = self._approved_identities((*reversed(root.parents), root))
        if any(identity is None for identity in identities):
            raise RulesScopeChanged
        self.skills_identities = identities
        self.require_skills_root(root)

    def require_skills_root(self, root: Path) -> None:
        if (
            str(root) != self.skills_root or self.skills_identities is None
            or destination_identity(root, directory=True) != self.skills_identities
        ):
            raise RulesScopeChanged

    def publish_setup(
        self, target: Path, prepare: Callable[[Path], None], authorize: Callable[[], None], *, directory: bool,
    ) -> None:
        """Publish a fresh first-run target into its bound parent, never a replacement."""
        if not self.covers_setup_target(target):
            raise RulesScopeChanged
        parents = tuple(reversed(target.parents))
        published = False


        def require_parents() -> None:
            self.require_current()
            if any(
                _identity(_lstat(path), directory=True) != identity
                for path, identity in zip(parents, identities, strict=True)
            ):
                raise DestinationChanged

        try:
            self.require_current()
            with ExitStack() as stack:
                descriptors, identities = _pin_parent(target, self._approved_identities(parents), stack)
                for path, identity in zip(parents, identities, strict=True):
                    if len(path.parts) >= len(self._setup_root.parts):
                        self._record_setup_directory(path, identity)
                require_parents()
                # POSIX can rename an open parent. Keep path-based payload staging
                # outside the first-run tree and publish with the actual directory fd.
                anchor = target.parent if os.name == "nt" else self._setup_root.parent
                staging = _setup_workspace(anchor, descriptors[len(anchor.parts) - 1], stack)
                staged = staging.path / target.name
                prepare(staged)
                authorize()
                require_parents()
                staging.require_current()
                identity = staging.publish(staged, target, descriptors[-1], directory=directory)
                published = True
                if directory:
                    self._record_setup_directory(target, identity)
                require_parents()
                if _identity(_lstat(target), directory=directory) != identity:
                    raise DestinationChanged
        except (DestinationChanged, FileExistsError) as error:
            raise RulesScopeChanged(published=published) from error
        except (ContractError, OSError, ValueError) as error:
            if published:
                raise RulesScopeChanged(published=True) from error
            raise

    def publish_optional_skills(
        self, root: Path, names: Sequence[str], prepare: Callable[[Path], None],
        authorize: Callable[[Path], None], verify: Callable[[Path], None], verify_family: Callable[[Path], None],
    ) -> None:
        """Only create missing Skill names in the original first-run Skills root."""
        self.require_skills_root(root)
        assert self.skills_identities is not None
        with ExitStack() as stack:
            descriptors, _ = _pin_parent(root / names[0], self.skills_identities, stack)
            parent = descriptors[-1]
            anchor = root if os.name == "nt" else self._setup_root.parent
            workspace = _setup_workspace(anchor, descriptors[len(anchor.parts) - 1], stack)
            prepare(workspace.path)
            published: dict[Path, list[int]] = {}
            try:
                for name in names:
                    target = root / name
                    authorize(target)
                    self.require_skills_root(root)
                    workspace.require_current()
                    published[target] = workspace.publish(workspace.path / name, target, parent, directory=True)
                    self.require_skills_root(root)
                    verify(target)
                verify_family(root)
                self.require_skills_root(root)
            except (ContractError, OSError, RuntimeError, ValueError) as error:
                try:
                    for target, identity in reversed(published.items()):
                        self.require_skills_root(root)
                        verify(target)
                        self.require_skills_root(root)
                        workspace.require_current()
                        workspace.retract_directory(target, parent, identity)
                except (ContractError, OSError, RuntimeError, ValueError) as restore_error:
                    raise RulesScopeChanged(published=True) from restore_error
                if isinstance(error, (DestinationChanged, FileExistsError)):
                    raise RulesScopeChanged from error
                raise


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


def _pin_parent(
    path: Path, identities: list[list[int] | None], stack: ExitStack,
) -> tuple[list[int], list[list[int]]]:
    parent_fd = parent_handle = None
    descriptors, pinned = [], []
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
        assert measured is not None  # An fstat is never an absent entry.
        if expected is None:
            named = _entry_at(parent_fd, directory.name) if parent_fd is not None else _lstat(directory)
            if _identity(named, directory=True) != measured:
                raise DestinationChanged
        elif measured != expected:
            raise DestinationChanged
        if os.name != "nt":
            parent_fd = fd
        descriptors.append(fd)
        pinned.append(measured)
    return descriptors, pinned


@dataclass(frozen=True)
class _SetupWorkspace:
    path: Path
    descriptor: int
    identity: os.stat_result

    def require_current(self) -> None:
        named = _lstat(self.path)
        if named is None or _is_reparse(named) or not os.path.samestat(self.identity, named):
            raise DestinationChanged

    def publish(self, staged: Path, target: Path, parent: int, *, directory: bool) -> list[int]:
        if os.name == "nt":
            from sbtd_retirement_permissions import _DELETE, _file, _rename_handle

            # The destination's entire chain denies delete sharing. Keep the
            # candidate open through the no-replace move as well.
            if _lstat(target) is not None:
                raise DestinationChanged
            with _file(staged, _DELETE, share=3, directory=directory) as (handle, descriptor):
                identity = _identity(os.fstat(descriptor), directory=directory)
                assert identity is not None
                _rename_handle(handle, target)
                return identity
        identity = _identity(_entry_at(self.descriptor, staged.name), directory=directory)
        if identity is None:
            raise DestinationChanged
        _rename_posix_parent(self.descriptor, parent, target.name)
        return identity

    def retract_directory(self, target: Path, parent: int, identity: list[int]) -> None:
        if os.name == "nt":
            from sbtd_retirement_permissions import _DELETE, _file, _rename_handle

            with _file(target, _DELETE, share=3, directory=True) as (handle, descriptor):
                if _identity(os.fstat(descriptor), directory=True) != identity:
                    raise DestinationChanged
                _rename_handle(handle, self.path / target.name)
        else:
            if _identity(_entry_at(parent, target.name), directory=True) != identity:
                raise DestinationChanged
            _rename_posix_parent(parent, self.descriptor, target.name)


def _setup_workspace(anchor: Path, parent: int, stack: ExitStack) -> _SetupWorkspace:
    name = ".sbtd-omp-setup-" + secrets.token_hex(16)
    path = anchor / name
    if os.name == "nt":
        import msvcrt

        handles = stack.enter_context(ExitStack())
        _, descriptor = _create_windows_parent(msvcrt.get_osfhandle(parent), name, handles)
    else:
        os.mkdir(name, 0o700, dir_fd=parent)
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        stack.callback(os.close, descriptor)
    identity = os.fstat(descriptor)

    def remove_empty_workspace() -> None:
        try:
            if os.name == "nt":
                handles.close()
                workspace.require_current()
                path.rmdir()
            elif (named := _entry_at(parent, name)) is not None and os.path.samestat(identity, named):
                os.rmdir(name, dir_fd=parent)
        except (ContractError, DestinationChanged, OSError):
            # A failed staging operation may leave a candidate. Never remove
            # an unknown or repopulated tree while trying to report the failure.
            print(f"OMP setup staging was retained; inspect {path}.", file=sys.stderr)

    workspace = _SetupWorkspace(path, descriptor, identity)
    stack.callback(remove_empty_workspace)
    if os.name == "posix":
        if identity.st_uid != os.geteuid() or identity.st_mode & 0o077:
            raise DestinationChanged
        if sys.platform == "darwin":
            from sbtd_migration_files import _require_darwin_acl_absent

            _require_darwin_acl_absent(descriptor)
    workspace.require_current()
    return workspace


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
        descriptors, pinned = _pin_parent(path, identities[:-1], stack)
        parent_fd = descriptors[-1] if os.name != "nt" else None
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
                # Rendering can wait on stdin. An editor can save different bytes on the same inode.
                stream.seek(0)
                if _hash_stream(stream) != checksum:
                    raise DestinationChanged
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
