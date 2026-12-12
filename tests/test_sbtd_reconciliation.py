"""Current-state reconciliation lifecycle; native graph/report boundaries are fixtures."""
from __future__ import annotations

# ruff: noqa: I001 -- test helpers insert the installed script path before imports.

import base64
import contextlib
import dataclasses
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_sbtd_followup_batch import (
    _failed_copy,
    _focused_installation_templates,
)
from tests.test_sbtd_migration_apply import legacy_project
from tests.test_sbtd_migration_cleanup import _fake_vendor_adapter
from tests.test_sbtd_migration_verify import _tree_bytes

import onboard_contracts as contracts
from sbtd_deployment import (
    execute_migration_deployment,
    load_deployment_context,
    save_deployment_evidence,
)
from sbtd_migration import apply_migration, runtime_versions
from sbtd_migration_files import save_document, snapshot
from sbtd_migration_plan import plan_migration
from sbtd_reconciliation import reconcile_deployment
from sbtd_recovery import apply_recovery, plan_recovery
from sbtd_migration_verify import verify_migration

_PAUSE_ASSET = (
    Path(__file__).resolve().parents[1]
    / "sbtd-workflow-onboard/assets/migration-paused-agents.txt"
)
_APPROVAL_KEY = None
_APPROVAL_PATCH = None


def setUpModule():
    global _APPROVAL_KEY, _APPROVAL_PATCH
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    _APPROVAL_KEY = Ed25519PrivateKey.generate()
    _APPROVAL_PATCH = mock.patch(
        "sbtd_migration_plan._routing_approval_public_key",
        return_value=_APPROVAL_KEY.public_key(),
    )
    _APPROVAL_PATCH.start()


def tearDownModule():
    if _APPROVAL_PATCH is not None:
        _APPROVAL_PATCH.stop()


def _sign_approval(path):
    document = json.loads(path.read_bytes())
    payload = contracts.canonical_json_bytes(
        {"schema_version": document["schema_version"], "items": document["items"]}
    )
    document["signature"] = base64.b64encode(_APPROVAL_KEY.sign(payload)).decode("ascii")
    path.write_bytes(json.dumps(document).encode("utf-8"))
    return path


class _SignedBatch:
    """Isolated signed routing batch. No Graft launcher and no native doubles."""

    def __init__(self, base, *, body=b"unique-user-rule-bytes-5f3c9a71\n"):
        self.base = base
        self.root = legacy_project(base, "project")
        self.home = base / "home"
        self.vault = base / "vault"
        self.evidence = base / "evidence"
        for path in (self.home, self.home / ".codex", self.vault, self.evidence):
            path.mkdir(mode=0o700, parents=True)
        self.environment = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "CODEX_HOME": str(self.home / ".codex"),
            "AGENT_SKILLS_DIR": str(self.home / ".agent/skills"),
        }
        self.agents = self.root / "AGENTS.md"
        self.foreign = self.agents.read_bytes()
        self.body = body
        self.paused = _PAUSE_ASSET.read_bytes() + b"\n" + body
        self.candidate = self.vault / "routing-candidate.md"
        self.candidate.write_bytes(self.paused)
        self.approval = self.vault / "routing-approvals.json"
        self.approval.write_bytes(
            json.dumps(
                {
                    "schema_version": 1,
                    "items": [
                        {
                            "role": "demo-project",
                            "target_path": str(self.agents),
                            "before": snapshot(self.agents),
                            "candidate_ref": {
                                "path": str(self.candidate),
                                "state": snapshot(self.candidate),
                            },
                            "basis": "fixture custodian approval",
                        }
                    ],
                }
            ).encode("utf-8")
        )
        _sign_approval(self.approval)

    def plan(self, **kwargs):
        with mock.patch.dict(os.environ, self.environment):
            return plan_migration(
                [self.root],
                self.vault,
                "fixture",
                None,
                tool_versions=runtime_versions(),
                routing_approvals=self.approval,
                **kwargs,
            )

    def write_manifest(self, manifest, name):
        path = self.evidence / name
        path.write_bytes(contracts.canonical_json_bytes(manifest))
        return path

    def apply(self, manifest_path, **kwargs):
        with mock.patch.dict(os.environ, self.environment):
            applied, code = apply_migration(manifest_path, confirmed=True, **kwargs)
        if code != 0:
            raise AssertionError(f"fixture apply failed: {applied}")
        receipt = applied["migration"]["apply_receipt"]
        return receipt, self.evidence / ("apply-" + receipt["apply_id"] + ".json")

    def execute(self, manifest_path, apply_path, output_path, *, previous_path=None):
        with mock.patch.dict(os.environ, self.environment):
            context = load_deployment_context(
                manifest_path,
                apply_path,
                output_path,
                previous_path=previous_path,
                mode="init",
                roots=[self.root],
                hooks_authorized=False,
            )
            return execute_migration_deployment(context)


class CurrentStateReconciliationTests(unittest.TestCase):
    def test_missing_receipt_current_state_is_verified_without_redeployment(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _SignedBatch(Path(directory).resolve())
            manifest = batch.plan(deployment_mode="init")
            manifest_path = batch.write_manifest(manifest, "manifest.json")
            _applied, apply_path = batch.apply(
                manifest_path, routing_approvals=batch.approval
            )
            missing_path = batch.evidence / "interrupted-deployment.json"
            deployed, code = batch.execute(manifest_path, apply_path, missing_path)
            self.assertEqual(code, 0, deployed)
            missing_path.unlink()
            project_before = _tree_bytes(batch.root)
            home_before = _tree_bytes(batch.home)
            originals_before = _tree_bytes(batch.vault)
            manifest_before = manifest_path.read_bytes()
            apply_before = apply_path.read_bytes()
            output_path = batch.evidence / "current-state-evidence.json"

            with mock.patch.dict(os.environ, batch.environment):
                with self.assertRaises(contracts.ContractError):
                    verify_migration(manifest_path, apply_path, missing_path)

                from sbtd_reconciliation import reconcile_deployment

                result = reconcile_deployment(
                    manifest_path,
                    apply_path,
                    missing_path,
                    output_path,
                    confirmed=True,
                )


                self.assertEqual(result["path"], str(output_path))
                evidence = json.loads(output_path.read_bytes())
                self.assertEqual(
                    evidence["payload"]["reconciliation"]["historical_execution"],
                    "unknown",
                )
                self.assertEqual(
                    evidence["payload"]["reconciliation"]["kind"], "current-state"
                )
                verified, verify_code = verify_migration(
                    manifest_path, apply_path, output_path
                )

            self.assertEqual(verify_code, 0, verified)
            self.assertEqual(verified["status"], "verified")
            self.assertEqual(
                verified["migration"]["verification"]["payload"]["acceptance_basis"],
                "current-state",
            )
            self.assertFalse(missing_path.exists())
            self.assertEqual(_tree_bytes(batch.root), project_before)
            self.assertEqual(_tree_bytes(batch.home), home_before)
            self.assertEqual(_tree_bytes(batch.vault), originals_before)
            self.assertEqual(manifest_path.read_bytes(), manifest_before)
            self.assertEqual(apply_path.read_bytes(), apply_before)


    def test_recovery_preserves_operator_created_template_with_only_observation_evidence(self):
        from tests.test_sbtd_migration_rc3_deploy import _Batch

        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            batch.agents.unlink()
            missing = batch.evidence / "never-executed.json"
            output = batch.evidence / "current-state.json"
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode="init-projects")
                operation, = [
                    op for op in manifest["payload"]["projects"][0]["private_operations"] if op["phase"] == "deploy"
                ]
                self.assertEqual(operation["target"], str(batch.agents))
                self.assertEqual(operation["before_requirement"]["state"], {"type": "absent", "checksum": None})
                manifest_path, apply_path = batch.apply(manifest, "manifest")
                source = Path(operation["change"]["source_ref"]["path"])
                with batch.agents.open("xb") as editor:
                    editor.write(source.read_bytes())
                identity = batch.agents.stat()
                observed = reconcile_deployment(manifest_path, apply_path, missing, output, confirmed=True)
                row = _stage_results(output)[operation["resource_id"]]
                self.assertEqual((row["status"], row["after"]), ("succeeded", snapshot(batch.agents)))
                self.assertNotIn("publication", row)
                self.assertEqual(observed["evidence"]["payload"]["reconciliation"]["historical_execution"], "unknown")
                verified, code = verify_migration(manifest_path, apply_path, output)
                self.assertEqual((code, verified["status"]), (0, "verified"), verified)
                originals = snapshot(batch.vault)
                planned, code = plan_recovery(manifest_path, apply_receipt_path=apply_path, deployment_evidence_path=output)
                self.assertEqual((code, planned["status"]), (0, "planned"), planned)
                plan = planned["recovery"]["plan"]
                self.assertTrue(any(str(batch.agents) in risk for risk in plan["payload"]["risks"]))
                self.assertTrue(plan["payload"]["steps"])
                self.assertNotIn(operation["resource_id"], {step["resource_id"] for step in plan["payload"]["steps"]})
                inverse = batch.evidence / "recovery-plan.json"
                save_document(inverse, plan, private_root=batch.evidence)
                restored, code = apply_recovery(inverse, confirm_recovery=plan["plan_id"])
            self.assertEqual((code, restored["status"]), (2, "blocked"), restored)
            self.assertTrue(restored["recovery"]["receipt"]["payload"]["completed_step_ids"])
            self.assertFalse((batch.root / ".sbtd/developer").exists())
            self.assertTrue(os.path.samestat(batch.agents.stat(), identity))
            self.assertEqual(batch.agents.read_bytes(), source.read_bytes())
            self.assertEqual(snapshot(batch.vault), originals)
            self.assertFalse(missing.exists())


