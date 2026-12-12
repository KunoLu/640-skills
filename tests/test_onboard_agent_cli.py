from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ONBOARD = ROOT / "sbtd-workflow-onboard" / "scripts" / "onboard.py"


class AgentCliCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="sbtd-agent-cli-test-")
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name).resolve()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = os.environ.copy()
        for name in ("OMP_PROFILE", "PI_PROFILE", "PI_CONFIG_DIR", "PI_CODING_AGENT_DIR", "AGENT_SKILLS_DIR"):
            self.env.pop(name, None)
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_HOME=str(self.home / ".codex"), PATH=str(self.bin_dir))

    def write_executable(self, name: str, body: str) -> Path:
        target = self.bin_dir / name
        target.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
        return target

    def run_onboard(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            (sys.executable, str(ONBOARD), *args),
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
        )

    def test_check_agent_cli_reports_supported_platform_mappings(self) -> None:
        expected = {
            "codex": ("codex", "@openai/codex"),
            "claude": ("claude", "@anthropic-ai/claude-code"),
            "kimi": ("kimi", "@moonshot-ai/kimi-code"),
            "omp": ("omp", "@oh-my-pi/pi-coding-agent"),
        }

        for platform_name, (command, npm_package) in expected.items():
            with self.subTest(platform=platform_name):
                self.write_executable(
                    command,
                    f"""
                    #!/bin/sh
                    echo "{command} 1.2.3"
                    """,
                )
                completed = self.run_onboard(
                    "check-agent-cli",
                    "--platform",
                    platform_name,
                    "--json",
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertTrue(payload["installed"])
                self.assertEqual(payload["command"], command)
                self.assertEqual(payload["npmPackage"], npm_package)
                self.assertEqual(
                    payload["installCommand"], f"npm install -g {npm_package}@latest"
                )
                (self.bin_dir / command).unlink()

    def test_check_prefers_bundled_playwright_mcp_when_available(self) -> None:
        self.write_executable(
            "npm",
            """
            #!/bin/sh
            echo "12.0.1"
            """,
        )

        completed = self.run_onboard("check", "--json")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        playwright_mcp = next(
            check
            for check in payload["manualChecks"]
            if check["name"] == "Playwright MCP"
        )
        self.assertIn(
            "bundled `npx playwright mcp` entrypoint",
            playwright_mcp["steps"][0],
        )
        self.assertIn(
            "compatible dedicated Playwright MCP server",
            playwright_mcp["steps"][0],
        )

    def test_local_rtk_probe_does_not_write_user_history_or_require_npm(self) -> None:
        external_history = self.root / "user-history.db"
        self.env["RTK_HISTORY_FILE"] = str(external_history)
        self.write_executable(
            "rtk",
            """
            #!/bin/sh
            if [ "$1" = "--version" ]; then echo "rtk 1.0.0"; exit 0; fi
            if [ "$1" = "gain" ]; then
              printf 'probe history\\n' > "${RTK_HISTORY_FILE:-$HOME/history.db}"
              echo "No tracked commands"
              exit 0
            fi
            exit 1
            """,
        )
        completed = self.run_onboard("check", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        rtk = next(tool for tool in payload["tools"] if tool["name"] == "rtk")
        self.assertTrue(rtk["installed"])
        self.assertEqual(rtk["verificationScope"], "isolated-probe")
        self.assertFalse(payload["runtime"]["npm"]["installed"])
        self.assertFalse(external_history.exists())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_retired_cli_commands_and_flags_are_rejected_before_any_write(self):
        for args in (
            ("install-graft", "--yes"),
            ("reset", "--yes", "--graft-hooks"),
            ("init", "--graft-retire-legacy"),
            ("plan", "--graft-legacy-bindings", "unused.json"),
            (
                "migration", "--phase", "plan", "--projects-root", str(self.root),
                "--backup-root", str(self.root / "unused-vault"), "--custodian", "fixture",
                "--graft-hooks",
            ),
        ):
            with self.subTest(args=args):
                completed = self.run_onboard(*args)
                self.assertEqual(completed.returncode, 2, completed.stderr)
                self.assertIn("usage:", completed.stderr)
                help_args = ("--help",) if args[0] == "install-graft" else (args[0], "--help")
                advertised = self.run_onboard(*help_args)
                self.assertEqual(advertised.returncode, 0, advertised.stderr)
                removed = next((arg for arg in args if arg.startswith("--graft-")), args[0])
                self.assertNotIn(removed, advertised.stdout)
                self.assertNotIn(str(self.root), completed.stderr)
                self.assertFalse((self.root / "unused-vault").exists())
                self.assertEqual(list(self.home.iterdir()), [])

    def test_plan_and_check_do_not_invoke_the_retired_cli(self):
        marker = self.root / "unexpected-probe"
        self.write_executable("graft", f'#!/bin/sh\n: > "{marker}"\nexit 99\n')
        for platform in ("codex", "omp"):
            # Scheme A: plan blocks unless the selected native root already exists.
            if platform == "codex":
                (self.home / ".codex").mkdir(exist_ok=True)
            else:
                (self.home / ".omp" / "agent").mkdir(parents=True, exist_ok=True)
            for action in ("plan", "check"):
                with self.subTest(platform=platform, action=action):
                    completed = self.run_onboard(action, "--platform", platform, "--json")
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                    payload = json.loads(completed.stdout)
                    self.assertNotIn("graftWiring", payload)
                    self.assertNotIn("graft", payload)
                    self.assertIn("graftRetirement", payload)
                    self.assertFalse(marker.exists())

    def test_install_agent_cli_requires_npm_when_command_is_missing(self) -> None:
        completed = self.run_onboard(
            "install-agent-cli",
            "--platform",
            "codex",
            "--yes",
            "--json",
        )

        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "npm-required")
        self.assertFalse(payload["runtime"]["npm"]["installed"])

    def test_install_agent_cli_uses_latest_global_npm_package_and_verifies_command(
        self,
    ) -> None:
        npm_log = self.root / "npm.log"
        self.env["FAKE_BIN_DIR"] = str(self.bin_dir)
        self.env["FAKE_NPM_LOG"] = str(npm_log)
        self.env["FAKE_AGENT_COMMAND"] = "kimi"
        self.write_executable(
            "node",
            """
            #!/bin/sh
            echo "v24.15.0"
            """,
        )
        self.write_executable(
            "npm",
            """
            #!/bin/sh
            if [ "$1" = "--version" ]; then
              echo "10.9.2"
              exit 0
            fi
            printf '%s\n' "$*" > "$FAKE_NPM_LOG"
            printf '#!/bin/sh\necho "%s 9.9.9"\n' "$FAKE_AGENT_COMMAND" > "$FAKE_BIN_DIR/$FAKE_AGENT_COMMAND"
            /bin/chmod +x "$FAKE_BIN_DIR/$FAKE_AGENT_COMMAND"
            """,
        )

        completed = self.run_onboard(
            "install-agent-cli",
            "--platform",
            "kimi",
            "--yes",
            "--json",
        )

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "installed")
        self.assertTrue(payload["after"]["installed"])
        self.assertEqual(
            npm_log.read_text(encoding="utf-8").strip(),
            "install -g @moonshot-ai/kimi-code@latest",
        )

    def test_install_agent_cli_skips_npm_when_target_command_already_passes(
        self,
    ) -> None:
        npm_log = self.root / "npm.log"
        self.env["FAKE_NPM_LOG"] = str(npm_log)
        self.write_executable(
            "codex",
            """
            #!/bin/sh
            echo "codex 1.2.3"
            """,
        )
        self.write_executable(
            "node",
            """
            #!/bin/sh
            echo "v24.15.0"
            """,
        )
        self.write_executable(
            "npm",
            """
            #!/bin/sh
            if [ "$1" = "--version" ]; then
              echo "10.9.2"
              exit 0
            fi
            printf '%s\n' "$*" > "$FAKE_NPM_LOG"
            """,
        )

        completed = self.run_onboard(
            "install-agent-cli",
            "--platform",
            "codex",
            "--yes",
            "--json",
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "already-installed")
        self.assertFalse(npm_log.exists())


if __name__ == "__main__":
    unittest.main()
