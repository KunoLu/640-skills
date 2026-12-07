from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sbtd_migration_files as migration_files
import sbtd_trellis_uninstall as vendor_adapter
from onboard_contracts import ContractError
from sbtd_cleanup_legacy import apply_cleanup_legacy, plan_cleanup_legacy
from sbtd_cleanup_upgrade import check_cleanup_tree, create_cleanup_original, observe_cleanup_tree
from sbtd_migration_files import require_private_directory, snapshot
from sbtd_trellis_uninstall import execute_trellis_uninstall
from tests.retirement_fixture import retirement_fixture_root
from tests.test_sbtd_native_cleanup_privacy import _darwin_acl, _set_darwin_acl
from tests.test_sbtd_trellis_uninstall import AdapterFixture, FakeRunner, _apply_plan, _plan_payload


class LegacyCleanupScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = retirement_fixture_root(temporary.name)
        self.home = require_private_directory(base / "home", create=True)
        self.vault = require_private_directory(base / "vault", create=True)
        self.skills = self.home / "skills"
        self.skills.mkdir()
        self.project = base / "project"
        self.project.mkdir()
        self.env = {"HOME": str(self.home), "USERPROFILE": str(self.home), "PATH": ""}

    def _index(self):
        index = self.project / ".gitnexus"
        index.mkdir()
        (index / "db.bin").write_bytes(b"synthetic project index")
        return index

    def _unreadable_omp_settings(self):
        settings = self.home / ".omp/agent/config.yml"
        settings.mkdir(parents=True)  # Cannot be read as an OMP settings file.
        return settings

    def _preview(self):
        return plan_cleanup_legacy([self.project], self.vault, skills_root=self.skills, environ=self.env)

    def _apply(self, preview):
        return apply_cleanup_legacy(
            Path(preview["cleanup_legacy"]["plan_path"]), confirm_cleanup=preview["plan_id"], environ=self.env,
        )

    def _assert_index_cleaned(self, index):
        preview, code = self._preview()
        self.assertEqual((code, preview["status"]), (0, "planned"), preview)
        cleaned, code = self._apply(preview)
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        self.assertFalse(index.exists())
        (result,) = cleaned["cleanup_legacy"]["receipt"]["payload"]["results"]
        original = Path(result["backup_ref"]["path"]) / "db.bin"
        self.assertEqual(original.read_bytes(), b"synthetic project index")

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
    def test_darwin_nonvendor_backup_refuses_unproved_file_before_original_bytes(self):
        for kind in ("selected-config", "directory"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
                base = retirement_fixture_root(directory)
                project = base / "project"
                project.mkdir()
                skills = base / "skills"
                skills.mkdir()
                home = require_private_directory(base / "home", create=True)
                vault = require_private_directory(base / "vault", create=True)
                environ = {"HOME": str(home), "USERPROFILE": str(home), "PATH": ""}
                if kind == "selected-config":
                    codex = base / "selected-codex"
                    codex.mkdir()
                    environ["CODEX_HOME"] = str(codex)
                    target = original = codex / "config.toml"
                    content = b'[mcp_servers.gitnexus]\ncommand = "gitnexus"\n'
                else:
                    target = project / ".gitnexus"
                    target.mkdir()
                    original = target / "fixture-index.bin"
                    content = b"isolated index original\n"
                original.write_bytes(content)
                original.chmod(0o640)
                before = snapshot(target)
                preview, code = plan_cleanup_legacy([project], vault, skills_root=skills, environ=environ)
                self.assertEqual((code, preview["status"]), (0, "planned"), preview)
                plan_path = Path(preview["cleanup_legacy"]["plan_path"])
                plan_id = preview["plan_id"]
                backup = vault / plan_id / "cleanup/000"
                member = backup if kind == "selected-config" else backup / original.name
                open_file = os.open
                observed = []

                def deny_private_copy(path, flags, *args, dir_fd=None):
                    fd = open_file(path, flags, *args, dir_fd=dir_fd)
                    if flags & os.O_EXCL and Path(path).name == member.name and (
                        Path(path) == member or dir_fd is not None
                        and os.path.samestat(os.fstat(dir_fd), member.parent.stat())
                    ):
                        duplicate = os.dup(fd)
                        cleanup.callback(os.close, duplicate)
                        observed.append(duplicate)
                        _set_darwin_acl(member, "everyone deny writeextattr")
                    return fd

                with mock.patch.object(os, "open", side_effect=deny_private_copy):
                    failed, code = apply_cleanup_legacy(plan_path, confirm_cleanup=plan_id, environ=environ)
                self.assertEqual((code, failed["status"]), (3, "failed"), failed)
                self.assertIn("no cleanup execution started", failed["reason"])
                (rejected,) = observed
                self.assertEqual(os.fstat(rejected).st_size, 0)
                self.assertFalse(member.exists())
                self.assertEqual(snapshot(target), before)
                self.assertEqual(original.read_bytes(), content)

    def test_cleanup_refuses_relative_omp_agent_in_preview_and_apply(self):
        cwd = self.project.parent
        override = "selected-agent"
        config = cwd / override / "mcp.json"
        session_config = self.project / override / "mcp.json"
        for target in (config, session_config):
            target.parent.mkdir()
            target.write_text(json.dumps({"mcpServers": {
                "gitnexus": {"command": "gitnexus"}, "neighbor": {"command": "fixture-tool"},
            }}), encoding="utf-8")
        session_original = session_config.read_bytes()
        self.env["PI_CODING_AGENT_DIR"] = str(config.parent)
        preview, code = self._preview()
        self.assertEqual((code, preview["status"]), (0, "planned"), preview)
        sealed = preview["cleanup_legacy"]
        self.assertEqual(
            [row["path"] for row in sealed["plan"]["payload"]["shared"]["mcp"]["candidates"]],
            [str(config)],
        )

        relative_env = {**self.env, "PI_CODING_AGENT_DIR": override}
        if os.name == "nt":
            relative_env["SystemRoot"] = os.environ["SystemRoot"]
        before = snapshot(cwd)
        for phase, args in (
            ("plan", ("--projects-root", str(self.project), "--backup-root", str(self.vault),
                      "--global-skills-dir", str(self.skills))),
            ("apply", ("--plan", sealed["plan_path"], "--confirm-cleanup", preview["plan_id"])),
        ):
            with self.subTest(phase=phase):
                result = subprocess.run(
                    [sys.executable, "-B", str(SCRIPTS / "onboard.py"), "cleanup-legacy",
                     "--phase", phase, "--json", *args],
                    cwd=cwd, env=relative_env, capture_output=True, encoding="utf-8", timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stderr or result.stdout)
                refused = json.loads(result.stdout)
                self.assertEqual((refused["status"], refused["plan_id"]), ("blocked", None), refused)
                self.assertIn("PI_CODING_AGENT_DIR", refused["reason"])
                self.assertEqual(snapshot(cwd), before)

        cleaned, code = self._apply(preview)
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        self.assertEqual(json.loads(config.read_bytes()), {
            "mcpServers": {"neighbor": {"command": "fixture-tool"}},
        })
        self.assertEqual(session_config.read_bytes(), session_original)

    def test_absent_launcher_does_not_block_disjoint_gitnexus_cleanup(self):
        index = self._index()
        launcher = index / "sbtd_graft_entry.py"
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        raw = (
            '[mcp_servers.graft]\ncommand = "python3"\n'
            f'args = {json.dumps([str(launcher), "mcp"])}\n'
        ).encode()
        config.write_bytes(raw)

        self._assert_index_cleaned(index)
        self.assertFalse(launcher.exists())
        self.assertEqual(config.read_bytes(), raw)

    def test_unreadable_omp_settings_do_not_block_disjoint_gitnexus_cleanup(self):
        index = self._index()
        settings = self._unreadable_omp_settings()
        before = snapshot(settings)

        self._assert_index_cleaned(index)
        self.assertEqual(snapshot(settings), before)

    def test_omp_dotenv_does_not_block_disjoint_gitnexus_cleanup(self):
        overlay = self.project / ".env.local"
        raw = b"FIXTURE_SETTING=local\n"
        overlay.write_bytes(raw)

        self._assert_index_cleaned(self._index())
        self.assertEqual(overlay.read_bytes(), raw)

    @unittest.skipUnless(os.name == "posix", "requires an isolated launcher alias")
    def test_unreadable_omp_settings_do_not_hide_a_known_launcher_dependency(self):
        index = self._index()
        worker = index / "worker.py"
        worker.write_bytes(b"synthetic launcher; never execute")
        alias = self.project / "sbtd_graft_entry.py"
        alias.symlink_to(worker)
        config = self.project / ".cursor/mcp.json"
        config.parent.mkdir()
        config.write_text(json.dumps({"mcpServers": {"neighbor": {
            "command": sys.executable, "args": [str(alias), "mcp"],
        }}}), encoding="utf-8")
        self._unreadable_omp_settings()
        before = snapshot(index), config.read_bytes()

        preview, code = self._preview()
        self.assertEqual((code, preview["status"]), (2, "blocked"), preview)
        self.assertIn("preserved registration still depends", preview["reason"])
        blocked, code = self._apply(preview)
        self.assertEqual((code, blocked["status"]), (2, "blocked"), blocked)
        self.assertEqual((snapshot(index), config.read_bytes()), before)
        self.assertEqual(alias.readlink(), worker)

    @unittest.skipUnless(os.name == "nt", "requires native Windows case-sensitive project roots")
    def test_windows_cleanup_keeps_case_distinct_project_roots(self):
        parent = self.project / "case-sensitive"
        parent.mkdir()
        subprocess.run(
            ["fsutil", "file", "setCaseSensitiveInfo", str(parent), "enable"],
            check=True, capture_output=True, timeout=10,
        )
        roots = (parent / "Lab", parent / "lab")
        legacy = b"<!-- gitnexus:start -->\nlegacy index notes\n<!-- gitnexus:end -->\n"
        expected = {}
        for root in roots:
            root.mkdir()
            rules = root / "AGENTS.md"
            expected[rules.as_posix()] = f"# {root.name} project rules\n".encode()
            rules.write_bytes(legacy + expected[rules.as_posix()])
        self.assertFalse(roots[0].samefile(roots[1]))

        preview, code = plan_cleanup_legacy(
            [*roots, roots[0]], self.vault, skills_root=self.skills, environ=self.env,
        )
        self.assertEqual((code, preview["status"]), (0, "planned"), preview)
        self.assertEqual([row["root"] for row in preview["projects"]], list(map(str, roots)))
        cleaned, code = self._apply(preview)
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        results = cleaned["cleanup_legacy"]["receipt"]["payload"]["results"]
        self.assertCountEqual([Path(row["path"]).as_posix() for row in results], expected)
        for name, content in expected.items():
            self.assertEqual(Path(name).read_bytes(), content)

    @unittest.skipUnless(os.name == "nt", "requires native Windows project root aliases")
    def test_windows_cleanup_rejects_aliases_of_selected_project_roots(self):
        nested = self.project / "nested"
        nested.mkdir()
        self._index()
        alias = self.project.with_name("PROJECT")
        self.assertTrue(alias.samefile(self.project))
        self.assertTrue((alias / nested.name).samefile(nested))
        before = snapshot(self.project.parent)
        for other in (alias, alias / nested.name):
            with self.subTest(other=other), self.assertRaises(ContractError) as caught:
                plan_cleanup_legacy(
                    [self.project, other], self.vault, skills_root=self.skills, environ=self.env,
                )
            self.assertEqual(caught.exception.code, "scope-conflict")
            self.assertEqual(snapshot(self.project.parent), before)

    @unittest.skipUnless(os.name == "nt", "requires native Windows case-sensitive profiles")
    def test_windows_cleanup_keeps_case_distinct_profile_targets(self):
        profiles = self.home / ".omp/profiles"
        profiles.mkdir(parents=True)
        subprocess.run(
            ["fsutil", "file", "setCaseSensitiveInfo", str(profiles), "enable"],
            check=True, capture_output=True, timeout=10,
        )
        expected = {}
        for profile in ("Lab", "lab"):
            config = profiles / profile / "agent/mcp.json"
            config.parent.mkdir(parents=True)
            neighbor = {"command": f"fixture-{profile}"}
            config.write_text(json.dumps({"mcpServers": {
                "gitnexus": {"command": "gitnexus"}, "neighbor": neighbor,
            }}), encoding="utf-8")
            expected[str(config)] = {"mcpServers": {"neighbor": neighbor}}
        first, second = map(Path, expected)
        self.assertFalse(first.samefile(second))

        preview, code = self._preview()
        self.assertEqual((code, preview["status"]), (0, "planned"), preview)
        candidates = preview["cleanup_legacy"]["plan"]["payload"]["shared"]["mcp"]["candidates"]
        self.assertCountEqual([row["path"] for row in candidates], expected)
        cleaned, code = self._apply(preview)
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        results = cleaned["cleanup_legacy"]["receipt"]["payload"]["results"]
        self.assertCountEqual([row["path"] for row in results], expected)
        for name, content in expected.items():
            self.assertEqual(json.loads(Path(name).read_bytes()), content)


@unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux cleanup proofs")
class LinuxVendorBackupTests(unittest.TestCase):
    def test_standalone_vendor_rechecks_live_scope_after_backup_scans(self):
        for drift in ("unchanged", "tree-member", "earlier-file", "missing-path", "registration"):
            with self.subTest(drift=drift), tempfile.TemporaryDirectory() as directory:
                fixture = AdapterFixture(Path(directory))
                (fixture.project / "AGENTS.md").write_bytes(b"# synthetic project rules\n")
                skills = fixture.home / "skills"
                skills.mkdir()
                tree = fixture.project / ".trellis"
                launcher = tree / "workspace/sbtd_graft_entry.py"
                launcher.write_bytes(b"# inert fixture; never executed\n")
                config = fixture.home / "selected-codex/config.toml"
                config.parent.mkdir()
                fixture.environ["CODEX_HOME"] = str(config.parent)
                registration = (
                    f"[mcp_servers.fixture]\ncommand = {json.dumps(sys.executable)}\n"
                    f"args = {json.dumps([str(launcher), 'mcp'])}\n"
                ).encode()
                skipped = fixture.project / ".codex/hooks.json"
                skipped.parent.mkdir()
                plan = _plan_payload(deletions=[
                    {"path": ".claude/settings.json", "missing": False},
                    {"path": ".codex/hooks.json", "missing": True},
                ], modifications=[], pruned_dirs=[])
                vendor = FakeRunner(plan, uninstall=_apply_plan(fixture.project, plan) if drift == "unchanged" else None)
                replays = 0

                def run(command, **options):
                    nonlocal replays
                    result = vendor(command, **options)
                    if command[1] == "--input-type=module":
                        replays += 1
                    return result

                execute = vendor_adapter.execute_trellis_uninstall
                with (
                    mock.patch.object(vendor_adapter, "prepare_trellis_uninstall", partial(
                        vendor_adapter.prepare_trellis_uninstall, runner=vendor, which=fixture.which,
                    )),
                ):
                    preview, code = plan_cleanup_legacy(
                        [fixture.project], fixture.vault, skills_root=skills, environ=fixture.environ,
                    )
                    self.assertEqual((code, preview["status"]), (0, "planned"), preview)
                    planned = preview["cleanup_legacy"]
                    candidate, = planned["plan"]["payload"]["projects"][0]["candidates"]
                    prepared = candidate["trellis"]
                    vendor_backups = fixture.vault / prepared["prepared_id"] / "resources"
                    copies = {
                        Path(resource["path"]): (vendor_backups / f"{index:03d}", resource["before"])
                        for index, resource in enumerate(prepared["payload"]["resources"])
                    }
                    late, saved = {
                        "tree-member": (tree / "workspace/dev01/notes.md", b"synthetic operator save\n"),
                        "earlier-file": (fixture.project / ".claude/settings.json", b'{"hooks": {}, "fixture": "edited"}\n'),
                        "missing-path": (skipped, b'{"hooks": {}}\n'),
                        "registration": (config, registration),
                    }.get(drift, (None, b""))
                    edited = False

                    def execute_with_edit(*args, before_execute, **options):
                        def after_backup_checks():
                            nonlocal edited
                            before_execute()
                            if replays == 2 and not edited and late is not None:
                                late.write_bytes(saved)
                                edited = True

                        return execute(*args, runner=run, before_execute=after_backup_checks, **options)

                    with mock.patch.object(vendor_adapter, "execute_trellis_uninstall", execute_with_edit):
                        result, code = apply_cleanup_legacy(
                            Path(planned["plan_path"]), confirm_cleanup=preview["plan_id"], environ=fixture.environ,
                        )
                accepted = drift == "unchanged"
                self.assertEqual(edited, not accepted)
                self.assertEqual((code, result["status"]), (0, "cleaned") if accepted else (3, "failed"), result)
                row, = result["cleanup_legacy"]["receipt"]["payload"]["results"]
                self.assertEqual(row["status"], "succeeded" if accepted else "failed")
                self.assertEqual(snapshot(Path(row["backup_ref"]["path"])), copies[tree][1])
                for original, expected in copies.values():
                    self.assertEqual(snapshot(original), expected)
                if accepted:
                    self.assertEqual(vendor.uninstall_calls(), [[str(fixture.cli), "uninstall", "-y"]])
                    self.assertTrue(all(not path.exists() for path in copies))
                    self.assertFalse(skipped.exists())
                else:
                    self.assertEqual(row["error"], "preserved-launcher-overlap" if drift == "registration" else "state-conflict")
                    self.assertEqual(vendor.uninstall_calls(), [])
                    self.assertEqual(late.read_bytes(), saved)
                    for path, (_, expected) in copies.items():
                        if path != late and not late.is_relative_to(path):
                            self.assertEqual(snapshot(path), expected)


@unittest.skipUnless(sys.platform == "darwin", "requires native Darwin v2 tree proof")
class VendorCleanupBoundaryTests(unittest.TestCase):
    def test_vendor_replay_cannot_leave_native_proof_stale_at_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = AdapterFixture(Path(directory))
            plan = _plan_payload(deletions=[], modifications=[], pruned_dirs=[])
            prepared, _ = fixture.prepare(plan)
            target = fixture.project / ".trellis"
            member = target / "workflow.md"
            state = snapshot(target)
            proof = observe_cleanup_tree(target, state, for_withdrawal=True, for_vendor=True)
            mode = 0o640 if stat.S_IMODE(member.stat().st_mode) != 0o640 else 0o600
            vendor = FakeRunner(plan)
            replays = 0

            def runner(command, **kwargs):
                nonlocal replays
                result = vendor(command, **kwargs)
                if command[1] == "--input-type=module":
                    replays += 1
                    if replays == 2:
                        member.chmod(mode)
                return result

            def check_proof():
                check_cleanup_tree(target, state, proof, for_withdrawal=True, for_vendor=True)

            with self.assertRaises(ContractError) as failure:
                execute_trellis_uninstall(
                    fixture.project, prepared, fixture.vault, environ=fixture.environ,
                    runner=runner, before_execute=check_proof,
                )
            self.assertEqual(failure.exception.code, "state-conflict")
            self.assertEqual(vendor.uninstall_calls(), [])
            self.assertEqual(snapshot(target), state)
            self.assertEqual(stat.S_IMODE(member.stat().st_mode), mode)
            original = fixture.vault / prepared["prepared_id"] / "resources/000"
            self.assertEqual(snapshot(original), state)


@unittest.skipUnless(sys.platform == "darwin", "requires native Darwin backup ACLs")
class DarwinVendorBackupPrivacyTests(unittest.TestCase):
    _ACL = "everyone deny writeextattr"

    def _case(self, plan=None):
        fixture = AdapterFixture(Path(self.enterContext(tempfile.TemporaryDirectory())))
        empty = fixture.project / ".trellis/workspace/empty"
        empty.mkdir()
        empty.chmod(0o750)
        (fixture.project / "AGENTS.md").chmod(0o640)
        prepared, _ = fixture.prepare(plan)
        base = fixture.vault / "manifest/cleanup/resource"
        for directory in (*reversed(base.parents[:2]), base):
            directory.mkdir(mode=0o700)
        resources = base / prepared["prepared_id"] / "resources"
        copies = {
            row["relative"]: resources / f"{index:03d}"
            for index, row in enumerate(prepared["payload"]["resources"])
        }
        return fixture, prepared, base, copies

    def _execute(self, fixture, prepared, base, runner, **kwargs):
        return execute_trellis_uninstall(
            fixture.project, prepared, base, environ=fixture.environ, runner=runner,
            darwin_private_root=fixture.vault, **kwargs,
        )

    def _copy_without_removal(self, fixture, prepared, base):
        runner = FakeRunner(_plan_payload(), uninstall=lambda *_a, **_kw: SimpleNamespace(
            returncode=1, stdout="", stderr="fixture declined without changes",
        ))
        outcome = self._execute(fixture, prepared, base, runner)
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(len(runner.uninstall_calls()), 1)

    def _deny_new_directory(self, target):
        mkdir = os.mkdir

        def mkdir_with_acl(path, mode=0o777, *, dir_fd=None):
            mkdir(path, mode, dir_fd=dir_fd)
            if path in (target, str(target)) or (
                path == target.name and dir_fd is not None
                and os.path.samestat(os.fstat(dir_fd), target.parent.stat())
            ):
                _set_darwin_acl(target, self._ACL)

        return mock.patch.object(os, "mkdir", side_effect=mkdir_with_acl)

    def test_private_vendor_files_and_trees_are_copied_and_reused(self):
        fixture, prepared, base, copies = self._case()
        before = {name: snapshot(fixture.project / name) for name in copies}
        self._copy_without_removal(fixture, prepared, base)
        self.assertEqual({name: snapshot(path) for name, path in copies.items()}, before)
        self.assertEqual({name: snapshot(fixture.project / name) for name in copies}, before)
        identities = {name: path.stat().st_ino for name, path in copies.items()}
        plan = _plan_payload()
        runner = FakeRunner(plan, uninstall=_apply_plan(fixture.project, plan))
        outcome = self._execute(fixture, prepared, base, runner)
        self.assertEqual(outcome["status"], "removed")
        self.assertFalse((fixture.project / ".trellis").exists())
        self.assertEqual(len(runner.uninstall_calls()), 1)
        self.assertEqual({name: path.stat().st_ino for name, path in copies.items()}, identities)
        self.assertEqual({name: snapshot(path) for name, path in copies.items()}, before)
        self.assertEqual(stat.S_IMODE(copies["AGENTS.md"].stat().st_mode), 0o640)
        empty = copies[".trellis"] / "workspace/empty"
        self.assertEqual(list(empty.iterdir()), [])
        self.assertEqual(stat.S_IMODE(empty.stat().st_mode), 0o750)

    def test_vendor_refuses_acl_on_reused_holders_and_nested_originals(self):
        fixture, prepared, base, copies = self._case()
        self._copy_without_removal(fixture, prepared, base)
        tree = copies[".trellis"]
        before = snapshot(fixture.project)
        preserved = snapshot(fixture.vault)
        for path in (
            fixture.vault, base.parent, base, tree.parent.parent, tree.parent,
            copies["AGENTS.md"], tree / "workspace", tree / "workspace/dev01/notes.md",
        ):
            with self.subTest(path=path.relative_to(fixture.vault)), _darwin_acl(path, self._ACL):
                runner = FakeRunner(_plan_payload())
                with self.assertRaises(ContractError) as refusal:
                    self._execute(fixture, prepared, base, runner)
                self.assertEqual(refusal.exception.code, "privacy-unproven")
                self.assertEqual(runner.uninstall_calls(), [])
                self.assertEqual(snapshot(fixture.project), before)
                self.assertEqual(snapshot(fixture.vault), preserved)

    def test_vendor_proves_new_directories_before_populating(self):
        for location in ("prepared", "nested"):
            with self.subTest(location=location):
                fixture, prepared, base, copies = self._case()
                before = snapshot(fixture.project)
                target = base / prepared["prepared_id"] if location == "prepared" else copies[".trellis"] / "workspace"
                runner = FakeRunner(_plan_payload())
                with self._deny_new_directory(target), self.assertRaises(ContractError) as refusal:
                    self._execute(fixture, prepared, base, runner)
                self.assertEqual(refusal.exception.code, "privacy-unproven")
                self.assertEqual(list(target.iterdir()), [])
                self.assertEqual(snapshot(fixture.project), before)
                self.assertEqual(runner.uninstall_calls(), [])

    def test_vendor_proves_file_fd_and_actual_vault_before_first_byte(self):
        for drift in ("file", "nested-file", "directory", "vault", "occupied"):
            with self.subTest(drift=drift), ExitStack() as stack:
                fixture, prepared, base, copies = self._case()
                before = snapshot(fixture.project)
                target = copies[".trellis"] / "workspace/dev01/notes.md" if drift == "nested-file" else copies["AGENTS.md"]
                opened = []
                foreign = []
                native_open = os.open
                runner = FakeRunner(_plan_payload())

                def open_with_drift(path, flags, mode=0o777, *, dir_fd=None):
                    fd = native_open(path, flags, mode, dir_fd=dir_fd)
                    if flags & os.O_EXCL and (
                        path in (target, str(target)) or path == target.name and dir_fd is not None
                        and os.path.samestat(os.fstat(dir_fd), target.parent.stat())
                    ):
                        duplicate = os.dup(fd)
                        stack.callback(os.close, duplicate)
                        opened.append(duplicate)
                        if drift == "vault":
                            stack.enter_context(_darwin_acl(fixture.vault, self._ACL))
                        elif drift == "directory":
                            stack.enter_context(_darwin_acl(target.parent, self._ACL))
                        else:
                            _set_darwin_acl(target, self._ACL)
                        if drift == "occupied":
                            target.rename(target.with_suffix(".with-denial"))
                            with target.open("xb"):
                                pass
                            foreign.append(target.stat().st_ino)
                    return fd

                with mock.patch.object(os, "open", side_effect=open_with_drift), self.assertRaises(ContractError) as refusal:
                    self._execute(fixture, prepared, base, runner)
                self.assertEqual(refusal.exception.code, "privacy-unproven")
                fd, = opened
                self.assertEqual(os.fstat(fd).st_size, 0)
                if drift == "occupied":
                    self.assertEqual(target.stat().st_ino, foreign[0])
                    self.assertEqual(target.read_bytes(), b"")
                    self.assertEqual(target.with_suffix(".with-denial").read_bytes(), b"")
                else:
                    self.assertFalse(target.exists())
                self.assertEqual(snapshot(fixture.project), before)
                self.assertEqual(runner.uninstall_calls(), [])

    def test_vendor_refuses_privacy_revoked_after_final_caller_guard(self):
        fixture, prepared, base, copies = self._case()
        before = snapshot(fixture.project)
        runner = FakeRunner(_plan_payload())
        calls = 0
        with ExitStack() as stack:
            def guard():
                nonlocal calls
                calls += 1
                if calls == 2:
                    stack.enter_context(_darwin_acl(copies[".trellis"] / "workspace", self._ACL))

            with self.assertRaises(ContractError) as refusal:
                self._execute(fixture, prepared, base, runner, before_execute=guard)
            self.assertEqual(refusal.exception.code, "privacy-unproven")
            self.assertEqual(snapshot(fixture.project), before)
            self.assertEqual(runner.uninstall_calls(), [])
            self.assertEqual(snapshot(copies[".trellis"]), snapshot(fixture.project / ".trellis"))

    def test_vendor_preserves_live_changes_during_recursive_backup_proof(self):
        for relative in (".trellis/workspace/dev01/late.md", ".codex/hooks.json"):
            with self.subTest(relative=relative):
                plan = _plan_payload(deletions=[
                    {"path": ".claude/settings.json", "missing": False},
                    {"path": ".codex/hooks.json", "missing": True},
                ])
                fixture, prepared, base, copies = self._case(plan)
                late = fixture.project / relative
                late.parent.mkdir(exist_ok=True)
                backup_tree = copies[".trellis"]
                scan = migration_files._scan_directory
                scans = 0

                def save_live_draft(root, **options):
                    nonlocal scans
                    if isinstance(root, int) and backup_tree.exists() and os.path.samestat(
                        os.fstat(root), backup_tree.stat(),
                    ):
                        scans += 1
                        if scans == 2:
                            late.write_bytes(b"synthetic draft saved during backup verification\n")
                    return scan(root, **options)

                runner = FakeRunner(plan)
                with (
                    mock.patch.object(migration_files, "_scan_directory", side_effect=save_live_draft),
                    self.assertRaises(ContractError) as refusal,
                ):
                    self._execute(fixture, prepared, base, runner)
                self.assertEqual(refusal.exception.code, "state-conflict")
                self.assertEqual(late.read_bytes(), b"synthetic draft saved during backup verification\n")
                for resource in prepared["payload"]["resources"]:
                    self.assertEqual(snapshot(copies[resource["relative"]]), resource["before"])
                self.assertEqual(runner.uninstall_calls(), [])

    def test_vendor_rechecks_backup_after_final_planner_replay(self):
        for drift in ("bytes", "acl"):
            with self.subTest(drift=drift), ExitStack() as stack:
                fixture, prepared, base, copies = self._case()
                live = snapshot(fixture.project)
                note = copies[".trellis"] / "workspace/dev01/notes.md"
                vendor = FakeRunner(_plan_payload())
                replays = 0

                def runner(command, **kwargs):
                    nonlocal replays
                    result = vendor(command, **kwargs)
                    if command[1] == "--input-type=module":
                        replays += 1
                        if replays == 2:
                            if drift == "acl":
                                stack.enter_context(_darwin_acl(note, self._ACL))
                            else:
                                note.write_bytes(b"edited\n")
                    return result

                with self.assertRaises(ContractError) as refusal:
                    self._execute(fixture, prepared, base, runner)
                self.assertEqual(refusal.exception.code, "privacy-unproven" if drift == "acl" else "state-conflict")
                self.assertEqual(note.read_bytes(), b"journal\n" if drift == "acl" else b"edited\n")
                self.assertEqual(snapshot(fixture.project), live)
                self.assertEqual(vendor.uninstall_calls(), [])

    def test_legacy_vendor_rechecks_primary_after_final_planner_replay(self):
        fixture = AdapterFixture(Path(self.enterContext(tempfile.TemporaryDirectory())))
        (fixture.project / "AGENTS.md").write_bytes(b"# synthetic project rules\n")
        skills = fixture.home / "skills"
        skills.mkdir()
        plan = _plan_payload(
            deletions=[{"path": ".trellis/workflow.md", "missing": False}], modifications=[], pruned_dirs=[],
        )
        vendor = FakeRunner(plan)
        execute = vendor_adapter.execute_trellis_uninstall
        replays = 0
        with ExitStack() as stack:
            def runner(command, **kwargs):
                nonlocal replays
                result = vendor(command, **kwargs)
                if command[1] == "--input-type=module":
                    replays += 1
                    if replays == 2:
                        stack.enter_context(_darwin_acl(primary / "workspace", self._ACL))
                return result

            stack.enter_context(mock.patch.object(vendor_adapter, "prepare_trellis_uninstall", partial(
                vendor_adapter.prepare_trellis_uninstall, runner=vendor, which=fixture.which,
            )))
            stack.enter_context(mock.patch.object(vendor_adapter, "execute_trellis_uninstall", partial(
                execute, runner=runner,
            )))
            preview, code = plan_cleanup_legacy(
                [fixture.project], fixture.vault, skills_root=skills, environ=fixture.environ,
            )
            self.assertEqual((code, preview["status"]), (0, "planned"), preview)
            plan_id = preview["plan_id"]
            primary = fixture.vault / plan_id / "cleanup/000"
            before = snapshot(fixture.project)
            tree = snapshot(fixture.project / ".trellis")
            refusal, code = apply_cleanup_legacy(
                Path(preview["cleanup_legacy"]["plan_path"]), confirm_cleanup=plan_id, environ=fixture.environ,
            )
            self.assertEqual((code, refusal["status"]), (3, "failed"), refusal)
            row, = refusal["cleanup_legacy"]["receipt"]["payload"]["results"]
            self.assertEqual((row["kind"], row["error"]), ("trellis-uninstall", "privacy-unproven"))
            self.assertEqual(snapshot(primary), tree)
            self.assertEqual(snapshot(fixture.project), before)
            self.assertEqual(vendor.uninstall_calls(), [])

    def test_legacy_vendor_rechecks_selected_registration_at_launch(self):
        fixture = AdapterFixture(Path(self.enterContext(tempfile.TemporaryDirectory())))
        (fixture.project / "AGENTS.md").write_bytes(b"# synthetic project rules\n")
        skills = fixture.home / "skills"
        skills.mkdir()
        tree = fixture.project / ".trellis"
        launcher = tree / "workspace/sbtd_graft_entry.py"
        launcher.write_bytes(b"# inert fixture; never executed\n")
        config = fixture.home / "selected-codex/config.toml"
        config.parent.mkdir()
        fixture.environ["CODEX_HOME"] = str(config.parent)
        registration = (
            f"[mcp_servers.fixture]\ncommand = {json.dumps(sys.executable)}\n"
            f"args = {json.dumps([str(launcher), 'mcp'])}\n"
        ).encode()
        plan = _plan_payload(deletions=[], modifications=[], pruned_dirs=[])
        vendor = FakeRunner(plan)
        replays = 0

        def runner(command, **kwargs):
            nonlocal replays
            result = vendor(command, **kwargs)
            if command[1] == "--input-type=module":
                replays += 1
                if replays == 2:
                    config.write_bytes(registration)
            return result

        before = snapshot(tree)
        with (
            mock.patch.object(vendor_adapter, "prepare_trellis_uninstall", partial(
                vendor_adapter.prepare_trellis_uninstall, runner=vendor, which=fixture.which,
            )),
            mock.patch.object(vendor_adapter, "execute_trellis_uninstall", partial(
                vendor_adapter.execute_trellis_uninstall, runner=runner,
            )),
        ):
            preview, code = plan_cleanup_legacy(
                [fixture.project], fixture.vault, skills_root=skills, environ=fixture.environ,
            )
            self.assertEqual((code, preview["status"]), (0, "planned"), preview)
            refused, code = apply_cleanup_legacy(
                Path(preview["cleanup_legacy"]["plan_path"]),
                confirm_cleanup=preview["plan_id"], environ=fixture.environ,
            )
        self.assertEqual((code, refused["status"]), (3, "failed"), refused)
        row, = refused["cleanup_legacy"]["receipt"]["payload"]["results"]
        self.assertEqual((row["kind"], row["error"]), ("trellis-uninstall", "preserved-launcher-overlap"))
        self.assertEqual(config.read_bytes(), registration)
        self.assertEqual(snapshot(tree), before)
        self.assertEqual(snapshot(Path(row["backup_ref"]["path"])), before)
        self.assertEqual(vendor.uninstall_calls(), [])

    def test_legacy_cleanup_proves_primary_before_vendor_adapter(self):
        fixture = AdapterFixture(Path(self.enterContext(tempfile.TemporaryDirectory())))
        (fixture.project / "AGENTS.md").write_bytes(b"# synthetic project rules\n")
        skills = fixture.home / "skills"
        skills.mkdir()
        plan = _plan_payload(
            deletions=[{"path": ".trellis/workflow.md", "missing": False}], modifications=[], pruned_dirs=[],
        )
        runner = FakeRunner(plan)
        production_execute = vendor_adapter.execute_trellis_uninstall
        with (
            mock.patch.object(vendor_adapter, "prepare_trellis_uninstall", partial(
                vendor_adapter.prepare_trellis_uninstall, runner=runner, which=fixture.which,
            )),
            mock.patch.object(vendor_adapter, "execute_trellis_uninstall", partial(production_execute, runner=runner)),
        ):
            preview, code = plan_cleanup_legacy(
                [fixture.project], fixture.vault, skills_root=skills, environ=fixture.environ,
            )
            self.assertEqual((code, preview["status"]), (0, "planned"), preview)
            artifact = preview["cleanup_legacy"]
            path = Path(artifact["plan_path"])
            plan_id = preview["plan_id"]
            candidate, = artifact["plan"]["payload"]["projects"][0]["candidates"]
            self.assertEqual(candidate["kind"], "trellis-uninstall")
            destination = fixture.vault / plan_id / "cleanup/000"
            before = snapshot(fixture.project)
            with self._deny_new_directory(destination):
                refusal, code = apply_cleanup_legacy(path, confirm_cleanup=plan_id, environ=fixture.environ)
        self.assertEqual(code, 3, refusal)
        self.assertEqual(list(destination.iterdir()), [])
        self.assertFalse((fixture.vault / candidate["trellis"]["prepared_id"]).exists())
        self.assertEqual(snapshot(fixture.project), before)
        self.assertEqual(runner.uninstall_calls(), [])

    def test_transition_primary_proves_its_intermediate_chain_before_copy(self):
        fixture, _, base, _ = self._case()
        target = fixture.project / ".trellis"
        state = snapshot(target)
        proof = observe_cleanup_tree(target, state, for_withdrawal=True, for_vendor=True)
        parent = base / "transition-attempt"
        parent.mkdir(mode=0o700)
        destination = parent / "original"
        with _darwin_acl(base.parent, self._ACL), self.assertRaises(ContractError) as refusal:
            create_cleanup_original(target, destination, state, proof, private_root=fixture.vault)
        self.assertEqual(refusal.exception.code, "privacy-unproven")
        self.assertEqual(list(parent.iterdir()), [])
        self.assertEqual(snapshot(target), state)
        original = create_cleanup_original(target, destination, state, proof, private_root=fixture.vault)
        self.assertEqual(original["path"], str(destination))
        self.assertEqual(snapshot(destination), state)
        self.assertEqual(snapshot(target), state)
