from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from onboard_contracts import ContractError, canonical_json_bytes, operation_id, resource_id
from sbtd_cleanup_legacy import apply_cleanup_legacy, plan_cleanup_legacy
from sbtd_migration_files import (
    backup_reference,
    remove_reference,
    require_private_directory,
    snapshot,
)
from tests.retirement_fixture import retirement_fixture_root

AGENTS_BEFORE_GRAFT = (
    b"<!-- TRELLIS:START -->\nlegacy route\n<!-- TRELLIS:END -->\n\n"
    b"<!-- gitnexus:start -->\nlegacy index notes\n<!-- gitnexus:end -->\n\n"
    b"# own rules\n\n"
)
AGENTS_RAW = AGENTS_BEFORE_GRAFT + b"<!-- graft:start -->\nfence\n<!-- graft:end -->\n"
AGENTS_CLEAN = b"\n\n# own rules\n\n<!-- graft:start -->\nfence\n<!-- graft:end -->\n"
AGENTS_LEGACY_ONLY = (
    b"<!-- TRELLIS:START -->\nlegacy route\n<!-- TRELLIS:END -->\n\n"
    b"<!-- gitnexus:start -->\nlegacy index notes\n<!-- gitnexus:end -->\n"
)
AGENTS_ONLY_SCRUBBED = (
    b"<!-- gitnexus:start -->\nlegacy index notes\n<!-- gitnexus:end -->\n"
)


def _vendor_scrub(raw: bytes) -> bytes:
    """Test-only vendor effect: drop the TRELLIS block and its blank line."""
    start = raw.index(b"<!-- TRELLIS:START -->")
    stop = raw.index(b"<!-- TRELLIS:END -->") + len(b"<!-- TRELLIS:END -->")
    if raw[stop : stop + 2] == b"\r\n":
        stop += 2
    elif raw[stop : stop + 1] == b"\n":
        stop += 1
    if raw[stop : stop + 1] == b"\n":
        stop += 1
    return raw[:start] + raw[stop:]


def _fake_vendor_prepare(root, *, environ=None):
    """Test-only vendor seam; production always uses the installed tl CLI."""
    root = Path(root)
    agents = root / "AGENTS.md"
    trellis = root / ".trellis"
    payload = {
        "root": str(root),
        "status": "ready",
        "resources": [
            {
                "resource_id": "trellis-000",
                "kind": "vendor-scrub",
                "path": str(agents),
                "relative": "AGENTS.md",
                "before": snapshot(agents),
                "expected_after": {
                    "type": "file",
                    "checksum": hashlib.sha256(
                        _vendor_scrub(agents.read_bytes())
                    ).hexdigest(),
                },
            },
            {
                "resource_id": "trellis-001",
                "kind": "vendor-trellis-dir",
                "path": str(trellis),
                "relative": ".trellis",
                "before": snapshot(trellis),
                "expected_after": {"type": "absent", "checksum": None},
            },
        ],
    }
    return {
        "schema_version": 1,
        "kind": "trellis-uninstall-prepare",
        "prepared_id": hashlib.sha256(canonical_json_bytes(payload)).hexdigest(),
        "payload": payload,
    }


def _fake_vendor_execute(
    root, prepared, backup_root, *, environ=None, before_execute=None, partial=False,
    identity_paths=frozenset(),
    verify_darwin_footprint=None,
    before_launch=None,
    scrubbed=None,
):
    """Run test-double vendor effects with real private backups and measures."""
    vault = Path(backup_root)
    backup_dir = require_private_directory(vault / prepared["prepared_id"], create=True)
    resources_dir = require_private_directory(backup_dir / "resources", create=True)
    resources = prepared["payload"]["resources"]
    backups = [
        backup_reference(
            {"path": resource["path"], "state": resource["before"]},
            resources_dir / f"{index:03d}",
            private_root=vault,
        )
        for index, resource in enumerate(resources)
    ]
    if verify_darwin_footprint is not None:
        verify_darwin_footprint()
    if before_execute is not None:
        before_execute()
    if before_launch is not None:
        before_launch()
    for resource in resources:
        path = Path(resource["path"])
        if resource["kind"] == "vendor-scrub":
            if scrubbed is not None and resource["relative"] in scrubbed:
                path.write_bytes(scrubbed[resource["relative"]])
            else:
                path.write_bytes(_vendor_scrub(path.read_bytes()))  # Test double only.
        elif not partial:
            if resource["kind"] == "vendor-prune-dir" and not any(path.iterdir()):
                path.rmdir()
            elif resource["kind"] == "vendor-prune-dir":
                continue
            elif path.is_dir():
                shutil.rmtree(path)  # Test double only; production never deletes .trellis.
            else:
                path.unlink()
    results = []
    for resource, backup_ref in zip(resources, backups):
        if resource["path"] in identity_paths:
            from sbtd_trellis_uninstall import _measure

            results.append(_measure(resource, backup_ref, Path(resource["path"]), identify=True))
            continue
        after = snapshot(Path(resource["path"]))
        results.append(
            {
                "resource_id": resource["resource_id"],
                "kind": resource["kind"],
                "path": resource["path"],
                "relative": resource["relative"],
                "before": resource["before"],
                "backup_ref": backup_ref,
                "after": after,
                "status": (
                    ("scrubbed" if resource["kind"] == "vendor-scrub" else "removed")
                    if after == resource["expected_after"]
                    else "unchanged"
                ),
            }
        )
    return {
        "status": "partial" if partial else "removed",
        "root": str(root),
        "prepared_id": prepared["prepared_id"],
        "exit": 1 if partial else 0,
        "results": results,
        "errors": ["vendor-refused: simulated refusal"] if partial else [],
    }


@contextmanager
def _fake_vendor(*, prepare=_fake_vendor_prepare, execute=None):
    with (
        mock.patch(
            "sbtd_trellis_uninstall.prepare_trellis_uninstall",
            side_effect=prepare,
        ),
        mock.patch(
            "sbtd_trellis_uninstall.execute_trellis_uninstall",
            side_effect=execute or _fake_vendor_execute,
        ),
    ):
        yield


def _set_supplementary_group(path: Path) -> int | None:
    original = path.stat().st_gid
    groups = set(os.getgroups()) | {os.getegid()}
    if original not in groups:
        return None
    for group in sorted(groups - {original}):
        try:
            os.chown(path, -1, group)
        except PermissionError:
            continue
        return group
    return None


@contextmanager
def _darwin_resource_fork(path: Path):
    import ctypes

    native = ctypes.CDLL(None, use_errno=True)
    native.fsetxattr.argtypes = (
        ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int,
    )
    native.fremovexattr.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
    name = b"com.apple.ResourceFork"
    contents = b"isolated extra data not covered by the primary stream"
    with path.open("rb") as stream:
        fd = stream.fileno()
        if native.fsetxattr(fd, name, contents, len(contents), 0, 0):
            raise OSError(ctypes.get_errno(), "fixture could not create a resource fork")
        try:
            yield contents
        finally:
            if native.fremovexattr(fd, name, 0):
                raise OSError(ctypes.get_errno(), "fixture could not remove its resource fork")


def _read_darwin_fork(path: Path) -> bytes:
    return (path / "..namedfork/rsrc").read_bytes()


@contextmanager
def _linux_named_access_acl(path: Path, *, default: bool = False):
    import struct

    named_uid = 65534 if os.geteuid() != 65534 else 65533
    none = 0xFFFFFFFF
    acl = struct.pack("<I", 2) + b"".join(
        struct.pack("<HHI", tag, mode, uid)
        for tag, mode, uid in ((1, 6, none), (2, 4, named_uid), (4, 4, none), (16, 4, none), (32, 0, none))
    )
    name = "system.posix_acl_default" if default else "system.posix_acl_access"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.setxattr(fd, name, acl)
        try:
            yield acl
        finally:
            os.removexattr(fd, name)
    finally:
        os.close(fd)


def _refuse_gitnexus_removal(path, expected, *, scope, **options):
    if Path(path).name == ".gitnexus":
        raise OSError("simulated removal failure")
    return remove_reference(path, expected, scope=scope, **options)


class CleanupLegacyFixture:
    def __init__(self, base: Path) -> None:
        self.base = retirement_fixture_root(base)
        self.home = self.base / "home"
        self.vault = self.base / "vault"
        self.skills = self.home / ".agent/skills"
        self.project = self.base / "project"
        require_private_directory(self.home, create=True)
        require_private_directory(self.vault, create=True)
        self.skills.mkdir(parents=True)
        (self.home / ".codex").mkdir()
        (self.home / ".codex/config.toml").write_text(
            '[mcp_servers.gitnexus]\ncommand = "gitnexus"\n\n'
            '[mcp_servers.context7]\ncommand = "npx"\n'
        )
        (self.home / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "gitnexus": {"command": "gitnexus"},
                        "playwright": {"command": "npx"},
                    }
                }
            )
        )
        for relative in (".kimi-code/mcp.json", ".omp/agent/mcp.json"):
            config = self.home / relative
            config.parent.mkdir(parents=True)
            config.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "gitnexus": {"command": "gitnexus"},
                            "custom-index": {
                                "command": "node",
                                "args": [
                                    "/opt/node_modules/gitnexus/dist/cli/index.js",
                                    "mcp",
                                ],
                            },
                            "browser": {"command": "npx", "args": ["@playwright/mcp"]},
                        }
                    }
                )
            )
        (self.project / ".gitnexus/index").mkdir(parents=True)
        (self.project / ".gitnexus/index/db.bin").write_bytes(b"\x00db\xff")
        (self.project / "AGENTS.md").write_bytes(AGENTS_RAW)
        skill = self.skills / "trellis-workflow"
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: trellis-workflow\n---\nOld 1.0.7 payload\n"
        )
        self.environ = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "CODEX_HOME": str(self.home / ".codex"),
            "AGENT_SKILLS_DIR": str(self.skills),
            "PATH": os.environ.get("PATH", ""),
        }

    def plan(self):
        envelope, code = plan_cleanup_legacy(
            [self.project], self.vault, skills_root=self.skills, environ=self.environ
        )
        return envelope, code

    def prepare(self):
        envelope, code = self.plan()
        if code:
            raise AssertionError(envelope)
        return Path(envelope["cleanup_legacy"]["plan_path"]), envelope["plan_id"]

    def apply(self, path, confirmation, receipt=None):
        return apply_cleanup_legacy(
            path,
            confirm_cleanup=confirmation,
            cleanup_receipt_path=receipt,
            environ=self.environ,
        )

    def assert_windows_mixed_cleanup_blocked(self, case, planned, code):
        case.assertEqual((code, planned["status"]), (2, "blocked"), planned)
        case.assertIn("native ACL evidence", planned["reason"])
        before = snapshot(self.base)
        refused, code = self.apply(Path(planned["cleanup_legacy"]["plan_path"]), planned["plan_id"])
        case.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        case.assertEqual(refused["reason"], planned["reason"])
        case.assertEqual(snapshot(self.base), before)


class PublishedSkillRetirementTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = retirement_fixture_root(Path(temporary.name))
        self.home = self.root / "home"
        self.skills = self.home / "skills"
        self.skills.mkdir(parents=True)
        self.project = self.root / "project"
        self.project.mkdir()
        self.vault = require_private_directory(self.root / "vault", create=True)
        self.environ = {"HOME": str(self.home), "USERPROFILE": str(self.home)}

    def materialize(self, name, *, notices=False):
        fixture = Path(__file__).parent / "fixtures" / "retired-skill-trees" / name
        target = self.skills / name
        shutil.copytree(fixture, target)
        if notices:
            source = (
                SCRIPTS.parent
                / "assets/external-skills/stable/licenses/ponytail-LICENSE"
            )
            (target / "SBTD-NOTICES").mkdir()
            shutil.copyfile(source, target / "SBTD-NOTICES/ponytail-LICENSE")
        return target

    def plan(self, root=None):
        return plan_cleanup_legacy(
            [self.project],
            self.vault,
            skills_root=root or self.skills,
            environ=self.environ,
        )

    def apply(self, plan, confirmation):
        return apply_cleanup_legacy(
            Path(plan["cleanup_legacy"]["plan_path"]),
            confirm_cleanup=confirmation,
            environ=self.environ,
        )

    def test_published_members_are_backed_up_after_confirmation_and_restore_exactly(
        self,
    ):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        targets = [
            self.materialize("ponytail-debt", notices=True),
            self.materialize("caveman-evidence-review"),
        ]
        expected = {str(path): snapshot(path) for path in targets}
        neighbors = ("megacave", "ultracave", "caveman-user-owned", "unknown-skill")
        for name in neighbors:
            neighbor = self.skills / name
            neighbor.mkdir()
            (neighbor / "SKILL.md").write_text(
                f"---\nname: {name}\n---\nLocal\n", encoding="utf-8", newline="\n"
            )
        before = snapshot(self.skills)
        planned, code = self.plan()
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        self.assertEqual(planned["outsideClosedSet"], "not-inspected")
        self.assertEqual(snapshot(self.skills), before)
        rows = planned["cleanup_legacy"]["plan"]["payload"]["shared"]["skills"][
            "candidates"
        ]
        self.assertEqual({row["path"] for row in rows}, set(expected))
        self.assertEqual(self.apply(planned, None)[1], 2)
        self.assertEqual(snapshot(self.skills), before)
        removed, code = self.apply(planned, planned["plan_id"])
        self.assertEqual((code, removed["status"]), (0, "cleaned"), removed)
        receipt = removed["cleanup_legacy"]
        self.assertTrue(Path(receipt["receipt_path"]).is_file())
        for row in receipt["receipt"]["payload"]["results"]:
            backup = Path(row["backup_ref"]["path"])
            self.assertTrue(backup.is_relative_to(self.vault))
            self.assertEqual(snapshot(backup), expected[row["path"]])
            self.assertFalse(Path(row["path"]).exists())
        self.assertEqual({path.name for path in self.skills.iterdir()}, set(neighbors))
        restored, code = rollback_cleanup_legacy(
            Path(planned["cleanup_legacy"]["plan_path"]),
            confirm_cleanup=planned["plan_id"],
            cleanup_receipt_path=Path(receipt["receipt_path"]),
            environ=self.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(snapshot(self.skills), before)

    def test_python_bytecode_is_ignored_for_ownership_but_backed_up_and_restored(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from sbtd_retirement import published_retired_skill_fingerprints

        target = self.skills / "ui-ux-pro-max"
        scripts = target / "scripts"
        cache = scripts / "__pycache__"
        cache.mkdir(parents=True)
        (target / "SKILL.md").write_bytes(b"---\nname: ui-ux-pro-max\n---\n")
        (scripts / "search.py").write_bytes(b"def search():\n    return []\n")
        (scripts / "search.pyo").write_bytes(b"\0optimized bytecode")
        (cache / "search.cpython-312.pyc").write_bytes(b"\0bytecode")
        # Pin this compact release fixture instead of vendoring the retired Skill.
        pin = "500b5891a0ac80f8334d4828ab2ad32d281655ee540c2290f8b96185eca3029d"
        before = snapshot(target)
        self.enterContext(
            mock.patch.dict(
                published_retired_skill_fingerprints(), {target.name: frozenset({pin})}
            )
        )
        planned, code = self.plan()
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        removed, code = self.apply(planned, planned["plan_id"])
        self.assertEqual((code, removed["status"]), (0, "cleaned"), removed)
        self.assertFalse(target.exists())
        receipt = removed["cleanup_legacy"]
        (result,) = receipt["receipt"]["payload"]["results"]
        backup = Path(result["backup_ref"]["path"])
        self.assertTrue(backup.is_relative_to(self.vault))
        self.assertEqual(snapshot(backup), before)
        restored, code = rollback_cleanup_legacy(
            Path(planned["cleanup_legacy"]["plan_path"]),
            confirm_cleanup=planned["plan_id"],
            cleanup_receipt_path=Path(receipt["receipt_path"]),
            environ=self.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(snapshot(target), before)

    def test_empty_or_user_populated_python_cache_blocks_entire_batch(self):
        target = self.materialize("ponytail-debt")
        self.materialize("caveman-evidence-review")
        cache = target / "__pycache__"
        cache.mkdir()
        for name in (None, "user.txt"):
            with self.subTest(user_file=name):
                if name is not None:
                    (cache / name).write_bytes(b"keep my notes")
                    (cache / "example.pyc").write_bytes(b"\0bytecode")
                before = snapshot(self.skills)
                planned, code = self.plan()
                self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
                skills = planned["cleanup_legacy"]["plan"]["payload"]["shared"][
                    "skills"
                ]
                self.assertEqual(
                    [row["name"] for row in skills["candidates"]],
                    ["caveman-evidence-review"],
                )
                self.assertEqual(
                    [row["path"] for row in skills["blocked"]], [str(target)]
                )
                self.assertEqual(self.apply(planned, planned["plan_id"])[1], 2)
                self.assertEqual(snapshot(self.skills), before)

    def test_same_name_user_install_and_edited_published_tree_are_blocked(self):
        custom = self.skills / "ponytail"
        custom.mkdir()
        (custom / "SKILL.md").write_text(
            "---\nname: ponytail\n---\nMy instructions\n",
            encoding="utf-8",
            newline="\n",
        )
        edited = self.materialize("ponytail-debt", notices=True)
        (edited / "SBTD-NOTICES/ponytail-LICENSE").write_bytes(b"edited")
        verified = self.materialize("caveman-evidence-review")
        before = snapshot(self.skills)
        planned, code = self.plan()
        self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
        self.assertIn("outside the selected Skills root", planned["reason"])
        blocked = planned["cleanup_legacy"]["plan"]["payload"]["shared"]["skills"][
            "blocked"
        ]
        self.assertEqual(
            {row["name"] for row in blocked}, {"ponytail", "ponytail-debt"}
        )
        for row in blocked:
            self.assertIn("fingerprint", row["reason"])
        self.assertEqual(self.apply(planned, planned["plan_id"])[1], 2)
        self.assertEqual(snapshot(self.skills), before)

        moved = [path.rename(self.root / path.name) for path in (custom, edited)]
        preserved = {path: snapshot(path) for path in moved}
        fresh, code = self.plan()
        self.assertEqual((code, fresh["status"]), (0, "planned"), fresh)
        self.assertNotEqual(fresh["plan_id"], planned["plan_id"])
        self.assertEqual(self.apply(planned, planned["plan_id"])[1], 2)
        self.assertTrue(verified.is_dir())
        removed, code = self.apply(fresh, fresh["plan_id"])
        self.assertEqual((code, removed["status"]), (0, "cleaned"), removed)
        self.assertFalse(verified.exists())
        self.assertEqual({path: snapshot(path) for path in moved}, preserved)

    def test_post_preview_drift_blocks_withdrawal(self):
        target = self.materialize("ponytail-debt")
        planned, code = self.plan()
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        (target / "mine.txt").write_bytes(b"arrived after preview")
        before = snapshot(self.skills)
        result, code = self.apply(planned, planned["plan_id"])
        self.assertEqual((code, result["status"]), (2, "blocked"), result)
        self.assertEqual(snapshot(self.skills), before)

    def test_extra_empty_directory_is_not_a_published_tree(self):
        from sbtd_retirement import inspect_retired_skills

        target = self.materialize("ponytail-debt")
        (target / "mine").mkdir()
        report = inspect_retired_skills(self.skills)
        self.assertFalse(report["candidates"])
        self.assertEqual([row["path"] for row in report["blocked"]], [str(target)])
        self.assertIn("empty directory", report["blocked"][0]["reason"])
        self.assertTrue((target / "mine").is_dir())

    def test_install_caveman_is_no_longer_a_cli_command(self):
        before = snapshot(self.skills)
        process = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS / "onboard.py"),
                "install-caveman",
                "--yes",
            ],
            env={**os.environ, **self.environ, "AGENT_SKILLS_DIR": str(self.skills)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(process.returncode, 2)
        self.assertIn(
            "invalid arguments; use --help for supported syntax", process.stderr
        )
        self.assertNotIn("install-caveman", process.stderr)
        self.assertIn("install-rtk", process.stderr)
        self.assertEqual(snapshot(self.skills), before)

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_target_nested_and_parent_symlinks_stay_untouched(self):
        target = self.materialize("ponytail-debt")
        (target / "__pycache__").mkdir()
        link = target / "__pycache__" / "redirect.pyc"
        link.symlink_to(self.project)
        linked_target = self.skills / "ponytail"
        linked_target.symlink_to(self.project)
        planned, code = self.plan()
        self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
        blocked = planned["cleanup_legacy"]["plan"]["payload"]["shared"]["skills"][
            "blocked"
        ]
        self.assertEqual(
            {row["name"] for row in blocked}, {"ponytail", "ponytail-debt"}
        )
        for row in blocked:
            self.assertIn("link", row["reason"])
        self.assertEqual(self.apply(planned, planned["plan_id"])[1], 2)
        parent_link = self.root / "linked-home"
        parent_link.symlink_to(self.home)
        env = dict(os.environ, **self.environ)
        process = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS / "onboard.py"),
                "cleanup-legacy",
                "--phase",
                "plan",
                "--projects-root",
                str(self.project),
                "--backup-root",
                str(self.vault),
                "--global-skills-dir",
                str(parent_link / "skills"),
                "--json",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertIn("without links", json.loads(process.stdout)["reason"])
        for entry in (link, linked_target, parent_link):
            self.assertTrue(entry.is_symlink())
        self.assertTrue((target / "SKILL.md").is_file())


class CleanupLegacyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.fixture = CleanupLegacyFixture(Path(self.temporary.name))

    def test_gitnexus_skill_retirement_requires_confirmation_and_preserves_original(self):
        """U12: fresh cleanup retires an exact old Skill, not a prefix neighbor."""
        fixture = self.fixture
        skill = fixture.skills / "gitnexus-cli"
        skill.mkdir()
        payload = b"---\nname: gitnexus-cli\n---\nUser-retained old tool instructions\n"
        (skill / "SKILL.md").write_bytes(payload)
        neighbor = fixture.skills / "gitnexus-cli-extra"
        neighbor.mkdir()
        (neighbor / "SKILL.md").write_bytes(payload)
        before = snapshot(skill)
        plan_path, plan_id = fixture.prepare()
        _rejected, code = fixture.apply(plan_path, "not-the-displayed-plan")
        self.assertNotEqual(code, 0)
        self.assertEqual(snapshot(skill), before)
        result, code = fixture.apply(plan_path, plan_id)
        self.assertEqual(code, 0, result)
        self.assertFalse(skill.exists())
        self.assertEqual((neighbor / "SKILL.md").read_bytes(), payload)
        rows = result["cleanup_legacy"]["receipt"]["payload"]["results"]
        retired = next(row for row in rows if row["path"] == str(skill))
        self.assertEqual(retired["status"], "succeeded")
        self.assertEqual(snapshot(Path(retired["backup_ref"]["path"])), before)

    def test_plan_preserves_targets_and_lists_actual_contents(self):
        fixture = self.fixture
        original = snapshot(fixture.project)
        envelope, code = fixture.plan()
        self.assertEqual(code, 0)
        self.assertEqual(envelope["status"], "planned")
        self.assertEqual(snapshot(fixture.project), original)
        payload = envelope["cleanup_legacy"]["plan"]["payload"]
        self.assertEqual(
            [p["kind"] for p in payload["projects"][0]["candidates"]],
            ["directory-remove", "marker-blocks"],
        )
        self.assertEqual(
            [p["host"] for p in payload["shared"]["mcp"]["candidates"]],
            ["codex", "claude", "kimi", "omp"],
        )

    @unittest.skipUnless(os.name == "nt", "Windows HOME and USERPROFILE scope")
    def test_windows_cleanup_protects_both_home_roots(self):
        from onboard_contracts import ContractError

        fixture = self.fixture
        home, profile = fixture.base / "home-alt", fixture.base / "profile"
        environ = {"HOME": str(home), "USERPROFILE": str(profile)}
        for root in (home, profile):
            (root / ".gitnexus").mkdir(parents=True)
            (root / ".gitnexus/global.db").write_bytes(b"global index")
        before = snapshot(fixture.base)
        for root in (home, profile):
            with self.subTest(root=root), self.assertRaises(ContractError) as caught:
                plan_cleanup_legacy([root], fixture.vault, skills_root=fixture.skills, environ=environ)
            self.assertEqual(caught.exception.code, "scope-conflict")
        self.assertEqual(snapshot(fixture.base), before)

        planned, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills, environ=environ,
        )
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        envelope = planned["cleanup_legacy"]
        self.assertEqual(envelope["plan"]["payload"]["home"], str(profile))
        before = snapshot(fixture.base)
        refused, code = apply_cleanup_legacy(
            Path(envelope["plan_path"]), confirm_cleanup=planned["plan_id"],
            environ={**environ, "HOME": str(fixture.project)},
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)

    @unittest.skipUnless(os.name == "posix", "POSIX legacy home protection")
    def test_posix_cleanup_protects_legacy_userprofile_fallback(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        profile = fixture.base / "profile"
        global_data = profile / ".gitnexus" / "global.db"
        global_data.parent.mkdir(parents=True)
        global_data.write_bytes(b"global index")
        fixture.environ.pop("HOME")
        fixture.environ["USERPROFILE"] = str(profile)
        baseline = snapshot(fixture.project)
        with mock.patch.object(Path, "home", return_value=fixture.home):
            with self.assertRaises(ContractError) as caught:
                plan_cleanup_legacy(
                    [profile], fixture.vault, skills_root=fixture.skills, environ=fixture.environ,
                )
            self.assertEqual(caught.exception.code, "scope-conflict")
            plan_path, plan_id = fixture.prepare()
            payload = json.loads(plan_path.read_bytes())["payload"]
            self.assertEqual(payload["home"], str(fixture.home))
            self.assertEqual(
                payload["graftRetirement"]["selections"][1]["configs"],
                [{"role": "omp-mcp", "path": str(fixture.home / ".omp/agent/mcp.json")}],
            )

            fixture.environ["USERPROFILE"] = str(fixture.project)
            refused, code = fixture.apply(plan_path, plan_id)
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
            self.assertEqual(snapshot(fixture.project), baseline)

            fixture.environ["USERPROFILE"] = str(profile)
            applied, code = fixture.apply(plan_path, plan_id)
            self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
            retired = snapshot(fixture.project)
            fixture.environ["USERPROFILE"] = str(fixture.project)
            refused, code = rollback_cleanup_legacy(
                plan_path, confirm_cleanup=plan_id,
                cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
                environ=fixture.environ,
            )
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
            self.assertEqual(snapshot(fixture.project), retired)
        self.assertEqual(global_data.read_bytes(), b"global index")

    @unittest.skipUnless(os.name == "nt", "Windows rc.2 HOME precedence")
    def test_windows_rc2_retry_keeps_historical_home_binding(self):
        from sbtd_migration_files import save_document

        fixture = self.fixture
        profile = fixture.base / "profile"
        profile.mkdir()
        fixture.environ["USERPROFILE"] = str(profile)
        planned, code = fixture.plan()
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        payload = planned["cleanup_legacy"]["plan"]["payload"]
        payload.pop("purpose")
        payload.pop("graftRetirement")
        payload["home"] = str(fixture.home)
        plan = _seal_document(payload, "plan_id")
        plan_id = plan["plan_id"]
        plan_path = fixture.vault / f"cleanup-legacy-plan-{plan_id}.json"
        save_document(plan_path, plan, private_root=fixture.vault)

        # rc.2 stopped at the first graph removal without changing its bytes.
        graph = fixture.project / ".gitnexus"
        before = snapshot(graph)
        batch = require_private_directory(fixture.vault / plan_id, create=True)
        originals = require_private_directory(batch / "cleanup", create=True)
        backup = backup_reference({"path": str(graph), "state": before}, originals / "000", private_root=fixture.vault)
        receipt = _seal_document({
            "plan_id": plan_id, "started_at": payload["created_at"], "finished_at": payload["created_at"],
            "status": "failed", "results": [{
                "resource_id": "cleanup-000", "kind": "directory-remove", "path": str(graph),
                "status": "failed", "before": before, "after": before, "backup_ref": backup,
                "error": "operation-failed",
            }],
        }, "receipt_id")
        receipt_path = fixture.vault / f"cleanup-legacy-receipt-{receipt['receipt_id']}.json"
        save_document(receipt_path, receipt, private_root=fixture.vault)

        retried, code = fixture.apply(plan_path, plan_id, receipt_path)
        self.assertEqual((code, retried["status"], retried["plan_id"]), (0, "cleaned", plan_id), retried)
        self.assertFalse(graph.exists())
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_CLEAN)
        self.assertEqual(plan_path.read_bytes(), canonical_json_bytes(plan))
        self.assertEqual(receipt_path.read_bytes(), canonical_json_bytes(receipt))
        self.assertEqual(snapshot(Path(backup["path"])), before)

    def test_project_local_codex_home_without_config_does_not_block_cleanup(self):
        fixture = self.fixture
        codex_home = fixture.project / ".codex"
        fixture.environ["CODEX_HOME"] = str(codex_home)
        plan, plan_id = fixture.prepare()
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertFalse(codex_home.exists())
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_CLEAN)
        from onboard_contracts import ContractError

        codex_home.mkdir()
        config = codex_home / "config.toml"
        config.write_bytes(b"# existing project-local configuration\n")
        with self.assertRaisesRegex(ContractError, "config overlaps a project"):
            fixture.plan()
        self.assertEqual(config.read_bytes(), b"# existing project-local configuration\n")

    @unittest.skipUnless(os.name == "posix", "POSIX standalone rollback and nofollow")
    def test_relative_codex_home_is_bound_without_following_links(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        domain = fixture.base / "relative-codex"
        domain.mkdir()
        config = domain / "config.toml"
        original = b'[mcp_servers.gitnexus]\ncommand = "gitnexus"\n'
        config.write_bytes(original)
        link = fixture.base / "linked-codex"
        link.symlink_to(domain, target_is_directory=True)
        relative = os.path.relpath(domain)
        fixture.environ["CODEX_HOME"] = relative
        plan_path, plan_id = fixture.prepare()
        for selected in (os.path.relpath(link), f"{os.path.relpath(link)}/../{domain.name}"):
            with self.subTest(selected=selected):
                fixture.environ["CODEX_HOME"] = selected
                with self.assertRaises(ContractError):
                    fixture.plan()
                refused, code = fixture.apply(plan_path, plan_id)
                self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                self.assertEqual(config.read_bytes(), original)
                self.assertTrue((fixture.project / ".gitnexus").is_dir())

        fixture.environ["CODEX_HOME"] = relative
        applied, code = fixture.apply(plan_path, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertNotIn(b"gitnexus", config.read_bytes())
        restored, code = rollback_cleanup_legacy(
            plan_path, confirm_cleanup=plan_id,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), original)

    def test_cleanup_checks_physical_project_overlap_before_splitting_scopes(self):
        from onboard_contracts import ContractError

        fixture = self.fixture
        alias = fixture.project.with_name("PROJECT")
        same_project = alias.is_dir() and alias.samefile(fixture.project)
        if not same_project:
            alias.mkdir()
        codex_home = alias / ".codex"
        fixture.environ["CODEX_HOME"] = str(codex_home)
        plan, plan_id = fixture.prepare()
        codex_home.mkdir()
        config = codex_home / "config.toml"
        config.write_bytes(b"# unrelated settings\n")
        before = snapshot(fixture.project)
        if same_project:
            with self.assertRaisesRegex(ContractError, "config overlaps a project"):
                fixture.plan()
            refused, code = fixture.apply(plan, plan_id)
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        else:
            planned, code = fixture.plan()
            self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        self.assertEqual(config.read_bytes(), b"# unrelated settings\n")
        self.assertEqual(snapshot(fixture.project), before)

    def test_retirement_only_list_rejects_a_legacy_kind(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import _all_candidates

        envelope, code = self.fixture.plan()
        self.assertEqual(code, 0)
        payload = envelope["cleanup_legacy"]["plan"]["payload"]
        # Exercise the structural boundary without supplying a mutation target.
        payload["graftRetirement"]["candidates"] = [{"kind": "directory-remove"}]
        for purpose in ("cleanup-legacy", "retirement-reset"):
            with self.subTest(purpose=purpose), self.assertRaisesRegex(
                ContractError, "retirement candidate contains another cleanup kind",
            ):
                payload["purpose"] = purpose
                _all_candidates(_seal_document(payload, "plan_id"))

    def test_omp_directory_aliases_do_not_duplicate_cleanup_targets(self):
        fixture = self.fixture
        if not (fixture.home / ".OMP").is_dir():
            self.skipTest("requires case-insensitive directory aliases")
        fixture.environ["PI_CONFIG_DIR"] = ".OMP"
        envelope, code = fixture.plan()
        self.assertEqual((code, envelope["status"]), (0, "planned"))
        candidates = envelope["cleanup_legacy"]["plan"]["payload"]["shared"]["mcp"][
            "candidates"
        ]
        self.assertEqual(
            [row["path"] for row in candidates if row["host"] == "omp"],
            [str(fixture.home / ".omp/agent/mcp.json")],
        )
        cleaned, code = fixture.apply(
            Path(envelope["cleanup_legacy"]["plan_path"]), envelope["plan_id"]
        )
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"))
        self.assertEqual(
            json.loads((fixture.home / ".omp/agent/mcp.json").read_bytes()),
            {
                "mcpServers": {
                    "browser": {"command": "npx", "args": ["@playwright/mcp"]}
                }
            },
        )

    def test_distinct_hardlinked_config_entries_are_both_cleaned(self):
        fixture = self.fixture
        claude = fixture.home / ".claude.json"
        omp = fixture.home / ".omp/agent/mcp.json"
        document = json.loads(claude.read_bytes())
        document["mcpServers"]["gitnexus-mcp"] = {
            "command": "npx", "args": ["-y", "gitnexus@1", "mcp"],
        }
        claude.write_bytes(canonical_json_bytes(document))
        omp.unlink()
        omp.hardlink_to(claude)
        unselected = fixture.base / "other-configuration.json"
        unselected.hardlink_to(claude)
        if (fixture.home / ".OMP/agent").is_dir():
            fixture.environ["PI_CONFIG_DIR"] = ".OMP"
        original = unselected.read_bytes()
        before = snapshot(fixture.project)
        planned, code = fixture.plan()
        payload = planned["cleanup_legacy"]["plan"]["payload"]
        targets = {row["path"] for row in payload["shared"]["mcp"]["candidates"]}
        self.assertTrue({str(claude), str(omp)} <= targets)
        plan_path = Path(planned["cleanup_legacy"]["plan_path"])
        if os.name == "nt":
            self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
            refused, code = fixture.apply(plan_path, planned["plan_id"])
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
            self.assertEqual(snapshot(fixture.project), before)
            self.assertTrue(claude.samefile(omp) and omp.samefile(unselected))
            self.assertEqual(unselected.read_bytes(), original)
            return
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        self.assertIn("Graft retirement inspection is blocked", planned["reason"])
        envelope, code = fixture.apply(plan_path, planned["plan_id"])
        self.assertEqual((code, envelope["status"]), (0, "cleaned"))
        self.assertEqual(envelope["graftRetirement"], {"status": "blocked", "scope": "legacy-only"})
        expected = {"mcpServers": {"playwright": {"command": "npx"}}}
        self.assertEqual(json.loads(claude.read_bytes()), expected)
        self.assertEqual(json.loads(omp.read_bytes()), expected)
        self.assertFalse(claude.samefile(omp))
        self.assertFalse(claude.samefile(unselected) or omp.samefile(unselected))
        self.assertEqual(unselected.read_bytes(), original)

    def test_uninspected_hardlinked_config_cannot_retire_a_renamed_key(self):
        fixture = self.fixture
        claude = fixture.home / ".claude.json"
        omp = fixture.home / ".omp/agent/mcp.json"
        raw = canonical_json_bytes({"mcpServers": {"renamed": {"command": "gitnexus"}}})
        claude.write_bytes(raw)
        omp.unlink()
        omp.hardlink_to(claude)
        planned, code = fixture.plan()
        self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
        refused, code = fixture.apply(Path(planned["cleanup_legacy"]["plan_path"]), planned["plan_id"])
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(claude.read_bytes(), raw)
        self.assertEqual(omp.read_bytes(), raw)
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    @unittest.skipUnless(os.name == "posix", "POSIX hardlink cleanup exception")
    def test_uninspected_hardlinked_gitnexus_key_requires_command_identity(self):
        fixture = self.fixture
        launcher = str(fixture.home / "sbtd_graft_entry.py")
        configs = {
            fixture.home / ".omp/agent/mcp.json": canonical_json_bytes({"mcpServers": {
                "gitnexus": {"command": "gitnexus"},
                "gitnexus-mcp": {"command": sys.executable, "args": [launcher, "mcp"]},
            }}),
            fixture.home / ".codex/config.toml": (
                '[mcp_servers.gitnexus]\ncommand = "gitnexus"\n'
                '[mcp_servers.gitnexus-mcp]\n'
                f'command = {json.dumps(sys.executable)}\nargs = {json.dumps([launcher, "mcp"])}\n'
            ).encode(),
        }
        for config, raw in configs.items():
            with self.subTest(config=config.name), mock.patch(
                "subprocess.Popen", side_effect=AssertionError("do not execute an MCP command")
            ):
                original = config.read_bytes()
                link = fixture.base / "unselected-config"
                config.write_bytes(raw)
                link.hardlink_to(config)
                try:
                    planned, code = fixture.plan()
                    self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
                    payload = planned["cleanup_legacy"]["plan"]["payload"]
                    (row,) = [item for item in payload["shared"]["mcp"]["candidates"]
                              if item["path"] == str(config)]
                    self.assertEqual(row["keys"], ["gitnexus", "gitnexus-mcp"])
                    graft = dict(payload["graftRetirement"])
                    self.assertTrue(graft["view"]["stop"])
                    self.assertTrue(graft.pop("blocked"))
                    # Pre-fix plans could describe the same blocked inspection as legacy-only.
                    legacy = _seal_document({**payload, "graftRetirement": graft}, "plan_id")
                    path = fixture.vault / f"old-plan-{config.name}.json"
                    path.write_bytes(canonical_json_bytes(legacy))
                    before = snapshot(fixture.base)
                    refused, code = fixture.apply(path, legacy["plan_id"])
                    self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                    self.assertEqual(snapshot(fixture.base), before)
                    self.assertTrue(config.samefile(link))
                finally:
                    link.unlink()
                    config.write_bytes(original)

    def test_gitnexus_cleanup_cannot_delete_renamed_dangling_registration(self):
        for host in ("codex", "omp"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as directory:
                fixture = CleanupLegacyFixture(Path(directory))
                if host == "codex":
                    config = fixture.home / ".codex/config.toml"
                    _, launcher = _append_managed_server(config, fixture.home)
                    raw = config.read_bytes().replace(b"mcp_servers.gitnexus", b"mcp_servers.real-index")
                    raw = raw.replace(b"mcp_servers.sbtd-graft", b"mcp_servers.gitnexus")
                    launcher.unlink()
                else:
                    config = fixture.home / ".omp/agent/mcp.json"
                    alias = fixture.home / ".OMP/agent/mcp.json"
                    if alias.is_file() and alias.samefile(config):
                        fixture.environ["PI_CONFIG_DIR"] = ".OMP"
                    raw = canonical_json_bytes({"mcpServers": {
                        "gitnexus": {
                            "type": "stdio", "command": sys.executable,
                            "args": ["-E", "-s", str(fixture.home / "sbtd_graft_entry.py"),
                                     "mcp", "--node", str(fixture.home / "node"),
                                     "--entry", str(fixture.home / "cli.js")],
                            "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
                        },
                        "neighbor": {"command": "other"},
                    }})
                config.write_bytes(raw)
                planned, code = fixture.plan()
                self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
                self.assertIn("preserved Graft registration", planned["reason"])
                sealed = planned["cleanup_legacy"]
                payload = sealed["plan"]["payload"]
                view = payload["graftRetirement"]["view"]
                self.assertFalse(view["stop"])
                self.assertTrue(any(
                    item["entry"] == "gitnexus" and item["status"] == "dangling"
                    and not item["write_authority"] for item in view["preserved"]
                ))
                # Older previews did not seal an overlapping retirement refusal.
                old_payloads = (
                    {**payload, "graftRetirement": {
                        key: value for key, value in payload["graftRetirement"].items() if key != "blocked"
                    }},
                    {key: value for key, value in payload.items() if key != "graftRetirement"},
                )
                for index, old_payload in enumerate(old_payloads):
                    path = fixture.vault / f"prior-preview-{index}.json"
                    _write_sealed(path, old_payload, "plan_id")
                    before = snapshot(fixture.base)
                    refused, code = fixture.apply(path, _seal_document(old_payload, "plan_id")["plan_id"])
                    self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                    self.assertIn("preserved Graft registration", refused["reason"])
                    self.assertEqual(snapshot(fixture.base), before)

    @unittest.skipUnless(os.name == "posix", "POSIX launcher observation fixture")
    def test_cleanup_preserves_unproven_launchers_in_selected_domains(self):
        for source in (
            "codex-project", "omp-inherited", "late-alias", "renamed-backing", "late-renamed-alias", "disjoint-module",
            "workspace-entry", "unknown-npm-entry",
        ):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                fixture = CleanupLegacyFixture(Path(directory))
                tree = fixture.project / ".gitnexus"
                renamed = source in {"renamed-backing", "late-renamed-alias", "disjoint-module", "workspace-entry", "unknown-npm-entry"}
                launcher = tree / "index" / ("worker.py" if renamed else "sbtd_graft_entry.py")
                launcher.write_bytes(b"never execute this fixture")
                chosen = launcher
                late = source in {"late-alias", "late-renamed-alias"}
                if source in {"late-alias", "late-renamed-alias", "renamed-backing"}:
                    chosen = fixture.home / "live-launcher.py"
                    if late:
                        chosen.write_bytes(launcher.read_bytes())
                    else:
                        chosen.symlink_to(launcher)
                if source == "omp-inherited":
                    config = fixture.project / ".cursor/mcp.json"
                    config.parent.mkdir()
                    config.write_bytes(canonical_json_bytes({"mcpServers": {"user-owned": {
                        "command": sys.executable, "args": ["./.gitnexus/index/sbtd_graft_entry.py", "mcp"],
                    }}}))
                else:
                    config = fixture.project / ".codex/config.toml"
                    config.parent.mkdir()
                    operand = str(chosen) if chosen != launcher else "./.gitnexus/index/sbtd_graft_entry.py"
                    args = ["-m", "fixture_module"] if source == "disjoint-module" else [operand, "mcp"]
                    command = "python3"
                    if source == "workspace-entry":
                        command, args = "npm", ["exec", "-w", "selected", "--", "node", "./worker.py"]
                    elif source == "unknown-npm-entry":
                        command, args = "npm", ["exec", "--unmodeled-option", "--", "node", str(launcher)]
                    config.write_text(f'[mcp_servers.user-owned]\ncommand = "{command}"\nargs = {json.dumps(args)}\n')
                raw = config.read_bytes()
                preview, code = fixture.plan()
                plan = Path(preview["cleanup_legacy"]["plan_path"])
                if source == "disjoint-module":
                    self.assertEqual((code, preview["status"]), (0, "planned"), preview)
                    applied, code = fixture.apply(plan, preview["plan_id"])
                    self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
                    self.assertFalse(tree.exists())
                    self.assertEqual(config.read_bytes(), raw)
                    continue
                if late:
                    self.assertEqual((code, preview["status"]), (0, "planned"), preview)
                    chosen.unlink()
                    chosen.symlink_to(launcher)
                else:
                    self.assertEqual((code, preview["status"]), (2, "blocked"), preview)
                    self.assertIn("preserved registration", preview["reason"])
                baseline = snapshot(fixture.project), snapshot(fixture.vault)
                with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
                    refused, code = fixture.apply(plan, preview["plan_id"])
                lock.assert_not_called()
                self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                self.assertIn("preserved registration", refused["reason"])
                self.assertEqual((snapshot(fixture.project), snapshot(fixture.vault)), baseline)
                self.assertEqual(config.read_bytes(), raw)
                self.assertEqual(launcher.read_bytes(), b"never execute this fixture")

    def test_gitnexus_cleanup_cannot_delete_a_renamed_live_codex_registration(self):
        fixture = self.fixture
        config = fixture.home / ".codex/config.toml"
        _, launcher = _append_managed_server(config, fixture.home)
        raw = config.read_bytes().replace(b"mcp_servers.gitnexus", b"mcp_servers.real-index")
        raw = raw.replace(b"mcp_servers.sbtd-graft", b"mcp_servers.gitnexus")
        config.write_bytes(raw)
        launcher_bytes = launcher.read_bytes()

        planned, code = fixture.plan()
        self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
        self.assertIn("preserved Graft registration", planned["reason"])
        payload = planned["cleanup_legacy"]["plan"]["payload"]
        graft = payload["graftRetirement"]
        self.assertFalse(graft["candidates"])
        (item,) = [row for row in graft["view"]["preserved"] if row["path"] == str(config)]
        self.assertEqual((item["entry"], item["verification"], item["write_authority"]), ("gitnexus", "unproven", False))
        self.assertTrue(item["launcher"]["present"])

        old_payload = {key: value for key, value in payload.items() if key != "graftRetirement"}
        old_path = fixture.vault / "before-live-codex-guard.json"
        _write_sealed(old_path, old_payload, "plan_id")
        before = snapshot(fixture.base)
        refused, code = fixture.apply(old_path, _seal_document(old_payload, "plan_id")["plan_id"])
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("preserved Graft registration", refused["reason"])
        self.assertEqual(snapshot(fixture.base), before)
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(launcher.read_bytes(), launcher_bytes)

    @unittest.skipUnless(os.name == "posix", "POSIX standalone MCP cleanup")
    def test_gitnexus_cleanup_preserves_expanded_omp_launcher(self):
        for location in ("active", "inactive", "claude-user", "claude-override", "claude-alias", "claude-case-alias"):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as directory:
                fixture = CleanupLegacyFixture(Path(directory))
                launcher = fixture.home / "sbtd_graft_entry.py"
                launcher.write_bytes(b"fixture; never execute")
                config = fixture.home / ".omp/agent/mcp.json"
                if location == "claude-user":
                    config = fixture.home / ".claude.json"
                    (fixture.home / ".omp/agent/config.yml").write_text("enabledProviders: [claude]\n")
                elif location == "claude-override":
                    config = fixture.base / "selected-claude/mcp.json"
                    config.parent.mkdir()
                    fixture.environ["CLAUDE_CONFIG_DIR"] = str(config.parent)
                elif location != "active":
                    config = fixture.home / ".omp/profiles/other/agent/mcp.json"
                    config.parent.mkdir(parents=True)
                if location in {"claude-alias", "claude-case-alias"}:
                    alternate = config.parent
                    if location == "claude-case-alias":
                        alternate = alternate.parent / alternate.name.upper()
                        if not alternate.is_dir() or not alternate.samefile(config.parent):
                            self.skipTest("requires case-insensitive directory aliases")
                    fixture.environ["CLAUDE_CONFIG_DIR"] = str(alternate)
                raw = canonical_json_bytes({"mcpServers": {
                    "gitnexus": {"command": sys.executable, "args": ["${HOME}/sbtd_graft_entry.py", "mcp"]},
                    "neighbor": {"command": "gitnexus", "args": ["mcp"]},
                }})
                config.write_bytes(raw)
                planned, code = fixture.plan()
                self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
                self.assertIn("preserved Graft registration", planned["reason"])
                payload = planned["cleanup_legacy"]["plan"]["payload"]
                self.assertFalse(payload["graftRetirement"]["candidates"])
                if location == "active":
                    self.assertTrue(any(
                        item["entry"] == "gitnexus" and not item["write_authority"]
                        for item in payload["graftRetirement"]["view"]["preserved"]
                    ))
                # Both a prior rc.3 preview and an old rc.2 plan must recheck the original.
                payload["graftRetirement"].pop("blocked")
                prior_payloads = (
                    payload, {key: value for key, value in payload.items() if key != "graftRetirement"},
                )
                for index, prior in enumerate(prior_payloads):
                    path = fixture.vault / f"prior-omp-{index}.json"
                    _write_sealed(path, prior, "plan_id")
                    before = snapshot(fixture.base)
                    refused, code = fixture.apply(path, _seal_document(prior, "plan_id")["plan_id"])
                    self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                    self.assertIn("preserved Graft registration", refused["reason"])
                    self.assertEqual(config.read_bytes(), raw)
                    self.assertEqual(snapshot(fixture.base), before)

    @unittest.skipUnless(os.name == "posix", "requires a symlinked launcher alias")
    def test_gitnexus_cleanup_preserves_codex_inherited_relative_command(self):
        fixture = self.fixture
        codex = fixture.home / ".codex"
        launcher = codex / "sbtd_graft_entry.py"
        launcher.write_bytes(b"fixture; never execute")
        (codex / "legacy-runner").symlink_to(launcher)
        fixture.environ["CODEX_HOME"] = str(fixture.home / "selected-codex")
        (fixture.home / ".omp/agent/config.yml").write_text("enabledProviders: [codex]\n")
        config = codex / "config.toml"
        raw = b'[mcp_servers.gitnexus]\ncommand = "./legacy-runner"\nargs = ["mcp"]\n'
        config.write_bytes(raw)

        planned, code = fixture.plan()
        self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
        self.assertIn("preserved Graft registration", planned["reason"])
        denied, code = fixture.apply(Path(planned["cleanup_legacy"]["plan_path"]), planned["plan_id"])
        self.assertEqual((code, denied["status"]), (2, "blocked"), denied)
        self.assertEqual(config.read_bytes(), raw)
        self.assertTrue((fixture.skills / "trellis-workflow").is_dir())


    def test_recursive_cleanup_preserves_selected_registration_files(self):
        for source in ("native-omp", "claude-inherited"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                fixture = CleanupLegacyFixture(Path(directory))
                skill = fixture.skills / "trellis-workflow"
                domain = skill / "selected-config"
                domain.mkdir()
                if source == "native-omp":
                    fixture.environ["PI_CODING_AGENT_DIR"] = str(domain)
                    config = domain / "mcp.json"
                else:
                    fixture.environ["CLAUDE_CONFIG_DIR"] = str(domain)
                    config = domain / ".claude.json"
                raw = b'{"mcpServers":{"neighbor":{"command":"unrelated-tool"}}}'
                config.write_bytes(raw)
                planned, code = fixture.plan()
                self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
                self.assertIn("overlaps a preserved registration file", planned["reason"])
                sealed = planned["cleanup_legacy"]
                legacy = dict(sealed["plan"]["payload"])
                legacy.pop("graftRetirement")
                legacy.pop("purpose")
                legacy_plan = fixture.vault / "prior-preview.json"
                _write_sealed(legacy_plan, legacy, "plan_id")
                before = snapshot(fixture.base)
                for plan_path, plan_id in (
                    (Path(sealed["plan_path"]), planned["plan_id"]),
                    (legacy_plan, _seal_document(legacy, "plan_id")["plan_id"]),
                ):
                    refused, code = fixture.apply(plan_path, plan_id)
                    self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                    self.assertEqual(snapshot(fixture.base), before)
                    self.assertEqual(config.read_bytes(), raw)

    @unittest.skipUnless(os.name == "posix", "directory symlink fixture")
    def test_recursive_cleanup_preserves_claude_registration_under_linked_provider(self):
        fixture = self.fixture
        skill = fixture.skills / "trellis-workflow"
        domain = skill / "selected-claude"
        link_target = domain / "inner"
        link_target.mkdir(parents=True)
        config = domain / ".claude.json"
        original = canonical_json_bytes({"mcpServers": {"neighbor": {"command": "fixture-only"}}})
        config.write_bytes(original)
        (fixture.home / ".omp/agent/config.yml").write_text("enabledProviders: [claude]\n")
        # The tree and config already existed at preview. Only provider
        # selection changes, so the target digest cannot catch this overlap.
        prior_plan, prior_id = fixture.prepare()
        alias = fixture.base / "selected-provider"
        alias.symlink_to(link_target, target_is_directory=True)
        override = alias / ".."
        self.assertEqual(override.resolve(), domain)
        self.assertNotEqual(Path(os.path.normpath(override)).resolve(), domain)
        fixture.environ["CLAUDE_CONFIG_DIR"] = str(override)
        planned, code = fixture.plan()
        self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
        self.assertIn("overlaps a preserved registration file", planned["reason"])
        before = snapshot(fixture.home)
        for plan_path, plan_id in (
            (prior_plan, prior_id), (Path(planned["cleanup_legacy"]["plan_path"]), planned["plan_id"]),
        ):
            with self.subTest(plan_id=plan_id):
                refused, code = fixture.apply(plan_path, plan_id)
                self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                self.assertEqual(snapshot(fixture.home), before)
                self.assertEqual(config.read_bytes(), original)
                self.assertEqual(alias.readlink(), link_target)

    def test_gitnexus_cleanup_distinguishes_launch_operands_from_data(self):
        fixture = self.fixture
        config = fixture.home / ".omp/agent/mcp.json"
        dynamic = "${SBTD_CLEANUP_FIXTURE_UNSET}"
        configs = {
            "gitnexus": {"command": "gitnexus", "args": ["mcp", "--repo", dynamic]},
            "npx-index": {"command": "npx", "args": ["-y", "gitnexus", "mcp", "--repo", dynamic]},
            "node-index": {"command": "node", "args": [
                "/fixture/node_modules/gitnexus/bin.js", "mcp", "--repo", dynamic,
            ]},
            "neighbor": {"command": "unchanged"},
        }
        unresolved = {**configs, "gitnexus": {
            "command": sys.executable, "args": [f"{dynamic}/sbtd_graft_entry.py", "mcp"],
        }}
        config.write_bytes(canonical_json_bytes({"mcpServers": unresolved}))
        refused, code = fixture.plan()
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("preserved Graft registration", refused["reason"])
        config.write_bytes(canonical_json_bytes({"mcpServers": configs}))
        plan, plan_id = fixture.prepare()
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertEqual(json.loads(config.read_bytes()), {"mcpServers": {"neighbor": configs["neighbor"]}})

    @unittest.skipUnless(os.name == "posix", "POSIX standalone rollback")
    def test_cleanup_edits_only_the_gitnexus_key_in_an_aliased_omp_config(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        config = fixture.home / ".omp/profiles/other/agent/mcp.json"
        config.parent.mkdir(parents=True)
        fixture.environ["CLAUDE_CONFIG_DIR"] = str(config.parent)
        neighbor = {"command": sys.executable, "args": ["${HOME}/sbtd_graft_entry.py", "mcp"]}
        unchanged = json.dumps({"mcpServers": {"other": neighbor}}, indent=2).encode() + b"\n"
        original = json.dumps({"mcpServers": {
            "other": neighbor, "gitnexus": {"command": "gitnexus"},
        }}, indent=2).encode() + b"\n"
        config.write_bytes(original)

        planned, code = fixture.plan()
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        sealed = planned["cleanup_legacy"]
        candidates = sealed["plan"]["payload"]["shared"]["mcp"]["candidates"]
        self.assertEqual([row["keys"] for row in candidates if row["path"] == str(config)], [["gitnexus"]])
        plan_path = Path(sealed["plan_path"])
        applied, code = fixture.apply(plan_path, planned["plan_id"])
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertEqual(config.read_bytes(), unchanged)
        self.assertFalse((fixture.project / ".gitnexus").exists())
        restored, code = rollback_cleanup_legacy(
            plan_path, confirm_cleanup=planned["plan_id"],
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), original)

    @unittest.skipUnless(os.name == "posix", "legacy-only cleanup policy")
    def test_disjoint_legacy_cleanup_discloses_blocked_retirement(self):
        fixture = self.fixture
        hooks = fixture.home / ".codex/hooks.json"
        hooks.write_bytes(b"{")
        planned, code = fixture.plan()
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        self.assertIn("Graft retirement inspection is blocked", planned["reason"])
        applied, code = fixture.apply(Path(planned["cleanup_legacy"]["plan_path"]), planned["plan_id"])
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertEqual(applied["graftRetirement"], {"status": "blocked", "scope": "legacy-only"})
        self.assertEqual(hooks.read_bytes(), b"{")
        self.assertFalse((fixture.project / ".gitnexus").exists())
        blocked, code = fixture.plan()
        self.assertEqual((code, blocked["status"]), (2, "blocked"), blocked)

    @unittest.skipUnless(os.name == "posix", "legacy-only cleanup and symlink policy")
    def test_dangling_codex_hooks_are_blocked_without_stopping_disjoint_cleanup(self):
        fixture = self.fixture
        hooks = fixture.home / ".codex/hooks.json"
        missing = fixture.base / "missing-hooks.json"
        hooks.symlink_to(missing)
        planned, code = fixture.plan()
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        sealed = planned["cleanup_legacy"]
        view = sealed["plan"]["payload"]["graftRetirement"]["view"]
        self.assertTrue(view["stop"])
        self.assertEqual([item["path"] for item in view["blocked"]], [str(hooks)])
        applied, code = fixture.apply(Path(sealed["plan_path"]), planned["plan_id"])
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertEqual(applied["graftRetirement"], {"status": "blocked", "scope": "legacy-only"})
        self.assertEqual(hooks.readlink(), missing)
        self.assertFalse(missing.exists())
        self.assertFalse((fixture.project / ".gitnexus").exists())

    def test_cleanup_leaves_existing_same_plan_lock_intact(self):
        fixture = self.fixture
        plan, plan_id = fixture.prepare()
        lock = fixture.vault / f"cleanup-legacy-lock-{plan_id}"
        lock.write_bytes(b"held or abandoned by another writer")
        before = snapshot(fixture.base)
        refused, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("private cleanup plan is locked", refused["reason"])
        self.assertEqual(snapshot(fixture.base), before)
        self.assertEqual(lock.read_bytes(), b"held or abandoned by another writer")

    def test_confirmation_is_required_before_every_target_write(self):
        fixture = self.fixture
        path, _plan_id = fixture.prepare()
        for confirmation in (None, "0" * 64):
            with self.subTest(confirmation=confirmation):
                before = snapshot(fixture.project)
                envelope, code = fixture.apply(path, confirmation)
                self.assertEqual((code, envelope["status"]), (2, "blocked"))
                self.assertEqual(snapshot(fixture.project), before)

    def test_confirmed_cleanup_preserves_neighbors_and_backups(self):
        fixture = self.fixture
        path, plan_id = fixture.prepare()
        envelope, code = fixture.apply(path, plan_id)
        self.assertEqual((code, envelope["status"]), (0, "cleaned"), envelope)
        self.assertFalse((fixture.project / ".gitnexus").exists())
        self.assertFalse((fixture.skills / "trellis-workflow").exists())
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_CLEAN)
        self.assertEqual(
            json.loads((fixture.home / ".claude.json").read_text()),
            {"mcpServers": {"playwright": {"command": "npx"}}},
        )
        self.assertEqual(
            (fixture.home / ".codex/config.toml").read_text().strip(),
            '[mcp_servers.context7]\ncommand = "npx"',
        )
        for relative in (".kimi-code/mcp.json", ".omp/agent/mcp.json"):
            self.assertEqual(
                json.loads((fixture.home / relative).read_text()),
                {
                    "mcpServers": {
                        "browser": {"command": "npx", "args": ["@playwright/mcp"]}
                    }
                },
            )
        for row in envelope["cleanup_legacy"]["receipt"]["payload"]["results"]:
            self.assertEqual(row["status"], "succeeded")
            self.assertEqual(snapshot(Path(row["backup_ref"]["path"])), row["before"])
        rerun, code = fixture.apply(
            path, plan_id, Path(envelope["cleanup_legacy"]["receipt_path"])
        )
        self.assertEqual((code, rerun["status"]), (0, "cleaned"), rerun)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_CLEAN)

    @unittest.skipUnless(os.name == "posix", "POSIX standalone rollback")
    def test_rollback_preserves_new_unrelated_cleanup_candidates(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        plan, plan_id = fixture.prepare()
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        new_config = fixture.home / ".claude/mcp.json"
        new_config.parent.mkdir()
        new_config.write_bytes(b'{"mcpServers":{"gitnexus":{"command":"gitnexus"}}}')
        new_skill = fixture.skills / "gitnexus-cli"
        new_skill.mkdir()
        (new_skill / "SKILL.md").write_bytes(b"---\nname: gitnexus-cli\n---\nnew user installation\n")
        preserved = snapshot(new_config), snapshot(new_skill)
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)
        self.assertEqual((snapshot(new_config), snapshot(new_skill)), preserved)

    @unittest.skipUnless(os.name == "posix", "POSIX standalone rollback")
    def test_rollback_requires_later_receipt_after_ordinary_cleanup_resumes(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        plan, plan_id = fixture.prepare()
        original = snapshot(fixture.project)
        clock = json.loads(plan.read_bytes())["payload"]["created_at"]
        with mock.patch("sbtd_cleanup_legacy._now", return_value=clock):
            with mock.patch("sbtd_cleanup_legacy.write_file", side_effect=OSError("file write denied")):
                first, code = fixture.apply(plan, plan_id)
                self.assertEqual((code, first["status"]), (3, "failed"), first)
                stale = Path(first["cleanup_legacy"]["receipt_path"])
                first_bytes = stale.read_bytes()
                second, code = fixture.apply(plan, plan_id, stale)
                self.assertEqual((code, second["status"]), (3, "failed"), second)
                self.assertIn("receipt_path", second["cleanup_legacy"], second)
            current = Path(second["cleanup_legacy"]["receipt_path"])
            second_bytes = current.read_bytes()
            self.assertNotEqual(stale, current)
            before = snapshot(fixture.base)
            refused, code = fixture.apply(plan, plan_id, stale)
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
            self.assertEqual(snapshot(fixture.base), before)
            applied, code = fixture.apply(plan, plan_id, current)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        completed = Path(applied["cleanup_legacy"]["receipt_path"])
        os.utime(stale, (300, 300))
        os.utime(current, (200, 200))
        os.utime(completed, (100, 100))
        before = snapshot(fixture.base)
        again, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, again["status"]), (0, "cleaned"), again)
        self.assertEqual(Path(again["cleanup_legacy"]["receipt_path"]), completed)
        self.assertEqual(snapshot(fixture.base), before)
        refused, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=stale, environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("refreshed cumulative receipt", refused["reason"])
        self.assertEqual(snapshot(fixture.base), before)
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=completed, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(snapshot(fixture.project), original)
        self.assertEqual((stale.read_bytes(), current.read_bytes()), (first_bytes, second_bytes))

    def test_rehashed_plan_cannot_delete_unselected_directory(self):
        fixture = self.fixture
        path, _plan_id = fixture.prepare()
        unrelated = fixture.base / "unrelated"
        unrelated.mkdir()
        (unrelated / "keep.txt").write_text("user data")
        document = json.loads(path.read_text())
        candidate = document["payload"]["projects"][0]["candidates"][0]
        candidate["path"] = str(unrelated)
        candidate["before"] = snapshot(unrelated)
        document["plan_id"] = hashlib.sha256(
            canonical_json_bytes(document["payload"])
        ).hexdigest()
        path.write_text(json.dumps(document))
        envelope, code = fixture.apply(path, document["plan_id"])
        self.assertEqual((code, envelope["status"]), (2, "blocked"))
        self.assertEqual((unrelated / "keep.txt").read_text(), "user data")
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    def test_drift_after_plan_blocks_all_writes(self):
        fixture = self.fixture
        path, plan_id = fixture.prepare()
        (fixture.project / ".gitnexus/index/late.bin").write_bytes(b"drift")
        envelope, code = fixture.apply(path, plan_id)
        self.assertEqual((code, envelope["status"]), (2, "blocked"))
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)

    def test_trellis_0617_project_codex_file_effects_preserve_neighbors(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from sbtd_trellis_uninstall import _resources

        # Published 0.6.17: templates/codex/{config.toml,hooks.json},
        # utils/{managed-removal,uninstall-scrubbers}.js. No vendor process.
        for case in ("pure-delete", "mixed-scrub", "foreign-graft", "foreign-manifest-hook", "shared-alias"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                fixture = CleanupLegacyFixture(Path(directory))
                project = fixture.project
                (project / ".trellis").mkdir()
                codex = project / ".codex"
                (codex / "hooks").mkdir(parents=True)
                config, hooks = codex / "config.toml", codex / "hooks.json"
                relative_script = ".codex/hooks/inject-workflow-state.py"
                script = project / relative_script
                script.write_bytes(b"# fixture; never run\n")
                config_raw = (
                    b'# Project-scoped Codex defaults for Trellis workflows.\n'
                    b'project_doc_fallback_filenames = ["AGENTS.md"]\n\n[agents]\nmax_depth = 1\n'
                )
                hook_groups = [{
                    "hooks": [{"type": "command", "command": f"python3 -X utf8 {relative_script}", "timeout": 15}],
                }]
                config_after = b'[agents]\nreviewer = "keep me"\n'
                foreign = {"hooks": [{"type": "command", "command": "ordinary-tool --check", "timeout": 8}]}
                if case not in {"pure-delete", "shared-alias"}:
                    config_raw += b'reviewer = "keep me"\n'
                    hook_groups.append(foreign)
                if case == "foreign-graft":
                    launcher = fixture.base / "sbtd_graft_entry.py"
                    launcher.write_bytes(b"# fixture; never run\n")
                    foreign["hooks"][0]["command"] = f'python "{launcher}"'
                elif case == "foreign-manifest-hook":
                    foreign["hooks"][0]["command"] = f"other-interpreter {relative_script}"
                hook_raw = (json.dumps({"hooks": {"UserPromptSubmit": hook_groups}}, indent=2) + "\n").encode()
                config.write_bytes(config_raw)
                hooks.write_bytes(hook_raw)
                hook_after = (json.dumps({"hooks": {"UserPromptSubmit": [foreign]}}, indent=2) + "\n").encode()
                scrubbed = {} if case in {"pure-delete", "shared-alias"} else {
                    ".codex/config.toml": config_after, ".codex/hooks.json": hook_after,
                }
                if case == "shared-alias":
                    fixture.environ["PI_CODING_AGENT_DIR"] = str(codex)
                    (codex / "mcp.json").write_bytes(b'{"mcpServers":{"neighbor":{"command":"ordinary-tool"}}}\n')

                def prepare(root, *, environ=None):
                    document = _fake_vendor_prepare(root, environ=environ)
                    names = [relative_script, *([] if scrubbed else [".codex/config.toml", ".codex/hooks.json"])]
                    resources, _ = _resources(root, {
                        "deletions": [{"path": name, "missing": False} for name in names],
                        "modifications": [{"path": name, "content": body.decode(), "reason": "fixture"}
                                          for name, body in scrubbed.items()],
                        "remove_trellis_dir": True,
                        "pruned_dirs": [".codex/hooks"] + ([] if scrubbed else [".codex"]),
                    })
                    payload = {**document["payload"], "resources": resources}
                    return {**_seal_document(payload, "prepared_id"), "kind": document["kind"]}

                with _fake_vendor(prepare=prepare, execute=lambda *args, **kwargs: _fake_vendor_execute(
                    *args, scrubbed=scrubbed, **kwargs,
                )):
                    if case == "shared-alias":
                        before = snapshot(fixture.base)
                        with self.assertRaises(ContractError) as rejected:
                            fixture.plan()
                        self.assertEqual(rejected.exception.code, "scope-conflict")
                        self.assertEqual(snapshot(fixture.base), before)
                        continue
                    planned, code = fixture.plan()
                    plan = Path(planned["cleanup_legacy"]["plan_path"])
                    plan_id = planned["plan_id"]
                    before = snapshot(project)
                    if case.startswith("foreign-"):
                        self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
                        refused, code = fixture.apply(plan, plan_id)
                        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                        self.assertEqual(snapshot(project), before)
                        continue
                    self.assertEqual((code, planned["status"]), (0, "planned"), planned)
                    applied, code = fixture.apply(plan, plan_id)
                    self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
                self.assertFalse(script.exists())
                if scrubbed:
                    self.assertEqual(config.read_bytes(), config_after)
                    self.assertEqual(hooks.read_bytes(), hook_after)
                    self.assertFalse((codex / "hooks").exists())
                else:
                    self.assertFalse(config.exists())
                    self.assertFalse(hooks.exists())
                    self.assertFalse(codex.exists())
                if os.name == "posix":
                    restored, code = rollback_cleanup_legacy(
                        plan, confirm_cleanup=plan_id, environ=fixture.environ,
                        cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
                    )
                    self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
                    self.assertEqual(config.read_bytes(), config_raw)
                    self.assertEqual(hooks.read_bytes(), hook_raw)
                    self.assertEqual(snapshot(project), before)

    def test_unavailable_vendor_is_blocked_not_an_executable_candidate(self):
        fixture = self.fixture
        (fixture.project / ".trellis").mkdir()
        fixture.environ["PATH"] = ""
        envelope, code = fixture.plan()
        self.assertEqual((code, envelope["status"]), (2, "blocked"))
        project = envelope["cleanup_legacy"]["plan"]["payload"]["projects"][0]
        self.assertFalse(
            any(item["kind"] == "trellis-uninstall" for item in project["candidates"])
        )
        self.assertEqual(project["blocked"][0]["kind"], "trellis-uninstall")
        self.assertTrue((fixture.project / ".trellis").is_dir())

    def test_malformed_global_config_is_not_reported_as_clean(self):
        fixture = self.fixture
        (fixture.home / ".claude.json").write_text("invalid")
        envelope, code = fixture.plan()
        self.assertEqual((code, envelope["status"]), (2, "blocked"))
        self.assertEqual(
            envelope["cleanup_legacy"]["plan"]["payload"]["shared"]["mcp"]["blocked"][
                0
            ]["host"],
            "claude",
        )

    def test_backup_directory_inside_project_is_rejected(self):
        from onboard_contracts import ContractError

        fixture = self.fixture
        vault = fixture.project / "vault"
        vault.mkdir(mode=0o700)
        with self.assertRaises(ContractError):
            plan_cleanup_legacy(
                [fixture.project],
                vault,
                skills_root=fixture.skills,
                environ=fixture.environ,
            )
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    def test_nested_cleanup_candidates_are_rejected_before_plan_writes(self):
        from onboard_contracts import ContractError

        for direction in ("skill-under-index", "index-under-skill"):
            with (
                self.subTest(direction=direction),
                tempfile.TemporaryDirectory() as temp,
            ):
                fixture = CleanupLegacyFixture(Path(temp))
                skill = fixture.skills / "trellis-workflow"
                if direction == "skill-under-index":
                    fixture.skills = fixture.project / ".gitnexus"
                    shutil.move(str(skill), str(fixture.skills / skill.name))
                    fixture.environ["AGENT_SKILLS_DIR"] = str(fixture.skills)
                else:
                    fixture.project = skill
                    (skill / ".gitnexus").mkdir()
                before = snapshot(fixture.base)
                with self.assertRaises(ContractError) as raised:
                    fixture.plan()
                self.assertEqual(raised.exception.code, "scope-conflict")
                self.assertEqual(snapshot(fixture.base), before)

    def test_nested_cleanup_candidates_across_directory_case_aliases_are_rejected(self):
        from onboard_contracts import ContractError

        fixture = self.fixture
        index = fixture.project / ".gitnexus"
        alias = index.with_name(".GITNEXUS")
        if not alias.is_dir() or not alias.samefile(index):
            self.skipTest("requires case-insensitive directory aliases")
        skill = fixture.skills / "trellis-workflow"
        shutil.move(str(skill), str(index / skill.name))
        fixture.skills = alias
        backup_entries = list(fixture.vault.iterdir())
        before = snapshot(fixture.project)
        with self.assertRaises(ContractError) as raised:
            fixture.plan()
        self.assertEqual(raised.exception.code, "scope-conflict")
        self.assertEqual(snapshot(fixture.project), before)
        self.assertEqual(list(fixture.vault.iterdir()), backup_entries)

    def test_old_overlapping_plan_is_rejected_before_any_deletion(self):
        fixture = self.fixture
        path, _plan_id = fixture.prepare()
        document = json.loads(path.read_text())
        skill = fixture.skills / "trellis-workflow"
        fixture.skills = fixture.project / ".gitnexus"
        nested = fixture.skills / skill.name
        shutil.move(str(skill), str(nested))
        fixture.environ["AGENT_SKILLS_DIR"] = str(fixture.skills)
        payload = document["payload"]
        payload["skills_root"] = str(fixture.skills)
        payload["shared"]["skills"]["candidates"][0]["path"] = str(nested)
        for candidate in payload["projects"][0]["candidates"]:
            if candidate["kind"] == "directory-remove":
                candidate["before"] = snapshot(fixture.skills)
        document["plan_id"] = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
        path.write_text(json.dumps(document))
        before = snapshot(fixture.base)

        envelope, code = fixture.apply(path, document["plan_id"])

        self.assertEqual((code, envelope["status"]), (2, "blocked"))
        self.assertEqual(snapshot(fixture.base), before)

    def test_plan_symlink_is_rejected(self):
        fixture = self.fixture
        path, plan_id = fixture.prepare()
        link = fixture.vault / "link.json"
        link.symlink_to(path)
        envelope, code = fixture.apply(link, plan_id)
        self.assertEqual((code, envelope["status"]), (2, "blocked"))

    def test_write_failure_preserves_backup_and_records_partial_results(self):
        fixture = self.fixture
        path, plan_id = fixture.prepare()
        with mock.patch(
            "sbtd_cleanup_legacy.write_file", side_effect=OSError("write denied")
        ):
            envelope, code = fixture.apply(path, plan_id)
        self.assertEqual((code, envelope["status"]), (3, "failed"))
        rows = envelope["cleanup_legacy"]["receipt"]["payload"]["results"]
        self.assertEqual([r["status"] for r in rows], ["succeeded", "failed"])
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)
        self.assertTrue((fixture.skills / "trellis-workflow").exists())

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin extended attributes")
    def test_darwin_cleanup_refuses_original_fork_and_wrong_sealed_mark_before_lock(self):
        fixture = self.fixture
        config = fixture.home / ".codex/config.toml"
        with _darwin_resource_fork(config) as extra:
            preview, code = fixture.plan()
            self.assertEqual((code, preview["status"]), (2, "blocked"), preview)
            self.assertIn("native metadata", preview["reason"])
            self.assertEqual(_read_darwin_fork(config), extra)
        plan, _ = fixture.prepare()
        payload = json.loads(plan.read_bytes())["payload"]
        payload["darwin_metadata_before"][str(config)] = "0" * 64
        document = _seal_document(payload, "plan_id")
        plan.write_bytes(canonical_json_bytes(document))
        before = snapshot(fixture.base)
        with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
            refused, code = fixture.apply(plan, document["plan_id"])
        lock.assert_not_called()
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin extended attributes")
    def test_darwin_directory_cleanup_keeps_late_resource_fork_on_next_member(self):
        fixture = self.fixture
        first = fixture.project / ".gitnexus/index/00-first"
        first.write_bytes(b"first planned member")
        later = first.with_name("db.bin")
        plan, plan_id = fixture.prepare()
        rename = os.rename
        with ExitStack() as stack:
            def inject_after_capture(source, destination):
                rename(source, destination)
                if Path(source) == first:
                    stack.enter_context(_darwin_resource_fork(later))

            with mock.patch.object(os, "rename", side_effect=inject_after_capture):
                failed, code = fixture.apply(plan, plan_id)
            self.assertEqual((code, failed["status"]), (3, "failed"), failed)
            self.assertFalse(first.exists())
            self.assertEqual(later.read_bytes(), b"\x00db\xff")
            self.assertTrue(_read_darwin_fork(later).startswith(b"isolated extra data"))
            self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)
            (row,) = failed["cleanup_legacy"]["receipt"]["payload"]["results"]
            self.assertEqual((row["kind"], row["status"]), ("directory-remove", "failed"))
            self.assertEqual((Path(row["backup_ref"]["path"]) / "index" / first.name).read_bytes(), b"first planned member")

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin extended attributes")
    def test_darwin_vendor_refuses_late_native_drift_after_its_backups_exist(self):
        fixture = self.fixture
        trellis = fixture.project / ".trellis"
        trellis.mkdir()
        state = trellis / "state.json"
        state.write_bytes(b"{}")

        with ExitStack() as stack:
            def execute(*args, verify_darwin_footprint, **kwargs):
                def inject_before_vendor():
                    stack.enter_context(_darwin_resource_fork(state))
                    return verify_darwin_footprint()

                return _fake_vendor_execute(*args, verify_darwin_footprint=inject_before_vendor, **kwargs)

            with _fake_vendor(execute=execute):
                plan, plan_id = fixture.prepare()
                failed, code = fixture.apply(plan, plan_id)
            self.assertEqual((code, failed["status"]), (3, "failed"), failed)
            (row,) = failed["cleanup_legacy"]["receipt"]["payload"]["results"]
            self.assertEqual((row["kind"], row["status"], row["error"]), (
                "trellis-uninstall", "failed", "tree-permissions-unproven",
            ))
            self.assertEqual(state.read_bytes(), b"{}")
            self.assertTrue(_read_darwin_fork(state).startswith(b"isolated extra data"))
            self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin extended attributes")
    def test_darwin_rollback_refuses_fork_drift_on_original_copies_and_live_files_without_writes(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        tree = fixture.project / ".gitnexus"
        agents = fixture.project / "AGENTS.md"
        member = tree / "index/db.bin"
        member.chmod(0o640)
        plan, plan_id = fixture.prepare()
        initial_project = snapshot(fixture.project)
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        receipt = Path(applied["cleanup_legacy"]["receipt_path"])
        rows = {
            Path(row["path"]): Path(row["backup_ref"]["path"])
            for row in applied["cleanup_legacy"]["receipt"]["payload"]["results"]
        }

        def rollback():
            return rollback_cleanup_legacy(
                plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
            )

        for drift in (rows[tree] / member.relative_to(tree), rows[agents], agents):
            with self.subTest(path=drift), _darwin_resource_fork(drift) as extra:
                before = snapshot(fixture.base)
                with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
                    refused, code = rollback()
                lock.assert_not_called()
                self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                self.assertEqual(snapshot(fixture.base), before)
                self.assertEqual(_read_darwin_fork(drift), extra)
        restored, code = rollback()
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(snapshot(fixture.project), initial_project)
        self.assertEqual(stat.S_IMODE(member.stat().st_mode), 0o640)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin extended attributes")
    def test_darwin_directory_rollback_rechecks_original_after_staging(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from sbtd_migration_files import _stage_tree

        fixture = self.fixture
        tree = fixture.project / ".gitnexus"
        plan, plan_id = fixture.prepare()
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        evidence = applied["cleanup_legacy"]
        row = next(row for row in evidence["receipt"]["payload"]["results"] if row["path"] == str(tree))
        backup = Path(row["backup_ref"]["path"])
        member = backup / "index/db.bin"

        with ExitStack() as stack:
            def inject_after_stage(source, state, parent, **options):
                staging = _stage_tree(source, state, parent, **options)
                if source == backup:
                    stack.enter_context(_darwin_resource_fork(member))
                return staging

            with mock.patch("sbtd_migration_files._stage_tree", side_effect=inject_after_stage):
                refused, code = rollback_cleanup_legacy(
                    plan, confirm_cleanup=plan_id, cleanup_receipt_path=Path(evidence["receipt_path"]),
                    environ=fixture.environ,
                )
            self.assertEqual((code, refused["status"]), (3, "failed"), refused)
            self.assertFalse(tree.exists())
            self.assertNotIn("rollback_receipt_path", refused["cleanup_legacy"])
            self.assertEqual(member.read_bytes(), b"\x00db\xff")
            self.assertTrue(_read_darwin_fork(member).startswith(b"isolated extra data"))

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux directory ACLs")
    def test_linux_cleanup_checks_tree_access_and_default_acls_and_restores_plain_tree(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        tree = fixture.project / ".gitnexus"
        member = tree / "index/db.bin"
        member.chmod(0o640)
        nested = member.parent
        original = snapshot(tree)

        for path, default in ((member, False), (nested, True)):
            name = "system.posix_acl_default" if default else "system.posix_acl_access"
            with self.subTest(path=path), _linux_named_access_acl(path, default=default) as acl:
                before = snapshot(fixture.project)
                preview, code = fixture.plan()
                self.assertEqual((code, preview["status"]), (2, "blocked"), preview)
                self.assertIn("POSIX ACL", preview["reason"])
                self.assertEqual(snapshot(fixture.project), before)
                self.assertEqual(os.getxattr(path, name), acl)
        plan, plan_id = fixture.prepare()
        with _linux_named_access_acl(nested, default=True) as acl:
            before = snapshot(fixture.base)
            with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
                refused, code = fixture.apply(plan, plan_id)
            lock.assert_not_called()
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
            self.assertEqual(snapshot(fixture.base), before)
            self.assertEqual(os.getxattr(nested, "system.posix_acl_default"), acl)

        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        evidence = applied["cleanup_legacy"]
        row = next(row for row in evidence["receipt"]["payload"]["results"] if row["path"] == str(tree))
        backup = Path(row["backup_ref"]["path"]) / "index"

        def rollback():
            return rollback_cleanup_legacy(
                plan, confirm_cleanup=plan_id, cleanup_receipt_path=Path(evidence["receipt_path"]),
                environ=fixture.environ,
            )

        with _linux_named_access_acl(backup, default=True) as acl:
            before = snapshot(fixture.base)
            with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
                refused, code = rollback()
            lock.assert_not_called()
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
            self.assertEqual(snapshot(fixture.base), before)
            self.assertEqual(os.getxattr(backup, "system.posix_acl_default"), acl)
        restored, code = rollback()
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(snapshot(tree), original)
        self.assertEqual(stat.S_IMODE(member.stat().st_mode), 0o640)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux directory ACLs")
    def test_linux_cleanup_retains_acl_added_during_tree_withdrawal(self):
        for resource in ("later-file", "private-capture", "nested-directory", "vendor-tree"):
            with self.subTest(resource=resource), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                fixture = CleanupLegacyFixture(Path(directory))
                tree = fixture.project / ".gitnexus"
                first, later = tree / "index/00-first", tree / "index/db.bin"
                first.write_bytes(b"approved first removal")
                later.chmod(0o640)
                protected = later.parent if resource == "nested-directory" else later
                rename = os.rename

                def after_capture(source, destination):
                    rename(source, destination)
                    if resource == "private-capture" and Path(source) == later:
                        stack.enter_context(_linux_named_access_acl(Path(destination)))
                    elif resource != "private-capture" and Path(source) == first:
                        stack.enter_context(_linux_named_access_acl(protected, default=protected.is_dir()))

                if resource == "vendor-tree":
                    protected = fixture.project / ".trellis/nested"
                    protected.mkdir(parents=True)
                    (protected / "state").write_bytes(b"original vendor data")

                    def execute(*args, before_execute, **kwargs):
                        def after_backup():
                            stack.enter_context(_linux_named_access_acl(protected, default=True))
                            before_execute()

                        return _fake_vendor_execute(*args, before_execute=after_backup, **kwargs)

                    with _fake_vendor(execute=execute):
                        plan, plan_id = fixture.prepare()
                        failed, code = fixture.apply(plan, plan_id)
                    self.assertTrue(first.exists())
                    self.assertEqual((protected / "state").read_bytes(), b"original vendor data")
                else:
                    plan, plan_id = fixture.prepare()
                    with mock.patch.object(os, "rename", side_effect=after_capture):
                        failed, code = fixture.apply(plan, plan_id)
                    self.assertFalse(first.exists())
                    if resource != "nested-directory":
                        self.assertEqual(later.read_bytes(), b"\x00db\xff")
                self.assertEqual((code, failed["status"]), (3, "failed"), failed)
                acl = "system.posix_acl_default" if protected.is_dir() else "system.posix_acl_access"
                self.assertTrue(os.getxattr(protected, acl))
                self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux file observations")
    def test_linux_vendor_refuses_saved_content_during_final_mode_check(self):
        from sbtd_cleanup_legacy import _descendant_modes_digest

        fixture = self.fixture
        trellis = fixture.project / ".trellis"
        state = trellis / "workspace/settings.json"
        state.parent.mkdir(parents=True)
        original = b'{"setting":"original"}'
        saved = b'{"setting":"saved in the editor"}'
        state.write_bytes(original)
        mode = state.stat().st_mode

        def execute(*args, before_execute, before_launch=None, **kwargs):
            def observe_modes(path):
                digest = _descendant_modes_digest(path)
                if path == trellis:
                    state.write_bytes(saved)
                return digest

            def finish_preflight():
                with mock.patch("sbtd_cleanup_legacy._descendant_modes_digest", side_effect=observe_modes):
                    before_execute()

            def refuse_test_launch():
                if before_launch is not None:
                    before_launch()
                self.fail("vendor launch accepted an unsaved original")

            return _fake_vendor_execute(
                *args, before_execute=finish_preflight, before_launch=refuse_test_launch, **kwargs,
            )

        with _fake_vendor(execute=execute):
            plan, plan_id = fixture.prepare()
            refused, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, refused["status"]), (3, "failed"), refused)
        self.assertEqual(state.read_bytes(), saved)
        self.assertEqual(state.stat().st_mode, mode)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)
        (row,) = refused["cleanup_legacy"]["receipt"]["payload"]["results"]
        self.assertEqual(row["error"], "state-conflict")
        self.assertEqual((Path(row["backup_ref"]["path"]) / state.relative_to(trellis)).read_bytes(), original)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux vendor observations")
    def test_linux_vendor_requires_original_and_registration_at_launch(self):
        from sbtd_migration_files import _DarwinCutoverObservation

        for refusal in ("backup", "registration"):
            with self.subTest(refusal=refusal), tempfile.TemporaryDirectory() as directory:
                fixture = CleanupLegacyFixture(Path(directory))
                tree = fixture.project / ".trellis"
                tree.mkdir()
                member = tree / "state"
                member.write_bytes(b"original")

                def execute(root, prepared, backup_root, *, before_launch, **kwargs):
                    resources = prepared["payload"]["resources"]
                    index = next(i for i, row in enumerate(resources) if row["kind"] == "vendor-scrub")
                    original = Path(backup_root) / prepared["prepared_id"] / "resources" / f"{index:03d}"
                    recheck = _DarwinCutoverObservation.recheck

                    def check_copy(observation):
                        if observation.path == original:
                            raise ContractError("backup-conflict", "fixture storage cannot verify its copy")
                        recheck(observation)

                    def launch_guard():
                        self.assertEqual(original.read_bytes(), AGENTS_RAW)
                        guard = (
                            mock.patch.object(_DarwinCutoverObservation, "recheck", check_copy)
                            if refusal == "backup" else
                            mock.patch("sbtd_cleanup_legacy._registration_footprint_overlap", return_value=True)
                        )
                        with guard:
                            before_launch()
                        self.fail("vendor launch accepted an unverified original or registration")

                    return _fake_vendor_execute(root, prepared, backup_root, before_launch=launch_guard, **kwargs)

                with _fake_vendor(execute=execute):
                    plan, plan_id = fixture.prepare()
                    result, code = fixture.apply(plan, plan_id)
                self.assertEqual((code, result["status"]), (3, "failed"), result)
                (row,) = result["cleanup_legacy"]["receipt"]["payload"]["results"]
                error = "backup-conflict" if refusal == "backup" else "registration-cleanup-overlap"
                self.assertEqual(row["error"], error)
                self.assertEqual(member.read_bytes(), b"original")
                self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)

    @unittest.skipUnless(os.name == "posix", "POSIX mode fixture")
    def test_retry_rejects_mode_drift_in_completed_backup_before_next_write(self):
        fixture = self.fixture
        plan, plan_id = fixture.prepare()
        with mock.patch("sbtd_cleanup_legacy.write_file", side_effect=OSError("write denied")):
            first, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, first["status"]), (3, "failed"), first)
        receipt = first["cleanup_legacy"]
        row = receipt["receipt"]["payload"]["results"][0]
        self.assertEqual((row["kind"], row["status"]), ("directory-remove", "succeeded"))
        backup = Path(row["backup_ref"]["path"])
        backup.chmod(int(row["mode_before"], 8) ^ 0o020)
        refused, code = fixture.apply(plan, plan_id, Path(receipt["receipt_path"]))
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)
        self.assertTrue((fixture.skills / "trellis-workflow").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX ownership replay")
    def test_posix_pending_file_owner_is_preflighted_before_any_cleanup(self):
        fixture = self.fixture
        config = fixture.home / ".omp/agent/mcp.json"
        plan, plan_id = fixture.prepare()
        before = snapshot(fixture.base)
        lstat = Path.lstat

        def foreign_owner(path):
            info = lstat(path)
            if path != config:
                return info
            fields = list(info)
            fields[stat.ST_UID] = info.st_uid + 1
            return os.stat_result(fields)

        with mock.patch.object(Path, "lstat", foreign_owner):
            blocked, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, blocked["status"]), (2, "blocked"), blocked)
        self.assertEqual(snapshot(fixture.base), before)

    @unittest.skipUnless(os.name == "posix", "POSIX ownership replay")
    def test_directory_cleanup_proves_group_replay_before_deletion(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        tree = fixture.project / ".gitnexus"
        member = tree / "index/db.bin"
        member.chmod(0o640)
        if _set_supplementary_group(member) is None:
            self.skipTest("requires a second assignable group")
        _set_supplementary_group(tree)
        _set_supplementary_group(tree / "index")
        paths = (tree, tree / "index", member)

        def permissions(path):
            info = path.lstat()
            return info.st_uid, info.st_gid, info.st_mode

        expected = [permissions(path) for path in paths]
        plan, plan_id = fixture.prepare()
        before = snapshot(fixture.project)
        with mock.patch("sbtd_migration_files.os.fchown", side_effect=PermissionError("group replay denied")):
            refused, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.project), before)
        self.assertEqual([permissions(path) for path in paths], expected)

        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertFalse(tree.exists())
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, environ=fixture.environ,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(snapshot(fixture.project), before)
        self.assertEqual([permissions(path) for path in paths], expected)

    @unittest.skipUnless(os.name == "posix", "POSIX directory publication")
    def test_directory_cleanup_rehearses_cross_parent_rename_at_recorded_mode(self):
        from sbtd_migration_files import rename_directory_exclusive

        fixture = self.fixture
        tree = fixture.project / ".gitnexus"
        (tree / "index/db.bin").unlink()
        (tree / "index").rmdir()
        tree.chmod(0o555)
        original = tree.lstat()
        plan, plan_id = fixture.prepare()
        before = snapshot(fixture.base)
        rehearsed = []

        def rehearse(source, destination):
            if destination.parent == tree.parent and source.parent != destination.parent:
                info = source.lstat()
                rehearsed.append((info.st_uid, info.st_gid, info.st_mode))
                if not sys.platform.startswith("linux") or os.geteuid() == 0:
                    # Linux checks write access on the moved directory itself.
                    raise PermissionError("unprivileged Linux cross-parent rename denied")
            rename_directory_exclusive(source, destination)

        with mock.patch("sbtd_migration_files.rename_directory_exclusive", side_effect=rehearse):
            refused, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(rehearsed, [(original.st_uid, original.st_gid, original.st_mode)])
        self.assertEqual(snapshot(fixture.base), before)
        self.assertEqual(tree.lstat().st_mode, original.st_mode)

    def test_real_cli_plan_and_refusal_return_one_json_document(self):
        fixture = self.fixture
        env = dict(os.environ, **fixture.environ, PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "onboard.py"),
                "cleanup-legacy",
                "--phase",
                "plan",
                "--projects-root",
                str(fixture.project),
                "--backup-root",
                str(fixture.vault),
                "--json",
            ],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        rejected = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "onboard.py"),
                "cleanup-legacy",
                "--phase",
                "apply",
                "--plan",
                plan["cleanup_legacy"]["plan_path"],
                "--json",
            ],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(rejected.returncode, 2, rejected.stderr)
        self.assertEqual(json.loads(rejected.stdout)["status"], "blocked")
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_looping_selected_configuration_returns_structured_refusal(self):
        fixture = self.fixture
        config = fixture.home / ".codex/config.toml"
        before = snapshot(fixture.project)
        config.unlink()
        config.symlink_to(config.name)
        result = subprocess.run(
            [
                sys.executable, str(SCRIPTS / "onboard.py"), "cleanup-legacy", "--phase", "plan",
                "--projects-root", str(fixture.project), "--backup-root", str(fixture.vault), "--json",
            ],
            env=dict(os.environ, **fixture.environ, PYTHONDONTWRITEBYTECODE="1"),
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "blocked")
        self.assertEqual(result.stderr, "")
        self.assertEqual(snapshot(fixture.project), before)
        self.assertEqual(config.readlink(), Path(config.name))
        self.assertFalse(any(fixture.vault.iterdir()))

    def test_cli_rollback_without_confirmation_returns_blocked_json(self):
        fixture = self.fixture
        plan, plan_id = fixture.prepare()
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        receipt = applied["cleanup_legacy"]["receipt_path"]
        before = snapshot(fixture.project)
        evidence = set(fixture.vault.rglob("*"))
        rejected = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "onboard.py"), "cleanup-legacy",
             "--phase", "rollback", "--plan", str(plan), "--cleanup-receipt", receipt, "--json"],
            env=dict(os.environ, **fixture.environ),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(rejected.returncode, 2, rejected.stderr)
        self.assertEqual(rejected.stderr, "")
        self.assertEqual(json.loads(rejected.stdout)["status"], "blocked")
        self.assertEqual(snapshot(fixture.project), before)
        self.assertEqual(set(fixture.vault.rglob("*")), evidence)

    @unittest.skipUnless(os.name == "nt", "Windows ACL semantics")
    def test_windows_legacy_rollback_requires_native_acl_evidence(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from tests.test_sbtd_retirement import native_file_acl

        fixture = self.fixture
        plan, plan_id = fixture.prepare()
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        agents = fixture.project / "AGENTS.md"
        before = snapshot(fixture.project)
        mode = agents.stat().st_mode
        prior_acl = native_file_acl(agents, world_rights="ReadAttributes")
        edited_acl = native_file_acl(agents, world_rights="ReadData")
        self.assertNotEqual(edited_acl, prior_acl)
        refused, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("native ACL evidence", refused["reason"])
        self.assertEqual(snapshot(fixture.project), before)
        self.assertEqual(agents.stat().st_mode, mode)
        self.assertEqual(native_file_acl(agents), edited_acl)
        self.assertFalse((fixture.skills / "trellis-workflow").exists())

    def test_cli_explicit_skills_root_overrides_environment_and_stays_sealed(self):
        fixture = self.fixture
        custom = fixture.base / "custom-skills"
        selected = custom / "trellis-workflow"
        selected.mkdir(parents=True)
        original = b"---\nname: trellis-workflow\n---\ncustom installation\n"
        (selected / "SKILL.md").write_bytes(original)
        unselected = fixture.skills / "trellis-workflow"
        unselected_before = snapshot(unselected)
        env = dict(fixture.environ, PYTHONDONTWRITEBYTECODE="1")
        command = [sys.executable, "-B", str(SCRIPTS / "onboard.py"), "cleanup-legacy"]
        planned = subprocess.run(
            command
            + [
                "--phase",
                "plan",
                "--projects-root",
                str(fixture.project),
                "--backup-root",
                str(fixture.vault),
                "--global-skills-dir",
                str(custom),
                "--json",
            ],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(planned.returncode, 0, planned.stderr)
        plan = json.loads(planned.stdout)
        self.assertEqual(
            plan["cleanup_legacy"]["plan"]["payload"]["skills_root"], str(custom)
        )
        self.assertEqual((selected / "SKILL.md").read_bytes(), original)

        applied = subprocess.run(
            command
            + [
                "--phase",
                "apply",
                "--plan",
                plan["cleanup_legacy"]["plan_path"],
                "--confirm-cleanup",
                plan["plan_id"],
                "--json",
            ],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(applied.returncode, 0, applied.stderr)
        result = json.loads(applied.stdout)
        self.assertEqual(result["status"], "cleaned")
        self.assertFalse(selected.exists())
        self.assertEqual(snapshot(unselected), unselected_before)
        row = next(
            row
            for row in result["cleanup_legacy"]["receipt"]["payload"]["results"]
            if row["kind"] == "skill-directory"
        )
        self.assertEqual(
            (Path(row["backup_ref"]["path"]) / "SKILL.md").read_bytes(), original
        )

    def _vendor_failed_run(self, *, prepare=_fake_vendor_prepare):
        """Isolated first apply: vendor success, then unchanged .gitnexus failure."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        fixture = CleanupLegacyFixture(Path(temporary.name))
        (fixture.project / ".trellis").mkdir()
        (fixture.project / ".trellis/state.json").write_text("{}")
        with _fake_vendor(prepare=prepare):
            plan_path, plan_id = fixture.prepare()
            with mock.patch(
                "sbtd_cleanup_legacy.remove_reference",
                side_effect=_refuse_gitnexus_removal,
            ):
                envelope, code = fixture.apply(plan_path, plan_id)
        self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
        return (
            fixture,
            plan_path,
            plan_id,
            Path(envelope["cleanup_legacy"]["receipt_path"]),
        )

    @unittest.skipUnless(os.name == "posix", "POSIX mode fixture")
    def test_rollback_restores_all_vendor_effects_in_reverse_once(self):
        import sbtd_cleanup_legacy as cleanup

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        agents.chmod(0o640)
        _set_supplementary_group(agents)
        owner = [agents.stat().st_uid, agents.stat().st_gid]
        trellis = fixture.project / ".trellis"
        trellis.mkdir(mode=0o750)
        state_file = trellis / "state.json"
        state_file.write_bytes(b"{}")
        state_file.chmod(0o600)
        _set_supplementary_group(state_file)
        pruned = fixture.project / "managed"
        pruned.mkdir(mode=0o750)
        nested = pruned / "obsolete.json"
        nested.write_bytes(b'{"old":true}')
        nested.chmod(0o640)
        _set_supplementary_group(nested)
        scrubbed = fixture.project / "vendor-rules.md"
        scrubbed.write_bytes(AGENTS_RAW)
        scrubbed.chmod(0o640)

        def prepare(root, *, environ=None):
            prepared = _fake_vendor_prepare(root, environ=environ)
            payload = prepared["payload"]
            agent, trellis_resource = payload["resources"]
            absent = {"type": "absent", "checksum": None}
            agent.update(kind="vendor-delete", expected_after=absent)

            def resource(index, kind, path, after):
                return {"resource_id": f"trellis-{index:03d}", "kind": kind,
                        "path": str(path), "relative": path.relative_to(root).as_posix(),
                        "before": snapshot(path), "expected_after": after}

            payload["resources"] = [
                agent,
                resource(2, "vendor-delete", nested, absent),
                resource(3, "vendor-scrub", scrubbed, {
                    "type": "file", "checksum": hashlib.sha256(_vendor_scrub(AGENTS_RAW)).hexdigest(),
                }),
                trellis_resource,
                resource(4, "vendor-prune-dir", pruned, absent),
            ]
            return _seal_document(payload, "prepared_id") | {"kind": prepared["kind"]}

        def execute(*args, **kwargs):
            outcome = _fake_vendor_execute(*args, **kwargs)
            scrubbed.chmod(0o600)
            return outcome

        def observed(path):
            info = path.lstat()
            return snapshot(path), info.st_mode, info.st_uid, info.st_gid

        before = {path: observed(path) for path in (agents, trellis, state_file, pruned, nested, scrubbed)}
        with _fake_vendor(prepare=prepare, execute=execute):
            plan, plan_id = fixture.prepare()
            applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertEqual(agents.read_bytes(), AGENTS_CLEAN)
        self.assertEqual(scrubbed.read_bytes(), _vendor_scrub(AGENTS_RAW))
        self.assertFalse(pruned.exists())
        self.assertFalse(trellis.exists())

        receipt = Path(applied["cleanup_legacy"]["receipt_path"])
        rows = applied["cleanup_legacy"]["receipt"]["payload"]["results"]
        marker = next(row for row in rows if row["kind"] == "marker-blocks")
        self.assertEqual(marker["mode_before"], "0640")
        self.assertEqual(marker["posix_owner"], owner)
        self.assertEqual(marker["posix_owner_after"], owner)
        self.assertEqual([agents.stat().st_uid, agents.stat().st_gid], owner)
        vendor = next(row for row in rows if row["kind"] == "trellis-uninstall")
        original = next(row["backup_ref"] for row in vendor["vendor"]["results"] if row["path"] == str(scrubbed))
        backup = Path(original["path"])
        self.assertEqual((backup.read_bytes(), backup.stat().st_mode & 0o777), (AGENTS_RAW, 0o640))

        def rollback(receipt_path):
            return cleanup.rollback_cleanup_legacy(
                plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt_path, environ=fixture.environ,
            )

        old_receipt = fixture.vault / "legacy-without-vendor-modes.json"
        old_payload = json.loads(receipt.read_bytes())["payload"]
        next(row for row in old_payload["results"] if row["kind"] == "trellis-uninstall").pop("vendor_modes_after")
        _write_sealed(old_receipt, old_payload, "receipt_id")
        retired_project = snapshot(fixture.project)
        refused, code = rollback(old_receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"))
        self.assertIn("bound per-target mode evidence", refused["reason"])
        self.assertEqual(snapshot(fixture.project), retired_project)

        vendor_tree_backup = next(
            Path(row["backup_ref"]["path"])
            for row in vendor["vendor"]["results"] if row["path"] == str(trellis)
        )
        backup_state = vendor_tree_backup / state_file.name
        backup_state.chmod(0o644)
        refused, code = rollback(receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.project), retired_project)
        backup_state.chmod(0o600)

        backup.chmod(0o600)
        refused, code = rollback(receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"))
        self.assertEqual(snapshot(fixture.project), retired_project)
        self.assertFalse((fixture.skills / "trellis-workflow").exists())
        backup.chmod(0o640)
        published_modes = []
        replace = os.replace

        def observe_publication(source, target, **kwargs):
            if Path(target).name == scrubbed.name:
                mode = os.stat(source, dir_fd=kwargs.get("src_dir_fd"), follow_symlinks=False).st_mode
                published_modes.append(mode & 0o777)
            return replace(source, target, **kwargs)

        with (
            mock.patch.object(cleanup, "_restore_retired", wraps=cleanup._restore_retired) as restore,
            mock.patch("sbtd_migration_files.os.replace", side_effect=observe_publication),
        ):
            restored, code = rollback(receipt)
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(published_modes, [0o640])
        order = [call.args[2] for call in restore.call_args_list if call.args[2].is_relative_to(fixture.project)]
        self.assertEqual(order, [agents, fixture.project / ".gitnexus", pruned, trellis, scrubbed])
        self.assertEqual({path: observed(path) for path in before}, before)
        self.assertEqual([agents.stat().st_uid, agents.stat().st_gid], owner)
        self.assertEqual(backup.read_bytes(), AGENTS_RAW)

    def test_rollback_restores_vendor_effect_on_pending_marker_target(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture, plan, plan_id, receipt = self._vendor_failed_run()
        pending = fixture.project / ".gitnexus/index/db.bin"
        pending.write_bytes(b"user update after the failed removal")
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        if os.name == "nt":
            self.assertEqual((code, restored["status"]), (2, "blocked"), restored)
            self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), _vendor_scrub(AGENTS_RAW))
            self.assertFalse((fixture.project / ".trellis").exists())
            return
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_RAW)
        self.assertTrue((fixture.project / ".trellis" / "state.json").is_file())
        self.assertTrue((fixture.project / ".gitnexus").is_dir())
        self.assertEqual(pending.read_bytes(), b"user update after the failed removal")

    def test_vendor_execution_requires_complete_sealed_modes(self):
        fixture = self.fixture
        (fixture.project / ".trellis").mkdir()
        execute = mock.Mock()
        with _fake_vendor(execute=execute):
            plan, _ = fixture.prepare()
            payload = json.loads(plan.read_bytes())["payload"]
            vendor = payload["projects"][0]["candidates"][0]
            vendor["vendor_modes_before"].pop(str(fixture.project / "AGENTS.md"))
            _write_sealed(plan, payload, "plan_id")
            plan_id = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
            before = snapshot(fixture.project)
            vault_files = set(fixture.vault.iterdir())
            refused, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("bound per-target mode evidence", refused["reason"])
        self.assertEqual(snapshot(fixture.project), before)
        self.assertEqual(set(fixture.vault.iterdir()), vault_files)
        execute.assert_not_called()

    def test_nested_vendor_overlap_without_bound_target_blocks_before_apply(self):
        fixture = self.fixture
        trellis = fixture.project / ".trellis"
        trellis.mkdir()
        nested = fixture.project / ".gitnexus" / "index" / "db.bin"

        def prepare(root, *, environ=None):
            prepared = _fake_vendor_prepare(root, environ=environ)
            payload = prepared["payload"]
            payload["resources"].insert(0, {
                "resource_id": "trellis-002", "kind": "vendor-delete",
                "path": str(nested), "relative": nested.relative_to(root).as_posix(),
                "before": snapshot(nested), "expected_after": {"type": "absent", "checksum": None},
            })
            return _seal_document(payload, "prepared_id") | {"kind": prepared["kind"]}

        execute = mock.Mock()
        before = snapshot(fixture.project)
        with _fake_vendor(prepare=prepare, execute=execute):
            plan, code = fixture.plan()
            self.assertEqual((code, plan["status"]), (2, "blocked"), plan)
            self.assertIn("without a bound transition", plan["reason"])
            path = Path(plan["cleanup_legacy"]["plan_path"])
            blocked, code = fixture.apply(path, plan["plan_id"])
        self.assertEqual((code, blocked["status"]), (2, "blocked"), blocked)
        self.assertEqual(snapshot(fixture.project), before)
        execute.assert_not_called()

    def _forget_vendor_receipt_permissions(self, plan, receipt):
        from sbtd_migration_files import save_document

        payload = json.loads(plan.read_bytes())["payload"]
        payload.pop("graftRetirement")
        payload.pop("purpose")
        payload.pop("darwin_metadata_before", None)  # Not present in the released rc.2 plan.
        payload["projects"][0]["candidates"][0].pop("vendor_modes_before")
        payload["projects"][0]["candidates"][0].pop("vendor_owners_before", None)
        for group in (payload["projects"][0], payload["shared"]["skills"]):
            for candidate in group["candidates"]:
                candidate.pop("posix_tree_permissions_before", None)
        original_receipt = json.loads(receipt.read_bytes())["payload"]
        historical_plan = _seal_document(payload, "plan_id")
        plan_id = historical_plan["plan_id"]
        vault = plan.parent
        plan = vault / f"cleanup-legacy-plan-{plan_id}.json"
        save_document(plan, historical_plan, private_root=vault)
        previous = _with_fixture_cleanup_backups(vault, original_receipt, plan_id)
        previous.pop("previous_receipt_id", None)
        for row in previous["results"]:
            for key in ("vendor_modes_after", "mode_before", "mode_after",
                        "posix_owner", "posix_owner_after",
                        "descendant_modes_digest_before", "vendor_descendant_modes_before"):
                row.pop(key, None)
        document = _seal_document(previous, "receipt_id")
        receipt = vault / f"cleanup-legacy-receipt-{document['receipt_id']}.json"
        save_document(receipt, document, private_root=vault)
        return plan, plan_id, receipt

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin extended attributes")
    def test_darwin_rc2_retry_observes_pending_live_and_vendor_backup_without_granting_rollback(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture, plan, _plan_id, receipt = self._vendor_failed_run()
        plan, plan_id, receipt = self._forget_vendor_receipt_permissions(plan, receipt)
        plan_bytes, receipt_bytes = plan.read_bytes(), receipt.read_bytes()
        agents = fixture.project / "AGENTS.md"
        vendor = json.loads(receipt_bytes)["payload"]["results"][0]["vendor"]["results"]
        backup = next(Path(row["backup_ref"]["path"]) for row in vendor if row["path"] == str(agents))
        for drift in (fixture.project / ".gitnexus/index/db.bin", agents, backup):
            with self.subTest(path=drift), _darwin_resource_fork(drift) as extra:
                before = snapshot(fixture.base)
                with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
                    refused, code = fixture.apply(plan, plan_id, receipt)
                lock.assert_not_called()
                self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                self.assertEqual(snapshot(fixture.base), before)
                self.assertEqual(_read_darwin_fork(drift), extra)
        completed, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, completed["status"]), (0, "cleaned"), completed)
        self.assertEqual(agents.read_bytes(), AGENTS_CLEAN)
        self.assertFalse((fixture.project / ".gitnexus").exists())
        self.assertEqual((plan.read_bytes(), receipt.read_bytes()), (plan_bytes, receipt_bytes))
        forward_receipt = Path(completed["cleanup_legacy"]["receipt_path"])
        before = snapshot(fixture.base)
        with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
            refused, code = rollback_cleanup_legacy(
                plan, confirm_cleanup=plan_id, cleanup_receipt_path=forward_receipt, environ=fixture.environ,
            )
        lock.assert_not_called()
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)


    def test_legacy_vendor_receipt_retries_without_claiming_unknown_modes(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture, plan, _plan_id, receipt = self._vendor_failed_run()
        plan, plan_id, receipt = self._forget_vendor_receipt_permissions(plan, receipt)

        refused, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), _vendor_scrub(AGENTS_RAW))
        old_bytes = receipt.read_bytes()
        clock = json.loads(old_bytes)["payload"]["finished_at"]
        with mock.patch("sbtd_cleanup_legacy._now", return_value=clock):
            retry, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, retry["status"]), (0, "cleaned"), retry)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_CLEAN)
        self.assertFalse((fixture.project / ".trellis").exists())
        self.assertFalse((fixture.project / ".gitnexus").exists())
        row = next(row for row in retry["cleanup_legacy"]["receipt"]["payload"]["results"]
                   if row["kind"] == "marker-blocks")
        self.assertIsNone(row["mode_before"])
        again, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, again["status"]), (0, "cleaned"), again)
        self.assertEqual(again["cleanup_legacy"], retry["cleanup_legacy"])
        self.assertEqual(receipt.read_bytes(), old_bytes)

    @unittest.skipUnless(os.name == "posix", "POSIX forward-only retry")
    def test_legacy_vendor_deleted_file_retries_forward_without_rollback(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        def prepare(root, *, environ=None):
            prepared = _fake_vendor_prepare(root, environ=environ)
            payload = prepared["payload"]
            payload["resources"][0].update(kind="vendor-delete", expected_after={"type": "absent", "checksum": None})
            return _seal_document(payload, "prepared_id") | {"kind": prepared["kind"]}

        fixture, plan, _plan_id, receipt = self._vendor_failed_run(prepare=prepare)
        agents = fixture.project / "AGENTS.md"
        self.assertFalse(agents.exists())
        plan, plan_id, receipt = self._forget_vendor_receipt_permissions(plan, receipt)
        retry, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, retry["status"]), (0, "cleaned"), retry)
        self.assertEqual(agents.read_bytes(), AGENTS_CLEAN)
        self.assertFalse((fixture.project / ".gitnexus").exists())
        row = next(row for row in retry["cleanup_legacy"]["receipt"]["payload"]["results"]
                   if row["kind"] == "marker-blocks")
        self.assertIsNone(row["mode_before"])
        self.assertNotIn("posix_owner", row)
        self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), AGENTS_RAW)
        before = snapshot(fixture.base)
        refused, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=Path(retry["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)

    def test_retry_uses_successful_vendor_after_states_for_remaining_candidates(self):
        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        (fixture.project / ".trellis").mkdir()
        (fixture.project / ".trellis/state.json").write_text("{}")
        vendor_after = _vendor_scrub(AGENTS_RAW) + b"<!-- vendor-extra -->\n"

        def prepare_with_extra(root, *, environ=None):
            prepared = _fake_vendor_prepare(root, environ=environ)
            prepared["payload"]["resources"][0]["expected_after"] = {
                "type": "file",
                "checksum": hashlib.sha256(vendor_after).hexdigest(),
            }
            prepared["prepared_id"] = hashlib.sha256(
                canonical_json_bytes(prepared["payload"])
            ).hexdigest()
            return prepared

        def execute_with_extra(root, prepared, backup_root, **kwargs):
            outcome = _fake_vendor_execute(root, prepared, backup_root, **kwargs)
            agents.write_bytes(vendor_after)
            outcome["results"][0]["after"] = snapshot(agents)
            outcome["results"][0]["status"] = "scrubbed"
            return outcome

        with (
            mock.patch(
                "sbtd_trellis_uninstall.prepare_trellis_uninstall",
                side_effect=prepare_with_extra,
            ),
            mock.patch(
                "sbtd_trellis_uninstall.execute_trellis_uninstall",
                side_effect=execute_with_extra,
            ),
        ):
            plan_path, plan_id = fixture.prepare()
            with mock.patch(
                "sbtd_cleanup_legacy.remove_reference",
                side_effect=_refuse_gitnexus_removal,
            ):
                first, code = fixture.apply(plan_path, plan_id)
        self.assertEqual((code, first["status"]), (3, "failed"), first)
        self.assertEqual(agents.read_bytes(), vendor_after)
        receipt_path = Path(first["cleanup_legacy"]["receipt_path"])
        retry, code = fixture.apply(plan_path, plan_id, receipt_path)
        self.assertEqual((code, retry["status"]), (0, "cleaned"), retry)
        self.assertEqual(agents.read_bytes(), AGENTS_CLEAN)
        marker_row = next(
            row
            for row in retry["cleanup_legacy"]["receipt"]["payload"]["results"]
            if row["kind"] == "marker-blocks"
        )
        self.assertEqual(
            Path(marker_row["backup_ref"]["path"]).read_bytes(), AGENTS_RAW
        )

    def test_vendor_scrub_then_unchanged_failure_retries_from_original_backup(self):
        fixture, plan_path, plan_id, receipt = self._vendor_failed_run()
        self.assertFalse((fixture.project / ".trellis").exists())
        self.assertEqual(
            (fixture.project / "AGENTS.md").read_bytes(), _vendor_scrub(AGENTS_RAW)
        )
        retry, code = fixture.apply(plan_path, plan_id, receipt)
        self.assertEqual((code, retry["status"]), (0, "cleaned"), retry)
        self.assertFalse((fixture.project / ".gitnexus").exists())
        # Both legacy blocks removed; graft fence and own rules byte-exact.
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_CLEAN)
        rows = retry["cleanup_legacy"]["receipt"]["payload"]["results"]
        self.assertTrue(all(row["status"] == "succeeded" for row in rows))
        agents_row = next(row for row in rows if row["kind"] == "marker-blocks")
        self.assertEqual(
            agents_row["before"],
            {"type": "file", "checksum": hashlib.sha256(AGENTS_RAW).hexdigest()},
        )
        # The pending edit rendered from the reused immutable original backup.
        self.assertEqual(
            Path(agents_row["backup_ref"]["path"]).read_bytes(), AGENTS_RAW
        )
        again, code = fixture.apply(
            plan_path,
            plan_id,
            Path(retry["cleanup_legacy"]["receipt_path"]),
        )
        self.assertEqual((code, again["status"]), (0, "cleaned"), again)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_CLEAN)

    def test_vendor_leaving_only_legacy_block_writes_rendered_file_on_retry(self):
        fixture = self.fixture
        (fixture.project / "AGENTS.md").write_bytes(AGENTS_LEGACY_ONLY)
        (fixture.project / ".trellis").mkdir()
        (fixture.project / ".trellis/state.json").write_text("{}")
        with _fake_vendor():
            plan_path, plan_id = fixture.prepare()
            with mock.patch(
                "sbtd_cleanup_legacy.remove_reference",
                side_effect=_refuse_gitnexus_removal,
            ):
                envelope, code = fixture.apply(plan_path, plan_id)
            self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
            # The vendor left only the legacy gitnexus block behind.
            self.assertEqual(
                (fixture.project / "AGENTS.md").read_bytes(), AGENTS_ONLY_SCRUBBED
            )
            retry, code = fixture.apply(
                plan_path, plan_id, Path(envelope["cleanup_legacy"]["receipt_path"])
            )
            self.assertEqual((code, retry["status"]), (0, "cleaned"), retry)
        # Both blocks were the whole file: the planned outcome keeps the
        # original file with exactly the rendered block-free bytes (the one
        # newline that separated the two legacy blocks).
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), b"\n")
        rows = retry["cleanup_legacy"]["receipt"]["payload"]["results"]
        agents_row = next(row for row in rows if row["kind"] == "marker-blocks")
        self.assertEqual(agents_row["status"], "succeeded")
        self.assertEqual(
            agents_row["after"],
            {"type": "file", "checksum": hashlib.sha256(b"\n").hexdigest()},
        )

    def test_retry_rejects_tampered_vendor_transition(self):
        from sbtd_migration_files import save_document

        def vendor_outcome(payload):
            row = next(
                r for r in payload["results"] if r["kind"] == "trellis-uninstall"
            )
            return row["vendor"]

        def vendor_results(payload):
            return vendor_outcome(payload)["results"]

        def scrub_result(payload):
            return next(
                r for r in vendor_results(payload) if r["kind"] == "vendor-scrub"
            )

        cases = {
            "after": lambda fixture, payload: scrub_result(payload).update(
                after={"type": "file", "checksum": "0" * 64}
            ),
            "backup-state": lambda fixture, payload: scrub_result(payload)[
                "backup_ref"
            ].update(state={"type": "file", "checksum": "0" * 64}),
            "backup-path": lambda fixture, payload: scrub_result(payload)[
                "backup_ref"
            ].update(path=str(fixture.project / "AGENTS.md")),
            "unlisted-path": lambda fixture, payload: vendor_results(payload).append(
                dict(scrub_result(payload), path=str(fixture.project / "OTHER.md"))
            ),
            "duplicate-path": lambda fixture, payload: vendor_results(payload).append(
                dict(scrub_result(payload))
            ),
            "exit": lambda fixture, payload: vendor_outcome(payload).update(exit=1),
            "exit-bool": lambda fixture, payload: vendor_outcome(payload).update(
                exit=False
            ),
            "resource-id": lambda fixture, payload: scrub_result(payload).update(
                resource_id="trellis-999"
            ),
            "kind": lambda fixture, payload: scrub_result(payload).update(
                kind="vendor-delete"
            ),
            "relative": lambda fixture, payload: scrub_result(payload).update(
                relative="OTHER.md"
            ),
            "status": lambda fixture, payload: scrub_result(payload).update(
                status="removed"
            ),
            "null-first-result": lambda fixture, payload: vendor_results(
                payload
            ).__setitem__(0, None),
            "failed-vendor-not-mapping": lambda fixture, payload: payload["results"][
                -1
            ].update(vendor=[]),
            "failed-vendor-null-results": lambda fixture, payload: payload["results"][
                -1
            ].update(vendor={"status": "failed", "results": None}),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                fixture, plan_path, plan_id, receipt = self._vendor_failed_run()
                document = json.loads(receipt.read_text())
                mutate(fixture, document["payload"])
                document = _seal_document(document["payload"], "receipt_id")
                modified = fixture.vault / f"cleanup-legacy-receipt-{document['receipt_id']}.json"
                receipt.unlink()
                save_document(modified, document, private_root=fixture.vault)
                envelope, code = fixture.apply(plan_path, plan_id, modified)
                self.assertEqual((code, envelope["status"]), (2, "blocked"), envelope)
                self.assertEqual(
                    (fixture.project / "AGENTS.md").read_bytes(),
                    _vendor_scrub(AGENTS_RAW),
                )
                self.assertTrue((fixture.project / ".gitnexus").is_dir())

    def test_retry_rejects_null_prepared_resource(self):
        fixture, plan_path, _plan_id, receipt = self._vendor_failed_run()
        plan = json.loads(plan_path.read_text())
        candidate = plan["payload"]["projects"][0]["candidates"][0]
        candidate["trellis"]["payload"]["resources"].append(None)
        candidate["trellis"]["prepared_id"] = hashlib.sha256(
            canonical_json_bytes(candidate["trellis"]["payload"])
        ).hexdigest()
        plan["plan_id"] = hashlib.sha256(
            canonical_json_bytes(plan["payload"])
        ).hexdigest()
        plan_path.write_text(json.dumps(plan))
        document = json.loads(receipt.read_text())
        document["payload"]["plan_id"] = plan["plan_id"]
        row = next(
            r
            for r in document["payload"]["results"]
            if r["kind"] == "trellis-uninstall"
        )
        row["vendor"]["prepared_id"] = candidate["trellis"]["prepared_id"]
        document["receipt_id"] = hashlib.sha256(
            canonical_json_bytes(document["payload"])
        ).hexdigest()
        receipt.write_text(json.dumps(document))
        envelope, code = fixture.apply(plan_path, plan["plan_id"], receipt)
        self.assertEqual((code, envelope["status"]), (2, "blocked"), envelope)
        self.assertEqual(
            (fixture.project / "AGENTS.md").read_bytes(), _vendor_scrub(AGENTS_RAW)
        )
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    def test_retry_rejects_agents_edit_after_vendor_scrub(self):
        fixture, plan_path, plan_id, receipt = self._vendor_failed_run()
        edited = _vendor_scrub(AGENTS_RAW) + b"\nuser note\n"
        (fixture.project / "AGENTS.md").write_bytes(edited)
        envelope, code = fixture.apply(plan_path, plan_id, receipt)
        self.assertEqual((code, envelope["status"]), (2, "blocked"), envelope)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), edited)
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    def test_partial_vendor_outcome_stays_blocked_on_retry(self):
        fixture = self.fixture
        (fixture.project / ".trellis").mkdir()
        (fixture.project / ".trellis/state.json").write_text("{}")
        partial_execute = lambda *args, **kwargs: _fake_vendor_execute(
            *args, partial=True, **kwargs
        )
        with _fake_vendor(execute=partial_execute):
            plan_path, plan_id = fixture.prepare()
            envelope, code = fixture.apply(plan_path, plan_id)
            self.assertEqual((code, envelope["status"]), (3, "failed"), envelope)
            # The partial vendor scrubbed AGENTS.md but kept .trellis.
            self.assertEqual(
                (fixture.project / "AGENTS.md").read_bytes(), _vendor_scrub(AGENTS_RAW)
            )
            self.assertTrue((fixture.project / ".trellis").is_dir())
            retry, code = fixture.apply(
                plan_path, plan_id, Path(envelope["cleanup_legacy"]["receipt_path"])
            )
        self.assertEqual((code, retry["status"]), (2, "blocked"), retry)
        self.assertEqual(
            (fixture.project / "AGENTS.md").read_bytes(), _vendor_scrub(AGENTS_RAW)
        )
        self.assertTrue((fixture.project / ".trellis").is_dir())
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    def test_retry_after_second_failure_at_pending_agents_write(self):
        fixture, plan_path, plan_id, receipt = self._vendor_failed_run()
        with mock.patch(
            "sbtd_cleanup_legacy.write_file", side_effect=OSError("write denied")
        ):
            second, code = fixture.apply(plan_path, plan_id, receipt)
        self.assertEqual((code, second["status"]), (3, "failed"), second)
        # .gitnexus completed; AGENTS.md is unchanged at the vendor state, not
        # a partial cleanup that would demand reconciliation.
        self.assertFalse((fixture.project / ".gitnexus").exists())
        self.assertEqual(
            (fixture.project / "AGENTS.md").read_bytes(), _vendor_scrub(AGENTS_RAW)
        )
        third, code = fixture.apply(
            plan_path, plan_id, Path(second["cleanup_legacy"]["receipt_path"])
        )
        self.assertEqual((code, third["status"]), (0, "cleaned"), third)
        self.assertEqual((fixture.project / "AGENTS.md").read_bytes(), AGENTS_CLEAN)


class RetirementPlanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.fixture = CleanupLegacyFixture(Path(self.temporary.name))

    def _module(self):
        module = mock.Mock()
        module.inspect_retirement.return_value = {"items": []}
        module.merge_reports.return_value = {"items": []}
        module.render_candidates.return_value = {
            "candidates": [],
            "stop": False,
            "preserved": [],
            "blocked": [],
            "manual": [],
        }
        return module

    def test_evidence_outside_vault_is_rejected_before_inspection(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import plan_cleanup_legacy

        fixture = self.fixture
        outside = fixture.base / "evidence.json"
        outside.write_text("{}")
        with self.assertRaises(ContractError):
            plan_cleanup_legacy(
                [fixture.project],
                fixture.vault,
                skills_root=fixture.skills,
                environ=fixture.environ,
                retirement_evidence=str(outside),
            )
        self.assertFalse(any(fixture.vault.iterdir()))

    def test_reset_preview_is_stable_and_confirm_mismatch_writes_nothing(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import plan_reset_retirement

        fixture = self.fixture
        selections = {
            "host": None,
            "configs": [],
            "projects": [str(fixture.project)],
            "vault": None,
            "retiring_launchers": [],
        }
        module = self._module()
        with mock.patch("sbtd_cleanup_legacy._retirement", return_value=module):
            first = plan_reset_retirement(selections=selections, report={"items": []})
            second = plan_reset_retirement(selections=selections, report={"items": []})
        self.assertEqual(first["status"], "nothing-to-clean")
        self.assertEqual(first["plan_id"], second["plan_id"])
        self.assertFalse(first["writes"])
        self.assertFalse(any(fixture.vault.iterdir()))
        self.assertEqual(first["plan"]["payload"]["projects"], [])
        self.assertNotIn("created_at", first["plan"]["payload"])
        with mock.patch("sbtd_cleanup_legacy._retirement", return_value=module):
            with self.assertRaises(ContractError):
                plan_reset_retirement(
                    selections=selections,
                    vault=fixture.vault,
                    report={"items": []},
                    confirm="0" * 64,
                )
        self.assertFalse(any(fixture.vault.iterdir()))

    def test_rollback_restores_every_cleaned_target_and_refuses_mode_drift(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        before = agents.read_bytes()
        mode = agents.stat().st_mode & 0o777
        path, plan_id = fixture.prepare()
        applied, code = fixture.apply(path, plan_id)
        self.assertEqual(code, 0, applied)
        after_mode = agents.stat().st_mode & 0o777
        agents.chmod(after_mode ^ 0o200)
        refused, code = rollback_cleanup_legacy(
            path,
            confirm_cleanup=plan_id,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertNotEqual(agents.read_bytes(), before)
        agents.chmod(after_mode)
        restored, code = rollback_cleanup_legacy(
            path,
            confirm_cleanup=plan_id,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        if os.name == "nt":
            self.assertEqual((code, restored["status"]), (2, "blocked"), restored)
            self.assertNotEqual(agents.read_bytes(), before)
            self.assertFalse((fixture.project / ".gitnexus").exists())
            return
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(agents.read_bytes(), before)
        self.assertEqual(agents.stat().st_mode & 0o777, mode)
        self.assertTrue((fixture.project / ".gitnexus").is_dir())
        self.assertTrue((fixture.skills / "trellis-workflow").is_dir())
        again, code = rollback_cleanup_legacy(
            path,
            confirm_cleanup=plan_id,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, again["status"]), (2, "blocked"), again)
        self.assertEqual(agents.read_bytes(), before)


def _seal_document(payload, id_key):
    return {
        "schema_version": 1,
        "payload": payload,
        id_key: hashlib.sha256(canonical_json_bytes(payload)).hexdigest(),
    }


def _write_sealed(path, payload, id_key):
    path.write_bytes(canonical_json_bytes(_seal_document(payload, id_key)))


def _with_fixture_cleanup_backups(vault, receipt, plan_id):
    """Place fixture originals at the slots the re-sealed plan would produce."""
    source = vault / receipt["plan_id"] / "cleanup"
    destination = require_private_directory(vault / plan_id, create=True) / "cleanup"
    shutil.copytree(source, destination)
    results = []
    for row in receipt["results"]:
        backup = row["backup_ref"]
        original = Path(backup["path"])
        if original.parent == source:
            backup = {**backup, "path": str(destination / original.name)}
        results.append({**row, "backup_ref": backup})
    return {**receipt, "plan_id": plan_id, "results": results}


def _operation_result(target, owner, selector, before, after, backup):
    identity = resource_id(owner, target)
    return {
        "phase": "deploy",
        "resource_id": identity,
        "operation_ids": [operation_id("deploy", identity, selector)],
        "dependent_projects": [str(Path(target).parent)],
        "status": "succeeded",
        "backup_ref": None if backup is None else {"path": str(backup), "state": before},
        "before": before,
        "after": after,
        "error": None,
    }


def _append_managed_server(config: Path, home: Path):
    from tests.test_sbtd_retirement import released_codex_mcp_bytes

    launcher = home / "sbtd_graft_entry.py"
    node = home / "node"
    cli = home / "cli.js"
    python = home / "python"
    for path, payload in (
        (launcher, b"launcher"),
        (node, b"node"),
        (cli, b"cli"),
        (python, b"python"),
    ):
        path.write_bytes(payload)
    before = config.read_bytes()
    args = ["-E", "-s", str(launcher), "mcp", "--node", str(node), "--entry", str(cli)]
    config.write_bytes(released_codex_mcp_bytes(before, {"sbtd-graft": {"command": str(python), "args": args}}))
    return before, launcher


class RetirementArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        from tests.test_sbtd_retirement import RC2_GRAFT_FENCE

        self.fixture = CleanupLegacyFixture(Path(self.temporary.name))
        (self.fixture.project / "AGENTS.md").write_bytes(AGENTS_BEFORE_GRAFT + RC2_GRAFT_FENCE)

    def _fence_evidence(self):
        return self._evidence_descriptor(self._fence_result())

    def _fence_result(self):
        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        backup = fixture.vault / "agents-before.md"
        backup.write_bytes(AGENTS_BEFORE_GRAFT)
        return _operation_result(
            str(agents),
            "markdown",
            "graft-agents",
            snapshot(backup),
            snapshot(agents),
            backup,
        )

    def test_reset_uses_explicit_private_copy_of_project_original(self):
        from sbtd_cleanup_legacy import plan_reset_retirement

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        live = agents.read_bytes()
        original = fixture.project / ".sbtd" / "agents-before.md"
        copy = fixture.vault / "private-agents-before.md"
        copy.write_bytes(AGENTS_BEFORE_GRAFT)
        copy.chmod(0o600)
        result = _operation_result(
            str(agents), "markdown", "graft-agents", snapshot(copy), snapshot(agents), original,
        )
        results = fixture.vault / "historical-operations.json"
        results.write_bytes(canonical_json_bytes({"graftWiring": {"operationResults": [result]}}))
        options = {
            "selections": {
                "host": "codex",
                "configs": [{"role": "codex-mcp", "path": str(fixture.home / ".codex/config.toml")}],
                "projects": [str(fixture.project)],
                "vault": str(fixture.vault), "retiring_launchers": [],
            },
            "evidence": [{
                "kind": "operation-results", "path": str(results),
                "backup_copies": {str(original): str(copy)},
            }],
            "vault": fixture.vault,
            "environ": fixture.environ,
        }
        preview = plan_reset_retirement(**options)
        self.assertEqual(preview["status"], "planned", preview)
        self.assertEqual(agents.read_bytes(), live)
        applied = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((applied["status"], applied["writes"]), ("cleaned", True), applied)
        self.assertEqual(agents.read_bytes(), AGENTS_BEFORE_GRAFT)
        self.assertEqual(copy.read_bytes(), AGENTS_BEFORE_GRAFT)
        self.assertFalse(original.exists())
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    def _evidence_descriptor(self, *records):
        fixture = self.fixture
        results = fixture.vault / "operation-results.json"
        results.write_bytes(
            json.dumps({"graftWiring": {"operationResults": list(records)}}).encode()
        )
        descriptor = fixture.vault / "descriptor.json"
        _write_sealed(
            descriptor,
            {
                "schema": "sbtd-retirement-evidence/1",
                "items": [{"kind": "operation-results", "path": str(results)}],
            },
            "descriptor_id",
        )
        return descriptor

    @unittest.skipUnless(os.name == "posix", "POSIX mixed cleanup and launcher aliases")
    def test_standalone_cleanup_preserves_launchers_needed_for_rollback(self):
        for location in ("gitnexus", "trellis", "retargeted-alias", "unrelated-trellis"):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as directory, _fake_vendor():
                fixture = self.fixture = CleanupLegacyFixture(Path(directory))
                graph = fixture.project / ".gitnexus"
                trellis = fixture.project / ".trellis"
                if location in {"trellis", "unrelated-trellis"}:
                    trellis.mkdir()
                config = fixture.home / ".codex/config.toml"
                foreign = b'[mcp_servers.neighbor]\ncommand = "ordinary-tool"\n'
                config.write_bytes(foreign)
                runtime_dir = {"gitnexus": graph, "trellis": trellis}.get(location, fixture.home)
                _, launcher = _append_managed_server(config, runtime_dir)
                if location == "retargeted-alias":
                    physical = graph / launcher.name
                    physical.write_bytes(launcher.read_bytes())
                original = fixture.vault / "before.toml"
                original.write_bytes(foreign)
                registration = config.read_bytes()
                descriptor = self._evidence_descriptor(_operation_result(
                    str(config), "toml", "graft-mcp", snapshot(original), snapshot(config), original,
                ))

                def preview():
                    return plan_cleanup_legacy(
                        [fixture.project], fixture.vault, skills_root=fixture.skills,
                        environ=fixture.environ, retirement_evidence=str(descriptor),
                    )

                planned, code = preview()
                plan = Path(planned["cleanup_legacy"]["plan_path"])
                plan_id = planned["plan_id"]
                if location == "unrelated-trellis":
                    self.assertEqual((code, planned["status"]), (0, "planned"), planned)
                    applied, code = fixture.apply(plan, plan_id)
                    self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
                    self.assertFalse(trellis.exists())
                    self.assertTrue(launcher.is_file())
                    self.assertEqual(config.read_bytes(), foreign)
                    continue

                if location == "retargeted-alias":
                    self.assertEqual((code, planned["status"]), (0, "planned"), planned)
                    launcher.unlink()
                    launcher.symlink_to(physical)
                else:
                    self.assertEqual((code, planned["status"]), (2, "blocked"), planned)
                    self.assertIn("needed for rollback", planned["reason"])
                self.assertEqual(planned["cleanup_legacy"]["plan"]["payload"]["graftRetirement"]["candidates"][0]["path"], str(config))
                before = snapshot(fixture.project), snapshot(fixture.vault)
                with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
                    refused, code = fixture.apply(plan, plan_id)
                lock.assert_not_called()
                self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                self.assertIn("needed for rollback", refused["reason"])
                self.assertEqual((snapshot(fixture.project), snapshot(fixture.vault)), before)
                self.assertEqual(config.read_bytes(), registration)
                self.assertEqual(launcher.read_bytes(), b"launcher")

    @unittest.skipUnless(os.name == "posix", "POSIX mixed cleanup fixture")
    def test_standalone_transition_requires_latest_complete_unrolled_receipt(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import inspect_standalone_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config = fixture.home / ".codex/config.toml"
        config.write_bytes(b"[mcp_servers.neighbor]\ncommand = 'npx'\n")
        original, _ = _append_managed_server(config, fixture.home)
        live = config.read_bytes()
        backup = fixture.vault / "before.toml"
        backup.write_bytes(original)
        descriptor = self._evidence_descriptor(_operation_result(
            str(config), "toml", "graft-mcp", snapshot(backup), snapshot(config), backup,
        ))
        preview, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(descriptor),
        )
        self.assertEqual((code, preview["status"]), (0, "planned"), preview)
        plan = Path(preview["cleanup_legacy"]["plan_path"])
        applied, code = fixture.apply(plan, preview["plan_id"])
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        receipt = Path(applied["cleanup_legacy"]["receipt_path"])
        retired = config.read_bytes()
        options = {
            "vault": fixture.vault, "environ": fixture.environ,
            "expected_roots": {str(fixture.project)}, "expected_targets": {str(config)},
        }
        before = snapshot(fixture.base)
        with mock.patch("sbtd_cleanup_legacy._inspect_graft", side_effect=AssertionError("no ambient inspection")):
            proof = inspect_standalone_retirement(plan, receipt, **options)
        self.assertEqual(snapshot(fixture.base), before)
        self.assertEqual(proof["plan_ref"]["state"], snapshot(plan))
        self.assertEqual(proof["receipt_ref"]["state"], snapshot(receipt))
        self.assertEqual(set(proof["transitions"]), {str(config)})
        row = proof["transitions"][str(config)]["row"]
        self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), live)
        self.assertEqual(row["after"], snapshot(config))
        with self.assertRaises(ContractError):
            inspect_standalone_retirement(plan, receipt, **{**options, "expected_targets": set()})

        saved = receipt.read_bytes()
        receipt.write_bytes(saved + b"\n")
        with self.assertRaises(ContractError):
            inspect_standalone_retirement(plan, receipt, **options)
        receipt.write_bytes(saved)

        journal = Path(row["retirement_receipt"])
        saved = journal.read_bytes()
        journal.unlink()
        with self.assertRaises(ContractError):
            inspect_standalone_retirement(plan, receipt, **options)
        before = snapshot(fixture.base)
        missing, code = fixture.apply(plan, preview["plan_id"], receipt)
        self.assertEqual((code, missing["status"]), (2, "blocked"), missing)
        self.assertEqual(snapshot(fixture.base), before)
        self.assertFalse(journal.exists())
        journal.touch(mode=0o600)
        journal.write_bytes(saved)

        for retry_receipt in (receipt, None):
            with self.subTest(retry_receipt=retry_receipt):
                before = snapshot(fixture.base)
                rerun, code = fixture.apply(plan, preview["plan_id"], retry_receipt)
                self.assertEqual((code, rerun["status"]), (0, "cleaned"), rerun)
                self.assertEqual(rerun["cleanup_legacy"], applied["cleanup_legacy"])
                self.assertEqual(snapshot(fixture.base), before)
                self.assertEqual(inspect_standalone_retirement(plan, receipt, **options), proof)

        config.write_bytes(retired + b"# independent edit\n")
        before = snapshot(fixture.base)
        refused, code = fixture.apply(plan, preview["plan_id"], receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)
        config.write_bytes(retired)

        from sbtd_migration_files import save_document

        original_document = json.loads(receipt.read_bytes())
        latest_payload = {**original_document["payload"], "previous_receipt_id": original_document["receipt_id"]}
        latest_document = _seal_document(latest_payload, "receipt_id")
        latest = fixture.vault / f"cleanup-legacy-receipt-{latest_document['receipt_id']}.json"
        save_document(latest, latest_document, private_root=fixture.vault)
        with self.assertRaises(ContractError) as stale:
            inspect_standalone_retirement(plan, receipt, **options)
        self.assertEqual(stale.exception.code, "cleanup-receipt-stale")
        self.assertEqual(inspect_standalone_retirement(plan, latest, **options)["transitions"], proof["transitions"])
        later = (datetime.fromisoformat(latest_payload["finished_at"]) + timedelta(seconds=1)).isoformat()
        for predecessor in (original_document["receipt_id"], "0" * 64):
            with self.subTest(predecessor=predecessor):
                competing = _seal_document({
                    **latest_payload,
                    "previous_receipt_id": predecessor,
                    "finished_at": later,
                }, "receipt_id")
                competing_path = fixture.vault / f"cleanup-legacy-receipt-{competing['receipt_id']}.json"
                save_document(competing_path, competing, private_root=fixture.vault)
                before = snapshot(fixture.base)
                for attempt in (None, latest, competing_path):
                    refused, code = fixture.apply(plan, preview["plan_id"], attempt)
                    self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                with self.assertRaises(ContractError):
                    inspect_standalone_retirement(plan, latest, **options)
                refused, code = rollback_cleanup_legacy(
                    plan, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=latest, environ=fixture.environ,
                )
                self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                self.assertEqual(snapshot(fixture.base), before)
                competing_path.unlink()
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=latest, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        config.write_bytes(retired)
        with self.assertRaises(ContractError) as closed:
            inspect_standalone_retirement(plan, latest, **options)
        self.assertEqual(closed.exception.code, "cleanup-plan-closed")

    def test_composed_overlap_removes_fence_without_losing_user_text(self):
        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        planned, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(self._fence_evidence()),
        )
        if os.name == "nt":
            fixture.assert_windows_mixed_cleanup_blocked(self, planned, code)
            return
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        sealed = planned["cleanup_legacy"]
        applied, code = fixture.apply(Path(sealed["plan_path"]), planned["plan_id"])
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertEqual(agents.read_bytes(), b"\n\n# own rules\n\n")
        rows = applied["cleanup_legacy"]["receipt"]["payload"]["results"]
        (row,) = [row for row in rows if row["path"] == str(agents)]
        self.assertEqual(row["kind"], "marker-blocks")
        self.assertTrue(Path(row["retirement_receipt"]).is_file())

    def _created_codex_config(self):
        fixture = self.fixture
        config = fixture.home / ".codex/config.toml"
        config.write_bytes(b"")
        _append_managed_server(config, fixture.home)
        result = _operation_result(
            str(config), "toml", "graft-mcp", {"type": "absent", "checksum": None},
            snapshot(config), None,
        )
        return config, result

    def _reset_options(self, *results, with_project=False):
        fixture = self.fixture
        descriptor = self._evidence_descriptor(*results)
        return {
            "selections": {
                "host": "codex",
                "configs": [{"role": "codex-mcp", "path": str(fixture.home / ".codex/config.toml")}],
                "projects": [str(fixture.project)] if with_project else [],
                "vault": str(fixture.vault),
                "retiring_launchers": [],
            },
            "evidence": [{"kind": "descriptor", "path": str(descriptor)}],
            "vault": fixture.vault,
            "environ": fixture.environ,
        }

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux POSIX file ACLs")
    def test_linux_standalone_retirement_refuses_named_access_acl_without_writes(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy

        for workflow in ("reset", "composed"):
            with self.subTest(workflow=workflow), tempfile.TemporaryDirectory() as directory:
                fixture = self.fixture = CleanupLegacyFixture(Path(directory))
                config = fixture.home / ".codex/config.toml"
                neighbor = b'[mcp_servers.neighbor]\ncommand = "ordinary-tool"\n'
                foreign = neighbor
                if workflow == "composed":
                    foreign += b'\n[mcp_servers.gitnexus]\ncommand = "gitnexus"\n'
                config.write_bytes(foreign)
                _append_managed_server(config, fixture.home)
                config.chmod(0o640)
                original = fixture.vault / "before.toml"
                original.write_bytes(foreign)
                before = config.read_bytes()
                record = _operation_result(
                    str(config), "toml", "graft-mcp", snapshot(original), snapshot(config), original,
                )
                options = self._reset_options(record)

                def plan():
                    if workflow == "reset":
                        return plan_reset_retirement(**options, standalone=True)
                    return plan_cleanup_legacy(
                        [fixture.project], fixture.vault, skills_root=fixture.skills, environ=fixture.environ,
                        retirement_evidence=options["evidence"][0]["path"],
                    )[0]

                with _linux_named_access_acl(config) as acl:
                    before_targets = snapshot(fixture.home), snapshot(fixture.project)
                    refused = plan()
                    self.assertEqual(refused["status"], "blocked", refused)
                    self.assertIn("POSIX ACL", refused["reason"])
                    self.assertEqual((snapshot(fixture.home), snapshot(fixture.project)), before_targets)
                    self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o640)
                    self.assertEqual(os.getxattr(config, "system.posix_acl_access"), acl)
                preview = plan()
                self.assertEqual(preview["status"], "planned", preview)
                with _linux_named_access_acl(config) as acl:
                    before_apply = snapshot(fixture.base)
                    with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
                        if workflow == "reset":
                            with self.assertRaises(ContractError) as refused:
                                plan_reset_retirement(**options, standalone=True, confirm=preview["plan_id"])
                            self.assertEqual(refused.exception.code, "linux-file-acl-unproven")
                        else:
                            stale = Path(preview["cleanup_legacy"]["plan_path"])
                            refused, code = fixture.apply(stale, preview["plan_id"])
                            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                            self.assertIn("POSIX ACL", refused["reason"])
                    lock.assert_not_called()
                    self.assertEqual(snapshot(fixture.base), before_apply)
                    self.assertEqual(os.getxattr(config, "system.posix_acl_access"), acl)
                preview = plan()
                plan_id = preview["plan_id"]
                if workflow == "reset":
                    applied = plan_reset_retirement(**options, standalone=True, confirm=plan_id)
                    plan_path, receipt = Path(applied["plan_path"]), Path(applied["receipt_path"])
                else:
                    plan_path = Path(preview["cleanup_legacy"]["plan_path"])
                    applied, code = fixture.apply(plan_path, plan_id)
                    self.assertEqual(code, 0, applied)
                    receipt = Path(applied["cleanup_legacy"]["receipt_path"])
                self.assertEqual(applied["status"], "cleaned", applied)
                self.assertNotIn(b"sbtd-graft", config.read_bytes())
                self.assertIn(neighbor.strip(), config.read_bytes())
                row = next(row for row in json.loads(receipt.read_bytes())["payload"]["results"] if row["path"] == str(config))
                backup = Path(row["backup_ref"]["path"])

                def rollback():
                    return rollback_cleanup_legacy(
                        plan_path, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
                    )

                for drift in (config, backup):
                    with _linux_named_access_acl(drift) as acl:
                        before_rollback = snapshot(fixture.base)
                        with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
                            refused, code = rollback()
                        lock.assert_not_called()
                        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                        self.assertEqual(snapshot(fixture.base), before_rollback)
                        self.assertEqual(os.getxattr(drift, "system.posix_acl_access"), acl)
                restored, code = rollback()
                self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
                self.assertEqual(config.read_bytes(), before)
                self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o640)

    def test_standalone_reset_receipt_requires_the_sealed_account(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(result)
        ordinary = plan_reset_retirement(**options)
        standalone = plan_reset_retirement(**options, standalone=True)
        self.assertEqual(standalone["status"], "planned", standalone)
        self.assertEqual(
            standalone["plan"]["payload"],
            {
                **ordinary["plan"]["payload"], "retirement_home": str(fixture.home),
                "retirement_context": {key: fixture.environ[key] for key in ("HOME", "USERPROFILE", "CODEX_HOME")},
            },
        )
        self.assertNotEqual(standalone["plan_id"], ordinary["plan_id"])
        plan_id = standalone["plan_id"]
        plan_path = fixture.vault / f"cleanup-legacy-plan-{plan_id}.json"
        save_document(plan_path, standalone["plan"], private_root=fixture.vault)
        other_home = fixture.base / "other-home"
        other_home.mkdir()
        other_account = {**fixture.environ, "HOME": str(other_home), "USERPROFILE": str(other_home)}
        before = snapshot(fixture.base)
        refused, code = apply_cleanup_legacy(plan_path, confirm_cleanup=plan_id, environ=other_account)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)
        self.assertEqual(config.read_bytes(), original)

        applied, code = fixture.apply(plan_path, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        after = snapshot(fixture.base)
        refused, code = rollback_cleanup_legacy(
            plan_path, confirm_cleanup=plan_id, environ=other_account,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), after)

    def test_plan_and_apply_use_the_same_blocked_host_merge(self):
        fixture = self.fixture
        omp = fixture.home / ".omp/agent/mcp.json"
        launcher = fixture.home / "sbtd_graft_entry.py"
        launcher.write_bytes(b"fixture; not executed")
        original = canonical_json_bytes({"mcpServers": {"sbtd-graft": {
            "type": "stdio", "command": sys.executable,
            "args": ["-E", "-s", str(launcher), "mcp", "--node", str(fixture.home / "node"),
                     "--entry", str(fixture.home / "cli.js")],
            "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
        }}})
        omp.write_bytes(original)
        descriptor = self._evidence_descriptor(_operation_result(
            str(omp), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(omp), None,
        ))
        ready, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(descriptor),
        )
        if os.name == "nt":
            fixture.assert_windows_mixed_cleanup_blocked(self, ready, code)
        else:
            self.assertEqual((code, ready["status"]), (0, "planned"), ready)
        self.assertEqual(
            [row["path"] for row in ready["cleanup_legacy"]["plan"]["payload"]["graftRetirement"]["candidates"]],
            [str(omp)],
        )
        hooks = fixture.home / ".codex/hooks.json"
        hooks.write_bytes(b"{")
        preview, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(descriptor),
        )
        sealed = preview["cleanup_legacy"]
        graft = sealed["plan"]["payload"]["graftRetirement"]
        self.assertTrue(graft["view"]["stop"])
        self.assertEqual(graft["candidates"], [])
        self.assertEqual((code, preview["status"]), (2, "blocked"), preview)
        applied, code = fixture.apply(Path(sealed["plan_path"]), preview["plan_id"])
        self.assertEqual((code, applied["status"]), (2, "blocked"), applied)
        self.assertEqual(omp.read_bytes(), original)
        self.assertEqual(hooks.read_bytes(), b"{")
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    @unittest.skipUnless(os.name == "posix", "symlink fixture")
    def test_codex_reset_and_rollback_do_not_check_omp_paths(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        link = fixture.home / "omp-linked"
        link.symlink_to(fixture.home / ".omp", target_is_directory=True)
        fixture.environ["PI_CONFIG_DIR"] = link.name
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options)
        self.assertEqual(preview["status"], "planned", preview)
        applied = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual(applied["status"], "cleaned", applied)
        self.assertFalse(config.exists())
        reverted, code = rollback_cleanup_legacy(
            Path(applied["plan_path"]), confirm_cleanup=preview["plan_id"],
            cleanup_receipt_path=Path(applied["receipt_path"]), environ=fixture.environ,
        )
        self.assertEqual((code, reverted["status"]), (0, "rolled-back"), reverted)
        self.assertEqual(config.read_bytes(), original)
        self.assertTrue(link.is_symlink())

    def test_reset_rollback_refuses_missing_previously_present_launcher_before_any_restore(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config, registration = self._created_codex_config()
        launcher = fixture.home / "sbtd_graft_entry.py"
        original_config = config.read_bytes()
        original_launcher = launcher.read_bytes()
        agents = fixture.project / "AGENTS.md"
        original_agents = agents.read_bytes()
        options = self._reset_options(registration, self._fence_result(), with_project=True)
        preview = plan_reset_retirement(**options, standalone=True)
        applied = plan_reset_retirement(**options, standalone=True, confirm=preview["plan_id"])
        self.assertEqual((applied["status"], applied["writes"]), ("cleaned", True), applied)
        launcher.unlink()
        plan_path = Path(applied["plan_path"])
        receipt_path = Path(applied["receipt_path"])

        def rollback():
            return rollback_cleanup_legacy(
                plan_path, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=receipt_path,
                environ=fixture.environ,
            )

        before = snapshot(fixture.base)
        refused, code = rollback()
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("Graft launcher availability", refused["reason"])
        self.assertEqual(snapshot(fixture.base), before)
        self.assertFalse(config.exists())
        self.assertNotEqual(agents.read_bytes(), original_agents)
        self.assertFalse(list(fixture.vault.glob("cleanup-legacy-rollback-*")))
        launcher.write_bytes(original_launcher)
        restored, code = rollback()
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), original_config)
        self.assertEqual(agents.read_bytes(), original_agents)

    def test_reset_rollback_rechecks_launcher_after_registration_staging(self):
        for was_present in (False, True):
            with self.subTest(was_present=was_present), tempfile.TemporaryDirectory() as directory:
                self.fixture = CleanupLegacyFixture(Path(directory))
                self._assert_rollback_rechecks_staged_launcher(was_present)

    def _assert_rollback_rechecks_staged_launcher(self, was_present):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_migration_files import _stage

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        launcher = fixture.home / "sbtd_graft_entry.py"
        if not was_present:
            launcher.unlink()

        def change_availability():
            if was_present:
                launcher.unlink()
            else:
                launcher.write_bytes(b"new fixture file, never run")

        options = self._reset_options(result)
        preview = plan_reset_retirement(**options, standalone=True)
        applied = plan_reset_retirement(**options, standalone=True, confirm=preview["plan_id"])
        self.assertEqual(applied["status"], "cleaned", applied)
        receipt = Path(applied["receipt_path"])
        evidence_before = receipt.read_bytes()

        def rollback():
            return rollback_cleanup_legacy(
                Path(applied["plan_path"]), confirm_cleanup=preview["plan_id"],
                cleanup_receipt_path=receipt, environ=fixture.environ,
            )

        if os.name == "nt":
            from sbtd_migration_files import _windows_replay_stage
            from sbtd_retirement_permissions import _verify_staged

            armed = False

            def verify_and_withdraw(path, raw):
                _verify_staged(path, raw)
                if armed:
                    change_availability()

            def stage(*args, **kwargs):
                nonlocal armed
                armed = kwargs.get("before") is not None
                try:
                    return _windows_replay_stage(*args, **kwargs)
                finally:
                    armed = False

            with (
                mock.patch("sbtd_migration_files._windows_replay_stage", side_effect=stage),
                mock.patch("sbtd_retirement_permissions._verify_staged", side_effect=verify_and_withdraw),
            ):
                refused, code = rollback()
        else:
            def stage_and_withdraw(path, content, **kwargs):
                temporary = _stage(path, content, **kwargs)
                if path.name.startswith(".sbtd-retirement-stage-") and content == original:
                    change_availability()
                return temporary

            with mock.patch("sbtd_migration_files._stage", side_effect=stage_and_withdraw):
                refused, code = rollback()

        self.assertEqual((code, refused["status"]), (3, "failed"), refused)
        self.assertIn("Graft launcher availability", refused["reason"])
        self.assertFalse(config.exists())
        self.assertEqual(launcher.exists(), not was_present)
        self.assertEqual(receipt.read_bytes(), evidence_before)
        self.assertTrue(Path(refused["cleanup_legacy"]["rollback_intent_path"]).is_file())
        self.assertNotIn("rollback_receipt_path", refused["cleanup_legacy"])

    def test_reset_rollback_requires_originally_dangling_launcher_to_stay_absent(self):
        from sbtd_cleanup_legacy import _cleanup_execution_lock, plan_reset_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config, result = self._created_codex_config()
        raw = config.read_bytes()
        launcher = fixture.home / "sbtd_graft_entry.py"
        launcher.unlink()
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options, standalone=True)
        (candidate,) = preview["graftRetirement"]["candidates"]
        self.assertEqual(candidate["status"], "dangling", candidate)
        applied = plan_reset_retirement(**options, standalone=True, confirm=preview["plan_id"])
        self.assertEqual(applied["status"], "cleaned", applied)
        launcher.write_bytes(b"new fixture file, never run")
        before = snapshot(fixture.base)
        with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock", wraps=_cleanup_execution_lock) as lock:
            refused, code = rollback_cleanup_legacy(
                Path(applied["plan_path"]), confirm_cleanup=preview["plan_id"],
                cleanup_receipt_path=Path(applied["receipt_path"]), environ=fixture.environ,
            )
        if sys.platform == "darwin":
            lock.assert_not_called()
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)
        self.assertFalse(config.exists())
        self.assertFalse(list(fixture.vault.glob("cleanup-legacy-rollback-*")))
        launcher.unlink()
        restored, code = rollback_cleanup_legacy(
            Path(applied["plan_path"]), confirm_cleanup=preview["plan_id"],
            cleanup_receipt_path=Path(applied["receipt_path"]), environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), raw)
        self.assertFalse(launcher.exists())

    def test_grouped_rollback_requires_each_originally_present_fixed_root_launcher(self):
        import tomlkit
        from tests.test_sbtd_retirement import released_codex_mcp_bytes

        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config, _ = self._created_codex_config()
        global_record = tomlkit.parse(config.read_text(encoding="utf-8"))["mcp_servers"]["sbtd-graft"].unwrap()
        neighbor = b'[mcp_servers.user]\ncommand = "user-owned"\n'
        config.write_bytes(neighbor)
        results = []
        paths = []
        for name in ("a-dangling", "z-live"):
            root = fixture.base / name
            launcher = root / "sbtd_graft_entry.py"
            root.mkdir()
            paths.append(launcher)
            key = "sbtd-graft-" + hashlib.sha256(str(root).encode()).hexdigest()[:16]
            args = list(global_record["args"])
            args[2] = str(launcher)
            args[4:4] = ["--root", str(root)]
            before = snapshot(config)
            backup = fixture.vault / f"before-{name}.toml"
            backup.write_bytes(config.read_bytes())
            config.write_bytes(released_codex_mcp_bytes(
                backup.read_bytes(), {key: {**global_record, "args": args, "cwd": str(root)}},
            ))
            results.append(_operation_result(str(config), "toml", "graft-mcp", before, snapshot(config), backup))
        paths[1].write_bytes(b"fixture launcher; never execute")
        options = self._reset_options(*results)
        preview = plan_reset_retirement(**options, standalone=True)
        (candidate,) = preview["graftRetirement"]["candidates"]
        self.assertEqual((candidate["status"], len(candidate["entries"])), ("dangling", 2), candidate)
        applied = plan_reset_retirement(**options, standalone=True, confirm=preview["plan_id"])
        self.assertEqual(applied["status"], "cleaned", applied)
        paths[1].unlink()
        before = snapshot(fixture.base)
        refused, code = rollback_cleanup_legacy(
            Path(applied["plan_path"]), confirm_cleanup=preview["plan_id"],
            cleanup_receipt_path=Path(applied["receipt_path"]), environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("Graft launcher availability", refused["reason"])
        self.assertEqual(snapshot(fixture.base), before)
        self.assertEqual(config.read_bytes(), neighbor)

    def test_reset_retries_an_unchanged_plan_only_when_saved_bytes_match(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import plan_reset_retirement

        config, result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options)
        with mock.patch("sbtd_migration_files.remove_reference", side_effect=OSError("write denied")):
            failed = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((failed["status"], failed["writes"]), ("failed", False), failed)
        saved = Path(failed["plan_path"])
        receipt = Path(failed["receipt_path"])
        receipt_bytes = receipt.read_bytes()
        sealed_bytes = saved.read_bytes()
        reformatted = json.dumps(json.loads(sealed_bytes), indent=2).encode()
        saved.write_bytes(reformatted)
        with self.assertRaisesRegex(ContractError, "saved retirement plan differs"):
            plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual(saved.read_bytes(), reformatted)
        self.assertEqual(config.read_bytes(), original)
        saved.write_bytes(sealed_bytes)
        refused = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((refused["status"], refused["writes"]), ("blocked", False), refused)
        self.assertIn("--cleanup-receipt", refused["reason"])
        self.assertEqual(config.read_bytes(), original)

        applied, code = self.fixture.apply(saved, preview["plan_id"], receipt)
        self.assertEqual((code, applied["status"], applied["writes"]), (0, "cleaned", True), applied)
        self.assertEqual(
            applied["cleanup_legacy"]["receipt"]["payload"]["previous_receipt_id"], failed["receipt_id"],
        )
        self.assertFalse(config.exists())
        self.assertEqual(saved.read_bytes(), sealed_bytes)
        self.assertEqual(receipt.read_bytes(), receipt_bytes)

    def test_reset_after_rollback_requires_fresh_confirmation_and_rejects_old_journal(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(result)
        first = plan_reset_retirement(**options)
        first_apply = plan_reset_retirement(**options, confirm=first["plan_id"])
        self.assertEqual((first_apply["status"], first_apply["writes"]), ("cleaned", True), first_apply)
        self.assertFalse(config.exists())
        first_plan, first_receipt = Path(first_apply["plan_path"]), Path(first_apply["receipt_path"])
        restored, code = rollback_cleanup_legacy(
            first_plan, confirm_cleanup=first["plan_id"], cleanup_receipt_path=first_receipt,
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), original)
        proof = restored["cleanup_legacy"]
        self.assertEqual(proof["receipt_path"], str(first_receipt))
        self.assertTrue(Path(proof["rollback_receipt_path"]).is_file())
        next_plan = plan_reset_retirement(**options)
        self.assertEqual(next_plan["status"], "planned", next_plan)
        self.assertNotEqual(next_plan["plan_id"], first["plan_id"])
        self.assertEqual(next_plan["plan"]["payload"]["previous_rollback_id"], proof["rollback_receipt_id"])
        self.assertEqual(next_plan, plan_reset_retirement(**options))
        with self.assertRaises(ContractError) as old_confirmation:
            plan_reset_retirement(**options, confirm=first["plan_id"])
        self.assertEqual(old_confirmation.exception.code, "confirmation-required")
        refused, code = fixture.apply(first_plan, first["plan_id"], first_receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(config.read_bytes(), original)

        second_apply = plan_reset_retirement(**options, confirm=next_plan["plan_id"])
        self.assertEqual((second_apply["status"], second_apply["writes"]), ("cleaned", True), second_apply)
        refused, code = rollback_cleanup_legacy(
            first_plan, confirm_cleanup=first["plan_id"], cleanup_receipt_path=first_receipt,
            environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertFalse(config.exists())
        restored, code = rollback_cleanup_legacy(
            Path(second_apply["plan_path"]), confirm_cleanup=next_plan["plan_id"],
            cleanup_receipt_path=Path(second_apply["receipt_path"]), environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), original)
        self.assertNotIn(plan_reset_retirement(**options)["plan_id"], {first["plan_id"], next_plan["plan_id"]})

    def test_unproven_rollback_completion_cannot_open_a_fresh_reset_cycle(self):
        from onboard_contracts import ContractError
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options)
        applied = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((applied["status"], applied["writes"]), ("cleaned", True), applied)
        plan, receipt = Path(applied["plan_path"]), Path(applied["receipt_path"])

        def fail_completion(path, document, **options):
            if "rollback_id" in document:
                raise OSError("rollback completion persistence denied")
            return save_document(path, document, **options)

        with mock.patch("sbtd_cleanup_legacy.save_document", side_effect=fail_completion):
            failed, code = rollback_cleanup_legacy(
                plan, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=receipt,
                environ=fixture.environ,
            )
        self.assertEqual((code, failed["status"]), (3, "failed"), failed)
        self.assertTrue(Path(failed["cleanup_legacy"]["rollback_intent_path"]).is_file())
        self.assertNotIn("rollback_receipt_path", failed["cleanup_legacy"])
        self.assertEqual(config.read_bytes(), original)
        with self.assertRaises(ContractError) as unopened:
            plan_reset_retirement(**options)
        self.assertEqual(unopened.exception.code, "cleanup-plan-closed")
        refused, code = fixture.apply(plan, preview["plan_id"], receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(config.read_bytes(), original)

    def test_partial_rollback_blocks_reset_for_the_restored_subset(self):
        import sbtd_cleanup_legacy as cleanup
        from onboard_contracts import ContractError

        fixture = self.fixture
        config, result = self._created_codex_config()
        options = self._reset_options(result, self._fence_result(), with_project=True)
        preview = cleanup.plan_reset_retirement(**options)
        applied = cleanup.plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual(applied["status"], "cleaned", applied)
        agents = fixture.project / "AGENTS.md"
        plan, receipt = Path(applied["plan_path"]), Path(applied["receipt_path"])
        real_restore = cleanup._restore_retired
        restored_targets = []

        def restore_only_first(row, vault, target, **kwargs):
            if restored_targets:
                raise OSError("second rollback target denied")
            real_restore(row, vault, target, **kwargs)
            restored_targets.append(target)

        with mock.patch.object(cleanup, "_restore_retired", side_effect=restore_only_first):
            interrupted, code = cleanup.rollback_cleanup_legacy(
                plan, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=receipt, environ=fixture.environ,
            )
        self.assertEqual((code, interrupted["status"]), (3, "failed"), interrupted)
        self.assertEqual(len(restored_targets), 1)
        self.assertIn(restored_targets[0], (config, agents))
        self.assertTrue(Path(interrupted["cleanup_legacy"]["rollback_intent_path"]).is_file())
        before = snapshot(fixture.base)
        with self.assertRaises(ContractError) as refused:
            cleanup.plan_reset_retirement(**options)
        self.assertEqual(refused.exception.code, "cleanup-plan-closed")
        self.assertEqual(snapshot(fixture.base), before)

    def test_empty_rollback_closes_original_execution_without_claiming_restore(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options)
        with mock.patch("sbtd_migration_files.remove_reference", side_effect=OSError("write denied")):
            applied = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((applied["status"], applied["writes"]), ("failed", False), applied)
        plan, receipt = Path(applied["plan_path"]), Path(applied["receipt_path"])
        closed, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, closed["status"]), (0, "nothing-to-rollback"), closed)
        self.assertTrue(Path(closed["cleanup_legacy"]["rollback_receipt_path"]).is_file())
        refused, code = fixture.apply(plan, preview["plan_id"], receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(config.read_bytes(), original)
        self.assertNotEqual(plan_reset_retirement(**options)["plan_id"], preview["plan_id"])

    def test_partial_reset_rolls_back_measured_completion_if_inner_receipt_save_fails(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        raw_agents = agents.read_bytes()
        config, config_result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(config_result, self._fence_result(), with_project=True)
        preview = plan_reset_retirement(**options)

        def refuse_inner_receipt(path, document, **options):
            if path.parent.name == "retirement" and path.name == "000.json":
                raise OSError("receipt persistence denied")
            return save_document(path, document, **options)

        with mock.patch("sbtd_migration_files.save_document", side_effect=refuse_inner_receipt):
            failed = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((failed["status"], failed["writes"]), ("failed", True), failed)
        self.assertFalse(config.exists())
        self.assertEqual(agents.read_bytes(), raw_agents)
        receipt = Path(failed["receipt_path"])
        rows = json.loads(receipt.read_bytes())["payload"]["results"]
        self.assertEqual([row["status"] for row in rows], ["succeeded"])
        completion = rows[0]["retirement_completion"]["payload"]
        self.assertEqual(completion["backup_ref"], rows[0]["backup_ref"])
        original_backup = fixture.vault / preview["plan_id"] / "cleanup" / "000"
        self.assertEqual(Path(completion["backup_ref"]["path"]), original_backup)
        self.assertEqual(original_backup.read_bytes(), original)
        restored, code = rollback_cleanup_legacy(
            Path(failed["plan_path"]), confirm_cleanup=preview["plan_id"],
            cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(agents.read_bytes(), raw_agents)

    def test_explicit_retry_persists_measured_retirement_journal(self):
        from sbtd_cleanup_legacy import _completed_cleanup_transitions, plan_reset_retirement
        from sbtd_migration_files import save_document

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options, standalone=True)

        def fail_journal(path, document, **options):
            if path.parent.name == "retirement" and path.name == "000.json":
                raise OSError("private journal publication denied")
            return save_document(path, document, **options)

        with mock.patch("sbtd_migration_files.save_document", side_effect=fail_journal):
            failed = plan_reset_retirement(**options, standalone=True, confirm=preview["plan_id"])
        self.assertEqual((failed["status"], failed["writes"]), ("failed", True), failed)
        self.assertIn("--cleanup-receipt", failed["reason"])
        self.assertFalse(config.exists())
        plan = Path(failed["plan_path"])
        receipt_path = Path(failed["receipt_path"])
        failed_bytes = receipt_path.read_bytes()
        journal = Path(json.loads(failed_bytes)["payload"]["results"][0]["retirement_receipt"])
        self.assertFalse(journal.exists())
        before = snapshot(fixture.base)
        implicit, code = fixture.apply(plan, preview["plan_id"])
        self.assertEqual((code, implicit["status"]), (2, "blocked"), implicit)
        self.assertEqual(snapshot(fixture.base), before)

        config.write_bytes(original + b"# edited after retirement\n")
        drifted = snapshot(fixture.base)
        stale, code = fixture.apply(plan, preview["plan_id"], receipt_path)
        self.assertEqual((code, stale["status"]), (2, "blocked"), stale)
        self.assertEqual(snapshot(fixture.base), drifted)
        config.unlink()

        with mock.patch("sbtd_migration_files.remove_reference", side_effect=AssertionError("no target replay")):
            resumed, code = fixture.apply(plan, preview["plan_id"], receipt_path)
        self.assertEqual((code, resumed["status"], resumed["writes"]), (0, "cleaned", False), resumed)
        completed_path = Path(resumed["receipt_path"])
        self.assertNotEqual(completed_path, receipt_path)
        self.assertEqual(receipt_path.read_bytes(), failed_bytes)
        self.assertFalse(config.exists())
        self.assertTrue(journal.is_file())
        completed = _completed_cleanup_transitions(
            json.loads(plan.read_bytes()), json.loads(completed_path.read_bytes()), completed_path, fixture.vault,
        )
        self.assertEqual(set(completed["transitions"]), {str(config)})
        self.assertNotIn("retirement_completion", completed["transitions"][str(config)]["row"])
        no_op, code = fixture.apply(plan, preview["plan_id"], completed_path)
        self.assertEqual((code, no_op["receipt_path"]), (0, str(completed_path)), no_op)

    def test_cumulative_retirement_preserves_witness_after_saved_copy_loss(self):
        import sbtd_retirement as retirement
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        config, record = self._created_codex_config()
        original, identity = config.read_bytes(), config.lstat()
        options = self._reset_options(record)
        preview = plan_reset_retirement(**options, standalone=True)
        plan_id = preview["plan_id"]
        journal = fixture.vault / plan_id / "retirement" / "000.json"
        intent = retirement._intent_path(journal)
        parked_journal, parked_intent = journal.with_suffix(".parked"), intent.with_suffix(".parked-intent")
        read = retirement._optional_document

        def lose_journal_after_readback(path, vault):
            document = read(path, vault)
            if path == journal and document is not None and not parked_journal.exists():
                self.assertFalse(config.exists())
                journal.rename(parked_journal)
                intent.rename(parked_intent)
            return document

        with mock.patch.object(retirement, "_optional_document", side_effect=lose_journal_after_readback):
            failed = plan_reset_retirement(**options, standalone=True, confirm=plan_id)
        self.assertEqual((failed["status"], failed["writes"]), ("failed", True), failed)
        plan, receipt = Path(failed["plan_path"]), Path(failed["receipt_path"])
        (row,) = json.loads(receipt.read_bytes())["payload"]["results"]
        seal = json.loads(parked_journal.read_bytes())
        self.assertEqual(row["retirement_completion"], seal)
        self.assertEqual(row["after"], {"type": "absent", "checksum": None})
        self.assertIn("publication_error", row)
        retained, = row["retained_refs"]
        held = Path(retained["path"])
        self.assertTrue(os.path.samestat(identity, held.lstat()))
        self.assertEqual(held.read_bytes(), original)
        self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), original)
        self.assertFalse(journal.exists())

        blocked, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, blocked["status"]), (2, "blocked"), blocked)
        self.assertFalse(config.exists())
        parked_intent.rename(intent)
        self.assertEqual(fixture.apply(plan, plan_id)[0]["status"], "blocked")

        def lose_intent_during_retry(path, document, **kwargs):
            saved = save_document(path, document, **kwargs)
            if path == journal:
                intent.rename(parked_intent)
            return saved

        with mock.patch("sbtd_cleanup_legacy.save_document", side_effect=lose_intent_during_retry):
            stale, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, stale["status"]), (2, "blocked"), stale)
        self.assertEqual(held.read_bytes(), original)
        self.assertFalse(config.exists())
        parked_intent.rename(intent)
        with mock.patch("sbtd_migration_files.remove_reference", side_effect=AssertionError("no target replay")):
            resumed, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, resumed["status"], resumed["writes"]), (0, "cleaned", False), resumed)
        self.assertEqual(json.loads(journal.read_bytes()), seal)
        self.assertEqual(held.read_bytes(), original)
        self.assertFalse(config.exists())

    def test_cumulative_retirement_carries_earlier_witness_during_retry(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        config, result = self._created_codex_config()
        agents = fixture.project / "AGENTS.md"
        originals = config.read_bytes(), agents.read_bytes()
        options = self._reset_options(result, self._fence_result(), with_project=True)
        preview = plan_reset_retirement(**options)
        plan_id = preview["plan_id"]
        with mock.patch("sbtd_migration_files.write_file", side_effect=OSError("fixture write unavailable")):
            partial = plan_reset_retirement(**options, confirm=plan_id)
        self.assertEqual((partial["status"], partial["writes"]), ("failed", True), partial)
        plan, previous = Path(partial["plan_path"]), Path(partial["receipt_path"])
        previous_bytes = previous.read_bytes()
        first = json.loads(previous_bytes)["payload"]["results"][0]
        journal = Path(first["retirement_receipt"])
        completion = json.loads(journal.read_bytes())
        parked = journal.with_suffix(".unavailable")

        def save_later_completion(path, document, **kwargs):
            saved = save_document(path, document, **kwargs)
            if path.parent == journal.parent and path != journal and path.suffix == ".json":
                journal.rename(parked)
            return saved

        with mock.patch("sbtd_migration_files.save_document", side_effect=save_later_completion):
            interrupted, code = fixture.apply(plan, plan_id, previous)
        self.assertEqual((code, interrupted["status"], interrupted["writes"]), (3, "failed", True), interrupted)
        latest = Path(interrupted["receipt_path"])
        rows = json.loads(latest.read_bytes())["payload"]["results"]
        self.assertEqual({row["path"] for row in rows if row["status"] == "succeeded"}, {str(config), str(agents)})
        self.assertEqual(rows[0]["retirement_completion"], completion)
        self.assertNotIn("retirement_completion", rows[1])
        self.assertEqual(previous.read_bytes(), previous_bytes)
        self.assertFalse(config.exists())
        self.assertEqual(agents.read_bytes(), AGENTS_BEFORE_GRAFT)

        with (
            mock.patch("sbtd_migration_files.remove_reference", side_effect=AssertionError("no removal replay")),
            mock.patch("sbtd_migration_files.write_file", side_effect=AssertionError("no edit replay")),
        ):
            resumed, code = fixture.apply(plan, plan_id, latest)
        self.assertEqual((code, resumed["status"], resumed["writes"]), (0, "cleaned", False), resumed)
        self.assertEqual(json.loads(journal.read_bytes()), completion)
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=Path(resumed["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual((config.read_bytes(), agents.read_bytes()), originals)

    def test_same_reset_plan_serializes_apply_and_rollback_through_publication(self):
        import sbtd_cleanup_legacy as cleanup
        from sbtd_migration_files import save_document

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        original_agents = agents.read_bytes()
        config, registration = self._created_codex_config()
        original_config = config.read_bytes()
        options = self._reset_options(registration, self._fence_result(), with_project=True)
        preview = cleanup.plan_reset_retirement(**options)
        plan_id = preview["plan_id"]

        def during_reset_publication(path, document, **options):
            if path.name.startswith("cleanup-legacy-receipt-"):
                saved_plan = fixture.vault / f"cleanup-legacy-plan-{plan_id}.json"
                self.assertTrue(saved_plan.is_file())
                written, code = fixture.apply(saved_plan, plan_id)
                self.assertEqual((code, written["status"]), (2, "blocked"), written)
                self.assertIn("private cleanup plan is locked", written["reason"])
            return save_document(path, document, **options)

        with (
            mock.patch("sbtd_migration_files.write_file", side_effect=OSError("fence write denied")),
            mock.patch("sbtd_cleanup_legacy.save_document", side_effect=during_reset_publication),
        ):
            partial = cleanup.plan_reset_retirement(**options, confirm=plan_id)
        self.assertEqual((partial["status"], partial["writes"]), ("failed", True), partial)
        plan, receipt = Path(partial["plan_path"]), Path(partial["receipt_path"])
        self.assertFalse(config.exists())
        self.assertEqual(agents.read_bytes(), original_agents)

        def competing_process(phase, bound_receipt, *, plan_path=plan, confirmation=plan_id, busy=True):
            argv = [
                sys.executable, "-B", str(SCRIPTS / "onboard.py"), "cleanup-legacy",
                "--phase", phase, "--plan", str(plan_path), "--confirm-cleanup", confirmation, "--json",
            ]
            if bound_receipt is not None:
                argv += ["--cleanup-receipt", str(bound_receipt)]
            env = dict(fixture.environ)
            for key in ("SystemRoot", "WINDIR", "TEMP", "TMP"):
                if key in os.environ:
                    env[key] = os.environ[key]
            completed = subprocess.run(
                argv, env=env, capture_output=True, text=True, check=False, timeout=15,
            )
            self.assertEqual(completed.returncode, 2 if busy else 0, completed.stdout + completed.stderr)
            result = json.loads(completed.stdout)
            if busy:
                self.assertEqual(result["status"], "blocked", result)
                self.assertIn("private cleanup plan is locked", result["reason"])
            else:
                self.assertEqual(result["status"], "cleaned", result)

        observed = []
        real_write = cleanup._retirement()._files()["write_file"]
        # Same vault, disjoint sealed target; it must not share this lock.
        disjoint = fixture.base / "other-project"
        disjoint.mkdir()
        (disjoint / "AGENTS.md").write_bytes(b"# intact\n")
        other, code = plan_cleanup_legacy(
            [disjoint], fixture.vault, skills_root=fixture.base / "unused-skills", environ=fixture.environ,
        )
        self.assertEqual(code, 0, other)
        other_plan = Path(other["cleanup_legacy"]["plan_path"])

        def before_fence_write(*args, **kwargs):
            competing_process("rollback", receipt)
            self.assertFalse(config.exists())
            self.assertEqual(agents.read_bytes(), original_agents)
            competing_process("apply", None, plan_path=other_plan, confirmation=other["plan_id"], busy=False)
            self.assertFalse(list(fixture.vault.glob("cleanup-legacy-rollback-*")))
            observed.append("fence")
            return real_write(*args, **kwargs)

        def during_publication(path, document, **options):
            if path.name.startswith("cleanup-legacy-receipt-"):
                competing_process("rollback", receipt)
                self.assertFalse(config.exists())
                self.assertFalse(list(fixture.vault.glob("cleanup-legacy-rollback-*")))
                observed.append("apply-receipt")
            elif path.name.startswith("cleanup-legacy-rollback-"):
                competing_process("apply", latest)
                observed.append("rollback-intent" if path.name.endswith(".intent.json") else "rollback-receipt")
            return save_document(path, document, **options)

        with (
            mock.patch("sbtd_migration_files.write_file", side_effect=before_fence_write),
            mock.patch("sbtd_cleanup_legacy.save_document", side_effect=during_publication),
        ):
            applied, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertFalse(config.exists())
        self.assertNotEqual(agents.read_bytes(), original_agents)
        latest = Path(applied["cleanup_legacy"]["receipt_path"])
        with mock.patch("sbtd_cleanup_legacy.save_document", side_effect=during_publication):
            rolled_back, code = cleanup.rollback_cleanup_legacy(
                plan, confirm_cleanup=plan_id, cleanup_receipt_path=latest, environ=fixture.environ,
            )
        self.assertEqual((code, rolled_back["status"]), (0, "rolled-back"), rolled_back)
        self.assertEqual(observed, ["fence", "apply-receipt", "rollback-intent", "rollback-receipt"])
        self.assertEqual(config.read_bytes(), original_config)
        self.assertEqual(agents.read_bytes(), original_agents)
        before = snapshot(fixture.base)
        refused, code = fixture.apply(plan, plan_id, latest)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)

    def test_saved_retirement_can_resume_after_cumulative_receipt_save_fails(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options)

        def refuse_cumulative_receipt(path, document, **options):
            if path.name.startswith("cleanup-legacy-receipt-"):
                raise OSError("cumulative receipt persistence denied")
            return save_document(path, document, **options)

        with mock.patch("sbtd_cleanup_legacy.save_document", side_effect=refuse_cumulative_receipt):
            interrupted = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((interrupted["status"], interrupted["writes"]), ("failed", True), interrupted)
        self.assertIsNone(interrupted["receipt_path"])
        self.assertFalse(config.exists())
        plan_path = Path(interrupted["plan_path"])
        retried, code = fixture.apply(plan_path, preview["plan_id"])
        self.assertEqual((code, retried["status"]), (0, "cleaned"), retried)
        receipt = Path(retried["receipt_path"])
        restored, code = rollback_cleanup_legacy(
            plan_path, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), original)

    @unittest.skipUnless(os.name == "posix", "POSIX backup naming regression")
    def test_distinct_resets_with_same_entry_keep_separate_originals(self):
        from sbtd_cleanup_legacy import plan_reset_retirement

        fixture = self.fixture
        config = fixture.home / ".codex/config.toml"
        backups = {}
        entry_id = None
        for value in ("first", "second"):
            with self.subTest(value=value):
                original = f'theme = "{value}"\n'.encode()
                config.write_bytes(original)
                _append_managed_server(config, fixture.home)
                managed = config.read_bytes()
                history_backup = fixture.vault / f"{value}-before.toml"
                history_backup.write_bytes(original)
                options = self._reset_options(_operation_result(
                    str(config), "toml", "graft-mcp", snapshot(history_backup), snapshot(config), history_backup,
                ))
                preview = plan_reset_retirement(**options)
                candidate = preview["plan"]["payload"]["graftRetirement"]["candidates"][0]
                if entry_id is None:
                    entry_id = candidate["id"]
                self.assertEqual(candidate["id"], entry_id)
                applied = plan_reset_retirement(**options, confirm=preview["plan_id"])
                self.assertEqual((applied["status"], applied["writes"]), ("cleaned", True), applied)
                self.assertEqual(config.read_bytes(), original)
                backups[fixture.vault / preview["plan_id"] / "cleanup" / "000"] = managed
        self.assertEqual(len(backups), 2)
        for path, original in backups.items():
            self.assertEqual(path.read_bytes(), original)

    def test_interrupted_reset_does_not_infer_completion_from_absent_target(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config, result = self._created_codex_config()
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options)

        def lose_acknowledgment():
            self.assertFalse(config.exists())
            raise OSError("the primitive did not report an outcome")

        def lost_outcome(*args, **kwargs):
            self.assertIsNotNone(kwargs["on_commit"])
            kwargs["on_commit"] = lose_acknowledgment
            return remove_reference(*args, **kwargs)

        with mock.patch("sbtd_migration_files.remove_reference", side_effect=lost_outcome):
            failed = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((failed["status"], failed["writes"]), ("failed", None), failed)
        self.assertFalse(config.exists())
        plan_path, receipt = Path(failed["plan_path"]), Path(failed["receipt_path"])
        blocked, code = fixture.apply(plan_path, preview["plan_id"], receipt)
        self.assertEqual((code, blocked["status"], blocked["writes"]), (2, "blocked", None), blocked)
        restored, code = rollback_cleanup_legacy(
            plan_path, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (2, "blocked"), restored)
        self.assertFalse(config.exists())

    def test_cleanup_failure_reports_both_retained_cutover_objects(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_migration_files import RetainedObjectError

        fixture = self.fixture
        config, result = self._created_codex_config()
        original = config.read_bytes()
        options = self._reset_options(result)
        preview = plan_reset_retirement(**options)
        held = [fixture.base / "held-original", fixture.base / "held-candidate"]
        for path in held:
            path.write_bytes(path.name.encode())
        expected = [{"path": str(path), "state": snapshot(path)} for path in held]
        with mock.patch("sbtd_migration_files.remove_reference", side_effect=RetainedObjectError(*held)):
            failed = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual((failed["status"], failed["writes"]), ("failed", False), failed)
        self.assertEqual(failed["retained_refs"], expected)
        self.assertEqual(config.read_bytes(), original)
        plan = Path(failed["plan_path"])
        result, code = fixture.apply(plan, preview["plan_id"], Path(failed["receipt_path"]))
        self.assertEqual((code, result["status"]), (0, "cleaned"), result)
        receipt = Path(result["cleanup_legacy"]["receipt_path"])
        with mock.patch("sbtd_retirement.restore_candidate", side_effect=RetainedObjectError(*held)):
            failed, code = rollback_cleanup_legacy(
                plan, confirm_cleanup=preview["plan_id"], cleanup_receipt_path=receipt, environ=fixture.environ,
            )
        self.assertEqual((code, failed["status"]), (3, "failed"), failed)
        self.assertEqual(failed["cleanup_legacy"]["retained_refs"], expected)
        self.assertFalse(config.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX replacement fixture")
    def test_composed_cleanup_rejects_byte_identical_replacement_after_plan(self):
        fixture = self.fixture
        planned, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(self._fence_evidence()),
        )
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        agents = fixture.project / "AGENTS.md"
        original = agents.stat()
        replacement = agents.with_name("replacement")
        replacement.write_bytes(agents.read_bytes())
        replacement.chmod(original.st_mode & 0o777)
        replacement.replace(agents)
        self.assertFalse(os.path.samestat(original, agents.stat()))
        before = snapshot(fixture.base)
        refused, code = fixture.apply(Path(planned["cleanup_legacy"]["plan_path"]), planned["plan_id"])
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)

    def test_composed_cleanup_rejects_replacement_after_preflight(self):
        import sbtd_cleanup_legacy as cleanup

        fixture = self.fixture
        plan, plan_id = self._prepare_fence_cleanup()
        agents = fixture.project / "AGENTS.md"
        original = agents.read_bytes()
        preflight = cleanup._validate_scope

        def replace_after_preflight(*args, **kwargs):
            preflight(*args, **kwargs)
            replacement = agents.with_name("replacement")
            replacement.write_bytes(original)
            replacement.chmod(agents.stat().st_mode & 0o777)
            replacement.replace(agents)

        with mock.patch.object(cleanup, "_validate_scope", side_effect=replace_after_preflight):
            refused, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, refused["status"]), (3, "failed"), refused)
        self.assertEqual(agents.read_bytes(), original)

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin extended attributes")
    def test_darwin_composed_retirement_rechecks_live_and_backup_after_staging(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from sbtd_migration_files import _stage
        from tests.test_sbtd_retirement import RC2_GRAFT_FENCE

        for phase, source in (("apply", "live"), ("apply", "backup"), ("rollback", "live"), ("rollback", "backup")):
            with (
                self.subTest(phase=phase, source=source),
                tempfile.TemporaryDirectory() as directory,
                ExitStack() as stack,
            ):
                fixture = self.fixture = CleanupLegacyFixture(Path(directory))
                agents = fixture.project / "AGENTS.md"
                original = AGENTS_BEFORE_GRAFT + RC2_GRAFT_FENCE
                agents.write_bytes(original)
                plan, plan_id = self._prepare_fence_cleanup()
                backup = fixture.vault / plan_id / "cleanup" / "000"
                cleaned = b"\n\n# own rules\n\n"
                drift = agents if source == "live" else backup
                expected = original if phase == "apply" else cleaned
                staged = cleaned if phase == "apply" else original
                if phase == "rollback":
                    applied, code = fixture.apply(plan, plan_id)
                    self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
                    receipt = Path(applied["cleanup_legacy"]["receipt_path"])
                    receipt_bytes = receipt.read_bytes()

                def stage_with_fork(parent, contents, **kwargs):
                    temporary = _stage(parent, contents, **kwargs)
                    if parent.name.startswith(".sbtd-retirement-stage-") and contents == staged:
                        stack.enter_context(_darwin_resource_fork(drift))
                    return temporary

                with mock.patch("sbtd_migration_files._stage", side_effect=stage_with_fork):
                    if phase == "apply":
                        refused, code = fixture.apply(plan, plan_id)
                    else:
                        refused, code = rollback_cleanup_legacy(
                            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
                        )
                        self.assertEqual(receipt.read_bytes(), receipt_bytes)
                        self.assertNotIn("rollback_receipt_path", refused["cleanup_legacy"])
                self.assertEqual((code, refused["status"]), (3, "failed"), refused)
                self.assertEqual(agents.read_bytes(), expected)
                self.assertEqual(backup.read_bytes(), original)
                self.assertTrue(_read_darwin_fork(drift).startswith(b"isolated extra data"))

    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin publication proof")
    def test_darwin_composed_retirement_preserves_witness_when_stage_disposal_fails(self):
        from sbtd_migration_files import _release_removal_holder

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        plan, plan_id = self._prepare_fence_cleanup()

        def dispose_with_new_occupant(holder, identity):
            if holder.parent == agents.parent and holder.name.startswith(".sbtd-retirement-stage-"):
                (holder / "unrelated").write_bytes(b"not disposable")
            _release_removal_holder(holder, identity)

        with mock.patch("sbtd_migration_files._release_removal_holder", side_effect=dispose_with_new_occupant):
            failed, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, failed["status"], failed["writes"]), (3, "failed", True), failed)
        (row,) = failed["cleanup_legacy"]["receipt"]["payload"]["results"]
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("publication_error", row)
        self.assertTrue(Path(row["retirement_receipt"]).is_file())
        stage = Path(row["retained_refs"][0]["path"])
        self.assertEqual((stage / "unrelated").read_bytes(), b"not disposable")
        published = agents.stat()
        self.assertEqual(agents.read_bytes(), b"\n\n# own rules\n\n")
        receipt = Path(failed["cleanup_legacy"]["receipt_path"])
        resumed, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, resumed["status"]), (0, "cleaned"), resumed)
        self.assertTrue(os.path.samestat(published, agents.stat()))
        self.assertEqual((stage / "unrelated").read_bytes(), b"not disposable")


    @unittest.skipUnless(sys.platform.startswith("linux"), "requires native Linux POSIX file ACLs")
    def test_linux_composed_retirement_rechecks_file_acl_after_staging(self):
        from sbtd_migration_files import _stage

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        agents.chmod(0o640)
        original = agents.read_bytes()
        plan, plan_id = self._prepare_fence_cleanup()
        before = snapshot(agents)
        with ExitStack() as stack:
            def stage_with_acl(parent, contents, **kwargs):
                temporary = _stage(parent, contents, **kwargs)
                if parent.name.startswith(".sbtd-retirement-stage-") and contents == b"\n\n# own rules\n\n":
                    stack.enter_context(_linux_named_access_acl(agents))
                return temporary

            with mock.patch("sbtd_migration_files._stage", side_effect=stage_with_acl):
                failed, code = fixture.apply(plan, plan_id)
            self.assertEqual((code, failed["status"]), (3, "failed"), failed)
            self.assertEqual(snapshot(agents), before)
            self.assertEqual(agents.read_bytes(), original)
            self.assertEqual(stat.S_IMODE(agents.stat().st_mode), 0o640)
            self.assertTrue(os.getxattr(agents, "system.posix_acl_access"))
            (row,) = failed["cleanup_legacy"]["receipt"]["payload"]["results"]
            self.assertEqual(row["status"], "failed")
            self.assertNotIn("retirement_completion", row)
            self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), original)

    def test_composed_retirement_refuses_publication_without_saved_intent(self):
        from sbtd_migration_files import write_file

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        original = agents.read_bytes()
        plan, plan_id = self._prepare_fence_cleanup()
        journal = fixture.vault / plan_id / "retirement" / "000.json"
        intent = journal.with_suffix(".json.intent")
        parked = intent.with_suffix(".unavailable")

        def write_without_intent(*args, **kwargs):
            intent.rename(parked)
            return write_file(*args, **kwargs)

        with mock.patch("sbtd_cleanup_legacy.write_file", side_effect=write_without_intent):
            refused, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, refused["status"]), (3, "failed"), refused)
        self.assertEqual(agents.read_bytes(), original)
        self.assertFalse(journal.exists())
        (row,) = refused["cleanup_legacy"]["receipt"]["payload"]["results"]
        self.assertIs(row["writes"], False)
        self.assertNotIn("retirement_completion", row)
        self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), original)

        parked.rename(intent)
        resumed, code = fixture.apply(plan, plan_id, Path(refused["cleanup_legacy"]["receipt_path"]))
        self.assertEqual((code, resumed["status"]), (0, "cleaned"), resumed)
        self.assertEqual(agents.read_bytes(), b"\n\n# own rules\n\n")


    def _prepare_fence_cleanup(self, *, only_fence=True):
        fixture = self.fixture
        if only_fence:
            shutil.rmtree(fixture.project / ".gitnexus")
            shutil.rmtree(fixture.skills / "trellis-workflow")
            for relative in (".codex/config.toml", ".claude.json", ".kimi-code/mcp.json", ".omp/agent/mcp.json"):
                (fixture.home / relative).unlink()
        planned, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(self._fence_evidence()),
        )
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)
        return Path(planned["cleanup_legacy"]["plan_path"]), planned["plan_id"]

    def test_composed_cleanup_resumes_after_cumulative_receipt_save_failure(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        plan, plan_id = self._prepare_fence_cleanup()
        agents = fixture.project / "AGENTS.md"
        original = agents.read_bytes()

        def refuse_cumulative(path, document, **options):
            if path.name.startswith("cleanup-legacy-receipt-"):
                raise OSError("cumulative receipt persistence denied")
            return save_document(path, document, **options)

        with mock.patch("sbtd_cleanup_legacy.save_document", side_effect=refuse_cumulative):
            failed, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, failed["status"], failed["writes"]), (3, "failed", True), failed)
        self.assertEqual(agents.read_bytes(), b"\n\n# own rules\n\n")
        resumed, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, resumed["status"]), (0, "cleaned"), resumed)
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=Path(resumed["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(agents.read_bytes(), original)

    @unittest.skipUnless(os.name == "posix", "POSIX ownership fixture")
    def test_composed_cleanup_preserves_group_and_refuses_owner_drift(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        original = agents.read_bytes()
        default_group = agents.stat().st_gid
        group = _set_supplementary_group(agents)
        if group is None:
            self.skipTest("needs an unprivileged supplementary group change")

        plan, plan_id = self._prepare_fence_cleanup()
        cleaned, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        self.assertEqual(agents.stat().st_gid, group)
        receipt = Path(cleaned["cleanup_legacy"]["receipt_path"])
        cleaned_bytes = agents.read_bytes()
        mode = agents.stat().st_mode
        os.chown(agents, -1, default_group)
        self.assertEqual(agents.stat().st_mode, mode)
        refused, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(agents.read_bytes(), cleaned_bytes)
        os.chown(agents, -1, group)
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(agents.read_bytes(), original)
        self.assertEqual(agents.stat().st_gid, group)

    def test_rollback_requires_refreshed_receipt_after_later_composed_completion(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        plan, plan_id = self._prepare_fence_cleanup()
        agents = fixture.project / "AGENTS.md"
        original = agents.read_bytes()
        clock = json.loads(plan.read_bytes())["payload"]["created_at"]
        with mock.patch("sbtd_cleanup_legacy._now", return_value=clock):
            with mock.patch("sbtd_cleanup_legacy.write_file", side_effect=OSError("write denied")):
                failed, code = fixture.apply(plan, plan_id)
            self.assertEqual((code, failed["status"]), (3, "failed"), failed)
            self.assertEqual(agents.read_bytes(), original)
            stale = Path(failed["cleanup_legacy"]["receipt_path"])
            completed, code = fixture.apply(plan, plan_id, stale)
        self.assertEqual((code, completed["status"]), (0, "cleaned"), completed)
        cleaned = agents.read_bytes()
        refused, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=stale, environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("refreshed cumulative receipt", refused["reason"])
        self.assertEqual(agents.read_bytes(), cleaned)
        current = Path(completed["cleanup_legacy"]["receipt_path"])
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=current, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(agents.read_bytes(), original)

    def test_legacy_cleanup_receipts_require_unique_latest_finish(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        original = agents.read_bytes()
        plan, plan_id = self._prepare_fence_cleanup()
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        evidence = applied["cleanup_legacy"]
        # Use the same measured effect with the older producer's unlinked receipt shape.
        payload = evidence["receipt"]["payload"]
        payload.pop("previous_receipt_id", None)
        Path(evidence["receipt_path"]).unlink()
        created_at = json.loads(plan.read_bytes())["payload"]["created_at"]
        later = (datetime.fromisoformat(created_at) + timedelta(seconds=1)).isoformat()

        def old_receipt(started, finished):
            receipt = _seal_document({**payload, "started_at": started, "finished_at": finished}, "receipt_id")
            path = fixture.vault / f"cleanup-legacy-receipt-{receipt['receipt_id']}.json"
            save_document(path, receipt, private_root=fixture.vault)
            return path

        older = old_receipt(created_at, created_at)
        latest = old_receipt(created_at, later)
        prior_bytes = older.read_bytes(), latest.read_bytes()
        before = snapshot(fixture.base)
        refused, code = fixture.apply(plan, plan_id, older)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        again, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, again["status"]), (0, "cleaned"), again)
        self.assertEqual(Path(again["cleanup_legacy"]["receipt_path"]), latest)
        self.assertEqual(snapshot(fixture.base), before)

        tied = old_receipt(later, later)
        before = snapshot(fixture.base)
        for attempt in (latest, tied):
            refused, code = fixture.apply(plan, plan_id, attempt)
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
            refused, code = rollback_cleanup_legacy(
                plan, confirm_cleanup=plan_id, cleanup_receipt_path=attempt, environ=fixture.environ,
            )
            self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(snapshot(fixture.base), before)
        tied.unlink()

        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=latest, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(agents.read_bytes(), original)
        self.assertEqual((older.read_bytes(), latest.read_bytes()), prior_bytes)

    @unittest.skipUnless(os.name == "posix", "POSIX vendor composition")
    def test_composed_vendor_cleanup_rejects_replacement_after_vendor_measurement(self):
        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        (fixture.project / ".trellis").mkdir()
        vendor_after = _vendor_scrub(agents.read_bytes())

        def replace_after_measurement(*args, **kwargs):
            outcome = _fake_vendor_execute(*args, **kwargs)
            replacement = agents.with_name("replacement")
            replacement.write_bytes(vendor_after)
            replacement.chmod(agents.stat().st_mode & 0o777)
            replacement.replace(agents)
            return outcome

        with _fake_vendor(execute=replace_after_measurement):
            plan, plan_id = self._prepare_fence_cleanup(only_fence=False)
            failed, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, failed["status"]), (3, "failed"), failed)
        self.assertEqual(agents.read_bytes(), vendor_after)
        stale = Path(failed["cleanup_legacy"]["receipt_path"])
        refused, code = fixture.apply(plan, plan_id, stale)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(agents.read_bytes(), vendor_after)

    @unittest.skipUnless(os.name == "posix", "POSIX vendor composition")
    def test_composed_vendor_cleanup_reuses_measured_transition_on_retry(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        original = agents.read_bytes()
        (fixture.project / ".trellis").mkdir()
        with _fake_vendor():
            plan, plan_id = self._prepare_fence_cleanup(only_fence=False)
            with mock.patch("sbtd_cleanup_legacy.remove_reference", side_effect=_refuse_gitnexus_removal):
                failed, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, failed["status"]), (3, "failed"), failed)
        self.assertEqual(agents.read_bytes(), _vendor_scrub(original))
        completed, code = fixture.apply(plan, plan_id, Path(failed["cleanup_legacy"]["receipt_path"]))
        self.assertEqual((code, completed["status"]), (0, "cleaned"), completed)
        self.assertEqual(agents.read_bytes(), b"\n\n# own rules\n\n")
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=Path(completed["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(agents.read_bytes(), original)
        self.assertTrue((fixture.project / ".trellis").is_dir())

    def test_operation_receipt_plans_applies_rolls_back_and_retries(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        live = agents.read_bytes()
        descriptor = self._fence_evidence()
        envelope, code = plan_cleanup_legacy(
            [fixture.project],
            fixture.vault,
            skills_root=fixture.skills,
            environ=fixture.environ,
            retirement_evidence=str(descriptor),
        )
        if os.name == "nt":
            fixture.assert_windows_mixed_cleanup_blocked(self, envelope, code)
            return
        self.assertEqual(code, 0, envelope)
        plan_path = Path(envelope["cleanup_legacy"]["plan_path"])
        applied, code = fixture.apply(plan_path, envelope["plan_id"])
        self.assertEqual(code, 0, applied)
        cleaned = agents.read_bytes()
        self.assertIn(b"# own rules", cleaned)
        self.assertNotIn(b"graft:start", cleaned)
        self.assertNotIn(b"TRELLIS:START", cleaned)
        receipt = Path(applied["cleanup_legacy"]["receipt_path"])
        again, code = fixture.apply(plan_path, envelope["plan_id"], receipt)
        self.assertEqual(code, 0, again)
        self.assertEqual(agents.read_bytes(), cleaned)
        restored, code = rollback_cleanup_legacy(
            plan_path,
            confirm_cleanup=envelope["plan_id"],
            cleanup_receipt_path=receipt,
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(agents.read_bytes(), live)
        self.assertTrue((fixture.skills / "trellis-workflow").is_dir())
        refused, code = fixture.apply(plan_path, envelope["plan_id"])
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(agents.read_bytes(), live)
        fresh, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(descriptor),
        )
        self.assertEqual((code, fresh["status"]), (0, "planned"), fresh)
        self.assertNotEqual(fresh["plan_id"], envelope["plan_id"])
        reapplied, code = fixture.apply(Path(fresh["cleanup_legacy"]["plan_path"]), fresh["plan_id"])
        self.assertEqual((code, reapplied["status"]), (0, "cleaned"), reapplied)
        self.assertEqual(agents.read_bytes(), cleaned)

    def test_composed_mcp_cleanup_removes_only_attributed_and_legacy_servers(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        config = fixture.home / ".codex" / "config.toml"
        original, _ = _append_managed_server(config, fixture.home)
        live = config.read_bytes()
        backup = fixture.vault / "config-before.toml"
        backup.write_bytes(original)
        descriptor = self._evidence_descriptor(_operation_result(
            str(config), "toml", "graft-mcp", snapshot(backup), snapshot(config), backup,
        ))
        envelope, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(descriptor),
        )
        if os.name == "nt":
            fixture.assert_windows_mixed_cleanup_blocked(self, envelope, code)
            return
        self.assertEqual(code, 0, envelope)
        plan = Path(envelope["cleanup_legacy"]["plan_path"])
        plan_id = envelope["plan_id"]
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual(code, 0, applied)
        retired = config.read_bytes()
        self.assertIn(b"[mcp_servers.context7]", retired)
        self.assertNotIn(b"gitnexus", retired)
        self.assertNotIn(b"sbtd-graft", retired)
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual(code, 0, restored)
        self.assertEqual(config.read_bytes(), live)

    def test_composed_omp_directory_alias_edits_once_and_rolls_back(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        config = fixture.home / ".omp/agent/mcp.json"
        alias = fixture.home / ".OMP/agent/mcp.json"
        if not alias.is_file() or not alias.samefile(config):
            self.skipTest("requires case-insensitive directory aliases")
        fixture.environ["PI_CONFIG_DIR"] = ".OMP"
        launcher = fixture.home / "sbtd_graft_entry.py"
        launcher.write_bytes(b"fixture; not executed")
        original = fixture.vault / "omp-before.json"
        original.write_bytes(config.read_bytes())
        document = json.loads(original.read_bytes())
        document["mcpServers"]["sbtd-graft"] = {
            "type": "stdio", "command": sys.executable,
            "args": ["-E", "-s", str(launcher), "mcp", "--node", str(fixture.home / "node"),
                     "--entry", str(fixture.home / "cli.js")],
            "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
        }
        live = canonical_json_bytes(document)
        config.write_bytes(live)
        descriptor = self._evidence_descriptor(_operation_result(
            str(alias), "json", "graft-omp-mcp", snapshot(original), snapshot(config), original,
        ))
        planned, code = plan_cleanup_legacy(
            [fixture.project], fixture.vault, skills_root=fixture.skills,
            environ=fixture.environ, retirement_evidence=str(descriptor),
        )
        sealed = planned["cleanup_legacy"]
        payload = sealed["plan"]["payload"]
        self.assertFalse(payload["graftRetirement"]["candidates"])
        (candidate,) = (row for row in payload["shared"]["mcp"]["candidates"] if row["host"] == "omp")
        self.assertEqual(candidate["path"], str(config))
        self.assertEqual(candidate["graft"]["path"], str(alias))
        self.assertEqual(config.read_bytes(), live)
        if os.name == "nt":
            fixture.assert_windows_mixed_cleanup_blocked(self, planned, code)
            return
        self.assertEqual((code, planned["status"]), (0, "planned"), planned)

        plan, plan_id = Path(sealed["plan_path"]), planned["plan_id"]
        cleaned, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, cleaned["status"]), (0, "cleaned"), cleaned)
        outcome = cleaned["cleanup_legacy"]
        (row,) = (row for row in outcome["receipt"]["payload"]["results"]
                  if row["path"] in {str(config), str(alias)})
        self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), live)
        self.assertEqual(json.loads(config.read_bytes()), {
            "mcpServers": {"browser": {"command": "npx", "args": ["@playwright/mcp"]}},
        })
        receipt = Path(outcome["receipt_path"])
        retried, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, retried["status"]), (0, "cleaned"), retried)
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), live)
        self.assertTrue(config.samefile(alias))

    @unittest.skipUnless(os.name == "nt", "Windows staged ACL privacy")
    def test_windows_retirement_refuses_content_read_acl_before_confirmation(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from tests.test_sbtd_retirement import native_file_acl

        fixture = self.fixture
        config, record = self._created_codex_config()
        raw = config.read_bytes()
        options = self._reset_options(record)
        private = native_file_acl(config, world_rights="ReadAttributes")
        approved = plan_reset_retirement(**options, standalone=True)
        self.assertEqual(approved["status"], "planned", approved)
        acl = native_file_acl(config, world_rights="ReadData")
        baseline = snapshot(fixture.base)

        with mock.patch("sbtd_cleanup_legacy._cleanup_execution_lock") as lock:
            forbidden, code = plan_cleanup_legacy(
                [fixture.project], fixture.vault, skills_root=fixture.skills, environ=fixture.environ,
                retirement_evidence=options["evidence"][0]["path"],
            )
            self.assertEqual(code, 2, forbidden)
            self.assertNotIn("plan_path", forbidden["cleanup_legacy"])
            for confirmation in (None, approved["plan_id"]):
                refused = plan_reset_retirement(**options, standalone=True, confirm=confirmation)
                self.assertIsNone(refused["retirement_plan_id"])
                self.assertIsNone(refused["receipt_path"])
                self.assertEqual((refused["status"], refused["writes"]), ("blocked", False), refused)
                self.assertIsNone(refused["plan_id"])
                self.assertIn("staging privacy", refused["reason"])
        lock.assert_not_called()
        self.assertEqual((forbidden["status"], forbidden["plan_id"], forbidden["writes"]), ("blocked", None, False))
        self.assertEqual(snapshot(fixture.base), baseline)
        self.assertEqual(native_file_acl(config), acl)

        self.assertEqual(native_file_acl(config, world_rights="ReadAttributes"), private)
        approved = plan_reset_retirement(**options, standalone=True)
        applied = plan_reset_retirement(**options, standalone=True, confirm=approved["plan_id"])
        self.assertEqual((applied["status"], applied["writes"]), ("cleaned", True), applied)
        self.assertFalse(config.exists())
        restored, code = rollback_cleanup_legacy(
            Path(applied["plan_path"]), confirm_cleanup=approved["plan_id"],
            cleanup_receipt_path=Path(applied["receipt_path"]), environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(native_file_acl(config), private)

    @unittest.skipUnless(os.name == "nt", "Windows ACL semantics")
    def test_windows_composed_cleanup_binds_acl_on_apply_retry_and_rollback(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from tests.test_sbtd_retirement import native_file_acl

        fixture = self.fixture
        config, config_proof = self._created_codex_config()
        config_before = config.read_bytes()
        agents = fixture.project / "AGENTS.md"
        live = agents.read_bytes()
        original_mode = agents.stat().st_mode
        acl = native_file_acl(agents, world_rights="ReadAttributes")
        descriptor = self._evidence_descriptor(self._fence_result(), config_proof)
        options = {
            "skills_root": fixture.skills, "environ": fixture.environ,
            "retirement_evidence": str(descriptor),
        }
        before = (snapshot(fixture.project), snapshot(fixture.home))
        mixed, code = plan_cleanup_legacy([fixture.project], fixture.vault, **options)
        fixture.assert_windows_mixed_cleanup_blocked(self, mixed, code)
        self.assertEqual((snapshot(fixture.project), snapshot(fixture.home)), before)
        self.assertEqual(native_file_acl(agents), acl)

        shutil.rmtree(fixture.project / ".gitnexus")
        shutil.rmtree(fixture.skills / "trellis-workflow")
        for relative in (".claude.json", ".kimi-code/mcp.json", ".omp/agent/mcp.json"):
            (fixture.home / relative).unlink()
        envelope, code = plan_cleanup_legacy([fixture.project], fixture.vault, **options)
        self.assertEqual(code, 0, envelope)
        plan = Path(envelope["cleanup_legacy"]["plan_path"])
        plan_id = envelope["plan_id"]
        self.assertTrue(native_file_acl(agents, world_rights="ReadData") != acl)
        blocked, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, blocked["status"]), (2, "blocked"))
        self.assertEqual(agents.read_bytes(), live)
        self.assertEqual(agents.stat().st_mode, original_mode)
        self.assertEqual(config.read_bytes(), config_before)
        self.assertTrue(native_file_acl(agents, world_rights="ReadAttributes") == acl)
        result, code = fixture.apply(plan, plan_id)
        self.assertEqual(code, 0, result)
        cleaned = agents.read_bytes()
        self.assertIn(b"# own rules", cleaned)
        self.assertNotIn(b"graft:start", cleaned)
        self.assertNotIn(b"TRELLIS:START", cleaned)
        self.assertTrue(native_file_acl(agents) == acl, "composed apply changed Windows ACL")
        receipt = Path(result["cleanup_legacy"]["receipt_path"])
        self.assertTrue(native_file_acl(agents, world_rights="ReadData") != acl)
        # Unchanged file bytes and DOS mode cannot authorize replay or rollback.
        self.assertEqual(agents.read_bytes(), cleaned)
        self.assertEqual(agents.stat().st_mode, original_mode)
        blocked, code = fixture.apply(plan, plan_id, receipt)
        self.assertEqual((code, blocked["status"]), (2, "blocked"))
        blocked, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, blocked["status"]), (2, "blocked"))
        self.assertFalse(config.exists())
        self.assertTrue(native_file_acl(agents, world_rights="ReadAttributes") == acl)
        restored, code = rollback_cleanup_legacy(
            plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt, environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(agents.read_bytes(), live)
        self.assertEqual(config.read_bytes(), config_before)
        self.assertTrue(native_file_acl(agents) == acl, "composed rollback changed Windows ACL")

    @unittest.skipUnless(os.name == "nt", "Windows native publication evidence")
    def test_windows_cleanup_journals_verified_write_before_original_disposal(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy
        from sbtd_retirement_permissions import _delete_handle, _file_identity, file_identity

        for composed in (False, True):
            with self.subTest(composed=composed), tempfile.TemporaryDirectory() as directory:
                fixture = CleanupLegacyFixture(Path(directory))
                config = fixture.home / ".codex/config.toml"
                if not composed:
                    config.write_bytes(b'[mcp_servers.neighbor]\ncommand = "ordinary-tool"\n')
                before, _ = _append_managed_server(config, fixture.home)
                original = config.read_bytes()
                identity_before = file_identity(config)
                backup = fixture.vault / "codex-before.toml"
                backup.write_bytes(before)
                result = _operation_result(
                    str(config), "toml", "graft-mcp", snapshot(backup), snapshot(config), backup,
                )
                descriptor = fixture.vault / "descriptor.json"
                evidence_path = fixture.vault / "graft-evidence.json"
                evidence_path.write_bytes(canonical_json_bytes({"graftWiring": {"operationResults": [result]}}))
                _write_sealed(descriptor, {
                    "schema": "sbtd-retirement-evidence/1",
                    "items": [{"kind": "operation-results", "path": str(evidence_path)}],
                }, "descriptor_id")
                if composed:
                    # Only the native composed edit remains; generic Windows
                    # compensation is intentionally not authorized.
                    (fixture.project / "AGENTS.md").write_bytes(b"# own rules\n")
                    shutil.rmtree(fixture.project / ".gitnexus")
                    shutil.rmtree(fixture.skills / "trellis-workflow")
                    for name in (".claude.json", ".kimi-code/mcp.json", ".omp/agent/mcp.json"):
                        (fixture.home / name).unlink()
                    prepared, code = plan_cleanup_legacy(
                        [fixture.project], fixture.vault, skills_root=fixture.skills,
                        environ=fixture.environ, retirement_evidence=str(descriptor),
                    )
                    self.assertEqual((code, prepared["status"]), (0, "planned"), prepared)
                    plan_id = prepared["plan_id"]
                    plan = Path(prepared["cleanup_legacy"]["plan_path"])
                else:
                    options = {
                        "selections": {
                            "host": "codex", "configs": [{"role": "codex-mcp", "path": str(config)}],
                            "projects": [], "vault": str(fixture.vault), "retiring_launchers": [],
                        },
                        "vault": fixture.vault, "environ": fixture.environ, "standalone": True,
                        "evidence": [{"kind": "descriptor", "path": str(descriptor)}],
                    }
                    prepared = plan_reset_retirement(**options)
                    self.assertEqual(prepared["status"], "planned", prepared)
                    plan_id = prepared["plan_id"]
                    plan = fixture.vault / f"cleanup-legacy-plan-{plan_id}.json"
                journal = fixture.vault / plan_id / "retirement" / "000.json"
                observed = []

                def refuse_original_disposal(handle, *, read_only):
                    if _file_identity(handle) != identity_before:
                        return _delete_handle(handle, read_only=read_only)
                    observed.append(json.loads(journal.read_bytes())["payload"])
                    raise OSError("fixture: verified publication, original still held")

                with mock.patch("sbtd_retirement_permissions._delete_handle", side_effect=refuse_original_disposal):
                    if composed:
                        applied, code = fixture.apply(plan, plan_id)
                        self.assertEqual(code, 3, applied)
                        context = applied["cleanup_legacy"]
                    else:
                        applied = plan_reset_retirement(**options, confirm=plan_id)
                        context = applied
                self.assertEqual((applied["status"], applied["writes"]), ("failed", True), applied)
                (witness,) = observed
                self.assertEqual(witness["windows_identity_after"], file_identity(config))
                self.assertNotEqual(witness["windows_identity_after"], identity_before)
                self.assertEqual(witness["after"], snapshot(config))
                (held,) = (Path(ref["path"]) for ref in context["retained_refs"])
                self.assertEqual(held.read_bytes(), original)
                receipt = Path(context["receipt_path"])
                with mock.patch("sbtd_migration_files.write_file", side_effect=AssertionError("no replay")):
                    retried, code = fixture.apply(plan, plan_id, receipt)
                self.assertEqual((code, retried["status"]), (0, "cleaned"), retried)
                self.assertTrue(held.is_file())
                current = Path(retried["cleanup_legacy"]["receipt_path"])
                cleaned = config.read_bytes()
                replacement = config.with_name("same-bytes.toml")
                replacement.write_bytes(cleaned)
                config.rename(config.with_name("measured.toml"))
                replacement.rename(config)
                before_drift = snapshot(fixture.base)
                denied, code = fixture.apply(plan, plan_id, current)
                self.assertEqual((code, denied["status"]), (2, "blocked"), denied)
                self.assertEqual(snapshot(fixture.base), before_drift)
                config.unlink()
                config.with_name("measured.toml").rename(config)
                restored, code = rollback_cleanup_legacy(
                    plan, confirm_cleanup=plan_id, cleanup_receipt_path=current, environ=fixture.environ,
                )
                self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
                self.assertEqual(config.read_bytes(), original)
                self.assertEqual(held.read_bytes(), original)

    @unittest.skipUnless(os.name == "nt", "Windows native original custody")
    def test_windows_composed_retirement_keeps_original_without_durable_completion(self):
        from sbtd_migration_files import save_document
        from sbtd_retirement_permissions import file_identity

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        original, identity = agents.read_bytes(), file_identity(agents)
        plan, plan_id = self._prepare_fence_cleanup()
        journal = fixture.vault / plan_id / "retirement" / "000.json"

        def refuse_completion(path, document, **kwargs):
            if path == journal:
                raise OSError("fixture journal unavailable")
            return save_document(path, document, **kwargs)

        with mock.patch("sbtd_cleanup_legacy.save_document", side_effect=refuse_completion):
            partial, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, partial["status"], partial["writes"]), (3, "failed", True), partial)
        result = partial["cleanup_legacy"]
        (row,) = result["receipt"]["payload"]["results"]
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["retirement_completion"]["payload"]["after"], snapshot(agents))
        (retained,) = row["retained_refs"]
        held = Path(retained["path"])
        self.assertEqual(file_identity(held), identity)
        self.assertEqual(held.read_bytes(), original)
        self.assertEqual(Path(row["backup_ref"]["path"]).read_bytes(), original)
        self.assertFalse(journal.exists())

    @unittest.skipUnless(os.name == "nt", "Windows ACL semantics")
    def test_windows_reset_retry_refuses_acl_only_drift(self):
        from sbtd_cleanup_legacy import plan_reset_retirement
        from tests.test_sbtd_retirement import native_file_acl

        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        acl = native_file_acl(agents, world_rights="ReadAttributes")
        descriptor = self._fence_evidence()
        selections = {
            "host": "codex",
            "configs": [{"role": "codex-mcp", "path": str(fixture.home / ".codex" / "config.toml")}],
            "projects": [str(fixture.project)], "vault": str(fixture.vault), "retiring_launchers": [],
        }
        options = {
            "selections": selections, "evidence": [{"kind": "descriptor", "path": str(descriptor)}],
            "vault": fixture.vault,
        }
        preview = plan_reset_retirement(**options)
        with mock.patch.dict(os.environ, fixture.environ, clear=True):
            applied = plan_reset_retirement(**options, confirm=preview["plan_id"])
        self.assertEqual(applied["status"], "cleaned", applied)
        self.assertEqual(native_file_acl(agents), acl)
        plan, receipt = Path(applied["plan_path"]), Path(applied["receipt_path"])
        retried, code = fixture.apply(plan, preview["plan_id"], receipt)
        self.assertEqual((code, retried["status"]), (0, "cleaned"), retried)

        cleaned = agents.read_bytes()
        mode = agents.stat().st_mode
        self.assertNotEqual(native_file_acl(agents, world_rights="ReadData"), acl)
        self.assertEqual((agents.read_bytes(), agents.stat().st_mode), (cleaned, mode))
        retained = set(fixture.vault.rglob("*"))
        refused, code = fixture.apply(plan, preview["plan_id"], receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual((agents.read_bytes(), agents.stat().st_mode), (cleaned, mode))
        self.assertNotEqual(native_file_acl(agents), acl)
        self.assertEqual(set(fixture.vault.rglob("*")), retained)

    @unittest.skipUnless(os.name == "nt", "Windows ACL semantics")
    def test_windows_vendor_overlap_blocks_before_execution(self):
        fixture = self.fixture
        descriptor = self._fence_evidence()
        (fixture.project / ".trellis").mkdir()
        before = (snapshot(fixture.project), snapshot(fixture.home))
        execute = mock.Mock()
        with _fake_vendor(execute=execute):
            envelope, code = plan_cleanup_legacy(
                [fixture.project], fixture.vault, skills_root=fixture.skills,
                environ=fixture.environ, retirement_evidence=str(descriptor),
            )
            self.assertEqual((code, envelope["status"]), (2, "blocked"), envelope)
            self.assertIn("Retire the Graft entry separately", envelope["reason"])
            self.assertEqual((snapshot(fixture.project), snapshot(fixture.home)), before)
            sealed = snapshot(fixture.base)
            blocked, code = fixture.apply(Path(envelope["cleanup_legacy"]["plan_path"]), envelope["plan_id"])
            self.assertEqual((code, blocked["status"]), (2, "blocked"), blocked)
            self.assertEqual(blocked["reason"], envelope["reason"])
            self.assertEqual(snapshot(fixture.base), sealed)
        execute.assert_not_called()

    def test_manifest_deployment_reset_does_not_touch_skill_or_trellis(self):
        from sbtd_cleanup_legacy import plan_reset_retirement, rollback_cleanup_legacy

        fixture = self.fixture
        config = fixture.home / ".codex" / "config.toml"

        before, _launcher = _append_managed_server(config, fixture.home)
        owned = config.read_bytes()
        backup = fixture.vault / "codex-before.toml"
        backup.write_bytes(before)
        result = _operation_result(
            str(config),
            "toml",
            "graft-mcp",
            snapshot(backup),
            snapshot(config),
            backup,
        )
        manifest_payload = {
            "shared_operations": [
                {
                    "resource_id": result["resource_id"],
                    "operation_id": result["operation_ids"][0],
                    "target": str(config),
                    "selector": "graft-mcp",
                    "change": {"kind": "configure-graft"},
                    "phase": "deploy",
                    "owner_kind": "toml",
                    "dependent_projects": result["dependent_projects"],
                    "before_requirement": {"kind": "state", "state": result["before"]},
                }
            ],
            "projects": [],
        }
        manifest = fixture.vault / "manifest.json"
        _write_sealed(manifest, manifest_payload, "manifest_id")
        deployment_payload = {
            "manifest_id": hashlib.sha256(
                canonical_json_bytes(manifest_payload)
            ).hexdigest(),
            "shared_results": [result],
            "projects": [],
        }
        deployment = fixture.vault / "deployment.json"
        _write_sealed(deployment, deployment_payload, "deployment_id")
        selections = {
            "host": "codex",
            "configs": [
                {"role": "codex-mcp", "path": str(config)},
                {"role": "codex-hooks", "path": str(fixture.home / ".codex" / "hooks.json")},
            ],
            "projects": [],
            "vault": None,
            "retiring_launchers": [],
        }
        evidence = [
            {
                "kind": "manifest-deployment",
                "manifest": str(manifest),
                "deployment": str(deployment),
            }
        ]
        preview = plan_reset_retirement(
            selections=selections, evidence=evidence, vault=fixture.vault, environ=fixture.environ,
        )
        self.assertEqual(preview["status"], "planned", preview)
        self.assertFalse(preview["plan"]["payload"]["projects"])
        self.assertFalse(preview["plan"]["payload"]["shared"]["skills"]["candidates"])
        with mock.patch.dict(os.environ, fixture.environ, clear=True):
            applied = plan_reset_retirement(
                selections=selections,
                evidence=evidence,
                vault=fixture.vault,
                confirm=preview["plan_id"],
            )
        self.assertEqual(applied["status"], "cleaned", applied)
        retired = config.read_bytes()
        self.assertNotIn(b"sbtd-graft", retired)
        self.assertIn(b"gitnexus", retired)
        self.assertIn(b"context7", retired)
        self.assertTrue((fixture.skills / "trellis-workflow").is_dir())
        self.assertTrue((fixture.project / ".gitnexus").is_dir())
        self.assertFalse((fixture.project / ".trellis").exists())
        plan_path = Path(applied["plan_path"])
        receipt = Path(applied["receipt_path"])
        self.assertEqual(applied["retirement_plan_id"], preview["plan_id"])
        composed = hashlib.sha256(
            canonical_json_bytes(
                {
                    "retirementPlan": preview["plan_id"],
                    "installation": [{"target": str(config)}],
                }
            )
        ).hexdigest()
        self.assertNotEqual(composed, preview["plan_id"])
        refused, code = rollback_cleanup_legacy(
            plan_path,
            confirm_cleanup=composed,
            cleanup_receipt_path=receipt,
            environ=fixture.environ,
        )
        self.assertEqual(code, 2, refused)
        self.assertEqual(config.read_bytes(), retired)
        foreign_vault = fixture.base / "other-vault"
        foreign_vault.mkdir(mode=0o700)
        foreign = foreign_vault / "receipt.json"
        foreign.write_bytes(receipt.read_bytes())
        refused, code = rollback_cleanup_legacy(
            plan_path,
            confirm_cleanup=preview["plan_id"],
            cleanup_receipt_path=foreign,
            environ=fixture.environ,
        )
        self.assertEqual(code, 2, refused)
        self.assertEqual(config.read_bytes(), retired)
        config.write_bytes(retired + b"\n# user changed config\n")
        refused, code = fixture.apply(plan_path, preview["plan_id"], receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(config.read_bytes(), retired + b"\n# user changed config\n")
        config.write_bytes(retired)
        mode = config.stat().st_mode & 0o777
        config.chmod(mode ^ 0o200)
        refused, code = fixture.apply(plan_path, preview["plan_id"], receipt)
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(config.read_bytes(), retired)
        refused, code = rollback_cleanup_legacy(
            plan_path,
            confirm_cleanup=preview["plan_id"],
            cleanup_receipt_path=receipt,
            environ=fixture.environ,
        )
        self.assertEqual(code, 2, refused)
        self.assertEqual(config.read_bytes(), retired)
        config.chmod(mode)
        restored, code = rollback_cleanup_legacy(
            plan_path,
            confirm_cleanup=applied["retirement_plan_id"],
            cleanup_receipt_path=receipt,
            environ=fixture.environ,
        )
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(config.read_bytes(), owned)
        self.assertTrue((fixture.skills / "trellis-workflow").is_dir())
        self.assertTrue((fixture.project / ".gitnexus").is_dir())

    def test_substituted_backup_and_foreign_config_do_not_write(self):
        from sbtd_cleanup_legacy import apply_cleanup_legacy, plan_reset_retirement
        from sbtd_retirement import inspect_retirement, render_candidates

        fixture = self.fixture
        config = fixture.home / ".codex" / "config.toml"
        before, _launcher = _append_managed_server(config, fixture.home)
        backup = fixture.vault / "codex-before.toml"
        backup.write_bytes(before)
        identity = {
            "id": resource_id("upgrade-host", str(config)), "kind": "mcp",
            "target": str(config), "decision": "replace",
            "before": snapshot(backup), "desired": snapshot(config),
        }
        upgrade_plan = {
            "plan_schema": "upgrade-plan",
            "status": "planned", "backup_root": str(fixture.vault),
            "resources": [
                {
                    **identity, "classification": "unknown-drift",
                    "source": {"path": str(_launcher), "state": None},
                    "details": {"launcher": {"path": str(_launcher)}},
                }
            ],
        }
        plan_file = fixture.vault / "upgrade-plan.json"
        _write_sealed(plan_file, upgrade_plan, "plan_id")
        upgrade_receipt = {
            "receipt_schema": "upgrade-receipt",
            "plan_id": hashlib.sha256(canonical_json_bytes(upgrade_plan)).hexdigest(),
            "status": "succeeded", "backup_root": str(fixture.vault),
            "resources": [
                {
                    **identity,
                    "result": "succeeded",
                    "mutated": True,
                    "after": snapshot(config),
                    "mechanical_before": snapshot(backup), "mechanical_after": snapshot(config),
                    "created_parents": [], "reason": None,
                    "backup_ref": {"path": str(backup), "state": snapshot(backup)},
                }
            ],
        }
        receipt = _seal_document(upgrade_receipt, "receipt_id")
        receipt_file = fixture.vault / f"upgrade-receipt-{receipt['receipt_id']}.json"
        receipt_file.write_bytes(canonical_json_bytes({
            **receipt, "receipt_path": str(receipt_file), "status": upgrade_receipt["status"],
        }))
        selections = {
            "host": "codex",
            "configs": [
                {"role": "codex-mcp", "path": str(config)},
                {"role": "codex-hooks", "path": str(fixture.home / ".codex" / "hooks.json")},
            ],
            "projects": [],
            "vault": None,
            "retiring_launchers": [],
        }
        evidence = [
            {
                "kind": "upgrade-plan-apply",
                "plan": str(plan_file),
                "receipt": str(receipt_file),
            }
        ]
        preview = plan_reset_retirement(
            selections=selections, evidence=evidence, vault=fixture.vault
        )
        self.assertEqual(preview["status"], "planned", preview)
        evil = json.loads(canonical_json_bytes(preview["plan"]))
        attacker = fixture.vault / "attacker.toml"
        attacker.write_bytes(b"evil = true\n")
        candidate = evil["payload"]["graftRetirement"]["candidates"][0]
        candidate["backup_ref"] = {"path": str(attacker), "state": snapshot(attacker)}
        candidate["desired"] = snapshot(attacker)
        evil["plan_id"] = hashlib.sha256(canonical_json_bytes(evil["payload"])).hexdigest()
        evil_path = fixture.vault / f"cleanup-legacy-plan-{evil['plan_id']}.json"
        evil_path.write_bytes(canonical_json_bytes(evil))
        live = config.read_bytes()
        refused, code = apply_cleanup_legacy(
            evil_path, confirm_cleanup=evil["plan_id"], environ=fixture.environ
        )
        self.assertEqual(code, 2, refused)
        self.assertEqual(config.read_bytes(), live)

        foreign = fixture.base / "not-domain" / "config.toml"
        foreign.parent.mkdir()
        foreign.write_bytes(live)
        foreign_backup = fixture.vault / "foreign-before.toml"
        foreign_backup.write_bytes(before)
        foreign_result = _operation_result(
            str(foreign),
            "toml",
            "graft-mcp",
            snapshot(foreign_backup),
            snapshot(foreign),
            foreign_backup,
        )
        foreign_evidence_path = fixture.vault / "foreign-results.json"
        foreign_evidence_path.write_bytes(
            json.dumps({"operationResults": [foreign_result]}).encode()
        )
        foreign_selections = {
            "host": "codex",
            "configs": [{"role": "codex-mcp", "path": str(foreign)}],
            "projects": [],
            "vault": str(fixture.vault),
            "retiring_launchers": [],
        }
        report = inspect_retirement(
            selections=foreign_selections,
            evidence=[{"kind": "operation-results", "path": str(foreign_evidence_path)}],
        )
        view = render_candidates(report, purpose="reset")
        self.assertTrue(view["candidates"])
        payload = {
            "purpose": "retirement-reset",
            "backup_root": str(fixture.vault),
            "selections": foreign_selections,
            "evidence": [{"kind": "operation-results", "path": str(foreign_evidence_path)}],
            "projects": [],
            "shared": {
                "skills": {"candidates": [], "blocked": []},
                "mcp": {"candidates": [], "blocked": []},
            },
            "graftRetirement": {
                "selections": foreign_selections,
                "evidence": [{"kind": "operation-results", "path": str(foreign_evidence_path)}],
                "report": report,
                "view": view,
                "candidates": [
                    dict(item, kind="graft-retire", path=str(item["path"]))
                    for item in view["candidates"]
                ],
            },
            "stop": False,
        }
        for item in payload["graftRetirement"]["candidates"]:
            item["before"] = snapshot(Path(item["path"]))
        plan_id = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
        foreign_plan = fixture.vault / f"cleanup-legacy-plan-{plan_id}.json"
        foreign_plan.write_bytes(
            canonical_json_bytes(
                {"schema_version": 1, "payload": payload, "plan_id": plan_id}
            )
        )
        foreign_before = foreign.read_bytes()
        refused, code = apply_cleanup_legacy(
            foreign_plan, confirm_cleanup=plan_id, environ=fixture.environ
        )
        self.assertEqual(code, 2, refused)
        self.assertEqual(foreign.read_bytes(), foreign_before)
        self.assertTrue((fixture.skills / "trellis-workflow").is_dir())

    def test_old_plan_without_graft_block_does_not_add_targets(self):
        fixture = self.fixture
        agents = fixture.project / "AGENTS.md"
        backup = fixture.vault / "unused-before.md"
        backup.write_bytes(AGENTS_BEFORE_GRAFT)
        result = _operation_result(
            str(agents),
            "markdown",
            "graft-agents",
            snapshot(backup),
            snapshot(agents),
            backup,
        )
        (fixture.vault / "unused-results.json").write_bytes(
            json.dumps({"operationResults": [result]}).encode()
        )
        path, _plan_id = fixture.prepare()
        document = json.loads(path.read_text())
        self.assertIn("graftRetirement", document["payload"])
        document["payload"].pop("graftRetirement")
        document["plan_id"] = hashlib.sha256(
            canonical_json_bytes(document["payload"])
        ).hexdigest()
        path.write_bytes(canonical_json_bytes(document))
        before = snapshot(fixture.base)
        refused, code = apply_cleanup_legacy(
            path, confirm_cleanup=document["plan_id"],
            environ={**fixture.environ, "PI_CODING_AGENT_DIR": "session-agent"},
        )
        self.assertEqual((code, refused["status"], refused["plan_id"]), (2, "blocked", None), refused)
        self.assertIn("PI_CODING_AGENT_DIR", refused["reason"])
        self.assertEqual(snapshot(fixture.base), before)
        applied, code = fixture.apply(path, document["plan_id"])
        self.assertEqual(code, 0, applied)
        cleaned = agents.read_bytes()
        self.assertIn(b"graft:start", cleaned)
        self.assertIn(b"# own rules", cleaned)
        self.assertNotIn(b"TRELLIS:START", cleaned)

    @unittest.skipUnless(os.name == "posix", "POSIX mode fixture")
    def test_legacy_plan_retry_preserves_recorded_permissions(self):
        fixture = self.fixture
        plan, _ = fixture.prepare()
        payload = json.loads(plan.read_bytes())["payload"]
        payload.pop("graftRetirement")
        _write_sealed(plan, payload, "plan_id")
        plan_id = json.loads(plan.read_bytes())["plan_id"]
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual(code, 0, applied)
        receipt = applied["cleanup_legacy"]
        agents = fixture.project / "AGENTS.md"
        row = next(r for r in receipt["receipt"]["payload"]["results"] if r["path"] == str(agents))
        changed = int(row["mode_after"], 8) ^ 0o020
        agents.chmod(changed)
        before = snapshot(fixture.project)
        refused, code = fixture.apply(plan, plan_id, Path(receipt["receipt_path"]))
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(agents.stat().st_mode & 0o7777, changed)
        self.assertEqual(snapshot(fixture.project), before)

    def test_backup_mode_drift_blocks_before_any_restore(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy

        fixture = self.fixture
        path, plan_id = fixture.prepare()
        applied, code = fixture.apply(path, plan_id)
        self.assertEqual(code, 0, applied)
        agents = fixture.project / "AGENTS.md"
        cleaned = agents.read_bytes()
        row = applied["cleanup_legacy"]["receipt"]["payload"]["results"][0]
        backup = Path(row["backup_ref"]["path"])
        current = backup.stat().st_mode & 0o777
        backup.chmod(current ^ 0o200)
        refused, code = rollback_cleanup_legacy(
            path,
            confirm_cleanup=plan_id,
            cleanup_receipt_path=Path(applied["cleanup_legacy"]["receipt_path"]),
            environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertEqual(agents.read_bytes(), cleaned)
        self.assertFalse((fixture.project / ".gitnexus").exists())
        self.assertFalse((fixture.skills / "trellis-workflow").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX descendant mode fixture")
    def test_rollback_requires_original_directory_descendant_modes(self):
        from sbtd_cleanup_legacy import rollback_cleanup_legacy
        from sbtd_migration_files import save_document

        fixture = self.fixture
        target = fixture.project / ".gitnexus"
        (target / "index").chmod(0o700)
        (target / "index/db.bin").chmod(0o600)
        plan, plan_id = fixture.prepare()
        applied, code = fixture.apply(plan, plan_id)
        self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
        self.assertFalse(target.exists())
        outcome = applied["cleanup_legacy"]
        receipt = Path(outcome["receipt_path"])
        payload = outcome["receipt"]["payload"]
        row = next(row for row in payload["results"] if row["path"] == str(target))
        backup = Path(row["backup_ref"]["path"])
        retired = snapshot(fixture.project)

        def rollback(receipt_path):
            return rollback_cleanup_legacy(
                plan, confirm_cleanup=plan_id, cleanup_receipt_path=receipt_path, environ=fixture.environ,
            )

        for relative, original, widened in (("index", 0o700, 0o755), ("index/db.bin", 0o600, 0o644)):
            with self.subTest(path=relative):
                member = backup / relative
                self.assertEqual(member.stat().st_mode & 0o777, original)
                member.chmod(widened)
                try:
                    self.assertEqual(snapshot(backup), row["before"])
                    refused, code = rollback(receipt)
                    self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                    self.assertEqual(stat.S_IMODE(member.stat().st_mode), widened)
                    self.assertEqual(snapshot(fixture.project), retired)
                    self.assertFalse((fixture.skills / "trellis-workflow").exists())
                finally:
                    member.chmod(original)

        old_payload = json.loads(plan.read_bytes())["payload"]
        candidate = next(item for item in old_payload["projects"][0]["candidates"] if item["path"] == str(target))
        candidate.pop("posix_tree_permissions_before")
        old_document = _seal_document(old_payload, "plan_id")
        old_id = old_document["plan_id"]
        old_plan = fixture.vault / f"cleanup-legacy-plan-{old_id}.json"
        save_document(old_plan, old_document, private_root=fixture.vault, darwin_acl=True)
        old_owner_payload = _with_fixture_cleanup_backups(fixture.vault, payload, old_id)
        old_owner_document = _seal_document(old_owner_payload, "receipt_id")
        old_owner_receipt = fixture.vault / f"cleanup-legacy-receipt-{old_owner_document['receipt_id']}.json"
        save_document(old_owner_receipt, old_owner_document, private_root=fixture.vault, darwin_acl=True)
        refused, code = rollback_cleanup_legacy(
            old_plan, confirm_cleanup=old_id, cleanup_receipt_path=old_owner_receipt, environ=fixture.environ,
        )
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("owner, group and mode", refused["reason"])
        self.assertEqual(snapshot(fixture.project), retired)
        self.assertFalse((fixture.skills / "trellis-workflow").exists())

        incomplete_row = dict(row)
        incomplete_row.pop("descendant_modes_digest_before")
        # A linked successor tests missing mode evidence without failing the latest-receipt gate.
        incomplete_document = _seal_document({
            **payload,
            "previous_receipt_id": outcome["receipt"]["receipt_id"],
            "results": [incomplete_row if result is row else result for result in payload["results"]],
        }, "receipt_id")
        incomplete_receipt = fixture.vault / f"cleanup-legacy-receipt-{incomplete_document['receipt_id']}.json"
        save_document(incomplete_receipt, incomplete_document, private_root=fixture.vault, darwin_acl=True)
        try:
            refused, code = rollback(incomplete_receipt)
        finally:
            incomplete_receipt.unlink()
        self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
        self.assertIn("lacks bound descendant modes", refused["reason"])
        self.assertEqual(snapshot(fixture.project), retired)
        self.assertFalse((fixture.skills / "trellis-workflow").exists())

        restored, code = rollback(receipt)
        self.assertEqual((code, restored["status"]), (0, "rolled-back"), restored)
        self.assertEqual(snapshot(target), row["before"])
        self.assertEqual((target / "index").stat().st_mode & 0o777, 0o700)
        self.assertEqual((target / "index/db.bin").stat().st_mode & 0o777, 0o600)

    def test_reset_plan_rejects_broad_skill_cleanup(self):
        from sbtd_cleanup_legacy import apply_cleanup_legacy

        fixture = self.fixture
        skill = fixture.skills / "trellis-workflow"
        selections = {
            "host": None,
            "configs": [],
            "projects": [],
            "vault": str(fixture.vault),
            "retiring_launchers": [],
        }
        payload = {
            "purpose": "retirement-reset",
            "backup_root": str(fixture.vault),
            "selections": selections,
            "evidence": [],
            "projects": [],
            "shared": {
                "skills": {
                    "candidates": [
                        {
                            "kind": "skill-directory",
                            "name": "trellis-workflow",
                            "path": str(skill),
                            "before": snapshot(skill),
                        }
                    ],
                    "blocked": [],
                },
                "mcp": {"candidates": [], "blocked": []},
            },
            "graftRetirement": {
                "selections": selections,
                "evidence": [],
                "report": {"schema": "sbtd-retirement/1", "items": []},
                "view": {"candidates": [], "stop": False},
                "candidates": [],
            },
            "stop": False,
        }
        plan_id = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
        plan_path = fixture.vault / f"cleanup-legacy-plan-{plan_id}.json"
        plan_path.write_bytes(
            canonical_json_bytes(
                {"schema_version": 1, "payload": payload, "plan_id": plan_id}
            )
        )
        refused, code = apply_cleanup_legacy(
            plan_path, confirm_cleanup=plan_id, environ=fixture.environ
        )
        self.assertEqual(code, 2, refused)
        self.assertTrue(skill.is_dir())

if __name__ == "__main__":
    unittest.main()
