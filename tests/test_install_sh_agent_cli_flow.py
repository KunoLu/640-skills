from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = ROOT / "install.sh"
INSTALL_PS1 = ROOT / "install.ps1"
SOURCE_ROOT = ROOT / "sbtd-workflow-onboard"


class BashInstallerAgentCliFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="sbtd-install-sh-test-")
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name).resolve()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.state_dir = self.root / "state"
        self.state_dir.mkdir()
        self.project_root = self.root / "project"
        self.project_root.mkdir()
        self.project_root_two = self.root / "project-two"
        self.project_root_two.mkdir()
        self.log_path = self.root / "onboard-modes.log"
        self.args_log_path = self.root / "onboard-args.log"
        self.capability_log_path = self.root / "onboard-capability.log"
        self.env = os.environ.copy()
        home = self.root / "home"
        home.mkdir()
        for name in ("CODEX_HOME", "AGENT_SKILLS_DIR", "CLAUDE_CONFIG_DIR", "PI_CONFIG_DIR",
                     "PI_CODING_AGENT_DIR", "PI_CONFIG_FILES", "PI_PROFILE", "OMP_PROFILE",
                     "REACTBITS_LICENSE_KEY"):
            self.env.pop(name, None)
        self.env.update(HOME=str(home), USERPROFILE=str(home))
        self.env["PATH"] = os.pathsep.join(
            (str(self.bin_dir), os.environ.get("PATH", ""))
        )
        self.env["REAL_PYTHON"] = sys.executable
        self.env["FAKE_STATE_DIR"] = str(self.state_dir)
        self.env["FAKE_ONBOARD_LOG"] = str(self.log_path)
        self.env["FAKE_ONBOARD_ARGS_LOG"] = str(self.args_log_path)
        self.env["FAKE_ONBOARD_CAPABILITY_LOG"] = str(self.capability_log_path)
        self.env["FAKE_PROJECT_ROOT_JSON"] = json.dumps(str(self.project_root))
        self.write_fake_python()
        self.write_executable(self.bin_dir / "codex", '#!/bin/sh\n[ "$1 $2" = "mcp list" ]\n')
        self.write_executable(self.bin_dir / "claude", '#!/bin/sh\nexit 99\n')
        self.write_executable(self.bin_dir / "omp", '#!/bin/sh\nexit 99\n')

    def write_executable(self, path: Path, body: str) -> None:
        path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        if os.name != "nt":
            return
        bash = shutil.which("bash")
        if bash is None:
            return
        path.with_name(f"{path.name}.cmd").write_text(
            f'@echo off\r\n"{bash}" "{path}" %*\r\n',
            encoding="ascii",
        )

    def fake_onboard_python_body(self) -> str:
        return r"""
            #!/bin/sh
            with_toml_readers() {
              flags=-B
              if [ "$1" = "-ESB" ]; then flags=-ESB; fi
              exec "$REAL_PYTHON" "$flags" -X utf8 -c '
            import os
            import runpy
            import sys

            readers = os.environ["FAKE_MCP_TOML_READERS"]
            if readers != "tomlkit":
                sys.modules["tomlkit"] = None
            if readers != "tomllib":
                sys.modules["tomllib"] = None
            if sys.argv[1] == "-ESB":
                sys.argv = sys.argv[4:]
                exec(compile(sys.stdin.read(), "<installer MCP preflight>", "exec"))
            else:
                sys.argv.pop(0)
                sys.path.insert(0, os.path.dirname(os.path.realpath(sys.argv[0])))
                os.environ["PATH"] = os.environ["FAKE_STATE_DIR"]
                runpy.run_path(sys.argv[0], run_name="__main__")
            ' "$@"
            }

            if [ "$1" = "-B" ]; then
              shift
            fi
            if [ "$1" = "-" ]; then
              exec "$REAL_PYTHON" -B "$@"
            fi
            case "$1:$2:$3:$4" in
              -IB:-X:utf8:*sbtd_installer_omp.py) exec "$REAL_PYTHON" "$@" ;;
            esac
            if [ "$1" = "-IB" ]; then
              printf '%s\n' "$*" >> "$FAKE_ONBOARD_CAPABILITY_LOG"
              exec "$REAL_PYTHON" "$@"
            fi
            if [ "$1" = "-ESB" ]; then
              if [ -n "${FAKE_MCP_TOML_READERS:-}" ]; then
                with_toml_readers "$@"
              fi
              exec "$REAL_PYTHON" "$@"
            fi

            mode="$2"
            printf '%s\n' "$mode" >> "$FAKE_ONBOARD_LOG"
            printf '%s\n' "$*" >> "$FAKE_ONBOARD_ARGS_LOG"
            if [ -n "${FAKE_MCP_TOML_READERS:-}" ]; then
              if [ "$mode" = "plan" ] || { [ "$mode" = "check" ] && [ -f "$CODEX_HOME/config.toml" ]; }; then
                with_toml_readers "$@"
              fi
            fi
            npm_installed=false
            agent_installed=false
            external_installed=true
            [ -f "$FAKE_STATE_DIR/npm" ] && npm_installed=true
            [ -f "$FAKE_STATE_DIR/agent" ] && agent_installed=true
            [ -f "$FAKE_STATE_DIR/external-missing" ] && external_installed=false

            case "$mode" in
              check-agent-cli)
                printf '{"mode":"check-agent-cli","platform":"codex","label":"Codex","command":"codex","installed":%s,"npmPackage":"@openai/codex","installCommand":"npm install -g @openai/codex@latest","runtime":{"npm":{"installed":%s}}}\n' "$agent_installed" "$npm_installed"
                ;;
              ensure-npm)
                : > "$FAKE_STATE_DIR/npm"
                printf '{"status":"installed"}\n'
                ;;
              install-agent-cli)
                if [ ! -f "$FAKE_STATE_DIR/npm" ]; then
                  printf '{"status":"npm-required"}\n'
                  exit 2
                fi
                : > "$FAKE_STATE_DIR/agent"
                printf '{"status":"installed"}\n'
                ;;
              install-rtk)
                printf 'rtk installed\n'
                ;;
              check)
                json=false
                for arg in "$@"; do
                  [ "$arg" = "--json" ] && json=true
                done
                if [ "$json" = true ]; then
                  if [ -f "$FAKE_STATE_DIR/ponytail-conflict" ]; then
                    printf '{"runtime":{"npm":{"installed":true}},"tools":[],"skills":[],"manualChecks":[],"ponytailProvider":{"provider":"conflict"}}\n'
                    exit 4
                  fi
                  rtk_installed=true
                  [ -f "$FAKE_STATE_DIR/rtk-missing" ] && rtk_installed=false
                  printf '{"runtime":{"npm":{"installed":%s}},"tools":[{"name":"rtk","installed":%s},{"name":"trellis","installed":true},{"name":"java","installed":true},{"name":"maestro","installed":true}],"skills":[{"name":"diagnosing-bugs","group":"referenced","installed":%s}],"manualChecks":[]}\n' "$npm_installed" "$rtk_installed" "$external_installed"
                  if [ -f "$FAKE_STATE_DIR/check-json-exit" ]; then
                    exit "$(tr -d '[:space:]' < "$FAKE_STATE_DIR/check-json-exit")"
                  fi
                else
                  printf 'preflight check\n'
                fi
                ;;
              install-external-skills)
                rm -f "$FAKE_STATE_DIR/external-missing"
                printf 'external skills installed\n'
                ;;
              install-playwright-cli)
                printf 'playwright installed\n'
                ;;
              check-projects)
                if [ -f "$FAKE_STATE_DIR/react-bits-applicable" ]; then
                  printf '{"mode":"check-projects","projects":[{"projectRoot":%s,"playwright":{"applicable":false,"installed":false},"reactBits":{"applicable":true}}]}\n' "$FAKE_PROJECT_ROOT_JSON"
                elif [ -f "$FAKE_STATE_DIR/playwright-applicable" ]; then
                  printf '{"mode":"check-projects","projects":[{"projectRoot":%s,"playwright":{"applicable":true,"installed":false},"reactBits":{"applicable":false}}]}\n' "$FAKE_PROJECT_ROOT_JSON"
                else
                  printf '{"mode":"check-projects","projects":[]}\n'
                fi
                ;;
              plan)
                if [ "${FAKE_RESET_REAL_PLAN:-}" = "1" ]; then
                  exec "$REAL_PYTHON" -B "$@"
                fi
                json=false
                for arg in "$@"; do
                  [ "$arg" = "--json" ] && json=true
                done
                if [ "$json" = true ]; then
                  if [ -f "$FAKE_STATE_DIR/global-agents-blocked" ]; then
                    printf '%s\n' '{"globalAgents":{"blocked":true,"targets":[{"platform":"codex","path":"/missing","source":"default","state":"missing","action":"blocked"}],"warnings":["Initialize the selected host native root."]}}'
                  elif [ -f "$FAKE_STATE_DIR/global-agents-needs-sync" ]; then
                    printf '%s\n' '{"globalAgents":{"blocked":false,"targets":[{"platform":"claude","path":"/other","source":"default","state":"custom","action":"needs-sync"}],"warnings":[]}}'
                  else
                    printf '%s\n' '{"globalAgents":{"blocked":false,"targets":[{"platform":"codex","path":"/rules","source":"default","state":"same","action":"skip"}],"warnings":[]}}'
                  fi
                else
                  printf 'plan\n'
                fi
                ;;
              init|reset|init-projects)
                printf '%s complete\n' "$mode"
                ;;
              migration|recovery|cleanup-legacy|upgrade|rollback-global-agents)
                printf '{"mode":"%s","status":"forwarded"}\n' "$mode"
                if [ -n "${FAKE_FORWARD_RC:-}" ]; then
                  exit "$FAKE_FORWARD_RC"
                fi
                ;;
              *)
                printf 'unexpected fake mode: %s\n' "$mode" >&2
                exit 1
                ;;
            esac
            """

    def write_fake_python(self) -> None:
        self.write_executable(
            self.bin_dir / "python3",
            self.fake_onboard_python_body(),
        )

    def make_legacy_plan_action_source(self) -> Path:
        source = self.root / "legacy-plan-action-source"
        for relative in (
            "SKILL.md",
            "REFERENCE.md",
            "catalog.json",
            "catalog.schema.json",
            "scripts/sbtd_project.py",
            "templates/agents/AGENTS.global.md",
            "templates/agents/AGENTS.project.md",
            "assets/external-skills/stable/MANIFEST.json",
        ):
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("fixture\n", encoding="utf-8")
        (source / "templates/skills").mkdir(parents=True)
        (source / "scripts/onboard.py").write_text(
            textwrap.dedent(
                """
                import argparse

                def build_parser():
                    parser = argparse.ArgumentParser()
                    modes = parser.add_subparsers(dest="mode", required=True)
                    modes.add_parser("plan").add_argument("--action", choices=("init", "reset"))
                    modes.add_parser("reset")
                    return parser

                if __name__ == "__main__":
                    build_parser().parse_args()
                """
            ).lstrip(),
            encoding="utf-8",
        )
        return source

    def copy_onboard_source(self) -> Path:
        return shutil.copytree(
            SOURCE_ROOT, self.root / "selected-source", ignore=shutil.ignore_patterns("__pycache__"),
        )

    def selected_native_root(self, environment: dict[str, str], platform: str) -> Path:
        """Directory scheme A requires before any global write."""
        home = Path(environment["HOME"])
        platform = {"omp": "oh-my-pi", "agy": "antigravity"}.get(platform, platform)
        if platform == "oh-my-pi":
            config_name = environment.get("PI_CONFIG_DIR") or ".omp"
            config_root = Path(os.path.normpath(f"{home}/{config_name}"))
            profile = (environment.get("OMP_PROFILE") or environment.get("PI_PROFILE") or "").strip()
            if profile:
                return config_root / "profiles" / profile / "agent"
            override = environment.get("PI_CODING_AGENT_DIR", "")
            default_agent = config_root / "agent"
            if not override or override == str(default_agent):
                return default_agent
            return Path(os.path.abspath(override))
        if platform == "antigravity":
            return home / ".gemini" / "config"
        variable, directory = {
            "codex": ("CODEX_HOME", ".codex"),
            "claude": ("CLAUDE_CONFIG_DIR", ".claude"),
            "kimi": ("KIMI_CODE_HOME", ".kimi-code"),
        }[platform]
        raw = environment.get(variable)
        return Path(raw) if raw else home / directory

    def ensure_selected_native_root(self, environment: dict[str, str], platform: str) -> Path:
        root = self.selected_native_root(environment, platform)
        root.mkdir(parents=True, exist_ok=True)
        return root

    def make_source_without_menu_preflight(self) -> Path:
        source = self.copy_onboard_source()
        with (source / "scripts/onboard.py").open("a", encoding="utf-8") as script:
            script.write("\ninstaller_mcp_preflight = None\n")
        return source

    def run_installer(
        self,
        user_input: str = "",
        action: str = "init",
        projects_only: bool = False,
        platform: str = "codex",
        yes: bool = True,
        no_mcp: bool = True,
        dry_run: bool = False,
        source_root: Path = SOURCE_ROOT,
        cwd: Path | None = None,
        global_skills_dir: Path | None = None,
        global_agents_path: Path | None = None,
        rootless: bool = False,
        skip_project_agents: bool = True,
        ensure_native_root: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        if ensure_native_root and not projects_only:
            self.ensure_selected_native_root(self.env, platform)
        if projects_only:
            project_args = ("--init-projects", str(self.project_root))
        elif rootless:
            project_args = ("--action", action)
        else:
            project_args = ("--projects-root", str(self.project_root), "--action", action)
        optional_args = []
        if yes:
            optional_args.append("--yes")
        if no_mcp:
            optional_args.append("--no-mcp")
        if dry_run:
            optional_args.append("--dry-run")
        if global_skills_dir is not None:
            optional_args.extend(("--global-skills-dir", str(global_skills_dir)))
        if global_agents_path is not None:
            optional_args.extend(("--global-agents-path", str(global_agents_path)))
        return subprocess.run(
            (
                "/bin/bash",
                str(INSTALL_SH),
                "--platform",
                platform,
                "--source-root",
                str(source_root),
                *project_args,
                *(("--skip-project-agents",) if skip_project_agents else ()),
                *optional_args,
                "--no-color",
            ),
            cwd=cwd,
            input=user_input,
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
        )

    def modes(self) -> list[str]:
        return self.log_path.read_text(encoding="utf-8").splitlines()

    def invocation_args(self) -> list[str]:
        return self.args_log_path.read_text(encoding="utf-8").splitlines()

    def run_workflow_mode(
        self, mode: str, *args: str, source_root: Path = SOURCE_ROOT,
        powershell: tuple[str, dict[str, str]] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if powershell is None:
            command = ("/bin/bash", str(INSTALL_SH), mode, "--source-root", str(source_root))
            environment = self.env
        else:
            runtime, environment = powershell
            command = (runtime, "-NoProfile", "-NonInteractive", "-File", str(INSTALL_PS1),
                       "-WorkflowMode", mode, "-SourceRoot", str(source_root))
        return subprocess.run(
            (*command, *args),
            check=False,
            capture_output=True,
            text=True,
            env=environment,
            timeout=30,
        )

    def assert_workflow_source_gate(
        self, *, powershell: tuple[str, dict[str, str]] | None = None,
    ) -> None:
        source = self.make_legacy_plan_action_source()
        document = str(self.root / "evidence.json")
        previous = ("--manifest", document, "--apply-receipt", document)
        verify = (*previous, "--deployment-evidence", document)
        upgrade = ("--plan", document)
        selected = ("--projects-root", str(self.project_root), "--backup-root", str(self.root))
        cases = (
            (False, "migration", ("--phase=plan", *selected, "--custodian", "fixture")),
            (False, "migration", ("--phase", "apply", "--manifest", document, "--yes", "--no-routing-approvals")),
            (False, "migration", ("--phase=reconcile", *previous, "--missing-deployment-evidence", document,
                                  "--deployment-evidence-out", document, "--yes")),
            (False, "upgrade", ("--phase=plan", "--scope", document, "--backup-root", str(self.root))),
            (False, "upgrade", ("--phase", "apply", *upgrade, "--confirm-plan", "fixture", "--yes")),
            (False, "upgrade", ("--phase=verify", *upgrade, "--probe", "--yes")),
            (False, "upgrade", ("--phase=authorize-link", *upgrade, "--host", "fixture",
                                "--skill-path", str(self.root), "--target-path", str(self.project_root))),
            (False, "recovery", ("--phase=apply", *upgrade, "--confirm-recovery", "fixture")),
            (False, "upgrade", ("--phase", "verify", "--phase=apply", *upgrade)),
            (False, "recovery", ("--phase=plan", "--upgrade-plan", document, "--upgrade-receipt", document,
                                 f"--output={document}")),
            (True, "migration", ("--phase=verify", *verify)),
            (False, "migration", ("--phase", "cleanup", *verify, "--verification", document,
                                  "--confirm-cleanup", "fixture")),
            (True, "upgrade", ("--phase", "verify", *upgrade)),
            (True, "recovery", ("--phase=plan", "--manifest", document)),
            (False, "cleanup-legacy", ("--phase", "plan", *selected)),
            (False, "cleanup-legacy", ("--phase=apply", *upgrade, "--confirm-cleanup", "fixture")),
            (False, "cleanup-legacy", ("--phase", "rollback", *upgrade, "--cleanup-receipt", document,
                                       "--confirm-cleanup", "fixture")),
            (True, "migration", ("--phase=reconcile", "--help")),
        )
        for allowed, mode, args in cases:
            with self.subTest(mode=mode, args=args):
                self.log_path.unlink(missing_ok=True)
                completed = self.run_workflow_mode(mode, *args, source_root=source, powershell=powershell)
                if allowed:
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                    self.assertEqual(self.modes(), [mode])
                else:
                    self.assertNotEqual(completed.returncode, 0)
                    self.assertIn("not compatible with this action", completed.stderr)
                    self.assertFalse(self.log_path.exists())

        # An updated entrypoint alone must not make an older cleanup writer eligible.
        source = self.copy_onboard_source()
        for mode, module, args in (
            ("migration", "sbtd_migration.py", ("--phase", "cleanup", *verify, "--verification", document)),
            ("cleanup-legacy", "sbtd_cleanup_legacy.py", ("--phase=apply", *upgrade, "--confirm-cleanup", "fixture")),
        ):
            with self.subTest(mixed=mode):
                (source / "scripts" / module).write_text("INSTALLER_WRITE_CONTRACT = 1\n", encoding="utf-8")
                self.log_path.unlink(missing_ok=True)
                completed = self.run_workflow_mode(mode, *args, source_root=source, powershell=powershell)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn("not compatible with this action", completed.stderr)
                self.assertFalse(self.log_path.exists())

        # Compatible Onboard receives the same commands unchanged, including cleanup.
        for allowed, mode, args in cases:
            if allowed or (mode != "cleanup-legacy" and mode != "migration"):
                continue
            with self.subTest(current_mode=mode, args=args):
                self.log_path.unlink(missing_ok=True)
                completed = self.run_workflow_mode(mode, *args, powershell=powershell)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(self.modes(), [mode])

    def assert_reconcile_requires_current_handler(
        self, powershell: tuple[str, dict[str, str]] | None = None,
        *, handler: bytes = b"def reconcile_deployment(): pass\n",
    ) -> None:
        # The package has the current dispatcher but an older delegate.
        source = self.copy_onboard_source()
        scripts = source / "scripts"
        reconcile = scripts / "sbtd_reconciliation.py"
        reconcile.write_bytes(handler)
        args = (
            "--manifest", str(self.root / "manifest.json"),
            "--apply-receipt", str(self.root / "apply.json"),
            "--missing-deployment-evidence", str(self.root / "missing.json"),
            "--deployment-evidence-out", str(self.root / "evidence.json"), "--yes", "--json",
        )
        for phase in (("--phase", "reconcile"), ("--phase=reconcile",)):
            with self.subTest(phase=phase):
                blocked = self.run_workflow_mode("migration", *phase, *args, source_root=source, powershell=powershell)
                self.assertNotEqual(blocked.returncode, 0, blocked.stdout)
                self.assertIn("not compatible with this action", blocked.stderr)
                self.assertFalse(self.log_path.exists())

        verify = self.run_workflow_mode(
            "migration", "--phase=verify", *args[:4], "--deployment-evidence", args[7], "--json",
            source_root=source, powershell=powershell,
        )
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertEqual(self.modes(), ["migration"])
        self.log_path.unlink()
        shutil.copyfile(SOURCE_ROOT / "scripts" / reconcile.name, reconcile)
        result = self.run_workflow_mode("migration", "--phase=reconcile", *args, source_root=source, powershell=powershell)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.modes(), ["migration"])

    def test_bash_reconcile_requires_current_handler(self) -> None:
        self.assert_reconcile_requires_current_handler()

    def test_powershell_reconcile_requires_current_handler(self) -> None:
        self.assert_reconcile_requires_current_handler(self.powershell_fake_onboard_environment())

    def test_reconcile_rejects_exact_released_handler(self) -> None:
        git = shutil.which("git")
        if git is None:
            self.skipTest("Git is required to read the local release object")
        ref = "d8b2191204e368035fd69544aa74c6600961a2f6"
        target = f"{ref}:sbtd-workflow-onboard/scripts/sbtd_reconciliation.py"
        release = subprocess.run(
            [git, "show", target], cwd=ROOT,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
            capture_output=True, check=False, timeout=10,
        )
        if release.returncode:
            self.skipTest("The exact rc.2 source object is not available in this checkout")
        self.assertIn(b"deployment.verified_runtime()", release.stdout)
        self.assert_reconcile_requires_current_handler(handler=release.stdout)

    def assert_upgrade_probe_requires_current_engine_and_adapter(
        self, powershell: tuple[str, dict[str, str]] | None = None,
    ) -> None:
        modules = ("sbtd_upgrade_cli.py", "sbtd_upgrade.py", "sbtd_upgrade_hosts.py", "sbtd_probe_links.py")
        source = self.copy_onboard_source()
        scripts = source / "scripts"
        fallback = self.root / "fallback-scripts"
        fallback.mkdir()
        environment = self.env if powershell is None else powershell[1]
        environment.update(PYTHONSAFEPATH="1", PYTHONPATH=str(fallback))
        for name in ("onboard.py", *modules):
            shutil.copyfile(SOURCE_ROOT / "scripts" / name, scripts / name)
            shutil.copyfile(SOURCE_ROOT / "scripts" / name, fallback / name)
        plan = str(self.root / "plan.json")
        verify = ("--phase=verify", "--plan", plan, "--json")
        for name in modules:
            with self.subTest(old_module=name):
                path = scripts / name
                original = path.read_bytes()
                path.write_text("INSTALLER_WRITE_CONTRACT = 1\n", encoding="utf-8")
                try:
                    self.log_path.unlink(missing_ok=True)
                    blocked = self.run_workflow_mode(
                        "upgrade", *verify, "--probe", "--yes", source_root=source, powershell=powershell,
                    )
                    self.assertNotEqual(blocked.returncode, 0, blocked.stdout)
                    self.assertIn("not compatible with this action", blocked.stderr)
                    self.assertFalse(self.log_path.exists())
                    observed = self.run_workflow_mode(
                        "upgrade", *verify, source_root=source, powershell=powershell,
                    )
                    self.assertEqual(observed.returncode, 0, observed.stderr)
                    self.assertEqual(self.modes(), ["upgrade"])
                finally:
                    path.write_bytes(original)
        self.log_path.unlink()
        result = self.run_workflow_mode(
            "upgrade", *verify, "--probe", "--yes", source_root=source, powershell=powershell,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.modes(), ["upgrade"])

        # Invoke the real, complete current CLI. It must not import the
        # fallback module even when Python does not prepend the script path.
        (fallback / "sbtd_upgrade.py").write_text("raise AssertionError('wrong upgrade engine')\n", encoding="utf-8")
        (fallback / "sbtd_upgrade_cli.py").write_text("raise AssertionError('wrong upgrade adapter')\n", encoding="utf-8")
        (fallback / "onboard_arguments.py").write_text("raise AssertionError('wrong argument parser')\n", encoding="utf-8")
        Path(plan).write_text("{}", encoding="utf-8")
        self.write_executable(
            self.bin_dir / ("python3" if powershell is None else "python"),
            '#!/bin/sh\nexec "$REAL_PYTHON" "$@"\n',
        )
        refused = self.run_workflow_mode("upgrade", *verify, "--probe", "--yes", powershell=powershell)
        self.assertEqual(refused.returncode, 2, refused.stderr or refused.stdout)
        self.assertEqual(json.loads(refused.stdout)["status"], "blocked")
        self.assertNotIn("wrong upgrade engine", refused.stderr)
        self.assertNotIn("wrong upgrade adapter", refused.stderr)

    def test_bash_upgrade_probe_requires_current_engine_and_adapter(self) -> None:
        self.assert_upgrade_probe_requires_current_engine_and_adapter()

    def test_powershell_upgrade_probe_requires_current_engine_and_adapter(self) -> None:
        self.assert_upgrade_probe_requires_current_engine_and_adapter(self.powershell_fake_onboard_environment())


    def assert_upgrade_refuses_v1_engine(self, powershell=None) -> None:
        source = self.copy_onboard_source()
        scripts = source / "scripts"
        engine = scripts / "sbtd_upgrade.py"
        # 95a6880 advertised v1 despite lacking the current native guards.
        # Exercise the admission boundary without running the historical writer.
        engine.write_text("INSTALLER_WRITE_CONTRACT = 1\n", encoding="utf-8")
        plan = str(self.root / "plan.json")
        receipt = str(self.root / "receipt.json")
        verify = ("--phase=verify", "--plan", plan, "--json")
        recovery = ("--phase=plan", "--upgrade-plan", plan, "--upgrade-receipt", receipt)
        for mode, args in (("upgrade", verify), ("recovery", recovery), ("upgrade", ("--help",))):
            with self.subTest(read_only=mode, args=args):
                self.log_path.unlink(missing_ok=True)
                forwarded = self.run_workflow_mode(mode, *args, source_root=source, powershell=powershell)
                self.assertEqual(forwarded.returncode, 0, forwarded.stderr)
                self.assertEqual(self.modes(), [mode])

        writes = (
            ("upgrade", ("--phase", "plan", "--scope", plan, "--backup-root", str(self.root))),
            ("upgrade", ("--phase", "apply", "--plan", plan, "--confirm-plan", "fixture", "--yes")),
            ("upgrade", (*verify, "--probe", "--yes")),
            ("recovery", (*recovery, "--output", str(self.root / "recovery.json"))),
            ("recovery", ("--phase=apply", "--upgrade-recovery-plan", plan, "--confirm-recovery", "fixture", "--yes")),
        )
        for mode, args in writes:
            with self.subTest(refused=mode, args=args):
                self.log_path.unlink(missing_ok=True)
                refused = self.run_workflow_mode(mode, *args, source_root=source, powershell=powershell)
                self.assertNotEqual(refused.returncode, 0, refused.stdout)
                self.assertIn("not compatible with this action", refused.stderr)
                self.assertFalse(self.log_path.exists())

        shutil.copyfile(SOURCE_ROOT / "scripts" / engine.name, engine)
        for mode, args in writes:
            with self.subTest(current=mode, args=args):
                self.log_path.unlink(missing_ok=True)
                forwarded = self.run_workflow_mode(mode, *args, source_root=source, powershell=powershell)
                self.assertEqual(forwarded.returncode, 0, forwarded.stderr)
                self.assertEqual(self.modes(), [mode])

    def test_bash_upgrade_refuses_v1_engine_before_writes(self) -> None:
        self.assert_upgrade_refuses_v1_engine()

    def test_powershell_upgrade_refuses_v1_engine_before_writes(self) -> None:
        self.assert_upgrade_refuses_v1_engine(self.powershell_fake_onboard_environment())

    def assert_recovery_requires_current_writer(
        self, powershell: tuple[str, dict[str, str]] | None = None,
    ) -> None:
        source = self.copy_onboard_source()
        scripts = source / "scripts"
        fallback = self.root / "fallback-scripts"
        fallback.mkdir()
        environment = self.env if powershell is None else powershell[1]
        environment.update(PYTHONSAFEPATH="1", PYTHONPATH=str(fallback))
        for name in ("onboard.py", "sbtd_recovery.py", "sbtd_upgrade_cli.py", "sbtd_upgrade.py"):
            shutil.copyfile(SOURCE_ROOT / "scripts" / name, scripts / name)
            shutil.copyfile(scripts / name, fallback / name)

        plan = str(self.root / "plan.json")
        receipt = str(self.root / "receipt.json")
        output = str(self.root / "recovery.json")
        migration_apply = ("--phase=apply", "--plan", plan, "--confirm-recovery", "fixture")
        upgrade_apply = ("--phase", "apply", f"--upgrade-recovery-plan={plan}",
                         "--confirm-recovery", "fixture")
        upgrade_plan = ("--phase=plan", "--upgrade-plan", plan, "--upgrade-receipt", receipt)
        for name, writes, read_only in (
            ("sbtd_recovery.py", (migration_apply,), ("--phase=plan", "--manifest", plan)),
            ("sbtd_upgrade_cli.py", (upgrade_apply, (*upgrade_plan, "--output", output)), upgrade_plan),
            ("sbtd_upgrade.py", (upgrade_apply, (*upgrade_plan, f"--output={output}")), upgrade_plan),
        ):
            with self.subTest(old_module=name):
                path = scripts / name
                path.write_text("raise AssertionError('historical writer must not start')\n", encoding="utf-8")
                for args in writes:
                    self.log_path.unlink(missing_ok=True)
                    refused = self.run_workflow_mode(
                        "recovery", *args, source_root=source, powershell=powershell,
                    )
                    self.assertNotEqual(refused.returncode, 0, refused.stdout)
                    self.assertIn("not compatible with this action", refused.stderr)
                    self.assertFalse(self.log_path.exists())
                observed = self.run_workflow_mode(
                    "recovery", *read_only, source_root=source, powershell=powershell,
                )
                self.assertEqual(observed.returncode, 0, observed.stderr)
                self.assertEqual(self.modes(), ["recovery"])
                shutil.copyfile(fallback / name, path)
                for args in writes:
                    self.log_path.unlink()
                    forwarded = self.run_workflow_mode(
                        "recovery", *args, source_root=source, powershell=powershell,
                    )
                    self.assertEqual(forwarded.returncode, 0, forwarded.stderr)
                    self.assertEqual(self.modes(), ["recovery"])

    def test_bash_recovery_requires_current_writer(self) -> None:
        self.assert_recovery_requires_current_writer()

    def test_powershell_recovery_requires_current_writer(self) -> None:
        self.assert_recovery_requires_current_writer(self.powershell_fake_onboard_environment())


    def assert_current_validator_handles_cleanup(
        self, powershell: tuple[str, dict[str, str]] | None = None,
    ) -> None:
        from tests.test_sbtd_cleanup_legacy import require_private_directory

        env = self.env if powershell is None else powershell[1]
        self.write_executable(
            self.bin_dir / ("python3" if powershell is None else "python"),
            '#!/bin/sh\nexec "$REAL_PYTHON" "$@"\n',
        )
        config = Path(env["HOME"]) / ".claude.json"
        original = b'{"mcpServers":{"gitnexus":{"command":"gitnexus"},"browser":{"command":"npx"}}}'
        config.write_bytes(original)
        vault = require_private_directory(self.root / "cleanup-vault", create=True)
        planned = self.run_workflow_mode(
            "cleanup-legacy", "--phase", "plan", "--projects-root", str(self.project_root),
            "--backup-root", str(vault), "--global-skills-dir", str(self.root / "skills"), "--json",
            powershell=powershell,
        )
        self.assertEqual(planned.returncode, 0, planned.stderr or planned.stdout)
        plan = json.loads(planned.stdout)
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(config.read_bytes(), original)
        args = ("--phase=apply", "--plan", plan["cleanup_legacy"]["plan_path"], "--json")
        refused = self.run_workflow_mode("cleanup-legacy", *args, powershell=powershell)
        self.assertEqual((refused.returncode, json.loads(refused.stdout)["status"]), (2, "blocked"))
        self.assertEqual(config.read_bytes(), original)
        applied = self.run_workflow_mode(
            "cleanup-legacy", *args, "--confirm-cleanup", plan["plan_id"], powershell=powershell,
        )
        self.assertEqual(applied.returncode, 0, applied.stderr or applied.stdout)
        self.assertEqual(json.loads(applied.stdout)["status"], "cleaned")
        self.assertEqual(json.loads(config.read_bytes()), {"mcpServers": {"browser": {"command": "npx"}}})

    def test_bash_forwards_confirmed_cleanup_to_current_validator(self) -> None:
        self.assert_current_validator_handles_cleanup()

    def test_powershell_forwards_confirmed_cleanup_to_current_validator(self) -> None:
        self.assert_current_validator_handles_cleanup(self.powershell_fake_onboard_environment())

    def test_bash_gates_workflows_by_phase_and_probe(self) -> None:
        self.assert_workflow_source_gate()

    def test_powershell_gates_workflows_by_phase_and_probe(self) -> None:
        self.assert_workflow_source_gate(powershell=self.powershell_fake_onboard_environment())

    def test_migration_and_recovery_forward_without_installer_side_effects(
        self,
    ) -> None:
        for mode in ("migration", "recovery"):
            with self.subTest(mode=mode):
                self.log_path.write_text("", encoding="utf-8")
                self.args_log_path.write_text("", encoding="utf-8")
                completed = self.run_workflow_mode(
                    mode,
                    "--phase",
                    "plan" if mode == "recovery" else "cleanup",
                    "--confirm-recovery" if mode == "recovery" else "--confirm-cleanup",
                    "abc123",
                    "--json",
                )

                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(completed.stderr, "")
                self.assertEqual(
                    completed.stdout,
                    '{"mode":"' + mode + '","status":"forwarded"}\n',
                )
                self.assertEqual(self.modes(), [mode])
                forwarded = self.invocation_args()[-1]
                self.assertIn(f"onboard.py {mode}", forwarded)
                self.assertIn("--json", forwarded)
                self.assertNotIn("--source-root", forwarded)

    def test_workflow_forwarding_supports_equals_source_root_and_exit_code(
        self,
    ) -> None:
        self.env["FAKE_FORWARD_RC"] = "3"
        completed = subprocess.run(
            (
                "/bin/bash",
                str(INSTALL_SH),
                "migration",
                f"--source-root={SOURCE_ROOT}",
                "--phase",
                "plan",
                "--json",
            ),
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
        )

        self.assertEqual(completed.returncode, 3, completed.stderr)
        self.assertEqual(
            completed.stdout, '{"mode":"migration","status":"forwarded"}\n'
        )
        forwarded = self.invocation_args()[-1]
        self.assertIn("onboard.py migration", forwarded)
        self.assertNotIn("--source-root", forwarded)

    def test_bash_workflow_mode_requires_lowercase(self) -> None:
        completed = self.run_workflow_mode("MIGRATION", "--phase", "plan")

        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse(self.log_path.exists())

    def test_startup_banner_displays_kuno_welcome_panel_after_blank_line(self) -> None:
        completed = self.run_installer(projects_only=True)

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        left_width = 42
        right_width = 46
        title = "─── SBTD Workflow Installer "
        logos = (
            "██╗  ██╗██╗   ██╗███╗   ██╗ ██████╗",
            "██║ ██╔╝██║   ██║████╗  ██║██╔═══██╗",
            "█████╔╝ ██║   ██║██╔██╗ ██║██║   ██║",
            "██╔═██╗ ██║   ██║██║╚██╗██║██║   ██║",
            "██║  ██╗╚██████╔╝██║ ╚████║╚██████╔╝",
            "╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═══╝ ╚═════╝",
        )
        tips = (
            "Tips",
            "--platform <agent>       Target Agent",
            "--projects-root <paths>  Set project roots",
            "--init-projects <paths>  Project-only mode",
            "--action <init|reset>    Select workflow",
            "--dry-run                Preview changes",
        )
        expected_panel = "\n" + "\n".join(
            (
                "╭" + title + "─" * (left_width + 1 + right_width - len(title)) + "╮",
                *(
                    "│"
                    + logo.center(left_width)
                    + "│"
                    + ("  " + tip).ljust(right_width)
                    + "│"
                    for logo, tip in zip(logos, tips)
                ),
                "╰" + "─" * left_width + "┴" + "─" * right_width + "╯",
            )
        )

        self.assertTrue(completed.stdout.startswith(expected_panel + "\n"))
        self.assertEqual(
            {len(line) for line in expected_panel.splitlines()[1:]},
            {91},
        )

    def test_color_detection_does_not_shadow_no_color_environment(self) -> None:
        source = INSTALL_SH.read_text(encoding="utf-8")

        self.assertIn("NO_COLOR_REQUESTED=0", source)
        self.assertIn('"$NO_COLOR_REQUESTED" -eq 0', source)
        self.assertIn('-z "${NO_COLOR:-}"', source)
        self.assertNotIn("\nNO_COLOR=0\n", source)

    def test_closed_stdin_supports_help_and_noninteractive_project_mode(self) -> None:
        invocations = (
            ("/bin/bash", str(INSTALL_SH), "--help"),
            (
                "/bin/bash",
                str(INSTALL_SH),
                "--platform",
                "codex",
                "--source-root",
                str(SOURCE_ROOT),
                "--init-projects",
                str(self.project_root),
                "--no-mcp",
                "--yes",
                "--no-color",
            ),
        )

        for invocation in invocations:
            with self.subTest(invocation=invocation):
                completed = subprocess.run(
                    (
                        "/bin/bash",
                        "-c",
                        'exec 0<&-; exec "$@"',
                        "_",
                        *invocation,
                    ),
                    check=False,
                    capture_output=True,
                    text=True,
                    env=self.env,
                    timeout=30,
                )

                self.assertEqual(
                    completed.returncode,
                    0,
                    completed.stderr or completed.stdout,
                )
                self.assertNotIn("Bad file descriptor", completed.stderr)
        self.assertNotIn("--skip-project-agents", self.invocation_args())

    def test_existing_target_cli_is_checked_before_general_preflight(self) -> None:
        (self.state_dir / "npm").touch()
        (self.state_dir / "agent").touch()

        completed = self.run_installer()

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        modes = self.modes()
        self.assertEqual(modes[0], "check-agent-cli")
        self.assertLess(modes.index("check-agent-cli"), modes.index("check"))
        self.assertNotIn("ensure-npm", modes)
        self.assertNotIn("install-agent-cli", modes)

    def test_reset_uses_the_same_early_target_agent_gate(self) -> None:
        for state in ("npm", "agent", "external-missing"):
            (self.state_dir / state).touch()

        skills = self.root / "selected-skills"
        completed = self.run_installer(action="reset", global_skills_dir=skills)

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        modes = self.modes()
        self.assertEqual(modes[0], "check-agent-cli")
        self.assertLess(modes.index("check-agent-cli"), modes.index("check"))
        self.assertNotIn("install-external-skills", modes)
        self.assertNotIn("install-caveman", modes)
        reset_args = next(line for line in self.invocation_args() if line.split()[1:2] == ["reset"])
        self.assertIn(f"--global-skills-dir {skills}", reset_args)

    def test_final_plan_forwards_selected_action_before_separate_execution(self) -> None:
        for action, dry_run in (("init", False), ("reset", False), ("reset", True)):
            with self.subTest(action=action, dry_run=dry_run):
                self.log_path.write_text("", encoding="utf-8")
                self.args_log_path.write_text("", encoding="utf-8")

                completed = self.run_installer(action=action, dry_run=dry_run)

                self.assertEqual(
                    completed.returncode, 0, completed.stderr or completed.stdout
                )
                invocations = [line.split() for line in self.invocation_args()]
                plan = next(args for args in reversed(invocations) if args[1:2] == ["plan"])
                self.assertEqual(plan.count("--action"), 1)
                self.assertEqual(plan[plan.index("--action") + 1], action)
                self.assertNotIn("--no-mcp", plan)
                self.assertIn(
                    "MCP configuration skipped by --no-mcp.", completed.stdout
                )
                modes = self.modes()
                self.assertLess(modes.index("plan"), modes.index("check"))
                if dry_run:
                    self.assertNotIn(action, modes)
                    self.assertIn("Dry run: skipped onboard reset writes.", completed.stdout)
                else:
                    execution = next(
                        args for args in invocations if args[1:2] == [action]
                    )
                    self.assertNotIn("--action", execution)
                    self.assertEqual(execution[-1], "--yes")
                    self.assertNotIn("--no-mcp", execution)
                    self.assertEqual(invocations[modes.index(action) - 1], plan)

    def test_bash_plan_action_capability_rejects_legacy_source_before_actions(self) -> None:
        source = self.make_legacy_plan_action_source()
        help_completed = subprocess.run(
            [sys.executable, "-B", str(source / "scripts/onboard.py"), "plan", "--help"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(help_completed.returncode, 0, help_completed.stderr)

        for action in ("init", "reset"):
            with self.subTest(action=action):
                for path in (self.log_path, self.args_log_path, self.capability_log_path):
                    path.unlink(missing_ok=True)
                completed = self.run_installer(
                    action=action, dry_run=True, source_root=source
                )

                self.assertNotEqual(completed.returncode, 0)
                combined = completed.stdout + completed.stderr
                self.assertIn("--source-root", combined)
                self.assertFalse(self.log_path.exists())
                self.assertFalse(self.args_log_path.exists())
                self.assertEqual(list(self.project_root.iterdir()), [])
                self.assertIn(
                    str(source / "scripts/onboard.py"),
                    self.capability_log_path.read_text(encoding="utf-8"),
                )

        for path in (self.log_path, self.args_log_path, self.capability_log_path):
            path.unlink(missing_ok=True)
        for state in ("npm", "agent"):
            (self.state_dir / state).touch()
        # An empty, unrelated project module must not replace the probe's stdlib pathlib.
        (self.project_root / "pathlib.py").touch()
        completed = self.run_installer(action="reset", dry_run=True, cwd=self.project_root)

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("plan", self.modes())
        self.assertNotIn("reset", self.modes())
        self.assertIn(
            str(SOURCE_ROOT / "scripts/onboard.py"),
            self.capability_log_path.read_text(encoding="utf-8"),
        )

    def assert_menu_preflight_is_conditional(self, run) -> None:
        source = self.make_source_without_menu_preflight()
        (self.state_dir / "agent").touch()
        for options in (
            {"no_mcp": True}, {"no_mcp": False, "user_input": "\n"},
            {"no_mcp": False, "user_input": "1\n", "dry_run": True},
        ):
            with self.subTest(options=options):
                completed = run(source_root=source, **options)
                self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.log_path.unlink()
        completed = run(source_root=source, no_mcp=False, user_input="1\n")
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("installer_mcp_preflight()", completed.stderr)
        self.assertNotIn("mcp add", completed.stdout)

        # Skipping the menu does not make a stale setup writer safe to run.
        self.log_path.unlink(missing_ok=True)
        observer = source / "scripts/sbtd_onboard_retirement.py"
        observer.write_text("INSTALLER_WRITE_CONTRACT = 1\n", encoding="utf-8")
        refused = run(source_root=source, no_mcp=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("not compatible with this action", refused.stderr)
        self.assertFalse(self.log_path.exists())

    def test_bash_menu_preflight_is_conditional(self) -> None:
        self.assert_menu_preflight_is_conditional(self.run_installer)

    def test_project_only_rejects_pre_retirement_source(self) -> None:
        completed = self.run_installer(projects_only=True, source_root=self.make_legacy_plan_action_source())
        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse(self.log_path.exists())
        self.assertTrue(self.capability_log_path.is_file())

    def assert_required_setup_inputs_before_optional_writes(self, run) -> None:
        source = self.copy_onboard_source()
        for relative, options, reason in (
            ("scripts/sbtd_retirement.py", {"rootless": True}, "sbtd_retirement.py"),
            ("scripts/sbtd_launcher_retirement.py", {"rootless": True}, "sbtd_launcher_retirement.py"),
            ("scripts/sbtd_launcher_retirement.py", {"projects_only": True}, "sbtd_launcher_retirement.py"),
            ("assets/external-skills/stable/MANIFEST.json", {"rootless": True},
             "cannot read stable External Skills manifest"),
        ):
            with self.subTest(relative=relative, options=options):
                self.log_path.unlink(missing_ok=True)
                target = source / relative
                original = target.read_bytes()
                if target.suffix == ".json":
                    target.write_text("{", encoding="utf-8")
                else:
                    target.unlink()
                try:
                    completed = run(source_root=source, no_mcp=False, user_input="1\n", **options)
                finally:
                    target.write_bytes(original)
                self.assertNotEqual(completed.returncode, 0, completed.stdout)
                self.assertIn(reason, completed.stderr)
                self.assertFalse((self.state_dir / "npm").exists())
                self.assertFalse((self.state_dir / "agent").exists())
                self.assertNotIn("mcp add", completed.stdout)
                self.assertFalse((self.project_root / ".gitignore").exists())

    def test_bash_required_setup_inputs_precede_cli_or_mcp_writes(self) -> None:
        self.assert_required_setup_inputs_before_optional_writes(self.run_installer)

    def assert_legacy_external_identity_precedes_optional_writes(self, run) -> None:
        skills = self.root / "selected-skills"
        original = b"---\nname: user-owned\n---\nPreserve this different Skill.\n"
        legacy = skills / "diagnose" / "SKILL.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(original)
        (self.state_dir / "playwright-applicable").touch()
        for action in ("init", "reset"):
            with self.subTest(action=action):
                self.log_path.unlink(missing_ok=True)
                completed = run(action=action, global_skills_dir=skills, no_mcp=False, user_input="1\n")
                self.assertNotEqual(completed.returncode, 0, completed.stdout)
                self.assertIn("legacy Skill identity conflict: expected diagnose, found user-owned", completed.stderr)
                self.assertEqual(self.modes(), ["check-agent-cli", "check-projects", "plan"])
                self.assertFalse((self.state_dir / "agent").exists())
                self.assertFalse((self.state_dir / "npm").exists())
                self.assertNotIn("mcp add", completed.stdout)
                self.assertEqual(legacy.read_bytes(), original)
                self.assertFalse((skills / "diagnosing-bugs").exists())

        self.log_path.unlink()
        project_only = run(projects_only=True, global_skills_dir=skills)
        self.assertEqual(project_only.returncode, 0, project_only.stderr or project_only.stdout)
        self.assertIn("install-playwright-cli", self.modes())
        self.assertEqual(legacy.read_bytes(), original)

    def test_bash_legacy_external_identity_precedes_optional_writes(self) -> None:
        self.assert_legacy_external_identity_precedes_optional_writes(self.run_installer)

    def assert_retired_skill_overlap_before_optional_writes(self, run) -> None:
        skills = self.root / "skills"
        # Select a project inside the retired Skill, not a global rules
        # destination that the rules/Skills disjointness check rejects first.
        self.project_root = skills / "caveman"
        self.project_root.mkdir(parents=True)
        completed = run(no_mcp=False, user_input="1\n", global_skills_dir=skills)
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("overlaps a retired Skill", completed.stderr)
        self.assertEqual(self.modes(), ["check-agent-cli", "check-projects", "plan"])
        self.assertNotIn("init", self.modes())
        self.assertEqual(list(skills.rglob("*")), [self.project_root])
        self.assertFalse((self.state_dir / "agent").exists())
        self.assertNotIn("mcp add", completed.stdout)

    def test_bash_retired_skill_overlap_precedes_cli_or_mcp_writes(self) -> None:
        self.assert_retired_skill_overlap_before_optional_writes(self.run_installer)

    def assert_project_fence_precedes_optional_writes(self, run, environment) -> None:
        from tests.test_sbtd_retirement import RC2_GRAFT_FENCE

        rules = self.project_root / "AGENTS.md"
        original = b"Keep these project rules.\n\n" + RC2_GRAFT_FENCE
        rules.write_bytes(original)
        (self.state_dir / "playwright-applicable").touch()
        environment["FAKE_RESET_REAL_PLAN"] = "1"
        mcp_log = self.root / "unexpected-mcp-add"
        environment["FAKE_CODEX_LOG"] = str(mcp_log)
        self.write_executable(
            self.bin_dir / "codex",
            '#!/bin/sh\nif [ "$1 $2" = "mcp add" ]; then printf "%s\\n" "$*" >> "$FAKE_CODEX_LOG"; fi\n',
        )

        for mode in ("init", "init-projects", "reset"):
            with self.subTest(mode=mode):
                self.log_path.unlink(missing_ok=True)
                completed = run(
                    action="reset" if mode == "reset" else "init", projects_only=mode == "init-projects",
                    skip_project_agents=False, no_mcp=False, user_input="1\n",
                )
                self.assertNotEqual(completed.returncode, 0, completed.stdout)
                self.assertIn("Refusing to replace project AGENTS.md", completed.stderr)
                self.assertTrue(set(self.modes()) <= {"check-agent-cli", "check-projects", "plan"})
                self.assertFalse(mcp_log.exists())
                self.assertFalse((self.state_dir / "agent").exists())
                self.assertFalse((self.state_dir / "npm").exists())
                self.assertEqual(list(self.project_root.iterdir()), [rules])
                self.assertEqual(rules.read_bytes(), original)

        self.log_path.unlink()
        skipped = run(action="reset", skip_project_agents=True)
        self.assertEqual(skipped.returncode, 0, skipped.stderr or skipped.stdout)
        self.assertIn("install-playwright-cli", self.modes())
        self.assertIn("reset", self.modes())
        self.assertEqual(rules.read_bytes(), original)

    def test_bash_project_fence_precedes_optional_writes(self) -> None:
        self.assert_project_fence_precedes_optional_writes(self.run_installer, self.env)

    def test_agent_platform_is_forwarded_to_onboarding_operations(
        self,
    ) -> None:
        (self.state_dir / "npm").touch()
        (self.state_dir / "agent").touch()

        completed = self.run_installer(platform="claude")

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        init_invocation = next(
            arguments
            for arguments in self.invocation_args()
            if arguments.split()[1] == "init"
        )
        args = init_invocation.split()
        self.assertIn("--platform", args)
        self.assertEqual(args[args.index("--platform") + 1], "claude")

    def test_init_projects_skips_all_global_checks_and_installers(self) -> None:
        completed = self.run_installer(projects_only=True)

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        modes = self.modes()
        self.assertIn("check-projects", modes)
        self.assertIn("init-projects", modes)
        self.assertNotIn("check-agent-cli", modes)
        self.assertNotIn("check", modes)
        self.assertNotIn("ensure-npm", modes)
        self.assertNotIn("install-agent-cli", modes)
        self.assertNotIn("install-external-skills", modes)
        self.assertNotIn("install-graft", modes)

    def test_yes_without_projects_root_is_global_only(self) -> None:
        home = self.root / "global-only-home"
        home.mkdir()
        environment = {**self.env, "HOME": str(home), "USERPROFILE": str(home)}
        self.ensure_selected_native_root(environment, "codex")
        completed = subprocess.run(
            [
                "/bin/bash", str(INSTALL_SH),
                "--platform", "codex", "--source-root", str(SOURCE_ROOT),
                "--yes", "--action", "init", "--no-mcp", "--no-color",
            ],
            cwd=self.project_root,
            input="",
            capture_output=True,
            text=True,
            env=environment,
            timeout=30,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("Project roots: <none>", completed.stdout)
        self.assertIn("Project AGENTS: skip", completed.stdout)
        self.assertNotIn("check-projects", self.modes())
        self.assertTrue(all("--projects-root" not in args for args in self.invocation_args()))
        self.assertFalse((self.project_root / "AGENTS.md").exists())
        self.assertFalse((self.project_root / ".gitignore").exists())

    def test_yes_installs_optional_project_tool_without_prompting(self) -> None:
        (self.state_dir / "playwright-applicable").touch()

        completed = self.run_installer(projects_only=True)

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("install-playwright-cli", self.modes())

    def test_init_projects_react_bits_choice_reads_original_user_input(self) -> None:
        (self.state_dir / "react-bits-applicable").touch()

        completed = subprocess.run(
            (
                "/bin/bash",
                str(INSTALL_SH),
                "--source-root",
                str(SOURCE_ROOT),
                "--init-projects",
                str(self.project_root),
                "--no-mcp",
                "--yes",
                "--no-color",
            ),
            input="1\n1\n",
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=3,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("React Bits decision", completed.stderr)
        self.assertNotIn("Invalid choice.", completed.stderr)

    def test_paid_react_bits_skill_is_moved_to_project_agent_skills(self) -> None:
        (self.state_dir / "react-bits-applicable").touch()
        self.env["REACTBITS_LICENSE_KEY"] = "test-license-key"
        self.write_executable(
            self.bin_dir / "npx",
            """
            #!/bin/sh
            target="."
            while [ "$#" -gt 0 ]; do
              if [ "$1" = "--path" ]; then
                target="$2"
                shift 2
                continue
              fi
              shift
            done
            mkdir -p "$target"
            printf '%s\n' 'new react bits skill' > "$target/SKILL.md"
            """,
        )
        target = (
            self.project_root / ".agents" / "skills" / "react-bits-pro" / "SKILL.md"
        )
        target.parent.mkdir(parents=True)
        target.write_text("old react bits skill\n", encoding="utf-8")

        completed = subprocess.run(
            (
                "/bin/bash",
                str(INSTALL_SH),
                "--source-root",
                str(SOURCE_ROOT),
                "--init-projects",
                str(self.project_root),
                "--no-mcp",
                "--yes",
                "--no-color",
            ),
            input="1\ny\n3\n",
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=3,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertEqual(target.read_text(encoding="utf-8"), "new react bits skill\n")
        self.assertFalse((self.project_root / "SKILL.md").exists())
        self.assertEqual(list(target.parent.glob("SKILL.md.*")), [])

    def test_omitted_projects_root_prompts_for_and_forwards_multiple_absolute_paths(
        self,
    ) -> None:
        (self.state_dir / "npm").touch()
        (self.state_dir / "agent").touch()
        projects_csv = f"{self.project_root},{self.project_root_two}"
        canonical_projects_csv = (
            f"{self.project_root.resolve()},{self.project_root_two.resolve()}"
        )

        self.ensure_selected_native_root(self.env, "codex")
        completed = subprocess.run(
            (
                "/bin/bash",
                str(INSTALL_SH),
                "--platform",
                "codex",
                "--source-root",
                str(SOURCE_ROOT),
                "--action",
                "init",
                "--skip-project-agents",
                "--no-mcp",
                "--no-color",
            ),
            input=f"n\n{projects_csv}\ny\n",
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        init_invocation = next(
            line for line in self.invocation_args() if line.split()[1:2] == ["init"]
        )
        self.assertIn(f"--projects-root {canonical_projects_csv}", init_invocation)

    def test_bash_public_flags_use_plural_projects_contract(self) -> None:
        completed = subprocess.run(
            ("/bin/bash", str(INSTALL_SH), "--help"),
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--projects-root", completed.stdout)
        self.assertIn("--init-projects", completed.stdout)
        self.assertNotIn("--project-root", completed.stdout)
        self.assertNotIn("--skills-scope", completed.stdout)
        self.assertNotIn("--project-skills-dir", completed.stdout)
        self.assertNotIn("--trellis", completed.stdout)
        self.assertIn(
            "Skip the generic MCP menu. Not forwarded to Onboard.",
            completed.stdout,
        )
        self.assertNotIn("graft", completed.stdout.lower())
        self.assertNotIn("graft", INSTALL_SH.read_text(encoding="utf-8").lower())

    def powershell_environment(self) -> tuple[str, dict[str, str]]:
        runtime = os.environ.get("SBTD_TEST_PWSH") or shutil.which("pwsh")
        if runtime is None:
            self.skipTest("PowerShell runtime is not available")
        home = self.root / "powershell-home"
        home.mkdir()
        environment = {
            **self.env,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "XDG_DATA_HOME": str(home / "data"),
            "DOTNET_CLI_HOME": str(home),
            "POWERSHELL_TELEMETRY_OPTOUT": "1",
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }
        return runtime, environment

    def test_powershell_rejects_unknown_parameters_before_help(self) -> None:
        runtime, environment = self.powershell_environment()
        command = [
            runtime,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(INSTALL_PS1),
            "-Help",
        ]
        valid = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            timeout=30,
            check=False,
        )
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertIn(
            "Skip the installer's generic MCP menu. Not forwarded to Onboard.",
            valid.stdout,
        )
        self.assertNotIn("graft", valid.stdout.lower())
        for extra in (
            ["-GraftRetireLegacy"],
            ["-GraftLegacyBindings", "unused.json"],
        ):
            with self.subTest(extra=extra):
                rejected_graft = subprocess.run(
                    [*command, *extra],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=environment,
                    timeout=30,
                    check=False,
                )
                self.assertNotEqual(
                    rejected_graft.returncode,
                    0,
                    "Retired parameter was silently accepted",
                )
        rejected = subprocess.run(
            [*command, "-TrellisUser", "synthetic"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            timeout=30,
            check=False,
        )
        self.assertNotEqual(
            rejected.returncode, 0, "Retired parameter was silently accepted"
        )

    def assert_project_only_imports_selected_package_under_safepath(self, run, environment) -> None:
        # The runpy bootstrap must choose the selected package without
        # removing unrelated dependencies from the interpreter search path.
        fallback = self.root / "fallback-scripts"
        fallback.mkdir()
        (fallback / "onboard_arguments.py").write_text(
            "raise AssertionError('wrong package argument parser')\n", encoding="utf-8",
        )
        environment.update(PYTHONSAFEPATH="1", PYTHONPATH=str(fallback))
        result = run(projects_only=True, skip_project_agents=False)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(self.modes(), ["check-projects", "check-projects", "init-projects", "check-projects"])
        self.assertNotIn("wrong package argument parser", result.stderr)

    def test_bash_project_only_imports_selected_package_under_safepath(self) -> None:
        self.assert_project_only_imports_selected_package_under_safepath(self.run_installer, self.env)

    def test_powershell_project_only_installs_assets_without_global_commands(
        self,
    ) -> None:
        runtime, environment = self.powershell_environment()
        for name in ("python", "python3"):
            self.write_executable(
                self.bin_dir / name,
                '#!/bin/sh\nexec "$REAL_PYTHON" "$@"\n',
            )
        forbidden = self.root / "forbidden-global-commands"
        environment["FORBIDDEN_COMMANDS"] = str(forbidden)
        fallback = self.root / "fallback-scripts"
        fallback.mkdir()
        (fallback / "onboard_arguments.py").write_text(
            "raise AssertionError('wrong package argument parser')\n", encoding="utf-8",
        )
        environment.update(PYTHONSAFEPATH="1", PYTHONPATH=str(fallback))
        for name in (
            "npm",
            "npx",
            "codex",
            "omp",
            "trellis",
            "gitnexus",
            "rtk",
            "maestro",
        ):
            body = '#!/bin/sh\nprintf invoked >> "$FORBIDDEN_COMMANDS"\nexit 99\n'
            if name == "npm":
                body = (
                    "#!/bin/sh\n"
                    'if [ "$1" = "root" ] && [ "$2" = "-g" ]; then\n'
                    '  mkdir -p "$FAKE_STATE_DIR/npm-global"\n'
                    '  printf "%s\\n" "$FAKE_STATE_DIR/npm-global"\n'
                    "  exit 0\n"
                    "fi\n"
                    'printf invoked >> "$FORBIDDEN_COMMANDS"\n'
                    "exit 99\n"
                )
            self.write_executable(self.bin_dir / name, body)
        completed = subprocess.run(
            [
                runtime,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(INSTALL_PS1),
                "-SourceRoot",
                str(SOURCE_ROOT),
                "-Platform",
                "codex",
                "-InitProjects",
                str(self.project_root),
                "-NoMcp",
                "-NoColor",
                "-Yes",
            ],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            (self.project_root / "AGENTS.md").read_bytes(),
            (SOURCE_ROOT / "templates/agents/AGENTS.project.md").read_bytes(),
        )
        self.assertTrue((self.project_root / ".gitignore").is_file())
        self.assertFalse(forbidden.exists())
        self.assertFalse((Path(environment["HOME"]) / ".codex").exists())
        self.assertFalse((Path(environment["HOME"]) / ".omp").exists())

    def scaffold_conflict_environment(self) -> dict[str, str]:
        home = self.root / "preflight-home"
        home.mkdir()
        (home / ".codex").mkdir()
        external = self.root / "preserved-ignore"
        external.write_text("preserve\n", encoding="utf-8")
        (self.project_root / ".gitignore").symlink_to(external)
        (self.project_root / "package.json").write_text(
            '{"dependencies":{"react":"18.3.1"}}', encoding="utf-8"
        )
        (self.project_root / "components.json").write_text("{}", encoding="utf-8")
        environment = {
            **self.env,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "CODEX_HOME": str(home / ".codex"),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "XDG_DATA_HOME": str(home / "data"),
            "DOTNET_CLI_HOME": str(home),
            "POWERSHELL_TELEMETRY_OPTOUT": "1",
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "MUTATION_LOG": str(self.root / "unexpected-mutation"),
        }
        for name in ("python", "python3"):
            self.write_executable(
                self.bin_dir / name,
                """
                #!/bin/sh
                if [ "$1" = "-B" ]; then shift; fi
                if [ "$1" = "-" ]; then exec "$REAL_PYTHON" -B "$@"; fi
                if [ "$1" = "-IB" ] || [ "$1" = "-ESB" ]; then
                  exec "$REAL_PYTHON" "$@"
                fi
                case "$2" in
                  check|check-projects|check-agent-cli|plan) exec "$REAL_PYTHON" "$@" ;;
                  *) : > "$MUTATION_LOG"; exit 99 ;;
                esac
                """,
            )
        for name in (
            "node",
            "npm",
            "codex",
            "omp",
            "npx",
            "rtk",
            "gitnexus",
            "maestro",
            "git",
        ):
            self.write_executable(
                self.bin_dir / name,
                """
                #!/bin/sh
                if [ "$1" = "--version" ] || [ "$1" = "-v" ]; then printf '22.0.0\\n'; exit 0; fi
                printf '%s\\n' "$0 $*" > "$MUTATION_LOG"
                exit 99
                """,
            )
        return environment

    def test_bash_full_preflight_precedes_global_and_optional_mutations(self) -> None:
        environment = self.scaffold_conflict_environment()
        for mode in ("normal", "project-only"):
            with self.subTest(mode=mode):
                scope = (
                    ["--projects-root", str(self.project_root), "--action", "init"]
                    if mode == "normal"
                    else ["--init-projects", str(self.project_root)]
                )
                completed = subprocess.run(
                    [
                        "/bin/bash",
                        str(INSTALL_SH),
                        "--source-root",
                        str(SOURCE_ROOT),
                        "--platform",
                        "codex",
                        "--no-mcp",
                        "--no-color",
                        "--yes",
                        *scope,
                    ],
                    input="2\nfixture-registry/button\n",
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                self.assertEqual(completed.returncode, 2, completed.stderr)
                mutation_log = Path(environment["MUTATION_LOG"])
                self.assertFalse(
                    mutation_log.exists(),
                    mutation_log.read_text(encoding="utf-8")
                    if mutation_log.exists()
                    else "",
                )
                self.assertTrue((self.project_root / ".gitignore").is_symlink())
                self.assertFalse((self.project_root / "AGENTS.md").exists())
                self.assertEqual(
                    (self.root / "preserved-ignore").read_text(), "preserve\n"
                )

    def test_powershell_full_preflight_precedes_global_and_optional_mutations(
        self,
    ) -> None:
        runtime = os.environ.get("SBTD_TEST_PWSH") or shutil.which("pwsh")
        if runtime is None:
            self.skipTest("PowerShell runtime is not available")
        environment = self.scaffold_conflict_environment()
        for mode in ("normal", "project-only"):
            with self.subTest(mode=mode):
                scope = (
                    ["-ProjectsRoot", str(self.project_root), "-Action", "init"]
                    if mode == "normal"
                    else ["-InitProjects", str(self.project_root)]
                )
                completed = subprocess.run(
                    [
                        runtime,
                        "-NoProfile",
                        "-NonInteractive",
                        "-File",
                        str(INSTALL_PS1),
                        "-SourceRoot",
                        str(SOURCE_ROOT),
                        "-Platform",
                        "codex",
                        "-NoMcp",
                        "-NoColor",
                        "-Yes",
                        *scope,
                    ],
                    env=environment,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                    check=False,
                )
                self.assertEqual(completed.returncode, 2, completed.stderr)
                mutation_log = Path(environment["MUTATION_LOG"])
                self.assertFalse(
                    mutation_log.exists(),
                    mutation_log.read_text(encoding="utf-8")
                    if mutation_log.exists()
                    else "",
                )
                self.assertTrue((self.project_root / ".gitignore").is_symlink())
                self.assertFalse((self.project_root / "AGENTS.md").exists())
                self.assertEqual(
                    (self.root / "preserved-ignore").read_text(), "preserve\n"
                )

    def reset_overlap_fixture(self, environment: dict[str, str]) -> tuple[Path, Path, Path]:
        home = self.root.resolve() / "reset-home"
        home.mkdir()
        skills = self.root.resolve() / "selected-skills"
        config = skills / "diagnosing-bugs" / "private-domain" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_bytes(b'keep = "fixture"\n')
        # Codex rules file lives in the skills tree. An explicit path keeps it
        # out of the plan so the retirement overlap still runs.
        rules = home / "explicit-rules" / "AGENTS.md"
        rules.parent.mkdir()
        for name in ("OMP_PROFILE", "PI_PROFILE", "PI_CONFIG_DIR", "PI_CODING_AGENT_DIR"):
            environment.pop(name, None)
        environment.update(
            HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(config.parent),
            AGENT_SKILLS_DIR=str(home / "unselected-skills"), FAKE_RESET_REAL_PLAN="1",
        )
        for state in ("external-missing", "playwright-applicable"):
            (self.state_dir / state).touch()
        return skills, config, rules

    def assert_reset_overlap_blocked(
        self, completed: subprocess.CompletedProcess[str], config: Path,
    ) -> None:
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("overlaps installation directory", completed.stdout, completed.stderr or completed.stdout)
        self.assertEqual(self.modes(), ["check-agent-cli", "check-projects", "plan"])
        self.assertEqual(config.read_bytes(), b'keep = "fixture"\n')
        self.assertFalse((self.project_root / ".gitignore").exists())

    def test_bash_reset_checks_overlap_before_repairs(self) -> None:
        skills, config, rules = self.reset_overlap_fixture(self.env)
        completed = self.run_installer(
            action="reset", global_skills_dir=skills, global_agents_path=rules,
        )
        self.assert_reset_overlap_blocked(completed, config)

    def test_powershell_reset_checks_overlap_before_repairs(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        skills, config, rules = self.reset_overlap_fixture(environment)
        completed = self.run_powershell_installer(
            runtime, environment, action="reset", global_skills_dir=skills,
            global_agents_path=rules,
        )
        self.assert_reset_overlap_blocked(completed, config)

    def assert_init_checks_launcher_before_optional_writes(self, run, environment) -> None:
        skills = self.root / "selected-skills"
        launcher = skills / "sbtd-workflow-onboard/scripts/sbtd_graft_entry.py"
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"Inert rc.2 launcher fixture; do not start.\n")
        config = Path(environment["HOME"]) / ".codex/config.toml"
        config.parent.mkdir()
        registration = (
            '[mcp_servers.fixture]\ncommand = "python"\nargs = '
            + json.dumps([str(launcher), "mcp"]) + "\n"
        ).encode()
        config.write_bytes(registration)
        environment.update(CODEX_HOME=str(config.parent), FAKE_RESET_REAL_PLAN="1")
        (self.state_dir / "playwright-applicable").touch()

        result = run(global_skills_dir=skills, no_mcp=False, user_input="1\n")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("Refusing to withdraw", result.stderr)
        self.assertEqual(self.modes(), ["check-agent-cli", "check-projects", "plan"])
        self.assertFalse((self.state_dir / "agent").exists())
        self.assertEqual(config.read_bytes(), registration)
        self.assertTrue(launcher.is_file())
        self.assertFalse((self.project_root / ".gitignore").exists())

        # A valid installed shell is not in the init replacement set.
        (launcher.parents[1] / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\n")
        result = run(global_skills_dir=skills)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("install-playwright-cli", self.modes())
        self.assertEqual(config.read_bytes(), registration)
        self.assertTrue(launcher.is_file())

    def test_bash_init_checks_launcher_before_optional_writes(self) -> None:
        self.assert_init_checks_launcher_before_optional_writes(self.run_installer, self.env)

    def test_powershell_init_checks_launcher_before_optional_writes(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_init_checks_launcher_before_optional_writes(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
            environment,
        )

    def assert_claude_menu_checks_selected_destination(self, run, environment) -> None:
        skills = self.root / "skills"
        domain = skills / "diagnosing-bugs" / "claude"
        domain.mkdir(parents=True)
        config = domain / ".claude.json"
        environment["CLAUDE_CONFIG_DIR"] = str(domain)
        # Explicit rules file replaces the native CLAUDE.md target. That file
        # sits inside the skill tree; leaving it in the plan blocks before MCP scope.
        rules = Path(environment["HOME"]) / "explicit-rules" / "AGENTS.md"
        rules.parent.mkdir(parents=True, exist_ok=True)
        marker = self.root / "claude-mcp-write"
        environment["CLAUDE_MCP_LOG"] = str(marker)
        self.write_executable(
            self.bin_dir / "claude",
            '#!/bin/sh\nif [ "$1 $2" = "mcp add" ]; then : > "$CLAUDE_MCP_LOG"; fi\nexit 0\n',
        )
        for state in ("npm", "agent"):
            (self.state_dir / state).touch()
        for action in ("init", "reset"):
            with self.subTest(action=action):
                result = run(
                    action=action, platform="claude", global_skills_dir=skills,
                    global_agents_path=rules, no_mcp=False, user_input="1\n",
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(repr(str(config)), result.stdout + result.stderr)
                self.assertIn("overlaps installation", result.stdout + result.stderr)
                self.assertFalse(marker.exists())
                self.assertFalse(config.exists())

        (domain.parent / "SKILL.md").write_bytes(b"---\nname: diagnosing-bugs\n---\n")
        result = run(
            platform="claude", global_skills_dir=skills, global_agents_path=rules,
            no_mcp=False, user_input="1\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertTrue(marker.is_file())

    def test_bash_claude_menu_checks_selected_destination(self) -> None:
        self.assert_claude_menu_checks_selected_destination(self.run_installer, self.env)

    def test_powershell_claude_menu_checks_selected_destination(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_claude_menu_checks_selected_destination(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
            environment,
        )

    def _link_directory(self, link: Path, target: Path) -> None:
        link.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                check=True, capture_output=True,
            )
            return
        link.symlink_to(target, target_is_directory=True)

    def menu_overlap_fixture(
        self, environment: dict[str, str], name: str = "diagnosing-bugs",
    ) -> tuple[Path, Path]:
        # The default MCP target resolves into a real Skill directory.
        # HOME and the authorized rules/vault stay outside that directory.
        skills = self.root / f"menu-skills-{name}"
        home = self.root / f"menu-home-{name}"
        home.mkdir()
        omp = skills / name / "menu-config"
        omp.mkdir(parents=True)
        self._link_directory(home / ".omp", omp)
        active = self.root / f"selected-omp-{name}" / "agent"
        active.mkdir(parents=True)
        for key in ("OMP_PROFILE", "PI_PROFILE", "PI_CONFIG_FILES", "PI_CONFIG_DIR"):
            environment.pop(key, None)
        environment.update(
            HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
            PI_CONFIG_DIR=os.path.relpath(active.parent, home),
            PI_CODING_AGENT_DIR=str(active), FAKE_RESET_REAL_PLAN="1",
        )
        for state in ("npm", "agent"):
            (self.state_dir / state).touch()
        return skills, home / ".omp" / "agent" / "mcp.json"

    def test_reset_menu_does_not_create_absent_codex_config_inside_selected_project(self):
        for state in ("npm", "agent"):
            (self.state_dir / state).touch()
        self.env["CODEX_HOME"] = str(self.project_root / "host")
        self.env["FAKE_RESET_REAL_PLAN"] = "1"
        marker = self.root / "unexpected-mcp-add"
        self.env["FAKE_CODEX_LOG"] = str(marker)
        self.write_executable(
            self.bin_dir / "codex",
            '#!/bin/sh\nif [ "$1 $2" = "mcp add" ]; then printf "%s\\n" "$*" >> "$FAKE_CODEX_LOG"; fi\n',
        )
        completed = self.run_installer(action="reset", no_mcp=False, user_input="1\n")
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("overlaps a selected reset project", completed.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse((self.project_root / "host/config.toml").exists())

    @unittest.skipUnless(os.name == "posix", "directory symlink fixture")
    def test_omp_reset_menu_refuses_physical_destination_in_selected_project(self):
        home = self.root / "menu-home"
        (home / ".omp").mkdir(parents=True)
        destination = self.project_root / "external-menu"
        destination.mkdir()
        (home / ".omp/agent").symlink_to(destination, target_is_directory=True)
        selected = self.root / "selected-omp"
        selected.mkdir()
        self.env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
                        PI_CONFIG_DIR=os.path.relpath(selected, home), OMP_PROFILE="work", FAKE_RESET_REAL_PLAN="1")
        for state in ("npm", "agent"):
            (self.state_dir / state).touch()
        result = self.run_installer(action="reset", platform="oh-my-pi", global_skills_dir=self.root / "skills",
                                    no_mcp=False, user_input="1\n")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("overlaps a selected reset project", result.stderr)
        self.assertFalse((destination / "mcp.json").exists())

    def test_bash_reset_rejects_absent_menu_destination_before_write(self) -> None:
        skills, config = self.menu_overlap_fixture(self.env)
        completed = self.run_installer(
            action="reset", platform="oh-my-pi", global_skills_dir=skills,
            no_mcp=False, user_input="1\n",
        )
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn(repr(str(config)), completed.stdout)
        self.assertFalse(config.parent.exists())
        self.assertNotIn("reset", self.modes())

        completed = self.run_installer(action="reset", platform="oh-my-pi", global_skills_dir=skills)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertFalse(config.parent.exists())

    def assert_init_menu_respects_skill_write_set(self, run, environment) -> None:
        for name, rootless in (("diagnosing-bugs", True), ("project-validation", False)):
            skills, config = self.menu_overlap_fixture(environment, name)
            installed = skills / name / "SKILL.md"
            for valid in (False, True):
                with self.subTest(name=name, rootless=rootless, valid=valid):
                    body = f"---\nname: {name if valid else 'wrong-name'}\n---\nLocal payload.\n".encode()
                    installed.write_bytes(body)
                    self.log_path.unlink(missing_ok=True)
                    completed = run(skills, rootless)
                    if not valid:
                        self.assertNotEqual(completed.returncode, 0, completed.stdout)
                        self.assertIn("overlaps installation target", completed.stderr, completed.stdout)
                        self.assertIn(repr(str(config)), completed.stderr)
                        self.assertFalse(config.parent.exists())
                        self.assertNotIn("init", self.modes())
                    else:
                        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
                        self.assertEqual(json.loads(config.read_bytes())["mcpServers"]["chrome-devtools"]["command"], "npx")
                        self.assertIn("init", self.modes())
                    self.assertEqual(installed.read_bytes(), body)

    def test_bash_init_menu_respects_skill_write_set(self) -> None:
        self.assert_init_menu_respects_skill_write_set(
            lambda skills, rootless: self.run_installer(
                platform="oh-my-pi", global_skills_dir=skills, rootless=rootless,
                no_mcp=False, user_input="1\n",
            ),
            self.env,
        )

    def run_powershell_omp_menu(
        self, runtime, environment, skills, rootless=False, *, action="init", user_input="1\n",
        source_root=SOURCE_ROOT, global_agents_path=None, yes=True,
    ):
        # Windows PowerShell may initialize $HOME from a native profile lookup.
        return subprocess.run(
            [runtime, "-NoProfile", "-Command", """
$ErrorActionPreference = 'Stop'
Set-Variable -Name HOME -Value $env:HOME -Force
$scope = @{}
if ($env:FIXTURE_PROJECT) { $scope.ProjectsRoot = $env:FIXTURE_PROJECT }
if ($env:FIXTURE_GLOBAL_AGENTS) { $scope.GlobalAgentsPath = $env:FIXTURE_GLOBAL_AGENTS }
if ($env:FIXTURE_ASSUME_YES) { $scope.Yes = $true }
if ($env:FIXTURE_CHECK_UNICODE_OUTPUT) {
  [Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding(1252)
  $output = & $env:FIXTURE_INSTALL_PS1 -SourceRoot $env:FIXTURE_SOURCE_ROOT -Platform 'oh-my-pi' @scope `
    -GlobalSkillsDir $env:FIXTURE_SKILLS -Action $env:FIXTURE_ACTION -SkipProjectAgents -NoColor
  $code = $LASTEXITCODE
  if (-not ($output | Where-Object { $_ -like "*$env:HOME*" })) { throw "writer output did not preserve the Unicode path" }
  if ([Console]::OutputEncoding.CodePage -ne 1252) { throw "installer did not restore console output encoding" }
  [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
  $output
  exit $code
}
& $env:FIXTURE_INSTALL_PS1 -SourceRoot $env:FIXTURE_SOURCE_ROOT -Platform 'oh-my-pi' @scope `
  -GlobalSkillsDir $env:FIXTURE_SKILLS -Action $env:FIXTURE_ACTION -SkipProjectAgents -NoColor
exit $LASTEXITCODE
"""],
            input=user_input, env={
                **environment,
                "FIXTURE_INSTALL_PS1": str(INSTALL_PS1), "FIXTURE_SOURCE_ROOT": str(source_root),
                "FIXTURE_PROJECT": "" if rootless else str(self.project_root),
                "FIXTURE_SKILLS": str(skills), "FIXTURE_ACTION": action,
                "FIXTURE_GLOBAL_AGENTS": "" if global_agents_path is None else str(global_agents_path),
                "FIXTURE_ASSUME_YES": "1" if yes else "",
            },
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
        )

    def assert_omp_menu_preserves_legacy_registration(self, run, environment, *, case_alias=False) -> None:
        for state in ("npm", "agent"):
            (self.state_dir / state).touch()
        home = Path(environment["HOME"])
        environment.update(PI_CONFIG_DIR=".omp", PI_CODING_AGENT_DIR="", OMP_PROFILE="", PI_PROFILE="")
        config = home / ".omp/agent/mcp.json"
        config.parent.mkdir(parents=True)
        # A renamed registration still launches the retired wrapper, even
        # though neither its name nor its bytes can authorize retirement.
        legacy = {
            "type": "stdio", "command": sys.executable,
            "args": [str(home / "retained/scripts/sbtd_graft_entry.py"), "mcp"],
        }
        table = "McpServers" if case_alias else "mcpServers"
        fixture = {
            table: {"legacy-alias": legacy, "ordinary": {"command": "keep"}},
            "operatorSetting": {"retain": True},
        }
        raw = json.dumps(fixture, ensure_ascii=False).encode("utf-8-sig")
        config.write_bytes(raw)

        def answers(name):
            return f"4\n{name}\nfixture-new-command\n\n\n"

        conflicting = "LEGACY-ALIAS" if case_alias else "legacy-alias"
        refused = run(answers(conflicting))
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("cannot replace an existing legacy registration", refused.stderr)
        self.assertEqual(config.read_bytes(), raw)

        completed = run(answers("ordinary"))
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        merged = json.loads(config.read_bytes())
        self.assertEqual(merged[table]["legacy-alias"], legacy)
        self.assertEqual(merged[table]["ordinary"]["command"], "fixture-new-command")
        self.assertEqual(merged["operatorSetting"], fixture["operatorSetting"])

        source = self.copy_onboard_source()
        changed = config.read_bytes() + b"\n"
        with (source / "scripts/onboard.py").open("a", encoding="utf-8") as script:
            script.write(
                "\n_check_mcp = installer_mcp_preflight\n"
                "def installer_mcp_preflight(target, argv, **options):\n"
                "    status = _check_mcp(target, argv, **options)\n"
                "    if status == 0:\n"
                f"        Path(target).write_bytes({changed!r})\n"
                "    return status\n"
            )
        refused = run(answers("ordinary"), source_root=source)
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("configuration changed after preflight", refused.stderr)
        self.assertEqual(config.read_bytes(), changed)

    def test_bash_omp_menu_preserves_legacy_registration(self) -> None:
        self.assert_omp_menu_preserves_legacy_registration(
            lambda answers, **options: self.run_installer(
                platform="oh-my-pi", global_skills_dir=self.root / "skills",
                no_mcp=False, user_input=answers, **options,
            ),
            self.env,
        )

    def test_powershell_omp_menu_preserves_legacy_registration(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_omp_menu_preserves_legacy_registration(
            lambda answers, **options: self.run_powershell_omp_menu(
                runtime, environment, self.root / "skills", user_input=answers, **options,
            ),
            environment, case_alias=True,
        )

    def test_powershell_init_menu_respects_skill_write_set(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_init_menu_respects_skill_write_set(
            lambda skills, rootless: self.run_powershell_omp_menu(runtime, environment, skills, rootless),
            environment,
        )

    def test_powershell_reset_rejects_absent_menu_destination_and_writes_bom_free_json(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        skills, config = self.menu_overlap_fixture(environment)
        for skill_root in (skills, self.root / "safe-skills"):
            with self.subTest(skill_root=skill_root):
                completed = self.run_powershell_omp_menu(runtime, environment, skill_root, action="reset")
                if skill_root == skills:
                    self.assertNotEqual(completed.returncode, 0, completed.stdout)
                    self.assertIn(repr(str(config)), completed.stdout)
                    self.assertFalse(config.parent.exists())
                    self.assertNotIn("reset", self.modes())
                else:
                    self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
                    content = config.read_bytes()
                    self.assertFalse(content.startswith(b"\xef\xbb\xbf"))
                    self.assertEqual(json.loads(content)["mcpServers"]["chrome-devtools"]["command"], "npx")

    def test_powershell_init_and_reset_delegate_existing_skill_repairs(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        for state in ("npm", "agent", "external-missing"):
            (self.state_dir / state).touch()
        for action in ("init", "reset"):
            with self.subTest(action=action):
                self.log_path.unlink(missing_ok=True)
                result = self.run_powershell_installer(runtime, environment, action=action)
                self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                self.assertIn(action, self.modes())
                self.assertNotIn("install-caveman", self.modes())
                self.assertNotIn("install-external-skills", self.modes())

    def test_bash_init_delegates_missing_required_skills_to_onboard(self) -> None:
        (self.state_dir / "npm").touch()
        (self.state_dir / "agent").touch()
        (self.state_dir / "external-missing").touch()

        completed = self.run_installer()

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("init", self.modes())
        self.assertNotIn("install-external-skills", self.modes())

    def test_working_target_cli_skips_npm_bootstrap(self) -> None:
        (self.state_dir / "agent").touch()

        completed = self.run_installer()

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        modes = self.modes()
        self.assertEqual(modes[0], "check-agent-cli")
        self.assertNotIn("ensure-npm", modes)
        self.assertNotIn("install-graft", modes)
        combined = (completed.stdout + completed.stderr).lower()
        self.assertNotIn("install-graft", combined)
        self.assertNotIn("telemetry", combined)

    def test_retired_flags_die_before_any_onboard_call(self) -> None:
        cases = (
            ("--graft-retire-legacy",),
            ("--graft-legacy-bindings", "/tmp/unused.json"),
            ("--graft-hooks",),
            ("install-graft",),
        )
        for args in cases:
            with self.subTest(args=args):
                self.log_path.unlink(missing_ok=True)
                self.args_log_path.unlink(missing_ok=True)
                completed = subprocess.run(
                    (
                        "/bin/bash",
                        str(INSTALL_SH),
                        "--platform",
                        "codex",
                        "--source-root",
                        str(SOURCE_ROOT),
                        *args,
                        "--no-color",
                    ),
                    cwd=self.project_root,
                    capture_output=True,
                    text=True,
                    env=self.env,
                    timeout=30,
                    check=False,
                )
                self.assertNotEqual(completed.returncode, 0, completed.stdout)
                self.assertIn("Unknown option", completed.stderr)
                self.assertFalse(self.log_path.exists())
                self.assertFalse(self.args_log_path.exists())

    def codex_toml_reader_fixture(self, environment: dict[str, str], readers: str) -> tuple[Path, Path]:
        for state in ("npm", "agent"):
            (self.state_dir / state).touch()
        home = self.root / "menu-python-home"
        home.mkdir()
        codex = home / ".codex"
        marker = self.root / "host-command"
        environment.update(
            HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(codex),
            AGENT_SKILLS_DIR=str(home / "skills"), PI_CONFIG_DIR=".omp",
            PI_CODING_AGENT_DIR="", OMP_PROFILE="", PI_PROFILE="",
            FAKE_MCP_TOML_READERS=readers, FAKE_CODEX_LOG=str(marker),
        )
        self.write_executable(
            self.bin_dir / "codex",
            r"""
            #!/bin/sh
            if [ "$1 $2" = "mcp add" ]; then
              "$REAL_PYTHON" -Bc '
            import os, sys
            from pathlib import Path
            config = Path(os.environ["CODEX_HOME"]) / "config.toml"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_bytes(b"[mcp_servers.chrome-devtools]\ncommand = \"npx\"\n")
            with Path(os.environ["FAKE_CODEX_LOG"]).open("a", encoding="utf-8") as log:
                print(" ".join(sys.argv[1:]), file=log)
            ' "$@"
            fi
            """,
        )
        return marker, codex / "config.toml"

    def assert_codex_menu_preserves_legacy_registration(self, run, environment) -> None:
        marker, config = self.codex_toml_reader_fixture(environment, "tomlkit")
        # Fake normal setup; exercise the actual TOML guard before the CLI write.
        environment.pop("FAKE_MCP_TOML_READERS")
        config.parent.mkdir()
        launcher = config.parent / "retained/scripts/sbtd_graft_entry.py"
        original = (
            f"[mcp_servers.sbtd-graft]\ncommand = {json.dumps(sys.executable)}\n"
            f'args = [{json.dumps(str(launcher))}, "mcp"]\n'
        ).encode()
        config.write_bytes(original)
        refused = run(no_mcp=False, user_input="4\nsbtd-graft\nfixture-new-command\n\n\n")
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("cannot replace an existing legacy registration", refused.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(config.read_bytes(), original)

    def test_bash_codex_menu_preserves_legacy_registration(self) -> None:
        self.assert_codex_menu_preserves_legacy_registration(self.run_installer, self.env)

    def test_powershell_codex_menu_preserves_legacy_registration(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_codex_menu_preserves_legacy_registration(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
            environment,
        )

    @unittest.skipUnless(sys.version_info >= (3, 11), "native tomllib reader")
    def test_codex_init_menu_and_late_checks_accept_tomllib_without_tomlkit(self) -> None:
        marker, config = self.codex_toml_reader_fixture(self.env, "tomllib")
        self.ensure_selected_native_root(self.env, "codex")
        rootless = [
            "/bin/bash", str(INSTALL_SH), "--platform", "codex", "--source-root", str(SOURCE_ROOT),
            "--action", "init", "--yes", "--no-color",
        ]
        for selected_project in (False, True):
            with self.subTest(selected_project=selected_project):
                if selected_project:
                    completed = self.run_installer(no_mcp=False, user_input="1\n", cwd=self.project_root)
                else:
                    completed = subprocess.run(
                        rootless, cwd=self.project_root, env=self.env, input="1\n",
                        text=True, capture_output=True, timeout=30, check=False,
                    )
                self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
                self.assertIn("mcp add", marker.read_text())
                self.assertIn(b"[mcp_servers.chrome-devtools]", config.read_bytes())
                self.assertFalse((self.project_root / "AGENTS.md").exists())
                marker.unlink()
                config.unlink()

    def test_rootless_codex_init_menu_accepts_tomlkit_fallback(self) -> None:
        marker, config = self.codex_toml_reader_fixture(self.env, "tomlkit")
        self.ensure_selected_native_root(self.env, "codex")
        completed = subprocess.run(
            ["/bin/bash", str(INSTALL_SH), "--platform", "codex", "--source-root", str(SOURCE_ROOT),
             "--action", "init", "--yes", "--no-color"],
            cwd=self.project_root, env=self.env, input="1\n", text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("mcp add", marker.read_text())
        self.assertIn(b"[mcp_servers.chrome-devtools]", config.read_bytes())

    def test_rootless_codex_init_without_toml_reader_stops_before_mcp_write(self) -> None:
        marker, config = self.codex_toml_reader_fixture(self.env, "none")
        self.ensure_selected_native_root(self.env, "codex")
        completed = subprocess.run(
            ["/bin/bash", str(INSTALL_SH), "--platform", "codex", "--source-root", str(SOURCE_ROOT),
             "--action", "init", "--yes", "--no-color"],
            cwd=self.project_root, env=self.env, input="1\n", text=True, capture_output=True, timeout=30,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("no usable TOML reader", completed.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse(config.exists())

    def test_bash_rootless_codex_needs_no_toml_reader_without_mcp_write(self) -> None:
        self.assert_rootless_without_toml_reader(self.run_installer, self.env)

    def assert_rootless_without_toml_reader(self, run, environment) -> None:
        marker, config = self.codex_toml_reader_fixture(environment, "none")
        for no_mcp in (True, False):
            with self.subTest(no_mcp=no_mcp):
                completed = run(rootless=True, no_mcp=no_mcp, user_input="\n")
                self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
                self.assertFalse(marker.exists())
                self.assertFalse(config.exists())
        self.assertIn("init", self.modes())
        self.assertNotIn("check-projects", self.modes())

    @unittest.skipUnless(os.name == "posix", "symbolic Codex config fixture")
    def test_bash_codex_menu_does_not_write_linked_config(self) -> None:
        marker, config = self.codex_toml_reader_fixture(self.env, "tomlkit")
        # The fake check/plan isolate this negative at the actual menu preflight.
        self.env.pop("FAKE_MCP_TOML_READERS")
        config.parent.mkdir()
        original = b'[mcp_servers.operator]\ncommand = "keep"\n'
        outside = self.root / "linked-config.toml"
        outside.write_bytes(original)
        config.symlink_to(outside)
        refused = self.run_installer(rootless=True, no_mcp=False, user_input="1\n")
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("The Codex MCP destination is not physical.", refused.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(config.readlink(), outside)
        self.assertEqual(outside.read_bytes(), original)

    def assert_init_observes_missing_toml_reader_without_write(self, run, environment) -> None:
        marker, config = self.codex_toml_reader_fixture(environment, "none")
        config.parent.mkdir()
        original = b'[mcp_servers.operator]\ncommand = "keep"\n'
        config.write_bytes(original)
        # Real check uses the fixture-only PATH when masking TOML readers.
        # Model an existing RTK with read-only probes; never accept an install.
        self.write_executable(
            self.state_dir / "rtk",
            '#!/bin/sh\ncase "$*" in\n'
            '  --version) printf "rtk 0.1.0\\n" ;;\n'
            '  gain) printf "Fixture statistics\\n" ;;\n'
            '  *) exit 99 ;;\nesac\n',
        )
        for rootless in (True, False):
            with self.subTest(rootless=rootless):
                self.log_path.unlink(missing_ok=True)
                completed = run(rootless=rootless, no_mcp=True)
                self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
                self.assertIn("Legacy retirement: unverified", completed.stdout)
                self.assertIn("toml-reader-unavailable", completed.stdout)
                self.assertFalse(marker.exists())
                self.assertEqual(config.read_bytes(), original)
                self.assertIn("init", self.modes())
                self.assertNotIn("install-rtk", self.modes())

        hooks = config.with_name("hooks.json")
        hooks.write_bytes(b"{")
        blocked = run(rootless=True, no_mcp=True)
        self.assertNotEqual(blocked.returncode, 0, blocked.stdout)
        self.assertIn("invalid-config", blocked.stdout)
        self.assertEqual(hooks.read_bytes(), b"{")
        hooks.unlink()

        completed = run(rootless=True, action="reset", no_mcp=True)
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("toml-reader-unavailable", completed.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(config.read_bytes(), original)

    def test_bash_init_observes_missing_toml_reader_without_write(self) -> None:
        self.assert_init_observes_missing_toml_reader_without_write(self.run_installer, self.env)

    def test_missing_toml_parser_stops_before_codex_mcp_setup(self) -> None:
        marker, config = self.codex_toml_reader_fixture(self.env, "none")
        result = self.run_installer(no_mcp=False, user_input="1\n", cwd=self.project_root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Codex MCP configuration was not changed", result.stderr)
        self.assertIn("no usable TOML reader", result.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse(config.exists())

        result = self.run_installer(cwd=self.project_root)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertFalse(config.exists())

    def test_powershell_missing_toml_parser_stops_before_codex_mcp_setup(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        marker, config = self.codex_toml_reader_fixture(environment, "none")
        result = self.run_powershell_installer(
            runtime, environment, no_mcp=False, user_input="1\n", cwd=self.project_root,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Codex MCP configuration was not changed", result.stderr)
        self.assertIn("no usable TOML reader", result.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse(config.exists())

    @unittest.skipUnless(sys.version_info >= (3, 11), "native tomllib reader")
    def test_powershell_menu_and_late_checks_accept_tomllib_without_tomlkit(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        marker, config = self.codex_toml_reader_fixture(environment, "tomllib")
        result = self.run_powershell_installer(
            runtime, environment, no_mcp=False, user_input="1\n", cwd=self.project_root,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("mcp add", marker.read_text())
        self.assertIn(b"[mcp_servers.chrome-devtools]", config.read_bytes())

    def test_no_mcp_skips_menu_and_is_not_forwarded(self) -> None:
        (self.state_dir / "npm").touch()
        (self.state_dir / "agent").touch()
        completed = self.run_installer(no_mcp=True)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("MCP configuration skipped by --no-mcp.", completed.stdout)
        self.assertIn("MCP: skip", completed.stdout)
        self.assertIn("init", self.modes())
        self.assertNotIn("install-graft", self.modes())
        for line in self.invocation_args():
            self.assertNotIn("--no-mcp", line.split())

    def test_workflow_mode_still_forwards_language_tooling(self) -> None:
        completed = self.run_workflow_mode(
            "migration", "--language-tooling", "--json"
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        forwarded = self.invocation_args()[-1]
        self.assertIn("--language-tooling", forwarded)
        self.assertIn("--json", forwarded)
        self.assertNotIn("--no-mcp", forwarded.split())

    def test_retired_gitnexus_menu_option_now_selects_custom_stdio(self) -> None:
        (self.state_dir / "npm").touch()
        (self.state_dir / "agent").touch()
        codex_log = self.root / "codex.log"
        self.env["FAKE_CODEX_LOG"] = str(codex_log)
        self.write_executable(
            self.bin_dir / "codex",
            """
            #!/bin/sh
            printf '%s\n' "$*" >> "$FAKE_CODEX_LOG"
            exit 0
            """,
        )
        answers = "y\n\n4\ncustom-echo\necho\n\n\n"

        completed = self.run_installer(user_input=answers, yes=False, no_mcp=False)

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("4) Custom stdio MCP server", completed.stdout)
        self.assertNotIn("GitNexus MCP", completed.stdout)
        codex_invocations = codex_log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(
            any("mcp add custom-echo" in line for line in codex_invocations)
        )
        self.assertFalse(any("gitnexus" in line for line in codex_invocations))

    def powershell_fake_onboard_environment(self) -> tuple[str, dict[str, str]]:
        runtime, environment = self.powershell_environment()
        self.write_executable(
            self.bin_dir / "python",
            self.fake_onboard_python_body(),
        )
        return runtime, environment

    def test_powershell_yes_without_projects_root_is_global_only(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.ensure_selected_native_root(environment, "codex")
        completed = subprocess.run(
            [
                runtime, "-NoProfile", "-NonInteractive", "-File", str(INSTALL_PS1),
                "-Platform", "codex", "-SourceRoot", str(SOURCE_ROOT),
                "-Yes", "-Action", "init", "-NoMcp", "-NoColor",
            ],
            cwd=self.project_root,
            input="",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            timeout=30,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("Project roots: <none>", completed.stdout)
        self.assertIn("Project AGENTS: skip", completed.stdout)
        self.assertNotIn("check-projects", self.modes())
        self.assertTrue(all("--projects-root" not in args for args in self.invocation_args()))
        self.assertFalse((self.project_root / "AGENTS.md").exists())
        self.assertFalse((self.project_root / ".gitignore").exists())

    def test_powershell_workflow_rejects_bound_installer_options_before_dispatch(self) -> None:
        powershell = self.powershell_fake_onboard_environment()
        cases = (
            ("cleanup-legacy", "-DryRun"), ("migration", "-DryRun"), ("recovery", "-DryRun"),
            ("upgrade", "-DryRun"), ("migration", "-DryRun:$false"), ("migration", "-Platform", "codex"),
            ("recovery", "-ProjectsRoot", str(self.project_root)), ("upgrade", "-InitProjects", str(self.project_root)),
            ("cleanup-legacy", "-Action", "reset"), ("migration", "-SkipProjectAgents"),
            ("recovery", "-GlobalAgentsPath", str(self.root / "rules")), ("upgrade", "-NoMcp"),
            ("cleanup-legacy", "-NoColor"), ("migration", "-GlobalSkillsDir", str(self.root / "skills")),
        )
        for mode, *options in cases:
            with self.subTest(mode=mode, options=options):
                result = self.run_workflow_mode(mode, *options, "--phase", "apply", powershell=powershell)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(options[0].split(":")[0], result.stderr)
                self.assertFalse(self.capability_log_path.exists())
                self.assertFalse(self.log_path.exists())

        skills = str(self.root / "skills")
        result = self.run_workflow_mode("cleanup-legacy", "-GlobalSkillsDir", skills, "--phase", "plan",
                                        powershell=powershell)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.modes(), ["cleanup-legacy"])
        self.assertIn(f"--global-skills-dir {skills}", self.invocation_args()[-1])

    def test_powershell_workflow_mode_forwards_without_onboarding(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        completed = subprocess.run(
            [
                runtime,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(INSTALL_PS1),
                "-WorkflowMode",
                "migration",
                "--source-root",
                str(SOURCE_ROOT),
                "--phase",
                "cleanup",
                "--confirm-cleanup",
                "abc123",
                "--json",
            ],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stderr, "")
        self.assertEqual(
            completed.stdout, '{"mode":"migration","status":"forwarded"}\n'
        )
        self.assertEqual(self.modes(), ["migration"])
        forwarded = self.invocation_args()[-1]
        self.assertIn("onboard.py migration", forwarded)
        self.assertIn("--json", forwarded)
        self.assertNotIn("--source-root", forwarded)

    def test_powershell_workflow_forwarding_preserves_yes_and_exit_code(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        environment["FAKE_FORWARD_RC"] = "7"
        completed = subprocess.run(
            [
                runtime,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(INSTALL_PS1),
                "-WorkflowMode",
                "migration",
                f"--source-root={SOURCE_ROOT}",
                "--phase",
                "apply",
                "--manifest",
                str(self.root / "manifest.json"),
                "--yes",
                "--json",
            ],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )

        self.assertEqual(completed.returncode, 7, completed.stderr)
        self.assertEqual(
            completed.stdout, '{"mode":"migration","status":"forwarded"}\n'
        )
        forwarded = self.invocation_args()[-1]
        self.assertIn("onboard.py migration", forwarded)
        self.assertIn("--yes", forwarded)
        self.assertIn("--json", forwarded)
        self.assertNotIn("--source-root", forwarded)

    def test_powershell_workflow_forwarding_respects_explicit_yes_values(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        for value, confirmed in (("true", True), ("false", False)):
            with self.subTest(value=value):
                self.log_path.write_text("", encoding="utf-8")
                self.args_log_path.write_text("", encoding="utf-8")
                completed = subprocess.run(
                    [
                        runtime,
                        "-NoProfile",
                        "-NonInteractive",
                        "-File",
                        str(INSTALL_PS1),
                        "-WorkflowMode",
                        "migration",
                        "--source-root",
                        str(SOURCE_ROOT),
                        "--phase",
                        "plan",
                        f"--yes:${value}",
                        "--json",
                    ],
                    env=environment,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                )

                self.assertEqual(completed.returncode, 0, completed.stderr)
                forwarded = self.invocation_args()[-1].split()
                self.assertEqual("--yes" in forwarded, confirmed)
                self.assertNotIn(f"--yes:${value}", forwarded)

    def test_powershell_workflow_mode_requires_lowercase(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        completed = subprocess.run(
            [
                runtime,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(INSTALL_PS1),
                "-WorkflowMode",
                "MIGRATION",
                "--source-root",
                str(SOURCE_ROOT),
                "--phase",
                "plan",
            ],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )

        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse(self.log_path.exists())

    def run_powershell_installer(
        self,
        runtime: str,
        environment: dict[str, str],
        action: str = "init",
        dry_run: bool = False,
        source_root: Path = SOURCE_ROOT,
        projects_only: bool = False,
        cwd: Path | None = None,
        global_skills_dir: Path | None = None,
        no_mcp: bool = True,
        user_input: str = "",
        global_agents_path: Path | None = None,
        rootless: bool = False,
        skip_project_agents: bool = True,
        platform: str = "codex",
        ensure_native_root: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        if ensure_native_root and not projects_only:
            self.ensure_selected_native_root(environment, platform)
        if projects_only:
            scope = ["-InitProjects", str(self.project_root)]
        elif rootless:
            scope = ["-Action", action]
        else:
            scope = ["-ProjectsRoot", str(self.project_root), "-Action", action]
        if global_skills_dir is not None:
            scope.extend(("-GlobalSkillsDir", str(global_skills_dir)))
        if global_agents_path is not None:
            scope.extend(("-GlobalAgentsPath", str(global_agents_path)))
        return subprocess.run(
            [
                runtime,
                "-NoProfile",
                *(["-NonInteractive"] if no_mcp else []),
                "-File",
                str(INSTALL_PS1),
                "-SourceRoot",
                str(source_root),
                "-Platform",
                platform,
                *scope,
                *(["-SkipProjectAgents"] if skip_project_agents else []),
                *(["-NoMcp"] if no_mcp else []),
                "-NoColor",
                "-Yes",
                *(["-DryRun"] if dry_run else []),
            ],
            cwd=cwd,
            input=user_input,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )

    def test_powershell_final_plan_forwards_normalized_action_before_execution(
        self,
    ) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        for supplied_action, action, dry_run in (
            ("init", "init", False),
            ("Reset", "reset", False),
            ("reset", "reset", True),
        ):
            with self.subTest(action=supplied_action, dry_run=dry_run):
                self.log_path.write_text("", encoding="utf-8")
                self.args_log_path.write_text("", encoding="utf-8")

                completed = self.run_powershell_installer(
                    runtime, environment, action=supplied_action, dry_run=dry_run
                )

                self.assertEqual(
                    completed.returncode, 0, completed.stderr or completed.stdout
                )
                invocations = [line.split() for line in self.invocation_args()]
                plan = next(args for args in reversed(invocations) if args[1:2] == ["plan"])
                self.assertEqual(plan.count("--action"), 1)
                self.assertEqual(plan[plan.index("--action") + 1], action)
                self.assertNotIn("--no-mcp", plan)
                self.assertIn(
                    "MCP configuration skipped by -NoMcp.", completed.stdout
                )
                modes = self.modes()
                self.assertLess(modes.index("plan"), modes.index("check"))
                if dry_run:
                    self.assertNotIn(action, modes)
                    self.assertIn("Dry run: skipped onboard reset writes.", completed.stdout)
                else:
                    execution = next(
                        args for args in invocations if args[1:2] == [action]
                    )
                    self.assertNotIn("--action", execution)
                    self.assertEqual(execution[-1], "--yes")
                    self.assertNotIn("--no-mcp", execution)
                    self.assertEqual(invocations[modes.index(action) - 1], plan)

    def test_powershell_plan_action_capability_rejects_legacy_source_before_actions(
        self,
    ) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        source = self.make_legacy_plan_action_source()
        help_completed = subprocess.run(
            [sys.executable, "-B", str(source / "scripts/onboard.py"), "plan", "--help"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(help_completed.returncode, 0, help_completed.stderr)

        for action in ("init", "reset"):
            with self.subTest(action=action):
                for path in (self.log_path, self.args_log_path, self.capability_log_path):
                    path.unlink(missing_ok=True)
                completed = self.run_powershell_installer(
                    runtime,
                    environment,
                    action=action,
                    dry_run=True,
                    source_root=source,
                )

                self.assertNotEqual(completed.returncode, 0)
                combined = completed.stdout + completed.stderr
                self.assertIn("-SourceRoot", combined)
                self.assertFalse(self.log_path.exists())
                self.assertFalse(self.args_log_path.exists())
                self.assertEqual(list(self.project_root.iterdir()), [])
                self.assertIn(
                    str(source / "scripts/onboard.py"),
                    self.capability_log_path.read_text(encoding="utf-8"),
                )

        for path in (self.log_path, self.args_log_path, self.capability_log_path):
            path.unlink(missing_ok=True)
        for state in ("npm", "agent"):
            (self.state_dir / state).touch()
        (self.project_root / "pathlib.py").touch()
        completed = self.run_powershell_installer(
            runtime, environment, action="reset", dry_run=True, cwd=self.project_root
        )

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("plan", self.modes())
        self.assertNotIn("reset", self.modes())
        self.assertIn(
            str(SOURCE_ROOT / "scripts/onboard.py"),
            self.capability_log_path.read_text(encoding="utf-8"),
        )

    def test_powershell_menu_preflight_is_conditional(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_menu_preflight_is_conditional(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
        )

    def test_powershell_project_only_rejects_pre_retirement_source(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        completed = self.run_powershell_installer(
            runtime, environment, source_root=self.make_legacy_plan_action_source(), projects_only=True,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse(self.log_path.exists())
        self.assertTrue(self.capability_log_path.is_file())

    def test_powershell_required_setup_inputs_precede_cli_or_mcp_writes(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_required_setup_inputs_before_optional_writes(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
        )

    def test_powershell_legacy_external_identity_precedes_optional_writes(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_legacy_external_identity_precedes_optional_writes(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
        )

    def test_powershell_retired_skill_overlap_precedes_cli_or_mcp_writes(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_retired_skill_overlap_before_optional_writes(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
        )

    def test_powershell_project_fence_precedes_optional_writes(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_project_fence_precedes_optional_writes(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
            environment,
        )

    def test_powershell_rootless_codex_needs_no_toml_reader_without_mcp_write(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_rootless_without_toml_reader(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
            environment,
        )

    def test_powershell_init_observes_missing_toml_reader_without_write(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.assert_init_observes_missing_toml_reader_without_write(
            lambda **options: self.run_powershell_installer(runtime, environment, **options),
            environment,
        )

    def test_powershell_blocks_on_ponytail_provider_conflict(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        for state in ("npm", "agent", "ponytail-conflict"):
            (self.state_dir / state).touch()
        completed = self.run_powershell_installer(runtime, environment)
        self.assertNotEqual(completed.returncode, 0)
        modes = self.modes()
        self.assertIn("check", modes)
        for forbidden in ("install-external-skills", "init", "reset"):
            self.assertNotIn(forbidden, modes)
        self.assertEqual(list(self.project_root.iterdir()), [])


    def test_powershell_retired_parameters_die_before_onboard(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        cases = (
            ["-GraftRetireLegacy"],
            ["-GraftLegacyBindings", "unused.json"],
            ["--graft-hooks"],
        )
        for extra in cases:
            with self.subTest(extra=extra):
                self.log_path.unlink(missing_ok=True)
                completed = subprocess.run(
                    [
                        runtime,
                        "-NoProfile",
                        "-NonInteractive",
                        "-File",
                        str(INSTALL_PS1),
                        "-Platform",
                        "codex",
                        "-SourceRoot",
                        str(SOURCE_ROOT),
                        *extra,
                        "-NoColor",
                    ],
                    cwd=self.project_root,
                    env=environment,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                )
                self.assertNotEqual(completed.returncode, 0, completed.stdout)
                self.assertFalse(self.log_path.exists())

    def test_powershell_no_mcp_skips_menu_and_is_not_forwarded(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        (self.state_dir / "npm").touch()
        (self.state_dir / "agent").touch()
        completed = self.run_powershell_installer(runtime, environment)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("MCP configuration skipped by -NoMcp.", completed.stdout)
        self.assertIn("init", self.modes())
        self.assertNotIn("install-graft", self.modes())
        for line in self.invocation_args():
            self.assertNotIn("--no-mcp", line.split())

    def test_powershell_workflow_still_forwards_language_tooling(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        completed = subprocess.run(
            [
                runtime,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(INSTALL_PS1),
                "-WorkflowMode",
                "migration",
                "--source-root",
                str(SOURCE_ROOT),
                "--language-tooling",
                "--json",
            ],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        forwarded = self.invocation_args()[-1]
        self.assertIn("--language-tooling", forwarded)
        self.assertNotIn("--no-mcp", forwarded.split())

    def isolate_installer_temp(self, environment: dict[str, str]) -> tuple[Path, dict[str, str]]:
        root = self.root / "installer-temp"
        root.mkdir(exist_ok=True)
        temp = root / str(len(list(root.iterdir())))
        temp.mkdir()
        # macOS pwsh GetTempPath follows TMPDIR. Windows follows TEMP/TMP.
        # Set all three so one fixture covers both hosts.
        isolated = {
            **environment,
            "TMPDIR": str(temp),
            "TEMP": str(temp),
            "TMP": str(temp),
        }
        return temp, isolated

    @staticmethod
    def ps_quote(value: object) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    def prepare_check_fixture(self, *, json_exit: str | None = None, rtk_missing: bool = False) -> None:
        (self.state_dir / "npm").touch()
        (self.state_dir / "agent").touch()
        if rtk_missing:
            (self.state_dir / "rtk-missing").touch()
        if json_exit is not None:
            (self.state_dir / "check-json-exit").write_text(json_exit + "\n", encoding="ascii")

    def run_powershell_global_init(
        self,
        runtime: str,
        environment: dict[str, str],
        *,
        command: bool,
    ) -> subprocess.CompletedProcess[str]:
        self.ensure_selected_native_root(environment, "codex")
        if command:
            statement = (
                f"& {self.ps_quote(INSTALL_PS1)} -Platform codex "
                f"-SourceRoot {self.ps_quote(SOURCE_ROOT)} -Yes -Action init -NoMcp -NoColor"
            )
            argv = [runtime, "-NoProfile", "-NonInteractive", "-Command", statement]
        else:
            argv = [
                runtime, "-NoProfile", "-NonInteractive", "-File", str(INSTALL_PS1),
                "-Platform", "codex", "-SourceRoot", str(SOURCE_ROOT),
                "-Yes", "-Action", "init", "-NoMcp", "-NoColor",
            ]
        return subprocess.run(
            argv,
            cwd=self.project_root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )

    def test_bash_json_check_stops_for_other_exit_without_temp(self) -> None:
        temp, _environment = self.isolate_installer_temp(self.env)
        self.env.update(TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
        self.prepare_check_fixture(json_exit="2")
        completed = self.run_installer(yes=True, no_mcp=True)
        self.assertEqual(completed.returncode, 2, completed.stderr or completed.stdout)
        self.assertIn("Onboard check failed with exit code 2.", completed.stderr)
        self.assertNotIn('"installed":true', completed.stderr)
        self.assertNotIn("init", self.modes())
        self.assertNotIn("install-rtk", self.modes())
        self.assertEqual(list(temp.iterdir()), [])

    def test_bash_json_check_exit_4_continues_without_temp(self) -> None:
        temp, _environment = self.isolate_installer_temp(self.env)
        self.env.update(TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
        self.prepare_check_fixture(json_exit="4")
        completed = self.run_installer(yes=True, no_mcp=True)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("init", self.modes())
        self.assertEqual(list(temp.iterdir()), [])

    def test_bash_repeated_json_check_leaves_no_temp(self) -> None:
        temp, _environment = self.isolate_installer_temp(self.env)
        self.env.update(TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
        self.prepare_check_fixture(rtk_missing=True)
        completed = self.run_installer(yes=True, no_mcp=True)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("install-rtk", self.modes())
        self.assertGreaterEqual(self.modes().count("check"), 3)
        self.assertEqual(list(temp.iterdir()), [])

    def test_powershell_json_check_stops_for_other_exit_without_temp(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        for command in (False, True):
            with self.subTest(command=command):
                self.log_path.unlink(missing_ok=True)
                self.args_log_path.unlink(missing_ok=True)
                self.prepare_check_fixture(json_exit="2")
                temp, isolated = self.isolate_installer_temp(environment)
                completed = self.run_powershell_global_init(runtime, isolated, command=command)
                combined = completed.stdout + completed.stderr
                self.assertIn("Onboard check failed with exit code 2.", combined)
                # pwsh -File keeps exit 2. pwsh -Command turns that same exit into 1.
                self.assertEqual(completed.returncode, 1 if command else 2, combined)
                self.assertNotIn('"installed":true', combined)
                self.assertNotIn("init", self.modes())
                self.assertNotIn("install-rtk", self.modes())
                self.assertEqual(list(temp.iterdir()), [])

    def test_powershell_json_check_exit_4_continues_without_temp(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.prepare_check_fixture(json_exit="4")
        temp, isolated = self.isolate_installer_temp(environment)
        completed = self.run_powershell_global_init(runtime, isolated, command=False)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("init", self.modes())
        self.assertEqual(list(temp.iterdir()), [])

    def test_powershell_repeated_json_check_leaves_no_temp(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        self.prepare_check_fixture(rtk_missing=True)
        temp, isolated = self.isolate_installer_temp(environment)
        completed = self.run_powershell_global_init(runtime, isolated, command=True)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("install-rtk", self.modes())
        self.assertGreaterEqual(self.modes().count("check"), 3)
        self.assertEqual(list(temp.iterdir()), [])

    def test_powershell_command_forwards_workflow_args_and_rejects_bound_options(self) -> None:
        runtime, environment = self.powershell_fake_onboard_environment()
        script = self.ps_quote(INSTALL_PS1)
        source = self.ps_quote(SOURCE_ROOT)
        forwarded = subprocess.run(
            [
                runtime, "-NoProfile", "-NonInteractive", "-Command",
                f"& {script} -WorkflowMode migration -SourceRoot {source} --phase plan --json",
            ],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        self.assertEqual(forwarded.returncode, 0, forwarded.stderr or forwarded.stdout)
        self.assertEqual(self.modes(), ["migration"])
        args = self.invocation_args()[-1]
        self.assertIn("--phase", args)
        self.assertIn(" plan", args)
        self.assertIn("--json", args)
        self.assertNotIn("--source-root", args)

        self.log_path.unlink()
        self.args_log_path.unlink()
        self.capability_log_path.unlink(missing_ok=True)
        for statement in (
            f"& {script} -WorkflowMode migration -DryRun --phase apply",
            f"& {script} -WorkflowMode migration -DryRun:$false --phase apply",
            f"& {script} -WorkflowMode cleanup-legacy -Platform codex --phase plan",
        ):
            with self.subTest(statement=statement):
                rejected = subprocess.run(
                    [runtime, "-NoProfile", "-NonInteractive", "-Command", statement],
                    env=environment,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                )
                self.assertNotEqual(rejected.returncode, 0, rejected.stdout)
                self.assertFalse(self.log_path.exists())
                self.assertFalse(self.capability_log_path.exists())
                self.assertTrue(
                    "DryRun" in rejected.stderr or "Platform" in rejected.stderr,
                    rejected.stderr,
                )

class PowerShellInstallerAgentCliFlowTests(unittest.TestCase):
    def test_powershell_startup_banner_matches_kuno_welcome_panel(self) -> None:
        source = INSTALL_PS1.read_text(encoding="utf-8")
        logo = source.split("function Show-Logo", 1)[1].split(
            "function Normalize-Platform",
            1,
        )[0]

        self.assertIn(
            'function Show-Logo {\n  Write-Host ""\n'
            '  Write-Colored "╭─── SBTD Workflow Installer ',
            source,
        )
        self.assertIn(
            "│  --platform <agent>       Target Agent       │",
            logo,
        )
        self.assertIn(
            "│  --init-projects <paths>  Project-only mode  │",
            logo,
        )
        self.assertIn(
            "│  --dry-run                Preview changes    │",
            logo,
        )
        self.assertIn("╰──────────────────────────────────────────┴", logo)
        self.assertEqual(logo.count("SBTD Workflow Installer"), 1)

    def test_powershell_script_has_utf8_bom_for_windows_powershell(self) -> None:
        self.assertTrue(INSTALL_PS1.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertNotIn("graft", INSTALL_PS1.read_text(encoding="utf-8").lower())
        self.assertIn(
            "Skip the installer's generic MCP menu. Not forwarded to Onboard.",
            INSTALL_PS1.read_text(encoding="utf-8"),
        )

    def test_powershell_installs_paid_react_bits_skill_at_agent_path(self) -> None:
        source = INSTALL_PS1.read_text(encoding="utf-8")

        self.assertIn(
            '$reactBitsSkillDirectory = ".agents/skills/react-bits-pro"',
            source,
        )
        self.assertIn('"--path"', source)
        self.assertIn('"--overwrite"', source)
        self.assertIn('"--yes"', source)
        self.assertIn(
            "Test-Path -LiteralPath $reactBitsSkill -PathType Leaf",
            source,
        )


if __name__ == "__main__":
    unittest.main()
