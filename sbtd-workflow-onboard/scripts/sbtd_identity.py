"""Explicit developer identity resolution; no guessed names or legacy fallback."""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path

from onboard_arguments import validate_developer_name
from onboard_contracts import ContractError
from sbtd_migration_files import (
    _entry_at,
    _lstat,
    _open_observed_at,
    _require_same_observation,
    _search_directory_flags,
)
from sbtd_project import TaskDataError, _is_windows_reparse_point, open_regular_file
from sbtd_task_state import GitPolicy, TaskStateError, TaskStore

_IDENTITY_PATH = ".sbtd/developer"


@dataclass(frozen=True)
class IdentityResult:
    status: str
    name: str | None = None
    source: str | None = None
    path: str | None = None
    first_write_eligible: bool = False
    topology: str = "not-inspected"
    reason: str | None = None
    needs_protection: bool = False
    completed_steps: tuple[str, ...] = ()


class _Hold:
    """Pin no-follow directory entries until the owning stack exits."""

    def __init__(self, held: ExitStack) -> None:
        self.held = held
        self.checks: list[Callable[[], None]] = []

    def recheck(self) -> None:
        for check in self.checks:
            check()

    def probe(self, parent: int, path: Path) -> os.stat_result | None:
        return _lstat(path) if os.name == "nt" else _entry_at(parent, path.name)

    def child(self, parent: int, path: Path, *, directory: bool = False) -> int | None:
        def observe() -> os.stat_result | None:
            return _lstat(path) if os.name == "nt" else _entry_at(parent, path.name)

        info = observe()

        def unchanged() -> None:
            _require_same_observation(info, observe(), identity_only=directory)

        self.checks.append(unchanged)
        self.held.callback(unchanged)
        if info is None:
            return None
        if (
            not info.st_ino or _is_windows_reparse_point(info)
            or not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
            or not directory and info.st_nlink != 1
        ):
            raise TaskStateError("main checkout entry has an unverified identity or type")
        if os.name == "nt":
            from sbtd_retirement_permissions import (
                _READ_DATA,
                _basic_information,
                _file,
            )

            # Pin each ancestor against rename. Files also deny concurrent writes.
            handle, fd = self.held.enter_context(_file(
                path, 0 if directory else _READ_DATA, directory=directory,
                share=3 if directory else 1, read_ea=False,
            ))
            opened = os.fstat(fd)
            _require_same_observation(info, opened, identity_only=True)
            if not directory:
                changed = _basic_information(handle).ChangeTime
                if not changed:
                    raise TaskStateError("main checkout file change time is unavailable")

                def handle_unchanged() -> None:
                    if _basic_information(handle).ChangeTime != changed:
                        raise TaskStateError("main checkout file changed during verification")
                    _require_same_observation(opened, os.fstat(fd))

                self.checks.append(handle_unchanged)
                self.held.callback(handle_unchanged)
        else:
            fd = self.held.enter_context(_open_observed_at(parent, path.name, info, ancestor=directory))
            _require_same_observation(info, os.fstat(fd), identity_only=directory)
        return fd

    def descend(self, path: Path, *, missing: str, volume: str) -> list[tuple[Path, int]]:
        chain: list[tuple[Path, int]] = []
        ancestor = Path(path.anchor)
        if os.name == "nt":
            opened = self.child(-1, ancestor, directory=True)
            if opened is None:
                raise TaskStateError(volume)
            parent = opened
        else:
            parent = os.open(ancestor, _search_directory_flags())
            self.held.callback(os.close, parent)
        chain.append((ancestor, parent))
        for part in path.parts[1:]:
            ancestor = ancestor / part
            directory_fd = self.child(parent, ancestor, directory=True)
            if directory_fd is None:
                raise TaskStateError(missing)
            parent = directory_fd
            chain.append((ancestor, parent))
        return chain


