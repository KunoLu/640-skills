"""rc.3 migration: exact lineage hop, D7 rows, no write authority.

The measured rc.2 onboard hash is not the installed signed predecessor or
successor. These tests do not sign or replace the release lineage pair.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import onboard_contracts as contracts
from onboard_contracts import (
    ARCHIVED_GRAFT_PIN,
    ContractError,
    archived_graft_policy,
    canonical_json_bytes,
    operation_id,
    resource_id,
    seal_document,
)
from sbtd_deployment import legacy_graft_operations, validate_deployment_declarations
from sbtd_migration import (
    _CURRENT_RUNTIME_FILES,
    _HISTORICAL_RUNTIME_FILES,
    _lineage_signed_bytes,
    historical_lineage_grants_verify,
    apply_migration,
    runtime_versions,
)
from sbtd_migration_files import require_private_directory, save_document, snapshot, snapshot_with_mode
from sbtd_migration_verify import validate_deployment_reports, verify_migration

# Measured from the rc.2 tag with declared dependencies. Not an allowlist.
RC2_ONBOARD = (
    "runtime-sha256:5ce6943c6726af61b1bbcb2d784cac15a2c630dd768f0b8b22e6abff4a7cbe1c"
)


def _sign_pair(predecessor: str, successor: str) -> tuple[dict, bytes]:
    """Isolated fixture signature. Not the release key and not installed."""
    private = Ed25519PrivateKey.generate()
    document = {
        "schema_version": 1,
        "purpose": "runtime-lineage",
        "predecessor": predecessor,
        "successor": successor,
    }
    signature = private.sign(_lineage_signed_bytes(predecessor, successor))
    document["signature"] = base64.b64encode(signature).decode("ascii")
    public = private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    return document, public


class LineageHopTests(unittest.TestCase):
    def test_exact_predecessor_to_current_successor_is_allowed(self):
        current = "runtime-sha256:" + "ab" * 32
        sealed = "runtime-sha256:" + "cd" * 32
        pair, _public = _sign_pair(sealed, current)
        self.assertTrue(historical_lineage_grants_verify(sealed, current, pair))

    def test_wrong_successor_and_set_membership_are_rejected(self):
        current = "runtime-sha256:" + "11" * 32
        sealed = "runtime-sha256:" + "22" * 32
        other = "runtime-sha256:" + "33" * 32
        wrong, _public = _sign_pair(sealed, other)
        self.assertFalse(historical_lineage_grants_verify(sealed, current, wrong))
        unrelated, _public = _sign_pair(other, current)
        self.assertFalse(historical_lineage_grants_verify(sealed, current, unrelated))
        self.assertFalse(historical_lineage_grants_verify(current, current, wrong))

    def test_unsigned_pair_does_not_grant_verify(self):
        current = "runtime-sha256:" + "11" * 32
        sealed = "runtime-sha256:" + "22" * 32
        unsigned = {
            "schema_version": 1,
            "purpose": "runtime-lineage",
            "predecessor": sealed,
            "successor": current,
        }
        self.assertFalse(historical_lineage_grants_verify(sealed, current, unsigned))
        unsigned["signature"] = ""
        self.assertFalse(historical_lineage_grants_verify(sealed, current, unsigned))

    def test_measured_rc2_hash_is_not_the_installed_hop(self):
        installed = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "sbtd-workflow-onboard"
                / "assets"
                / "runtime-lineage.json"
            ).read_text()
        )
        self.assertNotEqual(RC2_ONBOARD, installed["predecessor"])
        self.assertNotEqual(RC2_ONBOARD, installed["successor"])
        self.assertFalse(
            historical_lineage_grants_verify(
                RC2_ONBOARD, runtime_versions()["onboard"], installed
            )
        )
        self.assertNotIn("assets/graft-build-policy.json", _CURRENT_RUNTIME_FILES)
        self.assertIn("scripts/sbtd_graft_deployment.py", _HISTORICAL_RUNTIME_FILES)

    def test_completed_apply_only_history_needs_exact_signed_recovery_hop(self):
        import sbtd_migration_plan as migration_plan
        from sbtd_recovery import apply_recovery, plan_recovery
        from tests.test_sbtd_codex_deployment import _isolated_home
        from tests.test_sbtd_migration_apply import legacy_project

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = legacy_project(base, "project")
            home, vault, evidence = (base / name for name in ("home", "vault", "evidence"))
            for path in (home, vault, evidence):
                path.mkdir(mode=0o700)
            predecessor = {"onboard": RC2_ONBOARD, "graft": ARCHIVED_GRAFT_PIN}
            current = runtime_versions()
            key, public, pair = _install_lineage(base / "trust", RC2_ONBOARD, current["onboard"])
            original_ignore = (root / ".gitignore").read_bytes()
            rules = root / "AGENTS.md"
            original_rules = b"# Rules aligned with the archived project template\n"
            rules.write_bytes(original_rules)
            hashes_path = root / ".trellis/.template-hashes.json"
            hashes = json.loads(hashes_path.read_bytes())
            hashes["hashes"]["AGENTS.md"] = hashlib.sha256(original_rules).hexdigest()
            hashes_path.write_bytes(canonical_json_bytes(hashes))
            relative = "templates/agents/AGENTS.project.md"
            template = base / "old-package" / relative
            template.parent.mkdir(parents=True)
            template.write_bytes(original_rules)
            manifest_path = evidence / "manifest.json"
            with (
                mock.patch.dict(os.environ, _isolated_home(home, home / ".codex", home / ".agent/skills")),
                mock.patch.object(migration_plan, "_PROJECT_AGENTS_TEMPLATE", template),
                mock.patch.dict(contracts._ARCHIVED_FILES, {relative: hashes["hashes"]["AGENTS.md"]}),
            ):
                with mock.patch("sbtd_migration.runtime_versions", return_value=predecessor):
                    draft = migration_plan.plan_migration(
                        [root], vault, "fixture", None, tool_versions={"onboard": RC2_ONBOARD},
                    )
                    # A retained rc.2 envelope contains the historical pin; the
                    # current plan command intentionally cannot mint this shape.
                    manifest = seal_document("manifest", {**draft["payload"], "tool_versions": predecessor})
                    manifest_path.write_bytes(canonical_json_bytes(manifest))
                    applied, code = apply_migration(manifest_path, confirmed=True, no_routing_approvals=True)
                self.assertEqual((code, applied["status"]), (0, "applied"), applied)
                self.assertFalse(legacy_graft_operations(manifest["payload"]))
                proof = manifest["payload"]["projects"][0]["agents_no_touch"]
                self.assertEqual(proof["template"], {"path": str(template), "state": snapshot(template)})
                template.write_bytes(b"# The installed rc.3 template replaces rc.2\n")
                apply_id = applied["migration"]["apply_receipt"]["apply_id"]
                apply_path = evidence / f"apply-{apply_id}.json"
                with (
                    mock.patch("sbtd_migration._LINEAGE_PUBLIC_KEY", public),
                    mock.patch("sbtd_migration._LINEAGE_DOCUMENT", pair),
                ):
                    authorized = pair.read_bytes()
                    wrong_successor = "runtime-sha256:" + "f" * 64
                    signed_bytes = _lineage_signed_bytes(RC2_ONBOARD, wrong_successor)
                    wrong = json.loads(signed_bytes)
                    wrong["signature"] = base64.b64encode(key.sign(signed_bytes)).decode("ascii")
                    pair.write_bytes(canonical_json_bytes(wrong))
                    with self.assertRaises(ContractError) as wrong_hop:
                        plan_recovery(manifest_path, apply_receipt_path=apply_path)
                    self.assertEqual(wrong_hop.exception.code, "version-conflict")
                    pair.write_bytes(authorized)
                    before = snapshot(base)
                    with self.assertRaises(ContractError) as retry:
                        apply_migration(
                            manifest_path, previous_receipt_path=apply_path,
                            confirmed=True, no_routing_approvals=True,
                        )
                    self.assertEqual(retry.exception.code, "version-conflict")
                    planned, code = plan_recovery(manifest_path, apply_receipt_path=apply_path)
                    self.assertEqual((code, planned["status"]), (0, "planned"), planned)
                    self.assertEqual(snapshot(base), before)
                    plan = planned["recovery"]["plan"]
                    self.assertEqual({step["phase"] for step in plan["payload"]["steps"]}, {"apply"})
                    self.assertNotIn(str(rules), {row["target"] for row in plan["payload"]["resources"]})
                    plan_path = evidence / "recovery-plan.json"
                    plan_path.write_bytes(canonical_json_bytes(plan))
                    rules.write_bytes(original_rules + b"Changed after recovery planning.\n")
                    drifted = snapshot(base)
                    with self.assertRaises(ContractError) as drift:
                        apply_recovery(plan_path, confirm_recovery=plan["plan_id"])
                    self.assertEqual(drift.exception.code, "state-conflict")
                    self.assertEqual(snapshot(base), drifted)
                    rules.write_bytes(original_rules)
                    restored, code = apply_recovery(plan_path, confirm_recovery=plan["plan_id"])
                    self.assertEqual((code, restored["status"]), (0, "restored"), restored)
            self.assertEqual((root / ".gitignore").read_bytes(), original_ignore)
            self.assertFalse((root / ".sbtd/developer").exists())
            self.assertEqual(rules.read_bytes(), original_rules)
            self.assertNotEqual(snapshot(template), proof["template"]["state"])
            self.assertEqual(manifest_path.read_bytes(), canonical_json_bytes(manifest))


class NewPlanTests(unittest.TestCase):
    def test_new_plan_declares_no_graft_operations(self):
        from onboard import main as onboard_main
        from tests.test_sbtd_codex_deployment import _isolated_home
        from tests.test_sbtd_migration_apply import legacy_project

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = legacy_project(base, "fresh")
            home, vault = base / "home", base / "vault"
            home.mkdir(mode=0o700)
            (home / ".codex").mkdir(mode=0o700)
            vault.mkdir(mode=0o700)
            environment = _isolated_home(home, home / ".codex", home / ".agent/skills")
            argv = [
                str(SCRIPTS / "onboard.py"), "migration", "--phase", "plan", "--json",
                "--projects-root", str(root), "--backup-root", str(vault),
                "--custodian", "fixture-custodian", "--deployment-mode", "init",
                "--deployment-platform", "codex",
            ]
            before = snapshot(base)
            with (
                mock.patch.dict(os.environ, environment),
                mock.patch.object(sys, "argv", argv),
                redirect_stdout(io.StringIO()) as stdout,
            ):
                code = onboard_main()
            result = json.loads(stdout.getvalue())
            self.assertEqual((code, result["status"]), (0, "planned"), result)
            payload = result["migration"]["manifest"]["payload"]
            self.assertEqual(payload["deployment"], {"mode": "init", "platform": "codex", "inputs": []})
            self.assertTrue(any(
                op["phase"] == "deploy" and op["target"] == str(home / ".codex/AGENTS.md")
                for op in payload["shared_operations"]
            ))
            self.assertNotIn("graft", payload["tool_versions"])
            self.assertEqual(legacy_graft_operations(payload), [])
            self.assertEqual(snapshot(base), before)

    def test_legacy_apply_refuses_sealed_inputs_before_lineage_or_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base)
            before = snapshot(base)
            for previous in (None, built["apply_path"]):
                with self.subTest(previous=previous), self.assertRaises(ContractError) as raised:
                    apply_migration(
                        built["manifest_path"], previous_receipt_path=previous,
                        confirmed=True, no_routing_approvals=True,
                    )
                self.assertEqual(raised.exception.code, "unsupported-in-rc.3")
                self.assertEqual(snapshot(base), before)


def _graft_operation(
    root: Path, target: Path, owner: str, selector: str, kind: str, earlier: list[dict],
    *, package: Path,
) -> dict:
    policy = archived_graft_policy()
    policy["path"] = str(package / "assets/graft-build-policy.json")
    rid = resource_id(owner, str(target))
    # rc.2 _operation chains by target to any earlier apply operation.
    requirement = (
        {"kind": "phase-after", "phase": "apply", "resource_id": rid}
        if any(operation["target"] == str(target) for operation in earlier)
        else {"kind": "state", "state": snapshot(target)}
    )
    return {
        "phase": "deploy",
        "resource_id": rid,
        "operation_id": operation_id("deploy", rid, selector),
        "owner_kind": owner,
        "target": str(target),
        "selector": selector,
        "change": {"kind": kind, "source_ref": policy},
        "ownership": {"kind": "template-source", "reference": policy},
        "before_requirement": requirement,
        "dependent_projects": [str(root)],
    }


def _iso(moment: datetime) -> str:
    return moment.astimezone().isoformat(timespec="microseconds")


def _z(moment: datetime) -> str:
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _stage_result(operation: dict, before: dict, after: dict, backup: dict | None) -> dict:
    return {
        "phase": operation["phase"],
        "resource_id": operation["resource_id"],
        "operation_ids": [operation["operation_id"]],
        "dependent_projects": list(operation["dependent_projects"]),
        "status": "succeeded",
        "backup_ref": backup,
        "before": before,
        "after": after,
        "error": None,
    }


def _mode_proof(
    private: Ed25519PrivateKey,
    deployment_id: str,
    operation: dict,
    mode: str,
    after: dict,
    observed_at: str,
) -> dict:
    recorded = {"type": after["type"], "checksum": after["checksum"]}
    message = {
        "schema_version": 1,
        "purpose": "post-write-mode",
        "deployment_id": deployment_id,
        "resource_id": operation["resource_id"],
        "mode": mode,
        "after": recorded,
        "observed_at": observed_at,
    }
    return {
        "kind": "signed-attestation",
        "resource_id": operation["resource_id"],
        "mode": mode,
        "after": recorded,
        "observed_at": observed_at,
        "signature": base64.b64encode(
            private.sign(canonical_json_bytes(message))
        ).decode("ascii"),
    }


def _install_lineage(directory: Path, predecessor: str, successor: str):
    require_private_directory(directory, create=True)
    private = Ed25519PrivateKey.generate()
    public = directory / "lineage.pub"
    public.write_bytes(
        private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    pair = directory / "lineage.json"
    pair.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "purpose": "runtime-lineage",
                "predecessor": predecessor,
                "successor": successor,
                "signature": base64.b64encode(
                    private.sign(_lineage_signed_bytes(predecessor, successor))
                ).decode("ascii"),
            }
        )
    )
    return private, public, pair


def _smoke_refs(
    evidence: Path, root: Path, started: str, finished: str, *,
    source_ref: str | None = None, head: str | None = None,
) -> list[dict]:
    if source_ref is None:
        source_ref = "HEAD" if head is not None else "non-git"
    report = evidence / f"smoke-{root.name}.json"
    summary = evidence / f"smoke-{root.name}.md"
    summary.write_text("合成契约夹具；不证明真实host部署。\n", encoding="utf-8")
    report.write_text(
        json.dumps(
            {
                "repositoryKey": "fixture/project",
                "projectRoot": str(root),
                "sourceRef": source_ref,
                "sourceCommit": head,
                "worktreeState": "unknown",
                "sourceRevision": "unknown",
                "evidenceSource": "developer-local",
                "trigger": "manual",
                "environmentAlignment": "verified",
                "evidencePublication": "local-only",
                "e2eMode": "smoke-only",
                "mockStrategy": "none",
                "startedAt": started,
                "finishedAt": finished,
                "command": ["fixture"],
                "stdout": "synthetic contract data",
                "stderr": "",
                "exitCode": 0,
                "timedOut": False,
            }
        )
    )
    evidence_path = evidence / f"smoke-{root.name}.evidence.json"
    evidence_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "runId": "fixture-smoke",
                "createdAt": finished,
                "evidenceSource": "developer-local",
                "trigger": "manual",
                "repository": {
                    "repositoryKey": "fixture/project",
                    "sourceRef": source_ref,
                    "sourceCommit": head,
                    "worktreeState": "unknown",
                },
                "sourceRevision": "unknown",
                "environmentAlignment": "verified",
                "e2eMode": "smoke-only",
                "mockStrategy": "none",
                "featureSources": [],
                "reports": [
                    {
                        "testType": "api",
                        "path": str(report),
                        "summaryMd": str(summary),
                        "sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                        "status": "passed",
                        "mode": "smoke-only",
                    }
                ],
                "evidencePublication": "local-only",
                "secretsRedacted": True,
            }
        )
    )
    return [
        {"path": str(path), "state": snapshot(path)}
        for path in (evidence_path, report, summary)
    ]


def build_completed_historical(
    base: Path,
    *,
    predecessor: str | None = None,
    drift: bool = True,
    signed_route: bool = False,
    signed_crlf: bool = False,
    untouched_template: bool | bytes = False,
    graph_mode: int | None = None,
    codex_registration: bool = False,
    self_installation: str | None = None,
    deduped_installation: bool = False,
    omp_mirror_name: str = "agent",
    coalesced_home: bool = False,
    released_fence: bool = False,
    omp_inherited_package: Path | None = None,
    complete_ignore: bool = False,
    archived_successor: bool = False,
    archive_scope_alias: bool = False,
    retained_legacy_skills: bool = False,
    platformless_alpha: bool = False,
) -> dict:
    """Model a completed rc.2 deployment without running Graft."""
    import sbtd_migration_plan as migration_plan
    from sbtd_migration import (
        _apply_projects,
        _apply_resource,
        _backup_sources,
        _groups,
        _prepare_backup_parent,
    )
    from sbtd_migration_files import backup_reference
    from tests.test_sbtd_migration_apply import legacy_project
    from shutil import copytree, rmtree
    from tests.test_sbtd_retirement import RC2_GRAFT_FENCE, released_codex_mcp_bytes

    roots = [legacy_project(base, name) for name in ("alpha", "beta")]
    if platformless_alpha:
        alpha = roots[0]
        rmtree(alpha / ".codex")
        (alpha / ".trellis/.template-hashes.json").write_bytes(
            canonical_json_bytes({"__version": 2, "hashes": {}})
        )
    if codex_registration:
        # Only the historical Codex registration needs standalone retirement.
        # Neither project's retained rules should carry an unrelated cleanup marker.
        for root in roots:
            (root / "AGENTS.md").write_bytes(b"# Retained project rules\n")
    agents = roots[0] / "AGENTS.md"
    skills = base / "home/.agent/skills"
    installed = skills / "sbtd-workflow-onboard"
    old_package = installed if self_installation == "exact" else base / "archived-install"
    old_ignore = old_package / "assets/migration-local-ignore.txt"
    old_ignore.parent.mkdir(parents=True)
    old_ignore.write_bytes((SCRIPTS.parent / "assets/migration-local-ignore.txt").read_bytes())
    if complete_ignore:
        for root in roots:
            ignore = root / ".gitignore"
            ignore.write_bytes(ignore.read_bytes() + old_ignore.read_bytes())
    archive_digests = {}
    if untouched_template:
        relative = "templates/agents/AGENTS.project.md"
        template = old_package / relative
        template.parent.mkdir(parents=True)
        original_rules = untouched_template if isinstance(untouched_template, bytes) else (
            b"# Aligned rules from the isolated historical fixture\n"
        )
        template.write_bytes(original_rules)
        agents.write_bytes(original_rules)
        archive_digests[relative] = hashlib.sha256(original_rules).hexdigest()
    if not codex_registration or untouched_template:
        hashes_path = roots[0] / ".trellis/.template-hashes.json"
        hashes = json.loads(hashes_path.read_bytes())
        hashes["hashes"]["AGENTS.md"] = hashlib.sha256(agents.read_bytes()).hexdigest()
        hashes_path.write_bytes(canonical_json_bytes(hashes))
    home, vault, evidence = (base / name for name in ("home", "vault", "evidence"))
    home.mkdir(exist_ok=True)
    for private_dir in (vault, evidence):
        require_private_directory(private_dir, create=True)
    environment = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "AGENT_SKILLS_DIR": str(home / ".agent/skills"),
        "PI_CODING_AGENT_DIR": str(home / ".codex" / omp_mirror_name) if coalesced_home else "",
        "PI_CONFIG_DIR": ".omp",
        "PI_CONFIG_FILES": "",
        "OMP_PROFILE": "default",
        "PI_PROFILE": "default",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "XDG_DATA_HOME": "",
    }
    if retained_legacy_skills:
        for name in ("trellis-channel", "trellis-workflow"):
            skill = Path(environment["AGENT_SKILLS_DIR"]) / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_bytes(f"---\nname: {name}\n---\n# Legacy Skill\n".encode())
            (skill / "later.md").write_bytes(b"preserve this original\n")
    successor = runtime_versions()["onboard"]
    if predecessor is None:
        predecessor = "runtime-sha256:" + hashlib.sha256(b"rc2-historical-fixture").hexdigest()
    private, public, pair = _install_lineage(base / "trust", predecessor, successor)
    approval = None
    routing_public = None
    if signed_route:
        routing_key = Ed25519PrivateKey.generate()
        routing_public = public.parent / "routing.pub"
        routing_public.write_bytes(
            routing_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        )
        approvals = []
        pause = (SCRIPTS.parent / "assets/migration-paused-agents.txt").read_bytes()
        body = (
            b"Approved body.\r\n\r\n" + RC2_GRAFT_FENCE.removesuffix(b"\n") + b"\r\nPreserved suffix.\r\n"
            if signed_crlf else b"Approved body.\n"
        )
        for root in roots:
            target = root / "AGENTS.md"
            candidate = vault / f"routing-candidate-{root.name}.md"
            candidate.write_bytes(pause + b"\n" + body)
            approvals.append({
                "role": "demo-project",
                "target_path": str(target),
                "before": snapshot(target),
                "candidate_ref": {"path": str(candidate), "state": snapshot(candidate)},
                "basis": "fixture custodian approval",
            })
        routing = {"schema_version": 1, "items": approvals}
        routing["signature"] = base64.b64encode(
            routing_key.sign(canonical_json_bytes(routing))
        ).decode("ascii")
        approval = vault / "routing-approval.json"
        approval.write_bytes(canonical_json_bytes(routing))
    with (
        mock.patch.dict(os.environ, environment),
        mock.patch.object(migration_plan, "_IGNORE_ASSET", old_ignore),
        mock.patch.object(migration_plan, "_PROJECT_AGENTS_TEMPLATE", template)
        if untouched_template else nullcontext(),
        mock.patch.object(migration_plan, "_ROUTING_APPROVAL_PUBLIC_KEY", routing_public)
        if routing_public is not None else nullcontext(),
    ):
        manifest = migration_plan.plan_migration(
            roots, vault, "fixture-custodian", None, tool_versions=runtime_versions(),
            routing_approvals=approval,
        )
    payload = manifest["payload"]
    created = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=2)
    payload["created_at"] = _iso(created)
    payload["tool_versions"] = {"onboard": predecessor, "graft": ARCHIVED_GRAFT_PIN}

    def apply_resources(document):
        with mock.patch.dict(os.environ, environment):
            _backup_sources(document)
            results = {}
            for group in _groups(document, "apply"):
                result, code = _apply_resource(document, group, previous=None)
                if code or result["status"] != "succeeded":
                    raise AssertionError(f"fixture apply failed: {result}")
                results[result["resource_id"]] = result
        return results

    if archived_successor:
        original = seal_document("manifest", payload)
        original_path = evidence / "original-manifest.json"
        original_path.write_bytes(canonical_json_bytes(original))
        original_results = apply_resources(original)
        original_apply = seal_document("apply_receipt", {
            "manifest_id": original["manifest_id"], "previous_receipt_id": None, "status": "applied",
            "projects": _apply_projects(original, original_results, None, None, originals_ready=True),
            "shared_results": [],
            "started_at": _iso(created + timedelta(seconds=1)),
            "finished_at": _iso(created + timedelta(seconds=2)),
        })
        original_apply_path = evidence / f"apply-{original_apply['apply_id']}.json"
        original_apply_path.write_bytes(canonical_json_bytes(original_apply))
        payload = json.loads(original_path.read_bytes())["payload"]
        payload["created_at"] = _iso(created + timedelta(seconds=3))
        for project in payload["projects"]:
            project["private_operations"] = [
                op for op in project["private_operations"] if op["phase"] == "cleanup"
            ]
        payload["successor"] = {
            "manifest_id": original["manifest_id"], "apply_id": original_apply["apply_id"],
            "manifest_ref": {"path": str(original_path), "state": snapshot(original_path)},
            "apply_receipt_ref": {"path": str(original_apply_path), "state": snapshot(original_apply_path)},
            "apply_results": list(original_results.values()),
        }
    payload["deployment"] = {"mode": "init-projects", "platform": "codex", "inputs": []}
    graft_ops: dict[str, list[dict]] = {}
    for project in payload["projects"]:
        root = Path(project["root"])
        earlier = project["private_operations"]
        operations = [
            _graft_operation(
                root, root / "graft", "directory", "whole-resource", "build-graft",
                earlier, package=old_package,
            ),
        ]
        if project.get("agents_no_touch") is None:
            operations.append(_graft_operation(
                root, root / "AGENTS.md", "markdown", "graft-agents", "configure-graft",
                earlier, package=old_package,
            ))
        project["private_operations"].extend(operations)
        graft_ops[str(root)] = operations
    shared_deploy = []
    if codex_registration:
        from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE

        codex = home / ".codex"
        codex.mkdir()
        if self_installation == "different":
            installed_ignore = installed / "assets/migration-local-ignore.txt"
            installed_ignore.parent.mkdir(parents=True)
            installed_ignore.write_bytes(old_ignore.read_bytes())
        launcher = installed / LEGACY_LAUNCHER_RELATIVE
        if omp_inherited_package is None:
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert historical launcher fixture\n")
        else:
            copytree(omp_inherited_package, installed)
        globals_target = codex / "AGENTS.md"
        globals_target.write_bytes(
            b"# Archived global rules for this fixture.\n" if omp_inherited_package is None else
            (installed / "templates/agents/AGENTS.global.md").read_bytes()
        )
        rule_targets = [globals_target]
        if coalesced_home:
            # rc.2 build_operations selected both copies while attach_deployment
            # kept only the first shared root for the same physical path.
            omp_mirror = codex / omp_mirror_name / "AGENTS.md"
            omp_mirror.parent.mkdir()
            omp_mirror.write_bytes(globals_target.read_bytes())
            rule_targets.append(omp_mirror)
        config = codex / "config.toml"
        foreign_config = b'model = "fixture"\n'
        config.write_bytes(foreign_config)
        dependents = sorted(map(str, roots))
        payload["deployment"]["mode"] = "init"
        payload["shared_roots"] = [
            row for row in payload["shared_roots"] if row["path"] != str(skills)
        ] + [
            {"kind": "codex-home", "path": str(codex), "dependent_projects": dependents},
            {"kind": "skills", "path": str(skills), "dependent_projects": dependents},
        ]
        mcp = _graft_operation(roots[0], config, "toml", "graft-mcp", "configure-graft", [], package=old_package)
        mcp["dependent_projects"] = dependents
        if omp_inherited_package is not None:
            from sbtd_omp_sources import discover_omp_sources

            # rc.2 recognizes a byte-equivalent user-wide Codex provider
            # and declares a successful no-op for the absent native MCP file.
            args = ["-E", "-s", str(launcher), "mcp", "--node", str(base / "node"), "--entry", str(base / "cli.js")]
            original = backup_reference(
                {"path": str(config), "state": snapshot(config)}, vault / "old-codex.toml", private_root=vault,
            )
            config.write_bytes(released_codex_mcp_bytes(foreign_config, {"sbtd-graft": {
                "command": sys.executable, "args": args,
            }}))
            codex_proof = vault / "released-codex-output.json"
            codex_proof.write_bytes(canonical_json_bytes({
                "graftWiring": {"status": "success", "operationResults": [
                    _stage_result(mcp, original["state"], snapshot(config), original)
                ]},
            }))
            omp_agent = codex / omp_mirror_name if coalesced_home else home / ".omp/agent"
            omp_agent.mkdir(parents=True, exist_ok=True)
            (omp_agent / "config.yml").write_text("enabledProviders: [codex]\n", encoding="utf-8")
            mirror = omp_agent / "AGENTS.md"
            if mirror not in rule_targets:
                mirror.write_bytes(globals_target.read_bytes())
                rule_targets.append(mirror)
            with mock.patch.dict(os.environ, environment):
                discovered = discover_omp_sources(roots, home=home, environ=os.environ)
            payload["deployment"].update(platform="omp", inputs=discovered["inputs"])
            if coalesced_home:
                payload["shared_roots"][0]["kind"] = "omp-home"
                if archive_scope_alias:
                    alias = codex.with_name(codex.name.upper())
                    if not alias.is_dir() or not alias.samefile(codex):
                        raise unittest.SkipTest("requires a case-insensitive Windows directory")
                    payload["shared_roots"][0]["path"] = str(alias)
            else:
                payload["shared_roots"].append({
                    "kind": "omp-home", "path": str(omp_agent.parent), "dependent_projects": dependents,
                })
            mcp = _graft_operation(roots[0], Path(discovered["target"]), "json", "graft-omp-mcp",
                                   "configure-graft", [], package=old_package)
            mcp["dependent_projects"] = dependents
        shared_deploy.append(mcp)
        copies = [(target, "markdown", "global-rules", "templates/agents/AGENTS.global.md", "copy-file")
                  for target in rule_targets]
        if self_installation is None:
            copies.append((installed, "directory", "whole-resource", "", "copy-directory"))
        for target, owner, selector, relative, kind in copies:
            reference = {"path": str(old_package / relative), "state": snapshot(target)}
            copy_operation = _graft_operation(roots[0], target, owner, selector, kind, [], package=old_package)
            copy_operation.update(
                change={"kind": kind, "source_ref": reference},
                ownership={"kind": "template-source", "reference": reference},
                before_requirement={"kind": "state", "state": {"type": "absent", "checksum": None}},
                dependent_projects=dependents,
            )
            shared_deploy.append(copy_operation)
        archive_digests["templates/agents/AGENTS.global.md"] = snapshot(globals_target)["checksum"]
        archive_skill_trees = {"sbtd-workflow-onboard": snapshot(installed)["checksum"]}
        if deduped_installation:
            # rc.2 compared resolved locations before declaring either copy.
            source = old_package / "templates/skills/seo-geo"
            source.mkdir(parents=True)
            (source / "SKILL.md").write_bytes(b"---\nname: seo-geo\n---\n")
            (skills / "seo-geo").symlink_to(source, target_is_directory=True)
            archive_skill_trees["seo-geo"] = snapshot(source)["checksum"]
            omp_agent = home / ".omp/agent"
            omp_agent.mkdir(parents=True)
            (omp_agent / "AGENTS.md").symlink_to(globals_target)
            payload["shared_roots"].append({
                "kind": "omp-home", "path": str(omp_agent.parent), "dependent_projects": dependents,
            })
        payload["shared_operations"].extend(shared_deploy)
        for project in payload["projects"]:
            project["shared_operation_ids"] = sorted(
                op["operation_id"] for op in payload["shared_operations"] if project["root"] in op["dependent_projects"]
            )
    sealed = seal_document("manifest", payload)
    manifest_path = evidence / "manifest.json"
    manifest_path.write_bytes(canonical_json_bytes(sealed))
    applied = apply_resources(sealed)
    apply_projects = _apply_projects(sealed, applied, None, None, originals_ready=True)
    manifest_id = sealed["manifest_id"]
    shared_results = []
    for operation in shared_deploy:
        target = Path(operation["target"])
        before = operation["before_requirement"]["state"]
        backup = None
        if operation["selector"] == "graft-mcp":
            destination = vault / manifest_id / "deploy" / operation["resource_id"]
            _prepare_backup_parent(destination, vault)
            backup = backup_reference({"path": str(target), "state": before}, destination, private_root=vault)
            args = ["-E", "-s", str(launcher), "mcp", "--node", str(base / "node"), "--entry", str(base / "cli.js")]
            target.write_bytes(released_codex_mcp_bytes(foreign_config, {"sbtd-graft": {
                "command": sys.executable, "args": args,
            }}))
        shared_results.append(_stage_result(operation, before, snapshot(target), backup))

    deploy_projects = []
    proof_specs = []
    report_started = _z(created + timedelta(seconds=18))
    report_finished = _z(created + timedelta(seconds=20))
    for project in sealed["payload"]["projects"]:
        root = Path(project["root"])
        graph = root / "graft"
        graph.mkdir()
        (graph / "INDEX.md").write_bytes(b"graph\n")
        if graph_mode is not None and root == roots[0]:
            if os.name == "posix":
                # A temp directory can inherit a group the test user cannot setgid.
                os.chown(graph, -1, os.getegid())
            graph.chmod(graph_mode)
        deploy_results = []
        for operation in graft_ops[str(root)]:
            target = Path(operation["target"])
            requirement = operation["before_requirement"]
            before = (
                applied[operation["resource_id"]]["after"]
                if requirement["kind"] == "phase-after"
                else requirement["state"]
            )
            if operation["selector"] == "graft-agents" and snapshot(target) != before:
                raise AssertionError("fixture deployment must start at its declared predecessor")
            backup = None
            if before["type"] != "absent":
                destination = vault / manifest_id / "deploy" / operation["resource_id"]
                _prepare_backup_parent(destination, vault)
                backup = backup_reference(
                    {"path": str(target), "state": before}, destination, private_root=vault,
                )
            if operation["selector"] == "graft-agents":
                if signed_route:
                    prefix = b"Approved body.\r\n\r\n" if signed_crlf else b"Approved body.\n\n"
                    suffix = b"\r\nPreserved suffix.\r\n" if signed_crlf else b"\n"
                    target.write_bytes(prefix + RC2_GRAFT_FENCE.removesuffix(b"\n") + suffix)
                elif released_fence:
                    with target.open("ab") as stream:
                        stream.write(b"\n" + RC2_GRAFT_FENCE)
                else:
                    with target.open("ab") as stream:
                        stream.write(b"\n<!-- graft:start -->\nhistorical fixture\n<!-- graft:end -->\n")
                target.chmod(0o640)
            result = _stage_result(
                operation,
                before,
                snapshot(Path(operation["target"])),
                backup,
            )
            if operation["selector"] == "graft-agents" or target == graph and graph_mode is not None and root == roots[0]:
                observed = f"{stat.S_IMODE(target.stat().st_mode):04o}"
                proof_specs.append((operation, observed, result["after"]))
            deploy_results.append(result)
        common = {
            "root": str(root),
            "source_ref": project["source_ref"],
            "head": project["head"],
            "reason": "",
            "nextStep": "",
            "shared_operation_ids": sorted(op["operation_id"] for op in shared_deploy),
        }
        deploy_projects.append(
            {
                **common,
                "status": "succeeded",
                "private_results": deploy_results,
                "report_refs": _smoke_refs(
                    evidence, root, report_started, report_finished,
                    source_ref=project["source_ref"], head=project["head"],
                ),
            }
        )
    apply_document = seal_document(
        "apply_receipt",
        {
            "manifest_id": manifest_id,
            "previous_receipt_id": None,
            "status": "applied",
            "projects": apply_projects,
            "shared_results": [
                applied[operation["resource_id"]]
                for operation in sealed["payload"]["shared_operations"]
                if operation["phase"] == "apply"
            ],
            "started_at": _iso(created + timedelta(seconds=5)),
            "finished_at": _iso(created + timedelta(seconds=10)),
        },
    )
    apply_path = evidence / f"apply-{apply_document['apply_id']}.json"
    apply_path.write_bytes(canonical_json_bytes(apply_document))
    deployment = seal_document(
        "deployment_evidence",
        {
            "manifest_id": manifest_id,
            "apply_id": apply_document["apply_id"],
            "previous_deployment_id": None,
            "status": "succeeded",
            "projects": deploy_projects,
            "shared_results": shared_results,
            "started_at": _iso(created + timedelta(seconds=15)),
            "finished_at": _iso(created + timedelta(seconds=25)),
        },
    )
    deployment_path = evidence / "deployment.json"
    deployment_path.write_bytes(canonical_json_bytes(deployment))
    attestation = evidence / "post-write-attestation.json"
    attestation.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "purpose": "post-write-mode",
                "deployment_id": deployment["deployment_id"],
                "attestations": [
                    _mode_proof(
                        private, deployment["deployment_id"], operation, mode, after,
                        _iso(created + timedelta(seconds=22)),
                    )
                    for operation, mode, after in proof_specs
                ],
            }
        )
    )
    if self_installation != "exact":
        old_ignore.unlink()
    if untouched_template:
        template.write_bytes(b"# Rules installed later at the same location\n")
    (vault / "untrusted-mode.txt").write_text("0640\n")
    if drift:
        (roots[1] / "AGENTS.md").chmod(0o600)
        (roots[1] / "graft" / "INDEX.md").write_bytes(b"graph\ntampered\n")
    return {
        "environment": environment,
        "manifest_path": manifest_path,
        "apply_path": apply_path,
        "deployment_path": deployment_path,
        "evidence": evidence,
        "public": public,
        "pair": pair,
        "private": private,
        "predecessor": predecessor,
        "successor": successor,
        "roots": roots,
        "routing_public": routing_public,
        "attestation": attestation,
        "archive_digests": archive_digests,
        **({
            "config": config, "foreign_config": foreign_config, "launcher": launcher,
            "archive_skill_trees": archive_skill_trees,
        } if codex_registration else {}),
        **({"codex_proof": codex_proof, "installed": installed} if omp_inherited_package is not None else {}),
        "old_package": old_package,
    }


def _verify(built: dict, **options):
    import sbtd_migration as migration
    import sbtd_migration_plan as migration_plan

    with (
        mock.patch.dict(os.environ, built["environment"]),
        mock.patch.object(migration, "_LINEAGE_PUBLIC_KEY", built["public"]),
        mock.patch.object(migration, "_LINEAGE_DOCUMENT", built["pair"]),
        mock.patch.dict(contracts._ARCHIVED_FILES, built["archive_digests"]),
        mock.patch.object(migration_plan, "_ROUTING_APPROVAL_PUBLIC_KEY", built["routing_public"])
        if built["routing_public"] is not None else nullcontext(),
    ):
        return verify_migration(
            built["manifest_path"],
            built["apply_path"],
            built["deployment_path"],
            post_write_attestation=built.get("attestation"),
            **options,
        )


def released_verification(manifest, applied, deployed, deployment_raw, *, verified_at):
    """Existing rc.2 receipt shape, before D7's independent permission gate."""
    from sbtd_migration import _result_index

    results = {"apply": _result_index(applied), "deploy": _result_index(deployed)}
    projects = []
    shared_cleanup = {}
    for project in manifest["payload"]["projects"]:
        root = project["root"]
        retained = {}
        candidates = []
        for op in (*project["private_operations"], *manifest["payload"]["shared_operations"]):
            rid, target = op["resource_id"], op["target"]
            if root not in op["dependent_projects"]:
                continue
            if op["phase"] == "cleanup":
                candidate = {
                    "resource_id": rid, "target": target,
                    "state": contracts._expected_before(op["before_requirement"], results),
                    "operation_ids": [op["operation_id"]],
                    "dependent_projects": op["dependent_projects"],
                }
                if op in project["private_operations"]:
                    candidates.append(candidate)
                else:
                    shared_cleanup[rid] = candidate
            else:
                result = results["deploy"].get(rid) or results["apply"][rid]
                if result["after"]["type"] != "absent":
                    retained[target] = {"path": target, "state": result["after"]}
        projects.append({
            **{key: project[key] for key in ("root", "source_ref", "head")},
            "status": "verified", "reason": "", "nextStep": "",
            "retained_assets": list(retained.values()), "cleanup_candidates": candidates,
        })
    payload = {
        "manifest_id": manifest["manifest_id"],
        "apply_id": applied["apply_id"],
        "deployment_evidence_hash": hashlib.sha256(deployment_raw).hexdigest(),
        "status": "verified", "projects": projects,
        "shared_cleanup_candidates": [shared_cleanup[rid] for rid in sorted(shared_cleanup)], "verified_at": verified_at,
    }
    if deployed["payload"].get("reconciliation") is not None:
        payload["acceptance_basis"] = "current-state"
    return seal_document("verification", payload)


