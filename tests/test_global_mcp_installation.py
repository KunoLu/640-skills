"""Real Onboard CLI checks at the shared-launcher overwrite boundary."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"


sys.path.insert(0, str(SCRIPTS))
from onboard_contracts import canonical_json_bytes, operation_id, resource_id
from sbtd_migration_files import require_private_directory, snapshot
from test_sbtd_retirement import RC2_GRAFT_FENCE


class GlobalRetirementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.codex = self.home / ".codex"
        self.codex.mkdir(parents=True)
        self.skills = self.home / "skills"
        self.launcher = self.skills / "sbtd-workflow-onboard/scripts/sbtd_graft_entry.py"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_bytes(b"synthetic old launcher; must not execute\n")
        self.config = self.codex / "config.toml"
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC", "TEMP", "TMP") if k in os.environ}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), CODEX_HOME=str(self.codex),
                        PATH=str(self.root / "empty-bin"), PYTHONDONTWRITEBYTECODE="1", DO_NOT_TRACK="1")

    def cli(self, mode, *args, human=False):
        skills_args = ["--global-skills-dir", str(self.skills)] if mode != "cleanup-legacy" else []
        run = subprocess.run([sys.executable, "-B", str(SCRIPTS / "onboard.py"), mode,
                              *skills_args, *([] if human else ["--json"]), *args],
                             env=self.env, cwd=self.root, capture_output=True, text=True, timeout=30)
        return run.returncode, run.stdout if human else json.loads(run.stdout)

    def set_server(self, owned_shape=True, *, name="sbtd-graft"):
        args = ["-E", "-s", str(self.launcher), "mcp", "--node", str(self.root / "node"),
                "--entry", str(self.root / "cli.js")] if owned_shape else []
        raw = (f"[mcp_servers.{name}]\n" + "command = " + json.dumps(sys.executable) + "\nargs = "
               + json.dumps(args) + '\nenv = { DO_NOT_TRACK = "1", DNT = "1" }\n').encode()
        self.config.write_bytes(raw)
        return raw

    def historical_result(self, path, owner, selector, *, backup=None):
        identity = resource_id(owner, str(path))
        before = snapshot(backup) if backup else {"type": "absent", "checksum": None}
        return {
            "phase": "deploy", "resource_id": identity,
            "operation_ids": [operation_id("deploy", identity, selector)],
            "dependent_projects": [], "status": "succeeded", "error": None,
            "before": before, "backup_ref": {"path": str(backup), "state": before} if backup else None,
            "after": snapshot(path),
        }

    def retirement_args(self, *results, platform="codex"):
        vault = require_private_directory(self.root / "vault", create=True)
        history = vault / "rc2-output.json"
        history.write_bytes(canonical_json_bytes({"graftWiring": {"operationResults": list(results)}}))
        binding = {"schema": "sbtd-retirement-evidence/1",
                   "items": [{"kind": "operation-results", "path": str(history)}]}
        descriptor = vault / "descriptor.json"
        descriptor.write_bytes(canonical_json_bytes({
            "schema_version": 1, "payload": binding,
            "descriptor_id": hashlib.sha256(canonical_json_bytes(binding)).hexdigest(),
        }))
        return ("--platform", platform, "--retirement-backup-root", str(vault),
                "--retirement-evidence", str(descriptor))

    def test_present_launcher_and_unproven_binding_stop_reset_before_installation(self):
        raw = self.set_server()
        before = self.launcher.read_bytes()
        for mode, extra in (("plan", ["--action", "reset"]), ("reset", ["--yes"])):
            with self.subTest(mode=mode):
                code, document = self.cli(mode, "--platform", "codex", *extra)
                self.assertEqual(code, 2)
                self.assertTrue(document["graftRetirement"]["blocked"])
                self.assertEqual(self.config.read_bytes(), raw)
                self.assertEqual(self.launcher.read_bytes(), before)
                self.assertFalse((self.codex / "AGENTS.md").exists())

    def test_init_preserves_live_launcher_in_invalid_onboard(self):
        original = self.set_server()
        before = self.launcher.read_bytes()
        for platform in ((), ("--platform", "codex")):
            for mode, flags in (("plan", ("--action", "init")), ("init", ("--yes",))):
                with self.subTest(platform=platform, mode=mode):
                    code, result = self.cli(mode, *platform, *flags)
                    self.assertEqual(code, 2, result)
                    self.assertEqual(result["skillWithdrawal"]["status"], "blocked")
                    self.assertIn("affected Codex or OMP domain", result["skillWithdrawal"]["reason"])
                    self.assertNotIn("retirementResult", result)
                    self.assertEqual(self.config.read_bytes(), original)
                    self.assertEqual(self.launcher.read_bytes(), before)
                    self.assertFalse((self.codex / "AGENTS.md").exists())

        (self.launcher.parent.parent / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\n")
        code, result = self.cli("init", "--platform", "codex", "--yes")
        self.assertEqual(code, 0, result)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(self.launcher.read_bytes(), before)

    def test_codex_reset_uses_selected_session_cwd_for_relative_mcp_launcher(self):
        project = self.root / "selected"
        project.mkdir()
        relative = os.path.relpath(self.launcher, project)
        raw = (
            f"[mcp_servers.custom]\ncommand = {json.dumps(sys.executable)}\n"
            f"args = [{json.dumps(relative)}]\n"
        ).encode()
        local = project / ".codex" / "config.toml"
        local.parent.mkdir()
        for config in (self.config, local):
            with self.subTest(config=config):
                config.write_bytes(raw)
                code, document = self.cli(
                    "reset", "--yes", "--platform", "codex", "--projects-root", str(project),
                )
                view = document["graftRetirement"]
                self.assertEqual(code, 2, view)
                (item,) = view["items"]
                self.assertEqual((item["path"], item["entry"]), (str(config), "custom"))
                self.assertTrue(item["at_risk"])
                self.assertEqual(Path(os.path.normpath(item["launcher"]["path"])), self.launcher)
                self.assertFalse(item["write_authority"])
                self.assertEqual(config.read_bytes(), raw)
                self.assertTrue(self.launcher.exists())
                self.assertFalse((project / "AGENTS.md").exists())
                config.unlink()

    def test_reset_approval_cannot_authorize_another_developer(self):
        original = self.set_server()
        project = self.root / "project"
        project.mkdir()
        args = (*self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp")),
                "--projects-root", str(project))
        code, plan = self.cli("plan", "--action", "reset", "--developer", "alice", *args)
        self.assertEqual(code, 0, plan)
        confirmation = plan["graftRetirement"]["confirmationId"]
        self.assertIsNotNone(confirmation)
        code, refused = self.cli("reset", "--yes", "--confirm-retirement", confirmation,
                                 "--developer", "bob", *args)
        self.assertEqual((code, refused["retirementResult"]["status"]), (2, "blocked"), refused)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertFalse((project / ".sbtd/developer").exists())

    def test_reset_refuses_vault_inside_case_alias_of_replaced_skill(self):
        actual = self.skills / "DIAGNOSING-BUGS"
        actual.mkdir()
        if not (self.skills / "diagnosing-bugs").is_dir():
            self.skipTest("requires a case-insensitive directory")
        vault = require_private_directory(actual / "backups", create=True)
        keep = vault / "existing-receipt"
        keep.write_bytes(b"must remain\n")
        for command in (("plan", "--action", "reset"), ("reset", "--yes")):
            with self.subTest(command=command[0]):
                code, report = self.cli(*command, "--platform", "codex", "--retirement-backup-root", str(vault))
                self.assertEqual(code, 2, report)
                self.assertTrue(report["graftRetirement"]["blocked"])
                self.assertEqual(keep.read_bytes(), b"must remain\n")
                self.assertFalse((self.codex / "AGENTS.md").exists())

    def test_reset_confirmation_binds_an_external_skill_appearing_after_preview(self):
        installed = self.set_server()
        args = self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp"))
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        view = plan["graftRetirement"]
        skill = self.skills / "diagnosing-bugs"
        row = next(row for row in view["extraDirectoryEffects"] if row["target"] == str(skill))
        self.assertEqual((row["effect"], row["before"]["type"]), ("install", "absent"))
        skill.mkdir()
        note = skill / "operator-note"
        note.write_bytes(b"keep new work\n")
        code, refused = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 2, refused)
        self.assertEqual(self.config.read_bytes(), installed)
        self.assertEqual(note.read_bytes(), b"keep new work\n")
        self.assertTrue(self.launcher.exists())

    def test_proven_reset_requires_displayed_confirmation_and_supports_rollback(self):
        raw = self.set_server()
        args = self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp"))
        vault = self.root / "vault"
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan["graftRetirement"])
        view = plan["graftRetirement"]
        self.assertEqual(view["targetsToRetire"], [str(self.config)])
        self.assertIn(str(self.config), view["globalEffects"])
        self.assertRegex(view["confirmationId"], r"^[a-f0-9]{64}$")
        code, refused = self.cli("reset", "--yes", *args)
        self.assertEqual((code, refused["retirementResult"]["status"]), (2, "blocked"))
        self.assertEqual(self.config.read_bytes(), raw)
        self.assertTrue(self.launcher.exists())
        self.assertEqual({path.name for path in vault.iterdir()}, {"rc2-output.json", "descriptor.json"})

        mode = self.config.stat().st_mode & 0o777
        code, applied = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 0, applied)
        receipt = applied["retirementResult"]
        self.assertEqual(receipt["status"], "cleaned")
        self.assertFalse(self.config.exists())
        self.assertFalse(self.launcher.exists())
        self.config.write_bytes(raw)
        vault_entries = set(vault.rglob("*"))
        blocked, retry = self.cli(
            "cleanup-legacy", "--phase", "apply", "--plan", receipt["plan_path"],
            "--cleanup-receipt", receipt["receipt_path"], "--confirm-cleanup", receipt["retirement_plan_id"],
        )
        self.assertEqual((blocked, retry["status"]), (2, "blocked"))
        self.assertEqual(self.config.read_bytes(), raw)
        self.assertEqual(set(vault.rglob("*")), vault_entries)
        self.config.unlink()
        rollback = subprocess.run([
            sys.executable, "-B", str(SCRIPTS / "onboard.py"), "cleanup-legacy",
            "--phase", "rollback", "--plan", receipt["plan_path"],
            "--cleanup-receipt", receipt["receipt_path"],
            "--confirm-cleanup", receipt["retirement_plan_id"], "--json",
        ], cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(rollback.returncode, 0, rollback.stdout)
        self.assertEqual(json.loads(rollback.stdout)["status"], "rolled-back")
        self.assertEqual(self.config.read_bytes(), raw)
        self.assertEqual(self.config.stat().st_mode & 0o777, mode)
        self.assertFalse(self.launcher.exists())  # Restores configuration, not deleted software.

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_reset_suppresses_global_template_alias_to_retiring_project_rules(self):
        project = self.root / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        agents.write_bytes(RC2_GRAFT_FENCE)
        alias = self.codex / "AGENTS.md"
        alias.symlink_to(agents)
        args = (
            "--projects-root", str(project),
            *self.retirement_args(self.historical_result(agents, "markdown", "graft-agents")),
        )

        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan["graftRetirement"])
        view = plan["graftRetirement"]
        self.assertEqual(view["skipTemplateWrites"], [str(agents)])
        self.assertNotIn(str(alias), [row["target"] for row in plan["operations"]])
        self.assertNotIn(str(agents), [row["target"] for row in plan["operations"]])
        code, explicit = self.cli("plan", "--action", "reset", "--global-agents-path", str(alias), *args)
        self.assertEqual(code, 0, explicit["graftRetirement"])
        self.assertEqual(explicit["graftRetirement"]["confirmationId"], view["confirmationId"])

        code, reset = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 0, reset)
        self.assertTrue(alias.is_symlink())
        self.assertFalse(agents.exists())
        self.assertTrue((project / ".gitignore").is_file())
        receipt = reset["retirementResult"]
        code, rollback = self.cli(
            "cleanup-legacy", "--phase", "rollback", "--plan", receipt["plan_path"],
            "--cleanup-receipt", receipt["receipt_path"],
            "--confirm-cleanup", receipt["retirement_plan_id"],
        )
        self.assertEqual((code, rollback["status"]), (0, "rolled-back"), rollback)
        self.assertEqual(agents.read_bytes(), RC2_GRAFT_FENCE)

    def test_human_reset_plan_discloses_every_entry_and_action(self):
        raw = self.set_server()
        vault = require_private_directory(self.root / "vault", create=True)
        original = vault / "project-before.md"
        original.write_bytes(b"# User rules\n\n")
        project = self.root / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        owned = original.read_bytes() + RC2_GRAFT_FENCE
        agents.write_bytes(owned)
        args = self.retirement_args(
            self.historical_result(self.config, "toml", "graft-mcp"),
            self.historical_result(agents, "markdown", "graft-agents", backup=original),
        )
        code, stdout = self.cli("plan", "--action", "reset", "--projects-root", f"{project},{project}",
                                *args, human=True)
        self.assertEqual(code, 0, stdout)
        confirmation = stdout.index("Confirm these targets with --confirm-retirement")
        self.assertLess(stdout.index(f"{str(self.config)!r}: 'sbtd-graft': remove-file"), confirmation)
        self.assertLess(stdout.index(f"{str(agents)!r}: 'graft-fence': edit"), confirmation)
        self.assertEqual(self.config.read_bytes(), raw)
        self.assertEqual(agents.read_bytes(), owned)

    def test_human_retirement_report_explains_invalid_config_without_echoing_bytes(self):
        self.config.write_bytes(b"fixture_private_value = [")
        for args in (("check",), ("plan", "--action", "reset")):
            with self.subTest(args=args):
                code, stdout = self.cli(*args, "--platform", "codex", human=True)
                self.assertEqual(code, 2, stdout)
                self.assertIn("Legacy retirement: blocked", stdout)
                self.assertIn(f"{ascii(str(self.config))}: invalid-config", stdout)
                self.assertNotIn("fixture_private_value", stdout)

    def test_reset_refuses_nested_preserved_config_before_any_installation(self):
        for skill in ("sbtd-workflow-onboard", "writing-for-agents"):
            with self.subTest(skill=skill):
                target = self.skills / skill
                domain = target / "private-domain"
                domain.mkdir(parents=True)
                config = domain / "config.toml"
                raw = b'[mcp_servers.keep]\ncommand = "user-tool"\n'
                config.write_bytes(raw)
                self.env["CODEX_HOME"] = str(domain)
                code, result = self.cli("reset", "--platform", "codex", "--yes")
                self.assertEqual(code, 2, result)
                report = result["graftRetirement"]
                self.assertEqual(report["items"], [])
                self.assertEqual(report["directoryOverlaps"], [
                    {"installationTarget": str(target), "retirementPath": str(config)},
                    {"installationTarget": str(target), "retirementPath": str(domain / "hooks.json")},
                ])
                self.assertIsNone(report["confirmationId"])
                self.assertEqual(config.read_bytes(), raw)
                self.assertFalse((domain / "hooks.json").exists())
                self.assertFalse((domain / "AGENTS.md").exists())
                self.assertEqual(self.launcher.read_bytes(), b"synthetic old launcher; must not execute\n")

    def test_renamed_launcher_reference_blocks_reset_before_installation(self):
        raw = self.set_server(name="renamed")
        for present in (True, False):
            with self.subTest(present=present):
                if not present:
                    self.launcher.unlink()
                code, result = self.cli("reset", "--platform", "codex", "--yes")
                self.assertEqual(code, 2, result)
                report = result["graftRetirement"]
                (item,) = report["items"]
                self.assertEqual((item["entry"], item["at_risk"], item["write_authority"]), ("renamed", True, False))
                self.assertEqual(item["launcher"]["present"], present)
                self.assertEqual(report["targetsToRetire"], [])
                self.assertEqual(self.config.read_bytes(), raw)
                self.assertFalse((self.codex / "AGENTS.md").exists())

    def test_overwritten_onboard_is_reported_without_recreating_launcher(self):
        raw = self.set_server()
        self.launcher.unlink()  # npx-style replacement of the fixture Onboard payload
        code, document = self.cli("check", "--platform", "codex")
        self.assertEqual(code, 0)
        items = document["graftRetirement"]["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["path"], str(self.config))
        self.assertTrue(items[0]["launcher"] is not None and not items[0]["launcher"]["present"])
        self.assertFalse(items[0]["write_authority"])
        self.assertEqual(self.config.read_bytes(), raw)
        self.assertFalse(self.launcher.exists())

    def test_unrelated_third_party_entry_does_not_authorize_retirement(self):
        raw = self.set_server(owned_shape=False)
        code, document = self.cli("plan", "--action", "reset", "--platform", "codex")
        self.assertEqual(code, 0)
        report = document["graftRetirement"]
        self.assertFalse(report["blocked"])
        self.assertEqual(report["targetsToRetire"], [])
        self.assertEqual(self.config.read_bytes(), raw)

    def test_omp_check_inspects_only_the_effective_profile_or_override(self):
        default = self.home / ".omp" / "agent" / "mcp.json"
        named = self.home / ".omp" / "profiles" / "work" / "agent" / "mcp.json"
        override = self.home / "private-agent" / "mcp.json"
        self.launcher.unlink()
        server = {
            "type": "stdio", "command": sys.executable,
            "args": ["-E", "-s", str(self.launcher), "mcp", "--node",
                     str(self.root / "node"), "--entry", str(self.root / "cli.js")],
            "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
        }
        original = json.dumps({"mcpServers": {"sbtd-graft": server}}).encode()
        for config in (default, named, override):
            config.parent.mkdir(parents=True)
            config.write_bytes(original)
        self.env["PI_CODING_AGENT_DIR"] = str(override.parent)
        for profile, expected in (("", override), ("work", named)):
            with self.subTest(profile=profile):
                self.env["OMP_PROFILE"] = profile
                code, report = self.cli("check", "--platform", "omp")
                self.assertEqual(code, 0)
                rows = report["graftRetirement"]["items"]
                self.assertEqual([row["path"] for row in rows], [str(expected)])
                self.assertFalse(rows[0]["launcher"]["present"])
                self.assertFalse(rows[0]["write_authority"])
                for path in (default, named, override):
                    self.assertEqual(path.read_bytes(), original)

    def test_read_only_check_and_init_plan_allow_config_home_inside_project(self):
        project = self.root / "selected"
        domain = project / "config"
        domain.mkdir(parents=True)
        config = domain / "config.toml"
        original = b'# private project domain\nmodel = "fixture"\n'
        config.write_bytes(original)
        self.env["CODEX_HOME"] = str(domain)
        for command in (("check",), ("plan", "--action", "init")):
            with self.subTest(command=command[0]):
                code, result = self.cli(*command, "--platform", "codex", "--projects-root", str(project))
                self.assertEqual(code, 0, result)
                self.assertFalse(result["graftRetirement"]["blocked"])
                self.assertEqual(config.read_bytes(), original)
                self.assertFalse((project / ".gitignore").exists())

    def test_omp_reset_blocks_dynamic_sources_only_when_replacing_a_live_launcher(self):
        self.env.update(PI_CONFIG_DIR="nested/omp", OMP_PROFILE="work")
        config_root = self.home / "nested/omp"
        active = config_root / "profiles/work"
        agent = active / "agent"
        agent.mkdir(parents=True)
        project = self.root / "project"
        project.mkdir()
        plan_args = ("--action", "reset", "--platform", "omp", "--projects-root", str(project))
        for source in (
            self.home / ".env", config_root / ".env", active / ".env", agent / ".env", project / ".env.local",
            active / "plugins/installed_plugins.json",
        ):
            with self.subTest(source=source):
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(b"inert fixture; do not parse\n")
                code, document = self.cli("plan", *plan_args)
                view = document["graftRetirement"]
                self.assertEqual((code, view["blocked"], view["reason"]), (2, True, "invalid-config"))
                self.assertIsNone(view.get("confirmationId"))
                self.assertTrue(self.launcher.exists())
                self.assertFalse((agent / "mcp.json").exists())
                self.assertFalse((project / ".gitignore").exists())
                source.unlink()
        self.launcher.unlink()
        (self.home / ".env").touch()
        registry = active / "plugins/installed_plugins.json"
        registry.touch()
        code, document = self.cli("plan", *plan_args)
        self.assertEqual(code, 0, document)
        self.assertFalse(document["graftRetirement"]["blocked"])

    def test_reset_only_blocks_unbound_omp_interpolation_when_a_launcher_is_live(self):
        config = self.home / ".omp/agent/mcp.json"
        config.parent.mkdir(parents=True)
        original = canonical_json_bytes({"mcpServers": {"ordinary": {
            "command": "${FIXTURE_INTERPRETER}", "args": ["ordinary.py"],
        }}})
        config.write_bytes(original)
        for live in (True, False):
            with self.subTest(live=live):
                if not live:
                    self.launcher.unlink()
                code, result = self.cli("plan", "--action", "reset", "--platform", "omp")
                view = result["graftRetirement"]
                self.assertEqual((code, view["blocked"]), (2, True) if live else (0, False), view)
                (item,) = view["items"]
                self.assertEqual((item["entry"], item["at_risk"], item["write_authority"]), ("ordinary", live, False))
                self.assertEqual(view["targetsToRetire"], [])
                self.assertEqual(config.read_bytes(), original)

    def test_reset_observes_native_and_claude_launches_from_the_same_omp_file(self):
        selected = self.root / "selected"
        alternate = self.root / "alternate" / "nested"
        selected.mkdir()
        alternate.mkdir(parents=True)
        relative = os.path.relpath(self.launcher, selected)
        unrelated = Path(os.path.normpath(alternate / relative))
        unrelated.parent.mkdir(parents=True)
        unrelated.write_bytes(b"inert unselected launcher")
        agent = self.home / ".omp/agent"
        agent.mkdir(parents=True)
        (agent / "config.yml").write_text("enabledProviders: [claude]\n", encoding="utf-8")
        self.env["CLAUDE_CONFIG_DIR"] = str(agent)
        config = agent / "mcp.json"

        for project, native_cwd in ((selected, alternate), (alternate, selected)):
            with self.subTest(project=project):
                original = canonical_json_bytes({"mcpServers": {"retained": {
                    "command": sys.executable, "args": [relative], "cwd": str(native_cwd),
                }}})
                config.write_bytes(original)
                code, result = self.cli("plan", "--action", "reset", "--platform", "omp",
                                        "--projects-root", str(project))
                view = result["graftRetirement"]
                self.assertEqual((code, view["blocked"]), (2, True), view)
                (item,) = view["items"]
                self.assertEqual(item["path"], str(config))
                self.assertEqual(Path(os.path.normpath(item["launcher"]["path"])), self.launcher)
                self.assertTrue(item["at_risk"])
                self.assertFalse(item["write_authority"])
                self.assertEqual(view["targetsToRetire"], [])
                self.assertEqual(config.read_bytes(), original)
                self.assertTrue(self.launcher.is_file())

    @unittest.skipUnless(os.name == "nt", "requires Windows HOME precedence")
    def test_omp_reset_confirmation_uses_userprofile_for_both_preview_and_apply(self):
        different_home = self.root / "different-home"
        different_home.mkdir()
        self.env["HOME"] = str(different_home)
        target = self.home / ".omp/agent/mcp.json"
        target.parent.mkdir(parents=True)
        original = canonical_json_bytes({"mcpServers": {"sbtd-graft": {
            "type": "stdio", "command": sys.executable,
            "args": ["-E", "-s", str(self.launcher), "mcp", "--node", str(self.root / "node"),
                     "--entry", str(self.root / "cli.js")],
            "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
        }}})
        target.write_bytes(original)
        other = different_home / ".omp/agent/mcp.json"
        other.parent.mkdir(parents=True)
        other.write_bytes(b'{"mcpServers": {}}\n')
        args = self.retirement_args(self.historical_result(target, "json", "graft-omp-mcp"), platform="omp")
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        view = plan["graftRetirement"]
        self.assertEqual(view["targetsToRetire"], [str(target)])
        self.assertIsNotNone(view["confirmationId"])
        code, reset = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 0, reset)
        self.assertEqual(reset["retirementResult"]["status"], "cleaned")
        self.assertFalse(target.exists())
        self.assertFalse(self.launcher.exists())
        self.assertEqual(other.read_bytes(), b'{"mcpServers": {}}\n')

    def test_omp_reset_checks_the_alternate_config_only_in_the_selected_agent(self):
        default = self.home / ".omp/agent/.mcp.json"
        named = self.home / ".omp/profiles/work/agent/.mcp.json"
        override = self.home / "private-agent/.mcp.json"
        harmless = canonical_json_bytes({"mcpServers": {}})
        dependent = canonical_json_bytes({"mcpServers": {"sbtd-graft": {
            "type": "stdio", "command": sys.executable,
            "args": ["-E", "-s", str(self.launcher), "mcp", "--node",
                     str(self.root / "node"), "--entry", str(self.root / "cli.js")],
            "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
        }}})
        for path, raw in ((default, dependent), (named, dependent), (override, harmless)):
            path.parent.mkdir(parents=True)
            path.write_bytes(raw)
        named.with_name("mcp.json").write_bytes(harmless)
        self.env["PI_CODING_AGENT_DIR"] = str(override.parent)
        code, preview = self.cli("plan", "--action", "reset", "--platform", "omp")
        self.assertEqual(code, 0, preview["graftRetirement"])
        self.assertEqual(preview["graftRetirement"]["items"], [])
        self.env["OMP_PROFILE"] = "work"
        args = self.retirement_args(self.historical_result(named, "json", "graft-omp-mcp"), platform="omp")
        code, reset = self.cli("reset", "--yes", *args)
        self.assertEqual(code, 2, reset)
        report = reset["graftRetirement"]
        (row,) = report["items"]
        self.assertEqual((row["path"], row["at_risk"], row["write_authority"]), (str(named), True, False))
        self.assertEqual(report["targetsToRetire"], [])
        self.assertTrue(self.launcher.is_file())
        self.assertEqual(default.read_bytes(), dependent)
        self.assertEqual(named.read_bytes(), dependent)
        self.assertEqual(override.read_bytes(), harmless)

    def test_omp_reset_observes_selected_project_registration_without_authority(self):
        selected = self.root / "selected"
        other = self.root / "other"
        other.mkdir()
        config = selected / ".omp" / "mcp.json"
        config.parent.mkdir(parents=True)
        original_launcher = self.launcher.read_bytes()
        original = canonical_json_bytes({"mcpServers": {"sbtd-graft": {
            "type": "stdio", "command": sys.executable,
            "args": ["-E", "-s", str(self.launcher), "mcp", "--node",
                     str(self.root / "node"), "--entry", str(self.root / "cli.js")],
            "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
        }}})
        config.write_bytes(original)

        code, omitted = self.cli("plan", "--action", "reset", "--platform", "omp",
                                 "--projects-root", str(other))
        self.assertEqual(code, 0, omitted["graftRetirement"])
        self.assertEqual(omitted["graftRetirement"]["items"], [])

        proof = self.historical_result(config, "json", "graft-omp-mcp")
        args = (*self.retirement_args(proof, platform="omp"),
                "--projects-root", str(selected), "--skip-project-agents")
        for mode, extra in (("plan", ("--action", "reset")), ("reset", ("--yes",))):
            with self.subTest(mode=mode):
                code, result = self.cli(mode, *extra, *args)
                view = result["graftRetirement"]
                self.assertEqual(code, 2, view)
                self.assertTrue(view["blocked"])
                self.assertEqual(view["targetsToRetire"], [])
                (row,) = view["items"]
                self.assertEqual(row["path"], str(config))
                self.assertTrue(row["at_risk"])
                self.assertFalse(row["write_authority"])
                self.assertFalse(row["global_effect"])
                self.assertEqual(config.read_bytes(), original)
                self.assertEqual(self.launcher.read_bytes(), original_launcher)
                self.assertFalse((self.codex / "AGENTS.md").exists())
                self.assertFalse((selected / ".gitignore").exists())

    def test_skipping_project_agents_does_not_hide_selected_project_registrations(self):
        project = self.root / "selected"
        config = project / ".codex/config.toml"
        config.parent.mkdir(parents=True)
        original = self.set_server()
        self.config.unlink()
        config.write_bytes(original)
        self.launcher.unlink()
        rules = project / "AGENTS.md"
        rules.write_bytes(b"<!-- graft:start -->\nUnselected rules fence.\n<!-- graft:end -->\n")
        args = ("--platform", "codex", "--projects-root", str(project), "--skip-project-agents")
        for command in (("check",), ("plan", "--action", "init")):
            with self.subTest(command=command):
                code, result = self.cli(*command, *args)
                view = result["graftRetirement"]
                self.assertEqual(code, 0, view)
                (item,) = view["items"]
                self.assertEqual((item["path"], item["status"]), (str(config), "dangling"))
                self.assertFalse(item["global_effect"])
                self.assertFalse(item["write_authority"])
                self.assertEqual(view["targetsToRetire"], [])
                self.assertEqual(config.read_bytes(), original)

    def test_claude_check_and_plan_accept_nested_project_selection(self):
        self.launcher.unlink()
        parent = self.root / "project"
        child = parent / "nested"
        child.mkdir(parents=True)
        for project in (parent, child):
            (project / "AGENTS.md").write_bytes(b"# Project rules\n")
        args = ("--platform", "claude", "--projects-root", f"{parent},{child}")
        for mode in ("check", "plan"):
            with self.subTest(mode=mode):
                code, result = self.cli(mode, *args)
                self.assertEqual(code, 0, result)
                self.assertFalse(result["graftRetirement"]["blocked"])
        for project in (parent, child):
            self.assertEqual((project / "AGENTS.md").read_bytes(), b"# Project rules\n")
            self.assertFalse((project / ".gitignore").exists())

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_duplicate_project_spelling_does_not_hide_a_linked_input(self):
        project = self.root / "project"
        project.mkdir()
        alias = self.root / "project-alias"
        alias.symlink_to(project, target_is_directory=True)
        code, report = self.cli(
            "plan", "--action", "reset", "--platform", "codex",
            "--projects-root", f"{project},{alias}",
        )
        self.assertEqual(code, 2, report)
        self.assertTrue(report["graftRetirement"]["blocked"])
        self.assertTrue(alias.is_symlink())

    def test_unproven_project_fence_is_not_replaced_by_reset_template(self):
        project = self.root / "project"
        project.mkdir()
        rules = project / "AGENTS.md"
        original = b"project-owned\n<!-- graft:start -->\ncustom\n<!-- graft:end -->\n"
        rules.write_bytes(original)
        for mode, extra in (("plan", ["--action", "reset"]), ("reset", ["--yes"])):
            with self.subTest(mode=mode):
                code, result = self.cli(mode, "--platform", "codex",
                                        "--projects-root", str(project), *extra)
                self.assertEqual(code, 2)
                self.assertTrue(result["graftRetirement"]["blocked"])
                self.assertEqual(rules.read_bytes(), original)
                self.assertFalse((project / ".gitignore").exists())

    def test_rootless_host_install_preserves_existing_configs_and_never_creates_missing_ones(self):
        omp = self.home / ".omp/agent/mcp.json"
        omp.parent.mkdir(parents=True)
        hooks = self.codex / "hooks.json"
        originals = {
            self.config: b'# operator settings\r\nmodel = "fixture"\r\n',
            hooks: b'{ "hooks": {} }\n',
            omp: b'{ "mcpServers": {} }\r\n',
        }
        for target, raw in originals.items():
            target.write_bytes(raw)
        for host in ("codex", "omp"):
            code, report = self.cli("init", "--platform", host, "--yes")
            self.assertEqual(code, 0, report)
            self.assertEqual({target: target.read_bytes() for target in originals}, originals)
        for target in originals:
            target.unlink()
        for host in ("codex", "omp"):
            code, report = self.cli("reset", "--platform", host, "--yes")
            self.assertEqual(code, 0, report)
            self.assertTrue(all(not target.exists() for target in originals))
        self.assertFalse((self.root / "AGENTS.md").exists())
        self.assertFalse((self.root / ".gitignore").exists())

    def test_rootless_reset_does_not_guess_which_domain_to_retire(self):
        code, document = self.cli("plan", "--action", "reset")
        self.assertEqual(code, 2)
        self.assertTrue(document["graftRetirement"]["blocked"])
        self.assertTrue(self.launcher.exists())


if __name__ == "__main__":
    unittest.main()
