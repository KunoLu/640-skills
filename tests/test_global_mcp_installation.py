"""Real Onboard CLI checks at the shared-launcher overwrite boundary."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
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
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"


sys.path.insert(0, str(SCRIPTS))
from onboard_contracts import canonical_json_bytes, operation_id, resource_id
from sbtd_migration_files import require_private_directory, snapshot
from test_sbtd_retirement import (
    RC2_GRAFT_FENCE, released_codex_hook_groups, released_codex_hooks_bytes, released_codex_mcp_bytes,
)
from tests.retirement_fixture import observe_package_cutover, retirement_fixture_root


class GlobalRetirementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = retirement_fixture_root(tmp.name)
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
        skills_args = ["--global-skills-dir", str(self.skills)] if mode not in {"cleanup-legacy", "upgrade"} else []
        run = subprocess.run([sys.executable, "-B", str(SCRIPTS / "onboard.py"), mode,
                              *skills_args, *([] if human else ["--json"]), *args],
                             env=self.env, cwd=self.root, capture_output=True, text=True, timeout=30)
        return run.returncode, run.stdout if human else json.loads(run.stdout)

    def set_server(self, owned_shape=True, *, name="sbtd-graft", launcher=None):
        args = ["-E", "-s", str(launcher or self.launcher), "mcp", "--node", str(self.root / "node"),
                "--entry", str(self.root / "cli.js")] if owned_shape else []
        raw = released_codex_mcp_bytes(b"", {name: {"command": sys.executable, "args": args}})
        self.config.write_bytes(raw)
        return raw

    def set_omp_server(self, *, launcher=None, config=None):
        if config is None:
            profile = self.env.get("OMP_PROFILE", "")
            agent = self.home / ".omp"
            if profile and profile != "default":
                agent /= Path("profiles") / profile
            config = agent / "agent/mcp.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        raw = canonical_json_bytes({"mcpServers": {"sbtd-graft": {
            "type": "stdio", "command": sys.executable,
            "args": ["-E", "-s", str(launcher or self.launcher), "mcp",
                     "--node", str(self.root / "node"), "--entry", str(self.root / "cli.js")],
            "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
        }}})
        config.write_bytes(raw)
        return config, raw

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

    def retirement_args(self, *results, platform="codex", vault_name="vault"):
        vault = require_private_directory(self.root / vault_name, create=True)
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

    def retire_separately(self, config, owner, selector, *, host, vault_name, projects=()):
        args = (
            "--retirement-only",
            *self.retirement_args(self.historical_result(config, owner, selector),
                                  platform=host, vault_name=vault_name),
        )
        if projects:
            args += ("--projects-root", ",".join(map(str, projects)))
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        view = plan["graftRetirement"]
        self.assertEqual(view["targetsToRetire"], [str(config)])
        before = config.read_bytes()
        rules_before = snapshot(self.codex / "AGENTS.md")
        code, refused = self.cli("reset", "--yes", *args)
        self.assertEqual((code, refused["retirementResult"]["writes"]), (2, False), refused)
        self.assertEqual(config.read_bytes(), before)
        code, applied = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 0, applied)
        self.assertEqual(applied["retirementResult"]["status"], "cleaned")
        self.assertFalse(config.exists())
        self.assertTrue(self.launcher.is_file())
        self.assertEqual(snapshot(self.codex / "AGENTS.md"), rules_before)
        return applied["retirementResult"]

    def test_upgrade_retry_keeps_completed_receipt_domain_only_for_observation(self):
        import sbtd_upgrade
        from onboard_contracts import ContractError
        from tests.test_sbtd_upgrade_inventory import skill_names

        first = self.launcher.parent.parent
        pending = self.home / "z-skills" / first.name
        pending_launcher = pending / "scripts/sbtd_graft_entry.py"
        pending_launcher.parent.mkdir(parents=True)
        pending_launcher.write_bytes(b"inert second launcher\n")
        for target in (first, pending):
            (target / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")

        self.set_server(launcher=pending_launcher)
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        previous = self.env.copy()
        other = self.root / "second-account"
        agent = other / "selected-agent"
        provider = other / "explicit-claude"
        provider.mkdir(parents=True)
        selected_project = self.root / "selected-project"
        selected_project.mkdir()
        self.env.update(HOME=str(other), USERPROFILE=str(other), PI_CODING_AGENT_DIR=str(agent),
                        CLAUDE_CONFIG_DIR="~/explicit-claude")
        omp, _ = self.set_omp_server(config=agent / "mcp.json")
        retired = self.retire_separately(
            omp, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault", projects=(selected_project,),
        )
        self.env = previous
        unselected = self.home / ".omp/agent/mcp.json"
        unselected.parent.mkdir(parents=True)
        unselected.write_bytes(b"inert invalid unselected registration")
        ambient_registry = self.home / "explicit-claude/plugins/installed_plugins.json"
        ambient_registry.parent.mkdir(parents=True)
        ambient_registry.write_bytes(b"inert invalid unselected registry")

        vault = require_private_directory(self.root / "upgrade", create=True)
        plan_path = vault / "upgrade-plan.json"
        scope_path = self.root / "scope.json"
        scope_path.write_bytes(canonical_json_bytes({
            "schema_version": 1, "skills_roots": [str(first.parent), str(pending.parent)],
            "decisions": {str(root / name): "replace" if name == first.name else "preserve"
                          for root in (first.parent, pending.parent) for name in skill_names(SCRIPTS.parent)},
            "retirement_bindings": [[row["plan_path"], row["receipt_path"]] for row in (codex, retired)],
        }))
        code, preview = self.cli("upgrade", "--phase", "plan", "--scope", str(scope_path),
                                 "--backup-root", str(vault), "--output", str(plan_path))
        self.assertEqual(code, 0, preview)
        plan = preview["plan"]
        coverage = {binding["target"]: binding["domains"] for binding in plan["payload"]["graftRetirement"]["launcher_bindings"]}
        self.assertIsNotNone(next(domain for domain in coverage[str(first)] if domain["host"] == "omp")["retirement"])
        self.assertIsNone(next(domain for domain in coverage[str(pending)] if domain["host"] == "omp")["retirement"])

        write = sbtd_upgrade._write_resource

        def stop_before_second(resource, *args):
            if resource["target"] == str(pending):
                self.assertFalse(self.launcher.exists())
                raise ContractError("write-failed", "fixture stops before the second write")
            return write(resource, *args)

        def first_executor(_runner, _argv, **_options):
            return sbtd_upgrade._apply_upgrade_local(
                plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
            )

        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sbtd_upgrade, "_write_resource", stop_before_second),
            patch.object(sbtd_upgrade, "_run_isolated", first_executor),
        ):
            partial = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
        self.assertEqual(partial["status"], "partial")
        outcomes = {row["target"]: row for row in partial["payload"]["resources"]}
        self.assertEqual((outcomes[str(first)]["result"], outcomes[str(pending)]["result"]), ("succeeded", "failed"))
        first_identity, first_state = first.stat(), snapshot(first)
        # The completed receipt no longer matches live deletion. Its account
        # still supplies observation, not authority to touch this new file.
        foreign = b'{"mcpServers": {}}\n'
        omp.write_bytes(foreign)
        inherited = provider / "mcp.json"
        dependency = canonical_json_bytes({"mcpServers": {
            "foreign": {"command": sys.executable, "args": [str(pending_launcher)]},
        }})
        inherited.write_bytes(dependency)
        retry = ("--phase", "apply", "--plan", str(plan_path), "--confirm-plan", plan["plan_id"],
                 "--yes", "--receipt", partial["receipt_path"])
        before = snapshot(vault)
        registry = provider / "plugins/installed_plugins.json"
        registry.parent.mkdir()
        registry.write_bytes(b"inert selected registry")
        code, denied = self.cli("upgrade", *retry)
        self.assertEqual((code, denied["reason"]), (2, "invalid-config"))
        self.assertEqual(snapshot(vault), before)
        self.assertEqual(registry.read_bytes(), b"inert selected registry")
        self.assertTrue(pending_launcher.exists())
        registry.unlink()
        code, denied = self.cli("upgrade", *retry)
        self.assertEqual((code, denied["reason"]), (2, "launcher-dependency"))
        self.assertEqual(snapshot(vault), before)
        self.assertEqual(inherited.read_bytes(), dependency)
        self.assertTrue(pending_launcher.exists())
        inherited.unlink()

        code, complete = self.cli("upgrade", *retry)
        self.assertEqual(code, 0, complete)
        self.assertEqual(complete["status"], "complete")
        self.assertTrue(complete["payload"]["executor"]["isolated"])
        self.assertEqual(complete["payload"]["previous_receipt_id"], partial["receipt_id"])
        outcomes = {row["target"]: row for row in complete["payload"]["resources"]}
        self.assertEqual((outcomes[str(first)]["result"], outcomes[str(pending)]["result"]),
                         ("skipped-complete", "succeeded"))
        self.assertTrue(os.path.samestat(first_identity, first.stat()))
        self.assertEqual(snapshot(first), first_state)
        self.assertFalse(pending_launcher.exists())
        self.assertEqual(omp.read_bytes(), foreign)
        self.assertFalse(self.config.exists())
        self.assertEqual(unselected.read_bytes(), b"inert invalid unselected registration")
        self.assertEqual(ambient_registry.read_bytes(), b"inert invalid unselected registry")
        code, verification = self.cli("upgrade", "--phase", "verify", "--plan", str(plan_path),
                                      "--receipt", complete["receipt_path"], "--probe", "--yes")
        self.assertEqual(code, 2, verification)
        self.assertEqual(verification["payload"]["hosts"]["hosts"], [])
        self.assertEqual(verification["payload"]["hosts"]["probe_refusal"],
                         {"status": "blocked", "reason": "receipt-scope-observation-only"})

    def test_public_upgrade_revalidates_separate_launcher_retirement_receipts(self):
        from tests.test_sbtd_upgrade_inventory import skill_names

        onboard = self.launcher.parent.parent
        (onboard / "SKILL.md").write_text("---\nname: sbtd-workflow-onboard\n---\nold\n", encoding="utf-8")
        self.set_server()
        omp, omp_raw = self.set_omp_server()
        vault = require_private_directory(self.root / "upgrade", create=True)
        scope_file = self.root / "upgrade-scope.json"
        plan_file = vault / "upgrade-plan.json"
        scope = {
            "schema_version": 1, "skills_roots": [str(self.skills)],
            "decisions": {
                str(self.skills / name): "replace" if name == onboard.name else "preserve"
                for name in skill_names(SCRIPTS.parent)
            },
        }
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        scope["retirement_bindings"] = [[codex["plan_path"], codex["receipt_path"]]]
        scope_file.write_bytes(canonical_json_bytes(scope))
        plan_args = ("--phase", "plan", "--scope", str(scope_file), "--backup-root", str(vault))
        code, denied = self.cli("upgrade", *plan_args)
        self.assertEqual(code, 2, denied)
        self.assertEqual(denied["reason"], "launcher-scope-unproven")
        self.assertTrue(self.launcher.is_file())
        self.assertEqual(omp.read_bytes(), omp_raw)
        self.assertEqual(list(vault.iterdir()), [])

        completed = self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        scope["retirement_bindings"].append([completed["plan_path"], completed["receipt_path"]])
        scope_file.write_bytes(canonical_json_bytes(scope))
        code, planned = self.cli("upgrade", *plan_args, "--output", str(plan_file))
        self.assertEqual(code, 0, planned)
        authorized_plan = plan_file.read_bytes()
        plan = planned["plan"]
        (bound,) = plan["payload"]["graftRetirement"]["launcher_bindings"]
        self.assertEqual(
            {item["retirement"]["receipt_ref"]["path"] for item in bound["domains"]},
            {codex["receipt_path"], completed["receipt_path"]},
        )
        apply_args = ("--phase", "apply", "--plan", str(plan_file), "--confirm-plan", plan["plan_id"], "--yes")
        omp.write_bytes(omp_raw)
        code, denied = self.cli("upgrade", *apply_args)
        self.assertEqual(code, 2, denied)
        self.assertTrue(self.launcher.is_file())
        self.assertEqual(omp.read_bytes(), omp_raw)
        self.assertEqual(list(vault.iterdir()), [plan_file])
        self.assertEqual(plan_file.read_bytes(), authorized_plan)

        omp.unlink()
        code, applied = self.cli("upgrade", *apply_args)
        self.assertEqual(code, 0, applied)
        self.assertEqual(applied["status"], "complete")
        self.assertFalse(self.launcher.exists())
        self.assertFalse(self.config.exists())
        self.assertFalse(omp.exists())
        omp.write_bytes(omp_raw)
        before = snapshot(vault)
        verify_args = ("--phase", "verify", "--plan", str(plan_file),
                       "--receipt", applied["receipt_path"], "--probe", "--yes")
        code, verification = self.cli("upgrade", *verify_args)
        self.assertEqual(code, 2, verification)
        self.assertEqual(verification["status"], "blocked")
        self.assertEqual(verification["payload"]["hosts"]["hosts"], [])
        self.assertEqual(verification["payload"]["hosts"]["probe_refusal"],
                         {"status": "blocked", "reason": "receipt-scope-observation-only"})
        report = verification["payload"]["graftRetirement"]
        rows = [row for row in report["blocked"] if row["path"] == str(omp)]
        self.assertEqual(len(rows), 1, report["blocked"])
        (observed,) = rows
        self.assertEqual(observed["classification"], "dangling")
        self.assertFalse(observed["write_authority"])
        self.assertEqual(omp.read_bytes(), omp_raw)
        self.assertEqual(snapshot(vault), before)

    def test_upgrade_holds_exact_retirement_locks_through_withdrawal_and_receipt(self):
        import sbtd_cleanup_legacy as cleanup
        import sbtd_upgrade as upgrade
        from tests.test_sbtd_upgrade_inventory import skill_names

        onboard = self.launcher.parent.parent
        (onboard / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
        self.set_server()
        omp, _ = self.set_omp_server()
        pairs = [
            self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="z-omp-retirement"),
            self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="a-codex-retirement"),
        ]
        vault = require_private_directory(self.root / "upgrade", create=True)
        scope = {
            "schema_version": 1, "skills_roots": [str(self.skills)],
            "decisions": {str(self.skills / name): "replace" if name == onboard.name else "preserve"
                          for name in skill_names(SCRIPTS.parent)},
            "retirement_bindings": [[pair["plan_path"], pair["receipt_path"]] for pair in pairs],
        }
        retirement_paths = []
        for pair in pairs:
            path = Path(pair["plan_path"])
            retirement = cleanup._read_document(path, "plan_id", vault=path.parent)
            retirement_paths.append((path, Path(pair["receipt_path"]), retirement["plan_id"], cleanup._rollback_key(retirement)))
        exact_locks = sorted((str(path.parent), key) for path, _, _, key in retirement_paths)
        seen = []
        save = upgrade._save_once
        lock = cleanup._cleanup_execution_lock

        def require_busy(phase):
            for path, receipt, confirmation, key in retirement_paths:
                response, code = cleanup.rollback_cleanup_legacy(
                    path, confirm_cleanup=confirmation, cleanup_receipt_path=receipt, environ=self.env,
                )
                self.assertEqual((code, response["status"], response["reason"]), (2, "blocked", cleanup._CLEANUP_BUSY))
                self.assertTrue(all(not marker.exists() for marker in cleanup._rollback_paths(path.parent, key)))
            seen.append(phase)

        def withdraw():
            self.assertTrue(self.launcher.is_file())
            require_busy("withdrawal")

        def publish(path, document, private_root):
            if path.name.startswith("upgrade-receipt-") and document["payload"]["status"] == "complete":
                self.assertFalse(self.launcher.exists())
                require_busy("publication")
            return save(path, document, private_root)

        unrelated_key = "1" * 64
        unrelated_vault = Path(exact_locks[0][0])
        with (
            patch.dict(os.environ, self.env, clear=True),
            lock(unrelated_vault, unrelated_key),
            patch.object(cleanup, "_cleanup_execution_lock", wraps=lock) as acquired,
            observe_package_cutover(self, onboard, before_withdrawal=withdraw),
            patch.object(upgrade, "_save_once", side_effect=publish),
        ):
            plan = upgrade.plan_upgrade(scope, vault)
            receipt = upgrade._apply_upgrade_local(
                plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
            )
            self.assertEqual(receipt["status"], "complete")
            self.assertEqual(seen[:1], ["withdrawal"])
            self.assertEqual(set(seen[1:]), {"publication"})
            self.assertEqual([(str(call.args[0]), call.args[1]) for call in acquired.call_args_list[:2]], exact_locks)
            self.assertTrue((unrelated_vault / f"cleanup-legacy-lock-{unrelated_key}").exists())
        for directory, key in exact_locks:
            self.assertFalse((Path(directory) / f"cleanup-legacy-lock-{key}").exists())
        self.assertFalse(self.launcher.exists())
        self.assertFalse(self.config.exists())
        self.assertFalse(omp.exists())

    def test_shared_launcher_needs_exact_independently_completed_reset_receipts(self):
        codex_raw = self.set_server()
        omp, omp_raw = self.set_omp_server()
        independent = self.home / ".omp/profiles/unselected/agent/mcp.json"
        independent.parent.mkdir(parents=True)
        independent.write_bytes(b"intentionally invalid unselected input")
        origin = self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp"))
        for extra in ((), ("--retirement-domain", "omp")):
            code, refused = self.cli("reset", "--yes", *origin, *extra)
            self.assertEqual(code, 2, refused)
            self.assertTrue(self.launcher.is_file())
            self.assertEqual(self.config.read_bytes(), codex_raw)
            self.assertEqual(omp.read_bytes(), omp_raw)
            self.assertFalse((self.codex / "AGENTS.md").exists())
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        first = ("--retirement-binding", codex["plan_path"], codex["receipt_path"])
        code, refused = self.cli("plan", "--action", "reset", *first, "--retirement-domain", "omp")
        self.assertEqual(code, 2, refused)
        self.assertEqual(omp.read_bytes(), omp_raw)
        self.env["OMP_PROFILE"] = "work"
        shared_profile, _ = self.set_omp_server()
        work = self.retire_separately(shared_profile, "json", "graft-omp-mcp", host="omp", vault_name="work-vault")
        self.env["OMP_PROFILE"] = "default"
        first += ("--retirement-binding", work["plan_path"], work["receipt_path"])
        code, refused = self.cli("plan", "--action", "reset", *first, "--retirement-domain", "omp")
        self.assertEqual(code, 2, refused)
        self.assertEqual(omp.read_bytes(), omp_raw)
        code, refused = self.cli("plan", "--action", "reset",
                                 "--retirement-binding", work["plan_path"], codex["receipt_path"])
        self.assertEqual(code, 2, refused)
        completed = self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        args = (*first, "--retirement-binding", completed["plan_path"], completed["receipt_path"])
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        view = plan["graftRetirement"]
        self.assertEqual(view["targetsToRetire"], [])
        (covered,) = view["launcherRetirements"]
        self.assertEqual([row["path"] for row in covered["launchers"]], [str(self.launcher)])
        self.assertEqual(
            {row["retirement"]["receipt_ref"]["path"] for row in covered["domains"]},
            {codex["receipt_path"], completed["receipt_path"], work["receipt_path"]},
        )
        code, refused = self.cli("reset", "--yes", *args)
        self.assertEqual((code, refused["retirementResult"]["writes"]), (2, False), refused)
        self.assertTrue(self.launcher.is_file())
        code, applied = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 0, applied)
        self.assertFalse(self.launcher.exists())
        self.assertFalse(omp.exists())
        self.assertFalse(shared_profile.exists())
        self.assertFalse(self.config.exists())
        self.assertEqual(independent.read_bytes(), b"intentionally invalid unselected input")

    def test_reset_checks_final_project_in_receipt_only_omp_domain_at_preview_and_commit(self):
        import onboard

        self.set_server()
        omp, _ = self.set_omp_server()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        retired = self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        project = self.root / "selected"
        local = project / ".omp/mcp.json"
        local.parent.mkdir(parents=True)
        _, raw = self.set_omp_server(config=local)
        flags = ("--projects-root", str(project), "--skip-project-agents",
                 "--retirement-binding", codex["plan_path"], codex["receipt_path"],
                 "--retirement-binding", retired["plan_path"], retired["receipt_path"])

        code, refused = self.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 2, refused)
        self.assertEqual(refused["graftRetirement"]["reason"], "launcher-dependency")
        self.assertIsNone(refused["graftRetirement"]["confirmationId"])
        self.assertEqual(local.read_bytes(), raw)
        self.assertFalse((project / ".gitignore").exists())
        self.assertTrue(self.launcher.is_file())
        local.unlink()
        code, plan = self.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 0, plan)
        view = plan["graftRetirement"]
        domains = view["launcherRetirements"][0]["domains"]
        self.assertEqual({tuple(row["projects"]) for row in domains}, {(str(project),)})
        original = onboard.copy_operation

        def register_before_withdrawal(operation, **options):
            if operation.target == self.launcher.parent.parent:
                local.write_bytes(raw)
            return original(operation, **options)

        argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(self.skills),
                "--confirm-retirement", view["confirmationId"], *flags]
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(onboard, "copy_operation", side_effect=register_before_withdrawal),
            redirect_stdout(io.StringIO()) as out,
        ):
            code = onboard.main()
        result = json.loads(out.getvalue())
        self.assertEqual(code, 3, result)
        (failed,) = [row for row in result["operationResults"] if row["status"] == "failed"]
        self.assertEqual(failed["target"], str(self.launcher.parent.parent))
        self.assertIn("Bind each affected domain", failed["reason"])
        self.assertTrue(self.launcher.is_file())
        self.assertEqual(local.read_bytes(), raw)
        self.assertFalse(omp.exists())
        self.assertFalse(self.config.exists())

    def test_reset_rechecks_selected_cursor_mcp_at_preview_and_withdrawal(self):
        import onboard

        project = self.root / "selected"
        cursor = project / ".cursor" / "mcp.json"
        cursor.parent.mkdir(parents=True)
        alternate = self.root / "unselected" / ".cursor" / "mcp.json"
        alternate.parent.mkdir(parents=True)
        alternate.write_bytes(b"not a selected registration")
        raw = canonical_json_bytes({"mcpServers": {"fixture": {
            "command": sys.executable,
            "args": [os.path.relpath(self.launcher, project)],
            "cwd": str(alternate.parent),  # Cursor does not put this field in its OMP record.
        }}})
        self.set_server()
        omp, _ = self.set_omp_server()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="cursor-codex-vault")
        retired = self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="cursor-omp-vault")
        flags = ("--projects-root", str(project), "--skip-project-agents",
                 "--retirement-binding", codex["plan_path"], codex["receipt_path"],
                 "--retirement-binding", retired["plan_path"], retired["receipt_path"])
        cursor.write_bytes(raw)
        code, refused = self.cli("plan", "--action", "reset", *flags)
        self.assertEqual((code, refused["graftRetirement"]["reason"]), (2, "launcher-dependency"))
        self.assertIsNone(refused["graftRetirement"]["confirmationId"])
        self.assertEqual(cursor.read_bytes(), raw)
        self.assertTrue(self.launcher.is_file())

        settings = project / ".omp" / "config.yml"
        settings.parent.mkdir()
        for policy in ("disabledProviders: [cursor]\n", "mcp:\n  enableProjectConfig: false\n"):
            with self.subTest(policy=policy):
                settings.write_text(policy, encoding="utf-8")
                code, plan = self.cli("plan", "--action", "reset", *flags)
                self.assertEqual(code, 0, plan)
                self.assertNotIn(str(cursor), json.dumps(plan["graftRetirement"]))
                self.assertEqual(cursor.read_bytes(), raw)
        settings.unlink()
        cursor.unlink()
        code, plan = self.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 0, plan)
        original_copy = onboard.copy_operation

        def register_before_withdrawal(operation, **options):
            if operation.target == self.launcher.parent.parent:
                cursor.write_bytes(raw)
            return original_copy(operation, **options)

        argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(self.skills),
                "--confirm-retirement", plan["graftRetirement"]["confirmationId"], *flags]
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(onboard, "copy_operation", side_effect=register_before_withdrawal),
            redirect_stdout(io.StringIO()) as out,
        ):
            code = onboard.main()
        result = json.loads(out.getvalue())
        self.assertEqual(code, 3, result)
        (failure,) = [row for row in result["operationResults"] if row["status"] == "failed"]
        self.assertEqual(failure["target"], str(self.launcher.parent.parent))
        self.assertEqual(cursor.read_bytes(), raw)
        self.assertEqual(alternate.read_bytes(), b"not a selected registration")
        self.assertTrue(self.launcher.is_file())
        self.assertFalse(omp.exists())
        self.assertFalse(self.config.exists())

    def test_reset_binds_two_exact_explicit_omp_overrides_without_ambient_profile(self):
        self.set_server()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        flags = ["--retirement-binding", codex["plan_path"], codex["receipt_path"]]
        agents = {}
        for name in ("work", "secondary"):
            with self.subTest(name=name):
                agent = self.root / "overrides" / name
                self.env.update(PI_CODING_AGENT_DIR=str(agent), PI_CONFIG_DIR=f"omp-{name}")
                config, raw = self.set_omp_server(config=agent / "mcp.json")
                receipt = self.retire_separately(config, "json", "graft-omp-mcp", host="omp", vault_name=f"{name}-vault")
                flags.extend(("--retirement-binding", receipt["plan_path"], receipt["receipt_path"]))
                agents[name] = (agent, raw)
        del self.env["PI_CODING_AGENT_DIR"]
        del self.env["PI_CONFIG_DIR"]
        unselected = self.home / ".omp/profiles/unselected/agent/mcp.json"
        unselected.parent.mkdir(parents=True)
        unselected.write_bytes(b"inert invalid unselected registration")
        alternate = agents["secondary"][0] / ".mcp.json"
        alternate.write_bytes(agents["secondary"][1])
        code, refused = self.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 2, refused)
        self.assertEqual(refused["graftRetirement"]["reason"], "launcher-dependency")
        self.assertEqual(alternate.read_bytes(), agents["secondary"][1])
        alternate.unlink()
        code, plan = self.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 0, plan)
        (coverage,) = plan["graftRetirement"]["launcherRetirements"]
        self.assertEqual(
            {row["context"]["PI_CONFIG_DIR"]: row["context"]["PI_CODING_AGENT_DIR"]
             for row in coverage["domains"] if row["host"] == "omp"},
            {f"omp-{name}": str(agent) for name, (agent, _) in agents.items()},
        )
        code, applied = self.cli("reset", "--yes", *flags, "--confirm-retirement",
                                 plan["graftRetirement"]["confirmationId"])
        self.assertEqual(code, 0, applied)
        self.assertFalse(self.launcher.exists())
        self.assertEqual(unselected.read_bytes(), b"inert invalid unselected registration")

    def test_reset_rechecks_explicit_receipt_from_a_second_home(self):
        self.set_server()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        other_home = self.root / "omp-home"
        self.env.update(HOME=str(other_home), USERPROFILE=str(other_home))
        config, original = self.set_omp_server(config=other_home / ".omp/agent/mcp.json")
        retired = self.retire_separately(config, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home))
        unselected = self.home / ".omp/agent/mcp.json"
        unselected.parent.mkdir(parents=True)
        unselected.write_bytes(b"inert invalid ambient registration")
        codex_flags = ("--retirement-binding", codex["plan_path"], codex["receipt_path"])
        code, refused = self.cli("plan", "--action", "reset", *codex_flags)
        self.assertEqual(code, 2, refused)
        self.assertEqual(refused["graftRetirement"]["reason"], "launcher-scope-unproven")
        flags = (*codex_flags, "--retirement-binding", retired["plan_path"], retired["receipt_path"])
        code, plan = self.cli("plan", "--action", "reset", *flags)
        self.assertEqual(code, 0, plan)
        confirmation = plan["graftRetirement"]["confirmationId"]
        (coverage,) = plan["graftRetirement"]["launcherRetirements"]
        self.assertEqual({domain["host"]: domain["home"] for domain in coverage["domains"]},
                         {"codex": str(self.home), "omp": str(other_home)})
        self.assertIsNotNone(confirmation)

        # The second account is still checked at the final confirmed command.
        alias = config.with_name(".mcp.json")
        alias.write_bytes(original)
        code, refused = self.cli("reset", "--yes", "--confirm-retirement", confirmation, *flags)
        self.assertEqual(code, 2, refused)
        self.assertEqual(refused["graftRetirement"]["reason"], "launcher-dependency")
        self.assertEqual(alias.read_bytes(), original)
        self.assertTrue(self.launcher.is_file())
        alias.unlink()
        code, applied = self.cli("reset", "--yes", "--confirm-retirement", confirmation, *flags)
        self.assertEqual(code, 0, applied)
        self.assertFalse(self.launcher.exists())
        self.assertFalse(config.exists())
        self.assertEqual(unselected.read_bytes(), b"inert invalid ambient registration")

    def test_upgrade_rechecks_gemini_and_both_claude_source_interpretations(self):
        from tests.test_sbtd_upgrade_inventory import skill_names

        installed = self.launcher.parent.parent
        (installed / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
        agent = self.home / ".omp/agent"
        agent.mkdir(parents=True)
        project = self.root / "selected-project"
        project.mkdir()
        unselected = self.root / "unselected-project/.gemini/settings.json"
        unselected.parent.mkdir(parents=True)
        unselected.write_bytes(b"inert invalid unselected settings")
        self.env["CLAUDE_CONFIG_DIR"] = "~/claude-test"
        vault = require_private_directory(self.root / "upgrade", create=True)
        scope_path = self.root / "upgrade-scope.json"
        plan_path = vault / "upgrade-plan.json"
        scope_path.write_bytes(canonical_json_bytes({
            "schema_version": 1, "skills_roots": [str(self.skills)],
            "decisions": {str(self.skills / name): "replace" if name == installed.name else "preserve"
                          for name in skill_names(SCRIPTS.parent)},
            "hosts": [
                {"id": host, "platform": host, "config_home": str(home), "config": str(config),
                 "runtime": {"python": None, "node": None, "cli": None}, "onboard_root": str(installed),
                 "skills_roots": [str(self.skills)], "project_roots": [str(project)]}
                for host, home, config in (("codex", self.codex, self.config),
                                           ("omp", agent.parent, agent / "mcp.json"))
            ],
        }))
        plan_args = ("--phase", "plan", "--scope", str(scope_path), "--backup-root", str(vault))
        code, preview = self.cli("upgrade", *plan_args, "--output", str(plan_path))
        self.assertEqual(code, 0, preview)
        plan = preview["plan"]
        apply_args = ("--phase", "apply", "--plan", str(plan_path), "--confirm-plan", plan["plan_id"], "--yes")
        before = snapshot(vault)
        for config in (self.home / "claude-test/mcp.json", project / "~/claude-test/mcp.json",
                       project / ".gemini/settings.json"):
            with self.subTest(provider=config):
                config.parent.mkdir(parents=True)
                # Native Gemini ignores the registration's cwd field; the
                # relative launch argument is interpreted in the selected project.
                args = [os.path.relpath(self.launcher, project)] if config.parent.name == ".gemini" else [str(self.launcher)]
                raw = canonical_json_bytes({"mcpServers": {"observed": {
                    "command": sys.executable, "args": args, "cwd": str(unselected.parent.parent),
                }}})
                config.write_bytes(raw)
                code, denied = self.cli("upgrade", *plan_args)
                self.assertEqual(code, 2, denied)
                (dependency,) = denied["plan"]["payload"]["graftRetirement"]["blocked"]
                self.assertEqual(dependency["path"], str(config))
                self.assertFalse(dependency["write_authority"])
                code, denied = self.cli("upgrade", *apply_args)
                self.assertEqual((code, denied["reason"]), (2, "plan-stale"))
                self.assertEqual(config.read_bytes(), raw)
                self.assertEqual(snapshot(vault), before)
                self.assertTrue(self.launcher.is_file())
                config.unlink()
        for base in (self.home / "claude-test", project / "~/claude-test"):
            registry = base / "plugins/installed_plugins.json"
            registry.parent.mkdir()
            registry.write_bytes(b"inert selected plugin registry")
            code, denied = self.cli("upgrade", *apply_args)
            self.assertEqual((code, denied["reason"]), (2, "invalid-config"))
            self.assertEqual(registry.read_bytes(), b"inert selected plugin registry")
            self.assertEqual(snapshot(vault), before)
            self.assertTrue(self.launcher.is_file())
            registry.unlink()
        code, applied = self.cli("upgrade", *apply_args)
        self.assertEqual((code, applied["status"]), (0, "complete"), applied)
        self.assertFalse(self.launcher.exists())
        self.assertEqual(unselected.read_bytes(), b"inert invalid unselected settings")

    def test_upgrade_active_omp_agent_case_alias_retains_claude_and_overlay_settings(self):
        from tests.test_sbtd_upgrade_inventory import skill_names

        installed = self.launcher.parent.parent
        (installed / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
        root = self.home / ".omp"
        agent = root / "agent"
        agent.mkdir(parents=True)
        alias = root / "AGENT"
        if not alias.is_dir() or not alias.samefile(agent):
            self.skipTest("requires a case-insensitive active OMP agent directory")
        vault = require_private_directory(self.root / "upgrade", create=True)
        scope_path = self.root / "upgrade-scope.json"
        scope_path.write_bytes(canonical_json_bytes({
            "schema_version": 1, "skills_roots": [str(self.skills)],
            "decisions": {str(self.skills / name): "replace" if name == installed.name else "preserve"
                          for name in skill_names(SCRIPTS.parent)},
            "hosts": [
                {"id": host, "platform": host, "config_home": str(home), "config": str(config),
                 "runtime": {"python": None, "node": None, "cli": None}, "onboard_root": str(installed),
                 "skills_roots": [str(self.skills)], "project_roots": []}
                for host, home, config in (("codex", self.codex, self.config), ("omp", root, alias / "mcp.json"))
            ],
        }))
        args = ("--phase", "plan", "--scope", str(scope_path), "--backup-root", str(vault))
        code, planned = self.cli("upgrade", *args)
        self.assertEqual(code, 0, planned)
        custom_provider = self.root / "explicit-claude"
        custom_provider.mkdir()
        config = custom_provider / "mcp.json"
        raw = canonical_json_bytes({"mcpServers": {"foreign": {
            "command": sys.executable, "args": [str(self.launcher)],
        }}})
        config.write_bytes(raw)
        self.env["CLAUDE_CONFIG_DIR"] = str(custom_provider)
        code, denied = self.cli("upgrade", *args)
        self.assertEqual(code, 2, denied)
        (blocked,) = denied["plan"]["payload"]["graftRetirement"]["blocked"]
        self.assertEqual(blocked["path"], str(config))
        self.assertFalse(blocked["write_authority"])

        del self.env["CLAUDE_CONFIG_DIR"]
        self.env["PI_CONFIG_FILES"] = str(self.home / "unread-overlay.yml")
        code, denied = self.cli("upgrade", *args)
        self.assertEqual((code, denied["reason"]), (2, "invalid-config"))
        self.assertEqual(config.read_bytes(), raw)
        self.assertTrue(self.launcher.exists())
        self.assertEqual(list(vault.iterdir()), [])

    def test_upgrade_binds_explicit_nonactive_omp_profile_through_physical_alias(self):
        from tests.test_sbtd_upgrade_inventory import skill_names

        shell = self.launcher.parent.parent
        (shell / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
        root = self.home / "native-omp"
        agent = root / "profiles/work/agent"
        agent.mkdir(parents=True)
        alternate = root / "PROFILES/WORK/AGENT"
        if os.name == "nt":
            import ctypes

            buffer = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetShortPathNameW(str(agent), buffer, len(buffer))
            if 0 < length < len(buffer) and buffer.value.casefold() != str(agent).casefold():
                alternate = Path(buffer.value)
        if not alternate.is_dir() or not alternate.samefile(agent):
            self.skipTest("requires physical case or short directory aliases")
        self.env.update(PI_CONFIG_DIR=root.name, OMP_PROFILE="not-selected")
        unselected = root / "profiles/not-selected/agent/config.yml"
        unselected.parent.mkdir(parents=True)
        unselected.write_bytes(b"inert invalid ambient settings [")
        vault = require_private_directory(self.root / "upgrade", create=True)
        scope_path = self.root / "upgrade-scope.json"
        config = alternate / "mcp.json"
        scope = {
            "schema_version": 1, "skills_roots": [str(self.skills)],
            "decisions": {str(self.skills / name): "replace" if name == shell.name else "preserve"
                          for name in skill_names(SCRIPTS.parent)},
            "hosts": [
                {"id": "codex", "platform": "codex", "config_home": str(self.codex), "config": str(self.config),
                 "runtime": {"python": None, "node": None, "cli": None},
                 "onboard_root": str(shell), "skills_roots": [str(self.skills)], "project_roots": []},
                {"id": "work", "platform": "omp", "config_home": str(root), "config": str(config),
                 "runtime": {"python": None, "node": None, "cli": None},
                 "onboard_root": str(shell), "skills_roots": [str(self.skills)], "project_roots": []},
            ],
        }
        scope_path.write_bytes(canonical_json_bytes(scope))
        flags = ("--phase", "plan", "--scope", str(scope_path), "--backup-root", str(vault))
        _, raw = self.set_omp_server(config=agent / ".mcp.json")
        code, refused = self.cli("upgrade", *flags)
        self.assertEqual(code, 2, refused)
        (dependency,) = [row for row in refused["plan"]["payload"]["graftRetirement"]["blocked"]
                         if row["entry"] == "sbtd-graft"]
        self.assertTrue(Path(dependency["path"]).samefile(agent / ".mcp.json"))
        self.assertFalse(dependency["write_authority"])
        self.assertEqual((agent / ".mcp.json").read_bytes(), raw)
        (agent / ".mcp.json").unlink()
        code, plan = self.cli("upgrade", *flags)
        self.assertEqual(code, 0, plan)
        (coverage,) = plan["plan"]["payload"]["graftRetirement"]["launcher_bindings"]
        omp = next(domain for domain in coverage["domains"] if domain["host"] == "omp")
        self.assertEqual(omp["context"]["OMP_PROFILE"], "work")
        self.assertTrue(Path(omp["configs"][0]["path"]).parent.samefile(agent))
        self.assertEqual(unselected.read_bytes(), b"inert invalid ambient settings [")
        self.assertEqual(list(vault.iterdir()), [])
        self.assertTrue(self.launcher.is_file())

    def test_upgrade_uses_explicit_second_home_omp_receipt_for_its_selected_host(self):
        from tests.test_sbtd_upgrade_inventory import skill_names

        shell = self.launcher.parent.parent
        (shell / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
        self.set_server()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        other = self.root / "second-home"
        agent = other / "named-agent"
        self.env.update(HOME=str(other), USERPROFILE=str(other), PI_CODING_AGENT_DIR=str(agent))
        config, original = self.set_omp_server(config=agent / "mcp.json")
        retired = self.retire_separately(config, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home))
        del self.env["PI_CODING_AGENT_DIR"]
        ambient = self.home / ".omp/agent/mcp.json"
        ambient.parent.mkdir(parents=True)
        ambient.write_bytes(b"inert invalid ambient input")
        conventional_home = self.root / "conventional-home"
        conventional = conventional_home / ".omp/agent/mcp.json"
        conventional.parent.mkdir(parents=True)
        conventional.write_bytes(b'{"mcpServers":{}}\n')

        vault = require_private_directory(self.root / "upgrade", create=True)
        scope_file = self.root / "upgrade-scope.json"
        plan_file = vault / "upgrade-plan.json"
        scope = {
            "schema_version": 1, "skills_roots": [str(self.skills)],
            "decisions": {str(self.skills / name): "replace" if name == shell.name else "preserve"
                          for name in skill_names(SCRIPTS.parent)},
            "hosts": [{
                "id": "explicit-omp", "platform": "omp", "config_home": str(other), "config": str(config),
                "runtime": {"python": None, "node": None, "cli": None},
                "onboard_root": str(shell), "skills_roots": [str(self.skills)], "project_roots": [],
            }, {
                "id": "conventional-omp", "platform": "omp",
                "config_home": str(conventional_home / ".omp"), "config": str(conventional),
                "runtime": {"python": None, "node": None, "cli": None},
                "onboard_root": str(shell), "skills_roots": [str(self.skills)], "project_roots": [],
            }],
            "retirement_bindings": [[codex["plan_path"], codex["receipt_path"]]],
        }
        scope_file.write_bytes(canonical_json_bytes(scope))
        args = ("--phase", "plan", "--scope", str(scope_file), "--backup-root", str(vault))
        code, refused = self.cli("upgrade", *args, "--output", str(plan_file))
        self.assertEqual(code, 2, refused)
        self.assertFalse(plan_file.exists())
        scope["retirement_bindings"].append([retired["plan_path"], retired["receipt_path"]])
        scope_file.write_bytes(canonical_json_bytes(scope))
        code, planned = self.cli("upgrade", *args, "--output", str(plan_file))
        self.assertEqual(code, 0, planned)
        plan = planned["plan"]
        (coverage,) = plan["payload"]["graftRetirement"]["launcher_bindings"]
        omp = next(domain for domain in coverage["domains"] if domain["home"] == str(other))
        self.assertEqual(omp["context"]["PI_CODING_AGENT_DIR"], str(agent))
        empty = next(domain for domain in coverage["domains"] if domain["home"] == str(conventional_home))
        self.assertIsNone(empty["retirement"])
        apply = ("--phase", "apply", "--plan", str(plan_file), "--confirm-plan", plan["plan_id"], "--yes")
        before = snapshot(vault)
        config.write_bytes(original)
        code, refused = self.cli("upgrade", *apply)
        self.assertEqual(code, 2, refused)
        self.assertEqual(snapshot(vault), before)
        self.assertEqual(config.read_bytes(), original)
        self.assertTrue(self.launcher.is_file())
        config.unlink()
        code, installed = self.cli("upgrade", *apply)
        self.assertEqual(code, 0, installed)
        self.assertFalse(self.launcher.exists())
        self.assertEqual(ambient.read_bytes(), b"inert invalid ambient input")
        self.assertEqual(conventional.read_bytes(), b'{"mcpServers":{}}\n')

    def test_confirmed_init_preserves_legacy_alias_created_during_external_staging(self):
        import onboard

        self.set_server()
        omp, _ = self.set_omp_server()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        retired = self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        flags = ("--retirement-binding", codex["plan_path"], codex["receipt_path"],
                 "--retirement-binding", retired["plan_path"], retired["receipt_path"])
        alias = self.skills / "diagnose"
        code, plan = self.cli("plan", "--action", "init", *flags)
        self.assertEqual(code, 0, plan)
        view = plan["graftRetirement"]
        (legacy,) = [row for row in view["extraDirectoryEffects"] if row["target"] == str(alias)]
        self.assertEqual((legacy["effect"], legacy["before"]["type"]), ("skip-absent", "absent"))
        stage = onboard.stage_external_skills
        raw = b"---\nname: diagnose\n---\nNew user content.\n"

        def create_alias_after_staging(*args, **kwargs):
            result = stage(*args, **kwargs)
            alias.mkdir()
            (alias / "SKILL.md").write_bytes(raw)
            return result

        argv = ["onboard.py", "init", "--yes", "--json", "--global-skills-dir", str(self.skills),
                "--confirm-retirement", view["confirmationId"], *flags]
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(onboard, "stage_external_skills", side_effect=create_alias_after_staging),
            redirect_stdout(io.StringIO()) as out,
        ):
            code = onboard.main()
        result = json.loads(out.getvalue())
        self.assertEqual(code, 4, result)
        self.assertEqual(result["requiredExternalInstall"]["transaction"]["status"], "aborted-before-commit")
        self.assertEqual((alias / "SKILL.md").read_bytes(), raw)
        self.assertFalse((self.skills / "diagnosing-bugs").exists())
        self.assertTrue(self.launcher.is_file())
        self.assertFalse((self.codex / "AGENTS.md").exists())

    def test_standalone_retirement_refuses_invalid_project_scope_without_private_writes(self):
        original = self.set_server()
        args = ("--retirement-only", *self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp")))
        project = self.root / "scope"
        project.mkdir()
        code, plan = self.cli("plan", "--action", "reset", "--projects-root", str(project), *args)
        self.assertEqual(code, 0, plan)
        confirmation = plan["graftRetirement"]["confirmationId"]
        self.assertIsNotNone(confirmation)
        project.rmdir()
        file = self.root / "not-a-project"
        file.write_bytes(b"ordinary file")
        vault = self.root / "vault"
        initial = snapshot(vault)
        for root in (project, file, self.home, vault):
            with self.subTest(root=root):
                for command in (("plan", "--action", "reset"), ("reset", "--yes", "--confirm-retirement", confirmation)):
                    code, refused = self.cli(*command, "--projects-root", str(root), *args)
                    self.assertEqual(code, 2, refused)
                    self.assertTrue(refused["graftRetirement"]["blocked"])
                    self.assertIsNone(refused["graftRetirement"].get("confirmationId"))
                    self.assertEqual(snapshot(vault), initial)
                    self.assertEqual(self.config.read_bytes(), original)
                    self.assertTrue(self.launcher.is_file())

    def test_skipped_rules_preserve_observation_roots_in_standalone_receipt_and_cutover(self):
        project = self.root / "selected"
        local = project / ".omp" / "mcp.json"
        local.parent.mkdir(parents=True)
        rules = project / "AGENTS.md"
        rules.write_bytes(RC2_GRAFT_FENCE)
        other_launcher = self.root / "elsewhere/scripts/sbtd_graft_entry.py"
        other_launcher.parent.mkdir(parents=True)
        other_launcher.write_bytes(b"inert independent launcher")
        _, unrelated = self.set_omp_server(config=local, launcher=other_launcher)
        config, _ = self.set_omp_server()
        args = (
            "--retirement-only", "--skip-project-agents", "--projects-root", str(project),
            *self.retirement_args(self.historical_result(config, "json", "graft-omp-mcp"), platform="omp"),
        )
        code, planned = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, planned)
        view = planned["graftRetirement"]
        self.assertEqual(view["targetsToRetire"], [str(config)])
        self.assertTrue(any(item["path"] == str(local) and not item["write_authority"] for item in view["items"]))
        code, applied = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 0, applied)
        receipt = applied["retirementResult"]
        selections = json.loads(Path(receipt["plan_path"]).read_bytes())["payload"]["selections"]
        self.assertEqual(selections["projects"], [])
        self.assertEqual(selections["observation_roots"], [str(project)])
        self.assertFalse(config.exists())
        self.assertEqual(rules.read_bytes(), RC2_GRAFT_FENCE)
        self.assertEqual(local.read_bytes(), unrelated)

        # The final invocation did not select the project again; the receipt
        # still names its read-only observation scope.
        bound = ("--retirement-binding", receipt["plan_path"], receipt["receipt_path"], "--retirement-domain", "codex")
        self.set_omp_server(config=local)
        code, refused = self.cli("plan", "--action", "reset", *bound)
        self.assertEqual(code, 2, refused)
        self.assertEqual(refused["graftRetirement"]["reason"], "launcher-dependency")
        self.assertTrue(self.launcher.exists())
        local.write_bytes(unrelated)
        code, planned = self.cli("plan", "--action", "reset", *bound)
        self.assertEqual(code, 0, planned)
        (coverage,) = planned["graftRetirement"]["launcherRetirements"]
        self.assertEqual({tuple(row["projects"]) for row in coverage["domains"]}, {(str(project),)})
        code, installed = self.cli("reset", "--yes", "--confirm-retirement",
                                   planned["graftRetirement"]["confirmationId"], *bound)
        self.assertEqual(code, 0, installed)
        self.assertFalse(self.launcher.exists())
        self.assertEqual(local.read_bytes(), unrelated)
        self.assertEqual(rules.read_bytes(), RC2_GRAFT_FENCE)

    def test_receipt_selected_project_is_observed_by_other_launcher_domain(self):
        self.set_server()
        project = self.root / "receipt-project"
        project.mkdir()
        retired = self.retire_separately(
            self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault", projects=(project,),
        )
        self.env["PI_CODING_AGENT_DIR"] = str(self.home / ".omp/agent")
        local, dependent = self.set_omp_server(config=project / ".omp/mcp.json")
        args = ("--retirement-binding", retired["plan_path"], retired["receipt_path"], "--retirement-domain", "omp")
        code, refused = self.cli("plan", "--action", "reset", *args)
        self.assertEqual((code, refused["graftRetirement"]["reason"]), (2, "launcher-dependency"))
        self.assertIsNone(refused["graftRetirement"]["confirmationId"])
        self.assertEqual(local.read_bytes(), dependent)
        self.assertTrue(self.launcher.is_file())

        independent = canonical_json_bytes({"mcpServers": {"ordinary": {"command": "fixture-tool"}}})
        local.write_bytes(independent)
        code, planned = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, planned)
        view = planned["graftRetirement"]
        (coverage,) = view["launcherRetirements"]
        self.assertEqual({tuple(row["projects"]) for row in coverage["domains"]}, {(str(project),)})
        self.assertEqual(view["targetsToRetire"], [])
        apply = ("--yes", "--confirm-retirement", view["confirmationId"], *args)
        local.write_bytes(dependent)
        code, refused = self.cli("reset", *apply)
        self.assertEqual((code, refused["graftRetirement"]["reason"]), (2, "launcher-dependency"))
        self.assertEqual(local.read_bytes(), dependent)
        self.assertTrue(self.launcher.is_file())

        local.write_bytes(independent)
        code, applied = self.cli("reset", *apply)
        self.assertEqual(code, 0, applied)
        self.assertEqual(local.read_bytes(), independent)
        self.assertFalse(self.launcher.exists())
        self.assertFalse((project / "AGENTS.md").exists())

    def test_global_rules_preserve_a_receipt_only_project_fence_at_preview_and_apply(self):
        import onboard

        project = self.root / "receipt-only-project"
        project.mkdir()
        rules = project / "AGENTS.md"
        fenced = b"<section>" + RC2_GRAFT_FENCE.removesuffix(b"\n") + b"</section>\n"
        config, _ = self.set_omp_server()
        self.env["PI_CODING_AGENT_DIR"] = str(config.parent)
        retired = self.retire_separately(
            config, "json", "graft-omp-mcp", host="omp", vault_name="bound-rules-vault", projects=(project,),
        )
        args = ("--retirement-binding", retired["plan_path"], retired["receipt_path"],
                "--retirement-domain", "codex", "--global-agents-path", str(rules))
        rules.write_bytes(fenced)
        skills_before = snapshot(self.skills)
        for command in (("plan", "--action", "reset"), ("reset", "--yes")):
            with self.subTest(command=command):
                code, refused = self.cli(*command, *args)
                self.assertEqual((code, refused["graftRetirement"]["reason"]), (2, "scope-conflict"))
                self.assertIsNone(refused["graftRetirement"]["confirmationId"])
                self.assertEqual(rules.read_bytes(), fenced)
                self.assertEqual(snapshot(self.skills), skills_before)

        if os.name == "posix":
            physical = self.root / "shared-rules.md"
            rules.rename(physical)
            rules.symlink_to(physical)
            code, refused = self.cli("plan", "--action", "reset", *args[:-1], str(physical))
            self.assertEqual((code, refused["graftRetirement"]["reason"]), (2, "scope-conflict"))
            self.assertIsNone(refused["graftRetirement"]["confirmationId"])
            self.assertTrue(rules.is_symlink())
            self.assertEqual(physical.read_bytes(), fenced)
            self.assertEqual(snapshot(self.skills), skills_before)
            code, disjoint = self.cli("plan", "--action", "reset", *args[:-1], str(self.root / "disjoint-rules.md"))
            self.assertEqual(code, 0, disjoint)
            self.assertTrue(rules.is_symlink())
            self.assertEqual(physical.read_bytes(), fenced)
            rules.unlink()
            physical.rename(rules)

        rules.write_bytes(b"# Ordinary project rules\n")
        code, planned = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, planned)
        confirmation = planned["graftRetirement"]["confirmationId"]
        self.assertIsNotNone(confirmation)
        detect_provider = onboard.detect_ponytail_provider

        def restore_fence_after_preview(skills_root):
            result = detect_provider(skills_root)
            rules.write_bytes(fenced)
            return result

        argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(self.skills),
                "--confirm-retirement", confirmation, *args]
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(onboard, "detect_ponytail_provider", side_effect=restore_fence_after_preview),
            redirect_stdout(io.StringIO()) as out,
        ):
            code = onboard.main()
        refused = json.loads(out.getvalue())
        self.assertEqual(code, 2, refused)
        self.assertFalse(refused["graftRetirement"]["blocked"])
        self.assertEqual(refused["projectAgentsSafety"]["status"], "blocked")
        self.assertIsNone(refused["requiredExternalInstall"])
        self.assertEqual(rules.read_bytes(), fenced)
        self.assertEqual(snapshot(self.skills), skills_before)
        self.assertFalse((project / ".gitignore").exists())

    def test_bound_retirement_project_cannot_be_replaced_with_a_skill(self):
        self.set_server()
        omp, _ = self.set_omp_server()
        project = self.skills / "writing-for-agents" / "receipt-only-project"
        disjoint = self.root / "receipt-only-project"
        # Keep the two resolved provider paths identical across platforms.
        self.env["PI_CODING_AGENT_DIR"] = str(omp.parent)
        requested = self.root / "selected"
        requested.mkdir()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        for directory in ("graft", ".graft"):
            graph = project / directory / "history"
            graph.parent.mkdir(parents=True)
            graph.write_bytes(b"retained project data\n")
        retired = self.retire_separately(
            omp, "json", "graft-omp-mcp", host="omp", vault_name="overlap-vault", projects=(project,),
        )
        first = ("--retirement-binding", codex["plan_path"], codex["receipt_path"])
        selected = ("--projects-root", str(requested))
        args = (*first, "--retirement-binding", retired["plan_path"], retired["receipt_path"], *selected)
        expected = snapshot(project)
        for command in (("plan", "--action", "reset"), ("reset", "--yes")):
            with self.subTest(command=command):
                code, refused = self.cli(*command, *args)
                self.assertEqual((code, refused["graftRetirement"]["reason"]), (2, "scope-conflict"))
                self.assertIsNone(refused["graftRetirement"]["confirmationId"])
                self.assertEqual(snapshot(project), expected)
                self.assertTrue(self.launcher.is_file())
                self.assertFalse((requested / ".gitignore").exists())
                self.assertFalse((self.codex / "AGENTS.md").exists())

        project.rename(disjoint)
        self.set_omp_server(config=omp)
        retired = self.retire_separately(
            omp, "json", "graft-omp-mcp", host="omp", vault_name="disjoint-vault", projects=(disjoint,),
        )
        args = (*first, "--retirement-binding", retired["plan_path"], retired["receipt_path"], *selected)
        code, planned = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, planned)
        view = planned["graftRetirement"]
        (coverage,) = view["launcherRetirements"]
        self.assertIn(str(disjoint), next(row for row in coverage["domains"] if row["host"] == "omp")["projects"])
        self.assertIsNotNone(view["confirmationId"])
        code, applied = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 0, applied)
        self.assertEqual(snapshot(disjoint), expected)
        self.assertFalse(self.launcher.exists())
        self.assertTrue((requested / "AGENTS.md").is_file())
        self.assertTrue((requested / ".gitignore").is_file())

    @unittest.skipUnless(os.name == "posix", "POSIX symlink fixture")
    def test_standalone_retirement_refuses_linked_home_before_creating_private_plan(self):
        original = self.set_server()
        args = ("--retirement-only", *self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp")))
        code, planned = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, planned)
        confirmation = planned["graftRetirement"]["confirmationId"]
        alias = self.root / "linked-account"
        alias.symlink_to(self.home, target_is_directory=True)
        self.env["HOME"] = str(alias)
        vault = self.root / "vault"
        before = snapshot(vault)
        for command in (("plan", "--action", "reset"), ("reset", "--yes", "--confirm-retirement", confirmation)):
            with self.subTest(command=command[0]):
                code, refused = self.cli(*command, *args)
                self.assertEqual(code, 2, refused)
                self.assertTrue(refused["graftRetirement"]["blocked"])
                self.assertIsNone(refused["graftRetirement"].get("confirmationId"))
                self.assertEqual(snapshot(vault), before)
                self.assertEqual(self.config.read_bytes(), original)
                self.assertTrue(alias.is_symlink())

    def test_bound_init_rejects_rollback_and_rechecks_at_withdrawal(self):
        import onboard

        self.set_server()
        omp, omp_raw = self.set_omp_server()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        completed = self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        args = ("--retirement-binding", codex["plan_path"], codex["receipt_path"],
                "--retirement-binding", completed["plan_path"], completed["receipt_path"])
        code, plan = self.cli("plan", "--action", "init", *args)
        self.assertEqual(code, 0, plan)
        confirmation = plan["graftRetirement"]["confirmationId"]
        self.assertIsNotNone(confirmation)
        original = onboard.copy_operation

        def register_during_setup(op, **options):
            if op.target == self.launcher.parent.parent:
                omp.write_bytes(omp_raw)
            return original(op, **options)

        argv = ["onboard.py", "init", "--yes", "--json", "--global-skills-dir", str(self.skills),
                "--confirm-retirement", confirmation, *args]
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(onboard, "copy_operation", side_effect=register_during_setup),
            redirect_stdout(io.StringIO()) as out,
        ):
            code = onboard.main()
        result = json.loads(out.getvalue())
        self.assertEqual(code, 3, result)
        self.assertTrue(self.launcher.is_file())
        self.assertEqual(omp.read_bytes(), omp_raw)
        omp.unlink()
        code, rollback = self.cli("cleanup-legacy", "--phase", "rollback", "--plan", completed["plan_path"],
                                  "--cleanup-receipt", completed["receipt_path"],
                                  "--confirm-cleanup", completed["retirement_plan_id"])
        self.assertEqual((code, rollback["status"]), (0, "rolled-back"), rollback)
        omp.unlink()  # Matching after bytes alone do not reopen the rolled-back receipt.
        code, refused = self.cli("plan", "--action", "init", *args)
        self.assertEqual(code, 2, refused)
        self.assertTrue(self.launcher.is_file())
        self.set_omp_server()
        replacement = self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="retry-vault")
        args = (*args[:3], "--retirement-binding", replacement["plan_path"], replacement["receipt_path"])
        code, plan = self.cli("plan", "--action", "init", *args)
        self.assertEqual(code, 0, plan)
        code, applied = self.cli("init", "--yes", *args,
                                 "--confirm-retirement", plan["graftRetirement"]["confirmationId"])
        self.assertEqual(code, 0, applied)
        self.assertFalse(self.launcher.exists())
        self.assertFalse(omp.exists())

    def test_nested_launcher_is_not_withdrawn_without_coverage(self):
        nested = self.skills / "writing-for-agents/nested" / self.launcher.name
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b"nested inert release launcher")
        self.launcher.unlink()
        for command in (("plan", "--action", "reset"), ("reset", "--yes")):
            with self.subTest(command=command[0]):
                code, refused = self.cli(*command)
                self.assertEqual(code, 2, refused)
                self.assertTrue(refused["graftRetirement"]["blocked"])
                self.assertEqual(nested.read_bytes(), b"nested inert release launcher")
                self.assertFalse((self.codex / "AGENTS.md").exists())

    def test_reset_refuses_opaque_child_of_selected_replacement_root(self):
        replacement = self.skills / "writing-for-agents"
        replacement.mkdir()
        retained = self.root / "retained"
        retained.mkdir()
        target = retained / "fixture-runner.py"
        target.write_bytes(b"# Inert fixture; never executed\n")
        link = replacement / "adapter"
        try:
            link.symlink_to(retained, target_is_directory=True)
        except OSError as error:
            if os.name == "nt" and error.winerror == 1314:
                self.skipTest("the Windows test user cannot create symbolic links")
            raise
        self.launcher.unlink()
        raw = (
            f"[mcp_servers.fixture]\ncommand = {json.dumps(sys.executable)}\n"
            f"args = [{json.dumps(str(link / target.name))}]\n"
        ).encode()
        self.config.write_bytes(raw)
        for command in (("plan", "--action", "reset"), ("reset", "--yes")):
            with self.subTest(command=command[0]):
                code, document = self.cli(*command, "--platform", "codex", "--retirement-domain", "omp")
                self.assertEqual(code, 2, document)
                report = document["graftRetirement"]
                self.assertTrue(report["blocked"])
                self.assertEqual(report["reason"], "launcher-scope-unproven")
                self.assertIsNone(report.get("confirmationId"))
                self.assertTrue(link.is_symlink())
                self.assertEqual(target.read_bytes(), b"# Inert fixture; never executed\n")
                self.assertEqual(self.config.read_bytes(), raw)
                self.assertFalse((self.codex / "AGENTS.md").exists())

    @unittest.skipUnless(os.name == "posix", "directory symlink fixture")
    def test_ordinary_reset_detaches_only_unrelated_bundled_skill_link(self):
        self.launcher.unlink()
        retained = self.root / "retained"
        retained.mkdir()
        script = retained / "worker.py"
        script.write_bytes(b"# Inert fixture; never executed\n")
        link = self.skills / "sbtd-task"
        link.symlink_to(retained, target_is_directory=True)
        before = snapshot(retained)
        config = (
            f"[mcp_servers.retained]\ncommand = {json.dumps(sys.executable)}\n"
            f"args = [{json.dumps(str(link / script.name))}]\n"
        ).encode()
        self.config.write_bytes(config)
        args = ("--platform", "codex")
        code, refused = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 2, refused)
        report = refused["graftRetirement"]
        self.assertTrue(report["blocked"])
        (item,) = report["items"]
        self.assertFalse(item["write_authority"])
        self.assertEqual(item["launcher"]["path"], str(link / script.name))
        self.assertTrue(link.is_symlink())
        self.assertEqual(snapshot(retained), before)

        independent = config.replace(
            json.dumps(str(link / script.name)).encode(), json.dumps(str(script)).encode(),
        )
        self.config.write_bytes(independent)
        code, planned = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, planned)
        self.assertIsNone(planned["graftRetirement"]["confirmationId"])
        code, installed = self.cli("reset", "--yes", *args)
        self.assertEqual(code, 0, installed)
        self.assertFalse(link.is_symlink())
        self.assertTrue((link / "SKILL.md").is_file())
        self.assertEqual(snapshot(retained), before)
        self.assertEqual(self.config.read_bytes(), independent)

    def test_ordinary_reset_rechecks_withdrawn_skill_link_before_publication(self):
        import onboard

        for host in ("codex", "omp"):
            for change in ("uses-link", "uses-backing-path", "new-occupant"):
                with self.subTest(host=host, change=change):
                    skills = self.root / f"skills-{host}-{change}"
                    skills.mkdir()
                    backing = self.root / f"retained-{host}-{change}"
                    backing.mkdir()
                    worker = backing / "worker.py"
                    worker.write_bytes(b"# Inert fixture; never executed.\n")
                    retained = snapshot(backing)
                    link = skills / "sbtd-task"
                    link.symlink_to(backing, target_is_directory=True)
                    original, text = link.lstat(), link.readlink()
                    argument = worker if change == "uses-backing-path" else link / worker.name
                    if host == "codex":
                        config = self.config
                        saved = (f"[mcp_servers.selected]\ncommand = {json.dumps(sys.executable)}\n"
                                 f"args = [{json.dumps(str(argument))}]\n").encode()
                    else:
                        config = self.home / ".omp/agent/mcp.json"
                        saved = canonical_json_bytes({"mcpServers": {"selected": {
                            "command": sys.executable, "args": [str(argument)],
                        }}})
                    config.parent.mkdir(parents=True, exist_ok=True)
                    config.write_bytes(b"" if host == "codex" else b'{"mcpServers":{}}')
                    check = onboard._ResetSkillCommit.require_observation_clear

                    def save_registration(commit, *targets, **options):
                        check(commit, *targets, **options)
                        if targets == (link,) and options.get("destructive_setup") and not os.path.lexists(link):
                            config.write_bytes(saved)
                            if change == "new-occupant":
                                link.write_bytes(b"operator-created file")

                    argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(skills), "--platform", host]
                    with (
                        patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv),
                        patch.object(onboard._ResetSkillCommit, "require_observation_clear", save_registration),
                        redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
                    ):
                        code = onboard.main()
                    result = json.loads(output.getvalue())
                    self.assertEqual(config.read_bytes(), saved)
                    self.assertEqual(snapshot(backing), retained)
                    held = list(skills.glob(".sbtd-bundled-held-*"))
                    if change == "uses-backing-path":
                        self.assertEqual(code, 0, result)
                        self.assertFalse(link.is_symlink())
                        self.assertTrue((link / "SKILL.md").is_file())
                        self.assertEqual(held, [])
                    else:
                        self.assertEqual(code, 3, result)
                        failure, = [row for row in result["operationResults"] if row["status"] == "failed"]
                        self.assertEqual(failure["target"], str(link))
                        if change == "new-occupant":
                            self.assertEqual(link.read_bytes(), b"operator-created file")
                            restored, = held
                            self.assertIn(str(restored), failure["reason"])
                        else:
                            self.assertIn("selected registration", failure["reason"])
                            self.assertEqual(held, [])
                            restored = link
                        self.assertEqual(restored.readlink(), text)
                        self.assertTrue(os.path.samestat(original, restored.lstat()))

    def test_reset_rechecks_withdrawn_directory_before_publication(self):
        self._assert_reset_rechecks_withdrawn_directory("sbtd-task")

    def test_reset_rechecks_withdrawn_external_skill_before_publication(self):
        self._assert_reset_rechecks_withdrawn_directory("i-have-adhd")

    def test_reset_rechecks_withdrawn_external_alias_before_disposal(self):
        self._assert_reset_rechecks_withdrawn_directory("diagnose")

    def _assert_reset_rechecks_withdrawn_directory(self, name):
        import onboard

        self.launcher.unlink()
        for host in ("codex", "omp"):
            for dependent in (False, True):
                with self.subTest(host=host, dependent=dependent):
                    skills = self.root / f"skills-{host}-{dependent}"
                    target = skills / name
                    target.mkdir(parents=True)
                    (target / "SKILL.md").write_text(f"---\nname: {name}\n---\noriginal\n", encoding="utf-8")
                    note = target / "original.txt"
                    note.write_bytes(b"original")
                    identity = target.lstat()
                    config = self.config if host == "codex" else self.home / ".omp/agent/mcp.json"
                    config.parent.mkdir(parents=True, exist_ok=True)
                    config.write_bytes(b"" if host == "codex" else b'{"mcpServers":{}}')
                    outside = self.root / "separate" / self.launcher.name
                    launcher = target / self.launcher.name if dependent else outside
                    saved = []
                    observe = onboard._ResetSkillCommit.require_observation_clear

                    def save_selection(commit, *paths, **options):
                        observe(commit, *paths, **options)
                        if paths == (target,) and not saved and not target.exists():
                            saved.append(self.set_server(launcher=launcher) if host == "codex"
                                         else self.set_omp_server(launcher=launcher)[1])

                    argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(skills), "--platform", host]
                    with (
                        patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv),
                        patch.object(onboard._ResetSkillCommit, "require_observation_clear", save_selection),
                        redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
                    ):
                        code = onboard.main()
                    self.assertEqual(saved, [config.read_bytes()])
                    refused = 3 if name == "sbtd-task" else 4
                    self.assertEqual(code, refused if dependent else 0, output.getvalue())
                    if dependent:
                        self.assertTrue(os.path.samestat(identity, target.lstat()))
                        self.assertEqual(note.read_bytes(), b"original")
                        if name != "sbtd-task":
                            tx = json.loads(output.getvalue())["requiredExternalInstall"]["transaction"]
                            self.assertEqual(tx["status"], "rolled-back")
                    elif name == "diagnose":
                        self.assertFalse(target.exists())
                        self.assertTrue((skills / "diagnosing-bugs" / "SKILL.md").is_file())
                    else:
                        self.assertTrue((target / "SKILL.md").is_file())
                    self.assertEqual(list(skills.glob(".sbtd-bundled-*")), [])
                    self.assertEqual(list(skills.glob(".sbtd-external-*")), [])

    def test_omp_reset_restores_external_original_if_dotenv_appears_after_withdrawal(self):
        import onboard

        self.launcher.unlink()
        (self.home / ".omp/agent").mkdir(parents=True)
        observe = onboard._ResetSkillCommit.require_observation_clear
        for name in ("i-have-adhd", "diagnose"):
            with self.subTest(name=name):
                skills = self.root / f"skills-{name}"
                target = skills / name
                target.mkdir(parents=True)
                original = f"---\nname: {name}\n---\noriginal\n".encode()
                (target / "SKILL.md").write_bytes(original)
                identity = target.lstat()
                dotenv = self.home / ".env"

                def change_scope(commit, *paths, **options):
                    if paths == (target,) and not target.exists():
                        dotenv.touch(exist_ok=False)
                    observe(commit, *paths, **options)

                argv = ["onboard.py", "reset", "--platform", "omp", "--yes", "--json", "--global-skills-dir", str(skills)]
                with (
                    patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv),
                    patch.object(onboard._ResetSkillCommit, "require_observation_clear", change_scope),
                    redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
                ):
                    code = onboard.main()
                self.assertEqual(code, 4, output.getvalue())
                result = json.loads(output.getvalue())["requiredExternalInstall"]
                self.assertIn("OMP dotenv", json.dumps(result))
                self.assertEqual(result["transaction"]["status"], "rolled-back")
                self.assertTrue(os.path.samestat(identity, target.lstat()))
                self.assertEqual((target / "SKILL.md").read_bytes(), original)
                self.assertFalse((skills / "diagnosing-bugs").exists())
                self.assertTrue(dotenv.is_file())
                dotenv.unlink()

    def test_reset_preview_and_cutover_protect_execution_paths_not_data(self):
        import onboard

        self.launcher.unlink()
        target = self.skills / "sbtd-task"
        target.mkdir()
        worker = target / "worker.py"
        worker.write_bytes(b"# inert selected script\n")
        ordinary = self.home / "ordinary.py"
        ordinary.write_bytes(b"# inert unrelated script\n")
        identity = target.lstat()
        flags = ("--global-skills-dir", str(self.skills), "--platform", "codex")

        def register(command, args):
            raw = f'[mcp_servers.selected]\ncommand = {json.dumps(command)}\nargs = {json.dumps(args)}\n'.encode()
            self.config.write_bytes(raw)
            return raw

        for command, args in ((str(worker), []), (sys.executable, [str(worker)]),
                              ("node", ["--require", str(worker), str(ordinary)])):
            with self.subTest(command=command, args=args):
                raw = register(command, args)
                code, preview = self.cli("plan", "--action", "reset", "--platform", "codex")
                self.assertEqual(code, 2, preview)
                self.assertTrue(preview["graftRetirement"]["blocked"])
                self.assertEqual(self.config.read_bytes(), raw)
                self.assertTrue(os.path.samestat(identity, target.lstat()))

        register(sys.executable, [str(ordinary), str(worker)])
        code, preview = self.cli("plan", "--action", "reset", "--platform", "codex")
        self.assertEqual(code, 0, preview)
        observed = onboard._ResetSkillCommit.require_observation_clear
        edits = []

        def save_after_withdrawal(commit, *paths, **options):
            observed(commit, *paths, **options)
            if paths == (target,) and not target.exists():
                edits.append(register(sys.executable, [str(worker)]))

        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", ["onboard.py", "reset", "--yes", "--json", *flags]),
            patch.object(onboard._ResetSkillCommit, "require_observation_clear", save_after_withdrawal),
            redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
        ):
            code = onboard.main()
        self.assertEqual(code, 3, output.getvalue())
        self.assertEqual(edits, [self.config.read_bytes()])
        self.assertTrue(os.path.samestat(identity, target.lstat()))
        self.assertEqual(worker.read_bytes(), b"# inert selected script\n")

        raw = register(str(self.home / "fixture-tool"), [str(worker)])
        code, result = self.cli("reset", "--yes", "--platform", "codex")
        self.assertEqual(code, 0, result)
        self.assertFalse(worker.exists())
        self.assertEqual(self.config.read_bytes(), raw)

    def test_reset_preview_and_cutover_refuse_hidden_skill_launch_operands(self):
        import onboard
        import shlex

        self.launcher.unlink()  # An ordinary Skill must be protected too.
        target = self.skills / "sbtd-task"
        target.mkdir()
        worker = target / "worker.js"
        preserved = b"// preserve this operator file\n"
        worker.write_bytes(preserved)
        module = target / "preload #1.mjs"
        module.write_bytes(preserved)
        identity = target.lstat()
        other = self.home / "worker.js"
        other.write_bytes(b"// unrelated entry\n")
        disjoint = self.home / "disjoint-package"
        disjoint.mkdir()
        imported = module.as_uri() + "?v=1#init"
        package = "file:" + target.as_posix()
        skill_package = "@scope/selected-tool@file:" + target.as_posix()
        outside_package = "@scope/selected-tool@file:" + disjoint.as_posix()
        skill_node_options = (
            "--require " + json.dumps(str(worker)) + " --import " + json.dumps(module.as_uri())
        )
        outside_node_options = "--trace-warnings --require " + json.dumps(str(other))
        env_file = self.home / "startup.env"
        env_file.write_text("NODE_OPTIONS=--require " + str(worker) + "\n", encoding="utf-8")
        omp_config = self.home / ".omp" / "agent" / "mcp.json"

        def register(command, args, env=None, cwd=..., host="codex"):
            selected_cwd = str(self.home) if cwd is ... else cwd
            if host == "omp":
                entry = {"command": command, "args": args, "cwd": selected_cwd, "type": "stdio"}
                raw = canonical_json_bytes({"mcpServers": {"selected": entry}})
                omp_config.parent.mkdir(parents=True, exist_ok=True)
                omp_config.write_bytes(raw)
                return raw
            lines = [
                "[mcp_servers.selected]",
                f"command = {json.dumps(command)}",
                f"args = {json.dumps(args)}",
            ]
            if selected_cwd is not None:
                lines.append(f"cwd = {json.dumps(selected_cwd)}")
            if env:
                lines.append("[mcp_servers.selected.env]")
                lines.extend(f"{key} = {json.dumps(value)}" for key, value in env.items())
            raw = ("\n".join(lines) + "\n").encode()
            self.config.write_bytes(raw)
            return raw

        def skill_preserved():
            self.assertTrue(os.path.samestat(identity, target.lstat()))
            self.assertEqual(worker.read_bytes(), preserved)
            self.assertEqual(module.read_bytes(), preserved)

        harmless = ("npx", ["node", str(other), str(worker)])
        for row in (
            ("existing-outside-script", *harmless),
            ("existing-outside-import", "node", ["--import", other.as_uri(), str(other), module.as_uri()]),
            ("existing-npm-delimiter", "npm", ["--no-audit", "exec", "--", "node", str(other), str(worker)]),
            ("existing-outside-package", "npx", ["--package", "file:" + disjoint.as_posix(), "ordinary-tool"]),
            ("trailing-data", "npm", ["exec", "--", "node", str(other), str(worker), module.as_uri()]),
            ("disjoint-known-options", "npm", [
                "--node-options", outside_node_options, "exec", "--", "node", "--no-warnings", str(other),
            ]),
            ("local-package-outside", "npx", [outside_package]),
            ("registration-node-options-outside", "node", [str(other)], {
                "env": {"NODE_OPTIONS": outside_node_options, "API_TOKEN": "outside-literal"},
            }),
            ("lifecycle-view-data", "npm", ["--script-shell", str(worker), "view", str(worker)]),
            ("lifecycle-list-data", "npm", ["list", str(worker)]),
            ("implicit-package-with-cwd", "npx", ["./disjoint-package"]),
        ):
            case, command, args = row[:3]
            with self.subTest(case=case, command=command, args=args, blocked=False):
                raw = register(command, args, **(row[3] if len(row) == 4 else {}))
                code, preview = self.cli("plan", "--action", "reset", "--platform", "codex")
                self.assertEqual(code, 0, preview)
                self.assertEqual(self.config.read_bytes(), raw)
                skill_preserved()

        observed = onboard._ResetSkillCommit.require_observation_clear
        for row in (
            ("existing-direct-script", "npm", ["exec", "--", "node", str(worker), str(other)]),
            ("existing-shell", "npx", ["--shell", str(worker), "ordinary-tool"]),
            ("existing-workspace", "npm", ["exec", "--workspace=selected", "--", "node", "./worker.js"]),
            ("existing-bun-cwd", "bun", [f"--cwd={target}", "./worker.js"]),
            ("existing-package-flag", "npm", ["--yes", "true", "--tag", "--package=" + str(target), "exec", "ordinary-tool"]),
            ("existing-unmodeled-npm", "npm", ["exec", "--unmodeled-option", str(worker), "ordinary-tool"]),
            ("existing-unmodeled-before-exec", "npm", ["--no-audit", "--unmodeled-option", "exec", "--", "node", str(worker)]),
            ("existing-import-url", "node", ["--import=" + imported, str(other)]),
            ("existing-package-equals", "npm", ["exec", "--package=" + package, "ordinary-tool"]),
            ("existing-file-package", "npx", [package]),
            ("nested-unknown-node-flag", "npm", [
                "exec", "--", "node", "--trace-uncaught", "--unmodeled-node-flag", str(worker),
            ]),
            ("npm-node-options-preload", "npm", [
                "--node-options", skill_node_options, "exec", "--", "node", str(other),
            ]),
            ("named-file-package", "npx", [skill_package]),
            ("registration-node-options-inside", "node", [str(other)], {
                "env": {"NODE_OPTIONS": skill_node_options, "API_TOKEN": "inside-literal"},
            }),
            ("lifecycle-run-script-shell", "npm", ["--script-shell", str(worker), "run", "build"]),
            ("direct-unknown-node-option", "node", ["--unmodeled-node-flag", str(other)]),
            ("implicit-package-no-cwd", "npx", ["./disjoint-package"], {"cwd": None}),
            ("implicit-dot-package-no-cwd", "npx", ["."], {"cwd": None}),
            ("bare-node-preload", "node", ["--require", "fixture-module", str(other)]),
            ("node-env-file", "node", ["--env-file", str(env_file), str(other)]),
            ("install-lifecycle", "npm", ["--script-shell", str(worker), "ci"]),
            *([("exported-options", "sh", ["-c", "export NODE_OPTIONS=" + shlex.quote(skill_node_options)
                                          + "; node " + shlex.quote(str(other))])] if os.name == "posix" else []),
            ("omp-interpolated-script", "node", [str(target.parent / "${NOT_A_HOME}" / "worker.js")], {"host": "omp"}),
        ):
            case, command, args = row[:3]
            with self.subTest(case=case, command=command, args=args):
                options = row[3] if len(row) == 4 else {}
                host = options.get("host", "codex")
                config = omp_config if host == "omp" else self.config
                if host == "omp":
                    self.config.unlink(missing_ok=True)  # Observe the native OMP registration only.
                raw = register(command, args, **options)
                code, preview = self.cli("plan", "--action", "reset", "--platform", host)
                self.assertEqual((code, preview["graftRetirement"]["blocked"]), (2, True))
                self.assertEqual(config.read_bytes(), raw)
                skill_preserved()
                register(*harmless, host=host)

                def change_registration_after_withdrawal(commit, *paths, **options):
                    observed(commit, *paths, **options)
                    if paths == (target,) and not target.exists():
                        config.write_bytes(raw)

                with (
                    patch.dict(os.environ, self.env, clear=True),
                    patch.object(sys, "argv", ["onboard.py", "reset", "--yes", "--json",
                                               "--global-skills-dir", str(self.skills), "--platform", host]),
                    patch.object(onboard._ResetSkillCommit, "require_observation_clear", change_registration_after_withdrawal),
                    redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
                ):
                    code = onboard.main()
                self.assertEqual(code, 3, output.getvalue())
                self.assertEqual(config.read_bytes(), raw)
                skill_preserved()

    def test_withdrawn_link_checks_dependencies_of_recognized_registrations(self):
        from onboard_contracts import ContractError
        from sbtd_onboard_retirement import require_reset_launcher_dependencies_clear

        backing = self.root / "retained-tools"
        backing.mkdir()
        link = self.skills / "sbtd-task"
        link.symlink_to(backing, target_is_directory=True)
        identity = link.lstat()
        held = link.with_name("held-link")
        link.rename(held)
        for role in ("codex-mcp", "omp-mcp", "codex-hooks"):
            for dependency in ("python", "node", "cli.js", "independent"):
                with self.subTest(role=role, dependency=dependency):
                    python, node, cli = (
                        (link if name == dependency else backing) / name
                        for name in ("python", "node", "cli.js")
                    )
                    if role == "codex-hooks":
                        config = self.codex / "hooks.json"
                        with patch.object(sys, "executable", str(python)):
                            hooks = released_codex_hook_groups(self.launcher, self.root, node, cli)
                        raw = released_codex_hooks_bytes({"hooks": {key: [group] for key, group in hooks.items()}})
                    else:
                        server = {"command": str(python), "args": [
                            "-E", "-s", str(self.launcher), "mcp", "--node", str(node), "--entry", str(cli),
                        ]}
                        if role == "codex-mcp":
                            config = self.config
                            raw = released_codex_mcp_bytes(b"", {"sbtd-graft": server})
                        else:
                            config = self.home / ".omp/agent/mcp.json"
                            config.parent.mkdir(parents=True, exist_ok=True)
                            raw = canonical_json_bytes({"mcpServers": {"sbtd-graft": {
                                **server, "type": "stdio", "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
                            }}})
                    config.write_bytes(raw)
                    selections = {"host": role.split("-")[0], "configs": [{"role": role, "path": str(config)}],
                                  "projects": []}
                    options = dict(selections=selections, home=self.home, environ=self.env,
                                   ordinary_skill_links={str(link): identity})
                    with patch.dict(os.environ, self.env, clear=True):
                        if dependency == "independent":
                            require_reset_launcher_dependencies_clear(link, held, **options)
                        else:
                            with self.assertRaises(ContractError) as refused:
                                require_reset_launcher_dependencies_clear(link, held, **options)
                            self.assertEqual(refused.exception.code, "launcher-dependency")
                    self.assertEqual(config.read_bytes(), raw)
                    self.assertTrue(os.path.samestat(held.lstat(), identity))
                    self.assertFalse(os.path.lexists(link))

    def test_ordinary_init_preserves_fenced_rules_before_any_writes_unless_skipped(self):
        target = self.root / "selected"
        target.mkdir()
        agents = target / "AGENTS.md"
        raw = b"# Local rules\n<!-- graft:start -->\ncustom\n<!-- graft:end -->\n"
        agents.write_bytes(raw)
        self.launcher.unlink()
        args = ("--platform", "codex", "--projects-root", str(target))
        for mode in ("init", "init-projects"):
            with self.subTest(mode=mode):
                code, result = self.cli(mode, "--yes", *args)
                self.assertEqual(code, 2, result)
                self.assertEqual(result["projectAgentsSafety"]["status"], "blocked")
                self.assertEqual(agents.read_bytes(), raw)
                self.assertFalse((target / ".gitignore").exists())
                self.assertFalse((self.codex / "AGENTS.md").exists())
                self.assertFalse(list(target.glob("AGENTS.md.*")))
        for mode in ("init-projects", "init"):
            with self.subTest(mode=mode, skipped=True):
                code, result = self.cli(mode, "--yes", "--skip-project-agents", *args)
                self.assertEqual(code, 0, result)
                self.assertEqual(agents.read_bytes(), raw)
                self.assertTrue((target / ".gitignore").is_file())

    def test_project_setup_treats_inline_marker_mentions_as_ordinary_rules(self):
        self.launcher.unlink()
        examples = (
            b"Use `<!-- graft:start -->` in this example.",
            b"See `<!-- graft:end -->` for details.",
            b"> `<!-- graft:start -->` and `<!-- graft:end -->` are legacy markers.",
        )
        for mode, raw in zip(("init", "init-projects", "reset"), examples):
            with self.subTest(mode=mode):
                project = self.root / mode
                project.mkdir()
                raw = b"# Local rules\n\n" + raw + b"\n"
                agents = project / "AGENTS.md"
                agents.write_bytes(raw)
                args = ("--projects-root", str(project))
                code, check = self.cli("check", *args)
                self.assertEqual(check["graftRetirement"]["items"], [])
                code, planned = self.cli("plan", "--action", "reset" if mode == "reset" else "init", *args)
                self.assertEqual(code, 0, planned)
                self.assertEqual(planned["graftRetirement"]["items"], [])
                self.assertEqual(agents.read_bytes(), raw)
                code, result = self.cli(mode, "--yes", *args)
                self.assertEqual(code, 0, result)
                point = next(row for row in result["backups"] if row["target"] == str(agents))
                self.assertEqual(Path(point["backup"]).read_bytes(), raw)
                self.assertNotEqual(agents.read_bytes(), raw)

    def test_ordinary_project_setup_preserves_released_inline_fence_before_writes(self):
        self.launcher.unlink()
        project = self.root / "selected"
        project.mkdir()
        agents = project / "AGENTS.md"
        args = ("--platform", "codex", "--projects-root", str(project))
        installed = RC2_GRAFT_FENCE.removesuffix(b"\n")
        edited = installed.replace(b"0.29.0", b"0.29.1")
        duplicate_in_body = edited.replace(b"\n\n", b"\n\nUse `<!-- graft:start -->` in examples.\n", 1)
        for body in (installed, edited.replace(b"\n", b"\r\n"), duplicate_in_body):
            with self.subTest(edited=body != installed):
                raw = b"<section>" + body + b"</section>\n"
                agents.write_bytes(raw)
                code, report = self.cli("check", *args)
                self.assertEqual(code, 0, report)
                (item,) = report["graftRetirement"]["items"]
                self.assertEqual((item["entry"], item["write_authority"]), ("graft-fence", False))
                for command in (("plan", "--action", "reset"), ("reset", "--yes"), ("init-projects", "--yes")):
                    code, refused = self.cli(*command, *args)
                    self.assertEqual(code, 2, refused)
                    self.assertEqual(agents.read_bytes(), raw)
                    self.assertFalse((project / ".gitignore").exists())
                    self.assertFalse((self.codex / "AGENTS.md").exists())

    def test_project_setup_preserves_malformed_boundary_lines(self):
        self.launcher.unlink()
        variants = (
            b"\xef\xbb\xbf<!-- graft:start -->\r\nunterminated\r\n",
            b"<!-- graft:end -->\n<!-- graft:start -->\n",
            b"  <!-- graft:start -->\nbody\n<!-- graft:end -->\n",
            b"<!-- graft:start -->\n<!-- graft:start -->\n<!-- graft:end -->\n",
        )
        for index, content in enumerate(variants):
            with self.subTest(index=index):
                project = self.root / str(index)
                project.mkdir()
                agents = project / "AGENTS.md"
                agents.write_bytes(content)
                args = ("--projects-root", str(project))
                code, planned = self.cli("plan", "--action", "init", *args)
                self.assertEqual(code, 2, planned)
                self.assertEqual([row["entry"] for row in planned["graftRetirement"]["items"]], ["graft-fence"])
                code, refused = self.cli("init-projects", "--yes", *args)
                self.assertEqual(code, 2, refused)
                self.assertEqual(refused["projectAgentsSafety"]["status"], "blocked")
                self.assertFalse((project / ".gitignore").exists())
                self.assertEqual(agents.read_bytes(), content)

    def test_confirmed_reset_preserves_byte_identical_replacement_of_legacy_alias(self):
        import onboard

        raw = self.set_server()
        args = (*self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp")),
                "--retirement-domain", "omp")
        alias = self.skills / "diagnose"
        alias.mkdir()
        (alias / "SKILL.md").write_bytes(b"---\nname: diagnose\n---\nold\n")
        before = snapshot(alias)
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        view = plan["graftRetirement"]
        (entry,) = [row for row in view["extraDirectoryEffects"] if row["target"] == str(alias)]
        self.assertEqual(entry["before"], before)
        self.assertIsNotNone(entry["identityPermissions"])
        stage = onboard.stage_external_skills
        held = self.root / "held-diagnose"

        def replace_while_staging(*values, **options):
            result = stage(*values, **options)
            alias.rename(held)
            shutil.copytree(held, alias)
            self.assertEqual(snapshot(alias), before)
            return result

        argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(self.skills),
                "--confirm-retirement", view["confirmationId"], *args]
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(onboard, "stage_external_skills", side_effect=replace_while_staging),
            redirect_stdout(io.StringIO()) as out,
        ):
            code = onboard.main()
        result = json.loads(out.getvalue())
        self.assertEqual(code, 4, result)
        self.assertEqual(result["requiredExternalInstall"]["transaction"]["status"], "aborted-before-commit")
        self.assertEqual(snapshot(alias), before)
        self.assertFalse((self.skills / "diagnosing-bugs").exists())
        self.assertFalse((self.codex / "AGENTS.md").exists())
        self.assertTrue(self.launcher.is_file())
        self.assertEqual(result["retirementResult"]["status"], "cleaned")
        self.assertFalse(self.config.exists())
        self.assertTrue(any(path.read_bytes() == raw for path in (self.root / "vault").rglob("*") if path.is_file()))

    @unittest.skipUnless(os.name == "posix", "POSIX descendant mode drift fixture")
    def test_reset_confirmation_changes_on_mode_only_drift_in_extra_effect(self):
        original = self.set_server()
        args = (*self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp")),
                "--retirement-domain", "omp")
        skill = self.skills / "diagnose"
        skill.mkdir()
        marker = skill / "SKILL.md"
        marker.write_bytes(b"---\nname: diagnose\n---\nold\n")
        marker.chmod(0o644)
        before = snapshot(skill)
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        marker.chmod(0o600)
        self.assertEqual(snapshot(skill), before)
        code, refused = self.cli("reset", "--yes", "--confirm-retirement",
                                 plan["graftRetirement"]["confirmationId"], *args)
        self.assertEqual(code, 2, refused)
        self.assertFalse(refused["retirementResult"]["writes"])
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertTrue(self.launcher.is_file())

    @unittest.skipUnless(sys.platform == "darwin", "Darwin native directory ACL fixture")
    def test_reset_seals_existing_native_directory_acl_without_requiring_replay(self):
        self.launcher.unlink()
        original = self.set_server()
        args = self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp"))
        alias = self.skills / "diagnose"
        alias.mkdir()
        (alias / "SKILL.md").write_bytes(b"---\nname: diagnose\n---\nold\n")
        before = snapshot(alias)

        def add_acl(rule):
            return subprocess.run(
                ["/bin/chmod", "+a", rule, str(alias)], cwd=self.root, env=self.env,
                capture_output=True, text=True, timeout=5,
            )

        native = add_acl("everyone allow readattr")
        if native.returncode:
            self.skipTest(f"directory ACLs unavailable in this fixture: {native.stderr.strip()}")
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        view = plan["graftRetirement"]
        (entry,) = [row for row in view["extraDirectoryEffects"] if row["target"] == str(alias)]
        self.assertEqual(entry["before"], before)
        native = add_acl("everyone allow readsecurity")
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertEqual(snapshot(alias), before)
        code, refused = self.cli("reset", "--yes", "--confirm-retirement", view["confirmationId"], *args)
        self.assertEqual(code, 2, refused)
        self.assertFalse(refused["retirementResult"]["writes"])
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(snapshot(alias), before)

    def test_ordinary_setup_replaces_only_the_selected_hardlinked_project_name(self):
        self.launcher.unlink()
        project = self.root / "project"
        project.mkdir()
        selected = project / "AGENTS.md"
        other = self.root / "separate-rules.md"
        original = b"# Separately owned rules\n"
        other.write_bytes(original)
        try:
            os.link(other, selected)
        except OSError as exc:
            self.skipTest(f"hard links unavailable: {exc}")
        args = ("--projects-root", str(project))
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        code, installed = self.cli("init-projects", "--yes", *args)
        self.assertEqual(code, 0, installed)
        self.assertFalse(selected.samefile(other))
        self.assertEqual(other.read_bytes(), original)
        self.assertNotEqual(selected.read_bytes(), original)

    def test_skipped_project_rules_do_not_gate_reset_unless_another_write_targets_them(self):
        self.launcher.unlink()
        project = self.root / "project"
        project.mkdir()
        rules = project / "AGENTS.md"
        rules.mkdir()  # Unreadable as rules; not a selected write.
        kept = rules / "keep"
        kept.write_bytes(b"unselected contents")
        args = ("--projects-root", str(project), "--skip-project-agents")
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan)
        code, installed = self.cli("reset", "--yes", *args)
        self.assertEqual(code, 0, installed)
        self.assertEqual(kept.read_bytes(), b"unselected contents")
        kept.unlink()
        rules.rmdir()
        rules.write_bytes(RC2_GRAFT_FENCE)
        for mode in ("init", "reset"):
            with self.subTest(mode=mode):
                code, refused = self.cli(mode, "--yes", *args, "--global-agents-path", str(rules))
                self.assertEqual(code, 2, refused)
                self.assertEqual(refused["projectAgentsSafety"]["status"], "blocked")
                self.assertEqual(rules.read_bytes(), RC2_GRAFT_FENCE)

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

    def test_ordinary_init_checks_selected_registration_before_repairing_ordinary_worker(self):
        import onboard

        self.launcher.unlink()
        # Only sbtd-task needs repair; an unrelated invalid Skill would
        # correctly stop a linked-config preview before it reaches our target.
        (self.launcher.parent.parent / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\n")
        target = self.skills / "sbtd-task"
        target.mkdir()
        marker, preserved = b"---\nname: wrong\n---\nold\n", b"# inert selected script\n"
        (target / "SKILL.md").write_bytes(marker)
        worker = target / "worker.py"
        worker.write_bytes(preserved)
        before = snapshot(target)
        outside = self.root / "ordinary.py"
        outside.write_bytes(b"# inert unrelated script\n")

        def register(host, args):
            if host == "omp":
                config = self.home / ".omp/agent/mcp.json"
                config.parent.mkdir(parents=True, exist_ok=True)
                raw = canonical_json_bytes({"mcpServers": {"selected": {
                    "command": sys.executable, "args": args, "type": "stdio",
                }}})
            else:
                config = self.config
                if config.is_symlink():
                    config.unlink()
                raw = (
                    f"[mcp_servers.selected]\ncommand = {json.dumps(sys.executable)}\n"
                    f"args = {json.dumps(args)}\n"
                ).encode()
            config.write_bytes(raw)
            return config, raw

        def kept():
            self.assertEqual(snapshot(target), before)
            self.assertEqual(worker.read_bytes(), preserved)

        for host in ("codex", "omp"):
            with self.subTest(host=host, case="plan"):
                config, raw = register(host, [str(worker)])
                code, result = self.cli("plan", "--action", "init", "--platform", host)
                self.assertEqual(code, 2, result)
                self.assertEqual(result["skillWithdrawal"]["status"], "blocked")
                self.assertIn("selected registration depends", result["skillWithdrawal"]["reason"])
                self.assertNotIn("retirementResult", result)
                self.assertEqual(config.read_bytes(), raw)
                kept()

        code, blocked = self.cli("init", "--yes", "--platform", "codex")
        self.assertEqual(code, 2, blocked)
        self.assertEqual(blocked["skillWithdrawal"]["status"], "blocked")
        self.assertNotIn("retirementResult", blocked)
        kept()

        if os.name == "posix":
            hooks_referent = self.root / "linked-hooks.json"
            hooks_referent.write_bytes(b'{"hooks":{}}\n')
            hooks = self.codex / "hooks.json"
            hooks.symlink_to(hooks_referent)
            register("codex", [str(worker)])
            code, sibling = self.cli("plan", "--action", "init", "--platform", "codex")
            self.assertEqual(code, 2, sibling)
            self.assertIn("selected registration depends", sibling["skillWithdrawal"]["reason"])
            self.assertEqual(hooks_referent.read_bytes(), b'{"hooks":{}}\n')
            kept()
            hooks.unlink()
            referent = self.root / "linked-config.toml"
            linked_raw = (
                f"[mcp_servers.selected]\ncommand = {json.dumps(sys.executable)}\n"
                f"args = {json.dumps([str(worker)])}\n"
            ).encode()
            referent.write_bytes(linked_raw)
            self.config.unlink()
            self.config.symlink_to(referent)
            code, linked = self.cli("plan", "--action", "init", "--platform", "codex")
            self.assertEqual(code, 2, linked)
            self.assertIn("linked and was not read", linked["skillWithdrawal"]["reason"])
            self.assertNotIn("selected registration depends", linked["skillWithdrawal"]["reason"])
            self.assertEqual(referent.read_bytes(), linked_raw)
            kept()

        observed = onboard._ResetSkillCommit.require_observation_clear
        register("codex", [str(outside)])
        identity, saved = target.lstat(), []

        def save_after_withdrawal(commit, *paths, **options):
            observed(commit, *paths, **options)
            if paths == (target,) and not target.exists() and not saved:
                saved.append((
                    f"[mcp_servers.selected]\ncommand = {json.dumps(sys.executable)}\n"
                    f"args = {json.dumps([str(worker)])}\n"
                ).encode())
                self.config.write_bytes(saved[-1])

        argv = ["onboard.py", "init", "--yes", "--json", "--global-skills-dir", str(self.skills), "--platform", "codex"]
        with (
            patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv),
            patch.object(onboard._ResetSkillCommit, "require_observation_clear", save_after_withdrawal),
            redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
        ):
            code = onboard.main()
        result = json.loads(output.getvalue())
        self.assertEqual(code, 3, result)
        failure, = [row for row in result["operationResults"] if row["target"] == str(target)]
        self.assertEqual(failure["status"], "failed")
        self.assertIn("selected registration", failure["reason"])
        self.assertEqual(saved, [self.config.read_bytes()])
        self.assertTrue(os.path.samestat(identity, target.lstat()))
        self.assertEqual((target / "SKILL.md").read_bytes(), marker)
        self.assertEqual(worker.read_bytes(), preserved)
        self.assertEqual(list(self.skills.glob(".sbtd-bundled-*")), [])

        config, raw = register("codex", [str(outside), str(worker)])
        code, repaired = self.cli("init", "--yes", "--platform", "codex")
        self.assertEqual(code, 0, repaired)
        self.assertNotIn("skillWithdrawal", repaired)
        self.assertNotIn("retirementResult", repaired)
        self.assertEqual(config.read_bytes(), raw)
        self.assertFalse(worker.exists())
        self.assertIn(b"name: sbtd-task", (target / "SKILL.md").read_bytes())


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

    def test_reset_observes_python_script_operands_after_options(self):
        ordinary = self.root / "ordinary.py"
        ordinary.write_bytes(b"# Inert fixture; never executed\n")
        project = self.root / "selected"
        project.mkdir()
        scope = ("--platform", "codex", "--retirement-domain", "omp", "--projects-root", str(project))
        for label, options, script, blocked in (
            ("hash validation mode", ["--check-hash-based-pycs", "always"], self.launcher, True),
            ("combined short options", ["-EsW", "ignore"], self.launcher, True),
            ("attached scalar", ["-EsXutf8", "-Wignore", "--"], self.launcher, True),
            ("unknown script position", ["-EsZ"], None, True),
            ("inline source", ["-Escpass"], None, True),
            ("ordinary script", ["-EsW", "ignore"], ordinary, False),
            ("module lookup", ["-Esm", "fixture_module"], None, True),
            ("managed module lookup", ["-m", "sbtd_graft_entry"], None, True),
            ("informational switch", ["-EsV"], None, False),
        ):
            with self.subTest(label=label):
                args = [*options, *([str(script)] if script is not None else []), str(self.launcher)]
                raw = (
                    f"[mcp_servers.renamed]\ncommand = {json.dumps(sys.executable)}\n"
                    f"args = {json.dumps(args)}\n"
                ).encode()
                self.config.write_bytes(raw)
                code, planned = self.cli("plan", "--action", "reset", *scope)
                report = planned["graftRetirement"]
                self.assertEqual((code, report["blocked"]), (2 if blocked else 0, blocked), planned)
                self.assertEqual(report["targetsToRetire"], [])
                if blocked:
                    (item,) = report["items"]
                    launcher = item["launcher"]
                    self.assertEqual(item["entry"], "renamed")
                    self.assertEqual(launcher["path"] if launcher is not None else None, str(script) if script else None)
                    self.assertTrue(item["at_risk"])
                    self.assertFalse(item["write_authority"])
                    if label == "combined short options":
                        code, refused = self.cli("reset", "--yes", *scope)
                        self.assertEqual((code, refused["graftRetirement"]["blocked"]), (2, True))
                else:
                    self.assertEqual(report["items"], [])
                self.assertEqual(self.config.read_bytes(), raw)
                self.assertTrue(self.launcher.is_file())
                self.assertFalse((self.codex / "AGENTS.md").exists())

    def test_reset_approval_cannot_authorize_another_developer(self):
        original = self.set_server()
        project = self.root / "project"
        project.mkdir()
        # Identity planning needs a verifiable checkout, even with the isolated CLI PATH.
        git = shutil.which("git")
        self.assertIsNotNone(git, "Git is required for the developer checkout fixture")
        git = Path(git).resolve()
        git_bin = git.parent
        if os.name == "posix":
            git_bin = Path(self.env["PATH"])
            git_bin.mkdir()
            (git_bin / "git").symlink_to(git)
        self.env.update(PATH=str(git_bin), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(
            [str(git), "-C", str(project), "init", "--quiet", "--template="],
            env=self.env, capture_output=True, check=True, timeout=15,
        )
        args = (*self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp")),
                "--projects-root", str(project), "--retirement-domain", "omp")
        code, plan = self.cli("plan", "--action", "reset", "--developer", "alice", *args)
        self.assertEqual(code, 0, plan)
        (developer,) = plan["developerPlan"]["projects"]
        self.assertEqual((developer["status"], developer["topology"], developer["name"]),
                         ("planned", "non-linked", "alice"))
        confirmation = plan["graftRetirement"]["confirmationId"]
        self.assertIsNotNone(confirmation)
        code, refused = self.cli("reset", "--yes", "--confirm-retirement", confirmation,
                                 "--developer", "bob", *args)
        (developer,) = refused["developerPlan"]["projects"]
        self.assertEqual((developer["status"], developer["topology"], developer["name"]),
                         ("planned", "non-linked", "bob"))
        bob_confirmation = refused["graftRetirement"]["confirmationId"]
        self.assertIsNotNone(bob_confirmation)
        self.assertNotEqual(bob_confirmation, confirmation)
        result = refused["retirementResult"]
        self.assertEqual((code, result["status"], result["writes"]), (2, "blocked", False), refused)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertTrue(self.launcher.is_file())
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
        args = (*self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp")),
                "--retirement-domain", "omp")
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

    def test_confirmed_reset_preserves_retirement_if_rollback_would_strand_registration(self):
        raw = self.set_server()
        args = (*self.retirement_args(self.historical_result(self.config, "toml", "graft-mcp")),
                "--retirement-domain", "omp")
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
        self.assertEqual(rollback.returncode, 2, rollback.stdout)
        self.assertEqual(json.loads(rollback.stdout)["status"], "blocked")
        self.assertFalse(self.config.exists())
        self.assertFalse(self.launcher.exists())
        self.assertEqual(set(vault.rglob("*")), vault_entries)

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_reset_refuses_global_alias_and_suppresses_retiring_project_rules(self):
        project = self.root / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        agents.write_bytes(RC2_GRAFT_FENCE)
        alias = self.codex / "AGENTS.md"
        alias.symlink_to(agents)
        args = (
            "--projects-root", str(project),
            "--retirement-domain", "omp",
            *self.retirement_args(self.historical_result(agents, "markdown", "graft-agents")),
        )

        for flags in ((), ("--global-agents-path", str(alias))):
            with self.subTest(flags=flags):
                code, refused = self.cli("plan", "--action", "reset", *args, *flags)
                self.assertEqual(code, 2, refused)
                (target,) = refused["globalAgents"]["targets"]
                self.assertEqual((target["path"], target["state"], target["action"]), (str(alias), "unsafe", "blocked"))
                self.assertEqual(agents.read_bytes(), RC2_GRAFT_FENCE)

        args += ("--global-agents-path", str(self.codex / "disjoint-rules.md"))
        code, plan = self.cli("plan", "--action", "reset", *args)
        self.assertEqual(code, 0, plan["graftRetirement"])
        view = plan["graftRetirement"]
        self.assertEqual(view["skipTemplateWrites"], [str(agents)])
        self.assertNotIn(str(alias), [row["target"] for row in plan["operations"]])
        self.assertNotIn(str(agents), [row["target"] for row in plan["operations"]])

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
        hooks = self.codex / "hooks.json"
        hooks_before = vault / "hooks-before.json"
        preserved_launcher = self.root / "retained" / self.launcher.name
        preserved_launcher.parent.mkdir()
        preserved_launcher.write_bytes(b"operator launcher")
        retained, managed = (
            released_codex_hook_groups(launcher, project, self.root / "node", self.root / "cli.js")
            for launcher in (preserved_launcher, self.launcher)
        )
        # The prior independently owned handlers share a file, not a withdrawal.
        hooks_before.write_bytes(released_codex_hooks_bytes({"hooks": {
            event: [group] for event, group in retained.items()
        }}))
        hook_bytes = released_codex_hooks_bytes({"hooks": {
            event: [retained[event], group] for event, group in managed.items()
        }})
        hooks.write_bytes(hook_bytes)
        args = self.retirement_args(
            self.historical_result(self.config, "toml", "graft-mcp"),
            self.historical_result(agents, "markdown", "graft-agents", backup=original),
            self.historical_result(hooks, "json", "graft-hooks", backup=hooks_before),
        )
        code, stdout = self.cli("plan", "--action", "reset", "--projects-root", f"{project},{project}",
                                "--retirement-domain", "omp", *args, human=True)
        self.assertEqual(code, 0, stdout)
        confirmation = stdout.index("Confirm these targets with --confirm-retirement")
        self.assertLess(stdout.index(f"{str(self.config)!r}: 'sbtd-graft': remove-file"), confirmation)
        self.assertLess(stdout.index(f"{str(agents)!r}: 'graft-fence': edit"), confirmation)
        disclosed = [line for line in stdout[:confirmation].splitlines() if line.startswith(f"- {str(hooks)!r}:")]
        self.assertEqual(len(disclosed), 8, stdout)
        self.assertEqual({line.split(": ")[-1].split()[0] for line in disclosed}, {"edit", "preserve"})
        self.assertEqual(hooks.read_bytes(), hook_bytes)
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
        (self.home / ".omp/agent").mkdir(parents=True)
        for skill in ("sbtd-workflow-onboard", "writing-for-agents"):
            with self.subTest(skill=skill):
                target = self.skills / skill
                domain = target / "private-domain"
                domain.mkdir(parents=True)
                config = domain / "config.toml"
                raw = b'[mcp_servers.keep]\ncommand = "user-tool"\n'
                config.write_bytes(raw)
                self.env["CODEX_HOME"] = str(domain)
                code, result = self.cli("reset", "--platform", "omp", "--retirement-domain", "codex", "--yes")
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

    def test_reset_protects_explicit_observation_domains_without_launcher_or_receipt(self):
        self.launcher.unlink()
        target = self.launcher.parent.parent
        domain = target / "private-domain"
        domain.mkdir()
        config = domain / "config.toml"
        raw = b'[mcp_servers.keep]\ncommand = "fixture-tool"\n'
        config.write_bytes(raw)
        self.env["CODEX_HOME"] = str(domain)
        rules = self.root / "global-rules.md"
        flags = ("--retirement-domain", "codex", "--global-agents-path", str(rules))
        before = snapshot(self.skills)
        for command in (("plan", "--action", "reset"), ("reset", "--yes")):
            with self.subTest(command=command):
                code, result = self.cli(*command, *flags)
                view = result["graftRetirement"]
                self.assertEqual((code, view["blocked"]), (2, True), result)
                self.assertIn({"installationTarget": str(target), "retirementPath": str(config)}, view["directoryOverlaps"])
                self.assertEqual(view["targetsToRetire"], [])
                self.assertIsNone(view["confirmationId"])
                self.assertEqual(snapshot(self.skills), before)
                self.assertFalse(rules.exists())

        from onboard import installer_mcp_scope_preflight

        menu = self.home / ".omp/agent/mcp.json"
        with patch.dict(os.environ, self.env, clear=True), redirect_stdout(io.StringIO()):
            code = installer_mcp_scope_preflight(str(menu), [
                "--action", "reset", "--platform", "oh-my-pi", "--global-skills-dir", str(self.skills), *flags,
            ])
        self.assertEqual(code, 2)
        self.assertEqual(snapshot(self.skills), before)
        self.assertFalse(menu.parent.exists())

        # Explicit observation remains read-only when no installation target overlaps.
        config.rename(self.config)
        self.env["CODEX_HOME"] = str(self.codex)
        untouched = self.home / ".omp/profiles/unselected/agent/mcp.json"
        untouched.parent.mkdir(parents=True)
        untouched.write_bytes(b"inert unselected configuration\n")
        code, result = self.cli("reset", "--yes", *flags)
        self.assertEqual(code, 0, result)
        self.assertNotIn("retirementResult", result)
        self.assertTrue((target / "SKILL.md").is_file())
        self.assertTrue(rules.is_file())
        self.assertEqual(self.config.read_bytes(), raw)
        self.assertEqual(untouched.read_bytes(), b"inert unselected configuration\n")

    def test_reset_rechecks_explicit_observation_overlap_at_writes(self):
        import onboard

        self.launcher.unlink()
        settings = self.home / ".omp/agent/settings.json"
        settings.parent.mkdir(parents=True)
        raw = b'{"mcpServers":{"keep":{"command":"fixture-tool"}}}\n'
        stage = onboard.stage_external_skills

        def enable_selected_provider(*args, **kwargs):
            staged = stage(*args, **kwargs)
            settings.write_bytes(b"{}\n")
            return staged

        for nested in (True, False):
            with self.subTest(nested=nested):
                skills = self.root / ("nested-skills" if nested else "rules-skills")
                target = skills / "writing-for-agents"
                domain = target / "provider" if nested else self.root / "provider"
                domain.mkdir(parents=True, exist_ok=True)
                if nested:
                    (target / "SKILL.md").write_bytes(b"---\nname: writing-for-agents\n---\nold\n")
                config = domain / "mcp.json"
                config.write_bytes(raw)
                identity = config.lstat()
                settings.write_bytes(b'{"disabledProviders":["claude"]}\n')
                self.env["CLAUDE_CONFIG_DIR"] = str(domain)
                rules = self.root / "global-rules.md" if nested else config
                flags = ("--platform", "codex", "--retirement-domain", "omp", "--global-agents-path", str(rules))
                argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(skills), *flags]
                with (
                    patch.dict(os.environ, self.env, clear=True),
                    patch.object(sys, "argv", argv),
                    patch.object(onboard, "stage_external_skills", side_effect=enable_selected_provider),
                    redirect_stdout(io.StringIO()) as output,
                    redirect_stderr(io.StringIO()),
                ):
                    code = onboard.main()
                result = json.loads(output.getvalue())
                self.assertFalse(result["graftRetirement"]["blocked"], result)
                if nested:
                    self.assertEqual(code, 4, result)
                    install = result["requiredExternalInstall"]
                    self.assertEqual(install["transaction"]["status"], "aborted-before-commit")
                    self.assertIn("explicitly selected host configuration", install["results"][0]["error"])
                    self.assertEqual((target / "SKILL.md").read_bytes(), b"---\nname: writing-for-agents\n---\nold\n")
                else:
                    self.assertEqual(code, 3, result)
                    (failed,) = result["operationResults"]
                    self.assertEqual((failed["target"], failed["status"]), (str(config), "failed"))
                    self.assertIn("explicitly selected host configuration", failed["reason"])
                    self.assertEqual(result["backups"], [])
                self.assertNotIn("retirementResult", result)
                self.assertEqual(config.read_bytes(), raw)
                self.assertTrue(os.path.samestat(identity, config.lstat()))

    def test_init_protects_selected_observation_domains_without_launcher_or_receipt(self):
        self.launcher.unlink()
        target = self.launcher.parent.parent
        domain = target / "provider"
        domain.mkdir()
        config = domain / "mcp.json"
        raw = b'{"mcpServers":{"keep":{"command":"fixture-tool"}}}\n'
        config.write_bytes(raw)
        self.env["CLAUDE_CONFIG_DIR"] = str(domain)
        (self.home / ".omp/agent").mkdir(parents=True)
        unselected = self.home / ".omp/profiles/unselected/agent/settings.json"
        unselected.parent.mkdir(parents=True)
        unselected.write_bytes(b"inert unselected fixture\n")
        rules = self.root / "global-rules.md"
        before = snapshot(target)
        for scope in (("--platform", "omp"), ("--platform", "codex", "--retirement-domain", "omp")):
            with self.subTest(scope=scope):
                flags = (*scope, "--global-agents-path", str(rules))
                code, planned = self.cli("plan", "--action", "init", *flags)
                self.assertEqual(code, 2, planned)
                view = planned["graftRetirement"]
                self.assertIn({"installationTarget": str(target), "retirementPath": str(config)}, view["directoryOverlaps"])
                self.assertEqual(view["targetsToRetire"], [])
                self.assertIsNone(view["confirmationId"])
                code, refused = self.cli("init", "--yes", *flags)
                self.assertEqual(code, 2, refused)
                self.assertNotIn("retirementResult", refused)
                self.assertEqual(snapshot(target), before)
                self.assertFalse(rules.exists())

        # A disjoint observed source stays read-only and does not prevent repair.
        provider = self.root / "retained-provider"
        domain.rename(provider)
        self.env["CLAUDE_CONFIG_DIR"] = str(provider)
        code, repaired = self.cli("init", "--yes", "--platform", "omp", "--global-agents-path", str(rules))
        self.assertEqual(code, 0, repaired)
        self.assertNotIn("retirementResult", repaired)
        self.assertEqual((target / "SKILL.md").read_bytes(), (SCRIPTS.parent / "SKILL.md").read_bytes())
        self.assertEqual((provider / "mcp.json").read_bytes(), raw)
        self.assertEqual(unselected.read_bytes(), b"inert unselected fixture\n")

    def test_init_refuses_skill_repair_with_unproved_omp_startup_scope(self):
        self.launcher.unlink()
        target = self.launcher.parent.parent
        config = target / "operator/mcp.json"
        config.parent.mkdir()
        original = b'{"mcpServers":{"keep":{"command":"fixture-tool"}}}\n'
        config.write_bytes(original)
        identity = target.lstat()
        before = snapshot(target)
        project = self.root / "selected"
        project.mkdir()
        dotenv = project / ".env.production.local"
        marker = b"inert startup input; do not parse\n"
        dotenv.write_bytes(marker)
        rule = self.root / "global-AGENTS.md"
        for domain in (("--platform", "omp"), ("--platform", "codex", "--retirement-domain", "omp")):
            with self.subTest(domain=domain):
                flags = (*domain, "--projects-root", str(project), "--global-agents-path", str(rule))
                self.assertEqual(self.cli("plan", "--action", "init", *flags)[0], 2)
                code, result = self.cli("init", "--yes", *flags)
                self.assertEqual(code, 2, result)
                self.assertEqual(snapshot(target), before)
                self.assertTrue(os.path.samestat(identity, target.lstat()))
                self.assertEqual(config.read_bytes(), original)
                self.assertEqual(dotenv.read_bytes(), marker)
                self.assertFalse(rule.exists())
                self.assertFalse((project / "AGENTS.md").exists())
                self.assertFalse((self.skills / "diagnosing-bugs").exists())

    def test_init_preserves_bundled_skill_edited_during_staging(self):
        import onboard

        self.launcher.unlink()
        target = self.launcher.parent.parent
        nested = target / "operator" / "notes"
        nested.mkdir(parents=True)
        note = nested / "existing.txt"
        note.write_bytes(b"old contents\n")
        extra = nested / "new.txt"
        identity, note_identity = target.lstat(), note.lstat()
        compare = onboard.compare_tree
        argv = ["onboard.py", "init", "--yes", "--json", "--global-skills-dir", str(self.skills), "--platform", "codex"]
        for change in ("edit", "add"):
            with self.subTest(change=change):
                def finish_staging(source, staged, ignored_names=None, *, change=change, **options):
                    failures = compare(source, staged, ignored_names, **options)
                    if source == SCRIPTS.parent and Path(staged).name.startswith(".sbtd-bundled-stage-"):
                        if change == "edit":
                            note.write_bytes(b"new contents\n")
                        else:
                            extra.write_bytes(b"new member\n")
                    return failures

                with (
                    patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv),
                    patch.object(onboard, "compare_tree", side_effect=finish_staging),
                    redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
                ):
                    code = onboard.main()
                result = json.loads(output.getvalue())
                self.assertEqual(code, 3, result)
                failure, = [row for row in result["operationResults"] if row["status"] == "failed"]
                self.assertEqual(failure["target"], str(target))
                self.assertIn("Bundled Skill original changed", failure["reason"])
                self.assertTrue(os.path.samestat(identity, target.lstat()))
                self.assertTrue(os.path.samestat(note_identity, note.lstat()))
                self.assertEqual(note.read_bytes(), b"new contents\n")
                if change == "add":
                    self.assertEqual(extra.read_bytes(), b"new member\n")
                self.assertFalse((target / "SKILL.md").exists())
                self.assertEqual(list(self.skills.glob(".sbtd-bundled-*")), [])

        # Fresh approval of the current, unchanged tree can still repair the install.
        code, repaired = self.cli("init", "--yes", "--platform", "codex")
        self.assertEqual(code, 0, repaired)
        self.assertEqual((target / "SKILL.md").read_bytes(), (SCRIPTS.parent / "SKILL.md").read_bytes())

    def test_reset_preserves_bundled_skill_registered_during_final_tree_check(self):
        import onboard
        import sbtd_onboard_retirement

        self.launcher.unlink()
        target = self.skills / "sbtd-task"
        target.mkdir()
        (target / "operator-note.txt").write_bytes(b"retain this package\n")
        # A newly saved registration for a missing legacy entry still binds this package.
        launcher = target / "scripts" / self.launcher.name
        original = snapshot(target)
        identity = target.lstat()
        registration = None
        observe = sbtd_onboard_retirement.confirmed_skill_state

        def inspect_tree(path, **options):
            nonlocal registration
            state = observe(path, **options)
            if (registration is None and path == target and options.get("relocating")
                    and any(self.skills.glob(".sbtd-bundled-stage-*"))):
                registration = self.set_server(launcher=launcher)
            return state

        argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(self.skills), "--platform", "codex"]
        with (
            patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv),
            patch.object(sbtd_onboard_retirement, "confirmed_skill_state", side_effect=inspect_tree),
            redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
        ):
            code = onboard.main()
        result = json.loads(output.getvalue())
        self.assertIsNotNone(registration, result)
        self.assertEqual(code, 3, result)
        failure, = [row for row in result["operationResults"] if row["status"] == "failed"]
        self.assertEqual(failure["target"], str(target))
        self.assertIn("Reset refused to withdraw", failure["reason"])
        self.assertEqual(snapshot(target), original)
        self.assertTrue(os.path.samestat(identity, target.lstat()))
        self.assertEqual(self.config.read_bytes(), registration)
        self.assertEqual(list(self.skills.glob(".sbtd-bundled-*")), [])

    def test_bundled_skill_returns_edited_original_before_publication(self):
        import onboard
        import sbtd_onboard_retirement

        self.launcher.unlink()
        target = self.launcher.parent.parent
        note = target / "operator-note.txt"
        note.write_text("before")
        original = target.lstat()
        observe = sbtd_onboard_retirement.confirmed_skill_state

        def finish_edit(path, **options):
            if path.name.startswith(".sbtd-bundled-held-") and os.path.samestat(original, path.lstat()):
                (path / note.name).write_text("saved")
            return observe(path, **options)

        argv = ["onboard.py", "init", "--yes", "--json", "--global-skills-dir", str(self.skills), "--platform", "codex"]
        with (
            patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", argv),
            patch.object(sbtd_onboard_retirement, "confirmed_skill_state", side_effect=finish_edit),
            redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()),
        ):
            code = onboard.main()
        self.assertEqual(code, 3, output.getvalue())
        self.assertTrue(os.path.samestat(original, target.lstat()))
        self.assertEqual(note.read_text(), "saved")
        self.assertEqual(list(self.skills.glob(".sbtd-bundled-*")), [])

    def test_bundled_skill_restores_exact_original_on_publication_read_failure(self):
        import onboard
        import sbtd_onboard_retirement

        self.launcher.unlink()
        target = self.launcher.parent.parent
        note = target / "operator-note.txt"
        note.write_bytes(b"operator's original package data\n")
        identity = target.lstat()
        note_identity = note.lstat()
        before = snapshot(target)
        observe = sbtd_onboard_retirement.confirmed_skill_state
        read_failed = False

        def readback(path, **options):
            nonlocal read_failed
            if path == target and not read_failed and not os.path.samestat(identity, target.lstat()):
                read_failed = True
                raise OSError("fixture publication read failed")
            return observe(path, **options)

        argv = ["onboard.py", "init", "--yes", "--json", "--global-skills-dir", str(self.skills), "--platform", "codex"]
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(sbtd_onboard_retirement, "confirmed_skill_state", side_effect=readback),
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()),
        ):
            code = onboard.main()
        result = json.loads(output.getvalue())
        self.assertEqual(code, 3, result)
        (failure,) = [row for row in result["operationResults"] if row["status"] == "failed"]
        self.assertEqual(failure["target"], str(target))
        self.assertIn("fixture publication read failed", failure["reason"])
        self.assertTrue(os.path.samestat(identity, target.lstat()))
        self.assertTrue(os.path.samestat(note_identity, note.lstat()))
        self.assertEqual(note.lstat().st_mode, note_identity.st_mode)
        self.assertEqual(snapshot(target), before)

    def test_init_rechecks_selected_observation_overlap_at_skill_withdrawal(self):
        import onboard

        self.launcher.unlink()
        settings = self.home / ".omp/agent/settings.json"
        settings.parent.mkdir(parents=True)
        raw = b'{"mcpServers":{"keep":{"command":"fixture-tool"}}}\n'
        stage = onboard.stage_external_skills

        def enable_after_staging(*args, **kwargs):
            staged = stage(*args, **kwargs)
            settings.write_bytes(b"{}\n")
            return staged

        for scope, name in ((("--platform", "omp"), "primary"),
                            (("--platform", "codex", "--retirement-domain", "omp"), "explicit")):
            with self.subTest(domain=name):
                skills = self.root / name
                target = skills / "sbtd-workflow-onboard"
                config = target / "provider/mcp.json"
                config.parent.mkdir(parents=True)
                config.write_bytes(raw)
                note = target / "operator-note.txt"
                note.write_bytes(b"preserve with registration\n")
                before = snapshot(target)
                identity = target.lstat()
                settings.write_bytes(b'{"disabledProviders":["claude"]}\n')
                self.env["CLAUDE_CONFIG_DIR"] = str(config.parent)
                argv = ["onboard.py", "init", "--yes", "--json", "--global-skills-dir", str(skills), *scope]
                with (
                    patch.dict(os.environ, self.env, clear=True),
                    patch.object(sys, "argv", argv),
                    patch.object(onboard, "stage_external_skills", side_effect=enable_after_staging),
                    redirect_stdout(io.StringIO()) as output,
                    redirect_stderr(io.StringIO()),
                ):
                    code = onboard.main()
                result = json.loads(output.getvalue())
                self.assertEqual(code, 3, result)
                (failed,) = [row for row in result["operationResults"] if row["status"] == "failed"]
                self.assertEqual(failed["target"], str(target))
                self.assertIn("selected host configuration", failed["reason"])
                self.assertNotIn("retirementResult", result)
                self.assertEqual(snapshot(target), before)
                self.assertTrue(os.path.samestat(identity, target.lstat()))

    def _reset_with_provider_activation(self, settings, config, flags, *, phase):
        import onboard
        from sbtd_global_agents import backup_reference, write_file

        def after_backup(reference, *args, **kwargs):
            saved = backup_reference(reference, *args, **kwargs)
            if phase == "backup" and reference["path"] == str(config):
                settings.write_bytes(b"{}\n")
            return saved

        def before_publication(path, *args, before_publish, **kwargs):
            def enable_provider():
                if phase == "publication" and path == config:
                    settings.write_bytes(b"{}\n")
                before_publish()

            return write_file(path, *args, before_publish=enable_provider, **kwargs)

        argv = ["onboard.py", "reset", "--yes", "--json", "--global-skills-dir", str(self.skills), *flags]
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(onboard.global_rules, "backup_reference", side_effect=after_backup),
            patch.object(onboard.global_rules, "write_file", side_effect=before_publication),
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()),
        ):
            code = onboard.main()
        self.assertEqual(settings.read_bytes(), b"{}\n")
        report = json.loads(output.getvalue())
        self.assertEqual(code, 3, report)
        (failed,) = report["operationResults"]
        self.assertEqual((failed["target"], failed["status"]), (str(config), "failed"))
        self.assertIn("selected host configuration", failed["reason"])
        (backup,) = report["backups"]
        self.assertEqual(backup["target"], str(config))
        self.assertEqual(Path(backup["backup"]).read_bytes(), config.read_bytes())
        receipt = Path(report["globalAgentsReceipt"])
        self.assertTrue((receipt.parent / "0.uncertain.json").is_file())
        self.assertFalse((receipt.parent / "0.written.json").exists())
        self.assertNotIn("retirementResult", report)
        return report

    def test_reset_rechecks_primary_observation_at_rules_backup_and_publication(self):
        self.launcher.unlink()
        settings = self.home / ".omp/agent/settings.json"
        settings.parent.mkdir(parents=True)
        config = self.root / "provider/mcp.json"
        config.parent.mkdir()
        self.env["CLAUDE_CONFIG_DIR"] = str(config.parent)
        flags = ("--platform", "omp", "--global-agents-path", str(config))
        raw = b'{"mcpServers":{"keep":{"command":"fixture-tool"}}}\n'
        config.write_bytes(raw)
        identity = config.lstat()
        for phase in ("backup", "publication"):
            with self.subTest(phase=phase):
                settings.write_bytes(b'{"disabledProviders":["claude"]}\n')
                result = self._reset_with_provider_activation(settings, config, flags, phase=phase)
                self.assertFalse(result["graftRetirement"]["blocked"], result)
                self.assertEqual(config.read_bytes(), raw)
                self.assertTrue(os.path.samestat(identity, config.lstat()))

    def test_reset_rechecks_receipt_bound_observation_at_rules_publication(self):
        self.set_server()
        codex = self.retire_separately(self.config, "toml", "graft-mcp", host="codex", vault_name="codex-vault")
        original_env = self.env.copy()
        other_home = self.root / "bound-home"
        agent = other_home / ".omp/agent"
        agent.mkdir(parents=True)
        settings = agent / "settings.json"
        settings.write_bytes(b'{"disabledProviders":["claude"]}\n')
        config = other_home / "provider/mcp.json"
        config.parent.mkdir()
        raw = b'{"mcpServers":{"keep":{"command":"fixture-tool"}}}\n'
        config.write_bytes(raw)
        identity = config.lstat()
        self.env.update(HOME=str(other_home), USERPROFILE=str(other_home), CLAUDE_CONFIG_DIR=str(config.parent))
        omp, _ = self.set_omp_server(config=agent / "mcp.json")
        retired = self.retire_separately(omp, "json", "graft-omp-mcp", host="omp", vault_name="omp-vault")
        self.env = original_env

        flags = ("--retirement-binding", codex["plan_path"], codex["receipt_path"],
                 "--retirement-binding", retired["plan_path"], retired["receipt_path"])
        overlap = (*flags, "--global-agents-path", str(config))
        code, planned = self.cli("plan", "--action", "reset", *overlap)
        self.assertEqual(code, 0, planned)
        confirmation = planned["graftRetirement"]["confirmationId"]
        self.assertIsNotNone(confirmation)
        self._reset_with_provider_activation(
            settings, config, (*overlap, "--confirm-retirement", confirmation), phase="publication",
        )
        self.assertEqual(config.read_bytes(), raw)
        self.assertTrue(os.path.samestat(identity, config.lstat()))

        # Rules publish before bundled Skills; refusal leaves the launcher untouched.
        self.assertEqual(self.launcher.read_bytes(), b"synthetic old launcher; must not execute\n")
        self.assertFalse((self.launcher.parent.parent / "SKILL.md").exists())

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
        code, document = self.cli("plan", "--action", "reset", "--platform", "codex",
                                  "--retirement-domain", "omp")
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

    def test_selected_project_config_is_read_only_until_an_actual_write_overlaps(self):
        project = self.root / "selected"
        domain = project / "config"
        domain.mkdir(parents=True)
        config = domain / "config.toml"
        original = b'# private project domain\nmodel = "fixture"\n'
        config.write_bytes(original)
        self.env["CODEX_HOME"] = str(domain)
        for command in (("check",), ("plan", "--action", "init"), ("plan", "--action", "reset")):
            with self.subTest(command=command):
                closure = ("--retirement-domain", "omp") if command[0] == "plan" else ()
                code, result = self.cli(*command, "--platform", "codex", "--projects-root", str(project), *closure)
                self.assertEqual(code, 0, result)
                self.assertFalse(result["graftRetirement"]["blocked"])
                self.assertEqual(config.read_bytes(), original)
                self.assertFalse((project / ".gitignore").exists())
        code, refused = self.cli("reset", "--yes", "--platform", "codex", "--projects-root", str(project),
                                 "--global-agents-path", str(config), "--retirement-domain", "omp")
        self.assertEqual(code, 2, refused)
        self.assertEqual(config.read_bytes(), original)
        self.assertFalse((project / ".gitignore").exists())

    def test_omp_reset_requires_static_startup_scope_for_skill_replacement(self):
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
        # Without a live launcher, replacing an existing package still needs
        # proven startup scope. A pure create has no original to withdraw.
        self.launcher.unlink()
        target = self.launcher.parent.parent
        before = snapshot(target)
        identity = target.lstat()
        (self.home / ".env").touch()
        registry = active / "plugins/installed_plugins.json"
        registry.touch()
        code, document = self.cli("plan", *plan_args)
        self.assertEqual((code, document["graftRetirement"]["reason"]), (2, "invalid-config"))
        self.assertEqual(snapshot(target), before)
        self.assertTrue(os.path.samestat(identity, target.lstat()))
        self.assertFalse((project / ".gitignore").exists())
        shutil.rmtree(target)
        code, document = self.cli("plan", *plan_args)
        self.assertEqual(code, 0, document)
        self.assertFalse(document["graftRetirement"]["blocked"])

    def test_reset_blocks_unbound_omp_interpolation_when_replacement_is_planned(self):
        config = self.home / ".omp/agent/mcp.json"
        config.parent.mkdir(parents=True)
        secret = "${FIXTURE_INTERPRETER}"
        original = canonical_json_bytes({"mcpServers": {"ordinary": {
            "command": secret, "args": ["ordinary.py"],
        }}})
        config.write_bytes(original)
        package = self.launcher.parent.parent
        package_identity = package.lstat()

        def assert_no_mutation(view):
            self.assertNotIn(secret, json.dumps(view))
            self.assertFalse(any(item.get("write_authority") for item in view.get("items", [])))
            self.assertEqual(view.get("targetsToRetire", []), [])
            self.assertIsNone(view.get("confirmationId"))
            self.assertEqual(config.read_bytes(), original)

        code, result = self.cli("plan", "--action", "reset", "--platform", "omp")
        view = result["graftRetirement"]
        self.assertEqual((code, view["blocked"]), (2, True), view)
        (error,) = [row for row in view["errors"] if row["code"] == "launch-entry-unproven"]
        self.assertEqual(error.get("entry"), "ordinary")
        assert_no_mutation(view)
        self.assertTrue(self.launcher.is_file())

        self.launcher.unlink()
        self.assertTrue(package.is_dir())
        self.assertTrue(os.path.samestat(package_identity, package.lstat()))
        code, result = self.cli("plan", "--action", "reset", "--platform", "omp")
        view = result["graftRetirement"]
        self.assertEqual((code, view["blocked"]), (2, True), view)
        (error,) = [row for row in view["errors"] if row["code"] == "launch-entry-unproven"]
        self.assertEqual(error.get("entry"), "ordinary")
        assert_no_mutation(view)
        self.assertTrue(os.path.samestat(package_identity, package.lstat()))
        self.assertFalse(self.launcher.exists())

        shutil.rmtree(package)
        self.assertFalse(package.exists())
        code, result = self.cli("plan", "--action", "reset", "--platform", "omp")
        view = result["graftRetirement"]
        self.assertEqual((code, view["blocked"]), (0, False), view)
        assert_no_mutation(view)
        self.assertFalse(any(row.get("code") == "launch-entry-unproven" for row in view.get("errors", [])))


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
        args = (*self.retirement_args(self.historical_result(target, "json", "graft-omp-mcp"), platform="omp"),
                "--retirement-domain", "codex")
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
        code, preview = self.cli("plan", "--action", "reset", "--platform", "omp", "--retirement-domain", "codex")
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
        (self.home / ".omp/agent").mkdir(parents=True)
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
                                 "--retirement-domain", "codex", "--projects-root", str(other))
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

        # The old entry is still absent, but another executable in the same
        # registration is inside the damaged Skill. This repair must refuse.
        interpreter = self.launcher.parent / "python"
        interpreter.write_bytes(b"inert registered interpreter\n")
        for command, primary, node in (
            (interpreter, self.launcher, self.root / "node"),
            (self.launcher, self.root / "archive" / self.launcher.name, interpreter),
        ):
            with self.subTest(primary=primary, node=node):
                config.write_bytes(released_codex_mcp_bytes(b"", {"sbtd-graft": {
                    "command": str(command),
                    "args": ["-E", "-s", str(primary), "mcp", "--node", str(node),
                             "--entry", str(self.root / "cli.js")],
                }}))
                code, result = self.cli("plan", "--action", "init", *args)
                self.assertEqual(code, 2, result)
                self.assertIn("selected registration depends", result["skillWithdrawal"]["reason"])
                self.assertEqual(interpreter.read_bytes(), b"inert registered interpreter\n")

        config.write_bytes(original)
        code, repaired = self.cli("init", "--yes", *args)
        self.assertEqual(code, 0, repaired)
        self.assertFalse(self.launcher.exists())
        self.assertEqual(config.read_bytes(), original)

    def test_claude_check_and_plan_accept_nested_project_selection(self):
        self.launcher.unlink()
        (self.home / ".claude").mkdir()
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

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_project_alias_is_accepted_for_reset_without_retirement(self):
        self.launcher.unlink()
        project = self.root / "project"
        project.mkdir()
        alias = self.root / "project-alias"
        alias.symlink_to(project, target_is_directory=True)
        rules = project / "AGENTS.md"
        rules.write_bytes(RC2_GRAFT_FENCE)
        scope = ("--platform", "codex", "--projects-root")
        retire = self.retirement_args(self.historical_result(rules, "markdown", "graft-agents"))
        code, physical = self.cli("plan", "--action", "reset", "--projects-root", str(project), *retire)
        self.assertEqual(code, 0, physical)
        self.assertEqual(physical["graftRetirement"]["targetsToRetire"], [str(rules)])
        code, denied = self.cli("plan", "--action", "reset", "--projects-root", f"{project},{alias}", *retire)
        self.assertEqual((code, denied["graftRetirement"]["reason"]), (2, "invalid-path"))
        self.assertIsNone(denied["graftRetirement"].get("confirmationId"))
        self.assertEqual(rules.read_bytes(), RC2_GRAFT_FENCE)
        self.assertFalse((project / ".gitignore").exists())

        rules.unlink()
        code, planned = self.cli("plan", "--action", "reset", *scope, f"{project},{alias}")
        self.assertEqual(code, 0, planned)
        self.assertIsNone(planned["graftRetirement"]["confirmationId"])
        self.assertEqual(planned["graftRetirement"]["targetsToRetire"], [])
        self.assertEqual([op["target"] for op in planned["operations"]].count(str(rules)), 1)
        code, applied = self.cli("reset", "--yes", *scope, str(alias))
        self.assertEqual(code, 0, applied)
        self.assertTrue(alias.is_symlink())
        self.assertTrue(rules.is_file())
        self.assertTrue((project / ".gitignore").is_file())

    def test_check_and_init_preview_use_resolved_project_alias(self):
        project = self.root / "selected"
        local = project / ".codex/config.toml"
        local.parent.mkdir(parents=True)
        original = self.set_server()
        self.config.unlink()
        local.write_bytes(original)
        alias = self.root / "selected-alias"
        try:
            alias.symlink_to(project, target_is_directory=True)
        except OSError as error:
            if os.name == "nt" and error.winerror == 1314:
                self.skipTest("the Windows test user cannot create symbolic links")
            raise
        self.launcher.unlink()
        rules = project / "AGENTS.md"
        rules.write_bytes(b"# Selected project rules\n")
        for command in (("check",), ("plan", "--action", "init")):
            with self.subTest(command=command):
                args = (*command, "--platform", "codex", "--projects-root")
                code, physical = self.cli(*args, str(project))
                self.assertEqual(code, 0, physical)
                code, result = self.cli(*args, f"{alias},{project}")
                self.assertEqual(code, 0, result)
                view = result["graftRetirement"]
                self.assertEqual(view, physical["graftRetirement"])
                self.assertFalse(view["blocked"])
                (item,) = view["items"]
                self.assertEqual((item["path"], item["status"]), (str(local), "dangling"))
                self.assertFalse(item["write_authority"])
                self.assertEqual(view["targetsToRetire"], [])
                self.assertIsNone(view["confirmationId"])
                self.assertTrue(alias.is_symlink())
                self.assertEqual(rules.read_bytes(), b"# Selected project rules\n")
                self.assertEqual(local.read_bytes(), original)
                self.assertFalse((project / ".gitignore").exists())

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

    def test_reset_rechecks_project_fence_before_required_external_skills(self):
        import onboard

        self.launcher.unlink()
        project = self.root / "project"
        project.mkdir()
        rules = project / "AGENTS.md"
        original = b"User project rules.\n"
        rules.write_bytes(original)
        during_preflight = original + b"\n" + RC2_GRAFT_FENCE
        skills_before = snapshot(self.skills)
        detect_provider = onboard.detect_ponytail_provider

        def detect_with_concurrent_edit(skills_root):
            result = detect_provider(skills_root)
            rules.write_bytes(during_preflight)
            return result

        argv = ["onboard.py", "reset", "--yes", "--json", "--platform", "codex",
                "--global-skills-dir", str(self.skills), "--projects-root", str(project)]
        stdout = io.StringIO()
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(onboard, "detect_ponytail_provider", side_effect=detect_with_concurrent_edit),
            redirect_stdout(stdout),
            redirect_stderr(io.StringIO()),
        ):
            code = onboard.main()

        result = json.loads(stdout.getvalue())
        self.assertEqual(code, 2, result)
        self.assertFalse(result["graftRetirement"]["blocked"])
        self.assertEqual(result["projectAgentsSafety"]["status"], "blocked")
        self.assertIsNone(result["requiredExternalInstall"])
        self.assertEqual(snapshot(self.skills), skills_before)
        self.assertFalse((self.codex / "AGENTS.md").exists())
        self.assertEqual(list(project.iterdir()), [rules])
        self.assertEqual(rules.read_bytes(), during_preflight)

    @unittest.skipUnless(os.name == "posix", "symbolic Codex config fixture")
    def test_rootless_codex_check_reports_links_without_using_them_for_writes(self):
        self.launcher.unlink()
        project = self.root / "selected-project"
        project.mkdir()
        other = self.root / "operator-config.toml"
        original = b'[mcp_servers.operator]\ncommand = "keep"\n'
        other.write_bytes(original)
        self.config.symlink_to(other)
        for domain_alias in (False, True):
            with self.subTest(domain_alias=domain_alias):
                if domain_alias:
                    alias = self.home / "codex-alias"
                    alias.symlink_to(self.codex, target_is_directory=True)
                    self.env["CODEX_HOME"] = str(alias)
                expected = Path(self.env["CODEX_HOME"]) / "config.toml"
                code, report = self.cli("check", "--platform", "codex")
                self.assertEqual(code, 0, report)
                view = report["graftRetirement"]
                self.assertEqual(view["status"], "unverified")
                self.assertFalse(view["blocked"])
                self.assertEqual(view["items"], [])
                self.assertEqual(view["targetsToRetire"], [])
                self.assertIsNone(view["confirmationId"])
                self.assertIn(str(expected), [row["path"] for row in view["unverifiedConfigs"]])
                code, scoped = self.cli("check", "--platform", "codex", "--projects-root", str(project))
                self.assertEqual(code, 2, scoped)
                self.assertTrue(scoped["graftRetirement"]["blocked"])
                code, refused = self.cli("reset", "--platform", "codex", "--yes")
                self.assertEqual(code, 2, refused)
                if domain_alias:
                    (target,) = refused["globalAgents"]["targets"]
                    self.assertEqual((target["state"], target["action"]), ("unsafe", "blocked"))
                else:
                    self.assertTrue(refused["graftRetirement"]["blocked"])
                self.assertEqual(self.config.readlink(), other)
                self.assertEqual(other.read_bytes(), original)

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
            scope = ("--platform", host, "--retirement-domain", "omp" if host == "codex" else "codex")
            code, preview = self.cli("plan", "--action", "init", *scope)
            self.assertEqual(code, 0, preview)
            confirmation = preview["graftRetirement"]["confirmationId"]
            approval = ("--confirm-retirement", confirmation) if confirmation is not None else ()
            code, report = self.cli("init", "--yes", *scope, *approval)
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
