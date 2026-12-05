from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sbtd_migration_files as files
import sbtd_retirement as retirement
from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_cleanup_upgrade import (
    cleanup_transition_gate,
    cleanup_transition_state,
    create_cleanup_original,
    observe_cleanup_tree,
    remove_cleanup_tree,
    restore_cleanup_tree,
    set_cleanup_transition_state,
)
from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE
from tests.retirement_fixture import retirement_fixture_root

ABSENT = {"type": "absent", "checksum": None}


def _set_darwin_acl(path: Path, rule: str, operation: str = "+a") -> None:
    subprocess.run(["/bin/chmod", operation, rule, str(path)], check=True, capture_output=True, timeout=5)


@contextmanager
def _darwin_acl(path: Path, rule: str):
    _set_darwin_acl(path, rule)
    try:
        yield
    finally:
        _set_darwin_acl(path, rule, "-a")


@contextmanager
def _mock_external_vault_device(vault: Path):
    stat_path = Path.stat

    def different_device(path, **options):
        info = stat_path(path, **options)
        if path == vault and options.get("follow_symlinks", True):
            # Use real native custody without mounting a second filesystem.
            return os.stat_result((*info[:2], info.st_dev + 1, *info[3:]))
        return info

    with mock.patch.object(Path, "stat", new=different_device), mock.patch.dict(os.environ):
        os.environ.pop("GIT_DIR", None)
        os.environ.pop("GIT_WORK_TREE", None)
        yield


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

    def test_restore_rechecks_holder_before_mode_replay_and_publication(self):
        for phase in ("before-copy", "before-mode", "after-readback", "after-root-mode"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
                root = Path(directory).resolve()
                vault = files.require_private_directory(root / "vault", create=True)
                parent = root / "project"
                parent.mkdir()
                live = parent / "live"
                live.mkdir()
                live.chmod(0o750)
                member = live / "nested" / "member"
                member.parent.mkdir()
                member.parent.chmod(0o750)
                member.write_bytes(b"isolated original")
                member.chmod(0o640)
                state = files.snapshot(live)
                proof = observe_cleanup_tree(live, state)
                original = create_cleanup_original(live, vault / "original", state, proof, private_root=vault)
                target = parent / "restored"
                published = []
                staged = []
                observe = files._snapshot_posix_tree_permissions
                open_file = os.open
                chmod_fd = os.fchmod

                def stage_holder():
                    holder, = parent.glob(".sbtd-retirement-stage-*")
                    return holder

                def add_unproved_acl(holder):
                    # An ACL that grants no access still invalidates the native proof.
                    _set_darwin_acl(holder, "everyone deny writeextattr")

                def open_staged_member(path, flags, mode=0o777, *, dir_fd=None):
                    fd = open_file(path, flags, mode, dir_fd=dir_fd)
                    if phase == "before-copy" and flags & os.O_EXCL and Path(path).name == member.name:
                        duplicate = os.dup(fd)
                        cleanup.callback(os.close, duplicate)
                        staged.append(duplicate)
                        add_unproved_acl(stage_holder())
                    return fd

                def before_publish():
                    holder = stage_holder()
                    tree, = holder.iterdir()
                    self.assertEqual(stat.S_IMODE(tree.stat().st_mode) & 0o077, 0)
                    self.assertEqual(stat.S_IMODE((tree / "nested").stat().st_mode) & 0o077, 0)
                    stage_member = tree / member.relative_to(live)
                    fd = os.open(stage_member, os.O_RDONLY | os.O_NOFOLLOW)
                    cleanup.callback(os.close, fd)
                    staged.append(fd)
                    self.assertEqual(stat.S_IMODE(os.fstat(fd).st_mode) & 0o077, 0)
                    if phase == "before-mode":
                        add_unproved_acl(holder)

                def observe_before_cutover(path, **options):
                    result = observe(path, **options)
                    if phase == "after-readback" and path.parent.name.startswith(".sbtd-retirement-stage-"):
                        self.assertEqual(stat.S_IMODE(os.fstat(staged[0]).st_mode), 0o640)
                        self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)
                        add_unproved_acl(path.parent)
                    return result

                def chmod_before_cutover(fd, mode):
                    chmod_fd(fd, mode)
                    if phase == "after-root-mode":
                        holder = stage_holder()
                        tree, = holder.iterdir()
                        if os.path.samestat(os.fstat(fd), tree.stat()):
                            self.assertEqual(mode, 0o750)
                            add_unproved_acl(holder)

                with (
                    mock.patch.object(os, "open", side_effect=open_staged_member),
                    mock.patch.object(os, "fchmod", side_effect=chmod_before_cutover),
                    mock.patch.object(files, "_snapshot_posix_tree_permissions", side_effect=observe_before_cutover),
                    self.assertRaises(ContractError) as refused,
                ):
                    restore_cleanup_tree(
                        original, target, proof, scope=parent, private_root=vault,
                        before_publish=before_publish, on_commit=published.append,
                    )
                self.assertEqual(refused.exception.code, "privacy-unproven")
                self.assertFalse(target.exists())
                self.assertEqual(published, [])
                if phase == "before-copy":
                    self.assertEqual(os.fstat(staged[0]).st_size, 0)
                elif phase == "before-mode":
                    self.assertEqual(stat.S_IMODE(os.fstat(staged[0]).st_mode) & 0o077, 0)
                self.assertEqual(list(parent.iterdir()), [live])
                self.assertEqual(files.snapshot(Path(original["path"])), state)

                restore_cleanup_tree(
                    original, target, proof, scope=parent, private_root=vault,
                    before_publish=lambda: None, on_commit=published.append,
                )
                self.assertEqual(files.snapshot(target), state)
                restored = observe_cleanup_tree(target, state)
                self.assertEqual(restored["entries"], proof["entries"])
                self.assertEqual(restored["provenance"], proof["provenance"])
                info = target.stat()
                self.assertEqual(published, [f"{info.st_dev:x}:{info.st_ino:x}"])

    def test_direct_cleanup_retains_intact_native_tree_on_late_original_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            vault = files.require_private_directory(root / "vault", create=True, darwin_acl=True)
            target = root / "retired"
            later = target / "nested" / "member"
            later.parent.mkdir(parents=True)
            (target / "!notes.md").write_bytes(b"keep the first file too")
            (target / "empty").mkdir()
            later.write_bytes(b"late member")
            later.chmod(0o640)
            target.chmod(0o750)
            state = files.snapshot(target)
            proof = observe_cleanup_tree(target, state, for_withdrawal=True)
            original_path = vault / "original"
            original = create_cleanup_original(target, original_path, state, proof, private_root=vault)
            held = vault / "original-held"
            missing = original_path / later.relative_to(target)
            unavailable = root / "unavailable-test-member"
            identity = later.stat()
            native_read = files._require_plain_posix_permissions

            def lose_during_native_read(fd, info):
                mark = native_read(fd, info)
                if os.path.samestat(info, identity) and held.is_dir() and not unavailable.exists():
                    missing.rename(unavailable)
                return mark

            with (
                mock.patch.object(files, "_require_plain_posix_permissions", side_effect=lose_during_native_read),
                self.assertRaises(files.RetainedObjectError) as refusal,
            ):
                remove_cleanup_tree(
                    target, state, proof, original, scope=root, private_root=vault, before_withdrawal=lambda: None,
                )

            self.assertFalse(target.exists())
            self.assertFalse(missing.exists())
            self.assertIn({"path": str(held), "state": state}, refusal.exception.retained_refs)
            self.assertEqual(observe_cleanup_tree(held, state), proof)
            published = []
            with self.assertRaises(ContractError):
                restore_cleanup_tree(
                    original, target, proof, scope=root, private_root=vault,
                    before_publish=lambda: None, on_commit=published.append,
                )
            self.assertFalse(target.exists())
            self.assertEqual(published, [])
            self.assertEqual(observe_cleanup_tree(held, state), proof)

            unavailable.rename(missing)
            restore_cleanup_tree(
                original, target, proof, scope=root, private_root=vault,
                before_publish=lambda: None, on_commit=published.append,
            )
            restored = observe_cleanup_tree(target, state)
            self.assertEqual(restored["entries"], proof["entries"])
            self.assertEqual(restored["provenance"], proof["provenance"])
            self.assertEqual(later.read_bytes(), b"late member")

    def test_direct_cleanup_uses_one_private_sibling_when_vault_device_differs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            vault = files.require_private_directory(root / "vault", create=True, darwin_acl=True)
            target = root / "retired"
            target.mkdir()
            (target / "member").write_bytes(b"recoverable original")
            state = files.snapshot(target)
            proof = observe_cleanup_tree(target, state, for_withdrawal=True)
            original = create_cleanup_original(target, vault / "original", state, proof, private_root=vault)
            with _mock_external_vault_device(vault):
                remove_cleanup_tree(
                    target, state, proof, original, scope=root, private_root=vault, before_withdrawal=lambda: None,
                )
            self.assertFalse(target.exists())
            locator = json.loads((vault / "original-custody.json").read_bytes())
            held = Path(locator["held"])
            self.assertEqual(held.parent.parent, root)
            self.assertEqual(files.require_private_directory(held.parent, darwin_acl=True), held.parent)
            self.assertEqual(observe_cleanup_tree(held, state), proof)
            self.assertEqual(locator["original"], original)

            restore_cleanup_tree(
                original, target, proof, scope=root, private_root=vault,
                before_publish=lambda: None, on_commit=lambda _: None,
            )
            restored = observe_cleanup_tree(target, state, for_withdrawal=True)
            with (
                _mock_external_vault_device(vault),
                self.assertRaises((ContractError, FileExistsError)),
            ):
                remove_cleanup_tree(
                    target, state, restored, original, scope=root, private_root=vault, before_withdrawal=lambda: None,
                )
            self.assertEqual(observe_cleanup_tree(target, state), restored)
            self.assertEqual(observe_cleanup_tree(held, state), proof)
            self.assertEqual(list(root.glob(".sbtd-cleanup-held-*")), [held.parent])

    def test_direct_cleanup_refuses_cross_volume_custody_in_checkout(self):
        for placement in ("directory", "gitfile", "late-gitfile", "worktree-override"):
            with self.subTest(placement=placement), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                vault = files.require_private_directory(root / "vault", create=True, darwin_acl=True)
                checkout = root / "checkout"
                target = checkout / "nested" / "retired"
                target.mkdir(parents=True)
                (target / "member").write_bytes(b"keep ignored synthetic data private")
                ignores = checkout / ".gitignore"
                ignores.write_bytes(b"/nested/retired/\n")
                marker = checkout / ".git"
                admin = marker if placement == "directory" else root / "git-admin"
                admin.mkdir()
                (admin / "HEAD").write_bytes(b"ref: refs/heads/main\n")
                (admin / "objects").mkdir()
                (admin / "refs").mkdir()

                def bind_checkout():
                    marker.write_text(f"gitdir: {admin}\n", encoding="utf-8")

                if placement == "gitfile":
                    bind_checkout()
                state = files.snapshot(target)
                proof = observe_cleanup_tree(target, state, for_withdrawal=True)
                original = create_cleanup_original(target, vault / "original", state, proof, private_root=vault)
                before_withdrawal = bind_checkout if placement == "late-gitfile" else lambda: None
                routing = (
                    {"GIT_DIR": str(admin), "GIT_WORK_TREE": str(checkout)}
                    if placement == "worktree-override" else {}
                )
                with (
                    _mock_external_vault_device(vault), mock.patch.dict(os.environ, routing),
                    self.assertRaises(ContractError) as refused,
                ):
                    remove_cleanup_tree(
                        target, state, proof, original, scope=checkout, private_root=vault,
                        before_withdrawal=before_withdrawal,
                    )
                self.assertEqual(refused.exception.code, "private-scope")
                self.assertEqual(marker.exists(), placement != "worktree-override")
                self.assertEqual(observe_cleanup_tree(target, state), proof)
                self.assertEqual(files.snapshot(Path(original["path"])), state)
                self.assertEqual(ignores.read_bytes(), b"/nested/retired/\n")
                self.assertEqual(list(target.parent.iterdir()), [target])
                self.assertEqual((vault / "original-custody.json").exists(), placement == "late-gitfile")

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


@unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
class DarwinRetirementPrivacyTests(unittest.TestCase):
    def setUp(self):
        from tests.test_sbtd_retirement import _result

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = root / "home"
        self.config = self.home / ".omp" / "agent" / "mcp.json"
        self.config.parent.mkdir(parents=True)
        launcher = self.home / "skills" / "sbtd-workflow-onboard" / LEGACY_LAUNCHER_RELATIVE
        self.previous = canonical_json_bytes({"theme": "test"})
        self.live = canonical_json_bytes({
            "theme": "test",
            "mcpServers": {"sbtd-graft": {
                "type": "stdio",
                "command": str(root / "fixture-python"),
                "args": ["-E", "-s", str(launcher), "mcp", "--node", str(root / "node"), "--entry", str(root / "cli.js")],
                "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
            }},
        })
        self.config.write_bytes(self.live)
        self.config.chmod(0o640)
        self.vault = files.require_private_directory(root / "vault", create=True)
        self.evidence_parent = files.require_private_directory(self.vault / "evidence", create=True)
        leaf = files.require_private_directory(self.evidence_parent / "nested", create=True)
        self.original = leaf / "previous.json"
        self.original.write_bytes(self.previous)
        self.original.chmod(0o640)
        state = files.snapshot(self.original)
        self.evidence_path = leaf / "results.json"
        self.evidence_path.write_bytes(canonical_json_bytes({"operationResults": [_result(
            str(self.config), "json", "graft-omp-mcp", state, files.snapshot(self.config),
            {"path": str(self.original), "state": state},
        )]}))
        self.evidence = [{"kind": "operation-results", "path": str(self.evidence_path)}]
        self.selections = {
            "host": "omp", "configs": [{"role": "omp-mcp", "path": str(self.config)}],
            "projects": [], "vault": str(self.vault), "retiring_launchers": [str(launcher)],
        }

    def _inspect(self):
        return retirement.inspect_retirement(selections=self.selections, evidence=self.evidence)

    def _candidate(self):
        (candidate,) = retirement.render_candidates(self._inspect(), purpose="reset")["candidates"]
        return candidate

    def _execution(self, candidate):
        return {
            "scope": self.config.parent,
            "vault": self.vault,
            "expected": {**candidate["before"], "mode": candidate["mode"]},
            "receipt_path": files.require_private_directory(self.vault / "journals", create=True) / "retired.json",
            "backup_path": files.require_private_directory(self.vault / "backups", create=True) / "original",
            "plan_id": "1" * 64,
        }

    def test_standalone_evidence_requires_native_privacy(self):
        self.assertEqual(self._candidate()["action"], "edit")
        evidence = self.evidence_path.read_bytes()
        for path, rule in (
            (self.vault, "everyone allow list,search"),
            (self.evidence_parent, "everyone allow list,search"),
            (self.evidence_path, "everyone allow readattr"),
            (self.original, "everyone allow readattr"),
        ):
            mode = stat.S_IMODE(path.stat().st_mode)
            with self.subTest(location=path.name), _darwin_acl(path, rule):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
                with self.assertRaises(ContractError) as refused:
                    self._inspect()
                self.assertEqual(refused.exception.code, "privacy-unproven")
                self.assertEqual(self.evidence_path.read_bytes(), evidence)
                self.assertEqual(self.config.read_bytes(), self.live)
        self.assertEqual(self._candidate()["action"], "edit")

    def test_standalone_backup_checks_acl_before_copy(self):
        candidate = self._candidate()
        backup = self._execution(candidate)["backup_path"]
        with _darwin_acl(backup.parent, "everyone allow readattr,file_inherit"):
            with self.assertRaises(ContractError) as refused:
                retirement.backup_candidate(candidate, destination=backup, vault=self.vault)
            self.assertEqual(refused.exception.code, "privacy-unproven")
            self.assertEqual(list(backup.parent.iterdir()), [])

        open_file = os.open
        observed = []

        def create_with_acl(path, flags, *args, **options):
            fd = open_file(path, flags, *args, **options)
            if path == backup.name and flags & os.O_EXCL:
                self.addCleanup(os.close, duplicate := os.dup(fd))
                observed.append(duplicate)
                _set_darwin_acl(backup, "everyone allow readattr")
            return fd

        with (
            mock.patch.object(files.os, "open", side_effect=create_with_acl),
            self.assertRaises(ContractError) as refused,
        ):
            retirement.backup_candidate(candidate, destination=backup, vault=self.vault)
        self.assertEqual(refused.exception.code, "privacy-unproven")
        (rejected,) = observed
        self.assertEqual(os.fstat(rejected).st_size, 0)
        self.assertFalse(backup.exists())
        self.assertEqual(self.config.read_bytes(), self.live)
        retirement.backup_candidate(candidate, destination=backup, vault=self.vault)
        self.assertEqual(backup.read_bytes(), self.live)
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o640)

    def test_standalone_intent_checks_acl_before_write(self):
        candidate = self._candidate()
        execution = self._execution(candidate)
        receipt, backup = execution["receipt_path"], execution["backup_path"]
        retirement.backup_candidate(candidate, destination=backup, vault=self.vault)
        mkstemp = tempfile.mkstemp
        observed = []

        def stage_with_acl(*args, **options):
            fd, name = mkstemp(*args, **options)
            if Path(name).parent == receipt.parent:
                self.addCleanup(os.close, duplicate := os.dup(fd))
                observed.append(duplicate)
                _set_darwin_acl(Path(name), "everyone allow readattr")
            return fd, name

        with (
            mock.patch.object(files.tempfile, "mkstemp", side_effect=stage_with_acl),
            self.assertRaises(ContractError) as refused,
        ):
            retirement.apply_candidate(candidate, **execution)
        self.assertEqual(refused.exception.code, "privacy-unproven")
        (rejected,) = observed
        self.assertEqual(os.fstat(rejected).st_size, 0)
        self.assertEqual(list(receipt.parent.iterdir()), [])
        self.assertEqual(self.config.read_bytes(), self.live)
        self.assertEqual(backup.read_bytes(), self.live)

    def test_standalone_retry_and_rollback_require_private_journals_and_backup(self):
        candidate = self._candidate()
        execution = self._execution(candidate)
        receipt, backup = execution["receipt_path"], execution["backup_path"]
        retirement.backup_candidate(candidate, destination=backup, vault=self.vault)
        applied = retirement.apply_candidate(candidate, **execution)
        self.assertEqual((applied["writes"], applied["receipt_path"]), (1, str(receipt)))
        self.assertEqual(self.config.read_bytes(), self.previous)
        restore = {
            **execution, "target": self.config, "expected": {**applied["after"], "mode": applied["mode_after"]},
        }
        del restore["receipt_path"]
        intent = receipt.with_name(receipt.name + ".intent")
        for path, rule in (
            (self.vault, "everyone allow list,search"), (receipt.parent, "everyone allow list,search"),
            (receipt, "everyone allow readattr"), (intent, "everyone allow readattr"),
            (backup.parent, "everyone allow list,search"), (backup, "everyone allow readattr"),
        ):
            with self.subTest(location=path.name), _darwin_acl(path, rule):
                for consume in (
                    lambda: retirement.reconcile_candidate(candidate, **execution),
                    lambda: retirement.restore_candidate(receipt, **restore),
                ):
                    with self.assertRaises(ContractError) as refused:
                        consume()
                    self.assertEqual(refused.exception.code, "privacy-unproven")
                    self.assertEqual(self.config.read_bytes(), self.previous)
                    self.assertEqual(backup.read_bytes(), self.live)

        with _darwin_acl(self.config.parent, "everyone allow readattr,file_inherit,directory_inherit"):
            with self.assertRaises(ContractError) as refused:
                retirement.restore_candidate(receipt, **restore)
            self.assertEqual(refused.exception.code, "privacy-unproven")
            self.assertEqual(self.config.read_bytes(), self.previous)

        with ExitStack() as drift:
            def invalidate_backup():
                drift.enter_context(_darwin_acl(backup, "everyone allow readattr"))

            with self.assertRaises(ContractError) as refused:
                retirement.restore_candidate(receipt, **restore, before_publish=invalidate_backup)
            self.assertEqual(refused.exception.code, "privacy-unproven")
            self.assertEqual(self.config.read_bytes(), self.previous)
            self.assertEqual(list(self.config.parent.iterdir()), [self.config])

        restored = retirement.restore_candidate(receipt, **restore)
        self.assertEqual(restored["result"], "restored")
        self.assertEqual(self.config.read_bytes(), self.live)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o640)

    def test_standalone_cleanup_artifacts_require_native_privacy(self):
        from sbtd_cleanup_legacy import apply_cleanup_legacy, plan_reset_retirement, rollback_cleanup_legacy

        environ = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        options = {
            "selections": self.selections, "evidence": self.evidence, "vault": self.vault,
            "standalone": True, "environ": environ,
        }
        preview = plan_reset_retirement(**options)
        self.assertEqual(preview["status"], "planned", preview)
        plan_id = preview["plan_id"]
        applied = plan_reset_retirement(confirm=plan_id, **options)
        self.assertEqual((applied["status"], applied["writes"]), ("cleaned", True), applied)
        plan, receipt = Path(applied["plan_path"]), Path(applied["receipt_path"])

        def rollback():
            return rollback_cleanup_legacy(
                plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=environ,
            )

        for path in (plan, receipt):
            raw = path.read_bytes()
            with self.subTest(document=path.name), _darwin_acl(path, "everyone allow readattr"):
                for consume in (
                    lambda: apply_cleanup_legacy(
                        plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=environ,
                    ),
                    rollback,
                ):
                    refused, code = consume()
                    self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                    self.assertIn("proven private", refused["reason"])
                    self.assertEqual(self.config.read_bytes(), self.previous)
                    self.assertEqual(path.read_bytes(), raw)
                    self.assertEqual(list(self.vault.glob("cleanup-legacy-rollback-*")), [])
        restored, code = rollback()
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(self.config.read_bytes(), self.live)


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
