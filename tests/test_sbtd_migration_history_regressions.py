"""Consumer regressions for ordinary Git and read-only rc.2 evidence."""
from __future__ import annotations

import base64
import hashlib
import os
import py_compile
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import test_sbtd_migration_plan as plan_fixture
from tests.test_sbtd_migration_rc3_graft import _stage_result, _verify, build_completed_historical

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import onboard_contracts as contracts
from onboard import native_git_argv, project_git_environment
from sbtd_deployment import validate_deployment_declarations
from sbtd_migration import _backup_sources, _prepare_backup_parent, apply_migration, runtime_versions
from sbtd_migration_files import _private_sibling, backup_reference, snapshot
from sbtd_migration_plan import plan_migration


def _load(path, kind):
    return contracts.load_document(path.read_bytes(), kind)


def _seal(path, kind, payload):
    document = contracts.seal_document(kind, payload)
    path.write_bytes(contracts.canonical_json_bytes(document))
    return document


def _ref(path):
    return {"path": str(path), "state": snapshot(path)}


def _bind_signed_global_predecessor(built, role):
    """Add the rc.2 apply-only parent's signed routing and exact successor bindings."""
    manifest = _load(built["manifest_path"], "manifest")["payload"]
    evidence = manifest["successor"]
    parent_path = Path(evidence["manifest_ref"]["path"])
    receipt_path = Path(evidence["apply_receipt_ref"]["path"])
    parent = _load(parent_path, "manifest")["payload"]
    original_apply = _load(receipt_path, "apply_receipt")["payload"]
    vault = Path(parent["backup_root"])
    if role == "codex-global":
        home = Path(built["environment"]["CODEX_HOME"])
        target = home / "AGENTS.md"
        scope_kind = "codex-home"
    else:
        home = Path(built["environment"]["HOME"]) / ".omp/profiles/night"
        target = home / "agent/AGENTS.md"
        scope_kind = "omp-home"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"# Prior routing rules\n")
    pause = (plan_fixture.SCRIPTS.parent / "assets/migration-paused-agents.txt").read_bytes()
    candidate = vault / "approved-global-agents.md"
    candidate.write_bytes(pause + b"\n# Approved maintenance rules\n")
    item = {"role": role, "target_path": str(target), "before": snapshot(target),
            "candidate_ref": _ref(candidate), "basis": "Isolated archival approval"}
    key = Ed25519PrivateKey.generate()
    approval = {"schema_version": 1, "items": [item]}
    approval["signature"] = base64.b64encode(key.sign(contracts.canonical_json_bytes(approval))).decode("ascii")
    approval_path = vault / "global-routing-approval.json"
    approval_path.write_bytes(contracts.canonical_json_bytes(approval))
    built["routing_public"] = vault / "routing-test.pub"
    built["routing_public"].write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    parent["routing_approvals"] = _ref(approval_path)
    dependents = sorted(map(str, built["roots"]))
    scope = {"kind": scope_kind, "path": str(home), "dependent_projects": dependents}
    parent["shared_roots"].append(scope)
    manifest["shared_roots"].append(scope)
    rid = contracts.resource_id("markdown", str(target))
    selector = "approved-routing-replacement"
    oid = contracts.operation_id("apply", rid, selector)
    operation = {
        "phase": "apply", "resource_id": rid, "operation_id": oid, "owner_kind": "markdown",
        "target": str(target), "selector": selector,
        "change": {"kind": "copy-file", "source_ref": item["candidate_ref"]},
        "ownership": {"kind": "approved-candidate", "role": role,
                      "approval_ref": parent["routing_approvals"], "reference": item["candidate_ref"]},
        "dependent_projects": dependents, "before_requirement": {"kind": "state", "state": item["before"]},
    }
    parent["shared_operations"].append(operation)
    for project in parent["projects"]:
        project["shared_operation_ids"].append(oid)
    original = _seal(parent_path, "manifest", parent)
    _backup_sources(original)
    backup = vault / original["manifest_id"] / "apply" / rid
    _prepare_backup_parent(backup, vault)
    preserved = backup_reference(_ref(target), backup, private_root=vault)
    target.write_bytes(candidate.read_bytes())
    result = _stage_result(operation, item["before"], snapshot(target), preserved)
    original_apply["manifest_id"] = original["manifest_id"]
    original_apply["shared_results"].append(result)
    for project in original_apply["projects"]:
        project["shared_operation_ids"].append(oid)
    applied = _seal(receipt_path, "apply_receipt", original_apply)
    evidence.update(manifest_id=original["manifest_id"], apply_id=applied["apply_id"],
                    manifest_ref=_ref(parent_path), apply_receipt_ref=_ref(receipt_path))
    evidence["apply_results"].append(result)
    successor = _seal(built["manifest_path"], "manifest", manifest)
    _backup_sources(successor)
    apply_payload = _load(built["apply_path"], "apply_receipt")["payload"]
    receipt = _seal(built["apply_path"], "apply_receipt", {**apply_payload, "manifest_id": successor["manifest_id"]})
    deploy_payload = _load(built["deployment_path"], "deployment_evidence")["payload"]
    _seal(built["deployment_path"], "deployment_evidence", {
        **deploy_payload, "manifest_id": successor["manifest_id"], "apply_id": receipt["apply_id"],
    })
    built["attestation"] = None
    return target


class OperatorHandoffPolicyTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "requires a native POSIX Git wrapper")
    def test_operator_index_blocks_plan_and_apply_of_absent_tracked_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            scratch = base / "scratch"
            scratch.mkdir()
            fixture = plan_fixture.MigrationHistoricBranchHandoffTests()
            home = base / "home"
            environment = project_git_environment(
                {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "USERPROFILE": str(home),
                 "TMPDIR": str(scratch)}, smoke=True,
            )
            with mock.patch.dict(os.environ, environment, clear=True):
                project, vault, home, items, sources, head = fixture.fixture(base)
                target, _ = fixture.approve(project, vault, items, sources, head)
                decisions = plan_fixture._decisions(vault, items)
                image = native_git_argv(project)[0]
                tools = base / "bin"
                tools.mkdir()
                shim = tools / "git"
                shim.write_bytes(b'#!/bin/sh\nexport GIT_INDEX_FILE="$FIXTURE_INDEX"\nexec "$FIXTURE_GIT" "$@"\n')
                shim.chmod(0o700)
                index = base / "selected-index"
                with plan_fixture._home_env(home):
                    manifest = plan_migration([project], vault, "fixture", decisions, tool_versions=runtime_versions())
                    manifest_path = vault / "handoff-plan.json"
                    manifest_path.write_bytes(contracts.canonical_json_bytes(manifest))
                    target.parent.mkdir(parents=True)
                    target.write_bytes(b"Previously staged path\n")
                    subprocess.run(
                        [image, "-C", str(project), "add", "-f", "--", str(target)],
                        env={**os.environ, "GIT_INDEX_FILE": str(index)}, check=True, capture_output=True,
                    )
                    target.unlink()
                    before = snapshot(base)
                    with mock.patch.dict(os.environ, {
                        "PATH": os.pathsep.join((str(tools), environment["PATH"])),
                        "FIXTURE_GIT": image, "FIXTURE_INDEX": str(index),
                    }):
                        with self.assertRaises(contracts.ContractError) as plan:
                            plan_migration([project], vault, "fixture", decisions, tool_versions=runtime_versions())
                        with self.assertRaises(contracts.ContractError) as apply:
                            apply_migration(manifest_path, confirmed=True, no_routing_approvals=True)
                    self.assertEqual((plan.exception.code, apply.exception.code), ("private-scope", "private-scope"))
                    self.assertFalse(target.exists())
                    self.assertEqual(snapshot(base), before)

    def test_bound_handoff_uses_shadow_split_index_without_refreshing_live_metadata(self):
        from sbtd_deployment_smoke import require_project_git_scopes
        from sbtd_migration_plan import validate_legacy_inputs
        from tests.retirement_fixture import retirement_fixture_root

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scratch = _private_sibling(base, "scratch-")
            environment = {
                key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "PATHEXT") if key in os.environ
            }
            environment.update(
                HOME=str(base), USERPROFILE=str(base), TMPDIR=str(scratch), TEMP=str(scratch), TMP=str(scratch),
            )
            fixture = plan_fixture.MigrationHistoricBranchHandoffTests()
            with (
                mock.patch.dict(os.environ, project_git_environment(environment, smoke=True), clear=True),
                mock.patch.object(tempfile, "tempdir", str(scratch)),
            ):
                project, vault, home, items, sources, head = fixture.fixture(base)
                target, _ = fixture.approve(project, vault, items, sources, head)
                decisions = plan_fixture._decisions(vault, items)
                with plan_fixture._home_env(home):
                    manifest = plan_migration([project], vault, "fixture", decisions, tool_versions=runtime_versions())
                    image = require_project_git_scopes((project,))

                    def git(*args):
                        subprocess.run(native_git_argv(project, *args, git=image), check=True, capture_output=True)

                    git("add", "-f", "--", plan_fixture.PLATFORM_REL)
                    git("update-index", "--split-index")
                    metadata = project / ".git"
                    for tracked in (False, True):
                        with self.subTest(tracked=tracked):
                            if tracked:
                                target.parent.mkdir(parents=True)
                                target.write_bytes(b"Previously staged handoff\n")
                                git("add", "-f", "--", str(target))
                                target.unlink()
                            shared = tuple(metadata.glob("sharedindex.*"))
                            self.assertTrue(shared)
                            for path in shared:
                                os.utime(path, (946684800, 946684800))
                            before = {path: path.stat().st_mtime_ns for path in (metadata / "index", *shared)}
                            if tracked:
                                with self.assertRaises(contracts.ContractError) as rejected:
                                    validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
                                self.assertEqual(rejected.exception.code, "private-scope")
                            else:
                                validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
                            self.assertEqual({path: path.stat().st_mtime_ns for path in before}, before)
                            self.assertFalse(target.exists())
                            self.assertEqual(list(scratch.iterdir()), [])


    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACL inheritance")
    def test_darwin_bound_inventory_and_handoff_refuse_acl_on_fresh_shadow(self):
        import sbtd_migration_plan as migration_plan
        from sbtd_deployment_smoke import require_project_git_scopes
        from tests.test_sbtd_native_cleanup_privacy import _darwin_acl

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            shared_temp = base / "shared-temp"
            shared_temp.mkdir()
            shared_temp.chmod(0o1777)
            environment = project_git_environment(
                {"PATH": os.environ.get("PATH", ""), "HOME": str(base), "TMPDIR": str(shared_temp)},
                smoke=True,
            )
            fixture = plan_fixture.MigrationHistoricBranchHandoffTests()
            with (
                mock.patch.dict(os.environ, environment, clear=True),
                mock.patch.object(tempfile, "tempdir", str(shared_temp)),
            ):
                project, vault, home, items, sources, head = fixture.fixture(base)
                target, _ = fixture.approve(project, vault, items, sources, head)
                decisions = plan_fixture._decisions(vault, items)
                with plan_fixture._home_env(home):
                    manifest = plan_migration([project], vault, "fixture", decisions, tool_versions=runtime_versions())
                    image = require_project_git_scopes((project,))
                    for args in (("add", "-f", "--", plan_fixture.PLATFORM_REL), ("update-index", "--split-index")):
                        subprocess.run(native_git_argv(project, *args, git=image), check=True, capture_output=True, timeout=10)
                    metadata = project / ".git"
                    shared = tuple(metadata.glob("sharedindex.*"))
                    self.assertTrue(shared)
                    for path in shared:
                        os.utime(path, (946684800, 946684800))
                    times = {path: path.stat().st_mtime_ns for path in (metadata / "index", *shared)}
                    original, retained = snapshot(project), snapshot(vault)

                    # A shared OS temp parent need not be private if its new child is.
                    with _darwin_acl(shared_temp, "everyone allow readattr"):
                        migration_plan.validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
                    tracked = migration_plan._bound_inventory_tracked
                    for phase in (".trellis", "docs/handoffs"):
                        with self.subTest(consumer=phase):
                            def read_tracked(root, relative, **kwargs):
                                if relative != phase:
                                    return tracked(root, relative, **kwargs)
                                with (
                                    _darwin_acl(shared_temp, "everyone allow readattr,file_inherit,directory_inherit"),
                                    mock.patch.object(shutil, "copyfileobj", side_effect=AssertionError("copy before shadow proof")),
                                ):
                                    return tracked(root, relative, **kwargs)

                            with (
                                mock.patch.object(migration_plan, "_bound_inventory_tracked", read_tracked),
                                self.assertRaises(contracts.ContractError) as refused,
                            ):
                                migration_plan.validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
                            self.assertEqual(refused.exception.code, "privacy-unproven")
                            self.assertEqual(snapshot(project), original)
                            self.assertEqual(snapshot(vault), retained)
                            self.assertEqual({path: path.stat().st_mtime_ns for path in times}, times)
                            self.assertFalse(target.exists())
                            self.assertEqual(list(shared_temp.iterdir()), [])


