from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import sbtd_upgrade_hosts as hosts
from onboard_contracts import ContractError


def _package(base: Path) -> Path:
    root = base / "package"
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    return root


def _runtime(base: Path, name: str = "runtime") -> dict[str, str]:
    directory = base / name
    directory.mkdir(exist_ok=True)
    paths: dict[str, str] = {}
    for key, filename in (("python", "python"), ("node", "node"), ("cli", "cli.js")):
        target = directory / filename
        target.write_bytes(b"")
        paths[key] = str(target)
    return paths


def _codex_host(base: Path, runtime: dict[str, str]) -> dict:
    account = base / "account"
    return {
        "id": "codex-account",
        "platform": "codex",
        "config_home": str(account / ".codex"),
        "config": str(account / ".codex" / "config.toml"),
        "runtime": dict(runtime),
        "skills_roots": [],
        "project_roots": [],
        "onboard_root": str(base / "package"),
    }


def _omp_host(base: Path, runtime: dict[str, str], *, profile: str | None = None) -> dict:
    account = base / "account"
    config_home = account / ".omp"
    config = (
        config_home / "agent" / "mcp.json"
        if profile is None
        else config_home / "profiles" / profile / "agent" / "mcp.json"
    )
    return {
        "id": "omp-account",
        "platform": "omp",
        "config_home": str(config_home),
        "config": str(config),
        "runtime": dict(runtime),
        "skills_roots": [],
        "project_roots": [],
        "onboard_root": str(base / "package"),
    }


class OmpExtensionPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.home, self.project = base / "home", base / "project"
        self.active = self.home / ".omp/agent/mcp.json"
        self.user = self.active.with_name("config.yml")
        self.legacy = self.active.with_name("settings.json")
        self.project_yaml = self.project / ".omp/config.yml"
        self.project_json = self.project / ".omp/settings.json"
        self.project_mcp = self.project / ".omp/mcp.json"
        self.write_settings(self.project_mcp, {"mcpServers": {"a": {"command": "graft"}}})

    @staticmethod
    def write_settings(path: Path, settings: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings) + "\n", encoding="utf-8", newline="\n")

    def observe(self) -> list[dict]:
        rows, _ = hosts._registration_observations(
            "omp", self.active, [self.project], home=self.home, environ={}, for_probe=True
        )
        return rows

    def project_disabled(self) -> set[str]:
        row = next(row for row in self.observe() if row["path"] == str(self.project_mcp))
        return row["probe_disabled_extensions"]

    def test_project_camelcase_layers_preserve_omp_merge_order(self) -> None:
        self.write_settings(self.user, {"disabledExtensions": ["mcp:a"]})
        for label, legacy, yaml, expected in (
            ("inherit", {}, {}, {"mcp:a"}),
            ("append", {}, {"disabledExtensions": ["mcp:b"]}, {"mcp:a", "mcp:b"}),
            ("reset", {}, {"disabledExtensions": []}, set()),
            ("reopen", {}, {"disabledExtensions": ["mcp:b"], "enabledExtensions": ["mcp:a"]}, {"mcp:b"}),
            ("append-both", {"disabledExtensions": ["mcp:b"]}, {"disabledExtensions": ["mcp:c"]},
             {"mcp:a", "mcp:b", "mcp:c"}),
            ("reset-then-append", {"disabledExtensions": []}, {"disabledExtensions": ["mcp:b"]},
             {"mcp:a", "mcp:b"}),
            ("append-then-reset", {"disabledExtensions": ["mcp:b"]}, {"disabledExtensions": []}, set()),
            ("keep-string-whitespace", {}, {
                "disabledExtensions": [" mcp:b\t", "mcp:c"], "enabledExtensions": [" mcp:c\t"],
            }, {"mcp:a", " mcp:b\t", "mcp:c"}),
        ):
            with self.subTest(label=label):
                self.write_settings(self.project_json, legacy)
                self.write_settings(self.project_yaml, yaml)
                self.assertEqual(self.project_disabled(), expected)

    def test_user_and_project_enabled_lists_merge_or_reset_before_subtraction(self) -> None:
        self.write_settings(self.user, {
            "disabledExtensions": ["mcp:a", "mcp:b", "mcp:c"], "enabledExtensions": ["mcp:a"]
        })
        self.write_settings(self.project_json, {"enabledExtensions": ["mcp:b"]})
        self.write_settings(self.project_yaml, {"enabledExtensions": ["mcp:c"]})
        self.assertEqual(self.project_disabled(), set())
        self.write_settings(self.project_yaml, {"enabledExtensions": []})
        self.assertEqual(self.project_disabled(), {"mcp:a", "mcp:b", "mcp:c"})
        self.write_settings(self.project_json, {"enabledExtensions": []})
        self.write_settings(self.project_yaml, {"enabledExtensions": ["mcp:c"]})
        self.assertEqual(self.project_disabled(), {"mcp:b"})

    def test_user_yaml_ignores_legacy_and_legacy_only_is_read(self) -> None:
        self.write_settings(self.legacy, {"disabledExtensions": ["mcp:a", "mcp:b"], "enabledExtensions": ["mcp:b"]})
        self.assertEqual(self.project_disabled(), {"mcp:a"})
        self.assertFalse(self.user.exists())
        self.write_settings(self.user, {"enabledExtensions": ["mcp:a"]})
        self.assertEqual(self.project_disabled(), set())

    def test_non_native_extension_switches_do_not_change_effective_policy(self) -> None:
        self.write_settings(self.user, {"disabledExtensions": ["mcp:a"], "disabled_extensions": ["mcp:b"]})
        self.write_settings(self.project_yaml, {"disabled_extensions": ["mcp:b"], "enabled_extensions": ["mcp:a"]})
        for provider in (".claude", ".cursor"):
            self.write_settings(self.project / provider / "settings.json", {
                "disabledExtensions": ["mcp:b"], "enabledExtensions": ["mcp:a"],
            })
        self.assertEqual(self.project_disabled(), {"mcp:a"})

    def test_malformed_project_extension_values_block_registration_analysis(self) -> None:
        for path in (self.project_json, self.project_yaml):
            for key in ("disabledExtensions", "enabledExtensions"):
                for value in (None, False, 1, "mcp:a", {}, [True], [None], ["mcp:a", {}], [""], ["   "], ["\t"]):
                    with self.subTest(path=path.name, key=key, value=value):
                        self.write_settings(path, {key: value})
                        with self.assertRaisesRegex(ContractError, key) as failure:
                            self.observe()
                        self.assertEqual(failure.exception.code, "invalid-config")
            path.unlink()

    def test_project_yaml_cannot_hide_malformed_legacy_extension_switches(self) -> None:
        for key in ("disabledExtensions", "enabledExtensions"):
            for legacy in ("mcp:a", [""], ["   "], ["\t"]):
                for yaml in ([], ["mcp:b"]):
                    with self.subTest(key=key, legacy=legacy, yaml=yaml):
                        self.write_settings(self.project_json, {key: legacy})
                        self.write_settings(self.project_yaml, {key: yaml})
                        with self.assertRaisesRegex(ContractError, key) as failure:
                            self.observe()
                        self.assertEqual(failure.exception.code, "invalid-config")

    def test_project_provider_switches_keep_precedence_and_project_mcp_gate(self) -> None:
        inherited = self.home / ".codex/config.toml"
        inherited.parent.mkdir(parents=True)
        inherited.write_text("[mcp_servers.a]\ncommand = 'graft'\n", encoding="utf-8", newline="\n")
        self.write_settings(self.user, {"disabledProviders": ["codex"]})
        self.write_settings(self.project_json, {"enabledProviders": ["codex"], "mcp": {"enableProjectConfig": False}})
        self.write_settings(self.project_yaml, {"disabledProviders": [], "mcp": {"other": 1}})
        self.assertEqual({row["path"] for row in self.observe()}, {str(inherited)})
        self.write_settings(self.project_yaml, {"disabledProviders": [], "mcp": {"enableProjectConfig": True}})
        self.assertEqual({row["path"] for row in self.observe()}, {str(inherited), str(self.project_mcp)})

    def test_upgrade_probe_sees_mcp_reenabled_by_project_legacy_settings(self) -> None:
        base = self.home.parent
        host = _omp_host(base, _runtime(base))
        executable = base / "omp-fixture"
        executable.touch()
        host.update(config_home=str(self.active.parent.parent), config=str(self.active),
                    project_roots=[str(self.project)], executable=str(executable))
        self.write_settings(self.active, {})
        self.write_settings(self.user, {"disabledExtensions": ["mcp:a", "mcp:b"]})
        self.write_settings(self.project_yaml, {"enabledExtensions": ["mcp:b"]})
        with mock.patch.object(hosts, "_spawn", side_effect=OSError("inert test host")) as spawn:
            before = hosts.verify_hosts({"hosts": [host]}, probe=True)["hosts"][0]["host"]["checks"]["host_load"]
            self.assertEqual(before["reason"], "host-cli-unavailable")
            spawn.assert_called_once()
            spawn.reset_mock()
            self.write_settings(self.project_json, {"enabledExtensions": ["mcp:a"]})
            after = hosts.verify_hosts({"hosts": [host]}, probe=True)["hosts"][0]["host"]["checks"]["host_load"]
            self.assertEqual(after["reason"], "unsafe-registered-server")
            spawn.assert_not_called()