class DeveloperStore:
    def __init__(
        self, root: Path, *, read_only: bool = False, git_policy: GitPolicy = "operator", git: Path | None = None,
    ) -> None:
        self.tasks = TaskStore(root, read_only=read_only, git_policy=git_policy, git=git)

    @staticmethod
    def _read_name(tasks: TaskStore) -> str | None:
        path = tasks._path(_IDENTITY_PATH)
        if not path.exists():
            return None
        try:
            with open_regular_file(path, "developer identity") as handle:
                return DeveloperStore._parse_name(handle.read())
        except UnicodeError:
            raise TaskStateError("developer identity is not readable UTF-8") from None

    @staticmethod
    def _parse_name(data: bytes) -> str:
        text = data.decode("utf-8-sig")
        declarations = [
            line for line in text.splitlines() if line and not line.startswith("#")
        ]
        if len(declarations) != 1 or not declarations[0].startswith("name="):
            raise TaskStateError(
                "developer identity must have one unambiguous name= declaration"
            )
        try:
            return validate_developer_name(declarations[0][len("name=") :])
        except (argparse.ArgumentTypeError, TypeError):
            raise TaskStateError(
                "developer identity name must match lowercase letters and digits exactly"
            ) from None

    @staticmethod
    def _git_path(tasks: TaskStore, *arguments: str) -> Path:
        result = tasks._git("rev-parse", *arguments)
        if result.returncode != 0:
            raise TaskStateError("Git worktree ownership could not be verified")
        value = result.stdout.removesuffix("\n")
        path = Path(value)
        if not value or not path.is_absolute():
            raise TaskStateError("Git returned an ambiguous worktree ownership path")
        try:
            return path.resolve(strict=True)
        except (OSError, RuntimeError):
            raise TaskStateError("Git worktree ownership path is unavailable") from None

    @staticmethod
    def _bounded_main(
        tasks: TaskStore, root: Path, pin: _Hold, parent: int, git_fd: int, *, read_identity: bool,
        linked_admin: tuple[Path, int] | None = None,
    ) -> IdentityResult | None:
        """Use the registered main checkout without running repository discovery in it."""
        metadata = root / ".git"
        if pin.child(git_fd, metadata / "commondir") is not None:
            raise TaskStateError("registered checkout is not the main checkout")

        head = pin.child(git_fd, metadata / "HEAD")
        objects = pin.child(git_fd, metadata / "objects", directory=True)
        refs = pin.child(git_fd, metadata / "refs", directory=True)
        if head is None or objects is None or refs is None:
            raise TaskStateError("main checkout metadata is incomplete")
        info = pin.child(objects, metadata / "objects/info", directory=True)
        if info is not None and pin.child(info, metadata / "objects/info/alternates") is not None:
            raise TaskStateError("main checkout object store redirects outside the proven scope")
        pin.recheck()
        DeveloperStore._require_main_head(tasks, root, head)

        identity = root / _IDENTITY_PATH
        identity_fd = None
        identity_conflict = False
        if read_identity:
            try:
                reserved = pin.child(parent, identity.parent, directory=True)
                if reserved is not None:
                    identity_fd = pin.child(reserved, identity)
            except (TaskDataError, ContractError, OSError):
                identity_conflict = True

        config = pin.child(git_fd, metadata / "config")
        pin.recheck()
        if config is None:
            raise TaskStateError("main checkout metadata is incomplete")
        if DeveloperStore._require_main_config(tasks, root, config):
            admins = [(metadata, git_fd)]
            if linked_admin is not None:
                admins.append(linked_admin)
            for path, fd in admins:
                active = pin.child(fd, path / "config.worktree")
                if active is not None:
                    pin.recheck()
                    DeveloperStore._require_main_config(tasks, root, active)
        pin.recheck()
        if not read_identity:
            return None

        def read() -> str | None:
            if identity_conflict:
                raise TaskStateError("main checkout identity could not be bound")
            if identity_fd is None:
                return None
            with os.fdopen(identity_fd, "rb", closefd=False) as stream:
                return DeveloperStore._parse_name(stream.read())

        return DeveloperStore._inherit(identity, read)

    @staticmethod
    def _require_main_head(tasks: TaskStore, main: Path, fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        data = os.read(fd, 4097)
        head = data.removesuffix(b"\n").removesuffix(b"\r")
        if len(data) <= 4096 and len(data) == os.fstat(fd).st_size:
            if re.fullmatch(rb"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", head):
                return
            reference = head[4:].lstrip(b" \t") if head.startswith(b"ref:") else b""
            if reference.startswith(b"refs/") and b"\0" not in reference:
                try:
                    name = reference.decode("utf-8")
                except UnicodeError:
                    pass
                else:
                    if DeveloperStore._run_main_validation(
                        tasks, main, ("check-ref-format", name)
                    ).returncode == 0:
                        return
        raise TaskStateError("main checkout HEAD could not be verified")

    @staticmethod
    def _run_main_validation(
        tasks: TaskStore, main: Path, arguments: tuple[str, ...], *, stdin: int = subprocess.DEVNULL,
    ) -> subprocess.CompletedProcess[bytes]:
        """Run only checkout-independent validation, using the pinned native Git."""
        from onboard import _native_git_location

        image, _ = _native_git_location(tasks.root, git=tasks._ensure_git(), other_roots=(main,))
        # Volume root is outside the checkouts. GIT_DIR blocks installation discovery.
        cwd = DeveloperStore._parser_cwd((tasks.root, main))
        try:
            return subprocess.run(
                (str(image), *arguments),
                stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=cwd,
                env={
                    **tasks._git_environment(),
                    "PATH": str(image.parent),
                    "GIT_DIR": os.devnull,
                    "GIT_CEILING_DIRECTORIES": str(cwd),
                },
                timeout=10, check=False,
            )
        except subprocess.TimeoutExpired:
            raise TaskStateError("main checkout metadata could not be verified") from None

    @staticmethod
    def _require_main_config(tasks: TaskStore, main: Path, fd: int) -> bool:
        """Reject redirection and unknown formats; report whether worktree config is active."""
        os.lseek(fd, 0, os.SEEK_SET)
        checked = DeveloperStore._run_main_validation(
            tasks, main,
            ("config", "--no-includes", "--file", "-", "--type=bool", "-z", "--get-regexp",
             r"^(include\.path|includeif\..*\.path|core\.(bare|worktree)|extensions\.worktreeconfig)$"),
            stdin=fd,
        )
        settings: dict[bytes, bytes] = {}
        if checked.returncode == 0:
            if not checked.stdout.endswith(b"\0"):
                raise TaskStateError("main checkout configuration could not be verified")
            for entry in checked.stdout[:-1].split(b"\0"):
                key, _, value = entry.partition(b"\n")
                if key not in (b"core.bare", b"extensions.worktreeconfig") or value not in (b"true", b"false"):
                    raise TaskStateError("main checkout configuration redirects outside the proven scope")
                settings[key] = value
        elif checked.returncode != 1:
            raise TaskStateError("main checkout configuration could not be verified")
        if settings.get(b"core.bare") == b"true":
            raise TaskStateError("registered main checkout is bare")
        os.lseek(fd, 0, os.SEEK_SET)
        extra = DeveloperStore._run_main_validation(
            tasks, main,
            ("config", "--no-includes", "--file", "-", "-z", "--get-regexp",
             r"^(core\.repositoryformatversion|extensions\..*)$"),
            stdin=fd,
        )
        if extra.returncode == 0:
            if not extra.stdout.endswith(b"\0"):
                raise TaskStateError("main checkout configuration could not be verified")
            version = None
            for entry in extra.stdout[:-1].split(b"\0"):
                key, _, value = entry.partition(b"\n")
                if key == b"core.repositoryformatversion":
                    if value not in (b"0", b"1") or (version is not None and version != value):
                        raise TaskStateError("main checkout repository format is unsupported")
                    version = value
                elif key == b"extensions.objectformat":
                    if value not in (b"sha1", b"sha256"):
                        raise TaskStateError("main checkout hash format is unsupported")
                elif key != b"extensions.worktreeconfig":
                    raise TaskStateError("main checkout configuration uses an unknown extension")
        elif extra.returncode != 1:
            raise TaskStateError("main checkout configuration could not be verified")
        return settings.get(b"extensions.worktreeconfig") == b"true"

    @staticmethod
    def _inherit(path: Path, read: Callable[[], str | None]) -> IdentityResult | None:
        try:
            name = read()
        except (TaskDataError, ContractError, OSError, RuntimeError, UnicodeError):
            return IdentityResult(
                "conflict", path=str(path), topology="linked",
                reason="main checkout identity or its parent path is malformed, unsafe or unreadable",
            )
        if name is not None:
            return IdentityResult("ready", name, "main-worktree", str(path), topology="linked")
        return None

    @staticmethod
    def _held_text(fd: int) -> str:
        limit = 8192
        os.lseek(fd, 0, os.SEEK_SET)
        data = os.read(fd, limit + 1)
        if len(data) > limit or len(data) != os.fstat(fd).st_size or b"\0" in data:
            raise TaskStateError("Git metadata pointer could not be verified")
        if data.endswith(b"\r\n"):
            body = data[:-2]
        elif data.endswith(b"\n"):
            body = data[:-1]
        else:
            body = data
        if not body or b"\n" in body or b"\r" in body:
            raise TaskStateError("Git metadata pointer could not be verified")
        try:
            return body.decode("utf-8")
        except UnicodeError:
            raise TaskStateError("Git metadata pointer could not be verified") from None

    @staticmethod
    def _absolute_pointer(base: Path, text: str) -> Path:
        """Allow leading '..' from a held base, never fold '..' across an unopened component."""
        path = Path(text)
        if path.is_absolute():
            if ".." not in path.parts:
                return path
        elif not path.anchor:
            parts = iter(path.parts)
            for part in parts:
                if part != "..":
                    tail = tuple(parts)
                    if ".." not in tail:
                        return base.joinpath(part, *tail)
                    break
                if base == base.parent:
                    break
                base = base.parent
            else:
                return base
        raise TaskStateError("Git metadata pointer is ambiguous")

    @staticmethod
    def _parser_cwd(roots: tuple[Path, ...]) -> Path:
        anchor = Path(roots[0].anchor)
        excluded = {os.path.normcase(str(root)) for root in roots}
        if os.path.normcase(str(anchor)) in excluded:
            raise TaskStateError("main checkout metadata could not be verified")
        return anchor

    @staticmethod
    def _require_native(tasks: TaskStore, main: Path) -> None:
        from onboard import _native_git_location

        _native_git_location(tasks.root, git=tasks._ensure_git(), other_roots=(main,))

    def _bind_non_git(self, pin: _Hold, chain: list[tuple[Path, int]], tasks: TaskStore) -> None:
        """Pin missing Git markers through return. Damaged or ancestor bare evidence is not non-Git."""
        for path, directory in chain:
            if pin.child(directory, path / ".git") is not None:
                raise TaskStateError("a Git marker exists but its checkout ownership is not verified")
            evidence: list[str] = []
            for name, want_dir in (("HEAD", False), ("objects", True), ("refs", True)):
                entry = path / name
                info = pin.probe(directory, entry)
                if info is None:
                    if pin.child(directory, entry) is not None:
                        raise TaskStateError("bare repository metadata is not a verified checkout")
                    continue
                if (
                    not info.st_ino or _is_windows_reparse_point(info) or stat.S_ISLNK(info.st_mode)
                    or stat.S_ISDIR(info.st_mode) != want_dir
                    or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
                ):
                    raise TaskStateError("bare repository metadata is not a verified checkout")
                if pin.child(directory, entry, directory=want_dir) is None:
                    raise TaskStateError("bare repository metadata is not a verified checkout")
                evidence.append(name)
            # One ordinary file is not a repository. Two names, or a damaged type, are.
            if len(evidence) >= 2:
                raise TaskStateError("bare repository metadata is not a verified checkout")
        self._require_native(tasks, tasks.root)

    def _bounded_metadata(self, held: ExitStack, *, read_identity: bool) -> tuple[str, IdentityResult | None]:
        tasks = self.tasks
        pin = _Hold(held)
        chain = pin.descend(
            tasks.root, missing="selected checkout directory is missing",
            volume="selected checkout volume is unavailable",
        )
        selected = chain[-1][1]
        marker = tasks.root / ".git"
        info = pin.probe(selected, marker)
        if info is None:
            self._bind_non_git(pin, chain, tasks)
            pin.recheck()
            return "non-git", None
        if (
            not info.st_ino or _is_windows_reparse_point(info)
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
        ):
            raise TaskStateError("Git marker has an unverified type")
        git_fd = pin.child(selected, marker, directory=stat.S_ISDIR(info.st_mode))
        if git_fd is None:
            raise TaskStateError("Git marker has an unverified type")
        if stat.S_ISDIR(info.st_mode):
            self._require_native(tasks, tasks.root)
            self._bounded_main(
                tasks, tasks.root, pin, selected, git_fd, read_identity=False,
            )
            pin.recheck()
            return "non-linked", None

        text = self._held_text(git_fd)
        prefix = "gitdir: "
        pointer = text[len(prefix):] if text.startswith(prefix) else ""
        if not pointer:
            raise TaskStateError("Git administration pointer is invalid")
        admin_path = self._absolute_pointer(tasks.root, pointer)
        if (
            admin_path.name in {"", ".", ".."}
            or admin_path.parent.name != "worktrees"
            or admin_path.parent.parent.name != ".git"
        ):
            raise TaskStateError("Git administration layout is unsupported")
        admin_chain = pin.descend(
            admin_path, missing="registered worktree metadata is missing",
            volume="selected checkout volume is unavailable",
        )
        if len(admin_chain) < 4:
            raise TaskStateError("Git administration layout is unsupported")
        admin_fd = admin_chain[-1][1]
        common_path, common_fd = admin_chain[-3]
        main_path, main_fd = admin_chain[-4]
        common_file = pin.child(admin_fd, admin_path / "commondir")
        back_file = pin.child(admin_fd, admin_path / "gitdir")
        if common_file is None or back_file is None:
            raise TaskStateError("worktree registration is incomplete")
        declared_common = self._absolute_pointer(admin_path, self._held_text(common_file))
        if declared_common.parts != common_path.parts:
            raise TaskStateError("worktree common directory does not match the held registration")
        declared_back = self._absolute_pointer(admin_path, self._held_text(back_file))
        if declared_back.parts != marker.parts:
            raise TaskStateError("worktree registration does not point back to the selected checkout")
        head = pin.child(admin_fd, admin_path / "HEAD")
        if head is None:
            raise TaskStateError("selected checkout metadata is incomplete")
        self._require_native(tasks, main_path)
        self._require_main_head(tasks, main_path, head)

        inherited = self._bounded_main(
            tasks, main_path, pin, main_fd, common_fd, read_identity=read_identity,
            linked_admin=(admin_path, admin_fd),
        )
        pin.recheck()
        return "linked", inherited

    def _bounded_topology(self, *, read_identity: bool) -> tuple[str, IdentityResult | None]:
        try:
            with ExitStack() as held:
                return self._bounded_metadata(held, read_identity=read_identity)
        except ContractError:
            raise TaskStateError("Git directories or native installation could not be verified") from None
        except (OSError, ValueError, RuntimeError):
            raise TaskStateError("Git directories or native installation could not be verified") from None

    def _topology(self, *, read_identity: bool = False) -> tuple[str, IdentityResult | None]:
        tasks = self.tasks
        if tasks.git_policy == "bounded":
            return self._bounded_topology(read_identity=read_identity)
        root = tasks._git("rev-parse", "--show-toplevel")
        if root.returncode:
            if "not a git repository" in root.stderr:
                for ancestor in (tasks.root, *tasks.root.parents):
                    try:
                        (ancestor / ".git").lstat()
                    except FileNotFoundError:
                        continue
                    except OSError:
                        raise TaskStateError(
                            "Git ancestry cannot be safely inspected"
                        ) from None
                    raise TaskStateError(
                        "a Git marker exists but its checkout ownership is not verified"
                    )
                return "non-git", None
            raise TaskStateError("Git checkout classification is unknown")
        if Path(root.stdout.removesuffix("\n")).resolve() != tasks.root:
            raise TaskStateError("selected identity root is not the Git checkout root")
        git_dir = self._git_path(tasks, "--absolute-git-dir")
        common = self._git_path(tasks, "--path-format=absolute", "--git-common-dir")
        if git_dir == common:
            return "non-linked", None
        listing = tasks._git("worktree", "list", "--porcelain", "-z")
        if listing.returncode != 0 or not listing.stdout.endswith("\0\0"):
            raise TaskStateError(
                "Git worktree registry could not be read unambiguously"
            )
        records: list[dict[str, str]] = []
        for block in listing.stdout.split("\0\0"):
            if not block:
                continue
            record: dict[str, str] = {}
            for field in block.split("\0"):
                label, _, value = field.partition(" ")
                if not label or label in record:
                    raise TaskStateError(
                        "Git worktree registry has duplicate or malformed attributes"
                    )
                record[label] = value
            if "worktree" not in record or not Path(record["worktree"]).is_absolute():
                raise TaskStateError(
                    "Git worktree registry has an invalid checkout path"
                )
            records.append(record)
        if not records or "bare" in records[0]:
            raise TaskStateError("a real main checkout could not be established")
        current = [
            record for record in records if Path(record["worktree"]) == tasks.root
        ]
        if len(current) != 1 or records[0] is current[0]:
            raise TaskStateError(
                "linked worktree registry does not match this checkout"
            )
        registered = Path(records[0]["worktree"])
        main = TaskStore(registered, read_only=True, git_policy=tasks.git_policy, git=tasks._git_image)
        actual_main_root = self._git_path(main, "--show-toplevel")
        main_git_dir = self._git_path(main, "--absolute-git-dir")
        main_common = self._git_path(main, "--path-format=absolute", "--git-common-dir")
        if (
            actual_main_root != main.root
            or main_git_dir != common
            or main_common != common
        ):
            raise TaskStateError(
                "main checkout does not share this repository's verified metadata"
            )
        inherited = self._inherit(main.root / _IDENTITY_PATH, lambda: self._read_name(main)) if read_identity else None
        return "linked", inherited

    def resolve(self) -> IdentityResult:
        local_path = str(self.tasks.root / _IDENTITY_PATH)
        try:
            local = self._read_name(self.tasks)
        except (TaskDataError, OSError, RuntimeError):
            return IdentityResult(
                "conflict",
                path=local_path,
                reason="local developer identity or its parent path is malformed, unsafe or unreadable",
            )
        if local is not None:
            return IdentityResult("ready", local, "local", local_path)
        try:
            topology, inherited = self._topology(read_identity=True)
        except (TaskDataError, ContractError, OSError, RuntimeError):
            return IdentityResult(
                "blocked",
                path=local_path,
                topology="unknown",
                reason="checkout ownership is unknown; do not create identity or guess a main checkout",
            )
        if inherited is not None:
            return inherited
        return IdentityResult(
            "needs-name",
            path=local_path,
            first_write_eligible=True,
            topology=topology,
            reason="ask for a valid developer name and narrow write/protection authorization only when identity is needed",
        )

    def plan(self, name: str) -> IdentityResult:
        try:
            validate_developer_name(name)
        except (argparse.ArgumentTypeError, TypeError):
            return IdentityResult(
                "conflict",
                reason="requested developer name must match lowercase letters and digits exactly",
            )
        resolved = self.resolve()
        if resolved.status == "ready":
            if resolved.name != name:
                return replace(
                    resolved,
                    status="conflict",
                    reason="the existing developer identity differs; preserve it and ask for an explicit identity policy",
                )
            return replace(
                resolved,
                status="unchanged",
                reason="the same verified identity is already available; do not rewrite or copy it",
            )
        if not resolved.first_write_eligible:
            return resolved
        try:
            binding = self.tasks.current_binding()
            self.tasks._require_untracked_local_state(binding)
            protected = self.tasks._local_protected(binding, (".sbtd/", _IDENTITY_PATH))
            reserved = self.tasks._path(".sbtd")
            if (
                not protected
                and reserved.exists()
                and (not reserved.is_dir() or any(reserved.iterdir()))
            ):
                return replace(
                    resolved,
                    status="conflict",
                    first_write_eligible=False,
                    reason="identity protection would hide existing reserved data; preserve it",
                )
        except (TaskDataError, OSError, RuntimeError):
            return replace(
                resolved,
                status="blocked",
                first_write_eligible=False,
                reason="identity target protection or tracked state cannot be safely established",
            )
        return replace(
            resolved,
            status="planned",
            name=name,
            reason="create only the verified missing identity after explicit confirmation",
            needs_protection=not protected,
        )

    def ensure(
        self, name: str, *, confirmed: bool = False, protect: bool = False
    ) -> IdentityResult:
        planned = self.plan(name)
        if planned.status != "planned":
            return planned
        if not confirmed:
            return replace(
                planned,
                status="needs-confirmation",
                reason="identity creation has not been authorized",
            )
        try:
            self.tasks._authorize(confirmed)
        except TaskDataError:
            return replace(
                planned,
                status="blocked",
                reason="read-only scope does not permit identity or protection writes",
            )
        if planned.needs_protection and not protect:
            return replace(
                planned,
                status="needs-protection",
                reason="authorize only the necessary local ignore protection before creating identity",
            )
        completed: list[str] = []
        try:
            if planned.needs_protection:
                try:
                    protected = self.tasks.protect_local_state(confirmed=True)
                except TaskStateError as error:
                    completed.extend(error.completed_steps)
                    raise
                if protected:
                    completed.append(".gitignore")
            current = self.resolve()
            if current.status == "ready":
                if current.name == name:
                    return replace(
                        current, status="unchanged", completed_steps=tuple(completed)
                    )
                return replace(
                    current,
                    status="conflict",
                    reason="identity changed before creation; preserve the existing winner",
                    completed_steps=tuple(completed),
                )
            if not current.first_write_eligible:
                return replace(current, completed_steps=tuple(completed))
            self.tasks._require_local_protection(
                self.tasks.current_binding(), _IDENTITY_PATH
            )
            self.tasks._write(_IDENTITY_PATH, f"name={name}\n".encode(), None)
            completed.append(_IDENTITY_PATH)
            verified = self.resolve()
            if (
                verified.status != "ready"
                or verified.source != "local"
                or verified.name != name
            ):
                return replace(
                    verified,
                    status="failed",
                    reason="identity creation could not be verified by readback",
                    completed_steps=tuple(completed),
                )
            return replace(
                verified,
                status="created",
                reason="identity was created without overwriting existing content and verified by readback",
                completed_steps=tuple(completed),
            )
        except (TaskDataError, OSError, RuntimeError):
            return replace(
                planned,
                status="failed",
                reason="identity initialization stopped; preserve any existing file and inspect the completed steps",
                completed_steps=tuple(completed),
            )
