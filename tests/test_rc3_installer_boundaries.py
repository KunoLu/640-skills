"""Root installer regressions through the real Onboard source and scoped HOME."""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from textwrap import dedent

import test_install_sh_agent_cli_flow as installer_flow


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

        def run(platform, source=installer_flow.SOURCE_ROOT, **options):
            if powershell:
                if platform == "oh-my-pi":
                    return self.fixture.run_powershell_omp_menu(
                        runtime, env, self.skills, rootless=True, source_root=source, **options,
                    )
                return self.fixture.run_powershell_installer(
                    runtime, env, platform=platform, source_root=source, rootless=True,
                    cwd=self.fixture.project_root, global_skills_dir=self.skills, **options,
                )
            return self.fixture.run_installer(
                platform=platform, source_root=source, rootless=True,
                cwd=self.fixture.project_root, global_skills_dir=self.skills,
                no_mcp=platform != "oh-my-pi", **options,
            )

        return run, home

    def configured_source(self, code):
        source = self.fixture.copy_onboard_source()
        script = source / "scripts/onboard.py"
        original = script.read_text(encoding="utf-8")
        body, entrypoint = original.rsplit('\nif __name__ == "__main__":', 1)
        script.write_text(
            f'{body}\n{dedent(code)}\nif __name__ == "__main__":{entrypoint}', encoding="utf-8",
        )
        return source

    def linked_codex_init(self, *, powershell):
        run, home = self.wrapper(powershell=powershell)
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
        run, home = self.wrapper(powershell=powershell)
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

    def omp_destination_drift(self, *, powershell):
        run, home = self.wrapper(powershell=powershell)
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
