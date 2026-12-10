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
from sbtd_cleanup_upgrade import remove_cleanup_tree
from sbtd_migration_files import assert_private_file, require_private_directory, snapshot
from sbtd_retirement_permissions import file_identity
from sbtd_windows_cleanup_tree import check_original, check_restored, create_original, observe_tree, restore_tree
from tests.retirement_fixture import retirement_fixture_root
from tests.test_sbtd_retirement import native_file_acl


@unittest.skipUnless(os.name == "nt", "requires native Windows NTFS security")
class WindowsCleanupTreeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = retirement_fixture_root(temporary.name)
        self.vault = require_private_directory(self.base / "vault", create=True)
        self.original = self.vault / "fresh-original"
        self.target = self.base / ".trellis"
        self.member = self.target / "nested" / "approved.txt"
        self.member.parent.mkdir(parents=True)
        (self.target / "empty").mkdir()
        self.content = b"synthetic retired data\x00\r\n"
        self.member.write_bytes(self.content)
        self.protected = native_file_acl(self.member, world_rights="ReadAttributes")
        self.assertIn("D:P", self.protected)

    def _guard(self):
        self.assertFalse(self.target.exists())

    def _remove(self, state, permissions, *, before_withdrawal):
        remove_cleanup_tree(
            self.target, state, {"kind": "windows-dacl", "entries": permissions},
            {"path": str(self.original), "state": state},
            scope=self.base, private_root=self.vault, before_withdrawal=before_withdrawal,
        )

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

        self._remove(
            state, permissions,
            before_withdrawal=lambda: check_original(backup, permissions, private_root=self.vault),
        )
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.base.iterdir()), [self.vault])
        held = self.original.with_name(self.original.name + "-held")
        self.assertEqual(observe_tree(held), (state, permissions))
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
                self._remove(
                    state, permissions,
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
            self.assertNotEqual(native_file_acl(self.member, world_rights="ReadPermissions"), self.protected)
            refuse()
            self.assertEqual(native_file_acl(self.member, world_rights="ReadAttributes"), self.protected)
        with self.subTest(drift="identity"):
            prior = self.base / "retained.txt"
            self.member.rename(prior)
            self.member.write_bytes(self.content)
            self.assertEqual(native_file_acl(self.member, world_rights="ReadAttributes"), self.protected)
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
                        self._remove(
                            state, permissions,
                            before_withdrawal=lambda: self.fail("unproved live tree reached withdrawal"),
                        )
                self.assertEqual(snapshot(self.base), before)
        self.assertEqual(observe_tree(self.target, for_withdrawal=True), (state, permissions))

    def test_windows_tree_refuses_ineligible_member_before_original_or_restore_staging(self):
        import sbtd_windows_cleanup_tree as trees

        state, approved = observe_tree(self.target, for_withdrawal=True)
        acl = native_file_acl(self.member, world_rights="ReadData")
        self.assertNotEqual(acl, self.protected)
        captured = trees._collect(self.target)
        unsafe = trees._digests(captured)
        guard = mock.Mock(side_effect=AssertionError("unsafe replay reached withdrawal"))
        baseline = snapshot(self.base)
        with mock.patch.object(files, "_private_sibling") as stage:
            with self.assertRaises(ContractError) as refused:
                observe_tree(self.target, for_withdrawal=True)
            self.assertEqual(refused.exception.code, "windows-staging-privacy-unproven")
            for permission_evidence, code in (
                (approved, "state-conflict"), (unsafe, "windows-staging-privacy-unproven"),
            ):
                with self.assertRaises(ContractError) as refused:
                    create_original(self.target, self.original, state, permission_evidence, private_root=self.vault)
                self.assertEqual(refused.exception.code, code)
            with self.assertRaises(ContractError) as refused:
                self._remove(state, unsafe, before_withdrawal=guard)
            self.assertEqual(refused.exception.code, "windows-staging-privacy-unproven")
        stage.assert_not_called()
        guard.assert_not_called()
        self.assertEqual(snapshot(self.base), baseline)
        self.assertEqual(native_file_acl(self.member), acl)
        self.assertFalse(self.original.exists())

        # Model a retained original from an older writer without staging an unsafe tree.
        copied = self.original / self.member.relative_to(self.target)
        require_private_directory(self.original, create=True)
        require_private_directory(copied.parent, create=True)
        require_private_directory(self.original / "empty", create=True)
        copied.write_bytes(self.content)
        sidecar = self.original.with_name(self.original.name + ".windows-tree.json")
        trees._save_private_proof(sidecar, {"state": state, "members": captured})
        baseline = snapshot(self.base)
        new_target = self.base / "not-published"
        committed = mock.Mock()
        with mock.patch.object(files, "_private_sibling") as stage, self.assertRaises(ContractError) as refused:
            restore_tree(
                {"path": str(self.original), "state": state}, new_target, unsafe,
                private_root=self.vault, before_publish=guard, on_commit=committed,
            )
        self.assertEqual(refused.exception.code, "windows-staging-privacy-unproven")
        stage.assert_not_called()
        guard.assert_not_called()
        committed.assert_not_called()
        self.assertFalse(new_target.exists())
        self.assertEqual(snapshot(self.base), baseline)

    def test_windows_cleanup_tree_rechecks_private_native_proof_at_restore_cutover(self):
        state, permissions = observe_tree(self.target)
        backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
        self._remove(state, permissions, before_withdrawal=lambda: None)
        sidecar, = self.vault.glob("*.windows-tree.json")
        original_proof = sidecar.read_bytes()
        expected_entries = {self.vault}
        no_witness = mock.Mock()

        def retained_stage(error):
            reference, = error.retained_refs
            stage = Path(reference["path"])
            holder = stage.parent
            self.assertEqual(reference["state"], state)
            self.assertEqual(holder.parent, self.base)
            self.assertNotIn(holder, expected_entries)
            expected_entries.add(holder)
            self.assertEqual(set(self.base.iterdir()), expected_entries)
            self.assertEqual(list(holder.iterdir()), [stage])
            self.assertEqual(snapshot(stage), state)
            self.assertEqual(native_file_acl(stage / self.member.relative_to(self.target)), self.protected)
            self.assertEqual(require_private_directory(holder), holder)
            self.assertIn("D:P", native_file_acl(holder))
            return stage

        def tamper():
            document = json.loads(original_proof)
            document["members"]["nested/approved.txt"]["attrs"] ^= 1
            sidecar.write_text(json.dumps(document))

        with self.assertRaises(ContractError) as caught:
            restore_tree(
                backup, self.target, permissions, private_root=self.vault,
                before_publish=tamper, on_commit=no_witness,
            )
        self.assertEqual(caught.exception.code, "binding-violation")
        self.assertFalse(self.target.exists())
        self.assertEqual(snapshot(self.original), state)
        proof_stage = retained_stage(caught.exception)
        # The retained stage cannot substitute for the canonical original proof.
        with self.assertRaises(ContractError) as retry:
            restore_tree(
                backup, self.target, permissions, private_root=self.vault,
                before_publish=self._guard, on_commit=no_witness,
            )
        self.assertEqual(retry.exception.code, "binding-violation")
        self.assertFalse(getattr(retry.exception, "retained_refs", ()))
        self.assertFalse(self.target.exists())
        self.assertEqual(snapshot(proof_stage), state)
        self.assertEqual(set(self.base.iterdir()), expected_entries)
        sidecar.write_bytes(original_proof)

        # The last stage observation must still match the proved ACLs after
        # the final guard. Inject only the observation, not new access rights.
        import sbtd_windows_cleanup_tree as native_tree

        collect = native_tree._collect
        guarded = False

        def arm():
            nonlocal guarded
            guarded = True

        def stage_drift(path, **kwargs):
            observed = collect(path, **kwargs)
            if guarded and Path(path).name == "tree":
                observed["nested/approved.txt"]["descriptor"] = observed["."]["descriptor"]
            return observed

        with (
            mock.patch.object(native_tree, "_collect", side_effect=stage_drift),
            self.assertRaises(ContractError) as caught,
        ):
            restore_tree(backup, self.target, permissions, private_root=self.vault,
                         before_publish=arm, on_commit=no_witness)
        self.assertEqual(caught.exception.code, "state-conflict")
        no_witness.assert_not_called()
        self.assertFalse(self.target.exists())
        drift_stage = retained_stage(caught.exception)

        def occupy():
            self.target.mkdir()
            (self.target / "foreign.txt").write_bytes(b"leave concurrent work intact")

        with self.assertRaises(FileExistsError) as collision:
            restore_tree(
                backup, self.target, permissions, private_root=self.vault,
                before_publish=occupy, on_commit=no_witness,
            )
        self.assertEqual(list(self.target.iterdir()), [self.target / "foreign.txt"])
        self.assertEqual((self.target / "foreign.txt").read_bytes(), b"leave concurrent work intact")
        expected_entries.add(self.target)
        collision_stage = retained_stage(collision.exception)
        no_witness.assert_not_called()
        for stage in (proof_stage, drift_stage, collision_stage):
            check_restored(stage, backup, permissions, private_root=self.vault)
        held = self.original.with_name(self.original.name + "-held")
        self.assertEqual(observe_tree(held), (state, permissions))

    def test_windows_restore_holds_original_and_sidecar_during_publication(self):
        import sbtd_retirement_permissions as win

        state, permissions = observe_tree(self.target)
        backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
        self._remove(state, permissions, before_withdrawal=lambda: None)
        sidecar = self.original.with_name(self.original.name + ".windows-tree.json")
        copied = self.original / self.member.relative_to(self.target)
        for proof in (sidecar, copied):
            with proof.open("r+b"):
                pass  # The fixture itself permits writes before the publication guard.
        rename = win._rename_handle
        checked = []

        def publish(handle, destination):
            if destination == self.target:
                for proof in (sidecar, copied):
                    # Request write access without altering any evidence.
                    with self.assertRaises(PermissionError), proof.open("r+b"):
                        pass
                    checked.append(proof)
            return rename(handle, destination)

        witnessed = []
        with mock.patch.object(win, "_rename_handle", side_effect=publish):
            restore_tree(backup, self.target, permissions, private_root=self.vault,
                         before_publish=self._guard, on_commit=witnessed.append)
        self.assertEqual(checked, [sidecar, copied])
        self.assertEqual(len(witnessed), 1)
        self.assertEqual(self.member.read_bytes(), self.content)
        check_restored(self.target, backup, permissions, private_root=self.vault, expected_identity=witnessed[0])

    def test_windows_recovery_keeps_failed_copy_outside_checkout(self):
        state, permissions = observe_tree(self.target)
        backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
        checkout = self.base / "checkout"
        (checkout / ".git").mkdir(parents=True)
        project = checkout / "nested-project"
        project.mkdir()
        target = project / ".trellis"

        with (
            mock.patch.dict(os.environ),
            mock.patch.object(os, "fsync", side_effect=OSError("fixture interrupted the staged file flush")),
            self.assertRaises(files.RetainedObjectError) as failure,
        ):
            os.environ.pop("GIT_DIR", None)
            os.environ.pop("GIT_WORK_TREE", None)
            restore_tree(backup, target, permissions, private_root=self.vault, before_publish=self._guard)

        reference, = failure.exception.retained_refs
        holder = Path(reference["path"])
        self.assertFalse(holder.is_relative_to(checkout))
        self.assertEqual(holder.stat().st_dev, project.stat().st_dev)
        self.assertEqual(require_private_directory(holder), holder)
        self.assertIn("D:P", native_file_acl(holder))
        copied = holder / "tree" / self.member.relative_to(self.target)
        self.assertEqual(copied.read_bytes(), self.content)
        assert_private_file(copied)
        self.assertEqual(list(project.iterdir()), [])
        check_original(backup, permissions, private_root=self.vault)

    def test_windows_direct_cleanup_rechecks_bound_descendants_at_withdrawal(self):
        import sbtd_retirement_permissions as win

        state, permissions = observe_tree(self.target, for_withdrawal=True)
        backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
        sidecar = self.original.with_name(self.original.name + ".windows-tree.json")
        open_entry = win._file
        at_cutover = checked_original = False

        def before_withdrawal():
            nonlocal at_cutover
            at_cutover = True

        def try_read(path, *args, **kwargs):
            nonlocal checked_original
            if at_cutover and path == sidecar:
                checked_original = True
            if checked_original and path == self.member:
                raise OSError("fixture could not reread the approved live member")
            return open_entry(path, *args, **kwargs)

        with mock.patch.object(win, "_file", side_effect=try_read), self.assertRaises(OSError):
            self._remove(state, permissions, before_withdrawal=before_withdrawal)
        self.assertEqual(observe_tree(self.target), (state, permissions))
        self.assertEqual(self.member.read_bytes(), self.content)
        check_original(backup, permissions, private_root=self.vault)

    def test_windows_withdrawal_returns_exact_original_after_readback_refusal(self):
        import sbtd_windows_cleanup_tree as trees

        state, permissions = observe_tree(self.target, for_withdrawal=True)
        identity = file_identity(self.member)
        collect = trees._collect

        for occupied in (False, True):
            with self.subTest(occupied=occupied):
                self.original = self.vault / ("occupied-original" if occupied else "available-original")
                backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
                held = self.original.with_name(self.original.name + "-held")

                def readback(path, **options):
                    if path == held:
                        if occupied:
                            self.target.mkdir()
                            (self.target / "new.txt").write_bytes(b"new work")
                        raise ContractError("state-conflict", "fixture cannot confirm the withdrawn member")
                    return collect(path, **options)

                with mock.patch.object(trees, "_collect", side_effect=readback), self.assertRaises(ContractError) as failure:
                    self._remove(state, permissions, before_withdrawal=lambda: None)
                if occupied:
                    self.assertIsInstance(failure.exception, files.RetainedObjectError)
                    self.assertEqual((self.target / "new.txt").read_bytes(), b"new work")
                    self.assertFalse(self.member.exists())
                    original = held / self.member.relative_to(self.target)
                else:
                    self.assertEqual(failure.exception.code, "state-conflict")
                    self.assertFalse(held.exists())
                    original = self.member
                self.assertEqual(file_identity(original), identity)
                self.assertEqual(original.read_bytes(), self.content)
                check_original(backup, permissions, private_root=self.vault)

    def test_windows_direct_cleanup_keeps_intact_tree_when_original_evidence_is_lost(self):
        import sbtd_windows_cleanup_tree as trees

        (self.target / "!notes.md").write_bytes(b"keep the first file too")
        relative = self.member.relative_to(self.target)
        native_read = trees._member
        stat_path = Path.stat
        for loss in ("member", "sidecar"):
            with self.subTest(loss=loss):
                state, permissions = observe_tree(self.target, for_withdrawal=True)
                original = self.vault / f"original-{loss}"
                backup = create_original(self.target, original, state, permissions, private_root=self.vault)
                locator = original.with_name(original.name + "-custody.json")
                sidecar = original.with_name(original.name + ".windows-tree.json")
                missing = original / relative if loss == "member" else sidecar
                unavailable = self.vault / f"unavailable-{loss}"
                held = None

                def selected_custody():
                    nonlocal held
                    held = Path(json.loads(locator.read_bytes())["held"])

                def different_device(path, **options):
                    info = stat_path(path, **options)
                    if loss == "sidecar" and path == self.vault and options.get("follow_symlinks", True):
                        return os.stat_result((*info[:2], info.st_dev + 1, *info[3:]))
                    return info

                def lose_during_native_read(path, *args):
                    item = native_read(path, *args)
                    if held is not None and path == held / relative and not unavailable.exists():
                        missing.rename(unavailable)
                    return item

                with (
                    mock.patch.object(Path, "stat", new=different_device),
                    mock.patch.dict(os.environ),
                    mock.patch.object(trees, "_member", side_effect=lose_during_native_read),
                    self.assertRaises(files.RetainedObjectError) as refusal,
                ):
                    os.environ.pop("GIT_DIR", None)
                    os.environ.pop("GIT_WORK_TREE", None)
                    remove_cleanup_tree(
                        self.target, state, {"kind": "windows-dacl", "entries": permissions}, backup,
                        scope=self.base, private_root=self.vault, before_withdrawal=selected_custody,
                    )

                self.assertFalse(self.target.exists())
                self.assertFalse(missing.exists())
                self.assertIsNotNone(held)
                if loss == "sidecar":
                    self.assertEqual(held.parent.parent, self.base)
                    self.assertEqual(require_private_directory(held.parent), held.parent)
                else:
                    self.assertEqual(held.parent, self.vault)
                self.assertIn({"path": str(held), "state": state}, refusal.exception.retained_refs)
                self.assertEqual(observe_tree(held), (state, permissions))
                with self.assertRaises(ContractError):
                    restore_tree(backup, self.target, permissions, private_root=self.vault, before_publish=self._guard)
                self.assertFalse(self.target.exists())
                self.assertEqual(observe_tree(held), (state, permissions))

                unavailable.rename(missing)
                restore_tree(backup, self.target, permissions, private_root=self.vault, before_publish=self._guard)
                check_restored(self.target, backup, permissions, private_root=self.vault)

    def test_windows_cleanup_tree_reports_commit_before_holder_disposal(self):
        state, permissions = observe_tree(self.target)
        backup = create_original(self.target, self.original, state, permissions, private_root=self.vault)
        self._remove(state, permissions, before_withdrawal=lambda: None)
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

    def test_windows_original_failure_reports_owned_leftovers_not_backups(self):
        import sbtd_windows_cleanup_tree as trees

        state, permissions = observe_tree(self.target)
        live = snapshot(self.target)
        member = self.member.relative_to(self.target)

        with self.subTest(case="preexisting-directory"):
            occupied = self.vault / "occupied-directory"
            occupied.mkdir()
            foreign = occupied / "foreign.txt"
            foreign.write_bytes(b"preexisting occupant\n")
            with self.assertRaises(ContractError) as caught:
                create_original(self.target, occupied, state, permissions, private_root=self.vault)
            self.assertEqual(caught.exception.code, "state-conflict")
            self.assertNotIsInstance(caught.exception, files.RetainedObjectError)
            self.assertFalse(getattr(caught.exception, "retained_refs", ()))
            self.assertEqual(foreign.read_bytes(), b"preexisting occupant\n")
            self.assertEqual(snapshot(self.target), live)

        with self.subTest(case="preexisting-sidecar"):
            destination = self.vault / "occupied-sidecar"
            sidecar = destination.with_name(destination.name + ".windows-tree.json")
            sidecar.write_bytes(b"preexisting sidecar\n")
            with self.assertRaises(ContractError) as caught:
                create_original(self.target, destination, state, permissions, private_root=self.vault)
            self.assertEqual(caught.exception.code, "state-conflict")
            self.assertNotIsInstance(caught.exception, files.RetainedObjectError)
            self.assertEqual(sidecar.read_bytes(), b"preexisting sidecar\n")
            self.assertFalse(destination.exists())
            self.assertEqual(snapshot(self.target), live)

        real_populate = trees._populate_private_tree

        def fail_after_copy(source, target, members, **kwargs):
            real_populate(source, target, members, **kwargs)
            if source is not None:
                raise OSError("fixture interrupted after the private copy")

        with self.subTest(case="partial-copy"):
            destination = self.vault / "partial-copy"
            sidecar = destination.with_name(destination.name + ".windows-tree.json")
            with (
                mock.patch.object(trees, "_populate_private_tree", side_effect=fail_after_copy),
                self.assertRaises(OSError) as caught,
            ):
                create_original(self.target, destination, state, permissions, private_root=self.vault)
            refs = {ref["path"]: ref for ref in caught.exception.retained_refs}
            self.assertIn(str(destination), refs)
            self.assertNotIn(str(sidecar), refs)
            self.assertFalse(sidecar.exists())
            self.assertEqual(refs[str(destination)]["state"], snapshot(destination))
            self.assertEqual((destination / member).read_bytes(), self.content)
            self.assertIn("D:P", native_file_acl(destination / member))
            self.assertEqual(snapshot(self.target), live)
            self.assertNotIsInstance(caught.exception, files.RetainedObjectError)

        real_save = trees._save_private_proof

        def fail_after_sidecar(path, document, **kwargs):
            real_save(path, document, **kwargs)
            raise OSError("fixture interrupted after the private sidecar")

        with self.subTest(case="copy-and-sidecar"):
            destination = self.vault / "partial-sidecar"
            sidecar = destination.with_name(destination.name + ".windows-tree.json")
            with (
                mock.patch.object(trees, "_save_private_proof", side_effect=fail_after_sidecar),
                self.assertRaises(OSError) as caught,
            ):
                create_original(self.target, destination, state, permissions, private_root=self.vault)
            refs = {ref["path"]: ref for ref in caught.exception.retained_refs}
            self.assertEqual(set(refs), {str(destination), str(sidecar)})
            self.assertEqual(refs[str(destination)]["state"], snapshot(destination))
            self.assertEqual(refs[str(sidecar)]["state"], snapshot(sidecar))
            self.assertEqual((destination / member).read_bytes(), self.content)
            self.assertIn("D:P", native_file_acl(sidecar))
            self.assertEqual(snapshot(self.target), live)
            self.assertNotIsInstance(caught.exception, files.RetainedObjectError)

        collect = trees._collect

        def fail_trial(path, **options):
            if path.name.startswith(".sbtd-cleanup-proof-"):
                raise OSError("fixture refused the rehearsal readback")
            return collect(path, **options)

        with self.subTest(case="rehearsal"):
            destination = self.vault / "rehearsal-original"
            with (
                mock.patch.object(trees, "_collect", side_effect=fail_trial),
                self.assertRaises(files.RetainedObjectError) as caught,
            ):
                create_original(self.target, destination, state, permissions, private_root=self.vault)
            reference, = caught.exception.retained_refs
            trial = Path(reference["path"])
            self.assertTrue(trial.name.startswith(".sbtd-cleanup-proof-"))
            self.assertEqual(snapshot(trial), reference["state"])
            self.assertTrue(trial.is_dir())
            self.assertFalse(destination.exists())
            self.assertNotEqual(trial, self.target)
            self.assertEqual(snapshot(self.target), live)
