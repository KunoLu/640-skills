"""Engine scenarios for the Onboard upgrade alignment core.

Covers the engine side of U01-U09: read-only planning, guarded apply,
forgery/drift rejection, idempotent retry, interruption and failure
recovery, host semantic verification, recovery plans, and the staged
isolated self-upgrade executor. Inventory and host providers are fixture
doubles driven by ``upgrade_fixture.json`` inside a synthetic package; the
same fixture files are copied into the staged package so the isolated
subprocess executes the identical code path. All filesystem effects use
real temporary directories and the real migration primitives.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "sbtd-workflow-onboard" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sbtd_upgrade
from onboard_contracts import ContractError
from sbtd_migration_files import require_private_directory, snapshot

FIXTURE_INVENTORY = '''\
"""Fixture inventory provider driven by upgrade_fixture.json."""
from __future__ import annotations

import json
from pathlib import Path

from onboard_contracts import ContractError
from sbtd_migration_files import snapshot


def _root(package_root):
    if package_root is not None:
        return Path(package_root)
    return Path(__file__).resolve().parents[1]


def _spec(root):
    return json.loads((root / "upgrade_fixture.json").read_text(encoding="utf-8"))


def payload_directory_state(path):
    return snapshot(Path(path))


def payload_file_state(path):
    return snapshot(Path(path))

_PLATFORM_ALIASES = {"oh-my-pi": "omp"}


def normalize_host_platform(value):
    if not isinstance(value, str) or not value:
        raise ContractError("invalid-config", "host platform must be a non-empty string")
    return _PLATFORM_ALIASES.get(value, value)


def normalize_scope(scope):
    """Fixture canonicalization mirroring the inventory provider contract."""
    if not isinstance(scope, dict) or scope.get("schema_version") != 1:
        raise ContractError("invalid-config", "the upgrade scope must declare schema_version 1")
    normalized = json.loads(json.dumps(scope))
    for host in normalized.get("hosts", []):
        host["platform"] = normalize_host_platform(host.get("platform"))
    return normalized


def _state(path):
    probe = snapshot(Path(path))
    if probe["type"] == "directory":
        return payload_directory_state(Path(path))
    if probe["type"] == "file":
        return payload_file_state(Path(path))
    return probe


def _decision(classification, choice):
    if classification == "missing":
        return "preserve" if choice == "preserve" else "install"
    if classification == "current":
        return "keep"
    if classification == "identity-conflict":
        return "preserve" if choice == "preserve" else "blocked"
    if choice == "replace":
        return "replace"
    if choice == "preserve":
        return "preserve"
    return "blocked"


def build_inventory(scope, *, package_root=None, completed_targets=(), observed_hosts=None):
    root = _root(package_root)
    spec = _spec(root)
    decisions = scope.get("decisions", {})
    resources = []
    for entry in spec["resources"]:
        source = root / entry["source"]
        target = Path(entry["target"])
        desired = _state(source)
        before = _state(target)
        if bool(entry.get("conflict")):
            classification = "identity-conflict"
        elif before["type"] == "absent":
            classification = "missing"
        elif before == desired:
            classification = "current"
        elif bool(entry.get("known_old")):
            classification = "known-old"
        else:
            classification = "unknown-drift"
        decision = _decision(classification, decisions.get(str(target)))
        resources.append(
            {
                "id": entry["id"],
                "kind": entry.get("kind", "skill"),
                "target": str(target),
                "source": {"path": str(source), "state": desired},
                "before": before,
                "desired": desired,
                "classification": classification,
                "decision": decision,
                "details": entry.get("details", {}),
            }
        )
    baseline = {
        "schema_version": 1,
        "baseline_id": spec["baseline_id"],
        "catalog": {"sha256": spec.get("catalog_sha256", "0" * 64)},
        "stable": {"stable_set": "fixture"},
        "runtime": {"requirements_sha256": "0" * 64},
        "source": {"path": str(root), "state": payload_directory_state(root)},
    }
    return {"baseline": baseline, "resources": resources, "domains": spec.get("domains", [])}
'''

FIXTURE_HOSTS = '''\
"""Fixture hosts provider driven by upgrade_fixture.json."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from onboard_contracts import ContractError
from sbtd_migration_files import snapshot


def _root(package_root):
    if package_root is not None:
        return Path(package_root)
    return Path(__file__).resolve().parents[1]


def _spec(root):
    return json.loads((root / "upgrade_fixture.json").read_text(encoding="utf-8"))


def _content(root, entry):
    return (root / entry["content"]).read_bytes()


def _rendered(entry, content):
    return {"type": "file", "checksum": hashlib.sha256(content).hexdigest()}


def build_host_resources(scope, *, package_root=None, completed_targets=()):
    root = _root(package_root)
    spec = _spec(root)
    decisions = scope.get("decisions", {})
    resources = []
    for entry in spec.get("host_resources", []):
        target = Path(entry["target"])
        rendered = _rendered(entry, _content(root, entry))
        before = snapshot(target)
        if bool(entry.get("conflict")):
            classification = "identity-conflict"
        elif before == rendered:
            classification = "current"
        elif before["type"] == "absent":
            classification = "missing"
        else:
            classification = "unknown-drift"
        choice = decisions.get(str(target))
        if classification == "missing":
            decision = "preserve" if choice == "preserve" else "install"
        elif classification == "current":
            decision = "keep"
        elif classification == "identity-conflict":
            decision = "preserve" if choice == "preserve" else "blocked"
        elif choice == "replace":
            decision = "replace"
        elif choice == "preserve":
            decision = "preserve"
        else:
            decision = "blocked"
        desired = rendered if decision in ("install", "replace", "keep") else None
        if entry["kind"] == "shell":
            bin_dir = next(
                (profile["bin"] for profile in scope.get("shell_profiles", []) if profile["path"] == str(target)),
                str(target.parent / "bin"),
            )
            descriptor = {
                "profile": {
                    "path": str(target),
                    "shell": entry.get("shell", "bash"),
                    "bin": bin_dir,
                }
            }
        else:
            descriptor = {
                "host": {
                    "id": entry.get("host", "fixture-host"),
                    "platform": "darwin",
                    "config_home": str(target.parent),
                    "config": target.name,
                }
            }
        resources.append(
            {
                "id": entry["id"],
                "kind": entry["kind"],
                "target": str(target),
                "source": bin_dir if entry["kind"] == "shell" else str(root / "scripts"),
                "before": before,
                "desired": desired,
                "classification": classification,
                "decision": decision,
                "details": {
                    "package_root": str(root),
                    "managed_digest": rendered["checksum"],
                    **({
                        "command_identity": {
                            "path": str(Path(bin_dir) / "graft"),
                            "resolved": None,
                            "link": None,
                            "state": snapshot(Path(bin_dir) / "graft"),
                        },
                    } if entry["kind"] == "shell" else {}),
                },
                **descriptor,
            }
        )
    return resources


def _canonical_host_scope(scope):
    # This fixture does not expose physical host config aliases.
    return scope


def _read_only_scope_hosts(scope, completed_targets, faults):
    return scope.get("hosts", [])


def plan_retirement(
    scope, *, vault=None, evidence=None, retiring_launchers=(), replacement_roots=(), completed_originals=None,
    directory_faults=None, domain_faults=None, observed_hosts=None,
):
    return {
        "config_paths": [],
        "disclosure": {
            "schema": "sbtd-retirement/1",
            "purpose": "upgrade",
            "stop": False,
            "stop_reason": None,
            "global_effects": [],
            "proof_gap": None,
            "disclosure": "fixture",
            "candidates": [],
            "blocked": [],
            "preserved": [],
            "manual": [],
        },
        "resources": [],
    }



def render_resource(resource, *, package_root=None):
    root = _root(package_root)
    if package_root is not None and str(root) != resource["details"]["package_root"]:
        raise ContractError("invalid-argument", "package_root mismatch")
    spec = _spec(root)
    for entry in spec.get("host_resources", []):
        if entry["id"] == resource["id"]:
            if snapshot(Path(entry["target"])) != resource["before"]:
                raise ContractError("state-conflict", "host target changed")
            return _content(root, entry)
    raise ContractError("invalid-argument", "unknown host resource")


def _disk(root, entry, target, decisions):
    measured = snapshot(target)
    if measured["type"] == "absent":
        return {"status": "missing", "decision": decisions.get(str(target))}
    try:
        live = target.read_bytes()
    except OSError:
        return {"status": "blocked", "decision": decisions.get(str(target))}
    # Semantic rule: managed content embedded in a larger user file stays
    # aligned; losing the managed bytes drifts.
    status = "aligned" if _content(root, entry) in live else "drifted"
    return {"status": status, "decision": decisions.get(str(target))}


def verify_hosts(scope, *, package_root=None, probe=False, link_authorizations=None, completed_targets=()):
    root = _root(package_root)
    spec = _spec(root)
    decisions = scope.get("decisions", {})
    hosts = []
    profiles = []
    for entry in spec.get("host_resources", []):
        target = Path(entry["target"])
        disk = _disk(root, entry, target, decisions)
        if entry["kind"] == "shell":
            profiles.append(
                {
                    "path": str(target),
                    "shell": entry.get("shell", "bash"),
                    "status": "unverified",
                    "disk": disk,
                    "host": "unverified",
                    "legacy": "none",
                }
            )
        else:
            hosts.append(
                {
                    "id": entry.get("host", "fixture-host"),
                    "platform": "darwin",
                    "applicability": "supported",
                    "status": "unverified",
                    "disk": disk,
                    "runtime": "verified" if probe else "unverified",
                    "host": "verified" if probe else "unverified",
                    "legacy": "none",
                }
            )
    return {"probe": probe, "hosts": hosts, "shell_profiles": profiles}