class ScopeValidationTests(unittest.TestCase):
    def test_scope_must_be_a_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ContractError) as caught:
            hosts.build_host_resources([], package_root=Path(directory))
        self.assertEqual(caught.exception.code, "scope-conflict")

    def test_config_must_live_inside_config_home(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            host["config"] = str(base / "elsewhere" / "config.toml")
            with self.assertRaises(ContractError) as caught:
                hosts.build_host_resources({"hosts": [host]}, package_root=_package(base))
        self.assertEqual(caught.exception.code, "scope-conflict")

    def test_noncanonical_codex_config_refuses_selected_host(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            host["config"] = str(Path(host["config_home"]) / "other.toml")
            scope = {"hosts": [host]}
            for consumer in (hosts.build_host_resources, hosts.plan_retirement, hosts.verify_hosts):
                with self.subTest(consumer=consumer.__name__), self.assertRaises(ContractError) as caught:
                    consumer(scope)
                self.assertEqual(caught.exception.code, "scope-conflict")
                self.assertIn("config_home/config.toml", caught.exception.message)

    def test_omp_requires_the_selected_agents_primary_mcp_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base), profile="work")
            active = Path(host["config"])
            for name in ("settings.json", ".mcp.json"):
                host["config"] = str(active.with_name(name))
                for consumer in (hosts.build_host_resources, hosts.plan_retirement, hosts.verify_hosts):
                    with self.subTest(name=name, consumer=consumer.__name__), self.assertRaises(ContractError) as caught:
                        consumer({"hosts": [host]})
                    self.assertEqual(caught.exception.code, "scope-conflict")
                    self.assertIn("selected agent's mcp.json", caught.exception.message)

    def test_existing_codex_case_alias_keeps_evidence_spelling_and_canonicalizes_decision(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            canonical = Path(host["config"])
            canonical.parent.mkdir(parents=True)
            canonical.write_bytes(b"# selected config\n")
            alias = canonical.with_name("CONFIG.TOML")
            if not alias.is_file():
                self.skipTest("fixture directory is case-sensitive")
            self.assertTrue(alias.samefile(canonical))
            host["config"] = str(alias)
            scope = {"hosts": [host], "decisions": {str(alias): "preserve"}}
            effective = hosts._canonical_host_scope(scope)
            self.assertEqual(effective["hosts"][0]["config"], str(alias))
            self.assertEqual(effective["decisions"], {str(canonical): "preserve"})
            self.assertEqual(hosts.build_host_resources(effective), [])
            canonical.unlink()
            self.assertEqual(hosts.build_host_resources(effective, completed_targets=[str(canonical)]), [])
            with self.assertRaises(ContractError) as caught:
                hosts.build_host_resources(scope)
            self.assertEqual(caught.exception.code, "scope-conflict")

    def test_absent_codex_alias_rejects_unproven_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            canonical = Path(host["config"])
            canonical.parent.mkdir(parents=True)
            other = base / "other"
            other.mkdir()
            alias = canonical.with_name("CONFIG.TOML")
            for spelling, completed in (
                (alias, ()),
                (alias, (str(canonical.with_name("hooks.json")),)),
                (other / alias.name, (str(canonical),)),
                (canonical.with_name("other.toml"), (str(canonical),)),
            ):
                host["config"] = str(spelling)
                with self.subTest(spelling=spelling, completed=completed), self.assertRaises(ContractError) as caught:
                    hosts.verify_hosts({"hosts": [host]}, completed_targets=completed)
                self.assertEqual(caught.exception.code, "scope-conflict")

    def test_distinct_codex_case_entries_are_not_aliases_even_if_hardlinked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            canonical = Path(host["config"])
            canonical.parent.mkdir(parents=True)
            canonical.write_bytes(b"# effective config\n")
            alias = canonical.with_name("CONFIG.TOML")
            if alias.exists():
                self.skipTest("fixture directory is case-insensitive")
            alias.write_bytes(b"# other config\n")
            host["config"] = str(alias)
            for hardlinked in (False, True):
                with self.subTest(hardlinked=hardlinked):
                    if hardlinked:
                        alias.unlink()
                        os.link(canonical, alias)
                        self.assertTrue(alias.samefile(canonical))
                    with self.assertRaises(ContractError) as caught:
                        hosts.build_host_resources({"hosts": [host]})
                    self.assertEqual(caught.exception.code, "scope-conflict")


    def test_host_skills_root_must_be_selected_top_level(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            stray = base / "stray"
            stray.mkdir()
            host = _codex_host(base, _runtime(base))
            host["skills_roots"] = [str(stray)]
            with self.assertRaises(ContractError) as caught:
                hosts.build_host_resources(
                    {"hosts": [host], "skills_roots": []}, package_root=_package(base)
                )
        self.assertEqual(caught.exception.code, "scope-conflict")

    def test_host_runtime_must_name_exactly_python_node_cli(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            host["runtime"] = {"python": host["runtime"]["python"], "node": host["runtime"]["node"]}
            with self.assertRaises(ContractError) as caught:
                hosts.build_host_resources({"hosts": [host]}, package_root=_package(base))
        self.assertEqual(caught.exception.code, "scope-conflict")

    def test_duplicate_host_ids_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            with self.assertRaises(ContractError) as caught:
                hosts.build_host_resources(
                    {"hosts": [host, dict(host)]}, package_root=_package(base)
                )
        self.assertEqual(caught.exception.code, "scope-conflict")

    def test_unsupported_shell_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            with self.assertRaises(ContractError) as caught:
                hosts.build_host_resources(
                    {
                        "shell_profiles": [
                            {
                                "path": str(base / ".config/fish/config.fish"),
                                "shell": "fish",
                                "bin": str(base / "bin"),
                            }
                        ]
                    },
                    package_root=_package(base),
                )
        self.assertEqual(caught.exception.code, "scope-conflict")

    def test_bin_with_newline_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            with self.assertRaises(ContractError) as caught:
                hosts.build_host_resources(
                    {
                        "shell_profiles": [
                            {
                                "path": str(base / ".bashrc"),
                                "shell": "bash",
                                "bin": str(base / "bin") + "\nrm -rf /",
                            }
                        ]
                    },
                    package_root=_package(base),
                )
        self.assertEqual(caught.exception.code, "invalid-argument")

    def test_malformed_decision_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            with self.assertRaises(ContractError) as caught:
                hosts.build_host_resources(
                    {"decisions": {"relative/path": "replace"}}, package_root=_package(base)
                )
        self.assertEqual(caught.exception.code, "scope-conflict")

    def test_missing_launcher_is_not_a_required_asset(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            package = _package(base)
            self.assertFalse((package / "scripts" / "sbtd_graft_entry.py").exists())
            resources = hosts.build_host_resources(
                {"hosts": [_codex_host(base, _runtime(base))]}, package_root=package
            )
        self.assertEqual(resources, [])


class PathSeparatorRejectionTests(unittest.TestCase):
    def _build(self, base: Path, shell: str, bin_dir: str):
        return hosts.build_host_resources(
            {"shell_profiles": [{"path": str(base / "profile"), "shell": shell, "bin": bin_dir}]},
            package_root=_package(base),
        )

    @unittest.skipIf(os.name == "nt", "POSIX PATH separator case")
    def test_posix_bin_with_colon_is_rejected_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            for shell in ("bash", "zsh", "powershell"):
                with self.subTest(shell=shell):
                    with self.assertRaises(ContractError) as caught:
                        self._build(base, shell, str(base / "bin:withcolon"))
                    self.assertEqual(caught.exception.code, "unsafe-path")

    @unittest.skipIf(os.name == "nt", "POSIX PATH separator case")
    def test_posix_semicolon_bin_is_representable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            self.assertEqual(self._build(base, "bash", str(base / "bin;withsemicolon")), [])

    @unittest.skipUnless(os.name == "nt", "native Windows separator case")
    def test_windows_bin_with_semicolon_is_rejected_for_powershell(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            with self.assertRaises(ContractError) as caught:
                self._build(base, "powershell", str(base / "bin;with"))
            self.assertEqual(caught.exception.code, "unsafe-path")

    @unittest.skipUnless(os.name == "nt", "native Windows separator case")
    def test_windows_drive_tail_colon_is_rejected_for_bash(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            with self.assertRaises(ContractError) as caught:
                self._build(base, "bash", "C:\\tools:bad\\bin")
            self.assertEqual(caught.exception.code, "unsafe-path")
            self.assertEqual(self._build(base, "bash", str(base / "bin")), [])


class HostPlatformNormalizationTests(unittest.TestCase):
    def test_oh_my_pi_platform_is_canonicalized_to_omp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base))
            host["platform"] = "oh-my-pi"
            self.assertEqual(
                hosts.build_host_resources({"hosts": [host]}, package_root=_package(base)), []
            )
            result = hosts.verify_hosts({"hosts": [host]}, package_root=_package(base))
            entry = result["hosts"][0]
            self.assertEqual(entry["platform"], "omp")
            self.assertEqual(entry["applicability"], "supported")
            self.assertEqual(entry["disk"]["status"], "not-applicable")

    def test_probe_does_not_start_graft_or_a_host(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base), profile="work")
            host["platform"] = "oh-my-pi"
            with mock.patch("sbtd_upgrade_hosts.subprocess", create=True) as spawned:
                result = hosts.verify_hosts(
                    {"hosts": [host]}, package_root=_package(base), probe=True
                )
            spawned.Popen.assert_not_called()
            checks = result["hosts"][0]["host"]["checks"]
            self.assertEqual(checks["protocol"]["status"], "unavailable")
            self.assertEqual(checks["host_load"]["reason"], "no-proven-project-root")

    def test_probe_restores_exact_custom_omp_codex_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base))
            home = base / "account"
            config_home = home / "custom-omp"
            host["config_home"] = str(config_home)
            project = base / "selected-project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            caller = base / "unselected-account"
            inherited = home / ".codex" / "config.toml"
            for config in (inherited, caller / ".codex" / "config.toml"):
                config.parent.mkdir(parents=True)
                config.write_bytes(b'[mcp_servers.neighbor]\ncommand = "fixture-only"\n')
            environment = {
                "HOME": str(caller), "USERPROFILE": str(caller), "OMP_PROFILE": "ambient",
                "PI_CONFIG_DIR": "ambient-omp", "CODEX_HOME": str(caller / ".codex"),
            }
            for agent, exact in (
                (config_home / "agent", True),
                (config_home / "profiles" / "work" / "agent", True),
                (config_home / "profiles" / "work" / "other", False),
            ):
                agent.mkdir(parents=True)
                config = agent / "mcp.json"
                config.write_bytes(b"{}\n")
                settings = agent / "config.yml"
                settings.write_bytes(b"enabledProviders: [codex]\n")
                host["config"] = str(config)
                with (
                    self.subTest(agent=agent),
                    mock.patch.dict(os.environ, environment, clear=True),
                    mock.patch.object(hosts, "_which", return_value=None),
                    mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected host launch")),
                    mock.patch.object(hosts, "read_file", wraps=hosts.read_file) as read,
                ):
                    result = hosts.verify_hosts({"hosts": [host]}, probe=True)
                    load = result["hosts"][0]["host"]["checks"]["host_load"]
                    self.assertEqual(
                        (load["status"], load["reason"]),
                        ("unavailable", "host-cli-not-found") if exact else ("failed", "unsafe-registered-server"),
                    )
                    expected = {str(config), str(settings)}
                    if exact:
                        expected.add(str(inherited))
                    self.assertEqual({str(call.args[0]) for call in read.call_args_list}, expected)

    def test_custom_omp_plan_and_probe_ignore_unrelated_ambient_root_link(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base))
            root = base / "account" / "custom-omp"
            config = root / "agent" / "mcp.json"
            config.parent.mkdir(parents=True)
            config.write_bytes(b"{}\n")
            config.with_name("config.yml").write_bytes(b"enabledProviders: [codex]\n")
            project = base / "project"
            project.mkdir()
            host.update(config_home=str(root), config=str(config), project_roots=[str(project)])
            scope = {"hosts": [host]}

            caller = base / "unselected-account"
            outside = caller / "outside"
            outside.mkdir(parents=True)
            ambient = caller / ".omp"
            if os.name == "nt":
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(ambient), str(outside)],
                    check=True, capture_output=True, timeout=10,
                )
            else:
                ambient.symlink_to(outside, target_is_directory=True)
            try:
                with (
                    mock.patch.dict(os.environ, {"HOME": str(caller), "USERPROFILE": str(caller)}, clear=True),
                    mock.patch.object(hosts, "_which", return_value=None),
                    mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected host launch")),
                ):
                    plan = hosts.plan_retirement(scope)
                    self.assertFalse(plan["disclosure"]["stop"])
                    self.assertIn(str(config), plan["config_paths"])
                    result = hosts.verify_hosts(scope, probe=True)
                    load = result["hosts"][0]["host"]["checks"]["host_load"]
                    self.assertEqual((load["status"], load["reason"]), ("unavailable", "host-cli-not-found"))

                    host.update(config_home=str(ambient), config=str(ambient / "agent" / "mcp.json"))
                    with self.assertRaises(ContractError) as denied:
                        hosts.plan_retirement(scope)
                    self.assertEqual(denied.exception.code, "unsafe-path")
                    result = hosts.verify_hosts(scope, probe=True)
                    self.assertEqual(result["hosts"][0]["disk"]["status"], "blocked")
                    self.assertTrue(ambient.samefile(outside))
            finally:
                if os.name == "nt":
                    ambient.rmdir()

    def test_custom_omp_plan_and_probe_ignore_unrelated_ambient_read_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base))
            home = base / "account"
            root = home / "custom-omp"
            config = root / "profiles" / "work" / "agent" / "mcp.json"
            config.parent.mkdir(parents=True)
            config.write_bytes(b"{}\n")
            config.with_name("config.yml").write_bytes(b"enabledProviders: [codex]\n")
            inherited = home / ".codex" / "config.toml"
            inherited.parent.mkdir()
            inherited.write_bytes(b'model = "fixture"\n')
            project = base / "project"
            project.mkdir()
            host.update(config_home=str(root), config=str(config), project_roots=[str(project)])
            scope = {"hosts": [host]}

            caller = base / "unselected-account"
            ambient = caller / ".omp"
            default = ambient / "agent" / "mcp.json"
            default.parent.mkdir(parents=True)
            default.write_bytes(b"{}\n")
            unreadable = {ambient}
            lstat = Path.lstat

            def inspect(path: Path) -> os.stat_result:
                if path in unreadable:
                    raise PermissionError("fixture inspection denied")
                return lstat(path)

            with (
                mock.patch.dict(os.environ, {"HOME": str(caller), "USERPROFILE": str(caller)}, clear=True),
                mock.patch.object(Path, "lstat", inspect),
                mock.patch.object(hosts, "_which", return_value=None),
                mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected host launch")),
            ):
                plan = hosts.plan_retirement(scope)
                self.assertFalse(plan["disclosure"]["stop"])
                self.assertIn(str(config), plan["config_paths"])
                (entry,) = hosts.verify_hosts(scope, probe=True)["hosts"]
                load = entry["host"]["checks"]["host_load"]
                self.assertEqual((load["status"], load["reason"]), ("unavailable", "host-cli-not-found"))

                unreadable.add(inherited)
                (entry,) = hosts.verify_hosts(scope, probe=True)["hosts"]
                load = entry["host"]["checks"]["host_load"]
                self.assertEqual((load["status"], load["reason"]), ("failed", "unsafe-registered-server"))

                host.update(config_home=str(ambient), config=str(default))
                with self.assertRaises(ContractError) as denied:
                    hosts.plan_retirement(scope)
                self.assertEqual(denied.exception.code, "read-failed")
                (entry,) = hosts.verify_hosts(scope, probe=True)["hosts"]
                self.assertEqual(entry["disk"], {
                    "status": "blocked", "problems": [{"path": str(default), "reason": "read-failed"}],
                })

    def test_custom_omp_probe_case_alias_inherits_only_selected_home_codex(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base))
            home = base / "account"
            root = home / "custom-omp"
            config = root / "profiles" / "work" / "agent" / "mcp.json"
            config.parent.mkdir(parents=True)
            config.write_bytes(b"{}\n")
            alias = home / "CUSTOM-OMP" / "PROFILES" / "WORK" / "AGENT" / "MCP.JSON"
            if not alias.is_file() or not alias.samefile(config):
                self.skipTest("requires a case-insensitive fixture directory")
            config.with_name("config.yml").write_bytes(b"enabledProviders: [codex]\n")
            project = base / "project"
            project.mkdir()
            host.update(config_home=str(root), config=str(alias), project_roots=[str(project)])

            inherited = home / ".codex" / "config.toml"
            inherited.parent.mkdir()
            caller = base / "unselected-account"
            other_codex = caller / ".codex" / "config.toml"
            other_codex.parent.mkdir(parents=True)
            other_codex.write_bytes(b"[\n")
            environment = {"HOME": str(caller), "USERPROFILE": str(caller), "CODEX_HOME": str(other_codex.parent)}
            with (
                mock.patch.dict(os.environ, environment, clear=True),
                mock.patch.object(hosts, "_which", return_value=None),
                mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected host launch")),
            ):
                for content, expected in (
                    (b'model = "fixture"\n', ("unavailable", "host-cli-not-found")),
                    (b"[\n", ("failed", "unsafe-registered-server")),
                ):
                    with self.subTest(expected=expected):
                        inherited.write_bytes(content)
                        result = hosts.verify_hosts({"hosts": [host]}, probe=True)
                        load = result["hosts"][0]["host"]["checks"]["host_load"]
                        self.assertEqual((load["status"], load["reason"]), expected)
            native_home = base / "native-account"
            native_root = native_home / ".omp"
            native = native_root / "profiles" / "work" / "agent" / "mcp.json"
            native.parent.mkdir(parents=True)
            native.write_bytes(b"{}\n")
            native.with_name("config.yml").write_bytes(b"enabledProviders: [codex]\n")
            (native_home / ".codex").mkdir()
            (native_home / ".codex" / "config.toml").write_bytes(b'model = "fixture"\n')
            host.update(config_home=str(native_root), config=str(native), project_roots=[str(project)])
            folded = native_root / "profiles" / "WORK" / "agent" / "MCP.JSON"
            with (
                mock.patch.dict(os.environ, {
                    "HOME": str(native_home), "USERPROFILE": str(native_home),
                    "PI_CODING_AGENT_DIR": "relative-session",
                }, clear=True),
                mock.patch.object(hosts, "_which", return_value=None),
                mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected host launch")),
            ):
                for path in (native, folded):
                    if path is folded and not (path.is_file() and path.samefile(native)):
                        continue
                    with self.subTest(profile=path.parent.parent.name):
                        host["config"] = str(path)
                        result = hosts.verify_hosts({"hosts": [host]}, probe=True)
                        load = result["hosts"][0]["host"]["checks"]["host_load"]
                        self.assertEqual((load["status"], load["reason"]), ("unavailable", "host-cli-not-found"))

    def test_probe_uses_exact_override_for_nonprofile_agent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base), profile="default")
            config = Path(host["config"])
            config.parent.mkdir(parents=True)
            config.write_bytes(b"{}\n")
            config.with_name("config.yml").write_bytes(b"enabledProviders: [codex]\n")
            account = Path(host["config_home"]).parent
            host["project_roots"] = [str(base / "project")]
            Path(host["project_roots"][0]).mkdir()
            env = {"HOME": str(account), "USERPROFILE": str(account), "PI_CODING_AGENT_DIR": str(config.parent)}
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(hosts, "_which", return_value=None):
                report = hosts.verify_hosts({"hosts": [host]}, probe=True)
            load = report["hosts"][0]["host"]["checks"]["host_load"]
            self.assertEqual((load["status"], load["reason"]), ("unavailable", "host-cli-not-found"))
            if os.name == "posix":
                alias = config.parent.with_name("linked-agent")
                alias.symlink_to(config.parent, target_is_directory=True)
                host["config"] = str(alias / "mcp.json")
                with mock.patch.dict(os.environ, env, clear=True):
                    entry, = hosts.verify_hosts({"hosts": [host]}, probe=True)["hosts"]
                self.assertEqual(entry["status"], "blocked")
                self.assertEqual(entry["disk"]["problems"], [{"path": host["config"], "reason": "unsafe-path"}])

    def test_custom_omp_probe_refuses_case_distinct_profile_hardlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _omp_host(base, _runtime(base))
            home = base / "account"
            root = home / "custom-omp"
            profiles = root / "profiles"
            profiles.mkdir(parents=True)
            if os.name == "nt":
                subprocess.run(
                    ["fsutil", "file", "setCaseSensitiveInfo", str(profiles), "enable"],
                    check=True, capture_output=True, timeout=10,
                )
            config = profiles / "work" / "agent" / "mcp.json"
            config.parent.mkdir(parents=True)
            config.write_bytes(b"{}\n")
            other = profiles / "WORK" / "agent" / "mcp.json"
            if other.is_file():
                self.skipTest("requires a case-sensitive profiles directory")
            other.parent.mkdir(parents=True)
            os.link(config, other)
            for path in (config, other):
                path.with_name("config.yml").write_bytes(b"enabledProviders: [codex]\n")
            project = base / "project"
            project.mkdir()
            host.update(config_home=str(root), project_roots=[str(project)])
            with (
                mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}, clear=True),
                mock.patch.object(hosts, "_which", return_value=None),
                mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected host launch")),
            ):
                for path, expected in (
                    (config, ("unavailable", "host-cli-not-found")),
                    (other, ("failed", "unsafe-registered-server")),
                ):
                    with self.subTest(profile=path.parent.parent.name):
                        host["config"] = str(path)
                        result = hosts.verify_hosts({"hosts": [host]}, probe=True)
                        load = result["hosts"][0]["host"]["checks"]["host_load"]
                        self.assertEqual((load["status"], load["reason"]), expected)
                # Use the same case-sensitive directory for an active config
                # root, without creating or reconfiguring a second native tree.
                os.environ["PI_CONFIG_DIR"] = root.name
                distinct = profiles / "Tools" / "agent"
                distinct.mkdir(parents=True)
                selected = distinct / "mcp.json"
                selected.write_bytes(b"{}\n")
                (home / ".codex").mkdir()
                (home / ".codex" / "config.toml").write_bytes(b'model = "fixture"\n')

                def expect(path: Path, status: tuple[str, str], **env: str) -> None:
                    for name, value in env.items():
                        os.environ[name] = value
                    path.with_name("config.yml").write_bytes(b"enabledProviders: [codex]\n")
                    host["config"] = str(path)
                    result = hosts.verify_hosts({"hosts": [host]}, probe=True)
                    load = result["hosts"][0]["host"]["checks"]["host_load"]
                    self.assertEqual((load["status"], load["reason"]), status)

                allowed = ("unavailable", "host-cli-not-found")
                refused = ("failed", "unsafe-registered-server")
                with self.subTest(label="exact-override"):
                    expect(selected, allowed, PI_CODING_AGENT_DIR=str(distinct))
                inactive = profiles / "Other" / "agent" / "mcp.json"
                inactive.parent.mkdir(parents=True)
                inactive.write_bytes(b"{}\n")
                with self.subTest(label="inactive-override"):
                    expect(inactive, refused, PI_CODING_AGENT_DIR=str(distinct))
                linked = profiles / "TOOLS" / "agent" / "mcp.json"
                linked.parent.mkdir(parents=True)
                os.link(selected, linked)
                with self.subTest(label="hardlink"):
                    expect(linked, refused, PI_CODING_AGENT_DIR=str(distinct))
                with self.subTest(label="native-profile"):
                    expect(config, allowed, PI_CODING_AGENT_DIR="relative-session")

    def test_probe_spawns_selected_host_and_refuses_retained_server(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            host["skills_roots"] = []
            config = Path(host["config"])
            config.parent.mkdir(parents=True)
            config.write_text('[mcp_servers.sbtd-graft]\ncommand = "graft"\n', encoding="utf-8")
            spawned: list[list[str]] = []

            def refuse(argv, *, env, cwd):
                spawned.append(list(argv))
                raise AssertionError("retained server must not be spawned")

            with mock.patch.object(hosts, "_spawn", refuse):
                result = hosts.verify_hosts(
                    {"hosts": [host], "skills_roots": []},
                    package_root=_package(base),
                    probe=True,
                )
            self.assertEqual(spawned, [])
            load = result["hosts"][0]["host"]["checks"]["host_load"]
            self.assertEqual(load["status"], "failed")
            self.assertEqual(load["reason"], "unsafe-registered-server")
            self.assertNotIn("sbtd-graft", json.dumps(result["hosts"][0]["host"]["checks"]))

    def test_probe_refuses_unresolved_javascript_before_host_spawn(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            config = Path(host["config"])
            config.parent.mkdir(parents=True)
            config.write_text('[mcp_servers.fixture]\ncommand = "node"\nargs = ["--eval=0"]\n', encoding="utf-8")
            with mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unsafe probe reached spawn")) as spawn:
                result = hosts.verify_hosts({"hosts": [host]}, package_root=_package(base), probe=True)
            spawn.assert_not_called()
            check = result["hosts"][0]["host"]["checks"]["host_load"]
            self.assertEqual((check["status"], check["reason"]), ("failed", "unsafe-registered-server"))

    def test_probe_checks_npm_exec_packages_after_global_options(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            config = Path(host["config"])
            config.parent.mkdir(parents=True)
            for args in (
                ["--yes", "exec", "@nanonets/graft"],
                ["-y", "x", "--package=@nanonets/graft", "fixture-tool"],
                ["--package", "@nanonets/graft", "--silent", "exec", "--", "fixture-tool"],
                ["--yes", "exec", "@nanonets/graft@0.29.0"],
                ["--package", "@nanonets/graft@0.29.0", "--silent", "exec", "--", "fixture-tool"],
            ):
                with self.subTest(args=args):
                    config.write_text(f'[mcp_servers.fixture]\ncommand = "npm"\nargs = {json.dumps(args)}\n', encoding="utf-8")
                    with mock.patch.object(hosts, "_spawn", side_effect=AssertionError("probe reached spawn")) as spawn:
                        result = hosts.verify_hosts({"hosts": [host]}, probe=True)
                    spawn.assert_not_called()
                    self.assertEqual(result["hosts"][0]["host"]["checks"]["host_load"]["reason"], "unsafe-registered-server")

    @unittest.skipUnless(os.name == "posix", "executable symlink fixture")
    def test_probe_refuses_direct_and_resolved_retired_executable_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            runtime = _runtime(base)
            project = base / "project"
            project.mkdir()
            retired = base / "graft"
            retired.write_bytes(b"# inert retired executable fixture\n")
            retired.chmod(0o755)
            intermediate = base / "host-link"
            intermediate.symlink_to(retired)
            for platform, make_host, target in (
                ("codex", _codex_host, retired), ("omp", _omp_host, intermediate),
            ):
                alias = base / platform
                alias.symlink_to(target)
                host = make_host(base, runtime)
                host["project_roots"] = [str(project)]
                for explicit in (True, False):
                    with self.subTest(platform=platform, explicit=explicit):
                        host["executable"] = str(alias) if explicit else None
                        with (
                            mock.patch.object(hosts, "_which", return_value=str(alias)),
                            mock.patch.object(hosts, "_spawn", side_effect=AssertionError("alias reached spawn")) as spawn,
                            mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "", "PI_CONFIG_FILES": ""}),
                        ):
                            result = hosts.verify_hosts({"hosts": [host]}, probe=True)
                        spawn.assert_not_called()
                        load = result["hosts"][0]["host"]["checks"]["host_load"]
                        self.assertEqual((load["status"], load["reason"]), ("failed", "unsafe-registered-server"))
                self.assertEqual(alias.readlink(), target)

    def test_host_probe_refuses_native_npm_graft_entry_without_launching(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            entry = base / "node_modules/@nanonets/graft/dist/bin/graft.js"
            entry.parent.mkdir(parents=True)
            entry.write_bytes(b"// inert test fixture; never execute\n")
            targets = [entry]
            if os.name == "posix":
                alias = base / "host-alias"
                alias.symlink_to(entry)
                targets.append(alias)
            with mock.patch.object(hosts.subprocess, "Popen") as popen:
                for target in targets:
                    with self.subTest(target=target):
                        host["executable"] = str(target)
                        report = hosts.verify_hosts({"hosts": [host]}, probe=True)
                        check = report["hosts"][0]["host"]["checks"]["host_load"]
                        self.assertEqual((check["status"], check["reason"]), ("failed", "unsafe-registered-server"))
                with self.assertRaises(hosts._ProbeError):
                    hosts._spawn([str(entry), "app-server"], env={}, cwd=str(base))
                with self.assertRaises(hosts._ProbeError):
                    hosts._spawn([host["runtime"]["node"], "graft.js"], env={}, cwd=str(entry.parent))
            popen.assert_not_called()

            unrelated = base / "graft.js"
            unrelated.write_bytes(b"// inert unrelated fixture\n")
            with mock.patch.object(hosts.subprocess, "Popen", side_effect=FileNotFoundError("inert host")) as popen:
                with self.assertRaises(FileNotFoundError):
                    hosts._spawn([host["runtime"]["node"], "graft.js"], env={}, cwd=str(base))
                popen.assert_called_once()
                self.assertEqual(popen.call_args.kwargs["cwd"], str(base))
            host["executable"] = str(unrelated)
            with mock.patch.object(hosts, "_spawn", side_effect=OSError("fixture; never execute")) as spawn:
                report = hosts.verify_hosts({"hosts": [host]}, probe=True)
            self.assertEqual(spawn.call_args.args[0][0], str(unrelated))
            self.assertEqual(report["hosts"][0]["host"]["checks"]["host_load"]["reason"], "host-cli-unavailable")

    def test_package_launch_dependencies_are_checked_before_probe_spawn(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            host["executable"] = str(base / "inert-host")
            Path(host["executable"]).touch()
            config = Path(host["config"])
            config.parent.mkdir(parents=True)
            dist = base / "node_modules/@nanonets/graft/dist"
            retired = str(dist / "cli.js")
            ordinary = str(base / "other.js")
            for command, args, refuse in (
                ("npm", ["exec", "--", "node", retired], True),
                ("npx", ["node@22", "--require", retired, ordinary], True),
                ("npx", ["node", ordinary, retired], False),
                ("npm", ["--script-shell=" + retired, "exec", "ordinary"], True),
                ("npx", ["--shell", retired, "ordinary"], True),
                ("npm", ["exec", "--", "ordinary", "--script-shell", retired], False),
                ("bun", ["--cwd=" + str(dist), "./cli.js"], True),
                ("bun", ["--cwd", str(base), "ordinary.js", retired], False),
                ("npm", ["exec", "-w", "selected", "--", "node", "./entry.js"], True),
                ("npm", ["exec", "-w", "selected", "--", "node", ordinary], False),
                ("npm", ["--yes", "true", "--tag", "--package=@nanonets/graft", "exec", "ordinary"], True),
                ("npx", ["--workspace", "--tag", retired], True),
                ("npx", ["--yes", "true", "--package=@nanonets/graft"], False),
                ("npm", ["exec", "@nanonets/graft@0.29.0"], True),
                ("npm", ["--package", "@nanonets/graft@0.29.0", "exec", "ordinary"], True),
                ("npm", ["--yes", "exec", "@example/graft"], False),
                ("npm", ["exec", "@example/graft@1.2.3"], False),
                ("npm", ["--package=@example/graft", "exec", "fixture-tool"], False),
                ("npm", ["--package", "@example/graft@1.2.3", "exec", "fixture-tool"], False),
                ("npm", ["exec", "file:" + (base / "@example" / "graft").as_posix()], True),
                ("npm", ["--package=file:" + (base / "@example" / "tool.tgz").as_posix(), "exec", "fixture-tool"], False),
                ("npx", ["--package", "file:" + retired, "fixture-tool"], True),
                ("npx", ["--package", "./tool", "fixture-tool"], False),
                ("npm", ["exec", "-w", "app", "--package=file:./tool", "--", "fixture-tool"], False),
            ):
                with self.subTest(command=command, args=args):
                    config.write_text(f'[mcp_servers.fixture]\ncommand = {json.dumps(command)}\n'
                                      f'args = {json.dumps(args)}\ncwd = {json.dumps(str(base))}\n')
                    with mock.patch.object(hosts, "_spawn", side_effect=OSError("inert test host")) as spawn:
                        report = hosts.verify_hosts({"hosts": [host]}, probe=True)
                    reason = report["hosts"][0]["host"]["checks"]["host_load"]["reason"]
                    if refuse:
                        spawn.assert_not_called()
                        self.assertEqual(reason, "unsafe-registered-server")
                    else:
                        self.assertEqual(spawn.call_args.args[0][0], host["executable"])
                        self.assertEqual(reason, "host-cli-unavailable")
            config.write_text('[mcp_servers.fixture]\ncommand = "fixture-tool"\n', encoding="utf-8")
            hooks = config.with_name("hooks.json")
            for command, refuse in (
                ("npm exec @example/graft", False),
                ("npm exec @example/graft@1.2.3", False),
                ("npm exec --package=@example/graft fixture-tool", False),
                ("npm exec @nanonets/graft@0.29.0", True),
                ("npm exec --package @nanonets/graft fixture-tool", True),
                ("npm exec file:@example/graft", True),  # Relative local source, not a registry identity.
            ):
                with self.subTest(hook=command):
                    hooks.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
                        {"type": "command", "command": command},
                    ]}]}}), encoding="utf-8")
                    with mock.patch.object(hosts, "_spawn", side_effect=OSError("inert test host")) as spawn:
                        report = hosts.verify_hosts({"hosts": [host]}, probe=True)
                    reason = report["hosts"][0]["host"]["checks"]["host_load"]["reason"]
                    if refuse:
                        spawn.assert_not_called()
                        self.assertEqual(reason, "unsafe-registered-server")
                    else:
                        self.assertEqual(spawn.call_args.args[0][0], host["executable"])
                        self.assertEqual(reason, "host-cli-unavailable")
            hooks.unlink()

    def test_probe_checks_explicit_env_preload_before_spawn(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            host["executable"] = str(base / "inert-host")
            Path(host["executable"]).touch()
            config = Path(host["config"])
            config.parent.mkdir(parents=True)
            retired = str(base / "node_modules/@nanonets/graft/dist/cli.js")
            ordinary = str(base / "other.js")
            secret = "sbtd-env-preload-secret"
            removed = "--require " + json.dumps(retired)
            disjoint = "--require " + json.dumps(ordinary)

            def write(command, args, node_options, *, url=None, cwd=None):
                lines = ["[mcp_servers.fixture]"]
                if url:
                    lines.append(f"url = {json.dumps(url)}")
                    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    return
                if cwd is not None:
                    lines.append(f"cwd = {json.dumps(cwd)}")
                lines.extend((
                    f"command = {json.dumps(command)}",
                    f"args = {json.dumps(args)}",
                    "[mcp_servers.fixture.env]",
                    f"NODE_OPTIONS = {json.dumps(node_options)}",
                    f"API_TOKEN = {json.dumps(secret)}",
                ))
                config.write_text("\n".join(lines) + "\n", encoding="utf-8")

            cases = (
                ("removed", "node", removed, None, None, True),
                ("disjoint", "node", disjoint, None, None, False),
                ("relative-removed", "node", "--require ./cli.js", None, str(Path(retired).parent), True),
                ("relative-disjoint", "node", "--require ./cli.js", None, str(project), False),
                ("relative-unbased", "node", "--require ./cli.js", None, None, True),
                ("remote", "", "", "https://example.invalid/mcp", None, False),
                ("noop-echo", "echo", removed, None, None, False),
                ("non-node", "fixture-tool", removed, None, None, False),
            )
            for label, command, node_options, url, cwd, refuse in cases:
                with self.subTest(label=label):
                    write(command, [ordinary], node_options, url=url, cwd=cwd)
                    with mock.patch.object(hosts, "_spawn", side_effect=OSError("inert test host")) as spawn:
                        report = hosts.verify_hosts({"hosts": [host]}, probe=True)
                    reason = report["hosts"][0]["host"]["checks"]["host_load"]["reason"]
                    self.assertNotIn(secret, json.dumps(report))
                    if refuse:
                        spawn.assert_not_called()
                        self.assertEqual(reason, "unsafe-registered-server")
                    else:
                        self.assertEqual(spawn.call_args.args[0][0], host["executable"])
                        self.assertEqual(reason, "host-cli-unavailable")


    def test_probe_relative_argv_and_env_use_provider_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            retired = base / "node_modules" / "@nanonets" / "graft" / "dist" / "cli.js"
            retired.parent.mkdir(parents=True)
            safe = base / "safe"
            safe.mkdir()
            ordinary = str(base / "other.js")
            secret = "sbtd-cwd-preload-secret"
            removed_cwd = str(retired.parent)
            safe_cwd = str(safe)
            executable = base / "inert-host"
            executable.touch()
            codex = _codex_host(base, _runtime(base))
            omp = _omp_host(base, _runtime(base))
            codex_config = Path(codex["config"])
            omp_config = Path(omp["config"])
            omp_settings = omp_config.with_name("config.yml")
            codex_config.parent.mkdir(parents=True)
            omp_config.parent.mkdir(parents=True)

            def clear(*paths: Path) -> None:
                for path in paths:
                    if path.is_file():
                        path.unlink()

            def write_codex(path: Path, command: str, args: list[str], *, cwd: str | None = None, node_options: str | None = None) -> None:
                lines = ["[mcp_servers.fixture]", f"command = {json.dumps(command)}", f"args = {json.dumps(args)}"]
                if cwd is not None:
                    lines.append(f"cwd = {json.dumps(cwd)}")
                if node_options is not None:
                    lines.extend((
                        "[mcp_servers.fixture.env]",
                        f"NODE_OPTIONS = {json.dumps(node_options)}",
                        f"API_TOKEN = {json.dumps(secret)}",
                    ))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            def write_omp(path: Path, command: str, args: list[str], *, cwd: str | None = None, node_options: str | None = None) -> None:
                server: dict[str, object] = {"command": command, "args": args}
                if cwd is not None:
                    server["cwd"] = cwd
                if node_options is not None:
                    server["env"] = {"NODE_OPTIONS": node_options, "API_TOKEN": secret}
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"mcpServers": {"fixture": server}}) + "\n", encoding="utf-8")

            def probe(host: dict, projects: list[Path], refuse: bool) -> None:
                host["project_roots"] = [str(item) for item in projects]
                host["executable"] = str(executable)
                with mock.patch.object(hosts, "_spawn", side_effect=OSError("inert test host")) as spawn:
                    report = hosts.verify_hosts({"hosts": [host]}, probe=True)
                reason = report["hosts"][0]["host"]["checks"]["host_load"]["reason"]
                self.assertNotIn(secret, json.dumps(report))
                if refuse:
                    spawn.assert_not_called()
                    self.assertEqual(reason, "unsafe-registered-server")
                else:
                    spawn.assert_called_once()
                    self.assertEqual(spawn.call_args.args[0][0], host["executable"])
                    self.assertEqual(reason, "host-cli-unavailable")

            relative = "./cli.js"
            for platform, host, write, config in (
                ("codex", codex, write_codex, codex_config),
                ("omp", omp, write_omp, omp_config),
            ):
                for kind, command, args, options in (
                    ("argv", "node", [relative], None),
                    ("env", "node", [ordinary], "--require ./cli.js"),
                ):
                    for label, cwd, refuse in (
                        ("retired-cwd", removed_cwd, True),
                        ("safe-cwd", safe_cwd, False),
                        ("unproven", None, True),
                    ):
                        with self.subTest(platform=platform, kind=kind, label=label):
                            clear(omp_settings, safe / ".codex" / "config.toml", safe / ".omp" / "mcp.json", safe / ".claude" / ".mcp.json")
                            if platform == "omp":
                                omp_config.write_text("{}\n", encoding="utf-8")
                            write(config, command, args, cwd=cwd, node_options=options)
                            probe(host, [safe], refuse)

            with self.subTest(label="data-not-path"):
                clear(omp_settings)
                write_codex(codex_config, "node", [ordinary, relative], cwd=removed_cwd)
                probe(codex, [safe], False)

            for platform, host, write, config, nested in (
                ("codex", codex, write_codex, codex_config, ".codex/config.toml"),
                ("omp", omp, write_omp, omp_config, ".omp/mcp.json"),
            ):
                for label, project, refuse in (
                    ("session-retired", retired.parent, True),
                    ("session-safe", safe, False),
                ):
                    with self.subTest(platform=platform, label=label):
                        clear(omp_settings, safe / ".codex" / "config.toml", safe / ".omp" / "mcp.json")
                        if platform == "codex":
                            codex_config.write_text('model = "fixture"\n', encoding="utf-8")
                        else:
                            omp_config.write_text("{}\n", encoding="utf-8")
                        local = project / nested
                        write(local, "node", [relative])
                        probe(host, [project], refuse)

            with self.subTest(label="inherited-codex-command"):
                clear(safe / ".codex" / "config.toml", safe / ".omp" / "mcp.json", safe / ".claude" / ".mcp.json")
                codex_config.write_text('[mcp_servers.fixture]\ncommand = "./cli.js"\n', encoding="utf-8")
                probe(codex, [safe], True)
                omp_config.write_text("{}\n", encoding="utf-8")
                omp_settings.write_text("enabledProviders: [codex]\n", encoding="utf-8")
                probe(omp, [safe], False)

            with self.subTest(label="claude-ignores-declared-cwd"):
                clear(omp_settings, safe / ".codex" / "config.toml", safe / ".omp" / "mcp.json")
                omp_config.write_text("{}\n", encoding="utf-8")
                write_omp(safe / ".claude" / ".mcp.json", "node", [relative], cwd=removed_cwd)
                probe(omp, [safe], False)
                write_omp(omp_config, "node", [relative], cwd=removed_cwd)
                probe(omp, [safe], True)


    def test_probe_uses_selected_codex_home_for_tilde_cwd_and_shell_env(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            account = base / "account"
            safe = account / "safe"
            safe.mkdir(parents=True)
            (safe / "tool.js").write_bytes(b"// inert ordinary fixture\n")
            retired = account / "node_modules" / "@nanonets" / "graft" / "dist" / "cli.js"
            retired.parent.mkdir(parents=True)
            retired.write_bytes(b"// inert retired fixture\n")
            project = base / "project"
            project.mkdir()
            executable = base / "inert-host"
            executable.touch()
            host = _codex_host(base, _runtime(base))
            host.update(project_roots=[str(project)], executable=str(executable))
            config = Path(host["config"])
            config.parent.mkdir(parents=True)
            hooks = config.with_name("hooks.json")

            def write(command: str, args: list[str], *, cwd: str | None = None, home: str | None = None) -> None:
                lines = [
                    "[mcp_servers.fixture]",
                    f"command = {json.dumps(command)}",
                    f"args = {json.dumps(args)}",
                ]
                if cwd is not None:
                    lines.append(f"cwd = {json.dumps(cwd)}")
                if home is not None:
                    lines.extend(("[mcp_servers.fixture.env]", f"HOME = {json.dumps(home)}"))
                config.write_text("\n".join(lines) + "\n", encoding="utf-8")

            def probe(target: dict, refuse: bool) -> None:
                with mock.patch.object(hosts, "_spawn", side_effect=OSError("inert test host")) as spawn:
                    report = hosts.verify_hosts({"hosts": [target]}, probe=True)
                reason = report["hosts"][0]["host"]["checks"]["host_load"]["reason"]
                if refuse:
                    spawn.assert_not_called()
                    self.assertEqual(reason, "unsafe-registered-server")
                else:
                    self.assertEqual(spawn.call_args.args[0][0], target["executable"])
                    self.assertEqual(reason, "host-cli-unavailable")

            with mock.patch.dict(os.environ, {"HOME": "relative-home", "USERPROFILE": "relative-home"}, clear=True):
                for label, command, args, cwd, home, refuse in (
                    ("tilde-path", "node", ["~/safe/tool.js"], None, None, False),
                    ("tilde-cwd", "node", ["./tool.js"], "~/safe", None, False),
                    ("retired-cwd", "node", ["./cli.js"], "~/node_modules/@nanonets/graft/dist", None, True),
                    ("unknown-cwd", "node", ["./tool.js"], "~root/safe", None, True),
                    ("shell-home", "sh", ["-c", "node $HOME/tool.js"], None, str(safe), False),
                    ("shell-home-retired", "sh", ["-c", "node $HOME/cli.js"], None, str(retired.parent), True),
                    ("login-shell", "sh", ["-l", "-c", "node $HOME/tool.js"], None, str(safe), True),
                ):
                    with self.subTest(label=label):
                        if hooks.is_file():
                            hooks.unlink()
                        write(command, args, cwd=cwd, home=home)
                        probe(host, refuse)
                config.write_text('model = "fixture"\n', encoding="utf-8")
                for label, command, refuse in (
                    ("hook-tilde", "node ~/safe/tool.js", False),
                    ("hook-retired", "node ~/node_modules/@nanonets/graft/dist/cli.js", True),
                ):
                    with self.subTest(label=label):
                        hooks.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
                            {"type": "command", "command": command},
                        ]}]}}), encoding="utf-8")
                        probe(host, refuse)
                hooks.unlink()

            unknown = _codex_host(base, _runtime(base))
            unknown.update(
                config_home=str(base / "custom-codex"),
                config=str(base / "custom-codex" / "config.toml"),
                project_roots=[str(project)],
                executable=str(executable),
            )
            unknown_config = Path(unknown["config"])
            unknown_config.parent.mkdir(parents=True)
            with mock.patch.dict(os.environ, {"HOME": str(account), "USERPROFILE": str(account)}, clear=True):
                with self.subTest(label="unknown-domain-ambient"):
                    unknown_config.write_text(
                        '[mcp_servers.fixture]\ncommand = "node"\nargs = ["./tool.js"]\ncwd = "~/safe"\n',
                        encoding="utf-8",
                    )
                    probe(unknown, True)
                with self.subTest(label="unknown-domain-server-home"):
                    unknown_config.write_text(
                        "\n".join((
                            "[mcp_servers.fixture]",
                            'command = "sh"',
                            'args = ["-c", "node $HOME/tool.js"]',
                            "[mcp_servers.fixture.env]",
                            f"HOME = {json.dumps(str(safe))}",
                        )) + "\n",
                        encoding="utf-8",
                    )
                    probe(unknown, False)

    def test_probe_refuses_quoted_scoped_range_and_allows_same_basename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            host["executable"] = str(base / "inert-host")
            Path(host["executable"]).touch()
            config = Path(host["config"])
            config.parent.mkdir(parents=True)
            hooks = config.with_name("hooks.json")
            retired = "@nanonets/graft@>=0.20.0 <1"
            unrelated = "@example/graft@>=0.20.0 <1"
            for label, source, refuse in (
                ("mcp", retired, True), ("hook", retired, True),
                ("mcp", unrelated, False), ("hook", unrelated, False),
                ("mcp", "tool@npm:" + retired, True), ("mcp", "tool@npm:" + unrelated, False),
            ):
                with self.subTest(registration=label, source=source):
                    argv = ["exec", source] if label == "mcp" else ["exec", "fixture-tool"]
                    config.write_text(f'[mcp_servers.fixture]\ncommand = "npm"\nargs = {json.dumps(argv)}\n', encoding="utf-8")
                    command = f'npm exec "{source}"' if label == "hook" else "fixture-tool"
                    hooks.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
                        {"type": "command", "command": command},
                    ]}]}}), encoding="utf-8")
                    with mock.patch.object(hosts, "_spawn", side_effect=OSError("inert test host")) as spawn:
                        report = hosts.verify_hosts({"hosts": [host]}, probe=True)
                    reason = report["hosts"][0]["host"]["checks"]["host_load"]["reason"]
                    if refuse:
                        spawn.assert_not_called()
                        self.assertEqual(reason, "unsafe-registered-server")
                    else:
                        self.assertEqual(spawn.call_args.args[0][0], host["executable"])
                        self.assertEqual(reason, "host-cli-unavailable")

    @unittest.skipIf(os.name == "nt", "fixture uses a POSIX directory symlink")
    def test_probe_does_not_read_through_selected_project_config_parent_link(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            host = _codex_host(base, _runtime(base))
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            outside = base / "unselected"
            outside.mkdir()
            config = outside / "config.toml"
            config.write_bytes(b'model = "outside-project"\n')
            (project / ".codex").symlink_to(outside, target_is_directory=True)
            with (
                mock.patch.object(hosts, "read_file", wraps=hosts.read_file) as read,
                mock.patch.object(hosts, "_spawn") as spawn,
            ):
                result = hosts.verify_hosts({"hosts": [host]}, probe=True)
            read.assert_not_called()
            spawn.assert_not_called()
            load = result["hosts"][0]["host"]["checks"]["host_load"]
            self.assertEqual((load["status"], load["reason"]), ("failed", "unsafe-registered-server"))
            self.assertEqual(config.read_bytes(), b'model = "outside-project"\n')


class ShellResourceTests(unittest.TestCase):
    def _profile(self, base: Path, content: bytes) -> tuple[Path, dict]:
        profile = base / "selected-profile"
        profile.write_bytes(content)
        scope = {
            "shell_profiles": [
                {"path": str(profile), "shell": "powershell", "bin": str(base / "bin")}
            ]
        }
        return profile, scope

    def test_selected_profile_is_neither_read_nor_executed_in_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            original = "# Unicode profile \u2603\nthrow 'profile executed'\n".encode("utf-8")
            profile, scope = self._profile(base, original)
            with (
                mock.patch.object(hosts.subprocess, "Popen") as spawn,
                mock.patch.object(hosts, "read_file", wraps=hosts.read_file) as read,
            ):
                (present,) = hosts.verify_hosts(scope, probe=True)["shell_profiles"]
                self.assertEqual(profile.read_bytes(), original)
                profile.unlink()
                (absent,) = hosts.verify_hosts(scope, probe=True)["shell_profiles"]
            spawn.assert_not_called()
            read.assert_not_called()
            self.assertEqual(present["host"]["status"], "not-applicable")
            self.assertEqual(present["legacy"]["status"], "unverified")
            self.assertEqual(absent["legacy"]["status"], "absent")


    @unittest.skipUnless(os.name == "nt", "Windows profile retention")
    def test_windows_profile_is_not_rewritten_by_upgrade(self):
        """A new Unicode profile is not rewritten into a graft PATH block."""
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            original = "# existing ANSI comment: \u00e9\r\n".encode("utf-8")
            profile, scope = self._profile(base, original)
            self.assertEqual(
                hosts.build_host_resources(scope, package_root=_package(base)), []
            )
            hosts.verify_hosts(scope, package_root=_package(base), probe=True)
            self.assertEqual(profile.read_bytes(), original)
            self.assertNotIn(b"sbtd-workflow-onboard:path:start", profile.read_bytes())
