from __future__ import annotations

import hashlib
import json
import os
import site
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from typing import Any
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from onboard_contracts import ContractError, canonical_json_bytes, seal_document
from sbtd_migration import apply_migration, runtime_versions
from sbtd_migration_files import snapshot
from sbtd_migration_plan import plan_migration
from sbtd_migration_verify import validate_deployment_reports, verify_migration

from tests.test_sbtd_migration_apply import legacy_project


class ReportFixture:
    """合成契约夹具：只证明消费者边界，不证明真实 host 或部署发生。"""

    def __init__(self, base: Path) -> None:
        self.root = base / "project"
        self.root.mkdir()
        self.private = base / "private"
        self.private.mkdir(mode=0o700)
        self.report_path = self.private / "smoke.json"
        self.summary = self.private / "smoke.md"
        self.summary.write_text("合成契约夹具；不证明真实host部署。\n", encoding="utf-8")
        self.head = "1" * 40
        self.raw: dict[str, Any] = {
            "repositoryKey": "fixture/project",
            "projectRoot": str(self.root),
            "sourceRef": "main",
            "sourceCommit": self.head,
            "worktreeState": "clean",
            "sourceRevision": "exact",
            "evidenceSource": "developer-local",
            "trigger": "manual",
            "environmentAlignment": "verified",
            "evidencePublication": "local-only",
            "e2eMode": "smoke-only",
            "mockStrategy": "none",
            "startedAt": "2026-09-19T00:01:00Z",
            "finishedAt": "2026-09-19T00:02:00Z",
            "command": ["fixture"],
            "stdout": "synthetic contract data",
            "stderr": "",
            "exitCode": 0,
            "timedOut": False,
        }
        self.envelope: dict[str, Any] = {
            "schemaVersion": 1,
            "runId": "fixture-smoke",
            "createdAt": "2026-09-19T00:02:00Z",
            "evidenceSource": "developer-local",
            "trigger": "manual",
            "repository": {
                "repositoryKey": "fixture/project",
                "sourceRef": "main",
                "sourceCommit": self.head,
                "worktreeState": "clean",
            },
            "sourceRevision": "exact",
            "environmentAlignment": "verified",
            "e2eMode": "smoke-only",
            "mockStrategy": "none",
            "featureSources": [],
            "reports": [
                {
                    "testType": "api",
                    "path": str(self.report_path),
                    "summaryMd": str(self.summary),
                    "sha256": "",
                    "status": "passed",
                    "mode": "smoke-only",
                }
            ],
            "evidencePublication": "local-only",
            "secretsRedacted": True,
        }
        self.evidence_path = self.private / "smoke.evidence.json"
        self.project: dict[str, Any] = {
            "root": str(self.root),
            "source_ref": "main",
            "head": self.head,
            "report_refs": [],
        }
        self.deployment = {
            "started_at": "2026-09-19T00:00:00Z",
            "finished_at": "2026-09-19T00:03:00Z",
        }

    def enable_typed_auxiliary(self, mode: str = "mock-backed") -> None:
        reports = self.root / "reports"
        reports.mkdir()
        feature = self.root / "features/auxiliary.feature"
        feature.parent.mkdir()
        feature.write_text("Feature: auxiliary evidence\n")
        self.report_path = reports / "smoke.json"
        self.summary = reports / "smoke.md"
        self.summary.write_text("合成 API 摘要；不证明真实host部署。\n", encoding="utf-8")
        self.auxiliary_path = reports / "unit.xml"
        self.auxiliary_summary = reports / "unit.md"
        self.auxiliary_summary.write_text("合成辅助报告；不证明 smoke。\n", encoding="utf-8")
        locator = {
            "repositoryKey": "fixture/project",
            "path": "features/auxiliary.feature",
            "feature": "Auxiliary",
            "scenario": "typed evidence",
            "sourceRef": "main",
            "sourceCommit": self.head,
        }
        digest = hashlib.sha256(
            canonical_json_bytes(
                {
                    "examplesFingerprint": None,
                    "feature": locator["feature"],
                    "path": locator["path"],
                    "repositoryKey": locator["repositoryKey"],
                    "rule": None,
                    "scenario": locator["scenario"],
                    "sourceCommit": locator["sourceCommit"],
                    "sourceRef": locator["sourceRef"],
                }
            )
        ).hexdigest()
        locator["sourceLocatorDigest"] = digest
        self.envelope.update(
            {
                "schemaVersion": 2,
                "sourceLocators": [locator],
                "scenarioLinks": [
                    {
                        "sourceLocatorDigest": digest,
                        "reportSha256": "",
                        "reportFormat": "junit-xml-v1",
                        "testCaseSelector": {
                            "suites": ["auxiliary"],
                            "classname": "fixture.auxiliary",
                            "name": "typed evidence",
                            "file": "features/auxiliary.feature",
                        },
                    }
                ],
            }
        )
        self.envelope["reports"][0].update(
            {
                "path": "reports/smoke.json",
                "summaryMd": "reports/smoke.md",
                "reportFormat": "generic",
            }
        )
        self.envelope["reports"].append(
            {
                "testType": "unit",
                "path": "reports/unit.xml",
                "summaryMd": "reports/unit.md",
                "sha256": "",
                "status": "passed",
                "mode": mode,
                "reportFormat": "junit-xml-v1",
            }
        )

    def _auxiliary_xml(self) -> str:
        return (
            '<testsuite name="auxiliary"><testcase '
            'classname="fixture.auxiliary" name="typed evidence" '
            'file="features/auxiliary.feature"><properties><property '
            'name="sbtd.sourceLocatorDigest" value="'
            + self.envelope["sourceLocators"][0]["sourceLocatorDigest"]
            + '"/></properties></testcase></testsuite>'
        )

    def save(self) -> None:
        self.report_path.write_text(json.dumps(self.raw))
        self.envelope["reports"][0]["sha256"] = hashlib.sha256(
            self.report_path.read_bytes()
        ).hexdigest()
        if hasattr(self, "auxiliary_path"):
            self.auxiliary_path.write_text(self._auxiliary_xml())
            self.envelope["reports"][1]["sha256"] = hashlib.sha256(
                self.auxiliary_path.read_bytes()
            ).hexdigest()
            self.envelope["scenarioLinks"][0]["reportSha256"] = self.envelope[
                "reports"
            ][1]["sha256"]
        self.evidence_path.write_text(json.dumps(self.envelope))
        self.refresh_refs()

    def refresh_refs(self) -> None:
        paths = [self.evidence_path, self.report_path, self.summary]
        if hasattr(self, "auxiliary_path"):
            paths.extend((self.auxiliary_path, self.auxiliary_summary))
        self.project["report_refs"] = [
            {
                "path": str(path),
                "state": {
                    "type": "file",
                    "checksum": hashlib.sha256(path.read_bytes()).hexdigest(),
                },
            }
            for path in paths
        ]


