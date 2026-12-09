"""Root installer regressions through the real Onboard source and scoped HOME."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
import venv
from pathlib import Path
from textwrap import dedent

import test_install_sh_agent_cli_flow as installer_flow


OMP_MENU_INPUT = "4\nfixture-menu\nfixture-command\n\n\n"


class InstallerBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = installer_flow.BashInstallerAgentCliFlowTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.skills = self.fixture.root / "selected-skills"
        caveman = self.skills / "caveman" / "SKILL.md"
        caveman.parent.mkdir(parents=True)
        caveman.write_text("---\nname: caveman\n---\nOperator copy.\n", encoding="utf-8")

        # Only these tools are simulated. The real Python entrypoints own
        # planning, required Skill writes, config inspection and publication.
        self.fixture.write_executable(self.fixture.bin_dir / "rtk", """
            #!/bin/sh
            case "$*" in
              --version) printf 'rtk 0.1.0\\n';;
              gain) printf 'Fixture statistics\\n';;
              *) exit 99;;
            esac
        """)
        for tool in ("codex", "omp"):
            self.fixture.write_executable(self.fixture.bin_dir / tool, """
                #!/bin/sh
                case "$*" in
                  --version) printf 'fixture-cli 1.0.0\\n';;
                  'mcp list') exit 0;;
                  *) exit 99;;
                esac
            """)

    def wrapper(self, *, powershell):
        if powershell:
            runtime, env = self.fixture.powershell_environment()
        else:
            env = self.fixture.env
        python = self.fixture.bin_dir / ("python" if powershell else "python3")
        keep = {
            "HOME", "USERPROFILE", "REAL_PYTHON", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
            "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "DOTNET_CLI_HOME",
            "POWERSHELL_TELEMETRY_OPTOUT", "DOTNET_CLI_TELEMETRY_OPTOUT",
        }
        for key in tuple(env):
            if key.upper() not in keep:
                del env[key]
        system_path = str(Path(env["SYSTEMROOT"]) / "System32") if os.name == "nt" else os.defpath
        self.fixture.write_executable(python, '#!/bin/sh\nexec "$REAL_PYTHON" -B "$@"\n')
        home = Path(env["HOME"])
        env.update(
            PATH=os.pathsep.join((str(self.fixture.bin_dir), system_path)),
            PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
            CODEX_HOME=str(home / ".codex"), AGENT_SKILLS_DIR=str(self.skills),
            PI_CONFIG_DIR=".omp", PYTHONDONTWRITEBYTECODE="1", DO_NOT_TRACK="1", DNT="1",
            TMPDIR=str(self.fixture.root), TEMP=str(self.fixture.root), TMP=str(self.fixture.root),
        )

        def run(platform, source=installer_flow.SOURCE_ROOT, *, global_skills_dir=self.skills, rootless=True, **options):
            if powershell:
                if platform == "oh-my-pi":
                    return self.fixture.run_powershell_omp_menu(
                        runtime, env, global_skills_dir, rootless=rootless, source_root=source, **options,
                    )
                return self.fixture.run_powershell_installer(
                    runtime, env, platform=platform, source_root=source, rootless=rootless,
                    cwd=self.fixture.project_root, global_skills_dir=global_skills_dir, **options,
                )
            return self.fixture.run_installer(
                platform=platform, source_root=source, rootless=rootless,
                cwd=self.fixture.project_root, global_skills_dir=global_skills_dir,
                no_mcp=platform != "oh-my-pi", **options,
            )

        return run, home, env

    def configured_source(self, code, *, script_name="onboard.py"):
        source = self.fixture.copy_onboard_source()
        script = source / "scripts" / script_name
        original = script.read_text(encoding="utf-8")
        body, entrypoint = original.rsplit('\nif __name__ == "__main__":', 1)
        script.write_text(
            f'{body}\n{dedent(code)}\nif __name__ == "__main__":{entrypoint}', encoding="utf-8",
        )
        return source

    def linked_codex_init(self, *, powershell):
        run, home, _ = self.wrapper(powershell=powershell)
        target = home / ".codex/config.toml"
        target.parent.mkdir()
        operator = self.fixture.root / "operator-config.toml"
        original = b'[mcp_servers.operator]\ncommand = "keep"\n'
        operator.write_bytes(original)
        target.symlink_to(operator)

        completed = run("codex")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("linked-codex-config", completed.stdout)
        self.assertTrue((self.skills / "diagnosing-bugs/SKILL.md").is_file())
        self.assertTrue(target.with_name("AGENTS.md").is_file())
        self.assertEqual(target.readlink(), operator)
        self.assertEqual(operator.read_bytes(), original)
        self.assertFalse((self.fixture.project_root / "AGENTS.md").exists())

    @unittest.skipUnless(os.name == "posix", "symbolic Codex config fixture")
    def test_bash_rootless_codex_init_preserves_linked_config(self):
        self.linked_codex_init(powershell=False)

    @unittest.skipUnless(os.name == "posix", "symbolic Codex config fixture")
    def test_powershell_rootless_codex_init_preserves_linked_config(self):
        self.linked_codex_init(powershell=True)

    def required_skill_failure(self, *, powershell):
        run, home, _ = self.wrapper(powershell=powershell)
        config = home / ".omp/agent/mcp.json"
        config.parent.mkdir(parents=True)
        original = b'{"mcpServers":{"operator":{"command":"keep"}}}\n'
        config.write_bytes(original)
        source = self.configured_source("""
            _publish = _publish_external_stage
            def _publish_external_stage(stage, target):
                if target.name == "diagnosing-bugs":
                    raise OSError("fixture required Skill publication refused")
                _publish(stage, target)
        """)

        completed = run("oh-my-pi", source, user_input="1\n")
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("fixture required Skill publication refused", completed.stdout + completed.stderr)
        self.assertNotIn("Available MCP options:", completed.stdout)
        self.assertEqual(config.read_bytes(), original)

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_required_skill_failure_does_not_open_mcp_menu(self):
        self.required_skill_failure(powershell=False)

    def test_powershell_required_skill_failure_does_not_open_mcp_menu(self):
        self.required_skill_failure(powershell=True)

    def test_mixed_permission_custody_and_smoke_writers_are_rejected_before_import(self):
        scripts = self.fixture.copy_onboard_source() / "scripts"
        guard = installer_flow.SOURCE_ROOT.parent / "installer_source_check.py"

        def check(*args):
            return subprocess.run(
                [sys.executable, "-IB", str(guard), str(scripts / "onboard.py"), *args],
                capture_output=True, text=True, check=False,
            )

        migration = ("migration", "--phase=cleanup")
        recovery = ("recovery", "--phase=apply")
        omp = ("omp-mcp", str(scripts / "sbtd_installer_omp.py"))
        upgrade = ("upgrade", "--phase=apply")
        for module, actions in (
            ("sbtd_retirement_permissions.py", (("setup",), omp, ("cleanup-legacy", "--phase=apply"),
                                                upgrade, migration, recovery, (*recovery, "--upgrade-plan", "plan"))),
            ("sbtd_cleanup_upgrade.py", (migration, recovery)),
            ("sbtd_deployment_smoke.py", (("migration", "--phase=reconcile"), recovery)),
            ("sbtd_migration.py", (("cleanup-legacy", "--phase=apply"), upgrade)),
            ("sbtd_migration_plan.py", (("setup",), ("cleanup-legacy", "--phase=apply"))),
            ("sbtd_onboard_retirement.py", (("cleanup-legacy", "--phase=apply"), upgrade, migration, recovery)),
            ("sbtd_cleanup_legacy.py", (upgrade, (*recovery, "--upgrade-plan", "plan"))),
            ("sbtd_upgrade.py", (migration, recovery)),
            ("sbtd_probe_links.py", (migration, recovery)),
            ("sbtd_migration_files.py", (omp,)),
        ):
            path = scripts / module
            original = path.read_bytes()
            path.write_text('INSTALLER_WRITE_CONTRACT = 2\nraise AssertionError("must not import")\n', encoding="utf-8")
            for action in actions:
                with self.subTest(module=module, action=action):
                    result = check(*action)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("write contract", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
            for readonly in (("migration", "--phase=verify"), ("recovery", "--phase=plan"), ("upgrade", "--help")):
                self.assertEqual(check(*readonly).returncode, 0)
            path.write_bytes(original)
        for action in (("setup",), omp, migration, recovery, upgrade):
            result = check(*action)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_isolated_omp_writer_reports_unicode_after_publication(self):
        from unittest.mock import patch

        scripts = installer_flow.SOURCE_ROOT / "scripts"
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            from sbtd_installer_omp import destination_identity, destination_token

        target = self.fixture.root.resolve() / "规则" / "mcp.json"
        target.parent.mkdir()
        name = "検査"
        poison = self.fixture.root / "external-python"
        poison.mkdir()
        marker = poison / "imported"
        (poison / "sitecustomize.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('imported')\n", encoding="utf-8",
        )
        (poison / "sbtd_project.py").write_text("raise RuntimeError('external import')\n", encoding="utf-8")
        env = {**os.environ, "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0",
               "PYTHONPATH": str(poison), "PYTHONUSERBASE": str(poison)}
        for powershell in (False, True):
            with self.subTest(powershell=powershell):
                token = destination_token(target, destination_identity(target), target.read_bytes() if target.exists() else None)
                args = ["--powershell"] if powershell else ["fixture-only", "[]", "{}"]
                content = json.dumps({"mcpServers": {name: {"type": "stdio", "command": "fixture-only",
                                                           "args": [], "env": {}}}}).encode()
                result = subprocess.run(
                    [sys.executable, "-IB", "-X", "utf8", str(scripts / "sbtd_installer_omp.py"),
                     str(target), token, name, *args],
                    env=env, input=content if powershell else None, capture_output=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"wrote {name} MCP server to {target}", result.stdout.decode("utf-8"))
                self.assertEqual(json.loads(target.read_bytes())["mcpServers"][name]["command"], "fixture-only")
                self.assertFalse(marker.exists())

    def test_powershell_omp_menu_decodes_writer_output_and_restores_console_encoding(self):
        run, _, env = self.wrapper(powershell=True)
        home = self.fixture.root / "用户"
        home.mkdir()
        env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
                   FIXTURE_CHECK_UNICODE_OUTPUT="1")
        completed = run("oh-my-pi", user_input="1\n")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn(str(home), completed.stdout)
        config = json.loads((home / ".omp/agent/mcp.json").read_bytes())
        self.assertIn("chrome-devtools", config["mcpServers"])

    def omp_menu_refuses_old_contract_before_writes(self, *, powershell):
        run, home, env = self.wrapper(powershell=powershell)
        project = self.fixture.project_root
        package = project / "package.json"
        original = b'{"name":"fixture-project"}\n'
        package.write_bytes(original)
        (project / "e2e").mkdir()
        optional_write = self.fixture.root / "optional-npm-write"
        env["SBTD_FIXTURE_OPTIONAL_WRITE"] = str(optional_write)
        self.fixture.write_executable(self.fixture.bin_dir / "node", """
            #!/bin/sh
            [ "$1" = "--version" ] || exit 99
            printf 'v22.0.0\\n'
        """)
        self.fixture.write_executable(self.fixture.bin_dir / "npm", """
            #!/bin/sh
            case "$1" in
              --version) printf '10.0.0\\n';;
              install) printf 'unexpected optional install\\n' > "$SBTD_FIXTURE_OPTIONAL_WRITE"; exit 99;;
              *) exit 99;;
            esac
        """)
        source = self.fixture.copy_onboard_source()
        scripts = [source / "scripts" / name for name in ("onboard.py", "sbtd_installer_omp.py")]
        current = {script: script.read_bytes() for script in scripts}
        # Missing or older guards must be rejected even in a mixed source.
        for outdated, old_declaration in (
            (scripts, b""), (scripts[:1], b""), (scripts[1:], b""),
            (scripts, b"INSTALLER_OMP_WRITE_CONTRACT = 3\n"),
            (scripts, b"INSTALLER_OMP_WRITE_CONTRACT = 4\n"),
            (scripts[:1], b"INSTALLER_OMP_WRITE_CONTRACT = 4\n"),
            (scripts[1:], b"INSTALLER_OMP_WRITE_CONTRACT = 4\n"),
            (scripts[:1], b"INSTALLER_OMP_WRITE_CONTRACT = 5\n"),
            (scripts[1:], b"INSTALLER_OMP_WRITE_CONTRACT = 5\n"),
        ):
            with self.subTest(outdated=[script.name for script in outdated], declared=bool(old_declaration)):
                for script, raw in current.items():
                    if script in outdated:
                        raw = b"".join(
                            old_declaration if line.startswith(b"INSTALLER_OMP_WRITE_CONTRACT = ") else line
                            for line in raw.splitlines(keepends=True)
                        )
                    script.write_bytes(raw)
                refused = run("oh-my-pi", source, rootless=False, user_input=OMP_MENU_INPUT)
                self.assertNotEqual(refused.returncode, 0, refused.stdout)
                self.assertIn("current OMP MCP installer write contract", refused.stderr)
                self.assertNotIn("Available MCP options:", refused.stdout)
                self.assertFalse(optional_write.exists())
                self.assertEqual(package.read_bytes(), original)
                self.assertFalse((project / ".gitignore").exists())
                self.assertFalse((self.skills / "sbtd-task").exists())
                self.assertFalse((home / ".codex").exists())
                self.assertFalse((home / ".omp").exists())

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_refuses_old_contract_before_writes(self):
        self.omp_menu_refuses_old_contract_before_writes(powershell=False)

    def test_powershell_omp_menu_refuses_old_contract_before_writes(self):
        self.omp_menu_refuses_old_contract_before_writes(powershell=True)

    def omp_refuses_unbound_created_parent(self, *, powershell):
        run, home, env = self.wrapper(powershell=powershell)
        root = home / ".omp"
        agent = root / "agent"
        retained = root / "retained-agent"
        observation = self.fixture.root / "parent-observation"
        source = self.configured_source(f"""
            agent = Path({str(agent)!r})
            retained = Path({str(retained)!r})
            observation = Path({str(observation)!r})
            collision = os.environ["SBTD_FIXTURE_PARENT_EVENT"] == "collision"

            def occupy():
                agent.mkdir()
                info = agent.stat()
                observation.write_text(f"{{info.st_dev}}:{{info.st_ino}}", encoding="ascii")

            if os.name == "nt":
                _create = _create_windows_parent
                def _create_windows_parent(parent, name, stack):
                    if name == "agent" and collision:
                        occupy()
                    handles = _create(parent, name, stack)
                    if name == "agent":
                        try:
                            agent.rename(retained)
                        except OSError as error:
                            if error.winerror not in {{5, 32}}:
                                raise
                            observation.write_text("rename refused", encoding="ascii")
                        else:
                            raise AssertionError("new Windows parent did not deny delete sharing")
                    return handles
            else:
                _rename = _rename_posix_parent
                def _rename_posix_parent(stage, parent, name):
                    if name == "agent" and collision:
                        occupy()
                    _rename(stage, parent, name)
                    if name == "agent":
                        agent.rename(retained)
                        occupy()
        """, script_name="sbtd_installer_omp.py")

        for event in ("collision", "after-create"):
            with self.subTest(event=event):
                env["SBTD_FIXTURE_PARENT_EVENT"] = event
                completed = run("oh-my-pi", source, user_input=OMP_MENU_INPUT)
                if os.name == "nt" and event == "after-create":
                    self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
                    self.assertEqual(observation.read_text(encoding="ascii"), "rename refused")
                    config = json.loads((agent / "mcp.json").read_text(encoding="utf-8-sig"))
                    self.assertEqual(config["mcpServers"]["fixture-menu"]["command"], "fixture-command")
                    template = installer_flow.SOURCE_ROOT / "templates/agents/AGENTS.global.md"
                    self.assertEqual((agent / "AGENTS.md").read_bytes(), template.read_bytes())
                    self.assertFalse(retained.exists())
                    continue
                self.assertNotEqual(completed.returncode, 0, completed.stdout)
                self.assertIn("configuration changed after preflight", completed.stderr)
                info = agent.stat()
                self.assertEqual(observation.read_text(encoding="ascii"), f"{info.st_dev}:{info.st_ino}")
                self.assertEqual(list(agent.iterdir()), [])
                if event == "after-create":
                    self.assertEqual(list(retained.iterdir()), [])
                    retained.rmdir()
                self.assertEqual(list(root.iterdir()), [agent])
                agent.rmdir()
                root.rmdir()
                observation.unlink()

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_refuses_unbound_created_parent(self):
        self.omp_refuses_unbound_created_parent(powershell=False)

    def test_powershell_omp_refuses_unbound_created_parent(self):
        self.omp_refuses_unbound_created_parent(powershell=True)

    def omp_destination_drift(self, *, powershell):
        run, home, _ = self.wrapper(powershell=powershell)
        config = home / ".omp/agent/mcp.json"
        config.parent.mkdir(parents=True)
        original = b'{"mcpServers":{"operator":{"command":"keep"}}}\n'
        config.write_bytes(original)
        source = self.configured_source("""
            _preflight = installer_mcp_preflight
            def installer_mcp_preflight(target, argv, **options):
                result = _preflight(target, argv, **options)
                if result == 0:
                    config = Path(target)
                    original = config.read_bytes() if config.is_file() else None
                    config.parent.rename(config.parent.with_name("previous-agent"))
                    config.parent.mkdir()
                    if original is not None:
                        config.write_bytes(original)
                return result
        """)

        for exists in (True, False):
            with self.subTest(existing_config=exists):
                if not exists:
                    config.unlink()
                completed = run("oh-my-pi", source, user_input="1\n")
                self.assertNotEqual(completed.returncode, 0, completed.stdout)
                self.assertIn("configuration changed after preflight", completed.stderr)
                previous = config.parent.with_name("previous-agent")
                if exists:
                    self.assertEqual(config.read_bytes(), original)
                    self.assertEqual((previous / config.name).read_bytes(), original)
                    previous.rename(previous.with_name("first-agent"))
                else:
                    self.assertFalse(config.exists())
                    self.assertFalse((previous / config.name).exists())

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_refuses_replaced_destination_with_same_state(self):
        self.omp_destination_drift(powershell=False)

    def test_powershell_omp_menu_refuses_replaced_destination_with_same_state(self):
        self.omp_destination_drift(powershell=True)

    def omp_config_redirect(self, *, powershell):
        run, home, env = self.wrapper(powershell=powershell)
        # Keep setup's rules target separate from the menu's legacy path.
        env["PI_CONFIG_DIR"] = "separate-rules"
        alias = home / ".omp/agent"
        config = self.fixture.root / "redirect-destination/agent/mcp.json"
        config.parent.mkdir(parents=True)
        alias.parent.mkdir()
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(alias), str(config.parent)],
                env=env, check=True, capture_output=True, timeout=10,
            )
        else:
            alias.mkdir()
            alias = alias / config.name
            alias.symlink_to(config)
        return run, alias, config

    def omp_menu_preserves_bound_redirect(self, *, powershell):
        run, alias, config = self.omp_config_redirect(powershell=powershell)
        original = {"mcpServers": {"operator": {"command": "keep"}}, "operatorSetting": True}
        config.write_text(json.dumps(original), encoding="utf-8")
        bound = alias.readlink()

        completed = run("oh-my-pi", user_input=OMP_MENU_INPUT)

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        merged = json.loads(config.read_text(encoding="utf-8-sig"))
        self.assertEqual(merged["mcpServers"]["fixture-menu"]["command"], "fixture-command")
        self.assertEqual(merged["mcpServers"]["operator"], original["mcpServers"]["operator"])
        self.assertEqual(merged["operatorSetting"], original["operatorSetting"])
        self.assertEqual(alias.readlink(), bound)

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_preserves_bound_redirect(self):
        self.omp_menu_preserves_bound_redirect(powershell=False)

    def test_powershell_omp_menu_preserves_bound_redirect(self):
        self.omp_menu_preserves_bound_redirect(powershell=True)

    def omp_menu_refuses_dangling_redirect(self, *, powershell):
        run, alias, config = self.omp_config_redirect(powershell=powershell)
        bound = alias.readlink()
        config.parent.rmdir()
        config.parent.parent.rmdir()

        refused = run("oh-my-pi", user_input=OMP_MENU_INPUT)

        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("The MCP destination cannot be resolved safely.", refused.stderr)
        self.assertNotIn("Available MCP options:", refused.stdout)
        self.assertEqual(alias.readlink(), bound)
        self.assertFalse(config.parent.parent.exists())
        self.assertFalse((self.skills / "sbtd-task").exists())

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_refuses_dangling_redirect(self):
        self.omp_menu_refuses_dangling_redirect(powershell=False)

    def test_powershell_omp_menu_refuses_dangling_redirect(self):
        self.omp_menu_refuses_dangling_redirect(powershell=True)

    def omp_menu_rechecks_redirect_at_publication(self, *, powershell):
        run, alias, config = self.omp_config_redirect(powershell=powershell)
        original = b'{"mcpServers":{"operator":{"command":"keep"}}}\n'
        config.write_bytes(original)
        bound = alias.readlink()
        source = self.configured_source("""
            def detach_after_render(render, *args, **kwargs):
                payload = render(*args, **kwargs)
                target = Path(sys.argv[1])
                alias = target.parent if os.name == "nt" else target
                alias.rename(alias.with_name("detached-" + alias.name))
                return payload

            _render = partial(detach_after_render, _render)
            _powershell_payload = partial(detach_after_render, _powershell_payload)
        """, script_name="sbtd_installer_omp.py")

        refused = run("oh-my-pi", source, user_input=OMP_MENU_INPUT)

        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("configuration changed after preflight", refused.stderr)
        self.assertFalse(alias.exists())
        self.assertEqual(alias.with_name("detached-" + alias.name).readlink(), bound)
        self.assertEqual(config.read_bytes(), original)

    def omp_menu_preserves_in_place_save_during_render(self, *, powershell):
        run, home, _ = self.wrapper(powershell=powershell)
        config = home / ".omp/agent/mcp.json"
        config.parent.mkdir(parents=True)
        before = b'{"editor":"old","mcpServers":{"operator":{"command":"keep"}}}\n'
        saved = before.replace(b'"old"', b'"new"')
        config.write_bytes(before)
        identity = config.stat()
        source = self.configured_source(f"""
            def render_during_save(render, *args, **kwargs):
                payload = render(*args, **kwargs)
                Path(sys.argv[1]).write_bytes({saved!r})
                return payload

            _render = partial(render_during_save, _render)
            _powershell_payload = partial(render_during_save, _powershell_payload)
        """, script_name="sbtd_installer_omp.py")
        refused = run("oh-my-pi", source, user_input="1\n")
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("configuration changed after preflight", refused.stderr)
        self.assertTrue(os.path.samestat(identity, config.stat()))
        self.assertEqual(config.read_bytes(), saved)

        completed = run("oh-my-pi", user_input="1\n")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        merged = json.loads(config.read_bytes())
        self.assertEqual(merged["editor"], "new")
        self.assertEqual(merged["mcpServers"]["operator"], {"command": "keep"})
        self.assertEqual(merged["mcpServers"]["chrome-devtools"]["command"], "npx")

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_preserves_in_place_save_during_render(self):
        self.omp_menu_preserves_in_place_save_during_render(powershell=False)

    def test_powershell_omp_menu_preserves_in_place_save_during_render(self):
        self.omp_menu_preserves_in_place_save_during_render(powershell=True)

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_rechecks_redirect_at_publication(self):
        self.omp_menu_rechecks_redirect_at_publication(powershell=False)

    def test_powershell_omp_menu_rechecks_redirect_at_publication(self):
        self.omp_menu_rechecks_redirect_at_publication(powershell=True)

    def preflight_import_paths(self, *, powershell):
        run, home, env = self.wrapper(powershell=powershell)
        environment = self.fixture.root / "python"
        venv.EnvBuilder(system_site_packages=True).create(environment)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        env["REAL_PYTHON"] = str(python)
        user_site = Path(subprocess.check_output(
            [python, "-ISB", "-X", "utf8", "-c", "import site; print(site.getusersitepackages())"],
            cwd=self.fixture.project_root, env=env, encoding="utf-8", timeout=10,
        ).strip())
        self.assertTrue(user_site.resolve().is_relative_to(home), user_site)
        dist = user_site / "sbtd_preflight_fixture-1.0.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text("Name: sbtd-preflight-fixture\nVersion: 1.0\n", encoding="utf-8")
        alternate = self.fixture.root / "other-imports"
        alternate.mkdir()
        env.update(
            PYTHONPATH=os.pathsep.join((str(alternate), str(self.fixture.project_root), "")),
            PYTHONUSERBASE=str(alternate),
            SBTD_FORBIDDEN_IMPORT_DIR=str(alternate),
            SBTD_FIXTURE_USER_SITE=str(user_site),
        )
        source = self.fixture.copy_onboard_source()
        (source / "scripts/onboard.py").write_text(dedent("""\
            import argparse
            import importlib.metadata
            import os
            import sys
            import sysconfig
            from pathlib import Path

            INSTALLER_WRITE_CONTRACT = 3

            def installer_setup_preflight(action, argv):
                paths = {Path(entry).resolve() for entry in sys.path}
                stdlib = Path(sysconfig.get_path("stdlib")).resolve()
                if {Path.cwd().resolve(), Path(os.environ["SBTD_FORBIDDEN_IMPORT_DIR"]).resolve()} & paths:
                    raise SystemExit("Fixture import paths survived preflight isolation.")
                origin = Path(sys.modules["runpy"].__file__).resolve()
                if not origin.is_relative_to(stdlib) or Path(__file__).resolve().parent not in paths:
                    raise SystemExit("Preflight did not use the interpreter and selected package.")
                user_site = Path(os.environ["SBTD_FIXTURE_USER_SITE"])
                if importlib.metadata.version("sbtd-preflight-fixture") != "1.0" or user_site.resolve() not in paths:
                    raise SystemExit("Preflight lost the interpreter's default user install.")
                if action != "init-projects" or "--projects-root" not in argv:
                    raise SystemExit("Fixture expected explicit project-only preflight.")
                return 0

            if __name__ == "__main__":
                parser = argparse.ArgumentParser()
                parser.add_argument("mode", choices=("check-projects", "init-projects"))
                parser.add_argument("--platform")
                parser.add_argument("--projects-root", type=Path, required=True)
                parser.add_argument("--skip-project-agents", action="store_true")
                parser.add_argument("--global-skills-dir")
                parser.add_argument("--yes", action="store_true")
                parser.add_argument("--json", action="store_true")
                args = parser.parse_args()
                if args.mode == "init-projects" and args.yes:
                    (args.projects_root / "installed.txt").write_text("confirmed", encoding="utf-8")
                else:
                    print('{"projects": []}')
            """), encoding="utf-8")
        for safe_path in (False, True) if sys.version_info >= (3, 11) else (False,):
            with self.subTest(safe_path=safe_path):
                launcher = self.fixture.bin_dir / ("python" if powershell else "python3")
                flags = "-BP" if safe_path else "-B"
                self.fixture.write_executable(launcher, f'#!/bin/sh\nexec "$REAL_PYTHON" {flags} "$@"\n')
                installed = self.fixture.project_root / "installed.txt"
                installed.unlink(missing_ok=True)
                completed = run("codex", source, projects_only=True)
                self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
                self.assertEqual(installed.read_text(encoding="utf-8"), "confirmed")
                self.assertFalse((home / ".codex").exists())

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_preflight_excludes_project_import_paths(self):
        self.preflight_import_paths(powershell=False)

    def test_powershell_preflight_excludes_project_import_paths(self):
        self.preflight_import_paths(powershell=True)

    def omp_first_run_rules(self, *, powershell):
        run, home, env = self.wrapper(powershell=powershell)
        root = home / ".omp"
        rules = root / "agent/AGENTS.md"
        declined = run("oh-my-pi", user_input="\n")
        self.assertEqual(declined.returncode, 0, declined.stderr or declined.stdout)
        self.assertFalse(root.exists())
        self.assertIn(str(rules), declined.stdout.split("Available MCP options:", 1)[0])

        env["PYTHONIOENCODING"] = "ascii"
        env["PYTHONUTF8"] = "0"
        completed = run("oh-my-pi", user_input="1,2\n")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        template = installer_flow.SOURCE_ROOT / "templates/agents/AGENTS.global.md"
        self.assertEqual(rules.read_bytes(), template.read_bytes())
        config = json.loads(rules.with_name("mcp.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(set(config["mcpServers"]), {"chrome-devtools", "playwright"})
        self.assertFalse(list(rules.parent.glob("AGENTS.md.*")))

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_creates_first_run_rules(self):
        self.omp_first_run_rules(powershell=False)

    def test_powershell_omp_menu_creates_first_run_rules(self):
        self.omp_first_run_rules(powershell=True)

    @unittest.skipUnless(os.name == "posix", "POSIX dotfiles link")
    def test_omp_first_run_with_linked_codex_rules_preserves_referent(self):
        run, home, _ = self.wrapper(powershell=False)
        backing = home / "dotfiles-rules.md"
        original = b"Operator dotfiles.\n"
        backing.write_bytes(original)
        rules = home / ".codex/AGENTS.md"
        rules.parent.mkdir(exist_ok=True)
        rules.symlink_to(backing)
        completed = run("oh-my-pi", user_input="1,2\n")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertEqual(backing.read_bytes(), original)
        installed = home / ".omp/agent"
        self.assertEqual((installed / "AGENTS.md").read_bytes(), (installer_flow.SOURCE_ROOT / "templates/agents/AGENTS.global.md").read_bytes())
        self.assertEqual(set(json.loads((installed / "mcp.json").read_bytes())["mcpServers"]), {"chrome-devtools", "playwright"})

    @unittest.skipUnless(os.name == "posix", "POSIX installer and directory link")
    def test_first_run_codex_parent_link_uses_bound_omp_setup(self):
        run, home, _ = self.wrapper(powershell=False)
        codex = home / ".codex"
        codex.symlink_to(home / ".omp/codex", target_is_directory=True)
        completed = run("oh-my-pi", user_input="1\n")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        template = installer_flow.SOURCE_ROOT / "templates/agents/AGENTS.global.md"
        self.assertEqual((codex / "AGENTS.md").read_bytes(), template.read_bytes())
        self.assertEqual((home / ".omp/agent/AGENTS.md").read_bytes(), template.read_bytes())
        self.assertTrue(codex.is_symlink())

    @unittest.skipUnless(os.name == "posix", "POSIX installer and file link")
    def test_first_run_refuses_project_ignore_link_into_absent_omp_root(self):
        from unittest.mock import patch

        run, home, env = self.wrapper(powershell=False)
        ignore = self.fixture.project_root / ".gitignore"
        root = home / ".omp"
        for suffix in ("agent/mcp.json", "other/ignore"):
            with self.subTest(target=suffix):
                ignore.symlink_to(root / suffix)
                with (
                    patch.object(sys, "path", [str(installer_flow.SOURCE_ROOT / "scripts"), *sys.path]),
                    patch.dict(os.environ, env, clear=True),
                ):
                    from onboard import installer_mcp_scope_preflight

                    status = installer_mcp_scope_preflight(str(root / "agent/mcp.json"), [
                        "--action", "init", "--platform", "oh-my-pi", "--projects-root", str(ignore.parent),
                        "--global-skills-dir", str(self.skills),
                    ])
                self.assertEqual(status, 2)
                result = run("oh-my-pi", rootless=False, user_input="1\n")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse(root.exists())
                self.assertFalse((self.skills / "sbtd-task").exists())
                self.assertFalse((home / ".codex/AGENTS.md").exists())
                self.assertEqual(ignore.readlink(), root / suffix)
                ignore.unlink()

    @unittest.skipUnless(os.name == "posix", "case-insensitive POSIX path alias")
    def test_omp_first_run_binds_skills_under_case_alias_of_home(self):
        run, home, _ = self.wrapper(powershell=False)
        alias = home.with_name(home.name.swapcase())
        if not alias.exists() or not alias.samefile(home) or str(alias) == str(home):
            self.skipTest("requires a case-insensitive fixture volume")
        selected = alias / ".omp/skills"
        result = run("oh-my-pi", global_skills_dir=selected, user_input="1,2\nn\n")
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertTrue((home / ".omp/skills/sbtd-task/SKILL.md").is_file())
        self.assertEqual(set(json.loads((home / ".omp/agent/mcp.json").read_bytes())["mcpServers"]), {"chrome-devtools", "playwright"})

    def omp_first_run_optional_skills_after_mcp(self, *, powershell, change_root):
        run, home, _ = self.wrapper(powershell=powershell)
        root = home / ".omp/skills"
        moved = root.with_name("previous-skills")
        upstream = self.fixture.root / "offline-caveman"
        payload = b"---\nname: caveman\n---\nFixture release.\n"
        core = upstream / "skills/caveman/SKILL.md"
        core.parent.mkdir(parents=True)
        core.write_bytes(payload)
        source = self.configured_source(f"""
            upstream = Path({str(upstream)!r})
            CAVEMAN_CORE_SKILL_SHA256 = hashlib.sha256({payload!r}).hexdigest()
            CAVEMAN_KNOWN_CORE_SKILL_SHA256 = {{CAVEMAN_PINNED_REF: CAVEMAN_CORE_SKILL_SHA256}}
            CAVEMAN_KNOWN_FAMILY_SHA256 = {{CAVEMAN_PINNED_REF: {{"caveman": external_tree_sha256(upstream / "skills/caveman")}}}}

            def clone_repo_at_revision(repo, revision, destination):
                assert (repo, revision) == (CAVEMAN_SOURCE_REPO, CAVEMAN_PINNED_REVISION)
                shutil.copytree(upstream, destination)
                return True, ""

            preflight = installer_mcp_preflight
            def installer_mcp_preflight(menu_target, argv, *, server_name, **options):
                result = preflight(menu_target, argv, server_name=server_name, **options)
                if result == 0 and server_name == "playwright" and {change_root!r}:
                    root = Path({str(root)!r})
                    root.rename(Path({str(moved)!r}))
                    root.mkdir()
                    (root / "operator.txt").write_bytes(b"keep")
                return result
        """)
        result = run("oh-my-pi", source, global_skills_dir=root, user_input="1,2\n")
        diagnostics = result.stdout + result.stderr
        config = home / ".omp/agent/mcp.json"
        self.assertEqual(set(json.loads(config.read_bytes())["mcpServers"]), {"chrome-devtools", "playwright"})
        if change_root:
            self.assertNotEqual(result.returncode, 0, diagnostics)
            self.assertIn("the approved first-run OMP destination changed", diagnostics)
            self.assertEqual([(p.name, p.read_bytes()) for p in root.iterdir()], [("operator.txt", b"keep")])
            self.assertFalse((moved / "caveman").exists())
        else:
            self.assertEqual(result.returncode, 0, diagnostics)
            self.assertEqual((root / "caveman/SKILL.md").read_bytes(), payload)

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_optional_caveman_after_mcp_uses_setup_binding(self):
        self.omp_first_run_optional_skills_after_mcp(powershell=False, change_root=False)

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_optional_caveman_after_mcp_refuses_changed_skills_root(self):
        self.omp_first_run_optional_skills_after_mcp(powershell=False, change_root=True)

    def test_powershell_optional_caveman_after_mcp_uses_setup_binding(self):
        self.omp_first_run_optional_skills_after_mcp(powershell=True, change_root=False)

    def test_powershell_optional_caveman_after_mcp_refuses_changed_skills_root(self):
        self.omp_first_run_optional_skills_after_mcp(powershell=True, change_root=True)

    def omp_setup_creates_root(self, *, powershell, skills):
        run, home, _ = self.wrapper(powershell=powershell)
        root = home / ".omp"
        rules = root / "agent/AGENTS.md"
        if skills:
            selected = root / "agent/selected-skills"
            # Confirm setup and MCP; decline the optional network install.
            completed = run(
                "oh-my-pi", action="reset", global_skills_dir=selected,
                yes=False, user_input="n\n\ny\ny\n1,2\nn\n",
            )
            self.assertTrue((selected / "sbtd-task/SKILL.md").is_file(), completed.stdout)
            self.assertTrue((selected / "diagnosing-bugs/SKILL.md").is_file(), completed.stdout)
        else:
            selected = root / "custom/AGENTS.md"
            completed = run("oh-my-pi", global_agents_path=selected, user_input="1,2\n")
            self.assertTrue(selected.is_file(), completed.stdout)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        template = installer_flow.SOURCE_ROOT / "templates/agents/AGENTS.global.md"
        if not skills:
            self.assertEqual(selected.read_bytes(), template.read_bytes())
        self.assertEqual(rules.read_bytes(), template.read_bytes())
        config = json.loads(rules.with_name("mcp.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(set(config["mcpServers"]), {"chrome-devtools", "playwright"})
        self.assertFalse(list(rules.parent.glob("AGENTS.md.*")))
        for parent in (home, root, rules.parent, selected if skills else selected.parent):
            self.assertFalse(list(parent.glob(".sbtd-omp-setup-*")), completed.stderr)

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_mirror_when_setup_creates_root_for_global_agents(self):
        self.omp_setup_creates_root(powershell=False, skills=False)

    def test_powershell_omp_mirror_when_setup_creates_root_for_global_agents(self):
        self.omp_setup_creates_root(powershell=True, skills=False)

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_mirror_when_setup_creates_root_for_skills(self):
        self.omp_setup_creates_root(powershell=False, skills=True)

    def test_powershell_omp_mirror_when_setup_creates_root_for_skills(self):
        self.omp_setup_creates_root(powershell=True, skills=True)

    def omp_setup_holds_parent_during_staging(self, *, powershell, phase):
        run, home, _ = self.wrapper(powershell=powershell)
        agent = home / ".omp/agent"
        skills = agent / "selected-skills"
        detached = agent.with_name("detached-agent")
        target = {"external": skills, "bundled": skills / "sbtd-task", "rules": agent / "setup-AGENTS.md"}[phase]
        event = self.fixture.root / "setup-staging-event"
        source = self.configured_source(f"""
            agent = Path({str(agent)!r})
            detached = Path({str(detached)!r})
            target = Path({str(target)!r})
            event = Path({str(event)!r})
            phase = {phase!r}

            def concurrent_operator_write():
                try:
                    agent.rename(detached)
                except OSError as error:
                    if os.name != "nt" or error.winerror not in {{5, 32}}:
                        raise
                    event.write_text("rename refused", encoding="ascii")
                else:
                    if os.name == "nt":
                        raise AssertionError("the Windows first-run parent was movable during setup")
                    agent.mkdir()
                    event.write_text("parent detached", encoding="ascii")
                if phase == "rules":
                    target.write_bytes(b"Operator rules.")
                else:
                    target.mkdir(parents=True)
                    (target / "operator.txt").write_bytes(b"Operator data.")

            _stage = stage_external_skills
            def stage_external_skills(selected, resolved, directory, **kwargs):
                if phase == "external" and directory.name == target.name:
                    concurrent_operator_write()
                return _stage(selected, resolved, directory, **kwargs)

            _copy = copy_operation
            def copy_operation(operation, **kwargs):
                if phase == "external" or operation.target != target:
                    return _copy(operation, **kwargs)
                name = "copy2" if phase == "rules" else "copytree"
                original = getattr(shutil, name)
                def at_staging(*args, **options):
                    setattr(shutil, name, original)
                    concurrent_operator_write()
                    return original(*args, **options)
                setattr(shutil, name, at_staging)
                try:
                    return _copy(operation, **kwargs)
                finally:
                    setattr(shutil, name, original)
        """)
        selection = {"global_agents_path": target} if phase == "rules" else {"global_skills_dir": skills}
        refused = run("oh-my-pi", source, user_input="1\n", **selection)
        diagnostics = refused.stdout + refused.stderr
        self.assertNotEqual(refused.returncode, 0, diagnostics)
        self.assertTrue(event.is_file(), diagnostics)
        self.assertEqual(event.read_text(encoding="ascii"), "rename refused" if os.name == "nt" else "parent detached")
        self.assertIn("the approved first-run OMP destination changed", diagnostics)
        self.assertNotIn("Available MCP options:", refused.stdout)
        self.assertFalse((agent / "mcp.json").exists())
        self.assertFalse((agent / "AGENTS.md").exists())
        if phase == "rules":
            self.assertEqual(target.read_bytes(), b"Operator rules.")
            self.assertFalse(list(agent.glob("setup-AGENTS.md.*")))
        else:
            self.assertEqual([(entry.name, entry.read_bytes()) for entry in target.iterdir()],
                             [("operator.txt", b"Operator data.")])
        if os.name == "nt":
            self.assertFalse(detached.exists())
        else:
            self.assertFalse((detached / target.relative_to(agent)).exists())
            self.assertFalse(list(detached.glob(".sbtd-*")))

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_external_staging_keeps_parent_binding(self):
        self.omp_setup_holds_parent_during_staging(powershell=False, phase="external")

    def test_powershell_omp_external_staging_keeps_parent_binding(self):
        self.omp_setup_holds_parent_during_staging(powershell=True, phase="external")

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_bundled_staging_keeps_parent_binding(self):
        self.omp_setup_holds_parent_during_staging(powershell=False, phase="bundled")

    def test_powershell_omp_bundled_staging_keeps_parent_binding(self):
        self.omp_setup_holds_parent_during_staging(powershell=True, phase="bundled")

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_rules_staging_keeps_parent_binding(self):
        self.omp_setup_holds_parent_during_staging(powershell=False, phase="rules")

    def test_powershell_omp_rules_staging_keeps_parent_binding(self):
        self.omp_setup_holds_parent_during_staging(powershell=True, phase="rules")

    def omp_declines_mcp_after_setup_creates_root(self, *, powershell):
        run, home, _ = self.wrapper(powershell=powershell)
        root = home / ".omp"
        selected = root / "agent/setup-AGENTS.md"
        completed = run("oh-my-pi", global_agents_path=selected, yes=False, user_input="n\n\ny\nn\n")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        template = installer_flow.SOURCE_ROOT / "templates/agents/AGENTS.global.md"
        self.assertEqual(selected.read_bytes(), template.read_bytes())
        self.assertFalse(selected.with_name("AGENTS.md").exists())
        self.assertFalse(selected.with_name("mcp.json").exists())

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_setup_created_root_still_requires_mcp_consent(self):
        self.omp_declines_mcp_after_setup_creates_root(powershell=False)

    def test_powershell_omp_setup_created_root_still_requires_mcp_consent(self):
        self.omp_declines_mcp_after_setup_creates_root(powershell=True)

    def omp_refuses_unproved_setup_path(self, *, powershell):
        run, home, _ = self.wrapper(powershell=powershell)
        selected = home / ".omp/custom/AGENTS.md"
        agent = selected.parent.with_name("agent")
        source = self.configured_source("""
            _preflight = installer_mcp_preflight
            def installer_mcp_preflight(target, argv, **options):
                agent = Path(target).parent
                agent.mkdir()
                return _preflight(target, argv, **options)
        """)
        completed = run("oh-my-pi", source, global_agents_path=selected, user_input="1\n")
        self.assertTrue(selected.is_file(), completed.stdout)
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("the approved first-run OMP destination changed", completed.stderr)
        self.assertFalse((agent / "mcp.json").exists())
        self.assertFalse((agent / "AGENTS.md").exists())

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_mirror_refuses_unproved_agent_after_setup(self):
        self.omp_refuses_unproved_setup_path(powershell=False)

    def test_powershell_omp_mirror_refuses_unproved_agent_after_setup(self):
        self.omp_refuses_unproved_setup_path(powershell=True)

    def omp_setup_mirror_preserves_existing_rules(self, *, powershell):
        run, home, _ = self.wrapper(powershell=powershell)
        selected = home / ".omp/agent/setup-AGENTS.md"
        source = self.configured_source("""
            _preflight = installer_mcp_preflight
            def installer_mcp_preflight(target, argv, **options):
                Path(target).with_name("AGENTS.md").write_bytes(b"Operator rules.")
                return _preflight(target, argv, **options)
        """)
        completed = run("oh-my-pi", source, global_agents_path=selected, user_input="1\n")
        self.assertTrue(selected.is_file(), completed.stdout)
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("the approved first-run OMP destination changed", completed.stderr)
        self.assertEqual(selected.with_name("AGENTS.md").read_bytes(), b"Operator rules.")
        self.assertFalse(selected.with_name("mcp.json").exists())

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_mirror_preserves_rules_added_after_setup(self):
        self.omp_setup_mirror_preserves_existing_rules(powershell=False)

    def test_powershell_omp_mirror_preserves_rules_added_after_setup(self):
        self.omp_setup_mirror_preserves_existing_rules(powershell=True)

    def omp_first_run_rules_preserve_operator(self, *, powershell):
        run, home, _ = self.wrapper(powershell=powershell)
        config = home / ".omp/agent/mcp.json"
        rules = config.with_name("AGENTS.md")
        source = self.configured_source("""
            _preflight = installer_mcp_preflight
            def installer_mcp_preflight(target, argv, **options):
                path = Path(target)
                existing = path.parent.is_dir()
                status = _preflight(target, argv, **options)
                if status == 0:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.with_name("AGENTS.md").write_bytes(
                        b"Operator rules after setup." if existing else b"Operator rules in a newly created root."
                    )
                return status
        """)
        refused = run("oh-my-pi", source, user_input="1\n")
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("configuration changed after preflight", refused.stderr)
        self.assertFalse(config.exists())
        self.assertEqual(rules.read_bytes(), b"Operator rules in a newly created root.")

        completed = run("oh-my-pi", source, user_input="1\n")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertEqual(rules.read_bytes(), b"Operator rules after setup.")
        self.assertEqual(
            [item.read_bytes() for item in rules.parent.glob("AGENTS.md.*")],
            [b"Operator rules in a newly created root."],
        )
        self.assertIn("chrome-devtools", json.loads(config.read_text(encoding="utf-8-sig"))["mcpServers"])

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_preserves_operator_rules(self):
        self.omp_first_run_rules_preserve_operator(powershell=False)

    def test_powershell_omp_menu_preserves_operator_rules(self):
        self.omp_first_run_rules_preserve_operator(powershell=True)

    def omp_first_run_rules_respect_active_root(self, *, powershell):
        run, home, env = self.wrapper(powershell=powershell)
        env["PI_CONFIG_DIR"] = "operator-omp"
        completed = run("oh-my-pi", user_input="1\n")
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        agent = home / ".omp/agent"
        self.assertIn("chrome-devtools", json.loads((agent / "mcp.json").read_text(encoding="utf-8-sig"))["mcpServers"])
        self.assertFalse((agent / "AGENTS.md").exists())
        self.assertFalse((home / "operator-omp").exists())

    @unittest.skipUnless(os.name == "posix", "Bash wrapper fixture")
    def test_bash_omp_menu_respects_active_rules_root(self):
        self.omp_first_run_rules_respect_active_root(powershell=False)

    def test_powershell_omp_menu_respects_active_rules_root(self):
        self.omp_first_run_rules_respect_active_root(powershell=True)
