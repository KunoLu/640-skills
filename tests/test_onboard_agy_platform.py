"""Antigravity platform seams: native root, App-only, and non-npm CLI.

Traces 「已选根缺失」 and 「Antigravity App-only」. The public CLI JSON is the
seam. Isolated HOME only; never the operator's host directories.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ONBOARD = ROOT / "sbtd-workflow-onboard" / "scripts" / "onboard.py"
INSTALL_SH = ROOT / "install.sh"
INSTALL_PS1 = ROOT / "install.ps1"
TEMPLATE = ROOT / "sbtd-workflow-onboard" / "templates" / "agents" / "AGENTS.global.md"
CLEARED_ENV = (
    "CODEX_HOME",
    "AGENT_SKILLS_DIR",
    "CLAUDE_CONFIG_DIR",
    "KIMI_CODE_HOME",
    "PI_CONFIG_DIR",
    "PI_CODING_AGENT_DIR",
    "PI_CONFIG_FILES",
    "PI_PROFILE",
    "OMP_PROFILE",
    "XDG_CONFIG_HOME",
    "SBTD_HOME_REPO",
    "SBTD_HOME_REGISTRY",
    "CODEX_HOME_SOURCE",
    "ORCA_CODEX_HOME",
    "ORCA_WORKTREE_ID",
    "ORCA_WORKSPACE_ID",
    "ORCA_CLI_COMMAND",
    "ORCA_DEV_REPO_ROOT",
    "ORCA_TERMINAL_HANDLE",
    "ORCA_PI_STATUS_OWNED",
)
CONTRACT_TARGET_KEYS = {"platform", "path", "source", "state", "action"}


def snapshot(path: Path) -> list[tuple[str, str, int, bytes | None]]:
    """Directory entries without following links."""
    if not path.exists():
        return []
    rows = []
    for item in sorted(path.rglob("*")):
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode):
            kind, data = "link", None
        elif stat.S_ISDIR(info.st_mode):
            kind, data = "dir", None
        else:
            kind, data = "file", item.read_bytes()
        rows.append((item.relative_to(path).as_posix(), kind, info.st_nlink, data))
    return rows


class IsolatedOnboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="sbtd-agy-global-")
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name).resolve()
        self.home = self.root / "home"
        if os.name == "nt":
            sys.path.insert(0, str(ONBOARD.parent))
            try:
                from sbtd_migration_files import (
                    _windows_create_private_directory,
                    _windows_private_creation,
                )
            finally:
                sys.path.pop(0)
            with _windows_private_creation() as (attributes, _):
                _windows_create_private_directory(self.home, attributes)
        else:
            self.home.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        runtime = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"}
        self.env = {key: value for key, value in os.environ.items() if key.upper() in runtime}
        for name in CLEARED_ENV:
            self.env.pop(name, None)
        self.env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            PATH=os.pathsep.join((str(self.bin_dir), self.env.get("PATH", "/usr/bin:/bin"))),
            TMPDIR=str(self.root),
            TEMP=str(self.root),
            TMP=str(self.root),
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
        )

    def write_executable(self, name: str, body: str) -> Path:
        target = self.bin_dir / name
        target.write_text(body, encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
        return target

    def run_onboard(
        self, *args: str, timeout: int = 120, script: Path = ONBOARD,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            (sys.executable, "-B", str(script), *args),
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=timeout,
        )

    def global_agents(self, completed: subprocess.CompletedProcess[str]) -> tuple[dict, dict]:
        payload = json.loads(completed.stdout)
        agents = payload["globalAgents"]
        self.assertIsInstance(agents["blocked"], bool)
        self.assertIsInstance(agents["targets"], list)
        self.assertIsInstance(agents["warnings"], list)
        self.assertTrue(all(isinstance(item, str) for item in agents["warnings"]))
        for row in agents["targets"]:
            self.assertTrue(CONTRACT_TARGET_KEYS <= set(row))
            for key in CONTRACT_TARGET_KEYS:
                self.assertIsInstance(row[key], str)
                self.assertTrue(row[key])
        return agents, payload

    def target(self, agents: dict, platform: str) -> dict:
        matches = [row for row in agents["targets"] if row["platform"] == platform]
        self.assertEqual(len(matches), 1, agents["targets"])
        return matches[0]


class AgyPlatformTests(IsolatedOnboardTests):
    def fake_agy(self) -> None:
        if os.name == "nt":
            self.write_executable("agy.cmd", '@echo off\nif not "%1"=="--version" exit /b 1\necho agy 1.0.0\n')
        else:
            self.write_executable("agy", "#!/bin/sh\n[ \"$1\" = --version ] && echo agy 1.0.0\n")

    def test_plan_agy_missing_root_blocks_before_global_writes(self) -> None:
        """已选根缺失: plan agy reports the absent native root and writes nothing."""
        self.fake_agy()
        before = snapshot(self.home)
        completed = self.run_onboard("plan", "--action", "init", "--platform", "agy", "--json")
        self.assertEqual(completed.returncode, 2, completed.stderr or completed.stdout)
        agents, payload = self.global_agents(completed)
        root = self.home / ".gemini" / "config"
        row = self.target(agents, "antigravity")
        self.assertTrue(agents["blocked"])
        self.assertEqual(row["source"], "default")
        self.assertEqual(row["state"], "missing-root")
        self.assertEqual(row["action"], "blocked")
        self.assertEqual(row["path"], str(root / "AGENTS.md"))
        self.assertIn(str(root), row["reason"])
        self.assertIn("initialize", row["reason"].lower())
        self.assertEqual(snapshot(self.home), before)
        self.assertNotIn("globalAgentsReceipt", payload)

    @unittest.skipUnless(os.name == "nt", "native Windows inherited DACL")
    def test_windows_nonprivate_inherited_acl_is_unsafe_before_any_write(self) -> None:
        codex = self.home / ".codex"
        codex.mkdir()
        (self.home / ".gemini/config").mkdir(parents=True)
        icacls = Path(self.env["SYSTEMROOT"]) / "System32/icacls.exe"
        acl = subprocess.run(
            (str(icacls), str(codex), "/grant", "*S-1-1-0:(OI)(CI)R"),
            capture_output=True, check=False, timeout=20,
        )
        self.assertEqual(acl.returncode, 0, acl.stdout + acl.stderr)
        rules = codex / "AGENTS.md"
        rules.write_bytes(b"operator rules\n")
        for host, expected_code, action in (("codex", 2, "blocked"), ("agy", 0, "preserved")):
            with self.subTest(host=host):
                result = self.run_onboard("plan", "--platform", host, "--sync-detected-hosts", "--json")
                self.assertEqual(result.returncode, expected_code, result.stderr or result.stdout)
                agents, _ = self.global_agents(result)
                row = self.target(agents, "codex")
                self.assertEqual((row["state"], row["action"]), ("unsafe", action))
                self.assertIn("staging", row["reason"])
                self.assertEqual(rules.read_bytes(), b"operator rules\n")
                self.assertFalse((self.home / ".sbtd-global-agents").exists())

    def test_alias_yes_explicit_path_and_env_do_not_authorize_a_missing_root(self) -> None:
        explicit = self.root / "only" / "AGENTS.md"
        explicit.parent.mkdir()
        self.env["CODEX_HOME"] = str(self.root / "not-a-gemini-root")
        before = snapshot(self.home)
        for args in (
            ("plan", "--action", "init", "--platform", "antigravity", "--json"),
            ("init", "--yes", "--platform", "agy", "--json"),
            ("reset", "--yes", "--platform", "antigravity", "--json"),
            ("plan", "--action", "reset", "--platform", "agy", "--global-agents-path", str(explicit), "--json"),
        ):
            with self.subTest(args=args):
                completed = self.run_onboard(*args)
                self.assertEqual(completed.returncode, 2, completed.stderr or completed.stdout)
                agents, payload = self.global_agents(completed)
                self.assertTrue(agents["blocked"])
                self.assertEqual(self.target(agents, "antigravity")["state"], "missing-root")
                self.assertFalse(explicit.exists())
                self.assertNotIn("globalAgentsReceipt", payload)
        self.assertEqual(snapshot(self.home), before)

    def test_app_only_existing_root_is_eligible_without_agy_cli(self) -> None:
        config = self.home / ".gemini" / "config"
        config.mkdir(parents=True)
        self.env["PATH"] = str(self.bin_dir)
        completed = self.run_onboard("plan", "--action", "init", "--platform", "antigravity", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        agents, _payload = self.global_agents(completed)
        row = self.target(agents, "antigravity")
        self.assertFalse(agents["blocked"])
        self.assertEqual(row["path"], str(config / "AGENTS.md"))
        self.assertEqual(row["source"], "default")
        self.assertEqual(row["state"], "missing")
        self.assertEqual(row["action"], "write")
        checked = self.run_onboard("check-agent-cli", "--platform", "agy", "--json")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        report = json.loads(checked.stdout)
        self.assertEqual(report["platform"], "antigravity")
        self.assertFalse(report["installed"])
        self.assertIsNone(report["npmPackage"])
        self.assertIsNone(report["installCommand"])
        human = self.run_onboard("check-agent-cli", "--platform", "agy")
        self.assertNotIn("- install:", human.stdout)

        applied = self.run_onboard("init", "--platform", "agy", "--yes", "--json")
        self.assertEqual(applied.returncode, 0, applied.stderr or applied.stdout)
        self.assertEqual((config / "AGENTS.md").read_bytes(), TEMPLATE.read_bytes())
        for name in ("sbtd-workflow-onboard", "tdd", "home"):
            self.assertTrue((config / "skills" / name / "SKILL.md").is_file())
        self.assertFalse((self.home / ".agents").exists())
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((config / "mcp_config.json").exists())
        receipt = Path(json.loads(applied.stdout)["globalAgentsReceipt"])
        self.assertTrue(receipt.is_file())
        rolled = self.run_onboard("rollback-global-agents", "--receipt", str(receipt), "--yes", "--json")
        self.assertEqual(rolled.returncode, 0, rolled.stderr or rolled.stdout)
        self.assertFalse((config / "AGENTS.md").exists())
        self.assertTrue((config / "skills/home/SKILL.md").is_file())

    def test_apply_does_not_recreate_the_native_root_after_a_move(self) -> None:
        native = self.home / ".gemini" / "config"
        native.mkdir(parents=True)
        moved = native.with_name("moved")
        shim = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import onboard

config, moved, phase, *options = sys.argv[2:]

def move_root():
    try:
        Path(config).rename(moved)
    except OSError as error:
        if phase != "after-binding" or sys.platform != "win32" or error.winerror not in (5, 32):
            raise
        raise RuntimeError(f"native root rename refused by Windows (WinError {error.winerror})") from error

if phase == "before-binding":
    confirm = onboard.ensure_confirmed
    def confirm_then_move(*args, **kwargs):
        confirm(*args, **kwargs)
        move_root()
    onboard.ensure_confirmed = confirm_then_move
else:
    source = onboard.resolve_external_install_sources
    def resolve_then_move(*args, **kwargs):
        resolved = source(*args, **kwargs)
        move_root()
        return resolved
    onboard.resolve_external_install_sources = resolve_then_move
sys.argv[1:] = options
raise SystemExit(onboard.main())
"""
        changed = "the selected native configuration root changed; initialize or preview again"
        for phase in ("before-binding", "after-binding"):
            with self.subTest(phase=phase):
                original = native.stat()
                completed = subprocess.run(
                    (sys.executable, "-B", "-c", shim, str(ONBOARD.parent), str(native), str(moved), phase,
                     "init", "--platform", "agy", "--yes", "--json"),
                    env=self.env, check=False, capture_output=True, text=True, timeout=120,
                )
                diagnostics = completed.stderr + completed.stdout
                self.assertEqual(completed.returncode, 2 if phase == "before-binding" else 4, diagnostics)
                _, payload = self.global_agents(completed)
                self.assertNotIn("globalAgentsReceipt", payload)
                result = payload["requiredExternalInstall"]
                if phase == "before-binding":
                    self.assertIn(f"Global rules preflight: {changed}", completed.stderr)
                    self.assertIsNone(result)
                else:
                    self.assertEqual(result["transaction"]["status"], "aborted-before-commit", diagnostics)
                    self.assertTrue(result["results"], diagnostics)
                    for row in result["results"]:
                        self.assertEqual((row["status"], row["phase"]), ("failed", "prepare"), diagnostics)
                        if os.name == "nt":
                            self.assertRegex(row["error"], r"^native root rename refused by Windows \(WinError (?:5|32)\)$")
                        else:
                            self.assertEqual(row["error"], changed)
                if os.name == "nt" and phase == "after-binding":
                    self.assertFalse(moved.exists())
                    live = native
                else:
                    self.assertFalse(native.exists())
                    live = moved
                self.assertTrue(os.path.samestat(live.stat(), original))
                self.assertEqual(list(live.iterdir()), [])
                if phase == "before-binding":
                    moved.rename(native)

    def test_agy_skills_land_only_in_the_native_config_dir(self) -> None:
        config = self.home / ".gemini" / "config"
        config.mkdir(parents=True)
        hijack = self.home / ".agents" / "skills" / "sbtd-workflow-onboard"
        shutil.copytree(ONBOARD.parents[1], hijack, ignore=shutil.ignore_patterns("__pycache__"))
        marker = hijack / "SKILL.md"
        original = marker.read_bytes()
        script = hijack / "scripts/onboard.py"
        completed = self.run_onboard("plan", "--action", "init", "--platform", "agy", "--json", script=script)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        skill_targets = [
            row["target"] for row in payload["operations"] if str(row["label"]).startswith("global skill ")
        ]
        self.assertTrue(skill_targets)
        self.assertTrue(all(Path(target).is_relative_to(config / "skills") for target in skill_targets))
        self.assertFalse(any(".agents" in target for target in skill_targets))
        self.assertNotIn("mcp_config.json", "\n".join(skill_targets))
        self.assertEqual(marker.read_bytes(), original)
        for extra, environment, expected, source in (
            ((), str(self.root / "environment"), self.root / "environment", "environment"),
            (("--global-skills-dir", str(self.root / "argument")), str(self.root / "environment"),
             self.root / "argument", "argument"),
            ((), "", hijack.parent, "installed-skill-parent"),
        ):
            with self.subTest(source=source):
                self.env["AGENT_SKILLS_DIR"] = environment
                options = ("--platform", "antigravity") if environment else ("--global-agents-path", str(config / "AGENTS.md"))
                if not environment:
                    (self.home / ".codex").mkdir()
                result = self.run_onboard("plan", "--json", *options, *extra, script=script)
                self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                planned = json.loads(result.stdout)
                self.assertEqual(planned["globalSkillsDir"], str(expected))
                self.assertEqual(planned["globalSkillsDirSource"], source)

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_native_skills_link_blocks_before_writing_rules_or_referent(self) -> None:
        config = self.home / ".gemini/config"
        config.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        link = config / "skills"
        link.symlink_to(outside, target_is_directory=True)
        result = self.run_onboard("init", "--platform", "agy", "--yes", "--json")
        self.assertEqual(result.returncode, 2, result.stderr or result.stdout)
        agents, _ = self.global_agents(result)
        self.assertTrue(any(row["state"] == "unsafe" and row["path"] == str(link) for row in agents["targets"]))
        self.assertTrue(link.is_symlink())
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((config / "AGENTS.md").exists())

    def test_check_and_install_do_not_use_npm_or_write_mcp(self) -> None:
        marker = self.root / "npm-invoked"
        self.fake_agy()
        if os.name == "nt":
            self.write_executable("npm.cmd", f"@echo off\n>\"{marker}\" echo invoked\n")
        else:
            self.write_executable("npm", f"#!/bin/sh\n: > \"{marker}\"\necho 10.0.0\n")
        checked = self.run_onboard("check-agent-cli", "--platform", "agy", "--json")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        report = json.loads(checked.stdout)
        self.assertEqual(report["command"], "agy")
        self.assertTrue(report["installed"])
        self.assertIsNone(report["installCommand"])
        self.assertNotIn("npm", json.dumps(report["advice"]))
        installed = self.run_onboard("install-agent-cli", "--platform", "antigravity", "--yes", "--json")
        self.assertEqual(installed.returncode, 0, installed.stderr)
        body = json.loads(installed.stdout)
        self.assertEqual(body["status"], "manual-install")
        self.assertEqual(body["platform"], "antigravity")
        self.assertIn("https://antigravity.google/docs/install/?tab=cli", body["advice"])
        self.assertNotIn("npm", body["advice"])
        self.assertFalse(marker.exists())
        self.assertFalse((self.home / ".gemini" / "config" / "mcp_config.json").exists())

    def test_shadow_warnings_do_not_follow_or_rewrite_extra_gemini_files(self) -> None:
        config = self.home / ".gemini" / "config"
        config.mkdir(parents=True)
        shadowed = self.home / ".gemini" / "skills" / "tdd"
        higher = self.home / ".gemini" / "antigravity-cli" / "skills" / "tdd"
        shadowed.mkdir(parents=True)
        higher.mkdir(parents=True)
        gemini = self.home / ".gemini" / "GEMINI.md"
        extra = self.home / ".gemini" / "AGENTS.md"
        legacy = config / "GEMINI.md"
        for path in (gemini, extra, legacy):
            path.write_bytes(b"operator rules\n")
        for options in ((), ("--global-agents-path", str(config / "separate.md"))):
            with self.subTest(options=options):
                completed = self.run_onboard("plan", "--action", "init", "--platform", "agy", "--json", *options)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                agents, _ = self.global_agents(completed)
                warnings = "\n".join(agents["warnings"])
                for path in (shadowed, higher):
                    self.assertIn(str(path), warnings)
                for path in (gemini, extra, legacy):
                    if not options:
                        self.assertIn(str(path), warnings)
                    self.assertEqual(path.read_bytes(), b"operator rules\n")
                self.assertFalse((config / "AGENTS.md").exists())

    def _installer_env(self) -> dict[str, str]:
        harness = self.root / "harness"
        for name in ("config", "cache", "data", "state", "dotnet"):
            (harness / name).mkdir(parents=True, exist_ok=True)
        environment = dict(self.env)
        environment.update(
            REAL_PYTHON=sys.executable,
            XDG_CONFIG_HOME=str(harness / "config"),
            XDG_CACHE_HOME=str(harness / "cache"),
            XDG_DATA_HOME=str(harness / "data"),
            XDG_STATE_HOME=str(harness / "state"),
            DOTNET_CLI_HOME=str(harness / "dotnet"),
            LOCALAPPDATA=str(harness / "data"),
            APPDATA=str(harness / "config"),
            POWERSHELL_TELEMETRY_OPTOUT="1",
            DOTNET_CLI_TELEMETRY_OPTOUT="1",
        )
        return environment

    def assert_no_global_rule_or_skill_targets(self) -> None:
        for relative in (
            ".gemini", ".codex", ".claude", ".kimi-code", ".omp", ".agents", ".sbtd-global-agents",
        ):
            self.assertFalse((self.home / relative).exists(), relative)

    def test_bash_wrapper_blocks_missing_root_and_accepts_an_existing_root(self) -> None:
        if not Path("/bin/bash").is_file():
            self.skipTest("requires native /bin/bash")
        self.fake_agy()
        self.write_executable("rtk", "#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo rtk 1.0.0; exit 0; fi\nif [ \"$1\" = gain ]; then echo none; exit 0; fi\nexit 1\n")
        self.write_executable("npm", "#!/bin/sh\necho 10.0.0\n")
        for action in ("init", "reset"):
            with self.subTest(action=action):
                blocked = subprocess.run(
                    ("/bin/bash", str(INSTALL_SH), "--platform", "agy", "--yes", "--no-mcp", "--action", action),
                    check=False, capture_output=True, text=True, env=self._installer_env(), timeout=120,
                )
                combined = blocked.stdout + blocked.stderr
                self.assertNotEqual(blocked.returncode, 0, combined)
                self.assertIn(str(self.home / ".gemini" / "config"), combined)
                self.assertIn("initialize", combined.lower())
                self.assert_no_global_rule_or_skill_targets()
        config = self.home / ".gemini" / "config"
        config.mkdir(parents=True)
        accepted = subprocess.run(
            ("/bin/bash", str(INSTALL_SH), "--platform", "agy", "--yes", "--no-mcp", "--dry-run", "--action", "init"),
            check=False, capture_output=True, text=True, env=self._installer_env(), timeout=180,
        )
        accepted_text = accepted.stdout + accepted.stderr
        self.assertEqual(accepted.returncode, 0, accepted_text)
        self.assertIn(str(config / "AGENTS.md"), accepted_text)
        self.assertFalse((config / "AGENTS.md").exists())
        self.assertFalse((config / "mcp_config.json").exists())
        self.assertFalse((config / "skills").exists())

    def test_powershell_wrapper_blocks_missing_root_and_accepts_an_existing_root(self) -> None:
        runtime = os.environ.get("SBTD_TEST_PWSH") or shutil.which("pwsh")
        if runtime is None:
            self.skipTest("PowerShell runtime is not available")
        self.fake_agy()
        environment = self._installer_env()
        command = (runtime, "-NoProfile", "-NonInteractive", "-File", str(INSTALL_PS1))
        for action in ("init", "reset"):
            with self.subTest(action=action):
                blocked = subprocess.run(
                    (*command, "-Platform", "agy", "-Yes", "-NoMcp", "-Action", action),
                    check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env=environment, timeout=180,
                )
                combined = blocked.stdout + blocked.stderr
                self.assertNotEqual(blocked.returncode, 0, combined)
                self.assertIn(str(self.home / ".gemini" / "config"), combined)
                self.assert_no_global_rule_or_skill_targets()
        config = self.home / ".gemini" / "config"
        config.mkdir(parents=True)
        accepted = subprocess.run(
            (*command, "-Platform", "agy", "-Yes", "-NoMcp", "-DryRun", "-Action", "init"),
            check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=environment, timeout=180,
        )
        accepted_text = accepted.stdout + accepted.stderr
        self.assertEqual(accepted.returncode, 0, accepted_text)
        self.assertIn(str(config / "AGENTS.md"), accepted_text)
        self.assertFalse((config / "AGENTS.md").exists())

    def _isolated_wrapper_env(self) -> dict[str, str]:
        environment = self._installer_env()
        if os.name == "nt":
            self.write_executable("python.cmd", '@echo off\n"%REAL_PYTHON%" %*\n')
            self.write_executable("rtk.cmd", '@echo off\nif "%1"=="gain" (echo none) else (echo rtk 1.0.0)\n')
            system_bin = str(Path(environment["SYSTEMROOT"]) / "System32")
        else:
            for name in ("python", "python3"):
                self.write_executable(name, '#!/bin/sh\nexec "$REAL_PYTHON" "$@"\n')
            self.write_executable("rtk", '#!/bin/sh\nif [ "$1" = gain ]; then echo none; else echo rtk 1.0.0; fi\n')
            system_bin = os.defpath
        environment["PATH"] = os.pathsep.join((str(self.bin_dir), system_bin))
        return environment

    def test_app_only_wrapper_skips_mcp_without_no_mcp_flag(self) -> None:
        environment = self._isolated_wrapper_env()
        commands = []
        if os.name == "posix":
            commands.append(("/bin/bash", str(INSTALL_SH), "--platform", "agy", "--action", "init", "--yes"))
        if runtime := (os.environ.get("SBTD_TEST_PWSH") or shutil.which("pwsh")):
            commands.append((runtime, "-NoProfile", "-NonInteractive", "-File", str(INSTALL_PS1),
                             "-Platform", "agy", "-Action", "init", "-Yes"))
        self.assertTrue(commands, "native installer required")
        self.assertIsNone(shutil.which("agy", path=environment["PATH"]))
        config = self.home / ".gemini/config"
        config.mkdir(parents=True)
        for command in commands:
            with self.subTest(wrapper=command[0]):
                result = subprocess.run(command, env=environment, capture_output=True, text=True,
                                        encoding="utf-8", errors="replace", timeout=90, check=False)
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, output)
                self.assertIn("Antigravity MCP is not configured", output)
                self.assertNotIn("Available MCP options:", output)
                self.assertNotIn("install-agent-cli", output)
                self.assertFalse((config / "mcp_config.json").exists())
                self.assertEqual((config / "AGENTS.md").read_bytes(), TEMPLATE.read_bytes())

    @unittest.skipUnless(os.name == "posix", "shell shims for Python discovery")
    def test_powershell_uses_py_when_python_probe_fails(self) -> None:
        runtime = os.environ.get("SBTD_TEST_PWSH") or shutil.which("pwsh")
        if runtime is None:
            self.skipTest("PowerShell runtime is not available")
        environment = self._isolated_wrapper_env()
        self.write_executable("python", "#!/bin/sh\nexit 1\n")
        self.write_executable("py", '#!/bin/sh\n[ "$1" = -3 ] || exit 2\nshift\nexec "$REAL_PYTHON" "$@"\n')
        result = subprocess.run(
            (runtime, "-NoProfile", "-NonInteractive", "-File", str(INSTALL_PS1),
             "-WorkflowMode", "rollback-global-agents", "--help"),
            env=environment, capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("rollback-global-agents", result.stdout)
        self.assertIn("--receipt", result.stdout)

    def _run_bash_pty(self, args: tuple[str, ...], answers: bytes = b"") -> tuple[int, str]:
        import pty
        import select
        import time

        master, slave = pty.openpty()
        try:
            with subprocess.Popen(
                ("/bin/bash", str(INSTALL_SH), "--platform", "agy", "--action", "init", "--no-color", *args),
                stdin=slave, stdout=slave, stderr=slave, env=self._isolated_wrapper_env(),
            ) as process:
                os.close(slave)
                slave = None
                output = bytearray()
                deadline = time.monotonic() + 45
                try:
                    if answers:
                        os.write(master, answers)
                    while select.select([master], [], [], max(0, deadline - time.monotonic()))[0]:
                        try:
                            chunk = os.read(master, 65536)
                        except OSError as error:
                            if error.errno != errno.EIO:
                                raise
                            break
                        if not chunk:
                            break
                        output.extend(chunk)
                        if time.monotonic() >= deadline:
                            break
                    text = output.decode("utf-8", errors="replace")
                    self.assertIsNotNone(process.wait(timeout=2), text)
                    return process.returncode, text
                except subprocess.TimeoutExpired:
                    self.fail(f"installer blocked at the terminal:\n{text}")
                finally:
                    if process.poll() is None:
                        process.kill()
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)

    @unittest.skipUnless(os.name == "posix", "native Bash PTY")
    def test_yes_in_pty_preserves_custom_and_missing_nonselected_rules(self) -> None:
        (self.home / ".gemini/config").mkdir(parents=True)
        (self.home / ".codex").mkdir()
        (self.home / ".claude").mkdir()
        custom = self.home / ".codex/AGENTS.md"
        custom.write_bytes(b"operator rules\n")
        code, text = self._run_bash_pty(("--yes",))
        self.assertEqual(code, 0, text)
        self.assertNotIn("Sync other detected hosts", text)
        self.assertEqual(custom.read_bytes(), b"operator rules\n")
        self.assertFalse((self.home / ".claude/CLAUDE.md").exists())

    @unittest.skipUnless(os.name == "posix", "native Bash PTY")
    def test_missing_nonselected_rules_prompt_and_follow_explicit_approval(self) -> None:
        (self.home / ".gemini/config").mkdir(parents=True)
        (self.home / ".claude").mkdir()
        project = self.root / "project"
        project.mkdir()
        code, text = self._run_bash_pty(
            ("--projects-root", str(project), "--skip-project-agents"), b"y\ny\n",
        )
        self.assertEqual(code, 0, text)
        self.assertIn("Sync other detected hosts", text)
        self.assertIn("Re-preview with --sync-detected-hosts", text)
        checks = [line for line in text.splitlines() if line.startswith("+ ") and "onboard.py check " in line]
        self.assertGreaterEqual(len(checks), 2, text)
        self.assertTrue(all("--sync-detected-hosts" in line for line in checks), checks)
        self.assertEqual((self.home / ".claude/CLAUDE.md").read_bytes(), TEMPLATE.read_bytes())
