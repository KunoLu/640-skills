from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from onboard_contracts import ContractError
from sbtd_cleanup_legacy import apply_cleanup_legacy, plan_cleanup_legacy
from sbtd_cleanup_upgrade import check_cleanup_tree, observe_cleanup_tree
from sbtd_migration_files import require_private_directory, snapshot
from sbtd_trellis_uninstall import execute_trellis_uninstall
from tests.retirement_fixture import retirement_fixture_root
from tests.test_sbtd_trellis_uninstall import AdapterFixture, FakeRunner, _plan_payload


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

            with self.assertRaisesRegex(ContractError, "native metadata changed after preview") as failure:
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
