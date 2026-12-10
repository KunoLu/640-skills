from __future__ import annotations

import argparse
import base64
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "sbtd-workflow-onboard"
for entry in (PACKAGE / "scripts", ROOT / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import onboard
import sbtd_migration as migration
from onboard_arguments import parse_workflow_args
from onboard_contracts import (
    ContractError,
    canonical_json_bytes,
    operation_id,
    resource_id,
    seal_document,
    validate_declared_bindings,
)
from sbtd_migration_files import assert_private_file, require_private_directory, save_document, snapshot
from sbtd_migration_verify import verify_migration
from sbtd_upgrade import apply_upgrade, plan_upgrade
from sbtd_upgrade_inventory import build_inventory
from test_sbtd_migration_cleanup import (
    VerifiedMigration,
    _fake_execute_trellis_uninstall,
    _fake_vendor_adapter,
)
from tests.retirement_fixture import retirement_fixture_root


class CleanupUpgradeIntegrationTests(unittest.TestCase):
    def _run_transition(
        self, *, reconciled: bool, late_drift: str | None = None, mixed_layout: bool = False,
        zero_apply: bool = False,
    ) -> None:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        with tempfile.TemporaryDirectory(prefix="cleanup-upgrade-integration-") as raw:
            base = Path(raw).resolve()
            skills = base / "skills"
            if os.name == "nt":
                # Give the test-owned install scope a private inheritable DACL before copying.
                require_private_directory(skills, create=True)
            else:
                skills.mkdir()
            installed = skills / "sbtd-workflow-onboard"
            shutil.copytree(
                PACKAGE, installed,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
            )
            source = installed / "scripts" / "sbtd_migration.py"
            key = Ed25519PrivateKey.generate()
            public = installed / "assets" / "runtime-lineage.pub"
            if not mixed_layout:
                # Change a measured file, not just the package's upgrade payload.
                source.write_bytes(source.read_bytes() + b"\n# previous installation\n")
                public.write_bytes(
                    key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
                )
            pair = installed / "assets" / "runtime-lineage.json"
            pair.unlink()
            fixture = VerifiedMigration(base)
            if zero_apply:
                (fixture.root / ".trellis/.developer").unlink()
                shutil.rmtree(fixture.root / ".codex")
                (fixture.root / ".trellis/.template-hashes.json").write_bytes(
                    b'{"__version":2,"hashes":{}}'
                )
            upgrade_vault = base / "upgrade-vault"
            require_private_directory(upgrade_vault, create=True)
            with (
                mock.patch.dict(os.environ, fixture.environment),
                mock.patch.object(migration, "_PACKAGE", installed),
                mock.patch.object(migration, "_LINEAGE_PUBLIC_KEY", public),
                mock.patch.object(migration, "_LINEAGE_DOCUMENT", pair),
                mock.patch.object(onboard, "PROJECT_AGENTS_TEMPLATE", installed / "templates/agents/AGENTS.project.md"),
                _fake_vendor_adapter(),
            ):
                fixture.build()
                if zero_apply:
                    applied = json.loads(fixture.apply_path.read_bytes())
                    self.assertEqual(applied["payload"]["status"], "applied")
                    self.assertFalse(migration._result_index(applied))
                if reconciled:
                    predecessor = fixture.manifest["payload"]["tool_versions"]["onboard"]
                    source.write_bytes(source.read_bytes() + b"\n# accepted observer successor\n")
                    observer_versions = migration.runtime_versions()
                    successor = observer_versions["onboard"]
                    self.assertNotEqual(successor, predecessor)
                    proof = {
                        "schema_version": 1, "purpose": "runtime-lineage",
                        "predecessor": predecessor, "successor": successor,
                        "signature": base64.b64encode(key.sign(
                            migration._lineage_signed_bytes(predecessor, successor)
                        )).decode(),
                    }
                    pair.write_bytes(canonical_json_bytes(proof))
                    fixture.deployment_path = fixture.evidence / "reconciled.json"
                    fixture.save_synthetic_deployment(
                        json.loads(fixture.apply_path.read_bytes())["apply_id"],
                        reconciliation={
                            "kind": "current-state", "historical_execution": "unknown",
                            "manifest_ref": {"path": str(fixture.manifest_path), "state": snapshot(fixture.manifest_path)},
                            "apply_receipt_ref": {"path": str(fixture.apply_path), "state": snapshot(fixture.apply_path)},
                            "missing_deployment_evidence": {"path": str(fixture.evidence / "missing-deployment.json"), "state": {"type": "absent", "checksum": None}},
                            "runtime_versions": observer_versions,
                            "observer_lineage": proof,
                        },
                    )
                    verified, code = verify_migration(
                        fixture.manifest_path, fixture.apply_path, fixture.deployment_path
                    )
                    self.assertEqual(code, 0, verified)
                    fixture.verification = verified["migration"]["verification"]
                    fixture.verification_path.write_bytes(canonical_json_bytes(fixture.verification))

                if mixed_layout:
                    # This archive path contaminates the backup without restoring old code.
                    archive_name = installed / "assets" / "graft-build-policy.json"
                    archive_name.mkdir()
                    (archive_name / "unexpected.txt").write_text("mixed layout\n", encoding="utf-8")

                external_results, external_transaction = onboard.execute_external_skill_install(
                    argparse.Namespace(source="stable"),
                    list(onboard.EXTERNAL_SKILL_SOURCES),
                    skills,
                )
                self.assertEqual(
                    external_transaction["status"], "committed", external_results
                )
                scope = {
                    "schema_version": 1, "skills_roots": [str(skills)],
                    "agents_targets": [], "hosts": [], "shell_profiles": [],
                    "decisions": {str(installed): "replace"},
                }
                inventory = build_inventory(scope, package_root=PACKAGE)
                for resource in inventory["resources"]:
                    if resource["classification"] == "missing":
                        shutil.copytree(resource["source"]["path"], resource["target"])
                plan = plan_upgrade(scope, upgrade_vault, package_root=PACKAGE)
                receipt = apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(receipt["payload"]["status"], "complete", receipt["payload"]["failure"])
                current_versions = migration.runtime_versions()
                sealed_versions = fixture.manifest["payload"]["tool_versions"]
                plan_path = upgrade_vault / f"upgrade-plan-{plan['plan_id']}.json"
                receipt_path = upgrade_vault / f"upgrade-receipt-{receipt['receipt_id']}.json"
                before = snapshot(fixture.root / ".trellis")
                arguments = (fixture.manifest_path, fixture.apply_path, fixture.deployment_path, fixture.verification_path)
                confirmation = fixture.verification["verification_id"]
                if mixed_layout:
                    self.assertEqual(current_versions, sealed_versions)
                    with self.assertRaises(ContractError) as mixed:
                        migration.cleanup_migration(
                            *arguments, confirm_cleanup=confirmation,
                            upgrade_plan_path=plan_path, upgrade_receipt_path=receipt_path,
                        )
                    self.assertEqual(mixed.exception.code, "runtime-unavailable")
                    self.assertIn("mixed", str(mixed.exception))
                    self.assertEqual(snapshot(fixture.root / ".trellis"), before)
                    self.assertEqual(list(fixture.evidence.glob("cleanup-*.json")), [])
                    return

                self.assertNotEqual(current_versions, sealed_versions)
                with self.assertRaises(ContractError) as missing:
                    migration.cleanup_migration(*arguments, confirm_cleanup=confirmation)
                self.assertEqual(missing.exception.code, "version-conflict")
                self.assertEqual(snapshot(fixture.root / ".trellis"), before)

                if not reconciled and late_drift is None:
                    raw_receipt = receipt_path.read_bytes()
                    tampered = json.loads(raw_receipt)
                    tampered["payload"]["executor"]["isolated"] = False
                    receipt_path.write_bytes(canonical_json_bytes(tampered))
                    try:
                        with self.assertRaises(ContractError) as invalid:
                            migration.cleanup_migration(
                                *arguments, confirm_cleanup=confirmation,
                                upgrade_plan_path=plan_path, upgrade_receipt_path=receipt_path,
                            )
                        self.assertEqual(invalid.exception.code, "receipt-id-mismatch")
                        self.assertEqual(snapshot(fixture.root / ".trellis"), before)
                        self.assertEqual(list(fixture.evidence.glob("cleanup-*.json")), [])
                    finally:
                        receipt_path.write_bytes(raw_receipt)

                if late_drift is not None:
                    if late_drift == "alias":
                        probe = base / "symlink-probe"
                        try:
                            probe.symlink_to(plan_path)
                        except (OSError, NotImplementedError):
                            self.skipTest("symlink creation unavailable")
                        probe.unlink()

                    def remove_then_drift(root, prepared, backup_root):
                        outcome = _fake_execute_trellis_uninstall(root, prepared, backup_root)
                        if late_drift == "alias":
                            plan_path.unlink()
                            plan_path.symlink_to(receipt_path)
                        else:
                            asset = next(
                                item for item in fixture.verification["payload"]["projects"][0]["retained_assets"]
                                if item["state"]["type"] == "file"
                            )
                            path = Path(asset["path"])
                            path.write_bytes(path.read_bytes() + b"\n# concurrent edit\n")
                        return outcome

                    with _fake_vendor_adapter(execute=remove_then_drift):
                        failed, code = migration.cleanup_migration(
                            *arguments, confirm_cleanup=confirmation,
                            upgrade_plan_path=plan_path, upgrade_receipt_path=receipt_path,
                        )
                    self.assertEqual(code, 2, failed)
                    self.assertFalse((fixture.root / ".trellis").exists())
                    recorded = failed["migration"]["cleanup_receipt"]
                    self.assertEqual(recorded["payload"]["status"], "blocked")
                    outcomes = recorded["payload"]["projects"][0]["private_results"]
                    self.assertEqual(outcomes[0]["status"], "succeeded")
                    self.assertEqual(outcomes[0]["after"]["type"], "absent")
                    blocked_path = fixture.evidence / f"cleanup-{recorded['cleanup_id']}.json"
                    self.assertEqual(blocked_path.read_bytes(), canonical_json_bytes(recorded))
                    return

                args = parse_workflow_args([
                    "migration", "--phase", "cleanup",
                    "--manifest", str(fixture.manifest_path),
                    "--apply-receipt", str(fixture.apply_path),
                    "--deployment-evidence", str(fixture.deployment_path),
                    "--verification", str(fixture.verification_path),
                    "--confirm-cleanup", confirmation,
                    "--upgrade-plan", str(plan_path),
                    "--upgrade-receipt", str(receipt_path),
                    "--json",
                ])
                output = io.StringIO()
                with redirect_stdout(output):
                    code = migration.run_migration(args)
                result = json.loads(output.getvalue())
                self.assertEqual(code, 0, result)
                self.assertFalse((fixture.root / ".trellis").exists())
                cleanup = result["migration"]["cleanup_receipt"]
                self.assertEqual(cleanup["payload"]["upgrade_context"]["plan_id"], plan["plan_id"])
                self.assertEqual(cleanup["payload"]["upgrade_context"]["receipt_id"], receipt["receipt_id"])
                previous_path = fixture.evidence / f"cleanup-{cleanup['cleanup_id']}.json"
                self.assertEqual(previous_path.read_bytes(), canonical_json_bytes(cleanup))
                # A retry cannot silently drop the trust source it used before.
                with self.assertRaises(ContractError):
                    migration.cleanup_migration(
                        *arguments, confirm_cleanup=confirmation,
                        previous_receipt_path=previous_path,
                    )
                retried, retry_code = migration.cleanup_migration(
                    *arguments, confirm_cleanup=confirmation,
                    previous_receipt_path=previous_path,
                    upgrade_plan_path=plan_path, upgrade_receipt_path=receipt_path,
                )
                self.assertEqual(retry_code, 0, retried)
                self.assertEqual(retried["status"], "already-complete")

    def test_completed_batch_exits_through_native_upgrade_without_new_signature(self) -> None:
        self._run_transition(reconciled=False)

    def test_zero_apply_batch_exits_through_native_upgrade_without_new_signature(self) -> None:
        self._run_transition(reconciled=False, zero_apply=True)

    def test_native_upgrade_cannot_authorize_mixed_previous_runtime_layout(self) -> None:
        self._run_transition(reconciled=False, mixed_layout=True)

    def test_reconciled_observer_uses_bound_previous_key_after_native_upgrade(self) -> None:
        self._run_transition(reconciled=True)

    def test_released_batch_cleanup_after_native_hop_uses_existing_verification_only(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=False)

    @unittest.skipIf(sys.platform.startswith("linux"), "Linux v2 cleanup cannot yet prove complete original metadata")
    def test_versioned_retained_package_transition_requires_preview_and_supports_limited_recovery(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, check_no_touch=True)

    @unittest.skipIf(sys.platform.startswith("linux"), "Linux v2 cleanup cannot yet prove complete original metadata")
    def test_versioned_cleanup_recovers_proven_sibling_without_touching_partial_vendor_tree(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, partial_vendor="measured")

    @unittest.skipIf(sys.platform.startswith("linux"), "Linux v2 cleanup cannot yet prove complete original metadata")
    def test_versioned_cleanup_finalizes_unknown_receipt_and_recovers_proven_sibling(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, partial_vendor="unknown")

    @unittest.skipIf(sys.platform.startswith("linux"), "Linux v2 cleanup cannot yet prove complete original metadata")
    def test_versioned_cleanup_recovers_proven_shared_skill_without_touching_partial_sibling(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, partial_shared=True)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin v2 original privacy")
    def test_darwin_versioned_direct_skill_removal_proves_original_fd_before_bytes(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, darwin_direct_backup=True)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux native xattr visibility gate")
    def test_versioned_cleanup_refuses_unproven_linux_metadata(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True)

    @unittest.skipUnless(os.name == "nt", "Windows native tree staging privacy")
    def test_windows_versioned_cleanup_withholds_confirmation_for_nonprivate_tree(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, check_windows_privacy=True)

    @unittest.skipUnless(os.name == "nt", "requires native Windows NTFS originals")
    def test_windows_v2_vendor_reuses_original_on_retry_and_recovery(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, windows_vendor="retry")

    @unittest.skipUnless(os.name == "nt", "requires native Windows NTFS originals")
    def test_windows_v2_vendor_refuses_unbound_original_and_preserves_partial_outcome(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, windows_vendor="partial")

    @unittest.skipUnless(os.name == "nt", "requires native Windows NTFS originals")
    def test_windows_v2_vendor_refuses_stale_launch_proofs(self) -> None:
        for mode in ("late-live", "late-sidecar", "late-retained"):
            with self.subTest(mode=mode):
                self._released_batch_cleanup_after_native_hop(retained_package=True, windows_vendor=mode)

    @unittest.skipIf(sys.platform.startswith("linux"), "Linux v2 cleanup cannot yet prove complete original metadata")
    def test_cleanup_journal_disposal_failure_requires_reconciliation(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, journal_disposal="cleanup")

    @unittest.skipIf(sys.platform.startswith("linux"), "Linux v2 cleanup cannot yet prove complete original metadata")
    def test_recovery_journal_disposal_failure_requires_reconciliation(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, journal_disposal="recovery")

    @staticmethod
    def _windows_transition_vault(base: Path, *, name: str = "vault") -> Path:
        from sbtd_migration_files import _windows_create_private_directory, _windows_private_creation

        vault = base / name
        with _windows_private_creation(inheritable=False) as (attributes, _):
            _windows_create_private_directory(vault, attributes)
        return require_private_directory(vault)

    @unittest.skipUnless(os.name == "nt", "requires native Windows DACLs")
    def test_windows_transition_journal_privately_replaces_checkpoint(self) -> None:
        from sbtd_cleanup_upgrade import cleanup_transition_gate, cleanup_transition_state, set_cleanup_transition_state
        from tests.test_sbtd_retirement import native_file_acl

        with tempfile.TemporaryDirectory() as raw:
            vault = self._windows_transition_vault(retirement_fixture_root(raw))
            vault_dacl = native_file_acl(vault).split("D:", 1)[1]
            owner_ace = vault_dacl.partition("(")[2]
            self.assertTrue(vault_dacl.startswith("P") and owner_ace.startswith("A;;FA;;;"),
                            "fixture vault needs a protected, non-inheritable owner ACE")
            manifest_id = "1" * 64
            pending = {"status": "pending", "transition_id": "2" * 64}
            ready = {"status": "ready", "cleanup_hash": "3" * 64}
            with cleanup_transition_gate(vault, manifest_id):
                journal, absent, saved = cleanup_transition_state(vault, manifest_id)
                self.assertIsNone(saved)
                pending_state = set_cleanup_transition_state(journal, absent, manifest_id, **pending)
                self.assertEqual(cleanup_transition_state(vault, manifest_id)[1:], (
                    pending_state, {"manifest_id": manifest_id, **pending},
                ))
                dacl = native_file_acl(journal).split("D:", 1)[1]
                self.assertTrue(dacl.startswith("P") and dacl.partition("(")[2] == owner_ace,
                                "pending journal DACL is not protected with the fixture's owner ACE")
                ready_state = set_cleanup_transition_state(journal, pending_state, manifest_id, **ready)
                with self.assertRaises(ContractError) as stale:
                    set_cleanup_transition_state(journal, pending_state, manifest_id, **pending)
                self.assertEqual(stale.exception.code, "state-conflict")

            self.assertEqual(cleanup_transition_state(vault, manifest_id)[1:], (
                ready_state, {"manifest_id": manifest_id, **ready},
            ))
            self.assertEqual(journal.read_bytes(), canonical_json_bytes({"manifest_id": manifest_id, **ready}))
            dacl = native_file_acl(journal).split("D:", 1)[1]
            self.assertTrue(dacl.startswith("P") and dacl.partition("(")[2] == owner_ace,
                            "updated journal DACL is not protected with the fixture's owner ACE")
            self.assertEqual(list(vault.iterdir()), [journal])

    @unittest.skipUnless(os.name == "nt", "requires native Windows DACLs")
    def test_windows_transition_journal_refuses_unproven_privacy_without_writes(self) -> None:
        import sbtd_migration_files as files
        from sbtd_cleanup_upgrade import cleanup_transition_gate, cleanup_transition_state, set_cleanup_transition_state
        from tests.test_sbtd_retirement import native_file_acl

        with tempfile.TemporaryDirectory() as raw:
            vault = self._windows_transition_vault(retirement_fixture_root(raw))
            manifest_id = "1" * 64
            pending = {"status": "pending", "transition_id": "2" * 64}
            ready = {"status": "ready", "cleanup_hash": "3" * 64}
            prove_acl = files._win32_acl_private

            def refuse_new_file(handle, me, trusted, *, protected=False):
                return not protected and prove_acl(handle, me, trusted)

            with cleanup_transition_gate(vault, manifest_id):
                journal, absent, _ = cleanup_transition_state(vault, manifest_id)
                pinned = set_cleanup_transition_state(journal, absent, manifest_id, **pending)
                original = journal.read_bytes()
                before = set(vault.iterdir())
                with (
                    mock.patch.object(files, "_win32_acl_private", side_effect=refuse_new_file),
                    self.assertRaises(ContractError) as write_refusal,
                ):
                    set_cleanup_transition_state(journal, pinned, manifest_id, **ready)
                self.assertEqual(write_refusal.exception.code, "privacy-unproven")
                self.assertEqual(journal.read_bytes(), original)
                self.assertEqual(set(vault.iterdir()), before)

                fixture_acl = native_file_acl(journal, world_rights="ReadAttributes")
                require_private_directory(vault)
                with self.assertRaises(ContractError) as read_refusal:
                    cleanup_transition_state(vault, manifest_id)
                self.assertEqual(read_refusal.exception.code, "privacy-unproven")
                with self.assertRaises(ContractError) as update_refusal:
                    set_cleanup_transition_state(journal, pinned, manifest_id, **ready)
                self.assertEqual(update_refusal.exception.code, "privacy-unproven")
                self.assertTrue(native_file_acl(journal) == fixture_acl, "refusal changed the fixture's DACL")

            self.assertEqual(journal.read_bytes(), original)
            self.assertEqual(list(vault.iterdir()), [journal])

    @unittest.skipUnless(os.name == "nt", "requires native Windows cutover")
    def test_windows_transition_journal_compensates_or_retains_on_cutover_failure(self) -> None:
        import sbtd_retirement_permissions as permissions
        from sbtd_cleanup_upgrade import cleanup_transition_gate, cleanup_transition_state, set_cleanup_transition_state
        from sbtd_migration_files import RetainedObjectError

        manifest_id = "1" * 64
        pending = {"status": "pending", "transition_id": "2" * 64}
        ready = {"status": "ready", "cleanup_hash": "3" * 64}
        rename, delete = permissions._rename_handle, permissions._delete_handle
        for failure in ("publication", "occupied", "disposal"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as raw:
                vault = self._windows_transition_vault(retirement_fixture_root(raw))
                occupant = vault / "fixture-occupant.json"
                foreign = {"fixture": "occupied"}
                if failure == "occupied":
                    save_document(occupant, foreign, private_root=vault)
                    occupant_id = permissions.file_identity(occupant)
                attempted_publication = False
                with cleanup_transition_gate(vault, manifest_id):
                    journal, absent, _ = cleanup_transition_state(vault, manifest_id)
                    pinned = set_cleanup_transition_state(journal, absent, manifest_id, **pending)
                    original = journal.read_bytes()
                    original_id = permissions.file_identity(journal)

                    def rename_with_fixture_refusal(handle, destination):
                        nonlocal attempted_publication
                        if destination == journal and not attempted_publication:
                            # Inject only at an already vacant, disposable destination.
                            self.assertFalse(journal.exists())
                            attempted_publication = True
                            if failure == "publication":
                                raise OSError("fixture publication refusal")
                            if failure == "occupied":
                                occupant.rename(journal)
                        rename(handle, destination)

                    def delete_with_fixture_refusal(handle, *, read_only):
                        if failure == "disposal":
                            raise OSError("fixture disposition refusal")
                        delete(handle, read_only=read_only)

                    with (
                        mock.patch.object(permissions, "_rename_handle", side_effect=rename_with_fixture_refusal),
                        mock.patch.object(permissions, "_delete_handle", side_effect=delete_with_fixture_refusal),
                        self.assertRaises(ContractError) as caught,
                    ):
                        set_cleanup_transition_state(journal, pinned, manifest_id, **ready)

                if failure == "publication":
                    self.assertEqual(caught.exception.code, "write-failed")
                    self.assertEqual(cleanup_transition_state(vault, manifest_id)[1:], (
                        pinned, {"manifest_id": manifest_id, **pending},
                    ))
                    self.assertEqual(permissions.file_identity(journal), original_id)
                    self.assertEqual(list(vault.iterdir()), [journal])
                    continue

                self.assertIsInstance(caught.exception, RetainedObjectError)
                held = journal.with_name(journal.name + ".original")
                self.assertEqual(caught.exception.retained_refs, [{"path": str(held), "state": pinned}])
                self.assertEqual(held.read_bytes(), original)
                self.assertEqual(permissions.file_identity(held), original_id)
                assert_private_file(held)
                self.assertEqual(set(vault.iterdir()), {journal, held})
                with self.assertRaises(RetainedObjectError):
                    cleanup_transition_state(vault, manifest_id)
                if failure == "occupied":
                    self.assertEqual(journal.read_bytes(), canonical_json_bytes(foreign))
                    self.assertEqual(permissions.file_identity(journal), occupant_id)
                    journal.rename(occupant)
                    self.assertFalse(journal.exists())
                    with self.assertRaises(RetainedObjectError):
                        cleanup_transition_state(vault, manifest_id)
                    # Even a caller that skips the reader must not treat this as a first write.
                    with (
                        cleanup_transition_gate(vault, manifest_id),
                        self.assertRaisesRegex(RetainedObjectError, r"preserve .*\.original sibling and reconcile"),
                    ):
                        set_cleanup_transition_state(journal, absent, manifest_id, **ready)
                    self.assertEqual(set(vault.iterdir()), {occupant, held})
                else:
                    self.assertEqual(journal.read_bytes(), canonical_json_bytes({"manifest_id": manifest_id, **ready}))
                    assert_private_file(journal)

    @unittest.skipUnless(os.name == "nt", "requires native Windows exclusive staging")
    def test_windows_transition_journal_preserves_occupied_stage_name(self) -> None:
        import sbtd_migration_files as files
        from sbtd_cleanup_upgrade import cleanup_transition_gate, cleanup_transition_state, set_cleanup_transition_state

        with tempfile.TemporaryDirectory() as raw:
            vault = self._windows_transition_vault(retirement_fixture_root(raw))
            manifest_id = "1" * 64
            pending = {"status": "pending", "transition_id": "2" * 64}
            token = "a" * 32
            foreign = vault / (".sbtd-migration-" + token)
            foreign_ref = save_document(foreign, {"fixture": "foreign stage"}, private_root=vault)
            with cleanup_transition_gate(vault, manifest_id):
                journal, absent, _ = cleanup_transition_state(vault, manifest_id)
                pinned = set_cleanup_transition_state(journal, absent, manifest_id, **pending)
                with (
                    mock.patch.object(files.secrets, "token_hex", return_value=token),
                    self.assertRaises(ContractError) as caught,
                ):
                    set_cleanup_transition_state(journal, pinned, manifest_id, status="ready", cleanup_hash="3" * 64)
            self.assertEqual(caught.exception.code, "state-conflict")
            self.assertEqual(cleanup_transition_state(vault, manifest_id)[1:], (
                pinned, {"manifest_id": manifest_id, **pending},
            ))
            self.assertEqual(snapshot(foreign), foreign_ref["state"])
            self.assertEqual(set(vault.iterdir()), {journal, foreign})

    @unittest.skipUnless(os.name == "nt", "requires native Windows checkpoint handles")
    def test_windows_transition_journal_refuses_late_candidate_proof_failure(self) -> None:
        from contextlib import contextmanager

        import sbtd_migration_files as files
        import sbtd_retirement_permissions as permissions
        from sbtd_cleanup_upgrade import cleanup_transition_gate, cleanup_transition_state, set_cleanup_transition_state

        manifest_id = "1" * 64
        pending = {"manifest_id": manifest_id, "status": "pending", "transition_id": "2" * 64}
        ready = {"status": "ready", "cleanup_hash": "3" * 64}
        create_stage, open_entry = files._create_private_windows_file, files._win32_open_entry
        rename = permissions._rename_handle
        api = files._win32()
        read_acl = api.GetSecurityInfo
        for failure in ("staged-acl", "published-acl", "published-name"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as raw:
                vault = self._windows_transition_vault(retirement_fixture_root(raw))
                other = vault / "independent.json"
                if failure == "published-name":
                    other_ref = save_document(other, {"manifest_id": manifest_id, **ready}, private_root=vault)
                    other_id = permissions.file_identity(other)
                stage = None
                published = False
                with cleanup_transition_gate(vault, manifest_id):
                    journal, absent, _ = cleanup_transition_state(vault, manifest_id)
                    pinned = set_cleanup_transition_state(
                        journal, absent, manifest_id, status="pending", transition_id=pending["transition_id"],
                    )
                    original_id = permissions.file_identity(journal)

                    @contextmanager
                    def remember_stage(path):
                        nonlocal stage
                        with create_stage(path) as stage:
                            yield stage

                    def refuse_candidate_acl(handle, *args):
                        if failure == ("published-acl" if published else "staged-acl"):
                            if stage is not None and handle == stage[0] and os.fstat(stage[1]).st_size:
                                return 5  # ERROR_ACCESS_DENIED; no ACL or content is changed.
                        return read_acl(handle, *args)

                    def record_publication(handle, destination):
                        nonlocal published
                        rename(handle, destination)
                        if stage is not None and handle == stage[0] and destination == journal:
                            published = True

                    def observe_name(path, access, *, directory):
                        if failure == "published-name" and published and path.name == journal.name:
                            # Return a real, different fixture handle with the same bytes, without swapping names.
                            path = other
                        return open_entry(path, access, directory=directory)

                    with (
                        mock.patch.object(files, "_create_private_windows_file", side_effect=remember_stage),
                        mock.patch.object(api, "GetSecurityInfo", side_effect=refuse_candidate_acl),
                        mock.patch.object(permissions, "_rename_handle", side_effect=record_publication),
                        mock.patch.object(files, "_win32_open_entry", side_effect=observe_name),
                        self.assertRaises(ContractError) as refusal,
                    ):
                        set_cleanup_transition_state(journal, pinned, manifest_id, **ready)

                if failure == "staged-acl":
                    self.assertFalse(published)
                    self.assertEqual(refusal.exception.code, "privacy-unproven")
                    self.assertEqual(cleanup_transition_state(vault, manifest_id)[1:], (pinned, pending))
                    self.assertEqual(permissions.file_identity(journal), original_id)
                    self.assertEqual(list(vault.iterdir()), [journal])
                    continue

                self.assertTrue(published)
                held = journal.with_name(journal.name + ".original")
                self.assertIsInstance(refusal.exception, files.RetainedObjectError)
                self.assertEqual(refusal.exception.retained_refs, [{"path": str(held), "state": pinned}])
                self.assertEqual(held.read_bytes(), canonical_json_bytes(pending))
                self.assertEqual(permissions.file_identity(held), original_id)
                assert_private_file(held)
                with self.assertRaises(files.RetainedObjectError):
                    cleanup_transition_state(vault, manifest_id)
                if failure == "published-name":
                    self.assertEqual(snapshot(other), other_ref["state"])
                    self.assertEqual(permissions.file_identity(other), other_id)

    def _windows_v2_vendor_cleanup(
        self, mode, base, built, manifest, checked_path, confirmation, plan_path, receipt_path,
    ):
        from dataclasses import replace
        from functools import partial
        from subprocess import CompletedProcess

        import sbtd_trellis_uninstall as vendor
        import sbtd_windows_cleanup_tree as native_tree
        from sbtd_cleanup_upgrade import check_cleanup_original
        from sbtd_recovery import apply_recovery, plan_recovery
        from tests.test_sbtd_retirement import native_file_acl

        roots = tuple(built["roots"])
        first, second = (root / ".trellis" for root in roots)
        trees = (first, second)
        vault = Path(manifest["payload"]["backup_root"])
        cleanup_base = vault / manifest["manifest_id"] / "cleanup"
        scopes = {tree: cleanup_base / resource_id("directory", str(tree)) for tree in trees}
        observed = {tree: snapshot(tree) for tree in trees}
        member = Path("workspace/dev01/journal-1.md")
        descriptors = {tree: native_file_acl(tree / member) for tree in trees}
        for scope in scopes.values():
            migration._prepare_backup_parent(scope, vault)
            self._windows_transition_vault(scope.parent, name=scope.name)
            dacl = native_file_acl(scope).split("D:", 1)[1]
            self.assertTrue(dacl.startswith("P") and dacl.partition("(")[2].startswith("A;;FA;;;"))

        package = base / "vendor-fixture"
        cli = package / "bin/trellis.js"
        node = package / "node.exe"
        for path in (cli, node, *(package / relative for relative in vendor._PLANNER_MODULES)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"inert vendor fixture\n")
        (package / "package.json").write_text(json.dumps({
            "name": vendor.TRELLIS_PACKAGE_NAME, "version": vendor.SUPPORTED_TRELLIS_VERSIONS[0],
        }), encoding="utf-8")
        planner = json.dumps({
            "status": "ok", "deletions": [], "modifications": [], "pruned_keys": [],
            "platforms": [], "pruned_dirs": [], "remove_trellis_dir": True,
        })
        launched = []
        late = first / "workspace/dev01/saved-draft.md"
        draft = b"synthetic operator draft\n"
        edited_sidecar = b'{"fixture":"later private metadata"}\n'
        retained_asset = first.parent / ".sbtd/developer"
        retained_edit = b"name=laterfixture\n"
        refuse_launch = mode in ("late-live", "late-sidecar", "late-retained")
        retrying = False

        def run(command, *, cwd, **_):
            root = Path(cwd)
            self.assertIn(root, roots)
            if command[0] == str(node):
                return CompletedProcess(command, 0, planner, "")
            self.assertEqual(command[0], str(cli))
            if command[1:] == ["uninstall", "--dry-run"]:
                return CompletedProcess(command, 0, "Will be deleted (1 entries):\n  - .trellis/\n", "")
            self.assertEqual(command[1:], ["uninstall", "-y"])
            self.assertFalse(refuse_launch, "stale proof must not reach vendor launch")
            tree = root / ".trellis"
            launched.append(tree)
            if tree == second and not retrying:
                return CompletedProcess(command, 1, "", "fixture declined without changes")
            shutil.rmtree(tree)
            return CompletedProcess(command, int(tree == second and mode == "partial"), "", "")

        execute_vendor = vendor.execute_trellis_uninstall

        def unexpected_command(*_args, **_kwargs):
            self.fail("unbound originals must not reach vendor execution or its replay")

        def execute(root, prepared, backup_root, **kwargs):
            runner = run
            if mode == "late-live":
                original = Path(kwargs["windows_transition"].backup_ref["path"])
                collect = native_tree._collect
                authority = kwargs["before_execute"]
                checking_authority = False

                def check_authority():
                    nonlocal checking_authority
                    checking_authority = True
                    try:
                        authority()
                    finally:
                        checking_authority = False

                def save_during_original_read(path, **options):
                    members = collect(path, **options)
                    if path == original and not checking_authority:
                        late.write_bytes(draft)
                    return members

                kwargs["before_execute"] = check_authority
                with mock.patch.object(native_tree, "_collect", side_effect=save_during_original_read):
                    return execute_vendor(root, prepared, backup_root, runner=run, **kwargs)
            if mode == "late-sidecar":
                ref = Path(kwargs["windows_transition"].backup_ref["path"])
                sidecar = ref.with_name(ref.name + ".windows-tree.json")
                replays = 0

                def edit_after_replay(command, **options):
                    nonlocal replays
                    result = run(command, **options)
                    if command[0] == str(node):
                        replays += 1
                        if replays == 2:
                            sidecar.write_bytes(edited_sidecar)
                    return result

                runner = edit_after_replay
            if mode == "late-retained":
                recheck = native_tree._recheck_cutover

                def observe_operator_save(path, *args, **options):
                    recheck(path, *args, **options)
                    if path == first:
                        retained_asset.write_bytes(retained_edit)

                with mock.patch.object(native_tree, "_recheck_cutover", side_effect=observe_operator_save):
                    return execute_vendor(root, prepared, backup_root, runner=run, **kwargs)
            if Path(root) == second.parent and mode == "partial" and not retrying:
                selected = kwargs["windows_transition"]
                old = migration._source_backup_paths(manifest)[str(second)]
                kwargs["windows_transition"] = replace(selected, backup_ref={
                    **selected.backup_ref, "path": str(old),
                })
                runner = unexpected_command
            return execute_vendor(root, prepared, backup_root, runner=runner, **kwargs)

        def cleanup(*, previous=None, transition=None):
            return migration.cleanup_migration(
                built["manifest_path"], built["apply_path"], built["deployment_path"], checked_path,
                upgrade_plan_path=plan_path, upgrade_receipt_path=receipt_path, previous_receipt_path=previous,
                confirm_cleanup=None if transition is None else confirmation,
                confirm_cleanup_transition=None if transition is None else transition["transition_id"],
            )

        def original(tree, transition):
            effect = next(row for row in transition["payload"]["effects"] if row["target"] == str(tree))
            path = scopes[tree] / f"transition-{transition['transition_id']}" / "original"
            ref = {"path": str(path), "state": observed[tree]}
            check_cleanup_original(ref, effect["permissions_before"], private_root=vault)
            assert_private_file(path / member)
            return ref

        def receipt_path_for(envelope):
            receipt = envelope["migration"]["cleanup_receipt"]
            self.assertEqual(receipt["schema_version"], 2)
            return receipt, built["evidence"] / f"cleanup-{receipt['cleanup_id']}.json"

        with (
            mock.patch.object(vendor, "prepare_trellis_uninstall", partial(
                vendor.prepare_trellis_uninstall, which={"tl": str(cli), "node": str(node)}.get, runner=run,
            )),
            mock.patch.object(vendor, "execute_trellis_uninstall", side_effect=execute),
            mock.patch.object(vendor, "backup_reference", side_effect=AssertionError("Windows v2 recopied a vendor tree")),
        ):
            preview, code = cleanup()
            self.assertEqual(code, 2, preview)
            initial = preview["migration"]["cleanup_transition"]
            result, code = cleanup(transition=initial)
            self.assertEqual((code, result["status"]), (5, "failed"), result)
            if refuse_launch:
                self.assertEqual(launched, [])
                receipt, _ = receipt_path_for(result)
                row = migration._result_index(receipt)[scopes[first].name]
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["error"].split(";", 1)[0], "state-conflict")
                self.assertEqual(snapshot(second), observed[second])
                if mode == "late-live":
                    self.assertEqual(late.read_bytes(), draft)
                    original(first, initial)
                elif mode == "late-sidecar":
                    self.assertEqual(snapshot(first), observed[first])
                    backup = scopes[first] / f"transition-{initial['transition_id']}" / "original"
                    self.assertEqual(snapshot(backup), observed[first])
                    self.assertEqual(backup.with_name("original.windows-tree.json").read_bytes(), edited_sidecar)
                else:
                    self.assertEqual(retained_asset.read_bytes(), retained_edit)
                    self.assertEqual(snapshot(first), observed[first])
                    original(first, initial)
                return
            self.assertEqual(launched, [first, second] if mode == "retry" else [first])
            self.assertEqual(snapshot(second), observed[second])
            prior, prior_path = receipt_path_for(result)
            first_ref, unused_ref = (original(tree, initial) for tree in trees)
            first_row = migration._result_index(prior)[scopes[first].name]
            second_row = migration._result_index(prior)[scopes[second].name]
            self.assertEqual(first_row["backup_ref"], first_ref)
            self.assertIsNone(second_row["backup_ref"])
            error, _, retained = second_row["error"].partition("; retained=")
            self.assertEqual(error, "vendor-uninstall-failed" if mode == "retry" else "binding-violation")
            refs = json.loads(retained)
            self.assertEqual([ref for ref in refs if ref["state"]["type"] == "directory"], [unused_ref])

            retry, code = cleanup(previous=prior_path)
            self.assertEqual(code, 2, retry)
            selected = retry["migration"]["cleanup_transition"]
            self.assertNotEqual(selected["transition_id"], initial["transition_id"])
            retrying = True
            result, code = cleanup(previous=prior_path, transition=selected)
            self.assertEqual((code, result["status"]), (5, "failed") if mode == "partial" else (0, "cleaned"), result)
            self.assertEqual(launched.count(first), 1)
            self.assertEqual(launched[-1], second)
            latest, latest_path = receipt_path_for(result)
            if mode == "partial":
                with self.assertRaises(ContractError) as refused:
                    cleanup(previous=latest_path)
                self.assertEqual(refused.exception.code, "unsafe-retry")

        second_ref = original(second, selected)
        rows = migration._result_index(latest)
        self.assertEqual(rows[scopes[first].name]["backup_ref"], first_ref)
        self.assertEqual(rows[scopes[second].name]["backup_ref"], second_ref)
        self.assertFalse(any(tree.exists() for tree in trees))
        for tree, expected in (
            (first, [(first_ref, "removed")]),
            (second, ([(unused_ref, "failed")] if mode == "retry" else []) +
             [(second_ref, "partial" if mode == "partial" else "removed")]),
        ):
            outcomes = []
            for attempt in scopes[tree].iterdir():
                if attempt.name.startswith("transition-"):
                    self.assertCountEqual([path.name for path in attempt.iterdir()], ["original", "original.windows-tree.json"])
                    continue
                evidence, = attempt.iterdir()
                assert_private_file(evidence)
                document = json.loads(evidence.read_bytes())
                row, = document["results"]
                self.assertEqual(row["path"], str(tree))
                outcomes.append((row["backup_ref"], document["status"]))
            self.assertCountEqual(outcomes, expected)

        planned, code = plan_recovery(
            built["manifest_path"], apply_receipt_path=built["apply_path"],
            deployment_evidence_path=built["deployment_path"], cleanup_receipt_path=latest_path,
            verification_path=checked_path, cleanup_upgrade_plan_path=plan_path, cleanup_upgrade_receipt_path=receipt_path,
        )
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        inverse = planned["recovery"]["plan"]
        restored_trees = (first,) if mode == "partial" else trees
        self.assertCountEqual(
            [step["backup_ref"] for step in inverse["payload"]["steps"]],
            [first_ref] if mode == "partial" else [first_ref, second_ref],
        )
        inverse_path = built["evidence"] / "vendor-recovery.json"
        save_document(inverse_path, inverse, private_root=built["evidence"])
        recovery_options = {}
        if mode == "retry":
            first_step = inverse["payload"]["steps"][0]
            original_path = Path(first_step["backup_ref"]["path"])
            restore_tree = native_tree.restore_tree
            open_entry = native_tree.win._file

            def fail_final_original_read(backup, target, permissions, *, before_publish, **options):
                checking_original = False
                sidecar = original_path.with_name(original_path.name + ".windows-tree.json")

                def guard():
                    nonlocal checking_original
                    before_publish()
                    checking_original = True

                def try_read(path, *args, **kwargs):
                    if checking_original and path == sidecar:
                        raise OSError("fixture could not reread the original proof")
                    return open_entry(path, *args, **kwargs)

                with mock.patch.object(native_tree.win, "_file", side_effect=try_read):
                    restore_tree(backup, target, permissions, before_publish=guard, **options)

            with mock.patch.object(native_tree, "restore_tree", side_effect=fail_final_original_read):
                refused, code = apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"])
            self.assertEqual((code, refused["status"]), (5, "failed"), refused)
            failure = refused["recovery"]["receipt"]
            row, = failure["payload"]["results"]
            self.assertEqual(row["step_id"], first_step["step_id"])
            self.assertIsNone(row["publication"])
            self.assertEqual(failure["payload"]["completed_step_ids"], [])
            self.assertEqual(list(built["evidence"].glob("recovery-publication-*.json")), [])
            self.assertFalse(any(tree.exists() for tree in trees))
            error, _, retained = row["error"].partition("; retained=")
            self.assertEqual(error, "operation-io-failed")
            reference, = json.loads(retained)
            stage = Path(reference["path"])
            self.assertEqual(snapshot(stage), first_step["restore_to"])
            self.assertEqual(require_private_directory(stage.parent), stage.parent)
            failed_tree = first if first_step["backup_ref"] == first_ref else second
            self.assertEqual(native_file_acl(stage / member), descriptors[failed_tree])
            self.assertEqual(snapshot(original_path), first_step["restore_to"])
            recovery_options["previous_receipt_path"] = built["evidence"] / f"recovery-{failure['receipt_id']}.json"

        restored, code = apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"], **recovery_options)
        self.assertEqual((code, restored["status"]), (2, "blocked") if mode == "partial" else (0, "restored"), restored)
        for tree in restored_trees:
            self.assertEqual(snapshot(tree), observed[tree])
            self.assertEqual(native_file_acl(tree / member), descriptors[tree])
        if mode == "partial":
            self.assertFalse(second.exists())

    def _darwin_direct_skill_backup(self, cleanup, options, confirmation, preview, vault, evidence) -> None:
        from sbtd_cleanup_upgrade import check_cleanup_original, observe_cleanup_tree
        from tests.test_sbtd_native_cleanup_privacy import _set_darwin_acl

        effects = preview["payload"]["effects"]
        before = {Path(row["target"]): row["before"] for row in effects}
        direct = next(row for row in effects if row["action"] == "remove")
        live = Path(direct["target"])
        original_dir = (
            vault / preview["payload"]["manifest_id"] / "cleanup" / direct["resource_id"]
            / f"transition-{preview['transition_id']}" / "original"
        )
        destination = original_dir / "later.md"
        open_file = os.open
        opened = []

        def create_with_unproved_acl(path, flags, mode=0o777, *, dir_fd=None):
            fd = open_file(path, flags, mode, dir_fd=dir_fd)
            if flags & os.O_EXCL and (
                path in (destination, str(destination)) or (
                    path == destination.name and dir_fd is not None
                    and os.path.samestat(os.fstat(dir_fd), original_dir.stat())
                )
            ):
                duplicate = os.dup(fd)
                self.addCleanup(os.close, duplicate)
                opened.append(duplicate)
                _set_darwin_acl(destination, "everyone deny writeextattr")
            return fd

        with mock.patch.object(os, "open", side_effect=create_with_unproved_acl):
            code, refused = cleanup(confirmation, *options, "--confirm-cleanup-transition", preview["transition_id"])
        rejected, = opened
        self.assertEqual(os.fstat(rejected).st_size, 0)
        self.assertFalse(destination.exists())
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        failed = refused["migration"]["cleanup_receipt"]
        self.assertEqual(failed["payload"]["shared_results"], [])
        self.assertTrue(all(not row["private_results"] for row in failed["payload"]["projects"]))
        self.assertEqual({path: snapshot(path) for path in before}, before)

        failed_path = evidence / f"cleanup-{failed['cleanup_id']}.json"
        resume = [*options, "--cleanup-receipt", str(failed_path)]
        code, checked = cleanup(None, *resume)
        self.assertEqual((code, checked["status"]), (2, "blocked"), checked)
        next_preview = checked["migration"]["cleanup_transition"]
        code, cleaned = cleanup(confirmation, *resume, "--confirm-cleanup-transition", next_preview["transition_id"])
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        results = cleaned["migration"]["cleanup_receipt"]["payload"]["shared_results"]
        result = next(row for row in results if row["resource_id"] == direct["resource_id"])
        self.assertEqual(result["status"], "succeeded")
        self.assertFalse(live.exists())
        check_cleanup_original(result["backup_ref"], direct["permissions_before"], private_root=vault)
        retained = Path(result["backup_ref"]["path"]) / destination.name
        self.assertEqual(retained.read_bytes(), b"preserve this original\n")
        held = retained.parent.with_name("original-held")
        self.assertEqual(observe_cleanup_tree(held, direct["before"]), direct["permissions_before"])

    def _released_batch_cleanup_after_native_hop(
        self, *, retained_package: bool, partial_vendor: str | None = None, partial_shared: bool = False,
        check_no_touch: bool = False, check_windows_privacy: bool = False,
        journal_disposal: str | None = None, windows_vendor: str | None = None, darwin_direct_backup: bool = False,
        preparation_fault: bool = False,
    ) -> None:
        import onboard_contracts as contracts
        from contextlib import nullcontext
        from onboard import main as onboard_main
        from sbtd_cleanup_legacy import plan_reset_retirement
        from sbtd_recovery import apply_recovery, plan_recovery
        from onboard_contracts import load_document
        from sbtd_cleanup_upgrade import cleanup_transition_state, set_cleanup_transition_state
        from tests.test_sbtd_migration_rc3_graft import build_completed_historical, released_verification, _verify

        with tempfile.TemporaryDirectory(prefix="rc2-cleanup-hop-") as raw:
            base = retirement_fixture_root(raw)
            skills = base / "skills"
            installed = base / "released-source" if retained_package else skills / "sbtd-workflow-onboard"
            # The measured old layout is inert. Keep the released policy bytes
            # and receipt shape; never import or execute the old Graft scripts.
            for relative in (
                *migration._HISTORICAL_RUNTIME_FILES, "SKILL.md", "upgrade.schema.json",
                "scripts/sbtd_language_tooling.py",  # Shipped but not fingerprinted in rc.2.
                "scripts/sbtd_cleanup_upgrade.py", "scripts/sbtd_upgrade.py",
                "scripts/sbtd_upgrade_inventory.py", "scripts/sbtd_upgrade_paths.py",
            ):
                path = installed / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                original = PACKAGE / relative
                path.write_bytes(original.read_bytes() if original.is_file() else b"# inert archived path\n")
            (installed / "assets/graft-build-policy.json").write_bytes(
                b'{"schema_version":1,"package":"@nanonets/graft","version":"0.29.0","graph_directory":"graft",'
                b'"build_args":["build",".","--no-gitignore","--no-ignore"],'
                b'"wiring_opts":{"global":false,"mcp":false,"hooks":false,"statusline":false},'
                b'"llm":false,"cloud":false}\n'
            )
            prior = migration._runtime_versions_at(installed, cleanup_upgrade=True, historical=True)
            built = build_completed_historical(
                base, predecessor=prior["onboard"], drift=False,
                codex_registration=retained_package, omp_inherited_package=installed if retained_package else None,
                retained_legacy_skills=partial_shared or darwin_direct_backup,
                untouched_template=(installed / "templates/agents/AGENTS.project.md").read_bytes() if check_no_touch else False,
            )
            if retained_package:
                installed = built["installed"]
                skills = installed.parent
            cleanup_targets = {root / ".trellis" for root in built["roots"]}
            shared_skills = (
                tuple(skills / name for name in ("trellis-channel", "trellis-workflow"))
                if partial_shared or darwin_direct_backup else ()
            )
            cleanup_targets.update(shared_skills)
            manifest = load_document(built["manifest_path"].read_bytes(), "manifest")
            apply = load_document(built["apply_path"].read_bytes(), "apply_receipt")
            deployment_raw = built["deployment_path"].read_bytes()
            deployment = load_document(deployment_raw, "deployment_evidence")
            historical = released_verification(manifest, apply, deployment, deployment_raw, verified_at=migration._now())
            checked_path = built["evidence"] / "rc2-verified.json"
            save_document(checked_path, historical, private_root=built["evidence"])
            home = Path(built["environment"]["HOME"])
            built["environment"].update(CLAUDE_CONFIG_DIR=str(home / ".claude"), AGENT_SKILLS_DIR=str(skills))
            hosts = [
                {
                    "id": platform, "platform": platform, "config_home": str(home / f".{platform}"),
                    "config": str(home / relative), "onboard_root": str(installed),
                    "skills_roots": [], "project_roots": [],
                    "runtime": {"python": None, "node": None, "cli": None},
                }
                for platform, relative in (("codex", ".codex/config.toml"), ("omp", ".omp/agent/mcp.json"))
            ]
            vault = require_private_directory(base / "native-upgrade-vault", create=True)
            scope = {"schema_version": 1, "skills_roots": [str(skills)], "hosts": hosts}
            if retained_package:
                # The inherited provider was retired by its own confirmed
                # operation, never by migration cleanup or by this upgrade.
                config = built["config"]
                retirement_vault = Path(manifest["payload"]["backup_root"])
                options = {
                    "selections": {
                        "host": "codex", "projects": [], "vault": str(retirement_vault),
                        "configs": [
                            {"role": "codex-mcp", "path": str(config)},
                            {"role": "codex-hooks", "path": str(config.with_name("hooks.json"))},
                        ],
                        "retiring_launchers": [],
                    },
                    "evidence": [{"kind": "operation-results", "path": str(built["codex_proof"])}],
                    "environ": built["environment"], "vault": retirement_vault, "standalone": True,
                }
                proposed = plan_reset_retirement(**options)
                self.assertEqual(proposed["status"], "planned", proposed)
                retired = plan_reset_retirement(**options, confirm=proposed["plan_id"])
                self.assertEqual(retired["status"], "cleaned", retired)
                self.assertEqual(config.read_bytes(), built["foreign_config"])
                scope["retirement_bindings"] = [[retired["plan_path"], retired["receipt_path"]]]
            with mock.patch.dict(os.environ, built["environment"]):
                inventory = build_inventory(scope, package_root=PACKAGE)
                scope["decisions"] = {row["target"]: "preserve" for row in inventory["resources"]}
                scope["decisions"][str(installed)] = "replace"
                plan = plan_upgrade(scope, vault, package_root=PACKAGE)
                receipt = apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["payload"]["status"], "complete", receipt)
            plan_path = vault / f"upgrade-plan-{plan['plan_id']}.json"
            receipt_path = vault / f"upgrade-receipt-{receipt['receipt_id']}.json"
            if os.name == "nt":
                for path in (
                    built["manifest_path"], built["apply_path"], built["deployment_path"],
                    built["pair"], built["public"], built["attestation"],
                    checked_path, plan_path, receipt_path,
                    *((built["codex_proof"],) if retained_package else ()),
                ):
                    assert_private_file(path)
                for directory in (built["evidence"], Path(manifest["payload"]["backup_root"]), vault):
                    self.assertEqual(require_private_directory(directory), directory)
            arguments = [
                str(PACKAGE / "scripts/onboard.py"), "migration", "--phase", "cleanup", "--json",
                "--manifest", str(built["manifest_path"]), "--apply-receipt", str(built["apply_path"]),
                "--deployment-evidence", str(built["deployment_path"]),
            ]
            hop = ["--upgrade-plan", str(plan_path), "--upgrade-receipt", str(receipt_path)]

            def cleanup(path, confirmation, *extra):
                consent = [] if confirmation is None else ["--confirm-cleanup", confirmation]
                with (
                    mock.patch.object(sys, "argv", [
                        *arguments, "--verification", str(path), *consent, *extra,
                    ]),
                    redirect_stdout(io.StringIO()) as output,
                ):
                    code = onboard_main()
                return code, json.loads(output.getvalue())

            journal_error = "fixture private journal I/O detail"

            def interrupt_journal(final_status, *, retain_original=False):
                def write_state(journal, state, manifest_id, **data):
                    if data["status"] != final_status:
                        return set_cleanup_transition_state(journal, state, manifest_id, **data)
                    if not retain_original:
                        raise OSError(journal_error)
                    if os.name == "nt":
                        import sbtd_retirement_permissions as permissions

                        with mock.patch.object(permissions, "_delete_handle", side_effect=OSError(journal_error)):
                            return set_cleanup_transition_state(journal, state, manifest_id, **data)

                    # Exercise the same consumer contract without claiming native Windows proof.
                    from sbtd_migration_files import _RetainedWindowsJournalError

                    original = json.loads(journal.read_bytes())
                    set_cleanup_transition_state(journal, state, manifest_id, **data)
                    held = journal.with_name(journal.name + ".original")
                    save_document(held, original, private_root=journal.parent, darwin_acl=True)
                    raise _RetainedWindowsJournalError(held) from OSError(journal_error)

                return mock.patch("sbtd_cleanup_upgrade.set_cleanup_transition_state", side_effect=write_state)

            transition_vault = Path(manifest["payload"]["backup_root"])

            def checkpoint():
                return cleanup_transition_state(transition_vault, manifest["manifest_id"])[1:]

            with (
                mock.patch.object(migration, "_PACKAGE", installed),
                mock.patch.object(onboard, "PROJECT_AGENTS_TEMPLATE", installed / "templates/agents/AGENTS.project.md"),
                mock.patch.dict(os.environ, built["environment"]),
                _fake_vendor_adapter() if windows_vendor is None else nullcontext(),
                mock.patch.dict(contracts._ARCHIVED_FILES, built["archive_digests"]),
                mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True)
                if retained_package else nullcontext(),
            ):
                if windows_vendor is not None:
                    self._windows_v2_vendor_cleanup(
                        windows_vendor, base, built, manifest, checked_path,
                        historical["verification_id"], plan_path, receipt_path,
                    )
                    return
                observed, code = _verify(built)
                self.assertEqual((code, observed["status"]), (3, "failed") if retained_package else (2, "not-verified"), observed)
                d7 = observed["migration"]["verification"]
                d7_path = built["evidence"] / "d7-observation.json"
                save_document(d7_path, d7, private_root=built["evidence"])
                before = snapshot(base)
                for path, confirmation, have_hop, reason in (
                    (checked_path, historical["verification_id"], False, "unsupported-in-rc.3"),
                    (checked_path, apply["apply_id"], True, "confirmation-required"),
                    (d7_path, d7["verification_id"], True, "unverified-input"),
                ):
                    with self.assertRaises(ContractError) as refused:
                        migration.cleanup_migration(
                            built["manifest_path"], built["apply_path"], built["deployment_path"],
                            path, confirm_cleanup=confirmation,
                            upgrade_plan_path=plan_path if have_hop else None,
                            upgrade_receipt_path=receipt_path if have_hop else None,
                        )
                    self.assertEqual(refused.exception.code, reason)
                    self.assertEqual(snapshot(base), before)
                retained = {
                    path: snapshot(path) for root in built["roots"]
                    for path in (root / "AGENTS.md", root / "graft")
                }
                old_package = next(
                    asset["state"] for asset in historical["payload"]["projects"][0]["retained_assets"]
                    if asset["path"] == str(installed)
                ) if retained_package else None
                installed_after = snapshot(installed)
                hop_raw = receipt_path.read_bytes()
                if retained_package:
                    code, refused = cleanup(checked_path, historical["verification_id"], *hop, "--confirm-cleanup-transition", "0" * 64)
                    self.assertEqual((code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                    self.assertEqual(snapshot(base), before)
                    receipt_path.write_bytes(hop_raw + b"\n")
                    tampered = snapshot(base)
                    code, invalid = cleanup(checked_path, None, *hop)
                    self.assertEqual((code, invalid["status"], invalid["migration"]), (2, "blocked", {}), invalid)
                    self.assertEqual(snapshot(base), tampered)
                    receipt_path.write_bytes(hop_raw)
                    from test_sbtd_migration_cleanup import _fake_prepare_trellis_uninstall

                    def with_extra_prune(root):
                        prepared = _fake_prepare_trellis_uninstall(root)
                        parent = root / ".codex/agents"
                        prepared["payload"]["resources"].append({
                            "kind": "vendor-prune-dir", "path": str(parent),
                            "before": snapshot(parent), "expected_after": {"type": "absent", "checksum": None},
                        })
                        return prepared

                    with _fake_vendor_adapter(prepare=with_extra_prune):
                        code, unsupported = cleanup(checked_path, None, *hop)
                    self.assertEqual((code, unsupported["status"], unsupported["migration"]), (2, "blocked", {}), unsupported)
                    self.assertIn("vendor-prune-dir", unsupported["reason"])
                    self.assertEqual(snapshot(base), before)
                    if sys.platform.startswith("linux"):
                        if preparation_fault:
                            self.fail("Linux cannot reach v2 original preparation; do not treat that as a passing receipt")
                        def no_cleanup(*args):
                            self.fail("unproven Linux metadata must not reach vendor execution")

                        with (
                            _fake_vendor_adapter(execute=no_cleanup),
                            mock.patch("sbtd_cleanup_upgrade.cleanup_transition_gate", side_effect=AssertionError("unproven proof acquired a writer lock")) as gate,
                        ):
                            code, refused = cleanup(checked_path, None, *hop)
                            self.assertEqual((code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                            self.assertIn("extended attributes", refused["reason"])
                            self.assertEqual(snapshot(base), before)
                            tree = built["roots"][1] / ".trellis"
                            journal = tree / "workspace/dev01/journal-1.md"
                            with journal.open("rb") as stream:
                                name = b"user.sbtd-isolated-proof"
                                original = b"isolated additional data"
                                os.setxattr(stream.fileno(), name, original)
                                try:
                                    code, refused = cleanup(
                                        checked_path, historical["verification_id"], *hop,
                                        "--confirm-cleanup-transition", "0" * 64,
                                    )
                                    self.assertEqual((code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                                    self.assertIn("extended attributes", refused["reason"])
                                    self.assertEqual(os.getxattr(stream.fileno(), name), original)
                                    self.assertEqual(snapshot(base), before)
                                finally:
                                    os.removexattr(stream.fileno(), name)
                            gate.assert_not_called()
                        return
                    code, preview = cleanup(checked_path, None, *hop)
                    self.assertEqual((code, preview["status"]), (2, "blocked"), preview)
                    self.assertIn("cleanup_transition", preview["migration"], preview)
                    self.assertIn("before removal", preview["reason"])
                    proof = preview["migration"]["cleanup_transition"]
                    if check_windows_privacy:
                        from tests.test_sbtd_retirement import native_file_acl

                        member = built["roots"][1] / ".trellis/workspace/dev01/journal-1.md"
                        acl = native_file_acl(member, world_rights="ReadData")
                        baseline = snapshot(base)
                        with mock.patch("sbtd_cleanup_upgrade.cleanup_transition_gate") as gate:
                            for consent, args in (
                                (None, hop),
                                (historical["verification_id"], [*hop, "--confirm-cleanup-transition", proof["transition_id"]]),
                            ):
                                code, refused = cleanup(checked_path, consent, *args)
                                self.assertEqual((code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                                self.assertIn("staging privacy", refused["reason"])
                        gate.assert_not_called()
                        self.assertEqual(snapshot(base), baseline)
                        self.assertEqual(native_file_acl(member), acl)
                        self.assertTrue(all(path.is_dir() for path in cleanup_targets))
                        return
                    declared = proof["payload"]
                    self.assertEqual(declared["before"], {"path": str(installed), "state": old_package})
                    self.assertEqual(declared["after"], {"path": str(installed), "state": installed_after})
                    self.assertEqual({Path(row["target"]) for row in declared["effects"]}, cleanup_targets)
                    if os.name == "nt":
                        self.assertEqual({row["permissions_before"]["kind"] for row in declared["effects"]}, {"windows-dacl"})
                    self.assertEqual(snapshot(base), before)
                    if preparation_fault:
                        self._assert_v2_original_preparation_failure(
                            cleanup, checked_path, historical["verification_id"], hop, proof,
                            built, cleanup_targets, plan_path, receipt_path,
                        )
                        return
                    if darwin_direct_backup:
                        self._darwin_direct_skill_backup(
                            lambda confirmation, *extra: cleanup(checked_path, confirmation, *extra),
                            hop, historical["verification_id"], proof, transition_vault, built["evidence"],
                        )
                        return
                    if journal_disposal is not None:
                        journal, _, _ = cleanup_transition_state(transition_vault, manifest["manifest_id"])
                        held = journal.with_name(journal.name + ".original")
                        disposing_cleanup = journal_disposal == "cleanup"
                        with interrupt_journal("ready", retain_original=True) if disposing_cleanup else nullcontext():
                            code, failed = cleanup(
                                checked_path, historical["verification_id"], *hop,
                                "--confirm-cleanup-transition", proof["transition_id"],
                            )
                        receipt_file, = built["evidence"].glob("cleanup-*.json")
                        mode, pending_status, final_status = "migration", "pending", "ready"
                        if not disposing_cleanup:
                            self.assertEqual((code, failed["status"]), (0, "cleaned"), failed)
                            planned, code = plan_recovery(
                                built["manifest_path"], apply_receipt_path=built["apply_path"],
                                deployment_evidence_path=built["deployment_path"], cleanup_receipt_path=receipt_file,
                                verification_path=checked_path, cleanup_upgrade_plan_path=plan_path,
                                cleanup_upgrade_receipt_path=receipt_path,
                            )
                            self.assertEqual((code, planned["status"]), (0, "planned"), planned)
                            inverse = planned["recovery"]["plan"]
                            inverse_path = built["evidence"] / "cleanup-recovery.json"
                            save_document(inverse_path, inverse, private_root=built["evidence"])
                            with interrupt_journal("recovery", retain_original=True):
                                failed, code = apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"])
                            receipt_file, = (
                                path for path in built["evidence"].glob("recovery-*.json")
                                if not path.name.startswith("recovery-publication-")
                            )
                            mode, pending_status, final_status = "recovery", "recovery-pending", "recovery"
                            self.assertIsNone(failed["receipt_id"])
                        self.assertEqual((code, failed["status"], failed[mode]), (5, "failed", {}), failed)
                        self.assertEqual(failed["manifest_id"], manifest["manifest_id"])
                        self.assertEqual({project["status"] for project in failed["projects"]}, {"failed"})
                        self.assertIn("receipt saved", failed["reason"])
                        self.assertIn("retained original", failed["reason"])
                        guidance = failed["nextStep"]
                        self.assertIn(f"Preserve the canonical journal at {journal}", guidance)
                        self.assertIn(str(held), guidance)
                        self.assertIn(f"Preserve the saved receipt at {receipt_file}", guidance)
                        self.assertIn("Reconcile the journal and its retained original before retrying", guidance)
                        self.assertNotIn(f"--{journal_disposal}-receipt", guidance)
                        self.assertNotIn(journal_error, json.dumps(failed))

                        receipt_hash = snapshot(receipt_file)["checksum"]
                        pending = json.loads(held.read_bytes())
                        live = json.loads(journal.read_bytes())
                        self.assertEqual((pending["status"], pending["receipt_hash"]), (pending_status, receipt_hash))
                        self.assertEqual((live["status"], live[f"{journal_disposal}_hash"]), (final_status, receipt_hash))
                        if os.name == "nt":
                            for path in (journal, held, receipt_file):
                                assert_private_file(path)
                        return
                    first_root, second_root = built["roots"]
                    first_tree = first_root / ".trellis"
                    old_original = migration._source_backup_paths(manifest)[str(first_tree)]
                    modes = {}
                    if sys.platform == "darwin":
                        journal = "workspace/dev01/journal-1.md"
                        later_tree = second_root / ".trellis"
                        nested = (later_tree / journal).parent
                        if not partial_vendor and not partial_shared:
                            from sbtd_cleanup_upgrade import observe_cleanup_tree

                            with tempfile.TemporaryDirectory(dir=base.parent) as scratch:
                                directory = Path(scratch).resolve()
                                name = r"draft:team\notes.md"
                                (directory / name).write_bytes(b"a valid POSIX directory member")
                                state = snapshot(directory)
                                permissions = observe_cleanup_tree(directory, state)
                                effect = {**declared["effects"][0], "before": state, "permissions_before": permissions}
                                named = contracts.seal_document("cleanup_transition", {**declared, "effects": [effect]})
                                self.assertIn(name, named["payload"]["effects"][0]["permissions_before"]["entries"])
                                windows = {"kind": "windows-dacl", "entries": {".": "0" * 64, name: "1" * 64}}
                                with self.assertRaisesRegex(ContractError, "unsafe directory member"):
                                    contracts.seal_document(
                                        "cleanup_transition",
                                        {**declared, "effects": [{**effect, "permissions_before": windows}]},
                                    )
                                for unsafe in ("../outside", "/absolute", "empty//component", "nul\x00name"):
                                    with self.subTest(unsafe=unsafe), self.assertRaises(ContractError):
                                        changed = {
                                            **permissions,
                                            **{key: {".": permissions[key]["."], unsafe: permissions[key][name]}
                                               for key in ("entries", "identities")},
                                            "provenance": {},
                                        }
                                        contracts.seal_document(
                                            "cleanup_transition",
                                            {**declared, "effects": [{**effect, "permissions_before": changed}]},
                                        )

                            for relative in (".", journal):
                                with self.subTest(replaced=relative), tempfile.TemporaryDirectory(dir=base.parent) as scratch:
                                    member = first_tree / relative
                                    source = member.stat()
                                    spare, held = Path(scratch) / "copy", Path(scratch) / "original"
                                    if member.is_dir():
                                        shutil.copytree(member, spare)
                                    else:
                                        shutil.copy2(member, spare)
                                    member.rename(held)
                                    try:
                                        spare.rename(member)
                                        self.assertFalse(os.path.samestat(source, member.stat()))
                                        self.assertEqual(snapshot(base), before)
                                        with mock.patch("sbtd_cleanup_upgrade.cleanup_transition_gate") as gate:
                                            code, changed = cleanup(checked_path, None, *hop)
                                            self.assertEqual((code, changed["status"]), (2, "blocked"), changed)
                                            other = changed["migration"]["cleanup_transition"]
                                            self.assertNotEqual(other["transition_id"], proof["transition_id"])
                                            old, new = (
                                                next(row["permissions_before"] for row in document["payload"]["effects"]
                                                     if row["target"] == str(first_tree))
                                                for document in (proof, other)
                                            )
                                            self.assertEqual(old["entries"], new["entries"])
                                            self.assertEqual(old["provenance"], new["provenance"])
                                            self.assertEqual(old["identities"].keys(), old["entries"].keys())
                                            self.assertNotEqual(old["identities"][relative], new["identities"][relative])
                                            code, refused = cleanup(
                                                checked_path, historical["verification_id"], *hop,
                                                "--confirm-cleanup-transition", proof["transition_id"],
                                            )
                                        gate.assert_not_called()
                                        self.assertEqual((code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                                        self.assertIn("confirmation", refused["reason"])
                                        self.assertEqual(snapshot(base), before)
                                    finally:
                                        if member.exists():
                                            member.rename(spare)
                                        held.rename(member)
                        with (later_tree / journal).open("rb") as stream:
                            import ctypes

                            libc = ctypes.CDLL(None, use_errno=True)
                            libc.fsetxattr.argtypes = (
                                ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int,
                            )
                            libc.fremovexattr.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
                            libc.fgetxattr.argtypes = libc.fsetxattr.argtypes
                            libc.fgetxattr.restype = ctypes.c_ssize_t
                            name = b"com.apple.ResourceFork"
                            contents = b"isolated resource fork"
                            self.assertEqual(libc.fsetxattr(stream.fileno(), name, contents, len(contents), 0, 0), 0)
                            try:
                                self.assertEqual(snapshot(base), before)
                                for confirmation, options in (
                                    (None, hop),
                                    (historical["verification_id"], [*hop, "--confirm-cleanup-transition", proof["transition_id"]]),
                                ):
                                    code, refused = cleanup(checked_path, confirmation, *options)
                                    self.assertEqual((code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                                    self.assertIn("extended", refused["reason"])
                                    readback = ctypes.create_string_buffer(len(contents))
                                    self.assertEqual(libc.fgetxattr(stream.fileno(), name, readback, len(contents), 0, 0), len(contents))
                                    self.assertEqual(readback.raw, contents)
                                    self.assertEqual(snapshot(base), before)
                            finally:
                                self.assertEqual(libc.fremovexattr(stream.fileno(), name, 0), 0)
                        original_mode = stat.S_IMODE(nested.stat().st_mode)
                        nested.chmod(original_mode & ~0o222)
                        try:
                            for confirmation, options in (
                                (None, hop),
                                (historical["verification_id"], [*hop, "--confirm-cleanup-transition", proof["transition_id"]]),
                            ):
                                code, refused = cleanup(checked_path, confirmation, *options)
                                self.assertEqual((code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                                self.assertIn("removal access", refused["reason"])
                                self.assertEqual(snapshot(base), before)
                        finally:
                            nested.chmod(original_mode)

                        def native_provenance(tree):
                            import errno
                            import hashlib

                            marks = {}
                            label = b"com.apple.provenance"
                            for relative in (".", journal):
                                fd = os.open(tree / relative, os.O_RDONLY | os.O_NOFOLLOW)
                                try:
                                    ctypes.set_errno(0)
                                    size = libc.fgetxattr(fd, label, None, 0, 0, 0)
                                    if size == -1:
                                        self.assertEqual(ctypes.get_errno(), errno.ENOATTR)
                                        continue
                                    self.assertGreater(size, 0)
                                    value = ctypes.create_string_buffer(size)
                                    self.assertEqual(libc.fgetxattr(fd, label, value, size, 0, 0), size)
                                    marks[relative] = hashlib.sha256(value.raw).hexdigest()
                                finally:
                                    os.close(fd)
                            return marks

                        original_provenance = native_provenance(first_tree)
                        for relative, mode in ((".", 0o750), (journal, 0o640)):
                            member = first_tree / relative
                            if stat.S_IMODE(member.stat().st_mode) == mode:
                                mode ^= 0o010 if relative == "." else 0o040
                            member.chmod(mode)
                            modes[relative] = mode
                            self.assertNotEqual(stat.S_IMODE((old_original / relative).stat().st_mode), mode)
                        # Byte-only historical evidence cannot see this change.
                        self.assertEqual(snapshot(base), before)
                        code, stale_mode = cleanup(
                            checked_path, historical["verification_id"], *hop, "--confirm-cleanup-transition", proof["transition_id"],
                        )
                        self.assertEqual((code, stale_mode["status"], stale_mode["migration"]), (2, "blocked", {}), stale_mode)
                        self.assertEqual(snapshot(base), before)
                        code, preview = cleanup(checked_path, None, *hop)
                        self.assertEqual(code, 2, preview)
                        fresh_proof = preview["migration"]["cleanup_transition"]
                        self.assertNotEqual(fresh_proof["transition_id"], proof["transition_id"])
                        proof = fresh_proof
                        first_effect = next(row for row in proof["payload"]["effects"] if row["target"] == str(first_tree))
                        self.assertEqual(first_effect["permissions_before"]["kind"], "posix-mode-owner")
                        self.assertEqual(
                            {name: stat.S_IMODE(first_effect["permissions_before"]["entries"][name][2]) for name in modes},
                            modes,
                        )
                        self.assertEqual(
                            {name: value for name, value in first_effect["permissions_before"]["provenance"].items() if name in modes},
                            original_provenance,
                        )
                    drift = built["roots"][0] / "AGENTS.md"
                    original = drift.read_bytes()
                    drift.write_bytes(original + b"\nUnrelated edit.\n")
                    changed = snapshot(base)
                    code, blocked = cleanup(checked_path, None, *hop)
                    self.assertEqual((code, blocked["status"], blocked["migration"]), (2, "blocked", {}), blocked)
                    self.assertEqual(snapshot(base), changed)
                    drift.write_bytes(original)
                    extra = [*hop, "--confirm-cleanup-transition", proof["transition_id"]]

                    if partial_shared:
                        from sbtd_cleanup_upgrade import remove_cleanup_tree

                        completed_skill, partial_skill = shared_skills
                        completed_before = snapshot(completed_skill)

                        def interrupt_shared(target, state, permissions, backup_ref, **options):
                            if target == partial_skill:
                                options["before_withdrawal"]()
                                (target / "later.md").unlink()
                                (target / "outside.txt").write_bytes(b"not a restorable original")
                                raise ContractError("foreign-content-conflict", "isolated interrupted Skill removal")
                            remove_cleanup_tree(target, state, permissions, backup_ref, **options)

                        with mock.patch("sbtd_cleanup_upgrade.remove_cleanup_tree", side_effect=interrupt_shared):
                            code, partial = cleanup(checked_path, historical["verification_id"], *extra)
                        self.assertEqual((code, partial["status"]), (5, "failed"), partial)
                        original_receipt = partial["migration"]["cleanup_receipt"]
                        cleanup_path = built["evidence"] / f"cleanup-{original_receipt['cleanup_id']}.json"
                        self.assertFalse(completed_skill.exists())
                        unresolved_before = snapshot(partial_skill)
                        self.assertTrue(all((root / ".trellis").is_dir() for root in built["roots"]))
                        rows = {row["resource_id"]: row for row in original_receipt["payload"]["shared_results"]}
                        partial_backup = rows[resource_id("directory", str(partial_skill))]["backup_ref"]
                        self.assertTrue(Path(partial_backup["path"]).is_dir())
                        plan_result, code = plan_recovery(
                            built["manifest_path"], apply_receipt_path=built["apply_path"],
                            deployment_evidence_path=built["deployment_path"], cleanup_receipt_path=cleanup_path,
                            verification_path=checked_path, cleanup_upgrade_plan_path=plan_path, cleanup_upgrade_receipt_path=receipt_path,
                        )
                        self.assertEqual((code, plan_result["status"]), (0, "planned"), plan_result)
                        inverse = plan_result["recovery"]["plan"]
                        self.assertEqual([row["target"] for row in inverse["payload"]["resources"]], [str(completed_skill)])
                        self.assertTrue(any(str(partial_skill) in risk for risk in inverse["payload"]["risks"]))
                        inverse_path = built["evidence"] / "partial-shared-recovery.json"
                        save_document(inverse_path, inverse, private_root=built["evidence"])
                        restored, code = apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"])
                        self.assertEqual((code, restored["status"]), (2, "blocked"), restored)
                        self.assertTrue(all(row["status"] == "blocked" for row in restored["projects"]))
                        self.assertEqual(snapshot(completed_skill), completed_before)
                        self.assertEqual(snapshot(partial_skill), unresolved_before)
                        self.assertEqual(snapshot(installed), installed_after)
                        return

                    second_tree = second_root / ".trellis"
                    unknown_after = partial_vendor == "unknown"
                    unknown_observation = False
                    lstat = Path.lstat

                    def deny_observation(path):
                        if unknown_observation and path == second_tree:
                            raise PermissionError("fixture cannot inspect the interrupted vendor tree")
                        return lstat(path)

                    def vendor_observation():
                        return mock.patch.object(Path, "lstat", deny_observation) if unknown_after else nullcontext()

                    prior_cleanup_paths = set(built["evidence"].glob("cleanup-*.json"))

                    def interrupt_second(root, prepared, backup_root, *, windows_transition=None):
                        nonlocal unknown_observation
                        if root == second_root:
                            if partial_vendor:
                                if unknown_after:
                                    (second_tree / "workspace/dev01/journal-1.md").unlink()
                                    unknown_observation = True
                                # A vendor may report partial execution even
                                # when the primary bytes remain unchanged.
                                raise ContractError("vendor-uninstall-partial", "isolated unresolved vendor removal")
                            raise ContractError("write-failed", "fixture interruption before the second vendor write")
                        return _fake_execute_trellis_uninstall(root, prepared, backup_root, windows_transition=windows_transition)

                    with (
                        _fake_vendor_adapter(execute=interrupt_second),
                        vendor_observation(),
                        interrupt_journal("ready") if unknown_after else nullcontext(),
                    ):
                        code, partial = cleanup(checked_path, historical["verification_id"], *extra)
                    self.assertEqual((code, partial["status"]), (5, "failed"), partial)
                    if unknown_after:
                        self.assertIn("journal finalization failed", partial["reason"])
                        first_path, = set(built["evidence"].glob("cleanup-*.json")) - prior_cleanup_paths
                        first_receipt = load_document(first_path.read_bytes(), "cleanup_receipt")
                    else:
                        first_receipt = partial["migration"]["cleanup_receipt"]
                        first_path = built["evidence"] / f"cleanup-{first_receipt['cleanup_id']}.json"
                    self.assertEqual(first_receipt["payload"]["cleanup_transition"], proof)
                    self.assertFalse((first_root / ".trellis").exists())
                    self.assertTrue((second_root / ".trellis").is_dir())
                    if partial_vendor:
                        second_before_recovery = snapshot(second_tree)
                        second_result, = next(row["private_results"] for row in first_receipt["payload"]["projects"] if row["root"] == str(second_root))
                        self.assertEqual(second_result["status"], "failed")
                        self.assertEqual(second_result["after"], None if unknown_after else second_result["before"])
                        self.assertEqual(snapshot(Path(second_result["backup_ref"]["path"])), second_result["before"])
                        if unknown_after:
                            saved = first_path.read_bytes()
                            pending = checkpoint()
                            self.assertEqual(pending[1]["status"], "pending")
                            resume = [*extra, "--cleanup-receipt", str(first_path)]
                            with (
                                vendor_observation(),
                                mock.patch.object(migration, "_cleanup_resource", side_effect=AssertionError("cleanup was repeated")),
                            ):
                                first_tree.mkdir()
                                refused_code, refused = cleanup(checked_path, historical["verification_id"], *resume)
                                self.assertEqual((refused_code, refused["status"]), (2, "blocked"), refused)
                                self.assertTrue(first_tree.is_dir())
                                self.assertEqual(checkpoint(), pending)
                                first_tree.rmdir()
                                code, finalized = cleanup(checked_path, historical["verification_id"], *resume)
                            self.assertEqual((code, finalized["status"]), (5, "failed"), finalized)
                            self.assertEqual(finalized["migration"]["cleanup_receipt"], first_receipt)
                            self.assertEqual(first_path.read_bytes(), saved)
                            self.assertEqual(checkpoint()[1]["cleanup_hash"], snapshot(first_path)["checksum"])
                            self.assertEqual(checkpoint()[1]["status"], "ready")
                            self.assertEqual(set(built["evidence"].glob("cleanup-*.json")), {*prior_cleanup_paths, first_path})
                            self.assertFalse(first_tree.exists())
                            self.assertEqual(snapshot(second_tree), second_before_recovery)
                        with (
                            vendor_observation(),
                            mock.patch("sbtd_cleanup_upgrade.cleanup_transition_gate", side_effect=AssertionError("unsafe retry acquired a writer lock")),
                        ):
                            retry_code, refused = cleanup(checked_path, None, *hop, "--cleanup-receipt", str(first_path))
                        self.assertEqual((retry_code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                        self.assertIn("unresolved cleanup", refused["reason"])
                        with vendor_observation():
                            plan_result, code = plan_recovery(
                                built["manifest_path"], apply_receipt_path=built["apply_path"],
                                deployment_evidence_path=built["deployment_path"], cleanup_receipt_path=first_path,
                                verification_path=checked_path, cleanup_upgrade_plan_path=plan_path, cleanup_upgrade_receipt_path=receipt_path,
                            )
                        self.assertEqual((code, plan_result["status"]), (0, "planned"), plan_result)
                        inverse = plan_result["recovery"]["plan"]
                        self.assertEqual([row["target"] for row in inverse["payload"]["resources"]], [str(first_tree)])
                        self.assertTrue(any(str(second_tree) in risk for risk in inverse["payload"]["risks"]))
                        inverse_path = built["evidence"] / "partial-recovery.json"
                        save_document(inverse_path, inverse, private_root=built["evidence"])
                        with vendor_observation():
                            restored, code = apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"])
                        self.assertEqual((code, restored["status"]), (2, "blocked"), restored)
                        self.assertEqual(
                            {row["root"]: row["status"] for row in restored["projects"]},
                            {str(first_root): "restored", str(second_root): "blocked"},
                        )
                        self.assertTrue(first_tree.is_dir())
                        if modes:
                            self.assertEqual(native_provenance(first_tree), original_provenance)
                        self.assertEqual(snapshot(second_tree), second_before_recovery)
                        self.assertEqual(snapshot(installed), installed_after)
                        self.assertEqual({path: snapshot(path) for path in retained}, retained)
                        return
                    interrupted = snapshot(base)
                    code, duplicate = cleanup(checked_path, historical["verification_id"], *extra)
                    self.assertEqual((code, duplicate["status"], duplicate["migration"]), (2, "blocked", {}), duplicate)
                    self.assertEqual(snapshot(base), interrupted)
                    resume = [*hop, "--cleanup-receipt", str(first_path)]
                    code, preview = cleanup(checked_path, None, *resume)
                    self.assertEqual(code, 2, preview)
                    proof = preview["migration"]["cleanup_transition"]
                    self.assertEqual(
                        {row["target"]: row["action"] for row in proof["payload"]["effects"]},
                        {str(first_root / ".trellis"): "already-complete", str(second_root / ".trellis"): "vendor-uninstall"},
                    )
                    self.assertEqual(snapshot(base), interrupted)
                    extra = [*resume, "--confirm-cleanup-transition", proof["transition_id"]]
                else:
                    extra = hop
                if retained_package:
                    prior_paths = set(built["evidence"].glob("cleanup-*.json"))
                    with interrupt_journal("ready"):
                        failed_code, interrupted = cleanup(checked_path, historical["verification_id"], *extra)
                    self.assertEqual((failed_code, interrupted["status"]), (5, "failed"), interrupted)
                    self.assertIn("journal finalization failed", interrupted["reason"])
                    saved_path, = set(built["evidence"].glob("cleanup-*.json")) - prior_paths
                    saved_raw = saved_path.read_bytes()
                    saved = load_document(saved_raw, "cleanup_receipt")
                    self.assertIn(f"Resupply --cleanup-receipt {saved_path} with the original confirmations", interrupted["nextStep"])
                    pending_checkpoint = checkpoint()
                    self.assertEqual(pending_checkpoint[1]["status"], "pending")
                    self.assertEqual(pending_checkpoint[1]["receipt_hash"], snapshot(saved_path)["checksum"])
                    final_confirm = ["--confirm-cleanup-transition", proof["transition_id"]]
                    resume_saved = [*hop, "--cleanup-receipt", str(saved_path), *final_confirm]
                    target_tree = first_root / ".trellis"
                    self.assertFalse(target_tree.exists())
                    with mock.patch.object(migration, "_cleanup_resource", side_effect=AssertionError("cleanup was repeated")):
                        for missing in (True, False):
                            if missing:
                                saved_path.unlink()
                            else:
                                saved_path.write_bytes(saved_raw + b"\n")
                            refused_code, refused = cleanup(checked_path, historical["verification_id"], *resume_saved)
                            self.assertEqual((refused_code, refused["status"], refused["migration"]), (2, "blocked", {}), refused)
                            self.assertEqual(checkpoint(), pending_checkpoint)
                        saved_path.write_bytes(saved_raw)
                        target_tree.mkdir()
                        refused_code, refused = cleanup(checked_path, historical["verification_id"], *resume_saved)
                        self.assertEqual((refused_code, refused["status"]), (2, "blocked"), refused)
                        self.assertTrue(target_tree.is_dir())
                        self.assertEqual(checkpoint(), pending_checkpoint)
                        target_tree.rmdir()
                        code, cleaned = cleanup(checked_path, historical["verification_id"], *resume_saved)
                    self.assertEqual(cleaned["migration"]["cleanup_receipt"], saved)
                    self.assertEqual(set(built["evidence"].glob("cleanup-*.json")), {*prior_paths, saved_path})
                    self.assertEqual(checkpoint()[1]["status"], "ready")
                else:
                    code, cleaned = cleanup(checked_path, historical["verification_id"], *extra)
                self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
                cleanup_receipt = cleaned["migration"]["cleanup_receipt"]
                self.assertEqual(cleanup_receipt["schema_version"], 2 if retained_package else 1)
                self.assertEqual(cleanup_receipt["payload"]["upgrade_context"]["receipt_id"], receipt["receipt_id"])
                for project in cleanup_receipt["payload"]["projects"]:
                    self.assertFalse((Path(project["root"]) / ".trellis").exists())
                    result, = project["private_results"]
                    self.assertEqual(result["phase"], "cleanup")
                    self.assertEqual(snapshot(Path(result["backup_ref"]["path"])), result["before"])
                    if retained_package and Path(project["root"]) == first_root:
                        fresh_original = Path(result["backup_ref"]["path"])
                        self.assertNotEqual(fresh_original, old_original)
                        if os.name == "nt":
                            self.assertEqual(require_private_directory(fresh_original), fresh_original)
                        self.assertEqual(
                            {name: stat.S_IMODE((fresh_original / name).stat().st_mode) for name in modes},
                            modes,
                        )
                self.assertEqual({path: snapshot(path) for path in retained}, retained)
                self.assertEqual(built["deployment_path"].read_bytes(), deployment_raw)
                self.assertEqual(checked_path.read_bytes(), canonical_json_bytes(historical))
                if not retained_package:
                    self.assertNotIn("cleanup_transition", cleanup_receipt["payload"])
                    return

                self.assertEqual(cleanup_receipt["payload"]["cleanup_transition"], proof)
                retained_asset = next(
                    ref for ref in cleanup_receipt["payload"]["retained_assets"] if ref["path"] == str(installed)
                )
                self.assertEqual(retained_asset["state"], installed_after)
                cleanup_path = built["evidence"] / f"cleanup-{cleanup_receipt['cleanup_id']}.json"
                retry_args = [*hop, "--cleanup-receipt", str(cleanup_path)]
                code, retry_preview = cleanup(checked_path, None, *retry_args)
                self.assertEqual(code, 2, retry_preview)
                retry = retry_preview["migration"]["cleanup_transition"]
                self.assertNotEqual(retry["transition_id"], proof["transition_id"])
                self.assertTrue(all(row["action"] == "already-complete" for row in retry["payload"]["effects"]))
                code, repeated = cleanup(
                    checked_path, historical["verification_id"], *retry_args, "--confirm-cleanup-transition", retry["transition_id"],
                )
                self.assertEqual((code, repeated["status"]), (0, "already-complete"), repeated)
                latest = repeated["migration"]["cleanup_receipt"]
                latest_path = built["evidence"] / f"cleanup-{latest['cleanup_id']}.json"
                recovery = {
                    "apply_receipt_path": built["apply_path"], "deployment_evidence_path": built["deployment_path"],
                    "verification_path": checked_path, "cleanup_upgrade_plan_path": plan_path,
                    "cleanup_upgrade_receipt_path": receipt_path,
                }
                with self.assertRaises(ContractError) as stale:
                    plan_recovery(built["manifest_path"], cleanup_receipt_path=cleanup_path, **recovery)
                self.assertEqual(stale.exception.code, "cleanup-transition-closed")
                planned, code = plan_recovery(built["manifest_path"], cleanup_receipt_path=latest_path, **recovery)
                self.assertEqual((code, planned["status"]), (0, "planned"), planned)
                inverse = planned["recovery"]["plan"]
                self.assertEqual(inverse["payload"]["target"], "pre-cleanup")
                self.assertEqual({step["phase"] for step in inverse["payload"]["steps"]}, {"cleanup"})
                inverse_path = built["evidence"] / "cleanup-recovery.json"
                save_document(inverse_path, inverse, private_root=built["evidence"])
                from sbtd_cleanup_upgrade import restore_cleanup_tree

                first, later = inverse["payload"]["steps"]
                targets = {row["resource_id"]: Path(row["target"]) for row in retry["payload"]["effects"]}
                target, occupied = targets[first["resource_id"]], targets[later["resource_id"]]
                unchanged = checkpoint()
                shutil.copytree(later["backup_ref"]["path"], occupied)
                self.assertEqual(snapshot(occupied), later["restore_to"])
                occupied_before = snapshot(base)
                with self.assertRaises(ContractError) as conflict:
                    apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"])
                self.assertEqual(conflict.exception.code, "state-conflict")
                self.assertFalse(target.exists())
                self.assertEqual(checkpoint(), unchanged)
                self.assertEqual(snapshot(base), occupied_before)
                occupied.rename(base / "concurrent-original")

                if modes:
                    member = fresh_original / journal
                    member.chmod(modes[journal] ^ 0o040)
                    with self.assertRaises(ContractError) as altered_original:
                        apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"])
                    self.assertEqual(altered_original.exception.code, "preservation-failed")
                    self.assertEqual(checkpoint(), unchanged)
                    self.assertFalse(any(path.exists() for path in targets.values()))
                    member.chmod(modes[journal])

                def after_staging(action):
                    def restore(backup_ref, destination, permissions, *, before_publish, **kwargs):
                        def guard():
                            if backup_ref == first["backup_ref"]:
                                action()
                            before_publish()
                        return restore_cleanup_tree(backup_ref, destination, permissions, before_publish=guard, **kwargs)
                    return mock.patch("sbtd_cleanup_upgrade.restore_cleanup_tree", side_effect=restore)

                foreign = base / "concurrent-original"
                def occupy_after_stage() -> None:
                    if os.name == "posix":
                        target.symlink_to(foreign, target_is_directory=True)
                    else:
                        shutil.copytree(first["backup_ref"]["path"], target)

                with after_staging(occupy_after_stage):
                    raced, code = apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"])
                self.assertEqual((code, raced["status"]), (2, "blocked"), raced)
                unwritten = raced["recovery"]["receipt"]
                self.assertEqual(unwritten["payload"]["results"], [])
                if os.name == "posix":
                    self.assertTrue(target.is_symlink())
                    self.assertEqual(target.readlink(), foreign)
                    target.unlink()  # Remove only the symlink our fixture introduced.
                else:
                    self.assertEqual(snapshot(target), first["restore_to"])
                self.assertFalse(occupied.exists())
                if os.name == "nt":
                    target.rename(base / "late-concurrent-original")

                if check_no_touch:
                    proof, = [project["agents_no_touch"] for project in manifest["payload"]["projects"] if project.get("agents_no_touch")]
                    untouched = Path(proof["target"]["path"])
                    original_rules = untouched.read_bytes()
                    changed_rules = original_rules + b"\n# Concurrent edit during recovery stage.\n"
                    self.assertFalse(any(
                        asset["path"] == str(untouched)
                        for project in historical["payload"]["projects"] for asset in project["retained_assets"]
                    ))
                    with after_staging(lambda: untouched.write_bytes(changed_rules)):
                        refused, code = apply_recovery(
                            inverse_path, confirm_recovery=inverse["plan_id"],
                            previous_receipt_path=built["evidence"] / f"recovery-{unwritten['receipt_id']}.json",
                        )
                    self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                    unwritten = refused["recovery"]["receipt"]
                    no_touch_row, = unwritten["payload"]["results"]
                    self.assertEqual(no_touch_row["error"].partition("; retained=")[0], "state-conflict")
                    self.assertIsNone(no_touch_row["publication"])
                    self.assertFalse(target.exists())
                    self.assertFalse(occupied.exists())
                    self.assertEqual(untouched.read_bytes(), changed_rules)
                    untouched.write_bytes(original_rules)

                with after_staging(lambda: receipt_path.write_bytes(hop_raw + b"\n")):
                    refused, code = apply_recovery(
                        inverse_path, confirm_recovery=inverse["plan_id"],
                        previous_receipt_path=built["evidence"] / f"recovery-{unwritten['receipt_id']}.json",
                    )
                self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                self.assertFalse(target.exists())
                failure = refused["recovery"]["receipt"]
                row, = failure["payload"]["results"]
                error = row["error"].partition("; retained=")[0]
                self.assertEqual((row["step_id"], error, row["before"], row["after"]), (
                    first["step_id"], "evidence-mismatch", first["expected_current"], first["expected_current"],
                ))
                receipt_path.write_bytes(hop_raw)
                from sbtd_migration_files import RetainedObjectError, _release_removal_holder

                def retain_published_holder(holder, identity):
                    if holder.name.startswith((".sbtd-retirement-stage-", ".sbtd-cleanup-windows-")) and target.is_dir():
                        witness, = built["evidence"].glob("recovery-publication-*.json")
                        self.assertEqual(json.loads(witness.read_bytes())["target"], str(target))
                        raise RetainedObjectError(holder)
                    _release_removal_holder(holder, identity)

                prior_paths = set(built["evidence"].glob("recovery-*.json"))
                with (
                    mock.patch("sbtd_migration_files._release_removal_holder", side_effect=retain_published_holder),
                    interrupt_journal("recovery"),
                ):
                    interrupted, code = apply_recovery(
                        inverse_path, confirm_recovery=inverse["plan_id"],
                        previous_receipt_path=built["evidence"] / f"recovery-{failure['receipt_id']}.json",
                    )
                self.assertEqual((code, interrupted["status"]), (5, "failed"), interrupted)
                new_paths = set(built["evidence"].glob("recovery-*.json")) - prior_paths
                committed_path, = (path for path in new_paths if not path.name.startswith("recovery-publication-"))
                committed_raw = committed_path.read_bytes()
                committed = load_document(committed_raw, "recovery_receipt")
                self.assertIn("journal finalization failed", interrupted["reason"])
                self.assertIn(f"Resupply --recovery-receipt {committed_path} with the original confirmation", interrupted["nextStep"])
                pending_checkpoint = checkpoint()
                self.assertEqual(pending_checkpoint[1]["status"], "recovery-pending")
                self.assertEqual(pending_checkpoint[1]["receipt_hash"], snapshot(committed_path)["checksum"])
                for missing in (True, False):
                    if missing:
                        saved_receipt = committed_path.rename(committed_path.with_suffix(".held"))
                    else:
                        committed_path.write_bytes(committed_raw + b"\n")
                    with self.assertRaises(ContractError):
                        apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"], previous_receipt_path=committed_path)
                    self.assertEqual(checkpoint(), pending_checkpoint)
                    self.assertFalse(occupied.exists())
                    if missing:
                        saved_receipt.rename(committed_path)
                committed_path.write_bytes(committed_raw)
                row, = committed["payload"]["results"]
                self.assertEqual((committed["schema_version"], row["status"]), (2, "succeeded"), committed)
                self.assertTrue(row["publication"]["identity"])
                self.assertIn("retained=", row["disposal_error"])
                self.assertFalse(occupied.exists())
                record = Path(row["publication"]["record_ref"]["path"])
                self.assertEqual(new_paths, {committed_path, record})
                raw_record = record.read_bytes()
                saved_record = record.rename(record.with_suffix(".held"))
                with self.assertRaises(ContractError):
                    apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"], previous_receipt_path=committed_path)
                self.assertEqual(checkpoint(), pending_checkpoint)
                self.assertFalse(occupied.exists())
                saved_record.rename(record)
                record.write_bytes(raw_record + b"\n")
                unchanged = checkpoint()
                try:
                    with self.assertRaises(ContractError) as altered_witness:
                        apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"], previous_receipt_path=committed_path)
                    self.assertEqual(altered_witness.exception.code, "state-conflict")
                    self.assertEqual(checkpoint(), unchanged)
                    self.assertFalse(occupied.exists())
                finally:
                    record.write_bytes(raw_record)
                if os.name == "posix":
                    original_target = base / "proven-published-target"
                    target.rename(original_target)
                    shutil.copytree(original_target, target)
                    self.assertEqual(snapshot(target), first["restore_to"])
                    unchanged = checkpoint()
                    with self.assertRaises(ContractError) as replacement:
                        apply_recovery(inverse_path, confirm_recovery=inverse["plan_id"], previous_receipt_path=committed_path)
                    self.assertEqual(replacement.exception.code, "state-conflict")
                    self.assertEqual(checkpoint(), unchanged)
                    self.assertFalse(occupied.exists())
                    target.rename(base / "unattributed-replacement")
                    original_target.rename(target)
                with mock.patch("sbtd_cleanup_upgrade.restore_cleanup_tree", side_effect=AssertionError("recovery was repeated")):
                    finalized, code = apply_recovery(
                        inverse_path, confirm_recovery=inverse["plan_id"], previous_receipt_path=committed_path,
                    )
                self.assertEqual((code, finalized["status"]), (2, "blocked"), finalized)
                self.assertEqual(finalized["recovery"]["receipt"], committed)
                self.assertEqual(set(built["evidence"].glob("recovery-*.json")), prior_paths | new_paths)
                self.assertEqual(checkpoint()[1]["status"], "recovery")
                self.assertFalse(occupied.exists())
                self.assertEqual(committed["payload"]["status"], "blocked")
                self.assertTrue(all(
                    project["status"] not in {"restored", "already-complete"}
                    for project in committed["payload"]["projects"]
                ))
                with mock.patch("sbtd_cleanup_upgrade.restore_cleanup_tree", side_effect=AssertionError("recovery was repeated")):
                    retried, code = apply_recovery(
                        inverse_path, confirm_recovery=inverse["plan_id"],
                        previous_receipt_path=committed_path,
                    )
                self.assertEqual((code, retried["status"]), (2, "blocked"), retried)
                retry_receipt = retried["recovery"]["receipt"]
                self.assertNotIn(retry_receipt["payload"]["status"], {"restored", "already-complete"})
                self.assertTrue(all(
                    project["status"] not in {"restored", "already-complete"}
                    for project in retry_receipt["payload"]["projects"]
                ))
                self.assertIn(row, retry_receipt["payload"]["results"])
                self.assertEqual(
                    retry_receipt["payload"]["completed_step_ids"],
                    committed["payload"]["completed_step_ids"],
                )
                self.assertIn(later["step_id"], retry_receipt["payload"]["pending_step_ids"])
                self.assertTrue(target.is_dir())
                self.assertFalse(occupied.exists())
                self.assertEqual({name: stat.S_IMODE((first_tree / name).stat().st_mode) for name in modes}, modes)
                import copy
                from onboard_contracts import make_envelope, validate_cumulative

                evidence_refs = inverse["payload"]["input_evidence"]
                raw_documents = {
                    "manifest": Path(evidence_refs["manifest"]["path"]).read_bytes(),
                    "recovery_plan": inverse_path.read_bytes(),
                }
                bound = {"recovery_plan": inverse}
                for kind, reference in evidence_refs.items():
                    if kind == "manifest" or reference is None:
                        continue
                    blob = Path(reference["path"]).read_bytes()
                    raw_documents[kind] = blob
                    bound[kind] = load_document(blob, kind)
                transition_evidence = bound["cleanup_receipt"]["payload"]["cleanup_transition"]["payload"]["evidence"]
                for kind, reference in transition_evidence.items():
                    if not isinstance(reference, dict) or kind in raw_documents:
                        continue
                    raw_documents[kind] = Path(reference["path"]).read_bytes()
                    if kind != "cleanup_receipt":
                        bound[kind] = load_document(raw_documents[kind], kind)
                validate_declared_bindings(
                    manifest, {**bound, "recovery_receipt": committed}, raw_documents,
                )
                validate_cumulative(committed, retry_receipt, "recovery_receipt")
                self.assertEqual(
                    seal_document(
                        "recovery_receipt", copy.deepcopy(committed["payload"]), schema_version=2,
                    )["payload"]["status"],
                    "blocked",
                )
                blocked_envelope = make_envelope(
                    "recovery", "apply", "blocked", copy.deepcopy(finalized["projects"]),
                    finalized["reason"], finalized["nextStep"], committed,
                    {
                        "manifest_id": finalized["manifest_id"],
                        "plan_id": finalized["plan_id"],
                        "receipt_id": finalized["receipt_id"],
                    },
                )
                self.assertEqual(blocked_envelope["status"], "blocked")

                def rejected(document, *, message):
                    encoded = canonical_json_bytes(document)
                    for boundary, check in (
                        ("load", lambda: load_document(encoded, "recovery_receipt")),
                        ("seal", lambda: seal_document(
                            "recovery_receipt", copy.deepcopy(document["payload"]), schema_version=2,
                        )),
                        ("bind", lambda: validate_declared_bindings(
                            manifest, {**bound, "recovery_receipt": document}, raw_documents,
                        )),
                        ("cumulative", lambda: validate_cumulative(committed, document, "recovery_receipt")),
                        ("envelope", lambda: make_envelope(
                            "recovery", "apply", "blocked",
                            [
                                {
                                    "root": project["root"],
                                    "status": "blocked",
                                    "reason": project["reason"] or "retained disposal error",
                                    "nextStep": project["nextStep"] or "Preserve the retained holder.",
                                }
                                for project in document["payload"]["projects"]
                            ],
                            "retained disposal error",
                            "Preserve the retained holder.",
                            document,
                            {
                                "manifest_id": document["payload"]["manifest_id"],
                                "plan_id": document["payload"]["plan_id"],
                                "receipt_id": document["receipt_id"],
                            },
                        )),
                    ):
                        with self.subTest(boundary=boundary, message=message):
                            with self.assertRaises(ContractError) as caught:
                                check()
                            self.assertIn(message, caught.exception.message)

                aggregated = copy.deepcopy(committed)
                aggregated["payload"]["status"] = "restored"
                aggregated["payload"]["pending_step_ids"] = []
                rejected(aggregated, message="priority aggregation")
                for claim in ("restored", "already-complete"):
                    claimed = copy.deepcopy(committed)
                    claimed["payload"]["status"] = claim
                    claimed["payload"]["pending_step_ids"] = []
                    for project in claimed["payload"]["projects"]:
                        project.update(status=claim, reason="", nextStep="")
                    rejected(claimed, message="retained disposal error")
                partial = copy.deepcopy(committed)
                dependent = next(
                    root
                    for result in partial["payload"]["results"]
                    if result.get("disposal_error")
                    for root in result["dependent_projects"]
                )
                changed = next(
                    project for project in partial["payload"]["projects"] if project["root"] == dependent
                )
                changed.update(status="restored", reason="", nextStep="")
                if all(project["status"] == "restored" for project in partial["payload"]["projects"]):
                    partial["payload"]["status"] = "blocked"
                    rejected(partial, message="priority aggregation")
                else:
                    rejected(partial, message="retained disposal error")
                advanced_payload = copy.deepcopy(committed["payload"])
                advanced_payload["previous_receipt_id"] = committed["receipt_id"]
                advanced_payload["started_at"] = committed["payload"]["finished_at"]
                before = later["expected_current"]
                advanced_payload["results"].append({
                    "step_id": later["step_id"],
                    "resource_id": later["resource_id"],
                    "phase": later["phase"],
                    "operation_ids": list(later["operation_ids"]),
                    "dependent_projects": list(later["dependent_projects"]),
                    "status": "succeeded",
                    "protection_ref": None if before["type"] == "absent" else later["backup_ref"],
                    "before": before,
                    "after": later["restore_to"],
                    "error": None,
                    "publication": {
                        "identity": "ab" * 24,
                        "checkpoint": "cd" * 32,
                        "record_ref": {
                            "path": str((base.parent / "forged-later-publication.json").resolve()),
                            "state": {"type": "file", "checksum": "ef" * 32},
                        },
                    },
                    "disposal_error": None,
                })
                if set(later["operation_ids"]) & set(inverse["payload"]["shared_operation_ids"]):
                    advanced_payload["shared_results"].append({
                        "resource_id": later["resource_id"],
                        "dependent_projects": sorted(later["dependent_projects"]),
                        "step_ids": [later["step_id"]],
                    })
                advanced_payload["completed_step_ids"] = sorted(
                    [*advanced_payload["completed_step_ids"], later["step_id"]]
                )
                advanced_payload["pending_step_ids"] = [
                    step_id for step_id in advanced_payload["pending_step_ids"] if step_id != later["step_id"]
                ]
                advanced = seal_document("recovery_receipt", advanced_payload, schema_version=2)
                with self.assertRaises(ContractError) as caught:
                    validate_declared_bindings(
                        manifest, {**bound, "recovery_receipt": advanced}, raw_documents,
                    )
                self.assertEqual(caught.exception.code, "binding-violation")
                self.assertIn("advanced past", caught.exception.message)
                with self.assertRaises(ContractError) as caught:
                    validate_cumulative(committed, advanced, "recovery_receipt")
                self.assertEqual(caught.exception.code, "cumulative-violation")
                self.assertIn("advanced", caught.exception.message)
                if modes:
                    self.assertEqual(native_provenance(fresh_original), original_provenance)
                    self.assertEqual(native_provenance(first_tree), original_provenance)
                if modes:
                    latest_recovery = retried["recovery"]["receipt"]
                    latest_recovery_path = built["evidence"] / f"recovery-{latest_recovery['receipt_id']}.json"
                    member = first_tree / journal
                    member.chmod(modes[journal] ^ 0o040)
                    unchanged = checkpoint()
                    with self.assertRaises(ContractError) as altered_target:
                        apply_recovery(
                            inverse_path, confirm_recovery=inverse["plan_id"], previous_receipt_path=latest_recovery_path,
                        )
                    self.assertEqual(altered_target.exception.code, "state-conflict")
                    self.assertEqual(checkpoint(), unchanged)
                    member.chmod(modes[journal])
                self.assertEqual(snapshot(installed), installed_after)
                self.assertEqual({path: snapshot(path) for path in retained}, retained)
                before = snapshot(base)
                code, closed = cleanup(checked_path, historical["verification_id"], *extra)
                self.assertEqual((code, closed["status"], closed["migration"]), (2, "blocked", {}), closed)
                self.assertEqual(snapshot(base), before)

    def test_archived_package_cleanup_binds_measured_runtime_and_exact_lineage(self) -> None:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        # Test read-only admission after the native upgrade has pinned the
        # archived package. Do not plan or apply with an archived runtime.
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw).resolve()
            archived = base / "previous-package"
            for name in migration._HISTORICAL_RUNTIME_FILES:
                path = archived / name
                path.parent.mkdir(parents=True, exist_ok=True)
                # Retired paths are inert fingerprint inputs in this fixture.
                source = PACKAGE / name
                path.write_bytes(source.read_bytes() if source.is_file() else b"archived test input\n")
            private = Ed25519PrivateKey.generate()
            (archived / "assets/runtime-lineage.pub").write_bytes(
                private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
            )
            sealed = migration._runtime_versions_at(
                archived, cleanup_upgrade=False, historical=True
            )
            current = migration.runtime_versions()
            self.assertIn("graft", sealed)
            self.assertNotIn("graft", current)

            root, vault = base / "project", base / "vault"
            root.mkdir()
            require_private_directory(vault, create=True)
            target, backup = root / "old-route.toml", vault / "old-route.toml"
            backup.write_bytes(b"original archived routing\n")
            before = snapshot(backup)
            rid = resource_id("file", str(target))
            oid = operation_id("apply", rid, "whole-resource")
            scope = {"root": str(root), "source_ref": None, "head": None, "shared_operation_ids": []}
            manifest = seal_document("manifest", {
                "projects": [{
                    **scope,
                    "platforms": ["codex"],
                    "sources": [],
                    "private_operations": [{
                        "phase": "apply",
                        "resource_id": rid,
                        "operation_id": oid,
                        "owner_kind": "file",
                        "target": str(target),
                        "selector": "whole-resource",
                        "change": {"kind": "remove"},
                        "ownership": {
                            "kind": "template-source",
                            "reference": {"path": str(target), "state": before},
                        },
                        "before_requirement": {"kind": "state", "state": before},
                        "dependent_projects": [str(root)],
                    }],
                }],
                "shared_roots": [],
                "shared_operations": [],
                "publication_decisions": {"schema_version": 1, "items": []},
                "routing_approvals": None,
                "custodian": "fixture-custodian",
                "backup_root": str(vault),
                "created_at": "2026-11-27T00:00:00Z",
                "retention": migration._RETENTION,
                "tool_versions": sealed,
                "deployment": None,
            })
            applied = seal_document("apply_receipt", {
                "manifest_id": manifest["manifest_id"],
                "previous_receipt_id": None,
                "status": "applied",
                "projects": [{
                    **scope,
                    "status": "applied",
                    "reason": "",
                    "nextStep": "",
                    "private_results": [{
                        "phase": "apply",
                        "resource_id": rid,
                        "operation_ids": [oid],
                        "dependent_projects": [str(root)],
                        "status": "succeeded",
                        "backup_ref": {"path": str(backup), "state": before},
                        "before": before,
                        "after": {"type": "absent", "checksum": None},
                        "error": None,
                    }],
                }],
                "shared_results": [],
                "started_at": "2026-11-27T00:01:00Z",
                "finished_at": "2026-11-27T00:02:00Z",
            })
            validate_declared_bindings(manifest, {"apply_receipt": applied})

            def admit() -> None:
                migration._require_runtime_lineage(
                    manifest, applied, sealed, current, previous_package=archived,
                )

            # Native-upgrade provenance can pin the exact sealed runtime.
            admit()
            source = archived / "scripts/sbtd_migration.py"
            source.write_bytes(source.read_bytes() + b"\n# archived consumer successor\n")
            consumer = migration._runtime_versions_at(
                archived, cleanup_upgrade=False, historical=True
            )
            self.assertNotEqual(sealed["onboard"], consumer["onboard"])
            with self.assertRaises(ContractError) as unsigned:
                admit()
            self.assertEqual(unsigned.exception.code, "version-conflict")

            pair_path = archived / "assets/runtime-lineage.json"

            def write_pair(successor: str) -> None:
                sig = private.sign(migration._lineage_signed_bytes(sealed["onboard"], successor))
                pair_path.write_bytes(canonical_json_bytes({
                    "schema_version": 1,
                    "purpose": "runtime-lineage",
                    "predecessor": sealed["onboard"],
                    "successor": successor,
                    "signature": base64.b64encode(sig).decode("ascii"),
                }))

            write_pair(current["onboard"])
            with self.assertRaises(ContractError) as wrong_successor:
                admit()
            self.assertEqual(wrong_successor.exception.code, "version-conflict")
            write_pair(consumer["onboard"])
            admit()
            self.assertEqual(snapshot(target)["type"], "absent")
            self.assertEqual(snapshot(backup), before)

    @unittest.skipIf(
        sys.platform.startswith("linux"),
        "Linux v2 cleanup cannot yet prove complete original metadata",
    )
    def test_v2_original_preparation_failure_reports_retained_batch_originals(self) -> None:
        self._released_batch_cleanup_after_native_hop(retained_package=True, preparation_fault=True)

    def _assert_v2_original_preparation_failure(
        self, cleanup, checked_path, confirmation, hop, transition, built, cleanup_targets,
        plan_path, upgrade_receipt,
    ) -> None:
        import sbtd_cleanup_upgrade as cleanup_upgrade
        from sbtd_migration_files import RetainedObjectError

        self.assertGreaterEqual(len(cleanup_targets), 2)
        before = {path: snapshot(path) for path in cleanup_targets}
        real = cleanup_upgrade.create_cleanup_original
        acquired: list[tuple[Path, dict]] = []

        def fail_second(target, destination, state, proof, *, private_root):
            if acquired:
                partial = Path(destination).parent / "partial-owned.txt"
                partial.write_bytes(b"operation-owned leftover\n")
                raise RetainedObjectError(partial)
            ref = real(target, destination, state, proof, private_root=private_root)
            acquired.append((Path(target), ref))
            return ref

        with mock.patch.object(cleanup_upgrade, "create_cleanup_original", side_effect=fail_second):
            code, failed = cleanup(
                checked_path, confirmation, *hop,
                "--confirm-cleanup-transition", transition["transition_id"],
            )
        self.assertEqual((code, failed["status"]), (2, "blocked"), failed)
        receipt = failed["migration"]["cleanup_receipt"]
        self.assertEqual(receipt["schema_version"], 2)
        self.assertEqual(receipt["payload"]["status"], "blocked")
        self.assertEqual(receipt["payload"]["shared_results"], [])
        self.assertTrue(all(not row["private_results"] for row in receipt["payload"]["projects"]))
        self.assertEqual(len(acquired), 1)
        live, original_ref = acquired[0]
        original = Path(original_ref["path"])
        self.assertEqual(snapshot(original), original_ref["state"])
        self.assertEqual(original_ref["state"], before[live])
        partials = list(original.parents[3].rglob("partial-owned.txt"))
        self.assertEqual([path.name for path in partials], ["partial-owned.txt"])
        partial = partials[0]
        self.assertEqual(partial.read_bytes(), b"operation-owned leftover\n")
        _, marker, raw = failed["reason"].partition("; retained=")
        self.assertEqual(marker, "; retained=")
        refs = json.loads(raw)
        by_path = {ref["path"]: ref["state"] for ref in refs}
        self.assertEqual(by_path[str(original)], original_ref["state"])
        self.assertEqual(by_path[str(partial)], snapshot(partial))
        self.assertTrue(all("; retained=" in project["reason"] for project in receipt["payload"]["projects"]))
        for path, state in before.items():
            self.assertEqual(snapshot(path), state)
        receipt_path = built["evidence"] / f"cleanup-{receipt['cleanup_id']}.json"
        self.assertEqual(receipt_path.read_bytes(), canonical_json_bytes(receipt))
        code, preview = cleanup(checked_path, None, *hop, "--cleanup-receipt", str(receipt_path))
        self.assertEqual((code, preview["status"]), (2, "blocked"), preview)
        self.assertNotIn("unsafe-retry", preview["reason"])
        resumed = preview["migration"]["cleanup_transition"]
        code, cleaned = cleanup(
            checked_path, confirmation, *hop, "--cleanup-receipt", str(receipt_path),
            "--confirm-cleanup-transition", resumed["transition_id"],
        )
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        for path in cleanup_targets:
            self.assertFalse(path.exists())

    def test_late_upgrade_alias_drift_preserves_measured_cleanup_receipt(self) -> None:
        self._run_transition(reconciled=False, late_drift="alias")

    def test_late_retained_asset_drift_cannot_publish_success(self) -> None:
        self._run_transition(reconciled=False, late_drift="retained")


if __name__ == "__main__":
    unittest.main()