class ArchivedDeclarationTests(unittest.TestCase):
    def test_shared_graft_declarations_match_sealed_rc2_host(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, retained_legacy_skills=True)
            payload = json.loads(built["manifest_path"].read_bytes())["payload"]
            dependents = sorted(project["root"] for project in payload["projects"])
            codex_home, other_codex, omp_home, skills_root = (
                base / name for name in ("archived-codex", "other-codex", "archived-omp", "archived-skills")
            )
            agent = omp_home / "agent"
            absent = {"type": "absent", "checksum": None}
            registry_suffix = "plugins/installed_plugins.json"
            omp_registry = str(omp_home / registry_suffix)
            claude_registry = str(base / "archived-claude-override" / registry_suffix)
            profile = omp_home / "profiles/night"
            profile_agent = profile / "agent"
            xdg_registry = str(base / "custom-xdg/omp/profiles/night" / registry_suffix)

            def discovered(agent_dir, *registries):
                paths = {Path(path) for path in registries}
                paths.update(agent_dir / name for name in ("config.yml", "config.yaml", ".mcp.json", ".env", "settings.json"))
                for root in built["roots"]:
                    paths.update(root / name for name in (
                        ".codex/config.toml", ".claude/.mcp.json", ".claude/mcp.json", ".claude/settings.json",
                        ".omp/config.yml", ".omp/config.yaml", ".omp/settings.json", ".omp/mcp.json", ".omp/.mcp.json",
                    ))
                return [{"path": str(path), "state": absent} for path in sorted(paths)]

            discovery = discovered(agent, omp_registry, claude_registry)
            missing_selected_sibling = [
                reference for reference in discovery
                if reference["path"] != str(agent / "config.yaml")
            ]
            separate_agent = base / "different-mcp-agent"
            split_discovery = discovered(separate_agent, omp_registry, claude_registry)
            profile_discovery = discovered(
                profile_agent, omp_registry, claude_registry, profile / registry_suffix,
                xdg_registry,
                built["roots"][0] / omp_home.name / registry_suffix,
            )

            def scope(kind, path):
                return {"kind": kind, "path": str(path), "dependent_projects": dependents}

            def configure(path, owner, selector):
                return {
                    **_graft_operation(
                        built["roots"][0], path, owner, selector, "configure-graft", [],
                        package=built["old_package"],
                    ),
                    "dependent_projects": dependents,
                }

            mcp = configure(codex_home / "config.toml", "toml", "graft-mcp")
            other_mcp = configure(other_codex / "config.toml", "toml", "graft-mcp")
            hooks = configure(codex_home / "hooks.json", "json", "graft-hooks")
            omp_mcp = configure(agent / "mcp.json", "json", "graft-omp-mcp")
            split_mcp = configure(separate_agent / "mcp.json", "json", "graft-omp-mcp")
            profile_mcp = configure(profile_agent / "mcp.json", "json", "graft-omp-mcp")
            wrong_omp = configure(omp_home / "profiles/other/agent/mcp.json", "json", "graft-omp-mcp")
            rules = configure(codex_home / "AGENTS.md", "markdown", "global-rules")
            source = contracts.archived_file_reference(
                built["old_package"], "templates/agents/AGENTS.global.md"
            )
            rules["change"] = {"kind": "copy-file", "source_ref": source}
            rules["ownership"] = {"kind": "template-source", "reference": source}
            omp_rules = configure(agent / "AGENTS.md", "markdown", "global-rules")
            omp_rules["change"] = rules["change"]
            omp_rules["ownership"] = rules["ownership"]

            def rules_at(target):
                return {
                    **configure(target, "markdown", "global-rules"),
                    "change": rules["change"], "ownership": rules["ownership"],
                }

            def retired_skill_at(root):
                operation = next(op for op in payload["shared_operations"] if op["phase"] == "cleanup")
                target = str(root / operation["ownership"]["name"])
                rid = resource_id("directory", target)
                return {
                    **operation, "target": target, "resource_id": rid,
                    "operation_id": operation_id("cleanup", rid, "whole-resource"),
                    "ownership": {
                        **operation["ownership"],
                        "reference": {**operation["ownership"]["reference"], "path": target},
                    },
                }
            unrecognized_rule = configure(
                skills_root / "agent" / "rules.md", "markdown", "global-rules",
            )
            unrecognized_rule.update(change=rules["change"], ownership=rules["ownership"])
            # The rc.2 catalog resolved AGENTS.md before sealing the copy;
            # a resolved mirror need not be an immediate agent sibling.
            nested_rules = configure(
                omp_home / "resolved" / "rules" / "approved-omp-rules.md", "markdown", "global-rules",
            )
            nested_rules["change"] = rules["change"]
            nested_rules["ownership"] = rules["ownership"]
            wrong_template = {
                **nested_rules["change"]["source_ref"],
                "state": {"type": "file", "checksum": "f" * 64},
            }
            unpinned_rules = {
                **nested_rules,
                "change": {"kind": "copy-file", "source_ref": wrong_template},
                "ownership": {"kind": "template-source", "reference": wrong_template},
            }
            def install_skills_at(root):
                result = []
                for name, checksum in contracts._ARCHIVED_SKILL_TREES.items():
                    skill = configure(root / name, "directory", "whole-resource")
                    source = {
                        "path": str(
                            built["old_package"] if name == "sbtd-workflow-onboard"
                            else built["old_package"] / "templates" / "skills" / name
                        ),
                        "state": {"type": "directory", "checksum": checksum},
                    }
                    skill["change"] = {"kind": "copy-directory", "source_ref": source}
                    skill["ownership"] = {"kind": "template-source", "reference": source}
                    result.append(skill)
                return result

            skills = install_skills_at(skills_root)
            misplaced = configure(
                codex_home / Path(skills[-1]["target"]).name,
                "directory", "whole-resource",
            )
            misplaced.update(change=skills[-1]["change"], ownership=skills[-1]["ownership"])
            custom_rules = {
                **rules,
                "before_requirement": {
                    "kind": "state",
                    "state": {"type": "file", "checksum": "f" * 64},
                },
            }

            def sealed(platform, operations, *, bindings=None, extra_scope=(), copies=None, scopes=None):
                operations = [*operations, *(skills if copies is None else copies)]
                omp_scope = [
                    scope("omp-home", omp_home)
                ] if any(Path(op["target"]).is_relative_to(omp_home) for op in operations) else []
                return seal_document("manifest", {
                    **payload,
                    "deployment": {
                        "mode": "init",
                        "platform": platform,
                        "inputs": discovery if bindings is None and platform == "omp" else bindings or [],
                    },
                    "shared_operations": list(operations),
                    "shared_roots": scopes if scopes is not None else [
                        scope("codex-home", codex_home), scope("skills", skills_root),
                        *omp_scope, *extra_scope,
                    ],
                    "projects": [{
                        **project,
                        "shared_operation_ids": sorted(op["operation_id"] for op in operations),
                    } for project in payload["projects"]],
                })["payload"]

            before = snapshot(base)
            with (
                mock.patch("onboard.default_codex_home", side_effect=AssertionError("live Codex HOME")),
                mock.patch("onboard.resolve_global_skills_dir", side_effect=AssertionError("live Skills root")),
                mock.patch.object(Path, "resolve", side_effect=AssertionError("live archive alias")),
                mock.patch("sbtd_omp_sources.discover_omp_sources", side_effect=AssertionError("live OMP inputs")),
                mock.patch("sbtd_deployment._installation_templates", side_effect=AssertionError("live templates")),
                mock.patch("sbtd_deployment.snapshot", side_effect=AssertionError("live archived inputs")),
                mock.patch("sbtd_deployment.read_file", side_effect=AssertionError("live archived bytes")),
            ):
                dedicated_skills = scope("skills", skills_root)
                omp_scope = scope("omp-home", omp_home)
                profile_scopes = [scope("codex-home", codex_home), dedicated_skills, scope("omp-home", profile)]
                folded_skills = omp_home / "codex-skills"
                retired = retired_skill_at(skills_root)
                skills_rules = rules_at(skills_root / "AGENTS.md")
                skills_mirror = rules_at(skills_root / "custom-agent" / "AGENTS.md")
                codex_scope = scope("codex-home", codex_home)
                installed_under_codex = install_skills_at(codex_home / "selected/skills")
                codex_mirror = rules_at(codex_home / "resolved/omp/rules.md")
                unbound_skills = install_skills_at(base / "unbound")
                with self.assertRaisesRegex(ContractError, "one declared root"):
                    sealed(
                        "codex", (mcp, rules, codex_mirror, retired), copies=unbound_skills,
                        scopes=[codex_scope, omp_scope, dedicated_skills],
                    )
                for valid in (
                    sealed("codex", (mcp, rules)),
                    sealed("codex", (mcp, rules), copies=[]),
                    sealed("codex", (mcp, rules), copies=skills[:-1]),
                    sealed("codex", (mcp, rules), extra_scope=(scope("omp-home", omp_home),)),
                    sealed("codex", (mcp, hooks, rules)),
                    sealed("codex", (mcp, rules, omp_rules)),
                    sealed("codex", (mcp, rules, nested_rules)),
                    # A carried cleanup root and a newly selected install root
                    # describe different namespaces even in the same batch.
                    sealed(
                        "codex", (mcp, rules, codex_mirror, retired), copies=installed_under_codex,
                        scopes=[codex_scope, omp_scope, dedicated_skills],
                    ),
                    sealed(
                        "omp", (omp_mcp, rules, codex_mirror, retired_skill_at(folded_skills)),
                        copies=installed_under_codex,
                        scopes=[codex_scope, {**omp_scope, "skills_root": str(folded_skills)}],
                    ),
                    sealed("omp", (omp_mcp, rules, omp_rules)),
                    sealed("omp", (omp_mcp, rules)),
                    # All mandatory probes can coalesce when Claude uses the OMP config root.
                    sealed("omp", (omp_mcp, rules, omp_rules), bindings=discovered(agent, omp_registry)),
                    sealed(
                        "omp", (profile_mcp, rules, rules_at(profile_agent / "AGENTS.md")),
                        scopes=profile_scopes, bindings=profile_discovery,
                    ),
                    sealed(
                        "omp", (split_mcp, rules, nested_rules), bindings=split_discovery,
                        extra_scope=(scope("omp-home", separate_agent),),
                    ),
                    sealed(
                        "codex", (mcp, rules, skills_mirror, retired),
                        scopes=[scope("codex-home", codex_home), dedicated_skills],
                    ),
                    sealed(
                        "omp", (omp_mcp, skills_rules, omp_rules, retired),
                        scopes=[omp_scope, dedicated_skills],
                    ),
                    sealed(
                        "omp", (omp_mcp, rules_at(folded_skills / "AGENTS.md"), omp_rules,
                                retired_skill_at(folded_skills)),
                        copies=install_skills_at(folded_skills),
                        scopes=[{**omp_scope, "skills_root": str(folded_skills)}],
                    ),
                ):
                    validate_deployment_declarations(valid, readonly_legacy=True)
                    with self.assertRaises(ContractError) as live:
                        validate_deployment_declarations(valid)
                    self.assertEqual(live.exception.code, "unsupported-in-rc.3")
                for invalid, error, reason in (
                    (
                        sealed("omp", (omp_mcp, skills_rules, omp_rules), scopes=[omp_scope, dedicated_skills]),
                        "scope-conflict", "one sealed Codex HOME",
                    ),
                    (
                        sealed("omp", (omp_mcp, skills_rules, rules_at(omp_home / "AGENTS.md"), retired),
                               scopes=[omp_scope, dedicated_skills]),
                        "scope-conflict", "one sealed Codex HOME",
                    ),
                    (sealed("codex", (rules,)), "semantic-violation", "one complete MCP resource"),
                    (
                        sealed(
                            "codex", (mcp, other_mcp, rules),
                            extra_scope=(scope("codex-home", other_codex),),
                        ),
                        "semantic-violation", "one complete MCP resource",
                    ),
                    (sealed("codex", (mcp, omp_mcp, rules)), "scope-conflict", "sealed platform"),
                    (sealed("omp", (omp_mcp, hooks, rules)), "scope-conflict", "sealed platform"),
                    (sealed("omp", (omp_mcp, wrong_omp, rules)), "semantic-violation", "one complete MCP resource"),
                    (sealed("omp", (wrong_omp, rules)), "scope-conflict", "selected MCP siblings"),
                    (
                        sealed("omp", (omp_mcp, rules, omp_rules), bindings=missing_selected_sibling),
                        "scope-conflict", "selected MCP siblings",
                    ),
                    (
                        sealed("omp", (omp_mcp, rules), bindings=[
                            ref for ref in discovery if ref["path"] != str(built["roots"][0] / ".codex/config.toml")
                        ]),
                        "scope-conflict", "selected project's sources",
                    ),
                    (
                        sealed("omp", (omp_mcp, rules), bindings=discovered(
                            agent, base / "not-plugins/installed_plugins.json",
                        )),
                        "scope-conflict", "absent plugin registries",
                    ),
                    (
                        sealed("omp", (profile_mcp, rules), scopes=profile_scopes, bindings=[
                            {**ref, "state": {"type": "file", "checksum": "a" * 64}}
                            if ref["path"] == xdg_registry else ref for ref in profile_discovery
                        ]),
                        "scope-conflict", "absent plugin registries",
                    ),
                    (sealed("omp", (omp_mcp, rules, omp_rules), bindings=[]), "scope-conflict", "selected MCP siblings"),
                    (
                        sealed(
                            "omp", (split_mcp, rules, omp_rules), bindings=discovery,
                            extra_scope=(scope("omp-home", separate_agent),),
                        ),
                        "scope-conflict", "selected MCP siblings",
                    ),
                    (
                        sealed("codex", (mcp, rules, codex_mirror), copies=installed_under_codex,
                               scopes=[codex_scope, omp_scope, dedicated_skills]),
                        "semantic-violation", "installation",
                    ),
                    (sealed("codex", (mcp, custom_rules)), "ownership-conflict", "unrecognized customized content"),
                    (
                        sealed("omp", (omp_mcp, {**rules, "change": unpinned_rules["change"],
                                                 "ownership": unpinned_rules["ownership"]}, unpinned_rules)),
                        "ownership-conflict", "archived template",
                    ),
                    (
                        sealed("codex", (mcp, rules), copies=[*skills[:-1], misplaced]),
                        "semantic-violation", "installation",
                    ),
                    (sealed("codex", (mcp,)), "semantic-violation", "global rules set"),
                    (
                        sealed("codex", (mcp, rules, omp_rules, nested_rules)),
                        "semantic-violation", "global rules set",
                    ),
                    (
                        sealed("codex", (mcp, rules, unrecognized_rule), extra_scope=(scope("omp-home", omp_home),)),
                        "semantic-violation", "global rules set",
                    ),
                ):
                    with self.subTest(reason=reason, platform=invalid["deployment"]["platform"]):
                        with self.assertRaisesRegex(ContractError, reason) as rejected:
                            validate_deployment_declarations(invalid, readonly_legacy=True)
                        self.assertEqual(rejected.exception.code, error)
            self.assertEqual(snapshot(base), before)

    def test_cleanup_scope_alone_does_not_prove_omitted_onboard_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(
                base, drift=False, codex_registration=True, retained_legacy_skills=True, self_installation="exact",
            )
            payload = contracts.load_document(built["manifest_path"].read_bytes(), "manifest")["payload"]
            package = built["launcher"].parents[1]
            self.assertTrue(any(
                op["phase"] == "cleanup" and Path(op["target"]).parent == package.parent
                for op in payload["shared_operations"]
            ))
            self.assertFalse(any(op["change"]["kind"] == "copy-directory" for op in payload["shared_operations"]))
            before = snapshot(base)
            with (
                mock.patch.dict(contracts._ARCHIVED_FILES, built["archive_digests"]),
                mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True),
            ):
                validate_deployment_declarations(payload, readonly_legacy=True)
                self.assertIsNone(contracts.archived_onboard_self_installation(payload))
                self.assertIn(
                    "No copy was recorded for archived Skills: sbtd-workflow-onboard. Their state is not verified.",
                    contracts.archived_installation_omissions(payload, allow_self_install=True),
                )
            self.assertEqual(snapshot(base), before)


