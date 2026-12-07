from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sbtd-workflow-onboard" / "scripts"))

from sbtd_identity import DeveloperStore


class DeveloperIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="sbtd-identity-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve() / "project"
        self.root.mkdir()
        self.env = {
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        subprocess.run(
            ["git", "init", "-b", "trunk", str(self.root)],
            env=self.env,
            capture_output=True,
            check=True,
        )
        (self.root / ".gitignore").write_text("/.sbtd/\n")

    def test_valid_local_identity_wins_without_git_or_legacy_reads(self) -> None:
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=dev01\n")
        legacy = self.root / ".trellis"
        legacy.mkdir()
        (legacy / ".developer").write_bytes(b"name=Legacy_Invalid\n")
        before = identity.read_bytes()
        with mock.patch.dict(os.environ, {"PATH": "", "TRELLIS_DEVELOPER": "ignored"}):
            resolved = DeveloperStore(self.root).resolve()
        self.assertEqual(resolved.status, "ready")
        self.assertEqual(resolved.name, "dev01")
        self.assertEqual(resolved.source, "local")
        self.assertFalse(resolved.first_write_eligible)
        self.assertEqual(identity.read_bytes(), before)
        self.assertEqual((legacy / ".developer").read_bytes(), b"name=Legacy_Invalid\n")

    def linked_checkout(self) -> Path:
        subprocess.run(
            ["git", "-C", str(self.root), "add", ".gitignore"],
            env=self.env,
            capture_output=True,
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.name=Synthetic Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-m",
                "fixture",
            ],
            env=self.env,
            capture_output=True,
            check=True,
        )
        linked = self.root.parent / "linked checkout"
        subprocess.run(
            ["git", "-C", str(self.root), "worktree", "add", "-b", "main", str(linked)],
            env=self.env,
            capture_output=True,
            check=True,
        )
        return linked

    def worktree_admin(self, linked: Path) -> Path:
        line = (linked / ".git").read_text(encoding="utf-8")
        prefix = "gitdir: "
        self.assertTrue(line.startswith(prefix), line)
        return Path(line.removeprefix(prefix).strip())

    def git_markers(self) -> set[str]:
        return {str(path) for path in self.root.parent.rglob(".git")}

    def no_repository_discovery(self, *checkouts: Path, adapt=None):
        """Error if bounded identity asks Git to discover a live repository."""
        run = subprocess.run
        live = {path.resolve() for path in checkouts}

        def discovers(location: Path) -> bool:
            current = location
            while True:
                if current in live or (current / ".git").exists():
                    return True
                if current == current.parent:
                    return False
                current = current.parent

        def parser(tokens: list[str]) -> bool:
            if len(tokens) < 2:
                return False
            if tokens[1] == "check-ref-format":
                return True
            return (
                tokens[1] == "config"
                and "--no-includes" in tokens
                and "--file" in tokens
                and "-" in tokens
            )

        def observe(args, **kwargs):
            argv = args if isinstance(args, (list, tuple)) else (args,)
            tokens = [str(part) for part in argv]
            if "-C" in tokens or any(
                part in {"rev-parse", "worktree", "init", "clone"} for part in tokens
            ):
                raise AssertionError("repository discovery: " + " ".join(tokens))
            env = kwargs.get("env") or {}
            if not (parser(tokens) and env.get("GIT_DIR") == os.devnull):
                cwd = kwargs.get("cwd")
                location = Path.cwd() if cwd is None else Path(cwd)
                try:
                    resolved = location.resolve()
                except OSError:
                    resolved = location
                if discovers(resolved):
                    raise AssertionError(f"git cwd discovers a repository: {location}")
            if not parser(tokens):
                raise AssertionError(
                    "git command is not a repository-independent parser: " + " ".join(tokens)
                )
            if adapt is not None:
                args, kwargs = adapt(args, kwargs)
            return run(args, **kwargs)

        return mock.patch.object(subprocess, "run", side_effect=observe)

    def bounded_resolve(self, root: Path, *live: Path, adapt=None, **kwargs):
        before = self.git_markers()
        with self.no_repository_discovery(root, self.root, *live, adapt=adapt):
            result = DeveloperStore(
                root, read_only=True, git_policy="bounded", **kwargs,
            ).resolve()
        self.assertEqual(self.git_markers(), before)
        return result

    def refuse_first_write(self, root: Path, *live: Path, **kwargs) -> None:
        with self.no_repository_discovery(root, self.root, *live):
            refused = DeveloperStore(root, git_policy="bounded", **kwargs).ensure(
                "dev01", confirmed=True, protect=True,
            )
        self.assertEqual(refused.status, "blocked", refused)
        self.assertFalse(refused.first_write_eligible)
        self.assertIsNone(refused.name)
        self.assertFalse((root / ".sbtd").exists())

    @contextmanager
    def held_aside(self, path: Path):
        import shutil

        held = path.with_name(path.name + "-held")
        path.rename(held)
        try:
            yield
        finally:
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                path.unlink()
            elif path.exists():
                shutil.rmtree(path)
            held.rename(path)

    @contextmanager
    def replaced_bytes(self, path: Path, data: bytes):
        # Keep the actual gitfile (including its Windows attributes) untouched.
        with self.held_aside(path):
            path.write_bytes(data)
            yield

    def fresh_repo(self, name: str) -> Path:
        path = self.root.parent / name
        subprocess.run(
            ["git", "init", "-b", "trunk", str(path)],
            env=self.env, capture_output=True, check=True,
        )
        return path


    def test_linked_checkout_reads_real_main_identity_without_copying_it(self) -> None:
        linked = self.linked_checkout()
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=main01\n")
        run = subprocess.run
        seen = []

        def record(args, **kwargs):
            argv = args if isinstance(args, (list, tuple)) else (args,)
            seen.append(tuple(str(part) for part in argv))
            return run(args, **kwargs)

        with mock.patch.object(subprocess, "run", side_effect=record):
            resolved = DeveloperStore(linked).resolve()
        self.assertTrue(any("worktree" in call and "list" in call for call in seen), seen)
        self.assertEqual(resolved.status, "ready", resolved)
        self.assertEqual(resolved.name, "main01")
        self.assertEqual(resolved.source, "main-worktree")
        self.assertEqual(resolved.topology, "linked")
        self.assertFalse((linked / ".sbtd").exists())
        self.assertEqual(identity.read_bytes(), b"name=main01\n")

    def test_bounded_linked_checkout_blocks_replaced_main(self) -> None:
        linked = self.linked_checkout()
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=main01\n")
        self.assertEqual(self.bounded_resolve(linked).name, "main01")
        marker = self.root / ".git"
        retained = self.root.parent / "retained-metadata"
        marker.rename(retained)
        marker.mkdir()
        try:
            result = self.bounded_resolve(linked)
            self.assertEqual(result.status, "blocked", result)
            self.assertIsNone(result.name)
            self.assertFalse(result.first_write_eligible)
            self.refuse_first_write(linked)
        finally:
            marker.rmdir()
            retained.rename(marker)
        self.assertEqual(identity.read_bytes(), b"name=main01\n")

    def test_bounded_inheritance_does_not_run_git_in_main_checkout(self) -> None:
        linked = self.linked_checkout()
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=main01\n")
        local = linked / ".sbtd/developer"
        local.parent.mkdir()
        local.write_bytes(b"name=local01\n")
        with self.no_repository_discovery(linked, self.root):
            local_result = DeveloperStore(linked, read_only=True, git_policy="bounded").resolve()
        self.assertEqual((local_result.status, local_result.name, local_result.source), ("ready", "local01", "local"))
        local.unlink()
        local.parent.rmdir()

        inherited = self.bounded_resolve(linked)
        self.assertEqual(
            (inherited.status, inherited.name, inherited.source, inherited.topology, inherited.first_write_eligible),
            ("ready", "main01", "main-worktree", "linked", False),
        )
        self.assertFalse((linked / ".sbtd").exists())
        refs = self.worktree_admin(linked) / "refs"
        if refs.is_dir():
            with self.held_aside(refs):
                self.assertEqual(self.bounded_resolve(linked).name, "main01")
        settings = self.root / ".git/config.worktree"
        settings.write_bytes(b"[core]\nworktree = ../other\n")
        self.assertEqual(self.bounded_resolve(linked).name, "main01")
        settings.unlink()
        for args in (
            ("extensions.worktreeConfig", "true"),
            ("core.repositoryformatversion", "1"),
            ("extensions.objectFormat", "sha1"),
            ("extensions.objectFormat", "sha256"),
        ):
            subprocess.run(
                ["git", "-C", str(self.root), "config", *args],
                env=self.env, check=True, capture_output=True,
            )
        healthy = self.bounded_resolve(linked)
        self.assertEqual((healthy.status, healthy.name, healthy.source), ("ready", "main01", "main-worktree"))
        settings.write_bytes(b"[core]\nworktree = ../other\n")
        result = self.bounded_resolve(linked)
        self.assertEqual(result.status, "blocked", result)
        self.assertFalse(result.first_write_eligible)
        self.assertIsNone(result.name)
        self.refuse_first_write(linked)
        self.assertEqual(identity.read_bytes(), b"name=main01\n")

    def test_bounded_inheritance_pins_main_metadata_until_identity_is_read(self) -> None:
        linked = self.linked_checkout()
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=original\n")
        store = DeveloperStore(linked, read_only=True, git_policy="bounded")
        parse = store._require_main_config
        marker = self.root / ".git"
        retained = marker.with_name("held-metadata")
        renamed = []

        def observe(tasks, root, fd):
            if not renamed:
                try:
                    marker.rename(retained)
                except PermissionError:
                    self.assertEqual(os.name, "nt")
                    renamed.append(False)
                else:
                    renamed.append(True)
                    marker.mkdir()
            return parse(tasks, root, fd)

        with (mock.patch.object(DeveloperStore, "_require_main_config", side_effect=observe),
              mock.patch.object(DeveloperStore, "_parse_name", wraps=DeveloperStore._parse_name) as read_name):
            result = store.resolve()
        self.assertEqual(len(renamed), 1)
        if renamed[0]:
            self.assertEqual((result.status, result.name), ("blocked", None))
            read_name.assert_not_called()
        else:
            self.assertEqual((result.status, result.name), ("ready", "original"))
            read_name.assert_called_once_with(b"name=original\n")
        self.assertFalse(result.first_write_eligible)
        self.assertFalse((linked / ".sbtd").exists())

    def test_bounded_invalid_metadata_blocks_before_identity_use(self) -> None:
        linked = self.linked_checkout()
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=main01\n")
        admin = self.worktree_admin(linked)
        mutations = (
            ("missing-objects", self.root / ".git/objects", None),
            ("missing-common-refs", self.root / ".git/refs", None),
            ("missing-commondir", admin / "commondir", None),
            ("bad-backlink", admin / "gitdir", b"/not/the-selected-gitfile\n"),
            ("bad-commondir", admin / "commondir", b"../other\n"),
            ("malformed-gitfile", linked / ".git", b"not a gitfile\n"),
        )
        for label, path, data in mutations:
            with self.subTest(label=label):
                if data is None:
                    context = self.held_aside(path)
                else:
                    context = self.replaced_bytes(path, data)
                with context:
                    result = self.bounded_resolve(linked)
                    self.assertEqual(result.status, "blocked", result)
                    self.assertIsNone(result.name)
                    self.assertFalse(result.first_write_eligible)
                    self.refuse_first_write(linked)
                self.assertEqual(identity.read_bytes(), b"name=main01\n")

    def test_bounded_identity_refuses_checkout_supplied_git_before_launch(self) -> None:
        import shutil

        linked = self.linked_checkout()
        real = DeveloperStore(linked, git_policy="bounded").tasks._ensure_git()
        tools = self.root / "bin"
        tools.mkdir()
        image = tools / real.name
        shutil.copy(real, image)  # Preserve executability, not the system binary's platform flags.
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("unexpected Git launch")):
            result = DeveloperStore(linked, read_only=True, git_policy="bounded", git=image).resolve()
            self.assertEqual((result.status, result.first_write_eligible), ("blocked", False))
            refused = DeveloperStore(linked, git_policy="bounded", git=image).ensure(
                "dev01", confirmed=True, protect=True,
            )
        self.assertEqual(refused.status, "blocked", refused)
        self.assertFalse(refused.first_write_eligible)
        self.assertFalse((linked / ".sbtd").exists())

    def test_bounded_identity_allows_git_under_an_unrelated_installation_root(self) -> None:
        import shutil

        linked = self.linked_checkout()
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=main01\n")
        real = DeveloperStore(linked, git_policy="bounded").tasks._ensure_git()
        installation = self.root.parent / "git-installation"
        installation.mkdir()
        (installation / ".git").mkdir()
        image = installation / real.name
        shutil.copy(real, image)
        requested = []

        def use_install_runtime(args, kwargs):
            argv = tuple(args if isinstance(args, (list, tuple)) else (args,))
            requested.append(argv)
            # The copy has no adjacent runtime. Execute the original file with
            # the product's arguments, cwd, and environment.
            if argv and Path(argv[0]).resolve() == image.resolve():
                return (str(real), *argv[1:]), kwargs
            return args, kwargs

        result = self.bounded_resolve(linked, installation, git=image, adapt=use_install_runtime)
        self.assertEqual(
            (result.status, result.name, result.source, result.first_write_eligible),
            ("ready", "main01", "main-worktree", False),
        )
        self.assertFalse((linked / ".sbtd").exists())
        self.assertTrue(all(Path(call[0]).resolve() == image.resolve() for call in requested))

    def test_bounded_identity_checks_main_head_before_authorizing_first_write(self) -> None:
        linked = self.linked_checkout()
        main_head = self.root / ".git/HEAD"
        selected_head = self.worktree_admin(linked) / "HEAD"
        main_original = main_head.read_bytes()
        selected_original = selected_head.read_bytes()
        oid = subprocess.check_output(
            ["git", "-C", str(linked), "rev-parse", "HEAD"], env=self.env,
        )
        long_reference = b"ref: refs/heads/" + b"/".join([b"segment" * 8] * 5) + b"\n"
        variants = (
            (main_head, None, "blocked"),
            (main_head, b"not a ref\n", "blocked"),
            (main_head, b"ref: refs/heads/invalid..name\n", "blocked"),
            (main_head, b"ref: refs/heads/unborn\n", "needs-name"),
            (main_head, long_reference, "needs-name"),
            (main_head, oid, "needs-name"),
            (selected_head, None, "blocked"),
            (selected_head, b"not a ref\n", "blocked"),
            (selected_head, b"ref: refs/heads/unborn\n", "needs-name"),
            (selected_head, oid, "needs-name"),
        )
        try:
            for path, payload, expected in variants:
                label = "missing" if payload is None else payload.splitlines()[0].decode()
                with self.subTest(where=path.parent.name, payload=label):
                    main_head.write_bytes(main_original)
                    selected_head.write_bytes(selected_original)
                    if payload is None:
                        path.unlink()
                    else:
                        path.write_bytes(payload)
                    result = self.bounded_resolve(linked)
                    self.assertEqual(result.status, expected, result)
                    self.assertEqual(result.first_write_eligible, expected == "needs-name")
                    self.assertFalse((linked / ".sbtd").exists())
                    if expected == "blocked":
                        self.assertIsNone(result.name)
                        self.refuse_first_write(linked)
        finally:
            main_head.write_bytes(main_original)
            selected_head.write_bytes(selected_original)

    def test_invalid_local_identity_never_falls_through_to_valid_main(self) -> None:
        linked = self.linked_checkout()
        main = self.root / ".sbtd/developer"
        main.parent.mkdir()
        main.write_bytes(b"name=main01\n")
        local = linked / ".sbtd/developer"
        local.parent.mkdir()
        local.write_bytes(b"name=Invalid_Name\n")
        resolved = DeveloperStore(linked).resolve()
        self.assertEqual(resolved.status, "conflict")
        self.assertIsNone(resolved.name)
        self.assertFalse(resolved.first_write_eligible)
        self.assertEqual(local.read_bytes(), b"name=Invalid_Name\n")

    def test_missing_git_is_unknown_not_permission_to_create_identity(self) -> None:
        with mock.patch.dict(os.environ, PATH=""):
            store = DeveloperStore(self.root)
            resolved = store.resolve()
            refused = store.ensure("dev01", confirmed=True, protect=True)
        self.assertEqual(resolved.status, "blocked")
        self.assertEqual(resolved.topology, "unknown")
        self.assertFalse(resolved.first_write_eligible)
        self.assertEqual((refused.status, refused.topology), ("blocked", "unknown"))
        self.assertFalse((self.root / ".sbtd").exists())

    @unittest.skipUnless(os.name == "posix", "native system Git fallback is POSIX")
    def test_bounded_identity_can_find_system_git_without_operator_path(self) -> None:
        if not any(os.access(path, os.X_OK) for path in ("/usr/bin/git", "/bin/git")):
            self.skipTest("no Git at a system path")
        with mock.patch.dict(os.environ, PATH=""):
            planned = DeveloperStore(self.root, read_only=True, git_policy="bounded").plan("dev01")
        self.assertEqual((planned.status, planned.topology), ("planned", "non-linked"))
        self.assertFalse(planned.needs_protection)
        self.assertFalse((self.root / ".sbtd").exists())

    def test_bounded_standard_layouts_do_not_discover_a_repository(self) -> None:
        unborn = self.bounded_resolve(self.root)
        self.assertEqual(
            (unborn.status, unborn.topology, unborn.first_write_eligible),
            ("needs-name", "non-linked", True),
        )
        planned = DeveloperStore(self.root, read_only=True, git_policy="bounded").plan("dev01")
        self.assertEqual(
            (planned.status, planned.topology, planned.needs_protection),
            ("planned", "non-linked", False),
        )
        self.assertFalse((self.root / ".sbtd").exists())

        linked = self.linked_checkout()
        main = self.bounded_resolve(self.root)
        self.assertEqual((main.status, main.topology, main.first_write_eligible), ("needs-name", "non-linked", True))
        missing = self.bounded_resolve(linked)
        self.assertEqual(
            (missing.status, missing.topology, missing.first_write_eligible),
            ("needs-name", "linked", True),
        )
        created = DeveloperStore(linked, git_policy="bounded").ensure("local01", confirmed=True)
        self.assertEqual(created.status, "created", created)
        self.assertEqual((linked / ".sbtd/developer").read_bytes(), b"name=local01\n")
        self.assertFalse((self.root / ".sbtd").exists())

        nested = self.root / "nested"
        nested.mkdir()
        implicit = self.bounded_resolve(nested)
        self.assertEqual(implicit.status, "blocked", implicit)
        self.assertNotEqual(implicit.topology, "non-git")
        self.assertFalse(implicit.first_write_eligible)
        self.refuse_first_write(nested)

        plain = self.root.parent / "plain"
        plain.mkdir()
        (plain / ".gitignore").write_text("/.sbtd/\n", encoding="utf-8")
        decoy = self.root.parent / "decoy/.sbtd"
        decoy.mkdir(parents=True)
        (decoy / "developer").write_bytes(b"name=other01\n")
        ancestor = any((parent / ".git").exists() for parent in plain.parents)
        established = self.bounded_resolve(plain)
        if ancestor:
            self.assertEqual(established.status, "blocked", established)
            self.assertNotEqual(established.topology, "non-git")
            self.assertFalse(established.first_write_eligible)
        else:
            self.assertEqual(
                (established.status, established.name, established.topology, established.first_write_eligible),
                ("needs-name", None, "non-git", True),
            )
            self.assertFalse((plain / ".sbtd").exists())
        missing_git = plain / "missing-git"
        pinned = self.bounded_resolve(plain, git=missing_git)
        self.assertEqual(pinned.status, "blocked", pinned)
        self.assertNotEqual(pinned.topology, "non-git")
        self.assertFalse(pinned.first_write_eligible)
        self.refuse_first_write(plain, git=missing_git)
        with mock.patch.dict(os.environ, PATH=""):
            emptied = self.bounded_resolve(plain)
        system_git = os.name == "posix" and any(
            os.access(path, os.X_OK) for path in ("/usr/bin/git", "/bin/git")
        )
        if ancestor or not system_git:
            self.assertEqual(emptied.status, "blocked", emptied)
            self.assertNotEqual(emptied.topology, "non-git")
            self.assertFalse(emptied.first_write_eligible)
        else:
            self.assertEqual(
                (emptied.status, emptied.topology, emptied.first_write_eligible),
                ("needs-name", "non-git", True),
            )

    def test_bounded_unsupported_layout_refuses_first_write(self) -> None:
        bare = self.root.parent / "bare"
        subprocess.run(
            ["git", "init", "--bare", str(bare)],
            env=self.env, capture_output=True, check=True,
        )
        bare_result = self.bounded_resolve(bare)
        self.assertEqual(bare_result.status, "blocked", bare_result)
        self.assertNotEqual(bare_result.topology, "non-git")
        self.assertFalse(bare_result.first_write_eligible)
        self.refuse_first_write(bare)

        separate = self.root.parent / "separate-work"
        admin = self.root.parent / "separate-admin"
        subprocess.run(
            ["git", "init", "--separate-git-dir", str(admin), "-b", "trunk", str(separate)],
            env=self.env, capture_output=True, check=True,
        )
        separate_result = self.bounded_resolve(separate)
        self.assertEqual(separate_result.status, "blocked", separate_result)
        self.assertNotEqual(separate_result.topology, "non-git")
        self.assertFalse(separate_result.first_write_eligible)
        self.refuse_first_write(separate)

        for name, args in (
            ("bare-config", ("core.bare", "true")),
            ("worktree-redirect", ("core.worktree", "../other")),
            ("include-path", ("include.path", "../other")),
            ("format-version", ("core.repositoryformatversion", "2")),
            ("unknown-extension", ("extensions.unknownFormat", "true")),
        ):
            with self.subTest(name=name):
                repo = self.fresh_repo(name)
                subprocess.run(
                    ["git", "-C", str(repo), "config", *args],
                    env=self.env, capture_output=True, check=True,
                )
                result = self.bounded_resolve(repo)
                self.assertEqual(result.status, "blocked", result)
                self.assertFalse(result.first_write_eligible)
                self.assertIsNone(result.name)
                self.refuse_first_write(repo)

        include_if = self.fresh_repo("include-if")
        config = include_if / ".git/config"
        config.write_bytes(config.read_bytes() + b'\n[includeIf "gitdir:./"]\n\tpath = ../other\n')
        include_result = self.bounded_resolve(include_if)
        self.assertEqual(include_result.status, "blocked", include_result)
        self.assertFalse(include_result.first_write_eligible)
        self.refuse_first_write(include_if)

    def test_bounded_migration_revision_uses_held_checkout(self) -> None:
        from sbtd_migration import _project_revision

        linked = self.linked_checkout()
        real = DeveloperStore(linked, git_policy="bounded").tasks._ensure_git()
        before = self.git_markers()
        branch, head = _project_revision(linked, git=real)
        self.assertEqual(branch, "main")
        self.assertRegex(head, r"^[0-9a-f]{40}$")
        self.assertEqual(self.git_markers(), before)
        self.assertFalse((linked / ".sbtd").exists())

    def test_first_identity_requires_explicit_name_and_narrow_protection_permission(
        self,
    ) -> None:
        (self.root / ".gitignore").unlink()
        store = DeveloperStore(self.root)
        resolved = store.resolve()
        self.assertEqual(resolved.status, "needs-name")
        self.assertTrue(resolved.first_write_eligible)
        planned = store.plan("dev01")
        self.assertEqual(planned.status, "planned")
        self.assertTrue(planned.needs_protection)
        self.assertFalse((self.root / ".sbtd").exists())
        self.assertFalse((self.root / ".gitignore").exists())
        unconfirmed = store.ensure("dev01")
        self.assertEqual(unconfirmed.status, "needs-confirmation")
        protected = store.ensure("dev01", confirmed=True)
        self.assertEqual(protected.status, "needs-protection")
        self.assertFalse((self.root / ".gitignore").exists())
        created = store.ensure("dev01", confirmed=True, protect=True)
        self.assertEqual(created.status, "created")
        self.assertEqual(created.name, "dev01")
        self.assertEqual(created.source, "local")
        self.assertEqual((self.root / ".sbtd/developer").read_bytes(), b"name=dev01\n")
        self.assertEqual((self.root / ".gitignore").read_bytes(), b"/.sbtd/\n")
        self.assertEqual(
            {path.name for path in (self.root / ".sbtd").iterdir()}, {"developer"}
        )
        self.assertEqual(store.ensure("dev01", confirmed=True).status, "unchanged")
        self.assertEqual(store.ensure("other01", confirmed=True).status, "conflict")
        self.assertEqual((self.root / ".sbtd/developer").read_bytes(), b"name=dev01\n")

    def test_main_conflict_blocks_legacy_and_local_creation(self) -> None:
        linked = self.linked_checkout()
        main = self.root / ".sbtd/developer"
        main.parent.mkdir()
        main.write_bytes(b"name=main01\nname=second02\n")
        legacy = linked / ".trellis"
        legacy.mkdir()
        (legacy / ".developer").write_bytes(b"name=legacy01\n")
        result = DeveloperStore(linked).ensure("new01", confirmed=True, protect=True)
        self.assertEqual(result.status, "conflict")
        self.assertFalse(result.first_write_eligible)
        self.assertFalse((linked / ".sbtd").exists())
        self.assertEqual(main.read_bytes(), b"name=main01\nname=second02\n")
        self.assertEqual((legacy / ".developer").read_bytes(), b"name=legacy01\n")

    def test_verified_missing_main_allows_local_creation_without_backfilling_main(
        self,
    ) -> None:
        linked = self.linked_checkout()
        store = DeveloperStore(linked)
        missing = store.resolve()
        self.assertEqual(missing.status, "needs-name")
        self.assertEqual(missing.topology, "linked")
        self.assertTrue(missing.first_write_eligible)
        created = store.ensure("local01", confirmed=True)
        self.assertEqual(created.status, "created", created)
        self.assertEqual((linked / ".sbtd/developer").read_bytes(), b"name=local01\n")
        self.assertFalse((self.root / ".sbtd").exists())

    def test_inherited_identity_is_used_in_place_not_copied_or_overridden(self) -> None:
        linked = self.linked_checkout()
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=main01\n")
        store = DeveloperStore(linked)
        repeated = store.ensure("main01", confirmed=True, protect=True)
        self.assertEqual(repeated.status, "unchanged")
        self.assertEqual(repeated.source, "main-worktree")
        conflict = store.ensure("different02", confirmed=True, protect=True)
        self.assertEqual(conflict.status, "conflict")
        self.assertFalse((linked / ".sbtd").exists())
        self.assertEqual(identity.read_bytes(), b"name=main01\n")

    def test_symlink_identity_is_a_conflict_and_preserves_the_external_target(
        self,
    ) -> None:
        outside = self.root.parent / "outside-identity"
        outside.write_bytes(b"name=outside01\n")
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.symlink_to(outside)
        resolved = DeveloperStore(self.root).resolve()
        self.assertEqual(resolved.status, "conflict")
        self.assertIsNone(resolved.name)
        self.assertFalse(resolved.first_write_eligible)
        self.assertEqual(
            DeveloperStore(self.root).ensure("new01", confirmed=True).status, "conflict"
        )
        self.assertTrue(identity.is_symlink())
        self.assertEqual(outside.read_bytes(), b"name=outside01\n")

    def test_unknown_reserved_content_is_not_hidden_to_establish_identity(self) -> None:
        (self.root / ".gitignore").unlink()
        reserved = self.root / ".sbtd"
        reserved.mkdir()
        user_file = reserved / "user-notes"
        user_file.write_bytes(b"Preserve user business content.\n")
        result = DeveloperStore(self.root).ensure("dev01", confirmed=True, protect=True)
        self.assertEqual(result.status, "conflict")
        self.assertEqual(user_file.read_bytes(), b"Preserve user business content.\n")
        self.assertFalse((self.root / ".gitignore").exists())
        self.assertFalse((reserved / "developer").exists())

    def test_readonly_scope_refuses_first_identity_and_ignore_writes(self) -> None:
        (self.root / ".gitignore").unlink()
        result = DeveloperStore(self.root, read_only=True).ensure(
            "dev01", confirmed=True, protect=True
        )
        self.assertEqual(result.status, "blocked")
        self.assertFalse((self.root / ".gitignore").exists())
        self.assertFalse((self.root / ".sbtd").exists())

    def test_concurrent_identity_winner_is_never_overwritten(self) -> None:
        store = DeveloperStore(self.root)
        target = self.root / ".sbtd/developer"
        real_link = os.link

        def create_winner(source, destination, *args, **kwargs):
            if Path(destination) == target:
                target.write_bytes(b"name=winner01\n")
            return real_link(source, destination, *args, **kwargs)

        with mock.patch("sbtd_task_state.os.link", side_effect=create_winner):
            result = store.ensure("requested01", confirmed=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(target.read_bytes(), b"name=winner01\n")
        self.assertEqual(store.resolve().name, "winner01")

    def test_broken_git_marker_is_unknown_not_a_verified_non_git_project(self) -> None:
        retained = self.root.parent / "retained-git-metadata"
        (self.root / ".git").rename(retained)
        (self.root / ".git").mkdir()
        result = DeveloperStore(self.root).ensure("dev01", confirmed=True, protect=True)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.topology, "unknown")
        self.assertFalse(result.first_write_eligible)
        self.assertFalse((self.root / ".sbtd").exists())

    def test_valid_identity_wins_even_when_git_metadata_is_broken(self) -> None:
        retained = self.root.parent / "retained-git-metadata"
        (self.root / ".git").rename(retained)
        (self.root / ".git").mkdir()
        identity = self.root / ".sbtd/developer"
        identity.parent.mkdir()
        identity.write_bytes(b"name=local01\n")
        result = DeveloperStore(self.root).resolve()
        self.assertEqual(result.status, "ready")
        self.assertEqual(result.source, "local")
        self.assertEqual(result.name, "local01")

    def test_tracked_local_payload_blocks_identity_creation_without_untracking(
        self,
    ) -> None:
        payload = self.root / ".sbtd/user-data"
        payload.parent.mkdir()
        payload.write_bytes(b"tracked synthetic data\n")
        subprocess.run(
            ["git", "-C", str(self.root), "add", "-f", ".sbtd/user-data"],
            env=self.env,
            capture_output=True,
            check=True,
        )
        before = payload.read_bytes()
        result = DeveloperStore(self.root).ensure("dev01", confirmed=True, protect=True)
        self.assertEqual(result.status, "blocked")
        self.assertFalse((self.root / ".sbtd/developer").exists())
        self.assertEqual(payload.read_bytes(), before)
        tracked = subprocess.check_output(
            ["git", "-C", str(self.root), "ls-files", "--", ".sbtd/user-data"],
            env=self.env,
            text=True,
        )
        self.assertEqual(tracked.strip(), ".sbtd/user-data")

    def test_invalid_requested_name_is_not_normalized_or_persisted(self) -> None:
        result = DeveloperStore(self.root).ensure(
            " Dev01 ", confirmed=True, protect=True
        )
        self.assertEqual(result.status, "conflict")
        self.assertIsNone(result.name)
        assert result.reason is not None
        self.assertNotIn(" Dev01 ", result.reason)
        self.assertFalse((self.root / ".sbtd").exists())


    def test_protection_write_verification_failure_reports_gitignore_completion(
        self,
    ) -> None:
        from sbtd_task_state import TaskStateError

        (self.root / ".gitignore").unlink()
        store = DeveloperStore(self.root)
        verification_failure = TaskStateError(
            "local protection cannot be verified by Git"
        )
        with mock.patch.object(
            store.tasks,
            "_local_protected",
            side_effect=[False, False, verification_failure],
        ):
            result = store.ensure("dev01", confirmed=True, protect=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.completed_steps, (".gitignore",))
        self.assertEqual((self.root / ".gitignore").read_bytes(), b"/.sbtd/\n")
        self.assertFalse((self.root / ".sbtd/developer").exists())


if __name__ == "__main__":
    unittest.main()
