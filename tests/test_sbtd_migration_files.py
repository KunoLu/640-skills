from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import sbtd_migration_files
from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_migration_files import (
    RetainedObjectError,
    assert_private_file,
    backup_reference,
    directory_snapshot,
    install_reference,
    preflight_windows_permissions,
    read_file,
    remove_reference,
    require_private_directory,
    save_document,
    snapshot,
    snapshot_with_mode,
    write_file,
)
from sbtd_retirement_permissions import capture as capture_windows_permissions
from sbtd_retirement_permissions import digest as windows_permissions_digest
from sbtd_retirement_permissions import file_identity as windows_file_identity
from tests.retirement_fixture import retirement_fixture_root

ABSENT = {"type": "absent", "checksum": None}


def file_state(content: bytes) -> dict:
    return {"type": "file", "checksum": hashlib.sha256(content).hexdigest()}


class MigrationFileTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "requires native Windows sharing and DACLs")
    def test_private_receipt_can_be_published_while_its_evidence_is_held(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = require_private_directory(Path(directory).resolve() / "vault", create=True)
            journals = require_private_directory(vault / "journals", create=True)
            completion = journals / "complete.json"
            saved = save_document(completion, {"completed": True}, private_root=vault)
            receipt = vault / "receipt.json"
            with sbtd_migration_files._hold_private_windows_evidence(
                vault, (completion,), publishing_receipt=True,
            ) as recheck:
                recheck()
                save_document(receipt, {"completion": saved}, private_root=vault)
            self.assertEqual(json.loads(receipt.read_bytes()), {"completion": saved})
            self.assertEqual(snapshot(completion), saved["state"])
            assert_private_file(receipt)
            assert_private_file(completion)

    def test_directory_cutover_does_not_replace_new_empty_occupant(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target, source, vault = root / "installed", root / "source", root / "vault"
            for path in (target, source, vault):
                path.mkdir(mode=0o700)
            (target / "payload").write_bytes(b"previous")
            (source / "payload").write_bytes(b"candidate")
            before = snapshot(target)
            backup = backup_reference({"path": str(target), "state": before}, vault / "original", private_root=vault)
            occupant = []

            def inspect(path):
                measured = snapshot(path)
                if not occupant and Path(path).name.startswith(".sbtd-migration-retired-"):
                    target.mkdir()
                    occupant.append(target.stat())
                return measured

            with (
                mock.patch.object(sbtd_migration_files, "snapshot", side_effect=inspect),
                self.assertRaises(RetainedObjectError) as caught,
            ):
                install_reference({"path": str(source), "state": snapshot(source)}, target, before,
                                  scope=root, backup_ref=backup)
            self.assertTrue(os.path.samestat(occupant[0], target.stat()))
            self.assertEqual(list(target.iterdir()), [])
            held = [Path(ref["path"]) for ref in caught.exception.retained_refs]
            self.assertTrue(any((p / "payload").is_file() and (p / "payload").read_bytes() == b"previous" for p in held))

    def test_unreturned_directory_reports_every_retained_entry(self):
        cases = [(False, False), (True, False)]
        if sys.platform == "darwin":
            cases.append((False, True))
        for occupied, private_source in cases:
            with self.subTest(occupied=occupied, private_source=private_source), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                target = root / "installed"
                vault = require_private_directory(root / "vault", create=True)
                source = (vault if private_source else root) / "candidate"
                target.mkdir()
                source.mkdir(mode=0o700)
                (target / "payload").write_bytes(b"original")
                (source / "payload").write_bytes(b"candidate")
                (source / "payload").chmod(0o600)
                before = snapshot(target)
                reference = {"path": str(source), "state": snapshot(source)}
                backup = backup_reference({"path": str(target), "state": before}, vault / "original", private_root=vault)
                rename = sbtd_migration_files.rename_directory_exclusive

                def refuse_return(src, dst):
                    if dst == target and src.name.startswith(".sbtd-migration-retired-"):
                        raise PermissionError("cannot return the withdrawn directory")
                    return rename(src, dst)

                def refuse_publication():
                    if occupied:
                        target.mkdir()
                        (target / "user").write_bytes(b"keep")
                        stage, = root.glob(".sbtd-migration-stage-*")
                        stage.rename(root / "displaced")
                        shutil.copytree(source, stage)  # Same bytes, different owner's entry.
                    raise OSError("publication refused")

                with (
                    mock.patch.object(sbtd_migration_files, "rename_directory_exclusive", side_effect=refuse_return),
                    self.assertRaises(RetainedObjectError) as failure,
                ):
                    install_reference(reference, target, before, scope=root, backup_ref=backup,
                                      before_publish=refuse_publication, darwin_private_root=vault if private_source else None)

                retired, = root.glob(".sbtd-migration-retired-*")
                expected = {retired: before}
                self.assertEqual((retired / "payload").read_bytes(), b"original")
                if occupied:
                    stage, = root.glob(".sbtd-migration-stage-*")
                    expected.update({stage: reference["state"], target: snapshot(target)})
                    self.assertEqual((target / "user").read_bytes(), b"keep")
                    self.assertEqual((stage / "payload").read_bytes(), b"candidate")
                else:
                    self.assertFalse(target.exists())
                    self.assertEqual(list(root.glob(".sbtd-migration-stage-*")), [])
                self.assertEqual({Path(ref["path"]): ref["state"] for ref in failure.exception.retained_refs}, expected)

    def test_directory_withdrawal_guard_refuses_after_staging_without_moving_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target, source = root / "installed", root / "source"
            vault = require_private_directory(root / "vault", create=True)
            target.mkdir()
            source.mkdir()
            (target / "payload").write_bytes(b"previous")
            (source / "payload").write_bytes(b"candidate")
            before = snapshot(target)
            identity = target.stat()
            reference = {"path": str(source), "state": snapshot(source)}
            backup = backup_reference({"path": str(target), "state": before}, vault / "original", private_root=vault)

            def refuse(error):
                (staging,) = root.glob(".sbtd-migration-stage-*")
                self.assertEqual(snapshot(staging), reference["state"])
                self.assertTrue(os.path.samestat(target.stat(), identity))
                raise error

            for error in (
                ContractError("launcher-dependency", "a selected registration depends on the original"),
                RuntimeError("cannot resolve a selected registration"),
            ):
                with self.subTest(error=type(error).__name__):
                    with self.assertRaises(type(error)) as caught:
                        install_reference(
                            reference, target, before, scope=root, backup_ref=backup,
                            before_withdrawal=lambda error=error: refuse(error),
                        )
                    self.assertIs(caught.exception, error)
                    self.assertTrue(os.path.samestat(target.stat(), identity))
                    self.assertEqual(snapshot(target), before)
                    self.assertEqual(snapshot(Path(backup["path"])), before)
                    self.assertEqual(list(root.glob(".sbtd-migration-*")), [])

    def test_withdrawal_member_digest_distinguishes_file_id_and_native_change_time(self):
        from sbtd_migration_files import _windows_member_digest

        def entry(inode, mode=stat.S_IFREG):
            return os.stat_result((mode, inode, 7, 1, 0, 0, 5, 0, 0, 0))

        directory = entry(42, stat.S_IFDIR), 4100
        original = {"pkg": directory, "pkg/leaf": (entry(43), 4200)}
        sealed = _windows_member_digest(original)
        self.assertEqual(sealed, _windows_member_digest(dict(reversed(original.items()))))
        for inode, change_time in ((44, 4200), (43, 4201)):
            with self.subTest(inode=inode, change_time=change_time):
                current = {"pkg": directory, "pkg/leaf": (entry(inode), change_time)}
                self.assertNotEqual(sealed, _windows_member_digest(current))
        with self.assertRaises(ContractError):
            _windows_member_digest({"pkg": directory, "pkg/leaf": (entry(43), None)})

    def test_guarded_package_refuses_unavailable_backup_after_publication_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target, source = root / "installed", root / "candidate"
            target.mkdir()
            source.mkdir()
            (target / "payload").write_bytes(b"previous")
            (source / "payload").write_bytes(b"candidate")
            vault = require_private_directory(root / "vault", create=True)
            before, identity = snapshot(target), target.stat()
            backup = backup_reference({"path": str(target), "state": before}, vault / "original",
                                      private_root=vault, windows_private_tree=os.name == "nt")
            bound = sbtd_migration_files.bind_replacement_backup(
                backup, private_root=vault, target=target, expected_live=identity,
            )
            guarded = False
            committed = []

            def publication_guard():
                nonlocal guarded
                self.assertFalse(target.exists())
                guarded = True

            def verify_copy():
                if guarded:
                    raise ContractError("original-unavailable", "fixture backup storage is unavailable")
                bound.recheck_tree()

            with self.assertRaises(ContractError) as refusal:
                install_reference(
                    {"path": str(source), "state": snapshot(source)}, target, before, scope=root,
                    backup_ref=backup, replacement_backup=bound._replace(recheck_tree=verify_copy),
                    before_publish=publication_guard, on_commit=committed.append,
                )
            self.assertTrue(guarded)
            self.assertEqual(refusal.exception.code, "original-unavailable")
            self.assertEqual(committed, [])
            self.assertTrue(os.path.samestat(identity, target.stat()))
            self.assertEqual(snapshot(target), before)
            self.assertEqual(snapshot(Path(backup["path"])), before)
            self.assertFalse(bound.custody.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX directory modes")
    def test_absent_install_discards_stage_with_readonly_nested_skill(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, target = root / "source", root / "installed"
            skill = source / "skill"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_bytes(b"approved")
            skill.chmod(0o555)
            install_reference({"path": str(source), "state": snapshot(source)}, target, ABSENT, scope=root)
            self.assertEqual((target / "skill/SKILL.md").read_bytes(), b"approved")
            self.assertEqual(stat.S_IMODE((target / "skill").stat().st_mode), 0o555)
            self.assertEqual(stat.S_IMODE(skill.stat().st_mode), 0o555)
            self.assertEqual(list(root.glob(".sbtd-migration-stage-*")), [])

    @unittest.skipUnless(os.name == "posix", "POSIX directory modes")
    def test_stage_cleanup_preserves_changed_and_additional_content(self):
        for changed in (False, True):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                source = root / "src"
                (source / "readonly").mkdir(parents=True)
                (source / "readonly/owned").write_bytes(b"old")
                (source / "readonly").chmod(0o555)
                stage, created = sbtd_migration_files._stage_tree(source, snapshot(source), root)
                foreign = stage / ("readonly/owned" if changed else "extra")
                foreign.write_bytes(b"new")
                with self.assertRaises(RetainedObjectError):
                    sbtd_migration_files._remove_staging(stage, created)
                self.assertEqual(foreign.read_bytes(), b"new")
                self.assertEqual(stat.S_IMODE((stage / "readonly").stat().st_mode), 0o555)

    def test_directory_publication_uses_only_the_fully_verified_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            source = root / "candidate"
            source.mkdir()
            (source / "a.txt").write_bytes(b"approved-a")
            (source / "b.txt").write_bytes(b"approved-b")
            reference = {"path": str(source), "state": snapshot(source)}
            destination = project / "published"
            sync = os.fsync
            observed = []
            changed = False

            def change_after_first_published_file(descriptor):
                nonlocal changed
                sync(descriptor)
                if (
                    (destination / "a.txt").exists()
                    and not (destination / "b.txt").exists()
                    and not changed
                ):
                    (source / "b.txt").write_bytes(b"SYNTHETIC_PRIVATE_DIRECTORY_BYTES")
                    changed = True
                if (destination / "b.txt").exists():
                    observed.append((destination / "b.txt").read_bytes())

            with mock.patch(
                "sbtd_migration_files.os.fsync",
                side_effect=change_after_first_published_file,
            ):
                try:
                    install_reference(reference, destination, ABSENT, scope=project)
                except ContractError:
                    pass

            self.assertNotIn(b"SYNTHETIC_PRIVATE_DIRECTORY_BYTES", observed)
            if (destination / "b.txt").exists():
                self.assertEqual((destination / "b.txt").read_bytes(), b"approved-b")

    def test_fresh_directory_reports_verified_publication_before_stage_disposal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, target = root / "candidate", root / "installed"
            source.mkdir()
            (source / "SKILL.md").write_bytes(b"approved")
            state = snapshot(source)
            committed, at_disposal = [], []

            def refuse_disposal(*args, **kwargs):
                at_disposal.extend(committed)
                raise OSError("fixture stage disposal failed")

            with (
                mock.patch.object(sbtd_migration_files, "discard_withdrawn_directory", side_effect=refuse_disposal),
                self.assertRaises(RetainedObjectError) as caught,
            ):
                install_reference(
                    {"path": str(source), "state": state}, target, ABSENT, scope=root,
                    on_commit=committed.append,
                )
            self.assertEqual(at_disposal, committed)
            witness, = committed
            self.assertTrue(os.path.samestat(witness, target.lstat()))
            self.assertEqual(snapshot(target), state)
            retained, = caught.exception.retained_refs
            stage = Path(retained["path"])
            self.assertEqual(stage.parent, root)
            self.assertNotEqual(stage, target)
            self.assertEqual(retained["state"], state)
            self.assertEqual((stage / "SKILL.md").read_bytes(), b"approved")

    def test_rejected_directory_readback_keeps_a_concurrent_user_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            source = root / "candidate"
            source.mkdir()
            (source / "owned.txt").write_bytes(b"approved")
            reference = {"path": str(source), "state": snapshot(source)}
            destination = project / "published"
            actual_snapshot = snapshot
            changed = False
            committed = []

            def edit_after_copy(path):
                nonlocal changed
                if Path(path) == destination and destination.is_dir() and not changed:
                    (destination / "owned.txt").write_bytes(b"user-edit")
                    changed = True
                return actual_snapshot(path)

            with (
                mock.patch(
                    "sbtd_migration_files.snapshot", side_effect=edit_after_copy
                ),
                self.assertRaises(ContractError),
            ):
                install_reference(reference, destination, ABSENT, scope=project, on_commit=committed.append)

            self.assertTrue(changed)
            self.assertEqual(committed, [])
            self.assertEqual((destination / "owned.txt").read_bytes(), b"user-edit")

    def test_unapproved_file_bytes_are_never_published_from_a_changed_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            source = root / "candidate.txt"
            source.write_bytes(b"approved")
            reference = {"path": str(source), "state": file_state(b"approved")}
            destination = project / "published.txt"
            destination.write_bytes(b"original")
            open_file = os.open
            changed = False

            def change_when_staging_opens(path, flags, *args, **kwargs):
                nonlocal changed
                if Path(path).parent == project and flags & os.O_CREAT and not changed:
                    source.write_bytes(b"SYNTHETIC_PRIVATE_CANDIDATE")
                    changed = True
                return open_file(path, flags, *args, **kwargs)

            rejected = False
            with mock.patch(
                "sbtd_migration_files.os.open", side_effect=change_when_staging_opens
            ):
                try:
                    install_reference(
                        reference, destination, file_state(b"original"), scope=project
                    )
                except ContractError:
                    rejected = True

            self.assertEqual(
                destination.read_bytes(), b"original" if rejected else b"approved"
            )
            self.assertNotEqual(
                destination.read_bytes(), b"SYNTHETIC_PRIVATE_CANDIDATE"
            )

    def test_file_publication_guard_retains_original_on_refusal_or_drift(self):
        for install in (False, True):
            for drift in (False, True):
                with self.subTest(install=install, drift=drift), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory).resolve()
                    source, target = root / "source", root / "config"
                    source.write_bytes(b"approved")
                    target.write_bytes(b"original")
                    before = snapshot(target)
                    identity = target.lstat()
                    refusal = ContractError("dependency-changed", "a required resource changed")

                    def guard():
                        (candidate,) = root.glob(".sbtd-migration-*")
                        self.assertEqual(candidate.read_bytes(), b"approved")
                        self.assertTrue(os.path.samestat(identity, target.lstat()))
                        if drift:
                            target.write_bytes(b"user edit")
                        else:
                            raise refusal

                    with self.assertRaises(ContractError) as caught:
                        if install:
                            install_reference(
                                {"path": str(source), "state": snapshot(source)}, target, before,
                                scope=root, before_publish=guard,
                            )
                        else:
                            write_file(target, b"approved", before, scope=root, before_publish=guard)
                    if drift:
                        self.assertEqual(caught.exception.code, "state-conflict")
                    else:
                        self.assertIs(caught.exception, refusal)
                    self.assertEqual(target.read_bytes(), b"user edit" if drift else b"original")
                    self.assertTrue(os.path.samestat(identity, target.lstat()))
                    self.assertEqual(list(root.glob(".sbtd-migration-*")), [])

    @unittest.skipUnless(os.name == "posix", "POSIX file modes and identity")
    def test_posix_retirement_guards_approved_identity_and_mode_after_staging(self):
        for drift in ("identity", "mode"):
            with self.subTest(drift=drift), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                target, replacement = root / "rules", root / "identical-replacement"
                for path in (target, replacement):
                    path.write_bytes(b"original")
                    path.chmod(0o640)
                approved = target.lstat()
                other = replacement.lstat()
                fsync = os.fsync

                def edit_during_stage(fd):
                    fsync(fd)
                    if drift == "identity":
                        os.replace(replacement, target)
                    else:
                        target.chmod(0o600)

                with (
                    mock.patch.object(os, "fsync", side_effect=edit_during_stage),
                    self.assertRaises(ContractError) as refused,
                ):
                    write_file(target, b"new", file_state(b"original"), scope=root,
                               expected_posix_identity=approved)
                self.assertEqual(refused.exception.code, "state-conflict")
                self.assertEqual(target.read_bytes(), b"original")
                observed = target.lstat()
                self.assertTrue(os.path.samestat(other if drift == "identity" else approved, observed))
                self.assertEqual(stat.S_IMODE(observed.st_mode), 0o640 if drift == "identity" else 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX file modes and identity")
    def test_posix_restore_stages_original_mode_before_create_or_replace(self):
        for existing in (False, True):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                target = root / "rules"
                other = root / "unselected"
                if existing:
                    target.write_bytes(b"edited")
                    target.chmod(0o600)
                    other.hardlink_to(target)
                write_call = "replace" if existing else "link"
                publish = getattr(os, write_call)
                original = target.lstat() if existing else root.lstat()
                owner = (os.geteuid(), original.st_gid)
                seen = []

                def observe_publication(staged, live):
                    info = Path(staged).lstat()
                    seen.append((Path(live), stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid)))
                    return publish(staged, live)

                with mock.patch.object(os, write_call, side_effect=observe_publication):
                    write_file(target, b"original", file_state(b"edited") if existing else ABSENT,
                               scope=root, expected_posix_identity=original if existing else None,
                               posix_mode=0o640, posix_owner=owner)
                self.assertEqual(seen, [(target, 0o640, owner)])
                self.assertEqual(target.read_bytes(), b"original")
                self.assertEqual(stat.S_IMODE(target.lstat().st_mode), 0o640)
                if existing:
                    self.assertEqual(other.read_bytes(), b"edited")
                    self.assertEqual(stat.S_IMODE(other.lstat().st_mode), 0o600)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin staging ACLs")
    def test_darwin_fresh_and_replacement_restore_refuse_staging_holder_drift(self):
        from tests.test_sbtd_native_cleanup_privacy import _set_darwin_acl

        for existing in (False, True):
            for phase in ("before-mode", "cutover"):
                with self.subTest(existing=existing, phase=phase), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory).resolve()
                    target = root / "rules"
                    before = ABSENT
                    identity = None
                    if existing:
                        target.write_bytes(b"current")
                        target.chmod(0o600)
                        before = file_state(b"current")
                        identity = target.stat()
                    owner = (os.geteuid(), (identity or root.stat()).st_gid)
                    published = []
                    seen = []
                    fsync = os.fsync

                    def stage():
                        holder, = root.glob(".sbtd-retirement-stage-*")
                        candidate, = holder.iterdir()
                        return holder, candidate

                    def check_before_mode():
                        holder, candidate = stage()
                        fd = os.open(candidate, os.O_RDONLY | os.O_NOFOLLOW)
                        self.addCleanup(os.close, fd)
                        seen.append(fd)
                        self.assertEqual(candidate.read_bytes(), b"isolated original")
                        self.assertEqual(stat.S_IMODE(os.fstat(fd).st_mode) & 0o077, 0)
                        if phase == "before-mode":
                            _set_darwin_acl(holder, "everyone deny writeextattr")

                    def sync_before_cutover(fd):
                        fsync(fd)
                        holder, candidate = stage()
                        if phase == "cutover" and os.path.samestat(os.fstat(fd), candidate.stat()):
                            self.assertEqual(stat.S_IMODE(os.fstat(fd).st_mode), 0o640)
                            _set_darwin_acl(holder, "everyone deny writeextattr")

                    options = {
                        "scope": root, "expected_posix_identity": identity, "posix_mode": 0o640,
                        "posix_owner": owner, "on_commit": published.append,
                    }
                    with mock.patch.object(os, "fsync", side_effect=sync_before_cutover), self.assertRaises(ContractError) as refused:
                        write_file(target, b"isolated original", before, before_publish=check_before_mode, **options)
                    self.assertEqual(refused.exception.code, "privacy-unproven")
                    self.assertEqual(snapshot(target), before)
                    if identity is not None:
                        self.assertTrue(os.path.samestat(identity, target.stat()))
                    self.assertFalse(published)
                    self.assertEqual(list(root.glob(".sbtd-retirement-stage-*")), [])
                    if phase == "before-mode":
                        self.assertEqual(stat.S_IMODE(os.fstat(seen[0]).st_mode) & 0o077, 0)

                    write_file(target, b"isolated original", before, **options)
                    self.assertEqual(target.read_bytes(), b"isolated original")
                    info = target.stat()
                    self.assertEqual(stat.S_IMODE(info.st_mode), 0o640)
                    self.assertEqual((info.st_uid, info.st_gid), owner)
                    committed, = published
                    self.assertTrue(os.path.samestat(committed, info))

    @unittest.skipUnless(os.name == "posix", "POSIX file ownership")
    def test_posix_restore_refuses_unrecorded_or_unreplayable_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "rules"
            groups = {root.stat().st_gid, os.getegid(), *os.getgroups()}
            other_group = next(gid for gid in range(len(groups) + 1) if gid not in groups)
            for owner, code in (
                (None, "posix-ownership-unrecorded"),
                ((os.geteuid() + 1, root.stat().st_gid), "posix-ownership-unproven"),
                ((os.geteuid(), other_group), "posix-ownership-unproven"),
            ):
                with self.subTest(owner=owner), self.assertRaises(ContractError) as refused:
                    write_file(target, b"original", ABSENT, scope=root, posix_mode=0o640, posix_owner=owner)
                self.assertEqual(refused.exception.code, code)
                self.assertFalse(target.exists())
                self.assertEqual(list(root.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX search-only directory modes")
    def test_historical_snapshot_traverses_search_only_ancestors_without_following_links(self):
        if os.geteuid() == 0 or not (
            sys.platform == "darwin" or hasattr(os, "O_SEARCH") or hasattr(os, "O_PATH")
        ):
            self.skipTest("requires unprivileged search-only directory access")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            parent = root / "search-only"
            parent.mkdir(mode=0o700)
            target = parent / "rules"
            target.write_bytes(b"historic")
            target.chmod(0o640)
            alias = root / "alias"
            alias.symlink_to(parent, target_is_directory=True)
            parent.chmod(0o100)
            try:
                with self.assertRaises(PermissionError):
                    list(parent.iterdir())
                self.assertEqual(snapshot_with_mode(target), (file_state(b"historic"), "0640"))
                with self.assertRaises(PermissionError):
                    snapshot_with_mode(parent)
                self.assertEqual(snapshot_with_mode(parent, mode_only_for="directory"), (None, "0100"))
                with self.assertRaises(PermissionError):
                    snapshot_with_mode(parent, mode_only_for="file")
                with self.assertRaises(ContractError):
                    snapshot_with_mode(alias / target.name, mode_only_for="file")
            finally:
                parent.chmod(0o700)

    @unittest.skipUnless(os.name == "posix", "POSIX no-follow filesystem observations")
    def test_historical_mode_fallback_refuses_a_file_replaced_during_a_denied_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target, replacement = root / "rules", root / "replacement"
            target.write_bytes(b"historic")
            replacement.write_bytes(b"historic")
            open_file = os.open

            def replace_then_deny(path, flags, *, dir_fd=None):
                if path == target.name and dir_fd is not None:
                    replacement.replace(target)
                    raise PermissionError
                return open_file(path, flags, dir_fd=dir_fd)

            with (
                mock.patch.object(os, "open", side_effect=replace_then_deny),
                self.assertRaises(ContractError) as raised,
            ):
                snapshot_with_mode(target, mode_only_for="file")
            self.assertEqual(raised.exception.code, "state-conflict")

    @unittest.skipUnless(os.name == "posix", "requires POSIX mode evidence")
    def test_historical_tree_mode_is_independent_of_child_drift(self):
        for change_root in (False, True):
            with self.subTest(change_root=change_root), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                root.chmod(0o750)
                first, second = root / "a", root / "z"
                first.write_bytes(b"first")
                second.write_bytes(b"second")
                first.chmod(0o600)
                before = snapshot(root)
                second_id = second.lstat()
                hash_stream = sbtd_migration_files._hash_stream

                def change_after_first_read(stream):
                    checksum = hash_stream(stream)
                    if os.path.samestat(second_id, os.fstat(stream.fileno())):
                        first.chmod(0o640)
                        if change_root:
                            root.chmod(0o700)
                    return checksum

                self.assertEqual(snapshot_with_mode(root), (before, "0750"))
                with mock.patch.object(sbtd_migration_files, "_hash_stream", side_effect=change_after_first_read):
                    if change_root:
                        with self.assertRaises(ContractError) as caught:
                            snapshot_with_mode(root, mode_only_for="directory", expected_type="directory")
                        self.assertEqual(caught.exception.code, "state-conflict")
                    else:
                        self.assertEqual(
                            snapshot_with_mode(root, mode_only_for="directory", expected_type="directory"),
                            (None, "0750"),
                        )
                self.assertEqual(snapshot(root), before)

    @unittest.skipUnless(os.name == "nt", "requires native Windows tree observation")
    def test_historical_windows_tree_rechecks_earlier_child_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            branch = root / "a-dir"
            branch.mkdir()
            first, second = branch / "a.txt", root / "z.txt"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            before = snapshot(root)
            second_id = second.lstat()
            hash_stream = sbtd_migration_files._hash_stream

            def change_already_read_file(stream):
                checksum = hash_stream(stream)
                if os.path.samestat(second_id, os.fstat(stream.fileno())):
                    first.chmod(stat.S_IREAD)
                return checksum

            self.assertEqual(snapshot_with_mode(root), (before, None))
            try:
                with (
                    mock.patch.object(sbtd_migration_files, "_hash_stream", side_effect=change_already_read_file),
                    self.assertRaises(ContractError) as caught,
                ):
                    snapshot_with_mode(root, expected_type="directory")
                self.assertEqual(caught.exception.code, "state-conflict")
                self.assertFalse(first.lstat().st_mode & stat.S_IWUSR)
                self.assertEqual(snapshot(root), before)
                first.chmod(stat.S_IWRITE)
                with mock.patch.object(sbtd_migration_files, "_hash_stream", side_effect=change_already_read_file):
                    self.assertEqual(snapshot_with_mode(root, expected_type="file"), (None, None))
            finally:
                first.chmod(stat.S_IWRITE)

    def test_conflicting_restore_reports_the_retained_object_without_overwriting(self):
        for directory_target in (False, True):
            with (
                self.subTest(directory_target=directory_target),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory).resolve()
                owned = root / "owned"
                if directory_target:
                    owned.mkdir()
                    target = owned / "original.txt"
                else:
                    target = owned
                target.write_bytes(b"original")
                before = snapshot(owned)
                rename = os.rename

                def competing_writer(
                    source, destination, *args, _rename=rename, _target=target, **kwargs
                ):
                    _rename(source, destination, *args, **kwargs)
                    if Path(source) == _target:
                        Path(destination).write_bytes(b"captured-user-version")
                        _target.write_bytes(b"later-user-version")

                with (
                    mock.patch(
                        "sbtd_migration_files.os.rename", side_effect=competing_writer
                    ),
                    self.assertRaises(RetainedObjectError) as caught,
                ):
                    remove_reference(owned, before, scope=root)

                self.assertEqual(target.read_bytes(), b"later-user-version")
                retained = caught.exception.retained_refs[0]
                retained_path = Path(retained["path"])
                self.assertEqual(retained_path.read_bytes(), b"captured-user-version")
                self.assertEqual(snapshot(retained_path), retained["state"])
                require_private_directory(retained_path.parent)
                self.assertNotIn(str(retained_path), str(caught.exception))

    def test_file_removal_preserves_a_change_after_the_initial_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned.txt"
            target.write_bytes(b"original")
            expected = snapshot(target)
            actual_snapshot = snapshot
            changed = False

            def change_after_observation(path):
                nonlocal changed
                observed = actual_snapshot(path)
                if Path(path) == target and not changed:
                    changed = True
                    target.write_bytes(b"new-user-content")
                return observed

            with (
                mock.patch(
                    "sbtd_migration_files.snapshot",
                    side_effect=change_after_observation,
                ),
                self.assertRaises(ContractError),
            ):
                remove_reference(target, expected, scope=root)

            self.assertTrue(changed)
            self.assertEqual(target.read_bytes(), b"new-user-content")
            self.assertEqual(list(root.iterdir()), [target])

    def test_file_withdrawal_guard_keeps_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.write_bytes(b"original")
            before = snapshot(target)
            identity = target.lstat()
            refusal = ContractError("dependency-changed", "a required resource changed")
            with self.assertRaises(ContractError) as caught:
                remove_reference(target, before, scope=root, before_withdrawal=mock.Mock(side_effect=refusal))
            self.assertIs(caught.exception, refusal)
            self.assertEqual(snapshot(target), before)
            self.assertTrue(os.path.samestat(identity, target.lstat()))
            self.assertEqual(list(root.iterdir()), [target])

    def test_directory_removal_guard_runs_only_before_a_validated_withdrawal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.mkdir()
            child = target / "first"
            child.write_bytes(b"original")
            original = snapshot(target)
            guard = mock.Mock(side_effect=ContractError("guard-blocked", "a dependency remains"))
            with self.assertRaises(ContractError) as changed:
                remove_reference(target, ABSENT, scope=root, before_withdrawal=guard)
            self.assertEqual(changed.exception.code, "state-conflict")
            guard.assert_not_called()
            with self.assertRaises(ContractError) as blocked:
                remove_reference(target, original, scope=root, before_withdrawal=guard)
            self.assertEqual(blocked.exception.code, "guard-blocked")
            guard.assert_called_once_with()
            self.assertEqual(snapshot(target), original)

    def test_directory_removal_keeps_later_user_edit_and_new_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.mkdir()
            first = target / "a.txt"
            later = target / "b.txt"
            first.write_bytes(b"first")
            later.write_bytes(b"second")
            expected = snapshot(target)
            rename = os.rename

            def edit_after_capture(source, destination, *args, **kwargs):
                result = rename(source, destination, *args, **kwargs)
                if Path(source) == first:
                    later.write_bytes(b"user edit")
                    (target / "new.txt").write_bytes(b"user addition")
                return result

            with (
                mock.patch("sbtd_migration_files.os.rename", side_effect=edit_after_capture),
                self.assertRaises(ContractError),
            ):
                remove_reference(target, expected, scope=root)

            self.assertFalse(first.exists())
            self.assertEqual(later.read_bytes(), b"user edit")
            self.assertEqual((target / "new.txt").read_bytes(), b"user addition")

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin extended attributes")
    def test_guarded_directory_removal_preserves_late_native_metadata(self):
        import ctypes

        native = ctypes.CDLL(None, use_errno=True)
        native.fsetxattr.argtypes = [
            ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int,
        ]
        native.fgetxattr.argtypes = native.fsetxattr.argtypes
        native.fgetxattr.restype = ctypes.c_ssize_t
        rename = os.rename
        for location in ("later-file", "private-capture", "nested-directory", "root-directory"):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                target = root / "owned"
                nested = target / "nested"
                nested.mkdir(parents=True)
                first = target / "a.txt"
                later = target / "b.txt"
                first.write_bytes(b"first")
                later.write_bytes(b"second")
                expected, modes, provenance = sbtd_migration_files._snapshot_posix_tree_permissions(target)
                names = {"later-file": later, "private-capture": later, "nested-directory": nested, "root-directory": target}
                protected = names[location]
                value = b"late isolated additional data"
                attr = b"com.apple.ResourceFork" if location in {"later-file", "private-capture"} else b"user.sbtd-test"

                def mutate_after_capture(source, destination):
                    rename(source, destination)
                    if location == "private-capture" and Path(source) == later:
                        current = Path(destination)
                    elif location != "private-capture" and Path(source) == first:
                        current = protected
                    else:
                        return
                    fd = os.open(current, os.O_RDONLY | os.O_NOFOLLOW)
                    try:
                        self.assertEqual(native.fsetxattr(fd, attr, value, len(value), 0, 0), 0)
                    finally:
                        os.close(fd)

                with (
                    mock.patch("sbtd_migration_files.os.rename", side_effect=mutate_after_capture),
                    self.assertRaises(ContractError),
                ):
                    remove_reference(
                        target, expected, scope=root, expected_posix_tree_permissions=modes,
                        expected_posix_tree_provenance=provenance,
                    )
                self.assertFalse(first.exists())
                if protected == later:
                    self.assertEqual(later.read_bytes(), b"second")
                fd = os.open(protected, os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    observed = ctypes.create_string_buffer(len(value))
                    self.assertEqual(native.fgetxattr(fd, attr, observed, len(value), 0, 0), len(value))
                    self.assertEqual(observed.raw, value)
                finally:
                    os.close(fd)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin file identity")
    def test_guarded_directory_removal_preserves_late_byte_identical_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.mkdir()
            first, later = target / "a.txt", target / "b.txt"
            first.write_bytes(b"planned first deletion")
            later.write_bytes(b"same bytes, separate object")
            spare, held = root / "copy", root / "original"
            shutil.copy2(later, spare)
            foreign = spare.stat()
            identities = {}
            expected, modes, provenance = sbtd_migration_files._snapshot_posix_tree_permissions(
                target, member_identities=identities,
            )
            rename = os.rename

            def swap_after_capture(source, destination):
                rename(source, destination)
                if Path(source) == first:
                    rename(later, held)
                    rename(spare, later)

            with mock.patch.object(os, "rename", side_effect=swap_after_capture), self.assertRaises(ContractError):
                remove_reference(
                    target, expected, scope=root, expected_posix_tree_permissions=modes,
                    expected_posix_tree_provenance=provenance, expected_posix_tree_identities=identities,
                )
            self.assertFalse(first.exists())
            self.assertTrue(os.path.samestat(foreign, later.stat()))
            self.assertEqual(later.read_bytes(), held.read_bytes())

    def _remove_with_edit_and_failing_release(self, release_side_effect, inspect=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.mkdir()
            first = target / "a.txt"
            later = target / "b.txt"
            first.write_bytes(b"first")
            later.write_bytes(b"second")
            expected = snapshot(target)
            rename = os.rename
            real_release = sbtd_migration_files._release_removal_holder
            released = []

            def edit_after_capture(source, destination, *args, **kwargs):
                result = rename(source, destination, *args, **kwargs)
                if Path(source) == first:
                    later.write_bytes(b"user edit")
                return result

            def failing_release(holder, identity):
                released.append(holder)
                release_side_effect(holder, identity, real_release)

            with (
                mock.patch("sbtd_migration_files.os.rename", side_effect=edit_after_capture),
                mock.patch(
                    "sbtd_migration_files._release_removal_holder",
                    side_effect=failing_release,
                ),
                self.assertRaises(ContractError) as raised,
            ):
                remove_reference(target, expected, scope=root)

            self.assertEqual(len(released), 1)
            self.assertEqual(later.read_bytes(), b"user edit")
            if inspect is not None:
                inspect(raised.exception, released[0])
            return raised.exception, released[0]

    def test_directory_removal_keeps_holder_refs_and_original_when_release_retains(self):
        def retain_holder(holder, identity, real_release):
            # Unknown content makes the real rmdir-only release fail closed.
            (holder / "unknown").write_bytes(b"foreign")
            real_release(holder, identity)

        def holder_kept(error, holder):
            self.assertTrue((holder / "unknown").exists())

        error, holder = self._remove_with_edit_and_failing_release(
            retain_holder, holder_kept
        )

        self.assertIsInstance(error, RetainedObjectError)
        self.assertIn(str(holder), [ref["path"] for ref in error.retained_refs])
        self.assertIsInstance(error.__cause__, ContractError)
        self.assertNotIsInstance(error.__cause__, RetainedObjectError)
        self.assertTrue(
            any("original error" in note for note in getattr(error, "__notes__", []))
        )

    def test_directory_removal_keeps_original_error_when_release_fails_otherwise(self):
        def fail(holder, identity, real_release):
            raise RuntimeError("release failed")

        error, _ = self._remove_with_edit_and_failing_release(fail)

        self.assertNotIsInstance(error, RetainedObjectError)
        self.assertTrue(
            any("release also failed" in note for note in getattr(error, "__notes__", []))
        )

    def test_directory_removal_preserves_replaced_capture_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.mkdir()
            first = target / "a.txt"
            later = target / "b.txt"
            first.write_bytes(b"first")
            later.write_bytes(b"second")
            expected = snapshot(target)
            unlink = Path.unlink
            saved_holder = root / "captured-holder"
            replaced = []

            def replace_after_first_unlink(path, *args, **kwargs):
                result = unlink(path, *args, **kwargs)
                if path.name == "original" and not replaced:
                    holder = path.parent
                    holder.rename(saved_holder)
                    holder.mkdir(mode=0o700)
                    (holder / "user.txt").write_bytes(b"unrelated holder content")
                    replaced.append(holder)
                return result

            with (
                mock.patch("sbtd_migration_files.Path.unlink", new=replace_after_first_unlink),
                self.assertRaises(ContractError),
            ):
                remove_reference(target, expected, scope=root)

            self.assertEqual(later.read_bytes(), b"second")
            self.assertEqual((replaced[0] / "user.txt").read_bytes(), b"unrelated holder content")

    def test_directory_removal_stops_when_holder_gains_unknown_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.mkdir()
            (target / "a.txt").write_bytes(b"first")
            later = target / "b.txt"
            later.write_bytes(b"second")
            expected = snapshot(target)
            unlink = Path.unlink
            planted = []

            def plant_after_capture(path, *args, **kwargs):
                result = unlink(path, *args, **kwargs)
                if path.name == "original" and not planted:
                    foreign = path.parent / "user.txt"
                    foreign.write_bytes(b"user addition")
                    planted.append(foreign)
                return result

            with (
                mock.patch("sbtd_migration_files.Path.unlink", new=plant_after_capture),
                self.assertRaises(RetainedObjectError) as caught,
            ):
                remove_reference(target, expected, scope=root)

            self.assertEqual(later.read_bytes(), b"second")
            self.assertEqual(planted[0].read_bytes(), b"user addition")
            self.assertEqual(caught.exception.retained_refs[0]["path"], str(planted[0].parent))

    @unittest.skipUnless(os.name == "posix", "POSIX permission drift fixture")
    def test_directory_removal_rechecks_holder_permissions_before_next_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.mkdir()
            first = target / "a.txt"
            later = target / "b.txt"
            first.write_bytes(b"first")
            later.write_bytes(b"second")
            expected = snapshot(target)
            unlink = Path.unlink
            changed = []

            def widen_after_capture(path, *args, **kwargs):
                result = unlink(path, *args, **kwargs)
                if path.name == "original" and not changed:
                    path.parent.chmod(0o755)
                    changed.append(path.parent)
                return result

            with (
                mock.patch("sbtd_migration_files.Path.unlink", new=widen_after_capture),
                self.assertRaises(ContractError),
            ):
                remove_reference(target, expected, scope=root)

            self.assertEqual(later.read_bytes(), b"second")
            self.assertFalse(first.exists())

    def test_directory_removal_reports_disappearing_holder_without_deleting_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "owned"
            target.mkdir()
            original = target / "a.txt"
            original.write_bytes(b"original")
            expected = snapshot(target)
            private_sibling = sbtd_migration_files._private_sibling

            def disappear_after_creation(parent, prefix):
                holder = private_sibling(parent, prefix)
                holder.rmdir()
                return holder

            with (
                mock.patch("sbtd_migration_files._private_sibling",
                           side_effect=disappear_after_creation),
                self.assertRaises(ContractError),
            ):
                remove_reference(target, expected, scope=root)

            self.assertEqual(original.read_bytes(), b"original")

    def test_backup_does_not_follow_a_symbolic_link_in_a_source_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            external = root / "external"
            external.mkdir()
            (external / "private.txt").write_bytes(b"synthetic-private")
            (project / "alias").symlink_to(external, target_is_directory=True)
            vault = root / "vault"
            vault.mkdir(mode=0o700)
            reference = {
                "path": str(project / "alias/private.txt"),
                "state": file_state(b"synthetic-private"),
            }

            with self.assertRaises(ContractError):
                backup_reference(reference, vault / "copied.txt", private_root=vault)

            self.assertFalse((vault / "copied.txt").exists())
            self.assertEqual(
                (external / "private.txt").read_bytes(), b"synthetic-private"
            )

    def test_directory_swap_preserves_changes_to_the_set_aside_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            target = project / "owned"
            target.mkdir()
            (target / "original.txt").write_bytes(b"original")
            candidate = root / "candidate"
            candidate.mkdir()
            (candidate / "new.txt").write_bytes(b"new")
            vault = root / "vault"
            vault.mkdir(mode=0o700)
            before = snapshot(target)
            backup = backup_reference(
                {"path": str(target), "state": before},
                vault / "original",
                private_root=vault,
            )
            reference = {"path": str(candidate), "state": snapshot(candidate)}
            rename = sbtd_migration_files.rename_directory_exclusive
            retired_paths = []

            def change_after_move(source, destination, *args, **kwargs):
                rename(source, destination, *args, **kwargs)
                destination = Path(destination)
                if Path(source) == target and destination.name.startswith(
                    ".sbtd-migration-retired-"
                ):
                    retired_paths.append(destination)
                    (destination / "user-added.txt").write_bytes(b"new-user-content")

            with (
                mock.patch(
                    "sbtd_migration_files.rename_directory_exclusive", side_effect=change_after_move
                ),
                self.assertRaises(ContractError),
            ):
                install_reference(
                    reference, target, before, scope=project, backup_ref=backup
                )

            self.assertTrue(retired_paths)
            preserved = [path / "user-added.txt" for path in [target, *retired_paths]]
            self.assertTrue(
                any(
                    path.is_file() and path.read_bytes() == b"new-user-content"
                    for path in preserved
                )
            )
            self.assertEqual(
                (vault / "original/original.txt").read_bytes(), b"original"
            )

    def test_directory_state_uses_the_published_flat_wire_vector(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "a").mkdir()
            (root / "a/x").write_bytes(b"x")
            (root / "a.child").write_bytes(b"flat")
            (root / "z").mkdir()

            state, entries = directory_snapshot(root)

            self.assertEqual(
                state,
                {
                    "type": "directory",
                    "checksum": "f62ac98e6a08aba8454796e1cf6bb706b2f653c32e839d9195ac26b7bc34798d",
                },
            )
            self.assertEqual(
                entries,
                [
                    {"path": "a", "type": "directory", "checksum": None},
                    {
                        "path": "a.child",
                        "type": "file",
                        "checksum": "5dc27af287fa554aa10fec9de8d724a7964572f1ffd24c2b00e1a3a860ce7679",
                    },
                    {
                        "path": "a/x",
                        "type": "file",
                        "checksum": "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881",
                    },
                    {"path": "z", "type": "directory", "checksum": None},
                ],
            )

    def test_original_tree_is_complete_and_conflicting_backup_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            source.mkdir()
            (source / "empty").mkdir()
            (source / "payload.bin").write_bytes(b"\x00fixture-private\xff")
            vault = root / "vault"
            vault.mkdir(mode=0o700)
            reference = {"path": str(source), "state": snapshot(source)}
            destination = vault / "original"

            saved = backup_reference(reference, destination, private_root=vault)

            self.assertEqual(
                (destination / "payload.bin").read_bytes(), b"\x00fixture-private\xff"
            )
            self.assertTrue((destination / "empty").is_dir())
            self.assertEqual(
                (source / "payload.bin").read_bytes(), b"\x00fixture-private\xff"
            )
            self.assertEqual(saved["state"], snapshot(destination))
            (destination / "payload.bin").write_bytes(b"user-owned-change")
            with self.assertRaises(ContractError):
                backup_reference(reference, destination, private_root=vault)
            self.assertEqual(
                (destination / "payload.bin").read_bytes(), b"user-owned-change"
            )

    def test_backup_rejects_changed_source_and_leaves_no_partial_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            source.mkdir()
            (source / "data.bin").write_bytes(b"approved-bytes")
            vault = root / "vault"
            vault.mkdir(mode=0o700)
            reference = {"path": str(source), "state": snapshot(source)}
            (source / "data.bin").write_bytes(b"changed-after-approval")

            with self.assertRaises(ContractError):
                backup_reference(reference, vault / "original", private_root=vault)

            self.assertFalse((vault / "original").exists())
            self.assertEqual(
                (source / "data.bin").read_bytes(), b"changed-after-approval"
            )

    def test_backup_reuses_only_the_same_complete_original_and_keeps_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            source.mkdir()
            payload = source / "payload.bin"
            payload.write_bytes(b"private-binary\x00\xff")
            moment = 1_700_000_000_000_000_000
            os.utime(payload, ns=(moment, moment))
            if os.name == "posix":
                os.chmod(payload, 0o640)
            vault = root / "vault"
            vault.mkdir(mode=0o700)
            reference = {"path": str(source), "state": snapshot(source)}
            destination = vault / "original"

            first = backup_reference(reference, destination, private_root=vault)
            second = backup_reference(reference, destination, private_root=vault)

            self.assertEqual(first, second)
            self.assertEqual(
                (destination / "payload.bin").read_bytes(), b"private-binary\x00\xff"
            )
            self.assertEqual((destination / "payload.bin").stat().st_mtime_ns, moment)
            if os.name == "posix":
                self.assertEqual(
                    stat.S_IMODE((destination / "payload.bin").stat().st_mode), 0o640
                )

    def test_backup_refuses_conflicting_preexisting_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_bytes(b"approved-original")
            vault = root / "vault"
            vault.mkdir(mode=0o700)
            destination = vault / "original.txt"
            destination.write_bytes(b"foreign-content")
            reference = {"path": str(source), "state": snapshot(source)}

            with self.assertRaises(ContractError):
                backup_reference(reference, destination, private_root=vault)

            self.assertEqual(destination.read_bytes(), b"foreign-content")
            self.assertEqual(source.read_bytes(), b"approved-original")

    def test_snapshot_separates_absence_from_links_and_special_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.assertEqual(snapshot(root / "missing"), ABSENT)

            (root / "secret.txt").write_bytes(b"secret")
            link = root / "link"
            link.symlink_to(root / "secret.txt")
            with self.assertRaises(ContractError):
                snapshot(link)
            broken = root / "broken"
            broken.symlink_to(root / "missing-target")
            with self.assertRaises(ContractError):
                snapshot(broken)
            with self.assertRaises(ContractError):
                snapshot(root)
            if hasattr(os, "mkfifo"):
                special_root = root / "special"
                special_root.mkdir()
                os.mkfifo(special_root / "pipe")
                with self.assertRaises(ContractError):
                    snapshot(special_root)

    def test_directory_snapshot_returns_complete_entries_with_root_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tree = root / "legacy"
            (tree / "tasks" / "done").mkdir(parents=True)
            (tree / "tasks" / "done" / "a.json").write_bytes(b"{}")
            (tree / "empty").mkdir()

            state, entries = directory_snapshot(tree)

            self.assertEqual(state, snapshot(tree))
            by_path = {entry["path"]: entry for entry in entries}
            self.assertEqual(
                set(by_path), {"tasks", "tasks/done", "tasks/done/a.json", "empty"}
            )
            for entry in entries:
                self.assertEqual(set(entry), {"path", "type", "checksum"})
            self.assertEqual(
                by_path["empty"],
                {"path": "empty", "type": "directory", "checksum": None},
            )
            self.assertIsNone(by_path["tasks"]["checksum"])
            self.assertEqual(
                by_path["tasks/done/a.json"],
                file_state(b"{}") | {"path": "tasks/done/a.json"},
            )
            paths = [entry["path"] for entry in entries]
            self.assertLess(paths.index("tasks"), paths.index("tasks/done"))
            self.assertLess(paths.index("tasks/done"), paths.index("tasks/done/a.json"))

            absent_state, absent_entries = directory_snapshot(root / "missing")
            self.assertEqual(absent_state, ABSENT)
            self.assertEqual(absent_entries, [])

            (tree / "link").symlink_to(tree / "empty")
            with self.assertRaises(ContractError):
                directory_snapshot(tree)

    def test_reparse_directory_is_rejected_by_snapshot_and_copy_walks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tree = root / "legacy"
            tree.mkdir()
            reparse_directory = type(
                "ReparseDirectory",
                (),
                {
                    "name": "junction",
                    "path": str(tree / "junction"),
                    "stat": lambda self, follow_symlinks: type(
                        "Info",
                        (),
                        {
                            "st_mode": stat.S_IFDIR,
                            "st_file_attributes": getattr(
                                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
                            ),
                        },
                    )(),
                },
            )()
            with mock.patch(
                "sbtd_migration_files._list_children", return_value=[reparse_directory]
            ):
                with self.assertRaises(ContractError):
                    directory_snapshot(tree)
                with self.assertRaises(ContractError):
                    sbtd_migration_files._tree_entries(tree)

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics")
    def test_windows_junction_is_rejected_before_snapshot_or_copy_reads_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, outside = root / "source", root / "outside"
            source.mkdir()
            outside.mkdir()
            (outside / "private.txt").write_bytes(b"outside tree")
            junction = source / "junction"
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                check=True,
                capture_output=True,
            )
            try:
                with mock.patch(
                    "sbtd_migration_files._hash_file",
                    side_effect=AssertionError("junction target must not be read"),
                ):
                    with self.assertRaises(ContractError):
                        snapshot(source)
                    with self.assertRaises(ContractError):
                        sbtd_migration_files._tree_entries(source)
            finally:
                junction.rmdir()
            self.assertEqual((outside / "private.txt").read_bytes(), b"outside tree")

    def test_write_file_commits_only_against_the_expected_before_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope = root / "project"
            scope.mkdir()
            target = scope / "config.json"

            write_file(target, b"v1", ABSENT, scope=scope)
            self.assertEqual(target.read_bytes(), b"v1")
            self.assertEqual(read_file(target, file_state(b"v1")), b"v1")

            with self.assertRaises(ContractError):
                write_file(target, b"v2", ABSENT, scope=scope)
            self.assertEqual(target.read_bytes(), b"v1")

            target.write_bytes(b"user-edit")
            with self.assertRaises(ContractError):
                write_file(target, b"v2", file_state(b"v1"), scope=scope)
            self.assertEqual(target.read_bytes(), b"user-edit")

            write_file(target, b"v2", file_state(b"user-edit"), scope=scope)
            self.assertEqual(target.read_bytes(), b"v2")

            with self.assertRaises(ContractError):
                read_file(target, file_state(b"user-edit"))

    def test_write_file_refuses_paths_outside_the_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope = root / "project"
            scope.mkdir()

            with self.assertRaises(ContractError):
                write_file(root / "elsewhere.txt", b"x", ABSENT, scope=scope)
            with self.assertRaises(ContractError):
                write_file(scope / ".." / "escape.txt", b"x", ABSENT, scope=scope)

            self.assertFalse((root / "elsewhere.txt").exists())
            self.assertFalse((root / "escape.txt").exists())

    def test_save_document_is_canonical_atomic_and_immutable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            vault = root / "vault"
            vault.mkdir(mode=0o700)
            document = {"z": [1, 2], "a": {"b": True}}
            receipt = vault / "receipt.json"

            saved = save_document(receipt, document, private_root=vault)

            raw = receipt.read_bytes()
            self.assertEqual(raw, canonical_json_bytes(document))
            self.assertEqual(
                saved,
                {
                    "path": str(receipt),
                    "state": {
                        "type": "file",
                        "checksum": hashlib.sha256(raw).hexdigest(),
                    },
                },
            )

            with self.assertRaises(ContractError):
                save_document(receipt, {"other": True}, private_root=vault)
            self.assertEqual(receipt.read_bytes(), raw)

            with self.assertRaises(ContractError):
                save_document(root / "outside.json", document, private_root=vault)
            self.assertFalse((root / "outside.json").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX privacy semantics")
    def test_private_directory_gateway_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()

            open_dir = root / "open"
            open_dir.mkdir(mode=0o755)
            with self.assertRaises(ContractError):
                require_private_directory(open_dir)

            made = require_private_directory(root / "made", create=True)
            self.assertEqual(stat.S_IMODE(made.stat().st_mode), 0o700)
            require_private_directory(made)

            plain = root / "plain.txt"
            plain.write_bytes(b"x")
            with self.assertRaises(ContractError):
                require_private_directory(plain)

            link = root / "vault-link"
            link.symlink_to(made)
            with self.assertRaises(ContractError):
                require_private_directory(link)

            source = root / "source.txt"
            source.write_bytes(b"private")
            reference = {"path": str(source), "state": snapshot(source)}
            with self.assertRaises(ContractError):
                backup_reference(reference, open_dir / "backup", private_root=open_dir)

    def test_install_reference_places_files_and_directories_honestly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            candidate = root / "candidate"
            (candidate / "empty").mkdir(parents=True)
            (candidate / "SKILL.md").write_bytes(b"# skill\n")
            scope = root / "project"
            scope.mkdir()

            directory_ref = {"path": str(candidate), "state": snapshot(candidate)}
            target = scope / "skill"
            install_reference(directory_ref, target, ABSENT, scope=scope)
            self.assertTrue((target / "empty").is_dir())
            self.assertEqual((target / "SKILL.md").read_bytes(), b"# skill\n")
            self.assertEqual(snapshot(target), directory_ref["state"])

            install_reference(directory_ref, target, snapshot(target), scope=scope)

            (target / "notes.txt").write_bytes(b"user-notes")
            drifted = snapshot(target)
            with self.assertRaises(ContractError):
                install_reference(directory_ref, target, drifted, scope=scope)
            self.assertEqual((target / "notes.txt").read_bytes(), b"user-notes")
            self.assertEqual((target / "SKILL.md").read_bytes(), b"# skill\n")

            file_ref = {
                "path": str(candidate / "SKILL.md"),
                "state": snapshot(candidate / "SKILL.md"),
            }
            document = scope / "DOC.md"
            install_reference(file_ref, document, ABSENT, scope=scope)
            self.assertEqual(document.read_bytes(), b"# skill\n")

            with self.assertRaises(ContractError):
                install_reference(file_ref, document, ABSENT, scope=scope)
            self.assertEqual(document.read_bytes(), b"# skill\n")

            changed_ref = {"path": str(candidate), "state": snapshot(candidate)}
            (candidate / "SKILL.md").write_bytes(b"# changed\n")
            with self.assertRaises(ContractError):
                install_reference(changed_ref, scope / "other", ABSENT, scope=scope)
            self.assertFalse((scope / "other").exists())

    def test_install_reference_replaces_a_directory_only_behind_a_verified_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            candidate = root / "candidate"
            candidate.mkdir()
            (candidate / "new.txt").write_bytes(b"new")
            source_ref = {"path": str(candidate), "state": snapshot(candidate)}
            scope = root / "project"
            scope.mkdir()
            target = scope / "skill"
            target.mkdir()
            (target / "old.txt").write_bytes(b"old")
            before = snapshot(target)
            vault = root / "vault"
            vault.mkdir(mode=0o700)
            backup = backup_reference(
                {"path": str(target), "state": before},
                vault / "original",
                private_root=vault,
            )

            with self.assertRaises(ContractError):
                install_reference(source_ref, target, before, scope=scope)
            self.assertEqual((target / "old.txt").read_bytes(), b"old")

            with self.assertRaises(ContractError):
                install_reference(
                    source_ref,
                    target,
                    before,
                    scope=scope,
                    backup_ref={
                        "path": str(vault / "original"),
                        "state": source_ref["state"],
                    },
                )
            self.assertEqual((target / "old.txt").read_bytes(), b"old")

            tampered = backup_reference(
                {"path": str(target), "state": before},
                vault / "second",
                private_root=vault,
            )
            (vault / "second" / "old.txt").write_bytes(b"tampered")
            with self.assertRaises(ContractError):
                install_reference(
                    source_ref, target, before, scope=scope, backup_ref=tampered
                )
            self.assertEqual((target / "old.txt").read_bytes(), b"old")

            if os.name == "posix":
                loose = root / "loose"
                loose.mkdir(mode=0o755)
                shutil.copytree(vault / "original", loose / "copy")
                with self.assertRaises(ContractError):
                    install_reference(
                        source_ref,
                        target,
                        before,
                        scope=scope,
                        backup_ref={"path": str(loose / "copy"), "state": before},
                    )
                self.assertEqual((target / "old.txt").read_bytes(), b"old")

            install_reference(
                source_ref, target, before, scope=scope, backup_ref=backup
            )

            self.assertEqual((target / "new.txt").read_bytes(), b"new")
            self.assertFalse((target / "old.txt").exists())
            self.assertEqual(snapshot(target), source_ref["state"])
            self.assertEqual((vault / "original" / "old.txt").read_bytes(), b"old")
            leftovers = [
                entry.name for entry in scope.iterdir() if entry.name != "skill"
            ]
            self.assertEqual(leftovers, [])

    @unittest.skipUnless(os.name == "nt", "Windows ACL privacy semantics")
    def test_windows_private_directory_acl_gateway(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            made = require_private_directory(root / "made", create=True)
            self.assertTrue(made.is_dir())
            require_private_directory(made)

            source = root / "source.txt"
            source.write_bytes(b"private")
            reference = {"path": str(source), "state": snapshot(source)}
            saved = backup_reference(reference, made / "backup.txt", private_root=made)
            self.assertEqual((made / "backup.txt").read_bytes(), b"private")
            self.assertEqual(saved["state"], snapshot(made / "backup.txt"))

            # Existing scopes are inspection-only, even when create=True.
            _powershell(
                _POWERSHELL_ADD_RULE,
                made,
                SBTD_SID="S-1-1-0",
                SBTD_RIGHTS="ReadAndExecute",
                SBTD_TYPE="Allow",
            )
            with self.assertRaises(ContractError) as rejected:
                require_private_directory(made, create=True)
            self.assertEqual(rejected.exception.code, "privacy-unproven")
            self.assertFalse(sbtd_migration_files._windows_acl_proven(made))
            self.assertEqual((made / "backup.txt").read_bytes(), b"private")

    @unittest.skipUnless(os.name == "nt", "Windows ACL privacy semantics")
    def test_windows_native_acl_proof_matches_the_powershell_oracle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with mock.patch(
                "subprocess.Popen",
                side_effect=AssertionError("ACL proof must not start a process"),
            ):
                made = require_private_directory(root / "made", create=True)
                require_private_directory(made)
                staging = sbtd_migration_files._private_sibling(root, ".sbtd-stage-")
            cases: dict[str, tuple[Path, bool | None]] = {
                "created": (made, True),
                "staging": (staging, True),
            }

            oracle_made = root / "oracle-made"
            oracle_made.mkdir()
            _powershell(_POWERSHELL_PRIVATIZE, oracle_made)
            cases["oracle-made"] = (oracle_made, True)

            for name, sid, rights, kind, expected in (
                ("everyone", "S-1-1-0", "ReadAndExecute", "Allow", False),
                ("users", "S-1-5-32-545", "Read", "Allow", False),
                ("deny-me", "me", "WriteExtendedAttributes", "Deny", False),
                ("system", "S-1-5-18", "FullControl", "Allow", True),
                ("administrators", "S-1-5-32-544", "FullControl", "Allow", True),
            ):
                target = require_private_directory(root / name, create=True)
                _powershell(
                    _POWERSHELL_ADD_RULE,
                    target,
                    SBTD_SID=sid,
                    SBTD_RIGHTS=rights,
                    SBTD_TYPE=kind,
                )
                cases[name] = (target, expected)

            inherited = require_private_directory(root / "inherited", create=True)
            _powershell(_POWERSHELL_INHERIT, inherited)
            cases["inherited"] = (inherited, None)
            plain = root / "plain"
            plain.mkdir()
            cases["plain-mkdir"] = (plain, None)
            foreign = require_private_directory(root / "foreign-owner", create=True)
            _powershell(_POWERSHELL_SET_OWNER, foreign)
            cases["foreign-owner"] = (foreign, False)

            for name, (path, expected) in cases.items():
                with self.subTest(name):
                    native = sbtd_migration_files._windows_acl_proven(path)
                    self.assertEqual(native, _powershell_acl_proven(path))
                    if expected is not None:
                        self.assertEqual(native, expected)

            junction = root / "junction"
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(made)],
                check=True,
                capture_output=True,
            )
            try:
                self.assertFalse(sbtd_migration_files._windows_acl_proven(junction))
                with self.assertRaises(ContractError):
                    require_private_directory(junction)
            finally:
                junction.rmdir()
            self.assertTrue(sbtd_migration_files._windows_acl_proven(made))

    @unittest.skipUnless(os.name == "nt", "Windows ACL privacy semantics")
    def test_windows_native_acl_distinguishes_empty_null_and_unreadable_dacls(self):
        import ctypes

        with tempfile.TemporaryDirectory() as directory:
            target = require_private_directory(Path(directory).resolve() / "private", create=True)
            api = sbtd_migration_files._win32()
            with sbtd_migration_files._win32_directory(
                target,
                sbtd_migration_files._READ_CONTROL | sbtd_migration_files._WRITE_DAC,
            ) as handle:
                # Retain WRITE_DAC on this original handle for reliable restoration
                # even while the directory's DACL is deny-all.
                owner = ctypes.c_void_p()
                original = ctypes.c_void_p()
                descriptor = ctypes.c_void_p()
                self.assertEqual(api.GetSecurityInfo(
                    handle, 1, 5, ctypes.byref(owner), None,
                    ctypes.byref(original), None, ctypes.byref(descriptor),
                ), 0)
                try:
                    empty = ctypes.create_string_buffer(8)
                    self.assertTrue(api.InitializeAcl(empty, len(empty), 2))
                    self.assertEqual(api.SetSecurityInfo(
                        handle, 1, 0x80000004, None, None, empty, None
                    ), 0)
                    self.assertTrue(sbtd_migration_files._windows_acl_proven(target))
                    self.assertTrue(_powershell_acl_proven(target))

                    self.assertEqual(api.SetSecurityInfo(
                        handle, 1, 0x80000004, None, None, None, None
                    ), 0)
                    self.assertFalse(sbtd_migration_files._windows_acl_proven(target))
                    with self.assertRaises(ContractError) as rejected:
                        require_private_directory(target)
                    self.assertEqual(rejected.exception.code, "privacy-unproven")
                finally:
                    try:
                        self.assertEqual(api.SetSecurityInfo(
                            handle, 1, 0x80000004, None, None, original, None
                        ), 0)
                    finally:
                        api.LocalFree(descriptor)

            self.assertTrue(sbtd_migration_files._windows_acl_proven(target))
            with mock.patch.object(api, "GetSecurityInfo", return_value=5):
                with self.assertRaises(ContractError) as rejected:
                    require_private_directory(target)
                self.assertEqual(rejected.exception.code, "privacy-unproven")


# The PowerShell ACL proof the runtime used before its in-process rewrite,
# kept as an independent oracle for the native implementation.
_POWERSHELL_ACL_CHECK = """
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_PRIVATE_PATH
$acl = Get-Acl -LiteralPath $path
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$trusted = @($me, 'S-1-5-18', 'S-1-5-32-544')
$ownerSid = ''
try { $ownerSid = ([System.Security.Principal.SecurityIdentifier]$acl.Owner).Value } catch {
  try { $ownerSid = ([System.Security.Principal.NTAccount]$acl.Owner).Translate([System.Security.Principal.SecurityIdentifier]).Value } catch { $ownerSid = '' }
}
$ok = ($ownerSid -eq $me)
foreach ($ace in $acl.Access) {
  try { $sid = $ace.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value } catch { $ok = $false; continue }
  if ($ace.AccessControlType.ToString() -ne 'Allow') { $ok = $false }
  if (-not $trusted.Contains($sid)) { $ok = $false }
}
[Console]::Out.Write((@{ ok = $ok } | ConvertTo-Json -Compress))
"""

_POWERSHELL_PRIVATIZE = """
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_PRIVATE_PATH
$acl = New-Object System.Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$acl.SetOwner($me)
$rule = New-Object System.Security.AccessControl.FileSystemAccessRule($me, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
$acl.SetAccessRule($rule)
Set-Acl -LiteralPath $path -AclObject $acl
[Console]::Out.Write('ok')
"""

_POWERSHELL_ADD_RULE = """
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_PRIVATE_PATH
$acl = Get-Acl -LiteralPath $path
if ($env:SBTD_SID -eq 'me') { $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User }
else { $sid = New-Object System.Security.Principal.SecurityIdentifier($env:SBTD_SID) }
$rule = New-Object System.Security.AccessControl.FileSystemAccessRule($sid, $env:SBTD_RIGHTS, 'ContainerInherit,ObjectInherit', 'None', $env:SBTD_TYPE)
$acl.AddAccessRule($rule)
Set-Acl -LiteralPath $path -AclObject $acl
[Console]::Out.Write('ok')
"""

_POWERSHELL_INHERIT = """
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_PRIVATE_PATH
$acl = Get-Acl -LiteralPath $path
$acl.SetAccessRuleProtection($false, $true)
Set-Acl -LiteralPath $path -AclObject $acl
[Console]::Out.Write('ok')
"""

_POWERSHELL_SET_OWNER = """
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_PRIVATE_PATH
$acl = Get-Acl -LiteralPath $path
$acl.SetOwner((New-Object System.Security.Principal.SecurityIdentifier('S-1-5-32-544')))
Set-Acl -LiteralPath $path -AclObject $acl
[Console]::Out.Write('ok')
"""


def _powershell(script: str, path: Path, *, check: bool = True, **env: str) -> str:
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "SBTD_PRIVATE_PATH": str(path), **env},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if check and (completed.returncode != 0 or completed.stdout.strip() != "ok"):
        raise AssertionError(f"PowerShell fixture failed: {completed.stderr.strip()}")
    return completed.stdout.strip() if completed.returncode == 0 else ""


def _powershell_acl_proven(path: Path) -> bool:
    output = _powershell(_POWERSHELL_ACL_CHECK, path, check=False)
    try:
        result = json.loads(output)
    except ValueError:
        return False
    return isinstance(result, dict) and result.get("ok") is True


class WindowsRetirementDigestTests(unittest.TestCase):
    def test_semantic_digest_binds_order_flags_and_protection_not_offsets_or_slack(self):
        from sbtd_retirement_permissions import _pack_file_permissions

        sid = bytes.fromhex("010100000000000512000000")
        allow = struct.pack("<BBHI", 0, 0, 20, 0x1F01FF) + sid
        deny = struct.pack("<BBHI", 1, 0, 20, 0x10) + sid

        def evidence(first, second, *, control=0x9404, gap=b"", slack=b"", attributes=0x20):
            acl = struct.pack("<BBHHH", 2, 0, 48 + len(slack), 2, 0) + first + second + slack
            return _pack_file_permissions(attributes, (
                struct.pack("<BBHIIII", 1, 0, control, 20, 32, 0, 44 + len(gap))
                + sid + sid + gap + acl
            ))

        baseline = windows_permissions_digest(evidence(allow, deny))
        self.assertEqual(baseline, windows_permissions_digest(evidence(allow, deny, gap=b"\0" * 4, slack=b"\0" * 4)))
        self.assertNotEqual(baseline, windows_permissions_digest(evidence(deny, allow)))
        self.assertNotEqual(baseline, windows_permissions_digest(evidence(allow, deny, control=0x8404)))
        self.assertNotEqual(baseline, windows_permissions_digest(evidence(allow, deny, attributes=0x22)))
        inherited = allow[:1] + b"\x10" + allow[2:]
        self.assertNotEqual(baseline, windows_permissions_digest(evidence(inherited, deny)))
        with self.assertRaisesRegex(ContractError, "absent DACL"):
            raw = struct.pack("<BBHIIII", 1, 0, 0x8000, 0, 0, 0, 0)
            windows_permissions_digest(_pack_file_permissions(0x20, raw))


def _approved_windows_file(path: Path, raw: bytes) -> dict:
    return {
        "expected_windows_digest": windows_permissions_digest(raw),
        "expected_windows_identity": windows_file_identity(path),
        "expected_windows_mode": stat.S_IMODE(path.lstat().st_mode),
    }


def _set_test_windows_attributes(path: Path, attributes: int) -> None:
    import ctypes
    from ctypes import wintypes

    setter = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    setter.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
    setter.restype = wintypes.BOOL
    if not setter(str(path), attributes):
        raise ctypes.WinError()


def _set_test_windows_ea(handle):
    import ctypes
    from ctypes import wintypes

    name, value = b"SBTD.TEST", b"retained"
    entry = struct.pack("<IBBH", 0, 0, len(name), len(value)) + name + b"\0" + value
    set_ea = ctypes.WinDLL("ntdll").NtSetEaFile
    set_ea.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, wintypes.ULONG]
    set_ea.restype = wintypes.LONG
    status = (ctypes.c_size_t * 2)()
    return set_ea(handle, status, entry, len(entry))


@unittest.skipUnless(os.name == "nt", "requires native Windows file security")
class WindowsRetirementPermissionTests(unittest.TestCase):
    def test_native_attribute_only_drift_blocks_before_withdrawal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            target.write_bytes(b"original")
            before = snapshot(target)
            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            original = target.lstat().st_file_attributes
            hidden = (original & ~stat.FILE_ATTRIBUTE_NORMAL) | stat.FILE_ATTRIBUTE_HIDDEN

            with self.assertRaises(ContractError) as changed:
                write_file(
                    target, b"new", before, scope=root, windows_permissions=raw,
                    windows_mode=approved["expected_windows_mode"], **approved,
                    before_publish=lambda: _set_test_windows_attributes(target, hidden),
                )
            self.assertEqual(changed.exception.code, "state-conflict")
            self.assertEqual(target.lstat().st_file_attributes, hidden)
            self.assertEqual(stat.S_IMODE(target.lstat().st_mode), approved["expected_windows_mode"])
            self.assertNotEqual(windows_permissions_digest(capture_windows_permissions(target)),
                                approved["expected_windows_digest"])
            with self.assertRaises(ContractError) as refused:
                remove_reference(target, before, scope=root, **approved)
            self.assertEqual(refused.exception.code, "state-conflict")
            self.assertEqual(snapshot(target), before)
            self.assertEqual(windows_file_identity(target), approved["expected_windows_identity"])
            self.assertEqual(list(root.iterdir()), [target])

    def test_unbound_or_unsupported_native_file_attributes_block_replay(self):
        import sbtd_retirement_permissions as permissions

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            target.write_bytes(b"original")
            before = snapshot(target)
            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            with permissions._file(target) as (handle, _):
                legacy_acl = permissions._read_handle(handle)
            with self.assertRaisesRegex(ContractError, "does not bind native file attributes"):
                write_file(root / "absent", b"unproven", ABSENT, scope=root, windows_permissions=legacy_acl,
                           windows_mode=approved["expected_windows_mode"])
            original = target.lstat().st_file_attributes
            temporary = (original & ~stat.FILE_ATTRIBUTE_NORMAL) | stat.FILE_ATTRIBUTE_TEMPORARY
            try:
                _set_test_windows_attributes(target, temporary)
                self.assertEqual(target.lstat().st_file_attributes, temporary)
                with self.assertRaisesRegex(ContractError, "unsupported Windows file attributes") as refused:
                    remove_reference(target, before, scope=root, **approved)
                self.assertEqual(refused.exception.code, "permissions-unproven")
                self.assertEqual(target.lstat().st_file_attributes, temporary)
                self.assertEqual(snapshot(target), before)
                self.assertEqual(windows_file_identity(target), approved["expected_windows_identity"])
                self.assertEqual(list(root.iterdir()), [target])
            finally:
                _set_test_windows_attributes(target, original)

    def test_exclusive_republication_is_required_before_live_withdrawal(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = retirement_fixture_root(directory)
            target = parent / "selected.txt"
            target.write_bytes(b"original")
            _powershell(_SET_RETIREMENT_DACL, target)
            raw = capture_windows_permissions(target)
            before = snapshot(target)
            approved = _approved_windows_file(target, raw)

            preflight_windows_permissions(target, raw)
            self.assertEqual(list(parent.iterdir()), [target])
            # Deny FILE_ADD_FILE only on this parent. Staging a subdirectory
            # and writing its contents must still work.
            _powershell("""
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_PRIVATE_PATH
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl = Get-Acl -LiteralPath $path
$acl.SetSecurityDescriptorSddlForm("D:P(D;;0x2;;;$me)(A;OICI;FA;;;$me)", 'Access')
Set-Acl -LiteralPath $path -AclObject $acl
[Console]::Out.Write('ok')
""", parent)
            probe = require_private_directory(parent / "private", create=True)
            (probe / "file").write_bytes(b"safe")
            with self.assertRaises(PermissionError):
                (parent / "denied").touch()

            for action in (
                lambda: preflight_windows_permissions(target, raw),
                lambda: remove_reference(target, before, scope=parent, **approved),
                lambda: write_file(
                    target, b"changed", before, scope=parent,
                    windows_permissions=raw, windows_mode=approved["expected_windows_mode"], **approved,
                ),
            ):
                with self.assertRaises(ContractError) as caught:
                    action()
                self.assertEqual(caught.exception.code, "permissions-unproven")
                self.assertEqual(snapshot(target), before)
                self.assertEqual(_approved_windows_file(target, capture_windows_permissions(target)), approved)
                self.assertEqual(set(parent.iterdir()), {target, probe})

    def test_failed_probe_cleanup_reports_its_actual_name(self):
        import sbtd_retirement_permissions as permissions

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            target.write_bytes(b"original")
            before = snapshot(target)
            raw = capture_windows_permissions(target)
            with (
                mock.patch.object(permissions, "_rename_handle", wraps=permissions._rename_handle) as renamed,
                mock.patch.object(permissions, "_delete_handle", side_effect=OSError("fixture cleanup refusal")),
                self.assertRaises(RetainedObjectError) as caught,
            ):
                preflight_windows_permissions(target, raw)
            renamed.assert_called_once()
            probe = renamed.call_args.args[1]
            self.assertEqual(probe.parent, root)
            self.assertNotEqual(probe, target)
            self.assertNotIn(str(probe), str(caught.exception))
            self.assertEqual(caught.exception.retained_refs, [{"path": str(probe), "state": file_state(b"")}])
            self.assertEqual(probe.read_bytes(), b"")
            self.assertEqual(snapshot(target), before)
            self.assertEqual(set(root.iterdir()), {target, probe})

    def test_access_qualifiers_are_queried_and_not_replayed(self):
        import sbtd_retirement_permissions as permissions

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            target.write_bytes(b"original")
            before = snapshot(target)
            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            # A lower integrity label on our synthetic file needs no elevation.
            subprocess.run(
                ["icacls.exe", str(target), "/setintegritylevel", "L"],
                check=True, capture_output=True, timeout=10,
            )
            api = permissions._win32()
            with mock.patch.object(api, "GetSecurity", wraps=api.GetSecurity) as query:
                with self.assertRaisesRegex(ContractError, "unsupported system access qualifier") as caught:
                    remove_reference(target, before, scope=root, **approved)
            self.assertEqual(caught.exception.code, "permissions-unproven")
            query.assert_called_once()
            self.assertEqual(query.call_args.args[2] & 0x1F0, 0x1F0)
            self.assertEqual(snapshot(target), before)
            self.assertEqual(windows_file_identity(target), approved["expected_windows_identity"])

    def test_windows_stage_refuses_content_readers_before_materializing_candidate(self):
        from tests.test_sbtd_retirement import native_file_acl

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            restored = root / "restored.txt"
            target.write_bytes(b"synthetic original")
            acl = native_file_acl(target, world_rights="ReadData")
            before = snapshot(target)
            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            with mock.patch.object(sbtd_migration_files, "_private_sibling") as stage:
                for operation in (
                    lambda: preflight_windows_permissions(target, raw),
                    lambda: remove_reference(target, before, scope=root, **approved),
                    lambda: write_file(target, b"new", before, scope=root,
                                       windows_permissions=raw, windows_mode=approved["expected_windows_mode"], **approved),
                    lambda: write_file(restored, b"synthetic restore", ABSENT, scope=root,
                                       windows_permissions=raw, windows_mode=approved["expected_windows_mode"]),
                ):
                    with self.assertRaises(ContractError) as refused:
                        operation()
                    self.assertEqual(refused.exception.code, "windows-staging-privacy-unproven")
            stage.assert_not_called()
            self.assertEqual(list(root.iterdir()), [target])
            self.assertEqual(snapshot(target), before)
            self.assertEqual(native_file_acl(target), acl)

    def test_windows_staged_acl_readback_drift_cannot_publish_or_witness(self):
        import sbtd_retirement_permissions as permissions
        from tests.test_sbtd_retirement import native_file_acl

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target, unrelated = root / "live.txt", root / "unrelated.txt"
            target.write_bytes(b"synthetic original")
            unrelated.write_bytes(b"synthetic descriptor fixture")
            acl = native_file_acl(target, world_rights="ReadAttributes")
            native_file_acl(unrelated, world_rights="ReadData")
            unsafe = capture_windows_permissions(unrelated)
            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            before = snapshot(root)
            capture = permissions._capture_file_permissions
            committed = mock.Mock()
            armed = False

            def final_guard():
                nonlocal armed
                armed = True

            def observe(handle):
                # Inject a different readback; never widen the staged file's actual DACL.
                if armed and permissions._file_identity(handle) != approved["expected_windows_identity"]:
                    return unsafe
                return capture(handle)

            with mock.patch.object(permissions, "_capture_file_permissions", side_effect=observe):
                with self.assertRaises(ContractError) as refused:
                    write_file(
                        target, b"candidate", snapshot(target), scope=root,
                        windows_permissions=raw, windows_mode=approved["expected_windows_mode"],
                        before_publish=final_guard, on_commit=committed, **approved,
                    )
            self.assertEqual(refused.exception.code, "state-conflict")
            committed.assert_not_called()
            self.assertEqual(snapshot(root), before)
            self.assertEqual(native_file_acl(target), acl)

    def test_native_file_guard_refuses_before_withdrawing_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            target.write_bytes(b"original")
            before = snapshot(target)
            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            refused = PermissionError("fixture dependency read refused")
            guard = mock.Mock(side_effect=refused)
            with self.assertRaises(PermissionError) as caught:
                write_file(
                    target, b"changed", before, scope=root, before_publish=guard,
                    windows_permissions=raw, windows_mode=approved["expected_windows_mode"], **approved,
                )
            self.assertIs(caught.exception, refused)
            guard.assert_called_once_with()
            self.assertEqual(snapshot(target), before)
            self.assertEqual(_approved_windows_file(target, capture_windows_permissions(target)), approved)
            self.assertEqual(list(root.iterdir()), [target])

    def test_retirement_refuses_named_stream_without_modifying_either_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            target.write_bytes(b"original")
            descriptor = capture_windows_permissions(target)
            before = snapshot(target)
            approved = _approved_windows_file(target, descriptor)
            alternate = Path(str(target) + ":fixture-note")
            alternate.write_bytes(b"retain this metadata")
            with self.assertRaises(ContractError) as refused:
                write_file(target, b"replacement", before, scope=root,
                           windows_permissions=descriptor, windows_mode=approved["expected_windows_mode"],
                           **approved)
            self.assertEqual(refused.exception.code, "permissions-unproven")
            with self.assertRaises(ContractError) as refused:
                remove_reference(target, before, scope=root, **approved)
            self.assertEqual(refused.exception.code, "permissions-unproven")
            self.assertEqual(target.read_bytes(), b"original")
            self.assertEqual(alternate.read_bytes(), b"retain this metadata")

    def test_retirement_refuses_ntfs_extended_attributes(self):
        import msvcrt

        with tempfile.TemporaryDirectory() as directory:
            target = retirement_fixture_root(directory) / "selected.txt"
            target.write_bytes(b"before")
            descriptor = capture_windows_permissions(target)
            before = snapshot(target)
            approved = _approved_windows_file(target, descriptor)
            with target.open("r+b") as stream:
                self.assertEqual(_set_test_windows_ea(msvcrt.get_osfhandle(stream.fileno())), 0)
            with self.assertRaises(ContractError) as refused:
                remove_reference(target, before, scope=target.parent, **approved)
            self.assertEqual(refused.exception.code, "permissions-unproven")
            self.assertEqual(target.read_bytes(), b"before")

    def test_retirement_refuses_encryption_reported_by_held_handle(self):
        import ctypes
        import sbtd_retirement_permissions as permissions

        # Inject only the native attribute. EncryptFileW can provision a user
        # certificate; a test must not create or modify the runner's key store.
        with tempfile.TemporaryDirectory() as directory:
            target = retirement_fixture_root(directory) / "selected.txt"
            target.write_bytes(b"before")
            before = snapshot(target)
            descriptor = capture_windows_permissions(target)
            approved = _approved_windows_file(target, descriptor)
            api = permissions._win32()
            query = api.GetFileInformation

            def encrypted(handle, kind, buffer, length):
                result = query(handle, kind, buffer, length)
                if result and kind == permissions._FILE_INFORMATION_BASIC:
                    ctypes.cast(buffer, ctypes.POINTER(api.BasicInformation)).contents.Attributes |= stat.FILE_ATTRIBUTE_ENCRYPTED
                return result

            with mock.patch.object(api, "GetFileInformation", side_effect=encrypted):
                for operation in (
                    lambda: capture_windows_permissions(target),
                    lambda: remove_reference(target, before, scope=target.parent, **approved),
                ):
                    with self.assertRaises(ContractError) as refused:
                        operation()
                    self.assertEqual(refused.exception.code, "permissions-unproven")
            self.assertEqual(target.read_bytes(), b"before")

    def test_refuses_inherited_encryption_in_staged_candidate(self):
        import ctypes
        import sbtd_retirement_permissions as permissions

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "rules"
            target.write_bytes(b"original")
            descriptor = capture_windows_permissions(target)
            approved = _approved_windows_file(target, descriptor)
            api = permissions._win32()
            query = api.GetFileInformation

            # Inject inheritance at the native attribute read, not EFS setup.
            def encrypted_candidate(handle, kind, buffer, length):
                result = query(handle, kind, buffer, length)
                if result and kind == permissions._FILE_INFORMATION_BASIC:
                    name = ctypes.create_unicode_buffer(api.FinalName(handle, None, 0, 0))
                    self.assertTrue(api.FinalName(handle, name, len(name), 0))
                    if name.value.endswith("\\candidate"):
                        ctypes.cast(buffer, ctypes.POINTER(api.BasicInformation)).contents.Attributes |= stat.FILE_ATTRIBUTE_ENCRYPTED
                return result

            with mock.patch.object(api, "GetFileInformation", side_effect=encrypted_candidate):
                with self.assertRaisesRegex(ContractError, "cannot preserve Windows file encryption"):
                    preflight_windows_permissions(target, descriptor)
                with self.assertRaisesRegex(ContractError, "cannot preserve Windows file encryption"):
                    write_file(target, b"new", file_state(b"original"), scope=root,
                               windows_permissions=descriptor, windows_mode=approved["expected_windows_mode"],
                               **approved)
            self.assertEqual(list(root.iterdir()), [target])
            self.assertEqual(target.read_bytes(), b"original")
            self.assertEqual(windows_file_identity(target), approved["expected_windows_identity"])

    def test_write_and_removal_reject_a_byte_identical_replacement_at_exclusive_open(self):
        import sbtd_retirement_permissions as permissions

        for removing in (False, True):
            with self.subTest(removing=removing), tempfile.TemporaryDirectory() as directory:
                root = retirement_fixture_root(directory)
                target, replacement, saved = (root / name for name in ("rules", "replacement", "saved"))
                for path in (target, replacement):
                    path.write_bytes(b"original")
                descriptor = capture_windows_permissions(target)
                approved = _approved_windows_file(target, descriptor)
                replacement_id = windows_file_identity(replacement)
                self.assertNotEqual(replacement_id, approved["expected_windows_identity"])
                self.assertEqual(capture_windows_permissions(replacement), descriptor)
                self.assertEqual(stat.S_IMODE(replacement.lstat().st_mode), approved["expected_windows_mode"])
                open_file = permissions._file

                def replace_before_exclusive_open(path, access=0, *, share=7):
                    if path == target and share == 0:
                        target.rename(saved)
                        replacement.rename(target)
                    return open_file(path, access, share=share)

                with (
                    mock.patch.object(permissions, "_file", side_effect=replace_before_exclusive_open),
                    self.assertRaises(ContractError) as refused,
                ):
                    if removing:
                        remove_reference(target, file_state(b"original"), scope=root, **approved)
                    else:
                        write_file(target, b"new", file_state(b"original"), scope=root,
                                   windows_permissions=descriptor, windows_mode=approved["expected_windows_mode"],
                                   **approved)
                self.assertEqual(refused.exception.code, "state-conflict")
                self.assertEqual(windows_file_identity(target), replacement_id)
                self.assertEqual(windows_file_identity(saved), approved["expected_windows_identity"])
                for path in (target, saved):
                    self.assertEqual(path.read_bytes(), b"original")
                    self.assertEqual(capture_windows_permissions(path), descriptor)

    def test_native_edit_reports_verified_publication_before_held_original_disposal(self):
        import sbtd_retirement_permissions as permissions

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            target.write_bytes(b"original")
            before = snapshot(target)
            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            original_id = approved["expected_windows_identity"]
            committed, at_disposal = [], []
            delete = permissions._delete_handle

            def refuse_original_disposal(handle, *, read_only):
                if permissions._file_identity(handle) == original_id:
                    at_disposal.extend(committed)
                    raise OSError("fixture held-original disposal failed")
                delete(handle, read_only=read_only)

            with (
                mock.patch.object(permissions, "_delete_handle", side_effect=refuse_original_disposal),
                self.assertRaises(RetainedObjectError) as caught,
            ):
                write_file(
                    target, b"published", before, scope=root, on_commit=committed.append,
                    windows_permissions=raw, windows_mode=approved["expected_windows_mode"], **approved,
                )
            published_id = windows_file_identity(target)
            self.assertNotEqual(published_id, original_id)
            self.assertEqual(committed, [published_id])
            self.assertEqual(at_disposal, committed)
            self.assertEqual(target.read_bytes(), b"published")
            self.assertEqual(capture_windows_permissions(target), raw)
            retained, = caught.exception.retained_refs
            held = Path(retained["path"])
            self.assertNotEqual(held, target)
            self.assertEqual(held.read_bytes(), b"original")
            self.assertEqual(windows_file_identity(held), original_id)
            self.assertEqual(retained["state"], before)

    def test_retains_held_original_on_acl_only_or_read_only_drift_after_publication(self):
        import ctypes
        from contextlib import contextmanager

        import sbtd_retirement_permissions as permissions

        for affected, drift in (
            ("held", "DACL"), ("held", "read-only"),
            ("published", "DACL"), ("published", "read-only"), ("published", "bytes"),
            ("held", "hidden"), ("published", "hidden"),
            ("published", "identity"), ("published", "unreadable"), ("published", "extended attributes"),
        ):
            with self.subTest(affected=affected, drift=drift), tempfile.TemporaryDirectory() as directory:
                root = retirement_fixture_root(directory)
                target = root / "rules"
                target.write_bytes(b"original")
                descriptor = capture_windows_permissions(target)
                approved = _approved_windows_file(target, descriptor)
                lookalike = root / "lookalike"
                if drift == "identity":
                    lookalike.write_bytes(b"new")
                    self.assertEqual(capture_windows_permissions(lookalike), descriptor)
                    self.assertEqual(stat.S_IMODE(lookalike.stat().st_mode), approved["expected_windows_mode"])
                attrs = target.lstat().st_file_attributes
                api = sbtd_migration_files._win32()
                # Metadata-only access is not denied by the cutover's share=0.
                editor = api.CreateFileW(str(target), 0x60100, 7, None, 3, 0x200000, None)
                self.assertNotIn(editor, (None, ctypes.c_void_p(-1).value))
                dacl = ctypes.c_void_p()
                security = ctypes.c_void_p()
                rename = permissions._rename_handle
                open_file = permissions._file
                candidate_fd = None
                published = False
                committed = []

                @contextmanager
                def open_for_readback(path, access=0, *, share=7):
                    nonlocal candidate_fd
                    if path == target and published:
                        if drift == "identity":
                            path = lookalike
                        elif drift == "unreadable":
                            raise OSError("published readback unavailable")
                    with open_file(path, access, share=share) as opened:
                        if path.name == "candidate" and access & permissions._GENERIC_WRITE:
                            candidate_fd = opened[1]
                        yield opened

                def edit_after_publication(handle, destination):
                    nonlocal published
                    rename(handle, destination)
                    if destination != target:
                        return
                    published = True
                    edited = editor if affected == "held" else handle
                    if drift == "DACL":
                        self.assertEqual(api.SetSecurityInfo(edited, 1, 0x80000004, None, None, dacl, None), 0)
                    elif drift in {"read-only", "hidden"}:
                        flag = stat.FILE_ATTRIBUTE_READONLY if drift == "read-only" else stat.FILE_ATTRIBUTE_HIDDEN
                        permissions._set_file_attributes(edited, (attrs & ~stat.FILE_ATTRIBUTE_NORMAL) | flag)
                    elif drift == "bytes":
                        os.lseek(candidate_fd, 0, os.SEEK_SET)
                        self.assertEqual(os.write(candidate_fd, b"bad"), 3)
                    elif drift == "extended attributes":
                        self.assertEqual(_set_test_windows_ea(edited), 0)

                try:
                    self.assertEqual(api.GetSecurityInfo(
                        editor, 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(security),
                    ), 0)
                    with (
                        mock.patch.object(permissions, "_rename_handle", side_effect=edit_after_publication),
                        mock.patch.object(permissions, "_file", side_effect=open_for_readback),
                        self.assertRaises(RetainedObjectError) as failure,
                    ):
                        write_file(target, b"new", file_state(b"original"), scope=root,
                                   windows_permissions=descriptor, windows_mode=approved["expected_windows_mode"],
                                   on_commit=committed.append, **approved)
                finally:
                    if security.value:
                        api.LocalFree(security)
                    api.CloseHandle(editor)
                published_content = b"bad" if drift == "bytes" else b"new"
                refs = {Path(ref["path"]): ref["state"] for ref in failure.exception.retained_refs}
                held, = refs.keys() - {target}
                expected = {held: file_state(b"original")}
                if affected == "published":
                    expected[target] = file_state(published_content)
                self.assertEqual(refs, expected)
                self.assertEqual(committed, [windows_file_identity(target)] if affected == "held" else [])
                self.assertEqual(target.read_bytes(), published_content)
                require_private_directory(held.parent)
                self.assertEqual(held.read_bytes(), b"original")
                self.assertEqual(windows_file_identity(held), approved["expected_windows_identity"])
                edited = held if affected == "held" else target
                if drift == "DACL":
                    self.assertNotEqual(capture_windows_permissions(edited), descriptor)
                elif drift == "read-only":
                    self.assertFalse(edited.lstat().st_mode & stat.S_IWUSR)
                    edited.chmod(stat.S_IWRITE)
                elif drift == "hidden":
                    self.assertTrue(edited.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
                    self.assertEqual(stat.S_IMODE(edited.lstat().st_mode), approved["expected_windows_mode"])
                elif drift == "extended attributes":
                    with self.assertRaisesRegex(ContractError, "extended attributes"):
                        capture_windows_permissions(edited)
                if affected == "published":
                    self.assertEqual(capture_windows_permissions(held), descriptor)
                    self.assertEqual(stat.S_IMODE(held.stat().st_mode), approved["expected_windows_mode"])

    def test_publication_preserves_a_recreated_target_and_held_original(self):
        import sbtd_retirement_permissions as permissions

        for cleanup_fails in (False, True):
            with self.subTest(cleanup_fails=cleanup_fails), tempfile.TemporaryDirectory() as directory:
                root = retirement_fixture_root(directory)
                target = root / "rules"
                target.write_bytes(b"original")
                before = snapshot(target)
                descriptor = capture_windows_permissions(target)
                approved = _approved_windows_file(target, descriptor)
                rename = permissions._rename_handle
                delete = permissions._delete_handle
                held = []

                def publish(handle, destination):
                    rename(handle, destination)
                    if destination.name == "original":
                        held.append(destination)
                        with target.open("xb") as other:
                            other.write(b"new occupant")

                def dispose(handle, *, read_only):
                    if cleanup_fails and held:
                        raise OSError("candidate removal failed")
                    delete(handle, read_only=read_only)

                with (
                    mock.patch.object(permissions, "_rename_handle", side_effect=publish),
                    mock.patch.object(permissions, "_delete_handle", side_effect=dispose),
                    self.assertRaises(RetainedObjectError) as failure,
                ):
                    write_file(target, b"replacement", before, scope=root,
                               windows_permissions=descriptor, windows_mode=approved["expected_windows_mode"],
                               **approved)
                self.assertEqual(target.read_bytes(), b"new occupant")
                original, = held
                refs = {Path(ref["path"]): ref["state"] for ref in failure.exception.retained_refs}
                expected = {original: file_state(b"original")}
                if cleanup_fails:
                    candidate = original.with_name("candidate")
                    expected[candidate] = file_state(b"replacement")
                    self.assertEqual(candidate.read_bytes(), b"replacement")
                self.assertEqual(refs, expected)
                self.assertEqual(original.read_bytes(), b"original")
                self.assertEqual(capture_windows_permissions(original), descriptor)

    def test_protected_file_permissions_survive_writes_removal_and_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            sibling = root / "inherited.txt"
            target.write_bytes(b"before")
            sibling.write_bytes(b"unchanged")
            _powershell(_SET_RETIREMENT_DACL, target)
            inherited = _retirement_acl_oracle(sibling)
            before = _retirement_acl_oracle(target)
            self.assertFalse(inherited["protected"])
            self.assertTrue(before["protected"])
            self.assertEqual(before["order"], ["AccessDenied", "AccessAllowed", "AccessAllowed"])
            self.assertNotEqual(before["fingerprint"], inherited["fingerprint"])

            writable_attributes = target.lstat().st_file_attributes
            attributes = ((writable_attributes & ~stat.FILE_ATTRIBUTE_NORMAL)
                          | stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_READONLY)
            _set_test_windows_attributes(target, attributes)
            self.assertEqual(target.lstat().st_file_attributes, attributes)
            raw = capture_windows_permissions(target)
            fingerprint = windows_permissions_digest(raw)
            self.assertEqual(
                subprocess.check_output(
                    [
                        sys.executable, "-B", "-c",
                        "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                        "from sbtd_retirement_permissions import capture, digest; "
                        "print(digest(capture(Path(sys.argv[2]))))",
                        str(SCRIPTS), str(target),
                    ],
                    text=True,
                    timeout=15,
                ).strip(),
                fingerprint,
            )

            mode = stat.S_IMODE(target.stat().st_mode)
            vault = require_private_directory(root / "private", create=True)
            backup = vault / "original"
            backup_reference(
                {"path": str(target), "state": file_state(b"before")}, backup,
                private_root=vault,
            )
            assert_private_file(backup)
            self.assertNotEqual(_retirement_acl_oracle(backup)["fingerprint"], before["fingerprint"])

            write_file(
                target, b"after", file_state(b"before"), scope=root,
                windows_permissions=raw, windows_mode=mode, **_approved_windows_file(target, raw),
            )
            self.assertEqual(target.read_bytes(), b"after")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)
            self.assertEqual(_retirement_acl_oracle(target), before)
            self.assertEqual(target.lstat().st_file_attributes, attributes)
            remove_reference(
                target, file_state(b"after"), scope=root,
                **_approved_windows_file(target, raw),
            )
            self.assertFalse(target.exists())
            write_file(target, backup.read_bytes(), ABSENT, scope=root, windows_permissions=raw, windows_mode=mode)
            self.assertEqual(target.read_bytes(), b"before")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)
            self.assertEqual(_retirement_acl_oracle(target), before)
            self.assertEqual(target.lstat().st_file_attributes, attributes)
            self.assertEqual(_retirement_acl_oracle(sibling), inherited)
            assert_private_file(backup)

            import sbtd_retirement_permissions as permissions

            target.chmod(stat.S_IWRITE)
            approved = _approved_windows_file(target, capture_windows_permissions(target))
            api = permissions._win32()
            observer = api.CreateFile(
                permissions._native_path(target), permissions._READ_ATTRIBUTES,
                7, None, 3, permissions._OPEN_REPARSE_POINT, None,
            )
            self.assertNotIn(observer, (None, permissions._INVALID_HANDLE))
            try:
                remove_reference(target, file_state(b"before"), scope=root, **approved)
                self.assertEqual(snapshot(target), ABSENT)
            finally:
                api.CloseHandle(observer)

    def test_unprotected_inherited_dacl_survives_a_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory) / "metadata-inheritance"
            root.mkdir()
            _powershell(
                _POWERSHELL_ADD_RULE, root, SBTD_SID="S-1-1-0", SBTD_RIGHTS="ReadAttributes", SBTD_TYPE="Allow",
            )
            target = root / "selected.txt"
            target.write_bytes(b"before")
            before = _retirement_acl_oracle(target)
            self.assertFalse(before["protected"])
            self.assertTrue(before["inherited"])
            (metadata_access,) = before["inherited_world_allow"]
            self.assertTrue(metadata_access & 0x80)
            self.assertEqual(metadata_access & ~0x00120080, 0)

            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            write_file(
                target, b"after", file_state(b"before"), scope=root,
                windows_permissions=raw, windows_mode=approved["expected_windows_mode"], **approved,
            )
            self.assertEqual(target.read_bytes(), b"after")
            self.assertEqual(_retirement_acl_oracle(target), before)

    def test_null_and_empty_dacls_never_authorize_a_live_write(self):
        import ctypes

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            target = root / "selected.txt"
            target.write_bytes(b"before")
            identity = target.stat()
            before = file_state(b"before")
            raw = capture_windows_permissions(target)
            approved = _approved_windows_file(target, raw)
            api = sbtd_migration_files._win32()
            handle = api.CreateFileW(str(target), 0x60000, 7, None, 3, 0x200000, None)
            self.assertNotIn(handle, (None, ctypes.c_void_p(-1).value))
            dacl = ctypes.c_void_p()
            descriptor = ctypes.c_void_p()
            try:
                self.assertEqual(api.GetSecurityInfo(
                    handle, 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor),
                ), 0)
                empty = ctypes.create_string_buffer(8)
                self.assertTrue(api.InitializeAcl(empty, len(empty), 2))
                for kind, acl in (("null", None), ("empty", empty)):
                    with self.subTest(dacl=kind):
                        self.assertEqual(api.SetSecurityInfo(handle, 1, 0x80000004, None, None, acl, None), 0)
                        with self.assertRaises(ContractError) as rejected:
                            capture_windows_permissions(target)
                        self.assertEqual(rejected.exception.code, "permissions-unproven")
                        if acl is None:
                            self.assertIn("null DACL", str(rejected.exception))

                        # An empty DACL may block even the initial file read.
                        with self.assertRaises(ContractError) as rejected:
                            write_file(
                                target, b"replacement", before, scope=root,
                                windows_permissions=raw, windows_mode=approved["expected_windows_mode"], **approved,
                            )
                        self.assertIn(rejected.exception.code, {"permissions-unproven", "read-failed"})
                        with self.assertRaises(ContractError) as rejected:
                            remove_reference(target, before, scope=root, **approved)
                        self.assertIn(rejected.exception.code, {"permissions-unproven", "read-failed"})
                        if acl is None:
                            with self.assertRaisesRegex(ContractError, "null DACL"):
                                capture_windows_permissions(target)
                            self.assertEqual(target.read_bytes(), b"before")
            finally:
                try:
                    if descriptor.value:
                        self.assertEqual(api.SetSecurityInfo(handle, 1, 0x80000004, None, None, dacl, None), 0)
                finally:
                    if descriptor.value:
                        api.LocalFree(descriptor)
                    api.CloseHandle(handle)
            self.assertEqual(list(root.iterdir()), [target])
            self.assertTrue(os.path.samestat(identity, target.stat()))
            self.assertEqual(target.read_bytes(), b"before")


    def test_unassignable_owner_cannot_publish_a_candidate(self):
        from sbtd_retirement_permissions import _file_permission_parts, _pack_file_permissions

        with tempfile.TemporaryDirectory() as directory:
            root = retirement_fixture_root(directory)
            original = root / "selected.txt"
            target = root / "absent.txt"
            original.write_bytes(b"unchanged")
            identity = original.stat()
            raw = capture_windows_permissions(original)
            # Use a synthetic owner in the descriptor, not on the live file.
            attributes, descriptor = _file_permission_parts(raw)
            foreign = bytearray(descriptor)
            struct.pack_into("<I", foreign, 4, len(foreign))
            foreign.extend(bytes.fromhex("010500000000000515000000ae040000c01000001d28000047430800"))
            replacement = _pack_file_permissions(attributes, bytes(foreign))
            self.assertNotEqual(windows_permissions_digest(replacement), windows_permissions_digest(raw))
            with self.assertRaisesRegex(ContractError, "owner cannot be replayed") as rejected:
                preflight_windows_permissions(original, replacement)
            self.assertEqual(rejected.exception.code, "windows-staging-privacy-unproven")
            with self.assertRaisesRegex(ContractError, "owner cannot be replayed") as rejected:
                write_file(
                    target, b"not published", ABSENT, scope=root, windows_permissions=replacement,
                    windows_mode=stat.S_IMODE(original.stat().st_mode),
                )
            self.assertEqual(rejected.exception.code, "windows-staging-privacy-unproven")
            self.assertEqual(list(root.iterdir()), [original])
            self.assertTrue(os.path.samestat(identity, original.stat()))
            self.assertEqual(original.read_bytes(), b"unchanged")
            self.assertEqual(windows_permissions_digest(capture_windows_permissions(original)), windows_permissions_digest(raw))


_SET_RETIREMENT_DACL = """
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_PRIVATE_PATH
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl = Get-Acl -LiteralPath $path
$acl.SetSecurityDescriptorSddlForm("D:P(D;;0x10;;;WD)(A;;FA;;;$me)(A;;0x80;;;WD)", 'Access')
Set-Acl -LiteralPath $path -AclObject $acl
[Console]::Out.Write('ok')
"""

_OBSERVE_RETIREMENT_DACL = """
$ErrorActionPreference = 'Stop'
$acl = Get-Acl -LiteralPath $env:SBTD_PRIVATE_PATH
$raw = [System.Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(), 0)
$sddl = $raw.GetSddlForm('Owner,Group,Access')
$hash = [System.Security.Cryptography.SHA256]::Create().ComputeHash([System.Text.Encoding]::UTF8.GetBytes($sddl))
[Console]::Out.Write((@{
    protected = [bool]($raw.ControlFlags -band 4096)
    order = @($raw.DiscretionaryAcl | ForEach-Object { $_.AceType.ToString() })
    inherited = [bool]($raw.DiscretionaryAcl | Where-Object { $_.IsInherited } | Select-Object -First 1)
    inherited_world_allow = @($raw.DiscretionaryAcl | Where-Object {
        $_.IsInherited -and $_.AceType -eq 'AccessAllowed' -and $_.SecurityIdentifier.Value -eq 'S-1-1-0'
    } | ForEach-Object { $_.AccessMask })
    fingerprint = [Convert]::ToBase64String($hash)
} | ConvertTo-Json -Compress))
"""


def _retirement_acl_oracle(path: Path) -> dict:
    return json.loads(_powershell(_OBSERVE_RETIREMENT_DACL, path, check=False))


if __name__ == "__main__":
    unittest.main()