class HistoricalFollowupTests(unittest.TestCase):
    def test_completed_rc2_followup_observes_reconciled_and_omitted_predecessor(self):
        from sbtd_migration import _cleanup_projects, _prepare_backup_parent
        from sbtd_migration_files import backup_reference
        from tests.test_sbtd_migration_cleanup import _fake_execute_trellis_uninstall, _fake_prepare_trellis_uninstall
        from sbtd_omp_sources import discover_omp_sources

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(
                base, drift=False, codex_registration=True, released_fence=True, complete_ignore=True,
            )
            evidence = built["evidence"]
            manifest = contracts.load_document(built["manifest_path"].read_bytes(), "manifest")
            applied = contracts.load_document(built["apply_path"].read_bytes(), "apply_receipt")
            previous = manifest["payload"]
            vault = Path(previous["backup_root"])
            missing = evidence / "missing-historical.json"
            deployed_payload = json.loads(built["deployment_path"].read_bytes())["payload"]
            finished = datetime.fromisoformat(deployed_payload["finished_at"])

            def at(seconds):
                return _iso(finished + timedelta(seconds=seconds))

            def ref(path):
                return {"path": str(path), "state": snapshot(path)}

            deployed_payload["reconciliation"] = {
                "kind": "current-state", "historical_execution": "unknown",
                "manifest_ref": ref(built["manifest_path"]), "apply_receipt_ref": ref(built["apply_path"]),
                "missing_deployment_evidence": ref(missing), "runtime_versions": previous["tool_versions"],
            }
            deployed = seal_document("deployment_evidence", deployed_payload)
            raw = canonical_json_bytes(deployed)
            built["deployment_path"].write_bytes(raw)
            verified = released_verification(manifest, applied, deployed, raw, verified_at=at(1))
            checked = evidence / "historical-verify.json"
            checked.write_bytes(canonical_json_bytes(verified))
            cleanup_results = {}
            for op in contracts._manifest_operations(previous):
                if op["phase"] != "cleanup":
                    continue
                root = Path(op["target"]).parent
                (row,) = _fake_execute_trellis_uninstall(root, _fake_prepare_trellis_uninstall(root), vault)["results"]
                cleanup_results[op["resource_id"]] = _stage_result(op, row["before"], row["after"], row["backup_ref"])
            retained = {asset["path"]: asset for project in verified["payload"]["projects"]
                        for asset in project["retained_assets"]}
            cleanup = seal_document("cleanup_receipt", {
                **{key: verified["payload"][key] for key in ("manifest_id", "apply_id", "deployment_evidence_hash")},
                "verification_id": verified["verification_id"], "previous_receipt_id": None, "status": "cleaned",
                "projects": _cleanup_projects(manifest, verified, cleanup_results, None, None),
                "shared_results": [], "retained_assets": list(retained.values()),
                "started_at": at(2), "finished_at": at(3),
            })
            cleaned = evidence / "historical-cleanup.json"
            cleaned.write_bytes(canonical_json_bytes(cleanup))

            def fixed(operation):
                return {**operation, "before_requirement": {"kind": "state", "state": snapshot(Path(operation["target"]))}}

            roots = list(map(str, built["roots"]))
            agent = Path(built["environment"]["HOME"]) / ".omp" / "agent"
            omp_target = agent / "mcp.json"
            with mock.patch.dict(os.environ, built["environment"]):
                inputs = discover_omp_sources(built["roots"], home=agent.parent.parent, environ=os.environ)["inputs"]
            mcp = _graft_operation(built["roots"][0], omp_target, "json", "graft-omp-mcp", "configure-graft",
                                   [], package=built["old_package"])
            mcp["dependent_projects"] = roots
            rules = next(op for op in previous["shared_operations"] if op["selector"] == "global-rules")
            mirror_target = agent / "AGENTS.md"
            mirror_id = resource_id("markdown", str(mirror_target))
            mirror = fixed({
                **rules, "target": str(mirror_target), "resource_id": mirror_id,
                "operation_id": operation_id("deploy", mirror_id, "global-rules"),
            })
            shared = [fixed(op) for op in previous["shared_operations"] if op["selector"] != "graft-mcp"]
            shared += [mcp, mirror]
            shared_ids = sorted(op["operation_id"] for op in shared)
            followup = seal_document("manifest", {
                **previous, "created_at": at(4),
                "followup": {
                    "manifest_id": manifest["manifest_id"], "manifest_ref": ref(built["manifest_path"]),
                    "apply_id": applied["apply_id"], "apply_receipt_ref": ref(built["apply_path"]),
                    "deployment_id": deployed["deployment_id"], "deployment_evidence_ref": ref(built["deployment_path"]),
                    "verification_id": verified["verification_id"], "verification_ref": ref(checked),
                    "cleanup_id": cleanup["cleanup_id"], "cleanup_receipt_ref": ref(cleaned),
                },
                "deployment": {"mode": "init", "platform": "omp", "inputs": inputs},
                "shared_roots": sorted([
                    *previous["shared_roots"],
                    {"kind": "omp-home", "path": str(agent.parent), "dependent_projects": roots},
                ], key=lambda scope: scope["path"]),
                "shared_operations": shared,
                "projects": [{
                    **project, "sources": [], "shared_operation_ids": shared_ids,
                    "private_operations": [
                        fixed(op) for op in project["private_operations"] if op["phase"] == "deploy"
                    ],
                } for project in previous["projects"]],
            })
            next_id = followup["manifest_id"]
            agent.mkdir(parents=True)
            mirror_target.write_bytes(Path(rules["target"]).read_bytes())
            omp_target.write_bytes(canonical_json_bytes({"mcpServers": {"sbtd-graft": {
                "command": sys.executable,
                "args": ["-E", "-s", str(built["launcher"]), "mcp", "--node", str(base / "node"),
                         "--entry", str(base / "cli.js")],
                "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
            }}}))

            def outcome(op):
                before = op["before_requirement"]["state"]
                target = Path(op["target"])
                backup = None
                if before["type"] != "absent":
                    destination = vault / next_id / "deploy" / op["resource_id"]
                    _prepare_backup_parent(destination, vault)
                    backup = backup_reference({"path": str(target), "state": before}, destination, private_root=vault)
                return _stage_result(op, before, snapshot(target), backup)

            output = base / "historical-followup"
            output.mkdir(mode=0o700)
            rows = [
                {**{key: project[key] for key in ("root", "head", "source_ref")},
                 "status": "applied", "private_results": [], "shared_operation_ids": [], "reason": "", "nextStep": ""}
                for project in followup["payload"]["projects"]
            ]
            second_apply = seal_document("apply_receipt", {
                "manifest_id": next_id, "previous_receipt_id": None, "status": "applied", "projects": rows,
                "shared_results": [], "started_at": at(5), "finished_at": at(6),
            })
            second_deploy = seal_document("deployment_evidence", {
                "manifest_id": next_id, "apply_id": second_apply["apply_id"], "previous_deployment_id": None,
                "status": "succeeded", "started_at": at(7), "finished_at": at(10),
                "projects": [{
                    **row, "status": "succeeded", "shared_operation_ids": shared_ids,
                    "private_results": [outcome(op) for op in project["private_operations"]],
                    "report_refs": _smoke_refs(output, Path(row["root"]), _z(finished + timedelta(seconds=8)),
                                               _z(finished + timedelta(seconds=9))),
                } for row, project in zip(rows, followup["payload"]["projects"])],
                "shared_results": [outcome(op) for op in shared],
            })
            for slot, document in (("manifest", followup), ("apply", second_apply), ("deployment", second_deploy)):
                built[slot + "_path"] = output / (slot + ".json")
                built[slot + "_path"].write_bytes(canonical_json_bytes(document))
            built["attestation"] = None
            archive = {**built["archive_skill_trees"], "seo-geo": contracts._ARCHIVED_SKILL_TREES["seo-geo"]}
            with mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, archive, clear=True):
                before = snapshot(base)
                result, code = _verify(built)
                self.assertEqual((code, result["status"]), (2, "not-verified"), result)
                for project in result["projects"]:
                    self.assertIn("predecessor deployment was reconciled", project["reason"])
                    self.assertIn("seo-geo", project["reason"])
                self.assertEqual(snapshot(base), before)
                (built["roots"][1] / "graft/INDEX.md").write_bytes(b"independent drift\n")
                changed = snapshot(base)
                result, code = _verify(built)
                self.assertEqual((code, result["status"]), (3, "failed"), result)
                self.assertEqual([row["status"] for row in result["projects"]], ["not-verified", "failed"])
                self.assertEqual(snapshot(base), changed)

                alpha, beta = built["roots"]
                ignore = alpha / ".gitignore"
                self.assertFalse(any(op["target"] == str(ignore) for op in contracts._manifest_operations(previous)))
                ignore.write_bytes(ignore.read_bytes().replace(b"/.sbtd", b"# protection removed"))
                changed = snapshot(base)
                result, code = _verify(built)
                self.assertEqual((code, result["status"]), (3, "failed"), result)
                projects = {project["root"]: project for project in result["projects"]}
                self.assertEqual(projects[str(alpha)]["status"], "failed")
                self.assertIn("Required historical ignore protection is missing", projects[str(alpha)]["reason"])
                self.assertEqual(projects[str(beta)]["status"], "failed")
                self.assertNotIn("historical ignore protection", projects[str(beta)]["reason"])
                result_rows = result["migration"]["verification"]["payload"]["legacy_resources"]
                rows = {row["target"]: row for row in result_rows}
                self.assertEqual(rows[str(alpha / "graft")]["bytes"], "match")
                self.assertEqual(rows[str(beta / "graft")]["status"], "drifted")
                self.assertEqual(snapshot(base), changed)
                self.assertFalse(missing.exists())

    def test_signed_codex_history_can_plan_omp_followup_and_reports_retained_drift(self):
        self._complete_historical_followup(codex_registration=False)

    def test_signed_followup_requires_exact_confirmed_standalone_retirement(self):
        self._complete_historical_followup(codex_registration=True)

    def test_signed_self_installed_onboard_followup_requires_same_path_and_retirement(self):
        self._complete_historical_followup(codex_registration=True, self_installation="exact")

    def test_signed_followup_rejects_an_omitted_onboard_copy_at_a_different_path(self):
        self._complete_historical_followup(codex_registration=True, self_installation="different")

    def test_signed_followup_rechecks_retained_outcomes_at_directory_withdrawal(self):
        self._complete_historical_followup(codex_registration=True, drift_during_deploy=True)

    def test_signed_followup_rechecks_predecessor_before_file_publication(self):
        self._complete_historical_followup(codex_registration=True, drift_during_deploy="file")

    def test_signed_followup_rechecks_the_bound_omp_profile_not_only_active_omp(self):
        for selection in ("override", "native"):
            with self.subTest(selection=selection):
                self._complete_historical_followup(codex_registration=True, watch_bound_omp=selection)

    def test_followup_recovery_rechecks_binding_at_final_file_publication(self):
        self._complete_historical_followup(codex_registration=True, drift_during_file_restore=True)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
    def test_darwin_followup_file_restore_refuses_unproved_destination_before_bytes(self):
        self._complete_historical_followup(codex_registration=True, drift_during_file_restore="acl")

    def test_followup_recovery_holds_retirement_lock_through_receipt(self):
        self._complete_historical_followup(codex_registration=True, check_recovery_lock=True)

    def test_current_followup_rechecks_ignore_at_final_verify(self):
        from tests.test_sbtd_followup_batch import FollowupMigration, _focused_installation_templates

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            fixture = FollowupMigration(Path(directory).resolve(), via_successor=False)
            ignore = fixture.root / ".gitignore"
            original = ignore.read_bytes()
            protected = original + (SCRIPTS.parent / "assets/migration-local-ignore.txt").read_bytes()
            ignore.write_bytes(protected)
            fixture.build()
            followup = fixture.plan_followup()
            for batch in (fixture.manifest, followup):
                self.assertFalse(any(
                    op["target"] == str(ignore) for op in contracts._manifest_operations(batch["payload"])
                ))
            applied, code, manifest_path = fixture.apply_followup(followup)
            self.assertEqual((code, applied["status"]), (0, "applied"), applied)
            receipt = applied["migration"]["apply_receipt"]
            apply_path = fixture.followup_evidence / f"apply-{receipt['apply_id']}.json"
            deployed, code, deployment_path = fixture.deploy_followup(manifest_path, apply_path)
            self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)

            verify_paths = (manifest_path, apply_path, deployment_path)
            baseline = snapshot(fixture.base)
            with mock.patch.dict(os.environ, fixture.environment):
                verified, code = verify_migration(*verify_paths)
                self.assertEqual((code, verified["status"]), (0, "verified"), verified)
            self.assertEqual(snapshot(fixture.base), baseline)
            lstat = Path.lstat
            for error_code in ("followup-conflict", "read-failed"):
                with self.subTest(error_code=error_code):
                    ignore.write_bytes(protected)
                    post_report_state = None

                    def after_reports(*args, **kwargs):
                        nonlocal post_report_state
                        producer = validate_deployment_reports(*args, **kwargs)
                        if error_code == "followup-conflict":
                            ignore.write_bytes(original)
                        post_report_state = snapshot(fixture.base)
                        return producer

                    def late_lstat(path):
                        if error_code == "read-failed" and post_report_state is not None and path == ignore:
                            raise PermissionError("fixture cannot inspect ignore protection")
                        return lstat(path)

                    with (
                        mock.patch.dict(os.environ, fixture.environment),
                        mock.patch("sbtd_migration_verify.validate_deployment_reports", side_effect=after_reports),
                        mock.patch.object(Path, "lstat", late_lstat),
                        self.assertRaises(ContractError) as refused,
                    ):
                        verify_migration(*verify_paths)
                    self.assertEqual(refused.exception.code, error_code)
                    self.assertIsNotNone(post_report_state)
                    self.assertEqual(snapshot(fixture.base), post_report_state)

    def _complete_historical_followup(
        self, *, codex_registration, drift_during_deploy=False, drift_during_file_restore=False,
        watch_bound_omp=False, self_installation=None, check_recovery_lock=False,
    ):
        from sbtd_cleanup_legacy import _rollback_paths, apply_cleanup_legacy, plan_cleanup_legacy
        from sbtd_deployment import execute_migration_deployment, load_deployment_context
        from sbtd_migration import _cleanup_projects, _now, _result_index
        from sbtd_migration_plan import plan_migration
        from tests.test_sbtd_followup_batch import _focused_installation_templates
        from tests.test_sbtd_reconciliation_lineage import _installed, _LineageAuthority
        from tests.test_sbtd_migration_cleanup import (
            _fake_execute_trellis_uninstall,
            _fake_prepare_trellis_uninstall,
        )

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(
                base, drift=False, codex_registration=codex_registration, self_installation=self_installation,
                # rc.2 could install an OMP mirror with Codex. A file-to-file
                # rollback must replace that recorded mirror, not a new file.
                coalesced_home=bool(drift_during_file_restore),
            )
            manifest = contracts.load_document(built["manifest_path"].read_bytes(), "manifest")
            # The legacy fixture records its own outcomes; today's verification
            # cannot turn a current observation into an old write receipt.
            apply_document = contracts.load_document(built["apply_path"].read_bytes(), "apply_receipt")
            deploy_raw = built["deployment_path"].read_bytes()
            deploy_document = contracts.load_document(deploy_raw, "deployment_evidence")
            checked = released_verification(manifest, apply_document, deploy_document, deploy_raw, verified_at=_now())
            verification_payload = checked["payload"]
            cleanup_operations = [
                op for op in contracts._manifest_operations(manifest["payload"]) if op["phase"] == "cleanup"
            ]
            evidence = built["evidence"]
            checked_path = evidence / "verification.json"
            checked_path.write_bytes(canonical_json_bytes(checked))
            vault = Path(manifest["payload"]["backup_root"])
            results = {}
            started = _now()
            for operation in cleanup_operations:
                (owner,) = operation["dependent_projects"]
                root = Path(owner)
                (observed,) = _fake_execute_trellis_uninstall(
                    root, _fake_prepare_trellis_uninstall(root), vault,
                )["results"]
                results[operation["resource_id"]] = _stage_result(
                    operation, observed["before"], observed["after"], observed["backup_ref"],
                )
            cleanup = seal_document("cleanup_receipt", {
                "manifest_id": manifest["manifest_id"],
                "verification_id": checked["verification_id"],
                "apply_id": verification_payload["apply_id"],
                "deployment_evidence_hash": verification_payload["deployment_evidence_hash"],
                "previous_receipt_id": None,
                "status": "cleaned",
                "projects": _cleanup_projects(manifest, checked, results, None, None),
                "shared_results": [],
                "retained_assets": list({
                    asset["path"]: asset
                    for project in verification_payload["projects"] for asset in project["retained_assets"]
                }.values()),
                "started_at": started,
                "finished_at": _now(),
            })
            cleanup_path = evidence / "cleanup.json"
            cleanup_path.write_bytes(canonical_json_bytes(cleanup))

            def plan_followup(**retirement):
                return plan_migration(
                    built["roots"], vault, "fixture-custodian", None,
                    tool_versions=runtime_versions(), deployment_mode="init", deployment_platform="omp",
                    followup_manifest=copied_manifest, followup_apply_receipt=built["apply_path"],
                    followup_deployment_evidence=copied_deployment,
                    followup_verification=checked_path, followup_cleanup_receipt=cleanup_path,
                    **retirement,
                )

            copied_manifest = built["manifest_path"]
            copied_deployment = built["deployment_path"]

            authority = _LineageAuthority(base)
            if codex_registration:
                # The real check-projects subprocess must use the same isolated
                # archival data as its parent. The production pins stay unchanged.
                fixture_codec = authority.package / "scripts/onboard_contracts.py"
                with fixture_codec.open("a", encoding="utf-8") as stream:
                    stream.write(
                        f"\n_ARCHIVED_FILES.update({built['archive_digests']!r})\n"
                        f"_ARCHIVED_SKILL_TREES = {built['archive_skill_trees']!r}\n"
                    )
            omitted_skill_pin = contracts._ARCHIVED_SKILL_TREES["seo-geo"]
            with (
                mock.patch.dict(os.environ, built["environment"]),
                _installed(authority),
                mock.patch.dict(contracts._ARCHIVED_FILES, built["archive_digests"]),
                mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True)
                if codex_registration else nullcontext(),
            ):
                # OMP followup plan requires the selected native root. Create it
                # here so version, omission, and retirement checks stay the failures.
                (Path(built["environment"]["HOME"]) / ".omp" / "agent").mkdir(
                    parents=True, mode=0o700,
                )
                with self.assertRaises(ContractError) as unsigned:
                    plan_followup()
                self.assertEqual(unsigned.exception.code, "version-conflict")
                authority.install(built["predecessor"], runtime_versions()["onboard"])
                if self_installation == "different":
                    before = snapshot(base)
                    with self.assertRaisesRegex(ContractError, "unproven installation omissions") as missing:
                        plan_followup()
                    self.assertEqual(missing.exception.code, "followup-conflict")
                    self.assertEqual(snapshot(base), before)
                    return
                output_dir = base / "followup"
                output_dir.mkdir(mode=0o700)
                retirement = {}
                if codex_registration:
                    with mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, {"seo-geo": omitted_skill_pin}):
                        with self.assertRaisesRegex(ContractError, "unproven installation omissions") as omitted:
                            plan_followup()
                        self.assertEqual(omitted.exception.code, "followup-conflict")
                    config = built["config"]
                    wired = config.read_bytes()
                    if self_installation == "exact":
                        before = snapshot(base)
                        with self.assertRaises(ContractError) as unbound:
                            plan_followup()
                        self.assertEqual(unbound.exception.code, "retirement-required")
                        self.assertEqual(snapshot(base), before)
                    else:
                        before_retirement = plan_followup()
                        self.assertNotIn("retirement", before_retirement["payload"]["followup"])
                        unretired_path = output_dir / "unretired.json"
                        unretired_path.write_bytes(canonical_json_bytes(before_retirement))
                        applied, code = apply_migration(unretired_path, confirmed=True, no_routing_approvals=True)
                        self.assertEqual(code, 0, applied)
                        apply_id = applied["migration"]["apply_receipt"]["apply_id"]
                        unretired = load_deployment_context(
                            unretired_path, output_dir / f"apply-{apply_id}.json",
                            output_dir / "unretired-deployment.json", previous_path=None,
                            mode="init", roots=built["roots"], hooks_authorized=False,
                        )
                        blocked_state = snapshot(base)
                        with self.assertRaises(ContractError) as active:
                            execute_migration_deployment(unretired)
                        self.assertEqual(active.exception.code, "retirement-required")
                        self.assertEqual(snapshot(base), blocked_state)

                    config.write_bytes(built["foreign_config"])
                    with self.assertRaises(ContractError) as observation_only:
                        plan_followup()
                    self.assertEqual(observation_only.exception.code, "state-conflict")
                    config.write_bytes(wired)
                    copied_manifest = vault / "historical-manifest.json"
                    copied_manifest.write_bytes(built["manifest_path"].read_bytes())
                    copied_deployment = vault / "historical-deployment.json"
                    copied_deployment.write_bytes(deploy_raw)
                    descriptor = {"schema": "sbtd-retirement-evidence/1", "items": [{
                        "kind": "manifest-deployment", "manifest": str(copied_manifest),
                        "deployment": str(copied_deployment),
                    }]}
                    descriptor_path = vault / "standalone-provenance.json"
                    descriptor_path.write_bytes(canonical_json_bytes({
                        "schema_version": 1, "payload": descriptor,
                        "descriptor_id": hashlib.sha256(canonical_json_bytes(descriptor)).hexdigest(),
                    }))
                    project_rules = {root / "AGENTS.md": (root / "AGENTS.md").read_bytes() for root in built["roots"]}
                    retirement_env = built["environment"]
                    if watch_bound_omp == "native":
                        prior_agent = Path(retirement_env["HOME"]) / ".omp/profiles/selected-earlier/agent"
                        retirement_env = {**retirement_env, "OMP_PROFILE": "selected-earlier"}
                    elif watch_bound_omp:
                        prior_agent = base / "selected-earlier-omp-agent"
                        retirement_env = {
                            **retirement_env, "OMP_PROFILE": "", "PI_CODING_AGENT_DIR": str(prior_agent),
                        }
                    retirement_plan, code = plan_cleanup_legacy(
                        built["roots"], vault, skills_root=built["launcher"].parents[2],
                        environ=retirement_env, retirement_evidence=str(descriptor_path),
                    )
                    self.assertEqual((code, retirement_plan["status"]), (0, "planned"), retirement_plan)
                    plan_path = Path(retirement_plan["cleanup_legacy"]["plan_path"])
                    retired, code = apply_cleanup_legacy(
                        plan_path, confirm_cleanup=retirement_plan["plan_id"], environ=retirement_env,
                    )
                    self.assertEqual((code, retired["status"]), (0, "cleaned"), retired)
                    cleanup_candidates = retirement_plan["cleanup_legacy"]["plan"]["payload"]["graftRetirement"]["candidates"]
                    self.assertEqual({candidate["path"] for candidate in cleanup_candidates}, {str(config)})
                    if watch_bound_omp:
                        selections = retirement_plan["cleanup_legacy"]["plan"]["payload"]["graftRetirement"]["selections"]
                        omp, = (domain for domain in selections if domain["host"] == "omp")
                        self.assertEqual(omp["configs"], [{"role": "omp-mcp", "path": str(prior_agent / "mcp.json")}])
                    receipt_path = Path(retired["cleanup_legacy"]["receipt_path"])
                    retirement = {
                        "followup_retirement_plan": plan_path, "followup_retirement_receipt": receipt_path,
                    }
                    self.assertEqual(config.read_bytes(), built["foreign_config"])
                    self.assertEqual({path: path.read_bytes() for path in project_rules}, project_rules)
                    unrelated_rules = built["roots"][1] / "AGENTS.md"
                    unrelated_rules.write_bytes(project_rules[unrelated_rules] + b"\nUnbound edit.\n")
                    drifted = snapshot(base)
                    with self.assertRaises(ContractError) as unrelated_drift:
                        plan_followup(**retirement)
                    self.assertEqual(unrelated_drift.exception.code, "state-conflict")
                    self.assertEqual(snapshot(base), drifted)
                    unrelated_rules.write_bytes(project_rules[unrelated_rules])
                    with self.assertRaises(ContractError) as missing_pair:
                        plan_followup(followup_retirement_plan=plan_path)
                    self.assertEqual(missing_pair.exception.code, "invalid-argument")
                    with self.assertRaises(ContractError) as no_proof:
                        plan_followup()
                    self.assertEqual(no_proof.exception.code, "state-conflict")
                    with self.assertRaises(ContractError) as wrong_receipt:
                        plan_followup(**{**retirement, "followup_retirement_receipt": cleanup_path})
                    self.assertEqual(wrong_receipt.exception.code, "scope-conflict")

                    row, = (item for item in retired["cleanup_legacy"]["receipt"]["payload"]["results"]
                            if item["path"] == str(config))
                    completion = Path(row["retirement_receipt"])
                    moved_journal = completion.with_suffix(".retained-fixture")
                    completion.rename(moved_journal)
                    with self.assertRaises(ContractError):
                        plan_followup(**retirement)
                    moved_journal.rename(completion)
                    if self_installation == "exact":
                        changed = built["launcher"].with_name("added-after-rc2")
                        changed.write_bytes(b"Unrecognized installed package member.\n")
                        drifted = snapshot(base)
                        with self.assertRaises(ContractError) as package_drift:
                            plan_followup(**retirement)
                        self.assertEqual(package_drift.exception.code, "state-conflict")
                        self.assertEqual(snapshot(base), drifted)
                        changed.unlink()
                        original = built["apply_path"]
                        moved = original.with_suffix(".retained")
                        original.rename(moved)
                        missing = snapshot(base)
                        with self.assertRaises(ContractError):
                            plan_followup(**retirement)
                        self.assertEqual(snapshot(base), missing)
                        moved.rename(original)
                        before = snapshot(base)
                        with (
                            mock.patch.dict(os.environ, {"AGENT_SKILLS_DIR": str(base / "unrelated-skills")}),
                            self.assertRaisesRegex(ContractError, "exact replacement target") as different,
                        ):
                            plan_followup(**retirement)
                        self.assertEqual(different.exception.code, "followup-conflict")
                        self.assertEqual(snapshot(base), before)
                with self.subTest("installed signed lineage"):
                    before = snapshot(base)
                    if codex_registration:
                        from onboard import main as onboard_main

                        argv = [
                            str(SCRIPTS / "onboard.py"), "migration", "--phase", "plan", "--json",
                            "--projects-root", ",".join(map(str, built["roots"])),
                            "--backup-root", str(vault), "--custodian", "fixture-custodian",
                            "--deployment-mode", "init", "--deployment-platform", "omp",
                            "--followup-manifest", str(copied_manifest),
                            "--followup-apply-receipt", str(built["apply_path"]),
                            "--followup-deployment-evidence", str(copied_deployment),
                            "--followup-verification", str(checked_path),
                            "--followup-cleanup-receipt", str(cleanup_path),
                            "--followup-retirement-plan", str(plan_path),
                            "--followup-retirement-receipt", str(receipt_path),
                        ]
                        with mock.patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as stdout:
                            code = onboard_main()
                        envelope = json.loads(stdout.getvalue())
                        self.assertEqual((code, envelope["status"]), (0, "planned"), envelope)
                        followup = envelope["migration"]["manifest"]
                    else:
                        followup = plan_followup()
                    self.assertEqual(snapshot(base), before)
                    self.assertFalse(legacy_graft_operations(followup["payload"]))
                    if codex_registration:
                        binding = followup["payload"]["followup"]["retirement"]
                        self.assertEqual(binding["plan_id"], retirement_plan["plan_id"])
                        self.assertEqual(binding["receipt_id"], retired["cleanup_legacy"]["receipt"]["receipt_id"])
                        self.assertFalse(any(op["target"] == str(config) for op in contracts._manifest_operations(followup["payload"])))
                        if self_installation == "exact":
                            target = built["launcher"].parents[1]
                            old = manifest["payload"]
                            self.assertFalse(any(op["target"] == str(target) for op in old["shared_operations"]))
                            replacement, = (
                                op for op in followup["payload"]["shared_operations"] if op["target"] == str(target)
                            )
                            self.assertEqual(replacement["before_requirement"]["state"], snapshot(target))
                            bypassed = json.loads(canonical_json_bytes(followup))["payload"]
                            bypassed["followup"].pop("retirement")
                            bypass_path = output_dir / "no-retirement-binding.json"
                            bypass_path.write_bytes(canonical_json_bytes(seal_document("manifest", bypassed)))
                            before = snapshot(base)
                            with self.assertRaises(ContractError) as bypass:
                                apply_migration(bypass_path, confirmed=True, no_routing_approvals=True)
                            self.assertEqual(bypass.exception.code, "retirement-required")
                            self.assertEqual(snapshot(base), before)
                    path = output_dir / "manifest.json"
                    path.write_bytes(canonical_json_bytes(followup))
                    if codex_registration:
                        config.write_bytes(built["foreign_config"] + b"# unrelated edit\n")
                        edited = snapshot(base)
                        with self.assertRaises(ContractError):
                            apply_migration(path, confirmed=True, no_routing_approvals=True)
                        self.assertEqual(snapshot(base), edited)
                        config.write_bytes(built["foreign_config"])
                        if os.name == "posix":
                            mode = stat.S_IMODE(config.stat().st_mode)
                            config.chmod(mode ^ stat.S_IXUSR)
                            with self.assertRaises(ContractError):
                                apply_migration(path, confirmed=True, no_routing_approvals=True)
                            self.assertEqual(config.read_bytes(), built["foreign_config"])
                            config.chmod(mode)
                    applied, code = apply_migration(path, confirmed=True, no_routing_approvals=True)
                    self.assertEqual(code, 0, applied)
                    apply_id = applied["migration"]["apply_receipt"]["apply_id"]
                    apply_path = output_dir / f"apply-{apply_id}.json"
                    deployment = output_dir / "deployment.json"
                    context = load_deployment_context(
                        path, apply_path, deployment, previous_path=None,
                        mode="init", roots=built["roots"], hooks_authorized=False,
                    )
                    if codex_registration:
                        original_receipt = receipt_path.read_bytes()
                        receipt_path.write_bytes(original_receipt + b"\n")
                        changed_proof = snapshot(base)
                        with self.assertRaises(ContractError):
                            execute_migration_deployment(context)
                        self.assertEqual(snapshot(base), changed_proof)
                        receipt_path.write_bytes(original_receipt)
                        hooks = config.with_name("hooks.json")
                        self.assertFalse(any(op["target"] == str(hooks) for op in manifest["payload"]["shared_operations"]))
                        hooks.write_bytes(canonical_json_bytes({"hooks": {"SessionStart": [{"hooks": [
                            {"type": "command", "command": f'python "{built["launcher"]}"'},
                        ]}]}}))
                        after_hook = snapshot(base)
                        with self.assertRaises(ContractError) as live_hook:
                            execute_migration_deployment(context)
                        self.assertEqual(live_hook.exception.code, "retirement-required")
                        self.assertEqual(snapshot(base), after_hook)
                        preserved_hooks = canonical_json_bytes({"hooks": {}})
                        hooks.write_bytes(preserved_hooks)

                        graph = built["roots"][0] / "graft"
                        moved_graph = base / "temporarily-missing-graph"
                        graph.rename(moved_graph)
                        after_graph = snapshot(base)
                        with self.assertRaises(ContractError) as unrelated_drift:
                            execute_migration_deployment(context)
                        self.assertEqual(unrelated_drift.exception.code, "state-conflict")
                        self.assertEqual(snapshot(base), after_graph)
                        moved_graph.rename(graph)
                        if drift_during_deploy == "file":
                            self._assert_staged_followup_file_checks_predecessor(context)
                            return
                        if drift_during_deploy:
                            self._assert_staged_deployment_preserves_target(
                                context, built["launcher"].parents[1], graph, moved_graph,
                            )
                            return
                        if watch_bound_omp:
                            self._assert_bound_omp_profile_at_withdrawal_and_publication(
                                context, built["roots"], built["launcher"], prior_agent, retirement_env,
                            )
                            return
                    deployed, code = execute_migration_deployment(context)
                    self.assertEqual(code, 0, deployed)
                    verdict, code = verify_migration(path, apply_path, deployment)
                    self.assertEqual(code, 0, verdict)
                    if not codex_registration:
                        from sbtd_deployment_smoke import run_project_smoke
                        from sbtd_reconciliation import reconcile_deployment

                        self.assertNotIn("retirement", followup["payload"]["followup"])
                        retained_pair = authority.pair_path.with_suffix(".retained")
                        retained_receipt = deployment.with_suffix(".retained")
                        deployment.rename(retained_receipt)
                        output = output_dir / "reconciled.json"

                        def lose_signature_during_smoke(*args, **kwargs):
                            if authority.pair_path.exists():
                                authority.pair_path.rename(retained_pair)
                            return run_project_smoke(*args, **kwargs)

                        for late in (False, True):
                            if not late:
                                authority.pair_path.rename(retained_pair)
                            with (
                                self.subTest(late_lineage_loss=late),
                                mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=lose_signature_during_smoke),
                                self.assertRaises(ContractError) as unsigned_reconcile,
                            ):
                                reconcile_deployment(path, apply_path, deployment, output, confirmed=True)
                            self.assertEqual(unsigned_reconcile.exception.code, "version-conflict")
                            self.assertTrue(retained_pair.exists())
                            self.assertFalse(deployment.exists())
                            self.assertFalse(output.exists())
                            retained_pair.rename(authority.pair_path)
                        retained_receipt.rename(deployment)
                    if codex_registration:
                        import sbtd_migration_verify as migration_verify
                        import sbtd_recovery as recovery

                        planned, code = recovery.plan_recovery(
                            path, apply_receipt_path=apply_path, deployment_evidence_path=deployment,
                        )
                        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
                        recovery_plan = planned["recovery"]["plan"]
                        recovery_path = output_dir / "recovery-plan.json"
                        recovery_path.write_bytes(canonical_json_bytes(recovery_plan))
                        if check_recovery_lock:
                            self._assert_followup_recovery_retirement_lock(
                                recovery_path, recovery_plan, followup["payload"]["followup"]["retirement"],
                                built["launcher"], config, retirement_env,
                            )
                            return
                        if drift_during_file_restore:
                            self._assert_recovery_preserves_file_after_staging(
                                recovery_path, recovery_plan, receipt_path,
                                deny_stage_acl=drift_during_file_restore == "acl",
                            )
                            return
                        stable = snapshot(base)
                        changed_receipt = original_receipt + b"\n"
                        cases = (
                            (migration_verify, "validate_deployment_reports",
                             lambda: verify_migration(path, apply_path, deployment)),
                            (recovery, "_validate_context", lambda: recovery.apply_recovery(
                                recovery_path, confirm_recovery=recovery_plan["plan_id"],
                            )),
                        )
                        for module, seam, attempt in cases:
                            with self.subTest(late_retirement_drift=seam):
                                original_check = getattr(module, seam)

                                def drift_after_check(*args, check=original_check, **kwargs):
                                    result = check(*args, **kwargs)
                                    receipt_path.write_bytes(changed_receipt)
                                    return result

                                try:
                                    with (
                                        mock.patch.object(module, seam, side_effect=drift_after_check),
                                        self.assertRaises(ContractError),
                                    ):
                                        attempt()
                                    self.assertEqual(receipt_path.read_bytes(), changed_receipt)
                                finally:
                                    receipt_path.write_bytes(original_receipt)
                                self.assertEqual(snapshot(base), stable)

                        from sbtd_deployment_smoke import run_project_smoke

                        def lose_graph_after_smoke(root, *args, **kwargs):
                            refs = run_project_smoke(root, *args, **kwargs)
                            if root == built["roots"][-1]:
                                graph.rename(moved_graph)
                            return refs

                        retry_path = output_dir / "retry-deployment.json"
                        retry = load_deployment_context(
                            path, apply_path, retry_path, previous_path=deployment,
                            mode="init", roots=built["roots"], hooks_authorized=False,
                        )
                        with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=lose_graph_after_smoke):
                            partial, code = execute_migration_deployment(retry)
                        self.assertFalse(graph.exists())
                        self.assertEqual((code, partial["status"]), (5, "failed"), partial)
                        self.assertIsNone(partial["deploymentEvidence"])
                        self.assertFalse(retry_path.exists())
                        self.assertEqual(
                            {row["resource_id"]: row for row in partial["operationResults"]},
                            _result_index(deployed["deploymentEvidence"]["evidence"]),
                        )
                        self.assertEqual(config.read_bytes(), built["foreign_config"])
                        self.assertEqual(hooks.read_bytes(), preserved_hooks)
                        moved_graph.rename(graph)

                    graph_index = built["roots"][0] / "graft" / "INDEX.md"
                    graph_bytes = graph_index.read_bytes()
                    graph_index.unlink()
                    drifted_state = snapshot(base)
                    result, drift_code = verify_migration(path, apply_path, deployment)
                    self.assertEqual((drift_code, result["status"]), (3, "failed"))
                    self.assertEqual(
                        {row["root"]: row["status"] for row in result["projects"]},
                        {str(built["roots"][0]): "failed", str(built["roots"][1]): "verified"},
                    )
                    self.assertIn("retained predecessor resource", result["projects"][0]["reason"])
                    self.assertEqual(snapshot(base), drifted_state)
                    if codex_registration:
                        self.assertEqual(config.read_bytes(), built["foreign_config"])
                        self.assertFalse(built["launcher"].exists())
                        graph_index.write_bytes(graph_bytes)
                        interrupted = self._assert_recovery_preserves_directory_after_inventory(
                            recovery_path, recovery_plan, graph, moved_graph,
                        )

                        rollback_intent, _ = _rollback_paths(vault, retirement_plan["plan_id"])
                        rollback_binding = {
                            "plan_id": retirement_plan["plan_id"],
                            "cleanup_receipt_id": retired["cleanup_legacy"]["receipt"]["receipt_id"],
                            "targets": [str(config)],
                        }

                        def close_retirement():
                            # Isolate the consumer's late closure check. Real
                            # standalone rollback cannot restore a dangling launcher.
                            save_document(rollback_intent, {
                                "schema_version": 1, "payload": rollback_binding,
                                "intent_id": hashlib.sha256(canonical_json_bytes(rollback_binding)).hexdigest(),
                            }, private_root=vault)

                        self._assert_partial_shared_recovery(
                            recovery_path, recovery_plan, built["launcher"].parents[1], close_retirement,
                            previous=interrupted,
                        )
                        self.assertEqual(config.read_bytes(), built["foreign_config"])
                        self.assertTrue(rollback_intent.exists())
                        # Matching retired bytes cannot reopen a closed proof.
                        with self.assertRaises(ContractError) as closed:
                            plan_followup(**retirement)
                        self.assertEqual(closed.exception.code, "cleanup-plan-closed")

    def _assert_bound_omp_profile_at_withdrawal_and_publication(self, context, roots, launcher, agent, retirement_env):
        from sbtd_cleanup_legacy import _CLEANUP_BUSY, _rollback_paths, rollback_cleanup_legacy
        from sbtd_deployment import execute_migration_deployment, load_deployment_context
        from sbtd_deployment_smoke import require_retained_batch_trees, run_project_smoke
        from sbtd_migration_files import _stage_tree
        from sbtd_reconciliation import reconcile_deployment
        from onboard import user_home
        from sbtd_omp_sources import active_omp_paths
        from tests.retirement_fixture import observe_package_cutover

        agent.mkdir(parents=True)
        primary = agent / "mcp.json"
        alternate = agent / ".mcp.json"
        active = active_omp_paths(home=user_home(), environ=os.environ)["target"]
        self.assertIsInstance(active, Path)
        self.assertNotEqual(active, primary)
        registration = canonical_json_bytes({"mcpServers": {"kept": {"command": str(launcher)}}})
        target = launcher.parents[1]
        original = snapshot(target)
        operation = next(op for op in context.manifest["payload"]["shared_operations"] if op["target"] == str(target))
        source_path = Path(operation["change"]["source_ref"]["path"])
        primary.write_bytes(registration)
        before = snapshot(agent.parent)
        with self.assertRaises(ContractError) as blocked:
            execute_migration_deployment(context)
        self.assertEqual(blocked.exception.code, "retirement-required")
        self.assertEqual(snapshot(agent.parent), before)
        primary.unlink()

        payload = context.manifest["payload"]
        bound = payload["followup"]["retirement"]
        rollback_intent, _ = _rollback_paths(Path(payload["backup_root"]), bound["plan_id"])
        cursor = user_home() / ".cursor/mcp.json"
        cursor.parent.mkdir()
        cursor.write_bytes(registration)
        settings = agent / "config.yml"
        enabled = b"enabledProviders: [cursor]\n"
        disabled = b"disabledProviders: [cursor]\n"
        for unsafe_settings in (enabled, b"enabledProviders: [\n"):
            settings.write_bytes(unsafe_settings)
            unchanged = snapshot(agent.parent)
            with self.assertRaises(ContractError) as inherited:
                execute_migration_deployment(context)
            self.assertEqual(inherited.exception.code, "retirement-required")
            self.assertEqual(snapshot(agent.parent), unchanged)
        settings.write_bytes(disabled)

        unselected = user_home() / ".omp/profiles/unselected/agent"
        unselected.mkdir(parents=True)
        (unselected / "mcp.json").write_bytes(registration)
        (unselected / "config.yml").write_bytes(enabled)

        def add_during_stage(source, state, parent):
            staged = _stage_tree(source, state, parent)
            if parent == target.parent and (
                source == source_path or source.parent.name.startswith(".sbtd-skill-projection-")
            ):
                alternate.write_bytes(registration)
                settings.write_bytes(enabled)
            return staged

        with mock.patch("sbtd_migration_files._stage_tree", side_effect=add_during_stage):
            partial, code = execute_migration_deployment(context)
        self.assertEqual((code, partial["status"]), (5, "failed"), partial)
        self.assertEqual(snapshot(target), original)
        self.assertEqual(alternate.read_bytes(), registration)
        self.assertEqual(settings.read_bytes(), enabled)
        self.assertEqual(cursor.read_bytes(), registration)
        self.assertEqual(partial["deploymentEvidence"]["path"], str(context.output_path))
        alternate.unlink()
        settings.write_bytes(disabled)
        completed = load_deployment_context(
            *context.context_paths, context.output_path.with_name("completed-profile.json"),
            previous_path=context.output_path, mode="init", roots=roots, hooks_authorized=False,
        )
        lock_refusals = []

        def require_busy(phase):
            rejected, code = rollback_cleanup_legacy(
                Path(bound["plan_ref"]["path"]),
                confirm_cleanup=bound["plan_id"], cleanup_receipt_path=Path(bound["receipt_ref"]["path"]),
                environ=retirement_env,
            )
            lock_refusals.append((phase, code, rejected["status"], rejected["reason"]))
            self.assertFalse(rollback_intent.exists())

        with observe_package_cutover(
            self, target,
            before_withdrawal=lambda: require_busy("withdrawal"),
            before_publication=lambda: require_busy("publication"),
        ):
            deployed, code = execute_migration_deployment(completed)
        self.assertEqual(lock_refusals, [
            ("withdrawal", 2, "blocked", _CLEANUP_BUSY),
            ("publication", 2, "blocked", _CLEANUP_BUSY),
        ])
        self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
        self.assertFalse(launcher.exists())
        verified, code = verify_migration(*context.context_paths, completed.output_path)
        self.assertEqual((code, verified["status"]), (0, "verified"), verified)
        unselected = agent.parent / "unselected-omp-agent"
        unselected.mkdir()
        (unselected / "mcp.json").write_bytes(registration)
        verified, code = verify_migration(*context.context_paths, completed.output_path)
        self.assertEqual((code, verified["status"]), (0, "verified"), verified)
        settings.write_bytes(enabled)
        unchanged = snapshot(agent.parent)
        observed, code = verify_migration(*context.context_paths, completed.output_path)
        self.assertEqual((code, observed["status"]), (3, "failed"), observed)
        self.assertEqual(snapshot(agent.parent), unchanged)
        settings.write_bytes(disabled)
        for registration_path in (primary, alternate, active):
            with self.subTest(recreated=registration_path):
                registration_path.write_bytes(registration)
                unchanged = snapshot(agent.parent)
                observed, code = verify_migration(*context.context_paths, completed.output_path)
                self.assertEqual((code, observed["status"]), (3, "failed"), observed)
                self.assertTrue(all(row["status"] == "failed" for row in observed["projects"]))
                self.assertEqual(snapshot(agent.parent), unchanged)
                registration_path.unlink()

        retry = load_deployment_context(
            *context.context_paths, context.output_path.with_name("retry-profile.json"),
            previous_path=completed.output_path, mode="init", roots=roots, hooks_authorized=False,
        )

        smoke_completed = False

        def collect_smoke(*args, **kwargs):
            nonlocal smoke_completed
            reports = run_project_smoke(*args, **kwargs)
            smoke_completed = True
            return reports

        def add_after_retained_tree_check(payload):
            require_retained_batch_trees(payload)
            if smoke_completed:
                active.write_bytes(registration)

        with (
            mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=collect_smoke),
            mock.patch("sbtd_deployment_smoke.require_retained_batch_trees", side_effect=add_after_retained_tree_check),
        ):
            refused, code = execute_migration_deployment(retry)
        self.assertEqual((code, refused["status"]), (5, "failed"), refused)
        self.assertFalse(launcher.exists())
        self.assertEqual(active.read_bytes(), registration)
        self.assertIsNone(refused["deploymentEvidence"])
        self.assertFalse(retry.output_path.exists())
        active.unlink()

        reconciliation = retry.output_path.with_name("reconciliation-profile.json")

        with (
            mock.patch("sbtd_deployment_smoke.require_retained_batch_trees", side_effect=add_after_retained_tree_check),
            self.assertRaises(ContractError) as active_profile,
        ):
            reconcile_deployment(*context.context_paths, retry.output_path, reconciliation, confirmed=True)
        self.assertEqual(active_profile.exception.code, "retirement-required", active_profile.exception)
        self.assertEqual(active.read_bytes(), registration)
        self.assertFalse(reconciliation.exists())
        active.unlink()

        def start_rollback_after_tree_check(payload):
            require_retained_batch_trees(payload)
            rollback_intent.touch()

        with (
            mock.patch("sbtd_deployment_smoke.require_retained_batch_trees", side_effect=start_rollback_after_tree_check),
            self.assertRaises(ContractError) as rolled_back,
        ):
            reconcile_deployment(*context.context_paths, retry.output_path, reconciliation, confirmed=True)
        self.assertEqual(rolled_back.exception.code, "cleanup-plan-closed")
        self.assertTrue(rollback_intent.exists())
        self.assertFalse(reconciliation.exists())

    def _assert_staged_followup_file_checks_predecessor(self, context):
        from sbtd_deployment import execute_migration_deployment
        from sbtd_migration_files import _stage_copy

        payload = context.manifest["payload"]
        operation = next(
            op for op in payload["shared_operations"]
            if op["change"]["kind"] == "copy-file" and context.expected_before[op["resource_id"]]["type"] == "absent"
        )
        target = Path(operation["target"])
        source_path = Path(operation["change"]["source_ref"]["path"])
        receipt = Path(payload["followup"]["apply_receipt_ref"]["path"])
        changed = receipt.read_bytes() + b"\n"

        def lose_proof(source, parent):
            staged = _stage_copy(source, parent)
            if source == source_path and parent == target.parent:
                receipt.write_bytes(changed)
            return staged

        with mock.patch("sbtd_migration_files._stage_copy", side_effect=lose_proof):
            refused, code = execute_migration_deployment(context)
        self.assertEqual((code, refused["status"]), (5, "failed"), refused)
        self.assertEqual(receipt.read_bytes(), changed)
        self.assertFalse(target.exists())
        self.assertFalse(context.output_path.exists())


    def _assert_staged_deployment_preserves_target(self, context, target, graph, moved_graph):
        from sbtd_deployment import execute_migration_deployment
        from sbtd_migration_files import _stage_tree

        operation = next(op for op in context.manifest["payload"]["shared_operations"] if op["target"] == str(target))
        source_path = Path(operation["change"]["source_ref"]["path"])
        original = snapshot(target)

        def stage_then_drift(source, state, parent):
            staged = _stage_tree(source, state, parent)
            if parent == target.parent and (
                source == source_path or source.parent.name.startswith(".sbtd-skill-projection-")
            ):
                graph.rename(moved_graph)
            return staged

        with mock.patch("sbtd_migration_files._stage_tree", side_effect=stage_then_drift):
            result, code = execute_migration_deployment(context)
        self.assertEqual((code, result["status"]), (5, "failed"), result)
        self.assertIsNone(result["deploymentEvidence"])
        self.assertFalse(context.output_path.exists())
        self.assertTrue(moved_graph.exists())
        rows = {row["resource_id"]: row for row in result["operationResults"]}
        self.assertTrue(any(row["status"] == "succeeded" and row["before"] != row["after"] for row in rows.values()))
        failed = rows[operation["resource_id"]]
        self.assertEqual((failed["status"], failed["before"], failed["after"]), ("failed", original, original))
        self.assertEqual(snapshot(Path(failed["backup_ref"]["path"])), original)
        self.assertEqual(snapshot(target), original)

    def _assert_recovery_preserves_directory_after_inventory(self, path, plan, graph, moved_graph):
        import sbtd_recovery as recovery
        from sbtd_migration_files import directory_snapshot

        step = next(
            step for step in plan["payload"]["steps"]
            if step["expected_current"]["type"] == "directory" and step["restore_to"]["type"] == "absent"
        )
        target = next(
            Path(row["target"]) for row in plan["payload"]["resources"]
            if row["resource_id"] == step["resource_id"]
        )
        remove = recovery.remove_reference

        def inventory_then_drift(candidate):
            observed = directory_snapshot(candidate)
            if candidate == target:
                graph.rename(moved_graph)
            return observed

        def remove_with_drift(candidate, state, **options):
            if candidate != target:
                return remove(candidate, state, **options)
            with mock.patch("sbtd_migration_files.directory_snapshot", side_effect=inventory_then_drift):
                return remove(candidate, state, **options)

        with mock.patch.object(recovery, "remove_reference", side_effect=remove_with_drift):
            result, code = recovery.apply_recovery(path, confirm_recovery=plan["plan_id"])
        self.assertEqual((code, result["status"]), (5, "failed"), result)
        receipt = result["recovery"]["receipt"]
        failed = receipt["payload"]["results"][-1]
        self.assertEqual((failed["step_id"], failed["status"], failed["error"]), (
            step["step_id"], "failed", "state-conflict",
        ))
        self.assertEqual(snapshot(target), step["expected_current"])
        self.assertEqual(failed["before"], step["expected_current"])
        self.assertEqual(failed["after"], failed["before"])
        moved_graph.rename(graph)
        return path.parent / f"recovery-{receipt['receipt_id']}.json"

    def _assert_followup_recovery_retirement_lock(self, path, plan, bound, launcher, config, environ):
        import sbtd_recovery as recovery
        from sbtd_cleanup_legacy import _CLEANUP_BUSY, _rollback_paths, rollback_cleanup_legacy
        from sbtd_migration_files import rename_directory_exclusive

        cleanup_plan = Path(bound["plan_ref"]["path"])
        cleanup_receipt = Path(bound["receipt_ref"]["path"])
        intent, completion = _rollback_paths(cleanup_plan.parent, bound["plan_id"])
        target = launcher.parent.parent
        retired = config.read_bytes()
        seen = set()
        save = recovery.save_document

        def require_busy(phase):
            rejected, code = rollback_cleanup_legacy(
                cleanup_plan, confirm_cleanup=bound["plan_id"], cleanup_receipt_path=cleanup_receipt,
                environ=environ,
            )
            self.assertEqual((code, rejected["status"], rejected["reason"]), (2, "blocked", _CLEANUP_BUSY))
            self.assertFalse(intent.exists())
            self.assertFalse(completion.exists())
            self.assertEqual(config.read_bytes(), retired)
            seen.add(phase)

        def swap(source, destination):
            if destination == target:
                require_busy("withdrawal")
            return rename_directory_exclusive(source, destination)

        def publish(destination, document, *, private_root):
            if destination.name.startswith("recovery-"):
                self.assertTrue(launcher.is_file())
                require_busy("publication")
            return save(destination, document, private_root=private_root)

        with (
            mock.patch("sbtd_migration_files.rename_directory_exclusive", side_effect=swap),
            mock.patch.object(recovery, "save_document", side_effect=publish),
        ):
            result, code = recovery.apply_recovery(path, confirm_recovery=plan["plan_id"])
        self.assertEqual((code, result["status"]), (0, "restored"), result)
        self.assertEqual(seen, {"withdrawal", "publication"})
        self.assertFalse((cleanup_plan.parent / f"cleanup-legacy-lock-{bound['plan_id']}").exists())
        self.assertEqual(config.read_bytes(), retired)

    def _assert_recovery_preserves_file_after_staging(self, path, plan, retirement_receipt, *, deny_stage_acl=False):
        import sbtd_recovery as recovery
        from sbtd_migration_files import _stage_copy

        step = next(
            step for step in plan["payload"]["steps"]
            if step["expected_current"]["type"] == step["restore_to"]["type"] == "file"
        )
        target = next(
            Path(row["target"]) for row in plan["payload"]["resources"]
            if row["resource_id"] == step["resource_id"]
        )
        original = Path(step["backup_ref"]["path"])
        retired = retirement_receipt.read_bytes()

        def stage_then_drift(source, parent, **options):
            staged = _stage_copy(source, parent, **options)
            if source == original:
                retirement_receipt.write_bytes(retired + b"\n")
            return staged

        if deny_stage_acl:
            from tests.test_sbtd_followup_batch import _deny_darwin_recovery_stage

            fault = _deny_darwin_recovery_stage(target)
        else:
            fault = mock.patch("sbtd_migration_files._stage_copy", side_effect=stage_then_drift)
        with fault as observed:
            result, code = recovery.apply_recovery(path, confirm_recovery=plan["plan_id"])
            if deny_stage_acl:
                (rejected,) = observed
                self.assertEqual(os.fstat(rejected).st_size, 0)
        self.assertEqual((code, result["status"]), (5, "failed"), result)
        self.assertEqual(retirement_receipt.read_bytes(), retired if deny_stage_acl else retired + b"\n")
        failed = result["recovery"]["receipt"]["payload"]["results"][-1]
        self.assertEqual(failed["step_id"], step["step_id"])
        self.assertEqual((failed["status"], failed["before"], failed["after"]), (
            "failed", step["expected_current"], step["expected_current"],
        ))
        if deny_stage_acl:
            self.assertEqual(failed["error"], "privacy-unproven")
        self.assertEqual(snapshot(target), step["expected_current"])
        self.assertEqual(snapshot(original), step["restore_to"])


    def _assert_partial_shared_recovery(self, path, plan, shared_target, close_retirement, *, previous):
        import sbtd_recovery as recovery
        from sbtd_migration_files import _stage_tree

        steps = plan["payload"]["steps"]
        targets = {row["resource_id"]: Path(row["target"]) for row in plan["payload"]["resources"]}
        failed_at = next(
            index for index, step in enumerate(steps) if targets[step["resource_id"]] == shared_target
        )
        self.assertGreater(failed_at, 0)
        failed_step = steps[failed_at]
        self.assertGreater(len(failed_step["dependent_projects"]), 1)
        original = Path(failed_step["backup_ref"]["path"])
        self.assertEqual(failed_step["restore_to"]["type"], "directory")

        def stage_then_close(source, state, parent, **options):
            staged = _stage_tree(source, state, parent, **options)
            if source == original:
                close_retirement()
            return staged

        with mock.patch("sbtd_migration_files._stage_tree", side_effect=stage_then_close):
            result, code = recovery.apply_recovery(
                path, previous_receipt_path=previous, confirm_recovery=plan["plan_id"],
            )
        self.assertEqual((code, result["status"]), (5, "failed"), result)
        receipt = result["recovery"]["receipt"]
        saved = path.parent / f"recovery-{receipt['receipt_id']}.json"
        self.assertEqual(contracts.load_document(saved.read_bytes(), "recovery_receipt"), receipt)
        payload = receipt["payload"]
        completed = {step["step_id"] for step in steps[:failed_at]}
        self.assertEqual(set(payload["completed_step_ids"]), completed)
        self.assertEqual(set(payload["pending_step_ids"]), {step["step_id"] for step in steps[failed_at:]})
        grouped = {step_id for row in payload["shared_results"] for step_id in row["step_ids"]}
        self.assertTrue(grouped & completed)
        self.assertIn(failed_step["step_id"], grouped)
        failed = payload["results"][-1]
        self.assertEqual((failed["step_id"], failed["status"], failed["error"]), (
            failed_step["step_id"], "failed", "cleanup-plan-closed",
        ))
        self.assertEqual(failed["before"], failed_step["expected_current"])
        self.assertEqual(failed["after"], failed["before"])
        self.assertEqual(snapshot(Path(failed["protection_ref"]["path"])), failed["before"])
        for index, step in enumerate(steps):
            expected = step["restore_to"] if index < failed_at else step["expected_current"]
            self.assertEqual(snapshot(targets[step["resource_id"]]), expected)