class DeploymentReportTests(unittest.TestCase):
    def test_a_passing_envelope_cannot_hide_a_failed_raw_run(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ReportFixture(Path(directory).resolve())
            fixture.save()
            validate_deployment_reports(fixture.deployment, fixture.project)
            fixture.raw["exitCode"] = 1
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)
            self.assertEqual(json.loads(fixture.report_path.read_text())["exitCode"], 1)


def _tree_bytes(base: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(base)): path.read_bytes()
        for path in base.rglob("*")
        if path.is_file()
    }


class DeploymentReportAcceptanceTests(unittest.TestCase):
    def build(self, base: Path) -> ReportFixture:
        fixture = ReportFixture(base)
        fixture.save()
        return fixture

    def test_a_genuine_current_api_smoke_is_accepted_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            before = _tree_bytes(base)
            self.assertIsNone(
                validate_deployment_reports(fixture.deployment, fixture.project)
            )
            self.assertEqual(_tree_bytes(base), before)

    def test_a_stale_raw_run_is_safely_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["startedAt"] = "2026-09-18T23:59:00Z"
            fixture.save()
            before = _tree_bytes(base)
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)
            self.assertEqual(_tree_bytes(base), before)

    def test_a_raw_run_finished_after_the_attempt_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["finishedAt"] = "2026-09-19T00:04:00Z"
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_timed_out_raw_run_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["timedOut"] = True
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_raw_run_bound_to_another_root_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["projectRoot"] = str(fixture.private)
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_raw_run_bound_to_another_revision_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["sourceCommit"] = "2" * 40
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_mocked_report_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.envelope["mockStrategy"] = "user-approved"
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_an_unverified_environment_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.envelope["environmentAlignment"] = "unverified"
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_failed_report_entry_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.envelope["reports"][0]["status"] = "failed"
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_project_without_an_api_smoke_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.envelope["reports"][0]["testType"] = "unit"
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_missing_summary_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.summary.unlink()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_typed_mock_backed_auxiliary_report_is_allowed(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ReportFixture(Path(directory).resolve())
            fixture.enable_typed_auxiliary("mock-backed")
            fixture.save()

            self.assertIsNone(
                validate_deployment_reports(fixture.deployment, fixture.project)
            )

    def test_a_forged_auxiliary_case_binding_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ReportFixture(Path(directory).resolve())
            fixture.enable_typed_auxiliary()
            fixture.save()
            fixture.auxiliary_path.write_text(
                fixture._auxiliary_xml().replace(
                    fixture.envelope["sourceLocators"][0]["sourceLocatorDigest"],
                    "0" * 64,
                )
            )
            fixture.envelope["reports"][1]["sha256"] = hashlib.sha256(
                fixture.auxiliary_path.read_bytes()
            ).hexdigest()
            fixture.envelope["scenarioLinks"][0]["reportSha256"] = fixture.envelope[
                "reports"
            ][1]["sha256"]
            fixture.evidence_path.write_text(json.dumps(fixture.envelope))
            fixture.refresh_refs()

            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_stale_auxiliary_provenance_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ReportFixture(Path(directory).resolve())
            fixture.enable_typed_auxiliary()
            fixture.save()
            locator = fixture.envelope["sourceLocators"][0]
            locator["sourceCommit"] = "2" * 40
            locator["sourceLocatorDigest"] = hashlib.sha256(
                canonical_json_bytes(
                    {
                        "examplesFingerprint": None,
                        "feature": locator["feature"],
                        "path": locator["path"],
                        "repositoryKey": locator["repositoryKey"],
                        "rule": None,
                        "scenario": locator["scenario"],
                        "sourceCommit": locator["sourceCommit"],
                        "sourceRef": locator["sourceRef"],
                    }
                )
            ).hexdigest()
            fixture.envelope["scenarioLinks"][0]["sourceLocatorDigest"] = locator[
                "sourceLocatorDigest"
            ]
            fixture.auxiliary_path.write_text(fixture._auxiliary_xml())
            fixture.envelope["reports"][1]["sha256"] = hashlib.sha256(
                fixture.auxiliary_path.read_bytes()
            ).hexdigest()
            fixture.envelope["scenarioLinks"][0]["reportSha256"] = fixture.envelope[
                "reports"
            ][1]["sha256"]
            fixture.evidence_path.write_text(json.dumps(fixture.envelope))
            fixture.refresh_refs()

            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_auxiliary_commit_hex_case_does_not_change_identity(self):
        from sbtd_migration_verify import _evidence_validator

        with tempfile.TemporaryDirectory() as directory:
            fixture = ReportFixture(Path(directory).resolve())
            fixture.head = "a" * 40
            fixture.project["head"] = fixture.head
            fixture.raw["sourceCommit"] = fixture.head
            fixture.envelope["repository"]["sourceCommit"] = fixture.head
            fixture.enable_typed_auxiliary()
            locator = fixture.envelope["sourceLocators"][0]
            locator["sourceCommit"] = fixture.head.upper()
            locator["sourceLocatorDigest"] = (
                _evidence_validator().source_locator_digest(locator)
            )
            fixture.envelope["scenarioLinks"][0]["sourceLocatorDigest"] = locator[
                "sourceLocatorDigest"
            ]
            fixture.save()
            validate_deployment_reports(fixture.deployment, fixture.project)

    def test_auxiliary_locator_cannot_claim_another_repository_or_ref(self):
        from sbtd_migration_verify import _evidence_validator

        for key, value in (
            ("repositoryKey", "foreign/project"),
            ("sourceRef", "foreign-branch"),
        ):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                fixture = ReportFixture(Path(directory).resolve())
                fixture.enable_typed_auxiliary()
                locator = fixture.envelope["sourceLocators"][0]
                locator[key] = value
                locator["sourceLocatorDigest"] = (
                    _evidence_validator().source_locator_digest(locator)
                )
                fixture.envelope["scenarioLinks"][0]["sourceLocatorDigest"] = locator[
                    "sourceLocatorDigest"
                ]
                fixture.save()
                with self.assertRaises(ContractError) as error:
                    validate_deployment_reports(fixture.deployment, fixture.project)
                self.assertEqual(error.exception.code, "report-acceptance")

    def test_a_summary_must_be_a_declared_bound_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.project["report_refs"] = [
                reference
                for reference in fixture.project["report_refs"]
                if reference["path"] != str(fixture.summary)
            ]
            fixture.summary.write_text("changed without a bound reference\n")
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_naive_report_timestamp_is_refused_as_contract_error(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["startedAt"] = "2026-09-19T00:01:00"
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_raw_run_provenance_must_match_the_envelope(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["sourceRevision"] = "dirty"
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_missing_raw_report_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.report_path.unlink()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_changed_report_breaks_its_bound_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.report_path.write_text(
                json.dumps({**fixture.raw, "stdout": "changed"})
            )
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_report_outside_the_declared_refs_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            foreign = fixture.private / "foreign.json"
            foreign.write_bytes(fixture.report_path.read_bytes())
            fixture.envelope["reports"][0]["path"] = str(foreign)
            fixture.evidence_path.write_text(json.dumps(fixture.envelope))
            fixture.refresh_refs()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_an_envelope_created_before_the_attempt_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.envelope["createdAt"] = "2026-09-18T23:00:00Z"
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_an_inverted_attempt_window_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.deployment["started_at"] = "2026-09-19T00:04:00Z"
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_null_ref_non_git_identity_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.project["source_ref"] = None
            fixture.project["head"] = None
            fixture.envelope["repository"]["sourceRef"] = "non-git"
            fixture.envelope["repository"]["sourceCommit"] = None
            fixture.envelope["repository"]["worktreeState"] = "unknown"
            fixture.envelope["sourceRevision"] = "unknown"
            fixture.raw["sourceRef"] = "non-git"
            fixture.raw["sourceCommit"] = None
            fixture.raw["worktreeState"] = "unknown"
            fixture.raw["sourceRevision"] = "unknown"
            fixture.save()
            before = _tree_bytes(base)
            self.assertIsNone(
                validate_deployment_reports(fixture.deployment, fixture.project)
            )
            self.assertEqual(_tree_bytes(base), before)

    def test_a_null_ref_detached_identity_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.project["source_ref"] = None
            fixture.project["head"] = "2" * 40
            fixture.envelope["repository"]["sourceRef"] = "HEAD"
            fixture.envelope["repository"]["sourceCommit"] = "2" * 40
            fixture.raw["sourceRef"] = "HEAD"
            fixture.raw["sourceCommit"] = "2" * 40
            fixture.save()
            self.assertIsNone(
                validate_deployment_reports(fixture.deployment, fixture.project)
            )

    def test_a_retained_report_inside_the_apply_epoch_is_accepted_on_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.deployment["previous_deployment_id"] = "f" * 64
            fixture.deployment["started_at"] = "2026-09-19T00:05:00Z"
            fixture.deployment["finished_at"] = "2026-09-19T00:06:00Z"
            epoch_started = "2026-09-19T00:00:30Z"
            self.assertIsNone(
                validate_deployment_reports(
                    fixture.deployment, fixture.project, epoch_started=epoch_started
                )
            )

    def test_a_retained_report_before_the_apply_epoch_is_refused_on_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.deployment["previous_deployment_id"] = "f" * 64
            fixture.deployment["started_at"] = "2026-09-19T00:05:00Z"
            fixture.deployment["finished_at"] = "2026-09-19T00:06:00Z"
            fixture.raw["startedAt"] = "2026-09-19T00:00:10Z"
            fixture.save()
            epoch_started = "2026-09-19T00:00:30Z"
            with self.assertRaises(ContractError):
                validate_deployment_reports(
                    fixture.deployment, fixture.project, epoch_started=epoch_started
                )

    def test_a_naive_apply_epoch_is_refused_as_contract_error(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.deployment["previous_deployment_id"] = "f" * 64
            fixture.deployment["started_at"] = "2026-09-19T00:05:00Z"
            fixture.deployment["finished_at"] = "2026-09-19T00:06:00Z"
            with self.assertRaises(ContractError):
                validate_deployment_reports(
                    fixture.deployment,
                    fixture.project,
                    epoch_started="2026-09-19T00:00:30",
                )

    def test_a_raw_run_without_a_command_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            del fixture.raw["command"]
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_raw_run_with_an_empty_command_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["command"] = []
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_raw_run_without_captured_output_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            del fixture.raw["stdout"]
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_a_raw_run_with_a_contradictory_process_exit_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = self.build(base)
            fixture.raw["processExitCode"] = 1
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)

    def test_an_explicit_unknown_process_exit_is_not_a_missing_legacy_field(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.build(Path(directory).resolve())
            fixture.raw["processExitCode"] = None
            fixture.save()
            with self.assertRaises(ContractError):
                validate_deployment_reports(fixture.deployment, fixture.project)


class MigrationVerifyPathTests(unittest.TestCase):
    """Real isolated deploy plus report variants; no actual host acceptance."""

    def test_a_complete_migration_verifies_without_writes(self):
        from sbtd_deployment import execute_migration_deployment, load_deployment_context
        from tests.test_sbtd_codex_deployment import _isolated_home
        from tests.test_sbtd_migration_rc3_graft import _smoke_refs

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = legacy_project(base, "project")
            home, vault, evidence = (
                base / name for name in ("home", "vault", "evidence")
            )
            for path in (home, vault, evidence):
                path.mkdir(mode=0o700)
            environment = _isolated_home(home, home / ".codex", home / ".agent/skills")
            with mock.patch.dict(os.environ, environment):
                manifest = plan_migration(
                    [root],
                    vault,
                    "fixture-custodian",
                    None,
                    tool_versions=runtime_versions(),
                    deployment_mode="init-projects",
                )
                manifest_path = evidence / "manifest.json"
                manifest_path.write_bytes((json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
                applied, apply_code = apply_migration(
                    manifest_path, confirmed=True, no_routing_approvals=True
                )
                self.assertEqual(apply_code, 0, applied)
                apply_id = applied["migration"]["apply_receipt"]["apply_id"]
                apply_path = evidence / f"apply-{apply_id}.json"
                deployment_path = evidence / "deployment.json"
                context = load_deployment_context(
                    manifest_path, apply_path, deployment_path, previous_path=None,
                    mode="init-projects", roots=[root], hooks_authorized=False,
                )
                deployed, deploy_code = execute_migration_deployment(context)
                self.assertEqual((deploy_code, deployed["status"]), (0, "succeeded"), deployed)

                before = snapshot(base)
                verified, exit_code = verify_migration(
                    manifest_path, apply_path, deployment_path
                )
                self.assertEqual(exit_code, 0, verified)
                self.assertEqual(verified["status"], "verified")
                self.assertEqual(
                    {
                        project["root"]: project["status"]
                        for project in verified["projects"]
                    },
                    {str(root): "verified"},
                )
                self.assertEqual(snapshot(base), before)
                retired = root / ".codex/agents/trellis-implement.toml"
                self.assertFalse(retired.exists())
                payload_project = verified["migration"]["verification"]["payload"][
                    "projects"
                ][0]
                self.assertNotIn(
                    str(retired),
                    [asset["path"] for asset in payload_project["retained_assets"]],
                )
                self.assertEqual(
                    [
                        candidate["target"]
                        for candidate in payload_project["cleanup_candidates"]
                    ],
                    [str(root / ".trellis")],
                )

                copies = base / "private-copies"
                copies.mkdir(mode=0o700)
                copied_paths = tuple(copies / f"copy-{path.name}" for path in (
                    manifest_path, apply_path, deployment_path
                ))
                for source, destination in zip((manifest_path, apply_path, deployment_path), copied_paths):
                    destination.write_bytes(source.read_bytes())
                inputs = (manifest_path, apply_path)
                input_bytes = tuple(path.read_bytes() for path in inputs)
                for path in inputs:
                    path.unlink()
                before_copies = snapshot(base)
                try:
                    copied, copied_code = verify_migration(*copied_paths)
                    self.assertEqual((copied_code, copied["status"]), (0, "verified"))
                    self.assertEqual(snapshot(base), before_copies)
                finally:
                    for path, raw in zip(inputs, input_bytes):
                        path.write_bytes(raw)

                # The manifest ID does not change with whitespace; the
                # captured input digest does.
                copied_paths[0].write_bytes(copied_paths[0].read_bytes() + b"\n")
                changed, changed_code = verify_migration(*copied_paths)
                self.assertEqual((changed_code, changed["status"]), (3, "failed"))

                payload = json.loads(deployment_path.read_bytes())["payload"]
                project = payload["projects"][0]
                cli_refs = project["report_refs"]
                native_refs = _smoke_refs(evidence, root, payload["started_at"], payload["finished_at"])
                envelope_path = next(
                    Path(ref["path"]) for ref in native_refs if ref["path"].endswith(".evidence.json")
                )
                native = json.loads(envelope_path.read_bytes())
                report_path = Path(native["reports"][0]["path"])
                raw_report = json.loads(report_path.read_bytes())
                report_path.write_bytes(canonical_json_bytes({**raw_report, "schemaVersion": 1}))
                report_state = snapshot(report_path)
                native["reports"][0]["sha256"] = report_state["checksum"]
                envelope_path.write_bytes(canonical_json_bytes(native))
                for ref in native_refs:
                    if ref["path"] in {str(report_path), str(envelope_path)}:
                        ref["state"] = snapshot(Path(ref["path"]))
                malformed = evidence / "malformed-native.json"
                malformed.write_bytes(canonical_json_bytes({**native, "reports": None}))
                malformed_ref = {"path": str(malformed), "state": snapshot(malformed)}
                unreadable = evidence / "unreadable.evidence.json"
                unreadable.write_bytes(b'{"schemaVersion":')
                unreadable_ref = {"path": str(unreadable), "state": snapshot(unreadable)}
                unsupported = evidence / "unsupported.evidence.json"
                unsupported.write_bytes(canonical_json_bytes({**native, "schemaVersion": 3}))
                unsupported_ref = {"path": str(unsupported), "state": snapshot(unsupported)}
                cases = (
                    ("native-only", native_refs, (3, "failed")),
                    ("both", cli_refs + native_refs, (0, "verified")),
                    ("missing-cli-summary", cli_refs[:1], (3, "failed")),
                    ("malformed-native", [*cli_refs, malformed_ref, *native_refs[1:]], (3, "failed")),
                    ("invalid-json-sidecar", [*cli_refs, *native_refs, unreadable_ref], (3, "failed")),
                    ("unknown-schema-sidecar", [*cli_refs, *native_refs, unsupported_ref], (3, "failed")),
                )
                for case, refs, expected in cases:
                    with self.subTest(case=case):
                        candidate = evidence / f"deployment-{case}.json"
                        candidate_payload = {**payload, "projects": [{**project, "report_refs": refs}]}
                        candidate.write_bytes(canonical_json_bytes(seal_document(
                            "deployment_evidence", candidate_payload,
                        )))
                        before = snapshot(base)
                        result, code = verify_migration(manifest_path, apply_path, candidate)
                        self.assertEqual((code, result["status"]), expected, result)
                        self.assertEqual(snapshot(base), before)

    def test_verify_cli_rejects_historical_proof_flags_on_a_fresh_batch(self):
        from contextlib import redirect_stdout
        from io import StringIO

        from onboard import main
        from onboard_contracts import validate_document
        from sbtd_deployment import execute_migration_deployment
        from tests.test_sbtd_migration_rc3_deploy import _Batch

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                manifest_path, apply_path = batch.apply(batch.plan(deployment_mode=mode), "manifest")
                output = batch.evidence / "deployment.json"
                result, code = execute_migration_deployment(batch.load(manifest_path, apply_path, output, mode=mode))
                self.assertEqual((code, result["status"]), (0, "succeeded"), result)
                supplied = batch.evidence / "not-an-input.json"
                argv = [
                    str(SCRIPTS / "onboard.py"), "migration", "--phase", "verify", "--json",
                    "--manifest", str(manifest_path), "--apply-receipt", str(apply_path),
                    "--deployment-evidence", str(output),
                ]
                before = snapshot(base)
                for flag in ("--post-write-attestation", "--previous-deployment-evidence"):
                    with (
                        self.subTest(flag=flag),
                        mock.patch.object(sys, "argv", [*argv, flag, str(supplied)]),
                        redirect_stdout(StringIO()) as stdout,
                    ):
                        self.assertEqual(main(), 2)
                        response = json.loads(stdout.getvalue())
                        validate_document(response, "migration_envelope")
                        self.assertEqual(response["status"], "blocked")
                        self.assertEqual(response["code"], "inapplicable-historical-proof")
                        self.assertIn("historical proof options", response["reason"])
                        self.assertNotIn(str(supplied), stdout.getvalue())
                self.assertEqual(snapshot(base), before)

    def test_malformed_bound_smoke_paths_fail_only_their_project(self):
        from sbtd_deployment import execute_migration_deployment, load_deployment_context
        from sbtd_migration_verify import ONBOARD_CLI_SMOKE_SCHEMA, _onboard_cli_stamp
        from tests.test_sbtd_migration_rc3_deploy import _Batch

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            sibling = legacy_project(base, "other-project")
            roots = [batch.root, sibling]
            output = batch.evidence / "deployment.json"
            with mock.patch.dict(os.environ, batch.environment):
                manifest = plan_migration(
                    roots, batch.vault, "fixture", None,
                    tool_versions=runtime_versions(), deployment_mode="init-projects",
                )
                manifest_path, apply_path = batch.apply(manifest, "manifest")
                context = load_deployment_context(
                    manifest_path, apply_path, output, previous_path=None,
                    mode="init-projects", roots=roots, hooks_authorized=False,
                )
                deployed, code = execute_migration_deployment(context)
                self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                verified, code = verify_migration(manifest_path, apply_path, output)
                self.assertEqual((code, verified["status"]), (0, "verified"), verified)

                payload = json.loads(output.read_bytes())["payload"]
                project = next(item for item in payload["projects"] if item["root"] == str(batch.root))
                reference = next(ref for ref in project["report_refs"] if ref["path"].endswith(".json"))
                report_path = Path(reference["path"])
                report = json.loads(report_path.read_bytes())
                context_paths = (manifest_path, apply_path)
                context_bytes = (manifest_path.read_bytes(), apply_path.read_bytes())
                stamp_args = (report["command"], report["onboardVersion"], report["manifestId"], report["applyId"])
                variants = {
                    "malformed commit": {"sourceCommit": []},
                    "no producer digests": {"producer": _onboard_cli_stamp(*stamp_args, {})},
                    "partial producer digests": {"producer": _onboard_cli_stamp(
                        *stamp_args, {"manifestSha256": report["producer"]["manifestSha256"]},
                    )},
                    "malformed producer digest": {"producer": {
                        **report["producer"], "applySha256": None,
                    }},
                }
                for malformed in (12, None, "relative.json", "\x00", str(base / "sub/../forged.json")):
                    argv = list(report["command"])
                    argv[-3] = malformed
                    variants[f"malformed path {malformed!r}"] = {"command": argv}
                # Keep the exact argv and both IDs; changing only the schema
                # and dropping its producer must not pass bound verification.
                downgraded = {key: value for key, value in report.items() if key != "producer"}
                downgraded["schema"] = ONBOARD_CLI_SMOKE_SCHEMA
                candidates = {case: {**report, **changes} for case, changes in variants.items()}
                candidates["bound V1 downgrade"] = downgraded
                for case, document in candidates.items():
                    with self.subTest(case=case):
                        report_path.write_bytes(canonical_json_bytes(document))
                        reference["state"] = snapshot(report_path)
                        output.write_bytes(canonical_json_bytes(seal_document("deployment_evidence", payload)))
                        with self.assertRaises(ContractError) as fresh:
                            validate_deployment_reports(
                                payload, project, context_paths=context_paths, context_bytes=context_bytes,
                            )
                        self.assertEqual(fresh.exception.code, "report-acceptance")
                        before = snapshot(base)
                        verified, code = verify_migration(manifest_path, apply_path, output)
                        self.assertEqual((code, verified["status"]), (3, "failed"), verified)
                        self.assertEqual(
                            {row["root"]: row["status"] for row in verified["projects"]},
                            {str(batch.root): "failed", str(sibling): "verified"},
                        )
                        self.assertEqual(snapshot(base), before)

    def test_bound_smoke_without_deployment_declaration_cannot_verify(self):
        from tests.test_sbtd_migration_cleanup import VerifiedMigration

        with tempfile.TemporaryDirectory() as directory:
            fixture = VerifiedMigration(Path(directory).resolve())
            with mock.patch.dict(os.environ, fixture.environment):
                fixture.prepare(deployment_mode=None)
                self.assertIsNone(fixture.manifest["payload"]["deployment"])
                fixture.save_synthetic_deployment(fixture.apply_id)
                before = snapshot(fixture.base)
                with self.assertRaises(ContractError) as failure:
                    verify_migration(fixture.manifest_path, fixture.apply_path, fixture.deployment_path)
            self.assertEqual(failure.exception.code, "binding-violation")
            self.assertEqual(snapshot(fixture.base), before)



class HistoricalModeProofTests(unittest.TestCase):
    def test_a_self_added_post_write_mode_is_not_proof(self):
        from sbtd_migration_verify import _observe_legacy_resource

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "rules"
            target.write_bytes(b"same bytes")
            after = snapshot(target)
            state, record = _observe_legacy_resource(
                {"resource_id": "cd" * 32, "target": str(target)},
                {"status": "succeeded", "after": after, "post_write_mode": "0640"},
                None,
            )
            self.assertEqual(state, after)
            self.assertEqual((record["bytes"], record["mode"], record["status"]), ("match", "absent", "not-verified"))
            self.assertIsNone(record["mode_source"])

    def test_unreadable_absence_is_not_drift(self):
        from sbtd_migration_verify import _observe_legacy_resource

        with mock.patch("sbtd_migration_verify.snapshot_with_mode", side_effect=OSError("unreadable fixture")):
            state, record = _observe_legacy_resource(
                {"resource_id": "cd" * 32, "target": "/unreadable-fixture"}, None, None
            )
        self.assertIsNone(state)
        self.assertEqual((record["bytes"], record["status"]), ("unreadable", "not-verified"))

    def test_observed_missing_or_changed_type_is_drift(self):
        from sbtd_migration_verify import _observe_legacy_resource

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "rules"
            target.write_bytes(b"recorded bytes")
            op = {"resource_id": "cd" * 32, "target": str(target)}
            result = {"status": "succeeded", "after": snapshot(target)}
            target.unlink()
            for kind in ("absent", "directory"):
                if kind == "directory":
                    target.mkdir()
                state, record = _observe_legacy_resource(op, result, None)
                self.assertEqual(state["type"], kind)
                self.assertEqual((record["bytes"], record["status"]), ("differ", "drifted"))


class OnboardCliSmokeTests(unittest.TestCase):
    def test_completed_smoke_verifies_after_byte_identical_producer_relocation(self):
        from sbtd_deployment import execute_migration_deployment
        from tests.test_sbtd_migration_rc3_deploy import _Batch
        from tests.test_sbtd_reconciliation_lineage import _installed, _LineageAuthority

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            producer = _LineageAuthority(base)
            mode = "init-projects"
            output = batch.evidence / "deployment.json"
            with mock.patch.dict(os.environ, batch.environment):
                with _installed(producer):
                    runtime = runtime_versions()
                    manifest_path, apply_path = batch.apply(batch.plan(deployment_mode=mode), "manifest")
                    result, code = execute_migration_deployment(batch.load(manifest_path, apply_path, output, mode=mode))
                    self.assertEqual((code, result["status"]), (0, "succeeded"), result)
                    report_ref, = [
                        ref for ref in result["projects"][0]["report_refs"] if ref["path"].endswith(".json")
                    ]
                    self.assertIn(str(producer.entrypoint), json.loads(Path(report_ref["path"]).read_bytes())["command"])
                old_entrypoint = producer.entrypoint
                relocated = base / "relocated-runtime"
                producer.package.rename(relocated)
                producer.package = relocated
                self.assertFalse(old_entrypoint.exists())
                before = snapshot(base)
                with _installed(producer):
                    self.assertEqual(runtime_versions(), runtime)
                    verified, verify_code = verify_migration(manifest_path, apply_path, output)
                self.assertEqual((verify_code, verified["status"]), (0, "verified"), verified)
                self.assertEqual(snapshot(base), before)

    def test_trusted_check_projects_is_not_business_api(self):
        from sbtd_migration_verify import ONBOARD_CLI_SMOKE_SCHEMA, onboard_cli_smoke_command

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            projection = {
                "mode": "check-projects",
                "projects": [{"projectRoot": str(root), "sbtd": {"status": "success"}}],
            }
            document = {
                "schema": ONBOARD_CLI_SMOKE_SCHEMA,
                "projectRoot": str(root),
                "sourceRef": "non-git",
                "sourceCommit": None,
                "startedAt": "2026-11-27T00:00:01Z",
                "finishedAt": "2026-11-27T00:00:02Z",
                "command": onboard_cli_smoke_command(root),
                "exitCode": 0,
                "status": "passed",
                "mockStrategy": "none",
                "onboardVersion": runtime_versions()["onboard"],
                "projection": projection,
                "projectionSha256": hashlib.sha256(canonical_json_bytes(projection)).hexdigest(),
            }
            path = root / "cli-smoke.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            summary = path.with_suffix(".md")
            summary.write_text("合成契约夹具，不证明执行。\n", encoding="utf-8")
            summary_ref = {"path": str(summary), "state": snapshot(summary)}
            record = {
                "root": str(root),
                "source_ref": None,
                "head": None,
                "report_refs": [{"path": str(path), "state": snapshot(path)}, summary_ref],
            }
            payload = {
                "started_at": "2026-11-27T00:00:00Z",
                "finished_at": "2026-11-27T00:00:03Z",
                "previous_deployment_id": None,
            }
            validate_deployment_reports(payload, record)
            record["report_refs"].pop()
            with self.assertRaises(ContractError) as missing_summary:
                validate_deployment_reports(payload, record)
            self.assertEqual(missing_summary.exception.code, "report-unavailable")
            for exit_code in (False, 0.0, 1):
                with self.subTest(exit_code=exit_code):
                    document["exitCode"] = exit_code
                    path.write_text(json.dumps(document), encoding="utf-8")
                    record["report_refs"] = [{"path": str(path), "state": snapshot(path)}, summary_ref]
                    with self.assertRaisesRegex(
                        ContractError, "an Onboard CLI smoke record did not exit cleanly"
                    ) as raised:
                        validate_deployment_reports(payload, record)
                    self.assertEqual(raised.exception.code, "report-acceptance")
            document["exitCode"] = 0
            document["mockStrategy"] = "app-mocked"
            path.write_text(json.dumps(document), encoding="utf-8")
            record["report_refs"] = [{"path": str(path), "state": snapshot(path)}, summary_ref]
            with self.assertRaises(ContractError) as raised:
                validate_deployment_reports(payload, record)
            self.assertEqual(raised.exception.code, "report-acceptance")

            # A passing project check cannot replace the raw exit of a native API run.
            fixture = ReportFixture(root)
            fixture.raw["exitCode"] = 1
            fixture.save()
            project = fixture.project
            projection["projects"][0]["projectRoot"] = project["root"]
            document.update(
                projectRoot=project["root"],
                sourceRef=project["source_ref"],
                sourceCommit=project["head"],
                startedAt=fixture.raw["startedAt"],
                finishedAt=fixture.raw["finishedAt"],
                command=onboard_cli_smoke_command(fixture.root),
                mockStrategy="none",
                projectionSha256=hashlib.sha256(canonical_json_bytes(projection)).hexdigest(),
            )
            path.write_text(json.dumps(document), encoding="utf-8")
            project["report_refs"].extend(({"path": str(path), "state": snapshot(path)}, summary_ref))
            with self.assertRaisesRegex(
                ContractError, "an API smoke raw run did not exit cleanly"
            ) as raised:
                validate_deployment_reports(fixture.deployment, project)
            self.assertEqual(raised.exception.code, "report-acceptance")

    @unittest.skipUnless(os.name == "posix", "requires a separate symlinked Python environment")
    def test_completed_bound_smoke_accepts_equivalent_interpreter_not_arbitrary_argv(self):
        from onboard_contracts import load_document
        from sbtd_migration_verify import (
            ONBOARD_CLI_SMOKE_BOUND_SCHEMA, ONBOARD_CLI_SMOKE_SCHEMA, onboard_cli_smoke_producer,
        )
        from tests.test_sbtd_deployment_smoke import _applied_retained_project

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest_path, apply_path = _applied_retained_project(base)
            context_paths = (manifest_path, apply_path)
            context_bytes = (manifest_path.read_bytes(), apply_path.read_bytes())
            manifest = load_document(context_bytes[0], "manifest")
            declared = manifest["payload"]["projects"][0]
            producer_env = base / "historical-producer"
            venv.EnvBuilder(system_site_packages=True, symlinks=True).create(producer_env)
            # Use the same declared dependencies in an independently launched environment.
            dependency_path = Path(site.getsitepackages([str(producer_env)])[0])
            (dependency_path / "fixture-dependencies.pth").write_text(
                "\n".join(site.getsitepackages()) + "\n", encoding="utf-8"
            )
            producer = producer_env / "bin" / "python"
            completed = subprocess.run(
                [
                    str(producer), "-I", "-B", "-c",
                    "import json,sys;from pathlib import Path;"
                    "sys.path.insert(0,sys.argv[1]);"
                    "from sbtd_deployment_smoke import run_project_smoke;"
                    "root,evidence,manifest,applied=map(Path,sys.argv[2:]);"
                    "print(json.dumps(run_project_smoke(root,evidence,context_paths=(manifest,applied))))",
                    str(SCRIPTS), str(root), str(evidence), str(manifest_path), str(apply_path),
                ],
                capture_output=True, text=True, encoding="utf-8", check=False, timeout=30,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            refs = json.loads(completed.stdout)
            report_path = Path(refs[0]["path"])
            report = json.loads(report_path.read_bytes())
            self.assertEqual(report["schema"], ONBOARD_CLI_SMOKE_BOUND_SCHEMA)
            self.assertEqual(report["command"][0], str(producer))
            self.assertNotEqual(report["command"][0], sys.executable)
            payload = {
                "manifest_id": manifest["manifest_id"],
                "apply_id": load_document(context_bytes[1], "apply_receipt")["apply_id"],
                "started_at": report["startedAt"],
                "finished_at": report["finishedAt"],
                "previous_deployment_id": None,
            }
            record = {key: declared[key] for key in ("root", "source_ref", "head")}
            record["report_refs"] = refs
            producer.unlink()
            # A genuine sealed capture survives removal of its original launcher.
            validate_deployment_reports(
                payload, record, context_paths=context_paths, context_bytes=context_bytes,
                verified_manifest=manifest,
            )

            def accept(document, *, historical=True):
                report_path.write_bytes(canonical_json_bytes(document))
                record["report_refs"] = [{"path": str(report_path), "state": snapshot(report_path)}, refs[1]]
                validate_deployment_reports(
                    payload, record, context_paths=context_paths, context_bytes=context_bytes,
                    verified_manifest=manifest if historical else None,
                )

            different = base / "unproved"
            different.mkdir()
            other_script = different / "scripts" / "onboard.py"
            recorded = report["command"]
            legacy = {key: value for key, value in report.items() if key != "producer"}
            legacy["schema"] = ONBOARD_CLI_SMOKE_SCHEMA
            legacy_argv = [*recorded[:3], *recorded[5:]]
            legacy_invocation = {
                **report,
                "command": legacy_argv,
                "producer": onboard_cli_smoke_producer(
                    legacy_argv, report["onboardVersion"], report["manifestId"], report["applyId"],
                    context_bytes=context_bytes,
                ),
            }
            bad_reports = (
                {**report, "command": [str(different), *recorded[1:]]},
                {**report, "command": [*recorded[:7], str(other_script), *recorded[8:]]},
                {**report, "command": [*recorded[:-1], str(base / "other-apply.json")]},
                {**report, "command": recorded, "applyId": "different-apply"},
                {**report, "producer": {**report["producer"], "imageSha256": "0" * 64}},
                legacy,
                legacy_invocation,
            )
            for invalid in bad_reports:
                with self.subTest(command=invalid["command"]), self.assertRaises(ContractError) as error:
                    accept(invalid)
                self.assertEqual(error.exception.code, "report-acceptance")
            with self.assertRaises(ContractError) as fresh:
                accept(report, historical=False)
            self.assertEqual(fresh.exception.code, "report-acceptance")


if __name__ == "__main__":
    unittest.main()
