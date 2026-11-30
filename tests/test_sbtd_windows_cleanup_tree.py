from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import sbtd_migration_files as files
from onboard_contracts import ContractError
from sbtd_migration_files import assert_private_file, require_private_directory, snapshot
from sbtd_retirement_permissions import file_identity
from sbtd_windows_cleanup_tree import check_original, check_restored, create_original, observe_tree, remove_tree, restore_tree
from tests.test_sbtd_retirement import native_file_acl


@unittest.skipUnless(os.name == "nt", "requires native Windows NTFS security")
class WindowsCleanupTreeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.vault = require_private_directory(self.base / "vault", create=True)
        self.original = self.vault / "fresh-original"
        self.target = self.base / ".trellis"
        self.member = self.target / "nested" / "approved.txt"
        self.member.parent.mkdir(parents=True)
        (self.target / "empty").mkdir()
        self.content = b"synthetic retired data\x00\r\n"
        self.member.write_bytes(self.content)
        self.protected = native_file_acl(self.member, world_rights="Read")
        self.assertIn("D:P", self.protected)

    def _guard(self):
        self.assertFalse(self.target.exists())

    def test_windows_cleanup_tree_restores_protected_nested_native_metadata(self):
        self.member.chmod(stat.S_IREAD)
        notes = self.target / "!notes.md"
        notes.write_bytes(b"synthetic top-level data")
        original_mode = self.member.stat().st_mode
        original_attributes = self.member.stat().st_file_attributes
        original_identity = file_identity(self.member)
        root_acl = native_file_acl(self.target)
        nested_acl = native_file_acl(self.member.parent)
        state, permissions = observe_tree(self.target)
        self.assertEqual(state, snapshot(self.target))
        self.assertEqual(set(permissions), {".", "!notes.md", "empty", "nested", "nested/approved.txt"})
        self.assertEqual(observe_tree(self.target, for_withdrawal=True), (state, permissions))
        with self.assertRaises(ContractError) as refused:
            observe_tree(self.target, for_vendor=True)
        self.assertEqual(refused.exception.code, "tree-permissions-unproven")
        backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
        copy = self.original / self.member.relative_to(self.target)
        assert_private_file(copy)
        private_acl = native_file_acl(copy)
        self.assertIn("D:P", private_acl)
        self.assertNotEqual(private_acl, self.protected)
        for directory in (self.original, copy.parent, self.original / "empty"):
            self.assertIn("D:P", native_file_acl(directory))
        self.assertEqual(copy.read_bytes(), self.content)
        check_original(backup, permissions, private_root=self.vault)
        before = snapshot(self.base)
        with self.assertRaises(ContractError):
            create_original(self.target, self.original, state, permissions, private_root=self.vault)
        self.assertEqual(snapshot(self.base), before)

        remove_tree(
            self.target, state, permissions,
            before_withdrawal=lambda: check_original(backup, permissions, private_root=self.vault),
        )
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.base.iterdir()), [self.vault])
        restore_tree(backup, self.target, permissions, private_root=self.vault, before_publish=self._guard)
        self.assertEqual(snapshot(self.target), state)
        self.assertNotEqual(file_identity(self.member), original_identity)
        self.assertEqual(self.member.read_bytes(), self.content)
        self.assertEqual(self.member.stat().st_mode, original_mode)
        self.assertEqual(self.member.stat().st_file_attributes, original_attributes)
        self.assertEqual(native_file_acl(self.member), self.protected)
        self.assertEqual(native_file_acl(self.target), root_acl)
        self.assertEqual(native_file_acl(self.member.parent), nested_acl)
        check_restored(self.target, backup, permissions, private_root=self.vault)

    def test_windows_cleanup_tree_refuses_mode_acl_and_identity_only_drift(self):
        state, permissions = observe_tree(self.target)

        def refuse():
            self.assertEqual(snapshot(self.target), state)
            self.assertNotEqual(observe_tree(self.target)[1], permissions)
            with self.assertRaises(ContractError) as caught:
                create_original(self.target, self.original, state, permissions, private_root=self.vault)
            self.assertEqual(caught.exception.code, "state-conflict")
            with self.assertRaises(ContractError) as caught:
                remove_tree(
                    self.target, state, permissions,
                    before_withdrawal=lambda: self.fail("unproved tree reached the removal gate"),
                )
            self.assertEqual(caught.exception.code, "state-conflict")
            self.assertEqual(self.member.read_bytes(), self.content)
            self.assertFalse(self.original.exists())
            self.assertEqual(list(self.vault.iterdir()), [])

        with self.subTest(drift="mode"):
            self.member.chmod(stat.S_IREAD)
            refuse()
            self.member.chmod(stat.S_IREAD | stat.S_IWRITE)
        with self.subTest(drift="acl"):
            self.assertNotEqual(native_file_acl(self.member, world_rights="ReadAndExecute"), self.protected)
            refuse()
            self.assertEqual(native_file_acl(self.member, world_rights="Read"), self.protected)
        with self.subTest(drift="identity"):
            prior = self.base / "retained.txt"
            self.member.rename(prior)
            self.member.write_bytes(self.content)
            self.assertEqual(native_file_acl(self.member, world_rights="Read"), self.protected)
            refuse()
            self.assertEqual(prior.read_bytes(), self.content)

    def test_windows_cleanup_tree_probes_live_delete_sharing_without_withdrawal(self):
        import sbtd_retirement_permissions as win

        state, permissions = observe_tree(self.target)
        self.assertEqual(observe_tree(self.target, for_vendor=True), (state, permissions))
        before = snapshot(self.base)
        for path in (self.target, self.member):
            with self.subTest(locked=path.name):
                directory = path == self.target
                with win._file(path, win._READ_DATA, share=1, directory=directory):
                    self.assertEqual(observe_tree(self.target), (state, permissions))
                    with self.assertRaises(ContractError) as refused:
                        observe_tree(self.target, for_withdrawal=True)
                    self.assertEqual(refused.exception.code, "permissions-unproven")
                    with self.assertRaises(ContractError):
                        remove_tree(
                            self.target, state, permissions,
                            before_withdrawal=lambda: self.fail("unproved live tree reached withdrawal"),
                        )
                self.assertEqual(snapshot(self.base), before)
        self.assertEqual(observe_tree(self.target, for_withdrawal=True), (state, permissions))

    def test_windows_cleanup_tree_rechecks_private_native_proof_at_restore_cutover(self):
        state, permissions = observe_tree(self.target)
        backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
        remove_tree(self.target, state, permissions, before_withdrawal=lambda: None)
        sidecar, = self.vault.glob("*.windows-tree.json")
        original_proof = sidecar.read_bytes()

        def tamper():
            document = json.loads(original_proof)
            document["members"]["nested/approved.txt"]["attrs"] ^= 1
            sidecar.write_text(json.dumps(document))

        with self.assertRaises(ContractError) as caught:
            restore_tree(backup, self.target, permissions, private_root=self.vault, before_publish=tamper)
        self.assertEqual(caught.exception.code, "binding-violation")
        self.assertFalse(self.target.exists())
        self.assertEqual(snapshot(self.original), state)
        self.assertEqual(set(self.base.iterdir()), {self.vault})
        sidecar.write_bytes(original_proof)

        def occupy():
            self.target.mkdir()
            (self.target / "foreign.txt").write_bytes(b"leave concurrent work intact")

        release = files._release_removal_holder

        def retain_staging(holder, identity):
            (holder / "unclaimed.txt").write_bytes(b"retain private stage residue")
            release(holder, identity)

        with (
            mock.patch.object(files, "_release_removal_holder", side_effect=retain_staging),
            self.assertRaises(FileExistsError) as collision,
        ):
            restore_tree(backup, self.target, permissions, private_root=self.vault, before_publish=occupy)
        self.assertEqual(list(self.target.iterdir()), [self.target / "foreign.txt"])
        self.assertEqual((self.target / "foreign.txt").read_bytes(), b"leave concurrent work intact")
        reference, = collision.exception.retained_refs
        holder = Path(reference["path"])
        self.assertNotEqual(holder, self.target)
        self.assertEqual((holder / "unclaimed.txt").read_bytes(), b"retain private stage residue")
        check_original(backup, permissions, private_root=self.vault)

    def test_windows_cleanup_tree_reports_commit_before_holder_disposal(self):
        state, permissions = observe_tree(self.target)
        backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
        remove_tree(self.target, state, permissions, before_withdrawal=lambda: None)
        committed = []
        release = files._release_removal_holder

        def retain_nonempty_holder(holder, identity):
            self.assertEqual(len(committed), 1)
            (holder / "concurrent.txt").write_bytes(b"preserve later content")
            release(holder, identity)

        with (
            mock.patch.object(files, "_release_removal_holder", side_effect=retain_nonempty_holder),
            self.assertRaises(files.RetainedObjectError) as retained,
        ):
            restore_tree(
                backup, self.target, permissions, private_root=self.vault,
                before_publish=self._guard, on_commit=committed.append,
            )
        identity, = committed
        reference, = retained.exception.retained_refs
        holder = Path(reference["path"])
        self.assertNotEqual(holder, self.target)
        self.assertEqual((holder / "concurrent.txt").read_bytes(), b"preserve later content")
        check_restored(self.target, backup, permissions, private_root=self.vault, expected_identity=identity)

        # A byte-identical replay to the same authorized path is still not
        # the directory published by the recorded attempt.
        self.target.rename(self.base / "first-restoration")
        restore_tree(backup, self.target, permissions, private_root=self.vault, before_publish=self._guard)
        self.assertEqual(snapshot(self.target), state)
        with self.assertRaises(ContractError) as replaced:
            check_restored(self.target, backup, permissions, private_root=self.vault, expected_identity=identity)
        self.assertEqual(replaced.exception.code, "state-conflict")

    def test_windows_cleanup_tree_refuses_file_or_directory_named_streams(self):
        state, permissions = observe_tree(self.target)
        for path in (self.member, self.member.parent):
            with self.subTest(directory=path.is_dir()):
                stream = str(path) + ":sbtd-fixture"
                with open(stream, "wb") as payload:
                    payload.write(b"unrepresentable alternate data")
                self.assertEqual(snapshot(self.target), state)
                with self.assertRaises(ContractError):
                    create_original(self.target, self.original, state, permissions, private_root=self.vault)
                self.assertFalse(self.original.exists())
                with open(stream, "rb") as payload:
                    self.assertEqual(payload.read(), b"unrepresentable alternate data")
                os.unlink(stream)
