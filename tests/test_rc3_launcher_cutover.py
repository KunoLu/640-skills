"""Consumer regressions for scoped withdrawal and ordinary setup parity."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_global_mcp_installation as setup_fixtures
from tests import compare_rc3_write_captures as write_capture

import onboard
import sbtd_cleanup_legacy as cleanup
import sbtd_upgrade_hosts as hosts
from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_migration_files import require_private_directory, snapshot
from tests.test_sbtd_upgrade_inventory import skill_names


class LauncherCutoverRepairTests(unittest.TestCase):
    def fixture(self):
        fixture = setup_fixtures.GlobalRetirementTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def retire(self, fixture, *, omp_config=None):
        fixture.set_server()
        omp, _ = fixture.set_omp_server(config=omp_config)
        codex = fixture.retire_separately(
            fixture.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault",
        )
        omp_receipt = fixture.retire_separately(
            omp, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault",
        )
        return omp, (codex, omp_receipt)

    def bindings(self, receipts):
        return tuple(arg for row in receipts for arg in ("--retirement-binding", row["plan_path"], row["receipt_path"]))

    def onboard(self, fixture, *args):
        argv = ["onboard.py", args[0], "--json", "--global-skills-dir", str(fixture.skills), *args[1:]]
        with (
            patch.dict(os.environ, fixture.env, clear=True),
            patch.object(sys, "argv", argv),
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()),
        ):
            code = onboard.main()
        return code, json.loads(output.getvalue())

    def test_bound_setup_holds_both_rollback_locks_through_withdrawal(self):
        for action in ("init", "reset"):
            with self.subTest(action=action):
                fixture = self.fixture()
                omp, receipts = self.retire(fixture)
                flags = self.bindings(receipts)
                code, planned = fixture.cli("plan", "--action", action, *flags)
                self.assertEqual(code, 0, planned)
                confirmation = planned["graftRetirement"]["confirmationId"]
                self.assertIsNotNone(confirmation)
                remove = onboard.remove_existing_target

                def withdraw(target):
                    if target == fixture.launcher.parent.parent:
                        for receipt in receipts:
                            blocked, code = cleanup.rollback_cleanup_legacy(
                                Path(receipt["plan_path"]), confirm_cleanup=receipt["retirement_plan_id"],
                                cleanup_receipt_path=Path(receipt["receipt_path"]), environ=fixture.env,
                            )
                            self.assertEqual((code, blocked["reason"]), (2, cleanup._CLEANUP_BUSY), blocked)
                    return remove(target)

                with patch.object(onboard, "remove_existing_target", side_effect=withdraw):
                    code, applied = self.onboard(fixture, action, "--yes", "--confirm-retirement", confirmation, *flags)
                self.assertEqual(code, 0, applied)
                self.assertFalse(fixture.launcher.exists())
                self.assertFalse(fixture.config.exists())
                self.assertFalse(omp.exists())
                for receipt in receipts:
                    self.assertEqual(list(Path(receipt["plan_path"]).parent.glob("cleanup-legacy-lock-*")), [])

    def test_combined_reset_holds_its_rollback_lock_through_withdrawal(self):
        fixture = self.fixture()
        fixture.set_server()
        flags = (*fixture.retirement_args(fixture.historical_result(fixture.config, "toml", "graft-mcp")),
                 "--retirement-domain", "omp")
        code, plan = fixture.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 0, plan)
        confirmation = plan["graftRetirement"]["confirmationId"]
        self.assertIsNotNone(confirmation)
        retire = cleanup.plan_reset_retirement
        remove = onboard.remove_existing_target
        published = {}

        def rollback():
            return cleanup.rollback_cleanup_legacy(
                Path(published["plan_path"]), confirm_cleanup=published["retirement_plan_id"],
                cleanup_receipt_path=Path(published["receipt_path"]), environ=fixture.env,
            )

        def require_busy():
            refused, code = rollback()
            self.assertEqual((code, refused["reason"]), (2, cleanup._CLEANUP_BUSY), refused)
            self.assertFalse(fixture.config.exists())

        def apply(**options):
            result = retire(**options)
            if options.get("confirm"):
                self.assertEqual(result["status"], "cleaned", result)
                published.update(result)
                require_busy()
            return result

        def withdraw(target):
            if target == fixture.launcher.parent.parent:
                require_busy()
            return remove(target)

        with (
            patch.object(cleanup, "plan_reset_retirement", side_effect=apply),
            patch.object(onboard, "remove_existing_target", side_effect=withdraw),
        ):
            code, applied = self.onboard(fixture, "reset", "--yes", "--confirm-retirement", confirmation, *flags)
        self.assertEqual(code, 0, applied)
        self.assertFalse(fixture.launcher.exists())
        refused, code = rollback()
        self.assertEqual((code, refused["reason"]), (2, cleanup._ROLLBACK_LAUNCHER_CONFLICT), refused)
        self.assertFalse(fixture.config.exists())
        self.assertEqual(list(Path(published["plan_path"]).parent.glob("cleanup-legacy-lock-*")), [])

    def test_upgrade_cannot_withdraw_using_stale_selected_omp_settings(self):
        fixture = self.fixture()
        old, current = (fixture.root / name for name in ("prior-claude", "current-claude"))
        old.mkdir()
        current.mkdir()
        fixture.env["CLAUDE_CONFIG_DIR"] = str(old)
        omp, receipts = self.retire(fixture)
        installed = fixture.launcher.parent.parent
        (installed / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
        vault = require_private_directory(fixture.root / "upgrade-vault", create=True)
        scope, plan_path = fixture.root / "upgrade-scope.json", vault / "plan.json"
        scope.write_bytes(canonical_json_bytes({
            "schema_version": 1, "skills_roots": [str(fixture.skills)],
            "decisions": {str(fixture.skills / name): "replace" if name == installed.name else "preserve"
                          for name in skill_names(setup_fixtures.SCRIPTS.parent)},
            "hosts": [{"id": "active-omp", "platform": "omp", "config_home": str(omp.parent.parent),
                       "config": str(omp), "runtime": {"python": None, "node": None, "cli": None},
                       "onboard_root": str(installed), "skills_roots": [str(fixture.skills)], "project_roots": []}],
            "retirement_bindings": [[row["plan_path"], row["receipt_path"]] for row in receipts],
        }))
        plan = ("--phase", "plan", "--scope", str(scope), "--backup-root", str(vault))
        code, planned = fixture.cli("upgrade", *plan, "--output", str(plan_path))
        self.assertEqual(code, 0, planned)
        original = snapshot(vault), snapshot(installed)
        fixture.env["CLAUDE_CONFIG_DIR"] = str(current)
        provider = current / "mcp.json"
        raw = canonical_json_bytes({"mcpServers": {"observer": {"command": sys.executable,
                                                                "args": [str(fixture.launcher)]}}})
        provider.write_bytes(raw)
        apply = ("--phase", "apply", "--plan", str(plan_path), "--confirm-plan", planned["plan"]["plan_id"], "--yes")
        for command in (plan, apply):
            with self.subTest(phase=command[1]):
                code, denied = fixture.cli("upgrade", *command)
                self.assertEqual((code, denied["reason"]), (2, "launcher-scope-unproven"), denied)
                self.assertEqual((snapshot(vault), snapshot(installed)), original)
                self.assertEqual(provider.read_bytes(), raw)

    def test_bound_setup_does_not_anchor_omp_agent_override_to_onboard_directory(self):
        fixture = self.fixture()
        selected = fixture.root / "session"
        selected.mkdir()
        fixture.env["PI_CODING_AGENT_DIR"] = str(fixture.root / "agent-override")
        _, receipts = self.retire(fixture, omp_config=fixture.root / "agent-override/mcp.json")
        fixture.env["PI_CODING_AGENT_DIR"] = "agent-override"
        config, raw = fixture.set_omp_server(config=selected / "agent-override/mcp.json")
        code, denied = fixture.cli(
            "plan", "--action", "reset", "--platform", "omp", "--projects-root", str(selected),
            "--skip-project-agents", *self.bindings(receipts),
        )
        report = denied["graftRetirement"]
        self.assertEqual((code, report["reason"], report.get("confirmationId")), (2, "launcher-scope-unproven", None), denied)
        self.assertTrue(fixture.launcher.is_file())
        self.assertEqual(config.read_bytes(), raw)
        self.assertFalse((selected / ".gitignore").exists())

    def test_dangling_omp_reset_refuses_a_relative_agent_override(self):
        fixture = self.fixture()
        fixture.launcher.unlink()
        project = fixture.root / "session"
        override = "agent-override"
        config, _ = fixture.set_omp_server(config=fixture.root / override / "mcp.json")
        fixture.set_omp_server(config=project / override / "mcp.json")
        flags = ("--projects-root", str(project), "--skip-project-agents",
                 *fixture.retirement_args(fixture.historical_result(config, "json", "graft-omp-mcp"), platform="omp"))
        before = snapshot(fixture.root)

        fixture.env["PI_CODING_AGENT_DIR"] = str(config.parent)
        code, planned = fixture.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 0, planned)
        view = planned["graftRetirement"]
        self.assertEqual(view["targetsToRetire"], [str(config)])
        confirmation = view["confirmationId"]
        self.assertIsNotNone(confirmation)

        fixture.env["PI_CODING_AGENT_DIR"] = override
        for command in (("plan", "--action", "reset"), ("reset", "--yes", "--confirm-retirement", confirmation)):
            with self.subTest(command=command[0]):
                code, denied = fixture.cli(*command, *flags)
                view = denied["graftRetirement"]
                self.assertEqual((code, view["reason"], view.get("confirmationId")),
                                 (2, "launcher-scope-unproven", None), denied)
                self.assertEqual(snapshot(fixture.root), before)

    def test_directory_reset_refuses_relative_omp_agent_across_selected_sessions(self):
        fixture = self.fixture()
        fixture.launcher.unlink()
        first, second = (fixture.root / name for name in ("first-session", "second-session"))
        first.mkdir()
        (first / "standalone-agent").mkdir()
        fixture.skills = second / "skills"
        override = Path("skills/sbtd-workflow-onboard/session-agent")
        config = second / override / "mcp.json"
        config.parent.mkdir(parents=True)
        config.write_bytes(b'{"mcpServers":{"ordinary":{"command":"fixture-tool"}}}\n')
        fixture.env["PI_CODING_AGENT_DIR"] = str(override)
        flags = ("--projects-root", f"{first},{second}", "--skip-project-agents")
        before = snapshot(fixture.root)

        for action, host, agent_dir in (
            ("init", "omp", str(first / "standalone-agent")),
            ("reset", "codex", str(override)),
        ):
            with self.subTest(action=action, host=host), patch.dict(
                fixture.env, {"PI_CODING_AGENT_DIR": agent_dir},
            ):
                code, plan = fixture.cli("plan", "--action", action, "--platform", host, *flags)
                self.assertEqual((code, plan["graftRetirement"]["blocked"]), (0, False), plan)
                self.assertEqual(snapshot(fixture.root), before)

        for command in (("plan", "--action", "init"), ("init", "--yes"),
                        ("plan", "--action", "reset"), ("reset", "--yes")):
            with self.subTest(command=command):
                code, denied = fixture.cli(*command, "--platform", "omp", *flags)
                if command[0] == "init":
                    self.assertEqual(code, 2, denied)
                    self.assertNotIn("retirementResult", denied)
                else:
                    view = denied["graftRetirement"]
                    self.assertEqual((code, view["blocked"], view["reason"], view.get("confirmationId")),
                                     (2, True, "launcher-scope-unproven", None), denied)
                self.assertEqual(snapshot(fixture.root), before)

    def test_dangling_omp_reset_refuses_project_dotenv_with_zero_writes(self):
        fixture = self.fixture()
        fixture.launcher.unlink()
        project = fixture.root / "session"
        project.mkdir()
        config, _ = fixture.set_omp_server()
        flags = ("--projects-root", str(project), "--skip-project-agents",
                 *fixture.retirement_args(fixture.historical_result(config, "json", "graft-omp-mcp"), platform="omp"))
        code, plan = fixture.cli("plan", "--action", "reset", *flags)
        view = plan["graftRetirement"]
        self.assertEqual((code, view["targetsToRetire"]), (0, [str(config)]), plan)
        confirmation = view["confirmationId"]
        self.assertIsNotNone(confirmation)

        (project / ".env.local").write_bytes(b"FIXTURE_SETTING=local\n")
        before = snapshot(fixture.root)
        for command in (("plan", "--action", "reset"), ("reset", "--yes", "--confirm-retirement", confirmation)):
            with self.subTest(command=command[0]):
                code, denied = fixture.cli(*command, *flags)
                view = denied["graftRetirement"]
                self.assertEqual((code, view["blocked"], view["reason"], view.get("confirmationId")),
                                 (2, True, "invalid-config", None), denied)
                self.assertEqual(snapshot(fixture.root), before)

    def test_standalone_cleanup_refuses_omp_dotenv_for_config_only_retirement(self):
        fixture = self.fixture()
        project = fixture.root / "session"
        project.mkdir()
        config, raw = fixture.set_omp_server()
        vault = require_private_directory(fixture.root / "vault", create=True)
        original = vault / "omp-before.json"
        neighbor = {"neighbor": {"command": "fixture-tool"}}
        original.write_bytes(canonical_json_bytes({"mcpServers": neighbor}))
        document = json.loads(raw)
        document["mcpServers"].update(neighbor)
        live = canonical_json_bytes(document)
        config.write_bytes(live)
        evidence = fixture.retirement_args(
            fixture.historical_result(config, "json", "graft-omp-mcp", backup=original), platform="omp",
        )[-1]

        def preview():
            return cleanup.plan_cleanup_legacy(
                [project], vault, skills_root=fixture.skills, environ=fixture.env, retirement_evidence=evidence,
            )

        planned, code = preview()
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        sealed = planned["cleanup_legacy"]
        (candidate,) = sealed["plan"]["payload"]["graftRetirement"]["candidates"]
        self.assertEqual((candidate["path"], candidate["action"]), (str(config), "edit"))
        apply = dict(confirm_cleanup=planned["plan_id"], environ=fixture.env)
        plan_path = Path(sealed["plan_path"])

        overlay = project / ".env.local"
        overlay.write_bytes(b"FIXTURE_SETTING=local\n")
        before = snapshot(fixture.root)
        refused, code = cleanup.apply_cleanup_legacy(plan_path, **apply)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.root), before)
        blocked, code = preview()
        self.assertEqual((code, blocked["status"]), (2, "blocked"), blocked)
        self.assertEqual(refused["reason"], blocked["reason"])
        self.assertEqual(config.read_bytes(), live)

        overlay.unlink()
        cleaned, code = cleanup.apply_cleanup_legacy(plan_path, **apply)
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        self.assertEqual(config.read_bytes(), original.read_bytes())
        self.assertTrue(fixture.launcher.is_file())

    @unittest.skipUnless(os.name == "nt", "requires native Windows case-sensitive reset roots")
    def test_windows_retirement_only_keeps_case_distinct_project_roots(self):
        fixture = self.fixture()
        parent = fixture.root / "case-sensitive"
        parent.mkdir()
        subprocess.run(
            ["fsutil", "file", "setCaseSensitiveInfo", str(parent), "enable"],
            check=True, capture_output=True, timeout=10,
        )
        roots = (parent / "Lab", parent / "lab")
        vault = require_private_directory(fixture.root / "vault", create=True)
        expected = {}
        evidence = []
        for index, root in enumerate(roots):
            root.mkdir()
            backup = vault / f"before-{index}.md"
            original = f"# {root.name} project rules\n\n".encode()
            backup.write_bytes(original)
            rules = root / "AGENTS.md"
            rules.write_bytes(original + setup_fixtures.RC2_GRAFT_FENCE)
            evidence.append(fixture.historical_result(rules, "markdown", "graft-agents", backup=backup))
            expected[str(rules)] = original
        self.assertFalse(roots[0].samefile(roots[1]))
        flags = ("--retirement-only", *fixture.retirement_args(*evidence))

        alias = parent.with_name("CASE-SENSITIVE") / roots[0].name
        self.assertTrue(alias.samefile(roots[0]))
        before = snapshot(fixture.root)
        code, refused = fixture.cli("plan", "--action", "reset", "--projects-root", f"{roots[0]},{alias}", *flags)
        view = refused["graftRetirement"]
        self.assertEqual((code, view["reason"], view.get("confirmationId")), (2, "scope-conflict", None), refused)
        self.assertEqual(snapshot(fixture.root), before)

        selected = ("--projects-root", ",".join(map(str, (*roots, roots[0]))))
        code, planned = fixture.cli("plan", "--action", "reset", *selected, *flags)
        view = planned["graftRetirement"]
        self.assertEqual(code, 0, planned)
        self.assertCountEqual(view["targetsToRetire"], expected)
        self.assertIsNotNone(view["confirmationId"])
        code, applied = fixture.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *selected, *flags)
        self.assertEqual(code, 0, applied)
        for path, original in expected.items():
            self.assertEqual(Path(path).read_bytes(), original)
        self.assertTrue(fixture.launcher.is_file())

    def test_standalone_omp_retirement_treats_blank_override_as_unset(self):
        fixture = self.fixture()
        fixture.env["PI_CODING_AGENT_DIR"] = " \t "
        config, _ = fixture.set_omp_server()
        unselected, original = fixture.set_omp_server(config=fixture.root / "unselected-agent/mcp.json")
        fixture.retire_separately(config, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        self.assertEqual(unselected.read_bytes(), original)

    def test_ordinary_reset_preserves_config_with_relative_omp_agent_override(self):
        fixture = self.fixture()
        fixture.launcher.unlink()
        fixture.env["PI_CODING_AGENT_DIR"] = "agent-override"
        config = fixture.root / "agent-override/mcp.json"
        config.parent.mkdir()
        original = b'{"mcpServers": {"ordinary": {"command": "fixture-tool"}}}\n'
        config.write_bytes(original)
        before = snapshot(fixture.root)
        code, denied = fixture.cli("reset", "--platform", "omp", "--yes")
        self.assertEqual(code, 2, denied)
        self.assertEqual(denied["graftRetirement"]["reason"], "launcher-scope-unproven")
        self.assertEqual(snapshot(fixture.root), before)

        # Re-preview the same selected domain with a fixed location before replacing the Skill.
        fixture.env["PI_CODING_AGENT_DIR"] = str(config.parent)
        code, applied = fixture.cli("reset", "--platform", "omp", "--yes")
        self.assertEqual(code, 0, applied)
        self.assertIsNone(applied["graftRetirement"]["confirmationId"])
        self.assertEqual(config.read_bytes(), original)
        self.assertTrue((fixture.skills / "sbtd-workflow-onboard/SKILL.md").is_file())

    def test_upgrade_probe_refuses_a_relative_omp_agent_override(self):
        fixture = self.fixture()
        override = "agent-override"
        config = fixture.root / override / "mcp.json"
        config.parent.mkdir()
        config.write_bytes(b'{"mcpServers": {}}\n')
        first, second = (fixture.root / name for name in ("first-session", "second-session"))
        first.mkdir()
        other, original = fixture.set_omp_server(config=second / override / "mcp.json")
        executable = fixture.root / "fixture-omp"
        executable.write_bytes(b"inert host fixture\n")
        scope = {"hosts": [{
            "id": "selected-omp", "platform": "omp", "config_home": str(config.parent), "config": str(config),
            "runtime": {"python": None, "node": None, "cli": None}, "project_roots": [str(first), str(second)],
            "executable": str(executable),
        }]}
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(fixture.root)
        fixture.env["PI_CODING_AGENT_DIR"] = override
        with (
            patch.dict(os.environ, fixture.env, clear=True),
            patch.object(hosts, "_spawn", side_effect=OSError("inert fixture; do not start a host")) as spawn,
        ):
            disk = hosts.verify_hosts(scope, probe=False)["hosts"][0]
            self.assertEqual(disk["host"]["status"], "unverified")
            denied = hosts.verify_hosts(scope, probe=True)["hosts"][0]
            load = denied["host"]["checks"]["host_load"]
            self.assertEqual((load["status"], load["reason"]), ("failed", "unsafe-registered-server"), denied)
            spawn.assert_not_called()

            os.environ["PI_CODING_AGENT_DIR"] = str(config.parent)
            unambiguous = hosts.verify_hosts(scope, probe=True)["hosts"][0]
            load = unambiguous["host"]["checks"]["host_load"]
            self.assertEqual((load["status"], load["reason"]), ("unavailable", "host-cli-unavailable"), unambiguous)
            spawn.assert_called_once()
        self.assertEqual(other.read_bytes(), original)

    def test_absolute_shell_operand_with_unresolved_segment_withholds_confirmation(self):
        fixture = self.fixture()
        _, receipts = self.retire(fixture)
        hooks = fixture.codex / "hooks.json"
        selector = "%SBTD_TOOLS%" if os.name == "nt" else "$SBTD_TOOLS"
        operand = str(fixture.root / selector / "scripts/sbtd_graft_entry.py")
        ordinary = fixture.root / "ordinary.py"
        ordinary.write_bytes(b"# Inert fixture; never executed\n")
        flags = self.bindings(receipts)
        for command, blocked in ((f'python "{ordinary}" "{operand}"', False), (f'python "{operand}"', True)):
            with self.subTest(blocked=blocked):
                raw = canonical_json_bytes({"hooks": {"SessionStart": [{"hooks": [{"command": command}]}]}})
                hooks.write_bytes(raw)
                code, result = fixture.cli("plan", "--action", "reset", *flags)
                report = result["graftRetirement"]
                if blocked:
                    self.assertEqual((code, report["reason"], report.get("confirmationId")),
                                     (2, "launcher-scope-unproven", None), result)
                else:
                    self.assertEqual(code, 0, result)
                    self.assertIsNotNone(report["confirmationId"])
                self.assertTrue(fixture.launcher.is_file())
                self.assertEqual(hooks.read_bytes(), raw)

    def test_bound_withdrawal_rechecks_relative_execution_operands(self):
        from sbtd_launcher_retirement import bind_launcher_retirements, require_launcher_retirements

        fixture = self.fixture()
        target = fixture.launcher.parent.parent
        hooks = fixture.codex / "hooks.json"
        omp = fixture.home / ".omp/agent/mcp.json"
        domains = [
            {"host": "codex", "projects": [], "configs": [
                {"role": "codex-mcp", "path": str(fixture.config)}, {"role": "codex-hooks", "path": str(hooks)},
            ]},
            {"host": "omp", "projects": [], "configs": [{"role": "omp-mcp", "path": str(omp)}]},
        ]
        interpreter, script = fixture.root / "python", fixture.root / "worker.py"
        interpreter.write_bytes(b"inert interpreter fixture\n")
        script.write_bytes(b"# Inert fixture; never executed\n")
        launcher = fixture.launcher.read_bytes()

        def register(command):
            raw = canonical_json_bytes({"hooks": {"SessionStart": [{"hooks": [{"command": command}]}]}})
            hooks.write_bytes(raw)
            return raw

        def bind():
            return bind_launcher_retirements((), targets=[target], environ=fixture.env, selected=domains)

        register(f'"{interpreter}" "{script}" "notes/data.txt"')
        with patch.object(subprocess, "Popen", side_effect=AssertionError("withdrawal guard must not spawn")):
            bindings = bind()
            self.assertEqual([row["target"] for row in bindings], [str(target)])
            for command in ('"./bin/fixture-tool"', f'"{interpreter}" "worker.py"'):
                with self.subTest(command=command):
                    raw = register(command)
                    with self.assertRaises(ContractError) as preview:
                        bind()
                    self.assertEqual(preview.exception.code, "launcher-scope-unproven")
                    with self.assertRaises(ContractError) as cutover:
                        require_launcher_retirements(bindings, target=target, environ=fixture.env)
                    self.assertEqual(cutover.exception.code, "launcher-scope-unproven")
                    self.assertEqual(hooks.read_bytes(), raw)
                    self.assertEqual(fixture.launcher.read_bytes(), launcher)

    def test_proven_registration_with_unproven_launcher_cannot_be_retired(self):
        fixture = self.fixture()
        original = fixture.set_server()
        fixture.launcher.unlink()
        fixture.launcher.mkdir()
        flags = ("--retirement-only", *fixture.retirement_args(
            fixture.historical_result(fixture.config, "toml", "graft-mcp"),
        ))
        code, denied = fixture.cli("plan", "--action", "reset", *flags)
        view = denied["graftRetirement"]
        (item,) = view["items"]
        self.assertEqual((code, view.get("confirmationId"), item["verification"], item["launcher"]["presence"]),
                         (2, None, "proven", "unknown"), denied)
        self.assertFalse(item["write_authority"])
        self.assertEqual(fixture.config.read_bytes(), original)

    @unittest.skipUnless(os.name == "posix", "native POSIX file withdrawal")
    def test_file_withdrawal_witness_precedes_posix_disposal(self):
        fixture = self.fixture()
        original = fixture.set_server()
        flags = ("--retirement-only", *fixture.retirement_args(
            fixture.historical_result(fixture.config, "toml", "graft-mcp"),
        ))
        code, planned = fixture.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 0, planned)
        unlink = Path.unlink

        def fail_disposal(path, *args, **options):
            if path.name == "original" and path.parent.name.startswith(".sbtd-migration-held-") and path.parent.parent == fixture.codex:
                raise PermissionError("fixture blocks disposal of a verified held original")
            return unlink(path, *args, **options)

        with patch.object(Path, "unlink", fail_disposal):
            code, result = self.onboard(
                fixture, "reset", "--yes", "--confirm-retirement", planned["graftRetirement"]["confirmationId"], *flags,
            )
        failed = result["retirementResult"]
        self.assertEqual((code, failed["status"], failed["writes"]), (3, "failed", True), result)
        receipt = json.loads(Path(failed["receipt_path"]).read_bytes())
        (row,) = receipt["payload"]["results"]
        self.assertEqual(row["after"], {"type": "absent", "checksum": None})
        self.assertIn("publication_error", row)
        self.assertTrue(Path(row["retirement_receipt"]).is_file())
        self.assertFalse(fixture.config.exists())
        code, restored = fixture.cli(
            "cleanup-legacy", "--phase", "rollback", "--plan", failed["plan_path"],
            "--cleanup-receipt", failed["receipt_path"], "--confirm-cleanup", failed["retirement_plan_id"],
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(fixture.config.read_bytes(), original)

    @unittest.skipUnless(hasattr(os, "chflags") and hasattr(stat, "UF_IMMUTABLE"), "native BSD file flags")
    def test_ordinary_project_setup_preserves_bsd_source_flags(self):
        fixture = self.fixture()
        project = fixture.root / "project"
        project.mkdir()
        template = fixture.root / "rules-template"
        template.write_bytes(b"# Fixture project rules\n")
        flags = stat.UF_NODUMP | stat.UF_IMMUTABLE
        target = project / "AGENTS.md"
        os.chflags(template, flags)
        self.addCleanup(os.chflags, template, 0)
        try:
            with patch.object(onboard, "PROJECT_AGENTS_TEMPLATE", template):
                code, setup = self.onboard(fixture, "init-projects", "--projects-root", str(project), "--yes")
        finally:
            if target.is_file():
                self.addCleanup(os.chflags, target, 0)
        self.assertEqual(code, 0, setup)
        self.assertEqual(target.read_bytes(), b"# Fixture project rules\n")
        self.assertEqual(target.stat().st_flags & flags, flags)

    @unittest.skipUnless(hasattr(os, "chflags") and hasattr(stat, "UF_NODUMP"), "native BSD file flags")
    def test_write_capture_rejects_bsd_flag_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "rules"
            target.write_bytes(b"unchanged")
            before = write_capture.tree(root)
            os.chflags(target, target.stat().st_flags ^ stat.UF_NODUMP)
            with self.assertRaisesRegex(ValueError, "unexpected difference"):
                write_capture.same(before, write_capture.tree(root), "ordinary rules metadata")
