"""Guard deployment acceptance at the operator and native publication boundaries."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.retirement_fixture import observe_package_cutover, retirement_fixture_root
from tests.test_sbtd_deployment_smoke import _applied_retained_project, _migration_arguments, _run_cli
from tests.test_sbtd_followup_batch import _focused_installation_templates
from tests.test_sbtd_migration_cleanup import _fake_execute_trellis_uninstall, _fake_prepare_trellis_uninstall
from tests.test_sbtd_migration_rc3_deploy import _Batch
from tests.test_sbtd_migration_rc3_graft import _stage_result, build_completed_historical, released_verification
from tests.test_sbtd_reconciliation_lineage import _LineageAuthority, _installed

import onboard_contracts as contracts
import sbtd_deployment as deployment
from onboard import PROJECT_AGENTS_TEMPLATE, native_git_argv
from sbtd_cleanup_legacy import apply_cleanup_legacy, plan_cleanup_legacy
from sbtd_deployment_smoke import run_project_smoke
from sbtd_migration import _cleanup_projects, _now, apply_migration, runtime_versions
from sbtd_migration_files import _private_sibling, require_private_directory, snapshot
from sbtd_migration_plan import plan_migration
from sbtd_migration_verify import onboard_cli_smoke_command, verify_migration
from sbtd_reconciliation import reconcile_deployment


_SMOKE_SCRIPT = "playwright test --grep=SBTD_BOUND_OPTIONAL_METADATA_FIXTURE"


def _write_smoke_package(root):
    (root / "package.json").write_text(
        json.dumps({"scripts": {"e2e": _SMOKE_SCRIPT}}), encoding="utf-8",
    )


def _environment(**overrides):
    return {
        **{key: os.environ[key] for key in (
            "PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "TMPDIR", "TMP", "TEMP",
        ) if key in os.environ},
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        **overrides,
    }


def _release_cleanup(built, vault):
    manifest = contracts.load_document(built["manifest_path"].read_bytes(), "manifest")
    applied = contracts.load_document(built["apply_path"].read_bytes(), "apply_receipt")
    raw = built["deployment_path"].read_bytes()
    deployed = contracts.load_document(raw, "deployment_evidence")
    verified = released_verification(manifest, applied, deployed, raw, verified_at=_now())
    started = _now()
    results = {}
    for root in built["roots"]:
        before, = (op for op in contracts._manifest_operations(manifest["payload"])
                   if op["phase"] == "cleanup" and op["target"] == str(root / ".trellis"))
        row, = _fake_execute_trellis_uninstall(root, _fake_prepare_trellis_uninstall(root), vault)["results"]
        results[before["resource_id"]] = _stage_result(before, row["before"], row["after"], row["backup_ref"])
    proof = verified["payload"]
    cleanup = contracts.seal_document("cleanup_receipt", {
        **{key: proof[key] for key in ("manifest_id", "apply_id", "deployment_evidence_hash")},
        "verification_id": verified["verification_id"], "previous_receipt_id": None, "status": "cleaned",
        "projects": _cleanup_projects(manifest, verified, results, None, None), "shared_results": [],
        "retained_assets": list({asset["path"]: asset for project in proof["projects"]
                                 for asset in project["retained_assets"]}.values()),
        "started_at": started, "finished_at": _now(),
    })
    verified_path = built["evidence"] / "historical-verify.json"
    cleanup_path = built["evidence"] / "historical-cleanup.json"
    verified_path.write_bytes(contracts.canonical_json_bytes(verified))
    cleanup_path.write_bytes(contracts.canonical_json_bytes(cleanup))
    return verified_path, cleanup_path


@contextlib.contextmanager
def _signed_followup(base):
    built = build_completed_historical(
        base, drift=False, codex_registration=True, coalesced_home=True,
        omp_mirror_name="recorded-omp-agent", complete_ignore=True,
    )
    vault = base / "vault"
    authority = _LineageAuthority(base)
    # The smoke subprocess uses the same private test keys and archives as the caller.
    with (authority.package / "scripts/onboard_contracts.py").open("a", encoding="utf-8") as stream:
        stream.write(f"\n_ARCHIVED_FILES.update({built['archive_digests']!r})\n"
                     f"_ARCHIVED_SKILL_TREES = {built['archive_skill_trees']!r}\n")
    environment = _environment(**{**built["environment"], "PI_CODING_AGENT_DIR": ""})
    with (
        mock.patch.dict(os.environ, environment, clear=True),
        _installed(authority),
        mock.patch.dict(contracts._ARCHIVED_FILES, built["archive_digests"]),
        mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True),
    ):
        authority.install(built["predecessor"], runtime_versions()["onboard"])
        verified, cleaned = _release_cleanup(built, vault)
        previous = vault / "historical-manifest.json"
        previous.write_bytes(built["manifest_path"].read_bytes())
        publication = vault / "historical-deployment.json"
        publication.write_bytes(built["deployment_path"].read_bytes())
        descriptor = {"schema": "sbtd-retirement-evidence/1", "items": [{
            "kind": "manifest-deployment", "manifest": str(previous), "deployment": str(publication),
        }]}
        descriptor_path = vault / "retirement-evidence.json"
        descriptor_path.write_bytes(contracts.canonical_json_bytes({
            "schema_version": 1, "payload": descriptor,
            "descriptor_id": hashlib.sha256(contracts.canonical_json_bytes(descriptor)).hexdigest(),
        }))
        roots = built["roots"]
        retirement, code = plan_cleanup_legacy(
            roots, vault, skills_root=built["launcher"].parents[2], environ=environment,
            retirement_evidence=str(descriptor_path),
        )
        if code != 0:
            raise AssertionError(retirement)
        retirement_path = Path(retirement["cleanup_legacy"]["plan_path"])
        result, code = apply_cleanup_legacy(retirement_path, confirm_cleanup=retirement["plan_id"], environ=environment)
        if code != 0:
            raise AssertionError(result)
        (Path(environment["HOME"]) / ".omp" / "agent").mkdir(parents=True, mode=0o700, exist_ok=True)
        plan = plan_migration(
            roots, vault, "fixture-custodian", None, tool_versions=runtime_versions(),
            deployment_mode="init", deployment_platform="omp",
            followup_manifest=previous, followup_apply_receipt=built["apply_path"],
            followup_deployment_evidence=publication, followup_verification=verified,
            followup_cleanup_receipt=cleaned, followup_retirement_plan=retirement_path,
            followup_retirement_receipt=Path(result["cleanup_legacy"]["receipt_path"]),
        )
        evidence = require_private_directory(base / "followup", create=True)
        manifest_path = evidence / "manifest.json"
        manifest_path.write_bytes(contracts.canonical_json_bytes(plan))
        applied, code = apply_migration(manifest_path, confirmed=True, no_routing_approvals=True)
        if code != 0:
            raise AssertionError(applied)
        apply_id = applied["migration"]["apply_receipt"]["apply_id"]
        yield built, manifest_path, evidence / f"apply-{apply_id}.json"


class DeploymentBoundaryTests(unittest.TestCase):
    def test_followup_refuses_unavailable_predecessor_after_registration_discovery(self):
        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            with _signed_followup(retirement_fixture_root(directory)) as (built, manifest, applied):
                target = built["launcher"].parents[1]
                output = manifest.with_name("deployment.json")
                context = deployment.load_deployment_context(
                    manifest, applied, output, previous_path=None, mode="init",
                    roots=built["roots"], hooks_authorized=False,
                )
                before, original = snapshot(target), target.lstat()
                predecessor = Path(context.manifest["payload"]["followup"]["verification_ref"]["path"])
                predecessor_raw = predecessor.read_bytes()
                scan = deployment._require_followup_launcher_dependencies_clear
                lstat = Path.lstat
                proof_unavailable = False

                def discover(*args, **kwargs):
                    nonlocal proof_unavailable
                    result = scan(*args, **kwargs)
                    if kwargs.get("after_withdrawal"):
                        proof_unavailable = True
                    return result

                def observe(path):
                    if proof_unavailable and path == predecessor:
                        raise FileNotFoundError("isolated predecessor storage unavailable")
                    return lstat(path)

                with (
                    mock.patch.object(deployment, "_require_followup_launcher_dependencies_clear", new=discover),
                    mock.patch.object(Path, "lstat", new=observe),
                ):
                    refused, code = deployment.execute_migration_deployment(context)
                self.assertTrue(proof_unavailable)
                self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                self.assertIsNone(refused["deploymentEvidence"])
                self.assertFalse(output.exists())
                self.assertEqual(snapshot(target), before)
                self.assertTrue(os.path.samestat(original, target.lstat()))
                self.assertEqual(predecessor.read_bytes(), predecessor_raw)

    def test_recorded_omp_agent_distinguishes_native_and_override_profiles(self):
        from sbtd_omp_sources import active_omp_paths
        from sbtd_upgrade_hosts import _require_static_omp_session

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            ambient = {"OMP_PROFILE": "current", "PI_PROFILE": "old", "PI_CONFIG_DIR": ".omp"}
            for index, (profiles, name, leaf, native) in enumerate((
                ("profiles", "default", "agent", False), ("profiles", "Work", "agent", False),
                ("profiles", "work", "agent", True), ("Profiles", "work", "agent", False),
                ("profiles", "work", "Agent", False),
            )):
                with self.subTest(profiles=profiles, name=name, leaf=leaf):
                    archive = home / f"archive-{index}"
                    agent = archive / profiles / name / leaf
                    agent.mkdir(parents=True, exist_ok=True)
                    primary = agent / "mcp.json"
                    selected = deployment._recorded_omp_environment(primary, home, ambient)
                    actual = active_omp_paths(home=home, environ=selected)
                    self.assertEqual(actual["target"], primary)
                    self.assertEqual(actual["profile"], name if native else None)
                    self.assertEqual(selected["PI_CODING_AGENT_DIR"], "" if native else str(agent))
                    self.assertEqual(actual["config_root"], agent.parent if native else archive)
                    dotenv = archive / ".env"
                    dotenv.touch()
                    with self.assertRaisesRegex(contracts.ContractError, "OMP dotenv"):
                        _require_static_omp_session(primary, [], home, selected)
                    dotenv.unlink()

    @unittest.skipUnless(os.name == "nt", "requires native Windows drive semantics")
    def test_recorded_omp_agent_on_another_drive_keeps_exact_override(self):
        from sbtd_omp_sources import active_omp_paths

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            # Only the recorded directory is accessed. No second mounted drive is needed.
            home = Path("C:/recorded-home" if base.drive.upper() != "C:" else "D:/recorded-home")
            for relative in ("work/agent", "archive/profiles/work/agent"):
                with self.subTest(relative=relative):
                    agent = base / relative
                    agent.mkdir(parents=True)
                    primary = agent / "mcp.json"
                    selected = deployment._recorded_omp_environment(primary, home, {"PI_CONFIG_DIR": ".historical"})
                    actual = active_omp_paths(home=home, environ=selected)
                    self.assertEqual(actual["target"], primary)
                    self.assertIsNone(actual["profile"])
                    self.assertEqual(actual["config_root"], home / ".historical")

    def test_followup_rechecks_recorded_omp_profile_and_selected_codex_hooks(self):
        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            with _signed_followup(base) as (built, manifest, applied):
                launch = built["launcher"]
                target = launch.parents[1]
                prior = built["config"].parent / "recorded-omp-agent" / "mcp.json"
                hooks = built["config"].with_name("hooks.json")
                unrelated = base / "home/.omp/profiles/not-selected/agent/mcp.json"
                registration = contracts.canonical_json_bytes({"mcpServers": {"kept": {"command": str(launch)}}})
                hook_registration = contracts.canonical_json_bytes({"hooks": {"SessionStart": [{"hooks": [
                    {"type": "command", "command": f'python "{launch}"'},
                ]}]}})
                unrelated.parent.mkdir(parents=True)
                unrelated.write_bytes(registration)
                output = manifest.with_name("deployment.json")

                def load(path, previous=None):
                    return deployment.load_deployment_context(
                        manifest, applied, path, previous_path=previous, mode="init",
                        roots=built["roots"], hooks_authorized=False,
                    )

                context = load(output)
                prior.write_bytes(registration)
                before = snapshot(target)
                original = target.lstat()
                with self.assertRaises(contracts.ContractError) as refused:
                    deployment.execute_migration_deployment(context)
                self.assertEqual(refused.exception.code, "retirement-required")
                self.assertEqual(snapshot(target), before)
                self.assertEqual(prior.read_bytes(), registration)
                self.assertFalse(output.exists())
                prior.unlink()

                withdrawal_hits = 0

                def restore_hook_after_withdrawal():
                    nonlocal withdrawal_hits
                    withdrawal_hits += 1
                    hooks.write_bytes(hook_registration)

                with observe_package_cutover(self, target, after_withdrawal=restore_hook_after_withdrawal):
                    refused, code = deployment.execute_migration_deployment(context)
                self.assertEqual(withdrawal_hits, 1)
                self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                self.assertEqual(snapshot(target), before)
                self.assertTrue(os.path.samestat(original, target.lstat()))
                resource_id = next(
                    operation["resource_id"] for operation in context.manifest["payload"]["shared_operations"]
                    if operation["target"] == str(target)
                )
                row, = (row for row in refused["operationResults"] if row["resource_id"] == resource_id)
                self.assertEqual((row["status"], row["error"]), ("failed", deployment._LAUNCHER_DEPENDENCY[1]))
                self.assertNotIn("publication", row)
                self.assertEqual(hooks.read_bytes(), hook_registration)
                self.assertTrue(output.is_file())
                hooks.unlink()
                interrupted = output
                output = output.with_name("completed.json")
                context = load(output, interrupted)

                deployed, code = deployment.execute_migration_deployment(context)
                self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                self.assertFalse(launch.exists())
                self.assertEqual(unrelated.read_bytes(), registration)
                verified, code = verify_migration(manifest, applied, output)
                self.assertEqual((code, verified["status"]), (0, "verified"), verified)

                for config, raw in ((prior, registration), (hooks, hook_registration)):
                    with self.subTest(known_config=config.name):
                        config.write_bytes(raw)
                        refused, code = verify_migration(manifest, applied, output)
                        self.assertEqual((code, refused["status"]), (3, "failed"), refused)
                        self.assertEqual(config.read_bytes(), raw)
                        config.unlink()

                retry_path = output.with_name("retry.json")
                retry = load(retry_path, output)

                def restore_hook_after_smoke(*args, **kwargs):
                    refs = run_project_smoke(*args, **kwargs)
                    hooks.write_bytes(hook_registration)
                    return refs

                old_receipt = output.read_bytes()
                with mock.patch("sbtd_deployment_smoke.run_project_smoke", side_effect=restore_hook_after_smoke):
                    refused, code = deployment.execute_migration_deployment(retry)
                self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                self.assertFalse(retry_path.exists())
                self.assertEqual(output.read_bytes(), old_receipt)
                self.assertEqual(hooks.read_bytes(), hook_registration)

    def test_followup_rejects_archived_omp_predecessor_with_sealed_registration(self):
        import sbtd_migration as migration

        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, _environment(), clear=True):
            base = Path(directory).resolve()
            source = base / "archived-source"
            (source / "scripts").mkdir(parents=True)
            (source / "scripts/sbtd_graft_entry.py").write_bytes(b"# inert historical launcher\n")
            (source / "templates/agents").mkdir(parents=True)
            (source / "templates/agents/AGENTS.global.md").write_bytes(b"# archived global rules\n")
            built = build_completed_historical(
                base, drift=False, codex_registration=True, coalesced_home=True,
                omp_inherited_package=source, complete_ignore=True,
            )
            vault = base / "vault"
            with (
                mock.patch.dict(os.environ, built["environment"]),
                mock.patch.object(migration, "_LINEAGE_PUBLIC_KEY", built["public"]),
                mock.patch.object(migration, "_LINEAGE_DOCUMENT", built["pair"]),
                mock.patch.dict(contracts._ARCHIVED_FILES, built["archive_digests"]),
                mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True),
            ):
                observed, code = verify_migration(built["manifest_path"], built["apply_path"], built["deployment_path"])
                self.assertEqual((code, observed["status"]), (2, "not-verified"), observed)
                verified, cleaned = _release_cleanup(built, vault)
                before = snapshot(base)
                with self.assertRaisesRegex(contracts.ContractError, "requires a Codex predecessor") as refused:
                    plan_migration(
                        built["roots"], vault, "fixture-custodian", None, tool_versions=runtime_versions(),
                        deployment_mode="init", deployment_platform="omp",
                        followup_manifest=built["manifest_path"], followup_apply_receipt=built["apply_path"],
                        followup_deployment_evidence=built["deployment_path"], followup_verification=verified,
                        followup_cleanup_receipt=cleaned,
                    )
                self.assertEqual(refused.exception.code, "followup-conflict")
                self.assertEqual(snapshot(base), before)

    def test_operator_ignored_inventory_survives_deploy_reconcile_and_verify(self):
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            batch = _Batch(base)
            scratch = _private_sibling(base, "scratch-")
            batch.agents.unlink()
            (batch.root / ".gitignore").write_bytes(b".gitnexus/\n")
            cache = batch.root / ".trellis/operator-cache/frame.bin"
            cache.parent.mkdir()
            cache.write_bytes(b"\x00local cache\xff")
            excludes = batch.home / "ignores"
            excludes.write_bytes(b"/.trellis/operator-cache/\n")
            config = batch.home / "gitconfig"
            environment = _environment(
                **batch.environment, GIT_CONFIG_GLOBAL=str(config),
                TMPDIR=str(scratch), TEMP=str(scratch), TMP=str(scratch),
            )
            with (
                mock.patch.dict(os.environ, environment, clear=True),
                mock.patch.object(tempfile, "tempdir", str(scratch)),
            ):
                def git(*args):
                    subprocess.run(native_git_argv(batch.root, *args), check=True, capture_output=True, timeout=10)

                git("init", "--quiet", "--template=")
                git("config", "--file", str(config), "core.excludesFile", excludes.as_posix())
                git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "fixture")
                mode = "init-projects"
                manifest, applied = batch.apply(batch.plan(deployment_mode=mode), "plan")
                git("add", "--", ".gitignore")
                git("update-index", "--split-index")
                metadata = batch.root / ".git"

                def index_times():
                    return {
                        path: path.stat().st_mtime_ns
                        for path in (metadata / "index", *metadata.glob("sharedindex.*"))
                    }

                def age_shared_base():
                    shared = tuple(metadata.glob("sharedindex.*"))
                    self.assertTrue(shared)
                    for path in shared:
                        os.utime(path, (946684800, 946684800))
                    return index_times()

                before_index = age_shared_base()
                output = batch.evidence / "deployment.json"
                redirected = batch.root / "operator.gitconfig"
                redirected.write_bytes(config.read_bytes())
                outside_include = batch.home / "include-only.gitconfig"
                git("config", "--file", str(outside_include), "include.path", redirected.as_posix())
                for unsafe, error_code in ((redirected, "unsafe-path"), (outside_include, "unknown-content")):
                    with self.subTest(config=unsafe.name), mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(unsafe)):
                        before = snapshot(batch.root)
                        with self.assertRaises(contracts.ContractError) as rejected:
                            batch.load(manifest, applied, output, mode=mode)
                        self.assertEqual(rejected.exception.code, error_code)
                        self.assertEqual(snapshot(batch.root), before)
                        self.assertFalse(output.exists())
                self.assertEqual(index_times(), before_index)
                deployed, code = deployment.execute_migration_deployment(batch.load(manifest, applied, output, mode=mode))
                self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                self.assertEqual(index_times(), before_index)
                verified, code = verify_migration(manifest, applied, output)
                self.assertEqual((code, verified["status"]), (0, "verified"), verified)
                self.assertEqual(index_times(), before_index)
                output.rename(output.with_name("retained-deployment.json"))
                reconciled = output.with_name("reconciled.json")
                result = reconcile_deployment(manifest, applied, output, reconciled, confirmed=True)
                self.assertEqual(result["evidence"]["payload"]["status"], "succeeded")
                self.assertEqual(index_times(), before_index)
                verified, code = verify_migration(manifest, applied, reconciled)
                self.assertEqual((code, verified["status"]), (0, "verified"), verified)
                self.assertEqual(index_times(), before_index)
                self.assertEqual(cache.read_bytes(), b"\x00local cache\xff")

                git("add", "-f", "--", ".trellis/operator-cache/frame.bin")
                before_index = age_shared_base()
                with self.assertRaises(contracts.ContractError) as rejected:
                    batch.load(manifest, applied, output, mode=mode)
                self.assertEqual(rejected.exception.code, "unknown-content")
                self.assertIn("operator-cache/frame.bin", rejected.exception.details["tracked"])
                self.assertEqual(index_times(), before_index)
                self.assertFalse(output.exists())
                self.assertEqual(list(scratch.iterdir()), [])

    @staticmethod
    def _windows_bound_package(base):
        import sbtd_migration_files as files

        vault = files.require_private_directory(base / "vault", create=True)
        target, source = base / "sbtd-workflow-onboard", base / "candidate"
        with files._windows_private_creation(inheritable=False) as (attributes, _):
            for relative in (".", "nested", "nested/empty"):
                files._windows_create_private_directory(target / relative, attributes)
        with files._create_private_windows_file(target / "nested/notes.txt") as (_, fd):
            os.write(fd, b"old package notes\n")
        source.mkdir()
        (source / "SKILL.md").write_bytes(b"candidate package\n")
        selector = "skill"
        resource = contracts.resource_id("shared-root", str(target))
        operation = {
            "target": str(target), "selector": selector, "resource_id": resource,
            "operation_id": contracts.operation_id("deploy", resource, selector), "dependent_projects": [],
            "change": {"kind": "copy-directory", "source_ref": {"path": str(source), "state": snapshot(source)}},
        }
        return operation, target, vault

    @unittest.skipUnless(os.name == "nt", "requires native Windows package backup ACLs")
    def test_windows_bound_deployment_creates_private_package_backup(self):
        from sbtd_migration_files import backup_reference, restore_directory_reference
        from tests.test_sbtd_retirement import native_file_acl

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            operation, target, vault = self._windows_bound_package(base)
            metadata = {}
            for index, relative in enumerate((".", "nested", "nested/empty", "nested/notes.txt")):
                member = target / relative
                moment = 1_700_000_000_000_000_000 + index * 1_000_000_000
                os.utime(member, ns=(moment, moment))
                if member.is_file():
                    member.chmod(stat.S_IREAD)
                info = member.stat()
                metadata[relative] = info, native_file_acl(member)
            before = snapshot(target)
            backup = vault / "batch/deploy/original"
            self.assertFalse(backup.exists())
            result = deployment.execute_resource(
                operation, expected=before, root=base, private_root=vault, backup_path=backup,
                guard_replacement_backup=True,
            )
            goal = operation["change"]["source_ref"]["state"]
            self.assertEqual((result["status"], result["before"], result["after"]), ("succeeded", before, goal), result)
            self.assertEqual(result["backup_ref"], {"path": str(backup), "state": before})
            self.assertEqual(snapshot(backup), before)
            self.assertEqual((backup / "nested/notes.txt").read_bytes(), b"old package notes\n")
            self.assertEqual(list((backup / "nested/empty").iterdir()), [])
            held = backup.with_name("original.withdrawn") / "original"
            copy_identities = {}
            for relative, (original, original_acl) in metadata.items():
                copy, saved = backup / relative, held / relative
                copied = copy.stat()
                copy_identities[relative] = copied
                self.assertFalse(os.path.samestat(copied, original))
                self.assertEqual((copied.st_mode, copied.st_mtime_ns), (original.st_mode, original.st_mtime_ns))
                owner = original_acl.split("G:", 1)[0]
                acl = native_file_acl(copy)
                self.assertTrue(acl.startswith(f"{owner}G:"), relative)
                dacl = acl.split("D:", 1)[1]
                self.assertTrue(dacl.startswith("P"), relative)
                self.assertEqual(dacl.partition("(")[2], f"A;;FA;;;{owner.removeprefix('O:')})")
                self.assertEqual(native_file_acl(saved), original_acl)
                self.assertTrue(os.path.samestat(saved.stat(), original))

            self.assertEqual(
                backup_reference({"path": str(held), "state": before}, backup, private_root=vault, windows_private_tree=True),
                result["backup_ref"],
            )
            restore_directory_reference(result["backup_ref"], target, goal, scope=base)
            self.assertEqual(snapshot(target), before)
            self.assertEqual(snapshot(held), before)
            for relative, copied in copy_identities.items():
                self.assertTrue(os.path.samestat((backup / relative).stat(), copied))

    @unittest.skipUnless(os.name == "nt", "requires Windows withdrawal-time NTFS metadata")
    def test_windows_custody_requires_historical_member_proof_without_backfilling(self):
        from sbtd_migration_files import replacement_custody_path, require_windows_replacement_custody

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            operation, target, vault = self._windows_bound_package(base)
            before = snapshot(target)
            result = deployment.execute_resource(
                operation, expected=before, root=base, private_root=vault, backup_path=vault / "saved",
                guard_replacement_backup=True,
            )
            self.assertEqual(result["status"], "succeeded", result)
            ref = result["backup_ref"]
            held = replacement_custody_path(Path(ref["path"]))
            proof = held.with_name("member-proof.json")
            seal = proof.read_bytes()
            locator = held.with_name("binding.json").read_bytes()
            require_windows_replacement_custody(ref, private_root=vault, target=target)

            # An old locator cannot stand in for a missing historical observation.
            retained = proof.with_name("offline-proof.json")
            proof.rename(retained)
            with self.assertRaises(contracts.ContractError) as refused:
                require_windows_replacement_custody(ref, private_root=vault, target=target)
            self.assertEqual(refused.exception.code, "binding-violation")
            self.assertFalse(proof.exists())
            retained.rename(proof)

            # A timestamp-only maintenance change leaves the default data stream intact.
            leaf = held / "nested/notes.txt"
            observed = leaf.stat()
            os.utime(leaf, ns=(observed.st_atime_ns, observed.st_mtime_ns - 2_000_000_000))
            self.assertTrue(os.path.samestat(observed, leaf.stat()))
            self.assertEqual(snapshot(held), before)
            with self.assertRaises(contracts.ContractError) as changed:
                require_windows_replacement_custody(ref, private_root=vault, target=target)
            self.assertEqual(changed.exception.code, "binding-violation")
            self.assertEqual(proof.read_bytes(), seal)
            self.assertEqual(held.with_name("binding.json").read_bytes(), locator)
            self.assertEqual(snapshot(Path(ref["path"])), before)
            self.assertEqual(snapshot(target), operation["change"]["source_ref"]["state"])

    @unittest.skipUnless(os.name == "nt", "requires native Windows package custody")
    def test_windows_reconciled_custody_follows_recorded_observer(self):
        from sbtd_migration_files import replacement_custody_path

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            operation, target, vault = self._windows_bound_package(base)
            operation["phase"] = "deploy"
            resource = operation["resource_id"]
            backup = vault / "batch" / "deploy" / resource
            before = snapshot(target)
            row = deployment.execute_resource(
                operation, expected=before, root=base, private_root=vault, backup_path=backup,
                guard_replacement_backup=True,
            )
            self.assertEqual(row["status"], "succeeded", row)
            holder = replacement_custody_path(backup).parent
            proof = holder / "member-proof.json"
            seal = proof.read_bytes()
            current = runtime_versions()
            historical = {**current, "onboard": hashlib.sha256(b"historical runtime fixture").hexdigest()}

            def accept(manifest_versions, observer_versions, *, result=row):
                manifest = {"manifest_id": "batch", "payload": {
                    "tool_versions": manifest_versions, "backup_root": str(vault),
                    "followup": {}, "shared_operations": [operation],
                }}
                evidence = {"reconciliation": {"runtime_versions": observer_versions}}
                deployment._require_windows_deployment_custody(manifest, {resource: result}, evidence)

            # Both holders absent: the original same-version observation required custody,
            # even on a newer verifier. A distinct observer keeps its historical exception.
            offline = holder.with_name("offline-custody")
            holder.rename(offline)
            with self.assertRaises(contracts.ContractError) as missing:
                accept(historical, historical)
            self.assertEqual(missing.exception.code, "binding-violation")
            accept(current, historical)
            self.assertFalse(holder.exists())
            offline.rename(holder)

            # The historical exception never excuses an incomplete holder that is present.
            saved = proof.with_suffix(".retained")
            proof.rename(saved)
            with self.assertRaises(contracts.ContractError) as incomplete:
                accept(current, historical)
            self.assertEqual(incomplete.exception.code, "binding-violation")
            # An identical backup from another batch is not this deployment's receipt.
            other = vault / "other-batch" / "deploy" / resource
            shutil.copytree(backup, other)
            self.assertEqual(snapshot(other), before)
            other_result = {**row, "backup_ref": {**row["backup_ref"], "path": str(other)}}
            with self.assertRaisesRegex(contracts.ContractError, "not this deployment's retained backup") as mismatch:
                accept(current, historical, result=other_result)
            self.assertEqual(mismatch.exception.code, "binding-violation")
            self.assertFalse(proof.exists())
            saved.rename(proof)
            accept(historical, historical)
            self.assertEqual(proof.read_bytes(), seal)
            self.assertEqual(snapshot(backup), before)
            self.assertEqual(snapshot(target), row["after"])

    @unittest.skipUnless(os.name == "nt", "requires native Windows package backup ACLs")
    def test_windows_followup_requires_private_custody_at_acceptance(self):
        from sbtd_migration_files import replacement_custody_path
        from tests.test_sbtd_retirement import native_file_acl

        _focused_installation_templates(self)
        with tempfile.TemporaryDirectory() as directory:
            with _signed_followup(retirement_fixture_root(directory)) as (built, manifest, applied):
                output = manifest.with_name("deployment.json")
                retry_path = output.with_name("retry.json")
                options = {"mode": "init", "roots": built["roots"], "hooks_authorized": False}
                context = deployment.load_deployment_context(manifest, applied, output, previous_path=None, **options)
                deployed, code = deployment.execute_migration_deployment(context)
                self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                verified, code = verify_migration(manifest, applied, output)
                self.assertEqual((code, verified["status"]), (0, "verified"), verified)
                retry = deployment.load_deployment_context(manifest, applied, retry_path, previous_path=output, **options)

                target = built["launcher"].parents[1]
                operation = next(op for op in context.manifest["payload"]["shared_operations"] if op["target"] == str(target))
                row, = (row for row in deployed["operationResults"] if row["resource_id"] == operation["resource_id"])
                backup = Path(row["backup_ref"]["path"])
                held = replacement_custody_path(backup)
                member = backup / built["launcher"].relative_to(target)
                locator = held.parent / "binding.json"
                receipt_raw, binding_raw = output.read_bytes(), locator.read_bytes()
                original_acl = native_file_acl(member)
                widened_acl = native_file_acl(member, world_rights="ReadAttributes")
                self.assertNotEqual(widened_acl, original_acl)

                with self.assertRaises(contracts.ContractError) as refused:
                    verify_migration(manifest, applied, output)
                self.assertEqual(refused.exception.code, "privacy-unproven")
                refused, code = deployment.execute_migration_deployment(retry)
                self.assertEqual((code, refused["status"]), (5, "failed"), refused)
                self.assertIsNone(refused["deploymentEvidence"])
                self.assertFalse(retry_path.exists())
                self.assertEqual(output.read_bytes(), receipt_raw)
                self.assertEqual(locator.read_bytes(), binding_raw)
                self.assertEqual(snapshot(backup), row["before"])
                self.assertEqual(snapshot(held), row["before"])
                self.assertEqual(snapshot(target), row["after"])
                self.assertEqual(native_file_acl(member), widened_acl)

    @unittest.skipUnless(os.name == "nt", "requires native Windows package backup ACLs")
    def test_windows_bound_deployment_refuses_unproven_package_backup(self):
        from sbtd_migration_files import backup_reference
        from tests.test_sbtd_retirement import native_file_acl

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            operation, target, vault = self._windows_bound_package(base)
            before, live = snapshot(target), target.stat()
            backup = vault / "recorded-original"
            source = {"path": str(target), "state": before}
            backup_reference(source, backup, private_root=vault, windows_private_tree=True)
            member = backup / "nested/notes.txt"
            acl = native_file_acl(member, world_rights="ReadAttributes")
            original, copied = backup.stat(), member.stat()

            with self.assertRaises(contracts.ContractError) as refused:
                backup_reference(source, backup, private_root=vault, windows_private_tree=True)
            self.assertEqual(refused.exception.code, "privacy-unproven")
            result = deployment.execute_resource(
                operation, expected=before, root=base, private_root=vault, backup_path=backup,
                guard_replacement_backup=True,
                before_withdrawal=lambda: self.fail("an unproven backup reached live withdrawal"),
            )
            self.assertEqual((result["status"], result["backup_ref"], result["after"]), ("blocked", None, before), result)
            self.assertEqual(snapshot(backup), before)
            self.assertEqual(snapshot(target), before)
            self.assertEqual(native_file_acl(member), acl)
            self.assertTrue(os.path.samestat(backup.stat(), original))
            self.assertTrue(os.path.samestat(member.stat(), copied))
            self.assertTrue(os.path.samestat(target.stat(), live))
            self.assertFalse(backup.with_name("recorded-original.withdrawn").exists())

    @unittest.skipUnless(os.name == "nt", "requires native Windows DACL creation")
    def test_windows_bound_smoke_shadow_is_private_before_copy(self):
        import shutil

        import sbtd_migration_files as files
        from onboard import project_scaffold_conflict
        from sbtd_retirement_permissions import _current_user_sid

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            root, scratch = base / "project", base / "scratch"
            root.mkdir()
            with files._windows_private_creation(inheritable=False) as (attributes, _):
                files._windows_create_private_directory(scratch, attributes)
            files.require_private_directory(scratch)
            copied_members = set()
            copy = shutil.copyfileobj
            api = files._win32()

            def copy_after_privacy_proof(source, output):
                (shadow,) = tuple(scratch.iterdir())
                with (
                    files._win32_directory(shadow, files._READ_CONTROL) as holder,
                    _current_user_sid() as user,
                ):
                    self.assertTrue(files._win32_acl_private(holder, user, [], protected=True))
                    handle = api.msvcrt.get_osfhandle(output.fileno())
                    self.assertTrue(files._win32_acl_private(handle, user, [], protected=True))
                self.assertEqual(os.fstat(output.fileno()).st_size, 0)
                copied_members.update(path.name for path in shadow.iterdir())
                return copy(source, output)

            with mock.patch.dict(os.environ, _environment(HOME=str(base), USERPROFILE=str(base)), clear=True):
                image = Path(native_git_argv(root)[0])

                def git(*args):
                    subprocess.run(native_git_argv(root, *args, git=image), check=True, capture_output=True, timeout=10)

                git("init", "--quiet", "--template=")
                (root / ".gitignore").touch()
                (root / ".git/info").mkdir(exist_ok=True)
                (root / ".git/info/exclude").write_bytes(b"/.sbtd/\n")
                (root / ".sbtd").mkdir()
                (root / ".sbtd/developer").write_bytes(b"name=fixture\n")
                git("add", "--", ".gitignore")
                git("update-index", "--split-index")
                with mock.patch.object(shutil, "copyfileobj", side_effect=copy_after_privacy_proof):
                    self.assertIsNone(project_scaffold_conflict(root, True, smoke_scratch=scratch, git=image))
            self.assertIn("index", copied_members)
            self.assertTrue(any(name.startswith("sharedindex.") for name in copied_members))
            self.assertEqual(list(scratch.iterdir()), [])

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
    def test_darwin_bound_shadow_refuses_acls_before_writing_git_metadata(self):
        import shutil

        from onboard import project_scaffold_conflict
        from tests.test_sbtd_native_cleanup_privacy import _darwin_acl, _set_darwin_acl

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, scratch, home = (base / name for name in ("project", "scratch", "home"))
            for path in (root, scratch, home):
                path.mkdir(mode=0o700)
            env = _environment(HOME=str(home), USERPROFILE=str(home))
            with mock.patch.dict(os.environ, env, clear=True):
                image = Path(native_git_argv(root)[0])

                def git(*args):
                    subprocess.run(native_git_argv(root, *args, git=image), check=True, capture_output=True, timeout=10)

                git("init", "--quiet", "--template=")
                metadata = root / ".git"
                (root / ".gitignore").touch()
                (root / ".sbtd").mkdir()
                (root / ".sbtd/developer").write_bytes(b"name=fixture\n")
                (metadata / "info").mkdir(exist_ok=True)
                (metadata / "info/exclude").write_bytes(b"/.sbtd/\n")
                (metadata / "info/sparse-checkout").write_bytes(b"/*\n")
                git("config", "extensions.worktreeConfig", "true")
                git("config", "--worktree", "fixture.label", "test")
                git("add", "--", ".gitignore")
                git("update-index", "--split-index")
                shared = tuple(metadata.glob("sharedindex.*"))
                self.assertTrue(shared)
                for path in shared:
                    os.utime(path, (946684800, 946684800))
                index_times = {path: path.stat().st_mtime_ns for path in (metadata / "index", *shared)}
                original = snapshot(root)

                def inspect():
                    return project_scaffold_conflict(root, True, smoke_scratch=scratch, git=image)

                def assert_originals():
                    self.assertEqual(snapshot(root), original)
                    self.assertEqual({path: path.stat().st_mtime_ns for path in index_times}, index_times)
                    self.assertEqual(list(scratch.iterdir()), [])

                self.assertIsNone(inspect())
                assert_originals()
                refused = "Project installation targets could not be safely inspected."
                rule = "everyone allow readattr"
                with (
                    _darwin_acl(scratch, rule),
                    mock.patch.object(shutil, "copyfileobj", side_effect=AssertionError("copy before scratch proof")),
                ):
                    self.assertEqual(inspect(), refused)
                assert_originals()

                open_fd, mkdir, remove_tree = os.open, os.mkdir, shutil.rmtree
                for relative in ("commondir", "config.worktree", "index", shared[0].name, "info", "info/sparse-checkout"):
                    with self.subTest(destination=relative):
                        unproved = []
                        discarded = []

                        def grant_acl(path):
                            target = Path(path)
                            if target.is_relative_to(scratch) and target.parts[len(scratch.parts) + 1 :] == Path(relative).parts:
                                _set_darwin_acl(target, rule)
                                unproved.append(target)

                        def create_file(path, flags, *args, **kwargs):
                            fd = open_fd(path, flags, *args, **kwargs)
                            if flags & os.O_EXCL:
                                try:
                                    grant_acl(path)
                                except BaseException:
                                    os.close(fd)
                                    raise
                            return fd

                        def create_directory(path, *args, **kwargs):
                            mkdir(path, *args, **kwargs)
                            grant_acl(path)

                        def inspect_discarded(path):
                            for target in unproved:
                                discarded.append(list(target.iterdir()) if target.is_dir() else target.read_bytes())
                            remove_tree(path)

                        with (
                            mock.patch.object(os, "open", create_file),
                            mock.patch.object(os, "mkdir", create_directory),
                            mock.patch.object(shutil, "rmtree", inspect_discarded),
                        ):
                            self.assertEqual(inspect(), refused)
                        self.assertEqual(discarded, [[]] if relative == "info" else [b""])
                        assert_originals()

    def test_command_scope_excludes_survive_bound_deployment_without_other_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = _Batch(retirement_fixture_root(directory))
            batch.agents.unlink()
            (batch.root / ".gitignore").write_bytes(b".gitnexus/\n")
            cache = batch.root / ".trellis/operator-cache.bin"
            cache.write_bytes(b"\x00local cache\xff")
            excludes = batch.home / "operator's ignore file"
            rules = b"/.trellis/operator-cache.bin\n"
            excludes.write_bytes(rules)
            blank = batch.home / "unused-ignore"
            blank.touch()
            local = batch.root / "local-ignore"
            local.touch()
            included = batch.home / "not-a-git-config"
            included.write_bytes(b"[unclosed\n")
            with mock.patch.dict(os.environ, _environment(**batch.environment), clear=True):
                def git(*args):
                    subprocess.run(native_git_argv(batch.root, *args), check=True, capture_output=True, timeout=10)

                git("init", "--quiet", "--template=")
                git("config", "core.excludesFile", local.as_posix())
                git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "fixture")
                mode = "init-projects"
                count = {
                    "GIT_CONFIG_COUNT": "2",
                    "GIT_CONFIG_KEY_0": "core.excludesFile",
                    "GIT_CONFIG_VALUE_0": blank.as_posix(),
                    "GIT_CONFIG_KEY_1": "Core.ExcludesFile",
                    "GIT_CONFIG_VALUE_1": excludes.as_posix(),
                }
                with mock.patch.dict(os.environ, count):
                    manifest, applied = batch.apply(batch.plan(deployment_mode=mode), "plan")

                output = batch.evidence / "deployment.json"
                index = batch.home / "not-a-git-index"
                index.write_bytes(b"not an index\n")
                unrelated = {
                    "GIT_DIR": str(batch.home / "absent-git-dir"),
                    "GIT_INDEX_FILE": str(index),
                    "GIT_CONFIG_COUNT": "3",
                    "GIT_CONFIG_KEY_2": "include.path",
                    "GIT_CONFIG_VALUE_2": included.as_posix(),
                }
                before = snapshot(batch.root)
                with mock.patch.dict(os.environ, count | unrelated):
                    batch.load(manifest, applied, output, mode=mode)
                self.assertEqual(snapshot(batch.root), before)
                self.assertFalse(output.exists())

                local.write_bytes(rules)
                before = snapshot(batch.root)
                with mock.patch.dict(os.environ, count | {"GIT_CONFIG_VALUE_1": local.as_posix()}):
                    with self.assertRaises(contracts.ContractError) as refused:
                        batch.load(manifest, applied, output, mode=mode)
                self.assertEqual(refused.exception.code, "unsafe-path")
                self.assertEqual(snapshot(batch.root), before)
                self.assertFalse(output.exists())
                local.write_bytes(b"")

                git("config", "core.excludesFile", excludes.as_posix())
                with mock.patch.dict(os.environ, count):
                    with self.assertRaises(contracts.ContractError) as refused:
                        batch.load(manifest, applied, output, mode=mode)
                self.assertEqual(refused.exception.code, "unsafe-path")
                self.assertFalse(output.exists())
                git("config", "core.excludesFile", local.as_posix())

                quoted = excludes.as_posix().replace("'", r"'\''")
                parameters = f"'core.excludesFile'='{quoted}'"
                with mock.patch.dict(os.environ, GIT_CONFIG_PARAMETERS=parameters):
                    batch.load(manifest, applied, output, mode=mode)
                with mock.patch.dict(os.environ, count | unrelated | {
                    "GIT_CONFIG_VALUE_1": blank.as_posix(), "GIT_CONFIG_PARAMETERS": parameters,
                }):
                    context = batch.load(manifest, applied, output, mode=mode)
                    deployed, code = deployment.execute_migration_deployment(context)
                    self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                    verified, code = verify_migration(manifest, applied, output)
                    self.assertEqual((code, verified["status"]), (0, "verified"), verified)
                self.assertEqual(cache.read_bytes(), b"\x00local cache\xff")

    @unittest.skipUnless(os.name == "posix", "requires POSIX file modes")
    def test_project_rules_replacement_keeps_private_posix_mode(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from tests.test_sbtd_migration_plan import _sign_existing_approval

        for drift in (False, True):
            with self.subTest(mode_drift=drift), tempfile.TemporaryDirectory() as directory:
                batch = _Batch(Path(directory).resolve())
                block = b"<!-- TRELLIS:START -->\nlegacy routing\n<!-- TRELLIS:END -->\n"
                batch.agents.write_bytes(block)
                batch.agents.chmod(0o600)
                metadata = batch.root / ".trellis/.template-hashes.json"
                hashes = json.loads(metadata.read_bytes())
                hashes["hashes"]["AGENTS.md"] = hashlib.sha256(block).hexdigest()
                metadata.write_bytes(contracts.canonical_json_bytes(hashes))
                signer = Ed25519PrivateKey.generate()
                approval = batch.vault / "routing.json"
                approval.write_bytes(contracts.canonical_json_bytes({"schema_version": 1, "items": []}))
                _sign_existing_approval(approval, signer)
                with (
                    mock.patch.dict(os.environ, _environment(**batch.environment), clear=True),
                    mock.patch("sbtd_migration_plan._routing_approval_public_key", return_value=signer.public_key()),
                ):
                    mode = "init-projects"
                    plan = batch.plan(deployment_mode=mode, routing_approvals=approval)
                    manifest = batch.evidence / "plan.json"
                    manifest.write_bytes(contracts.canonical_json_bytes(plan))
                    receipt, code = apply_migration(manifest, confirmed=True, routing_approvals=approval)
                    self.assertEqual((code, receipt["status"]), (0, "applied"), receipt)
                    apply_id = receipt["migration"]["apply_receipt"]["apply_id"]
                    applied = batch.evidence / f"apply-{apply_id}.json"
                    self.assertEqual(stat.S_IMODE(batch.agents.stat().st_mode), 0o600)
                    output = batch.evidence / "deployment.json"
                    context = batch.load(manifest, applied, output, mode=mode)
                    real_install = deployment.install_reference

                    def install_with_mode_change(*args, before_publish, **kwargs):
                        def change_mode():
                            before_publish()
                            batch.agents.chmod(0o640)

                        return real_install(*args, before_publish=change_mode, **kwargs)

                    with mock.patch.object(
                        deployment, "install_reference", side_effect=install_with_mode_change
                    ) if drift else contextlib.nullcontext():
                        deployed, code = deployment.execute_migration_deployment(context)
                    if drift:
                        self.assertEqual((code, deployed["status"]), (5, "failed"), deployed)
                        self.assertEqual(batch.agents.read_bytes(), b"\n")
                        self.assertEqual(stat.S_IMODE(batch.agents.stat().st_mode), 0o640)
                    else:
                        self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                        self.assertEqual(batch.agents.read_bytes(), PROJECT_AGENTS_TEMPLATE.read_bytes())
                        self.assertEqual(stat.S_IMODE(batch.agents.stat().st_mode), 0o600)

    def _assert_direct_bound_smoke_refusal(self, root, code, stdout, stderr):
        self.assertEqual(code, 2, stdout or stderr)
        self.assertEqual(stderr, "")
        self.assertNotIn(_SMOKE_SCRIPT, stdout)
        report = json.loads(stdout)
        self.assertEqual(set(report), {"mode", "projects"})
        self.assertEqual(report["mode"], "check-projects")
        project, = report["projects"]
        self.assertEqual(set(project), {"projectRoot", "sbtd"})
        self.assertEqual(project["projectRoot"], str(root))
        state = project["sbtd"]
        self.assertEqual(
            (state["status"], state["legacyPresent"], state["activeTask"], state["bootstrapTask"]),
            ("blocked", None, None, None),
        )

    def test_direct_bound_smoke_rejects_home_project(self):
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            root, _, manifest, applied = _applied_retained_project(base)
            args = _migration_arguments(manifest, applied)
            _write_smoke_package(root)
            before = snapshot(base)
            for binding, expected in ((args, (0, "success")), ([], (2, "needs-user"))):
                checked = _run_cli(root, base / "home", binding)
                self.assertEqual(checked.returncode, expected[0], checked.stdout or checked.stderr)
                project, = json.loads(checked.stdout)["projects"]
                self.assertEqual(project["projectRoot"], str(root))
                self.assertEqual(project["sbtd"]["status"], expected[1])
                self.assertTrue(project["sbtd"]["legacyPresent"])
                self.assertEqual(project["playwright"]["scripts"], {"e2e": _SMOKE_SCRIPT})
            rejected = _run_cli(root, root, args)
            self._assert_direct_bound_smoke_refusal(root, rejected.returncode, rejected.stdout, rejected.stderr)
            self.assertEqual(snapshot(base), before)

    def test_direct_bound_smoke_refuses_before_optional_project_reads(self):
        import onboard

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            root, _, manifest, applied = _applied_retained_project(base / "selected")
            foreign, _, _, foreign_apply = _applied_retained_project(base / "other")
            home = base / "selected" / "home"
            context = _migration_arguments(manifest, applied)
            for project in (root, foreign):
                _write_smoke_package(project)
            optional_paths = {
                project / marker
                for project in (root, foreign)
                for marker in (
                    ".trellis", "package.json", "playwright.config.ts", "tests/e2e",
                    "components.json", "pyproject.toml",
                )
            }
            attempted = []

            # A sealed .trellis target is canonicalized while the manifest's
            # ownership is validated. Opening it or probing legacy presence
            # for diagnostics is different and must still be detected.
            def guard(access, *, canonicalize=False):
                def open_or_probe(path, *args, **kwargs):
                    candidate = Path(os.fsdecode(path))
                    if candidate in optional_paths and not (canonicalize and candidate.name == ".trellis"):
                        attempted.append(path)
                        raise OSError("refused smoke must not inspect fixture metadata")
                    return access(path, *args, **kwargs)
                return open_or_probe

            def cli(arguments, *, caller=home, as_json=True):
                argv = ["onboard", "check-projects", *arguments]
                if as_json:
                    argv.append("--json")
                with (
                    mock.patch.dict(os.environ, _environment(HOME=str(caller), USERPROFILE=str(caller)), clear=True),
                    mock.patch.object(sys, "argv", argv),
                    contextlib.redirect_stdout(io.StringIO()) as stdout,
                    contextlib.redirect_stderr(io.StringIO()) as stderr,
                ):
                    try:
                        code = onboard.main()
                    except SystemExit as exc:
                        code = exc.code
                return code, stdout.getvalue(), stderr.getvalue()

            before = snapshot(base)
            with (
                mock.patch.object(Path, "resolve", guard(Path.resolve, canonicalize=True)),
                mock.patch.object(Path, "lstat", guard(Path.lstat)),
                mock.patch.object(os, "open", guard(os.open)),
            ):
                selection = ["--projects-root", str(root)]
                for label, selected, caller, binding in (
                    ("protected home", root, root, context),
                    ("unbound root", foreign, home, context),
                    ("wrong apply", root, home, _migration_arguments(manifest, foreign_apply)),
                ):
                    with self.subTest(refusal=label):
                        self._assert_direct_bound_smoke_refusal(
                            selected, *cli(["--projects-root", str(selected), *binding], caller=caller),
                        )
                code, stdout, stderr = cli([*selection, *context], caller=root, as_json=False)
                self.assertEqual((code, stderr), (2, ""))
                self.assertIn("SBTD state: blocked", stdout)
                for omitted in ("Playwright", "React Bits", "Languages:", _SMOKE_SCRIPT):
                    self.assertNotIn(omitted, stdout)

                for label, arguments in (
                    ("omitted root", context),
                    ("empty root", ["--projects-root", "", *context]),
                    ("empty root list", ["--projects-root", ",", *context]),
                    ("multiple roots", ["--projects-root", f"{root},{foreign}", *context]),
                    ("duplicate roots", ["--projects-root", f"{root},{root}", *context]),
                    ("one evidence path", [*selection, *context[:2]]),
                    ("skip rules", [*selection, *context, "--skip-project-agents"]),
                ):
                    with self.subTest(refusal=label):
                        code, stdout, stderr = cli(arguments)
                        self.assertEqual((code, stdout), (2, ""))
                        self.assertIn("invalid arguments; use --help for supported syntax", stderr)
            self.assertEqual(attempted, [])
            self.assertEqual(snapshot(base), before)

    @unittest.skipUnless(os.name == "nt", "requires native Windows USERPROFILE resolution")
    def test_windows_direct_bound_smoke_rejects_distinct_userprofile_project(self):
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            root, _, manifest, applied = _applied_retained_project(base)
            home = base / "home"
            _write_smoke_package(root)
            before = snapshot(base)
            rejected = subprocess.run(
                onboard_cli_smoke_command(root) + _migration_arguments(manifest, applied), cwd=home,
                env=_environment(HOME=str(home), USERPROFILE=str(root), PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1"),
                check=False, capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            self._assert_direct_bound_smoke_refusal(root, rejected.returncode, rejected.stdout, rejected.stderr)
            self.assertEqual(snapshot(base), before)

    def test_sealed_package_encodes_nested_entries_and_keeps_source_bytes(self) -> None:
        from sbtd_migration_files import require_private_directory

        package = deployment._PACKAGE
        source_state = snapshot(package)
        binding = deployment._skill_projection_binding(package, source_state)
        self.assertEqual(binding["layout"], "package")
        self.assertNotEqual(binding["state"], source_state)
        home = package / "templates/skills/home/SKILL.md"
        stable = package / "assets/external-skills/stable/skills/tdd/SKILL.md"
        pins = package / "assets/external-skills/stable/MANIFEST.json"
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            vault = require_private_directory(base / "vault", create=True)
            skills = base / "skills"
            target = skills / "sbtd-workflow-onboard"
            operation = {
                "phase": "deploy",
                "resource_id": "package",
                "operation_id": "package-op",
                "dependent_projects": [],
                "target": str(target),
                "selector": "whole-resource",
                "change": {
                    "kind": "copy-directory",
                    "source_ref": {"path": str(package), "state": source_state},
                    "projection": binding,
                },
            }
            result = deployment.execute_resource(
                operation, expected=snapshot(target), root=skills, private_root=vault,
                backup_path=vault / "package-backup",
            )
            self.assertEqual(result["status"], "succeeded", result)
            self.assertEqual(result["after"], binding["state"])
            self.assertEqual(snapshot(package), source_state)
            self.assertEqual((target / "SKILL.md").read_bytes(), (package / "SKILL.md").read_bytes())
            self.assertFalse((target / "templates/skills/home/SKILL.md").exists())
            self.assertEqual((target / "templates/skills/home/SKILL.md.sbtd-template").read_bytes(), home.read_bytes())
            self.assertFalse((target / "assets/external-skills/stable/skills/tdd/SKILL.md").exists())
            self.assertEqual(
                (target / "assets/external-skills/stable/skills/tdd/SKILL.md.sbtd-template").read_bytes(),
                stable.read_bytes(),
            )
            self.assertEqual((target / "assets/external-skills/stable/MANIFEST.json").read_bytes(), pins.read_bytes())
            self.assertEqual(home.read_bytes(), (package / "templates/skills/home/SKILL.md").read_bytes())
            self.assertFalse(list(vault.glob(".sbtd-skill-projection-*")))

            skill_source = package / "templates/skills/home"
            skill_state = snapshot(skill_source)
            self.assertIsNone(deployment._skill_projection_binding(skill_source, skill_state))
            skill_target = skills / "home"
            skill = deployment.execute_resource(
                {
                    "phase": "deploy",
                    "resource_id": "home",
                    "operation_id": "home-op",
                    "dependent_projects": [],
                    "target": str(skill_target),
                    "selector": "whole-resource",
                    "change": {"kind": "copy-directory", "source_ref": {"path": str(skill_source), "state": skill_state}},
                },
                expected=snapshot(skill_target), root=skills, private_root=vault,
                backup_path=vault / "home-backup",
            )
            self.assertEqual(skill["status"], "succeeded", skill)
            self.assertEqual((skill_target / "SKILL.md").read_bytes(), (skill_source / "SKILL.md").read_bytes())
            self.assertFalse((skill_target / "SKILL.md.sbtd-template").exists())

    def test_projection_decodes_inside_package_and_refuses_a_physical_lie(self) -> None:
        from sbtd_migration_files import require_private_directory

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            package = base / "package"
            encoded = package / "nested"
            encoded.mkdir(parents=True)
            (package / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\n")
            (encoded / "SKILL.md.sbtd-template").write_bytes(b"---\nname: home\n---\n")
            (encoded / "notes.txt").write_bytes(b"kept\n")
            vault = require_private_directory(base / "vault", create=True)
            skills = base / "skills"
            target = skills / "home"
            with mock.patch.object(deployment, "_PACKAGE", package):
                state = snapshot(encoded)
                binding = deployment._skill_projection_binding(encoded, state)
                self.assertEqual(binding["layout"], "skill")
                result = deployment.execute_resource(
                    {
                        "phase": "deploy",
                        "resource_id": "decoded",
                        "operation_id": "decoded-op",
                        "dependent_projects": [],
                        "target": str(target),
                        "selector": "whole-resource",
                        "change": {
                            "kind": "copy-directory",
                            "source_ref": {"path": str(encoded), "state": state},
                            "projection": binding,
                        },
                    },
                    expected=snapshot(target), root=skills, private_root=vault,
                    backup_path=vault / "decoded-backup",
                )
            self.assertEqual(result["status"], "succeeded", result)
            self.assertEqual((target / "SKILL.md").read_bytes(), b"---\nname: home\n---\n")
            self.assertFalse((target / "SKILL.md.sbtd-template").exists())
            self.assertEqual((target / "notes.txt").read_bytes(), b"kept\n")
            self.assertEqual((encoded / "SKILL.md.sbtd-template").read_bytes(), b"---\nname: home\n---\n")

            physical = base / "physical"
            physical.mkdir()
            (physical / "nested").mkdir()
            (physical / "nested" / "SKILL.md").write_bytes(b"plain\n")
            physical_state = snapshot(physical)
            lied = {
                "layout": "package",
                "state": {"type": "directory", "checksum": "a" * 64},
            }
            before = snapshot(skills)
            refused = deployment.execute_resource(
                {
                    "phase": "deploy",
                    "resource_id": "lied",
                    "operation_id": "lied-op",
                    "dependent_projects": [],
                    "target": str(skills / "lied"),
                    "selector": "whole-resource",
                    "change": {
                        "kind": "copy-directory",
                        "source_ref": {"path": str(physical), "state": physical_state},
                        "projection": lied,
                    },
                },
                expected={"type": "absent", "checksum": None}, root=skills, private_root=vault,
                backup_path=vault / "lied-backup",
            )
            self.assertEqual(refused["status"], "blocked", refused)
            self.assertFalse((skills / "lied").exists())
            self.assertEqual(snapshot(skills), before)
            self.assertTrue((physical / "nested" / "SKILL.md").is_file())

            with self.assertRaises(contracts.ContractError) as archived:
                contracts._reject_archived_skill_projection({
                    "tool_versions": {"graft": contracts.ARCHIVED_GRAFT_PIN},
                    "projects": [],
                    "shared_operations": [{
                        "change": {"kind": "copy-directory", "projection": lied},
                    }],
                })
            self.assertEqual(archived.exception.code, "ownership-conflict")
            contracts._reject_archived_skill_projection({
                "tool_versions": {"graft": contracts.ARCHIVED_GRAFT_PIN},
                "projects": [],
                "shared_operations": [{
                    "change": {
                        "kind": "copy-directory",
                        "source_ref": {"path": str(physical), "state": physical_state},
                    },
                }],
            })