class PublicVerifyTests(unittest.TestCase):
    def test_historical_empty_platforms_keeps_later_host_root_and_independent_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, platformless_alpha=True)
            alpha, beta = built["roots"]
            manifest = contracts.load_document(built["manifest_path"].read_bytes(), "manifest")
            self.assertEqual(manifest["payload"]["projects"][0]["platforms"], [])
            host = alpha / ".codex"
            host.mkdir()
            (host / "config.toml").write_bytes(b"# Local settings added after migration\n")
            before = snapshot(base)

            observed, code = _verify(built)

            self.assertEqual((code, observed["status"]), (3, "failed"), observed)
            payload = observed["migration"]["verification"]["payload"]
            self.assertEqual({row["root"]: row["status"] for row in payload["projects"]}, {
                str(alpha): "not-verified", str(beta): "failed",
            })
            rows = {row["target"]: row for row in payload["legacy_resources"]}
            self.assertEqual(rows[str(alpha / "graft")]["bytes"], "match")
            drifted = rows[str(beta / "graft")]
            self.assertEqual((drifted["bytes"], drifted["status"]), ("differ", "drifted"))
            self.assertEqual(snapshot(base), before)

    def test_historical_ignore_drift_does_not_mask_other_graft_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, complete_ignore=True)
            alpha, beta = built["roots"]
            ignore = alpha / ".gitignore"
            document = contracts.load_document(built["manifest_path"].read_bytes(), "manifest")
            self.assertFalse(any(
                op["target"] == str(ignore) for op in document["payload"]["projects"][0]["private_operations"]
            ))
            original = ignore.read_bytes()
            self.assertIn(b"/.sbtd", original.splitlines())
            ignore.write_bytes(original.replace(b"/.sbtd", b"# protection removed"))
            before = snapshot(base)
            observed, code = _verify(built)
            self.assertEqual((code, observed["status"]), (3, "failed"), observed)
            payload = observed["migration"]["verification"]["payload"]
            self.assertEqual({row["root"]: row["status"] for row in payload["projects"]}, {
                str(alpha): "failed", str(beta): "not-verified",
            })
            self.assertEqual({row["target"]: row["bytes"] for row in payload["legacy_resources"]}, {
                str(root / name): "match" for root in (alpha, beta) for name in ("AGENTS.md", "graft")
            })
            self.assertEqual(snapshot(base), before)

    def test_edited_apply_ignore_uses_retained_original_and_reports_independent_rows(self):
        from sbtd_migration import _result_index

        for successor, complete in ((False, False), (True, False), (True, True)):
            with self.subTest(successor=successor, complete=complete), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                built = build_completed_historical(base, drift=False, archived_successor=successor, complete_ignore=complete)
                alpha, beta = built["roots"]
                ignore = alpha / ".gitignore"
                manifest = contracts.load_document(built["manifest_path"].read_bytes(), "manifest")
                if successor:
                    rows = manifest["payload"]["successor"]["apply_results"]
                    applied = {row["resource_id"]: row for row in rows}
                else:
                    applied = _result_index(contracts.load_document(built["apply_path"].read_bytes(), "apply_receipt"))
                resource = resource_id("gitignore", str(ignore))
                if complete:
                    self.assertNotIn(resource, applied)
                else:
                    reference = applied[resource]["backup_ref"]
                    self.assertEqual(snapshot(Path(reference["path"])), reference["state"])
                initial, code = _verify(built)
                self.assertEqual((code, initial["status"]), (2, "not-verified"), initial)

                ignore.write_bytes(ignore.read_bytes().replace(b"/.sbtd", b"# protection removed"))
                before = snapshot(base)
                observed, code = _verify(built)
                self.assertEqual((code, observed["status"]), (3, "failed"), observed)
                self.assertEqual({row["root"]: row["status"] for row in observed["projects"]}, {
                    str(alpha): "failed", str(beta): "not-verified",
                })
                rows = observed["migration"]["verification"]["payload"]["legacy_resources"]
                self.assertEqual({row["target"]: row["bytes"] for row in rows}, {
                    str(root / name): "match" for root in (alpha, beta) for name in ("AGENTS.md", "graft")
                })
                self.assertEqual(snapshot(base), before)

    @unittest.skipUnless(os.name == "nt", "requires archived Windows casing semantics")
    def test_signed_verify_accepts_archived_omp_scope_casing(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            source = base / "archived-source"
            (source / "scripts").mkdir(parents=True)
            (source / "scripts/sbtd_graft_entry.py").write_bytes(b"# inert historical launcher\n")
            (source / "templates/agents").mkdir(parents=True)
            (source / "templates/agents/AGENTS.global.md").write_bytes(b"# archived global rules\n")
            built = build_completed_historical(
                base, drift=False, codex_registration=True, coalesced_home=True,
                omp_inherited_package=source, archive_scope_alias=True,
            )
            before = snapshot(base)
            with mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True):
                observed, code = _verify(built)
            self.assertEqual((code, observed["status"]), (2, "not-verified"), observed)
            self.assertEqual(snapshot(base), before)

    def test_signed_verify_accepts_coalesced_archived_omp_home(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            source = base / "archived-source"
            (source / "scripts").mkdir(parents=True)
            (source / "scripts/sbtd_graft_entry.py").write_bytes(b"# inert historical launcher\n")
            (source / "templates/agents").mkdir(parents=True)
            (source / "templates/agents/AGENTS.global.md").write_bytes(b"# archived global rules\n")
            built = build_completed_historical(
                base, drift=False, codex_registration=True, coalesced_home=True, omp_inherited_package=source,
            )
            codex_home = Path(built["environment"]["CODEX_HOME"])
            built["environment"].update(CODEX_HOME=str(base / "unused"), PI_CODING_AGENT_DIR="")
            with mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True):
                before = snapshot(base)
                result, code = _verify(built)
                self.assertEqual((code, result["status"]), (2, "not-verified"), result)
                rows = result["migration"]["verification"]["payload"]["legacy_resources"]
                row, = (item for item in rows if item["target"] == str(codex_home / "agent/mcp.json"))
                self.assertEqual((row["bytes"], row["status"]), ("match", "not-verified"))
                self.assertEqual(snapshot(base), before)

    def test_signed_verify_accepts_rc2_coalesced_codex_and_omp_home_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(
                base, drift=False, codex_registration=True, coalesced_home=True, omp_mirror_name="custom-agent",
            )
            home = Path(built["environment"]["CODEX_HOME"])
            mirror = home / "custom-agent" / "AGENTS.md"
            built["environment"].update(CODEX_HOME=str(base / "unrelated"), PI_CONFIG_DIR=".elsewhere")
            with mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True):
                before = snapshot(base)
                result, code = _verify(built)
                self.assertEqual((code, result["status"]), (2, "not-verified"), result)
                payload = result["migration"]["verification"]["payload"]
                for project in payload["projects"]:
                    retained = {asset["path"]: asset["state"] for asset in project["retained_assets"]}
                    self.assertEqual(retained[str(home / "AGENTS.md")], retained[str(mirror)])
                    self.assertEqual(retained[str(mirror)], snapshot(mirror))
                self.assertNotIn(str(mirror), {row["target"] for row in payload["legacy_resources"]})
                self.assertEqual(snapshot(base), before)

                mirror.write_bytes(b"changed archived rules\n")
                changed = snapshot(base)
                drift, code = _verify(built)
                self.assertEqual((code, drift["status"]), (3, "failed"), drift)
                self.assertEqual(snapshot(base), changed)

    @unittest.skipUnless(os.name == "posix", "requires historical symlink aliases")
    def test_omitted_copies_are_not_verified_and_do_not_hide_project_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(
                base, drift=False, codex_registration=True, deduped_installation=True,
            )
            alpha, beta = built["roots"]
            alias = Path(built["environment"]["AGENT_SKILLS_DIR"]) / "seo-geo"
            omp_rules = Path(built["environment"]["HOME"]) / ".omp/agent/AGENTS.md"
            for path in (alias, omp_rules):
                self.assertTrue(path.is_symlink())
                path.unlink()
            with mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True):
                before = snapshot(base)
                result, code = _verify(built)
                self.assertEqual((code, result["status"]), (2, "not-verified"), result)
                for project in result["projects"]:
                    self.assertEqual(project["status"], "not-verified")
                    self.assertIn("seo-geo", project["reason"])
                    self.assertIn("OMP global rules", project["reason"])
                self.assertEqual(snapshot(base), before)

                (beta / "graft/INDEX.md").write_bytes(b"changed graph\n")
                changed = snapshot(base)
                result, code = _verify(built)
                self.assertEqual((code, result["status"]), (3, "failed"), result)
                payload = result["migration"]["verification"]["payload"]
                rows = {row["target"]: row["status"] for row in payload["legacy_resources"]}
                self.assertEqual(rows[str(alpha / "AGENTS.md")], "verified")
                self.assertEqual(rows[str(beta / "graft")], "drifted")
                self.assertFalse({str(alias), str(omp_rules)} & rows.keys())
                self.assertEqual(snapshot(base), changed)

    def test_public_verify_records_three_states_and_does_not_authorize_writes(self):
        from onboard import main as onboard_main

        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve())
            alpha, beta = built["roots"]
            manifest = json.loads(built["manifest_path"].read_bytes())
            apply = json.loads(built["apply_path"].read_bytes())
            deployment = json.loads(built["deployment_path"].read_bytes())
            operations = manifest["payload"]["projects"][0]["private_operations"]
            marker = next(op for op in operations if op["selector"] == "trellis-block")
            wiring = next(op for op in operations if op["selector"] == "graft-agents")
            rid = marker["resource_id"]
            self.assertEqual(
                wiring["before_requirement"],
                {"kind": "phase-after", "phase": "apply", "resource_id": rid},
            )
            apply_results = apply["payload"]["projects"][0]["private_results"]
            deploy_results = deployment["payload"]["projects"][0]["private_results"]
            apply_row = next(row for row in apply_results if row["resource_id"] == rid)
            deploy_row = next(row for row in deploy_results if row["resource_id"] == rid)
            self.assertNotEqual(apply_row["before"], apply_row["after"])
            self.assertEqual(deploy_row["before"], apply_row["after"])
            watched = (
                alpha / "AGENTS.md",
                alpha / "graft" / "INDEX.md",
                beta / "AGENTS.md",
                beta / "graft" / "INDEX.md",
            )
            before = {path: path.read_bytes() for path in watched}
            envelope, code = _verify(built)
            self.assertEqual(code, 3, envelope)
            self.assertEqual(envelope["status"], "failed")
            self.assertIn("do not clean up", envelope["nextStep"])
            rows = {
                row["target"]: row
                for row in envelope["migration"]["verification"]["payload"]["legacy_resources"]
            }
            alpha_rules = rows[str(alpha / "AGENTS.md")]
            if os.name == "posix":
                self.assertEqual(alpha_rules["status"], "verified")
                self.assertEqual(alpha_rules["mode_source"]["kind"], "signed-attestation")
            else:
                self.assertEqual(alpha_rules["status"], "not-verified")
                self.assertIsNone(alpha_rules["mode_source"])
            graft = rows[str(alpha / "graft")]
            self.assertEqual(graft["status"], "not-verified")
            self.assertIsNone(graft["mode_source"])
            self.assertEqual(graft["bytes"], "match")
            self.assertIn("no trusted", graft["reason"])
            self.assertEqual(rows[str(beta / "AGENTS.md")]["status"],
                             "drifted" if os.name == "posix" else "not-verified")
            self.assertEqual(rows[str(beta / "graft")]["bytes"], "differ")
            self.assertEqual(rows[str(beta / "graft")]["status"], "drifted")
            for path, raw in before.items():
                self.assertEqual(path.read_bytes(), raw)
            verification = envelope["migration"]["verification"]
            verification_path = built["evidence"] / "verification.json"
            verification_path.write_bytes(canonical_json_bytes(verification))
            argv = [
                str(SCRIPTS / "onboard.py"), "migration", "--phase", "cleanup", "--json",
                "--manifest", str(built["manifest_path"]),
                "--apply-receipt", str(built["apply_path"]),
                "--deployment-evidence", str(built["deployment_path"]),
                "--verification", str(verification_path),
                "--confirm-cleanup", verification["verification_id"],
            ]
            before_cleanup = snapshot(Path(directory).resolve())
            with (
                mock.patch.dict(os.environ, built["environment"]),
                mock.patch.object(sys, "argv", argv),
                redirect_stdout(io.StringIO()) as stdout,
            ):
                cleanup_code = onboard_main()
            cleanup = json.loads(stdout.getvalue())
            self.assertEqual((cleanup_code, cleanup["status"]), (2, "blocked"), cleanup)
            self.assertEqual(cleanup["reason"], "migration cleanup requires a verification with status verified")
            self.assertEqual(snapshot(Path(directory).resolve()), before_cleanup)
            with mock.patch("sbtd_migration_verify.os", wraps=os) as windows_os:
                windows_os.name = "nt"
                windows, _code = _verify(built)
            windows_rows = {
                row["target"]: row
                for row in windows["migration"]["verification"]["payload"]["legacy_resources"]
            }
            agents = windows_rows[str(alpha / "AGENTS.md")]
            self.assertEqual(agents["status"], "not-verified")
            self.assertIsNone(agents["mode_source"])
            self.assertIn("DACL", agents["reason"])
            self.assertEqual(windows_rows[str(beta / "graft")]["status"], "drifted")

    def test_in_place_template_replacement_does_not_erase_historical_proof(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, untouched_template=True)
            alpha, beta = built["roots"]
            manifest = json.loads(built["manifest_path"].read_bytes())
            proof = manifest["payload"]["projects"][0]["agents_no_touch"]
            template = Path(proof["template"]["path"])
            self.assertEqual(template, built["old_package"] / "templates/agents/AGENTS.project.md")
            self.assertNotEqual(snapshot(template), proof["template"]["state"])
            self.assertFalse((built["old_package"] / "assets/graft-build-policy.json").exists())
            before = snapshot(base)
            envelope, code = _verify(built)
            self.assertEqual(code, 2, envelope)
            self.assertEqual(envelope["status"], "not-verified")
            rows = envelope["migration"]["verification"]["payload"]["legacy_resources"]
            self.assertEqual({row["target"] for row in rows}, {
                str(alpha / "graft"), str(beta / "graft"), str(beta / "AGENTS.md"),
            })
            self.assertEqual(snapshot(base), before)

    def test_historical_no_touch_drift_and_unknown_access_keep_independent_rows(self):
        for successor in (False, True):
            with self.subTest(successor=successor), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                built = build_completed_historical(
                    base, drift=False, untouched_template=True, archived_successor=successor,
                )
                alpha, beta = built["roots"]
                agents = alpha / "AGENTS.md"
                expected_rows = {str(path): "match" for path in (alpha / "graft", beta / "graft", beta / "AGENTS.md")}
                lstat = Path.lstat

                def deny_lstat(path):
                    if path == agents:
                        raise PermissionError("fixture cannot inspect the untouched project rules")
                    return lstat(path)

                for failure, exit_code, reason in (
                    ("blocked", 2, "could not be safely observed"),
                    ("failed", 3, "differs from its recorded template"),
                ):
                    with self.subTest(status=failure):
                        if failure == "failed":
                            agents.write_bytes(b"# User edited the preserved rules\n")
                        before = snapshot(base)
                        denial = mock.patch.object(Path, "lstat", deny_lstat) if failure == "blocked" else nullcontext()
                        with denial:
                            observed, code = _verify(built)
                        self.assertEqual((code, observed["status"]), (exit_code, failure), observed)
                        payload = observed["migration"]["verification"]["payload"]
                        projects = {row["root"]: row for row in payload["projects"]}
                        self.assertEqual(projects[str(alpha)]["status"], failure)
                        self.assertIn(reason, projects[str(alpha)]["reason"])
                        self.assertIn("does not authorize a write", projects[str(alpha)]["nextStep"])
                        self.assertEqual(projects[str(beta)]["status"], "not-verified")
                        self.assertEqual({row["target"]: row["bytes"] for row in payload["legacy_resources"]}, expected_rows)
                        self.assertEqual(snapshot(base), before)

    def test_mixed_blocked_and_not_verified_projects_keep_both_results(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False)
            alpha, beta = built["roots"]

            def read_candidate(path):
                if path == alpha / ".trellis":
                    raise ContractError("read-failed", "fixture unreadable cleanup candidate")
                return snapshot(path)

            with mock.patch("sbtd_migration_verify.snapshot", side_effect=read_candidate):
                envelope, code = _verify(built)
            self.assertEqual(code, 2, envelope)
            self.assertEqual(envelope["status"], "blocked")
            self.assertEqual({item["root"]: item["status"] for item in envelope["projects"]}, {
                str(alpha): "blocked", str(beta): "not-verified",
            })

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission evidence")
    def test_cumulative_verify_binds_mode_to_the_first_successful_write(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False)
            alpha, beta = built["roots"]
            latest_path = built["deployment_path"]
            completed = json.loads(latest_path.read_bytes())["payload"]
            first_payload = json.loads(latest_path.read_bytes())["payload"]
            first_payload["status"] = "blocked"
            first_payload["projects"][1].update(
                status="blocked", reason="prior attempt ended before this project",
                nextStep="Retry the batch.", private_results=[], report_refs=[],
            )
            first = seal_document("deployment_evidence", first_payload)
            first_path = built["evidence"] / "operator-chosen-prior.json"
            first_path.write_bytes(canonical_json_bytes(first))
            finished = datetime.fromisoformat(first_payload["finished_at"])
            completed.update(
                previous_deployment_id=first["deployment_id"],
                started_at=_iso(finished + timedelta(seconds=1)),
                finished_at=_iso(finished + timedelta(seconds=20)),
            )
            retry_reports = built["evidence"] / "retry-reports"
            retry_reports.mkdir(mode=0o700)
            for project in completed["projects"]:
                project["report_refs"] = _smoke_refs(
                    retry_reports, Path(project["root"]), _z(finished + timedelta(seconds=5)),
                    _z(finished + timedelta(seconds=8)),
                )
            latest = seal_document("deployment_evidence", completed)
            latest_path.write_bytes(canonical_json_bytes(latest))
            sidecar = built["attestation"]
            data = json.loads(sidecar.read_bytes())
            alpha_proof, = (proof for proof in data["attestations"] if proof["resource_id"] in {
                row["resource_id"] for row in first_payload["projects"][0]["private_results"]
            })
            original_proof = _mode_proof(
                built["private"], first["deployment_id"], alpha_proof, alpha_proof["mode"],
                alpha_proof["after"], alpha_proof["observed_at"],
            )
            carried_proof = _mode_proof(
                built["private"], latest["deployment_id"], alpha_proof, alpha_proof["mode"],
                alpha_proof["after"], _iso(finished + timedelta(seconds=10)),
            )
            beta_proof, = (proof for proof in data["attestations"] if proof != alpha_proof)
            new_proof = _mode_proof(
                built["private"], latest["deployment_id"], beta_proof, beta_proof["mode"],
                beta_proof["after"], _iso(finished + timedelta(seconds=10)),
            )
            (beta / "graft/INDEX.md").write_bytes(b"later unrelated byte drift")
            for proof, attempt, chain, expected in (
                (original_proof, first, [first_path], "verified"),
                (original_proof, first, [], "not-verified"),
                (original_proof, first, [base / "absent" / "unavailable.json"], "not-verified"),
                (original_proof, first, [latest_path], "not-verified"),
                (carried_proof, latest, [first_path], "not-verified"),
                (new_proof, latest, [first_path], "not-verified"),
            ):
                with self.subTest(chain=chain, expected=expected):
                    sidecar.write_bytes(canonical_json_bytes({
                        **data, "deployment_id": attempt["deployment_id"], "attestations": [proof],
                    }))
                    before = snapshot(base)
                    envelope, code = _verify(built, previous_deployment_evidence=chain)
                    self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
                    rows = {
                        row["target"]: row
                        for row in envelope["migration"]["verification"]["payload"]["legacy_resources"]
                    }
                    self.assertEqual(rows[str(alpha / "AGENTS.md")]["status"], expected)
                    self.assertEqual(rows[str(beta / "AGENTS.md")]["status"],
                                     "verified" if proof == new_proof else "not-verified")
                    self.assertEqual(rows[str(beta / "graft")]["status"], "drifted")
                    self.assertEqual(snapshot(base), before)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
    def test_darwin_mode_sidecar_acl_withholds_proof_but_keeps_byte_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base)
            alpha, beta = built["roots"]
            sidecar = built["attestation"]
            sidecar.chmod(0o600)
            before = snapshot(base)
            observed, _code = _verify(built)
            rows = observed["migration"]["verification"]["payload"]["legacy_resources"]
            rules = str(alpha / "AGENTS.md")
            self.assertEqual(next(row for row in rows if row["target"] == rules)["status"], "verified")

            subprocess.run(
                ["/bin/chmod", "+a", "everyone deny execute", str(sidecar)],
                check=True, capture_output=True,
            )
            try:
                self.assertEqual(stat.S_IMODE(sidecar.stat().st_mode), 0o600)
                observed, code = _verify(built)
                self.assertEqual((code, observed["status"]), (3, "failed"), observed)
                payload = observed["migration"]["verification"]["payload"]
                rows = {row["target"]: row for row in payload["legacy_resources"]}
                matched = rows[rules]
                self.assertEqual((matched["bytes"], matched["mode"], matched["status"]),
                                 ("match", "absent", "not-verified"))
                self.assertIsNone(matched["mode_source"])
                drifted = rows[str(beta / "graft")]
                self.assertEqual((drifted["bytes"], drifted["status"]), ("differ", "drifted"))
                self.assertEqual(snapshot(base), before)
            finally:
                subprocess.run(["/bin/chmod", "-N", str(sidecar)], check=True, capture_output=True)

    def test_sidecar_for_another_deployment_is_not_mode_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False)
            path = built["attestation"]
            old = json.loads(path.read_bytes())
            old["deployment_id"] = "f" * 64
            path.write_bytes(canonical_json_bytes(old))
            verified, code = _verify(built)
            self.assertEqual(code, 2)
            rows = verified["migration"]["verification"]["payload"]["legacy_resources"]
            self.assertTrue(rows)
            self.assertTrue(all(row["status"] == "not-verified" and row["mode_source"] is None for row in rows))

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission evidence")
    def test_unreadable_bytes_do_not_hide_attested_mode_drift(self):
        if os.geteuid() == 0:
            self.skipTest("mode 0000 does not deny reads by root")
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False)
            alpha, beta = built["roots"]
            target = alpha / "AGENTS.md"
            before = target.read_bytes()
            initial_mode = stat.S_IMODE(target.stat().st_mode)
            target.chmod(0o000)
            try:
                with self.assertRaises(PermissionError):
                    target.read_bytes()
                for attestation, expected in (
                    (None, (2, "not-verified", "absent", "not-verified")),
                    (built["attestation"], (3, "failed", "differ", "drifted")),
                ):
                    with self.subTest(attested=attestation is not None):
                        envelope, code = _verify({**built, "attestation": attestation})
                        payload = envelope["migration"]["verification"]["payload"]
                        row = next(row for row in payload["legacy_resources"] if row["target"] == str(target))
                        self.assertEqual((code, envelope["status"], row["mode"], row["status"]), expected)
                        self.assertEqual(row["bytes"], "unreadable")
                        self.assertEqual(
                            row["mode_source"],
                            {"kind": "signed-attestation", "purpose": "post-write-mode"} if attestation else None,
                        )
                        projects = {project["root"]: project for project in payload["projects"]}
                        self.assertEqual(projects[str(alpha)]["status"], envelope["status"])
                        self.assertEqual(projects[str(beta)]["status"], "not-verified")
                        self.assertNotIn(str(target), {asset["path"] for asset in projects[str(alpha)]["retained_assets"]})
                        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o000)
            finally:
                target.chmod(initial_mode)
            self.assertEqual(target.read_bytes(), before)

    @unittest.skipUnless(os.name == "posix", "requires POSIX unreadable directory")
    def test_stable_type_drift_does_not_need_replacement_bytes(self):
        if os.geteuid() == 0:
            self.skipTest("mode 0000 does not deny directory reads by root")
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False)
            alpha, beta = built["roots"]
            target = alpha / "AGENTS.md"
            target.unlink()
            target.mkdir()
            target.chmod(0o000)
            try:
                with self.assertRaises(PermissionError):
                    list(target.iterdir())
                envelope, code = _verify({**built, "attestation": None})
                self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
                payload = envelope["migration"]["verification"]["payload"]
                rows = {row["target"]: row for row in payload["legacy_resources"]}
                row = rows[str(target)]
                self.assertEqual((row["bytes"], row["mode"], row["status"]), ("differ", "absent", "drifted"))
                self.assertIn("type", row["reason"])
                self.assertEqual(rows[str(beta / "AGENTS.md")]["bytes"], "match")
                project = next(p for p in payload["projects"] if p["root"] == str(alpha))
                self.assertNotIn(str(target), {asset["path"] for asset in project["retained_assets"]})
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o000)
            finally:
                target.chmod(0o700)

    def test_unsupported_children_do_not_hide_stable_outer_type_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False)
            alpha, beta = built["roots"]
            target, graph = alpha / "AGENTS.md", alpha / "graft"
            preserved = beta / "AGENTS.md"
            original = preserved.read_bytes()
            target.unlink()
            target.mkdir()
            links = [path / "linked-child" for path in (target, graph)]
            try:
                for link in links:
                    link.symlink_to(preserved)
            except OSError as error:
                self.skipTest(f"file symlinks are unavailable: {error}")

            envelope, code = _verify({**built, "attestation": None})
            self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
            payload = envelope["migration"]["verification"]["payload"]
            rows = {row["target"]: row for row in payload["legacy_resources"]}
            row = rows[str(target)]
            self.assertEqual((row["bytes"], row["mode"], row["status"]), ("differ", "absent", "drifted"))
            self.assertIn("bytes could not be read", row["reason"])
            same_type = rows[str(graph)]
            self.assertEqual((same_type["bytes"], same_type["status"]), ("unreadable", "not-verified"))
            self.assertEqual(rows[str(preserved)]["bytes"], "match")
            project = next(p for p in payload["projects"] if p["root"] == str(alpha))
            self.assertNotIn(str(target), {asset["path"] for asset in project["retained_assets"]})
            self.assertEqual(preserved.read_bytes(), original)
            self.assertTrue(all(link.is_symlink() for link in links))

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission bits")
    def test_graph_root_mode_match_does_not_prove_nested_permissions(self):
        # Darwin strips setgid from directories; its sticky bit still exercises
        # the full mode, including a special bit, without assuming Linux semantics.
        special = stat.S_ISVTX if sys.platform == "darwin" else stat.S_ISGID
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False, graph_mode=special | 0o750)
            graph = built["roots"][0] / "graft"
            self.assertEqual(stat.S_IMODE(graph.stat().st_mode), special | 0o750)
            nested = graph / "INDEX.md"
            nested.chmod(stat.S_IMODE(nested.stat().st_mode) ^ 0o040)
            envelope, code = _verify(built)
            self.assertEqual(code, 2, envelope)
            rows = envelope["migration"]["verification"]["payload"]["legacy_resources"]
            observed = next(row for row in rows if row["target"] == str(graph))
            self.assertEqual((observed["bytes"], observed["mode"], observed["status"]), (
                "match", "absent", "not-verified",
            ))
            self.assertIn("nested permissions", observed["reason"])
            self.assertEqual(envelope["status"], "not-verified")

            graph.chmod(special | 0o700)
            drifted, code = _verify(built)
            row = next(
                item for item in drifted["migration"]["verification"]["payload"]["legacy_resources"]
                if item["target"] == str(graph)
            )
            self.assertEqual((code, row["bytes"], row["mode"], row["status"]), (
                3, "match", "differ", "drifted",
            ))

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission evidence")
    def test_graph_root_mode_drift_survives_an_unsafe_child(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False, graph_mode=0o750)
            alpha, beta = built["roots"]
            graph, retained = alpha / "graft", beta / "AGENTS.md"
            link = graph / "linked-child"
            link.symlink_to(retained)
            original = retained.read_bytes()
            for mode, expected in (
                (0o750, (2, "absent", "not-verified")), (0o700, (3, "differ", "drifted")),
            ):
                with self.subTest(mode=mode):
                    graph.chmod(mode)
                    envelope, code = _verify(built)
                    payload = envelope["migration"]["verification"]["payload"]
                    rows = {row["target"]: row for row in payload["legacy_resources"]}
                    observed = rows[str(graph)]
                    self.assertEqual((code, observed["mode"], observed["status"]), expected)
                    self.assertEqual(observed["bytes"], "unreadable")
                    self.assertEqual(observed["mode_source"], (
                        {"kind": "signed-attestation", "purpose": "post-write-mode"}
                        if mode == 0o700 else None
                    ))
                    self.assertNotIn(str(graph), {
                        asset["path"] for project in payload["projects"] for asset in project["retained_assets"]
                    })
                    self.assertEqual(rows[str(retained)]["status"], "verified")
            self.assertEqual(link.readlink(), retained)
            self.assertEqual(retained.read_bytes(), original)

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission evidence")
    def test_changing_graph_child_keeps_stable_attested_root_mode_drift(self):
        from sbtd_migration_files import _hash_stream

        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False, graph_mode=0o750)
            alpha, beta = built["roots"]
            graph = alpha / "graft"
            graph.chmod(0o700)
            leaf = graph / "INDEX.md"
            identity = leaf.stat()

            def change_leaf_during_hash(handle):
                digest = _hash_stream(handle)
                if os.path.samestat(identity, os.fstat(handle.fileno())):
                    leaf.write_bytes(b"a different graph leaf")
                return digest

            with mock.patch("sbtd_migration_files._hash_stream", side_effect=change_leaf_during_hash):
                envelope, code = _verify(built)
            self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
            rows = {
                row["target"]: row
                for row in envelope["migration"]["verification"]["payload"]["legacy_resources"]
            }
            self.assertEqual((rows[str(graph)]["status"], rows[str(graph)]["bytes"], rows[str(graph)]["mode"]), (
                "drifted", "unreadable", "differ",
            ))
            self.assertEqual(rows[str(beta / "AGENTS.md")]["status"], "verified")
            self.assertEqual(leaf.read_bytes(), b"a different graph leaf")

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires raw POSIX filenames")
    def test_graph_root_mode_drift_survives_a_non_utf8_child(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False, graph_mode=0o750)
            alpha, beta = built["roots"]
            graph = alpha / "graft"
            raw_path = os.fsencode(graph) + b"/child-\xff"
            with open(raw_path, "wb") as child:
                child.write(b"new content")
            graph.chmod(0o700)

            envelope, code = _verify(built)
            self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
            payload = envelope["migration"]["verification"]["payload"]
            rows = {row["target"]: row for row in payload["legacy_resources"]}
            row = rows[str(graph)]
            self.assertEqual((row["bytes"], row["mode"], row["status"]), ("unreadable", "differ", "drifted"))
            self.assertEqual(row["mode_source"], {"kind": "signed-attestation", "purpose": "post-write-mode"})
            self.assertEqual(rows[str(beta / "AGENTS.md")]["status"], "verified")
            self.assertNotIn(str(graph), {
                asset["path"] for project in payload["projects"] for asset in project["retained_assets"]
            })
            with open(raw_path, "rb") as child:
                self.assertEqual(child.read(), b"new content")

    def test_hardlinked_historical_targets_leave_independent_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=True)
            alpha, beta = built["roots"]
            linked, sibling = alpha / "AGENTS.md", beta / "AGENTS.md"
            linked.unlink()
            try:
                os.link(sibling, linked)
            except OSError as error:
                self.skipTest(f"hardlinks are unavailable: {error}")
            envelope, code = _verify(built)
            rows = {
                row["target"]: row
                for row in envelope["migration"]["verification"]["payload"]["legacy_resources"]
            }
            self.assertEqual(code, 3, envelope)
            for target in (linked, sibling):
                self.assertEqual((rows[str(target)]["status"], rows[str(target)]["bytes"]), (
                    "not-verified", "unreadable",
                ))
            self.assertEqual(rows[str(alpha / "graft")]["bytes"], "match")
            self.assertEqual(rows[str(beta / "graft")]["status"], "drifted")

    def test_symlinked_historical_target_leaves_managed_referent_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=True)
            alpha, beta = built["roots"]
            target, referent = alpha / "AGENTS.md", alpha / "graft"
            target.unlink()
            try:
                target.symlink_to(referent, target_is_directory=True)
            except OSError as error:
                self.skipTest(f"symlinks are unavailable: {error}")
            link_text = target.readlink()
            envelope, code = _verify(built)
            self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
            payload = envelope["migration"]["verification"]["payload"]
            rows = {row["target"]: row for row in payload["legacy_resources"]}
            self.assertEqual(len(rows), 4)
            self.assertEqual((rows[str(target)]["bytes"], rows[str(target)]["status"]),
                             ("unreadable", "not-verified"))
            self.assertIn("unsafe or ambiguous", rows[str(target)]["reason"])
            self.assertEqual(rows[str(referent)]["bytes"], "match")
            self.assertEqual(rows[str(beta / "graft")]["status"], "drifted")
            self.assertEqual(target.readlink(), link_text)

    def test_historical_signed_crlf_fence_preserves_exact_body_and_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, signed_route=True, signed_crlf=True)
            target = built["roots"][0] / "AGENTS.md"
            self.assertTrue(target.read_bytes().endswith(b"<!-- graft:end -->\r\nPreserved suffix.\r\n"))
            before = snapshot(base)
            observed, code = _verify(built)
            self.assertEqual((code, observed["status"]), (2, "not-verified"), observed)
            rows = observed["migration"]["verification"]["payload"]["legacy_resources"]
            row, = (row for row in rows if row["target"] == str(target))
            self.assertEqual(row["bytes"], "match")
            self.assertEqual(snapshot(base), before)

    def test_historical_signed_body_is_checked_even_when_the_receipt_agrees(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, signed_route=True)
            alpha, beta = built["roots"]
            target = alpha / "AGENTS.md"
            initial, code = _verify(built)
            self.assertEqual((code, initial["status"]), (2, "not-verified"))
            target.write_bytes(target.read_bytes().replace(b"Approved body.", b"Unexpected body."))
            path = built["deployment_path"]
            payload = json.loads(path.read_bytes())["payload"]
            rid = resource_id("markdown", str(target))
            for result in payload["projects"][0]["private_results"]:
                if result["resource_id"] == rid:
                    result["after"] = snapshot(target)
            path.write_bytes(canonical_json_bytes(seal_document("deployment_evidence", payload)))
            before = snapshot(base)
            envelope, code = _verify(built)
            self.assertEqual((code, envelope["status"]), (3, "failed"))
            rows = {
                row["target"]: row
                for row in envelope["migration"]["verification"]["payload"]["legacy_resources"]
            }
            self.assertEqual(rows[str(target)]["status"], "drifted")
            self.assertIn("signed body", rows[str(target)]["reason"])
            self.assertEqual(rows[str(beta / "AGENTS.md")]["bytes"], "match")
            self.assertEqual(snapshot(base), before)

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission evidence")
    def test_undated_late_and_wrong_purpose_proofs_do_not_mask_independent_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=True)
            alpha, beta = built["roots"]
            path = built["attestation"]
            original = json.loads(path.read_bytes())
            entry = original["attestations"][0]
            finished = datetime.fromisoformat(
                json.loads(built["deployment_path"].read_bytes())["payload"]["finished_at"]
            )
            observed = datetime.fromisoformat(entry["observed_at"])
            invalid_times = (
                _iso(finished + timedelta(days=1)),
                _iso(finished + timedelta(milliseconds=500)).replace(".", ",", 1),
                entry["observed_at"].replace("T", " ", 1),
                _z(observed + timedelta(hours=1)).removesuffix("Z") + "+00:60",
            )
            lineage = json.loads(built["pair"].read_bytes())
            variants = (
                {key: value for key, value in entry.items() if key != "observed_at"},
                *(
                    _mode_proof(
                        built["private"], original["deployment_id"], entry,
                        entry["mode"], entry["after"], moment,
                    )
                    for moment in invalid_times
                ),
                {**entry, "signature": "!"},
                {**entry, "signature": lineage["signature"]},
            )
            for variant in variants:
                with self.subTest(variant=variant):
                    path.write_bytes(canonical_json_bytes({
                        **original, "attestations": [variant, original["attestations"][1]],
                    }))
                    envelope, code = _verify(built)
                    self.assertEqual(code, 3, envelope)
                    rows = {
                        row["target"]: row
                        for row in envelope["migration"]["verification"]["payload"]["legacy_resources"]
                    }
                    self.assertEqual(rows[str(alpha / "AGENTS.md")]["status"], "not-verified")
                    self.assertEqual(rows[str(beta / "AGENTS.md")]["mode"], "differ")
                    self.assertEqual(rows[str(beta / "graft")]["bytes"], "differ")

    @unittest.skipUnless(os.name == "posix", "requires a POSIX no-follow observation")
    def test_replacement_during_hashing_is_unverified_and_keeps_other_rows(self):
        from sbtd_migration_files import _hash_stream

        for relative in ("AGENTS.md", "graft"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                built = build_completed_historical(base, drift=False, graph_mode=0o2750)
                alpha, beta = built["roots"]
                target = alpha / relative
                leaf = target / "INDEX.md" if target.is_dir() else target
                identity = leaf.stat()

                def replace_after_read(handle):
                    digest = _hash_stream(handle)
                    if os.path.samestat(identity, os.fstat(handle.fileno())):
                        mode = stat.S_IMODE(target.stat().st_mode)
                        if target.is_dir():
                            target.rename(base / "prior-graft")
                            target.mkdir()
                            leaf.write_bytes(b"graph\n")
                        else:
                            replacement = base / "replacement"
                            replacement.write_bytes(target.read_bytes())
                            os.replace(replacement, target)
                        target.chmod(mode ^ 0o020)
                    return digest

                with mock.patch("sbtd_migration_files._hash_stream", side_effect=replace_after_read):
                    envelope, code = _verify(built)
                self.assertEqual(code, 2, envelope)
                rows = {
                    row["target"]: row
                    for row in envelope["migration"]["verification"]["payload"]["legacy_resources"]
                }
                self.assertEqual(rows[str(target)]["status"], "not-verified")
                self.assertEqual(rows[str(target)]["bytes"], "unreadable")
                self.assertIsNone(rows[str(target)]["mode_source"])
                self.assertEqual(rows[str(beta / "AGENTS.md")]["status"], "verified")

    def test_equal_onboard_and_bad_lineage_fail_closed(self):
        import sbtd_migration as migration

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            current = runtime_versions()["onboard"]
            equal_built = build_completed_historical(base / "equal", predecessor=current)
            with self.assertRaises(ContractError) as equal:
                _verify(equal_built)
            self.assertEqual(equal.exception.code, "version-conflict")
            from onboard import main as onboard_main
            with mock.patch.object(sys, "argv", [
                str(SCRIPTS / "onboard.py"), "migration", "--phase", "verify", "--json",
                "--manifest", str(equal_built["manifest_path"]),
                "--apply-receipt", str(equal_built["apply_path"]),
                "--deployment-evidence", str(equal_built["deployment_path"]),
            ]), mock.patch.dict(os.environ, equal_built["environment"]), \
                    mock.patch.dict(contracts._ARCHIVED_FILES, equal_built["archive_digests"]), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(onboard_main(), 2)
            self.assertEqual(json.loads(out.getvalue())["code"], "version-conflict")
            built = build_completed_historical(base / "bad", drift=False)
            pair = json.loads(built["pair"].read_bytes())
            accepted, code = _verify(built)
            self.assertEqual(code, 2, accepted)
            self.assertEqual(accepted["status"], "not-verified")
            other = "runtime-sha256:" + "44" * 32
            documents = {
                "wrong-successor": (
                    built["predecessor"],
                    other,
                    _lineage_signed_bytes(built["predecessor"], other),
                ),
                "reversed": (
                    built["successor"],
                    built["predecessor"],
                    _lineage_signed_bytes(built["successor"], built["predecessor"]),
                ),
            }
            for name, (pred, succ, signed) in documents.items():
                built["pair"].write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "purpose": "runtime-lineage",
                            "predecessor": pred,
                            "successor": succ,
                            "signature": base64.b64encode(built["private"].sign(signed)).decode("ascii"),
                        }
                    )
                )
                with self.subTest(name=name):
                    with self.assertRaises(ContractError) as failure:
                        _verify(built)
                    self.assertEqual(failure.exception.code, "version-conflict")
            unsigned = {key: value for key, value in pair.items() if key != "signature"}
            built["pair"].write_bytes(canonical_json_bytes(unsigned))
            with self.assertRaisesRegex(
                ContractError, "the runtime lineage pair is not authorized"
            ) as unsigned_error:
                _verify(built)
            self.assertEqual(unsigned_error.exception.code, "version-conflict")
            tampered = {
                "schema_version": 1,
                "purpose": "runtime-lineage",
                "predecessor": built["predecessor"],
                "successor": built["successor"],
                "signature": "A" * 88,
            }
            built["pair"].write_text(json.dumps(tampered))
            with self.assertRaises(ContractError) as tampered_error:
                _verify(built)
            self.assertEqual(tampered_error.exception.code, "version-conflict")
            with (
                mock.patch.dict(os.environ, built["environment"]),
                mock.patch.object(migration, "_LINEAGE_PUBLIC_KEY", base / "missing.pub"),
                mock.patch.object(migration, "_LINEAGE_DOCUMENT", base / "missing.json"),
                self.assertRaises(ContractError) as missing,
            ):
                verify_migration(
                    built["manifest_path"], built["apply_path"], built["deployment_path"]
                )
            self.assertEqual(missing.exception.code, "version-conflict")

    def test_failed_or_unobserved_deployment_is_not_completed(self):
        import sbtd_migration as migration

        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve())
            original = json.loads(built["deployment_path"].read_text())
            for status in ("failed", "not-verified"):
                payload = json.loads(json.dumps(original["payload"]))
                payload["status"] = status
                for project in payload["projects"]:
                    project["status"] = status
                    project["reason"] = "the historical deployment was not observed to complete"
                    project["nextStep"] = "Do not treat this document as a completed deployment."
                path = built["evidence"] / f"{status}.json"
                path.write_bytes(canonical_json_bytes(seal_document("deployment_evidence", payload)))
                with (
                    mock.patch.dict(os.environ, built["environment"]),
                    mock.patch.object(migration, "_LINEAGE_PUBLIC_KEY", built["public"]),
                    mock.patch.object(migration, "_LINEAGE_DOCUMENT", built["pair"]),
                    self.assertRaises(ContractError) as raised,
                ):
                    verify_migration(built["manifest_path"], built["apply_path"], path)
                self.assertEqual(raised.exception.code, "binding-violation", status)

    def test_non_graft_apply_drift_is_not_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False)
            alpha, beta = built["roots"]
            developer = alpha / ".sbtd" / "developer"
            self.assertEqual(developer.read_bytes(), b"name=dev01\n")
            developer.write_bytes(b"name=another\n")
            envelope, code = _verify(built)
            self.assertEqual(code, 3, envelope)
            payload = envelope["migration"]["verification"]["payload"]
            self.assertEqual(
                {row["root"]: row["status"] for row in payload["projects"]},
                {str(alpha): "failed", str(beta): "not-verified"},
            )
            self.assertEqual(len(payload["legacy_resources"]), 4)
            self.assertTrue(all(row["bytes"] == "match" for row in payload["legacy_resources"]))

    def test_inherited_developer_drift_keeps_independent_historical_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, archived_successor=True)
            alpha, beta = built["roots"]
            initial, code = _verify(built)
            self.assertEqual((code, initial["status"]), (2, "not-verified"), initial)

            (alpha / ".sbtd/developer").write_bytes(b"name=another\n")
            before = snapshot(base)
            observed, code = _verify(built)
            self.assertEqual((code, observed["status"]), (3, "failed"), observed)
            payload = observed["migration"]["verification"]["payload"]
            projects = {row["root"]: row for row in payload["projects"]}
            self.assertEqual(projects[str(alpha)]["status"], "failed")
            self.assertIn("The inherited developer identity differs", projects[str(alpha)]["reason"])
            self.assertEqual(projects[str(beta)]["status"], "not-verified")
            self.assertEqual(
                {row["target"]: row["bytes"] for row in payload["legacy_resources"]},
                {str(root / name): "match" for root in (alpha, beta) for name in ("AGENTS.md", "graft")},
            )
            self.assertEqual(snapshot(base), before)

    def test_a_failed_report_is_not_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_completed_historical(Path(directory).resolve(), drift=False)
            alpha, beta = built["roots"]
            smoke = built["evidence"] / "smoke-alpha.json"
            native = built["evidence"] / "smoke-alpha.evidence.json"
            raw = json.loads(smoke.read_bytes())
            raw["exitCode"] = 1
            smoke.write_bytes(canonical_json_bytes(raw))
            report = json.loads(native.read_bytes())
            report["reports"][0]["sha256"] = snapshot(smoke)["checksum"]
            native.write_bytes(canonical_json_bytes(report))
            deployment = json.loads(built["deployment_path"].read_bytes())["payload"]
            project = deployment["projects"][0]
            self.assertEqual(project["root"], str(alpha))
            for reference in project["report_refs"]:
                reference["state"] = snapshot(Path(reference["path"]))
            built["deployment_path"].write_bytes(
                canonical_json_bytes(seal_document("deployment_evidence", deployment))
            )
            with self.assertRaisesRegex(
                ContractError, "an API smoke raw run did not exit cleanly"
            ) as raised:
                validate_deployment_reports(deployment, project)
            self.assertEqual(raised.exception.code, "report-acceptance")
            envelope, code = _verify(built)
            self.assertEqual(code, 3, envelope)
            self.assertEqual(envelope["status"], "failed")
            payload = envelope["migration"]["verification"]["payload"]
            self.assertEqual(
                {row["root"]: row["status"] for row in payload["projects"]},
                {str(alpha): "failed", str(beta): "not-verified"},
            )
            self.assertEqual(len(payload["legacy_resources"]), 4)

    def test_unreadable_or_unsafe_routing_keeps_other_historical_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, signed_route=True)
            alpha, beta = built["roots"]
            route, agents = alpha / "AGENTS.md", beta / "AGENTS.md"

            def check_unavailable() -> None:
                envelope, code = _verify(built)
                self.assertEqual(code, 2, envelope)
                self.assertEqual(envelope["status"], "not-verified")
                payload = envelope["migration"]["verification"]["payload"]
                rows = {row["target"]: row for row in payload["legacy_resources"]}
                self.assertEqual(len(rows), 4)
                self.assertEqual(rows[str(beta / "graft")]["bytes"], "match")
                for target in (route, agents):
                    self.assertEqual(rows[str(target)]["bytes"], "unreadable")
                    self.assertEqual(rows[str(target)]["status"], "not-verified")

            def unreadable(path: Path, *, mode: bool = False, **kwargs):
                if path in {route, agents}:
                    raise ContractError("read-failed", "fixture unreadable routing")
                return snapshot_with_mode(path, **kwargs) if mode else snapshot(path)

            with (
                mock.patch("sbtd_migration_verify.snapshot", side_effect=unreadable),
                mock.patch("sbtd_migration_verify.snapshot_with_mode",
                           side_effect=lambda path, **kwargs: unreadable(path, mode=True, **kwargs)),
            ):
                check_unavailable()
            if os.name == "posix":
                from sbtd_migration import _check_stage_backups

                referent = route.with_name("unmanaged.md")
                referent.write_bytes(b"not an approved routing file\n")

                def replace_after_binding(results):
                    _check_stage_backups(results)
                    route.unlink()
                    agents.unlink()
                    route.symlink_to(referent)
                    os.mkfifo(agents)

                # Keep the referent in the declared root. Containment still
                # binds, but the late link and FIFO cannot supply state.
                with mock.patch(
                    "sbtd_migration._check_stage_backups",
                    side_effect=replace_after_binding,
                ):
                    check_unavailable()
                self.assertTrue(route.is_symlink())
                self.assertTrue(stat.S_ISFIFO(agents.lstat().st_mode))

                # A preexisting link outside the project is also unsafe, but
                # cannot change the ownership declared by the sealed path.
                route.unlink()
                route.symlink_to(base / "outside-project.md")
                check_unavailable()
                self.assertEqual(route.readlink(), base / "outside-project.md")


if __name__ == "__main__":
    unittest.main()