def _native_doubles(manifest, *, smoke=None):
    """rc.3 reconciliation has no Graft launcher boundary to double."""
    del manifest, smoke
    empty = contextlib.nullcontext()
    return (empty, empty, empty, empty)


def _interrupted_deployment(case):
    """One genuinely deployed batch whose historical receipt is then lost."""
    directory = tempfile.TemporaryDirectory()
    case.addCleanup(directory.cleanup)
    batch = _SignedBatch(Path(directory.name).resolve())
    manifest = batch.plan(deployment_mode="init")
    manifest_path = batch.write_manifest(manifest, "manifest.json")
    _receipt, apply_path = batch.apply(
        manifest_path, routing_approvals=batch.approval
    )
    missing_path = batch.evidence / "interrupted-deployment.json"
    deployed, code = batch.execute(manifest_path, apply_path, missing_path)
    case.assertEqual(code, 0, deployed)
    missing_path.unlink()
    return batch, manifest, manifest_path, apply_path, missing_path


def _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path, *, smoke=None):
    patches = _native_doubles(manifest, smoke=smoke)
    with (
        mock.patch.dict(os.environ, batch.environment),
        patches[0],
        patches[1],
        patches[2],
        patches[3],
    ):
        return reconcile_deployment(
            manifest_path,
            apply_path,
            missing_path,
            output_path,
            confirmed=True,
        )




def _stage_results(document_path):
    """Resource results of one stage document, indexed by resource_id."""
    document = json.loads(document_path.read_bytes())
    results = [
        result
        for project in document["payload"]["projects"]
        for result in project["private_results"]
    ] + list(document["payload"]["shared_results"])
    return {result["resource_id"]: result for result in results}


def _apply_only_operation(manifest):
    """One declared apply resource with no deploy observation of its own."""
    payload = manifest["payload"]
    operations = [
        operation
        for project in payload["projects"]
        for operation in project["private_operations"]
    ] + list(payload["shared_operations"])
    deployed = {
        operation["resource_id"] for operation in operations if operation["phase"] == "deploy"
    }
    apply_only = sorted(
        (
            operation
            for operation in operations
            if operation["phase"] == "apply" and operation["resource_id"] not in deployed
        ),
        key=lambda operation: operation["target"],
    )
    if not apply_only:
        raise AssertionError("fixture must declare an apply-only resource")
    return apply_only[0]


def _drift_target(target, after):
    """Mutate one receipt-proven target away from its recorded after-state."""
    if after["type"] == "absent":
        target.write_bytes(b"resurrected receipt-proven absence\n")
    elif after["type"] == "file":
        with open(target, "ab") as handle:
            handle.write(b"\nreceipt outcome drift\n")
    else:
        (target / "receipt-outcome-drift.marker").write_bytes(b"drift\n")


def _reseal_deployment_evidence(document_path, mutate):
    """Mutate one deployment evidence payload in place, then honestly reseal it.

    The seal is recomputed from the mutated payload, so the result is a
    schema-valid, self-consistent document whose provenance claims are false.
    """
    document = json.loads(document_path.read_bytes())
    mutate(document["payload"])
    resealed = contracts.seal_document("deployment_evidence", document["payload"])
    document_path.write_bytes(contracts.canonical_json_bytes(resealed))
    return resealed


def _drift_cited_copy(copied, change, damaged):
    """Idempotently apply the concurrent cited-source change under test."""
    if change == "modify":
        copied.write_bytes(damaged)
    else:
        copied.unlink(missing_ok=True)


def _reconciled_batch_citing_copied_inputs(case):
    """One reconciled batch whose evidence cites intact private input copies.

    The reseal is honest: each copy holds the exact genuine input bytes, so
    the cited refs satisfy both the byte binding and the live provenance gate
    while consumer argv still names the original documents. Mutating a copy
    afterwards therefore exercises only the cited-source recheck — it cannot
    invalidate the argv spelling or the already-bound raw documents before
    the initial gate.
    """
    batch, manifest, manifest_path, apply_path, missing_path = (
        _interrupted_deployment(case)
    )
    output_path = batch.evidence / "current-state-evidence.json"
    _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)
    copies = {}
    for ref_key, source in (
        ("manifest_ref", manifest_path),
        ("apply_receipt_ref", apply_path),
    ):
        copied = batch.evidence / f"cited-{ref_key}.json"
        copied.write_bytes(source.read_bytes())
        copies[ref_key] = copied

    def cite_copies(payload):
        for ref_key, copied in copies.items():
            payload["reconciliation"][ref_key]["path"] = str(copied)

    _reseal_deployment_evidence(output_path, cite_copies)
    return batch, manifest_path, apply_path, missing_path, output_path, copies


def _verified_batch_citing_copied_inputs(case):
    """Reconciled-and-verified copied-input batch, ready for real cleanup."""
    batch, manifest_path, apply_path, missing_path, output_path, copies = (
        _reconciled_batch_citing_copied_inputs(case)
    )
    with mock.patch.dict(os.environ, batch.environment):
        verified, verify_code = verify_migration(
            manifest_path, apply_path, output_path
        )
        case.assertEqual(verify_code, 0, verified)
        case.assertEqual(verified["status"], "verified")
        verification = verified["migration"]["verification"]
        verification_path = batch.evidence / "verification.json"
        save_document(verification_path, verification, private_root=batch.evidence)
    return (
        batch,
        manifest_path,
        apply_path,
        missing_path,
        output_path,
        copies,
        verification,
        verification_path,
    )


