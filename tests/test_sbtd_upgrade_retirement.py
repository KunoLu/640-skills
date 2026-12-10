from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import sbtd_upgrade
import sbtd_upgrade_hosts as hosts
from onboard_contracts import ContractError, canonical_json_bytes, operation_id, resource_id
from sbtd_migration_files import (
    backup_reference,
    remove_reference,
    require_private_directory,
    snapshot,
)
from tests.retirement_fixture import retirement_fixture_root


def _runtime(base: Path) -> dict[str, str]:
    directory = base / "runtime"
    directory.mkdir()
    paths = {}
    for key, name in (("python", "python"), ("node", "node"), ("cli", "cli.js")):
        target = directory / name
        target.write_bytes(b"")
        paths[key] = str(target)
    return paths


def _host(base: Path, config: Path) -> dict:
    return {
        "id": "codex",
        "platform": "codex",
        "config_home": str(config.parent),
        "config": str(config),
        "skills_roots": [],
        "project_roots": [],
        "runtime": _runtime(base),
    }


class _Retirement:
    HISTORY_DIRS = ("graft", ".graft")

    def __init__(self) -> None:
        self.calls: list[str] = []

    def inspect_retirement(self, *, selections, evidence=()):
        self.calls.append("inspect")
        self.selections = selections
        self.evidence = evidence
        return {"schema": "sbtd-graft-retirement/1", "items": list(self.items)}

    def render_candidates(self, report, *, purpose):
        self.calls.append(purpose)
        if purpose != "upgrade":
            raise ContractError("invalid-argument", "purpose")
        return {
            "purpose": purpose,
            "schema": "sbtd-graft-retirement/1",
            "candidates": list(self.candidates),
            "preserved": [],
            "blocked": list(self.blocked),
            "global_effects": list(self.global_effects),
            "stop": bool(self.blocked),
            "stop_reason": "unproven-at-risk" if self.blocked else None,
            "manual": [],
            "proof_gap": None,
        }

    def retirement_file_bytes(self, *, report, purpose, target, before):
        self.calls.append("bytes")
        if before != self.before:
            raise ContractError("state-conflict", "before")
        return self.rendered


class RetirementBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = _Retirement()
        self.module.items = []
        self.module.candidates = []
        self.module.blocked = []
        self.module.global_effects = []
        self.module.before = b""
        self.module.rendered = b""
        self.patch = mock.patch.dict(sys.modules, {"sbtd_retirement": self.module})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_only_the_effective_scope_config_is_selected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            home = base / ".omp"
            selected = home / "profiles" / "work" / "agent" / "mcp.json"
            sibling = home / "agent" / "mcp.json"
            selected.parent.mkdir(parents=True)
            sibling.parent.mkdir(parents=True)
            selected.write_bytes(b"{}\n")
            sibling.write_bytes(b"{}\n")
            host = {
                "id": "omp",
                "platform": "omp",
                "config_home": str(home),
                "config": str(selected),
                "skills_roots": [],
                "project_roots": [],
                "runtime": _runtime(base),
            }
            hosts.plan_retirement({"hosts": [host]}, vault=None, evidence=[])
            self.assertEqual(
                self.module.selections["configs"],
                [{"role": "omp-mcp", "path": str(selected), "omp_cwds": []}],
            )
            self.assertNotIn(str(sibling), json.dumps(self.module.selections))

    def test_omp_alternate_receives_no_ownership_bindings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            home = base / ".omp"
            active = home / "profiles" / "work" / "agent" / "mcp.json"
            alternate = active.with_name(".mcp.json")
            unselected = home / "agent" / ".mcp.json"
            for config in (alternate, unselected):
                config.parent.mkdir(parents=True)
                config.write_bytes(b"{}\n")
            host = {**_host(base, active), "platform": "omp", "config_home": str(home)}
            vault = require_private_directory(base / "vault", create=True)
            evidence = [{"kind": "operation-results", "path": str(vault / "historical.json")}]
            with mock.patch.object(self.module, "inspect_retirement", wraps=self.module.inspect_retirement) as inspect:
                outcome = hosts.plan_retirement({"hosts": [host]}, vault, evidence=evidence)
            self.assertEqual(outcome["resources"], [])
            self.assertEqual(
                [(call.kwargs["selections"]["configs"], call.kwargs["evidence"]) for call in inspect.call_args_list],
                [
                    ([{"role": "omp-mcp", "path": str(active), "omp_cwds": []}], evidence),
                    ([{"role": "omp-mcp", "path": str(alternate), "omp_cwds": []}], []),
                ],
            )

    def test_old_upgrade_receipt_without_mode_fields_still_validates(self) -> None:
        payload = {
            "receipt_schema": "upgrade-receipt",
            "plan_id": "ab" * 32,
            "baseline_id": "historical",
            "backup_root": str(Path.cwd() / "historical-vault"),
            "previous_receipt_id": None,
            "sequence": 0,
            "status": "complete",
            "executor": {"isolated": True},
            "resources": [{
                "id": "historical-skill",
                "target": str(Path.cwd() / "historical-skill"),
                "before": {"type": "directory", "checksum": "cd" * 32},
                "mechanical_before": {"type": "directory", "checksum": "cd" * 32},
                "after": {"type": "directory", "checksum": "ef" * 32},
                "desired": {"type": "directory", "checksum": "ef" * 32},
                "mechanical_after": {"type": "directory", "checksum": "ef" * 32},
                "result": "succeeded",
                "mutated": True,
                "backup_ref": None,
            }],
            "failure": None,
        }
        receipt = {
            "schema_version": 1,
            "receipt_id": sbtd_upgrade._digest(payload),
            "payload": payload,
        }
        validated_id, validated = sbtd_upgrade._validate_upgrade_receipt(receipt)
        self.assertEqual(validated_id, receipt["receipt_id"])
        self.assertNotIn("mode_before", validated["resources"][0])
        self.assertNotIn("graftRetirement", validated)



    def test_unproven_at_risk_blocks_before_any_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            home = base / ".codex"
            home.mkdir()
            config = home / "config.toml"
            original = b"[mcp_servers.sbtd-graft]\ncommand = \"/old/python\"\n"
            config.write_bytes(original)
            skills = base / "skills"
            onboard = skills / "sbtd-workflow-onboard"
            onboard.mkdir(parents=True)
            (onboard / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            package = base / "package"
            (package / "scripts").mkdir(parents=True)
            (package / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nnew\n")
            launcher = str(onboard / "scripts" / "sbtd_graft_entry.py")
            self.module.blocked = [{
                "id": "blocked-1",
                "path": str(config),
                "target": str(config),
                "role": "codex-mcp",
                "entry": "sbtd-graft",
                "classification": "unproven",
                "verification": "not-verified",
                "write_authority": False,
                "global_effect": True,
                "guidance": "do not delete by name",
                "launcher": {"path": launcher, "present": False},
                "mode": None,
            }]
            self.module.global_effects = ["host account"]
            vault = base / "vault"
            require_private_directory(vault, create=True)
            scope = {
                "schema_version": 1,
                "skills_roots": [str(skills)],
                "decisions": {str(onboard): "replace"},
                "hosts": [_host(base, config)],
            }
            with mock.patch("sbtd_upgrade._inventory_module") as inventory:
                inventory.return_value.build_inventory.return_value = {
                    "baseline": {
                        "baseline_id": "b1",
                        "source": {"path": str(package), "state": snapshot(package)},
                    },
                    "resources": [{
                        "id": "skill-1",
                        "kind": "skill",
                        "target": str(onboard),
                        "source": str(package),
                        "before": snapshot(onboard),
                        "desired": snapshot(package),
                        "classification": "known-old",
                        "decision": "replace",
                        "details": {},
                    }],
                    "domains": [],
                }
                inventory.return_value.normalize_scope.side_effect = lambda value: value
                plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
            self.assertEqual(plan["payload"]["status"], "blocked")
            self.assertTrue(plan["payload"]["graftRetirement"]["stop"])
            self.assertIn("host account", json.dumps(plan["payload"]["graftRetirement"]))
            self.assertIn("global effect", plan["payload"]["graftRetirement"]["disclosure"])
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(caught.exception.code, "blocked-resource")
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual((onboard / "SKILL.md").read_bytes(), b"---\nname: sbtd-workflow-onboard\n---\nold\n")

    def test_mode_drift_refuses_retirement_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "config.toml"
            target.write_bytes(b"owned\n")
            target.chmod(0o600)
            before = sbtd_upgrade._payload_state(target)
            sealed = {
                "kind": "retirement",
                "target": str(target),
                "before": before,
                "desired": {"type": "file", "checksum": "0" * 64},
                "details": {"action": "edit", "mode_before": "0644"},
            }
            mutation: dict = {}
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade._write_resource(
                    sealed, sealed, None, None, snapshot(target), mutation,
                )
            self.assertEqual(caught.exception.code, "state-conflict")
            self.assertEqual(target.read_bytes(), b"owned\n")
            self.assertNotIn("mutation_started", mutation)

    def test_only_actual_project_graph_paths_are_protected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            unrelated = base / "graft" / "sbtd-graft-removal"
            project = unrelated / "project"
            project.mkdir(parents=True)
            host = _host(base, unrelated / ".codex" / "config.toml")
            host["project_roots"] = [str(project)]
            scope = {"hosts": [host]}
            launcher = unrelated / "skills" / "scripts" / "sbtd_graft_entry.py"
            self.assertEqual(hosts.plan_retirement(scope, retiring_launchers=[str(launcher)])["resources"], [])
            for name in ("graft", ".graft"):
                with self.subTest(name=name), self.assertRaises(ContractError) as caught:
                    hosts.plan_retirement(scope, retiring_launchers=[str(project / name / launcher.name)])
                self.assertEqual(caught.exception.code, "unsafe-path")

    @unittest.skipUnless(os.name == "posix", "requires POSIX file identity")
    def test_guarded_file_removal_requires_observed_identity_and_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            target, other = base / "target", base / "other"
            for path in (target, other):
                path.write_bytes(b"same bytes\n")
                path.chmod(0o600)
            state, earlier = snapshot(target), target.stat()
            with self.assertRaises(ContractError) as caught:
                remove_reference(target, state, scope=base, expected_posix_identity=other.stat())
            self.assertEqual(caught.exception.code, "state-conflict")
            target.chmod(0o640)
            with self.assertRaises(ContractError) as caught:
                remove_reference(target, state, scope=base, expected_posix_identity=earlier)
            self.assertEqual(caught.exception.code, "state-conflict")
            self.assertEqual(snapshot(target), state)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            remove_reference(target, state, scope=base, expected_posix_identity=target.stat())
            self.assertFalse(target.exists())
            self.assertEqual(snapshot(other), state)


class EvidenceScopeTests(unittest.TestCase):
    def test_evidence_outside_vault_does_not_authorize_a_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            vault = base / "vault"
            require_private_directory(vault, create=True)
            outside = base / "proof.json"
            outside.write_bytes(b"{\"not\":\"authority\"}\n")
            home = base / ".codex"
            home.mkdir()
            config = home / "config.toml"
            config.write_bytes(b"owned\n")
            scope = {
                "schema_version": 1,
                "hosts": [_host(base, config)],
                "retirement_evidence": [{"kind": "operation-results", "path": str(outside)}],
            }
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(caught.exception.code, "scope-conflict")
            self.assertEqual(config.read_bytes(), b"owned\n")


def _codex_retirement_fixture(
    base: Path, *, remove_file: bool = False, vault: Path | None = None, host_id: str = "codex",
    onboard: Path | None = None, config_name: str = "config.toml",
):
    from tests.test_sbtd_retirement import released_codex_mcp_bytes

    home = base / ".codex"
    home.mkdir(parents=True)
    config = home / config_name
    if vault is None:
        vault = require_private_directory(base / "vault", create=True)
    original = (
        b'model = "keep-me"\n\n'
        b'[mcp_servers.foreign]\ncommand = "unrelated"\n'
    )
    backup = None
    if not remove_file:
        config.write_bytes(original)
        config.chmod(0o600)
        historical = require_private_directory(vault / "historical", create=True)
        backup = backup_reference(
            {"path": str(config), "state": snapshot(config)},
            historical / f"{host_id}-config.toml",
            private_root=vault,
        )
    launcher = (onboard or base / "old-onboard") / "scripts" / "sbtd_graft_entry.py"
    if onboard is None:
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"# Inert fixture launcher\n")
    arguments = [
        "-E", "-s", str(launcher), "mcp", "--node",
        str(base / "old-node"), "--entry", str(base / "old-runtime" / "cli.js"),
    ]
    installed = released_codex_mcp_bytes(b"" if remove_file else original, {"sbtd-graft": {
        "command": str(base / "old-python"), "args": arguments,
    }})
    config.write_bytes(installed)
    identity = resource_id("toml", str(config))
    evidence = vault / f"{host_id}-operation-results.json"
    evidence.write_text(json.dumps({
        "operationResults": [{
            "phase": "deploy",
            "resource_id": identity,
            "operation_ids": [operation_id("deploy", identity, "graft-mcp")],
            "dependent_projects": [],
            "status": "succeeded",
            "backup_ref": backup,
            "before": {"type": "absent", "checksum": None} if backup is None else backup["state"],
            "after": snapshot(config),
            "error": None,
        }],
    }), encoding="utf-8")
    scope = {
        "schema_version": 1,
        "hosts": [{**_host(base, config), "id": host_id}],
        "retirement_evidence": [{"kind": "operation-results", "path": str(evidence)}],
    }
    return scope, vault, config, launcher, installed


def _project_fence_fixture(scope: dict, vault: Path, base: Path) -> tuple[Path, bytes, bytes]:
    from tests.test_sbtd_retirement import RC2_GRAFT_FENCE

    project = base / "project"
    project.mkdir()
    scope["hosts"][0]["project_roots"] = [str(project)]
    agents = project / "AGENTS.md"
    original = b"# Retained project rules\n"
    agents.write_bytes(original)
    originals = require_private_directory(vault / "historical", create=True)
    backup = backup_reference(
        {"path": str(agents), "state": snapshot(agents)}, originals / "project-AGENTS.md",
        private_root=vault,
    )
    installed = original + b"\n" + RC2_GRAFT_FENCE
    agents.write_bytes(installed)
    identity = resource_id("markdown", str(agents))
    path = Path(scope["retirement_evidence"][0]["path"])
    evidence = json.loads(path.read_text(encoding="utf-8"))
    evidence["operationResults"].append({
        "phase": "deploy", "resource_id": identity,
        "operation_ids": [operation_id("deploy", identity, "graft-agents")],
        "dependent_projects": [], "status": "succeeded", "backup_ref": backup,
        "before": backup["state"], "after": snapshot(agents), "error": None,
    })
    path.write_text(json.dumps(evidence), encoding="utf-8")
    return agents, original, installed


def _set_windows_fixture_acl(path: Path, *, extra_metadata_access: bool = False) -> None:
    # Replace the whole DACL, not a rule in an inherited DACL.
    script = r"""
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_FIXTURE_PATH
$acl = Get-Acl -LiteralPath $path
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$rights = $env:SBTD_FIXTURE_WORLD_RIGHTS
$acl.SetSecurityDescriptorSddlForm("D:P(A;;FA;;;$sid)(A;;$rights;;;WD)", 'Access')
Set-Acl -LiteralPath $path -AclObject $acl
"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        env={
            **os.environ, "SBTD_FIXTURE_PATH": str(path),
            "SBTD_FIXTURE_WORLD_RIGHTS": "0x20080" if extra_metadata_access else "0x80",
        },
        capture_output=True, timeout=15, check=True,
    )


def _windows_acl_fingerprint(path: Path) -> str:
    """Read native control, SIDs and ordered ACEs without .NET ACL normalization."""
    from ctypes import wintypes

    read_acl = ctypes.WinDLL("advapi32", use_last_error=True).GetFileSecurityW
    read_acl.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    read_acl.restype = wintypes.BOOL
    sections = 0x7  # Owner, group and DACL.
    length = wintypes.DWORD()
    read_acl(str(path), sections, None, 0, ctypes.byref(length))
    if ctypes.get_last_error() != 122 or not length.value:  # ERROR_INSUFFICIENT_BUFFER
        raise AssertionError("native ACL size could not be read")
    raw = ctypes.create_string_buffer(length.value)
    if not read_acl(str(path), sections, raw, length.value, ctypes.byref(length)):
        raise AssertionError("native ACL could not be read")
    revision, reserved, control, owner, group, _, dacl = struct.unpack_from("<BBHIIII", raw)
    acl_revision, _, _, ace_count, _ = struct.unpack_from("<BBHHH", raw, dacl)
    ace_start = end = dacl + 8
    for _ in range(ace_count):
        end += struct.unpack_from("<H", raw, end + 2)[0]
    # Do not compare offsets or unused ACL storage.
    fingerprint = hashlib.sha256(struct.pack("<BBHBH", revision, reserved, control, acl_revision, ace_count))
    for offset in (owner, group):
        fingerprint.update(raw[offset:offset + 8 + 4 * raw[offset + 1][0]])
    fingerprint.update(raw[ace_start:end])
    return fingerprint.hexdigest()


class RealRetirementUpgradeTests(unittest.TestCase):
    def _select_empty_counterpart(self, scope: dict, home: Path) -> None:
        selected = scope["hosts"][0]["platform"]
        platform = "omp" if selected == "codex" else "codex"
        config = home / (".omp/agent/mcp.json" if platform == "omp" else ".codex/config.toml")
        scope["hosts"].append({
            "id": platform, "platform": platform, "config": str(config),
            "config_home": str(home / f".{platform}"), "skills_roots": [], "project_roots": [],
            "runtime": dict(scope["hosts"][0]["runtime"]),
        })
        environment = mock.patch.dict(os.environ, {
            "HOME": str(home), "USERPROFILE": str(home), "CODEX_HOME": str(home / ".codex"),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"), "PI_CONFIG_DIR": ".omp",
            "PI_CODING_AGENT_DIR": "", "PI_CONFIG_FILES": "", "OMP_PROFILE": "", "PI_PROFILE": "",
            "XDG_DATA_HOME": "", "NODE_ENV": "development",
        })
        environment.start()
        self.addCleanup(environment.stop)

    def test_preserve_conflict_refuses_before_plan_or_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=True,
            )
            saved = sorted(vault.iterdir())
            scope["decisions"] = {str(config): "preserve"}
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(caught.exception.code, "decision-conflict")
            self.assertEqual(config.read_bytes(), installed)
            self.assertEqual(sorted(vault.iterdir()), saved)

    def test_upgrade_cannot_replace_a_skill_containing_a_preserved_fence(self) -> None:
        from tests.test_sbtd_retirement import RC2_GRAFT_FENCE

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            skills = base / "skills"
            installed = skills / "sbtd-workflow-onboard"
            project = installed / "Project"
            project.mkdir(parents=True)
            (installed / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            agents = project / "AGENTS.md"
            agents.write_bytes(b"# User rules\n\n" + RC2_GRAFT_FENCE)
            original = agents.read_bytes()
            vault = require_private_directory(base / "vault", create=True)
            host = _host(base, base / ".codex" / "config.toml")
            scope = {"schema_version": 1, "skills_roots": [str(skills)], "hosts": [host],
                     "decisions": {str(installed): "replace"}}
            alias = skills / installed.name.upper() / project.name.lower()
            roots = [project, alias] if alias.is_dir() else [project]
            for root in roots:
                host["project_roots"] = [str(root)]
                with self.subTest(project=root), self.assertRaises(ContractError) as caught:
                    sbtd_upgrade.plan_upgrade(scope, vault)
                self.assertEqual(caught.exception.code, "resource-overlap")
                self.assertEqual(agents.read_bytes(), original)
                self.assertEqual(list(vault.iterdir()), [])

    def test_upgrade_protects_selected_historical_data_during_plan_and_apply(self) -> None:
        from tests.test_sbtd_upgrade_inventory import build_package, skill_md

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            package = build_package(base)
            skills = base / "skills"
            onboard = skills / "sbtd-workflow-onboard"
            project = onboard / "project"
            project.mkdir(parents=True)
            (onboard / "SKILL.md").write_text(skill_md(onboard.name, "old"), encoding="utf-8")
            config = base / ".codex" / "config.toml"
            host = {**_host(base, config), "project_roots": [str(project)]}
            vault = require_private_directory(base / "vault", create=True)
            scope = {"schema_version": 1, "skills_roots": [str(skills)], "hosts": [host],
                     "decisions": {str(onboard): "replace"}}
            plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
            for name in ("graft", ".graft"):
                with self.subTest(name=name):
                    graph = project / name
                    graph.mkdir()
                    marker = graph / "data.json"
                    marker.write_bytes(b'{"project": "preserve"}\n')
                    with self.assertRaises(ContractError) as denied:
                        sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
                    self.assertEqual(denied.exception.code, "resource-overlap")
                    with (
                        mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package),
                        self.assertRaises(ContractError) as denied,
                    ):
                        sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                    self.assertEqual(denied.exception.code, "resource-overlap")
                    self.assertEqual(marker.read_bytes(), b'{"project": "preserve"}\n')
                    self.assertEqual(list(vault.iterdir()), [])
                    marker.unlink()
                    graph.rmdir()

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_upgrade_applies_and_verifies_disjoint_write_with_historical_graph_link(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            project = base / "project"
            project.mkdir()
            retained = base / "retained"
            retained.mkdir()
            marker = retained / "history"
            marker.write_bytes(b"unchanged\n")
            graph = project / ".graft"
            graph.symlink_to(retained, target_is_directory=True)
            target = base / "global" / "AGENTS.md"
            host = {**_host(base, base / ".codex/config.toml"), "project_roots": [str(project)]}
            scope = {"schema_version": 1, "agents_targets": [str(target)], "hosts": [host]}
            vault = require_private_directory(base / "vault", create=True)

            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, receipt=receipt)["status"], "aligned")
            self.assertTrue(target.is_file())
            self.assertEqual(graph.readlink(), retained)
            self.assertEqual(marker.read_bytes(), b"unchanged\n")
            with self.assertRaises(ContractError) as denied:
                sbtd_upgrade._preflight_read_only_targets(
                    [{"kind": "skill", "target": str(project), "decision": "replace"}], scope, (),
                )
            self.assertEqual(denied.exception.code, "resource-overlap")

    def test_upgrade_protects_distinct_case_selected_configuration_paths(self) -> None:
        from tests.test_sbtd_upgrade_inventory import build_package, skill_md

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            skills = base / "skills"
            skills.mkdir()
            if os.name == "nt":
                enabled = subprocess.run(
                    ["fsutil", "file", "setCaseSensitiveInfo", str(skills), "enable"],
                    capture_output=True, timeout=30, check=False,
                )
                self.assertEqual(enabled.returncode, 0, enabled.stdout + enabled.stderr)
            onboard = skills / "sbtd-workflow-onboard"
            other = skills / onboard.name.upper() / "project"
            retained = other / ".omp" / ".mcp.json"
            retained.parent.mkdir(parents=True)
            if onboard.exists():
                self.skipTest("requires case-distinct directory entries")
            retained.write_bytes(b'{"mcpServers": {}}\n')
            inside = onboard / "project"
            to_protect = inside / ".omp" / ".mcp.json"
            to_protect.parent.mkdir(parents=True)
            (onboard / "SKILL.md").write_text(skill_md(onboard.name, "old"), encoding="utf-8")
            config = retained.with_name("mcp.json")
            host = {**_host(base, config), "platform": "omp", "project_roots": [str(inside)]}
            vault = require_private_directory(base / "vault", create=True)
            scope = {"schema_version": 1, "skills_roots": [str(skills)], "hosts": [host],
                     "decisions": {str(onboard): "replace"}}
            package = build_package(base)
            plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
            to_protect.write_bytes(b"{}\n")
            self.assertEqual(hosts.plan_retirement(scope)["config_paths"], sorted([
                str(retained), str(to_protect),
            ]))
            with self.assertRaises(ContractError) as denied:
                sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
            self.assertEqual(denied.exception.code, "resource-overlap")
            with (
                mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package),
                self.assertRaises(ContractError) as denied,
            ):
                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(denied.exception.code, "resource-overlap")
            self.assertEqual(retained.read_bytes(), b'{"mcpServers": {}}\n')
            self.assertEqual(to_protect.read_bytes(), b"{}\n")
            self.assertEqual(list(vault.iterdir()), [])

    def test_skills_only_upgrade_requires_a_selected_host_for_a_live_launcher(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            skills = base / "skills"
            onboard = skills / "sbtd-workflow-onboard"
            launcher = onboard / "scripts" / "sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert legacy launcher\n")
            (onboard / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            vault = require_private_directory(base / "vault", create=True)
            scope = {"schema_version": 1, "skills_roots": [str(skills)],
                     "decisions": {str(onboard): "replace"}}
            unselected = base / "unselected" / ".codex" / "config.toml"
            unselected.parent.mkdir(parents=True)
            original = (
                "[mcp_servers.renamed]\ncommand = \"python\"\n"
                f"args = [{json.dumps(str(launcher))}]\n"
            ).encode()
            unselected.write_bytes(original)
            other_launcher = base / "other-onboard" / "scripts" / launcher.name
            other_launcher.parent.mkdir(parents=True)
            other_launcher.write_bytes(b"# launcher for the unrelated domain\n")
            unrelated = _host(base, base / "unrelated" / ".codex" / "config.toml")
            unrelated_config = Path(unrelated["config"])
            unrelated_config.parent.mkdir(parents=True)
            unrelated_config.write_bytes(original.replace(
                json.dumps(str(launcher)).encode(), json.dumps(str(other_launcher)).encode(),
            ))
            for selected in ([], [unrelated], [{**unrelated, "platform": "claude"}],
                             [{**unrelated, "onboard_root": str(base / "other-onboard")}],
                             [{**unrelated, "onboard_root": str(skills)}]):
                with self.subTest(hosts=selected), self.assertRaises(ContractError) as caught:
                    sbtd_upgrade.plan_upgrade({**scope, "hosts": selected}, vault)
                self.assertEqual(caught.exception.code, "scope-conflict")
            self.assertEqual(launcher.read_bytes(), b"# inert legacy launcher\n")
            self.assertEqual(unselected.read_bytes(), original)
            self.assertEqual(list(vault.iterdir()), [])
            affected = {**unrelated, "onboard_root": str(onboard)}
            with self.assertRaises(ContractError) as missing:
                sbtd_upgrade.plan_upgrade({**scope, "hosts": [affected]}, vault)
            self.assertEqual(missing.exception.code, "launcher-scope-unproven")
            selected_scope = {**scope, "hosts": [affected]}
            self._select_empty_counterpart(selected_scope, base)
            bound = sbtd_upgrade.plan_upgrade(selected_scope, vault)
            self.assertEqual(bound["payload"]["status"], "planned")

            preserved = sbtd_upgrade.plan_upgrade(
                {**scope, "decisions": {str(onboard): "preserve"}}, vault,
            )
            self.assertFalse(preserved["payload"]["graftRetirement"]["stop"])
            launcher.unlink()
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertFalse(plan["payload"]["graftRetirement"]["stop"])

            rules = base / "other" / "AGENTS.md"
            previous = sbtd_upgrade.plan_upgrade({**scope, "agents_targets": [str(rules)]}, vault)
            launcher.write_bytes(b"# inert launcher reappeared\n")
            for saved in (False, True):
                with self.subTest(saved=saved):
                    if saved:
                        sbtd_upgrade.save_plan(previous, vault / f"upgrade-plan-{previous['plan_id']}.json")
                    verified = sbtd_upgrade.verify_upgrade(previous)
                    rows = {row["target"]: row["result"] for row in verified["payload"]["resources"]}
                    self.assertEqual(verified["status"], "drift")
                    self.assertEqual((rows[str(onboard)], rows[str(rules)]), ("drift", "missing"))
                    with self.assertRaises(ContractError) as denied:
                        sbtd_upgrade.apply_upgrade(previous, confirmed=previous["plan_id"])
                    self.assertEqual(denied.exception.code, "scope-conflict")
                    self.assertFalse(rules.exists())
                    self.assertEqual(launcher.read_bytes(), b"# inert launcher reappeared\n")

    def test_selected_omp_alternate_reports_dependency_without_write_authority(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / ".omp"
            active = home / "profiles" / "work" / "agent" / "mcp.json"
            alternate = active.with_name(".mcp.json")
            alternate.parent.mkdir(parents=True)
            launcher = base / "retired" / "scripts" / "sbtd_graft_entry.py"
            original = json.dumps({
                "mcpServers": {"legacy": {"command": "fixture-only", "args": [str(launcher)]}},
            }).encode()
            alternate.write_bytes(original)
            host = {**_host(base, active), "platform": "omp", "config_home": str(home)}
            vault = require_private_directory(base / "vault", create=True)
            plan = sbtd_upgrade.plan_upgrade({"schema_version": 1, "hosts": [host]}, vault)
            report = plan["payload"]["graftRetirement"]
            self.assertTrue(report["stop"])
            self.assertEqual(report["candidates"], [])
            (blocked,) = report["blocked"]
            self.assertEqual(blocked["path"], str(alternate))
            self.assertFalse(blocked["write_authority"])
            with self.assertRaises(ContractError) as denied:
                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(denied.exception.code, "blocked-resource")
            self.assertEqual(alternate.read_bytes(), original)
            self.assertFalse(active.exists())
            self.assertEqual(list(vault.iterdir()), [])

    def test_omp_upgrade_observes_only_enabled_inherited_user_registrations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / "home"
            skills = home / "skills"
            onboard = skills / "sbtd-workflow-onboard"
            scope, vault, codex, launcher, original = _codex_retirement_fixture(
                home, remove_file=True, onboard=onboard,
            )
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert legacy launcher fixture\n")
            (onboard / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            omp = home / ".omp"
            settings = omp / "profiles" / "selected" / "agent" / "config.yaml"
            settings.parent.mkdir(parents=True)
            default_settings = omp / "agent" / "config.yml"
            default_settings.parent.mkdir()
            default_settings.write_text("enabledProviders: [all]\n", encoding="utf-8")
            claude = home / ".claude.json"
            claude_bytes = json.dumps({"mcpServers": {"retained": {
                "command": "fixture-only", "args": ["${HOME}/" + launcher.relative_to(home).as_posix()],
            }}}).encode()
            claude.write_bytes(claude_bytes)
            caller = base / "caller"
            caller.mkdir()
            (caller / ".claude.json").write_bytes(b"unselected caller bytes")
            host = scope["hosts"][0]
            host.update(
                platform="omp", config_home=str(omp), config=str(settings.with_name("mcp.json")),
                onboard_root=str(onboard),
            )
            scope.update(skills_roots=[str(skills)], decisions={str(onboard): "replace"})
            with mock.patch.dict(os.environ, {
                "HOME": str(caller), "USERPROFILE": str(caller),
                "CODEX_HOME": str(caller / ".codex"), "CLAUDE_CONFIG_DIR": str(caller),
                "PI_CONFIG_FILES": str(caller / "unselected.yml"),
            }):
                for provider_settings, blocked in (
                    ("{}\n", []),
                    ("enabledProviders: [codex]\n", [str(codex)]),
                    ("enabledProviders: [all]\ndisabledProviders: [codex]\n", [str(claude)]),
                ):
                    with self.subTest(settings=provider_settings):
                        settings.write_text(provider_settings, encoding="utf-8")
                        if blocked:
                            plan = sbtd_upgrade.plan_upgrade(scope, vault)
                            report = plan["payload"]["graftRetirement"]
                            self.assertEqual(plan["payload"]["status"], "blocked")
                            with self.assertRaises(ContractError) as denied:
                                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                            self.assertEqual(denied.exception.code, "blocked-resource")
                        else:
                            read_only = hosts.plan_retirement(
                                scope, vault, retiring_launchers=[str(launcher)], replacement_roots=[str(onboard)],
                                evidence=scope["retirement_evidence"],
                            )
                            report = read_only["disclosure"]
                            with self.assertRaises(ContractError) as denied:
                                sbtd_upgrade.plan_upgrade(scope, vault)
                            self.assertEqual(denied.exception.code, "launcher-scope-unproven")
                        self.assertEqual(report["stop"], bool(blocked), report)
                        self.assertEqual([row["path"] for row in report["blocked"]], blocked)
                        self.assertFalse(any(row["write_authority"] for row in report["blocked"]))
                        self.assertEqual(report["candidates"], [])
                        self.assertEqual(codex.read_bytes(), original)
                        self.assertEqual(claude.read_bytes(), claude_bytes)
                        self.assertEqual(launcher.read_bytes(), b"# inert legacy launcher fixture\n")
                        self.assertEqual(list(vault.iterdir()), [Path(scope["retirement_evidence"][0]["path"])])

    def test_codex_upgrade_observes_shells_and_project_hooks_in_the_selected_account(self):
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home, caller, project = base / "selected", base / "caller", base / "project"
            config = home / ".codex/config.toml"
            hooks = project / ".codex/hooks.json"
            config.parent.mkdir(parents=True)
            hooks.parent.mkdir(parents=True)
            target = home / "old"
            launcher = target / "scripts/sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert fixture\n")
            host = {**_host(base, config), "onboard_root": str(target), "project_roots": [str(project)]}
            environment = {"HOME": str(caller), "USERPROFILE": str(caller), "CODEX_HOME": str(caller / ".codex")}
            prefix = "%USERPROFILE%" if os.name == "nt" else "$HOME"
            shell, flag = ("cmd", "/c") if os.name == "nt" else ("sh", "-c")

            def write_server(script):
                config.write_text(
                    f'[mcp_servers.ordinary]\ncommand = {json.dumps(shell)}\n'
                    f'args = {json.dumps([flag, f"python {prefix}/{script}"])}\n', encoding="utf-8",
                )

            def blocked_paths():
                result = hosts.plan_retirement({"hosts": [host]}, retiring_launchers=[str(launcher)])
                return {item["path"] for item in result["disclosure"]["blocked"]}

            with mock.patch.dict(os.environ, environment, clear=True):
                write_server("tools/ordinary.py")
                self.assertEqual(blocked_paths(), set())
                selected, = hosts.selected_upgrade_launcher_domains([host], (), environ=environment)
                self.assertEqual(selected["context"]["CODEX_HOME"], str(config.parent))
                account_key = "USERPROFILE" if os.name == "nt" else "HOME"
                self.assertEqual(selected["context"][account_key], str(home))
                write_server("old/scripts/sbtd_graft_entry.py")
                self.assertEqual(blocked_paths(), {str(config)})
                # A server override applies inside the shell, not to direct Codex argv.
                separate = caller / launcher.relative_to(home)
                separate.parent.mkdir(parents=True)
                separate.write_bytes(b"# inert unrelated fixture\n")
                with config.open("a", encoding="utf-8") as stream:
                    stream.write(f'[mcp_servers.ordinary.env]\n{account_key} = {json.dumps(str(caller))}\n')
                self.assertEqual(blocked_paths(), set())
                config.write_text(
                    '[mcp_servers.ordinary]\ncommand = "python"\nargs = ["~/old/scripts/sbtd_graft_entry.py"]\n'
                    f'[mcp_servers.ordinary.env]\n{account_key} = {json.dumps(str(caller))}\n', encoding="utf-8",
                )
                self.assertEqual(blocked_paths(), {str(config)})
                write_server("tools/ordinary.py")
                hooks.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
                    {"command": f"python {prefix}/old/scripts/sbtd_graft_entry.py"},
                ]}]}}), encoding="utf-8")
                self.assertEqual(blocked_paths(), {str(hooks)})
                custom = {**host, "config_home": str(base / "custom"), "config": str(base / "custom/config.toml")}
                with self.assertRaises(ContractError) as refused:
                    hosts.selected_upgrade_launcher_domains([custom], (), environ=environment)
                self.assertEqual(refused.exception.code, "launcher-scope-unproven")
                current = {**environment, "CODEX_HOME": custom["config_home"]}
                sealed = dict(selected, configs=[
                    {"role": "codex-mcp", "path": custom["config"]},
                    {"role": "codex-hooks", "path": str(Path(custom["config_home"]) / "hooks.json")},
                ], context={**selected["context"], "CODEX_HOME": custom["config_home"]})
                from_receipt, = hosts.selected_upgrade_launcher_domains([custom], [sealed], environ=environment)
                self.assertEqual(from_receipt["context"], sealed["context"])
                caller_seal = {**sealed, "context": {**environment, "CODEX_HOME": custom["config_home"]}}
                alternate_key = "HOME" if os.name == "nt" else "USERPROFILE"
                redirected = {**selected, "context": {**selected["context"], alternate_key: str(caller)}}
                mixed = {**sealed, "context": {**sealed["context"], alternate_key: str(caller)}}
                for scoped_host, receipt in ((custom, caller_seal), (custom, mixed), (host, redirected)):
                    with self.subTest(host=scoped_host["config_home"]), self.assertRaises(ContractError) as unproved:
                        hosts.selected_upgrade_launcher_domains([scoped_host], [receipt], environ=environment)
                    self.assertEqual(unproved.exception.code, "launcher-scope-unproven")
                with self.assertRaises(ContractError) as conflict:
                    hosts.selected_upgrade_launcher_domains([custom], [sealed], environ=current)
                self.assertEqual(conflict.exception.code, "launcher-scope-unproven")
                active, = hosts.selected_upgrade_launcher_domains([custom], (), environ=current)
                self.assertEqual(active["context"][account_key], str(caller))

    def test_nested_omp_upgrade_binds_current_effective_home_without_guessing_other_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / "home"
            config_home = home / "nested/omp"
            active = config_home / "profiles/work/agent/mcp.json"
            active.parent.mkdir(parents=True)
            active.with_name("config.yml").write_text("enabledProviders: [codex]\n", encoding="utf-8")
            launcher = home / "skills/sbtd-workflow-onboard/scripts/sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert launcher fixture\n")
            codex = home / ".codex/config.toml"
            codex.parent.mkdir()
            original = (
                f'[mcp_servers.inherited]\ncommand = "python"\nargs = [{json.dumps(str(launcher))}]\n'
            ).encode()
            codex.write_bytes(original)
            wrong = config_home.parent / ".codex/config.toml"
            wrong.parent.mkdir()
            wrong.write_bytes(b"inert unselected domain")
            host = {**_host(base, active), "platform": "omp", "config_home": str(config_home),
                    "onboard_root": str(launcher.parent.parent)}
            scope = {"hosts": [host]}
            environment = {"HOME": str(home), "USERPROFILE": str(home)}
            retirement = {"retiring_launchers": [str(launcher)]}
            with mock.patch.dict(os.environ, {
                **environment, "PI_CONFIG_DIR": "nested/omp", "OMP_PROFILE": "work",
            }, clear=True):
                planned = hosts.plan_retirement(scope, **retirement)
                (item,) = planned["disclosure"]["blocked"]
                self.assertEqual(item["path"], str(codex))
                self.assertFalse(item["write_authority"])
                self.assertEqual(planned["disclosure"]["candidates"], [])
                (resource,) = planned["resources"]
                self.assertEqual(
                    (resource["kind"], resource["target"], resource["decision"], resource["desired"]),
                    ("retirement", str(codex), "blocked", None),
                )
                self.assertEqual(resource["details"]["action"], "block")
                self.assertNotIn(str(wrong), planned["config_paths"])
            with mock.patch.dict(os.environ, environment, clear=True):
                with self.assertRaises(ContractError) as denied:
                    hosts.plan_retirement(scope, **retirement)
                self.assertEqual(denied.exception.code, "scope-conflict")
                self.assertFalse(hosts.plan_retirement(scope)["disclosure"]["stop"])
            self.assertEqual(codex.read_bytes(), original)
            self.assertEqual(wrong.read_bytes(), b"inert unselected domain")
            self.assertTrue(launcher.exists())

    def test_omp_project_overrides_are_applied_to_selected_session_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / "home"
            active = home / ".omp" / "agent" / "mcp.json"
            active.parent.mkdir(parents=True)
            settings = active.with_name("config.yml")
            settings.write_text("disabledProviders: [codex]\n", encoding="utf-8")
            disabled = base / "other-project"
            disabled.mkdir()
            project = base / "project"
            native = project / ".omp"
            native.mkdir(parents=True)
            override = native / "config.yml"
            override.write_text("disabledProviders: []\nenabledProviders: [codex]\n", encoding="utf-8")
            codex = home / ".codex" / "config.toml"
            codex.parent.mkdir()
            launcher = home / "skills" / "sbtd-workflow-onboard" / "scripts" / "sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert retired launcher\n")
            original = (
                '[mcp_servers.inherited]\ncommand = "fixture-only"\ncwd = ".."\n'
                f"args = [{json.dumps(launcher.relative_to(home).as_posix())}]\n"
            ).encode()
            codex.write_bytes(original)
            root_mcp = project / ".mcp.json"
            root_mcp.write_text(json.dumps({"mcpServers": {
                "relative": {"command": "fixture-only", "args": [os.path.relpath(launcher, project)]},
            }}), encoding="utf-8")
            host = {**_host(base, active), "platform": "omp", "config_home": str(home / ".omp"),
                    "onboard_root": str(launcher.parent.parent),
                    "project_roots": [str(disabled), str(project)]}
            scope = {"hosts": [host]}

            def blocked_paths():
                view = hosts.plan_retirement(scope, retiring_launchers=[str(launcher)])["disclosure"]
                self.assertEqual(view["candidates"], [])
                self.assertFalse(any(row["write_authority"] for row in view["blocked"]))
                return {row["path"] for row in view["blocked"]}

            self.assertEqual(blocked_paths(), {str(codex), str(root_mcp)})
            override.write_text("mcp:\n  enableProjectConfig: false\n", encoding="utf-8")
            self.assertEqual(blocked_paths(), set())
            settings.write_text("enabledProviders: [codex]\n", encoding="utf-8")
            override.write_text("disabledProviders: [codex, mcp-json]\n", encoding="utf-8")
            (disabled / ".omp").mkdir()
            (disabled / ".omp" / "settings.json").write_text(
                '{"disabledProviders":["codex"]}', encoding="utf-8",
            )
            self.assertEqual(blocked_paths(), {str(codex)})
            self.assertEqual(codex.read_bytes(), original)
            self.assertFalse(active.exists())

    def test_omp_upgrade_guards_only_the_effective_workspace_plugin_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / "home"
            config_name = "selected-omp"
            config_home = home / config_name
            active = config_home / "agent/mcp.json"
            active.parent.mkdir(parents=True)
            launcher = home / "skills/sbtd-workflow-onboard/scripts/sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"inert launcher fixture\n")
            workspace = base / "workspace"
            project = workspace / "packages" / "application"
            project.mkdir(parents=True)
            (workspace / ".git").mkdir()
            registry = Path("plugins/installed_plugins.json")
            effective = workspace / config_name / registry
            stale = (project / ".omp" / registry, base / config_name / registry)
            for path in (effective, *stale):
                path.parent.mkdir(parents=True)
                path.write_bytes(b"metadata presence only; do not parse\n")
            host = {**_host(base, active), "platform": "omp", "config_home": str(config_home),
                    "project_roots": [str(project)], "onboard_root": str(launcher.parent.parent)}
            scope = {"hosts": [host]}
            with mock.patch.dict(os.environ, {
                "HOME": str(home), "USERPROFILE": str(home), "PI_CONFIG_DIR": config_name,
            }, clear=True):
                with self.assertRaises(ContractError) as denied:
                    hosts.plan_retirement(scope, retiring_launchers=[str(launcher)])
                self.assertEqual(denied.exception.code, "invalid-config")
                self.assertTrue(effective.is_file())

                effective.unlink()
                view = hosts.plan_retirement(scope, retiring_launchers=[str(launcher)])["disclosure"]
                self.assertFalse(view["stop"], view)
                self.assertEqual(view["candidates"], [])
            self.assertTrue(launcher.is_file())
            self.assertFalse(active.exists())
            for path in stale:
                self.assertEqual(path.read_bytes(), b"metadata presence only; do not parse\n")

    def test_codex_only_observes_hooks_under_its_config_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            host = _host(base, base / "home" / ".codex" / "config.toml")
            project = base / "project"
            project.mkdir()
            host["project_roots"] = [str(project)]
            unrelated = project / "hooks.json"
            unrelated.write_bytes(b"unrelated project data\n")
            scope = {"hosts": [host]}

            result = hosts.plan_retirement(scope)
            self.assertFalse(result["disclosure"]["stop"])
            self.assertNotIn(str(unrelated), result["config_paths"])
            self.assertEqual(unrelated.read_bytes(), b"unrelated project data\n")
            selected = project / ".codex" / "hooks.json"
            selected.parent.mkdir()
            selected.write_bytes(unrelated.read_bytes())
            result = hosts.plan_retirement(scope)
            self.assertTrue(result["disclosure"]["stop"])
            self.assertEqual(result["config_paths"], [str(selected)])

    def test_selected_project_mcp_blocks_nested_launcher_replacement_without_write_authority(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            skills = base / "skills"
            onboard = skills / "sbtd-workflow-onboard"
            launcher = onboard / "archive" / "old-onboard" / "scripts" / "sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# retained fixture launcher\n")
            (onboard / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            home = base / ".omp"
            active = home / "agent" / "mcp.json"
            first, second = base / "first-project", base / "second-project"
            first.mkdir()
            project_config = second / ".omp" / "mcp.json"
            project_config.parent.mkdir(parents=True)
            document = {
                "mcpServers": {"sbtd-graft": {
                    "type": "stdio",
                    "command": str(base / "python"),
                    "args": ["-E", "-s", str(launcher), "mcp", "--node", str(base / "node"),
                             "--entry", str(base / "cli.js")],
                    "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
                }},
            }
            project_config.write_text(json.dumps(document), encoding="utf-8")
            original = project_config.read_bytes()
            host = {**_host(base, active), "platform": "omp", "config_home": str(home)}
            host["project_roots"] = [str(first), str(second)]
            vault = require_private_directory(base / "vault", create=True)
            proof_path = vault / "historical.json"
            identity = resource_id("json", str(project_config))
            proof_path.write_text(json.dumps({"operationResults": [{
                "phase": "deploy", "resource_id": identity,
                "operation_ids": [operation_id("deploy", identity, "graft-omp-mcp")],
                "dependent_projects": [str(second)], "status": "succeeded", "backup_ref": None,
                "before": {"type": "absent", "checksum": None}, "after": snapshot(project_config),
                "error": None,
            }]}), encoding="utf-8")
            scope = {
                "schema_version": 1, "hosts": [host], "skills_roots": [str(skills)],
                "decisions": {str(onboard): "replace"},
                "retirement_evidence": [{"kind": "operation-results", "path": str(proof_path)}],
            }
            observed = hosts.plan_retirement(scope, vault, replacement_roots=[str(onboard)])
            self.assertTrue(observed["disclosure"]["stop"])
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(plan["payload"]["status"], "blocked")
            report = plan["payload"]["graftRetirement"]
            self.assertEqual(report["candidates"], [])
            (blocked,) = report["blocked"]
            self.assertEqual(blocked["path"], str(project_config))
            self.assertFalse(blocked["write_authority"])
            self.assertFalse(blocked["global_effect"])
            with self.assertRaises(ContractError) as denied:
                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(denied.exception.code, "blocked-resource")
            self.assertEqual(project_config.read_bytes(), original)
            self.assertTrue(launcher.is_file())
            self.assertEqual(list(vault.iterdir()), [proof_path])

    def test_upgrade_observes_selected_cursor_config_without_retirement_authority(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            agent = base / ".omp" / "agent" / "mcp.json"
            project = base / "selected"
            cursor = project / ".cursor" / "mcp.json"
            cursor.parent.mkdir(parents=True)
            launcher = base / "skills" / "sbtd-workflow-onboard" / "scripts" / "sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert fixture launcher\n")
            raw = canonical_json_bytes({"mcpServers": {"renamed": {
                "command": sys.executable,
                "args": [os.path.relpath(launcher, project)],
                "cwd": str(base),  # Not forwarded by the released Cursor provider.
            }}})
            cursor.write_bytes(raw)
            host = {**_host(base, agent), "platform": "omp", "config_home": str(agent.parent.parent),
                    "onboard_root": str(launcher.parent.parent)}
            scope = {"hosts": [{**host, "project_roots": [str(project)]}], "skills_roots": []}
            vault = require_private_directory(base / "vault", create=True)
            environment = {"HOME": str(base), "USERPROFILE": str(base)}
            with mock.patch.dict(os.environ, environment, clear=True):
                result = hosts.plan_retirement(scope, vault, retiring_launchers=[str(launcher)],
                                               replacement_roots=[str(launcher.parent.parent)])
            report = result["disclosure"]
            self.assertTrue(report["stop"])
            self.assertEqual(report["candidates"], [])
            (blocked,) = report["blocked"]
            self.assertEqual(blocked["path"], str(cursor))
            self.assertFalse(blocked["write_authority"])
            self.assertFalse(blocked["global_effect"])
            self.assertEqual(cursor.read_bytes(), raw)
            self.assertEqual(launcher.read_bytes(), b"# inert fixture launcher\n")

    def test_upgrade_apply_rechecks_new_reference_to_a_nested_launcher(self) -> None:
        from tests.test_sbtd_upgrade_inventory import build_package, skill_md

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            package = build_package(base)
            skills = base / "skills"
            onboard = skills / "sbtd-workflow-onboard"
            older = onboard / "versions" / "old-onboard"
            launcher = older / "scripts" / "sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert launcher\n")
            (onboard / "SKILL.md").write_text(skill_md(onboard.name, "old"), encoding="utf-8")
            config = base / ".codex" / "config.toml"
            config.parent.mkdir()
            vault = require_private_directory(base / "vault", create=True)
            host = {**_host(base, config), "onboard_root": str(older)}
            scope = {"schema_version": 1, "skills_roots": [str(skills)], "hosts": [host],
                     "decisions": {str(onboard): "replace"}}
            self._select_empty_counterpart(scope, base)
            plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
            self.assertEqual(plan["payload"]["status"], "planned")
            original = (
                "[mcp_servers.renamed]\ncommand = \"python\"\n"
                f"args = [{json.dumps(str(launcher))}]\n"
            ).encode()
            config.write_bytes(original)
            with (
                mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package),
                self.assertRaises(ContractError) as denied,
            ):
                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(denied.exception.code, "plan-stale")
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual(launcher.read_bytes(), b"# inert launcher\n")
            self.assertEqual(list(vault.iterdir()), [])

    def test_upgrade_rechecks_selected_registration_after_skill_staging(self) -> None:
        from sbtd_migration_files import _stage_tree
        from tests.test_sbtd_upgrade_inventory import build_package, skill_md, skill_names

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            package = build_package(base)
            onboard = base / "skills" / "sbtd-workflow-onboard"
            scope, vault, config, launcher, installed = _codex_retirement_fixture(
                base, remove_file=True, onboard=onboard,
            )
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert launcher\n")
            (onboard / "SKILL.md").write_text(skill_md(onboard.name, "old"), encoding="utf-8")
            scope["skills_roots"] = [str(onboard.parent)]
            scope["decisions"] = {
                str(onboard.parent / name): "replace" if name == onboard.name else "preserve"
                for name in skill_names(package)
            }
            self._select_empty_counterpart(scope, base)
            plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
            self.assertEqual(plan["payload"]["status"], "planned")
            before = snapshot(onboard)
            registration = installed.replace(b"mcp_servers.sbtd-graft", b"mcp_servers.late-entry")

            def register_during_stage(source, state, parent):
                staged = _stage_tree(source, state, parent)
                self.assertFalse(config.exists())
                config.write_bytes(registration)
                return staged

            with mock.patch("sbtd_migration_files._stage_tree", side_effect=register_during_stage):
                receipt = sbtd_upgrade._apply_upgrade_local(
                    plan, confirmed=plan["plan_id"], receipt=None, package_root=package,
                )
            self.assertEqual(receipt["status"], "partial")
            rows = {row["target"]: row for row in receipt["payload"]["resources"]}
            self.assertEqual(rows[str(config)]["result"], "succeeded")
            failed = rows[str(onboard)]
            self.assertEqual((failed["result"], failed["reason"], failed["mutated"]), ("failed", "plan-stale", False))
            self.assertEqual(snapshot(onboard), before)
            self.assertEqual(config.read_bytes(), registration)
            self.assertEqual(snapshot(Path(failed["backup_ref"]["path"])), before)
            self.assertEqual(list(onboard.parent.glob(".sbtd-migration-*")), [])

    def test_supported_host_only_plan_reaches_probe_and_reports_explicit_preserve(self) -> None:
        import jsonschema

        schema = json.loads((SCRIPTS.parent / "upgrade.schema.json").read_text(encoding="utf-8"))
        for platform in ("codex", "omp"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as directory:
                base = retirement_fixture_root(directory)
                home = base / "host-home"
                config = home / ("config.toml" if platform == "codex" else "agent/mcp.json")
                config.parent.mkdir(parents=True)
                url = "https://example.invalid/mcp"
                config.write_bytes(
                    f'[mcp_servers.sbtd-graft-docs]\nurl = "{url}"\n'.encode()
                    if platform == "codex" else json.dumps({
                        "mcpServers": {"sbtd-graft-docs": {"type": "http", "url": url}},
                    }).encode()
                )
                original = config.read_bytes()
                host = {**_host(base, config), "platform": platform, "config_home": str(home)}
                project = base / "project"
                project.mkdir()
                host["project_roots"] = [str(project)]
                vault = require_private_directory(base / "vault", create=True)
                scope = {"schema_version": 1, "hosts": [host]}
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                self.assertEqual(plan["payload"]["resources"], [])
                jsonschema.validate(plan, schema)
                self.assertEqual(sbtd_upgrade.verify_upgrade(plan)["status"], "aligned")
                with mock.patch.object(hosts, "_which", return_value=None), mock.patch.object(hosts, "_spawn") as spawn:
                    verified = sbtd_upgrade.verify_upgrade(plan, probe=True)
                (outcome,) = verified["payload"]["hosts"]["hosts"]
                self.assertEqual(outcome["host"]["checks"]["host_load"]["reason"], "host-cli-not-found")
                spawn.assert_not_called()
                empty_scope = {**scope, "hosts": [{**host, "project_roots": []}]}
                empty_plan = sbtd_upgrade.plan_upgrade(empty_scope, vault)
                self.assertEqual(sbtd_upgrade.verify_upgrade(empty_plan)["status"], "aligned")
                with mock.patch.object(hosts, "_spawn") as spawn:
                    empty_probe = sbtd_upgrade.verify_upgrade(empty_plan, probe=True)
                self.assertEqual(empty_probe["status"], "blocked")
                (unverified,) = empty_probe["payload"]["hosts"]["hosts"]
                self.assertEqual(unverified["host"]["checks"]["host_load"]["reason"], "no-proven-project-root")
                spawn.assert_not_called()
                self.assertEqual(list(vault.iterdir()), [])
                preserved = sbtd_upgrade.plan_upgrade({**scope, "decisions": {str(config): "preserve"}}, vault)
                receipt = sbtd_upgrade.apply_upgrade(preserved, confirmed=preserved["plan_id"])
                self.assertEqual(receipt["status"], "complete")
                self.assertEqual(receipt["payload"]["resources"], [])
                verified = sbtd_upgrade.verify_upgrade(preserved, receipt=receipt)
                self.assertEqual(verified["status"], "exceptions")
                self.assertEqual(verified["payload"]["exceptions"], [str(config)])
                self.assertEqual(config.read_bytes(), original)

    def test_upgrade_refuses_same_bytes_replacement_after_retirement_plan(self) -> None:
        for remove_file in (False, True):
            with self.subTest(remove_file=remove_file), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, _, installed = _codex_retirement_fixture(
                    retirement_fixture_root(directory), remove_file=remove_file,
                )
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                original = config.rename(config.with_suffix(".held"))
                config.write_bytes(installed)
                config.chmod(stat.S_IMODE(original.stat().st_mode))
                self.assertFalse(config.samefile(original))
                self.assertEqual(snapshot(config), snapshot(original))
                before = snapshot(vault)
                with self.assertRaises(ContractError) as refused:
                    sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(refused.exception.code, "plan-stale")
                self.assertEqual(config.read_bytes(), installed)
                self.assertEqual(original.read_bytes(), installed)
                self.assertEqual(snapshot(vault), before)

    def test_recovery_refuses_same_bytes_replacement_after_recovery_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(retirement_fixture_root(directory))
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(recovery["payload"]["status"], "planned")
            retired = config.read_bytes()
            self.assertNotEqual(retired, installed)
            original = config.rename(config.with_suffix(".held"))
            config.write_bytes(retired)
            config.chmod(stat.S_IMODE(original.stat().st_mode))
            self.assertFalse(config.samefile(original))
            fresh = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(fresh["payload"]["status"], "blocked")
            self.assertEqual(fresh["payload"]["steps"][0]["reason"], "live-drift")
            with self.assertRaises(ContractError) as refused:
                sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(refused.exception.code, "plan-stale")
            self.assertEqual(config.read_bytes(), retired)
            self.assertEqual(original.read_bytes(), retired)

    @unittest.skipUnless(os.name == "posix", "POSIX in-place file edits")
    def test_posix_recovery_does_not_adopt_an_edit_after_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, _ = _codex_retirement_fixture(retirement_fixture_root(directory))
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            upgrade = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(upgrade["status"], "complete")
            recovery = sbtd_upgrade.plan_recovery(plan, upgrade)
            before = config.lstat()
            original_reconcile = sbtd_upgrade._reconcile_step
            edited = b'model = "user edited between recovery checks"\n'

            def reconcile_then_edit(step, *args):
                action = original_reconcile(step, *args)
                if action["verb"] == "write":
                    config.write_bytes(edited)
                return action

            with mock.patch.object(sbtd_upgrade, "_reconcile_step", side_effect=reconcile_then_edit):
                restored = sbtd_upgrade._apply_recovery_local(
                    recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=SCRIPTS.parent,
                )
            self.assertEqual(restored["status"], "failed")
            self.assertEqual(restored["payload"]["steps"][0]["reason"], "state-conflict")
            self.assertTrue(os.path.samestat(config.lstat(), before))
            self.assertEqual(config.read_bytes(), edited)

    @unittest.skipUnless(os.name == "posix", "requires POSIX file modes")
    def test_posix_retirement_edit_and_recovery_refuse_mode_drift_while_staging(self) -> None:
        from sbtd_migration_files import _stage

        for phase in ("upgrade", "recovery"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, _, _ = _codex_retirement_fixture(retirement_fixture_root(directory))
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                if phase == "recovery":
                    upgraded = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                    self.assertEqual(upgraded["status"], "complete")
                    recovery = sbtd_upgrade.plan_recovery(plan, upgraded)
                original = config.read_bytes()

                def stage_with_changed_mode(parent, content, **options):
                    staged = _stage(parent, content, **options)
                    if parent == config.parent or (
                        parent.parent == config.parent and parent.name.startswith(".sbtd-retirement-stage-")
                    ):
                        config.chmod(0o640)
                    return staged

                with mock.patch("sbtd_migration_files._stage", side_effect=stage_with_changed_mode):
                    if phase == "upgrade":
                        receipt = sbtd_upgrade._apply_upgrade_local(
                            plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                        )
                    else:
                        receipt = sbtd_upgrade._apply_recovery_local(
                            recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=SCRIPTS.parent,
                        )
                self.assertEqual(receipt["status"], "failed")
                self.assertEqual(config.read_bytes(), original)
                self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o640)

    @unittest.skipUnless(sys.platform.startswith("linux"), "native Linux POSIX file ACLs")
    def test_linux_upgrade_retirement_refuses_named_access_acl_before_apply_or_recovery(self) -> None:
        from tests.test_sbtd_cleanup_legacy import _linux_named_access_acl

        for remove_file in (False, True):
            with self.subTest(remove_file=remove_file), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, _, installed = _codex_retirement_fixture(
                    retirement_fixture_root(directory), remove_file=remove_file,
                )
                config.chmod(0o640)
                before = snapshot(vault)
                with _linux_named_access_acl(config) as acl:
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade.plan_upgrade(scope, vault)
                    self.assertEqual(refused.exception.code, "linux-file-acl-unproven")
                    self.assertEqual(config.read_bytes(), installed)
                    self.assertEqual(os.getxattr(config, "system.posix_acl_access"), acl)
                    self.assertEqual(snapshot(vault), before)

                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                with _linux_named_access_acl(config) as acl:
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                    self.assertEqual(refused.exception.code, "linux-file-acl-unproven")
                    self.assertEqual(config.read_bytes(), installed)
                    self.assertEqual(os.getxattr(config, "system.posix_acl_access"), acl)
                    self.assertEqual(snapshot(vault), before)

                upgrade = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(upgrade["status"], "complete")
                recovery = sbtd_upgrade.plan_recovery(plan, upgrade)
                (step,) = recovery["payload"]["steps"]
                backup = Path(step["backup_ref"]["path"])
                retired = snapshot(config)
                before_recovery = snapshot(vault)
                if not remove_file:
                    with _linux_named_access_acl(config) as acl:
                        preview = sbtd_upgrade.plan_recovery(plan, upgrade)
                        self.assertEqual(preview["payload"]["steps"][0]["reason"], "live-drift")
                        with self.assertRaises(ContractError) as refused:
                            sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                        self.assertEqual(refused.exception.code, "plan-stale")
                        self.assertEqual(os.getxattr(config, "system.posix_acl_access"), acl)
                        self.assertEqual(snapshot(config), retired)
                        self.assertEqual(snapshot(vault), before_recovery)
                with _linux_named_access_acl(backup) as acl:
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade.plan_recovery(plan, upgrade)
                    self.assertEqual(refused.exception.code, "linux-file-acl-unproven")
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                    self.assertEqual(refused.exception.code, "linux-file-acl-unproven")
                    self.assertEqual(os.getxattr(backup, "system.posix_acl_access"), acl)
                    self.assertEqual(snapshot(config), retired)
                    self.assertEqual(snapshot(vault), before_recovery)

                restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                self.assertEqual(restored["status"], "complete")
                self.assertEqual(config.read_bytes(), installed)
                self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o640)

    @unittest.skipUnless(sys.platform.startswith("linux"), "native Linux staged file ACLs")
    def test_linux_upgrade_retirement_refuses_named_acl_on_staged_file(self) -> None:
        from sbtd_migration_files import _stage
        from tests.test_sbtd_cleanup_legacy import _linux_named_access_acl

        for phase in ("edit", "restore-edited", "restore-absent"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                base = retirement_fixture_root(directory)
                scope, vault, config, _, _ = _codex_retirement_fixture(
                    base, remove_file=phase == "restore-absent",
                )
                config.chmod(0o640)
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                if phase != "edit":
                    upgraded = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                    self.assertEqual(upgraded["status"], "complete")
                    recovery = sbtd_upgrade.plan_recovery(plan, upgraded)
                before = snapshot(config)
                sample = base / "acl-sample"
                sample.write_bytes(b"inert fixture")
                sample.chmod(0o640)
                injected = []

                def stage_with_acl(parent, content, **options):
                    destination = _stage(parent, content, **options)
                    if parent.parent == config.parent and parent.name.startswith(".sbtd-retirement-stage-"):
                        os.setxattr(destination, "system.posix_acl_access", acl)
                        injected.append(destination)
                    return destination

                with (
                    _linux_named_access_acl(sample) as acl,
                    mock.patch("sbtd_migration_files._stage", side_effect=stage_with_acl),
                ):
                    if phase == "edit":
                        refused = sbtd_upgrade._apply_upgrade_local(
                            plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                        )
                    else:
                        refused = sbtd_upgrade._apply_recovery_local(
                            recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=SCRIPTS.parent,
                        )
                self.assertEqual(len(injected), 1)
                self.assertEqual((refused["status"], refused["payload"]["failure"]["code"]),
                                 ("failed", "linux-file-acl-unproven"))
                self.assertEqual(snapshot(config), before)
                self.assertEqual(list(config.parent.glob(".sbtd-retirement-stage-*")), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux retirement edit")
    def test_linux_edit_recovers_from_pre_disposal_witness_without_final_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, original = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=False,
            )
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            save = sbtd_upgrade.save_document

            def no_final_commit(path, document, **options):
                if path.name.startswith("commit-intent-"):
                    raise OSError("fixture final commit storage unavailable")
                return save(path, document, **options)

            with mock.patch.object(sbtd_upgrade, "save_document", side_effect=no_final_commit):
                with self.assertRaises(ContractError):
                    sbtd_upgrade._apply_upgrade_local(
                        plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                    )
            self.assertNotEqual(config.read_bytes(), original)
            checkpoint, = vault.glob("upgrade-receipt-*.json")
            recovery = sbtd_upgrade.plan_recovery(plan, json.loads(checkpoint.read_bytes()))
            step, = recovery["payload"]["steps"]
            self.assertEqual((step["target"], step["status"]), (str(config), "actionable"))
            restored = sbtd_upgrade._apply_recovery_local(
                recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=None,
            )
            self.assertEqual(restored["status"], "complete", restored)
            self.assertEqual(config.read_bytes(), original)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux retirement edit")
    def test_linux_retirement_edit_binds_the_saved_attempt_at_publication(self):
        for available in (False, True):
            with self.subTest(available=available), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, _, original = _codex_retirement_fixture(
                    retirement_fixture_root(directory), remove_file=False,
                )
                previous = config.stat()
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                load = sbtd_upgrade._load_document_file
                observed = []

                def read_attempt(path):
                    document = load(path)
                    if path.name.startswith("intent-") and any(config.parent.glob(".sbtd-retirement-stage-*")):
                        observed.append(path)
                        if not available:
                            return {**document, "payload": {**document["payload"], "attempt_id": "0" * 64}}
                    return document

                with mock.patch.object(sbtd_upgrade, "_load_document_file", side_effect=read_attempt):
                    receipt = sbtd_upgrade._apply_upgrade_local(
                        plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                    )
                self.assertTrue(observed)
                row, = receipt["payload"]["resources"]
                witness = sbtd_upgrade._upgrade_pre_disposal_path(observed[0])
                if available:
                    self.assertEqual((receipt["status"], row["mutated"]), ("complete", True), receipt)
                    self.assertEqual(json.loads(witness.read_bytes())["identity"], row["commit_identity"])
                    self.assertNotEqual(config.read_bytes(), original)
                else:
                    self.assertEqual((row["reason"], row["mutated"]), ("evidence-mismatch", False), receipt)
                    self.assertFalse(witness.exists())
                    self.assertEqual(config.read_bytes(), original)
                    self.assertTrue(os.path.samestat(config.stat(), previous))

    @unittest.skipUnless(sys.platform.startswith("linux"), "native Linux upgrade retirement backup")
    def test_linux_upgrade_retirement_rechecks_private_original_at_mutation(self) -> None:
        from contextlib import ExitStack

        import sbtd_migration_files as files
        from tests.test_sbtd_cleanup_legacy import _linux_named_access_acl

        faults = {
            "missing": "preservation-failed",
            "bytes": "preservation-failed",
            "mode": "preservation-failed",
            "acl": "linux-file-acl-unproven",
            "privacy": "privacy-unproven",
            "identity": "state-conflict",
        }
        for remove_file in (False, True):
            for fault, reason in faults.items():
                with (
                    self.subTest(remove_file=remove_file, fault=fault),
                    tempfile.TemporaryDirectory() as directory,
                    ExitStack() as cleanup,
                ):
                    scope, vault, config, _, installed = _codex_retirement_fixture(
                        retirement_fixture_root(directory), remove_file=remove_file,
                    )
                    config.chmod(0o640)
                    live = config.lstat()
                    plan = sbtd_upgrade.plan_upgrade(scope, vault)
                    (resource,) = plan["payload"]["resources"]
                    backup = sbtd_upgrade._upgrade_original_path(vault, plan["plan_id"], resource["id"])
                    check = "_hash_file" if remove_file else "_require_plain_linux_file_acl"
                    observe = getattr(files, check)
                    injected = False

                    def observe_and_drift(path, *args, **options):
                        nonlocal injected
                        result = observe(path, *args, **options)
                        at_cutover = (
                            path.name == "original" and path.parent.name.startswith(".sbtd-migration-held-")
                            if remove_file else
                            path == config and any(config.parent.glob(".sbtd-retirement-stage-*/.sbtd-migration-*"))
                        )
                        if injected or not at_cutover:
                            return result
                        injected = True
                        self.assertEqual(backup.read_bytes(), installed)
                        if fault == "missing":
                            backup.unlink()
                        elif fault == "bytes":
                            backup.write_bytes(b"# Changed fixture original\n")
                        elif fault == "mode":
                            backup.chmod(0o600)
                        elif fault == "acl":
                            cleanup.enter_context(_linux_named_access_acl(backup))
                        elif fault == "privacy":
                            backup.parent.chmod(0o750)
                        else:
                            copy = backup.with_suffix(".fixture-copy")
                            copy.write_bytes(installed)
                            copy.chmod(0o640)
                            copy.replace(backup)
                        return result

                    with mock.patch.object(files, check, side_effect=observe_and_drift):
                        refused = sbtd_upgrade._apply_upgrade_local(
                            plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                        )
                    self.assertTrue(injected)
                    self.assertEqual(refused["status"], "failed")
                    (row,) = refused["payload"]["resources"]
                    self.assertEqual((row["result"], row["reason"]), ("failed", reason))
                    self.assertIs(row["mutated"], False)
                    self.assertNotIn("commit_identity", row)
                    self.assertEqual(list((vault / "intents").glob("commit-intent-*.json")), [])
                    self.assertTrue(os.path.samestat(live, config.lstat()))
                    self.assertEqual(stat.S_IMODE(config.lstat().st_mode), 0o640)
                    self.assertEqual(config.read_bytes(), installed)
                    recovery = sbtd_upgrade.plan_recovery(plan, refused)
                    self.assertEqual(recovery["payload"]["steps"], [])

    @unittest.skipUnless(sys.platform == "darwin", "native Darwin extended file ACLs")
    def test_darwin_upgrade_retirement_blocks_extended_file_acl_without_dropping_it(self) -> None:
        from contextlib import contextmanager
        from sbtd_migration_files import _stage

        rule = "everyone allow readattr"

        def set_acl(path, operator):
            result = subprocess.run(["/bin/chmod", operator, rule, str(path)], capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)

        @contextmanager
        def added_acl(path):
            set_acl(path, "+a")
            try:
                yield
                listing = subprocess.run(["/bin/ls", "-le", str(path)], check=True, capture_output=True, timeout=5)
                self.assertIn(rule.encode(), listing.stdout)
            finally:
                set_acl(path, "-a")

        for remove_file in (False, True):
            with self.subTest(remove_file=remove_file), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, _, installed = _codex_retirement_fixture(
                    retirement_fixture_root(directory), remove_file=remove_file,
                )
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                before = snapshot(vault)
                with added_acl(config):
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade.plan_upgrade(scope, vault)
                    self.assertEqual(refused.exception.code, "tree-permissions-unproven")
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                    self.assertEqual(refused.exception.code, "tree-permissions-unproven")
                    self.assertEqual(config.read_bytes(), installed)
                    self.assertEqual(snapshot(vault), before)
                    verified = sbtd_upgrade.verify_upgrade(plan)
                    self.assertEqual(verified["payload"]["resources"][0]["result"], "blocked")

                upgrade = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(upgrade["status"], "complete")
                recovery = sbtd_upgrade.plan_recovery(plan, upgrade)
                (step,) = recovery["payload"]["steps"]
                self.assertIn("darwin_provenance", step)
                backup = Path(step["backup_ref"]["path"])
                retired = snapshot(config)
                before = snapshot(vault)
                for protected in (backup,) if remove_file else (config, backup):
                    with added_acl(protected):
                        with self.assertRaises(ContractError) as denied:
                            sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                        self.assertEqual(denied.exception.code,
                                         "plan-stale" if protected == config else "tree-permissions-unproven")
                        self.assertEqual(snapshot(vault), before)
                        self.assertEqual(snapshot(config), retired)
                if remove_file:
                    original = backup.lstat()
                    staged = []

                    def stage_with_acl(parent, content, **options):
                        pending = _stage(parent, content, **options)
                        if parent.parent == config.parent and parent.name.startswith(".sbtd-retirement-stage-"):
                            candidate = Path(pending)
                            self.assertFalse(os.path.samestat(original, candidate.lstat()))
                            set_acl(candidate, "+a")
                            staged.append(candidate)
                        return pending

                    with mock.patch("sbtd_migration_files._stage", side_effect=stage_with_acl):
                        refused = sbtd_upgrade._apply_recovery_local(
                            recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=SCRIPTS.parent,
                        )
                    # The fresh private candidate must pass its privacy check before metadata replay.
                    self.assertEqual((refused["status"], refused["payload"]["failure"]["code"]),
                                     ("failed", "privacy-unproven"))
                    (candidate,) = staged
                    self.assertFalse(candidate.parent.exists())
                    self.assertFalse(config.exists())
                    self.assertEqual(list((vault / "intents").glob("commit-rintent-*.json")), [])
                    self.assertTrue(os.path.samestat(original, backup.lstat()))
                    self.assertEqual(backup.read_bytes(), installed)
                restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                self.assertEqual(restored["status"], "complete")
                self.assertEqual(config.read_bytes(), installed)

    @unittest.skipUnless(sys.platform == "darwin", "native Darwin backup ACLs")
    def test_darwin_upgrade_retirement_checks_backup_acl_before_copy(self) -> None:
        from tests.test_sbtd_native_cleanup_privacy import _set_darwin_acl

        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(retirement_fixture_root(directory))
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            (resource,) = plan["payload"]["resources"]
            backup = sbtd_upgrade._upgrade_original_path(vault, plan["plan_id"], resource["id"])
            open_file = os.open
            observed = []

            def create_with_acl(path, flags, *args, **options):
                fd = open_file(path, flags, *args, **options)
                if flags & os.O_EXCL and backup.exists() and os.path.samestat(os.fstat(fd), backup.stat()):
                    duplicate = os.dup(fd)
                    self.addCleanup(os.close, duplicate)
                    observed.append(duplicate)
                    _set_darwin_acl(backup, "everyone allow readattr")
                return fd

            with (
                mock.patch.object(os, "open", side_effect=create_with_acl),
                self.assertRaises(ContractError) as refused,
            ):
                sbtd_upgrade._apply_upgrade_local(
                    plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                )
            self.assertEqual(refused.exception.code, "privacy-unproven")
            (descriptor,) = observed
            self.assertEqual(os.fstat(descriptor).st_size, 0)
            self.assertFalse(backup.exists())
            self.assertEqual(config.read_bytes(), installed)
            self.assertEqual(list(vault.glob("upgrade-receipt-*.json")), [])

            receipt = sbtd_upgrade._apply_upgrade_local(
                plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
            )
            self.assertEqual(receipt["status"], "complete")
            self.assertEqual(backup.read_bytes(), installed)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin file cutover")
    def test_darwin_upgrade_rechecks_backup_and_intent_at_native_cutover(self) -> None:
        import sbtd_migration_files as native

        for remove_file in (False, True):
            for fault in ("intact", "backup", "intent"):
                with self.subTest(remove_file=remove_file, fault=fault), tempfile.TemporaryDirectory() as directory:
                    scope, vault, config, _, installed = _codex_retirement_fixture(
                        retirement_fixture_root(directory), remove_file=remove_file,
                    )
                    plan = sbtd_upgrade.plan_upgrade(scope, vault)
                    (resource,) = plan["payload"]["resources"]
                    backup = sbtd_upgrade._upgrade_original_path(vault, plan["plan_id"], resource["id"])
                    live = config.lstat()
                    read_provenance = native._darwin_member_provenance
                    observed = []

                    def after_native_read(path, info, **kwargs):
                        mark = read_provenance(path, info, **kwargs)
                        at_cutover = (
                            path.name == "original" and path.parent.name.startswith(".sbtd-migration-held-")
                            if remove_file else
                            path == config and any(config.parent.glob(".sbtd-retirement-stage-*"))
                        )
                        if not observed and at_cutover:
                            intent, = (vault / "intents").glob("intent-*.json")
                            self.assertEqual(backup.read_bytes(), installed)
                            self.assertEqual(json.loads(intent.read_bytes())["payload"]["target"], str(config))
                            selected = {"intact": None, "backup": backup, "intent": intent}[fault]
                            observed.append(selected)
                            if selected is not None:
                                selected.rename(selected.with_name(selected.name + ".parked"))
                        return mark

                    with mock.patch.object(native, "_darwin_member_provenance", side_effect=after_native_read):
                        result = sbtd_upgrade._apply_upgrade_local(
                            plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                        )
                    selected, = observed
                    if fault != "intact":
                        self.assertEqual(result["status"], "failed")
                        (row,) = result["payload"]["resources"]
                        self.assertIs(row["mutated"], False)
                        self.assertNotIn("commit_identity", row)
                        self.assertEqual(list((vault / "intents").glob("commit-intent-*.json")), [])
                        self.assertTrue(os.path.samestat(live, config.lstat()))
                        self.assertEqual(config.read_bytes(), installed)
                        self.assertEqual(stat.S_IMODE(config.lstat().st_mode), stat.S_IMODE(live.st_mode))
                        self.assertEqual(list(config.parent.glob(".sbtd-migration-held-*")), [])
                        selected.with_name(selected.name + ".parked").rename(selected)
                        result = sbtd_upgrade._apply_upgrade_local(
                            plan, confirmed=plan["plan_id"], receipt=result, package_root=SCRIPTS.parent,
                        )
                    self.assertEqual(result["status"], "complete", result)
                    self.assertEqual(snapshot(config), resource["desired"])
                    self.assertEqual(backup.read_bytes(), installed)
                    if not remove_file:
                        self.assertIn(b'model = "keep-me"', config.read_bytes())

    def test_case_alias_receipt_binds_the_canonical_config_cutover(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, alias, _, installed = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=True, config_name="CONFIG.TOML",
            )
            config = alias.with_name("config.toml")
            if not config.is_file():
                self.skipTest("requires a case-insensitive directory")
            self.assertTrue(config.samefile(alias))
            scope["decisions"] = {str(alias): "replace"}
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(plan["payload"]["scope"]["hosts"][0]["config"], str(alias))
            self.assertEqual(plan["payload"]["scope"]["decisions"], {str(config): "replace"})
            (resource,) = plan["payload"]["resources"]
            self.assertEqual(resource["target"], str(config))
            self.assertEqual(plan["payload"]["status"], "planned", plan["payload"]["graftRetirement"])
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            self.assertFalse(alias.exists())
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=receipt)
            self.assertEqual(receipt["payload"]["resources"][0]["result"], "skipped-complete")
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, receipt=receipt)["status"], "aligned")
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(restored["status"], "complete")
            self.assertEqual(config.read_bytes(), installed)

    @unittest.skipUnless(os.name == "nt", "Windows directory short-name alias")
    def test_upgrade_accepts_physical_config_parent_alias(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, original = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=True,
            )
            buffer = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetShortPathNameW(str(config.parent), buffer, len(buffer))
            self.assertLess(length, len(buffer))
            if not length or buffer.value.casefold() == str(config.parent).casefold():
                self.skipTest("requires an available directory short name")
            alternate = Path(buffer.value) / "CONFIG.TOML"
            self.assertTrue(alternate.samefile(config))
            scope["hosts"][0]["config"] = str(alternate)
            scope["decisions"] = {str(alternate): "replace"}

            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(plan["payload"]["status"], "planned")
            self.assertEqual([row["target"] for row in plan["payload"]["resources"]], [str(config)])
            self.assertEqual(plan["payload"]["scope"]["hosts"][0]["config"], str(alternate))
            self.assertEqual(plan["payload"]["scope"]["decisions"], {str(config): "replace"})
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            self.assertFalse(config.exists())
            self.assertFalse(alternate.exists())
            with self.assertRaises(ContractError) as caught:
                hosts.verify_hosts(scope)
            self.assertEqual(caught.exception.code, "scope-conflict")

            retry = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=receipt)
            (row,) = retry["payload"]["resources"]
            self.assertEqual(row["result"], "skipped-complete")
            self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), original)
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, receipt=retry)["status"], "aligned")
            recovery = sbtd_upgrade.plan_recovery(plan, retry)
            restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(restored["status"], "complete")
            self.assertEqual(alternate.read_bytes(), original)

    def test_omp_case_alias_withdrawal_survives_completed_removal(self) -> None:
        from onboard_contracts import canonical_json_bytes
        from tests.test_sbtd_retirement import _result
        from tests.test_sbtd_upgrade_inventory import build_runtime_package, skill_md, skill_names

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / "home"
            config_home = home / ".omp"
            agent = config_home / "agent"
            agent.mkdir(parents=True)
            alias = home / ".OMP"
            if not alias.is_dir() or not alias.samefile(config_home):
                self.skipTest("requires a case-insensitive config root")
            config = alias / "agent" / "mcp.json"
            declared = config.with_name("MCP.JSON")
            onboard = home / "skills" / "sbtd-workflow-onboard"
            launcher = onboard / "scripts" / "sbtd_graft_entry.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# inert legacy launcher\n")
            (onboard / "SKILL.md").write_text(skill_md(onboard.name, "old"), encoding="utf-8")
            # Match the rc.2 OMP deployment producer: canonical JSON and one
            # successful configure-graft operation at the then-active spelling.
            original = canonical_json_bytes({"mcpServers": {"sbtd-graft": {
                "type": "stdio", "command": str(base / "python"),
                "args": ["-E", "-s", str(launcher), "mcp", "--node",
                         str(base / "node"), "--entry", str(base / "cli.js")],
                "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
            }}})
            config.write_bytes(original)
            vault = require_private_directory(base / "vault", create=True)
            evidence = vault / "operation-results.json"
            result = _result(
                str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
            )
            evidence.write_bytes(canonical_json_bytes({"graftWiring": {
                "operationResults": [{**result, "dependent_projects": []}],
            }}))
            package = build_runtime_package(base)
            scope = {
                "schema_version": 1,
                "skills_roots": [str(onboard.parent)],
                "hosts": [{**_host(base, declared), "id": "omp", "platform": "omp", "config_home": str(config_home)}],
                "decisions": {
                    str(onboard.parent / name): "replace" if name == onboard.name else "preserve"
                    for name in skill_names(package)
                },
                "retirement_evidence": [{"kind": "operation-results", "path": str(evidence)}],
            }
            scope["decisions"][str(declared)] = "replace"
            self._select_empty_counterpart(scope, home)
            with (
                mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package),
                mock.patch.dict(os.environ, {
                    "HOME": str(home), "USERPROFILE": str(home), "PI_CONFIG_DIR": ".omp",
                    "PI_CODING_AGENT_DIR": "", "PI_CONFIG_FILES": "", "OMP_PROFILE": "", "PI_PROFILE": "",
                    "XDG_DATA_HOME": "", "CLAUDE_CONFIG_DIR": str(home / ".claude"), "NODE_ENV": "development",
                }),
            ):
                plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
                self.assertEqual(plan["payload"]["status"], "planned")
                self.assertEqual(plan["payload"]["scope"]["decisions"][str(config)], "replace")
                self.assertEqual(plan["payload"]["graftRetirement"]["candidates"][0]["path"], str(config))
                receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(receipt["status"], "complete", receipt["payload"]["failure"])
                self.assertFalse((agent / "mcp.json").exists())
                self.assertFalse(launcher.exists())
                retry = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=receipt)
                results = {row["target"]: row for row in retry["payload"]["resources"]}
                self.assertEqual(results[str(config)]["result"], "skipped-complete")
                self.assertEqual(results[str(onboard)]["result"], "skipped-complete")
                self.assertEqual(Path(results[str(config)]["backup_ref"]["path"]).read_bytes(), original)

    def test_graph_disclosure_change_does_not_stale_a_retirement_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, _, installed = _codex_retirement_fixture(base, remove_file=True)
            project = base / "project"
            project.mkdir()
            scope["hosts"][0]["project_roots"] = [str(project)]
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(config.read_bytes(), installed)
            graph = project / "graft"
            graph.mkdir()
            marker = graph / "historical-data"
            marker.write_bytes(b"retained\n")
            refreshed = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertNotEqual(plan["payload"]["graftRetirement"]["manual"], refreshed["payload"]["graftRetirement"]["manual"])
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            self.assertFalse(config.exists())
            self.assertEqual(marker.read_bytes(), b"retained\n")

    def test_file_removal_does_not_block_sibling_edit_or_scoped_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, _, original_config = _codex_retirement_fixture(base, remove_file=True)
            agents, retained_rules, original_agents = _project_fence_fixture(scope, vault, base)
            global_rules = base / "global" / "AGENTS.md"
            global_rules.parent.mkdir()
            scope["agents_targets"] = [str(global_rules)]
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            actual_order = []
            write = sbtd_upgrade._write_resource

            def observe(resource, fresh, backup, package, expected, mutation, before_withdrawal):
                target = Path(resource["target"])
                actual_order.append(target)
                if target == agents:
                    self.assertFalse(config.exists())
                    self.assertEqual(Path(backup["path"]).read_bytes(), original_agents)
                if target == global_rules:
                    self.assertEqual(agents.read_bytes(), retained_rules)
                return write(resource, fresh, backup, package, expected, mutation, before_withdrawal)

            with mock.patch.object(sbtd_upgrade, "_write_resource", side_effect=observe):
                receipt = sbtd_upgrade._apply_upgrade_local(
                    plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                )
            self.assertEqual(receipt["status"], "complete")
            self.assertEqual(actual_order, [config, agents, global_rules])
            self.assertFalse(config.exists())
            self.assertEqual(agents.read_bytes(), retained_rules)
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, receipt=receipt)["status"], "aligned")
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(restored["status"], "complete")
            self.assertEqual(config.read_bytes(), original_config)
            self.assertEqual(agents.read_bytes(), original_agents)
            self.assertFalse(global_rules.exists())

    def test_recovery_restores_skill_before_reactivating_host_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            onboard = base / "skills" / "sbtd-workflow-onboard"
            scope, vault, config, launcher, installed = _codex_retirement_fixture(
                base, remove_file=True, onboard=onboard,
            )
            launcher.parent.mkdir(parents=True)
            original_launcher = b"# Original fixture launcher\n"
            launcher.write_bytes(original_launcher)
            (onboard / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            scope["skills_roots"] = [str(onboard.parent)]
            scope["decisions"] = {str(onboard): "replace"}
            self._select_empty_counterpart(scope, base)

            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            self.assertEqual(receipt["payload"]["resources"][0]["target"], str(config))
            self.assertFalse(config.exists())
            self.assertFalse(launcher.exists())

            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            with mock.patch.object(
                sbtd_upgrade, "restore_directory_reference",
                side_effect=ContractError("write-failed", "fixture stopped at Skill restore"),
            ):
                failed = sbtd_upgrade._apply_recovery_local(
                    recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=None,
                )
            outcomes = {row["target"]: row for row in failed["payload"]["steps"]}
            self.assertEqual(outcomes[str(onboard)]["result"], "failed")
            self.assertEqual(outcomes[str(config)]["result"], "pending")
            self.assertFalse(config.exists())
            self.assertFalse(launcher.exists())

            restored = sbtd_upgrade.apply_recovery(
                recovery, confirmed=recovery["recovery_id"], receipt=failed,
            )
            self.assertEqual(restored["status"], "complete")
            order = [row["target"] for row in restored["payload"]["steps"]]
            self.assertLess(order.index(str(onboard)), order.index(str(config)))
            self.assertEqual(launcher.read_bytes(), original_launcher)
            self.assertEqual(config.read_bytes(), installed)

    def test_recovery_restores_originally_dangling_registration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, launcher, installed = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=True,
            )
            launcher.unlink()
            original_mode = stat.S_IMODE(config.stat().st_mode)
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            (candidate,) = plan["payload"]["graftRetirement"]["candidates"]
            self.assertEqual((candidate["classification"], candidate["launcher"]["presence"]),
                             ("dangling", "absent"))
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            self.assertFalse(config.exists())

            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(recovery["payload"]["status"], "planned")
            launcher.write_bytes(b"# Newly occupied fixture launcher\n")
            blocked = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(blocked["payload"]["steps"][0]["reason"], "launcher-dependency-conflict")
            before = snapshot(vault)
            with self.assertRaises(ContractError) as stale:
                sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(stale.exception.code, "plan-stale")
            self.assertEqual(snapshot(vault), before)
            self.assertFalse(config.exists())
            launcher.unlink()
            restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(restored["status"], "complete")
            self.assertEqual(config.read_bytes(), installed)
            self.assertEqual(stat.S_IMODE(config.stat().st_mode), original_mode)
            self.assertFalse(launcher.exists())

    def test_retirement_refuses_created_file_claiming_hooks_from_different_runtimes(self) -> None:
        from tests.test_sbtd_retirement import _result, released_codex_hook_groups, released_codex_hooks_bytes

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            vault = require_private_directory(base / "vault", create=True)
            config = base / ".codex/config.toml"
            config.parent.mkdir()
            hooks = config.with_name("hooks.json")
            host = _host(base, config)
            dangling, live = (base / name / "scripts/sbtd_graft_entry.py" for name in ("dangling", "live"))
            live.parent.mkdir(parents=True)
            live.write_bytes(b"# Inert fixture launcher\n")
            first, second = (
                released_codex_hook_groups(launcher, base, host["runtime"]["node"], host["runtime"]["cli"])
                for launcher in (dangling, live)
            )
            installed = released_codex_hooks_bytes({"hooks": {
                event: [group, second[event]] for event, group in first.items()
            }})
            hooks.write_bytes(installed)
            evidence = vault / "hook-results.json"
            evidence.write_text(json.dumps({"operationResults": [
                _result(str(hooks), "json", "graft-hooks", {"type": "absent", "checksum": None}, snapshot(hooks))
            ]}), encoding="utf-8")
            plan = sbtd_upgrade.plan_upgrade({
                "schema_version": 1, "hosts": [host],
                "retirement_evidence": [{"kind": "operation-results", "path": str(evidence)}],
            }, vault)
            self.assertEqual(plan["payload"]["status"], "blocked")
            self.assertEqual(plan["payload"]["graftRetirement"]["candidates"], [])
            self.assertEqual(hooks.read_bytes(), installed)
            self.assertEqual(live.read_bytes(), b"# Inert fixture launcher\n")
            self.assertFalse(dangling.exists())

    def test_recovery_checks_each_launcher_in_a_proven_hook_write_chain(self) -> None:
        from tests.test_sbtd_retirement import _result, released_codex_hook_groups, released_codex_hooks_bytes

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            vault = require_private_directory(base / "vault", create=True)
            config = base / ".codex/config.toml"
            config.parent.mkdir()
            hooks = config.with_name("hooks.json")
            host = _host(base, config)
            dangling, live = (base / name / "scripts/sbtd_graft_entry.py" for name in ("dangling", "live"))
            live.parent.mkdir(parents=True)
            live.write_bytes(b"# Inert fixture launcher\n")
            first_hooks, second_hooks = (
                released_codex_hook_groups(launcher, base, host["runtime"]["node"], host["runtime"]["cli"])
                for launcher in (dangling, live)
            )

            intermediate = vault / "first-original.json"
            intermediate.write_bytes(released_codex_hooks_bytes({"hooks": {
                event: [group] for event, group in first_hooks.items()
            }}))
            middle = snapshot(intermediate)
            installed = released_codex_hooks_bytes({"hooks": {
                event: [group, second_hooks[event]] for event, group in first_hooks.items()
            }})
            hooks.write_bytes(installed)
            first = _result(str(hooks), "json", "graft-hooks", {"type": "absent", "checksum": None}, middle)
            second = _result(str(hooks), "json", "graft-hooks", middle, snapshot(hooks),
                             {"path": str(intermediate), "state": middle})
            evidence = vault / "hook-results.json"
            evidence.write_bytes(canonical_json_bytes({"operationResults": [first, second]}))
            plan = sbtd_upgrade.plan_upgrade({
                "schema_version": 1, "hosts": [host],
                "retirement_evidence": [{"kind": "operation-results", "path": str(evidence)}],
            }, vault)
            (candidate,) = plan["payload"]["graftRetirement"]["candidates"]
            self.assertEqual((candidate["entry"], candidate["classification"]), ("multiple", "dangling"))
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            self.assertFalse(hooks.exists())

            held = live.with_suffix(".held")
            live.rename(held)
            denied = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(denied["payload"]["steps"][0]["reason"], "launcher-dependency-conflict")
            self.assertFalse(hooks.exists())
            held.rename(live)
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(restored["status"], "complete")
            self.assertEqual(hooks.read_bytes(), installed)
            self.assertFalse(dangling.exists())

    def test_recovery_rechecks_launcher_without_skill_restore_step(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, launcher, installed = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=True,
            )
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual([step["target"] for step in recovery["payload"]["steps"]], [str(config)])
            retained = launcher.with_suffix(".held")
            launcher.rename(retained)

            denied = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(denied["payload"]["status"], "blocked")
            self.assertEqual(denied["payload"]["steps"][0]["reason"], "launcher-dependency-conflict")
            before = snapshot(vault)
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(caught.exception.code, "plan-stale")
            self.assertEqual(snapshot(vault), before)
            self.assertFalse(config.exists())
            self.assertFalse(launcher.exists())

            retained.rename(launcher)
            restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(restored["status"], "complete")
            self.assertEqual(config.read_bytes(), installed)

    def test_recovery_rechecks_originally_absent_launcher_at_publication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, launcher, installed = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=True,
            )
            launcher.unlink()
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            upgrade = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            recovery = sbtd_upgrade.plan_recovery(plan, upgrade)
            write = sbtd_upgrade.write_file
            foreign = b"# Late fixture launcher\n"

            def stage_then_occupy(path, content, expected, *, before_publish, **options):
                def occupy():
                    self.assertFalse(config.exists())
                    launcher.write_bytes(foreign)
                    before_publish()

                return write(path, content, expected, before_publish=occupy, **options)

            def execute_recovery(_runner, _argv, **_options):
                return sbtd_upgrade._apply_recovery_local(
                    recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=None,
                )

            with (
                mock.patch.object(sbtd_upgrade, "_run_isolated", execute_recovery),
                mock.patch.object(sbtd_upgrade, "write_file", stage_then_occupy),
            ):
                result = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(result["status"], "failed")
            self.assertIn(result["payload"]["failure"]["code"], {"plan-stale", "launcher-dependency-conflict"})
            self.assertFalse(config.exists())
            self.assertEqual(launcher.read_bytes(), foreign)
            (step,) = recovery["payload"]["steps"]
            self.assertEqual(Path(step["backup_ref"]["path"]).read_bytes(), installed)

    def test_recovery_never_credits_matching_foreign_registration(self) -> None:
        for committed in (False, True):
            with self.subTest(committed=committed), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, launcher, installed = _codex_retirement_fixture(
                    retirement_fixture_root(directory), remove_file=True,
                )
                if not committed:
                    launcher.unlink()
                matching = config.with_name("matching.toml")
                matching.write_bytes(installed)
                matching.chmod(stat.S_IMODE(config.stat().st_mode))
                identity = matching.stat()
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                receipt = sbtd_upgrade._apply_upgrade_local(
                    plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                )
                recovery = sbtd_upgrade.plan_recovery(plan, receipt)
                write = sbtd_upgrade.write_file

                def occupy_before_publication(path, content, expected, *, before_publish, **options):
                    def occupy() -> None:
                        before_publish()
                        matching.replace(config)

                    return write(path, content, expected, before_publish=occupy, **options)

                with mock.patch.object(
                    sbtd_upgrade, "write_file", write if committed else occupy_before_publication,
                ):
                    first = sbtd_upgrade._apply_recovery_local(
                        recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=None,
                    )
                (row,) = first["payload"]["steps"]
                if committed:
                    self.assertEqual(row["result"], "succeeded")
                    self.assertRegex(row["publication_id"], r"^[0-9a-f]{64}$")
                    matching.replace(config)
                else:
                    self.assertEqual(row["result"], "failed")
                    self.assertNotIn("publication_id", row)
                before = snapshot(vault)
                with self.assertRaises(ContractError) as denied:
                    sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"], receipt=first)
                self.assertEqual(denied.exception.code, "plan-stale")
                self.assertEqual(snapshot(vault), before)
                self.assertEqual(config.read_bytes(), installed)
                self.assertTrue(os.path.samestat(config.stat(), identity))

    @unittest.skipUnless(os.name == "posix", "POSIX retirement staging")
    def test_recovery_preserves_disposal_failure_after_receipt_loss(self) -> None:
        import sbtd_migration_files as native

        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=True,
            )
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            upgrade = sbtd_upgrade._apply_upgrade_local(
                plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
            )
            recovery = sbtd_upgrade.plan_recovery(plan, upgrade)
            recovery_id = recovery["recovery_id"]
            release = native._release_removal_holder
            save = sbtd_upgrade._save_once
            held = []

            def fail_disposal(holder, identity):
                if holder.name.startswith(".sbtd-retirement-stage-") and config.is_file():
                    (proof,) = (vault / "intents").glob("commit-rintent-*.json")
                    self.assertRegex(json.loads(proof.read_bytes())["identity"], r"^[0-9a-f]{64}$")
                    held.append(holder)
                    raise native.RetainedObjectError(holder)
                release(holder, identity)

            def lose_failed_receipt(path, document, root):
                if path.name.startswith("upgrade-recovery-receipt-") and document["payload"]["failure"] is not None:
                    raise OSError("fixture lost the cumulative disposal receipt")
                return save(path, document, root)

            with (
                mock.patch.object(native, "_release_removal_holder", fail_disposal),
                mock.patch.object(sbtd_upgrade, "_save_once", lose_failed_receipt),
                self.assertRaises(ContractError) as interrupted,
            ):
                sbtd_upgrade._apply_recovery_local(recovery, confirmed=recovery_id, receipt=None, package_root=None)
            self.assertEqual(interrupted.exception.code, "write-failed")
            self.assertEqual(config.read_bytes(), installed)
            identity = config.stat()
            (holder,) = held
            self.assertTrue(holder.is_dir())
            checkpoint = json.loads(Path(interrupted.exception.details["batch"]["checkpoint"]["path"]).read_bytes())
            with self.assertRaises(ContractError) as denied:
                sbtd_upgrade._apply_recovery_local(recovery, confirmed=recovery_id, receipt=checkpoint, package_root=None)
            self.assertEqual(denied.exception.code, "foreign-content-conflict")
            self.assertTrue(holder.is_dir())
            holder.rmdir()
            retry = sbtd_upgrade._apply_recovery_local(
                recovery, confirmed=recovery_id, receipt=checkpoint, package_root=None,
            )
            self.assertEqual(retry["payload"]["steps"][0]["result"], "reconciled")
            self.assertTrue(os.path.samestat(config.stat(), identity))

    @unittest.skipUnless(os.name == "posix", "POSIX retirement staging")
    def test_recovery_rechecks_restored_skill_at_config_publication(self) -> None:
        from sbtd_migration_files import _stage
        from tests.test_sbtd_upgrade_inventory import build_runtime_package, skill_md, skill_names

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            package = build_runtime_package(base)
            onboard = base / "skills/sbtd-workflow-onboard"
            scope, vault, config, launcher, _ = _codex_retirement_fixture(base, remove_file=True, onboard=onboard)
            launcher.parent.mkdir(parents=True)
            launcher.write_bytes(b"# Original fixture launcher\n")
            (onboard / "SKILL.md").write_text(skill_md(onboard.name, "old"), encoding="utf-8")
            scope.update(skills_roots=[str(onboard.parent)], decisions={
                str(onboard.parent / name): "replace" if name == onboard.name else "preserve"
                for name in skill_names(package)
            })
            self._select_empty_counterpart(scope, base)

            def stage_then_change_launcher(parent, content, **options):
                staged = _stage(parent, content, **options)
                if parent.parent == config.parent and parent.name.startswith(".sbtd-retirement-stage-"):
                    self.assertEqual(launcher.read_bytes(), b"# Original fixture launcher\n")
                    launcher.write_bytes(b"# Changed after successful Skill restore\n")
                return staged

            with mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package):
                plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
                applied = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(applied["status"], "complete")
                recovery = sbtd_upgrade.plan_recovery(plan, applied)

                def execute_recovery(_runner, _argv, **_options):
                    return sbtd_upgrade._apply_recovery_local(
                        recovery, confirmed=recovery["recovery_id"], receipt=None, package_root=package,
                    )

                with (
                    mock.patch.object(sbtd_upgrade, "_run_isolated", execute_recovery),
                    mock.patch("sbtd_migration_files._stage", side_effect=stage_then_change_launcher),
                ):
                    failed = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            outcomes = {row["target"]: row for row in failed["payload"]["steps"]}
            self.assertEqual(outcomes[str(onboard)]["result"], "succeeded")
            self.assertEqual(outcomes[str(config)]["result"], "failed")
            self.assertFalse(config.exists())
            self.assertEqual(launcher.read_bytes(), b"# Changed after successful Skill restore\n")

    def test_recovery_refuses_old_partial_plan_after_launcher_skill_retry(self) -> None:
        from tests.test_sbtd_upgrade_inventory import build_package, skill_names, skill_md

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            package = build_package(base)
            onboard = base / "skills" / "sbtd-workflow-onboard"
            scope, vault, config, launcher, installed = _codex_retirement_fixture(
                base, remove_file=True, onboard=onboard,
            )
            launcher.parent.mkdir(parents=True)
            original_launcher = b"# Original fixture launcher\n"
            launcher.write_bytes(original_launcher)
            (onboard / "SKILL.md").write_text(skill_md(onboard.name, "old"), encoding="utf-8")
            scope["skills_roots"] = [str(onboard.parent)]
            scope["decisions"] = {
                str(onboard.parent / name): "replace" if name == onboard.name else "preserve"
                for name in skill_names(package)
            }
            self._select_empty_counterpart(scope, base)
            plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
            real_write = sbtd_upgrade._write_resource

            def halt_before_launcher(resource, *args):
                if resource["target"] == str(onboard):
                    raise ContractError("write-failed", "fixture stopped before launcher replacement")
                return real_write(resource, *args)

            with mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package):
                with mock.patch.object(sbtd_upgrade, "_write_resource", side_effect=halt_before_launcher):
                    partial = sbtd_upgrade._apply_upgrade_local(
                        plan, confirmed=plan["plan_id"], receipt=None, package_root=package,
                    )
                self.assertEqual(partial["status"], "partial")
                failed = next(row for row in partial["payload"]["resources"] if row["target"] == str(onboard))
                self.assertEqual((failed["result"], failed["mutated"]), ("failed", False))
                self.assertFalse(config.exists())
                self.assertEqual(launcher.read_bytes(), original_launcher)
                old = sbtd_upgrade.plan_recovery(plan, partial)
                self.assertEqual(old["payload"]["status"], "planned")
                self.assertEqual([step["target"] for step in old["payload"]["steps"]], [str(config)])

                retried = sbtd_upgrade._apply_upgrade_local(
                    plan, confirmed=plan["plan_id"], receipt=partial, package_root=package,
                )
                self.assertEqual(retried["status"], "complete")
                before = snapshot(vault)
                with self.assertRaises(ContractError) as stale:
                    sbtd_upgrade.apply_recovery(old, confirmed=old["recovery_id"])
                self.assertEqual(stale.exception.code, "plan-stale")
                self.assertEqual(snapshot(vault), before)
                self.assertFalse(config.exists())
                self.assertFalse(launcher.exists())

                current = sbtd_upgrade.plan_recovery(plan, partial)
                self.assertEqual(
                    {step["target"] for step in current["payload"]["steps"]}, {str(onboard), str(config)},
                )
                restored = sbtd_upgrade._apply_recovery_local(
                    current, confirmed=current["recovery_id"], receipt=None, package_root=None,
                )
                self.assertEqual(restored["status"], "complete")
                self.assertEqual(launcher.read_bytes(), original_launcher)
                self.assertEqual(config.read_bytes(), installed)

    def test_partial_apply_retries_only_with_bound_removed_file_outcome(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, _, installed = _codex_retirement_fixture(base, remove_file=True)
            agents, retained_rules, original_agents = _project_fence_fixture(scope, vault, base)
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(plan["payload"]["status"], "planned")
            write = sbtd_upgrade._write_resource

            def halt_before_sibling(resource, *args):
                if resource["target"] == str(agents):
                    raise ContractError("write-failed", "fixture stopped before the second retirement")
                return write(resource, *args)

            with mock.patch.object(sbtd_upgrade, "_write_resource", side_effect=halt_before_sibling):
                partial = sbtd_upgrade._apply_upgrade_local(
                    plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                )
            self.assertEqual(partial["status"], "partial")
            self.assertFalse(config.exists())
            self.assertEqual(agents.read_bytes(), original_agents)
            rows = {row["target"]: row for row in partial["payload"]["resources"]}
            removed = rows[str(config)]
            self.assertEqual(removed["result"], "succeeded")
            self.assertEqual(Path(removed["backup_ref"]["path"]).read_bytes(), installed)
            checkpoints = (
                json.loads(path.read_text(encoding="utf-8"))
                for path in vault.glob("upgrade-receipt-*.json")
            )
            pending = next(
                document for document in checkpoints
                if all(row["result"] == "pending" for row in document["payload"]["resources"])
            )
            before_retry = snapshot(vault)
            for supplied, code in ((None, "receipt-required"), (pending, "receipt-stale")):
                with self.subTest(code=code), self.assertRaises(ContractError) as refused:
                    sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=supplied)
                self.assertEqual(refused.exception.code, code)
                self.assertFalse(config.exists())
                self.assertEqual(agents.read_bytes(), original_agents)
                self.assertEqual(snapshot(vault), before_retry)
            verify = sbtd_upgrade.verify_upgrade(plan, receipt=pending)
            self.assertEqual(verify["payload"]["receipt_id"], partial["receipt_id"])
            self.assertEqual(verify["status"], "drift")
            self.assertEqual(
                {row["target"]: row["result"] for row in verify["payload"]["resources"]},
                {str(config): "aligned", str(agents): "drift"},
            )
            recovery = sbtd_upgrade.plan_recovery(plan, pending)
            self.assertEqual(recovery["payload"]["status"], "planned")
            (step,) = recovery["payload"]["steps"]
            self.assertEqual((step["target"], step["status"]), (str(config), "actionable"))

            intent = next(
                path for path in (vault / "intents").glob("intent-*.json")
                if json.loads(path.read_text(encoding="utf-8"))["payload"]["resource_id"] == removed["id"]
            )
            held = intent.rename(intent.with_suffix(".held"))
            try:
                for phase in ("apply", "verify"):
                    with self.subTest(phase=phase), self.assertRaises(ContractError) as missing:
                        if phase == "apply":
                            sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=partial)
                        else:
                            sbtd_upgrade.verify_upgrade(plan, receipt=pending)
                    self.assertEqual(missing.exception.code, "intent-missing")
                    self.assertFalse(config.exists())
                    self.assertEqual(agents.read_bytes(), original_agents)
            finally:
                held.rename(intent)
            retry = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=partial)
            self.assertEqual(retry["status"], "complete")
            self.assertEqual([row["result"] for row in retry["payload"]["resources"]], ["skipped-complete", "succeeded"])
            self.assertFalse(config.exists())
            self.assertEqual(agents.read_bytes(), retained_rules)
            verification = sbtd_upgrade.verify_upgrade(plan)
            self.assertEqual(verification["status"], "aligned")
            self.assertEqual(verification["payload"]["receipt_id"], retry["receipt_id"])

    @unittest.skipUnless(os.name == "posix", "native POSIX retirement publication")
    def test_upgrade_resumes_witnessed_retirement_after_receipt_loss(self) -> None:
        import sbtd_migration_files as native

        for outcome in ("retry", "remove", "foreign", "disposal"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, _, installed = _codex_retirement_fixture(
                    retirement_fixture_root(directory), remove_file=outcome == "remove",
                )
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                release = native._release_removal_holder
                save = sbtd_upgrade._save_once
                retained = []

                def fail_disposal(holder, identity):
                    if (
                        outcome == "disposal" and holder.name.startswith(".sbtd-retirement-stage-")
                        and config.read_bytes() != installed
                    ):
                        retained.append(holder)
                        raise native.RetainedObjectError(holder)
                    return release(holder, identity)

                def lose_terminal_receipt(path, document, root):
                    if (
                        path.name.startswith("upgrade-receipt-")
                        and document["payload"]["resources"][0]["result"] != "pending"
                    ):
                        raise OSError("fixture lost the cumulative retirement receipt")
                    return save(path, document, root)

                with (
                    mock.patch.object(native, "_release_removal_holder", fail_disposal),
                    mock.patch.object(sbtd_upgrade, "_save_once", lose_terminal_receipt),
                    self.assertRaises(ContractError) as interrupted,
                ):
                    sbtd_upgrade._apply_upgrade_local(
                        plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                    )
                checkpoint = json.loads(Path(interrupted.exception.details["batch"]["checkpoint"]["path"]).read_bytes())
                self.assertEqual(checkpoint["payload"]["resources"][0]["result"], "pending")
                (commit_path,) = (vault / "intents").glob("commit-intent-*.json")
                proof = json.loads(commit_path.read_bytes())
                self.assertRegex(proof["identity"], r"^[0-9a-f]{64}$")
                retired = snapshot(config)
                backup = Path(checkpoint["payload"]["resources"][0]["backup_ref"]["path"])
                self.assertNotEqual(retired, snapshot(backup))
                identity = config.stat() if config.exists() else None

                if outcome == "foreign":
                    replacement = config.with_suffix(".replacement")
                    self.assertIsNotNone(identity)
                    replacement.write_bytes(config.read_bytes())
                    replacement.chmod(stat.S_IMODE(identity.st_mode))
                    replacement.replace(config)
                    with self.assertRaises(ContractError) as denied:
                        sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=checkpoint)
                    self.assertEqual(denied.exception.code, "state-conflict")
                    recovery = sbtd_upgrade.plan_recovery(plan, checkpoint)
                    self.assertEqual(recovery["payload"]["steps"][0]["reason"], "live-drift")
                    self.assertEqual(snapshot(config), retired)
                    continue

                recovery = sbtd_upgrade.plan_recovery(plan, checkpoint)
                self.assertEqual(recovery["payload"]["status"], "planned")
                if outcome == "disposal":
                    (holder,) = retained
                    self.assertEqual(proof["disposal_failure"]["code"], "foreign-content-conflict")
                    verified = sbtd_upgrade.verify_upgrade(plan, receipt=checkpoint)
                    self.assertEqual(verified["payload"]["resources"][0]["reason"], "foreign-content-conflict")
                    with self.assertRaises(ContractError) as denied:
                        sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=checkpoint)
                    self.assertEqual(denied.exception.code, "foreign-content-conflict")
                    self.assertTrue(holder.is_dir())
                    self.assertTrue(os.path.samestat(config.stat(), identity))
                    holder.rmdir()  # Explicit reconciliation by this test; retry does not remove held objects.
                retried = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=checkpoint)
                self.assertEqual(retried["status"], "complete")
                self.assertEqual(retried["payload"]["resources"][0]["result"], "reconciled")
                if identity is None:
                    self.assertFalse(config.exists())
                else:
                    self.assertTrue(os.path.samestat(config.stat(), identity))
                restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                self.assertEqual(restored["status"], "complete")
                self.assertEqual(config.read_bytes(), installed)

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_interrupted_posix_retirement_without_completion_stays_unproven(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(retirement_fixture_root(directory))
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            save = sbtd_upgrade._save_once
            save_document = sbtd_upgrade.save_document

            def refuse_pre_disposal(path, document, **kwargs):
                if path.name.startswith("pre-disposal-intent-"):
                    raise OSError("fixture pre-disposal witness storage unavailable")
                return save_document(path, document, **kwargs)

            def interrupt_after_write(path, document, root):
                if path.name.startswith("commit-intent-") or (
                    path.name.startswith("upgrade-receipt-") and document["status"] == "complete"
                ):
                    raise ContractError("write-failed", "fixture receipt publication stopped")
                return save(path, document, root)

            with (
                mock.patch.object(sbtd_upgrade, "_save_once", side_effect=interrupt_after_write),
                mock.patch.object(sbtd_upgrade, "save_document", side_effect=refuse_pre_disposal),
                self.assertRaises(ContractError) as interrupted,
            ):
                sbtd_upgrade._apply_upgrade_local(
                    plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                )
            self.assertEqual(interrupted.exception.code, "write-failed")
            (checkpoint,) = vault.glob("upgrade-receipt-*.json")
            pending = json.loads(checkpoint.read_text(encoding="utf-8"))
            self.assertEqual(pending["payload"]["resources"][0]["result"], "pending")
            (intent_path,) = (vault / "intents").glob("intent-*.json")
            self.assertFalse(sbtd_upgrade._upgrade_commit_path(intent_path).exists())
            self.assertFalse(sbtd_upgrade._upgrade_pre_disposal_path(intent_path).exists())
            intent = json.loads(intent_path.read_text(encoding="utf-8"))["payload"]
            self.assertEqual((intent["mode_before"], intent["mode_after"]), ("0600", "0600"))
            retired = config.read_bytes()
            self.assertNotEqual(retired, installed)

            config.chmod(0o644)
            with self.assertRaises(ContractError) as drifted:
                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=pending)
            self.assertEqual(drifted.exception.code, "state-conflict")
            self.assertEqual(config.read_bytes(), retired)
            with self.assertRaises(ContractError) as recovery_drift:
                sbtd_upgrade.plan_recovery(plan, pending)
            self.assertEqual(recovery_drift.exception.code, "plan-stale")
            self.assertEqual(config.stat().st_mode & 0o777, 0o644)

            config.chmod(0o600)
            with self.assertRaises(ContractError) as retry:
                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=pending)
            self.assertEqual(retry.exception.code, "state-conflict")
            verified = sbtd_upgrade.verify_upgrade(plan, receipt=pending)
            self.assertEqual(verified["status"], "blocked")
            self.assertEqual(verified["payload"]["resources"][0]["reason"], "retirement-unverified")
            with self.assertRaises(ContractError) as recovery:
                sbtd_upgrade.plan_recovery(plan, pending)
            self.assertEqual(recovery.exception.code, "plan-stale")
            self.assertEqual(config.read_bytes(), retired)
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)

    def test_verify_rejects_a_plan_omitting_a_disclosed_retirement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, _, installed = _codex_retirement_fixture(base)
            global_rules = base / "AGENTS.md"
            scope["agents_targets"] = [str(global_rules)]
            incomplete = sbtd_upgrade.plan_upgrade(scope, vault)
            payload = incomplete["payload"]
            self.assertTrue(payload["graftRetirement"]["candidates"])
            payload["resources"] = [row for row in payload["resources"] if row["kind"] == "agents"]
            incomplete["plan_id"] = sbtd_upgrade._digest(payload)
            for saved in (False, True):
                with self.subTest(saved=saved):
                    if saved:
                        sbtd_upgrade.save_plan(incomplete, vault / f"upgrade-plan-{incomplete['plan_id']}.json")
                    with (
                        mock.patch.object(hosts, "_spawn") as spawn,
                        self.assertRaises(ContractError) as stale,
                    ):
                        sbtd_upgrade.verify_upgrade(incomplete, probe=True)
                    self.assertEqual(stale.exception.code, "plan-stale")
                    spawn.assert_not_called()
                    self.assertFalse(global_rules.exists())
                    self.assertEqual(config.read_bytes(), installed)

    def test_verify_reports_reappeared_registration_and_independent_targets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, _, installed = _codex_retirement_fixture(base, remove_file=True)
            changed = base / "changed" / "AGENTS.md"
            unchanged = base / "unchanged" / "AGENTS.md"
            scope["agents_targets"] = [str(changed), str(unchanged)]
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            self.assertFalse(config.exists())
            reappeared = installed + b"\n# A user restored and edited this registration\n"
            config.write_bytes(reappeared)
            changed.write_bytes(b"# Independent user edit\n")
            before = snapshot(vault)

            for probe in (False, True):
                with (
                    self.subTest(probe=probe),
                    mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected spawn")),
                ):
                    verified = sbtd_upgrade.verify_upgrade(plan, receipt=receipt, probe=probe)
                    self.assertEqual(verified["status"], "blocked")
                    rows = {row["target"]: row for row in verified["payload"]["resources"]}
                    self.assertEqual(rows[str(config)]["reason"], "receipt-outcome-diverged")
                    self.assertEqual(rows[str(changed)]["result"], "drift")
                    self.assertEqual(rows[str(unchanged)]["result"], "aligned")
                    self.assertTrue(verified["payload"]["graftRetirement"]["stop"])
            self.assertEqual(config.read_bytes(), reappeared)
            self.assertEqual(changed.read_bytes(), b"# Independent user edit\n")
            self.assertEqual(snapshot(vault), before)

    def test_verify_unavailable_retirement_backup_keeps_independent_results(self) -> None:
        from contextlib import redirect_stdout

        import jsonschema
        from onboard import external_tree_sha256, main
        from tests.test_sbtd_probe_links import _Rig
        from tests.test_sbtd_upgrade_inventory import build_package, install_all, skill_md, skill_names

        schema = json.loads((SCRIPTS.parent / "upgrade.schema.json").read_bytes())

        def verify_cli(plan_path: Path, receipt_path: Path, *, probe: bool) -> tuple[int, dict]:
            argv = [str(SCRIPTS / "onboard.py"), "upgrade", "--phase", "verify",
                    "--plan", str(plan_path), "--receipt", str(receipt_path), "--json"]
            if probe:
                argv.extend(("--probe", "--yes"))
            output = io.StringIO()
            with mock.patch.object(sys, "argv", argv), redirect_stdout(output):
                code = main()
            return code, json.loads(output.getvalue())

        for fault in ("missing", "changed"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                base = retirement_fixture_root(directory)
                scope, vault, config, _, _ = _codex_retirement_fixture(base, remove_file=fault == "missing")
                package = build_package(base)
                skill = base / "skills" / "alpha-skill"
                install_all(package, skill.parent)
                project = base / "project"
                project.mkdir()
                scope["hosts"][0].update(project_roots=[str(project)], skills_roots=[str(skill.parent)],
                                         executable=str(base / "runtime" / "python"))
                rules = base / "global" / "AGENTS.md"
                scope.update(skills_roots=[str(skill.parent)], agents_targets=[str(rules)])
                with mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package):
                    plan = sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)
                    receipt = sbtd_upgrade._apply_upgrade_local(
                        plan, confirmed=plan["plan_id"], receipt=None, package_root=package,
                    )
                    self.assertEqual(receipt["status"], "complete")
                    plan_path = vault / f"upgrade-plan-{plan['plan_id']}.json"
                    receipt_path = vault / f"upgrade-receipt-{receipt['receipt_id']}.json"
                    names = sorted(skill_names(package))
                    rig = _Rig(self, names)
                    with (
                        mock.patch.object(hosts, "_spawn", side_effect=rig._spawn) as spawn,
                        mock.patch.object(hosts, "_HOST_TIMEOUT", 3),
                    ):
                        exit_code, accepted = verify_cli(plan_path, receipt_path, probe=True)
                    self.assertEqual((exit_code, accepted["status"]), (0, "aligned"), accepted)
                    jsonschema.validate(accepted, schema)
                    spawn.assert_called_once()
                    accepted_payload = accepted["payload"]
                    self.assertEqual(accepted_payload["receipt_id"], receipt["receipt_id"])
                    self.assertNotIn("probe_refusal", accepted_payload["hosts"])
                    (host,) = accepted_payload["hosts"]["hosts"]
                    self.assertEqual(host["host"]["checks"]["skills"], {"status": "verified", "skills": names})
                    rows = {row["target"]: row for row in accepted_payload["resources"]}
                    for target in (config, rules, skill):
                        self.assertEqual(rows[str(target)]["result"], "aligned")
                    retirement = next(row for row in receipt["payload"]["resources"] if row["target"] == str(config))
                    backup = Path(retirement["backup_ref"]["path"])
                    if fault == "missing":
                        backup.rename(backup.with_suffix(".held"))
                    else:
                        backup.write_bytes(b"# Changed fixture original\n")
                    code = "privacy-unproven" if os.name == "nt" and fault == "missing" else "preservation-failed"
                    before_retry = snapshot(base)
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade._apply_upgrade_local(
                            plan, confirmed=plan["plan_id"], receipt=receipt, package_root=package,
                        )
                    self.assertEqual(refused.exception.code, code)
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade.plan_recovery(plan, receipt)
                    self.assertEqual(refused.exception.code, code)
                    self.assertEqual(snapshot(base), before_retry)

                    rules.write_bytes(b"# Independent rule edit\n")
                    (skill / "SKILL.md").write_bytes(skill_md(skill.name, "Independent Skill edit").encode("utf-8"))
                    before = snapshot(base)
                    with mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected spawn")) as spawn:
                        for probe in (False, True):
                            with self.subTest(probe=probe):
                                exit_code, verified = verify_cli(plan_path, receipt_path, probe=probe)
                                self.assertEqual((exit_code, verified["status"]), (2, "blocked"))
                                jsonschema.validate(verified, schema)
                                payload = verified["payload"]
                                self.assertEqual(payload["receipt_id"], receipt["receipt_id"])
                                self.assertEqual(payload["probe"], probe)
                                if probe:
                                    self.assertEqual(payload["hosts"]["probe_refusal"], {
                                        "status": "blocked", "reason": "retirement-original-unverified",
                                    })
                                    (host,) = payload["hosts"]["hosts"]
                                    self.assertEqual(host["host"]["status"], "unverified")
                                else:
                                    self.assertNotIn("probe_refusal", payload["hosts"])
                                rows = {row["target"]: row for row in payload["resources"]}
                                self.assertEqual((rows[str(config)]["result"], rows[str(config)]["reason"]),
                                                 ("blocked", code))
                                self.assertEqual(rows[str(config)]["measured"], snapshot(config))
                                self.assertEqual((rows[str(rules)]["result"], rows[str(rules)]["measured"]),
                                                 ("drift", snapshot(rules)))
                                self.assertEqual((rows[str(skill)]["result"], rows[str(skill)]["measured"]),
                                                 ("drift", {"type": "directory", "checksum": external_tree_sha256(skill)}))
                        spawn.assert_not_called()
                    self.assertEqual(snapshot(base), before)

                    intent = sbtd_upgrade._upgrade_intent_path(vault, plan["plan_id"], retirement)
                    sbtd_upgrade._upgrade_commit_path(intent).unlink()
                    with mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected spawn")) as spawn:
                        exit_code, rejected = verify_cli(plan_path, receipt_path, probe=True)
                    self.assertEqual((exit_code, rejected["status"], rejected["reason"]),
                                     (2, "blocked", "receipt-mismatch"))
                    self.assertNotIn("verification_id", rejected)
                    spawn.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "POSIX file observation")
    def test_verify_binds_config_bytes_and_permissions_to_one_object(self) -> None:
        from sbtd_migration_files import _hash_stream

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, _, _ = _codex_retirement_fixture(base)
            rules = base / "global/AGENTS.md"
            scope["agents_targets"] = [str(rules)]
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["status"], "complete")
            before = config.stat()
            replacement = config.with_name("replacement")
            replacement.write_bytes(b"# Foreign bytes\n")
            replacement.chmod(stat.S_IMODE(before.st_mode))

            def swap_after_bytes(handle):
                checksum = _hash_stream(handle)
                if os.path.samestat(before, os.fstat(handle.fileno())):
                    replacement.replace(config)
                return checksum

            with mock.patch.object(sbtd_upgrade, "_hash_stream", side_effect=swap_after_bytes):
                observation = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
            self.assertEqual(observation["status"], "blocked")
            rows = {row["target"]: row for row in observation["payload"]["resources"]}
            self.assertEqual((rows[str(config)]["result"], rows[str(config)]["reason"]),
                             ("blocked", "state-conflict"))
            self.assertEqual(rows[str(rules)]["result"], "aligned")
            self.assertEqual(config.read_bytes(), b"# Foreign bytes\n")

    def test_upgrade_ipc_reports_only_a_private_retained_preflight_locator(self) -> None:
        from types import SimpleNamespace

        from sbtd_migration_files import RetainedObjectError
        from sbtd_upgrade_cli import run_upgrade

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, _, original = _codex_retirement_fixture(base)
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            plan_path = base / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            retained = base / "retained-private-object"
            retained.write_bytes(b"preserve me")
            run = subprocess.run

            def dispatch(command, **options):
                if "--internal-apply" not in command:
                    return run(command, **options)
                index = command.index("--internal-apply")
                staged = Path(command[index - 1]).parents[1]
                messages = []
                with (
                    mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=staged),
                    mock.patch.object(sbtd_upgrade, "_emit_internal", side_effect=messages.append),
                    mock.patch.object(sys, "stdin", io.StringIO(options["input"])),
                ):
                    code = sbtd_upgrade._internal_main(command[index:])
                (message,) = messages
                return subprocess.CompletedProcess(command, code, json.dumps(message), "")

            primitive = ("sbtd_migration_files.preflight_windows_permissions" if os.name == "nt"
                         else "sbtd_upgrade.preflight_posix_permissions")
            with (
                mock.patch.object(subprocess, "run", side_effect=dispatch),
                mock.patch(primitive, side_effect=RetainedObjectError(retained)),
                mock.patch("builtins.print") as emit,
            ):
                code = run_upgrade(SimpleNamespace(
                    phase="apply", probe=False, yes=True, json=True, plan=str(plan_path),
                    receipt=None, confirm_plan=plan["plan_id"],
                ))
            self.assertEqual(code, 2)
            emit.assert_called_once()
            surface = emit.call_args.args[0]
            self.assertNotIn(str(retained), surface)
            document = json.loads(surface)
            self.assertEqual(document["reason"], "foreign-content-conflict")
            evidence = vault / f"upgrade-preflight-{document['retained_evidence_id']}.json"
            self.assertIn(evidence.name, document["nextStep"])
            self.assertEqual(json.loads(evidence.read_bytes())["retained_refs"],
                             [{"path": str(retained), "state": snapshot(retained)}])
            self.assertEqual(config.read_bytes(), original)

    def test_verify_reports_config_directory_and_independent_targets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, _, _ = _codex_retirement_fixture(base)
            valid_config = base / "healthy" / "config.toml"
            valid_config.parent.mkdir()
            valid_config.write_bytes(b'model = "unrelated"\n')
            scope["hosts"].append({
                **scope["hosts"][0], "id": "healthy",
                "config_home": str(valid_config.parent), "config": str(valid_config),
            })
            project = base / "project"
            project.mkdir()
            for host in scope["hosts"]:
                host["project_roots"] = [str(project)]
            skill = base / "skills" / "sbtd-workflow-onboard"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            rules = base / "global" / "AGENTS.md"
            scope.update(skills_roots=[str(skill.parent)], agents_targets=[str(rules)],
                         decisions={str(skill): "replace"})
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            config.unlink()
            config.mkdir()
            marker = config / "private-marker"
            marker.write_bytes(b"leave directory contents alone\n")

            for saved in (False, True):
                if saved:
                    sbtd_upgrade.save_plan(plan, vault / f"upgrade-plan-{plan['plan_id']}.json")
                for probe in (False, True):
                    with (
                        self.subTest(saved=saved, probe=probe),
                        mock.patch.object(hosts, "_which", return_value=None),
                        mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected spawn")) as spawn,
                    ):
                        measured = sbtd_upgrade.verify_upgrade(plan, probe=probe)
                        spawn.assert_not_called()
                        self.assertEqual(measured["status"], "blocked")
                        payload = measured["payload"]
                        reports = {row["id"]: row for row in payload["hosts"]["hosts"]}
                        self.assertEqual(reports["codex"]["disk"]["status"], "blocked")
                        self.assertEqual(reports["codex"]["legacy"]["status"], "unknown")
                        self.assertEqual(reports["healthy"]["disk"]["status"], "not-applicable")
                        if probe:
                            self.assertEqual(reports["healthy"]["host"]["checks"]["host_load"]["reason"],
                                             "host-cli-not-found")
                        self.assertEqual([row["path"] for row in payload["graftRetirement"]["blocked"]], [str(config)])
                        rows = {row["target"]: row["result"] for row in payload["resources"]}
                        self.assertEqual((rows[str(config)], rows[str(skill)], rows[str(rules)]),
                                         ("blocked", "drift", "missing"))
                        self.assertEqual(marker.read_bytes(), b"leave directory contents alone\n")

    def test_verify_isolates_unreadable_registration_and_vanished_alias(self) -> None:
        from sbtd_retirement import _read_bytes

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, good_config, _, _ = _codex_retirement_fixture(base / "healthy")
            bad_config = base / "unreadable/config.toml"
            bad_config.parent.mkdir()
            bad_config.write_bytes(b'model = "unreadable"\n')
            scope["hosts"].append({
                **scope["hosts"][0], "id": "unreadable", "config": str(bad_config), "config_home": str(bad_config.parent),
            })
            alias_config = base / "alias/config.toml"
            alias_config.parent.mkdir()
            alias_config.write_bytes(b'model = "alias"\n')
            alias = alias_config.with_name("CONFIG.TOML")
            if alias.is_file() and alias.samefile(alias_config):
                scope["hosts"].append({
                    **scope["hosts"][0], "id": "alias", "config": str(alias), "config_home": str(alias.parent),
                })
            else:
                alias = None
            skill = base / "skills/sbtd-workflow-onboard"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            rules = base / "global/AGENTS.md"
            scope.update(skills_roots=[str(skill.parent)], agents_targets=[str(rules)],
                         decisions={str(skill): "replace"})
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            if alias:
                alias_config.unlink()

            def unreadable(path, *args, **kwargs):
                if Path(path) == bad_config:
                    raise ContractError("read-failed", "fixture unreadable registration")
                return _read_bytes(path, *args, **kwargs)

            for saved in (False, True):
                if saved:
                    sbtd_upgrade.save_plan(plan, vault / f"upgrade-plan-{plan['plan_id']}.json")
                for probe in (False, True):
                    with (
                        self.subTest(saved=saved, probe=probe),
                        mock.patch("sbtd_retirement._read_bytes", side_effect=unreadable),
                        mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected spawn")),
                    ):
                        result = sbtd_upgrade.verify_upgrade(plan, probe=probe)
                        self.assertEqual(result["status"], "blocked")
                        payload = result["payload"]
                        by_host = {row["id"]: row for row in payload["hosts"]["hosts"]}
                        self.assertEqual(by_host["unreadable"]["disk"]["status"], "blocked")
                        self.assertEqual(by_host["codex"]["disk"]["status"], "not-applicable")
                        if alias:
                            self.assertEqual(by_host["alias"]["disk"]["status"], "blocked")
                            self.assertFalse(alias_config.exists())
                        report = payload["graftRetirement"]
                        self.assertEqual([row["path"] for row in report["candidates"]], [str(good_config)])
                        rows = {row["target"]: row for row in payload["resources"]}
                        self.assertEqual(rows[str(skill)]["result"], "drift")
                        self.assertEqual(rows[str(rules)]["result"], "missing")
            self.assertEqual(bad_config.read_bytes(), b'model = "unreadable"\n')

    def test_verify_nonactive_omp_profile_and_isolate_malformed_domain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / "home"
            scope, vault, codex, _, installed = _codex_retirement_fixture(home)
            project = base / "project"
            project.mkdir()
            scope["hosts"][0]["project_roots"] = [str(project)]
            config_home = home / "nested/omp"
            selected = config_home / "profiles/work/agent/mcp.json"
            malformed = config_home / "profiles/bad/agent/mcp.json"
            unselected = config_home / "profiles/ambient/agent/mcp.json"
            for name, config in (("work", selected), ("bad", malformed), ("ambient", unselected)):
                config.parent.mkdir(parents=True)
                if name != "ambient":
                    scope["hosts"].append({
                        **scope["hosts"][0], "id": name, "platform": "omp",
                        "config_home": str(config_home), "config": str(config),
                    })
            selected.with_name("config.yml").write_text("enabledProviders: [codex]\n", encoding="utf-8")
            invalid = b"invalid: [\n"
            unselected.with_name("config.yml").write_bytes(invalid)
            rules = base / "global/AGENTS.md"
            skill = base / "skills/sbtd-workflow-onboard"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_bytes(b"---\nname: sbtd-workflow-onboard\n---\nold\n")
            scope.update(agents_targets=[str(rules)], skills_roots=[str(skill.parent)],
                         decisions={str(skill): "replace"})
            with mock.patch.dict(os.environ, {
                "HOME": str(home), "USERPROFILE": str(home), "PI_CONFIG_DIR": "nested/omp",
                "OMP_PROFILE": "ambient",
                **{key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP") if key in os.environ},
            }, clear=True):
                codex.unlink()
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                malformed.with_name("config.yml").write_bytes(invalid)
                with (
                    mock.patch.object(hosts, "_which", return_value=None),
                    mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected spawn")),
                ):
                    result = sbtd_upgrade.verify_upgrade(plan, probe=True)
                    self.assertEqual(result["status"], "blocked")
                    report = result["payload"]
                    entries = {host["id"]: host for host in report["hosts"]["hosts"]}
                    self.assertEqual(entries["bad"]["disk"]["status"], "blocked")
                    for host_id in ("codex", "work"):
                        check = entries[host_id]["host"]["checks"]["host_load"]
                        self.assertEqual(check["reason"], "host-cli-not-found")
                    rows = {row["target"]: row for row in report["resources"]}
                    self.assertEqual(rows[str(rules)]["result"], "missing")
                    self.assertEqual(rows[str(skill)]["result"], "drift")
                    codex.write_bytes(installed)
                    observed = sbtd_upgrade.verify_upgrade(plan, probe=True)
                report = observed["payload"]
                entries = {host["id"]: host for host in report["hosts"]["hosts"]}
                self.assertEqual(entries["work"]["host"]["checks"]["host_load"]["reason"], "unsafe-registered-server")
                retirement = report["graftRetirement"]
                self.assertIn(str(codex), {row["path"] for row in retirement["candidates"] + retirement["preserved"]})
                rows = {row["target"]: row for row in report["resources"]}
                self.assertEqual(rows[str(rules)]["result"], "missing")
                self.assertEqual(rows[str(skill)]["result"], "drift")
                self.assertFalse(rules.exists())
                self.assertEqual(codex.read_bytes(), installed)
                self.assertEqual(unselected.with_name("config.yml").read_bytes(), invalid)

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_verify_uses_explicit_omp_profile_before_ambient_agent_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / "home"
            scope, vault, codex, _, _ = _codex_retirement_fixture(home)
            codex.unlink()
            config_home = home / "nested/omp"
            selected = config_home / "profiles/work/agent/mcp.json"
            selected.parent.mkdir(parents=True)
            selected.with_name("config.yml").write_text("enabledProviders: [codex]\n", encoding="utf-8")
            project = base / "project"
            project.mkdir()
            scope["hosts"].append({
                **scope["hosts"][0], "id": "work", "platform": "omp", "config": str(selected),
                "config_home": str(config_home), "project_roots": [str(project)],
            })
            ambient = base / "ambient-agent"
            ambient.symlink_to(ambient, target_is_directory=True)
            environment = {"HOME": str(home), "USERPROFILE": str(home), "PI_CONFIG_DIR": "nested/omp"}
            with mock.patch.dict(os.environ, environment, clear=True):
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                with (
                    mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(ambient)}),
                    mock.patch.object(hosts, "_which", return_value=None),
                    mock.patch.object(hosts, "_spawn", side_effect=AssertionError("unexpected spawn")),
                ):
                    result = sbtd_upgrade.verify_upgrade(plan, probe=True)
            by_host = {row["id"]: row for row in result["payload"]["hosts"]["hosts"]}
            self.assertEqual(by_host["work"]["host"]["checks"]["host_load"]["reason"], "host-cli-not-found")
            self.assertEqual(by_host["codex"]["disk"]["status"], "not-applicable")
            self.assertFalse(result["payload"]["graftRetirement"]["stop"])
            self.assertEqual(ambient.readlink(), ambient)

    @unittest.skipUnless(os.name == "posix", "POSIX sealed file ownership")
    def test_posix_retirement_refuses_a_mode_only_plan_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(retirement_fixture_root(directory))
            previous = sbtd_upgrade.plan_upgrade(scope, vault)
            payload = previous["payload"]
            (resource,) = payload["resources"]
            resource["details"].pop("posix_owner")
            for item in resource["details"]["items"] + payload["graftRetirement"]["candidates"]:
                item.pop("posix_owner")
            previous["plan_id"] = sbtd_upgrade._digest(payload)
            before = snapshot(vault)
            self.assertEqual(sbtd_upgrade.verify_upgrade(previous)["status"], "blocked")
            with self.assertRaises(ContractError) as refused:
                sbtd_upgrade.apply_upgrade(previous, confirmed=previous["plan_id"])
            self.assertEqual(refused.exception.code, "posix-ownership-unrecorded")
            self.assertEqual(config.read_bytes(), installed)
            self.assertEqual(snapshot(vault), before)

    @unittest.skipUnless(os.name == "posix", "POSIX supplementary group ownership")
    def test_posix_retirement_and_recovery_preserve_a_nondefault_group(self) -> None:
        for remove_file in (False, True):
            with self.subTest(remove_file=remove_file), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, _, installed = _codex_retirement_fixture(
                    retirement_fixture_root(directory), remove_file=remove_file,
                )
                default = config.lstat()
                gid = next((gid for gid in os.getgroups() if gid != default.st_gid), None)
                if gid is None:
                    self.skipTest("requires a supplementary group different from the staging default")
                try:
                    os.chown(config, -1, gid)
                except PermissionError:
                    self.skipTest("filesystem does not allow unprivileged chgrp to a supplementary group")
                config.chmod(0o640)
                owner = [default.st_uid, gid]

                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                (resource,) = plan["payload"]["resources"]
                self.assertEqual(resource["details"]["posix_owner"], owner)
                receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(receipt["status"], "complete")
                (row,) = receipt["payload"]["resources"]
                self.assertEqual(row["posix_owner"], owner)
                self.assertEqual(row["posix_owner_after"], None if remove_file else owner)
                if remove_file:
                    self.assertFalse(config.exists())
                else:
                    observed = config.lstat()
                    self.assertEqual((observed.st_uid, observed.st_gid, stat.S_IMODE(observed.st_mode)),
                                     (*owner, 0o640))
                recovery = sbtd_upgrade.plan_recovery(plan, receipt)
                restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                self.assertEqual(restored["status"], "complete")
                observed = config.lstat()
                self.assertEqual((observed.st_uid, observed.st_gid, stat.S_IMODE(observed.st_mode)),
                                 (*owner, 0o640))
                self.assertEqual(config.read_bytes(), installed)

    def test_scoped_real_retirement_lifecycle_preserves_foreign_bytes(self) -> None:
        import jsonschema

        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            scope, vault, config, launcher, installed = _codex_retirement_fixture(base)
            mode = format(stat.S_IMODE(config.stat().st_mode), "04o")

            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(plan["payload"]["status"], "planned")
            (retirement,) = plan["payload"]["resources"]
            self.assertEqual(retirement["kind"], "retirement")
            self.assertEqual(retirement["details"]["action"], "edit")
            self.assertEqual(retirement["details"]["items"][0]["historical_mode"], "unknown")

            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["payload"]["status"], "complete")
            row = receipt["payload"]["resources"][0]
            self.assertEqual(row["result"], "succeeded")
            self.assertEqual((row["mode_before"], row["mode_after"]), (mode, mode))
            self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), installed)
            retired = config.read_bytes()
            self.assertNotIn(b"sbtd-graft", retired)
            self.assertNotIn(str(launcher).encode(), retired)
            self.assertIn(b'model = "keep-me"', retired)
            self.assertIn(b'command = "unrelated"', retired)

            verification = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
            self.assertEqual(verification["status"], "aligned")
            if os.name == "posix":
                config.chmod(0o644)
                drifted = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
                self.assertEqual(drifted["status"], "drift")
                self.assertEqual(drifted["payload"]["resources"][0]["reason"], "mode-drift")
                self.assertEqual(config.read_bytes(), retired)
                config.chmod(int(mode, 8))
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(recovery["payload"]["status"], "planned")
            restored = sbtd_upgrade.apply_recovery(
                recovery, confirmed=recovery["recovery_id"]
            )
            self.assertEqual(restored["payload"]["status"], "complete")
            self.assertEqual(config.read_bytes(), installed)
            self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), installed)
            self.assertEqual(format(stat.S_IMODE(config.stat().st_mode), "04o"), mode)
            restored_file = config.stat()
            retry = sbtd_upgrade.apply_recovery(
                recovery, confirmed=recovery["recovery_id"], receipt=restored,
            )
            self.assertEqual(retry["payload"]["steps"][0]["result"], "skipped-complete")
            self.assertTrue(os.path.samestat(config.stat(), restored_file))
            self.assertEqual(config.read_bytes(), installed)

            schema = json.loads(
                (SCRIPTS.parent / "upgrade.schema.json").read_text(encoding="utf-8")
            )
            for document in (plan, receipt, verification, recovery, restored):
                jsonschema.validate(document, schema)

    def test_scoped_remove_recovery_refuses_foreign_recreation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(
                retirement_fixture_root(directory), remove_file=True,
            )
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            (resource,) = plan["payload"]["resources"]
            self.assertEqual(resource["details"]["action"], "remove-file")
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(receipt["payload"]["status"], "complete")
            self.assertFalse(config.exists())
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(recovery["payload"]["status"], "planned")
            (step,) = recovery["payload"]["steps"]
            self.assertEqual(step["expected_current"], {"type": "absent", "checksum": None})

            foreign = b'model = "foreign"\n'
            config.write_bytes(foreign)
            blocked = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(blocked["payload"]["status"], "blocked")
            self.assertEqual(blocked["payload"]["steps"][0]["reason"], "live-drift")
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(caught.exception.code, "plan-stale")
            self.assertEqual(config.read_bytes(), foreign)

            config.unlink()
            restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(restored["payload"]["status"], "complete")
            self.assertEqual(config.read_bytes(), installed)
            self.assertEqual(Path(step["backup_ref"]["path"]).read_bytes(), installed)
            retry = sbtd_upgrade.apply_recovery(
                recovery, confirmed=recovery["recovery_id"], receipt=restored,
            )
            self.assertEqual(retry["payload"]["steps"][0]["result"], "skipped-complete")
            self.assertEqual(config.read_bytes(), installed)
            if os.name == "posix":
                config.chmod(stat.S_IMODE(config.stat().st_mode) ^ stat.S_IXUSR)
                with self.assertRaises(ContractError) as drifted:
                    sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"], receipt=retry)
                self.assertEqual(drifted.exception.code, "plan-stale")
                self.assertEqual(config.read_bytes(), installed)

    def _partial_retirement(self, base: Path):
        scope, vault, completed, _, original = _codex_retirement_fixture(base / "completed")
        unfinished_scope, _, unfinished, launcher, untouched = _codex_retirement_fixture(
            base / "unfinished", remove_file=True, vault=vault, host_id="unfinished",
        )
        new_scope, _, new_target, _, new_bytes = _codex_retirement_fixture(
            base / "new", remove_file=True, vault=vault, host_id="new",
        )
        new_target.unlink()
        for other in (unfinished_scope, new_scope):
            scope["hosts"].extend(other["hosts"])
            scope["retirement_evidence"].extend(other["retirement_evidence"])
        plan = sbtd_upgrade.plan_upgrade(scope, vault)
        self.assertEqual(plan["payload"]["status"], "planned")
        self.assertEqual(
            [row["path"] for row in plan["payload"]["graftRetirement"]["candidates"]],
            [str(completed), str(unfinished)],
        )
        real_write = sbtd_upgrade._write_resource

        def fail_unfinished(sealed, *args):
            if sealed["target"] == str(unfinished):
                raise ContractError("write-failed", "fixture stopped before the second retirement")
            return real_write(sealed, *args)

        with mock.patch.object(sbtd_upgrade, "_write_resource", side_effect=fail_unfinished):
            receipt = sbtd_upgrade._apply_upgrade_local(
                plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
            )
        self.assertEqual(receipt["status"], "partial")
        self.assertEqual([row["result"] for row in receipt["payload"]["resources"]], ["succeeded", "failed"])
        self.assertEqual(unfinished.read_bytes(), untouched)
        return plan, receipt, (completed, original), (unfinished, launcher, untouched), (new_target, new_bytes)

    def test_partial_recovery_restores_only_completed_retirement_and_rechecks_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plan, receipt, (completed, original), (unfinished, _, untouched), _ = self._partial_retirement(
                retirement_fixture_root(directory),
            )
            retired = completed.read_bytes()
            self.assertNotIn(b"sbtd-graft", retired)
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(recovery["payload"]["status"], "planned")
            (step,) = recovery["payload"]["steps"]
            self.assertEqual((step["target"], step["status"]), (str(completed), "actionable"))

            foreign = b'model = "foreign"\n'
            completed.write_bytes(foreign)
            blocked = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(blocked["payload"]["status"], "blocked")
            self.assertEqual(blocked["payload"]["steps"][0]["reason"], "live-drift")
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(caught.exception.code, "plan-stale")
            self.assertEqual(completed.read_bytes(), foreign)
            self.assertEqual(unfinished.read_bytes(), untouched)

            completed.write_bytes(retired)
            restored = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(restored["status"], "complete")
            self.assertEqual(completed.read_bytes(), original)
            self.assertEqual(unfinished.read_bytes(), untouched)

    def test_partial_recovery_rejects_changed_and_new_retirement_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plan, receipt, (completed, _), (unfinished, launcher, untouched), (new_target, new_bytes) = (
                self._partial_retirement(retirement_fixture_root(directory))
            )
            payload = plan["payload"]
            scope, vault = payload["scope"], payload["backup_root"]
            evidence = Path(scope["retirement_evidence"][1]["path"])
            original_evidence = evidence.read_bytes()
            alternate = launcher.parents[1].with_name("different-onboard") / "scripts" / launcher.name
            changed = untouched.replace(json.dumps(str(launcher)).encode(), json.dumps(str(alternate)).encode())
            self.assertNotEqual(changed, untouched)
            unfinished.write_bytes(changed)
            proof = json.loads(original_evidence)
            proof["operationResults"][0]["after"] = snapshot(unfinished)
            evidence.write_text(json.dumps(proof), encoding="utf-8")
            fresh = hosts.plan_retirement(scope, vault, evidence=scope["retirement_evidence"])
            (candidate,) = fresh["disclosure"]["candidates"]
            self.assertEqual(candidate["id"], payload["graftRetirement"]["candidates"][1]["id"])
            self.assertEqual(candidate["launcher"]["path"], str(alternate))
            with self.assertRaises(ContractError) as drifted:
                sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(drifted.exception.code, "plan-stale")
            self.assertEqual(unfinished.read_bytes(), changed)

            unfinished.write_bytes(untouched)
            evidence.write_bytes(original_evidence)
            new_target.write_bytes(new_bytes)
            with self.assertRaises(ContractError) as added:
                sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(added.exception.code, "plan-stale")
            self.assertEqual(new_target.read_bytes(), new_bytes)
            self.assertNotIn(b"sbtd-graft", completed.read_bytes())

            new_target.unlink()
            unfinished.unlink()
            with self.assertRaises(ContractError) as missing:
                sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(missing.exception.code, "plan-stale")
            self.assertFalse(unfinished.exists())

    def test_missing_disclosure_does_not_authorize_retirement(self) -> None:
        import jsonschema

        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, original = _codex_retirement_fixture(retirement_fixture_root(directory))
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertTrue(plan["payload"].pop("graftRetirement")["candidates"])
            plan["plan_id"] = sbtd_upgrade._digest(plan["payload"])
            schema = json.loads((SCRIPTS.parent / "upgrade.schema.json").read_text(encoding="utf-8"))
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(plan, schema)
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(caught.exception.code, "invalid-document")
            self.assertEqual(config.read_bytes(), original)
            self.assertFalse(list(vault.glob("upgrade-*.json")))

    @unittest.skipUnless(os.name == "nt", "native Windows retirement permissions")
    def test_windows_upgrade_preview_refuses_content_readable_retirement_without_plan(self) -> None:
        from tests.test_sbtd_retirement import native_file_acl

        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(retirement_fixture_root(directory))
            acl = native_file_acl(config, world_rights="ReadData")
            before = snapshot(vault)
            with self.assertRaises(ContractError) as refused:
                sbtd_upgrade.plan_upgrade(scope, vault)
            self.assertEqual(refused.exception.code, "windows-staging-privacy-unproven")
            self.assertEqual(snapshot(vault), before)
            self.assertEqual(config.read_bytes(), installed)
            self.assertEqual(native_file_acl(config), acl)

    @unittest.skipUnless(os.name == "nt", "native Windows upgrade retirement originals")
    def test_windows_upgrade_rechecks_original_and_sidecar_at_native_cutovers(self) -> None:
        import msvcrt

        import sbtd_migration_files as files
        import sbtd_retirement_permissions as native
        from tests.test_sbtd_retirement import native_file_acl

        for cutoff in ("edit", "remove", "dispose"):
            for artifact in ("original", "sidecar"):
                with self.subTest(cutoff=cutoff, artifact=artifact), tempfile.TemporaryDirectory() as directory:
                    scope, vault, config, _, installed = _codex_retirement_fixture(
                        retirement_fixture_root(directory), remove_file=cutoff == "remove",
                    )
                    acl = native_file_acl(config, world_rights="ReadAttributes")
                    identity = native.file_identity(config)
                    plan = sbtd_upgrade.plan_upgrade(scope, vault)
                    (resource,) = plan["payload"]["resources"]
                    backup = sbtd_upgrade._upgrade_original_path(vault, plan["plan_id"], resource["id"])
                    selected = backup if artifact == "original" else backup.with_suffix(".windows-acl")
                    displaced = selected.with_name(f"{selected.name}.fixture-held")
                    checksum = files._windows_handle_checksum
                    mutate = sbtd_upgrade.remove_reference if cutoff == "remove" else sbtd_upgrade.write_file

                    def change_after_read(fd):
                        result = checksum(fd)
                        if displaced.exists():
                            return result
                        if cutoff == "dispose":
                            at_cutover = config.is_file() and any(
                                config.parent.glob(".sbtd-retirement-stage-*/original")
                            )
                        else:
                            at_cutover = native._file_identity(msvcrt.get_osfhandle(fd)) == identity
                        if at_cutover:
                            selected.rename(displaced)
                        return result

                    def with_fixture_drift(*args, **options):
                        with mock.patch.object(files, "_windows_handle_checksum", side_effect=change_after_read):
                            return mutate(*args, **options)

                    with mock.patch.object(sbtd_upgrade, mutate.__name__, with_fixture_drift):
                        refused = sbtd_upgrade._apply_upgrade_local(
                            plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                        )
                    self.assertTrue(displaced.is_file(), "the native reader did not reach the fixture fault")
                    self.assertEqual(refused["status"], "failed")
                    (row,) = refused["payload"]["resources"]
                    self.assertEqual(row["result"], "failed")
                    commits = list((vault / "intents").glob("commit-intent-*.json"))
                    if cutoff == "dispose":
                        self.assertIs(row["mutated"], True)
                        self.assertRegex(row["commit_identity"], r"^[0-9a-f]{64}$")
                        (witness,) = commits
                        proof = json.loads(witness.read_bytes())
                        self.assertEqual(proof["identity"], row["commit_identity"])
                        self.assertEqual(proof["disposal_failure"]["code"], "foreign-content-conflict")
                        (retained,) = refused["payload"]["failure"]["retained_refs"]
                        original = Path(retained["path"])
                        self.assertEqual(snapshot(config), resource["desired"])
                        self.assertEqual(native_file_acl(config), acl)
                    else:
                        self.assertIs(row["mutated"], False)
                        self.assertNotIn("commit_identity", row)
                        self.assertEqual(commits, [])
                        self.assertEqual(list(config.parent.glob(".sbtd-retirement-stage-*")), [])
                        original = config
                    self.assertEqual(original.read_bytes(), installed)
                    self.assertEqual(native.file_identity(original), identity)
                    self.assertEqual(native_file_acl(original), acl)

    @unittest.skipUnless(os.name == "nt", "native Windows publication witness")
    def test_windows_upgrade_recovers_verified_edit_when_original_disposal_fails(self) -> None:
        import sbtd_retirement_permissions as native

        with tempfile.TemporaryDirectory() as directory:
            scope, vault, config, _, installed = _codex_retirement_fixture(retirement_fixture_root(directory))
            _set_windows_fixture_acl(config)
            original_identity = native.file_identity(config)
            original_acl = native.capture(config)
            plan = sbtd_upgrade.plan_upgrade(scope, vault)
            remove = native._delete_handle
            failed_original = []

            def fail_original_disposal(handle, *, read_only):
                if native._file_identity(handle) == original_identity:
                    failed_original.append(True)
                    raise OSError("fixture could not dispose of the held original")
                return remove(handle, read_only=read_only)

            def execute_upgrade(_runner, _argv, **_options):
                return sbtd_upgrade._apply_upgrade_local(
                    plan, confirmed=plan["plan_id"], receipt=None, package_root=SCRIPTS.parent,
                )

            with (
                mock.patch.object(sbtd_upgrade, "_run_isolated", execute_upgrade),
                mock.patch.object(native, "_delete_handle", side_effect=fail_original_disposal),
            ):
                receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
            self.assertEqual(len(failed_original), 1)
            self.assertEqual(receipt["status"], "failed")
            self.assertEqual(receipt["payload"]["failure"]["code"], "foreign-content-conflict")
            (row,) = receipt["payload"]["resources"]
            self.assertTrue(row["mutated"])
            self.assertRegex(row["commit_identity"], r"^[0-9a-f]{64}$")
            self.assertNotIn(b"sbtd-graft", config.read_bytes())
            retained = [
                Path(ref["path"]) for ref in receipt["payload"]["failure"]["retained_refs"]
                if Path(ref["path"]).name == "original"
            ]
            self.assertEqual([path.read_bytes() for path in retained], [installed])
            verified = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
            self.assertEqual(verified["status"], "blocked")
            self.assertEqual(verified["payload"]["resources"][0]["reason"], "foreign-content-conflict")
            recovery = sbtd_upgrade.plan_recovery(plan, receipt)
            self.assertEqual(recovery["payload"]["status"], "planned")
            recovered = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(recovered["status"], "complete")
            self.assertEqual(config.read_bytes(), installed)
            self.assertEqual(native.capture(config), original_acl)
            self.assertEqual([path.read_bytes() for path in retained], [installed])

    @unittest.skipUnless(os.name == "nt", "native Windows retirement permissions")
    def test_windows_native_retirement_edit_and_remove_restore_permissions(self) -> None:
        import jsonschema
        from sbtd_retirement_permissions import capture, digest

        schema = json.loads((SCRIPTS.parent / "upgrade.schema.json").read_text(encoding="utf-8"))
        for action in ("edit", "remove-file"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory:
                scope, vault, config, _, installed = _codex_retirement_fixture(
                    retirement_fixture_root(directory), remove_file=action == "remove-file",
                )
                subprocess.run(["attrib.exe", "+H", str(config)], check=True, capture_output=True, timeout=10)
                default_acl = _windows_acl_fingerprint(config)
                _set_windows_fixture_acl(config)
                original_acl = _windows_acl_fingerprint(config)
                self.assertRegex(original_acl, r"^[0-9a-f]{64}$")
                self.assertNotEqual(original_acl, default_acl)
                if action == "remove-file":
                    config.chmod(stat.S_IREAD)
                mode = format(stat.S_IMODE(config.lstat().st_mode), "04o")
                attributes = config.lstat().st_file_attributes
                self.assertTrue(attributes & stat.FILE_ATTRIBUTE_HIDDEN)
                self.assertEqual(mode, "0444" if action == "remove-file" else "0666")
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                self.assertEqual(plan["payload"]["status"], "planned")
                (resource,) = plan["payload"]["resources"]
                self.assertEqual(resource["details"]["action"], action)
                sealed_acl = resource["details"]["windows_acl_digest"]
                self.assertRegex(sealed_acl, r"^[0-9a-f]{64}$")
                self.assertEqual(plan["payload"]["graftRetirement"]["candidates"][0]["windows_acl_digest"], sealed_acl)
                self.assertEqual(plan["payload"]["graftRetirement"]["candidates"][0]["mode"], mode)
                original_descriptor = capture(config)
                self.assertEqual(digest(original_descriptor), sealed_acl)

                _set_windows_fixture_acl(config, extra_metadata_access=True)
                changed_acl = _windows_acl_fingerprint(config)
                changed_descriptor = capture(config)
                self.assertNotEqual(changed_acl, original_acl)
                self.assertNotEqual(digest(changed_descriptor), sealed_acl)
                self.assertEqual(format(stat.S_IMODE(config.lstat().st_mode), "04o"), mode)
                with self.assertRaises(ContractError) as drifted:
                    sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(drifted.exception.code, "plan-stale")
                self.assertEqual(config.read_bytes(), installed)
                self.assertEqual(_windows_acl_fingerprint(config), changed_acl)
                _set_windows_fixture_acl(config)
                self.assertEqual(_windows_acl_fingerprint(config), original_acl)
                self.assertEqual(digest(capture(config)), sealed_acl)
                self.assertEqual(format(stat.S_IMODE(config.lstat().st_mode), "04o"), mode)

                receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
                self.assertEqual(receipt["payload"]["status"], "complete")
                self.assertTrue(receipt["payload"]["executor"]["isolated"])
                (row,) = receipt["payload"]["resources"]
                self.assertEqual(row["result"], "succeeded")
                self.assertEqual(row["mode_before"], mode)
                self.assertEqual(row["windows_acl_digest"], sealed_acl)
                backup_path = Path(row["backup_ref"]["path"])
                self.assertEqual(backup_path.read_bytes(), installed)
                self.assertEqual(format(stat.S_IMODE(backup_path.lstat().st_mode), "04o"), mode)
                self.assertNotEqual(_windows_acl_fingerprint(backup_path), original_acl)
                sidecar = backup_path.with_suffix(".windows-acl")
                self.assertTrue(
                    sidecar.read_bytes() == original_descriptor,
                    "private ACL sidecar differs from the original native descriptor",
                )
                self.assertNotEqual(_windows_acl_fingerprint(sidecar), original_acl)
                (intent_path,) = (vault / "intents").glob("intent-*.json")
                intent = json.loads(intent_path.read_text(encoding="utf-8"))["payload"]
                self.assertEqual(intent["windows_acl_digest"], sealed_acl)
                self.assertEqual(intent["windows_acl_digest_after"], row["windows_acl_digest_after"])
                if action == "edit":
                    self.assertEqual(row["mode_after"], mode)
                    self.assertEqual(row["windows_acl_digest_after"], sealed_acl)
                    self.assertEqual(_windows_acl_fingerprint(config), original_acl)
                    self.assertEqual(config.lstat().st_file_attributes, attributes)
                    edited = config.read_bytes()
                    self.assertNotIn(b"sbtd-graft", edited)
                    _set_windows_fixture_acl(config, extra_metadata_access=True)
                    self.assertEqual(_windows_acl_fingerprint(config), changed_acl)
                    self.assertEqual(format(stat.S_IMODE(config.lstat().st_mode), "04o"), mode)
                    verify_drift = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
                    self.assertEqual(verify_drift["status"], "drift")
                    self.assertEqual(verify_drift["payload"]["resources"][0]["reason"], "windows-permissions-drift")
                    drifted = sbtd_upgrade.plan_recovery(plan, receipt)
                    self.assertEqual(drifted["payload"]["status"], "blocked")
                    self.assertEqual(drifted["payload"]["steps"][0]["reason"], "live-drift")
                    self.assertEqual(config.read_bytes(), edited)
                    _set_windows_fixture_acl(config)
                    self.assertEqual(_windows_acl_fingerprint(config), original_acl)
                    self.assertEqual(digest(capture(config)), sealed_acl)
                else:
                    self.assertIsNone(row["mode_after"])
                    self.assertIsNone(row["windows_acl_digest_after"])
                    self.assertFalse(config.exists())

                verification = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
                self.assertEqual(verification["status"], "aligned")
                moved = sidecar.rename(sidecar.with_suffix(".held"))
                try:
                    with self.assertRaises(ContractError):
                        sbtd_upgrade.plan_recovery(plan, receipt)
                finally:
                    moved.rename(sidecar)
                try:
                    sidecar.write_bytes(changed_descriptor)
                    with self.assertRaises(ContractError) as changed:
                        sbtd_upgrade.plan_recovery(plan, receipt)
                    self.assertEqual(changed.exception.code, "backup-conflict")
                    blocked = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
                    self.assertEqual(blocked["status"], "blocked")
                    self.assertEqual(blocked["payload"]["resources"][0]["reason"], "backup-conflict")
                finally:
                    sidecar.write_bytes(original_descriptor)

                recovery = sbtd_upgrade.plan_recovery(plan, receipt)
                self.assertEqual(recovery["payload"]["status"], "planned")
                recovered = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                self.assertEqual(recovered["payload"]["status"], "complete")
                self.assertTrue(recovered["payload"]["executor"]["isolated"])
                self.assertEqual(recovered["payload"]["steps"][0]["windows_acl_digest_after"], sealed_acl)
                self.assertEqual(recovered["payload"]["steps"][0]["mode_after"], mode)
                self.assertEqual(config.read_bytes(), installed)
                self.assertEqual(_windows_acl_fingerprint(config), original_acl)
                self.assertEqual(format(stat.S_IMODE(config.lstat().st_mode), "04o"), mode)
                self.assertEqual(config.lstat().st_file_attributes, attributes)
                for document in (plan, receipt, verification, recovery, recovered):
                    jsonschema.validate(document, schema)

    @unittest.skipUnless(sys.platform == "darwin", "Darwin tree permission proof")
    def test_unsealed_candidate_skipped_for_unproven_tree_permissions_is_not_aligned(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = retirement_fixture_root(directory)
            home = base / "home"
            home.mkdir()
            with mock.patch.dict(os.environ, {
                "HOME": str(home), "USERPROFILE": str(home), "CODEX_HOME": str(home / ".codex"),
                "CLAUDE_CONFIG_DIR": str(home / ".claude"), "PI_CONFIG_DIR": ".omp",
                "PI_CODING_AGENT_DIR": "", "PI_CONFIG_FILES": "", "OMP_PROFILE": "", "PI_PROFILE": "",
            }):
                scope, vault, config, _, installed = _codex_retirement_fixture(base)
                config.write_bytes(b'model = "keep"\n')
                config.chmod(0o600)
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                self.assertEqual(plan["payload"]["resources"], [])
                self.assertEqual(sbtd_upgrade.verify_upgrade(plan)["status"], "aligned")
                config.write_bytes(installed)
                config.chmod(0o600)
                added = subprocess.run(
                    ["/bin/chmod", "+a", "everyone allow readattr", str(config)],
                    capture_output=True, timeout=5,
                )
                self.assertEqual(added.returncode, 0, added.stderr)
                verified = sbtd_upgrade.verify_upgrade(plan)
                self.assertEqual(verified["status"], "blocked")
                report = verified["payload"]["graftRetirement"]
                self.assertEqual(report["stop_reason"], "tree-permissions-unproven")
                self.assertEqual(report["candidates"], [])
                blocked, = report["blocked"]
                self.assertEqual(blocked["path"], str(config))
                self.assertEqual(blocked["reason"], "tree-permissions-unproven")
                self.assertIs(blocked["write_authority"], False)
                self.assertEqual(config.read_bytes(), installed)
                removed = subprocess.run(
                    ["/bin/chmod", "-a", "everyone allow readattr", str(config)],
                    capture_output=True, timeout=5,
                )
                self.assertEqual(removed.returncode, 0, removed.stderr)
                provable = sbtd_upgrade.verify_upgrade(plan)
                self.assertEqual(provable["status"], "blocked")
                self.assertNotEqual(
                    provable["payload"]["graftRetirement"].get("stop_reason"),
                    "tree-permissions-unproven",
                )
                self.assertTrue(provable["payload"]["graftRetirement"]["candidates"])

