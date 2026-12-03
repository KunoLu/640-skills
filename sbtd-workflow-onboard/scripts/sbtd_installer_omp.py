"""Consume the installer menu's preflight at the exact OMP destination checked."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import sys
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import Path

if __name__ == "__main__" and getattr(sys.flags, "safe_path", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from onboard_contracts import ContractError
from sbtd_migration_files import _entry_at, _is_reparse, _lstat, _search_directory_flags
from sbtd_project import TaskDataError, open_regular_file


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
        return cls(*json.loads(base64.urlsafe_b64decode(token)))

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
                with ExitStack() as stack:
                    _, created = _pin_parent(child, self.identities[:count], stack)
                    self.identities[:count] = created
                    self.require_current()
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
    return base64.urlsafe_b64encode(json.dumps(binding).encode()).decode()


def print_destination_preflight(
    path: Path, identity: list[list[int] | None], raw: bytes | None, *,
    powershell: bool = False, rules_source: Path | None = None,
) -> None:
    print(destination_token(path, identity, raw, rules_source=rules_source))
    if powershell and raw is not None:
        # Only the PowerShell consumer needs the inspected bytes for native JSON merging.
        print("omp-json:" + base64.b64encode(raw).decode())


def _pin_parent(path, identities, stack):
    parent_fd = None
    pinned = []
    if os.name == "nt":
        from sbtd_retirement_permissions import _file as windows_file

    for directory, expected in zip(reversed(path.parents), identities, strict=True):
        entry = directory.name if parent_fd is not None else directory
        info = _entry_at(parent_fd, directory.name) if parent_fd is not None else _lstat(directory)
        if _identity(info, directory=True) != expected:
            raise DestinationChanged
        if expected is None:
            # Do not adopt a directory another writer created after preflight.
            os.mkdir(entry, dir_fd=parent_fd)
            info = _entry_at(parent_fd, directory.name) if parent_fd is not None else _lstat(directory)
            expected = _identity(info, directory=True)
        if os.name == "nt":
            # Hold every ancestor without FILE_SHARE_DELETE until publication.
            _, fd = stack.enter_context(windows_file(directory, share=3, directory=True))
        else:
            fd = os.open(entry, _search_directory_flags(), dir_fd=parent_fd)
            stack.callback(os.close, fd)
            parent_fd = fd
        measured = _identity(os.fstat(fd), directory=True)
        if measured != expected:
            raise DestinationChanged
        pinned.append(measured)
    return parent_fd, pinned


def _render(raw: bytes | None, name: str, server: dict) -> bytes:
    data = {} if raw is None else json.loads(raw.decode("utf-8-sig"))
    data.setdefault("mcpServers", {})[name] = server
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    return text.replace("\n", os.linesep).encode("utf-8")


def _publish(target: Path, token: str, render: Callable[[bytes | None], bytes]) -> Path | None:
    physical, identities, checksum, rules_source = json.loads(base64.urlsafe_b64decode(token))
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
