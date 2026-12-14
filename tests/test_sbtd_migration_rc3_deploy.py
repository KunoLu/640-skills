"""rc.3 deploy cutover: refuse sealed Graft writes; write the approved body.

No smoke is invented. A sealed Graft operation fails before any backup or
target write. An approved-agents ensure-file-block writes the pause-stripped
body, not a template and not the pause prefix.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from onboard import main as onboard_main
from onboard_contracts import (
    ContractError,
    canonical_json_bytes,
    load_document,
    published_copy_state,
    seal_document,
    validate_declared_bindings,
)
from sbtd_deployment import (
    approved_agents_selector,
    execute_migration_deployment,
    execute_resource,
    legacy_graft_operations,
    load_deployment_context,
)
from sbtd_migration import _result_index, apply_migration, cleanup_migration, runtime_versions
from sbtd_migration_files import (
    _windows_create_private_directory,
    _windows_private_creation,
    save_document,
    snapshot,
)
from sbtd_migration_plan import _check_followup_predecessor_outcomes, plan_migration
from sbtd_migration_verify import verify_migration
from sbtd_reconciliation import reconcile_deployment

from tests.test_sbtd_codex_deployment import _isolated_home
from tests.test_sbtd_migration_apply import legacy_project
from tests.test_sbtd_migration_cleanup import _fake_vendor_adapter
from tests.test_sbtd_migration_rc3_graft import build_completed_historical

_GONE = (
    "verified_runtime",
    "build_project_graph",
    "launch_bindings",
    "run_native",
    "run_project_smoke",
    "render_configuration",
    "plan_normal_wiring",
    "execute_normal_wiring",
    "deployment_operations",
    "policy_reference",
    "archived_policy_reference",
)


class _Batch:
    def __init__(self, base, *, evidence_in_codex=False):
        self.root = legacy_project(base, "project")
        self.agents = self.root / "AGENTS.md"
        self.foreign = b"Foreign project rules; no approved replacement.\n"
        self.agents.write_bytes(self.foreign)
        self.home = base / "home"
        self.codex = self.home / ".codex"
        self.vault = base / "vault"
        self.evidence = self.codex if evidence_in_codex else base / "evidence"
        private_dirs = (self.home, self.vault, self.evidence)
        if self.codex != self.evidence:
            private_dirs = (*private_dirs, self.codex)
        self.omp_agent = self.home / ".omp" / "agent"
        if os.name == "nt":
            with _windows_private_creation() as (attributes, _):
                for path in private_dirs:
                    _windows_create_private_directory(path, attributes)
                _windows_create_private_directory(self.home / ".omp", attributes)
                _windows_create_private_directory(self.omp_agent, attributes)
        else:
            for path in private_dirs:
                path.mkdir(mode=0o700)
            self.omp_agent.mkdir(parents=True, mode=0o700)
        self.environment = _isolated_home(
            self.home, self.codex, self.home / ".agent/skills"
        )

    def plan(self, **kwargs):
        return plan_migration(
            [self.root],
            self.vault,
            "fixture",
            None,
            tool_versions=runtime_versions(),
            **kwargs,
        )

    def apply(self, manifest, name, *, pretty=False, routing_approvals=None):
        manifest_path = self.evidence / f"{name}.json"
        save_document(manifest_path, manifest, private_root=self.evidence)
        if pretty:
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        applied, code = apply_migration(
            manifest_path, confirmed=True, routing_approvals=routing_approvals,
            no_routing_approvals=routing_approvals is None,
        )
        if code != 0:
            raise AssertionError(applied)
        apply_id = applied["migration"]["apply_receipt"]["apply_id"]
        return manifest_path, self.evidence / f"apply-{apply_id}.json"

    def load(self, manifest_path, apply_path, output, mode="init"):
        return load_deployment_context(
            manifest_path,
            apply_path,
            output,
            previous_path=None,
            mode=mode,
            roots=[self.root],
            hooks_authorized=False,
        )


def _align_existing_agents(root: Path, template: bytes) -> None:
    target = root / "AGENTS.md"
    hashes_path = root / ".trellis/.template-hashes.json"
    hashes = json.loads(hashes_path.read_bytes())
    hashes["hashes"]["AGENTS.md"] = hashlib.sha256(target.read_bytes()).hexdigest()
    hashes_path.write_text(json.dumps(hashes), encoding="utf-8")
    target.write_bytes(template)


@contextlib.contextmanager
def _private_smoke_root_without_listing(path):
    """Restrict only the fixture's generated directory, retaining named-child traversal."""
    import ctypes
    from sbtd_migration_files import _win32, _win32_directory
    from sbtd_retirement_permissions import _current_user_sid

    api = _win32()
    mask = 0x001200A0  # SYNCHRONIZE | READ_CONTROL | READ_ATTRIBUTES | FILE_TRAVERSE

    @contextlib.contextmanager
    def owner_and_dacl(handle):
        owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        error = api.GetSecurityInfo(handle, 1, 5, ctypes.byref(owner), None,
                                    ctypes.byref(dacl), None, ctypes.byref(descriptor))
        if error:
            raise ctypes.WinError(error)
        try:
            control, revision = ctypes.c_ushort(), ctypes.c_ulong()
            if not api.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision)):
                raise ctypes.WinError(ctypes.get_last_error())
            yield owner, dacl, bool(control.value & 0x1000)
        finally:
            api.LocalFree(descriptor)

    def set_dacl(handle, acl, protected):
        flags = 4 | (0x80000000 if protected else 0x20000000)
        error = api.SetSecurityInfo(handle, 1, flags, None, None, acl, None)
        if error:
            raise ctypes.WinError(error)

    # Keep the original descriptor alive and restore only its DACL, even if a check fails.
    with (
        _win32_directory(path, 0x00060000) as handle,  # READ_CONTROL | WRITE_DAC
        _current_user_sid() as user,
        owner_and_dacl(handle) as (owner, original, was_protected),
    ):
        if not api.EqualSid(owner, user):
            raise AssertionError("fixture directory owner differs from the test user")
        acl = ctypes.create_string_buffer(16 + api.GetLengthSid(user))
        if not api.InitializeAcl(acl, len(acl), 2) or not api.AddAccessAllowedAceEx(acl, 2, 0, mask, user):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            set_dacl(handle, acl, True)
            with owner_and_dacl(handle) as (current_owner, current_acl, protected):
                size, ace = api.AclSizeInformation(), ctypes.c_void_p()
                if not current_acl or not api.GetAclInformation(current_acl, ctypes.byref(size), ctypes.sizeof(size), 2):
                    raise AssertionError("fixture directory ACL could not be read back")
                if not (protected and api.EqualSid(current_owner, user) and size.AceCount == 1):
                    raise AssertionError("fixture directory lacks a protected single-owner ACL")
                if not api.GetAce(current_acl, 0, ctypes.byref(ace)):
                    raise ctypes.WinError(ctypes.get_last_error())
                header = api.AceHeader.from_address(ace.value)
                if not (header.AceType == header.AceFlags == 0 and api.EqualSid(ace.value + 8, user)
                        and ctypes.c_uint32.from_address(ace.value + 4).value == mask):
                    raise AssertionError("fixture ACE does not grant exactly owner traversal and metadata access")
            yield
        finally:
            set_dacl(handle, original, was_protected)