class CurrentStateReconciliationLifecycleTests(unittest.TestCase):
    def setUp(self):
        # Provenance/retry invariants never depend on the full skill catalog.
        _focused_installation_templates(self)

    def test_reconcile_then_cumulative_retry_preserves_current_state_provenance(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        result = _reconcile(
            batch, manifest, manifest_path, apply_path, missing_path, output_path
        )
        evidence = result["evidence"]

        # An ordinary cumulative deployment retry after reconciliation must
        # carry the reconciliation provenance forward unchanged: provenance is
        # immutable and can never be laundered back to an executed origin.
        retry_path = batch.evidence / "deployment-retry.json"
        retried, retry_code = batch.execute(
            manifest_path,
            apply_path,
            retry_path,
            previous_path=output_path,
        )
        self.assertEqual(retry_code, 0, retried)
        retry_evidence = json.loads(retry_path.read_bytes())
        self.assertEqual(
            retry_evidence["payload"]["reconciliation"],
            evidence["payload"]["reconciliation"],
        )
        self.assertEqual(
            retry_evidence["payload"]["previous_deployment_id"],
            evidence["deployment_id"],
        )
        with mock.patch.dict(os.environ, batch.environment):
            verified, verify_code = verify_migration(
                manifest_path, apply_path, retry_path
            )
        self.assertEqual(verify_code, 0, verified)
        self.assertEqual(
            verified["migration"]["verification"]["payload"]["acceptance_basis"],
            "current-state",
        )
        self.assertFalse(missing_path.exists())

    def test_historical_receipt_reappearance_fails_verification(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)
        evidence_before = output_path.read_bytes()
        appeared = b'{"late_historical_evidence": true}\n'
        missing_path.write_bytes(appeared)
        try:
            with (
                mock.patch.dict(os.environ, batch.environment),
                self.assertRaises(contracts.ContractError) as rejected,
            ):
                verify_migration(manifest_path, apply_path, output_path)
            self.assertEqual(rejected.exception.code, "state-conflict")
            self.assertEqual(missing_path.read_bytes(), appeared)
            self.assertEqual(output_path.read_bytes(), evidence_before)
        finally:
            missing_path.unlink()

    def test_reconciled_evidence_supports_recovery_and_cleanup_planning(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)

        with mock.patch.dict(os.environ, batch.environment):
            # The same evidence can serve verify and disclose unresolved
            # deployment paths without authorizing inverse writes to them.
            planned, plan_code = plan_recovery(
                manifest_path,
                apply_receipt_path=apply_path,
                deployment_evidence_path=output_path,
            )
            self.assertEqual(plan_code, 0, planned)
            plan = planned["recovery"]["plan"]
            self.assertTrue(plan["plan_id"])
            self.assertTrue(plan["payload"]["risks"])
            self.assertTrue(all(step["phase"] == "apply" for step in plan["payload"]["steps"]))

            verified, verify_code = verify_migration(
                manifest_path, apply_path, output_path
            )
        self.assertEqual(verify_code, 0, verified)
        verification = verified["migration"]["verification"]["payload"]
        self.assertEqual(verification["acceptance_basis"], "current-state")
        # Cleanup planning consumption: candidates are derived from the
        # reconciled evidence after-states and the live tree.
        self.assertIn("shared_cleanup_candidates", verification)
        for project in verification["projects"]:
            self.assertIn("cleanup_candidates", project)

    def test_cli_reconcile_roundtrip_emits_envelope_and_verifies(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        project_before = _tree_bytes(batch.root)
        originals_before = _tree_bytes(batch.vault)

        import onboard

        argv = [
            "onboard",
            "migration",
            "--phase",
            "reconcile",
            "--manifest",
            str(manifest_path),
            "--apply-receipt",
            str(apply_path),
            "--missing-deployment-evidence",
            str(missing_path),
            "--deployment-evidence-out",
            str(output_path),
            "--yes",
            "--json",
        ]
        patches = _native_doubles(manifest)
        with (
            mock.patch.dict(os.environ, batch.environment),
            mock.patch.object(sys, "argv", argv),
            patches[0],
            patches[1],
            patches[2],
            patches[3],
        ):
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = onboard.main()
        self.assertEqual(code, 0, buffer.getvalue())
        envelope = json.loads(buffer.getvalue())
        self.assertEqual(envelope["mode"], "migration")
        self.assertEqual(envelope["phase"], "reconcile")
        self.assertEqual(envelope["status"], "reconciled")
        self.assertEqual(envelope["manifest_id"], manifest["manifest_id"])
        self.assertIsNone(envelope["verification_id"])
        self.assertTrue(envelope["projects"])
        self.assertEqual(
            {project["status"] for project in envelope["projects"]}, {"reconciled"}
        )
        self.assertEqual(
            envelope["migration"]["deployment_evidence_path"], str(output_path)
        )
        evidence = envelope["migration"]["deployment_evidence"]
        self.assertEqual(
            evidence["payload"]["reconciliation"],
            {
                "kind": "current-state",
                "historical_execution": "unknown",
                "manifest_ref": {
                    "path": str(manifest_path),
                    "state": snapshot(manifest_path),
                },
                "apply_receipt_ref": {
                    "path": str(apply_path),
                    "state": snapshot(apply_path),
                },
                "missing_deployment_evidence": {
                    "path": str(missing_path),
                    "state": {"type": "absent", "checksum": None},
                },
                "runtime_versions": evidence["payload"]["reconciliation"][
                    "runtime_versions"
                ],
            },
        )
        self.assertEqual(
            evidence["payload"]["reconciliation"]["runtime_versions"],
            manifest["payload"]["tool_versions"],
        )
        self.assertEqual(evidence, json.loads(output_path.read_bytes()))

        with mock.patch.dict(os.environ, batch.environment):
            verified, verify_code = verify_migration(
                manifest_path, apply_path, output_path
            )
        self.assertEqual(verify_code, 0, verified)
        self.assertEqual(
            verified["migration"]["verification"]["payload"]["acceptance_basis"],
            "current-state",
        )
        self.assertFalse(missing_path.exists())
        self.assertEqual(_tree_bytes(batch.root), project_before)
        self.assertEqual(_tree_bytes(batch.vault), originals_before)

    def test_repeated_reconciliation_to_a_new_path_is_idempotent(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        first_path = batch.evidence / "current-state-evidence.json"
        first = _reconcile(
            batch, manifest, manifest_path, apply_path, missing_path, first_path
        )
        # The same output is never overwritten; a fresh path observes the same
        # unchanged current state into an equivalent new record.
        with self.assertRaises(contracts.ContractError) as collision:
            _reconcile(
                batch, manifest, manifest_path, apply_path, missing_path, first_path
            )
        self.assertEqual(collision.exception.code, "state-conflict")

        second_path = batch.evidence / "current-state-evidence-2.json"
        second = _reconcile(
            batch, manifest, manifest_path, apply_path, missing_path, second_path
        )
        self.assertEqual(
            second["evidence"]["payload"]["reconciliation"],
            first["evidence"]["payload"]["reconciliation"],
        )
        with mock.patch.dict(os.environ, batch.environment):
            verified, verify_code = verify_migration(
                manifest_path, apply_path, second_path
            )
        self.assertEqual(verify_code, 0, verified)
        self.assertFalse(missing_path.exists())


class CurrentStateReconciliationRefusalTests(unittest.TestCase):
    def setUp(self):
        # Refusal drift targets are file-level fixture objects, not skill dirs.
        _focused_installation_templates(self)

    def test_empty_deployment_cannot_omit_an_initial_signed_project_write(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _SignedBatch(Path(directory).resolve())
            payload = batch.plan(deployment_mode="init-projects")["payload"]
            operations = payload["projects"][0]["private_operations"]
            self.assertEqual(sum(operation["phase"] == "deploy" for operation in operations), 1)
            operations[:] = [operation for operation in operations if operation["phase"] != "deploy"]
            manifest_path = batch.write_manifest(
                contracts.seal_document("manifest", payload), "omitted-project-write.json",
            )
            before = snapshot(batch.base)
            with (
                mock.patch.dict(os.environ, batch.environment),
                self.assertRaises(contracts.ContractError) as failure,
            ):
                apply_migration(manifest_path, confirmed=True, routing_approvals=batch.approval)
            self.assertEqual(failure.exception.code, "semantic-violation")
            self.assertEqual(snapshot(batch.base), before)

    def test_missing_consent_blocks_before_any_write_or_smoke(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        evidence_before = _tree_bytes(batch.evidence)
        patches = _native_doubles(manifest)
        with (
            mock.patch.dict(os.environ, batch.environment),
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            self.assertRaises(contracts.ContractError) as failure,
        ):
            reconcile_deployment(manifest_path, apply_path, missing_path, output_path)
        self.assertEqual(failure.exception.code, "confirmation-required")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        self.assertEqual(_tree_bytes(batch.evidence), evidence_before)

    def test_existing_historical_receipt_stays_authoritative(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        batch = _SignedBatch(Path(directory.name).resolve())
        manifest = batch.plan(deployment_mode="init")
        manifest_path = batch.write_manifest(manifest, "manifest.json")
        _receipt, apply_path = batch.apply(
            manifest_path, routing_approvals=batch.approval
        )
        historical_path = batch.evidence / "interrupted-deployment.json"
        deployed, code = batch.execute(manifest_path, apply_path, historical_path)
        self.assertEqual(code, 0, deployed)
        historical_before = historical_path.read_bytes()
        output_path = batch.evidence / "current-state-evidence.json"
        evidence_before = _tree_bytes(batch.evidence)

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch,
                manifest,
                manifest_path,
                apply_path,
                historical_path,
                output_path,
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertEqual(historical_path.read_bytes(), historical_before)
        self.assertFalse(output_path.exists())
        self.assertEqual(_tree_bytes(batch.evidence), evidence_before)

    def test_unsafe_and_colliding_paths_reject_before_writes(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"

        # Output must be absolute, physical, new, private and disjoint from
        # every declared/protected object; all rejections precede any write.
        cases = {
            "output equals missing": (missing_path, missing_path),
            "output aliases absent missing by case": (
                missing_path, missing_path.with_name(missing_path.name.upper()),
            ),
            "output aliases absent missing by Unicode": (
                batch.evidence / "caf\u00e9.json",
                batch.evidence / "cafe\u0301.json",
            ),
            "output equals manifest": (missing_path, manifest_path),
            "output outside private dir": (
                missing_path,
                batch.base / "outside.json",
            ),
            "relative output": (missing_path, Path("relative-current-state.json")),
            "relative missing": (Path("relative-missing.json"), output_path),
            "missing equals apply receipt": (apply_path, output_path),
        }
        for name, (missing, output) in cases.items():
            with self.subTest(case=name):
                evidence_before = _tree_bytes(batch.evidence)
                manifest_before = manifest_path.read_bytes()
                with self.assertRaises(contracts.ContractError) as failure:
                    _reconcile(
                        batch, manifest, manifest_path, apply_path, missing, output
                    )
                self.assertEqual(failure.exception.code, "private-scope")
                # No write or smoke happened; every input is byte-identical.
                self.assertEqual(_tree_bytes(batch.evidence), evidence_before)
                self.assertEqual(manifest_path.read_bytes(), manifest_before)
                self.assertFalse(missing_path.exists())
                self.assertFalse(output_path.exists())

        # An already-existing output is preserved, never overwritten.
        output_path.write_bytes(b"pre-existing private content\n")
        evidence_before = _tree_bytes(batch.evidence)
        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch,
                manifest,
                manifest_path,
                apply_path,
                missing_path,
                output_path,
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertEqual(output_path.read_bytes(), b"pre-existing private content\n")
        self.assertEqual(_tree_bytes(batch.evidence), evidence_before)

    def test_tampered_deployed_target_fails_closed_without_repairs(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        tampered = batch.agents.read_bytes() + b"\ntampered after deployment\n"
        batch.agents.write_bytes(tampered)

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch,
                manifest,
                manifest_path,
                apply_path,
                missing_path,
                output_path,
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        # No evidence, no repair, no historical fabrication.
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        self.assertEqual(batch.agents.read_bytes(), tampered)

    def test_missing_retained_original_fails_closed(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        resource = contracts.resource_id("markdown", str(batch.agents))
        backup = (
            batch.vault / manifest["manifest_id"] / "deploy" / resource
        )
        self.assertTrue(backup.exists())
        backup_bytes = backup.read_bytes()
        backup.unlink()
        vault_after_unlink = _tree_bytes(batch.vault)

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch,
                manifest,
                manifest_path,
                apply_path,
                missing_path,
                output_path,
            )
        self.assertEqual(failure.exception.code, "original-unavailable")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        self.assertEqual(_tree_bytes(batch.vault), vault_after_unlink)
        self.assertNotEqual(batch.agents.read_bytes(), backup_bytes)

    def test_altered_manifest_bytes_fail_binding(self):
        batch, _manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        forged = json.loads(manifest_path.read_bytes())
        forged["payload"]["custodian"] = "forged-custodian"
        forged_path = batch.evidence / "manifest-forged.json"
        forged_path.write_bytes(
            contracts.canonical_json_bytes(
                contracts.seal_document("manifest", forged["payload"])
            )
        )

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch,
                forged,
                forged_path,
                apply_path,
                missing_path,
                output_path,
            )
        self.assertEqual(failure.exception.code, "binding-violation")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())

    def test_incomplete_apply_receipt_is_rejected(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        failed_apply = batch.evidence / "apply-failed.json"
        _failed_copy(apply_path, "apply_receipt", failed_apply)

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch,
                manifest,
                manifest_path,
                failed_apply,
                missing_path,
                output_path,
            )
        self.assertEqual(failure.exception.code, "binding-violation")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())

    def test_tampered_approved_candidate_is_rejected(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        projected = batch.agents.read_bytes()
        batch.candidate.write_bytes(
            _PAUSE_ASSET.read_bytes() + b"\ntampered after approval\n"
        )

        with self.assertRaises(contracts.ContractError):
            _reconcile(
                batch,
                manifest,
                manifest_path,
                apply_path,
                missing_path,
                output_path,
            )
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        self.assertEqual(batch.agents.read_bytes(), projected)

    def test_drifted_target_leaves_no_accepted_evidence(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        evidence_before = set(os.listdir(batch.evidence))
        batch.agents.write_bytes(batch.agents.read_bytes() + b"\ndrift\n")

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch,
                manifest,
                manifest_path,
                apply_path,
                missing_path,
                output_path,
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        created = set(os.listdir(batch.evidence)) - evidence_before
        self.assertFalse(any(name.startswith("api-report-graft-smoke-") for name in created))

    def test_missing_install_target_records_no_evidence(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        evidence_before = _tree_bytes(batch.evidence)
        target = next(
            Path(operation["target"])
            for operation in manifest["payload"]["shared_operations"]
            if operation["phase"] == "deploy" and operation["change"]["kind"] == "copy-file"
        )
        target.unlink()

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch, manifest, manifest_path, apply_path, missing_path, output_path
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        self.assertEqual(_tree_bytes(batch.evidence), evidence_before)

    def test_mutated_target_fails_closed(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        projected = batch.agents.read_bytes()
        mutated = projected + b"\noperator mutation\n"
        batch.agents.write_bytes(mutated)

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch, manifest, manifest_path, apply_path, missing_path, output_path
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        self.assertEqual(batch.agents.read_bytes(), mutated)

    def test_output_race_is_rejected_without_overwriting(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        raced = b"raced private content\n"
        output_path.write_bytes(raced)

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch, manifest, manifest_path, apply_path, missing_path, output_path
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertEqual(output_path.read_bytes(), raced)
        self.assertFalse(missing_path.exists())

    def test_tampered_reconciled_evidence_fails_verification(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)

        document = json.loads(output_path.read_bytes())
        document["payload"]["reconciliation"]["kind"] = "executed"
        output_path.write_bytes(json.dumps(document).encode("utf-8"))
        with (
            mock.patch.dict(os.environ, batch.environment),
            self.assertRaises(contracts.ContractError),
        ):
            verify_migration(manifest_path, apply_path, output_path)

    def test_apply_only_target_drift_fails_before_any_smoke(self):
        # Every successful apply target without a fresh deploy observation is
        # compared with its receipt after-state before smoke runs, regardless
        # of runtime version equality.
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        operation = _apply_only_operation(manifest)
        target = Path(operation["target"])
        after = _stage_results(apply_path)[operation["resource_id"]]["after"]
        self.assertEqual(snapshot(target), after)
        _drift_target(target, after)
        drifted = snapshot(target)
        evidence_before = _tree_bytes(batch.evidence)

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch,
                manifest,
                manifest_path,
                apply_path,
                missing_path,
                output_path,
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        # The refusal precedes any fresh smoke: no report artifacts appear and
        # the drifted target is preserved, never repaired.
        self.assertEqual(_tree_bytes(batch.evidence), evidence_before)
        self.assertEqual(snapshot(target), drifted)

    def test_apply_only_target_drift_after_context_validation_fails_closed(self):
        import sbtd_migration

        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        operation = _apply_only_operation(manifest)
        target = Path(operation["target"])
        after = _stage_results(apply_path)[operation["resource_id"]]["after"]
        validate_context = sbtd_migration._validate_context

        def change_after_real_validation(*args, **kwargs):
            result = validate_context(*args, **kwargs)
            self.assertTrue(kwargs["deployment"]["payload"]["projects"][0]["report_refs"])
            self.assertEqual(snapshot(target), after)
            _drift_target(target, after)
            return result

        with (
            mock.patch("sbtd_migration._validate_context", side_effect=change_after_real_validation),
            self.assertRaises(contracts.ContractError) as failure,
        ):
            _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        self.assertNotEqual(snapshot(target), after)

    def test_inherited_apply_outcome_drift_after_validation_prevents_publication(self):
        import sbtd_migration

        from tests.test_sbtd_migration_rc3_deploy import _Batch

        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            with mock.patch.dict(os.environ, batch.environment):
                original_path, original_apply = batch.apply(batch.plan(), "original")
                successor = batch.plan(
                    deployment_mode="init-projects", successor_manifest=original_path,
                    successor_apply_receipt=original_apply,
                )
                manifest_path, apply_path = batch.apply(successor, "successor")
                target = batch.root / ".sbtd/developer"
                self.assertEqual(target.read_bytes(), b"name=dev01\n")
                missing = batch.evidence / "interrupted.json"
                output = batch.evidence / "reconciled.json"
                validate_context = sbtd_migration._validate_context

                def drift_after_validation(*args, **kwargs):
                    result = validate_context(*args, **kwargs)
                    if kwargs.get("deployment") is not None:
                        target.write_bytes(b"name=changed\n")
                    return result

                with (
                    mock.patch.object(sbtd_migration, "_validate_context", side_effect=drift_after_validation),
                    self.assertRaises(contracts.ContractError) as failure,
                ):
                    reconcile_deployment(manifest_path, apply_path, missing, output, confirmed=True)
                self.assertEqual(failure.exception.code, "state-conflict")
                self.assertEqual(target.read_bytes(), b"name=changed\n")
                self.assertFalse(output.exists())
                self.assertFalse(missing.exists())

    def test_retry_output_cannot_claim_reconciled_missing_path(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)

        # A cumulative retry whose proposed output IS the cited missing
        # historical receipt path is refused at preflight, before any write
        # or smoke.
        with (
            mock.patch.dict(os.environ, batch.environment),
            self.assertRaises(contracts.ContractError) as failure,
        ):
            load_deployment_context(
                manifest_path,
                apply_path,
                missing_path,
                previous_path=output_path,
                mode="init",
                roots=[batch.root],
                hooks_authorized=False,
            )
        self.assertEqual(failure.exception.code, "private-scope")
        self.assertFalse(missing_path.exists())

        # The save path refuses the same collision even when the output is
        # swapped onto the missing path after a clean preflight.
        retry_path = batch.evidence / "deployment-retry.json"
        with mock.patch.dict(os.environ, batch.environment):
            context = load_deployment_context(
                manifest_path,
                apply_path,
                retry_path,
                previous_path=output_path,
                mode="init",
                roots=[batch.root],
                hooks_authorized=False,
            )
        swapped = dataclasses.replace(context, output_path=missing_path)
        carried = _stage_results(output_path)
        with self.assertRaises(contracts.ContractError) as failure:
            save_deployment_evidence(swapped, carried, {}, failed_smokes=set())
        self.assertEqual(failure.exception.code, "private-scope")
        self.assertFalse(missing_path.exists())
        self.assertFalse(retry_path.exists())

    def test_invented_original_slot_fails_closed(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        operation = next(
            op
            for op in manifest["payload"]["shared_operations"]
            if op["phase"] == "deploy"
            and op["before_requirement"]["kind"] == "state"
            and op["before_requirement"]["state"]["type"] == "absent"
        )
        backup = (
            Path(manifest["payload"]["backup_root"])
            / manifest["manifest_id"]
            / "deploy"
            / operation["resource_id"]
        )
        self.assertFalse(backup.exists())
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(b"unexpected original")

        with self.assertRaises(contracts.ContractError) as failure:
            _reconcile(
                batch, manifest, manifest_path, apply_path, missing_path, output_path
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertEqual(backup.read_bytes(), b"unexpected original")
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())

    def test_retry_does_not_recreate_the_missing_historical_receipt(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)
        retry_path = batch.evidence / "deployment-retry.json"
        with mock.patch.dict(os.environ, batch.environment):
            context = load_deployment_context(
                manifest_path, apply_path, retry_path, previous_path=output_path,
                mode="init", roots=[batch.root], hooks_authorized=False,
            )
            result, code = execute_migration_deployment(context)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "succeeded")
        self.assertTrue(result["projects"][0]["report_refs"])
        self.assertFalse(missing_path.exists())

    def test_deployment_drift_after_context_validation_prevents_publication(self):
        import sbtd_migration

        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        before = batch.agents.read_bytes()
        late_content = before + b"\nConcurrent operator change after validation.\n"
        validate_context = sbtd_migration._validate_context

        def change_after_real_validation(*args, **kwargs):
            result = validate_context(*args, **kwargs)
            batch.agents.write_bytes(late_content)
            return result

        with (
            mock.patch(
                "sbtd_migration._validate_context",
                side_effect=change_after_real_validation,
            ),
            self.assertRaises(contracts.ContractError) as failure,
        ):
            _reconcile(
                batch, manifest, manifest_path, apply_path, missing_path, output_path
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        self.assertEqual(batch.agents.read_bytes(), late_content)
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())

    def test_report_drift_after_context_validation_prevents_publication(self):
        import sbtd_migration

        damaged_bytes = b"Concurrent report replacement.\n"

        for change in ("modify", "delete"):
            with self.subTest(change=change):
                batch, manifest, manifest_path, apply_path, missing_path = (
                    _interrupted_deployment(self)
                )
                output_path = batch.evidence / "current-state-evidence.json"
                validate_context = sbtd_migration._validate_context
                changed_report = []

                def change_after_real_validation(
                    *args, change=change, validate=validate_context,
                    changed=changed_report, **kwargs
                ):
                    result = validate(*args, **kwargs)
                    reference = kwargs["deployment"]["payload"]["projects"][0]["report_refs"][0]
                    report = Path(reference["path"])
                    self.assertEqual(report.suffix, ".json")
                    self.assertEqual(snapshot(report), reference["state"])
                    if change == "modify":
                        report.write_bytes(damaged_bytes)
                    else:
                        report.unlink()
                    changed.append(report)
                    return result

                with (
                    mock.patch(
                        "sbtd_migration._validate_context",
                        side_effect=change_after_real_validation,
                    ),
                    self.assertRaises(contracts.ContractError) as failure,
                ):
                    _reconcile(
                        batch, manifest, manifest_path, apply_path, missing_path, output_path
                    )
                self.assertEqual(failure.exception.code, "state-conflict")
                if change == "modify":
                    self.assertEqual(changed_report[0].read_bytes(), damaged_bytes)
                else:
                    self.assertFalse(changed_report[0].exists())
                self.assertFalse(output_path.exists())
                self.assertFalse(missing_path.exists())


class CurrentStateProvenanceBindingTests(unittest.TestCase):
    """Public verify must reject resealed evidence carrying false provenance.

    Regression coverage for the deferred RC1 findings RC1-P2-PROVENANCE-PATH
    and RC1-P2-OBSERVER-RUNTIME: a resealed record whose cited input path no
    longer resolves to the recorded bytes, or whose observer Onboard runtime
    fingerprint was swapped for another format-valid value, must not verify.
    """

    def setUp(self):
        # Provenance binding covers cited input documents, not skill dirs.
        _focused_installation_templates(self)

    def test_equivalent_existing_source_references_still_verify(self):
        # Provenance binds safe objects and exact bytes, not the caller's argv
        # spelling: intact copies remain valid cited sources.
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)
        copies = {}
        for ref_key, source in (
            ("manifest_ref", manifest_path), ("apply_receipt_ref", apply_path)
        ):
            copied = batch.evidence / f"preserved-{ref_key}.json"
            copied.write_bytes(source.read_bytes())
            copies[ref_key] = copied

        def cite_copies(payload):
            for ref_key, copied in copies.items():
                payload["reconciliation"][ref_key]["path"] = str(copied)

        _reseal_deployment_evidence(output_path, cite_copies)

        with mock.patch.dict(os.environ, batch.environment):
            verified, verify_code = verify_migration(
                manifest_path, apply_path, output_path
            )
        self.assertEqual(verify_code, 0, verified)
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(
            verified["migration"]["verification"]["payload"]["acceptance_basis"],
            "current-state",
        )
        self.assertFalse(missing_path.exists())

    def test_forged_manifest_ref_path_fails_verification(self):
        self._assert_forged_ref_path_rejected("manifest_ref")

    def test_forged_apply_receipt_ref_path_fails_verification(self):
        self._assert_forged_ref_path_rejected("apply_receipt_ref")

    def _assert_forged_ref_path_rejected(self, ref_key):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)
        genuine = manifest_path if ref_key == "manifest_ref" else apply_path
        wrong_bytes = batch.evidence / f"decoy-{ref_key}.json"
        wrong_bytes.write_bytes(b'{"decoy": true}\n')
        linked = batch.evidence / f"linked-{ref_key}.json"
        linked.symlink_to(genuine)
        manifest_before = manifest_path.read_bytes()
        apply_before = apply_path.read_bytes()

        for name, forged_path in (
            ("nonexistent path", batch.evidence / f"absent-{ref_key}.json"),
            ("existing bytes of another object", wrong_bytes),
            ("existing directory", batch.evidence),
            ("symlink to the genuine input", linked),
        ):
            with self.subTest(ref=ref_key, case=name):
                # Only the cited path changes; the recorded state still
                # describes the genuine input bytes, exactly the reseal
                # forgery the finding demonstrates.
                _reseal_deployment_evidence(
                    output_path,
                    lambda payload, key=ref_key, path=forged_path: payload[
                        "reconciliation"
                    ][key].update({"path": str(path)}),
                )
                forged = output_path.read_bytes()
                evidence_before = _tree_bytes(batch.evidence)
                with (
                    mock.patch.dict(os.environ, batch.environment),
                    self.assertRaises(contracts.ContractError),
                ):
                    verify_migration(manifest_path, apply_path, output_path)
                # Rejection is read-only: forged evidence stays as submitted,
                # inputs are untouched, and nothing is written anywhere.
                self.assertEqual(output_path.read_bytes(), forged)
                self.assertEqual(_tree_bytes(batch.evidence), evidence_before)
                self.assertEqual(manifest_path.read_bytes(), manifest_before)
                self.assertEqual(apply_path.read_bytes(), apply_before)
                self.assertFalse(missing_path.exists())

    def test_foreign_observer_runtime_fails_verification(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)

        # Same-runtime baseline: the genuine record verifies before forgery.
        with mock.patch.dict(os.environ, batch.environment):
            verified, verify_code = verify_migration(
                manifest_path, apply_path, output_path
            )
        self.assertEqual(verify_code, 0, verified)
        self.assertEqual(verified["status"], "verified")

        runtime = json.loads(output_path.read_bytes())["payload"]["reconciliation"][
            "runtime_versions"
        ]
        foreign = "runtime-sha256:" + hashlib.sha256(
            b"foreign observer runtime\n"
        ).hexdigest()
        self.assertNotEqual(foreign, runtime["onboard"])

        # Swap only the observer Onboard fingerprint for another format-valid
        # value; the pinned Graft version and every input stay genuine.
        _reseal_deployment_evidence(
            output_path,
            lambda payload: payload["reconciliation"]["runtime_versions"].update(
                {"onboard": foreign}
            ),
        )
        forged = output_path.read_bytes()
        manifest_before = manifest_path.read_bytes()
        apply_before = apply_path.read_bytes()
        with (
            mock.patch.dict(os.environ, batch.environment),
            self.assertRaises(contracts.ContractError),
        ):
            verify_migration(manifest_path, apply_path, output_path)
        self.assertEqual(output_path.read_bytes(), forged)
        self.assertEqual(manifest_path.read_bytes(), manifest_before)
        self.assertEqual(apply_path.read_bytes(), apply_before)
        self.assertFalse(missing_path.exists())


class CurrentStateProvenanceRecheckTests(unittest.TestCase):
    """Late cited-source drift must defeat acceptance at every consumer.

    Regression coverage for finding 4236584341 (P1): the cited manifest/apply
    source copies can change or vanish AFTER the initial provenance gate,
    while the consumer is still inspecting reports and targets. Verify must
    recheck the cited sources immediately before returning; cleanup must
    recheck after the full preflight (before the first resource write) and
    again after receipt contract processing (before publication). Every case
    drives the real consumer with a call-real-first wrapper on one internal
    seam: the genuine validator runs to completion, then the drift lands.
    Nothing mocks a success path, the provenance guard, or a saved receipt.

    Cited inputs are intact private COPIES (honestly resealed, exactly as the
    still-verify binding test allows), so late drift invalidates only the
    cited-source recheck — never the argv spelling or the raw input documents
    already bound at the initial gate.

    Recovery follows the same discipline (discussion_r4237001536): apply must
    recheck after the full preflight, before the first step write, and again
    after result processing, before publication — a stale recheck there still
    persists every genuinely measured step outcome, completed id and
    protection object in a non-success cumulative receipt, never reporting
    restored/already-complete. The read-only recovery plan and reconcile
    consumers recheck once more before any accepted artifact is returned or
    saved, and a reappearing historical receipt is stale provenance too.
    """

    def setUp(self):
        # Cited-source recheck invariants bind private document copies; every
        # drift subcase and real consumer call stays exactly as declared.
        _focused_installation_templates(self)

    def test_verify_rechecks_cited_sources_after_report_inspection(self):
        import sbtd_migration_verify as verify_module

        damaged = b'{"late cited source drift": true}\n'
        real_reports = verify_module.validate_deployment_reports
        for ref_key in ("manifest_ref", "apply_receipt_ref"):
            for change in ("modify", "delete"):
                with self.subTest(ref=ref_key, change=change):
                    (
                        batch,
                        manifest_path,
                        apply_path,
                        missing_path,
                        output_path,
                        copies,
                    ) = _reconciled_batch_citing_copied_inputs(self)
                    cited = copies[ref_key]
                    manifest_before = manifest_path.read_bytes()
                    apply_before = apply_path.read_bytes()
                    evidence_before = output_path.read_bytes()
                    names_before = set(os.listdir(batch.evidence))

                    def drift_after_real_reports(*args, cited=cited, change=change, **kwargs):
                        # The real report validator genuinely accepts first;
                        # only then does the cited source copy drift.
                        result = real_reports(*args, **kwargs)
                        _drift_cited_copy(cited, change, damaged)
                        return result

                    with (
                        mock.patch.dict(os.environ, batch.environment),
                        mock.patch.object(
                            verify_module,
                            "validate_deployment_reports",
                            side_effect=drift_after_real_reports,
                        ),
                        self.assertRaises(contracts.ContractError) as failure,
                    ):
                        verify_migration(manifest_path, apply_path, output_path)
                    self.assertEqual(failure.exception.code, "state-conflict")
                    # No verified envelope exists; the late drift is preserved
                    # exactly as the concurrent change left it, no input is
                    # repaired or rewritten, and verify stays read-only.
                    if change == "modify":
                        self.assertEqual(cited.read_bytes(), damaged)
                        self.assertEqual(
                            set(os.listdir(batch.evidence)), names_before
                        )
                    else:
                        self.assertFalse(cited.exists())
                        self.assertEqual(
                            set(os.listdir(batch.evidence)),
                            names_before - {cited.name},
                        )
                    self.assertEqual(manifest_path.read_bytes(), manifest_before)
                    self.assertEqual(apply_path.read_bytes(), apply_before)
                    self.assertEqual(output_path.read_bytes(), evidence_before)
                    self.assertFalse(missing_path.exists())

    def test_cleanup_rechecks_cited_sources_after_preflight_before_any_write(self):
        import sbtd_migration as migration

        damaged = b'{"late cited source drift": true}\n'
        real_groups = migration._groups
        real_cleanup_resource = migration._cleanup_resource
        for ref_key, change in (
            ("manifest_ref", "modify"),
            ("apply_receipt_ref", "delete"),
        ):
            with self.subTest(ref=ref_key, change=change):
                (
                    batch,
                    manifest_path,
                    apply_path,
                    missing_path,
                    output_path,
                    copies,
                    verification,
                    verification_path,
                ) = _verified_batch_citing_copied_inputs(self)
                cited = copies[ref_key]
                root_before = _tree_bytes(batch.root)
                vault_before = _tree_bytes(batch.vault)
                names_before = set(os.listdir(batch.evidence))
                writes = []

                def drift_after_real_groups(manifest_document, phase, *, cited=cited, change=change):
                    # Real preflight grouping completes; the cited source copy
                    # drifts only afterwards, still inside the preflight
                    # window that follows the initial provenance gate.
                    groups = real_groups(manifest_document, phase)
                    if phase == "cleanup":
                        _drift_cited_copy(cited, change, damaged)
                    return groups

                def recording_cleanup_resource(*args, writes=writes, **kwargs):
                    writes.append(args)
                    return real_cleanup_resource(*args, **kwargs)

                with (
                    mock.patch.dict(os.environ, batch.environment),
                    _fake_vendor_adapter(),
                    mock.patch.object(
                        migration, "_groups", side_effect=drift_after_real_groups
                    ),
                    mock.patch.object(
                        migration,
                        "_cleanup_resource",
                        side_effect=recording_cleanup_resource,
                    ),
                    self.assertRaises(contracts.ContractError) as failure,
                ):
                    migration.cleanup_migration(
                        manifest_path,
                        apply_path,
                        output_path,
                        verification_path,
                        confirm_cleanup=verification["verification_id"],
                    )
                self.assertEqual(failure.exception.code, "state-conflict")
                # The refusal lands after the full genuine preflight yet
                # before the first resource write: no target, backup or
                # receipt is touched, and the drifted copy is preserved.
                self.assertEqual(writes, [])
                self.assertEqual(_tree_bytes(batch.root), root_before)
                self.assertEqual(_tree_bytes(batch.vault), vault_before)
                self.assertEqual(list(batch.evidence.glob("cleanup-*.json")), [])
                if change == "modify":
                    self.assertEqual(cited.read_bytes(), damaged)
                    self.assertEqual(set(os.listdir(batch.evidence)), names_before)
                else:
                    self.assertFalse(cited.exists())
                    self.assertEqual(
                        set(os.listdir(batch.evidence)), names_before - {cited.name}
                    )
                self.assertFalse(missing_path.exists())

    def test_cleanup_recheck_failure_preserves_measured_results(self):
        import sbtd_migration as migration

        damaged = b'{"late cited source drift": true}\n'
        real_cleanup_projects = migration._cleanup_projects
        for ref_key, change in (
            ("manifest_ref", "modify"),
            ("apply_receipt_ref", "delete"),
        ):
            with self.subTest(ref=ref_key, change=change):
                (
                    batch,
                    manifest_path,
                    apply_path,
                    missing_path,
                    output_path,
                    copies,
                    verification,
                    verification_path,
                ) = _verified_batch_citing_copied_inputs(self)
                cited = copies[ref_key]
                legacy_tree = batch.root / ".trellis"
                self.assertTrue(legacy_tree.is_dir())
                manifest_before = manifest_path.read_bytes()
                apply_before = apply_path.read_bytes()
                evidence_before = output_path.read_bytes()

                def drift_after_real_projects(*args, cited=cited, change=change, **kwargs):
                    # Real cleanup already measured every resource outcome;
                    # the cited source copy drifts only afterwards, before
                    # the receipt is published.
                    projects = real_cleanup_projects(*args, **kwargs)
                    _drift_cited_copy(cited, change, damaged)
                    return projects

                with (
                    mock.patch.dict(os.environ, batch.environment),
                    _fake_vendor_adapter(),
                    mock.patch.object(
                        migration,
                        "_cleanup_projects",
                        side_effect=drift_after_real_projects,
                    ),
                ):
                    envelope, code = migration.cleanup_migration(
                        manifest_path,
                        apply_path,
                        output_path,
                        verification_path,
                        confirm_cleanup=verification["verification_id"],
                    )
                # The resources were genuinely cleaned, then the final
                # provenance recheck failed: the batch can never claim
                # cleaned/already-complete, and the measured results are
                # retained in a truthful blocked/failed cumulative receipt.
                self.assertNotEqual(code, 0, envelope)
                self.assertNotIn(
                    envelope["status"], ("cleaned", "already-complete")
                )
                self.assertIn(envelope["status"], ("blocked", "failed"))
                receipt = envelope["migration"]["cleanup_receipt"]
                self.assertIn(receipt["payload"]["status"], ("blocked", "failed"))
                for project in receipt["payload"]["projects"]:
                    self.assertIn(project["status"], ("blocked", "failed"))
                saved = list(batch.evidence.glob("cleanup-*.json"))
                self.assertEqual(len(saved), 1)
                saved_receipt = json.loads(saved[0].read_bytes())
                self.assertEqual(saved_receipt["cleanup_id"], receipt["cleanup_id"])
                results = _stage_results(saved[0])
                succeeded = [
                    result
                    for result in results.values()
                    if result["status"] == "succeeded"
                ]
                self.assertTrue(succeeded)
                self.assertIn(
                    {"type": "absent", "checksum": None},
                    [result["after"] for result in succeeded],
                )
                for result in succeeded:
                    if result["backup_ref"] is not None:
                        self.assertTrue(Path(result["backup_ref"]["path"]).exists())
                # Real cleanup is neither rolled back nor repaired, and the
                # drifted copy is preserved exactly as the concurrent change
                # left it; every genuine input stays byte-identical.
                self.assertFalse(legacy_tree.exists())
                if change == "modify":
                    self.assertEqual(cited.read_bytes(), damaged)
                else:
                    self.assertFalse(cited.exists())
                self.assertEqual(manifest_path.read_bytes(), manifest_before)
                self.assertEqual(apply_path.read_bytes(), apply_before)
                self.assertEqual(output_path.read_bytes(), evidence_before)
                self.assertFalse(missing_path.exists())

    def test_reconciled_recovery_reverses_only_independently_proven_resources(self):
        # Intact provenance admits independent apply inverses, not changes
        # to a signed route whose deployment was observed but never proven.
        (
            batch,
            manifest_path,
            apply_path,
            missing_path,
            output_path,
            copies,
        ) = _reconciled_batch_citing_copied_inputs(self)
        with mock.patch.dict(os.environ, batch.environment):
            planned, plan_code = plan_recovery(
                manifest_path,
                apply_receipt_path=apply_path,
                deployment_evidence_path=output_path,
            )
        self.assertEqual(plan_code, 0, planned)
        plan = planned["recovery"]["plan"]
        steps = plan["payload"]["steps"]
        self.assertTrue(steps)
        plan_path = batch.evidence / "recovery-plan.json"
        save_document(plan_path, plan, private_root=batch.evidence)

        with mock.patch.dict(os.environ, batch.environment):
            restored, recovery_code = apply_recovery(
                plan_path, confirm_recovery=plan["plan_id"]
            )
        self.assertEqual(recovery_code, 2, restored)
        self.assertEqual(restored["status"], "blocked")
        receipt = restored["recovery"]["receipt"]
        self.assertEqual(receipt["payload"]["status"], "blocked")
        self.assertEqual(
            receipt["payload"]["completed_step_ids"],
            sorted(step["step_id"] for step in steps),
        )
        self.assertEqual(receipt["payload"]["pending_step_ids"], [])
        self.assertEqual(batch.agents.read_bytes(), batch.body)
        saved = [
            path
            for path in batch.evidence.glob("recovery-*.json")
            if path != plan_path
        ]
        self.assertEqual(len(saved), 1)
        self.assertEqual(
            json.loads(saved[0].read_bytes())["receipt_id"],
            receipt["receipt_id"],
        )
        self.assertEqual(
            copies["manifest_ref"].read_bytes(), manifest_path.read_bytes()
        )
        self.assertEqual(
            copies["apply_receipt_ref"].read_bytes(), apply_path.read_bytes()
        )
        self.assertFalse(missing_path.exists())

    def test_recovery_rechecks_provenance_after_preflight_before_any_write(self):
        import sbtd_recovery

        damaged = b'{"late cited source drift": true}\n'
        reappeared = b'{"late_historical_evidence": true}\n'
        real_validate_context = sbtd_recovery._validate_context
        real_execute_step = sbtd_recovery._execute_step
        for ref_key, change in (
            ("manifest_ref", "modify"),
            ("manifest_ref", "delete"),
            ("apply_receipt_ref", "modify"),
            ("apply_receipt_ref", "delete"),
            ("missing_deployment_evidence", "reappear"),
        ):
            with self.subTest(ref=ref_key, change=change):
                (
                    batch,
                    manifest_path,
                    apply_path,
                    missing_path,
                    output_path,
                    copies,
                ) = _reconciled_batch_citing_copied_inputs(self)
                cited = copies.get(ref_key)
                with mock.patch.dict(os.environ, batch.environment):
                    planned, plan_code = plan_recovery(
                        manifest_path,
                        apply_receipt_path=apply_path,
                        deployment_evidence_path=output_path,
                    )
                self.assertEqual(plan_code, 0, planned)
                plan = planned["recovery"]["plan"]
                plan_path = batch.evidence / "recovery-plan.json"
                save_document(plan_path, plan, private_root=batch.evidence)
                root_before = _tree_bytes(batch.root)
                home_before = _tree_bytes(batch.home)
                vault_before = _tree_bytes(batch.vault)
                manifest_before = manifest_path.read_bytes()
                apply_before = apply_path.read_bytes()
                evidence_before = output_path.read_bytes()
                names_before = set(os.listdir(batch.evidence))
                writes = []

                def drift_after_real_validation(
                    *args, cited=cited, change=change, missing=missing_path, **kwargs
                ):
                    # The real full-context preflight genuinely accepts first;
                    # the cited source copy drifts, or the historical receipt
                    # reappears, only afterwards — inside the window before
                    # the first recovery write.
                    result = real_validate_context(*args, **kwargs)
                    if change == "reappear":
                        missing.write_bytes(reappeared)
                    else:
                        _drift_cited_copy(cited, change, damaged)
                    return result

                def recording_execute_step(*args, writes=writes, **kwargs):
                    writes.append(args)
                    return real_execute_step(*args, **kwargs)

                with (
                    mock.patch.dict(os.environ, batch.environment),
                    mock.patch.object(
                        sbtd_recovery,
                        "_validate_context",
                        side_effect=drift_after_real_validation,
                    ),
                    mock.patch.object(
                        sbtd_recovery,
                        "_execute_step",
                        side_effect=recording_execute_step,
                    ),
                    self.assertRaises(contracts.ContractError) as failure,
                ):
                    apply_recovery(plan_path, confirm_recovery=plan["plan_id"])
                self.assertEqual(failure.exception.code, "state-conflict")
                # The refusal lands after the full genuine preflight yet
                # before the first recovery write: no step ran, no target,
                # backup, protection object or receipt is touched, and the
                # concurrent change is preserved exactly as it landed.
                self.assertEqual(writes, [])
                self.assertEqual(_tree_bytes(batch.root), root_before)
                self.assertEqual(_tree_bytes(batch.home), home_before)
                self.assertEqual(_tree_bytes(batch.vault), vault_before)
                if change == "modify":
                    self.assertEqual(cited.read_bytes(), damaged)
                    self.assertEqual(set(os.listdir(batch.evidence)), names_before)
                elif change == "delete":
                    self.assertFalse(cited.exists())
                    self.assertEqual(
                        set(os.listdir(batch.evidence)),
                        names_before - {cited.name},
                    )
                else:
                    self.assertEqual(missing_path.read_bytes(), reappeared)
                    self.assertEqual(
                        set(os.listdir(batch.evidence)),
                        names_before | {missing_path.name},
                    )
                self.assertEqual(manifest_path.read_bytes(), manifest_before)
                self.assertEqual(apply_path.read_bytes(), apply_before)
                self.assertEqual(output_path.read_bytes(), evidence_before)

    def test_recovery_recheck_failure_preserves_measured_results(self):
        import sbtd_recovery

        damaged = b'{"late cited source drift": true}\n'
        reappeared = b'{"late_historical_evidence": true}\n'
        real_projects = sbtd_recovery._recovery_projects
        for ref_key, change in (
            ("manifest_ref", "modify"),
            ("manifest_ref", "delete"),
            ("apply_receipt_ref", "modify"),
            ("apply_receipt_ref", "delete"),
            ("missing_deployment_evidence", "reappear"),
        ):
            with self.subTest(ref=ref_key, change=change):
                (
                    batch,
                    manifest_path,
                    apply_path,
                    missing_path,
                    output_path,
                    copies,
                ) = _reconciled_batch_citing_copied_inputs(self)
                cited = copies.get(ref_key)
                with mock.patch.dict(os.environ, batch.environment):
                    planned, plan_code = plan_recovery(
                        manifest_path,
                        apply_receipt_path=apply_path,
                        deployment_evidence_path=output_path,
                    )
                self.assertEqual(plan_code, 0, planned)
                plan = planned["recovery"]["plan"]
                steps = plan["payload"]["steps"]
                self.assertTrue(steps)
                plan_path = batch.evidence / "recovery-plan.json"
                save_document(plan_path, plan, private_root=batch.evidence)
                manifest_before = manifest_path.read_bytes()
                apply_before = apply_path.read_bytes()
                evidence_before = output_path.read_bytes()

                def drift_after_real_projects(
                    *args, cited=cited, change=change, missing=missing_path, **kwargs
                ):
                    # Real recovery already executed and measured every step
                    # outcome; the cited source copy drifts, or the historical
                    # receipt reappears, only afterwards — before publication.
                    projects = real_projects(*args, **kwargs)
                    if change == "reappear":
                        missing.write_bytes(reappeared)
                    else:
                        _drift_cited_copy(cited, change, damaged)
                    return projects

                with (
                    mock.patch.dict(os.environ, batch.environment),
                    mock.patch.object(
                        sbtd_recovery,
                        "_recovery_projects",
                        side_effect=drift_after_real_projects,
                    ),
                ):
                    envelope, code = apply_recovery(
                        plan_path, confirm_recovery=plan["plan_id"]
                    )
                # Every step genuinely restored, then the final provenance
                # recheck failed: the batch can never claim restored or
                # already-complete, and the measured results are retained in
                # a truthful blocked/failed cumulative receipt.
                self.assertNotEqual(code, 0, envelope)
                self.assertNotIn(
                    envelope["status"], ("restored", "already-complete")
                )
                self.assertIn(envelope["status"], ("blocked", "failed"))
                receipt = envelope["recovery"]["receipt"]
                self.assertIn(receipt["payload"]["status"], ("blocked", "failed"))
                for project in receipt["payload"]["projects"]:
                    self.assertIn(project["status"], ("blocked", "failed"))
                saved = [
                    path
                    for path in batch.evidence.glob("recovery-*.json")
                    if path != plan_path
                ]
                self.assertEqual(len(saved), 1)
                saved_receipt = json.loads(saved[0].read_bytes())
                self.assertEqual(saved_receipt["receipt_id"], receipt["receipt_id"])
                completed = receipt["payload"]["completed_step_ids"]
                self.assertEqual(
                    completed, sorted(step["step_id"] for step in steps)
                )
                self.assertEqual(receipt["payload"]["pending_step_ids"], [])
                restore_to = {step["step_id"]: step["restore_to"] for step in steps}
                targets = {
                    resource["resource_id"]: resource["target"]
                    for resource in plan["payload"]["resources"]
                }
                results = {
                    result["step_id"]: result
                    for result in receipt["payload"]["results"]
                }
                self.assertEqual(sorted(results), completed)
                protections = []
                for step_id in completed:
                    result = results[step_id]
                    self.assertEqual(result["status"], "succeeded")
                    self.assertEqual(result["after"], restore_to[step_id])
                    if result["protection_ref"] is not None:
                        protections.append(result["protection_ref"])
                # A later inverse step may supersede an earlier after-state
                # for the same resource. Only the final planned state is live.
                final_states = {
                    step["resource_id"]: step["restore_to"] for step in steps
                }
                for resource_id, expected in final_states.items():
                    self.assertEqual(snapshot(Path(targets[resource_id])), expected)
                self.assertTrue(protections)
                for protection in protections:
                    self.assertEqual(
                        snapshot(Path(protection["path"])), protection["state"]
                    )
                # The restoration is neither rolled back nor repaired, and the
                # concurrent change is preserved exactly as it landed; every
                # genuine input stays byte-identical.
                self.assertEqual(batch.agents.read_bytes(), batch.body)
                if change == "modify":
                    self.assertEqual(cited.read_bytes(), damaged)
                elif change == "delete":
                    self.assertFalse(cited.exists())
                else:
                    self.assertEqual(missing_path.read_bytes(), reappeared)
                self.assertEqual(manifest_path.read_bytes(), manifest_before)
                self.assertEqual(apply_path.read_bytes(), apply_before)
                self.assertEqual(output_path.read_bytes(), evidence_before)

    def test_recovery_plan_rechecks_cited_sources_before_accepted_return(self):
        import sbtd_recovery

        damaged = b'{"late cited source drift": true}\n'
        real_validate_context = sbtd_recovery._validate_context
        for ref_key, change in (
            ("manifest_ref", "modify"),
            ("apply_receipt_ref", "delete"),
        ):
            with self.subTest(ref=ref_key, change=change):
                (
                    batch,
                    manifest_path,
                    apply_path,
                    missing_path,
                    output_path,
                    copies,
                ) = _reconciled_batch_citing_copied_inputs(self)
                cited = copies[ref_key]
                names_before = set(os.listdir(batch.evidence))
                manifest_before = manifest_path.read_bytes()
                apply_before = apply_path.read_bytes()

                def drift_after_real_validation(
                    *args, cited=cited, change=change, **kwargs
                ):
                    # The real context validation genuinely accepts first;
                    # the cited source copy drifts only afterwards, inside
                    # the read-only planning window.
                    result = real_validate_context(*args, **kwargs)
                    _drift_cited_copy(cited, change, damaged)
                    return result

                with (
                    mock.patch.dict(os.environ, batch.environment),
                    mock.patch.object(
                        sbtd_recovery,
                        "_validate_context",
                        side_effect=drift_after_real_validation,
                    ),
                    self.assertRaises(contracts.ContractError) as failure,
                ):
                    plan_recovery(
                        manifest_path,
                        apply_receipt_path=apply_path,
                        deployment_evidence_path=output_path,
                    )
                self.assertEqual(failure.exception.code, "state-conflict")
                # Planning stays read-only: no accepted plan envelope, no new
                # private object, genuine inputs byte-identical, and the
                # drifted copy is preserved as the concurrent change left it.
                if change == "modify":
                    self.assertEqual(cited.read_bytes(), damaged)
                    self.assertEqual(set(os.listdir(batch.evidence)), names_before)
                else:
                    self.assertFalse(cited.exists())
                    self.assertEqual(
                        set(os.listdir(batch.evidence)),
                        names_before - {cited.name},
                    )
                self.assertEqual(manifest_path.read_bytes(), manifest_before)
                self.assertEqual(apply_path.read_bytes(), apply_before)
                self.assertFalse(missing_path.exists())

    def test_reconcile_rechecks_cited_manifest_bytes_before_save(self):
        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        manifest_before = manifest_path.read_bytes()
        apply_before = apply_path.read_bytes()
        damaged = manifest_before + b'\n{"late cited source drift": true}\n'
        real_validate_result = contracts.validate_deployment_result

        def drift_after_real_result(*args, **kwargs):
            # The real result validator genuinely accepts first; the cited
            # manifest bytes drift only afterwards — after every earlier
            # input guard and before the single evidence write.
            result = real_validate_result(*args, **kwargs)
            manifest_path.write_bytes(damaged)
            return result

        patches = _native_doubles(manifest)
        with (
            mock.patch.dict(os.environ, batch.environment),
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            mock.patch.object(
                contracts,
                "validate_deployment_result",
                side_effect=drift_after_real_result,
            ),
            self.assertRaises(contracts.ContractError) as failure,
        ):
            reconcile_deployment(
                manifest_path,
                apply_path,
                missing_path,
                output_path,
                confirmed=True,
            )
        self.assertEqual(failure.exception.code, "state-conflict")
        # No accepted evidence exists; the late drift is preserved exactly as
        # the concurrent change left it and the apply receipt is untouched.
        self.assertFalse(output_path.exists())
        self.assertFalse(missing_path.exists())
        self.assertEqual(manifest_path.read_bytes(), damaged)
        self.assertEqual(apply_path.read_bytes(), apply_before)


class CurrentStateFinalSnapshotTests(unittest.TestCase):
    def setUp(self):
        # Late-artifact drift targets are the project file, its file backup
        # and the project report; none is a sibling skill directory.
        _focused_installation_templates(self)

    def test_reconcile_rechecks_artifacts_after_provenance_validation(self):
        for artifact in ("target", "original", "installation", "report"):
            with self.subTest(artifact=artifact):
                self._assert_late_artifact_rejected("reconcile", artifact)

    def test_reconcile_rechecks_historical_receipt_absence_before_publishing(self):
        from sbtd_deployment_smoke import require_retained_batch_trees

        batch, manifest, manifest_path, apply_path, missing_path = _interrupted_deployment(self)
        output = batch.evidence / "current-state-evidence.json"
        appeared = b"concurrent historical evidence\n"

        def return_historical_evidence(payload):
            require_retained_batch_trees(payload)
            missing_path.write_bytes(appeared)

        with (
            mock.patch("sbtd_deployment_smoke.require_retained_batch_trees", side_effect=return_historical_evidence),
            self.assertRaises(contracts.ContractError) as refusal,
        ):
            _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output)
        self.assertEqual(refusal.exception.code, "state-conflict")
        self.assertEqual(missing_path.read_bytes(), appeared)
        self.assertFalse(output.exists())

    def test_reconcile_rechecks_report_after_retained_tree_inspection(self):
        from sbtd_deployment_smoke import require_retained_batch_trees

        batch, manifest, manifest_path, apply_path, missing_path = _interrupted_deployment(self)
        output = batch.evidence / "current-state-evidence.json"
        smoke_dir = batch.evidence / "deployment-smoke"
        historical = set(smoke_dir.glob("*/*.json"))
        changed = b"operator replaced the current observation\n"
        report = None

        def edit_report_after_tree_check(payload):
            nonlocal report
            require_retained_batch_trees(payload)
            report, = set(smoke_dir.glob("*/*.json")) - historical
            report.write_bytes(changed)

        with (
            mock.patch("sbtd_deployment_smoke.require_retained_batch_trees", side_effect=edit_report_after_tree_check),
            self.assertRaises(contracts.ContractError) as refusal,
        ):
            _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output)
        self.assertEqual(refusal.exception.code, "state-conflict")
        self.assertIsNotNone(report)
        self.assertEqual(report.read_bytes(), changed)
        self.assertFalse(missing_path.exists())
        self.assertFalse(output.exists())

    def test_verify_rechecks_artifacts_after_provenance_validation(self):
        for artifact in ("target", "original", "installation", "report"):
            with self.subTest(artifact=artifact):
                self._assert_late_artifact_rejected("verify", artifact)

    def _assert_late_artifact_rejected(self, consumer, artifact):
        import sbtd_migration as migration

        batch, manifest, manifest_path, apply_path, missing_path = (
            _interrupted_deployment(self)
        )
        output_path = batch.evidence / "current-state-evidence.json"
        if consumer == "verify":
            _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)
        input_bytes = {path: path.read_bytes() for path in (manifest_path, apply_path)}
        evidence_bytes = output_path.read_bytes() if output_path.exists() else None
        real_context = migration._validate_context
        real_provenance = migration._require_reconciliation_provenance
        context_complete = False
        changed = None

        def complete_real_context(*args, **kwargs):
            nonlocal context_complete
            result = real_context(*args, **kwargs)
            context_complete = True
            return result

        def drift_after_real_provenance(manifest_document, deployment_document, **kwargs):
            nonlocal changed
            references = real_provenance(manifest_document, deployment_document, **kwargs)
            if context_complete and changed is None:
                if artifact == "target":
                    path = batch.agents
                elif artifact == "original":
                    reference = next(
                        row["backup_ref"]
                        for row in migration._result_index(deployment_document).values()
                        if row["backup_ref"] is not None
                        and row["backup_ref"]["state"]["type"] == "file"
                    )
                    path = Path(reference["path"])
                elif artifact == "installation":
                    path = next(
                        Path(operation["target"])
                        for operation in manifest["payload"]["shared_operations"]
                        if operation["phase"] == "deploy"
                        and operation["change"]["kind"] == "copy-file"
                    )
                else:
                    path = Path(deployment_document["payload"]["projects"][0]["report_refs"][0]["path"])
                damaged = path.read_bytes() + b"\nconcurrent artifact drift\n"
                path.write_bytes(damaged)
                changed = path, damaged
            return references

        with (
            mock.patch.dict(os.environ, batch.environment),
            mock.patch.object(migration, "_validate_context", side_effect=complete_real_context),
            mock.patch.object(
                migration, "_require_reconciliation_provenance",
                side_effect=drift_after_real_provenance,
            ),
            self.assertRaises(contracts.ContractError),
        ):
            if consumer == "reconcile":
                _reconcile(batch, manifest, manifest_path, apply_path, missing_path, output_path)
            else:
                verify_migration(manifest_path, apply_path, output_path)
        self.assertIsNotNone(changed)
        path, damaged = changed
        self.assertEqual(path.read_bytes(), damaged)
        self.assertEqual({path: path.read_bytes() for path in input_bytes}, input_bytes)
        if evidence_bytes is None:
            self.assertFalse(output_path.exists())
        else:
            self.assertEqual(output_path.read_bytes(), evidence_bytes)
        self.assertFalse(missing_path.exists())


class CurrentStateRetrySnapshotTests(unittest.TestCase):
    def setUp(self):
        # The retry result set mirrors the same manifest's evidence on both
        # sides of the equality, so catalog size never enters the invariant.
        _focused_installation_templates(self)

    def test_retry_rechecks_artifacts_after_provenance_validation(self):
        import sbtd_deployment as deployment
        import sbtd_migration as migration

        for artifact in ("target", "original", "installation", "report"):
            with self.subTest(artifact=artifact):
                batch, manifest, manifest_path, apply_path, missing_path = (
                    _interrupted_deployment(self)
                )
                previous_path = batch.evidence / "current-state-evidence.json"
                _reconcile(batch, manifest, manifest_path, apply_path, missing_path, previous_path)
                previous_bytes = previous_path.read_bytes()
                output_path = batch.evidence / "retry.json"
                real_assemble = deployment._assemble_deployment_evidence
                real_provenance = migration._require_reconciliation_provenance
                stage = {"assembled": False}
                changed = []

                def after_assembly(*args, stage=stage, real_assemble=real_assemble, **kwargs):
                    document = real_assemble(*args, **kwargs)
                    stage["assembled"] = True
                    return document

                def after_provenance(
                    manifest_document, evidence, *, artifact=artifact,
                    changed=changed, agents=batch.agents, stage=stage,
                    real_provenance=real_provenance, **kwargs,
                ):
                    references = real_provenance(manifest_document, evidence, **kwargs)
                    if stage["assembled"] and not changed:
                        if artifact == "target":
                            path = agents
                        elif artifact == "original":
                            path = Path(next(
                                row["backup_ref"]["path"]
                                for row in migration._result_index(evidence).values()
                                if row["backup_ref"] is not None
                                and row["backup_ref"]["state"]["type"] == "file"
                            ))
                        elif artifact == "installation":
                            path = next(
                                Path(operation["target"])
                                for operation in manifest["payload"]["shared_operations"]
                                if operation["phase"] == "deploy"
                                and operation["change"]["kind"] == "copy-file"
                            )
                        else:
                            path = Path(evidence["payload"]["projects"][0]["report_refs"][0]["path"])
                        damaged = path.read_bytes() + b"\nlate retry drift\n"
                        path.write_bytes(damaged)
                        changed.append((path, damaged))
                    return references

                with (
                    mock.patch.object(deployment, "_assemble_deployment_evidence", side_effect=after_assembly),
                    mock.patch.object(migration, "_require_reconciliation_provenance", side_effect=after_provenance),
                ):
                    result, code = batch.execute(
                        manifest_path, apply_path, output_path,
                        previous_path=previous_path,
                    )
                self.assertEqual(code, 5, result)
                self.assertEqual(result["status"], "failed")
                self.assertIsNone(result["deploymentEvidence"])
                self.assertFalse(output_path.exists())
                self.assertEqual(previous_path.read_bytes(), previous_bytes)
                self.assertEqual(len(changed), 1)
                path, damaged = changed[0]
                self.assertEqual(path.read_bytes(), damaged)
                self.assertEqual(
                    {row["resource_id"] for row in result["operationResults"]},
                    set(migration._result_index(json.loads(previous_bytes))),
                )


if __name__ == "__main__":
    unittest.main()
