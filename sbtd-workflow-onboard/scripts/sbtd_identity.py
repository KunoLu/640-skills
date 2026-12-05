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
        tasks: TaskStore, root: Path, main: os.stat_result, common: os.stat_result, *, read_identity: bool,
    ) -> IdentityResult | None:
        """Use the registered main checkout without running repository discovery in it."""
        with ExitStack() as held:
            checks: list[Callable[[], None]] = []

            def recheck() -> None:
                for check in checks:
                    check()

            def child(parent: int, path: Path, *, directory: bool = False) -> int | None:
                def observe() -> os.stat_result | None:
                    return _lstat(path) if os.name == "nt" else _entry_at(parent, path.name)

                info = observe()

                def unchanged() -> None:
                    _require_same_observation(info, observe(), identity_only=directory)

                checks.append(unchanged)
                held.callback(unchanged)
                if info is None:
                    return None
                if (
                    not info.st_ino or _is_windows_reparse_point(info)
                    or not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
                    or not directory and info.st_nlink != 1
                ):
                    raise TaskStateError("main checkout entry has an unverified identity or type")
                if os.name == "nt":
                    from sbtd_retirement_permissions import _READ_DATA, _file

                    # Pin each ancestor against rename. Files also deny concurrent writes.
                    _, fd = held.enter_context(_file(
                        path, 0 if directory else _READ_DATA, directory=directory,
                        share=3 if directory else 1, read_ea=False,
                    ))
                else:
                    fd = held.enter_context(_open_observed_at(parent, path.name, info, ancestor=directory))
                _require_same_observation(info, os.fstat(fd), identity_only=directory)
                return fd

            ancestor = Path(root.anchor)
            if os.name == "nt":
                volume = child(-1, ancestor, directory=True)
                if volume is None:
                    raise TaskStateError("main checkout volume is unavailable")
                parent = volume
            else:
                parent = os.open(ancestor, _search_directory_flags())
                held.callback(os.close, parent)
            for part in root.parts[1:]:
                ancestor = ancestor / part
                directory_fd = child(parent, ancestor, directory=True)
                if directory_fd is None:
                    raise TaskStateError("registered main checkout directory is missing")
                parent = directory_fd
            metadata = root / ".git"
            if not os.path.samestat(main, os.fstat(parent)):
                raise TaskStateError("registered main checkout directory changed")
            git_fd = child(parent, metadata, directory=True)
            if git_fd is None or not os.path.samestat(common, os.fstat(git_fd)):
                raise TaskStateError("registered main checkout metadata changed")
            if child(git_fd, metadata / "commondir") is not None:
                raise TaskStateError("registered checkout is not the main checkout")

            head = child(git_fd, metadata / "HEAD")
            if head is None or any(child(git_fd, metadata / name, directory=True) is None for name in ("objects", "refs")):
                raise TaskStateError("main checkout metadata is incomplete")
            recheck()
            # Symbolic HEAD need not resolve: an unborn branch is a valid checkout.
            DeveloperStore._require_main_head(tasks, root, head)

            identity = root / _IDENTITY_PATH

            def bind_identity() -> int | None:
                reserved = child(parent, identity.parent, directory=True)
                return None if reserved is None else child(reserved, identity)

            identity_fd = None
            identity_conflict = False
            if read_identity:
                try:
                    identity_fd = bind_identity()
                except (TaskDataError, ContractError, OSError):
                    identity_conflict = True

            config = child(git_fd, metadata / "config")
            recheck()
            if config is not None and DeveloperStore._require_main_config(tasks, root, config):
                worktree = child(git_fd, metadata / "config.worktree")
                if worktree is not None:
                    recheck()
                    DeveloperStore._require_main_config(tasks, root, worktree)
            recheck()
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

        image, cwd = _native_git_location(tasks.root, git=tasks._ensure_git(), other_roots=(main,))
        try:
            return subprocess.run(
                (str(image), *arguments),
                stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=cwd,
                env={**tasks._git_environment(), "PATH": str(image.parent)}, timeout=10, check=False,
            )
        except subprocess.TimeoutExpired:
            raise TaskStateError("main checkout metadata could not be verified") from None

    @staticmethod
    def _require_main_config(tasks: TaskStore, main: Path, fd: int) -> bool:
        """Reject redirection; return whether Git enables per-worktree configuration."""
        checked = DeveloperStore._run_main_validation(
            tasks, main,
            ("config", "--no-includes", "--file", "-", "--type=bool", "-z", "--get-regexp",
             r"^(include\.path|includeif\..*\.path|core\.(bare|worktree)|extensions\.worktreeconfig)$"),
            stdin=fd,
        )
        if checked.returncode == 1:
            return False
        if checked.returncode != 0 or not checked.stdout.endswith(b"\0"):
            raise TaskStateError("main checkout configuration could not be verified")
        settings: dict[bytes, bytes] = {}
        for entry in checked.stdout[:-1].split(b"\0"):
            key, _, value = entry.partition(b"\n")
            if key not in (b"core.bare", b"extensions.worktreeconfig") or value not in (b"true", b"false"):
                raise TaskStateError("main checkout configuration redirects outside the proven scope")
            settings[key] = value
        if settings.get(b"core.bare") == b"true":
            raise TaskStateError("registered main checkout is bare")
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

    def _topology(self, *, read_identity: bool = False) -> tuple[str, IdentityResult | None]:
        tasks = self.tasks
        if tasks.git_policy == "bounded":
            # We do not know the main checkout yet. Never discover it using a
            # program (or its working directory) supplied by a checkout.
            parent = tasks._ensure_git().parent
            try:
                if any(_lstat(path / ".git") is not None for path in (parent, *parent.parents)):
                    raise TaskStateError("bounded identity lookup requires Git outside any checkout")
            except ContractError:
                raise TaskStateError("Git installation ancestry could not be verified") from None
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
        common_info = common.stat() if tasks.git_policy == "bounded" else None
        main_info = common.parent.lstat() if common_info is not None else None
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
        if common_info is not None:
            if common.name != ".git" or main_info is None:
                raise TaskStateError("main checkout is not the parent of the verified metadata")
            try:
                inherited = self._bounded_main(tasks, registered, main_info, common_info, read_identity=read_identity)
            except ContractError:
                raise TaskStateError("main checkout changed during verification") from None
            return "linked", inherited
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