def _at_ignore_destination_creation(scratch, relative, probe):
    real_open = os.open

    def observe_open(name, flags, mode=0o777, *, dir_fd=None):
        def create():
            return real_open(name, flags, mode, dir_fd=dir_fd)

        path = Path(os.fsdecode(name))
        if flags & os.O_CREAT and path.name == relative.name:
            for tree in scratch.iterdir():
                target = tree / relative
                if path == target or (
                    dir_fd is not None and not path.is_absolute() and target.parent.is_dir()
                    and os.path.samestat(os.fstat(dir_fd), target.parent.stat())
                ):
                    return probe(target, create)
        return create()

    return mock.patch.object(os, "open", side_effect=observe_open)


class HandoffIgnoreReplayTests(unittest.TestCase):
    def setUp(self):
        from tests.retirement_fixture import retirement_fixture_root

        self.base = retirement_fixture_root(self.enterContext(tempfile.TemporaryDirectory()))
        self.scratch = _private_sibling(self.base, "scratch-")
        environment = {
            key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "PATHEXT") if key in os.environ
        }
        environment.update(
            HOME=str(self.base), USERPROFILE=str(self.base),
            TMPDIR=str(self.scratch), TEMP=str(self.scratch), TMP=str(self.scratch),
        )
        self.enterContext(mock.patch.dict(os.environ, project_git_environment(environment, smoke=True), clear=True))
        fixture = plan_fixture.MigrationHistoricBranchHandoffTests()
        self.project, self.vault, home, items, sources, head = fixture.fixture(self.base / "réplay, inputs")
        self.target, _ = fixture.approve(self.project, self.vault, items, sources, head)
        self.decisions = plan_fixture._decisions(self.vault, items)
        self.enterContext(plan_fixture._home_env(home))
        self.rules = {
            Path(".gitignore"): b"# Synthetic root policy\n",
            Path("docs/.gitignore"): b"/fixture-doc.note\n",
            Path("docs/handoffs/.gitignore"): b"/fixture-handoff.note\n",
        }
        for relative, content in self.rules.items():
            plan_fixture._write(self.project / relative, content)

    def plan(self, *other_roots):
        return plan_migration(
            [self.project, *other_roots], self.vault, "fixture", self.decisions, tool_versions=runtime_versions(),
        )

    def git_config(self, *arguments):
        subprocess.run(
            native_git_argv(self.project, "config", *arguments),
            check=True, capture_output=True, timeout=10,
        )

    def test_bound_handoff_replay_keeps_nested_ignore_precedence_with_git_overrides(self):
        from sbtd_deployment_smoke import require_project_git_scopes
        from sbtd_migration_plan import validate_legacy_inputs

        self.git_config("--local", "extensions.worktreeConfig", "true")
        self.git_config("--local", "core.ignoreCase", "true")
        self.git_config("--worktree", "core.ignoreCase", "false")
        manifest = self.plan()
        manifest_path = self.vault / "handoff-plan.json"
        manifest_path.write_bytes(contracts.canonical_json_bytes(manifest))
        image = require_project_git_scopes((self.project,))
        metadata = self.project / ".git"
        overrides = dict(
            GIT_DIR=str(metadata), GIT_COMMON_DIR=str(metadata),
            GIT_WORK_TREE=str(self.project), GIT_INDEX_FILE=str(metadata / "index"),
        )
        docs_ignore = self.project / "docs/.gitignore"
        # A deeper rule can override the planned directory exclusion. Protecting
        # only the approved file does not protect the directory.
        (self.project / "docs/handoffs/.gitignore").write_bytes(f"/{self.target.name}\n".encode())
        cases = (
            ("false", self.rules[Path("docs/.gitignore")], False),
            ("false", b"!/HANDOFFS/\n", False),
            ("true", b"!/HANDOFFS/\n", True),
            ("true", b"!/handoffs/\n/HANDOFFS/\n", False),
            ("false", b"!/handoffs/\n", True),
        )
        for ignore_case, rule, blocked in cases:
            with self.subTest(ignore_case=ignore_case, rule=rule):
                self.git_config("--worktree", "core.ignoreCase", ignore_case)
                docs_ignore.write_bytes(rule)
                before = snapshot(self.base)
                with mock.patch.dict(os.environ, overrides):
                    if blocked:
                        with self.assertRaises(contracts.ContractError) as error:
                            validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
                        self.assertEqual(error.exception.code, "private-scope")
                    else:
                        validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
                if blocked:
                    with self.assertRaises(contracts.ContractError) as error:
                        apply_migration(manifest_path, confirmed=True, no_routing_approvals=True)
                    self.assertEqual(error.exception.code, "private-scope")
                self.assertFalse(self.target.exists())
                self.assertEqual(snapshot(self.base), before)
                self.assertEqual(list(self.scratch.iterdir()), [])

    def test_inherited_ignore_case_requires_protection_in_both_modes(self):
        from sbtd_deployment_smoke import require_project_git_scopes
        from sbtd_migration_plan import validate_legacy_inputs

        self.git_config("--local", "core.ignoreCase", "false")
        self.git_config("--local", "--unset", "core.ignoreCase")
        manifest = self.plan()
        manifest_path = self.vault / "handoff-plan.json"
        manifest_path.write_bytes(contracts.canonical_json_bytes(manifest))
        image = require_project_git_scopes((self.project,))
        inherited = self.base / "fixture.gitconfig"
        docs_ignore = self.project / "docs/.gitignore"
        for case, rule, settings in (
            ("true", b"!/HANDOFFS/\n", {"GIT_CONFIG_GLOBAL": str(inherited)}),
            ("false", b"!/handoffs/\n/HANDOFFS/\n",
             {"GIT_CONFIG_SYSTEM": str(inherited), "GIT_CONFIG_NOSYSTEM": "0"}),
        ):
            inherited.write_bytes(f"[core]\n\tignoreCase = {case}\n".encode("ascii"))
            docs_ignore.write_bytes(rule)
            before = snapshot(self.base)
            with self.subTest(ignore_case=case), mock.patch.dict(os.environ, settings):
                ordinary = subprocess.run(
                    native_git_argv(self.project, "config", "--type=bool", "--get", "core.ignoreCase", git=image),
                    check=True, capture_output=True, timeout=10,
                )
                self.assertEqual(ordinary.stdout.strip(), case.encode("ascii"))
                with self.assertRaises(contracts.ContractError) as plan:
                    self.plan()
                with self.assertRaises(contracts.ContractError) as bound:
                    validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
                with self.assertRaises(contracts.ContractError) as apply:
                    apply_migration(manifest_path, confirmed=True, no_routing_approvals=True)
                self.assertEqual(
                    (plan.exception.code, bound.exception.code, apply.exception.code),
                    ("private-scope", "private-scope", "private-scope"),
                )
            self.assertFalse(self.target.exists())
            self.assertEqual(snapshot(self.base), before)
            self.assertEqual(list(self.scratch.iterdir()), [])

        docs_ignore.write_bytes(self.rules[Path("docs/.gitignore")])
        inherited.write_bytes(b"[core]\n\tignoreCase = true\n")
        with mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(inherited)):
            receipt, code = apply_migration(manifest_path, confirmed=True, no_routing_approvals=True)
        self.assertEqual(code, 0, receipt)
        self.assertEqual(self.target.read_bytes(), (self.vault / "handoff-alpha.md").read_bytes())
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_ambient_excludes_do_not_protect_migration_handoffs(self):
        from sbtd_deployment_smoke import require_project_git_scopes
        from sbtd_migration_plan import validate_legacy_inputs

        manifest = self.plan()
        manifest_path = self.vault / "handoff-plan.json"
        manifest_path.write_bytes(contracts.canonical_json_bytes(manifest))
        image = require_project_git_scopes((self.project,))
        (self.project / "docs/.gitignore").write_bytes(b"!/handoffs/\n")
        user_config = self.base / "operator-config"
        plan_fixture._write(user_config / "git/ignore", b"/docs/\n")
        before = snapshot(self.base)
        with mock.patch.dict(os.environ, XDG_CONFIG_HOME=str(user_config)):
            with self.assertRaises(contracts.ContractError) as plan:
                self.plan()
            with self.assertRaises(contracts.ContractError) as apply:
                apply_migration(manifest_path, confirmed=True, no_routing_approvals=True)
            with self.assertRaises(contracts.ContractError) as bound:
                validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
        self.assertEqual(
            (plan.exception.code, apply.exception.code, bound.exception.code),
            ("private-scope", "private-scope", "private-scope"),
        )
        self.assertFalse(self.target.exists())
        self.assertEqual(snapshot(self.base), before)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_operator_handoff_replay_skips_misplaced_scratch_before_creation(self):
        from onboard import _git_scratch_parent
        from sbtd_migration_files import _windows_create_private_directory

        repository = self.base / ("main repository\nmetadata" if os.name == "posix" else "main repository")
        repository.mkdir()
        other_base = self.base / "second checkout"
        other_base.mkdir()
        other = other_base / "project"
        for args in (
            ("init", "--quiet", "--template="),
            (
                "-c", "user.name=fixture", "-c", "user.email=fixture@test", "-c", "commit.gpgsign=false",
                "commit", "--quiet", "--allow-empty", "-m", "synthetic fixture",
            ),
            ("worktree", "add", "--quiet", "-b", "selected", str(other)),
        ):
            subprocess.run(native_git_argv(repository, *args), check=True, capture_output=True, timeout=10)
        plan_fixture._base_tree(other_base)
        common = repository / ".git"
        admin = common / "worktrees" / other.name
        self.assertTrue(admin.is_dir())
        before = snapshot(self.base)

        def observe_creation(create):
            def checked(name, *args, **kwargs):
                destination = Path(os.fsdecode(name))
                self.assertFalse(destination.is_absolute() and any(
                    destination.is_relative_to(path) for path in (self.project, other, common)
                ))
                return create(name, *args, **kwargs)

            return checked

        for first, second in ((other, common), (self.project, admin)):
            with (
                self.subTest(first=first.name, second=second.name),
                mock.patch.dict(os.environ, TMPDIR=str(first), TEMP=str(second)),
                mock.patch.object(tempfile, "tempdir", str(first)),
                mock.patch.object(os, "mkdir", side_effect=observe_creation(os.mkdir)),
                mock.patch(
                    "sbtd_migration_files._windows_create_private_directory",
                    side_effect=observe_creation(_windows_create_private_directory),
                ),
            ):
                manifest = self.plan(other)
                self.assertIn(str(self.target), {
                    op["target"] for project in manifest["payload"]["projects"] for op in project["private_operations"]
                })
                self.assertEqual(snapshot(self.base), before)

        # No eligible alternative to the misplaced candidate.
        with (
            mock.patch("onboard._git_scratch_parent", side_effect=lambda excluded: _git_scratch_parent(excluded, common)),
            mock.patch.object(os, "mkdir", side_effect=AssertionError("scratch created before scope proof")),
            mock.patch(
                "sbtd_migration_files._windows_create_private_directory",
                side_effect=AssertionError("scratch created before scope proof"),
            ),
            self.assertRaises(contracts.ContractError) as error,
        ):
            self.plan(other)
        self.assertEqual(error.exception.code, "privacy-unproven")
        self.assertFalse(self.target.exists())
        self.assertEqual(snapshot(self.base), before)
        self.assertEqual(list(self.scratch.iterdir()), [])

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
    def test_darwin_handoff_replay_refuses_rule_and_placeholder_acls_before_bytes(self):
        from sbtd_deployment_smoke import require_project_git_scopes
        from sbtd_migration_plan import validate_legacy_inputs
        from tests.test_sbtd_native_cleanup_privacy import _darwin_acl, _set_darwin_acl

        self.git_config("--local", "core.ignoreCase", "true")
        manifest = self.plan()
        image = require_project_git_scopes((self.project,))
        before = snapshot(self.base)
        # A non-inherited ACL above the holder does not taint a private child.
        with _darwin_acl(self.scratch, "everyone allow readattr"):
            validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
        self.assertEqual(snapshot(self.base), before)
        placements = [*self.rules, Path(".git/HEAD"), Path(".git/config")]
        for relative in placements:
            with self.subTest(destination=relative):
                observed = []

                def deny(target, create):
                    fd = create()
                    try:
                        _set_darwin_acl(target, "everyone deny execute")
                        observed.append(os.dup(fd))
                    except BaseException:
                        os.close(fd)
                        raise
                    return fd

                try:
                    with (
                        _at_ignore_destination_creation(self.scratch, relative, deny),
                        self.assertRaises(contracts.ContractError) as error,
                    ):
                        validate_legacy_inputs(manifest, plan_fixture._reader, git=image)
                    self.assertEqual(error.exception.code, "privacy-unproven")
                    (destination,) = observed
                    self.assertEqual(os.fstat(destination).st_size, 0)
                    self.assertFalse(self.target.exists())
                    self.assertEqual(snapshot(self.base), before)
                    self.assertEqual(list(self.scratch.iterdir()), [])
                finally:
                    for fd in observed:
                        os.close(fd)


@unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
class RetainedIgnorePrivacyTests(unittest.TestCase):
    _ancestor = Path(".gitignore")
    _retained = Path(".trellis/scripts/nested/.gitignore")
    _ancestor_rule = b"/.trellis/ancestor-fixture.note\n"
    _retained_rules = b"/.gitignore\n/retained-fixture.note\n"

    def setUp(self):
        from tests.test_sbtd_migration_apply import legacy_project

        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        environment = project_git_environment(smoke=True)
        environment.update(HOME=str(self.base / "home"), USERPROFILE=str(self.base / "home"))
        environment.update({key: str(self.scratch) for key in ("TMPDIR", "TEMP", "TMP")})
        self.enterContext(mock.patch.dict(os.environ, environment, clear=True))

        def project_with_ignore_rules(base, name):
            root = legacy_project(base, name)
            (root / self._ancestor).write_bytes(self._ancestor_rule)
            (root / ".trellis/ancestor-fixture.note").write_bytes(b"synthetic ancestor input\n")
            nested = root / self._retained.parent
            nested.mkdir(parents=True)
            (root / self._retained).write_bytes(self._retained_rules)
            (nested / "retained-fixture.note").write_bytes(b"synthetic retained input\n")
            for args in (
                ("init", "--quiet", "--template="),
                (
                    "-c", "user.name=fixture", "-c", "user.email=fixture@test",
                    "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}",
                    "commit", "--quiet", "--allow-empty", "-m", "synthetic fixture",
                ),
            ):
                subprocess.run(native_git_argv(root, *args), check=True, capture_output=True)
            return root

        with mock.patch(
            "tests.test_sbtd_migration_apply.legacy_project", side_effect=project_with_ignore_rules,
        ):
            self.built = build_completed_historical(self.base, drift=False)
        for root in self.built["roots"]:
            (root / ".trellis").rename(self.base / f"withdrawn-{root.name}")

    def test_darwin_retained_ignore_replays_privately_outside_every_checkout(self):
        alpha, beta = self.built["roots"]
        (beta / "graft/INDEX.md").write_bytes(b"later synthetic drift\n")
        before = snapshot(self.base)
        real_run, real_mkdir = subprocess.run, os.mkdir

        def observe_mkdir(path, *args, **kwargs):
            created = Path(os.fsdecode(path))
            if created.is_absolute():
                self.assertFalse(any(created.is_relative_to(root) for root in (alpha, beta)))
            return real_mkdir(path, *args, **kwargs)

        for placement in ("ordinary", "checkout-roots"):
            with self.subTest(placement=placement):
                replayed = set()
                configured = (self.scratch, self.scratch, self.scratch) if placement == "ordinary" else (
                    beta, alpha, alpha / ".git",
                )
                expected_parent = self.scratch if placement == "ordinary" else Path("/tmp").resolve()

                def observe_git(argv, **kwargs):
                    environment = kwargs.get("env") or {}
                    if "check-ignore" in argv and (value := environment.get("GIT_WORK_TREE")):
                        tree = Path(value)
                        replayed.add(tree)
                        self.assertEqual(tree.parent, expected_parent)
                        self.assertIn(self._ancestor_rule, (tree / self._ancestor).read_bytes())
                        self.assertEqual((tree / self._retained).read_bytes(), self._retained_rules)
                        self.assertEqual(
                            {path.relative_to(tree) for path in tree.rglob("*") if path.is_file()},
                            {self._ancestor, self._retained},
                        )
                        for path in (tree, *tree.rglob("*")):
                            self.assertEqual(path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO), 0)
                    return real_run(argv, **kwargs)

                with (
                    mock.patch.dict(os.environ, dict(zip(("TMPDIR", "TEMP", "TMP"), map(str, configured)))),
                    mock.patch.object(os, "mkdir", side_effect=observe_mkdir),
                    mock.patch.object(subprocess, "run", side_effect=observe_git),
                ):
                    envelope, code = _verify(self.built)
                self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
                projects = envelope["migration"]["verification"]["payload"]["projects"]
                self.assertEqual({row["root"]: row["status"] for row in projects}, {
                    str(alpha): "not-verified", str(beta): "failed",
                })
                self.assertTrue(replayed)
                self.assertTrue(all(not tree.exists() for tree in replayed))
                self.assertEqual(snapshot(self.base), before)

    def _at_destination_creation(self, relative, probe):
        return _at_ignore_destination_creation(self.scratch, relative, probe)

    def test_darwin_retained_ignore_refuses_both_destination_acls_before_bytes(self):
        before = snapshot(self.base)
        for relative in (self._ancestor, self._retained):
            with self.subTest(destination=relative):
                observed = []

                def deny(target, create):
                    fd = create()
                    try:
                        observed.append(os.dup(fd))
                        subprocess.run(
                            ["/bin/chmod", "+a", "everyone deny execute", str(target)],
                            check=True, capture_output=True,
                        )
                    except BaseException:
                        os.close(fd)
                        raise
                    return fd

                try:
                    with self._at_destination_creation(relative, deny):
                        with self.assertRaises(contracts.ContractError) as error:
                            _verify(self.built)
                    self.assertEqual(error.exception.code, "privacy-unproven")
                    (destination,) = observed
                    self.assertEqual(os.fstat(destination).st_size, 0)
                    self.assertEqual(list(self.scratch.iterdir()), [])
                    self.assertEqual(snapshot(self.base), before)
                finally:
                    for fd in observed:
                        os.close(fd)

    def test_darwin_retained_ignore_refuses_unproven_directory_chain(self):
        from tests.test_sbtd_native_cleanup_privacy import _darwin_acl, _set_darwin_acl

        before = snapshot(self.base)
        with _darwin_acl(self.scratch, "everyone deny writeattr,file_inherit,directory_inherit"):
            with self.assertRaises(contracts.ContractError) as error:
                _verify(self.built)
            self.assertEqual(error.exception.code, "privacy-unproven")
            self.assertEqual(list(self.scratch.iterdir()), [])

        real_mkdir = os.mkdir
        denied = []

        def deny_directory(name, mode=0o777, *, dir_fd=None):
            real_mkdir(name, mode, dir_fd=dir_fd)
            if dir_fd is not None and name == "scripts":
                for tree in self.scratch.iterdir():
                    legacy = tree / ".trellis"
                    if legacy.is_dir() and os.path.samestat(os.fstat(dir_fd), legacy.stat()):
                        denied.append(legacy / name)
                        _set_darwin_acl(denied[-1], "everyone deny writeattr")
                        break

        with mock.patch.object(os, "mkdir", side_effect=deny_directory):
            with self.assertRaises(contracts.ContractError) as error:
                _verify(self.built)
        self.assertEqual(error.exception.code, "privacy-unproven")
        (parent,) = denied
        self.assertFalse((parent / "nested").exists())
        self.assertFalse(any(self.scratch.rglob(".gitignore")))
        self.assertEqual(snapshot(self.base), before)

    def test_darwin_retained_ignore_keeps_an_occupied_destination(self):
        before = snapshot(self.base)
        occupied = []
        marker = b"synthetic unowned content\n"

        def occupy(target, create):
            with target.open("xb") as stream:
                stream.write(marker)
            occupied.append((target, target.stat()))
            return create()

        with self._at_destination_creation(self._retained, occupy):
            with self.assertRaises(contracts.ContractError) as error:
                _verify(self.built)
        self.assertEqual(error.exception.code, "privacy-unproven")
        ((target, written),) = occupied
        self.assertTrue(os.path.samestat(written, target.stat()))
        self.assertEqual(target.read_bytes(), marker)
        self.assertEqual(snapshot(self.base), before)


