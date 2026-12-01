from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sbtd_migration_files as files
from onboard_contracts import ContractError
from sbtd_cleanup_upgrade import (
    cleanup_transition_gate,
    cleanup_transition_state,
    create_cleanup_original,
    observe_cleanup_tree,
    restore_cleanup_tree,
    set_cleanup_transition_state,
)
from tests.retirement_fixture import retirement_fixture_root

ABSENT = {"type": "absent", "checksum": None}


def _set_darwin_acl(path: Path, rule: str, operation: str = "+a") -> None:
    subprocess.run(["/bin/chmod", operation, rule, str(path)], check=True, capture_output=True, timeout=5)


@unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACL inheritance")
class DarwinCleanupPrivacyTests(unittest.TestCase):
    def test_restore_refuses_inherited_acl_before_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            vault = files.require_private_directory(root / "vault", create=True)
            parent = root / "project"
            parent.mkdir()
            live = parent / "live"
            live.mkdir()
            content = b"isolated pre-cleanup bytes"
            (live / "member").write_bytes(content)
            state = files.snapshot(live)
            proof = observe_cleanup_tree(live, state)
            original = create_cleanup_original(live, vault / "original", state, proof, private_root=vault)
            target = parent / "restored"
            copy = files._copy_file_fresh
            copies = []
            published = []

            def observe_copy(source, destination, **options):
                digest = copy(source, destination, **options)
                if destination.is_relative_to(parent) and source.parent == Path(original["path"]):
                    copies.append(destination.read_bytes())
                return digest

            rule = "everyone allow readattr,file_inherit,directory_inherit"
            _set_darwin_acl(parent, rule)
            try:
                with (
                    mock.patch.object(files, "_copy_file_fresh", side_effect=observe_copy),
                    self.assertRaises(ContractError) as refused,
                ):
                    restore_cleanup_tree(
                        original, target, proof, scope=parent, private_root=vault,
                        before_publish=lambda: None, on_commit=published.append,
                    )
                self.assertEqual(refused.exception.code, "privacy-unproven")
                self.assertEqual(copies, [])
                self.assertEqual(published, [])
                self.assertEqual(list(parent.iterdir()), [live])
                self.assertEqual((Path(original["path"]) / "member").read_bytes(), content)
            finally:
                _set_darwin_acl(parent, rule, "-a")

            restore_cleanup_tree(
                original, target, proof, scope=parent, private_root=vault,
                before_publish=lambda: None, on_commit=published.append,
            )
            self.assertEqual(files.snapshot(target), state)
            self.assertEqual((target / "member").read_bytes(), content)

    def test_checkpoint_requires_native_vault_privacy(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = files.require_private_directory(Path(directory).resolve() / "vault", create=True)
            manifest = "1" * 64
            pending = {"status": "pending", "transition_id": "2" * 64}
            with cleanup_transition_gate(vault, manifest):
                journal, state, empty = cleanup_transition_state(vault, manifest)
                self.assertIsNone(empty)
                pinned = set_cleanup_transition_state(journal, state, manifest, **pending)
            self.assertEqual(cleanup_transition_state(vault, manifest)[1:], (pinned, {"manifest_id": manifest, **pending}))
            payload = journal.read_bytes()
            original_mode = stat.S_IMODE(vault.stat().st_mode)
            gate = cleanup_transition_gate(vault, manifest)
            rule = "everyone allow list,search"
            _set_darwin_acl(vault, rule)
            try:
                self.assertEqual(stat.S_IMODE(vault.stat().st_mode), original_mode)
                with self.assertRaises(ContractError) as read_refusal:
                    cleanup_transition_state(vault, manifest)
                self.assertEqual(read_refusal.exception.code, "privacy-unproven")
                with self.assertRaises(ContractError) as lock_refusal, gate:
                    self.fail("unproven vault allowed a cleanup writer")
                self.assertEqual(lock_refusal.exception.code, "privacy-unproven")
                with self.assertRaises(ContractError) as write_refusal:
                    set_cleanup_transition_state(journal, pinned, manifest, status="ready", cleanup_hash="3" * 64)
                self.assertEqual(write_refusal.exception.code, "privacy-unproven")
                self.assertEqual(journal.read_bytes(), payload)
                self.assertEqual(list(vault.iterdir()), [journal])
            finally:
                _set_darwin_acl(vault, rule, "-a")

            self.assertEqual(cleanup_transition_state(vault, manifest)[1], pinned)


@unittest.skipUnless(os.name == "nt", "requires native Windows DACL creation")
class WindowsCleanupPrivacyTests(unittest.TestCase):
    def test_file_and_tree_holders_are_private_at_creation(self):
        import sbtd_retirement_permissions as permissions
        from sbtd_windows_cleanup_tree import create_original, observe_tree, restore_tree
        from tests.test_sbtd_retirement import native_file_acl

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            vault = files.require_private_directory(root / "vault", create=True)
            live = root / "live"
            live.mkdir()
            original = live / "member"
            content = b"isolated pre-cleanup bytes"
            original.write_bytes(content)
            original_acl = native_file_acl(original, world_rights="ReadAttributes")
            raw = permissions.capture(original)
            state, proof = observe_tree(live)
            backup = create_original(live, vault / "tree", state, proof, private_root=vault)
            parent = root / "publication"
            parent.mkdir()
            powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            script = """
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_ACL_PATH
$acl = Get-Acl -LiteralPath $path
$world = [System.Security.Principal.SecurityIdentifier]::new('S-1-1-0')
$rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
    $world, 'ReadAttributes', 'ContainerInherit', 'InheritOnly', 'Allow')
$acl.AddAccessRule($rule)
Set-Acl -LiteralPath $path -AclObject $acl
"""
            subprocess.run(
                [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                env={**os.environ, "SBTD_ACL_PATH": str(parent)}, check=True, capture_output=True, timeout=12,
            )
            ordinary = parent / "ordinary"
            ordinary.mkdir()
            self.assertIn(";;;WD)", native_file_acl(ordinary).split("D:", 1)[1])
            ordinary.rmdir()

            born = {}
            mkdir = os.mkdir
            api = files._win32()
            create_directory = getattr(api, "CreateDirectoryW", None)

            def observe(path):
                name = Path(path).name
                if name.startswith((".sbtd-retirement-stage-", ".sbtd-cleanup-windows-")):
                    born[name] = native_file_acl(parent / name).split("D:", 1)[1]

            def observe_mkdir(path, *args, **kwargs):
                mkdir(path, *args, **kwargs)
                observe(path)

            def observe_native(path, attributes):
                result = create_directory(path, attributes)
                if result:
                    observe(path)
                return result

            file_target = parent / "file"
            tree_target = parent / "tree"
            with ExitStack() as observers:
                observers.enter_context(mock.patch.object(os, "mkdir", side_effect=observe_mkdir))
                if create_directory is not None:
                    observers.enter_context(mock.patch.object(api, "CreateDirectoryW", side_effect=observe_native))
                files.write_file(
                    file_target, content, ABSENT, scope=root,
                    windows_permissions=raw, windows_mode=stat.S_IMODE(original.stat().st_mode),
                )
                restore_tree(backup, tree_target, proof, private_root=vault, before_publish=lambda: None)

            for prefix in (".sbtd-retirement-stage-", ".sbtd-cleanup-windows-"):
                (dacl,) = [dacl for name, dacl in born.items() if name.startswith(prefix)]
                self.assertTrue(dacl.startswith("P"), dacl)
                self.assertNotIn(";;;WD)", dacl)
            self.assertEqual(file_target.read_bytes(), content)
            self.assertEqual(native_file_acl(file_target), original_acl)
            self.assertEqual(files.snapshot(tree_target), state)
            self.assertEqual(native_file_acl(tree_target / "member"), original_acl)
            self.assertCountEqual(list(parent.iterdir()), [file_target, tree_target])


class DirectoryPublicationTests(unittest.TestCase):
    def test_replacement_guard_refusal_restores_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            vault = files.require_private_directory(root / "vault", create=True)
            source, target = root / "source", root / "install"
            source.mkdir()
            target.mkdir()
            (source / "member").write_bytes(b"candidate")
            (target / "member").write_bytes(b"predecessor")
            reference = {"path": str(source), "state": files.snapshot(source)}
            before, identity = files.snapshot(target), target.lstat()
            backup = files.backup_reference({"path": str(target), "state": before}, vault / "original", private_root=vault)
            refusal = ContractError("publication-blocked", "a required predecessor input changed")
            published = []

            def refuse():
                self.assertFalse(target.exists())
                raise refusal

            with self.assertRaises(ContractError) as blocked:
                files.install_reference(
                    reference, target, before, scope=root, backup_ref=backup,
                    before_publish=refuse, on_commit=published.append,
                )
            self.assertIs(blocked.exception, refusal)
            self.assertTrue(os.path.samestat(target.lstat(), identity))
            self.assertEqual(files.snapshot(target), before)
            self.assertEqual(files.snapshot(Path(backup["path"])), before)
            self.assertEqual(published, [])
            self.assertEqual(list(root.glob(".sbtd-migration-*")), [])