'''

ENGINE_COPY = (
    "sbtd_upgrade.py",
    "sbtd_external_notices.py",
    "sbtd_skill_layout.py",
    "sbtd_launcher_retirement.py",
    "sbtd_retirement_paths.py",
    "sbtd_upgrade_paths.py",
    "onboard_contracts.py",
    "sbtd_migration_files.py",
    "sbtd_retirement_permissions.py",
    "sbtd_cleanup_targets.py",
    "sbtd_project.py",
)


class UpgradeEngineTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        previous = {
            name: sys.modules.get(name)
            for name in ("sbtd_upgrade_inventory", "sbtd_upgrade_hosts")
        }

        def restore_providers():
            for name, module in previous.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module

        self.addCleanup(restore_providers)

    @unittest.skipUnless(os.name == "posix", "POSIX directory modes")
    def test_restore_readonly_directory_preserves_current_tree_on_cutover_failure(self):
        source = self._vault() / "original"
        target = self.base / "installed"
        source.mkdir(mode=0o750)
        target.mkdir()
        (source / "payload").write_bytes(b"original")
        (target / "payload").write_bytes(b"installed")
        target.chmod(0o555)
        before = sbtd_upgrade.snapshot(target)
        original = sbtd_upgrade.snapshot(source)
        step = {
            "step_id": "b" * 64,
            "action": "restore", "target": str(target), "restore_state": original,
            "backup_ref": {"path": str(source), "state": original},
        }
        from sbtd_migration_files import rename_directory_exclusive as rename

        def fail_cutover(src, dst):
            if Path(src).name.startswith(".sbtd-migration-stage-") and dst == target:
                raise OSError("test cutover failure")
            rename(src, dst)

        with mock.patch("sbtd_migration_files.rename_directory_exclusive", side_effect=fail_cutover), self.assertRaises(ContractError):
            sbtd_upgrade._execute_step(step, before)
        self.assertEqual(sbtd_upgrade.snapshot(target), before)
        self.assertEqual(target.stat().st_mode & 0o777, 0o555)
        self.assertEqual(list(target.parent.glob(".sbtd-migration-stage-*")), [])
        sbtd_upgrade._execute_step(step, before)
        self.assertEqual(sbtd_upgrade.snapshot(target), original)
        self.assertEqual(target.stat().st_mode & 0o777, source.stat().st_mode & 0o777)
        self.assertEqual(sbtd_upgrade.snapshot(source), original)

    # -- fixture helpers ----------------------------------------------------

    def _vault(self, name: str = "vault") -> Path:
        return require_private_directory(self.base / name, create=True)

    def _package(
        self,
        *,
        fixture: dict,
        files: dict[str, str],
        name: str = "pkg",
        with_scripts: bool = True,
    ) -> Path:
        package = self.base / name
        scripts = package / "scripts"
        scripts.mkdir(parents=True)
        if with_scripts:
            for module_name in ENGINE_COPY:
                shutil.copy(SCRIPTS / module_name, scripts / module_name)
        (scripts / "sbtd_upgrade_inventory.py").write_text(
            FIXTURE_INVENTORY, encoding="utf-8"
        )
        (scripts / "sbtd_upgrade_hosts.py").write_text(FIXTURE_HOSTS, encoding="utf-8")
        (package / "upgrade_fixture.json").write_text(
            json.dumps(fixture), encoding="utf-8"
        )
        for relative, content in files.items():
            path = package / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode("utf-8"))
        return package

    def _register(self, package: Path) -> None:
        for name in ("sbtd_upgrade_inventory", "sbtd_upgrade_hosts"):
            path = package / "scripts" / f"{name}.py"
            module = types.ModuleType(name)
            module.__file__ = str(path)
            sys.modules[name] = module
            exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)  # noqa: S102 -- test-owned provider source
        patcher = mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _real_module(self, name: str):
        alias = f"_upgrade_engine_real_{name}"
        path = SCRIPTS / f"{name}.py"
        module = types.ModuleType(alias)
        module.__file__ = str(path)
        sys.modules[alias] = module
        self.addCleanup(sys.modules.pop, alias, None)
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)  # noqa: S102 -- repository-owned test import
        return module

    def _skills_root(self, name: str = "skills") -> Path:
        root = self.base / name
        root.mkdir()
        return root

    def _skill_fixture(self, target: Path, source: str, **flags) -> dict:
        entry = {
            "id": f"skill@{target}",
            "kind": "skill",
            "source": source,
            "target": str(target),
        }
        entry.update(flags)
        return entry

    def _plan(self, scope: dict, vault: Path, package: Path) -> dict:
        return sbtd_upgrade.plan_upgrade(scope, vault, package_root=package)

    def _apply_local(self, plan: dict, receipt: dict | None = None) -> dict:
        return sbtd_upgrade._apply_upgrade_local(
            plan,
            confirmed=plan["plan_id"],
            receipt=receipt,
            package_root=Path(plan["payload"]["baseline"]["source"]["path"]),
        )

    def _apply_recovery_local(
        self, recovery_plan: dict, receipt: dict | None = None
    ) -> dict:
        return sbtd_upgrade._apply_recovery_local(
            recovery_plan,
            confirmed=recovery_plan["recovery_id"],
            receipt=receipt,
            package_root=None,
        )

    def _receipt_rows(self, receipt: dict) -> dict[str, dict]:
        return {row["id"]: row for row in receipt["payload"]["resources"]}

    def _forge(self, plan: dict, mutate) -> dict:
        forged = copy.deepcopy(plan)
        mutate(forged["payload"])
        forged["plan_id"] = sbtd_upgrade._digest(forged["payload"])
        return forged

    # -- plan phase ---------------------------------------------------------

    def test_plan_is_read_only_and_deterministic(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "---\nname: skill-a\n---\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        self.assertEqual(plan["schema_version"], 1)
        self.assertEqual(plan["payload"]["plan_schema"], "upgrade-plan")
        self.assertEqual(plan["payload"]["status"], "planned")
        self.assertEqual(plan["payload"]["backup_root"], str(vault))
        (resource,) = plan["payload"]["resources"]
        self.assertEqual(resource["classification"], "missing")
        self.assertEqual(resource["decision"], "install")
        self.assertEqual(resource["target"], str(target))
        again = self._plan(scope, vault, package)
        self.assertEqual(plan["plan_id"], again["plan_id"])
        self.assertFalse(target.exists())
        self.assertEqual(list(vault.iterdir()), [])

    def test_plan_requires_existing_private_vault(self):
        skills = self._skills_root()
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(skills / "skill-a", "payload/skill-a")
                ],
            },
            files={"payload/skill-a/SKILL.md": "x\n"},
        )
        self._register(package)
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        with self.assertRaises(ContractError):
            self._plan(scope, self.base / "missing-vault", package)
        open_vault = self.base / "open-vault"
        open_vault.mkdir(mode=0o755)
        with self.assertRaises(ContractError):
            self._plan(scope, open_vault, package)

    def test_plan_rejects_vault_overlapping_target(self):
        skills = self._skills_root()
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(skills / "skill-a", "payload/skill-a")
                ],
            },
            files={"payload/skill-a/SKILL.md": "x\n"},
        )
        self._register(package)
        nested_vault = skills / "skill-a"
        require_private_directory(nested_vault, create=True)
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        with self.assertRaises(ContractError) as caught:
            self._plan(scope, nested_vault, package)
        self.assertEqual(caught.exception.code, "backup-root-overlap")

    @unittest.skipUnless(os.name == "nt", "native NTFS case-sensitive paths")
    def test_windows_upgrade_protects_case_distinct_bound_paths(self):
        skills = self._skills_root()
        subprocess.run(
            ["fsutil", "file", "setCaseSensitiveInfo", str(skills), "enable"],
            check=True, capture_output=True, timeout=30,
        )
        target, sibling = skills / "skill-a", skills / "SKILL-A"
        for root in (target, sibling):
            root.mkdir()
            (root / "config.json").write_bytes(b"{}\n")
        self.assertFalse(target.samefile(sibling))
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(target, "payload/skill-a")]},
            files={"payload/skill-a/SKILL.md": "new\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)], "decisions": {str(target): "replace"}}
        watched = [str(root / "config.json") for root in (sibling, target)]
        domain = {"projects": [], "watched": watched[:1], "retirement": None}
        # Supply observed paths without executing a launcher or creating a retirement receipt.
        bindings = [{"domains": [domain]}]
        with mock.patch.object(sbtd_upgrade, "_upgrade_launcher_bindings", return_value=bindings):
            (resource,) = self._plan(scope, vault, package)["payload"]["resources"]
            self.assertEqual(resource["decision"], "replace")
            domain["watched"] = watched
            with self.assertRaises(ContractError) as overlap:
                self._plan(scope, vault, package)
            self.assertEqual(overlap.exception.code, "resource-overlap")
            domain.update(watched=[], retirement={
                "plan_ref": {"path": str(self.base / "separate-retirement" / "plan.json")},
                "retired_paths": watched,
            })
            with self.assertRaises(ContractError) as overlap:
                self._plan(scope, vault, package)
            self.assertEqual(overlap.exception.code, "resource-overlap")
        self.assertEqual(list(vault.iterdir()), [])

    def test_plan_marks_undecided_drift_blocked_without_leaking_content(self):
        skills = self._skills_root()
        drifted = skills / "skill-a"
        drifted.mkdir()
        (drifted / "SKILL.md").write_text("user customized SECRET-TOKEN\n", encoding="utf-8")
        legacy = skills / "skill-b"
        legacy.mkdir()
        (legacy / "SKILL.md").write_text("old managed copy\n", encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(drifted, "payload/skill-a"),
                    self._skill_fixture(legacy, "payload/skill-b", known_old=True),
                ],
            },
            files={
                "payload/skill-a/SKILL.md": "new\n",
                "payload/skill-b/SKILL.md": "newer\n",
            },
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        self.assertEqual(plan["payload"]["status"], "blocked")
        rows = {row["id"]: row for row in plan["payload"]["resources"]}
        self.assertEqual(rows[f"skill@{drifted}"]["classification"], "unknown-drift")
        self.assertEqual(rows[f"skill@{drifted}"]["decision"], "blocked")
        self.assertEqual(rows[f"skill@{legacy}"]["classification"], "known-old")
        self.assertEqual(rows[f"skill@{legacy}"]["decision"], "blocked")
        self.assertNotIn("SECRET-TOKEN", json.dumps(plan))
        self.assertEqual(list(vault.iterdir()), [])

    # -- apply phase --------------------------------------------------------

    def test_apply_install_lifecycle_and_verify_aligned(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={
                "payload/skill-a/SKILL.md": "---\nname: skill-a\n---\n",
                "payload/skill-a/helper.py": "print('a')\n",
            },
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        receipt = self._apply_local(plan)
        self.assertEqual(receipt["payload"]["status"], "complete")
        self.assertEqual(receipt["status"], "complete")
        self.assertEqual(receipt["payload"]["plan_id"], plan["plan_id"])
        self.assertIsNone(receipt["payload"]["previous_receipt_id"])
        self.assertEqual(receipt["payload"]["sequence"], 0)
        self.assertEqual(
            (target / "SKILL.md").read_text(encoding="utf-8"),
            "---\nname: skill-a\n---\n",
        )
        row = self._receipt_rows(receipt)[f"skill@{target}"]
        self.assertEqual(row["result"], "succeeded")
        self.assertEqual(row["after"], row["desired"])
        self.assertIsNone(row["backup_ref"])
        self.assertTrue(list(vault.glob("upgrade-receipt-*.json")))
        verification = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
        self.assertEqual(verification["payload"]["status"], "aligned")
        self.assertEqual(verification["status"], "aligned")
        (seen,) = verification["payload"]["resources"]
        self.assertEqual(seen["result"], "aligned")

    def test_apply_known_old_replace_preserves_original_backup(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original managed copy\n", encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(target, "payload/skill-a", known_old=True)
                ],
            },
            files={"payload/skill-a/SKILL.md": "current baseline\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }
        plan = self._plan(scope, vault, package)
        (resource,) = plan["payload"]["resources"]
        self.assertEqual(resource["classification"], "known-old")
        self.assertEqual(resource["decision"], "replace")
        original_state = snapshot(target)
        receipt = self._apply_local(plan)
        self.assertEqual(receipt["payload"]["status"], "complete")
        self.assertEqual(
            (target / "SKILL.md").read_text(encoding="utf-8"), "current baseline\n"
        )
        row = self._receipt_rows(receipt)[f"skill@{target}"]
        self.assertEqual(row["result"], "succeeded")
        self.assertIsNotNone(row["backup_ref"])
        backup = Path(row["backup_ref"]["path"])
        self.assertEqual(
            (backup / "SKILL.md").read_text(encoding="utf-8"),
            "original managed copy\n",
        )
        self.assertEqual(row["backup_ref"]["state"], original_state)
        verification = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
        self.assertEqual(verification["payload"]["status"], "aligned")

    def test_launcher_replacement_keeps_recoverable_native_original(self):
        import sbtd_migration_files as native
        from tests.retirement_fixture import retirement_fixture_root

        self.base = retirement_fixture_root(self.base)
        require_withdrawal = sbtd_upgrade._require_upgrade_withdrawal_clear
        report_publication = native._report_publication
        select_original_slot = native._replacement_original_slot
        for cutoff in ("withdrawal", "publication", "external-vault", "external-checkout", "healthy"):
            with self.subTest(cutoff=cutoff), mock.patch.dict(os.environ):
                os.environ.pop("GIT_DIR", None)
                os.environ.pop("GIT_WORK_TREE", None)
                skills = self._skills_root(f"skills-{cutoff}")
                target = skills / "sbtd-workflow-onboard"
                (target / "nested" / "empty").mkdir(parents=True)
                (target / "nested" / "user.txt").write_bytes(b"keep this user file\n")
                (target / "SKILL.md").write_bytes(b"old workflow\n")
                original = snapshot(target)
                identity = target.stat()
                resource_id = f"skill@{target}"
                fixture = {"baseline_id": cutoff, "resources": [self._skill_fixture(target, "payload/onboard")]}
                package = self._package(
                    name=f"package-{cutoff}", fixture=fixture,
                    files={"payload/onboard/SKILL.md": "new workflow\n"},
                )
                self._register(package)
                vault = self._vault(f"vault-{cutoff}")
                scope = {
                    "schema_version": 1, "skills_roots": [str(skills)],
                    "decisions": {str(target): "replace"},
                }
                plan = self._plan(scope, vault, package)
                backup = sbtd_upgrade._upgrade_original_path(vault, plan["plan_id"], resource_id)
                unavailable = backup.with_name("fixture-offline")
                locator_path = backup.with_name(f"{backup.name}.withdrawn") / "binding.json"

                def select_slot(path, destination, live_device, vault_device):
                    # Simulate device selection only; custody and both native renames are real.
                    if cutoff in {"external-vault", "external-checkout"}:
                        vault_device = -1
                    return select_original_slot(path, destination, live_device, vault_device)

                def check_then_withdraw(*args, **kwargs):
                    require_withdrawal(*args, **kwargs)
                    if cutoff == "withdrawal" and args[1]["target"] == str(target) and not kwargs.get("after_withdrawal"):
                        backup.rename(unavailable)

                def publish_then_lose_copy(destination, *args):
                    report_publication(destination, *args)
                    if destination == target and cutoff in {"publication", "external-vault"}:
                        backup.rename(unavailable)

                with (
                    mock.patch.object(sbtd_upgrade, "_require_upgrade_withdrawal_clear", new=check_then_withdraw),
                    mock.patch.object(native, "_report_publication", new=publish_then_lose_copy),
                    mock.patch.object(native, "_replacement_original_slot", new=select_slot),
                ):
                    if cutoff == "external-checkout":
                        for override in ("GIT_DIR", "GIT_WORK_TREE"):
                            with mock.patch.dict(os.environ, {override: str(skills)}):
                                with self.assertRaises(ContractError) as refused:
                                    self._apply_local(plan)
                                self.assertEqual(refused.exception.code, "private-scope")
                            self.assertTrue(os.path.samestat(identity, target.stat()))
                            self.assertEqual(snapshot(target), original)
                            self.assertFalse(locator_path.exists())
                        (skills / ".git").write_bytes(b"gitdir: fixture-worktree\n")
                        with self.assertRaises(ContractError) as refused:
                            self._apply_local(plan)
                        self.assertEqual(refused.exception.code, "private-scope")
                        self.assertTrue(os.path.samestat(identity, target.stat()))
                        self.assertEqual(snapshot(target), original)
                        self.assertFalse(locator_path.exists())
                        continue
                    receipt = self._apply_local(plan)
                row = self._receipt_rows(receipt)[resource_id]
                self.assertEqual(row["backup_ref"], {"path": str(backup), "state": original})
                if cutoff == "withdrawal":
                    self.assertEqual(receipt["status"], "failed")
                    self.assertNotIn("commit_identity", row)
                    self.assertEqual(snapshot(target), original)
                    self.assertTrue(os.path.samestat(identity, target.stat()))
                    self.assertEqual(snapshot(unavailable), original)
                    self.assertFalse(locator_path.exists())
                    continue

                self.assertEqual((target / "SKILL.md").read_bytes(), b"new workflow\n")
                self.assertRegex(row["commit_identity"], r"^[0-9a-f]{64}$")
                locator = json.loads(locator_path.read_bytes())
                held = Path(locator["held_ref"]["path"])
                if cutoff == "external-vault":
                    self.assertEqual(held.parent.parent, target.parent)
                    self.assertTrue(held.parent.name.startswith(".sbtd-package-withdrawn-"))
                else:
                    self.assertEqual(held, locator_path.parent / "original")
                self.assertTrue(os.path.samestat(identity, held.stat()))
                self.assertEqual(snapshot(held), original)
                self.assertEqual(locator["target"], str(target))
                self.assertEqual(locator["backup_ref"], row["backup_ref"])
                self.assertEqual(locator["held_ref"], {"path": str(held), "state": original})
                self.assertEqual(locator["identity"], [identity.st_dev, identity.st_ino])
                self.assertEqual(locator["holder_identity"], [held.parent.stat().st_dev, held.parent.stat().st_ino])
                if cutoff == "healthy":
                    self.assertEqual(receipt["status"], "complete")
                    self.assertEqual(snapshot(backup), original)
                    retried = self._apply_local(plan, receipt)
                    self.assertEqual(self._receipt_rows(retried)[resource_id]["result"], "skipped-complete")
                    later = self._package(
                        name="later-package", fixture={**fixture, "baseline_id": "later"},
                        files={"payload/onboard/SKILL.md": "later workflow\n"},
                    )
                    self._register(later)
                    later_plan = self._plan(scope, vault, later)
                    later_receipt = self._apply_local(later_plan)
                    self.assertEqual(later_receipt["status"], "complete")
                    self.assertEqual((target / "SKILL.md").read_bytes(), b"later workflow\n")
                    self.assertEqual(snapshot(held), original)
                    continue

                self.assertEqual(receipt["status"], "failed")
                self.assertTrue(row["mutated"])
                self.assertFalse(backup.exists())
                self.assertEqual(receipt["payload"]["failure"]["retained_refs"], [locator["held_ref"]])
                # Reconstitute only the absent canonical copy, leaving native custody untouched.
                native.backup_reference(locator["held_ref"], backup, private_root=vault, windows_private_tree=True)
                with self.assertRaises(ContractError) as refused:
                    self._apply_local(plan, receipt)
                self.assertEqual(refused.exception.code, "foreign-content-conflict")
                recovery = sbtd_upgrade.plan_recovery(plan, receipt)
                self.assertEqual(self._apply_recovery_local(recovery)["status"], "complete")
                self.assertEqual(snapshot(target), original)
                self.assertTrue(os.path.samestat(identity, held.stat()))
                self.assertEqual(snapshot(held), original)

    def test_launcher_upgrade_rechecks_selected_configs_after_withdrawal(self):
        from sbtd_migration_files import replacement_custody_path
        from sbtd_retirement_paths import LEGACY_LAUNCHER_RELATIVE
        from tests.retirement_fixture import observe_package_cutover, retirement_fixture_root

        self.base = retirement_fixture_root(self.base)
        for fault in ("none", "unresolved-registration", "occupied"):
            with self.subTest(fault=fault):
                home = self.base / f"home-{fault}"
                codex, omp = home / ".codex", home / ".omp"
                codex.mkdir(parents=True)
                (omp / "agent").mkdir(parents=True)
                config = codex / "config.toml"
                skills = self._skills_root(f"skills-{fault}")
                target = skills / "sbtd-workflow-onboard"
                launcher = target / LEGACY_LAUNCHER_RELATIVE
                launcher.parent.mkdir(parents=True)
                launcher.write_bytes(b"retained launcher fixture\n")
                (target / "SKILL.md").write_bytes(b"original package\n")
                original, identity = snapshot(target), target.stat()
                package = self._package(
                    name=f"package-{fault}", with_scripts=False,
                    fixture={"baseline_id": fault, "resources": [self._skill_fixture(target, "payload/onboard")]},
                    files={"payload/onboard/SKILL.md": "replacement package\n"},
                )
                self._register(package)
                sys.modules["sbtd_upgrade_hosts"] = self._real_module("sbtd_upgrade_hosts")
                vault = self._vault(f"vault-{fault}")
                scope = {
                    "schema_version": 1, "skills_roots": [str(skills)], "decisions": {str(target): "replace"},
                    "hosts": [
                        {"id": name, "platform": name, "config_home": str(config_home), "config": str(path),
                         "runtime": {"python": None, "node": None, "cli": None}, "onboard_root": str(target)}
                        for name, config_home, path in (
                            ("codex", codex, config), ("omp", omp, omp / "agent" / "mcp.json"),
                        )
                    ],
                }
                environment = {
                    key: os.environ[key] for key in ("SystemRoot", "WINDIR", "COMSPEC", "TEMP", "TMP")
                    if key in os.environ
                }
                environment.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(codex))
                user_config = b'[mcp_servers.user_tool]\ncommand = "python"\nargs = ["./sbtd_graft_entry.py"]\n'
                incoming = b"new occupant stays intact\n"

                def save_after_withdrawal():
                    if fault != "none":
                        config.write_bytes(user_config)
                    if fault == "occupied":
                        target.mkdir()
                        (target / "SKILL.md").write_bytes(incoming)

                with mock.patch.dict(os.environ, environment, clear=True):
                    plan = self._plan(scope, vault, package)
                    self.assertEqual(plan["payload"]["status"], "planned")
                    with observe_package_cutover(self, target, after_withdrawal=save_after_withdrawal):
                        receipt = self._apply_local(plan)

                row, = receipt["payload"]["resources"]
                held = replacement_custody_path(Path(row["backup_ref"]["path"]))
                if fault == "none":
                    self.assertEqual(receipt["status"], "complete")
                    self.assertTrue(os.path.samestat(identity, held.stat()))
                    self.assertEqual(snapshot(held), original)
                    self.assertEqual((target / "SKILL.md").read_bytes(), b"replacement package\n")
                    continue
                self.assertEqual(receipt["status"], "failed")
                self.assertNotIn("commit_identity", row)
                self.assertEqual(config.read_bytes(), user_config)
                if fault == "occupied":
                    self.assertEqual((target / "SKILL.md").read_bytes(), incoming)
                    self.assertTrue(os.path.samestat(identity, held.stat()))
                    self.assertEqual(snapshot(held), original)
                else:
                    self.assertTrue(os.path.samestat(identity, target.stat()))
                    self.assertEqual(snapshot(target), original)
                    self.assertFalse(held.exists())

    def test_upgrade_retirement_persists_publication_before_disposing_original(self):
        from tests.retirement_fixture import retirement_fixture_root
        from tests.test_sbtd_upgrade_retirement import _codex_retirement_fixture

        self.base = retirement_fixture_root(self.base)
        for fault in ("before-disposal", "after-disposal"):
            with self.subTest(fault=fault):
                base = self.base / fault
                scope, vault, config, _, original = _codex_retirement_fixture(base, remove_file=True)
                identity = config.stat()
                plan = sbtd_upgrade.plan_upgrade(scope, vault)
                self.assertEqual(plan["payload"]["status"], "planned")
                save = sbtd_upgrade.save_document
                refusals = []

                def refuse_save(path, document, **options):
                    name = path.name
                    if fault == "before-disposal" and name.startswith("pre-disposal-intent-"):
                        self.assertFalse(config.exists())
                        refusals.append(path)
                        raise OSError("fixture cannot persist pre-disposal publication")
                    if fault == "after-disposal" and name.startswith("commit-intent-"):
                        self.assertFalse(config.exists())
                        refusals.append(path)
                        raise OSError("fixture cannot persist the final upgrade outcome")
                    return save(path, document, **options)

                with mock.patch.object(sbtd_upgrade, "save_document", side_effect=refuse_save):
                    if fault == "before-disposal":
                        receipt = self._apply_local(plan)
                    else:
                        with self.assertRaises(ContractError):
                            self._apply_local(plan)
                self.assertEqual(len(refusals), 1)
                self.assertFalse(config.exists())
                if fault == "before-disposal":
                    self.assertEqual(receipt["status"], "failed")
                    row, = receipt["payload"]["resources"]
                    self.assertIs(row["mutated"], True)
                    retained, = receipt["payload"]["failure"]["retained_refs"]
                    held = Path(retained["path"])
                    self.assertTrue(os.path.samestat(identity, held.stat()))
                    self.assertEqual(held.read_bytes(), original)
                else:
                    self.assertFalse(list(config.parent.glob(".sbtd-migration-held-*")))
                    checkpoint, = vault.glob("upgrade-receipt-*.json")
                    receipt = json.loads(checkpoint.read_bytes())
                    with self.assertRaises(ContractError):
                        self._apply_local(plan, receipt)
                recovery = sbtd_upgrade.plan_recovery(plan, receipt)
                step, = recovery["payload"]["steps"]
                self.assertEqual((step["target"], step["status"]), (str(config), "actionable"))
                self.assertEqual(self._apply_recovery_local(recovery)["status"], "complete")
                self.assertEqual(config.read_bytes(), original)

    def test_apply_requires_matching_confirmation(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "x\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        with self.assertRaises(ContractError) as missing:
            sbtd_upgrade._apply_upgrade_local(
                plan, confirmed=None, receipt=None, package_root=package
            )
        self.assertEqual(missing.exception.code, "confirmation-required")
        with self.assertRaises(ContractError) as wrong:
            sbtd_upgrade._apply_upgrade_local(
                plan, confirmed="0" * 64, receipt=None, package_root=package
            )
        self.assertEqual(wrong.exception.code, "confirmation-mismatch")
        self.assertFalse(target.exists())

    def test_apply_rejects_forged_target_path(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        attacker = self.base / "attacker" / "skill-a"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "x\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)

        def redirect(payload):
            payload["resources"][0]["target"] = str(attacker)

        forged = self._forge(plan, redirect)
        with self.assertRaises(ContractError) as caught:
            self._apply_local(forged)
        self.assertEqual(caught.exception.code, "plan-stale")
        self.assertFalse(attacker.exists())
        self.assertFalse(target.exists())

    def test_apply_rejects_forged_decision_flip(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("user content\n", encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "baseline\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(target): "preserve"},
        }
        plan = self._plan(scope, vault, package)
        self.assertEqual(plan["payload"]["resources"][0]["decision"], "preserve")

        def flip(payload):
            payload["resources"][0]["decision"] = "replace"

        forged = self._forge(plan, flip)
        with self.assertRaises(ContractError) as caught:
            self._apply_local(forged)
        self.assertEqual(caught.exception.code, "plan-inconsistent")
        self.assertEqual(
            (target / "SKILL.md").read_text(encoding="utf-8"), "user content\n"
        )

    def test_apply_rejects_source_drift_after_plan(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "v1\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        (package / "payload/skill-a/SKILL.md").write_text("v2\n", encoding="utf-8")
        with self.assertRaises(ContractError) as caught:
            self._apply_local(plan)
        self.assertEqual(caught.exception.code, "plan-stale")
        self.assertFalse(target.exists())

    def test_apply_rejects_target_drift_after_plan(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("custom v1\n", encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "baseline\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }
        plan = self._plan(scope, vault, package)
        (target / "SKILL.md").write_text("custom v2\n", encoding="utf-8")
        with self.assertRaises(ContractError) as caught:
            self._apply_local(plan)
        self.assertEqual(caught.exception.code, "state-conflict")
        self.assertEqual(
            (target / "SKILL.md").read_text(encoding="utf-8"), "custom v2\n"
        )

    def test_apply_refuses_blocked_resources(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("custom\n", encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "baseline\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        self.assertEqual(plan["payload"]["status"], "blocked")
        with self.assertRaises(ContractError) as caught:
            self._apply_local(plan)
        self.assertEqual(caught.exception.code, "blocked-resource")
        self.assertEqual(
            (target / "SKILL.md").read_text(encoding="utf-8"), "custom\n"
        )

    # -- retry, interruption and failure -------------------------------------

    def test_retry_after_completion_is_idempotent(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("old\n", encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "new\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }
        plan = self._plan(scope, vault, package)
        first = self._apply_local(plan)
        self.assertEqual(first["payload"]["status"], "complete")
        backups_after_first = sorted(vault.glob("originals/**/*"))
        mtime = (target / "SKILL.md").stat().st_mtime_ns
        second = self._apply_local(plan, receipt=first)
        self.assertEqual(second["payload"]["status"], "complete")
        self.assertEqual(second["payload"]["sequence"], 1)
        self.assertEqual(
            second["payload"]["previous_receipt_id"], first["receipt_id"]
        )
        row = self._receipt_rows(second)[f"skill@{target}"]
        self.assertEqual(row["result"], "skipped-complete")
        self.assertEqual((target / "SKILL.md").stat().st_mtime_ns, mtime)
        self.assertEqual(sorted(vault.glob("originals/**/*")), backups_after_first)

    def test_interrupted_write_reconciled_from_intent(self):
        """The write proof survived; only the subsequent cumulative receipt was lost."""
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("old\n", encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "new\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }
        plan = self._plan(scope, vault, package)
        real_save = sbtd_upgrade.save_document
        injected = {"failed": False}

        def flaky_save(path, document, *, private_root):
            if (
                Path(path).name.startswith("upgrade-receipt-")
                and not injected["failed"]
                and any(row["result"] == "succeeded" for row in document["payload"]["resources"])
            ):
                injected["failed"] = True
                raise ContractError(
                    "write-failed", "injected interruption", exit_code=3
                )
            return real_save(path, document, private_root=private_root)

        with mock.patch.object(sbtd_upgrade, "save_document", flaky_save), self.assertRaises(ContractError):
            self._apply_local(plan)
        self.assertEqual(
            (target / "SKILL.md").read_text(encoding="utf-8"), "new\n"
        )
        initial_files = list(vault.glob("upgrade-receipt-*.json"))
        self.assertTrue(initial_files)
        initial = json.loads(initial_files[0].read_text(encoding="utf-8"))
        self.assertEqual(initial["status"], "partial")
        self.assertEqual(initial["payload"]["resources"][0]["result"], "pending")
        recovery = sbtd_upgrade.plan_recovery(plan, initial)
        self.assertEqual(recovery["payload"]["status"], "planned")
        self.assertEqual(len(recovery["payload"]["steps"]), 1)
        self.assertEqual(recovery["payload"]["steps"][0]["expected_current"], snapshot(target))
        self.assertTrue(list((vault / "intents").glob("intent-*.json")))
        mtime = (target / "SKILL.md").stat().st_mtime_ns
        retry = self._apply_local(plan, receipt=initial)
        self.assertEqual(retry["payload"]["status"], "complete")
        row = self._receipt_rows(retry)[f"skill@{target}"]
        self.assertEqual(row["result"], "reconciled")
        self.assertIsNotNone(row["backup_ref"])
        self.assertEqual(
            (Path(row["backup_ref"]["path"]) / "SKILL.md").read_text(
                encoding="utf-8"
            ),
            "old\n",
        )
        self.assertEqual((target / "SKILL.md").stat().st_mtime_ns, mtime)
        resumed_recovery = sbtd_upgrade.plan_recovery(plan, retry)
        self.assertEqual(resumed_recovery["payload"]["status"], "planned")
        skipped = self._apply_local(plan, receipt=retry)
        self.assertEqual(self._receipt_rows(skipped)[f"skill@{target}"]["result"], "skipped-complete")
        self.assertEqual(sbtd_upgrade.plan_recovery(plan, retry), resumed_recovery)
        self.assertEqual(self._apply_recovery_local(resumed_recovery)["status"], "complete")
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "old\n")

    def _partial_upgrade(self, second_install_error: ContractError):
        skills = self._skills_root()
        target_a = skills / "skill-a"
        target_b = skills / "skill-b"
        for target, text in ((target_a, "old a\n"), (target_b, "old b\n")):
            target.mkdir()
            (target / "SKILL.md").write_text(text, encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(target_a, "payload/skill-a"),
                    self._skill_fixture(target_b, "payload/skill-b"),
                ],
            },
            files={
                "payload/skill-a/SKILL.md": "new a\n",
                "payload/skill-b/SKILL.md": "new b\n",
            },
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(target_a): "replace", str(target_b): "replace"},
        }
        plan = self._plan(scope, vault, package)
        real_install = sbtd_upgrade.install_reference

        def failing_install(source_ref, target, expected, **options):
            if Path(target).name == "skill-b":
                raise second_install_error
            return real_install(source_ref, target, expected, **options)

        with mock.patch.object(sbtd_upgrade, "install_reference", failing_install):
            receipt = self._apply_local(plan)
        return plan, receipt, target_a, target_b

    def test_partial_failure_records_measured_state_then_retry_completes(self):
        plan, receipt, target_a, target_b = self._partial_upgrade(
            ContractError("write-failed", "injected write failure", exit_code=3)
        )
        self.assertEqual(receipt["payload"]["status"], "partial")
        rows = self._receipt_rows(receipt)
        self.assertEqual(rows[f"skill@{target_a}"]["result"], "succeeded")
        self.assertEqual(rows[f"skill@{target_b}"]["result"], "failed")
        self.assertEqual(rows[f"skill@{target_b}"]["reason"], "write-failed")
        self.assertIsNone(rows[f"skill@{target_b}"]["mutated"])
        self.assertEqual(
            rows[f"skill@{target_b}"]["after"],
            rows[f"skill@{target_b}"]["before"],
        )
        self.assertEqual(receipt["payload"]["failure"]["resource_id"], f"skill@{target_b}")
        self.assertEqual(
            (target_b / "SKILL.md").read_text(encoding="utf-8"), "old b\n"
        )
        # Both originals were taken before the first write and survive.
        self.assertIsNotNone(rows[f"skill@{target_b}"]["backup_ref"])
        backup_b = Path(rows[f"skill@{target_b}"]["backup_ref"]["path"])
        self.assertEqual(
            (backup_b / "SKILL.md").read_text(encoding="utf-8"), "old b\n"
        )
        retry = self._apply_local(plan, receipt=receipt)
        self.assertEqual(retry["payload"]["status"], "complete")
        retry_rows = self._receipt_rows(retry)
        self.assertEqual(retry_rows[f"skill@{target_a}"]["result"], "skipped-complete")
        self.assertEqual(retry_rows[f"skill@{target_b}"]["result"], "succeeded")
        self.assertEqual(
            (target_b / "SKILL.md").read_text(encoding="utf-8"), "new b\n"
        )
        self.assertEqual(
            (backup_b / "SKILL.md").read_text(encoding="utf-8"), "old b\n"
        )

    # -- keep / preserve and verification ------------------------------------

    def test_keep_and_preserve_semantics_and_verify_exceptions(self):
        skills = self._skills_root()
        current = skills / "skill-a"
        current.mkdir()
        (current / "SKILL.md").write_bytes(b"same\n")
        preserved = skills / "skill-b"
        preserved.mkdir()
        (preserved / "SKILL.md").write_text("user custom\n", encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(current, "payload/skill-a"),
                    self._skill_fixture(preserved, "payload/skill-b"),
                ],
            },
            files={
                "payload/skill-a/SKILL.md": "same\n",
                "payload/skill-b/SKILL.md": "baseline\n",
            },
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(preserved): "preserve"},
        }
        plan = self._plan(scope, vault, package)
        rows = {row["id"]: row for row in plan["payload"]["resources"]}
        self.assertEqual(rows[f"skill@{current}"]["decision"], "keep")
        self.assertEqual(rows[f"skill@{preserved}"]["decision"], "preserve")
        mtime = (current / "SKILL.md").stat().st_mtime_ns
        receipt = self._apply_local(plan)
        self.assertEqual(receipt["payload"]["status"], "complete")
        results = self._receipt_rows(receipt)
        self.assertEqual(results[f"skill@{current}"]["result"], "kept")
        self.assertEqual(results[f"skill@{preserved}"]["result"], "preserved")
        self.assertEqual((current / "SKILL.md").stat().st_mtime_ns, mtime)
        self.assertEqual(
            (preserved / "SKILL.md").read_text(encoding="utf-8"), "user custom\n"
        )
        verification = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
        self.assertEqual(verification["payload"]["status"], "exceptions")
        self.assertIn(f"skill@{preserved}", verification["payload"]["exceptions"])

    def test_verify_reports_missing_drift_and_receipt_divergence(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "baseline\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        early = sbtd_upgrade.verify_upgrade(plan)
        self.assertEqual(early["payload"]["status"], "drift")
        self.assertEqual(early["payload"]["resources"][0]["result"], "missing")
        receipt = self._apply_local(plan)
        target.mkdir(exist_ok=True)
        (target / "SKILL.md").write_text("tampered\n", encoding="utf-8")
        late = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
        self.assertEqual(late["payload"]["status"], "drift")
        self.assertEqual(late["payload"]["resources"][0]["result"], "drift")
        self.assertEqual(
            late["payload"]["resources"][0]["reason"], "receipt-outcome-diverged"
        )

    # -- host resources --------------------------------------------------------

    def test_legacy_profile_plan_cannot_be_verified_or_probed(self):
        home = self.base / "home"
        home.mkdir()
        profile = home / ".bashrc"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [],
                "host_resources": [
                    {
                        "id": f"shell@{profile}",
                        "kind": "shell",
                        "content": "managed/profile.sh",
                        "target": str(profile),
                        "shell": "bash",
                    }
                ],
            },
            files={"managed/profile.sh": "# sbtd-managed-bin\nexport PATH=\"$HOME/bin:$PATH\"\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "shell_profiles": [
                {"path": str(profile), "shell": "bash", "bin": str(self.base / "bin")}
            ],
        }
        plan = self._plan(scope, vault, package)
        plan = self._forge(plan, lambda payload: payload.pop("graftRetirement"))
        rows = {row["id"]: row for row in plan["payload"]["resources"]}
        self.assertEqual(rows[f"shell@{profile}"]["decision"], "install")
        receipt = self._apply_local(plan)
        self.assertEqual(receipt["payload"]["status"], "complete")
        managed = (package / "managed/profile.sh").read_bytes()
        self.assertEqual(profile.read_bytes(), managed)
        profile.unlink()
        before_vault = sorted(vault.iterdir())
        provider = sys.modules["sbtd_upgrade_hosts"]
        with mock.patch.object(provider, "verify_hosts") as probe_hosts:
            for probe in (False, True):
                with self.subTest(probe=probe), self.assertRaises(ContractError) as unsupported:
                    sbtd_upgrade.verify_upgrade(plan, receipt=receipt, probe=probe)
                self.assertEqual(unsupported.exception.code, "unsupported-in-rc.3")
        probe_hosts.assert_not_called()
        self.assertFalse(profile.exists())
        self.assertEqual(sorted(vault.iterdir()), before_vault)

    def test_host_resource_retries_after_original_source_is_removed(self):
        home = self.base / "home"
        home.mkdir()
        profile = home / ".bashrc"
        skills = self._skills_root()
        current = skills / "skill-a"
        current.mkdir()
        (current / "SKILL.md").write_bytes(b"same\n")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(current, "payload/skill-a")],
                "host_resources": [{
                    "id": f"shell@{profile}", "kind": "shell",
                    "content": "managed/profile.sh", "target": str(profile),
                    "shell": "bash",
                }],
            },
            files={
                "payload/skill-a/SKILL.md": "same\n",
                "managed/profile.sh": "# sbtd-managed-bin\n",
            },
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1, "skills_roots": [str(skills)],
            "shell_profiles": [{"path": str(profile), "shell": "bash", "bin": str(self.base / "bin")}],
        }
        plan = self._plan(scope, vault, package)
        receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
        installed = self.base / "installed-onboard"
        shutil.copytree(package, installed)
        self._register(installed)
        shutil.rmtree(package)
        retry = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=receipt)
        rows = self._receipt_rows(retry)
        self.assertEqual(rows[f"shell@{profile}"]["result"], "skipped-complete")
        self.assertEqual(profile.read_bytes(), b"# sbtd-managed-bin\n")


    def test_legacy_mcp_preserve_does_not_authorize_verification(self):
        home = self.base / "home"
        home.mkdir()
        config = home / "config.json"
        config.write_text(
            json.dumps({"mcpServers": {"other": {"command": "secret-SECRET-cmd"}}}),
            encoding="utf-8",
        )
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [],
                "host_resources": [
                    {
                        "id": f"mcp@{config}",
                        "kind": "mcp",
                        "content": "managed/mcp.json",
                        "target": str(config),
                        "host": "fixture-host",
                    }
                ],
            },
            files={
                "managed/mcp.json": json.dumps({"mcpServers": {"graft": {"command": "run"}}}),
            },
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "hosts": [{
                "id": "fixture-host", "platform": "codex",
                "config_home": str(home), "config": str(config),
                "skills_roots": [], "project_roots": [],
                "runtime": {"python": "/usr/bin/python3", "node": "/usr/bin/node", "cli": "/usr/bin/graft"},
            }],
            "decisions": {str(config): "preserve"},
        }
        plan = self._plan(scope, vault, package)
        plan = self._forge(plan, lambda payload: payload.pop("graftRetirement"))
        rows = {row["id"]: row for row in plan["payload"]["resources"]}
        self.assertEqual(rows[f"mcp@{config}"]["decision"], "preserve")
        self.assertIsNone(rows[f"mcp@{config}"]["desired"])
        receipt = self._apply_local(plan)
        self.assertEqual(
            self._receipt_rows(receipt)[f"mcp@{config}"]["result"], "preserved"
        )
        provider = sys.modules["sbtd_upgrade_hosts"]
        with (
            mock.patch.object(provider, "verify_hosts") as probe_hosts,
            self.assertRaises(ContractError) as unsupported,
        ):
            sbtd_upgrade.verify_upgrade(plan, receipt=receipt, probe=True)
        self.assertEqual(unsupported.exception.code, "unsupported-in-rc.3")
        probe_hosts.assert_not_called()
        self.assertNotIn("SECRET", unsupported.exception.message)
        self.assertIn("secret-SECRET-cmd", config.read_text(encoding="utf-8"))

    # -- recovery --------------------------------------------------------------

    def _recovery_batch(self, *, historical: bool = False):
        skills = self._skills_root()
        replaced = skills / "skill-a"
        replaced.mkdir()
        (replaced / "SKILL.md").write_bytes(b"original bytes\n")
        agents_file = self.base / "agents-home" / "AGENTS.md"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(replaced, "payload/skill-a"),
                    {
                        "id": f"agents@{agents_file}",
                        "kind": "agents",
                        "source": "payload/AGENTS.global.md",
                        "target": str(agents_file),
                    },
                ],
            },
            files={
                "payload/skill-a/SKILL.md": "new bytes\n",
                "payload/AGENTS.global.md": "# global agents\n",
            },
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "agents_targets": [str(agents_file)],
            "decisions": {str(replaced): "replace"},
        }
        plan = self._plan(scope, vault, package)
        if historical:
            plan = self._forge(plan, lambda payload: payload.pop("graftRetirement"))
        receipt = self._apply_local(plan)
        self.assertEqual(receipt["payload"]["status"], "complete")
        return plan, receipt, replaced, agents_file, vault

    def test_recovery_restores_originals_and_removes_installed(self):
        plan, receipt, replaced, agents_file, vault = self._recovery_batch()
        self.assertEqual(
            (replaced / "SKILL.md").read_text(encoding="utf-8"), "new bytes\n"
        )
        self.assertTrue(agents_file.is_file())
        recovery_plan = sbtd_upgrade.plan_recovery(plan, receipt)
        self.assertEqual(recovery_plan["payload"]["status"], "planned")
        steps = {
            step["resource_id"]: step for step in recovery_plan["payload"]["steps"]
        }
        self.assertEqual(steps[f"skill@{replaced}"]["action"], "restore")
        self.assertEqual(steps[f"agents@{agents_file}"]["action"], "remove")
        self.assertEqual(
            steps[f"agents@{agents_file}"]["created_parents"],
            [str(agents_file.parent)],
        )
        recovery_receipt = self._apply_recovery_local(recovery_plan)
        self.assertEqual(recovery_receipt["payload"]["status"], "complete")
        self.assertEqual(
            (replaced / "SKILL.md").read_text(encoding="utf-8"),
            "original bytes\n",
        )
        self.assertFalse(agents_file.exists())
        # Conservative rollback removes only the measured resource; an empty
        # parent created during apply is intentionally retained.
        self.assertTrue(agents_file.parent.is_dir())
        self.assertEqual(list(agents_file.parent.iterdir()), [])
        # Original backups are never destroyed by recovery.
        originals = list((vault / "originals").glob("**/SKILL.md"))
        self.assertTrue(originals)
        self.assertEqual(
            originals[0].read_text(encoding="utf-8"), "original bytes\n"
        )
        self.assertTrue(list(vault.glob("upgrade-recovery-receipt-*.json")))

    def test_ordinary_recovery_requires_preflight_object_for_replacement_and_withdrawal(self):
        import sbtd_migration_files as native

        for kind in ("agents", "skill"):
            for restore in (False, True):
                for replace_live in (False, True):
                    with self.subTest(kind=kind, restore=restore, replace_live=replace_live):
                        case = self.base / f"{kind}-{int(restore)}-{int(replace_live)}"
                        target = case / ("skill-a" if kind == "skill" else "AGENTS.md")
                        case.mkdir()
                        source = "payload/skill-a" if kind == "skill" else "payload/AGENTS.md"
                        if restore:
                            if kind == "skill":
                                target.mkdir()
                                (target / "SKILL.md").write_bytes(b"original\n")
                            else:
                                target.write_bytes(b"original\n")
                        initial = snapshot(target)
                        package = self._package(
                            fixture={"baseline_id": "b1", "resources": [
                                {"id": f"{kind}@{target}", "kind": kind, "source": source, "target": str(target)},
                            ]},
                            files={f"{source}/SKILL.md" if kind == "skill" else source: "updated\n"},
                            name=f"package-{case.name}",
                        )
                        self._register(package)
                        vault = self._vault(f"vault-{case.name}")
                        scope = {"schema_version": 1, "decisions": {str(target): "replace"}}
                        if kind == "skill":
                            scope["skills_roots"] = [str(case)]
                        else:
                            scope["agents_targets"] = [str(target)]
                        plan = self._plan(scope, vault, package)
                        upgrade = self._apply_local(plan)
                        (committed,) = upgrade["payload"]["resources"]
                        self.assertRegex(committed["commit_identity"], r"^[0-9a-f]{64}$")
                        recovery = sbtd_upgrade.plan_recovery(plan, upgrade)
                        (step,) = recovery["payload"]["steps"]
                        self.assertEqual(step["action"], "restore" if restore else "remove")
                        installed = snapshot(target)
                        foreign = []

                        def substitute():
                            kept = case / "kept-installed"
                            target.rename(kept)
                            if kind == "skill":
                                shutil.copytree(kept, target)
                            else:
                                shutil.copy2(kept, target)
                            self.assertEqual(snapshot(target), installed)
                            self.assertFalse(os.path.samestat(kept.stat(), target.stat()))
                            foreign.append(target.stat())

                        if kind == "skill":
                            boundary = "rename_directory_exclusive"
                            native_rename = native.rename_directory_exclusive

                            def at_cutover(src, dst):
                                if src == target and dst == sbtd_upgrade._recovery_retired_path(step):
                                    substitute()
                                return native_rename(src, dst)
                        elif restore:
                            boundary = "_stage_copy"
                            native_stage = native._stage_copy

                            def at_cutover(src, parent, **kwargs):
                                candidate = native_stage(src, parent, **kwargs)
                                if parent == target.parent:
                                    substitute()
                                return candidate
                        else:
                            boundary = "_private_sibling"
                            native_holder = native._private_sibling

                            def at_cutover(parent, prefix, **kwargs):
                                holder = native_holder(parent, prefix, **kwargs)
                                if parent == target.parent and prefix == ".sbtd-migration-held-":
                                    substitute()
                                return holder

                        def guarded_executor(_runner, _argv, **_options):
                            if replace_live:
                                with mock.patch.object(native, boundary, side_effect=at_cutover):
                                    return self._apply_recovery_local(recovery)
                            return self._apply_recovery_local(recovery)

                        with mock.patch.object(sbtd_upgrade, "_run_isolated", guarded_executor):
                            result = sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                        (outcome,) = result["payload"]["steps"]
                        if not replace_live:
                            self.assertEqual((result["status"], outcome["result"]), ("complete", "succeeded"))
                            self.assertRegex(outcome["publication_id"], r"^[0-9a-f]{64}$")
                            self.assertEqual(snapshot(target), initial)
                            continue
                        self.assertEqual((result["status"], outcome["result"]), ("failed", "failed"))
                        self.assertIn(outcome["reason"], {"state-conflict", "foreign-content-conflict"})
                        self.assertNotIn("publication_id", outcome)
                        self.assertEqual(list((vault / "intents").glob("commit-rintent-*.json")), [])
                        (identity,) = foreign
                        self.assertTrue(os.path.samestat(target.stat(), identity))
                        self.assertEqual(snapshot(target), installed)
                        self.assertEqual(snapshot(case / "kept-installed"), installed)

    def test_recovery_refuses_live_drift(self):
        plan, receipt, replaced, agents_file, _vault = self._recovery_batch()
        with agents_file.open("a", encoding="utf-8") as handle:
            handle.write("user addition\n")
        recovery_plan = sbtd_upgrade.plan_recovery(plan, receipt)
        self.assertEqual(recovery_plan["payload"]["status"], "blocked")
        steps = {
            step["resource_id"]: step for step in recovery_plan["payload"]["steps"]
        }
        self.assertEqual(steps[f"agents@{agents_file}"]["status"], "blocked")
        self.assertEqual(steps[f"agents@{agents_file}"]["reason"], "live-drift")
        self.assertEqual(steps[f"skill@{replaced}"]["status"], "actionable")
        with self.assertRaises(ContractError) as caught:
            self._apply_recovery_local(recovery_plan)
        self.assertEqual(caught.exception.code, "blocked-recovery-step")
        self.assertIn("user addition", agents_file.read_text(encoding="utf-8"))

    def test_recovery_requires_separate_confirmation(self):
        plan, receipt, _replaced, _agents, _vault = self._recovery_batch()
        recovery_plan = sbtd_upgrade.plan_recovery(plan, receipt)
        with self.assertRaises(ContractError) as missing:
            sbtd_upgrade._apply_recovery_local(
                recovery_plan, confirmed=None, receipt=None, package_root=None
            )
        self.assertEqual(missing.exception.code, "confirmation-required")
        with self.assertRaises(ContractError) as wrong:
            sbtd_upgrade._apply_recovery_local(
                recovery_plan, confirmed="1" * 64, receipt=None, package_root=None
            )
        self.assertEqual(wrong.exception.code, "confirmation-mismatch")

    def test_forward_retry_stays_closed_after_recovery_interrupts_before_first_write(self):
        plan, partial, replaced, pending = self._partial_upgrade(
            ContractError("state-conflict", "injected pre-write refusal")
        )
        self.assertIs(self._receipt_rows(partial)[f"skill@{pending}"]["mutated"], False)
        resources = {row["target"]: row for row in plan["payload"]["resources"]}
        recovery = sbtd_upgrade.plan_recovery(plan, partial)
        self.assertEqual(recovery["payload"]["status"], "planned")
        with (
            mock.patch.object(sbtd_upgrade, "_execute_step", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self._apply_recovery_local(recovery)
        self.assertEqual(snapshot(replaced), resources[str(replaced)]["desired"])
        self.assertEqual(snapshot(pending), resources[str(pending)]["before"])
        vault = Path(plan["payload"]["backup_root"])
        before = snapshot(vault)
        with self.assertRaises(ContractError) as denied:
            sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=partial)
        self.assertEqual(denied.exception.code, "upgrade-plan-closed")
        self.assertEqual(snapshot(vault), before)

        recovered = self._apply_recovery_local(recovery)
        self.assertEqual(recovered["status"], "complete")
        with self.assertRaises(ContractError) as denied:
            self._apply_local(plan, receipt=partial)
        self.assertEqual(denied.exception.code, "upgrade-plan-closed")
        self.assertEqual(snapshot(replaced), resources[str(replaced)]["before"])
        self.assertEqual(snapshot(pending), resources[str(pending)]["before"])

    def test_interrupted_restore_with_retired_tree_cannot_be_reconciled(self):
        plan, receipt, target, _agents, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)

        def fail_disposal(*_args, **_kwargs):
            (proof,) = (vault / "intents").glob("commit-rintent-*.json")
            self.assertRegex(json.loads(proof.read_bytes())["identity"], r"^[0-9a-f]{64}$")
            raise ContractError("write-failed", "injected after publication")

        with mock.patch("sbtd_migration_files.discard_withdrawn_directory", side_effect=fail_disposal):
            first = self._apply_recovery_local(recovery)
        self.assertEqual(first["status"], "failed")
        row = next(row for row in first["payload"]["steps"] if row["target"] == str(target))
        self.assertRegex(row["publication_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(row["disposal_error"], "foreign-content-conflict")
        self.assertEqual((target / "SKILL.md").read_bytes(), b"original bytes\n")
        with self.assertRaises(ContractError) as caught:
            sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"], receipt=first)
        self.assertEqual(caught.exception.code, "foreign-content-conflict")
        details = caught.exception.details or {}
        evidence_id = details["retained_evidence_id"]
        document = json.loads((vault / f"recovery-preflight-{evidence_id}.json").read_bytes())
        self.assertEqual(sbtd_upgrade._digest(document), evidence_id)
        self.assertEqual(document["recovery_id"], recovery["recovery_id"])
        self.assertEqual(document["plan_id"], plan["plan_id"])
        self.assertEqual(document["retained_refs"], first["payload"]["failure"]["retained_refs"])
        self.assertNotIn(".sbtd-recovery-retired-", json.dumps(details))
        self.assertEqual((target / "SKILL.md").read_bytes(), b"original bytes\n")

    def test_recovery_preserves_foreign_tree_swapped_into_disposal_after_publication(self):
        import sbtd_migration_files as native

        plan, receipt, target, _agents, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        step = next(row for row in recovery["payload"]["steps"] if row["target"] == str(target))
        hold = sbtd_upgrade._recovery_retired_path(step)
        moved = self.base / "held-installed"
        expected = snapshot(target)
        discard = native.discard_withdrawn_directory
        foreign = []

        def swap_held(path, state, **options):
            if path == hold:
                self.assertEqual((target / "SKILL.md").read_bytes(), b"original bytes\n")
                self.assertTrue(list((vault / "intents").glob("commit-rintent-*.json")))
                hold.rename(moved)
                shutil.copytree(moved, hold)
                foreign.append(hold.stat())
            return discard(path, state, **options)

        with mock.patch.object(native, "discard_withdrawn_directory", side_effect=swap_held):
            result = self._apply_recovery_local(recovery)
        self.assertEqual(result["status"], "failed")
        outcome = next(row for row in result["payload"]["steps"] if row["target"] == str(target))
        self.assertRegex(outcome["publication_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(outcome["disposal_error"], "foreign-content-conflict")
        (identity,) = foreign
        self.assertTrue(os.path.samestat(hold.stat(), identity))
        self.assertEqual(snapshot(hold), expected)
        self.assertEqual(snapshot(moved), expected)

    def test_preflight_evidence_write_failure_returns_no_locator(self):
        plan, receipt, target, _agents, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        step = next(row for row in recovery["payload"]["steps"] if row["target"] == str(target))
        held = sbtd_upgrade._recovery_retired_path(step)
        held.mkdir()
        with mock.patch.object(sbtd_upgrade, "_save_once", side_effect=OSError("vault full")), self.assertRaises(ContractError) as caught:
            self._apply_recovery_local(recovery)
        self.assertEqual(caught.exception.code, "foreign-content-conflict")
        self.assertEqual(caught.exception.details, {"retained_evidence_unavailable": True})
        self.assertEqual(list(vault.glob("recovery-preflight-*.json")), [])
        self.assertTrue(held.is_dir())

    @unittest.skipUnless(os.name == "posix", "POSIX restore mode contract")
    def test_completed_restore_retry_requires_root_permissions(self):
        plan, receipt, target, _agents, _vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        first = self._apply_recovery_local(recovery)
        self.assertEqual(first["status"], "complete")
        different = (target.stat().st_mode & 0o777) ^ 0o020
        target.chmod(different)
        with self.assertRaises(ContractError):
            self._apply_recovery_local(recovery, receipt=first)
        self.assertEqual(target.stat().st_mode & 0o777, different)

    @unittest.skipUnless(os.name == "posix", "POSIX directory modes")
    def test_remove_recovery_withdraws_new_readonly_directory(self):
        target = self.base / "new-skill"
        target.mkdir()
        (target / "SKILL.md").write_bytes(b"installed only by upgrade")
        target.chmod(0o555)
        state = sbtd_upgrade.snapshot(target)
        step = {"action": "remove", "step_id": "c" * 64, "target": str(target)}
        observed = []

        def published(witness):
            self.assertIsNone(witness)
            self.assertFalse(target.exists())
            self.assertEqual(snapshot(sbtd_upgrade._recovery_retired_path(step)), state)
            observed.append(True)

        sbtd_upgrade._execute_step(step, state, on_commit=published)
        self.assertEqual(observed, [True])
        self.assertFalse(target.exists())
        self.assertEqual(list(self.base.iterdir()), [])

    def test_recovery_retry_is_idempotent(self):
        plan, receipt, replaced, agents_file, _vault = self._recovery_batch()
        recovery_plan = sbtd_upgrade.plan_recovery(plan, receipt)
        first = self._apply_recovery_local(recovery_plan)
        self.assertEqual(first["payload"]["status"], "complete")
        second = self._apply_recovery_local(recovery_plan, receipt=first)
        self.assertEqual(second["payload"]["status"], "complete")
        self.assertEqual(second["payload"]["sequence"], 1)
        self.assertEqual(
            second["payload"]["previous_receipt_id"],
            first["recovery_receipt_id"],
        )
        for row in second["payload"]["steps"]:
            self.assertEqual(row["result"], "skipped-complete")
        self.assertEqual(
            (replaced / "SKILL.md").read_text(encoding="utf-8"),
            "original bytes\n",
        )
        self.assertFalse(agents_file.exists())

    def test_recovery_plan_stays_valid_when_upgrade_retry_changes_no_effects(self):
        plan, receipt, replaced, agents_file, _vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        retry = self._apply_local(plan, receipt=receipt)
        self.assertTrue(all(row["result"] == "skipped-complete" for row in retry["payload"]["resources"]))
        self.assertEqual(sbtd_upgrade.plan_recovery(plan, receipt), recovery)
        self.assertEqual(self._apply_recovery_local(recovery)["status"], "complete")
        self.assertEqual((replaced / "SKILL.md").read_bytes(), b"original bytes\n")
        self.assertFalse(agents_file.exists())

    def test_recovery_rejects_incomplete_cumulative_receipt_before_writing(self):
        plan, receipt, replaced, agents_file, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        incomplete = copy.deepcopy(receipt["payload"])
        incomplete["resources"].pop()
        incomplete["previous_receipt_id"] = receipt["receipt_id"]
        incomplete["sequence"] += 1
        checkpoint = sbtd_upgrade._receipt_document(incomplete, "receipt_id")
        sbtd_upgrade.save_document(Path(checkpoint["receipt_path"]), checkpoint, private_root=vault)
        before = snapshot(vault)
        with self.assertRaises(ContractError) as caught:
            self._apply_recovery_local(recovery)
        self.assertEqual(caught.exception.code, "receipt-mismatch")
        self.assertEqual(snapshot(vault), before)
        self.assertEqual((replaced / "SKILL.md").read_bytes(), b"new bytes\n")
        self.assertTrue(agents_file.is_file())

    # -- staged isolated execution (self-upgrade) ------------------------------

    def test_public_apply_uses_staged_isolated_executor(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(target, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "isolated\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        with mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package):
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
        self.assertEqual(receipt["payload"]["status"], "complete")
        executor = receipt["payload"]["executor"]
        self.assertTrue(executor["isolated"])
        checksum = plan["payload"]["baseline"]["source"]["state"]["checksum"]
        self.assertEqual(Path(executor["runner"]), vault / "self" / f"package-{checksum}" / "scripts/sbtd_upgrade.py")
        self.assertEqual(
            (target / "SKILL.md").read_text(encoding="utf-8"), "isolated\n"
        )
        self.assertTrue(list(vault.glob("upgrade-receipt-*.json")))

    def test_self_upgrade_replaces_running_package_from_staged_copy(self):
        skills = self._skills_root()
        marker = "# replacement package marker\n"
        package = self._package(
            fixture={"baseline_id": "b1", "resources": []},
            files={},
        )
        # Rebuild fixture with the self-targeting resource now that the
        # package path is known.
        fixture = {
            "baseline_id": "b1",
            "resources": [
                {
                    "id": f"self@{package}",
                    "kind": "skill",
                    "source": "payload/pkg-new",
                    "target": str(package),
                }
            ],
        }
        (package / "upgrade_fixture.json").write_text(
            json.dumps(fixture), encoding="utf-8"
        )
        new_root = package / "payload/pkg-new"
        (new_root / "scripts").mkdir(parents=True)
        (new_root / "scripts/sbtd_upgrade.py").write_text(marker, encoding="utf-8")
        (new_root / "VERSION").write_text("2\n", encoding="utf-8")
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(package): "replace"},
        }
        plan = self._plan(scope, vault, package)
        (resource,) = plan["payload"]["resources"]
        self.assertEqual(resource["classification"], "unknown-drift")
        self.assertEqual(resource["decision"], "replace")
        with mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package):
            receipt = sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"])
        self.assertEqual(receipt["payload"]["status"], "complete")
        self.assertTrue(receipt["payload"]["executor"]["isolated"])
        self.assertEqual(
            (package / "scripts/sbtd_upgrade.py").read_text(encoding="utf-8"),
            marker,
        )
        self.assertEqual((package / "VERSION").read_text(encoding="utf-8"), "2\n")
        # The complete original package survives in the private backups.
        row = self._receipt_rows(receipt)[f"self@{package}"]
        backup = Path(row["backup_ref"]["path"])
        restored_runner = backup / "scripts/sbtd_upgrade.py"
        self.assertTrue(restored_runner.is_file())
        self.assertIn(
            "Onboard upgrade alignment engine",
            restored_runner.read_text(encoding="utf-8"),
        )
        with (
            mock.patch.object(sbtd_upgrade, "_trusted_package_root", return_value=package),
            self.assertRaises(ContractError) as changed_source,
        ):
            sbtd_upgrade.apply_upgrade(plan, confirmed=plan["plan_id"], receipt=receipt)
        self.assertEqual(changed_source.exception.code, "source-stale")

    # -- documents -------------------------------------------------------------

    def test_save_plan_persists_immutable_document(self):
        skills = self._skills_root()
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(skills / "skill-a", "payload/skill-a")
                ],
            },
            files={"payload/skill-a/SKILL.md": "x\n"},
        )
        self._register(package)
        vault = self._vault()
        scope = {"schema_version": 1, "skills_roots": [str(skills)]}
        plan = self._plan(scope, vault, package)
        destination = vault / "saved-plan.json"
        reference = sbtd_upgrade.save_plan(plan, destination)
        self.assertEqual(reference["state"]["type"], "file")
        loaded = json.loads(destination.read_text(encoding="utf-8"))
        self.assertEqual(loaded["plan_id"], plan["plan_id"])
        with self.assertRaises(ContractError):
            sbtd_upgrade.save_plan(plan, destination)

    def test_schema_file_validates_engine_documents(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema is not installed in this interpreter")
        schema = json.loads(
            (ROOT / "sbtd-workflow-onboard" / "upgrade.schema.json").read_text(
                encoding="utf-8"
            )
        )
        plan, receipt, _replaced, _agents_file, _vault = self._recovery_batch()
        jsonschema.validate(plan, schema)
        jsonschema.validate(receipt, schema)
        verification = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
        jsonschema.validate(verification, schema)
        recovery_plan = sbtd_upgrade.plan_recovery(plan, receipt)
        jsonschema.validate(recovery_plan, schema)
        recovery_receipt = self._apply_recovery_local(recovery_plan)
        jsonschema.validate(recovery_receipt, schema)
        jsonschema.validate(plan["payload"]["scope"], schema)

    def test_schema_and_engine_refuse_an_absent_agents_goal(self):
        import jsonschema

        plan, _receipt, _skill, _agents, vault = self._recovery_batch()
        schema = json.loads((ROOT / "sbtd-workflow-onboard" / "upgrade.schema.json").read_text(encoding="utf-8"))
        forged = self._forge(plan, lambda payload: next(
            row for row in payload["resources"] if row["kind"] == "agents"
        ).update(desired={"type": "absent", "checksum": None}))
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(forged, schema)
        destination = vault / "invalid-absent-agents.json"
        with self.assertRaises(ContractError) as invalid:
            sbtd_upgrade.save_plan(forged, destination)
        self.assertEqual(invalid.exception.code, "invalid-inventory")
        self.assertFalse(destination.exists())

    def test_historical_plan_and_embedded_recovery_accept_absent_disclosure(self):
        import jsonschema

        schema = json.loads((ROOT / "sbtd-workflow-onboard" / "upgrade.schema.json").read_text(encoding="utf-8"))
        plan, receipt, replaced, agents, vault = self._recovery_batch(historical=True)
        self.assertNotIn("graftRetirement", plan["payload"])
        jsonschema.validate(plan, schema)
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        jsonschema.validate(recovery, schema)
        self.assertEqual(recovery["payload"]["upgrade_plan"], plan)
        self.assertEqual(self._apply_recovery_local(recovery)["status"], "complete")
        self.assertEqual((replaced / "SKILL.md").read_bytes(), b"original bytes\n")
        self.assertFalse(agents.exists())

        for invalid in (None, {}, {"stop": "false"}, {"stop": False, "candidates": {}}):
            with self.subTest(disclosure=invalid):
                malformed = self._forge(plan, lambda payload: payload.update(graftRetirement=invalid))
                embedded = copy.deepcopy(recovery)
                embedded["payload"]["upgrade_plan"] = malformed
                for document in (malformed, embedded):
                    with self.assertRaises(jsonschema.ValidationError):
                        jsonschema.validate(document, schema)
                with self.assertRaises(ContractError) as caught:
                    sbtd_upgrade.save_plan(malformed, vault / "invalid-plan.json")
                self.assertEqual(caught.exception.code, "invalid-document")
                self.assertFalse((vault / "invalid-plan.json").exists())

    def test_public_apply_rejects_untrusted_executor_source(self):
        plan, _receipt, _skill, _agents, vault = self._recovery_batch()
        forged = copy.deepcopy(plan)
        forged["payload"]["baseline"]["source"]["path"] = str(self.base / "attacker-package")
        forged["plan_id"] = sbtd_upgrade._digest(forged["payload"])
        with self.assertRaises(ContractError):
            sbtd_upgrade.apply_upgrade(forged, confirmed=forged["plan_id"])
        self.assertFalse((vault / "self").exists())

    def test_tampered_stage_never_executes(self):
        plan, _receipt, _skill, _agents, vault = self._recovery_batch()
        baseline = plan["payload"]["baseline"]
        stage = sbtd_upgrade._stage_self_package(baseline, vault)
        runner = Path(stage["runner"])
        runner.write_text("raise RuntimeError('untrusted')\n", encoding="utf-8")
        with self.assertRaises(ContractError) as caught:
            sbtd_upgrade._stage_self_package(baseline, vault)
        self.assertEqual(caught.exception.code, "self-stage-conflict")

    def test_rehashed_recovery_cannot_remove_an_unrelated_file(self):
        plan, receipt, _skill, agents, _vault = self._recovery_batch()
        unrelated = agents.parent / "UNRELATED.txt"
        unrelated.write_text("user-owned\n", encoding="utf-8")
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        forged = copy.deepcopy(recovery)
        removal = next(step for step in forged["payload"]["steps"] if step["action"] == "remove")
        removal["target"] = str(unrelated)
        removal["expected_current"] = snapshot(unrelated)
        removal["expected_mechanical"] = snapshot(unrelated)
        forged["recovery_id"] = sbtd_upgrade._digest(forged["payload"])
        with self.assertRaises(ContractError) as caught:
            self._apply_recovery_local(forged)
        self.assertEqual(caught.exception.code, "plan-stale")
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "user-owned\n")
        self.assertTrue(agents.exists())

    def test_failed_but_changed_resource_is_recoverable(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        original_bytes = (target / "SKILL.md").read_bytes()
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                self._skill_fixture(target, "payload/skill-a"),
            ]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)
        with mock.patch("sbtd_migration_files.discard_withdrawn_directory",
                        side_effect=ContractError("write-failed", "injected after publication")):
            receipt = self._apply_local(plan)
        self.assertEqual(receipt["status"], "failed")
        row = self._receipt_rows(receipt)[f"skill@{target}"]
        self.assertTrue(row["mutated"])
        self.assertRegex(row["commit_identity"], r"^[0-9a-f]{64}$")
        (retained,) = receipt["payload"]["failure"]["retained_refs"]
        retained_path = Path(retained["path"])
        self.assertEqual((retained_path / "SKILL.md").read_bytes(), original_bytes)
        self.assertEqual((target / "SKILL.md").read_bytes(), (package / "payload/skill-a/SKILL.md").read_bytes())
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        self.assertEqual(len(recovery["payload"]["steps"]), 1)
        recovered = self._apply_recovery_local(recovery)
        self.assertEqual(recovered["status"], "complete")
        self.assertEqual((target / "SKILL.md").read_bytes(), original_bytes)
        self.assertEqual((retained_path / "SKILL.md").read_bytes(), original_bytes)

    def _persist_legacy_upgrade_installs(self, plan, vault, outcomes):
        plan = self._forge(plan, lambda payload: payload.pop("graftRetirement"))
        plan_id = plan["plan_id"]
        sbtd_upgrade.save_plan(plan, vault / f"upgrade-plan-{plan_id}.json")
        executor = {
            "isolated": False, "runner": str(SCRIPTS / "sbtd_upgrade.py"),
            "package_state": plan["payload"]["baseline"]["source"]["state"],
        }

        def persist(rows, failure=None):
            payload = sbtd_upgrade._receipt_payload(plan_id, plan["payload"], vault, None, 0, rows, failure, executor)
            receipt = sbtd_upgrade._receipt_document(payload, "receipt_id")
            sbtd_upgrade.save_document(Path(receipt["receipt_path"]), receipt, private_root=vault)
            return receipt

        # rc.2 journals have a pre-write checkpoint and intent, but no publication witness.
        pending = [sbtd_upgrade._result_row(row, "pending", None, None, None) for row in plan["payload"]["resources"]]
        persist(pending)
        require_private_directory(vault / "intents", create=True)
        rows = []
        failure = None
        for row in pending:
            target = Path(row["target"])
            intent = {
                "intent_schema": "upgrade-write-intent", "plan_id": plan_id, "resource_id": row["id"],
                **{key: row[key] for key in ("target", "before", "desired", "mechanical_before", "backup_ref")},
                "mechanical_desired": row["desired"], "created_parents": [],
            }
            path = sbtd_upgrade._upgrade_intent_path(vault, plan_id, row)
            sbtd_upgrade.save_document(path, {"schema_version": 1, "payload": intent}, private_root=vault)
            result = outcomes[target]
            reason = "write-failed" if result == "failed" else None
            if reason is not None:
                failure = {"resource_id": row["id"], "code": reason}
            observed = snapshot(target)
            rows.append({
                **row, "result": result, "after": observed, "mechanical_after": observed,
                "mutated": True, "reason": reason,
            })
        return plan, persist(rows, failure)

    def test_recovery_blocks_failed_legacy_outcome_without_publication(self):
        completed = self.base / "completed" / "AGENTS.md"
        failed = self.base / "failed" / "AGENTS.md"
        targets = (completed, failed)
        source = "payload/AGENTS.md"
        content = b"# Aligned rules\n"
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                {"id": f"agents@{target}", "kind": "agents", "source": source, "target": str(target)}
                for target in targets
            ]},
            files={source: content.decode()},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({"schema_version": 1, "agents_targets": list(map(str, targets))}, vault, package)
        for target in targets:
            target.parent.mkdir()
            target.write_bytes(content)
        plan, receipt = self._persist_legacy_upgrade_installs(plan, vault, {
            completed: "succeeded", failed: "failed",
        })

        recovery = sbtd_upgrade.plan_recovery(plan, receipt)["payload"]
        self.assertEqual(recovery["status"], "blocked")
        self.assertEqual({step["target"]: (step["action"], step["status"], step["reason"]) for step in recovery["steps"]}, {
            str(completed): ("remove", "actionable", None),
            str(failed): ("remove", "blocked", "unattributed-outcome"),
        })
        self.assertEqual(failed.read_bytes(), content)

    def test_recovery_requires_publication_for_legacy_reconciled_and_skipped_outcomes(self):
        skills = self._skills_root()
        completed = self.base / "completed" / "AGENTS.md"
        foreign_agents = self.base / "foreign" / "AGENTS.md"
        foreign_skill = skills / "skill-a"
        targets = (completed, foreign_agents, foreign_skill)
        source = "payload/AGENTS.md"
        resources = [
            {"id": f"agents@{target}", "kind": "agents", "source": source, "target": str(target)}
            for target in (completed, foreign_agents)
        ]
        resources.append(self._skill_fixture(foreign_skill, "payload/skill-a"))
        package = self._package(
            fixture={"baseline_id": "b1", "resources": resources},
            files={source: "# Aligned rules\n", "payload/skill-a/SKILL.md": "---\nname: skill-a\n---\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "agents_targets": list(map(str, targets[:2])), "skills_roots": [str(skills)],
        }, vault, package)
        for target in (completed, foreign_agents):
            target.parent.mkdir()
            shutil.copyfile(package / source, target)
        shutil.copytree(package / "payload/skill-a", foreign_skill)
        plan, receipt = self._persist_legacy_upgrade_installs(plan, vault, {
            completed: "succeeded", foreign_agents: "reconciled", foreign_skill: "reconciled",
        })
        live = {target: (target.stat(), snapshot(target)) for target in targets}

        def assert_recovery_blocked(upgrade_receipt):
            before = snapshot(vault)
            recovery = sbtd_upgrade.plan_recovery(plan, upgrade_receipt)
            self.assertEqual(recovery["payload"]["status"], "blocked")
            self.assertEqual({
                step["target"]: (step["action"], step["status"], step["reason"])
                for step in recovery["payload"]["steps"]
            }, {
                str(completed): ("remove", "actionable", None),
                str(foreign_agents): ("remove", "blocked", "unattributed-outcome"),
                str(foreign_skill): ("remove", "blocked", "unattributed-outcome"),
            })
            with self.assertRaises(ContractError) as caught:
                sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
            self.assertEqual(caught.exception.code, "blocked-recovery-step")
            self.assertEqual(snapshot(vault), before)
            for target, (identity, state) in live.items():
                self.assertTrue(os.path.samestat(target.stat(), identity))
                self.assertEqual(snapshot(target), state)

        assert_recovery_blocked(receipt)
        skipped = self._apply_local(plan, receipt=receipt)
        self.assertEqual({row["result"] for row in skipped["payload"]["resources"]}, {"skipped-complete"})
        retried = self._apply_local(plan, receipt=skipped)
        assert_recovery_blocked(retried)

        # A successful row in the vault is not evidence when its chain is missing a link.
        Path(skipped["receipt_path"]).unlink()
        orphaned = sbtd_upgrade.plan_recovery(plan, retried)["payload"]
        self.assertEqual(orphaned["status"], "blocked")
        self.assertEqual({step["target"]: step["reason"] for step in orphaned["steps"]},
                         dict.fromkeys(map(str, targets), "unattributed-outcome"))

    def test_pending_install_without_publication_proof_requires_manual_reconciliation(self):
        import io
        from contextlib import redirect_stdout
        from sbtd_upgrade_cli import run_upgrade

        for kind in ("skill", "agents"):
            with self.subTest(kind=kind):
                if kind == "skill":
                    root = self._skills_root()
                    target = root / "skill-a"
                    resource = self._skill_fixture(target, "payload/skill-a")
                    source, installed = "payload/skill-a/SKILL.md", target / "SKILL.md"
                    scope = {"skills_roots": [str(root)]}
                else:
                    target = self.base / "rules" / "AGENTS.md"
                    source, installed = "payload/AGENTS.md", target
                    resource = {"id": f"agents@{target}", "kind": kind, "source": source, "target": str(target)}
                    scope = {"agents_targets": [str(target)]}
                package = self._package(fixture={"baseline_id": "b1", "resources": [resource]},
                                        files={source: "installed\n"}, name=f"package-{kind}")
                self._register(package)
                vault = self._vault(f"vault-{kind}")
                plan = self._plan({"schema_version": 1, **scope}, vault, package)
                # The public apply stages its executor before entering the local writer.
                sbtd_upgrade._upgrade_execution_stage(plan, vault)
                save = sbtd_upgrade._save_once

                def stop_before_proof(path, document, private_root):
                    if path.name.startswith("commit-intent-"):
                        raise OSError("fixture: publication proof not persisted")
                    return save(path, document, private_root)

                with mock.patch.object(sbtd_upgrade, "_save_once", stop_before_proof), self.assertRaises(ContractError) as halt:
                    self._apply_local(plan)
                checkpoint = Path(halt.exception.details["batch"]["checkpoint"]["path"])
                receipt = json.loads(checkpoint.read_bytes())
                self.assertEqual(receipt["payload"]["resources"][0]["result"], "pending")
                self.assertEqual(installed.read_bytes(), b"installed\n")
                identity, evidence = installed.stat(), snapshot(vault)
                plan_path = vault / f"upgrade-plan-{plan['plan_id']}.json"
                args = types.SimpleNamespace(phase="apply", plan=str(plan_path), receipt=str(checkpoint),
                                             yes=True, confirm_plan=plan["plan_id"], json=True)
                with redirect_stdout(io.StringIO()) as output:
                    code = run_upgrade(args)
                refusal = json.loads(output.getvalue())
                self.assertEqual((code, refusal["status"], refusal["reason"]), (2, "blocked", "state-conflict"))
                self.assertIn("latest receipt and private backup vault", refusal["nextStep"])
                recovery = sbtd_upgrade.plan_recovery(plan, receipt)
                step, = recovery["payload"]["steps"]
                self.assertEqual((step["status"], step["reason"]), ("blocked", "unattributed-outcome"))
                self.assertTrue(os.path.samestat(identity, installed.stat()))
                self.assertEqual(installed.read_bytes(), b"installed\n")
                self.assertEqual(snapshot(vault), evidence)

    def test_install_failure_does_not_claim_foreign_matching_bytes(self):
        for published in (False, True):
            with self.subTest(published=published):
                name = "after" if published else "before"
                target = self.base / name / "AGENTS.md"
                source = "payload/AGENTS.md"
                package = self._package(fixture={"baseline_id": "b1", "resources": [{
                    "id": f"agents@{target}", "kind": "agents", "source": source, "target": str(target),
                }]}, files={source: "installed\n"}, name=f"package-{name}")
                self._register(package)
                vault = self._vault(f"vault-{name}")
                plan = self._plan({"schema_version": 1, "agents_targets": [str(target)]}, vault, package)
                real_install = sbtd_upgrade.install_reference
                foreign = self.base / "foreign"
                foreign.write_bytes(b"installed\n")
                foreign_identity = foreign.stat()

                def foreign_write_then_fail(*args, **kwargs):
                    if published:
                        real_install(*args, **kwargs)
                    foreign.replace(target)
                    raise ContractError("write-failed", "injected install failure", exit_code=3)

                with mock.patch.object(sbtd_upgrade, "install_reference", foreign_write_then_fail):
                    receipt = self._apply_local(plan)
                self.assertEqual(receipt["status"], "failed")
                (row,) = receipt["payload"]["resources"]
                self.assertIsNone(row["mutated"])
                self.assertNotIn("commit_identity", row)
                recovery = sbtd_upgrade.plan_recovery(plan, receipt)
                self.assertEqual(recovery["payload"]["status"], "blocked")
                with self.assertRaises(ContractError):
                    self._apply_recovery_local(recovery)
                self.assertEqual(target.read_bytes(), b"installed\n")
                self.assertTrue(os.path.samestat(foreign_identity, target.stat()))

    def _recovery_with_legacy_restore_intent(self):
        plan, receipt, target, agents, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        steps = recovery["payload"]["steps"]
        step = next(row for row in steps if row["target"] == str(target))
        recovery_id = recovery["recovery_id"]
        carry = sbtd_upgrade._recovery_receipt_payload(
            recovery_id, recovery["payload"], vault, None, 0,
            [sbtd_upgrade._step_row(row, "pending", None) for row in steps], None, {},
        )
        checkpoint = sbtd_upgrade._receipt_document(carry, "recovery_receipt_id")
        sbtd_upgrade.save_document(Path(checkpoint["receipt_path"]), checkpoint, private_root=vault)
        intents = require_private_directory(vault / "intents", create=True)
        path = intents / f"rintent-{recovery_id[:16]}-{step['step_id'][:32]}.json"
        sbtd_upgrade.save_document(path, {
            "schema_version": 1,
            "payload": {
                "intent_schema": "upgrade-recovery-intent",
                "recovery_id": recovery_id,
                **{key: step[key] for key in ("step_id", "target", "action", "expected_current", "restore_state")},
            },
        }, private_root=vault)
        return recovery, checkpoint, step, target, agents, vault

    def test_recovery_resumes_legacy_absent_target_after_restore_intent(self):
        recovery, checkpoint, step, target, agents, _vault = self._recovery_with_legacy_restore_intent()
        sbtd_upgrade.remove_reference(target, step["expected_mechanical"], scope=target.parent)
        self.assertFalse(target.exists())
        retried = self._apply_recovery_local(recovery, receipt=checkpoint)
        self.assertEqual(retried["status"], "complete")
        restored = next(row for row in retried["payload"]["steps"] if row["step_id"] == step["step_id"])
        self.assertEqual(restored["result"], "succeeded")
        self.assertRegex(restored["publication_id"], r"^[0-9a-f]{64}$")
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "original bytes\n")
        self.assertFalse(agents.exists())

    def _assert_new_attempt_preserves_absence(self, expected_result):
        recovery, legacy, step, target, _agents, vault = self._recovery_with_legacy_restore_intent()
        execute = sbtd_upgrade._execute_step

        class InterruptedBeforeWrite(Exception):
            pass

        def stop_at_target(current, *args, **kwargs):
            if current["step_id"] == step["step_id"]:
                if expected_result == "pending":
                    raise InterruptedBeforeWrite
                raise OSError("fixture: restore unavailable")
            return execute(current, *args, **kwargs)

        with mock.patch.object(sbtd_upgrade, "_execute_step", stop_at_target):
            if expected_result == "pending":
                with self.assertRaises(InterruptedBeforeWrite):
                    self._apply_recovery_local(recovery, receipt=legacy)
                receipts = (json.loads(path.read_bytes()) for path in vault.glob("upgrade-recovery-receipt-*.json"))
                current = max(receipts, key=lambda item: item["payload"]["sequence"])
            else:
                current = self._apply_recovery_local(recovery, receipt=legacy)
        row = next(item for item in current["payload"]["steps"] if item["step_id"] == step["step_id"])
        self.assertEqual(row["result"], expected_result)
        self.assertIn("attempt_id", row)
        self.assertNotIn("publication_id", row)
        target.rename(self.base / "set-aside-by-operator")
        before = snapshot(vault)
        with self.assertRaises(ContractError) as denied:
            self._apply_recovery_local(recovery, receipt=current)
        self.assertEqual(denied.exception.code, "plan-stale")
        self.assertFalse(target.exists())
        self.assertEqual(snapshot(vault), before)

    def test_pending_recovery_does_not_use_legacy_restore_intent(self):
        self._assert_new_attempt_preserves_absence("pending")

    def test_failed_recovery_does_not_use_legacy_restore_intent(self):
        self._assert_new_attempt_preserves_absence("failed")

    def test_recovery_refuses_absence_after_foreign_delete(self):
        plan, receipt, _target, agents, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        remove = sbtd_upgrade.remove_reference

        def foreign_delete(path, expected, **options):
            if path == agents:
                path.unlink()
                raise ContractError("state-conflict", "fixture removed the target before native withdrawal")
            return remove(path, expected, **options)

        with mock.patch.object(sbtd_upgrade, "remove_reference", foreign_delete):
            first = self._apply_recovery_local(recovery)
        row = next(row for row in first["payload"]["steps"] if row["target"] == str(agents))
        self.assertEqual(row["result"], "failed")
        self.assertNotIn("publication_id", row)
        self.assertFalse(agents.exists())
        before = snapshot(vault)
        with self.assertRaises(ContractError) as denied:
            self._apply_recovery_local(recovery, receipt=first)
        self.assertEqual(denied.exception.code, "plan-stale")
        self.assertEqual(snapshot(vault), before)

    def test_recovery_refuses_legacy_terminal_outcomes_without_witnesses(self):
        plan, receipt, _target, _agents, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        first = self._apply_recovery_local(recovery)
        legacy = copy.deepcopy(first["payload"])
        legacy.update(sequence=legacy["sequence"] + 1, previous_receipt_id=first["recovery_receipt_id"])
        for row in legacy["steps"]:
            row.pop("publication_id")
            row.pop("attempt_id")
        checkpoint = sbtd_upgrade._receipt_document(legacy, "recovery_receipt_id")
        sbtd_upgrade.save_document(Path(checkpoint["receipt_path"]), checkpoint, private_root=vault)
        before = snapshot(vault)
        with self.assertRaises(ContractError) as denied:
            self._apply_recovery_local(recovery, receipt=checkpoint)
        self.assertEqual(denied.exception.code, "plan-stale")
        self.assertEqual(snapshot(vault), before)

    def test_joint_inherited_provider_write_is_refused_before_mutations(self):
        skills = self._skills_root()
        provider = skills / "provider"
        consumer = skills / "consumer"
        dependency = provider / "SKILL.md"
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                self._skill_fixture(provider, "payload/provider"),
                self._skill_fixture(consumer, "payload/consumer", details={
                    "effective_inputs": [{"path": str(dependency), "state": snapshot(dependency)}],
                }),
            ]},
            files={"payload/provider/SKILL.md": "provider\n", "payload/consumer/SKILL.md": "consumer\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({"schema_version": 1, "skills_roots": [str(skills)]}, vault, package)
        with self.assertRaises(ContractError) as caught:
            self._apply_local(plan)
        self.assertEqual(caught.exception.code, "inherited-dependency-conflict")
        self.assertFalse(provider.exists())
        self.assertFalse(consumer.exists())
        self.assertFalse((vault / "originals").exists())

    def test_recovery_directly_uses_interrupted_intent(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(target, "payload/skill-a")]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)
        real_save = sbtd_upgrade.save_document

        def fail_after_write(path, document, *, private_root):
            if Path(path).name.startswith("upgrade-receipt-") and any(
                row["result"] == "succeeded" for row in document["payload"]["resources"]
            ):
                raise ContractError("write-failed", "injected receipt interruption", exit_code=3)
            return real_save(path, document, private_root=private_root)

        with mock.patch.object(sbtd_upgrade, "save_document", fail_after_write), self.assertRaises(ContractError):
            self._apply_local(plan)
        initial = json.loads(next(vault.glob("upgrade-receipt-*.json")).read_text(encoding="utf-8"))
        recovery = sbtd_upgrade.plan_recovery(plan, initial)
        recovered = self._apply_recovery_local(recovery)
        self.assertEqual(recovered["status"], "complete")
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "original\n")
        retry = self._apply_recovery_local(recovery, receipt=recovered)
        self.assertEqual(retry["status"], "complete")
        self.assertEqual(retry["payload"]["steps"][0]["result"], "skipped-complete")

    def test_late_user_drift_is_not_attributed_as_an_engine_write(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(target, "payload/skill-a")]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)

        def concurrent_edit(*args, **kwargs):
            (target / "SKILL.md").write_text("late user edit\n", encoding="utf-8")
            raise ContractError("state-conflict", "injected pre-write drift")

        with mock.patch.object(sbtd_upgrade, "_write_resource", concurrent_edit):
            failed = self._apply_local(plan)
        row = self._receipt_rows(failed)[f"skill@{target}"]
        self.assertFalse(row["mutated"])
        recovery = sbtd_upgrade.plan_recovery(plan, failed)
        self.assertEqual(recovery["payload"]["steps"], [])
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "late user edit\n")

    def test_unknown_partial_outcome_preserves_user_additions(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(target, "payload/skill-a")]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)
        real_install = sbtd_upgrade.install_reference

        def concurrent_post_commit(*args, **kwargs):
            real_install(*args, **kwargs)
            (target / "user-created.txt").write_text("do not lose\n", encoding="utf-8")
            raise ContractError("write-failed", "injected uncertain outcome", exit_code=3)

        with mock.patch.object(sbtd_upgrade, "install_reference", concurrent_post_commit):
            failed = self._apply_local(plan)
        row = self._receipt_rows(failed)[f"skill@{target}"]
        self.assertIsNone(row["mutated"])
        recovery = sbtd_upgrade.plan_recovery(plan, failed)
        self.assertEqual(recovery["payload"]["status"], "blocked")
        self.assertEqual(recovery["payload"]["steps"][0]["reason"], "unattributed-outcome")
        with self.assertRaises(ContractError):
            self._apply_recovery_local(recovery)
        self.assertEqual((target / "user-created.txt").read_text(encoding="utf-8"), "do not lose\n")
        forged = copy.deepcopy(recovery)
        forged["payload"]["status"] = "planned"
        for step in forged["payload"]["steps"]:
            step["status"] = "actionable"
        forged["recovery_id"] = sbtd_upgrade._digest(forged["payload"])
        with self.assertRaises(ContractError) as denied:
            self._apply_recovery_local(forged)
        self.assertEqual(denied.exception.code, "plan-stale")
        self.assertEqual((target / "user-created.txt").read_text(encoding="utf-8"), "do not lose\n")


    def test_recovery_rejects_a_separately_changed_trusted_package(self):
        plan, receipt, target, _agents, _vault = self._recovery_batch()
        source = Path(plan["payload"]["baseline"]["source"]["path"])
        (source / "payload/skill-a/SKILL.md").write_text("different package generation\n", encoding="utf-8")
        with self.assertRaises(ContractError) as stale:
            sbtd_upgrade.plan_recovery(plan, receipt)
        self.assertEqual(stale.exception.code, "source-stale")
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "new bytes\n")

    def test_equivalent_installed_package_retries_and_recovers_relocated_plan(self):
        plan, receipt, replaced, agents_file, _vault = self._recovery_batch()
        original = Path(plan["payload"]["baseline"]["source"]["path"])
        installed = self.base / "installed-onboard"
        shutil.copytree(original, installed)
        self._register(installed)
        shutil.rmtree(original)
        self.assertFalse(original.exists())
        retry = sbtd_upgrade.apply_upgrade(
            plan, confirmed=plan["plan_id"], receipt=receipt
        )
        self.assertEqual(retry["payload"]["status"], "complete")
        rows = self._receipt_rows(retry)
        self.assertEqual(rows[f"skill@{replaced}"]["result"], "skipped-complete")
        self.assertEqual(rows[f"agents@{agents_file}"]["result"], "skipped-complete")
        recovery = sbtd_upgrade.plan_recovery(plan, retry)
        self.assertEqual(recovery["payload"]["status"], "planned")
        recovered = sbtd_upgrade.apply_recovery(
            recovery, confirmed=recovery["recovery_id"]
        )
        self.assertEqual(recovered["payload"]["status"], "complete")
        self.assertEqual(
            (replaced / "SKILL.md").read_text(encoding="utf-8"),
            "original bytes\n",
        )
        self.assertFalse(agents_file.exists())
        self.assertTrue(agents_file.parent.is_dir())


    def test_generated_cache_retry_skips_without_adopting_cache_ownership(self):
        skills = self._skills_root()
        target = skills / "skill-a"
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(target, "payload/skill-a")]},
            files={"payload/skill-a/SKILL.md": "baseline\n"},
        )
        self._register(package)
        real_inventory = self._real_module("sbtd_upgrade_inventory")
        inventory = sys.modules["sbtd_upgrade_inventory"]
        inventory.payload_directory_state = real_inventory.payload_directory_state
        inventory.payload_file_state = real_inventory.payload_file_state
        vault = self._vault()
        plan = self._plan({"schema_version": 1, "skills_roots": [str(skills)]}, vault, package)
        first = self._apply_local(plan)
        before = self._receipt_rows(first)[f"skill@{target}"]["mechanical_after"]
        cache = target / "__pycache__"
        cache.mkdir()
        (cache / "generated.pyc").write_bytes(b"generated cache")
        retried = self._apply_local(plan, receipt=first)
        row = self._receipt_rows(retried)[f"skill@{target}"]
        self.assertEqual(row["result"], "skipped-complete")
        self.assertEqual(row["mechanical_after"], before)
        self.assertNotEqual(snapshot(target), before)
        recovery = sbtd_upgrade.plan_recovery(plan, retried)
        self.assertEqual(recovery["payload"]["status"], "blocked")
        self.assertEqual(recovery["payload"]["steps"][0]["reason"], "live-drift")
        self.assertTrue((cache / "generated.pyc").exists())

    def test_concurrently_created_parent_is_never_retired(self):
        parent = self.base / "concurrent-home"
        target = parent / "AGENTS.md"
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [{
                "id": f"agents@{target}", "kind": "agents", "source": "payload/AGENTS.md",
                "target": str(target),
            }]},
            files={"payload/AGENTS.md": "managed\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({"schema_version": 1, "agents_targets": [str(target)]}, vault, package)
        real_create = sbtd_upgrade._ensure_parent_directories

        def user_creates_first(path):
            parent.mkdir()
            return real_create(path)

        with mock.patch.object(sbtd_upgrade, "_ensure_parent_directories", user_creates_first):
            receipt = self._apply_local(plan)
        self.assertEqual(self._receipt_rows(receipt)[f"agents@{target}"]["created_parents"], [])
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        self._apply_recovery_local(recovery)
        self.assertFalse(target.exists())
        self.assertTrue(parent.is_dir())

    def test_removed_mcp_neither_writes_nor_blocks_unrelated_skill(self):
        for stale in (False, True):
            with self.subTest(stale=stale):
                skills = self._skills_root(f"skills-{stale}")
                onboard = skills / "sbtd-workflow-onboard"
                other = skills / "other"
                home = self.base / f"home-{stale}"
                home.mkdir()
                config = home / "config.json"
                if stale:
                    onboard.mkdir()
                    (onboard / "SKILL.md").write_text("customized\n", encoding="utf-8")
                package = self._package(
                    name=f"pkg-{stale}",
                    fixture={"baseline_id": "b1", "resources": [
                        self._skill_fixture(onboard, "payload/onboard"),
                        self._skill_fixture(other, "payload/other"),
                    ], "host_resources": [{
                        "id": f"mcp@{config}", "kind": "mcp", "host": "codex",
                        "target": str(config), "content": "managed/config.json",
                    }]},
                    files={
                        "payload/onboard/SKILL.md": "managed onboard\n",
                        "payload/onboard/scripts/sbtd_graft_entry.py": "entry\n",
                        "payload/other/SKILL.md": "other\n",
                        "managed/config.json": '{"managed":true}',
                    },
                )
                self._register(package)
                provider = sys.modules["sbtd_upgrade_hosts"]
                real_build = provider.build_host_resources

                def with_dependency(scope, *, package_root=None, completed_targets=(), real_build=real_build, package=package, onboard=onboard):
                    rows = real_build(scope, package_root=package_root, completed_targets=completed_targets)
                    for row in rows:
                        source = package / "payload/onboard"
                        row["host"]["onboard_root"] = str(onboard)
                        row["details"]["onboard_payload_digest"] = snapshot(source)["checksum"]
                        row["details"]["launcher"] = {
                            "path": str(onboard / "scripts/sbtd_graft_entry.py"),
                            "state": snapshot(onboard / "scripts/sbtd_graft_entry.py"),
                            "desired": snapshot(source / "scripts/sbtd_graft_entry.py"),
                        }
                    return rows

                scope = {
                    "schema_version": 1, "skills_roots": [str(skills)],
                    "decisions": {str(onboard): "preserve"},
                    "hosts": [{
                        "id": "codex", "platform": "codex", "config_home": str(home),
                        "config": str(config), "onboard_root": str(onboard),
                        "skills_roots": [str(skills)], "project_roots": [],
                        "runtime": {"python": "/usr/bin/python3", "node": "/usr/bin/node", "cli": "/usr/bin/graft"},
                    }],
                }
                vault = self._vault(f"vault-{stale}")
                with mock.patch.object(provider, "build_host_resources", with_dependency):
                    plan = self._plan(scope, vault, package)
                    self.assertFalse(any(row["kind"] == "mcp" for row in plan["payload"]["resources"]))
                    receipt = self._apply_local(plan)
                self.assertEqual(receipt["payload"]["status"], "complete")
                self.assertEqual((other / "SKILL.md").read_text(encoding="utf-8"), "other\n")
                self.assertFalse(config.exists())
                if stale:
                    self.assertEqual((onboard / "SKILL.md").read_text(encoding="utf-8"), "customized\n")
                else:
                    self.assertFalse(onboard.exists())

    def test_real_codex_current_config_cannot_be_forged_into_replace(self):
        skills = self._skills_root()
        current = skills / "skill-a"
        current.mkdir()
        (current / "SKILL.md").write_bytes(b"same\n")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(current, "payload/skill-a")]},
            files={
                "payload/skill-a/SKILL.md": "same\n",
                "SKILL.md": "---\nname: sbtd-workflow-onboard\n---\n",
                "scripts/README": "launcher is not a required installed asset\n",
            },
        )
        self._register(package)
        real_inventory = self._real_module("sbtd_upgrade_inventory")
        sys.modules["sbtd_upgrade_inventory"]._payload_scan = real_inventory._payload_scan
        real_hosts = self._real_module("sbtd_upgrade_hosts")
        sys.modules["sbtd_upgrade_hosts"] = real_hosts
        home = self.base / "codex-home"
        home.mkdir()
        config = home / "config.toml"
        runtime = self.base / "runtime"
        runtime.mkdir()
        for name in ("python", "node", "graft"):
            (runtime / name).write_text("fixture executable\n", encoding="utf-8")
        host = {
            "id": "codex", "platform": "codex", "config_home": str(home),
            "config": str(config), "onboard_root": str(package),
            "skills_roots": [], "project_roots": [],
            "runtime": {"python": str(runtime / "python"), "node": str(runtime / "node"), "cli": str(runtime / "graft")},
        }
        scope = {"schema_version": 1, "skills_roots": [str(skills)], "hosts": [host]}
        self.assertEqual(real_hosts.build_host_resources(scope, package_root=package), [])
        self.assertFalse(config.exists())
        vault = self._vault()
        plan = self._plan(scope, vault, package)
        self.assertFalse(any(row["kind"] == "mcp" for row in plan["payload"]["resources"]))
        self.assertIn("graftRetirement", plan["payload"])
        self.assertFalse(plan["payload"]["graftRetirement"]["stop"])

    def test_noncanonical_codex_scope_fails_before_any_upgrade_write(self):
        agents_target = self.base / "global" / "AGENTS.md"
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [{
                "id": f"agents@{agents_target}", "kind": "agents",
                "source": "payload/AGENTS.md", "target": str(agents_target),
            }]},
            files={"payload/AGENTS.md": "managed\n"},
        )
        self._register(package)
        sys.modules["sbtd_upgrade_hosts"] = self._real_module("sbtd_upgrade_hosts")
        home = self.base / "codex-home"
        home.mkdir()
        project = self.base / "selected-project"
        project.mkdir()
        scope = {
            "schema_version": 1, "agents_targets": [str(agents_target)],
            "hosts": [{
                "id": "codex", "platform": "codex", "config_home": str(home),
                "config": str(home / "config.toml"), "skills_roots": [],
                "project_roots": [str(project)], "runtime": {"python": None, "node": None, "cli": None},
            }],
        }
        vault = self._vault()
        plan = self._plan(scope, vault, package)
        scope["hosts"][0]["config"] = str(home / "unselected.toml")
        with self.assertRaises(ContractError) as planning:
            self._plan(scope, vault, package)
        self.assertEqual(planning.exception.code, "scope-conflict")
        forged = self._forge(plan, lambda payload: payload.update(scope=scope))
        with self.assertRaises(ContractError) as applying:
            sbtd_upgrade.apply_upgrade(forged, confirmed=forged["plan_id"])
        self.assertEqual(applying.exception.code, "scope-conflict")
        self.assertFalse(agents_target.parent.exists())
        self.assertEqual(list(vault.iterdir()), [])

    def test_nullable_host_runtime_scope_and_plan_match_schema(self):
        import jsonschema
        skills = self._skills_root()
        current = skills / "skill-a"
        current.mkdir()
        (current / "SKILL.md").write_bytes(b"same\n")
        home = self.base / "home"
        home.mkdir()
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(current, "payload/skill-a")]},
            files={"payload/skill-a/SKILL.md": "same\n"},
        )
        self._register(package)
        scope = {
            "schema_version": 1, "skills_roots": [str(skills)],
            "hosts": [{
                "id": "codex", "platform": "codex", "config_home": str(home),
                "config": str(home / "config.toml"), "onboard_root": str(package),
                "skills_roots": [], "project_roots": [],
                "runtime": {"python": None, "node": None, "cli": None},
            }],
        }
        schema = json.loads((ROOT / "sbtd-workflow-onboard/upgrade.schema.json").read_text(encoding="utf-8"))
        jsonschema.validate(scope, schema)
        plan = self._plan(scope, self._vault(), package)
        jsonschema.validate(plan, schema)

    def test_requested_probe_incomplete_evidence_cannot_pass(self):
        skills = self._skills_root()
        current = skills / "skill-a"
        current.mkdir()
        (current / "SKILL.md").write_bytes(b"same\n")
        home = self.base / "home"
        home.mkdir()
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(current, "payload/skill-a")]},
            files={"payload/skill-a/SKILL.md": "same\n"},
        )
        self._register(package)
        scope = {
            "schema_version": 1, "skills_roots": [str(skills)],
            "hosts": [{
                "id": "codex", "platform": "codex", "config_home": str(home),
                "config": str(home / "config.toml"), "onboard_root": str(package),
                "skills_roots": [], "project_roots": [],
                "runtime": {"python": None, "node": None, "cli": None},
            }],
        }
        plan = self._plan(scope, self._vault(), package)
        report = {
            "hosts": [{"id": "codex", "platform": "codex", "applicability": "supported",
                       "disk": {"status": "aligned", "decision": "keep"},
                       "runtime": {"status": "unavailable"},
                       "host": {"status": "unverified"}, "legacy": {"status": "none"}}],
            "shell_profiles": [],
        }
        provider = sys.modules["sbtd_upgrade_hosts"]
        with mock.patch.object(provider, "verify_hosts", return_value=report):
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, probe=False)["status"], "aligned")
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, probe=True)["status"], "blocked")
        absent = {"hosts": [], "shell_profiles": []}
        with mock.patch.object(provider, "verify_hosts", return_value=absent):
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, probe=True)["status"], "blocked")

    def test_probe_ignores_unrequested_live_reload_but_requires_skills_and_shell(self):
        verified = {"status": "verified"}
        report = {
            "hosts": [{
                "id": "codex", "applicability": "supported",
                "disk": {"status": "aligned"}, "runtime": verified,
                "host": {"status": "unverified", "live_reload": {"status": "unsupported"},
                         "checks": {key: dict(verified) for key in ("binding", "protocol", "host_load", "skills")}},
            }],
            "shell_profiles": [{
                "path": "/selected/profile", "applicability": "supported",
                "disk": {"status": "aligned"}, "runtime": {"status": "not-applicable"},
                "host": {"status": "verified", "checks": {"command_resolution": dict(verified)}},
            }],
        }
        self.assertIsNone(sbtd_upgrade._host_verdict(report, probe=True)[0])
        report["hosts"][0]["host"]["checks"]["skills"] = {"status": "unavailable"}
        self.assertEqual(sbtd_upgrade._host_verdict(report, probe=True)[0], "blocked")
        report["hosts"][0]["host"]["checks"]["skills"] = {"status": "failed"}
        self.assertEqual(sbtd_upgrade._host_verdict(report, probe=True)[0], "drift")
        completed = report["hosts"][0]["host"]
        report["hosts"][0]["host"] = {"status": "verified"}
        self.assertEqual(sbtd_upgrade._host_verdict(report, probe=True)[0], "blocked")
        report["hosts"][0]["host"] = completed
        report["hosts"][0]["host"]["checks"]["skills"] = {"status": "not-applicable"}
        self.assertEqual(sbtd_upgrade._host_verdict(report, probe=True)[0], "blocked")
        report["hosts"][0]["host"]["checks"]["skills"] = dict(verified)
        report["shell_profiles"][0]["host"]["checks"]["command_resolution"] = {"status": "unavailable"}
        self.assertEqual(sbtd_upgrade._host_verdict(report, probe=True)[0], "blocked")
        unsupported = {"hosts": [{"id": "claude", "applicability": "unsupported",
                                  "disk": {"status": "not-applicable"}, "host": {"status": "not-applicable"}}]}
        self.assertIsNone(sbtd_upgrade._host_verdict(unsupported, probe=True)[0])

    # -- review regressions: R02/R03/R05/R16/R17 ------------------------------

    @unittest.skipIf(os.name == "nt", "POSIX symlink scenario")
    def test_parent_preflight_ignores_unselected_sibling_links(self):
        """R05: apply preflight lstats only parent components, never the tree."""
        skills = self._skills_root()
        target = skills / "AGENTS.md"
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        (skills / "unselected-link").symlink_to(elsewhere, target_is_directory=True)
        (skills / "dangling-link").symlink_to(self.base / "missing-target")
        nested = skills / "nested"
        nested.mkdir()
        (nested / "deep-link").symlink_to(elsewhere, target_is_directory=True)
        if hasattr(os, "mkfifo"):
            os.mkfifo(skills / "unselected-fifo")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [{
                    "id": f"agents@{target}",
                    "kind": "agents",
                    "source": "payload/AGENTS.global.md",
                    "target": str(target),
                }],
            },
            files={"payload/AGENTS.global.md": "# agents\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({"schema_version": 1, "agents_targets": [str(target)]}, vault, package)
        receipt = self._apply_local(plan)
        self.assertEqual(receipt["payload"]["status"], "complete")
        self.assertEqual(target.read_text(encoding="utf-8"), "# agents\n")
        # Unselected siblings are never read or disturbed.
        self.assertTrue((skills / "unselected-link").is_symlink())
        self.assertTrue((skills / "dangling-link").is_symlink())
        self.assertTrue((nested / "deep-link").is_symlink())

    @unittest.skipIf(os.name == "nt", "POSIX symlink scenario")
    def test_parent_preflight_refuses_linked_parents(self):
        """R05: a linked parent component itself is still refused."""
        real = self.base / "real"
        real.mkdir()
        (real / "sub").mkdir()
        link = self.base / "link"
        link.symlink_to(real, target_is_directory=True)
        for target in (
            link / "AGENTS.md",
            link / "sub" / "AGENTS.md",
            link / "missing" / "AGENTS.md",
        ):
            with self.subTest(target=str(target)):
                with self.assertRaises(ContractError) as caught:
                    sbtd_upgrade._missing_parents(target)
                self.assertEqual(caught.exception.code, "unsafe-path")

    def test_parent_preflight_refuses_file_parent(self):
        """R05: an existing parent that is a regular file is refused."""
        blocker = self.base / "blocker"
        blocker.write_text("x\n", encoding="utf-8")
        with self.assertRaises(ContractError) as caught:
            sbtd_upgrade._missing_parents(blocker / "AGENTS.md")
        self.assertEqual(caught.exception.code, "unsafe-path")

    def test_host_verdict_blocked_outranks_drift(self):
        """R17: one blocked domain is never hidden by another domain's drift."""
        report = {
            "hosts": [
                {"id": "blocked-host", "disk": {"status": "blocked"}},
                {"id": "drift-host", "disk": {"status": "missing"}},
            ]
        }
        verdict, exceptions = sbtd_upgrade._host_verdict(report)
        self.assertEqual(verdict, "blocked")
        self.assertEqual(exceptions, [])
        profiles = {
            "shell_profiles": [
                {"path": "/p", "disk": {"status": "blocked"}},
                {"path": "/q", "disk": {"status": "drifted"}},
            ]
        }
        self.assertEqual(sbtd_upgrade._host_verdict(profiles)[0], "blocked")
        drift_only = {"hosts": [{"id": "d", "disk": {"status": "drifted"}}]}
        self.assertEqual(sbtd_upgrade._host_verdict(drift_only)[0], "drift")

    def test_verify_status_blocked_outranks_skill_drift(self):
        """R17: aggregate verify keeps blocked over drift with per-domain evidence."""
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                self._skill_fixture(target, "payload/skill-a"),
            ]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)
        receipt = self._apply_local(plan)
        (target / "SKILL.md").write_text("user drift\n", encoding="utf-8")
        report = {
            "hosts": [
                {"id": "blocked-host", "disk": {"status": "blocked"}},
                {"id": "drift-host", "disk": {"status": "missing"}},
            ],
            "shell_profiles": [],
        }
        provider = sys.modules["sbtd_upgrade_hosts"]
        with mock.patch.object(provider, "verify_hosts", return_value=report):
            verification = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
        self.assertEqual(verification["status"], "blocked")
        rows = {row["id"]: row for row in verification["payload"]["resources"]}
        self.assertEqual(rows[f"skill@{target}"]["result"], "drift")

    def test_plan_seals_canonical_platform_and_probe_requires_reported_host(self):
        """R16: the oh-my-pi alias is sealed as canonical omp for every layer."""
        skills = self._skills_root()
        current = skills / "skill-a"
        current.mkdir()
        (current / "SKILL.md").write_bytes(b"same\n")
        home = self.base / "home"
        home.mkdir()
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [self._skill_fixture(current, "payload/skill-a")],
            },
            files={"payload/skill-a/SKILL.md": "same\n"},
        )
        self._register(package)
        scope = {
            "schema_version": 1, "skills_roots": [str(skills)],
            "hosts": [{
                "id": "omp-box", "platform": "oh-my-pi", "config_home": str(home),
                "config": str(home / "omp.json"), "onboard_root": str(package),
                "skills_roots": [], "project_roots": [],
                "runtime": {"python": None, "node": None, "cli": None},
            }],
        }
        plan = self._plan(scope, self._vault(), package)
        self.assertEqual(plan["payload"]["scope"]["hosts"][0]["platform"], "omp")
        verified = {"status": "verified"}
        report = {
            "hosts": [{
                "id": "omp-box", "platform": "omp", "applicability": "supported",
                "disk": {"status": "aligned", "decision": "keep"},
                "runtime": verified,
                "host": {"status": "verified", "checks": {
                    key: dict(verified)
                    for key in ("binding", "protocol", "host_load", "skills")
                }},
                "legacy": {"status": "none"},
            }],
            "shell_profiles": [],
        }
        provider = sys.modules["sbtd_upgrade_hosts"]
        with mock.patch.object(provider, "verify_hosts", return_value=report):
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, probe=True)["status"], "aligned")
        with mock.patch.object(
            provider, "verify_hosts", return_value={"hosts": [], "shell_profiles": []}
        ):
            self.assertEqual(sbtd_upgrade.verify_upgrade(plan, probe=True)["status"], "blocked")


    def test_preserve_decision_missing_host_config_still_installs(self):
        """R03 retained contract: preserve on a missing selected host config
        cannot keep it absent — the plan stays install and apply creates the
        valid rendered config."""
        import tomllib
        skills = self._skills_root()
        current = skills / "skill-a"
        current.mkdir()
        (current / "SKILL.md").write_bytes(b"same\n")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [self._skill_fixture(current, "payload/skill-a")]},
            files={
                "payload/skill-a/SKILL.md": "same\n",
                "SKILL.md": "---\nname: sbtd-workflow-onboard\n---\n",
                "scripts/README": "launcher is not a required installed asset\n",
            },
        )
        self._register(package)
        real_inventory = self._real_module("sbtd_upgrade_inventory")
        fixture_inventory = sys.modules["sbtd_upgrade_inventory"]
        fixture_inventory._payload_scan = real_inventory._payload_scan
        fixture_inventory.payload_directory_state = real_inventory.payload_directory_state
        fixture_inventory.payload_file_state = real_inventory.payload_file_state
        real_hosts = self._real_module("sbtd_upgrade_hosts")
        sys.modules["sbtd_upgrade_hosts"] = real_hosts
        home = self.base / "codex-home"
        home.mkdir()
        config = home / "config.toml"
        runtime = self.base / "runtime"
        runtime.mkdir()
        for name in ("python", "node", "graft"):
            (runtime / name).write_text("fixture executable\n", encoding="utf-8")
        host = {
            "id": "codex", "platform": "codex", "config_home": str(home),
            "config": str(config), "onboard_root": str(package),
            "skills_roots": [], "project_roots": [],
            "runtime": {"python": str(runtime / "python"), "node": str(runtime / "node"), "cli": str(runtime / "graft")},
        }
        scope = {
            "schema_version": 1, "skills_roots": [str(skills)], "hosts": [host],
            "decisions": {str(config): "preserve"},
        }
        self.assertEqual(real_hosts.build_host_resources(scope, package_root=package), [])
        vault = self._vault()
        plan = self._plan(scope, vault, package)
        self.assertFalse(any(row["kind"] == "mcp" for row in plan["payload"]["resources"]))
        self.assertFalse(config.exists())
        self.assertFalse(plan["payload"]["graftRetirement"]["stop"])

    def test_post_write_persistence_failure_binds_batch_checkpoint(self):
        """R02: a post-mutation persistence failure keeps batch recovery evidence."""
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                self._skill_fixture(target, "payload/skill-a"),
            ]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)
        desired = plan["payload"]["resources"][0]["desired"]
        real_save = sbtd_upgrade._save_once

        def fail_final_receipt(path, document, vault_arg):
            if Path(path).name.startswith("upgrade-receipt-") and any(
                row.get("result") == "succeeded"
                for row in document["payload"]["resources"]
            ):
                raise OSError("injected receipt persistence failure")
            return real_save(path, document, vault_arg)

        with (
            mock.patch.object(sbtd_upgrade, "_save_once", fail_final_receipt),
            self.assertRaises(ContractError) as caught,
        ):
            self._apply_local(plan)
        error = caught.exception
        self.assertEqual(error.code, "write-failed")
        self.assertEqual(error.exit_code, 3)
        batch = (error.details or {}).get("batch")
        self.assertIsNotNone(batch)
        self.assertEqual(batch["phase"], "upgrade")
        self.assertEqual(batch["plan_id"], plan["plan_id"])
        self.assertEqual(batch["backup_root"], str(vault))
        persisted = list(vault.glob("upgrade-receipt-*.json"))
        self.assertEqual(len(persisted), 1)
        checkpoint = batch["checkpoint"]
        self.assertEqual(checkpoint["path"], str(persisted[0]))
        # The bound checkpoint is evidence, never this attempt's success.
        self.assertNotEqual(checkpoint["status"], "complete")
        self.assertEqual(batch["mutation"]["state"], "measured")
        measured = {row["id"]: row for row in batch["mutation"]["resources"]}
        self.assertEqual(measured[f"skill@{target}"]["after"], desired)
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "replacement\n")

    @unittest.skipIf(os.name == "nt", "POSIX symlink scenario")
    def test_post_write_persistence_failure_reports_unknown_mutation(self):
        """R02: an unmeasurable post-mutation state is reported as unknown."""
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                self._skill_fixture(target, "payload/skill-a"),
            ]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)
        real_save = sbtd_upgrade._save_once

        def fail_and_poison(path, document, vault_arg):
            if Path(path).name.startswith("upgrade-receipt-") and any(
                row.get("result") == "succeeded"
                for row in document["payload"]["resources"]
            ):
                (target / "unselected-link").symlink_to(skills)
                raise OSError("injected receipt persistence failure")
            return real_save(path, document, vault_arg)

        with (
            mock.patch.object(sbtd_upgrade, "_save_once", fail_and_poison),
            self.assertRaises(ContractError) as caught,
        ):
            self._apply_local(plan)
        batch = (caught.exception.details or {}).get("batch")
        self.assertIsNotNone(batch)
        self.assertEqual(batch["mutation"]["state"], "unknown")
        measured = {row["id"]: row for row in batch["mutation"]["resources"]}
        self.assertIsNone(measured[f"skill@{target}"]["after"])

    def test_isolated_crash_after_intent_binds_checkpoint_and_mutation(self):
        """R02: an executor crash after intents binds checkpoint plus mutation."""
        skills = self._skills_root()
        target_a = skills / "skill-a"
        target_b = skills / "skill-b"
        for target, text in ((target_a, "old a\n"), (target_b, "old b\n")):
            target.mkdir()
            (target / "SKILL.md").write_text(text, encoding="utf-8")
        package = self._package(
            fixture={
                "baseline_id": "b1",
                "resources": [
                    self._skill_fixture(target_a, "payload/skill-a"),
                    self._skill_fixture(target_b, "payload/skill-b"),
                ],
            },
            files={
                "payload/skill-a/SKILL.md": "new a\n",
                "payload/skill-b/SKILL.md": "new b\n",
            },
        )
        self._register(package)
        vault = self._vault()
        scope = {
            "schema_version": 1,
            "skills_roots": [str(skills)],
            "decisions": {str(target_a): "replace", str(target_b): "replace"},
        }
        plan = self._plan(scope, vault, package)
        sealed = {row["id"]: row for row in plan["payload"]["resources"]}
        real_install = sbtd_upgrade.install_reference

        def failing_install(source_ref, target, expected, **options):
            if Path(target).name == "skill-b":
                raise ContractError("write-failed", "injected write failure", exit_code=3)
            return real_install(source_ref, target, expected, **options)

        with mock.patch.object(sbtd_upgrade, "install_reference", failing_install):
            receipt = self._apply_local(plan)
        self.assertEqual(receipt["payload"]["status"], "partial")
        crash = ContractError(
            "self-upgrade-failed",
            "the isolated upgrade executor failed without a contract error",
            exit_code=3,
        )
        with (
            mock.patch.object(sbtd_upgrade, "_run_isolated", side_effect=crash),
            self.assertRaises(ContractError) as caught,
        ):
            sbtd_upgrade.apply_upgrade(
                plan, confirmed=plan["plan_id"], receipt=receipt
            )
        error = caught.exception
        self.assertEqual(error.code, "self-upgrade-failed")
        self.assertEqual(error.exit_code, 3)
        batch = (error.details or {}).get("batch")
        self.assertIsNotNone(batch)
        self.assertEqual(batch["checkpoint"]["receipt_id"], receipt["receipt_id"])
        self.assertNotEqual(batch["checkpoint"]["status"], "complete")
        self.assertEqual(batch["mutation"]["state"], "measured")
        measured = {row["id"]: row for row in batch["mutation"]["resources"]}
        self.assertEqual(measured[f"skill@{target_a}"]["after"], sealed[f"skill@{target_a}"]["desired"])
        self.assertEqual(measured[f"skill@{target_b}"]["after"], sealed[f"skill@{target_b}"]["before"])

    def test_pre_write_validation_has_no_batch_evidence(self):
        """R02: pre-write validation stays a plain blocked contract error."""
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                self._skill_fixture(target, "payload/skill-a"),
            ]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)
        (target / "SKILL.md").write_text("tampered\n", encoding="utf-8")
        with self.assertRaises(ContractError) as caught:
            self._apply_local(plan)
        self.assertEqual(caught.exception.code, "state-conflict")
        self.assertIsNone(caught.exception.details)

    def test_recovery_post_step_persistence_failure_binds_recovery_evidence(self):
        """R02: recovery persistence failures bind the recovery identity too."""
        plan, receipt, target, _agents, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        real_save = sbtd_upgrade._save_once

        def fail_final_receipt(path, document, vault_arg):
            if Path(path).name.startswith("upgrade-recovery-receipt-") and any(
                row.get("result") == "succeeded" for row in document["payload"]["steps"]
            ):
                raise OSError("injected recovery receipt persistence failure")
            return real_save(path, document, vault_arg)

        with (
            mock.patch.object(sbtd_upgrade, "_save_once", fail_final_receipt),
            self.assertRaises(ContractError) as caught,
        ):
            self._apply_recovery_local(recovery)
        error = caught.exception
        self.assertEqual(error.code, "write-failed")
        self.assertEqual(error.exit_code, 3)
        batch = (error.details or {}).get("batch")
        self.assertIsNotNone(batch)
        self.assertEqual(batch["phase"], "recovery")
        self.assertEqual(batch["recovery_id"], recovery["recovery_id"])
        self.assertEqual(batch["plan_id"], plan["plan_id"])
        self.assertEqual(batch["backup_root"], str(vault))
        self.assertNotEqual(batch["checkpoint"]["status"], "complete")
        self.assertEqual(batch["mutation"]["state"], "measured")
        self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), "original bytes\n")
        restored = target.stat()
        retried = self._apply_recovery_local(recovery)
        row = next(row for row in retried["payload"]["steps"] if row["target"] == str(target))
        self.assertEqual(row["result"], "reconciled")
        self.assertRegex(row["publication_id"], r"^[0-9a-f]{64}$")
        self.assertTrue(os.path.samestat(target.stat(), restored))

    def test_recovery_reconciles_verified_delete_after_receipt_loss(self):
        plan, receipt, _target, agents, vault = self._recovery_batch()
        recovery = sbtd_upgrade.plan_recovery(plan, receipt)
        save = sbtd_upgrade._save_once

        def lose_removal_receipt(path, document, root):
            if path.name.startswith("upgrade-recovery-receipt-") and any(
                row["target"] == str(agents) and row["result"] == "succeeded"
                for row in document["payload"]["steps"]
            ):
                raise OSError("fixture lost the removal receipt after native withdrawal")
            return save(path, document, root)

        with mock.patch.object(sbtd_upgrade, "_save_once", lose_removal_receipt), self.assertRaises(ContractError):
            self._apply_recovery_local(recovery)
        self.assertFalse(agents.exists())
        retried = self._apply_recovery_local(recovery)
        self.assertEqual(retried["status"], "complete")
        row = next(row for row in retried["payload"]["steps"] if row["target"] == str(agents))
        self.assertEqual(row["result"], "reconciled")
        self.assertRegex(row["publication_id"], r"^[0-9a-f]{64}$")
        records = {
            json.loads(path.read_bytes())["identity"] is None: path
            for path in (vault / "intents").glob("commit-rintent-*.json")
        }
        records[True].write_bytes(records[False].read_bytes())
        with self.assertRaises(ContractError) as different_attempt:
            self._apply_recovery_local(recovery, receipt=retried)
        self.assertEqual(different_attempt.exception.code, "intent-mismatch")
        self.assertFalse(agents.exists())

    def test_post_write_halt_survives_intent_scan_io_failure(self):
        """R02: an evidence-scan I/O failure degrades to unknown mutation and
        never drops the bound batch — the write halt must not be lost."""
        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_text("original\n", encoding="utf-8")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                self._skill_fixture(target, "payload/skill-a"),
            ]},
            files={"payload/skill-a/SKILL.md": "replacement\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)],
            "decisions": {str(target): "replace"},
        }, vault, package)
        real_save = sbtd_upgrade._save_once
        real_scan = sbtd_upgrade._scan_intents
        receipt_failed = False

        def fail_final_receipt(path, document, vault_arg):
            nonlocal receipt_failed
            if Path(path).name.startswith("upgrade-receipt-") and any(
                row.get("result") == "succeeded"
                for row in document["payload"]["resources"]
            ):
                receipt_failed = True
                raise OSError("injected receipt persistence failure")
            return real_save(path, document, vault_arg)

        def unreadable_after_failure(vault_arg, prefix, id_field):
            if receipt_failed:
                raise OSError("injected intent scan failure")
            return real_scan(vault_arg, prefix, id_field)

        with (
            mock.patch.object(sbtd_upgrade, "_save_once", fail_final_receipt),
            mock.patch.object(sbtd_upgrade, "_scan_intents", unreadable_after_failure),
            self.assertRaises(ContractError) as caught,
        ):
            self._apply_local(plan)
        error = caught.exception
        self.assertEqual(error.code, "write-failed")
        self.assertEqual(error.exit_code, 3)
        batch = (error.details or {}).get("batch")
        self.assertIsNotNone(batch)
        self.assertEqual(batch["plan_id"], plan["plan_id"])
        self.assertEqual(batch["backup_root"], str(vault))
        persisted = list(vault.glob("upgrade-receipt-*.json"))
        self.assertEqual(len(persisted), 1)
        self.assertEqual(batch["checkpoint"]["path"], str(persisted[0]))
        self.assertNotEqual(batch["checkpoint"]["status"], "complete")
        # The intent scan failed: mutation state is honestly unknown, but the
        # batch, checkpoint and write halt are never lost.
        self.assertEqual(batch["mutation"]["state"], "unknown")
        self.assertEqual(batch["mutation"]["resources"], [])

    def test_unattributed_unchanged_outcome_blocks_recovery(self):
        """An unknown mutation must stay visible when measured bytes did not change."""
        for reason, mutated, blocked in (
            ("write-failed", None, True),
            ("state-conflict", False, False),
        ):
            with self.subTest(reason=reason):
                skills = self._skills_root(f"skills-{reason}")
                target = skills / "skill-a"
                target.mkdir()
                (target / "SKILL.md").write_bytes(b"original bytes\n")
                package = self._package(
                    fixture={"baseline_id": "b1", "resources": [
                        self._skill_fixture(target, "payload/skill-a"),
                    ]},
                    files={"payload/skill-a/SKILL.md": "new bytes\n"},
                    name=f"pkg-{reason}",
                )
                self._register(package)
                vault = self._vault(f"vault-{reason}")
                plan = self._plan({
                    "schema_version": 1, "skills_roots": [str(skills)],
                    "decisions": {str(target): "replace"},
                }, vault, package)
                identity = target.stat()

                with mock.patch.object(sbtd_upgrade, "install_reference",
                                       side_effect=ContractError(reason, "fixture stopped before the target changed")):
                    receipt = self._apply_local(plan)
                row = self._receipt_rows(receipt)[f"skill@{target}"]
                self.assertEqual((row["result"], row["mutated"], row["before"] == row["after"]), ("failed", mutated, True))
                self.assertEqual((target / "SKILL.md").read_bytes(), b"original bytes\n")
                self.assertTrue(os.path.samestat(identity, target.stat()))
                recovery = sbtd_upgrade.plan_recovery(plan, receipt)
                if blocked:
                    self.assertEqual(recovery["payload"]["status"], "blocked")
                    step, = recovery["payload"]["steps"]
                    self.assertEqual((step["status"], step["reason"], step["target"]), ("blocked", "unattributed-outcome", str(target)))
                    with self.assertRaises(ContractError) as refused:
                        sbtd_upgrade.apply_recovery(recovery, confirmed=recovery["recovery_id"])
                    self.assertEqual(refused.exception.code, "blocked-recovery-step")
                else:
                    self.assertEqual(recovery["payload"]["steps"], [])
                self.assertEqual((target / "SKILL.md").read_bytes(), b"original bytes\n")
                self.assertTrue(os.path.samestat(identity, target.stat()))

    def test_committed_skill_and_agents_disposal_failure_is_not_aligned(self):
        from sbtd_migration_files import RetainedObjectError

        skills = self._skills_root()
        target = skills / "skill-a"
        target.mkdir()
        (target / "SKILL.md").write_bytes(b"original bytes\n")
        agents = self.base / "rules" / "AGENTS.md"
        agents.parent.mkdir()
        agents.write_bytes(b"# old\n")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                {"id": f"agents@{agents}", "kind": "agents", "source": "payload/AGENTS.md", "target": str(agents)},
                self._skill_fixture(target, "payload/skill-a"),
            ]},
            files={"payload/skill-a/SKILL.md": "new bytes\n", "payload/AGENTS.md": "# new\n"},
        )
        self._register(package)
        vault = self._vault()
        plan = self._plan({
            "schema_version": 1, "skills_roots": [str(skills)], "agents_targets": [str(agents)],
            "decisions": {str(target): "replace", str(agents): "replace"},
        }, vault, package)
        with mock.patch(
            "sbtd_migration_files.discard_withdrawn_directory",
            side_effect=RetainedObjectError(target),
        ):
            receipt = self._apply_local(plan)
        rows = self._receipt_rows(receipt)
        self.assertEqual(rows[f"agents@{agents}"]["result"], "succeeded")
        self.assertTrue(rows[f"agents@{agents}"]["commit_identity"])
        skill = rows[f"skill@{target}"]
        self.assertEqual((skill["result"], skill["reason"], skill["mutated"]), ("failed", "foreign-content-conflict", True))
        self.assertTrue(skill["commit_identity"])
        held = list(target.parent.glob(".sbtd-migration-retired-*"))
        self.assertTrue(held)
        verified = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)
        self.assertNotEqual(verified["status"], "aligned")
        by_kind = {row["kind"]: row for row in verified["payload"]["resources"]}
        self.assertEqual(by_kind["agents"]["result"], "aligned")
        self.assertEqual((by_kind["skill"]["result"], by_kind["skill"]["reason"]), ("blocked", "foreign-content-conflict"))
        self.assertEqual((target / "SKILL.md").read_bytes(), b"new bytes\n")
        self.assertTrue(held[0].exists())


    def test_verify_preserves_agents_failure_after_publication(self):
        agents = self.base / "AGENTS.md"
        agents.write_bytes(b"old rules\n")
        package = self._package(
            fixture={"baseline_id": "b1", "resources": [
                {"id": f"agents@{agents}", "kind": "agents", "source": "payload/AGENTS.md", "target": str(agents)},
            ]}, files={"payload/AGENTS.md": "new rules\n"},
        )
        self._register(package)
        plan = self._plan({"schema_version": 1, "agents_targets": [str(agents)],
                           "decisions": {str(agents): "replace"}}, self._vault(), package)
        measure = sbtd_upgrade._payload_state
        failed = False

        def fail_first_readback(path):
            nonlocal failed
            if path == agents and not failed and agents.read_bytes() == b"new rules\n":
                failed = True
                raise OSError("fixture: post-publication read failed")
            return measure(path)

        with mock.patch.object(sbtd_upgrade, "_payload_state", side_effect=fail_first_readback):
            receipt = self._apply_local(plan)
        row, = self._receipt_rows(receipt).values()
        self.assertTrue(row["commit_identity"])
        self.assertEqual((row["result"], agents.read_bytes()), ("failed", b"new rules\n"))
        verified, = sbtd_upgrade.verify_upgrade(plan, receipt=receipt)["payload"]["resources"]
        self.assertEqual((verified["result"], verified["reason"]), ("blocked", "write-failed"))


class FileIdentityContractTests(unittest.TestCase):
    def test_signed_posix_device_keeps_inode_and_windows_formats(self):
        import jsonschema
        import sbtd_upgrade_hosts as hosts
        from sbtd_migration_files import _posix_directory_identity

        package = ROOT / "sbtd-workflow-onboard"
        upgrade = json.loads((package / "upgrade.schema.json").read_bytes())["$defs"]["fileIdentity"]
        result = json.loads((package / "onboard-contracts.schema.json").read_bytes())["$defs"]["recovery_step_result"]
        publication = result["properties"]["publication"]["anyOf"][1]["properties"]["identity"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "owned"
            path.touch()
            live, info = hosts._retirement_file_identity(path)
            self.assertEqual(sbtd_upgrade._expect_file_identity(live), live)
            jsonschema.validate(live, upgrade)
            if os.name == "posix":
                signed = os.stat_result((info.st_mode, info.st_ino, -5, 1, info.st_uid, info.st_gid, 0, 0, 0, 0))
                with mock.patch.object(hosts, "_lstat", return_value=signed):
                    measured, observed = hosts._retirement_file_identity(path)
                self.assertEqual(measured, [-5, info.st_ino])
                self.assertEqual(sbtd_upgrade._expect_file_identity(measured), measured)
                jsonschema.validate(measured, upgrade)
                stamp = _posix_directory_identity(observed)
                self.assertEqual(stamp, f"-5:{info.st_ino:x}")
                jsonschema.validate(stamp, publication)
            else:
                self.assertIsInstance(live, str)
                jsonschema.validate(live, publication)

        for identity in ([-5, 0], [1, -1], [True, 1], "00" * 24, "ab" * 23):
            with self.subTest(upgrade=identity), self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(identity, upgrade)
            with self.assertRaises(ContractError):
                sbtd_upgrade._expect_file_identity(identity)
        for identity in ("5:a", "ab" * 24):
            jsonschema.validate(identity, publication)
        for invalid in ("5:-7", "-:7", "A:1", "ab" * 23, "-5:7:1", "5:0"):
            with self.subTest(publication=invalid), self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(invalid, publication)




if __name__ == "__main__":
    unittest.main()