class HistoricalVerifyBoundaryTests(unittest.TestCase):
    def test_cleaned_batch_reports_absence_and_independent_graft_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, codex_registration=True, retained_legacy_skills=True)
            manifest = _load(built["manifest_path"], "manifest")
            alpha, beta = built["roots"]
            (alpha / "graft/INDEX.md").write_bytes(b"changed graph\n")
            vault = Path(manifest["payload"]["backup_root"])
            # rc.2's vendor withdrawal leaves the apply originals and the
            # engine-owned shared Skill originals. No cleanup receipt is supplied.
            for root in (alpha, beta):
                (root / ".trellis").rename(base / f"withdrawn-{root.name}")
            for op in manifest["payload"]["shared_operations"]:
                if op["phase"] != "cleanup":
                    continue
                target = Path(op["target"])
                original = vault / manifest["manifest_id"] / "cleanup" / op["resource_id"]
                _prepare_backup_parent(original, vault)
                backup_reference(_ref(target), original, private_root=vault)
                target.rename(base / f"withdrawn-{target.name}")
            before = snapshot(base)
            with mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, built["archive_skill_trees"], clear=True):
                envelope, code = _verify(built)
            self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
            payload = envelope["migration"]["verification"]["payload"]
            projects = {row["root"]: row for row in payload["projects"]}
            self.assertEqual(projects[str(beta)]["status"], "not-verified")
            self.assertIn("does not prove cleanup", projects[str(beta)]["reason"])
            for root in (alpha, beta):
                candidate, = projects[str(root)]["cleanup_candidates"]
                self.assertEqual((candidate["target"], candidate["state"]["type"]), (str(root / ".trellis"), "absent"))
            self.assertEqual({row["state"]["type"] for row in payload["shared_cleanup_candidates"]}, {"absent"})
            rows = {row["target"]: row for row in payload["legacy_resources"]}
            self.assertEqual(rows[str(alpha / "graft")]["status"], "drifted")
            self.assertEqual(rows[str(beta / "graft")]["bytes"], "match")
            self.assertEqual(snapshot(base), before)

    def test_absent_legacy_tree_still_requires_its_sealed_private_original(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False, archived_successor=True)
            manifest = _load(built["manifest_path"], "manifest")
            root = built["roots"][0]
            trellis = root / ".trellis"
            original = (Path(manifest["payload"]["backup_root"]) / manifest["manifest_id"] / "originals"
                        / hashlib.sha256(str(trellis).encode()).hexdigest())
            trellis.rename(base / "withdrawn")
            envelope, code = _verify(built)
            self.assertEqual((code, envelope["status"]), (2, "not-verified"), envelope)
            for problem in ("missing", "changed"):
                with self.subTest(problem=problem):
                    if problem == "missing":
                        original.rename(base / "displaced-original")
                    else:
                        (base / "displaced-original").rename(original)
                        (original / ".developer").write_bytes(b"name=other\n")
                    before = snapshot(base)
                    with self.assertRaises(contracts.ContractError) as error:
                        _verify(built)
                    self.assertEqual(error.exception.code, "original-unavailable")
                    self.assertEqual(snapshot(base), before)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
    def test_darwin_apply_originals_parent_with_acl_is_not_trusted(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            built = build_completed_historical(base, drift=False)
            manifest = _load(built["manifest_path"], "manifest")
            (built["roots"][0] / ".trellis").rename(base / "withdrawn")
            originals = Path(manifest["payload"]["backup_root"]) / manifest["manifest_id"] / "originals"
            envelope, code = _verify(built)
            self.assertEqual((code, envelope["status"]), (2, "not-verified"), envelope)
            subprocess.run(
                ["/bin/chmod", "+a", "everyone allow list,search", str(originals)],
                check=True, capture_output=True,
            )
            try:
                with self.assertRaises(contracts.ContractError) as error:
                    _verify(built)
                self.assertEqual(error.exception.code, "privacy-unproven")
            finally:
                subprocess.run(["/bin/chmod", "-N", str(originals)], check=True, capture_output=True)

    def test_signed_routing_uses_archived_home_after_selector_changes(self):
        for role in ("codex-global", "omp-global"):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                built = build_completed_historical(base, drift=False, archived_successor=True)
                target = _bind_signed_global_predecessor(built, role)
                ambient = base / "selected-today"
                ambient.mkdir()
                (ambient / "AGENTS.md").write_bytes(b"# Unrelated account\n")
                built["environment"].update(CODEX_HOME=str(ambient), PI_CODING_AGENT_DIR=str(ambient))
                before = snapshot(base)
                envelope, code = _verify(built)
                self.assertEqual((code, envelope["status"]), (2, "not-verified"), envelope)
                rows = envelope["migration"]["verification"]["payload"]["legacy_resources"]
                self.assertEqual({row["target"] for row in rows}, {
                    str(root / name) for root in built["roots"] for name in ("AGENTS.md", "graft")
                })
                self.assertTrue(all(row["bytes"] == "match" for row in rows))
                self.assertTrue(target.read_bytes().endswith(b"# Approved maintenance rules\n"))
                self.assertEqual(snapshot(base), before)

    def test_full_tree_skill_digest_does_not_mask_rows_or_prove_release_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            source = base / "rc2-package"
            launcher = source / "scripts/sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# Inert archive fixture\n")
            rules = source / "templates/agents/AGENTS.global.md"
            rules.parent.mkdir(parents=True)
            rules.write_bytes(b"# Archived global rules\n")
            pristine = snapshot(source)["checksum"]
            py_compile.compile(str(launcher), doraise=True)
            built = build_completed_historical(base, codex_registration=True, omp_inherited_package=source, drift=True)
            target = built["installed"]
            # Even an exact ambient copy of the full tree is not a signed archive source.
            (built["old_package"] / "assets").rmdir()
            shutil.copytree(source, built["old_package"], dirs_exist_ok=True)
            self.assertNotEqual(snapshot(target)["checksum"], pristine)
            before = snapshot(base)
            payload = _load(built["manifest_path"], "manifest")["payload"]
            with (
                mock.patch.dict(contracts._ARCHIVED_FILES, built["archive_digests"]),
                mock.patch.dict(contracts._ARCHIVED_SKILL_TREES, {"sbtd-workflow-onboard": pristine}, clear=True),
            ):
                envelope, code = _verify(built)
                self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
                observed = envelope["migration"]["verification"]["payload"]
                self.assertTrue(all("pristine release" in row["reason"] for row in observed["projects"]))
                rows = {row["target"]: row for row in observed["legacy_resources"]}
                alpha, beta = built["roots"]
                self.assertEqual(rows[str(alpha / "graft")]["bytes"], "match")
                self.assertEqual(rows[str(beta / "graft")]["status"], "drifted")
                with self.assertRaises(contracts.ContractError) as strict:
                    validate_deployment_declarations(payload, readonly_legacy=True)
                self.assertEqual(strict.exception.code, "ownership-conflict")
            self.assertEqual(snapshot(base), before)