class Rc3DeployCutoverTests(unittest.TestCase):
    def test_reconciliation_refuses_report_privacy_drift_with_unchanged_bytes(self):
        import sbtd_reconciliation as reconciliation
        from tests.retirement_fixture import retirement_fixture_root

        for changed in ("json", "markdown", "report-directory", "smoke-root", "file-type", "healthy"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as raw:
                batch = _Batch(retirement_fixture_root(raw))
                batch.agents.unlink()
                with mock.patch.dict(os.environ, batch.environment):
                    manifest = batch.plan(deployment_mode="init-projects")
                    manifest_path, applied = batch.apply(manifest, "manifest")
                    missing = batch.evidence / "lost.json"
                    deployed, code = execute_migration_deployment(
                        batch.load(manifest_path, applied, missing, mode="init-projects")
                    )
                    self.assertEqual(code, 0, deployed)
                    missing.unlink()
                    output = batch.evidence / "observed.json"
                    if changed == "healthy":
                        smoke_root = batch.evidence / "deployment-smoke"
                        known = set(smoke_root.iterdir()) if os.name == "nt" else set()
                        with _private_smoke_root_without_listing(smoke_root) if os.name == "nt" else contextlib.nullcontext():
                            if os.name == "nt":
                                self.assertTrue(known, "fixture must contain the known project directory")
                                with self.assertRaises(PermissionError):
                                    listed = set(smoke_root.iterdir())
                                    outcome = "empty" if not listed else "known child" if known & listed else "other child"
                                    self.fail(f"private root enumeration returned {outcome} instead of denying access")
                            observed = reconcile_deployment(manifest_path, applied, missing, output, confirmed=True)
                        self.assertEqual(observed["evidence"]["payload"]["status"], "succeeded")
                        self.assertEqual(json.loads(output.read_bytes()), observed["evidence"])
                        self.assertFalse(missing.exists())
                        continue
                    if changed == "file-type":
                        publish = reconciliation._publish_reconciliation
                        def substitute_directory(context, evidence, provenance):
                            report = Path(evidence["payload"]["projects"][0]["report_refs"][0]["path"])
                            report.rename(report.with_suffix(".retained"))
                            report.mkdir()
                            return publish(context, evidence, provenance)
                        with (
                            mock.patch.object(reconciliation, "_publish_reconciliation", substitute_directory),
                            self.assertRaises(ContractError) as refused,
                        ):
                            reconcile_deployment(manifest_path, applied, missing, output, confirmed=True)
                        self.assertEqual((refused.exception.code, refused.exception.exit_code), ("state-conflict", 2))
                        self.assertFalse(output.exists())
                        self.assertFalse(missing.exists())
                        continue

                    save = reconciliation.save_document
                    preserved = {}

                    def change_permissions_then_save(path, document, **kwargs):
                        reports = [Path(ref["path"]) for ref in document["payload"]["projects"][0]["report_refs"]]
                        preserved.update((p, p.read_bytes()) for p in reports)
                        json_report, = (p for p in reports if p.suffix == ".json")
                        markdown, = (p for p in reports if p.suffix == ".md")
                        member = {
                            "json": json_report, "markdown": markdown,
                            "report-directory": json_report.parent, "smoke-root": json_report.parent.parent,
                        }[changed]
                        if os.name == "nt":
                            if member.is_file():
                                # Keep the same private owner; only remove protection from inheritance.
                                subprocess.run(
                                    ["icacls.exe", str(member), "/inheritance:e"], check=True,
                                    capture_output=True, timeout=10,
                                )
                            else:
                                from tests.test_sbtd_retirement import _native_acl_witness_api, _set_native_fixture_dacl
                                _set_native_fixture_dacl(str(member), "ReadAttributes", *_native_acl_witness_api())
                        else:
                            member.chmod(0o750 if member.is_dir() else 0o640)
                        return save(path, document, **kwargs)

                    with (
                        mock.patch.object(reconciliation, "save_document", side_effect=change_permissions_then_save),
                        self.assertRaises(ContractError) as refused,
                    ):
                        reconcile_deployment(manifest_path, applied, missing, output, confirmed=True)
                    self.assertEqual(refused.exception.code, "privacy-unproven")
                    self.assertEqual(len(preserved), 2)
                    self.assertEqual({p: p.read_bytes() for p in preserved}, preserved)
                    self.assertFalse(output.exists())
                    self.assertFalse(missing.exists())

    def test_deleted_graft_launchers_are_absent(self):
        import sbtd_deployment

        for name in _GONE:
            self.assertFalse(hasattr(sbtd_deployment, name), name)

    def test_public_init_refuses_a_bound_historical_deployment_before_writes(self):
        from tests.test_sbtd_followup_batch import _failed_copy

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False)
            manifest = load_document(built["manifest_path"].read_bytes(), "manifest")
            applied = load_document(built["apply_path"].read_bytes(), "apply_receipt")
            validate_declared_bindings(manifest, {"apply_receipt": applied})
            failed_path = _failed_copy(
                built["apply_path"], "apply_receipt", built["evidence"] / "failed-apply.json",
            )
            failed = load_document(failed_path.read_bytes(), "apply_receipt")
            validate_declared_bindings(manifest, {"apply_receipt": failed})
            self.assertEqual(failed["payload"]["status"], "failed")
            output = built["evidence"] / "new-deployment.json"
            before = snapshot(base)
            argv = [
                str(SCRIPTS / "onboard.py"), "init-projects", "--yes", "--json",
                "--projects-root", ",".join(map(str, built["roots"])),
                "--migration-manifest", str(built["manifest_path"]),
                "--migration-apply-receipt", str(failed_path),
                "--deployment-evidence-out", str(output),
            ]
            with (
                mock.patch.dict(os.environ, built["environment"]),
                mock.patch.object(sys, "argv", argv),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(onboard_main(), 2)
            argv[argv.index("--migration-apply-receipt") + 1] = str(built["apply_path"])
            with (
                mock.patch.dict(os.environ, built["environment"]),
                mock.patch.object(sys, "argv", [arg for arg in argv if arg != "--json"]),
                contextlib.redirect_stdout(io.StringIO()) as text,
            ):
                self.assertEqual(onboard_main(), 2)
            result = json.loads(stdout.getvalue())
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["code"], "unsupported-in-rc.3")
            self.assertEqual(result["reason"], "a sealed plan still contains Graft operations; regenerate the plan")
            self.assertIsNone(result["deploymentEvidence"])
            self.assertIn("Regenerate the plan with migration --phase plan.", text.getvalue())
            self.assertEqual(snapshot(base), before)

    def test_v2_1_0_policy_is_rejected_with_replan_guidance_without_archive_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False)
            path = built["manifest_path"]
            manifest = load_document(path.read_bytes(), "manifest")
            payload = manifest["payload"]
            payload["tool_versions"]["graft"] = "0.28.0"
            # Exact v2.1.0 policy bytes' digest, only as refusal input.
            digest = "19e1d44d233e44014133699f9edbc5b0f8301f6a9a953f5524b1608a913ab6b4"
            for operation in legacy_graft_operations(payload):
                operation["change"]["source_ref"]["state"]["checksum"] = digest
                operation["ownership"]["reference"]["state"]["checksum"] = digest
            manifest["manifest_id"] = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
            raw = canonical_json_bytes(manifest)
            path.write_bytes(raw)
            before = snapshot(base)
            with self.assertRaises(ContractError) as archive:
                load_document(raw, "manifest")
            self.assertEqual(archive.exception.code, "semantic-violation")
            with self.assertRaises(ContractError) as unsealed:
                load_document(
                    canonical_json_bytes({**manifest, "manifest_id": "0" * 64}),
                    "manifest", for_execution=True,
                )
            self.assertEqual(unsealed.exception.code, "id-mismatch")
            with self.assertRaises(ContractError) as apply:
                apply_migration(path, confirmed=True, no_routing_approvals=True)
            self.assertEqual(apply.exception.code, "unsupported-in-rc.3")
            apply_args = [str(SCRIPTS / "onboard.py"), "migration", "--phase", "apply",
                          "--manifest", str(path), "--yes", "--no-routing-approvals"]
            for as_json in (False, True):
                argv = [*apply_args, "--json"] if as_json else apply_args
                with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(onboard_main(), 2)
                if as_json:
                    self.assertEqual(json.loads(stdout.getvalue())["code"], "unsupported-in-rc.3")
                else:
                    self.assertIn("unsupported-in-rc.3: Regenerate the plan", stdout.getvalue())

            argv = [
                str(SCRIPTS / "onboard.py"), "init-projects", "--yes", "--json",
                "--projects-root", ",".join(map(str, built["roots"])),
                "--migration-manifest", str(path),
                "--migration-apply-receipt", str(built["apply_path"]),
                "--deployment-evidence-out", str(built["evidence"] / "replacement.json"),
            ]
            with (
                mock.patch.dict(os.environ, built["environment"]),
                mock.patch.object(sys, "argv", argv),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(onboard_main(), 2)
            result = json.loads(stdout.getvalue())
            self.assertEqual((result["status"], result["code"]), ("blocked", "unsupported-in-rc.3"))
            self.assertIn("Regenerate the plan", result["nextStep"])
            self.assertIsNone(result["deploymentEvidence"])
            self.assertEqual(snapshot(base), before)

    def test_resource_writer_refuses_selector_only_graft_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target, source, vault = root / "config.toml", root / "source.toml", root / "vault"
            target.write_bytes(b"before = true\n")
            source.write_bytes(b"after = true\n")
            vault.mkdir(mode=0o700)
            before = snapshot(root)
            with self.assertRaises(ContractError) as raised:
                execute_resource(
                    {
                        "phase": "deploy",
                        "resource_id": "rid",
                        "operation_id": "oid",
                        "dependent_projects": [str(root)],
                        "target": str(target),
                        "selector": "graft-mcp",
                        "change": {
                            "kind": "copy-file",
                            "source_ref": {"path": str(source), "state": snapshot(source)},
                        },
                    },
                    expected=snapshot(target), root=root, private_root=vault,
                    backup_path=vault / "original",
                )
            self.assertEqual(raised.exception.code, "unsupported-in-rc.3")
            self.assertEqual(snapshot(root), before)

    def test_failed_native_publication_never_authorizes_recovery_of_concurrent_agents(self):
        from sbtd_recovery import apply_recovery, plan_recovery

        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            batch.agents.unlink()
            output = batch.evidence / "deployment.json"
            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode=mode)
                operation, = [
                    op for op in manifest["payload"]["projects"][0]["private_operations"] if op["phase"] == "deploy"
                ]
                self.assertEqual(Path(operation["target"]), batch.agents)
                self.assertEqual(operation["before_requirement"]["state"]["type"], "absent")
                manifest_path, apply_path = batch.apply(manifest, "plan")
                context = batch.load(manifest_path, apply_path, output, mode=mode)
                link = os.link
                identity = None

                def occupy_then_link(source, target, *args, **kwargs):
                    nonlocal identity
                    if Path(target) == batch.agents:
                        # Even exact desired bytes do not prove who published them.
                        self.assertFalse(batch.agents.exists())
                        candidate = Path(source).read_bytes()
                        with batch.agents.open("xb") as editor:
                            editor.write(candidate)
                        identity = batch.agents.stat()
                    return link(source, target, *args, **kwargs)

                with mock.patch("sbtd_migration_files.os.link", side_effect=occupy_then_link):
                    deployed, code = execute_migration_deployment(context)
                self.assertEqual((code, deployed["status"]), (5, "failed"), deployed)
                row, = deployed["operationResults"]
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["after"], operation["change"]["source_ref"]["state"])
                self.assertNotIn("publication", row)
                self.assertTrue(output.is_file())
                before = snapshot(batch.root)
                blocked, code = plan_recovery(
                    manifest_path, apply_receipt_path=apply_path, deployment_evidence_path=output,
                )
                self.assertEqual((code, blocked["status"]), (2, "blocked"), blocked)
                recovery = blocked["recovery"]["plan"]
                self.assertEqual(recovery["payload"]["steps"], [])
                recovery_path = batch.evidence / "recovery.json"
                save_document(recovery_path, recovery, private_root=batch.evidence)
                with self.assertRaises(ContractError):
                    apply_recovery(recovery_path, confirm_recovery=recovery["plan_id"])
            self.assertIsNotNone(identity)
            self.assertTrue(os.path.samestat(batch.agents.stat(), identity))
            self.assertEqual(snapshot(batch.root), before)

    def test_approved_agents_write_strips_pause_after_preflight(self):
        pause = (
            Path(__file__).resolve().parents[1]
            / "sbtd-workflow-onboard"
            / "assets"
            / "migration-paused-agents.txt"
        ).read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = base / "project"
            vault = base / "vault"
            root.mkdir(mode=0o700)
            vault.mkdir(mode=0o700)
            body = b"unique-approved-body-8e2b4c\n"
            candidate = vault / "candidate.md"
            candidate.write_bytes(pause + b"\n" + body)
            target = root / "AGENTS.md"
            target.write_bytes(pause + b"\n" + body)
            before = target.read_bytes()
            result = execute_resource(
                {
                    "phase": "deploy",
                    "resource_id": "rid",
                    "operation_id": "oid",
                    "dependent_projects": [str(root)],
                    "target": str(target),
                    "selector": approved_agents_selector(body),
                    "change": {
                        "kind": "ensure-file-block",
                        "source_ref": {
                            "path": str(candidate),
                            "state": snapshot(candidate),
                        },
                    },
                },
                expected=snapshot(target),
                root=root,
                private_root=vault,
                backup_path=vault / "backup",
            )
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(target.read_bytes(), body)
            self.assertNotEqual(target.read_bytes(), before)
            self.assertFalse((vault / "approved-agents").exists())
            self.assertNotIn(b"AGENTS.project.md", target.read_bytes())

    def test_bad_approved_candidate_or_selector_never_creates_scope_or_backup(self):
        for change in ("candidate", "selector"):
            for present in (False, True):
                with (
                    self.subTest(change=change, present=present),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    base = Path(directory).resolve()
                    root, vault = base / "project", base / "vault"
                    target, backup = root / "AGENTS.md", vault / "deploy" / "original"
                    vault.mkdir(mode=0o700)
                    if present:
                        root.mkdir(mode=0o700)
                        target.write_bytes(b"Keep project rules.\n")
                    pause = (
                        SCRIPTS.parent / "assets/migration-paused-agents.txt"
                    ).read_bytes()
                    body = b"Approved project rules.\n"
                    candidate = vault / "candidate.md"
                    candidate.write_bytes(pause + b"\n" + body)
                    source = {"path": str(candidate), "state": snapshot(candidate)}
                    if change == "candidate":
                        candidate.write_bytes(pause + b"\nChanged candidate.\n")
                    selector = approved_agents_selector(body if change == "candidate" else b"other")
                    before = snapshot(base)
                    result = execute_resource(
                        {
                            "resource_id": "rid",
                            "operation_id": "oid",
                            "dependent_projects": [str(root)],
                            "target": str(target),
                            "selector": selector,
                            "change": {"kind": "ensure-file-block", "source_ref": source},
                        },
                        expected=snapshot(target), root=root, private_root=vault, backup_path=backup,
                    )
                    self.assertEqual(result["status"], "blocked")
                    self.assertIsNone(result["backup_ref"])
                    self.assertFalse(backup.parent.exists())
                    self.assertEqual(root.exists(), present)
                    self.assertEqual(snapshot(base), before)

    def test_reserved_output_cannot_create_smoke_directories_or_change_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base, evidence_in_codex=True)
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode="init")
                manifest_path, apply_path = batch.apply(manifest, "plan")
                smoke = batch.evidence / "deployment-smoke"
                digest = hashlib.sha256(f"{manifest['manifest_id']}\0{batch.root}".encode("utf-8")).hexdigest()
                project_smoke = smoke / digest
                for output in (
                    smoke, smoke / "another-scope.json",
                    project_smoke / "receipt.json", batch.codex / "AGENTS.md",
                ):
                    with self.subTest(output=output):
                        before = snapshot(base)
                        with self.assertRaises(ContractError) as failure:
                            execute_migration_deployment(batch.load(manifest_path, apply_path, output))
                        self.assertEqual(failure.exception.code, "private-scope")
                        self.assertEqual(snapshot(base), before)
                        self.assertFalse(smoke.exists())
                project_smoke.mkdir(mode=0o700, parents=True)
                before = snapshot(base)
                with self.assertRaises(ContractError) as failure:
                    batch.load(manifest_path, apply_path, project_smoke / "receipt.json")
                self.assertEqual(failure.exception.code, "private-scope")
                self.assertEqual(snapshot(base), before)

    def _assert_reserved_by_deploy_and_reconcile(self, batch, manifest_path, apply_path, path, *, mode):
        before = snapshot(batch.home.parent)
        with self.assertRaises(ContractError) as deploy:
            execute_migration_deployment(batch.load(manifest_path, apply_path, path, mode=mode))
        self.assertEqual(deploy.exception.code, "private-scope")
        missing, output = batch.evidence / "interrupted.json", batch.evidence / "reconciled.json"
        for missing_path, output_path in ((missing, path), (path, output)):
            with self.subTest(missing=missing_path.name, output=output_path.name):
                with self.assertRaises(ContractError) as reconcile:
                    reconcile_deployment(
                        manifest_path, apply_path, missing_path, output_path, confirmed=True
                    )
                self.assertEqual(reconcile.exception.code, "private-scope")
        self.assertEqual(snapshot(batch.home.parent), before)

    def test_deploy_and_reconcile_reserve_the_absent_active_omp_mcp_target(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            for mode, platform in (("init", "omp"), ("init-projects", "omp"), ("init-projects", "codex")):
                with self.subTest(mode=mode, platform=platform):
                    batch = _Batch(base / f"{mode}-{platform}")
                    batch.environment["OMP_PROFILE"] = "selected"
                    batch.evidence = batch.home / ".omp/profiles/selected/agent"
                    batch.evidence.mkdir(parents=True, mode=0o700)
                    with mock.patch.dict(os.environ, batch.environment):
                        manifest_path, apply_path = batch.apply(
                            batch.plan(deployment_mode=mode, deployment_platform=platform), "plan",
                        )
                        for name in ("mcp.json", ".mcp.json"):
                            path = batch.evidence / name
                            self.assertFalse(path.exists())
                            self._assert_reserved_by_deploy_and_reconcile(
                                batch, manifest_path, apply_path, path, mode=mode,
                            )

    def test_deploy_and_reconcile_reserve_absent_codex_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve(), evidence_in_codex=True)
            with mock.patch.dict(os.environ, batch.environment):
                mode = "init-projects"
                manifest_path, apply_path = batch.apply(batch.plan(deployment_mode=mode), "plan")
                for name in ("config.toml", "hooks.json", "CONFIG.TOML"):
                    path = batch.codex / name
                    self.assertFalse(path.exists())
                    self._assert_reserved_by_deploy_and_reconcile(
                        batch, manifest_path, apply_path, path, mode=mode,
                    )

    def test_deploy_and_reconcile_reserve_predecessor_source_backup_subtree(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            batch.evidence = batch.vault
            (batch.root / ".trellis").chmod(0o700)
            with mock.patch.dict(os.environ, batch.environment):
                original = batch.plan()
                original_path, original_apply = batch.apply(original, "original")
                successor = batch.plan(
                    deployment_mode="init-projects", successor_manifest=original_path,
                    successor_apply_receipt=original_apply,
                )
                manifest_path, apply_path = batch.apply(successor, "successor")
                (source_backup,) = (batch.vault / original["manifest_id"] / "originals").iterdir()
                self._assert_reserved_by_deploy_and_reconcile(
                    batch, manifest_path, apply_path, source_backup / "receipt.json",
                    mode="init-projects",
                )

    def test_pretty_bound_inputs_can_deploy_and_reconcile_without_reformatting(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                manifest_path, apply_path = batch.apply(batch.plan(deployment_mode=mode), "plan", pretty=True)
                apply_path.write_text(json.dumps(json.loads(apply_path.read_bytes()), indent=2) + "\n", encoding="utf-8")
                raw_inputs = {path: path.read_bytes() for path in (manifest_path, apply_path)}
                missing = batch.evidence / "deployment.json"
                deployed, code = execute_migration_deployment(
                    batch.load(manifest_path, apply_path, missing, mode=mode)
                )
                self.assertEqual(code, 0, deployed)
                missing.unlink()
                output = batch.evidence / "reconciled.json"
                observed = reconcile_deployment(manifest_path, apply_path, missing, output, confirmed=True)
                hashes = observed["evidence"]["payload"]["reconciliation"]
                for path, key in ((manifest_path, "manifest_ref"), (apply_path, "apply_receipt_ref")):
                    self.assertEqual(path.read_bytes(), raw_inputs[path])
                    self.assertEqual(hashes[key]["state"]["checksum"], hashlib.sha256(raw_inputs[path]).hexdigest())
                verified, code = verify_migration(manifest_path, apply_path, output)
                self.assertEqual(code, 0, verified)

                manifest_path.write_bytes(raw_inputs[manifest_path] + b"\n")
                with self.assertRaises(ContractError) as drifted:
                    verify_migration(manifest_path, apply_path, output)
                self.assertEqual(drifted.exception.code, "binding-violation")

    def _assert_smoke_preflight_refusal(self, base, python, expected_error):
        for mode in ("init", "init-projects"):
            with self.subTest(mode=mode):
                scope = base / mode
                scope.mkdir()
                batch = _Batch(scope)
                output = batch.evidence / "deployment.json"
                with mock.patch.dict(os.environ, batch.environment):
                    manifest_path, apply_path = batch.apply(batch.plan(deployment_mode=mode), "plan")
                    context = batch.load(manifest_path, apply_path, output, mode=mode)
                    before = snapshot(scope)
                    with (
                        mock.patch.object(sys, "executable", str(python)),
                        self.assertRaises(ContractError) as refusal,
                    ):
                        if mode == "init":
                            execute_migration_deployment(context)
                        else:
                            reconcile_deployment(
                                manifest_path, apply_path, batch.evidence / "missing.json",
                                output, confirmed=True,
                            )
                self.assertEqual(refusal.exception.code, expected_error)
                self.assertEqual(snapshot(scope), before)

    def test_isolated_dependencies_are_required_before_deploy_or_reconcile_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            isolated = base / "without-dependencies"
            venv.EnvBuilder().create(isolated)
            python = isolated / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            self._assert_smoke_preflight_refusal(base, python, "isolated-dependencies-unavailable")

    def test_isolated_dependency_version_drift_precedes_deploy_and_reconcile_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            isolated = base / "different-dependencies"
            venv.EnvBuilder().create(isolated)
            python = isolated / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            library = Path(subprocess.check_output(
                [str(python), "-I", "-B", "-X", "utf8", "-c",
                 "import sysconfig; print(sysconfig.get_path('purelib'))"],
                cwd=base, encoding="utf-8",
            ).strip())
            # Keep imports available, but let the isolated interpreter observe
            # one different installed distribution version.
            site_paths = [path for path in sys.path if Path(path).name in {"site-packages", "dist-packages"}]
            (library / "fixture.pth").write_text("\n".join(site_paths) + "\n", encoding="utf-8")
            metadata = library / "tomlkit-999.0.dist-info"
            metadata.mkdir()
            (metadata / "METADATA").write_bytes(b"Metadata-Version: 2.1\nName: tomlkit\nVersion: 999.0\n")
            self._assert_smoke_preflight_refusal(base, python, "version-conflict")

    def test_current_runtime_fingerprint_binds_smoke_and_observer_inputs(self):
        from sbtd_migration import (
            _CURRENT_RUNTIME_FILES,
            _HISTORICAL_RUNTIME_FILES,
            _PACKAGE,
            _runtime_versions_at,
        )

        self.assertIn("scripts/sbtd_skill_layout.py", _CURRENT_RUNTIME_FILES)
        self.assertNotIn("scripts/sbtd_skill_layout.py", _HISTORICAL_RUNTIME_FILES)
        self.assertIn("scripts/sbtd_graft_deployment.py", _HISTORICAL_RUNTIME_FILES)

        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory).resolve() / "package"
            shutil.copytree(_PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
            original = _runtime_versions_at(package, cleanup_upgrade=True)
            for relative in (
                "templates/project/.gitignore",
                "scripts/sbtd_language_tooling.py",
                "scripts/sbtd_upgrade_hosts.py",
                "scripts/sbtd_skill_layout.py",
            ):
                with self.subTest(relative=relative):
                    source = package / relative
                    source.write_bytes(source.read_bytes() + b"\n# isolated fixture change\n")
                    observed = _runtime_versions_at(package, cleanup_upgrade=True)
                    self.assertNotEqual(observed, original)
                    original = observed

    def test_full_init_seals_missing_project_rules_and_all_local_ignore_protection(self):
        from onboard import PROJECT_AGENTS_TEMPLATE

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            batch.agents.unlink()
            other = legacy_project(base, "second-project")
            roots = [batch.root, other]
            for root in roots:
                (root / ".trellis/.developer").unlink()
            original_ignore = {root: (root / ".gitignore").read_bytes() for root in roots}
            other_agents = (other / "AGENTS.md").read_bytes()
            with mock.patch.dict(os.environ, batch.environment):
                before_plan = snapshot(base)
                manifest = plan_migration(
                    roots, batch.vault, "fixture", None,
                    deployment_mode="init", tool_versions=runtime_versions(),
                )
                self.assertEqual(snapshot(base), before_plan)
                projects = {row["root"]: row for row in manifest["payload"]["projects"]}
                for root in roots:
                    operations = projects[str(root)]["private_operations"]
                    self.assertEqual(
                        [op["selector"] for op in operations if op["owner_kind"] == "gitignore"],
                        ["local-ignore"],
                    )
                    self.assertEqual(
                        [op["selector"] for op in operations if op["phase"] == "deploy"],
                        ["project-rules"] if root == batch.root else [],
                    )

                operations = projects[str(other)]["private_operations"]
                projects[str(other)]["private_operations"] = [
                    op for op in operations if op["selector"] != "local-ignore"
                ]
                forged_path = batch.evidence / "missing-protection.json"
                save_document(forged_path, seal_document("manifest", manifest["payload"]), private_root=batch.evidence)
                before_apply = snapshot(base)
                with self.assertRaises(ContractError) as refused:
                    apply_migration(forged_path, confirmed=True, no_routing_approvals=True)
                self.assertEqual(refused.exception.code, "semantic-violation")
                self.assertEqual(snapshot(base), before_apply)
                projects[str(other)]["private_operations"] = operations

                manifest_path, apply_path = batch.apply(manifest, "plan")
                self.assertFalse(batch.agents.exists())
                for root in roots:
                    current = (root / ".gitignore").read_bytes()
                    self.assertTrue(current.startswith(original_ignore[root]))
                    self.assertLessEqual({b"/docs/handoffs", b"/graft", b"/.graft", b"/.sbtd"}, set(current.splitlines()))
                output = batch.evidence / "deployment.json"
                context = load_deployment_context(
                    manifest_path, apply_path, output, previous_path=None, mode="init",
                    roots=roots, hooks_authorized=False,
                )
                deployed, code = execute_migration_deployment(context)
                self.assertEqual(code, 0, deployed)
                self.assertEqual(batch.agents.read_bytes(), PROJECT_AGENTS_TEMPLATE.read_bytes())
                self.assertEqual((other / "AGENTS.md").read_bytes(), other_agents)

    def test_marker_only_agents_loads_template_without_overwriting_user_rules(self):
        from onboard import PROJECT_AGENTS_TEMPLATE
        from tests.test_sbtd_migration_plan import _sign_existing_approval
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        block = b"<!-- TRELLIS:START -->\nlegacy routing\n<!-- TRELLIS:END -->"
        for successor in (False, True):
            with self.subTest(successor=successor), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                batch = _Batch(base)
                retained_project = legacy_project(base, "preserved")
                projects = [batch.root, retained_project]
                originals = {batch.root: block + b"\n", retained_project: b"User rules.\n" + block + b"\n"}
                for root, data in originals.items():
                    (root / "AGENTS.md").write_bytes(data)
                    hashes_path = root / ".trellis/.template-hashes.json"
                    hashes = json.loads(hashes_path.read_bytes())
                    hashes["hashes"]["AGENTS.md"] = hashlib.sha256(data).hexdigest()
                    hashes_path.write_bytes(canonical_json_bytes(hashes))
                    # A successor must inherit the existing protection rather than adding apply work.
                    ignore = root / ".gitignore"
                    ignore.write_bytes(ignore.read_bytes() + (SCRIPTS.parent / "assets/migration-local-ignore.txt").read_bytes())
                signer = Ed25519PrivateKey.generate()
                approval = batch.vault / "routing.json"
                approval.write_bytes(canonical_json_bytes({"schema_version": 1, "items": []}))
                _sign_existing_approval(approval, signer)
                mode = "init-projects"

                def plan(**options):
                    return plan_migration(projects, batch.vault, "fixture", None,
                                          tool_versions=runtime_versions(), **options)

                def apply(manifest, name, **authority):
                    path = batch.evidence / f"{name}.json"
                    save_document(path, manifest, private_root=batch.evidence)
                    result, code = apply_migration(path, confirmed=True, **authority)
                    self.assertEqual((code, result["status"]), (0, "applied"), result)
                    receipt = result["migration"]["apply_receipt"]
                    return path, batch.evidence / f"apply-{receipt['apply_id']}.json"

                with (
                    mock.patch.dict(os.environ, batch.environment),
                    mock.patch("sbtd_migration_plan._routing_approval_public_key", return_value=signer.public_key()),
                ):
                    if successor:
                        applied_manifest, applied_receipt = apply(
                            plan(routing_approvals=approval), "predecessor", routing_approvals=approval,
                        )
                        manifest = plan(deployment_mode=mode, successor_manifest=applied_manifest,
                                        successor_apply_receipt=applied_receipt)
                        manifest_path, apply_path = apply(manifest, "successor", no_routing_approvals=True)
                    else:
                        manifest = plan(deployment_mode=mode, routing_approvals=approval)
                        manifest_path, apply_path = apply(manifest, "original", routing_approvals=approval)
                        applied_receipt = apply_path
                    planned = {row["root"]: row["private_operations"] for row in manifest["payload"]["projects"]}
                    install, = (op for op in planned[str(batch.root)] if op["phase"] == "deploy")
                    self.assertEqual(install["selector"], "project-rules")
                    self.assertEqual(install["before_requirement"], {
                        "kind": "phase-after", "phase": "apply", "resource_id": install["resource_id"],
                    })
                    self.assertFalse(any(op["phase"] == "deploy" for op in planned[str(retained_project)]))
                    self.assertEqual(batch.agents.read_bytes(), b"\n")
                    self.assertEqual((retained_project / "AGENTS.md").read_bytes(), b"User rules.\n\n")

                    output = batch.evidence / "deployment.json"
                    context = load_deployment_context(
                        manifest_path, apply_path, output, previous_path=None, mode=mode,
                        roots=projects, hooks_authorized=False,
                    )
                    retained = _result_index(load_document(applied_receipt.read_bytes(), "apply_receipt"))
                    backup = Path(retained[install["resource_id"]]["backup_ref"]["path"])
                    self.assertEqual(backup.read_bytes(), originals[batch.root])
                    backup.write_bytes(b"Edited retained marker proof.\n")
                    before = snapshot(base)
                    with self.assertRaises(ContractError):
                        execute_migration_deployment(context)
                    self.assertEqual(snapshot(base), before)
                    backup.write_bytes(originals[batch.root])
                    batch.agents.write_bytes(b"User edit after marker removal.\n")
                    before = snapshot(base)
                    with self.assertRaises(ContractError):
                        execute_migration_deployment(context)
                    self.assertEqual(snapshot(base), before)
                    batch.agents.write_bytes(b"\n")
                    deployed, code = execute_migration_deployment(context)
                    self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                    self.assertEqual(batch.agents.read_bytes(), PROJECT_AGENTS_TEMPLATE.read_bytes())
                    self.assertEqual((retained_project / "AGENTS.md").read_bytes(), b"User rules.\n\n")
                    verified, code = verify_migration(manifest_path, apply_path, output)
                    self.assertEqual((code, verified["status"]), (0, "verified"), verified)

    def test_migration_blocks_skill_writes_inside_retained_graph(self):
        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            graph = batch.root / "graft"
            graph.mkdir()
            (graph / "index.json").write_bytes(b'{"retained":true}\n')
            skills = graph / "skills"
            with mock.patch.dict(os.environ, batch.environment | {"AGENT_SKILLS_DIR": str(skills)}):
                before = snapshot(base)
                with self.assertRaises(ContractError) as planning:
                    batch.plan(deployment_mode="init")
                self.assertEqual(planning.exception.code, "scope-conflict")
                self.assertEqual(snapshot(base), before)

                output = batch.evidence / "deployment.json"
                # Recreate the earlier producer's unguarded plan and apply.
                with mock.patch("sbtd_deployment._require_deploy_targets_outside_history"):
                    manifest = batch.plan(deployment_mode="init")
                    path, applied = batch.apply(manifest, "plan")
                    context = batch.load(path, applied, output)
                before = snapshot(base)
                for action in (
                    lambda: batch.load(path, applied, output),
                    lambda: execute_migration_deployment(context),
                ):
                    with self.assertRaises(ContractError) as executing:
                        action()
                    self.assertEqual(executing.exception.code, "scope-conflict")
                    self.assertEqual(snapshot(base), before)
                    self.assertFalse(skills.exists())

    def test_global_rules_target_cannot_fall_inside_a_retained_graph(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            for retained in ("graft", ".graft"):
                with self.subTest(retained=retained):
                    codex = batch.root / retained / "codex-home"
                    codex.mkdir(parents=True)
                    with mock.patch.dict(os.environ, batch.environment | {"CODEX_HOME": str(codex)}):
                        before = snapshot(base)
                        with self.assertRaises(ContractError) as refused:
                            batch.plan(deployment_mode="init")
                        self.assertEqual(refused.exception.code, "scope-conflict")
                        self.assertEqual(snapshot(base), before)

    def test_project_only_seals_protection_for_retained_historical_data(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            (batch.root / ".trellis/.developer").unlink()
            graph = batch.root / "graft"
            graph.mkdir()
            (graph / "index.json").write_bytes(b"{}\n")
            state = batch.root / ".graft"
            state.write_bytes(b"retained state\n")
            retained = {path: snapshot(path) for path in (graph, state)}
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode="init-projects")
                project, = manifest["payload"]["projects"]
                operations = project["private_operations"]
                protection, = [op for op in operations if op["selector"] == "local-ignore"]
                self.assertFalse(any(op["phase"] == "deploy" for op in operations))
                project["private_operations"] = [op for op in operations if op != protection]
                omitted = seal_document("manifest", manifest["payload"])
                omitted_path = batch.evidence / "omitted.json"
                save_document(omitted_path, omitted, private_root=batch.evidence)
                before = snapshot(batch.root)
                with self.assertRaises(ContractError) as refusal:
                    apply_migration(omitted_path, confirmed=True, no_routing_approvals=True)
                self.assertEqual(refusal.exception.code, "semantic-violation")
                self.assertEqual(snapshot(batch.root), before)

                project["private_operations"] = operations
                manifest_path, applied = batch.apply(manifest, "protected")
                ignore = (batch.root / ".gitignore").read_bytes().splitlines()
                self.assertLessEqual({b"/graft", b"/.graft"}, set(ignore))
                output = batch.evidence / "deployment.json"
                deployed, code = execute_migration_deployment(
                    batch.load(manifest_path, applied, output, mode="init-projects")
                )
                self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                self.assertEqual(deployed["operationResults"], [])
            self.assertEqual({path: snapshot(path) for path in retained}, retained)

    def test_project_only_refuses_nonregular_rules_before_plan_apply_and_deploy(self):
        for kind, diagnostic in (("directory", "target-conflict"), ("symlink", "unsafe-path")):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                batch = _Batch(base)
                external = base / "foreign-rules.md"
                external.write_bytes(batch.foreign)

                def replace_rules():
                    batch.agents.unlink()
                    if kind == "directory":
                        batch.agents.mkdir()
                    else:
                        try:
                            batch.agents.symlink_to(external)
                        except OSError:
                            self.skipTest("symlinks unavailable")

                mode = "init-projects"
                with mock.patch.dict(os.environ, batch.environment):
                    manifest = batch.plan(deployment_mode=mode)
                    planned = batch.evidence / "planned.json"
                    save_document(planned, manifest, private_root=batch.evidence)
                    replace_rules()
                    scopes = (batch.evidence, batch.vault, batch.home, batch.root / ".gitignore")
                    before = [snapshot(path) for path in scopes]
                    with self.assertRaises(ContractError) as plan:
                        batch.plan(deployment_mode=mode)
                    self.assertEqual(plan.exception.code, diagnostic)
                    with self.assertRaises(ContractError) as apply:
                        apply_migration(planned, confirmed=True, no_routing_approvals=True)
                    self.assertEqual(apply.exception.code, diagnostic)
                    self.assertEqual([snapshot(path) for path in scopes], before)
                    self.assertFalse((batch.root / ".sbtd").exists())

                    if kind == "directory":
                        batch.agents.rmdir()
                    else:
                        batch.agents.unlink()
                    batch.agents.write_bytes(batch.foreign)
                    manifest_path, apply_path = batch.apply(manifest, "applied")
                    output = batch.evidence / "deployment.json"
                    context = batch.load(manifest_path, apply_path, output, mode=mode)
                    replace_rules()
                    before = [snapshot(path) for path in scopes]
                    with self.assertRaises(ContractError) as deploy:
                        execute_migration_deployment(context)
                    self.assertEqual(deploy.exception.code, diagnostic)
                    self.assertEqual([snapshot(path) for path in scopes], before)
                    self.assertEqual(external.read_bytes(), batch.foreign)

    def test_project_only_deployment_installs_template_only_at_absent_agents(self):
        from onboard import PROJECT_AGENTS_TEMPLATE

        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            batch.agents.unlink()
            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode=mode)
                (declared,) = [
                    op for op in manifest["payload"]["projects"][0]["private_operations"]
                    if op["phase"] == "deploy"
                ]
                self.assertEqual(declared["target"], str(batch.agents))
                self.assertEqual(declared["before_requirement"]["state"], {"type": "absent", "checksum": None})
                manifest_path, apply_path = batch.apply(manifest, "plan")
                self.assertFalse(batch.agents.exists())
                output = batch.evidence / "deployment.json"
                batch.agents.write_bytes(batch.foreign)
                with self.assertRaises(ContractError) as drifted:
                    batch.load(manifest_path, apply_path, output, mode=mode)
                self.assertEqual(drifted.exception.code, "state-conflict")
                self.assertEqual(batch.agents.read_bytes(), batch.foreign)
                self.assertFalse(output.exists())
                batch.agents.unlink()

                home_before = snapshot(batch.home)
                deployed, code = execute_migration_deployment(
                    batch.load(manifest_path, apply_path, output, mode=mode)
                )
                self.assertEqual(code, 0, deployed)
                self.assertEqual(batch.agents.read_bytes(), PROJECT_AGENTS_TEMPLATE.read_bytes())
                self.assertEqual(snapshot(batch.home), home_before)
                verified, code = verify_migration(manifest_path, apply_path, output)
                self.assertEqual(code, 0, verified)

    def test_initial_project_only_zero_write_deployment_smokes_and_verifies(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode="init-projects")
                self.assertEqual(manifest["payload"]["deployment"], {
                    "mode": "init-projects", "platform": "codex", "inputs": [],
                })
                manifest_path, apply_path = batch.apply(manifest, "original")
                before = {path: snapshot(path) for path in (batch.root, batch.home, batch.vault)}
                output = batch.evidence / "deployment.json"
                argv = [
                    str(SCRIPTS / "onboard.py"), "init-projects", "--yes", "--json",
                    "--projects-root", str(batch.root),
                    "--migration-manifest", str(manifest_path),
                    "--migration-apply-receipt", str(apply_path),
                    "--deployment-evidence-out", str(output),
                ]
                with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as stdout:
                    code = onboard_main()
                deployed = json.loads(stdout.getvalue())
                self.assertEqual(code, 0, deployed)
                self.assertEqual(deployed["operationResults"], [])
                verified, code = verify_migration(manifest_path, apply_path, output)
                self.assertEqual(code, 0, verified)
                self.assertEqual({path: snapshot(path) for path in before}, before)

    def test_deploy_refuses_a_missing_apply_original_before_any_write(self):
        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode="init")
                manifest_path, apply_path = batch.apply(manifest, "plan")
                output = batch.evidence / "deployment.json"
                context = batch.load(manifest_path, apply_path, output)
                operation = next(
                    op for op in manifest["payload"]["projects"][0]["private_operations"]
                    if op["owner_kind"] == "gitignore"
                )
                applied = _result_index(context.applied)[operation["resource_id"]]
                original = Path(applied["backup_ref"]["path"])
                retained = original.read_bytes()
                original.unlink()
                before = snapshot(base)
                for attempt in (
                    lambda: batch.load(manifest_path, apply_path, output),
                    lambda: execute_migration_deployment(context),
                ):
                    with self.assertRaises(ContractError):
                        attempt()
                    self.assertEqual(snapshot(base), before)
                original.write_bytes(retained)
                result, code = execute_migration_deployment(context)
                self.assertEqual((code, result["status"]), (0, "succeeded"), result)

    def test_zero_write_deploy_rechecks_apply_created_identity_before_and_after_smoke(self):
        from sbtd_deployment_smoke import run_project_smoke

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            identity = batch.root / ".sbtd/developer"
            edited = b"name=another\n"
            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode=mode)
                manifest_path, apply_path = batch.apply(manifest, "plan")
                output = batch.evidence / "deployment.json"
                context = batch.load(manifest_path, apply_path, output, mode=mode)
                self.assertEqual(context.expected_before, {})
                original = identity.read_bytes()
                identity.write_bytes(edited)
                before = snapshot(base)
                with self.assertRaises(ContractError) as drift:
                    execute_migration_deployment(context)
                self.assertEqual(drift.exception.code, "state-conflict")
                self.assertEqual(snapshot(base), before)
                identity.write_bytes(original)

                def drift_after_smoke(*args, **kwargs):
                    refs = run_project_smoke(*args, **kwargs)
                    identity.write_bytes(edited)
                    return refs

                with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=drift_after_smoke):
                    rejected, code = execute_migration_deployment(context)
                self.assertEqual((code, rejected["status"]), (5, "failed"), rejected)
                self.assertIsNone(rejected["deploymentEvidence"])
                self.assertEqual(rejected["operationResults"], [])
                self.assertEqual(identity.read_bytes(), edited)
                self.assertFalse(output.exists())

    def test_full_deploy_refuses_missing_undeclared_rules_or_drifted_tree_before_writes(self):
        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode="init")
                self.assertFalse(any(
                    op["phase"] == "deploy" for op in manifest["payload"]["projects"][0]["private_operations"]
                ))
                self.assertTrue(manifest["payload"]["shared_operations"])
                manifest_path, apply_path = batch.apply(manifest, "plan")
                output = batch.evidence / "deployment.json"
                context = batch.load(manifest_path, apply_path, output)
                for target in (batch.agents, batch.root / ".trellis/workspace/dev01/journal-1.md"):
                    with self.subTest(target=target):
                        original = target.read_bytes()
                        target.unlink()
                        before = snapshot(base)
                        with self.assertRaises(ContractError):
                            execute_migration_deployment(context)
                        self.assertEqual(snapshot(base), before)
                        target.write_bytes(original)

    def test_deploy_rejects_home_project_in_confirmed_batch_before_writes(self):
        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            roots = [batch.root, legacy_project(base, "second")]
            output = batch.evidence / "deployment.json"
            with mock.patch.dict(os.environ, batch.environment):
                manifest = plan_migration(
                    roots, batch.vault, "fixture", None, tool_versions=runtime_versions(),
                    deployment_mode="init", deployment_platform="codex",
                )
                manifest_path, apply_path = batch.apply(manifest, "plan")

                def load():
                    return load_deployment_context(
                        manifest_path, apply_path, output, previous_path=None, mode="init",
                        roots=roots, hooks_authorized=False,
                    )

                context = load()
                before = snapshot(base)
                with mock.patch.dict(os.environ, HOME=str(roots[1]), USERPROFILE=str(roots[1])):
                    for attempt in (load, lambda: execute_migration_deployment(context)):
                        with self.subTest(phase=attempt.__name__), self.assertRaises(ContractError) as home:
                            attempt()
                        self.assertEqual(home.exception.code, "unsafe-path")
                        self.assertEqual(snapshot(base), before)

    def test_zero_write_deploy_refuses_unsigned_agents_disappearance_after_smoke(self):
        from sbtd_deployment_smoke import run_project_smoke

        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())

            def remove_after_smoke(*args, **kwargs):
                refs = run_project_smoke(*args, **kwargs)
                batch.agents.unlink()
                return refs

            with mock.patch.dict(os.environ, batch.environment):
                mode = "init-projects"
                manifest = batch.plan(deployment_mode=mode)
                project, = manifest["payload"]["projects"]
                self.assertIsNone(project.get("agents_no_touch"))
                self.assertFalse(any(op["phase"] == "deploy" for op in project["private_operations"]))
                manifest_path, apply_path = batch.apply(manifest, "plan")
                output = batch.evidence / "deployment.json"
                context = batch.load(manifest_path, apply_path, output, mode=mode)
                with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=remove_after_smoke):
                    deployed, code = execute_migration_deployment(context)
            self.assertEqual((code, deployed["status"]), (5, "failed"), deployed)
            self.assertEqual(deployed["operationResults"], [])
            self.assertIsNone(deployed["deploymentEvidence"])
            self.assertFalse(output.exists())
            self.assertFalse(batch.agents.exists())

    def test_project_only_deploy_and_reconcile_ignore_unselected_host_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                manifest_path, apply_path = batch.apply(batch.plan(deployment_mode=mode), "plan")
            unselected = base / "unselected"
            environment = {
                **batch.environment,
                "OMP_PROFILE": "../invalid-profile",
                "PI_CODING_AGENT_DIR": str(unselected / "omp"),
                "CODEX_HOME": str(unselected / "codex"),
                "AGENT_SKILLS_DIR": str(unselected / "skills"),
            }
            resolve = Path.resolve

            def resolve_selected(path, *args, **kwargs):
                self.assertFalse(path.is_relative_to(unselected), path)
                return resolve(path, *args, **kwargs)

            output = batch.evidence / "deployment.json"
            current = batch.evidence / "reconciled.json"
            argv = [
                str(SCRIPTS / "onboard.py"), mode, "--yes", "--json",
                "--projects-root", str(batch.root),
                "--migration-manifest", str(manifest_path),
                "--migration-apply-receipt", str(apply_path),
                "--deployment-evidence-out", str(output),
            ]
            before = {path: snapshot(path) for path in (batch.root, batch.home, batch.vault)}
            with (
                mock.patch.dict(os.environ, environment),
                mock.patch.object(Path, "resolve", new=resolve_selected),
                mock.patch.object(sys, "argv", argv),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(onboard_main(), 0, stdout.getvalue())
                self.assertEqual(json.loads(stdout.getvalue())["operationResults"], [])
                output.unlink()
                reconciled = reconcile_deployment(manifest_path, apply_path, output, current, confirmed=True)
            self.assertEqual(reconciled["evidence"]["payload"]["status"], "succeeded")
            self.assertFalse(output.exists())
            self.assertFalse(unselected.exists())
            self.assertEqual({path: snapshot(path) for path in before}, before)

    def test_zero_write_publication_rechecks_original_inputs_and_every_project_revision(self):
        from onboard import native_git_argv, project_git_environment
        from sbtd_deployment_smoke import run_project_smoke

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            sibling = legacy_project(base, "sibling")
            roots = [batch.root, sibling]
            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                def git(*args):
                    subprocess.run(
                        native_git_argv(batch.root, *args), env=project_git_environment(smoke=True),
                        check=True, capture_output=True,
                    )

                git("init", "--quiet", "-b", "main")
                git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "base")
                git("branch", "changed")
                manifest = plan_migration(
                    roots, batch.vault, "fixture", None,
                    tool_versions=runtime_versions(), deployment_mode=mode,
                )
                manifest_path, apply_path = batch.apply(manifest, "plan")
                raw = {path: path.read_bytes() for path in (manifest_path, apply_path)}
                for changed in (manifest_path, apply_path, None):
                    with self.subTest(changed=changed):
                        output = batch.evidence / "deployment.json"
                        context = load_deployment_context(
                            manifest_path, apply_path, output, previous_path=None,
                            mode=mode, roots=roots, hooks_authorized=False,
                        )
                        checked = []

                        def change_after_later_smoke(root, *args, **kwargs):
                            refs = run_project_smoke(root, *args, **kwargs)
                            checked.append(root)
                            if root == sibling:
                                if changed is None:
                                    git("symbolic-ref", "HEAD", "refs/heads/changed")
                                else:
                                    changed.write_bytes(raw[changed] + b"\n")
                            return refs

                        with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=change_after_later_smoke):
                            refused, code = execute_migration_deployment(context)
                        self.assertEqual(checked, roots)
                        self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                        self.assertEqual(refused["operationResults"], [])
                        self.assertIsNone(refused["deploymentEvidence"])
                        self.assertFalse(output.exists())
                        if changed is None:
                            git("symbolic-ref", "HEAD", "refs/heads/main")
                        else:
                            self.assertEqual(changed.read_bytes(), raw[changed] + b"\n")
                            changed.write_bytes(raw[changed])

    def test_deploy_rechecks_earlier_retained_tree_after_later_probe(self):
        from sbtd_deployment_smoke import run_project_smoke

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            sibling = legacy_project(base, "sibling")
            roots = [batch.root, sibling]
            journal = batch.root / ".trellis/workspace/dev01/journal-1.md"
            changed = b"Operator edit during the second project probe.\n"
            seen = []

            def edit_during_second_probe(root, *args, **kwargs):
                if root == sibling:
                    journal.write_bytes(changed)
                refs = run_project_smoke(root, *args, **kwargs)
                seen.append(root)
                return refs

            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                manifest = plan_migration(
                    roots, batch.vault, "fixture", None,
                    tool_versions=runtime_versions(), deployment_mode=mode,
                )
                manifest_path, apply_path = batch.apply(manifest, "plan")
                output = batch.evidence / "deployment.json"
                context = load_deployment_context(
                    manifest_path, apply_path, output, previous_path=None,
                    mode=mode, roots=roots, hooks_authorized=False,
                )
                before = {path: snapshot(path) for path in (batch.home, batch.vault, sibling)}
                with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=edit_during_second_probe):
                    deployed, code = execute_migration_deployment(context)
            self.assertEqual(seen, roots)
            self.assertEqual((code, deployed["status"]), (5, "failed"), deployed)
            self.assertIsNone(deployed["deploymentEvidence"])
            self.assertFalse(output.exists())
            self.assertEqual(journal.read_bytes(), changed)
            self.assertEqual({path: snapshot(path) for path in before}, before)

    def test_all_failed_smokes_keep_deployment_ledger_unless_inputs_changed(self):
        from onboard import PROJECT_AGENTS_TEMPLATE, SKILL_SOURCES

        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        skill_name = "sbtd-task"
        for change in ("retained-tree", "ignore", "missing-rules", "no-touch", "manifest", "apply"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                batch = _Batch(Path(directory).resolve())
                if change == "no-touch":
                    _align_existing_agents(batch.root, PROJECT_AGENTS_TEMPLATE.read_bytes())
                # Matching global rules are a no-write and keep no backup.
                # An existing canonical skill directory is still replaced behind one.
                skill = batch.home / ".agent" / "skills" / skill_name
                skill.parent.mkdir(parents=True, mode=0o700)
                shutil.copytree(SKILL_SOURCES[skill_name], skill)
                original = snapshot(skill)
                output = batch.evidence / "deployment.json"
                with mock.patch.dict(os.environ, batch.environment):
                    manifest = batch.plan(deployment_mode="init", deployment_platform="codex")
                    manifest_path, apply_path = batch.apply(manifest, "plan")
                    context = batch.load(manifest_path, apply_path, output)

                    def fail_smoke(root, *args, **kwargs):
                        if change == "missing-rules":
                            batch.agents.unlink()
                        elif change in {"manifest", "apply"}:
                            path = manifest_path if change == "manifest" else apply_path
                            path.write_bytes(path.read_bytes() + b"\n")
                        else:
                            path = {
                                "retained-tree": root / ".trellis/workspace/dev01/journal-1.md",
                                "ignore": root / ".gitignore", "no-touch": batch.agents,
                            }[change]
                            path.write_bytes(b"Operator edit.\n")
                        raise OSError("project smoke failed")

                    with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=fail_smoke):
                        deployed, code = execute_migration_deployment(context)
                self.assertEqual((code, deployed["status"]), (5, "failed"), deployed)
                targets = {op["resource_id"]: Path(op["target"]) for op in manifest["payload"]["shared_operations"]}
                self.assertTrue(any(
                    row["status"] == "succeeded" and row["before"] != row["after"]
                    and row["resource_id"] in targets and snapshot(targets[row["resource_id"]]) == row["after"]
                    for row in deployed["operationResults"]
                ))
                if change in {"manifest", "apply"}:
                    self.assertIsNone(deployed["deploymentEvidence"])
                    self.assertFalse(output.exists())
                    continue
                saved = load_document(output.read_bytes(), "deployment_evidence")
                self.assertEqual(deployed["deploymentEvidence"]["evidence"], saved)
                project, = saved["payload"]["projects"]
                self.assertEqual((project["status"], project["report_refs"]), ("failed", []))
                ledger = _result_index(saved)
                self.assertEqual(ledger, {row["resource_id"]: row for row in deployed["operationResults"]})
                operation, = [op for op in manifest["payload"]["shared_operations"] if op["target"] == str(skill)]
                row = ledger[operation["resource_id"]]
                self.assertEqual((row["before"], row["after"]), (original, snapshot(skill)))
                self.assertEqual(snapshot(Path(row["backup_ref"]["path"])), original)

    def test_partial_deployment_keeps_independent_success_without_waiving_shared_checks(self):
        from sbtd_deployment import run_completed_smokes
        from sbtd_deployment_smoke import run_project_smoke
        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        for shared_drift in (False, True):
            with self.subTest(shared_drift=shared_drift), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                batch = _Batch(base)
                sibling = legacy_project(base, "sibling")
                roots = [batch.root, sibling]
                journal = sibling / ".trellis/workspace/dev01/journal-1.md"
                developer = sibling / ".sbtd/developer"
                changed = b"Operator edit during deployment.\n"
                shared_rules = batch.codex / "AGENTS.md"
                output = batch.evidence / "deployment.json"

                def drift_failed_project(root, *args, **kwargs):
                    if root == sibling:
                        journal.write_bytes(changed)
                        developer.write_bytes(b"name=changed\n")
                    return run_project_smoke(root, *args, **kwargs)

                def drift_shared_after_smokes(*args, **kwargs):
                    observed = run_completed_smokes(*args, **kwargs)
                    if shared_drift:
                        shared_rules.write_bytes(changed)
                    return observed

                with mock.patch.dict(os.environ, batch.environment):
                    manifest = plan_migration(
                        roots, batch.vault, "fixture", None,
                        tool_versions=runtime_versions(), deployment_mode="init", deployment_platform="codex",
                    )
                    manifest_path, apply_path = batch.apply(manifest, "plan")
                    context = load_deployment_context(
                        manifest_path, apply_path, output, previous_path=None,
                        mode="init", roots=roots, hooks_authorized=False,
                    )
                    with (
                        mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=drift_failed_project),
                        mock.patch("sbtd_deployment.run_completed_smokes", side_effect=drift_shared_after_smokes),
                    ):
                        deployed, code = execute_migration_deployment(context)

                self.assertEqual((code, deployed["status"]), (5, "failed"), deployed)
                self.assertEqual(journal.read_bytes(), changed)
                self.assertEqual(developer.read_bytes(), b"name=changed\n")
                if shared_drift:
                    self.assertIsNone(deployed["deploymentEvidence"])
                    self.assertFalse(output.exists())
                    self.assertEqual(shared_rules.read_bytes(), changed)
                else:
                    saved = load_document(output.read_bytes(), "deployment_evidence")
                    self.assertEqual(saved, deployed["deploymentEvidence"]["evidence"])
                    projects = {row["root"]: row for row in saved["payload"]["projects"]}
                    accepted = projects[str(batch.root)]
                    self.assertEqual(accepted["status"], "succeeded")
                    self.assertEqual(projects[str(sibling)]["status"], "failed")
                    report, summary = accepted["report_refs"]
                    for reference in (report, summary):
                        self.assertEqual(snapshot(Path(reference["path"])), reference["state"])
                    rules, = [
                        op for op in manifest["payload"]["shared_operations"]
                        if op["phase"] == "deploy" and op["target"] == str(shared_rules)
                    ]
                    shared = _result_index(saved)[rules["resource_id"]]
                    self.assertIn(rules["operation_id"], accepted["shared_operation_ids"])
                    self.assertEqual((shared["status"], shared["after"]), ("succeeded", snapshot(shared_rules)))

    def test_partial_omp_receipt_checks_only_successful_projects_and_their_dependencies(self):
        from sbtd_deployment import run_completed_smokes
        from sbtd_deployment_smoke import run_project_smoke
        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        for changed, partial in (
            ("sibling", True), ("successful", True), ("inherited", True),
            ("workspace-anchor", True), ("sibling", False),
        ):
            with self.subTest(changed=changed, partial=partial), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                batch = _Batch(base)
                sibling = legacy_project(base, "sibling")
                roots = [batch.root, sibling]
                inherited = sibling / ".claude"
                batch.environment.update(
                    PI_CONFIG_FILES="", CLAUDE_CONFIG_DIR=str(inherited), XDG_DATA_HOME=str(base / "xdg-data"),
                )
                configs = {
                    "sibling": inherited / ".mcp.json",
                    "successful": batch.root / ".claude/.mcp.json",
                    "inherited": inherited / "mcp.json",
                }
                for config in configs.values():
                    config.parent.mkdir(parents=True, exist_ok=True)
                    config.write_bytes(b"{}\n")
                # Both projects depend on the absent plugin registry at this workspace anchor.
                workspace = base / ".omp"
                workspace.mkdir()
                output = batch.evidence / "deployment.json"

                def fail_sibling_smoke(root, *args, **kwargs):
                    if partial and root == sibling:
                        journal = root / ".trellis/workspace/dev01/journal-1.md"
                        journal.write_bytes(b"Fixture revision.\n")
                    return run_project_smoke(root, *args, **kwargs)

                def revise_after_smokes(*args, **kwargs):
                    reports, failed = run_completed_smokes(*args, **kwargs)
                    self.assertEqual(failed, {str(sibling)} if partial else set())
                    if changed == "workspace-anchor":
                        workspace.rmdir()
                    else:
                        configs[changed].write_bytes(b"{ }\n")
                    return reports, failed

                with mock.patch.dict(os.environ, batch.environment):
                    manifest = plan_migration(
                        roots, batch.vault, "fixture", None,
                        tool_versions=runtime_versions(), deployment_mode="init", deployment_platform="omp",
                    )
                    manifest_path, apply_path = batch.apply(manifest, "plan")
                    context = load_deployment_context(
                        manifest_path, apply_path, output, previous_path=None,
                        mode="init", roots=roots, hooks_authorized=False,
                    )
                    with (
                        mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=fail_sibling_smoke),
                        mock.patch("sbtd_deployment.run_completed_smokes", side_effect=revise_after_smokes),
                    ):
                        deployed, code = execute_migration_deployment(context)

                self.assertEqual((code, deployed["status"]), (5, "failed"), deployed)
                if partial and changed == "sibling":
                    self.assertIsNotNone(deployed["deploymentEvidence"])
                    saved = load_document(output.read_bytes(), "deployment_evidence")
                    self.assertEqual(saved, deployed["deploymentEvidence"]["evidence"])
                    accepted, failed = saved["payload"]["projects"]
                    self.assertEqual((accepted["root"], accepted["status"]), (str(batch.root), "succeeded"))
                    self.assertEqual((failed["root"], failed["status"]), (str(sibling), "failed"))
                    self.assertEqual(failed["report_refs"], [])
                    for reference in accepted["report_refs"]:
                        self.assertEqual(snapshot(Path(reference["path"])), reference["state"])
                else:
                    self.assertIsNone(deployed["deploymentEvidence"])
                    self.assertFalse(output.exists())

    def test_deployment_receipt_scopes_live_approved_candidate_checks_to_successes(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from sbtd_deployment import run_completed_smokes
        from sbtd_deployment_smoke import run_project_smoke
        from tests.test_sbtd_followup_batch import _focused_installation_templates
        from tests.test_sbtd_migration_plan import _sign_existing_approval

        _focused_installation_templates(self)
        pause = (SCRIPTS.parent / "assets" / "migration-paused-agents.txt").read_bytes()
        for successor, changed, partial in (
            (False, "sibling", True),
            (True, "sibling", True),
            (False, "successful", True),
            (True, "shared", True),
            (True, "predecessor", True),
            (False, "approval", True),
            (False, "sibling", False),
        ):
            with (
                self.subTest(successor=successor, changed=changed, partial=partial),
                tempfile.TemporaryDirectory() as directory,
            ):
                base = Path(directory).resolve()
                batch = _Batch(base)
                sibling = legacy_project(base, "sibling")
                roots = [batch.root, sibling]
                targets = {
                    "successful": ("demo-project", batch.agents),
                    "sibling": ("demo-project", sibling / "AGENTS.md"),
                }
                if successor:
                    shared = batch.codex / "AGENTS.md"
                    shared.write_bytes(b"# Synthetic shared routing\n")
                    targets["shared"] = ("codex-global", shared)
                approval = batch.vault / "routing-approvals.json"
                paths = {"approval": approval}
                items = []
                for label, (role, target) in targets.items():
                    candidate = paths[label] = batch.vault / f"{label}.md"
                    candidate.write_bytes(pause + b"\n" + f"# {label} fixture rules\n".encode())
                    items.append({
                        "role": role, "target_path": str(target), "before": snapshot(target),
                        "candidate_ref": {"path": str(candidate), "state": snapshot(candidate)},
                        "basis": "synthetic custodian approval",
                    })
                signer = Ed25519PrivateKey.generate()
                approval.write_bytes(canonical_json_bytes({"schema_version": 1, "items": items}))
                _sign_existing_approval(approval, signer)
                mode = "init" if successor else "init-projects"
                output = batch.evidence / "deployment.json"

                def fail_sibling_smoke(root, *args, **kwargs):
                    if partial and root == sibling:
                        (sibling / ".trellis/workspace/dev01/journal-1.md").write_bytes(b"Fixture revision.\n")
                    return run_project_smoke(root, *args, **kwargs)

                def revise_after_smokes(*args, **kwargs):
                    reports, failed = run_completed_smokes(*args, **kwargs)
                    self.assertEqual(failed, {str(sibling)} if partial else set())
                    self.assertEqual(set(reports), {str(batch.root)} if partial else set(map(str, roots)))
                    paths[changed].write_bytes(paths[changed].read_bytes() + b"\n")
                    return reports, failed

                with (
                    mock.patch.dict(os.environ, batch.environment),
                    mock.patch("sbtd_migration_plan._routing_approval_public_key", return_value=signer.public_key()),
                ):
                    versions = runtime_versions()
                    original = plan_migration(
                        roots, batch.vault, "fixture", None, routing_approvals=approval,
                        tool_versions=versions, deployment_mode=None if successor else mode,
                    )
                    manifest_path, apply_path = batch.apply(original, "original", routing_approvals=approval)
                    if successor:
                        paths["predecessor"] = apply_path
                        manifest = plan_migration(
                            roots, batch.vault, "fixture", None, tool_versions=versions,
                            deployment_mode=mode, successor_manifest=manifest_path, successor_apply_receipt=apply_path,
                        )
                        manifest_path, apply_path = batch.apply(manifest, "successor")
                    context = load_deployment_context(
                        manifest_path, apply_path, output, previous_path=None,
                        mode=mode, roots=roots, hooks_authorized=False,
                    )
                    with (
                        mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=fail_sibling_smoke),
                        mock.patch("sbtd_deployment.run_completed_smokes", side_effect=revise_after_smokes),
                    ):
                        result, code = execute_migration_deployment(context)

                self.assertEqual((code, result["status"]), (5, "failed"), result)
                if partial and changed == "sibling":
                    saved = load_document(output.read_bytes(), "deployment_evidence")
                    self.assertEqual(saved, result["deploymentEvidence"]["evidence"])
                    accepted, failed = saved["payload"]["projects"]
                    self.assertEqual((accepted["root"], accepted["status"]), (str(batch.root), "succeeded"))
                    self.assertEqual((failed["root"], failed["status"]), (str(sibling), "failed"))
                    self.assertEqual(failed["report_refs"], [])
                    report, summary = accepted["report_refs"]
                    for reference in (report, summary):
                        self.assertEqual(snapshot(Path(reference["path"])), reference["state"])
                    self.assertEqual(batch.agents.read_bytes(), b"# successful fixture rules\n")
                else:
                    self.assertIsNone(result["deploymentEvidence"])
                    self.assertFalse(output.exists())

    def _assert_reconcile_refuses_late_tree_drift(self, manifest_path, apply_path, missing, output, drift):
        from sbtd_migration import _require_reconciliation_provenance

        checks = 0

        def change_after_provenance(manifest, evidence, **kwargs):
            nonlocal checks
            refs = _require_reconciliation_provenance(manifest, evidence, **kwargs)
            reconciliation = None if evidence is None else evidence["payload"].get("reconciliation")
            if reconciliation is not None and reconciliation["missing_deployment_evidence"]["path"] == str(missing):
                checks += 1
                if checks == 2:
                    drift()
            return refs

        with (
            mock.patch(
                "sbtd_migration._require_reconciliation_provenance",
                side_effect=change_after_provenance,
            ),
            self.assertRaises(ContractError) as refused,
        ):
            reconcile_deployment(manifest_path, apply_path, missing, output, confirmed=True)
        self.assertEqual(checks, 2)
        self.assertEqual(refused.exception.code, "state-conflict")
        self.assertFalse(missing.exists())
        self.assertFalse(output.exists())

    def test_zero_write_reconcile_refreshes_retained_tree_after_final_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            journal = batch.root / ".trellis/workspace/dev01/journal-1.md"
            changed = b"Operator edit during publication.\n"
            with mock.patch.dict(os.environ, batch.environment):
                manifest = batch.plan(deployment_mode="init-projects")
                self.assertFalse(any(
                    op["phase"] == "deploy" for op in manifest["payload"]["projects"][0]["private_operations"]
                ))
                manifest_path, apply_path = batch.apply(manifest, "plan")
                self._assert_reconcile_refuses_late_tree_drift(
                    manifest_path, apply_path, batch.evidence / "missing.json",
                    batch.evidence / "reconciled.json", lambda: journal.write_bytes(changed),
                )
            self.assertEqual(journal.read_bytes(), changed)

    def test_no_touch_drift_after_smoke_blocks_deployment_publication(self):
        from onboard import PROJECT_AGENTS_TEMPLATE
        from sbtd_deployment_smoke import run_project_smoke

        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            template = PROJECT_AGENTS_TEMPLATE.read_bytes()
            _align_existing_agents(batch.root, template)
            drift = template + b"\nConcurrent operator edit.\n"

            def edit_after_smoke(*args, **kwargs):
                refs = run_project_smoke(*args, **kwargs)
                batch.agents.write_bytes(drift)
                return refs

            with mock.patch.dict(os.environ, batch.environment):
                mode = "init-projects"
                manifest = batch.plan(deployment_mode=mode)
                project = manifest["payload"]["projects"][0]
                self.assertIsNotNone(project.get("agents_no_touch"))
                manifest_path, apply_path = batch.apply(manifest, "plan")
                output = batch.evidence / "deployment.json"
                context = batch.load(manifest_path, apply_path, output, mode=mode)
                before = {path: snapshot(path) for path in (batch.home, batch.vault)}
                with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=edit_after_smoke):
                    result, code = execute_migration_deployment(context)
                    self.assertEqual((code, result["status"]), (5, "failed"), result)
            self.assertEqual(result["operationResults"], [])
            self.assertIsNone(result["deploymentEvidence"])
            self.assertFalse(output.exists())
            self.assertEqual(batch.agents.read_bytes(), drift)
            self.assertEqual({path: snapshot(path) for path in before}, before)

    def test_partial_receipt_checks_no_touch_dependencies_of_successes(self):
        from sbtd_deployment import run_completed_smokes, save_deployment_evidence

        for changed, aligned, partial in (
            ("sibling", {"sibling"}, True),
            ("template", {"sibling"}, True),
            ("project", {"project"}, True),
            ("template", {"project"}, True),
            ("template", {"project", "sibling"}, True),
            ("template", {"sibling"}, False),
        ):
            with (
                self.subTest(changed=changed, aligned=sorted(aligned), partial=partial),
                tempfile.TemporaryDirectory() as directory,
            ):
                base = Path(directory).resolve()
                batch = _Batch(base)
                sibling = legacy_project(base, "sibling")
                sibling_agents = sibling / "AGENTS.md"
                sibling_agents.write_bytes(batch.foreign)
                roots = [batch.root, sibling]
                original = b"# Synthetic project rules\n"
                changed_bytes = original + b"\nOperator edit.\n"
                # Keep this proof-only input outside the shared runtime fingerprint.
                template = base / "AGENTS.project.md"
                template.write_bytes(original)
                for root in roots:
                    if root.name in aligned:
                        _align_existing_agents(root, original)
                changed_path = {"sibling": sibling_agents, "project": batch.agents, "template": template}[changed]
                output = batch.evidence / "deployment.json"
                mode = "init-projects"
                with (
                    mock.patch.dict(os.environ, batch.environment),
                    mock.patch("sbtd_migration_plan._PROJECT_AGENTS_TEMPLATE", template),
                ):
                    manifest = plan_migration(
                        roots, batch.vault, "fixture", None,
                        tool_versions=runtime_versions(), deployment_mode=mode,
                    )
                    projects = manifest["payload"]["projects"]
                    self.assertEqual(
                        {Path(project["root"]).name for project in projects if project.get("agents_no_touch")}, aligned,
                    )
                    manifest_path, apply_path = batch.apply(manifest, "plan")
                    context = load_deployment_context(
                        manifest_path, apply_path, output, previous_path=None,
                        mode=mode, roots=roots, hooks_authorized=False,
                    )
                    if partial:
                        (sibling / ".trellis/workspace/dev01/journal-1.md").write_bytes(b"Fixture revision.\n")
                    reports, failed = run_completed_smokes(
                        projects, (), {}, evidence_dirs=context.smoke_dirs,
                        context_paths=context.context_paths, git=context.smoke_git,
                    )
                    self.assertEqual(failed, {str(sibling)} if partial else set())
                    self.assertEqual(set(reports), {str(root) for root in roots} - failed)
                    changed_path.write_bytes(changed_bytes)
                    if partial and aligned == {"sibling"}:
                        result = save_deployment_evidence(context, {}, reports, failed_smokes=failed)
                        saved = load_document(output.read_bytes(), "deployment_evidence")
                        self.assertEqual(saved, result["evidence"])
                        self.assertEqual(saved["payload"]["status"], "failed")
                        accepted, refused = saved["payload"]["projects"]
                        self.assertEqual((accepted["root"], accepted["status"]), (str(batch.root), "succeeded"))
                        self.assertEqual((refused["root"], refused["status"]), (str(sibling), "failed"))
                        self.assertEqual(refused["report_refs"], [])
                        report, summary = accepted["report_refs"]
                        for reference in (report, summary):
                            self.assertEqual(snapshot(Path(reference["path"])), reference["state"])
                    else:
                        with self.assertRaises(ContractError) as error:
                            save_deployment_evidence(context, {}, reports, failed_smokes=failed)
                        self.assertEqual(error.exception.code, "state-conflict")
                        self.assertFalse(output.exists())
                self.assertEqual(changed_path.read_bytes(), changed_bytes)

    def test_partial_receipt_rechecks_no_touch_template_inside_shared_source(self):
        from sbtd_deployment import run_completed_smokes, save_deployment_evidence

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            sibling = legacy_project(base, "sibling")
            roots = [batch.root, sibling]
            package = base / "fixture-skill"
            template = package / "templates/agents/AGENTS.project.md"
            template.parent.mkdir(parents=True)
            original = b"# Synthetic project rules\n"
            template.write_bytes(original)
            _align_existing_agents(sibling, original)
            output = batch.evidence / "deployment.json"

            with (
                mock.patch.dict(os.environ, batch.environment),
                mock.patch("sbtd_migration_plan._PROJECT_AGENTS_TEMPLATE", template),
                mock.patch("onboard.SKILL_SOURCES", {"sbtd-workflow-onboard": package}),
            ):
                manifest = plan_migration(
                    roots, batch.vault, "fixture", None,
                    tool_versions=runtime_versions(), deployment_mode="init", deployment_platform="codex",
                )
                projects = manifest["payload"]["projects"]
                self.assertIsNone(projects[0].get("agents_no_touch"))
                self.assertEqual(projects[1]["agents_no_touch"]["template"]["path"], str(template))
                manifest_path, apply_path = batch.apply(manifest, "plan")
                context = load_deployment_context(
                    manifest_path, apply_path, output, previous_path=None,
                    mode="init", roots=roots, hooks_authorized=False,
                )
                # Supply observed fixture states; do not run installation writes.
                operations = manifest["payload"]["shared_operations"]
                shared_skill, = (op for op in operations if op["change"]["kind"] == "copy-directory")
                self.assertEqual(shared_skill["change"]["source_ref"]["path"], str(package))
                results = {}
                for operation in operations:
                    target = Path(operation["target"])
                    self.assertTrue(target.is_relative_to(batch.home))
                    before = snapshot(target)
                    source = Path(operation["change"]["source_ref"]["path"])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if source == package:
                        shutil.copytree(source, target)
                    else:
                        shutil.copyfile(source, target)
                    results[operation["resource_id"]] = {
                        "phase": "deploy", "resource_id": operation["resource_id"],
                        "operation_ids": [operation["operation_id"]], "dependent_projects": operation["dependent_projects"],
                        "status": "succeeded", "backup_ref": None, "error": None,
                        "before": before, "after": snapshot(target),
                    }
                (sibling / ".trellis/workspace/dev01/journal-1.md").write_bytes(b"Fixture revision.\n")
                reports, failed = run_completed_smokes(
                    projects, operations, results, evidence_dirs=context.smoke_dirs,
                    context_paths=context.context_paths, git=context.smoke_git,
                )
                self.assertEqual(failed, {str(sibling)})
                self.assertEqual(set(reports), {str(batch.root)})
                template.write_bytes(b"# Different synthetic project rules\n")
                with self.assertRaises(ContractError) as error:
                    save_deployment_evidence(context, results, reports, failed_smokes=failed)
                self.assertEqual(error.exception.code, "state-conflict")
                self.assertFalse(output.exists())
                template.write_bytes(original)
                save_deployment_evidence(context, results, reports, failed_smokes=failed)

            saved = load_document(output.read_bytes(), "deployment_evidence")
            self.assertEqual(
                [(row["root"], row["status"]) for row in saved["payload"]["projects"]],
                [(str(batch.root), "succeeded"), (str(sibling), "failed")],
            )

    def test_full_successor_rechecks_ignore_protection_after_smoke(self):
        from sbtd_deployment_smoke import run_project_smoke
        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            ignore = batch.root / ".gitignore"

            def lose_line_after_smoke(*args, **kwargs):
                refs = run_project_smoke(*args, **kwargs)
                ignore.write_bytes(ignore.read_bytes().replace(b"/graft", b"# withdrawn"))
                return refs

            with mock.patch.dict(os.environ, batch.environment):
                original_path, original_apply = batch.apply(batch.plan(), "original")
                successor = batch.plan(
                    deployment_mode="init", successor_manifest=original_path,
                    successor_apply_receipt=original_apply,
                )
                manifest_path, applied = batch.apply(successor, "successor")
                output = batch.evidence / "deployment.json"
                context = batch.load(manifest_path, applied, output)
                self.assertIn(b"/graft", ignore.read_bytes().splitlines())
                with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=lose_line_after_smoke):
                    result, code = execute_migration_deployment(context)
            self.assertEqual((code, result["status"]), (5, "failed"), result)
            self.assertIn(b"# withdrawn", ignore.read_bytes())
            self.assertFalse(output.exists())
            self.assertIsNone(result["deploymentEvidence"])
            self.assertTrue(any(row["status"] == "succeeded" for row in result["operationResults"]))

    def test_full_and_successor_refresh_predecessors_after_staging(self):
        from sbtd_migration_files import _stage_copy, _stage_tree
        from tests.test_sbtd_followup_batch import _focused_installation_templates

        _focused_installation_templates(self)
        for successor in (False, True):
            with self.subTest(successor=successor), tempfile.TemporaryDirectory() as directory:
                batch = _Batch(Path(directory).resolve())
                batch.agents.unlink()
                with mock.patch.dict(os.environ, batch.environment):
                    if successor:
                        origin, predecessor = batch.apply(batch.plan(), "origin")
                        manifest = batch.plan(
                            deployment_mode="init", successor_manifest=origin, successor_apply_receipt=predecessor,
                        )
                        operation = next(
                            op for op in manifest["payload"]["shared_operations"]
                            if op["change"]["kind"] == "copy-directory"
                        )
                        seam, stage = "_stage_tree", _stage_tree
                    else:
                        manifest = batch.plan(deployment_mode="init")
                        predecessor = batch.root / ".trellis/workspace/dev01/journal-1.md"
                        operation, = (op for op in manifest["payload"]["projects"][0]["private_operations"]
                                      if op["phase"] == "deploy")
                        seam, stage = "_stage_copy", _stage_copy
                    manifest_path, apply_path = batch.apply(manifest, "deploy-plan")
                    output = batch.evidence / "deployment.json"
                    context = batch.load(manifest_path, apply_path, output)
                    target = Path(operation["target"])
                    source_path = Path(operation["change"]["source_ref"]["path"])
                    changed = predecessor.read_bytes() + b"\n"
                    self.assertFalse(target.exists())

                    def drift_after_stage(
                        source, *args, stage=stage, target_parent=target.parent, source_path=source_path,
                        predecessor=predecessor, changed=changed,
                    ):
                        staged = stage(source, *args)
                        if args[-1] == target_parent and (
                            source == source_path
                            or source.parent.name.startswith(".sbtd-skill-projection-")
                        ):
                            predecessor.write_bytes(changed)
                        return staged

                    with mock.patch(f"sbtd_migration_files.{seam}", side_effect=drift_after_stage):
                        refused, code = execute_migration_deployment(context)
                self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                self.assertEqual(predecessor.read_bytes(), changed)
                self.assertFalse(target.exists())
                self.assertFalse(output.exists())

    def test_zero_apply_predecessor_can_plan_and_deploy_project_successor(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            (batch.root / ".trellis/.developer").unlink()
            host = batch.root / ".codex"
            (host / "agents/trellis-implement.toml").unlink()
            (host / "agents").rmdir()
            host.rmdir()
            (batch.root / ".trellis/.template-hashes.json").write_bytes(b'{"__version":2,"hashes":{}}')
            with mock.patch.dict(os.environ, batch.environment):
                original = batch.plan()
                original_path, original_apply = batch.apply(original, "original")
                self.assertEqual(
                    _result_index(load_document(original_apply.read_bytes(), "apply_receipt")), {},
                )
                successor = batch.plan(
                    deployment_mode="init-projects", successor_manifest=original_path,
                    successor_apply_receipt=original_apply,
                )
                self.assertEqual(successor["payload"]["successor"]["apply_results"], [])
                manifest_path, apply_path = batch.apply(successor, "successor")
                output = batch.evidence / "deployment.json"
                deployed, code = execute_migration_deployment(
                    batch.load(manifest_path, apply_path, output, mode="init-projects")
                )
                self.assertEqual(code, 0, deployed)
                self.assertEqual(deployed["operationResults"], [])
                verified, code = verify_migration(manifest_path, apply_path, output)
                self.assertEqual(code, 0, verified)

    def test_project_rules_successor_requires_live_ignore_protection(self):
        from sbtd_deployment_smoke import run_project_smoke

        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            batch.agents.unlink()
            (batch.root / ".trellis/.developer").unlink()
            ignore = batch.root / ".gitignore"
            incomplete = ignore.read_bytes()
            protected = incomplete + (SCRIPTS.parent / "assets/migration-local-ignore.txt").read_bytes()
            mode = "init-projects"
            with mock.patch.dict(os.environ, batch.environment):
                original_path, original_apply = batch.apply(batch.plan(), "original")

                def plan_successor():
                    return batch.plan(
                        deployment_mode=mode, successor_manifest=original_path,
                        successor_apply_receipt=original_apply,
                    )

                with self.assertRaises(ContractError) as planning:
                    plan_successor()
                self.assertEqual(planning.exception.code, "successor-conflict")
                ignore.write_bytes(protected)
                successor = plan_successor()
                project, = successor["payload"]["projects"]
                self.assertEqual([op["selector"] for op in project["private_operations"] if op["phase"] == "deploy"],
                                 ["project-rules"])
                manifest_path, apply_path = batch.apply(successor, "successor")
                output = batch.evidence / "deployment.json"
                context = batch.load(manifest_path, apply_path, output, mode=mode)
                ignore.write_bytes(incomplete)
                for attempt in (
                    lambda: batch.load(manifest_path, apply_path, output, mode=mode),
                    lambda: execute_migration_deployment(context),
                ):
                    with self.assertRaises(ContractError) as drift:
                        attempt()
                    self.assertEqual(drift.exception.code, "successor-conflict")
                    self.assertFalse(batch.agents.exists())
                    self.assertFalse(output.exists())
                ignore.write_bytes(protected)

                def lose_protection(*args, **kwargs):
                    refs = run_project_smoke(*args, **kwargs)
                    ignore.write_bytes(incomplete)
                    return refs

                with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=lose_protection):
                    refused, code = execute_migration_deployment(context)
                self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                self.assertIsNone(refused["deploymentEvidence"])
                self.assertFalse(output.exists())
                self.assertTrue(batch.agents.is_file())
                self.assertEqual(ignore.read_bytes(), incomplete)

    def test_unsigned_zero_write_successor_smokes_verifies_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(Path(directory).resolve())
            with mock.patch.dict(os.environ, batch.environment):
                original_path, original_apply = batch.apply(batch.plan(), "original")
                successor = batch.plan(
                    deployment_mode="init-projects", successor_manifest=original_path,
                    successor_apply_receipt=original_apply,
                )
                project = successor["payload"]["projects"][0]
                self.assertIsNone(project.get("agents_no_touch"))
                self.assertEqual([op["phase"] for op in project["private_operations"]], ["cleanup"])
                self.assertEqual(successor["payload"]["deployment"], {
                    "mode": "init-projects", "platform": "codex", "inputs": [],
                })
                manifest_path, apply_path = batch.apply(successor, "successor")
                source = project["sources"][0]
                before = snapshot(batch.root)
                home_before = snapshot(batch.home)
                vault_before = snapshot(batch.vault)
                output = batch.evidence / "deployment.json"

                deployed, code = execute_migration_deployment(
                    batch.load(manifest_path, apply_path, output, mode="init-projects")
                )
                self.assertEqual(code, 0, deployed)
                self.assertEqual(deployed["operationResults"], [])
                report_ref, _summary = deployed["projects"][0]["report_refs"]
                report = json.loads(Path(report_ref["path"]).read_bytes())
                self.assertEqual(report["manifestId"], successor["manifest_id"])
                self.assertEqual(report["applyId"], json.loads(apply_path.read_bytes())["apply_id"])
                self.assertEqual(report["exitCode"], 0)
                self.assertEqual(report["mockStrategy"], "none")
                self.assertEqual(snapshot(batch.root), before)
                self.assertEqual(snapshot(batch.home), home_before)
                self.assertEqual(snapshot(batch.vault), vault_before)
                self.assertEqual(snapshot(Path(source["path"])), source["state"])

                verified, code = verify_migration(manifest_path, apply_path, output)
                self.assertEqual(code, 0, verified)
                verification = verified["migration"]["verification"]
                verification_path = batch.evidence / "verified.json"
                save_document(verification_path, verification, private_root=batch.evidence)
                with _fake_vendor_adapter():
                    cleaned, code = cleanup_migration(
                        manifest_path, apply_path, output, verification_path,
                        confirm_cleanup=verification["verification_id"],
                    )
                self.assertEqual(code, 0, cleaned)
                self.assertEqual(cleaned["status"], "cleaned")
                self.assertFalse(Path(source["path"]).exists())
                self.assertEqual(batch.agents.read_bytes(), batch.foreign)
                self.assertEqual(snapshot(batch.home), home_before)

    def test_followup_reuses_private_evidence_root_without_touching_predecessor_reports(self):
        from tests.test_sbtd_followup_batch import FollowupMigration, assert_proof_intact

        with tempfile.TemporaryDirectory() as directory:
            fixture = FollowupMigration(Path(directory).resolve(), via_successor=False)
            fixture.environment.update(PI_CONFIG_FILES="", CLAUDE_CONFIG_DIR=str(fixture.home / ".claude"))
            fixture.build()
            proof = fixture.predecessor_proof()
            fixture.followup_evidence = fixture.evidence
            followup = fixture.plan_followup()
            applied, code, manifest_path = fixture.apply_followup(followup, name="followup-manifest.json")
            self.assertEqual(code, 0, applied)
            apply_id = applied["migration"]["apply_receipt"]["apply_id"]
            apply_path = fixture.evidence / f"apply-{apply_id}.json"
            deployed, code, output = fixture.deploy_followup(
                manifest_path, apply_path, output_name="followup-deployment.json",
            )
            self.assertEqual(code, 0, deployed)
            digest = hashlib.sha256(f"{followup['manifest_id']}\0{fixture.root}".encode("utf-8")).hexdigest()
            batch_dir = fixture.evidence / "deployment-smoke" / digest
            for ref in deployed["projects"][0]["report_refs"]:
                self.assertTrue(Path(ref["path"]).is_relative_to(batch_dir))
            assert_proof_intact(self, proof)

            output.unlink()
            with mock.patch.dict(os.environ, fixture.environment):
                observed = reconcile_deployment(
                    manifest_path, apply_path, output, fixture.evidence / "observed.json", confirmed=True,
                )
                self._assert_reconcile_refuses_late_tree_drift(
                    manifest_path, apply_path, output, fixture.evidence / "unaccepted.json",
                    (fixture.root / ".trellis").mkdir,
                )
            self.assertEqual(observed["evidence"]["payload"]["status"], "succeeded")
            assert_proof_intact(self, proof)

    def test_followup_reserves_absent_registrations_in_predecessor_codex_home(self):
        from sbtd_migration_files import require_private_directory
        from tests.test_sbtd_followup_batch import FollowupMigration, _focused_installation_templates

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = FollowupMigration(base, via_successor=False)
            fixture.environment.update(PI_CONFIG_FILES="", CLAUDE_CONFIG_DIR=str(fixture.home / ".claude"))
            sealed_home = require_private_directory(Path(fixture.environment["CODEX_HOME"]), create=True)
            fixture.build()
            fixture.environment["CODEX_HOME"] = str(fixture.home / "current-codex")
            fixture.followup_evidence = sealed_home
            followup = fixture.plan_followup()
            self.assertNotIn(str(sealed_home), {scope["path"] for scope in followup["payload"]["shared_roots"]})
            applied, code, manifest_path = fixture.apply_followup(followup)
            self.assertEqual(code, 0, applied)
            apply_id = applied["migration"]["apply_receipt"]["apply_id"]
            apply_path = sealed_home / f"apply-{apply_id}.json"
            before = snapshot(base)

            with mock.patch.dict(os.environ, fixture.environment):
                for name in ("config.toml", "hooks.json"):
                    path = sealed_home / name
                    with self.subTest(registration=name):
                        self.assertFalse(path.exists())
                        with self.assertRaises(ContractError) as deploy:
                            fixture.execute_deployment(manifest_path, apply_path, path)
                        self.assertEqual(deploy.exception.code, "private-scope")
                        with self.assertRaises(ContractError) as reconcile:
                            reconcile_deployment(
                                manifest_path, apply_path, sealed_home / "missing.json", path, confirmed=True,
                            )
                        self.assertEqual(reconcile.exception.code, "private-scope")
            self.assertEqual(snapshot(base), before)

    def test_followup_refuses_to_strand_live_registration_before_any_write(self):
        from dataclasses import replace

        from sbtd_deployment import _installation_templates
        from sbtd_migration_files import _stage_tree
        from tests.test_sbtd_followup_batch import FollowupMigration, assert_proof_intact

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            fixture = FollowupMigration(base, via_successor=False)
            fixture.environment.update(PI_CONFIG_FILES="", CLAUDE_CONFIG_DIR=str(fixture.home / ".claude"))
            ignore = fixture.root / ".gitignore"
            unprotected = ignore.read_bytes()
            ignore.write_bytes(unprotected + (SCRIPTS.parent / "assets" / "migration-local-ignore.txt").read_bytes())
            older = base / "earlier-onboard"
            relative = Path("scripts") / "sbtd_graft_entry.py"
            (older / relative).parent.mkdir(parents=True)
            (older / relative).write_bytes(b"# inert historical launcher fixture\n")

            def earlier_catalog(roots, *, platform="codex", omp_agents_target=None):
                return [
                    replace(item, source=older) if item.target.name == "sbtd-workflow-onboard" else item
                    for item in _installation_templates(roots, platform=platform)
                ]

            with mock.patch("sbtd_deployment._installation_templates", side_effect=earlier_catalog):
                fixture.build()
            proof = fixture.predecessor_proof()
            launcher = fixture.home / ".agent/skills/sbtd-workflow-onboard" / relative
            self.assertEqual(launcher.read_bytes(), (older / relative).read_bytes())
            selected_codex_home = fixture.home / "followup-codex"
            fixture.environment["CODEX_HOME"] = str(selected_codex_home)
            selected_hook = selected_codex_home / "hooks.json"
            hook_bytes = canonical_json_bytes({"hooks": {"SessionStart": [{"hooks": [
                {"type": "command", "command": f'python "{launcher}"'},
            ]}]}})
            project_mcp = fixture.root / ".omp/.mcp.json"
            project_mcp_bytes = canonical_json_bytes({"mcpServers": {"retained": {
                "command": "python", "args": [os.path.relpath(launcher, fixture.root)],
            }}})
            codex_project = fixture.root / ".codex"
            project_hooks = codex_project / "hooks.json"
            project_codex_mcp = codex_project / "config.toml"
            project_codex_mcp_bytes = (
                '[mcp_servers.retained]\ncommand = "python"\n'
                f"args = [{json.dumps(str(launcher))}]\n"
            ).encode("utf-8")
            # OMP cannot supply the selected project's Codex observation.
            omp_settings = fixture.home / ".omp/agent/config.yml"
            omp_settings.parent.mkdir(parents=True, exist_ok=True)
            omp_settings.write_text("disabledProviders: [codex]\n", encoding="utf-8")
            registrations = (
                (fixture.home / ".omp/agent/mcp.json", canonical_json_bytes({
                    "mcpServers": {"retained": {"command": str(launcher)}},
                })),
                (project_mcp, project_mcp_bytes),
                (selected_hook, hook_bytes),
                (project_hooks, hook_bytes),
                (project_codex_mcp, project_codex_mcp_bytes),
            )
            for config, registration in registrations:
                with self.subTest(config=config):
                    config.parent.mkdir(parents=True, exist_ok=True)
                    config.write_bytes(registration)
                    followup = fixture.plan_followup()
                    applied, code, manifest_path = fixture.apply_followup(followup)
                    self.assertEqual(code, 0, applied)
                    apply_id = applied["migration"]["apply_receipt"]["apply_id"]
                    apply_path = fixture.followup_evidence / f"apply-{apply_id}.json"
                    output = fixture.followup_evidence / "deployment.json"
                    argv = [
                        str(SCRIPTS / "onboard.py"), "init", "--yes", "--json", "--platform", "omp",
                        "--projects-root", str(fixture.root), "--migration-manifest", str(manifest_path),
                        "--migration-apply-receipt", str(apply_path), "--deployment-evidence-out", str(output),
                    ]
                    before = snapshot(base)
                    with (
                        mock.patch.dict(os.environ, fixture.environment),
                        mock.patch.object(sys, "argv", argv),
                        contextlib.redirect_stdout(io.StringIO()) as stdout,
                    ):
                        self.assertEqual(onboard_main(), 2)
                    result = json.loads(stdout.getvalue())
                    self.assertEqual(result["code"], "retirement-required")
                    self.assertIn("cleanup-legacy", result["nextStep"])
                    self.assertIn("regenerate", result["nextStep"])
                    self.assertIsNone(result["deploymentEvidence"])
                    self.assertEqual(snapshot(base), before)
                    config.unlink()
            assert_proof_intact(self, proof)

            followup = fixture.plan_followup()
            applied, code, manifest_path = fixture.apply_followup(followup, name="staging-plan.json")
            self.assertEqual(code, 0, applied)
            apply_id = applied["migration"]["apply_receipt"]["apply_id"]
            apply_path = fixture.followup_evidence / f"apply-{apply_id}.json"
            replacement, = [
                op for op in followup["payload"]["shared_operations"]
                if op["target"] == str(launcher.parents[1])
            ]
            self.assertIn(str(selected_codex_home), {
                root["path"] for root in followup["payload"]["shared_roots"] if root["kind"] == "codex-home"
            })
            self.assertNotIn(str(selected_hook), {op["target"] for op in followup["payload"]["shared_operations"]})

            original = snapshot(launcher.parents[1])

            def register_during_staging(source, state, parent):
                stage = _stage_tree(source, state, parent)
                if parent == launcher.parents[2] and (
                    source == Path(replacement["change"]["source_ref"]["path"])
                    or source.parent.name.startswith(".sbtd-skill-projection-")
                ):
                    config.write_bytes(registration)
                return stage

            previous = None
            for index, (config, registration) in enumerate(registrations[1:]):
                with (
                    self.subTest(staged_registration=config.name),
                    mock.patch("sbtd_migration_files._stage_tree", side_effect=register_during_staging),
                ):
                    partial, code, output = fixture.deploy_followup(
                        manifest_path, apply_path, previous_path=previous, output_name=f"staging-result-{index}.json",
                    )
                    self.assertEqual((code, partial["status"]), (5, "failed"), partial)
                    saved = load_document(output.read_bytes(), "deployment_evidence")
                    rows = _result_index(saved)
                    self.assertTrue(any(
                        row["status"] == "succeeded" and row["before"] != row["after"] for row in rows.values()
                    ))
                    attempt = rows[replacement["resource_id"]]
                    self.assertEqual((attempt["status"], attempt["before"], attempt["after"]), ("failed", original, original))
                    self.assertEqual(snapshot(Path(attempt["backup_ref"]["path"])), original)
                    self.assertEqual(snapshot(launcher.parents[1]), original)
                    self.assertEqual(config.read_bytes(), registration)
                    self.assertEqual({row["resource_id"]: row for row in partial["operationResults"]}, rows)
                    config.unlink()
                    previous = output
            config, registration = ignore, unprotected
            with mock.patch("sbtd_migration_files._stage_tree", side_effect=register_during_staging):
                rejected, code, output = fixture.deploy_followup(
                    manifest_path, apply_path, previous_path=previous, output_name="ignore-drift.json",
                )
            self.assertEqual((code, rejected["status"]), (5, "failed"), rejected)
            failed = next(row for row in rejected["operationResults"] if row["resource_id"] == replacement["resource_id"])
            self.assertEqual((failed["status"], failed["before"], failed["after"]), ("failed", original, original))
            self.assertEqual(snapshot(launcher.parents[1]), original)
            self.assertEqual(ignore.read_bytes(), unprotected)
            self.assertFalse(output.exists())
            assert_proof_intact(self, proof)

    def test_followup_remembers_live_launcher_during_publication(self):
        from dataclasses import replace

        import sbtd_deployment as deployment
        from sbtd_deployment_smoke import run_project_smoke
        from sbtd_omp_sources import active_omp_paths
        from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE
        from tests.test_sbtd_followup_batch import FollowupMigration, _focused_installation_templates, assert_proof_intact

        _focused_installation_templates(self)
        catalog = deployment._installation_templates
        for label, was_live in (("unresolved", True), ("unresolved", False), ("disjoint", False)):
            with self.subTest(label=label, was_live=was_live), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                fixture = FollowupMigration(base, via_successor=False)
                fixture.environment.update(
                    PI_CONFIG_FILES="", CLAUDE_CONFIG_DIR=str(fixture.home / ".claude"),
                    XDG_DATA_HOME=str(base / "xdg-data"),
                )
                earlier = base / "earlier-onboard"
                old_entry = earlier / LEGACY_LAUNCHER_RELATIVE
                if not was_live:
                    old_entry = old_entry.with_name("ordinary-fixture.txt")
                old_entry.parent.mkdir(parents=True)
                old_entry.write_bytes(b"# inert historical fixture\n")

                def earlier_catalog(roots, *, platform="codex", omp_agents_target=None):
                    return [
                        replace(item, source=earlier) if item.target.name == "sbtd-workflow-onboard" else item
                        for item in catalog(roots, platform=platform)
                    ]

                with mock.patch("sbtd_deployment._installation_templates", side_effect=earlier_catalog):
                    fixture.build()
                proof = fixture.predecessor_proof()
                target = fixture.home / ".agent/skills/sbtd-workflow-onboard"
                launcher = target / LEGACY_LAUNCHER_RELATIVE
                self.assertEqual(launcher.exists(), was_live)
                config = active_omp_paths(home=fixture.home, environ=fixture.environment)["target"]
                assert isinstance(config, Path)
                config.parent.mkdir(parents=True, exist_ok=True)
                command = "${SBTD_FIXTURE_UNBOUND_LAUNCHER}" if label == "unresolved" else sys.executable
                registration = canonical_json_bytes({"mcpServers": {"fixture": {"command": command}}})
                manifest = fixture.plan_followup()
                applied, code, manifest_path = fixture.apply_followup(manifest)
                self.assertEqual(code, 0, applied)
                apply_id = applied["migration"]["apply_receipt"]["apply_id"]
                apply_path = fixture.followup_evidence / f"apply-{apply_id}.json"
                replacement, = [
                    op for op in manifest["payload"]["shared_operations"]
                    if op["target"] == str(target)
                ]
                original = snapshot(target)
                identity = target.stat()

                check_dependencies = deployment._require_followup_launcher_dependencies_clear

                def register_after_withdrawal(payload, roots, **options):
                    if roots == (target,) and options.get("after_withdrawal") and not config.exists():
                        self.assertFalse(target.exists())
                        config.write_bytes(registration)
                    return check_dependencies(payload, roots, **options)

                with mock.patch.object(deployment, "_require_followup_launcher_dependencies_clear", new=register_after_withdrawal):
                    result, code, output = fixture.deploy_followup(manifest_path, apply_path)
                self.assertEqual(config.read_bytes(), registration)
                row = next(row for row in result["operationResults"] if row["resource_id"] == replacement["resource_id"])
                if label == "disjoint":
                    self.assertEqual((code, result["status"]), (0, "succeeded"), result)
                    self.assertEqual(snapshot(target), published_copy_state(replacement["change"]))
                    self.assertFalse(launcher.exists())
                    self.assertTrue(output.is_file())
                    assert_proof_intact(self, proof)
                    continue
                self.assertEqual((code, result["status"]), (5, "failed"), result)
                self.assertEqual((row["status"], row["after"]), ("failed", original))
                self.assertEqual(snapshot(target), original)
                self.assertTrue(os.path.samestat(identity, target.stat()))
                self.assertEqual(snapshot(Path(row["backup_ref"]["path"])), original)
                evidence = output.read_bytes()
                saved = _result_index(load_document(evidence, "deployment_evidence"))
                self.assertEqual(saved[replacement["resource_id"]]["after"], original)
                config.unlink()

                def register_after_smoke(*args, **kwargs):
                    refs = run_project_smoke(*args, **kwargs)
                    config.write_bytes(registration)
                    return refs

                with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=register_after_smoke):
                    refused, code, late_output = fixture.deploy_followup(
                        manifest_path, apply_path, previous_path=output, output_name="late-registration.json",
                    )
                self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                self.assertIsNone(refused["deploymentEvidence"])
                self.assertFalse(late_output.exists())
                self.assertFalse(launcher.exists())
                self.assertEqual(config.read_bytes(), registration)
                self.assertEqual(output.read_bytes(), evidence)
                assert_proof_intact(self, proof)

    def test_followup_replacement_preserves_original_when_exact_backup_is_unavailable(self):
        from dataclasses import replace

        import sbtd_deployment as deployment
        import sbtd_migration_files as native
        from tests.retirement_fixture import retirement_fixture_root
        from tests.test_sbtd_followup_batch import FollowupMigration, _focused_installation_templates

        _focused_installation_templates(self)
        catalog = deployment._installation_templates
        check_dependencies = deployment._require_followup_launcher_dependencies_clear
        report_publication = native._report_publication
        for cutoff in ("withdrawal", "descendant", "disposal", "healthy"):
            with self.subTest(cutoff=cutoff), tempfile.TemporaryDirectory() as directory:
                base = retirement_fixture_root(directory)
                fixture = FollowupMigration(base, via_successor=False)
                fixture.environment.update(
                    PI_CONFIG_FILES="", CLAUDE_CONFIG_DIR=str(fixture.home / ".claude"),
                    XDG_DATA_HOME=str(base / "xdg-data"),
                )
                target = fixture.home / ".agent/skills/sbtd-workflow-onboard"
                earlier, candidate = base / "earlier-package", base / "candidate-package"
                (earlier / "nested").mkdir(parents=True)
                (earlier / "original.txt").write_bytes(b"fixture original\n")
                (earlier / "nested" / "notes.txt").write_bytes(b"another original member\n")
                candidate.mkdir()
                (candidate / "candidate.txt").write_bytes(b"fixture replacement\n")
                package = earlier

                def select_fixture_package(roots, *, platform="codex", omp_agents_target=None):
                    return [
                        replace(item, source=package) if item.target == target else item
                        for item in catalog(roots, platform=platform)
                    ]

                with mock.patch.object(deployment, "_installation_templates", new=select_fixture_package):
                    fixture.build()
                    original, identity = snapshot(target), target.stat()
                    package = candidate
                    manifest = fixture.plan_followup()
                    applied, code, manifest_path = fixture.apply_followup(manifest)
                    self.assertEqual(code, 0, applied)
                    apply_id = applied["migration"]["apply_receipt"]["apply_id"]
                    apply_path = fixture.followup_evidence / f"apply-{apply_id}.json"
                    replacement, = [
                        op for op in manifest["payload"]["shared_operations"] if op["target"] == str(target)
                    ]
                    resource = replacement["resource_id"]
                    backup = fixture.vault / manifest["manifest_id"] / "deploy" / resource
                    unavailable = backup.with_name("fixture-unavailable")
                    held = backup.with_name(f"{backup.name}.withdrawn") / "original"
                    if cutoff == "healthy":
                        # A manifest may live in either private root. Preview the
                        # collisions before any holder exists; never prebuild the backup.
                        for root, slot in (
                            (fixture.vault, held.parent),
                            (fixture.home, native.replacement_custody_path(backup, local_target=target).parent),
                        ):
                            relocated = root / "fixture-followup.json"
                            native.save_document(relocated, manifest, private_root=root)
                            with mock.patch.dict(os.environ, fixture.environment):
                                for output in (slot, slot / "original", slot / "binding.json"):
                                    with self.subTest(output=output), self.assertRaises(ContractError) as refused:
                                        deployment.load_deployment_context(
                                            relocated, apply_path, output, previous_path=None, mode="init",
                                            roots=fixture.roots, hooks_authorized=False,
                                        )
                                    self.assertEqual(refused.exception.code, "private-scope")
                            self.assertFalse(slot.exists())
                        self.assertEqual(snapshot(target), original)
                        self.assertTrue(os.path.samestat(identity, target.stat()))

                    def check_then_withdraw(payload, roots, **options):
                        result = check_dependencies(payload, roots, **options)
                        if roots == (target,) and not options.get("after_withdrawal"):
                            if cutoff == "withdrawal":
                                backup.rename(unavailable)
                                shutil.copytree(unavailable, backup)
                            elif cutoff == "descendant":
                                member = backup / "nested" / "notes.txt"
                                member.rename(unavailable)
                                member.write_bytes(unavailable.read_bytes())
                        return result

                    def publish_then_lose_copy(destination, *args):
                        report_publication(destination, *args)
                        if destination == target and cutoff == "disposal":
                            backup.rename(unavailable)

                    with (
                        mock.patch.object(deployment, "_require_followup_launcher_dependencies_clear", new=check_then_withdraw),
                        mock.patch.object(native, "_report_publication", new=publish_then_lose_copy),
                    ):
                        result, code, _ = fixture.deploy_followup(manifest_path, apply_path)

                row = next(row for row in result["operationResults"] if row["resource_id"] == resource)
                if cutoff in {"withdrawal", "descendant"}:
                    self.assertEqual((code, result["status"], row["status"]), (5, "failed", "failed"), result)
                    self.assertEqual(snapshot(backup), original)
                    self.assertTrue(unavailable.exists())
                    self.assertEqual(row["after"], original)
                    self.assertEqual(snapshot(target), original)
                    self.assertTrue(os.path.samestat(identity, target.stat()))
                    self.assertNotIn("publication", row)
                    self.assertFalse(held.exists())
                    continue
                goal = replacement["change"]["source_ref"]["state"]
                self.assertEqual(snapshot(target), goal)
                if cutoff == "disposal":
                    self.assertEqual((code, result["status"], row["status"]), (5, "failed", "failed"), result)
                    self.assertEqual(row["publication"]["state"], goal)
                    retained = json.loads(row["disposal_error"].split("; retained=", 1)[1])
                    self.assertIn({"path": str(held), "state": original}, retained)
                else:
                    self.assertEqual((code, result["status"], row["status"]), (0, "succeeded", "succeeded"), result)
                    backup.rename(unavailable)
                self.assertFalse(backup.exists())
                self.assertEqual(snapshot(unavailable), original)
                self.assertTrue(os.path.samestat(identity, held.stat()))
                self.assertEqual(snapshot(held), original)
                binding = json.loads((held.parent / "binding.json").read_bytes())
                self.assertEqual(binding["target"], str(target))
                self.assertEqual(binding["backup_ref"], row["backup_ref"])
                self.assertEqual(binding["held_ref"], {"path": str(held), "state": original})
                self.assertEqual(binding["identity"], [identity.st_dev, identity.st_ino])

    def test_historical_followup_still_requires_completed_predecessor_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False)
            manifest = load_document(built["manifest_path"].read_bytes(), "manifest")
            applied = load_document(built["apply_path"].read_bytes(), "apply_receipt")
            deployment = load_document(built["deployment_path"].read_bytes(), "deployment_evidence")
            validate_declared_bindings(
                manifest, {"apply_receipt": applied, "deployment_evidence": deployment},
            )
            chain = [(manifest, {"apply": _result_index(applied), "deploy": _result_index(deployment)})]
            unchanged = snapshot(base)
            with self.assertRaises(ContractError) as raised:
                _check_followup_predecessor_outcomes(chain, overwritten=())
            self.assertEqual(raised.exception.code, "version-conflict")
            with (
                mock.patch("sbtd_migration._LINEAGE_PUBLIC_KEY", built["public"]),
                mock.patch("sbtd_migration._LINEAGE_DOCUMENT", built["pair"]),
                self.assertRaises(ContractError) as incomplete,
            ):
                _check_followup_predecessor_outcomes(chain, overwritten=())
            self.assertEqual(incomplete.exception.code, "followup-conflict")
            self.assertEqual(snapshot(base), unchanged)

    def test_real_smoke_refs_are_on_disk_and_do_not_rewrite_the_seal(self):
        from sbtd_deployment_smoke import run_project_smoke

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = base / "project"
            evidence = base / "evidence"
            root.mkdir(mode=0o700)
            evidence.mkdir(mode=0o700)
            sealed = root / "AGENTS.md"
            sealed.write_bytes(b"sealed-approved-body\n")
            before = sealed.read_bytes()
            refs = run_project_smoke(root, evidence)
            self.assertEqual(len(refs), 2)
            report, summary = (Path(ref["path"]) for ref in refs)
            self.assertEqual(report.suffix, ".json")
            self.assertEqual(report.stem, summary.stem)
            self.assertNotEqual(summary.suffix, ".json")
            for ref in refs:
                path = Path(ref["path"])
                self.assertTrue(path.is_file())
                self.assertTrue(path.is_relative_to(evidence))
                self.assertEqual(snapshot(path), ref["state"])
            self.assertEqual(sealed.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
