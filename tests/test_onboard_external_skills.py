from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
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
from typing import cast
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ONBOARD = ROOT / "sbtd-workflow-onboard" / "scripts" / "onboard.py"
sys.path.insert(0, str(ONBOARD.parent))


class ExternalSkillInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="sbtd-external-skills-test-")
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.skills_dir = self.root / "skills"
        self.fake_repo = self.root / "upstream"
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.git_log = self.root / "git.log"
        self.env = os.environ.copy()
        self.env["HOME"] = str(self.home)
        self.env["FAKE_EXTERNAL_REPO"] = str(self.fake_repo)
        self.env["FAKE_GIT_LOG"] = str(self.git_log)
        self.env["PATH"] = os.pathsep.join((str(self.bin_dir), "/usr/bin", "/bin"))
        self.module_counter = 0

    def write_executable(self, name: str, body: str) -> Path:
        target = self.bin_dir / name
        target.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
        return target

    def write_fake_git(self, *, clone_succeeds: bool) -> None:
        status = "0" if clone_succeeds else "1"
        self.write_executable(
            "git",
            f"""
            #!/bin/sh
            printf '%s\n' "$*" >> "$FAKE_GIT_LOG"
            if [ "$1" = "clone" ]; then
              destination=""
              for argument in "$@"; do destination="$argument"; done
              if [ "{status}" -ne 0 ]; then
                printf 'simulated clone failure\n' >&2
                exit {status}
              fi
              mkdir -p "$destination"
              cp -R "$FAKE_EXTERNAL_REPO"/. "$destination"/
              exit 0
            fi
            if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
              printf '1111111111111111111111111111111111111111\n'
              exit 0
            fi
            exit 0
            """,
        )

    def write_upstream_skill(self, name: str, marker: str) -> None:
        target = self.fake_repo / "skills" / "engineering" / name
        target.mkdir(parents=True, exist_ok=True)
        (target / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: fixture\n---\n\n{marker}\n",
            encoding="utf-8",
        )

    def write_existing_skill(self, name: str, marker: str) -> None:
        target = self.skills_dir / name
        target.mkdir(parents=True, exist_ok=True)
        (target / "SKILL.md").write_text(marker, encoding="utf-8")

    def write_valid_skill(self, root: Path, name: str, marker: str = "fixture") -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: fixture\n---\n\n{marker}\n",
            encoding="utf-8",
        )
        return root

    def load_onboard_module(self):
        self.module_counter += 1
        module_name = f"onboard_external_test_{id(self)}_{self.module_counter}"
        spec = importlib.util.spec_from_file_location(module_name, ONBOARD)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load onboard module from {ONBOARD}")
        loader = cast(importlib.machinery.SourceFileLoader, spec.loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        self.addCleanup(sys.modules.pop, module_name, None)
        loader.exec_module(module)
        return module

    def run_onboard(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            (sys.executable, str(ONBOARD), *args),
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
        )

    def install(self, skills: str, source: str) -> subprocess.CompletedProcess[str]:
        return self.run_onboard(
            "install-external-skills",
            "--skills",
            skills,
            "--source",
            source,
            "--global-skills-dir",
            str(self.skills_dir),
            "--yes",
            "--json",
        )

    def test_upstream_uses_repository_when_the_contract_is_valid(self) -> None:
        self.write_fake_git(clone_succeeds=True)
        self.write_upstream_skill("diagnosing-bugs", "upstream marker")
        original = b"Repository license from this acquired revision.\n"
        (self.fake_repo / "LICENSE").write_bytes(original)

        completed = self.install("diagnosing-bugs", "upstream")

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        result = next(
            item for item in payload["results"] if item.get("name") == "diagnosing-bugs"
        )
        self.assertEqual(result["sourceUsed"], "upstream")
        self.assertEqual(
            result["sourceRevision"], "1111111111111111111111111111111111111111"
        )
        self.assertIn(
            "upstream marker",
            (self.skills_dir / "diagnosing-bugs" / "SKILL.md").read_text(),
        )
        self.assertEqual(
            (self.skills_dir / "diagnosing-bugs/SBTD-NOTICES/mattpocock-skills-LICENSE").read_bytes(),
            original,
        )

    def test_auto_uses_vendored_stable_without_accessing_upstream(self) -> None:
        self.write_fake_git(clone_succeeds=True)
        self.write_upstream_skill("diagnosing-bugs", "upstream marker")

        completed = self.install("diagnosing-bugs", "auto")

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        result = next(
            item for item in payload["results"] if item.get("name") == "diagnosing-bugs"
        )
        self.assertEqual(result["sourceUsed"], "stable")
        self.assertIsNone(result["fallbackReason"])
        self.assertTrue(result["stableSet"])
        self.assertFalse(self.git_log.exists())
        self.assertNotIn(
            "upstream marker",
            (self.skills_dir / "diagnosing-bugs" / "SKILL.md").read_text(),
        )

    def test_standalone_notices_survive_reinstall_and_stay_scoped(self) -> None:
        package = ONBOARD.parents[1] / "assets/external-skills"
        for name, expected in (
            ("impeccable", ("stable/licenses/impeccable-LICENSE", "stable/licenses/impeccable-NOTICE.md",
                            "notices/platform-design-skills-LICENSE")),
            ("ponytail-audit", ("stable/licenses/ponytail-LICENSE",)),
        ):
            target = self.skills_dir / name / "SBTD-NOTICES"
            for attempt in ("install", "reinstall"):
                with self.subTest(skill=name, attempt=attempt):
                    result = self.install(name, "stable")
                    self.assertEqual(result.returncode, 0, result.stdout)
                    self.assertEqual(
                        {p.name: p.read_bytes() for p in target.iterdir()},
                        {Path(p).name: (package / p).read_bytes() for p in expected},
                    )

    @unittest.skipUnless(os.name == "posix", "POSIX directory mode contract")
    def test_readonly_stage_preserves_mode_on_success_and_failure(self) -> None:
        from sbtd_external_notices import copy_notices

        source = self.root / "license"
        source.write_bytes(b"upstream terms\n")
        for succeeds in (False, True):
            stage = self.root / str(succeeds)
            stage.mkdir(mode=0o700)
            stage.chmod(0o555)
            self.addCleanup(stage.chmod, 0o700)
            overlay = {"SBTD-NOTICES/LICENSE": source if succeeds else self.root / "absent"}
            if succeeds:
                copy_notices(stage, overlay)
                self.assertEqual((stage / "SBTD-NOTICES/LICENSE").read_bytes(), source.read_bytes())
            else:
                with self.assertRaises(FileNotFoundError):
                    copy_notices(stage, overlay)
            self.assertEqual(stat.S_IMODE(stage.stat().st_mode), 0o555)

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions")
    def test_readonly_existing_skill_reinstalls_without_losing_notices(self) -> None:
        target = self.skills_dir / "impeccable"
        for attempt in range(2):
            if attempt:
                (target / "SKILL.md").write_bytes(b"old payload")
                target.chmod(0o555)
            result = self.install("impeccable", "stable")
            self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotEqual((target / "SKILL.md").read_bytes(), b"old payload")
        self.assertTrue((target / "SBTD-NOTICES/platform-design-skills-LICENSE").is_file())
        self.assertFalse(list(self.skills_dir.glob(".sbtd-external-*")))

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions")
    def test_reinstall_cleans_writable_old_root_with_readonly_nested_directory(self) -> None:
        target = self.write_valid_skill(self.skills_dir / "tdd", "tdd", "old payload")
        target.chmod(0o755)
        nested = target / "nested" / "readonly"
        nested.mkdir(parents=True)
        (nested / "old.bin").write_bytes(b"old nested payload\x00\xff")
        nested.chmod(0o555)

        completed = self.install("tdd", "stable")

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["transaction"]["status"], "committed", payload)
        self.assertFalse(payload["transaction"].get("retainedPaths"))
        self.assertEqual(
            (target / "SKILL.md").read_bytes(),
            (ONBOARD.parents[1] / "assets/external-skills/stable/skills/tdd/SKILL.md").read_bytes(),
        )
        self.assertFalse(nested.exists())
        self.assertEqual(list(self.skills_dir.glob(".sbtd-external-*")), [])

    def test_changed_retired_skill_is_retained_without_undoing_replacement(self):
        onboard = self.load_onboard_module()
        target = self.write_valid_skill(self.skills_dir / "tdd", "tdd", "old payload")
        marker = target / "original-marker"
        marker.write_bytes(b"old")
        original = marker.stat()
        publish = onboard._publish_external_stage
        changed = []

        def publish_then_edit_retired(candidate, destination):
            publish(candidate, destination)
            retired, = (p for p in self.skills_dir.rglob(marker.name)
                        if os.path.samestat(p.stat(), original))
            retired.write_bytes(b"new user edit")
            changed.append(retired)

        with mock.patch.object(onboard, "_publish_external_stage", side_effect=publish_then_edit_retired):
            results, tx = onboard.execute_external_skill_install(
                argparse.Namespace(source="stable"), ["tdd"], self.skills_dir
            )
        self.assertEqual(tx["status"], "committed-cleanup-incomplete", tx)
        self.assertFalse(tx["rolledBack"])
        retired, = changed
        self.assertEqual(retired.read_bytes(), b"new user edit")
        self.assertTrue(any(retired.is_relative_to(Path(path)) for path in tx["retainedPaths"]))
        self.assertTrue(any(row["status"] == "replaced" for row in results))
        self.assertFalse(marker.exists())
        self.assertTrue((target / "SBTD-NOTICES/mattpocock-skills-LICENSE").is_file())

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions")
    def test_readonly_publication_and_batch_rollback_preserve_modes_and_payloads(self):
        onboard = self.load_onboard_module()
        name = "tdd"
        target = self.skills_dir / name
        batch = [name, "shadcn"]
        self.skills_dir.mkdir()
        with tempfile.TemporaryDirectory(dir=self.root) as workspace:
            resolved = onboard.resolve_external_install_sources(batch, "stable", Path(workspace))
            stage = onboard.stage_external_skills([name], resolved, self.skills_dir)
            (stage / name).chmod(0o555)
            _, tx = onboard.commit_external_skill_transaction([name], resolved, self.skills_dir, stage)
            self.assertEqual(tx["status"], "committed", tx)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o555)
            notice = target / "SBTD-NOTICES/mattpocock-skills-LICENSE"
            original_notice = notice.read_bytes()
            original = b"keep this local change\r\n"
            (target / "SKILL.md").write_bytes(original)

            # Publish one readonly replacement, then fail before consuming the next readonly stage.
            stage = onboard.stage_external_skills(batch, resolved, self.skills_dir)
            for candidate in batch:
                (stage / candidate).chmod(0o555)
            real_publish = onboard._publish_external_stage

            def fail_later_publication(candidate, destination):
                if candidate.name == batch[1]:
                    raise OSError("simulated later publication failure")
                return real_publish(candidate, destination)

            with mock.patch.object(
                onboard, "_publish_external_stage", side_effect=fail_later_publication
            ):
                results, tx = onboard.commit_external_skill_transaction(
                    batch, resolved, self.skills_dir, stage
                )
            self.assertEqual(tx["status"], "rolled-back", tx)
            self.assertTrue(tx["rolledBack"])
            self.assertFalse(tx.get("retainedPaths"))
            self.assertFalse(stage.exists())
            self.assertTrue(
                all(
                    row["status"] == "failed"
                    and "simulated later publication failure" in row["error"]
                    for row in results
                )
            )
            self.assertEqual((target / "SKILL.md").read_bytes(), original)
            self.assertEqual(notice.read_bytes(), original_notice)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o555)
            self.assertEqual(list(self.skills_dir.iterdir()), [target])

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks and directory modes")
    def test_direct_transaction_apis_reject_symlink_ancestors_before_mutation(self) -> None:
        migration = importlib.import_module("sbtd_migration_files")
        contracts = importlib.import_module("onboard_contracts")
        onboard = self.load_onboard_module()
        real = self.root / "real"
        real.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(real, target_is_directory=True)
        with tempfile.TemporaryDirectory(dir=self.root) as workspace:
            resolved = onboard.resolve_external_install_sources(["tdd"], "stable", Path(workspace))
            target = self.write_valid_skill(real / "skills" / "tdd", "tdd", "old target")
            stage = onboard.stage_external_skills(["tdd"], resolved, target.parent)
            for mode in (0o755, 0o555):
                target.chmod(mode)
                (stage / "tdd").chmod(mode)
                before = migration.snapshot(real)
                for entry in ("stage", "commit-target", "commit-stage"):
                    with self.subTest(entry=entry, mode=oct(mode)):
                        with self.assertRaises(contracts.ContractError) as failure:
                            if entry == "stage":
                                onboard.stage_external_skills(["tdd"], resolved, alias / "new-skills")
                            else:
                                slots = alias / "skills" if entry == "commit-target" else target.parent
                                candidate = alias / stage.relative_to(real) if entry == "commit-stage" else stage
                                onboard.commit_external_skill_transaction(["tdd"], resolved, slots, candidate)
                        self.assertEqual(failure.exception.code, "unsafe-path")
                        self.assertEqual(migration.snapshot(real), before)
                        for path in (target, stage / "tdd"):
                            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)

    def test_upstream_supplement_requires_reviewed_content_and_attribution(self) -> None:
        stable = ONBOARD.parents[1] / "assets/external-skills/stable"
        self.write_fake_git(clone_succeeds=True)
        skill = self.fake_repo / "plugin/skills/impeccable"
        shutil.copytree(stable / "skills/impeccable", skill)
        for name in ("LICENSE", "NOTICE.md"):
            shutil.copyfile(stable / f"licenses/impeccable-{name}", self.fake_repo / name)
        # A different revision with unrelated changes can still use the same evidence.
        (skill / "other.md").write_text("unrelated update", encoding="utf-8")
        result = self.install("impeccable", "upstream")
        self.assertEqual(result.returncode, 0, result.stdout)
        target = self.skills_dir / "impeccable"
        (target / "local-marker").write_bytes(b"unchanged")
        for changed in (skill / "reference/ios.md", skill / "reference/android.md", self.fake_repo / "NOTICE.md"):
            original = changed.read_bytes()
            with self.subTest(changed=changed.name):
                if changed.name == "ios.md":
                    changed.rename(changed.with_suffix(".moved"))
                else:
                    changed.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                result = self.install("impeccable", "upstream")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("attribution", result.stdout)
                self.assertEqual((target / "local-marker").read_bytes(), b"unchanged")
            changed.write_bytes(original)

    def test_stable_mode_does_not_invoke_git(self) -> None:
        self.write_fake_git(clone_succeeds=False)

        completed = self.install("diagnosing-bugs", "stable")

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        result = next(
            item for item in payload["results"] if item.get("name") == "diagnosing-bugs"
        )
        self.assertEqual(result["sourceUsed"], "stable")
        self.assertFalse(self.git_log.exists())

    def test_strict_upstream_failure_leaves_every_existing_target_unchanged(
        self,
    ) -> None:
        self.write_fake_git(clone_succeeds=True)
        self.write_upstream_skill("diagnosing-bugs", "new diagnosing-bugs")
        self.write_existing_skill("diagnosing-bugs", "old diagnosing-bugs")
        self.write_existing_skill("tdd", "old tdd")

        completed = self.install("diagnosing-bugs,tdd", "upstream")

        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(
            (self.skills_dir / "diagnosing-bugs" / "SKILL.md").read_text(),
            "old diagnosing-bugs",
        )
        self.assertEqual((self.skills_dir / "tdd" / "SKILL.md").read_text(), "old tdd")

    def test_auto_uses_one_stable_set_for_the_whole_repository_group(self) -> None:
        self.write_fake_git(clone_succeeds=True)

        completed = self.install("diagnosing-bugs,tdd", "auto")

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        installed = {
            item["name"]: item
            for item in payload["results"]
            if item.get("name") in {"diagnosing-bugs", "tdd"}
        }
        self.assertEqual(
            {item["sourceUsed"] for item in installed.values()}, {"stable"}
        )
        self.assertEqual(
            len({item["stableSet"] for item in installed.values()}), 1
        )
        self.assertFalse(self.git_log.exists())

    def test_stable_promotion_requires_explicit_confirmation(self) -> None:
        completed = self.run_onboard(
            "promote-external-skills-stable",
            "--repository",
            "mattpocock-skills",
            "--revision",
            "2" * 40,
            "--stable-set",
            "2099-01-01.1",
            "--json",
        )

        self.assertEqual(completed.returncode, 2)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["repository"], "mattpocock-skills")
        self.assertEqual(payload["revision"], "2" * 40)

    def test_complete_vendored_stable_set_installs_without_network(self) -> None:
        self.write_fake_git(clone_succeeds=False)

        completed = self.run_onboard(
            "install-external-skills",
            "--all",
            "--source",
            "stable",
            "--global-skills-dir",
            str(self.skills_dir),
            "--yes",
            "--json",
        )

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        installed = [
            item for item in payload["results"] if item.get("phase") == "commit"
        ]
        catalog = json.loads(
            (ROOT / "sbtd-workflow-onboard" / "catalog.json").read_text(
                encoding="utf-8"
            )
        )
        expected_count = sum(
            entry["kind"] == "external-skill" for entry in catalog["entries"]
        )
        self.assertEqual(len(installed), expected_count)
        self.assertEqual({item["sourceUsed"] for item in installed}, {"stable"})
        self.assertTrue(
            all(
                (self.skills_dir / item["name"] / "SKILL.md").is_file()
                for item in installed
            )
        )
        self.assertFalse(self.git_log.exists())

    def test_explicit_skill_install_preserves_nested_host_configuration(self) -> None:
        config = self.skills_dir / "diagnosing-bugs" / "domain" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_bytes(b'keep = "fixture"\n')
        self.env["CODEX_HOME"] = str(config.parent)
        completed = self.run_onboard(
            "install-external-skills", "--scope", "global", "--global-skills-dir", str(self.skills_dir),
            "--skills", "diagnosing-bugs", "--source", "stable", "--yes", "--json",
        )
        self.assertNotEqual(completed.returncode, 0)
        result = json.loads(completed.stdout)
        self.assertEqual(result["transaction"]["status"], "aborted-before-commit")
        self.assertEqual(config.read_bytes(), b'keep = "fixture"\n')
        self.assertFalse((config.parents[1] / "SKILL.md").exists())

    def test_external_install_protects_both_effective_omp_directories(self) -> None:
        # OMP's MCP resolver expands "~"; its rules resolver uses a literal
        # directory under the current working directory.
        self.skills_dir = self.home / "skills"
        skill = self.write_valid_skill(self.skills_dir / "diagnosing-bugs", "diagnosing-bugs", "old payload")
        work = self.root / "work"
        work.mkdir()
        rules = work / "~" / "skills" / skill.name / "agent"
        mcp = skill / "agent"
        rules.mkdir(parents=True)
        mcp.mkdir()
        originals = {
            rules / "AGENTS.md": b"operator rules\n",
            mcp / "mcp.json": b'{"mcpServers":{}}\n',
            mcp / ".mcp.json": b'{"mcpServers":{"operator":{"command":"fixture-only"}}}\n',
        }
        for path, raw in originals.items():
            path.write_bytes(raw)
        env = {
            key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP", "COMSPEC")
            if key in os.environ
        }
        env.update(
            HOME=str(self.home), USERPROFILE=str(self.home), CODEX_HOME=str(self.home / ".codex"),
            PI_CODING_AGENT_DIR=f"~/skills/{skill.name}/agent", PATH=str(self.bin_dir),
        )
        old_skill = (skill / "SKILL.md").read_bytes()
        for target_root, name, blocked in (
            (self.skills_dir, skill.name, True),
            (rules.parent.parent, skill.name, True),
            (self.skills_dir, "tdd", False),
        ):
            with self.subTest(target_root=target_root, name=name):
                before = {path: path.stat() for path in originals}
                completed = subprocess.run(
                    (sys.executable, "-B", str(ONBOARD), "install-external-skills",
                     "--scope", "global", "--global-skills-dir", str(target_root),
                     "--skills", name, "--source", "stable", "--yes", "--json"),
                    cwd=work, env=env, capture_output=True, text=True, check=False, timeout=30,
                )
                self.assertEqual(completed.returncode, 1 if blocked else 0, completed.stderr or completed.stdout)
                result = json.loads(completed.stdout)
                self.assertEqual(result["transaction"]["status"], "aborted-before-commit" if blocked else "committed")
                if blocked:
                    self.assertIn("overlaps the active host configuration directory", result["results"][0]["error"])
                    self.assertEqual(list(target_root.glob(".sbtd-external-*")), [])
                else:
                    self.assertTrue((target_root / name / "SKILL.md").is_file())
                self.assertEqual((skill / "SKILL.md").read_bytes(), old_skill)
                for path, raw in originals.items():
                    self.assertEqual(path.read_bytes(), raw)
                    self.assertTrue(os.path.samestat(before[path], path.stat()))
                    self.assertEqual(before[path].st_mtime_ns, path.stat().st_mtime_ns)

    def test_explicit_install_keeps_launcher_in_replaced_skill_tree(self) -> None:
        target = self.write_valid_skill(self.skills_dir / "diagnosing-bugs", "diagnosing-bugs")
        launcher = target / "nested/sbtd-workflow-onboard/scripts/sbtd_graft_entry.py"
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"historical entry; never execute\n")
        completed = self.run_onboard(
            "install-external-skills", "--scope", "global", "--global-skills-dir", str(self.skills_dir),
            "--skills", "diagnosing-bugs", "--source", "stable", "--yes", "--json",
        )
        self.assertEqual(completed.returncode, 1, completed.stderr or completed.stdout)
        result = json.loads(completed.stdout)
        self.assertEqual(result["transaction"]["status"], "aborted-before-commit")
        self.assertIn("affected Codex or OMP domain", result["results"][0]["error"])
        self.assertEqual(launcher.read_bytes(), b"historical entry; never execute\n")
        self.assertEqual(list(self.skills_dir.glob(".sbtd-external-*")), [])

    def test_install_preserves_active_config_inside_a_legacy_alias(self) -> None:
        alias = self.skills_dir / "writing-great-skills"
        self.write_valid_skill(alias, alias.name, "legacy payload")
        config = alias / "private-domain" / "config.toml"
        config.parent.mkdir()
        config.write_bytes(b'keep = "fixture"\n')
        self.env["CODEX_HOME"] = str(config.parent)
        completed = self.run_onboard(
            "install-external-skills", "--scope", "global", "--global-skills-dir", str(self.skills_dir),
            "--skills", "writing-for-agents", "--source", "stable", "--yes", "--json",
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(json.loads(completed.stdout)["transaction"]["status"], "aborted-before-commit")
        self.assertEqual(config.read_bytes(), b'keep = "fixture"\n')
        self.assertTrue((alias / "SKILL.md").is_file())
        self.assertFalse((self.skills_dir / "writing-for-agents").exists())

    def test_stable_reset_install_replaces_retired_writing_skill(self) -> None:
        self.write_valid_skill(
            self.skills_dir / "writing-great-skills",
            "writing-great-skills",
            "retired canonical",
        )
        self.write_valid_skill(
            self.skills_dir / "write-a-skill",
            "write-a-skill",
            "older legacy alias",
        )

        completed = self.run_onboard(
            "install-external-skills",
            "--all",
            "--source",
            "stable",
            "--global-skills-dir",
            str(self.skills_dir),
            "--yes",
            "--json",
        )

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertTrue(
            (self.skills_dir / "writing-for-agents" / "SKILL.md").is_file()
        )
        self.assertFalse((self.skills_dir / "writing-great-skills").exists())
        self.assertFalse((self.skills_dir / "write-a-skill").exists())
        self.assertTrue(
            any(
                item.get("name") == "writing-great-skills"
                and item.get("replacement") == "writing-for-agents"
                and item.get("status") == "removed"
                for item in payload["results"]
            )
        )

    def test_legacy_host_overlap_blocks_before_installing_any_replacement(self) -> None:
        for name in ("diagnose", "zoom-out"):
            self.write_valid_skill(self.skills_dir / name, name, "historical content")
        config = self.skills_dir / "zoom-out" / "domain" / "config.toml"
        config.parent.mkdir()
        config.write_bytes(b'keep = "fixture"\n')
        self.env["CODEX_HOME"] = str(config.parent)
        completed = self.run_onboard(
            "migrate-external-skills", "--scope", "global", "--global-skills-dir",
            str(self.skills_dir), "--source", "stable", "--yes", "--json",
        )
        self.assertNotEqual(completed.returncode, 0)
        result = json.loads(completed.stdout)
        self.assertEqual(result["installationResults"], [])
        self.assertEqual(config.read_bytes(), b'keep = "fixture"\n')
        self.assertTrue((self.skills_dir / "diagnose/SKILL.md").is_file())
        self.assertFalse((self.skills_dir / "diagnosing-bugs").exists())

    def test_migrate_external_skills_installs_replacements_for_all_legacy_aliases(
        self,
    ) -> None:
        legacy_names = (
            "diagnose",
            "write-a-skill",
            "writing-great-skills",
            "to-prd",
            "to-issues",
            "zoom-out",
        )
        for name in legacy_names:
            self.write_valid_skill(self.skills_dir / name, name, "legacy")

        completed = self.run_onboard(
            "migrate-external-skills",
            "--source",
            "stable",
            "--global-skills-dir",
            str(self.skills_dir),
            "--yes",
            "--json",
        )

        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "migrated")
        self.assertEqual(
            {
                item["name"]
                for item in payload["results"]
                if item.get("status") == "removed"
            },
            set(legacy_names),
        )
        for name in legacy_names:
            self.assertFalse((self.skills_dir / name).exists(), name)
        for name in (
            "diagnosing-bugs",
            "writing-for-agents",
            "to-spec",
            "to-tickets",
        ):
            self.assertTrue((self.skills_dir / name / "SKILL.md").is_file(), name)

    def test_removed_zoom_out_recommendation_uses_current_route(self) -> None:
        completed = self.install("zoom-out", "stable")

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("Removed external skill", completed.stderr)
        self.assertIn("codebase-design", completed.stderr)
        self.assertNotIn("GitNexus", completed.stderr)

    def test_migrate_external_skills_aborts_before_installing_on_identity_conflict(
        self,
    ) -> None:
        self.write_valid_skill(self.skills_dir / "diagnose", "diagnose", "legacy")
        self.write_valid_skill(
            self.skills_dir / "to-prd",
            "user-owned-to-prd",
            "must not be replaced",
        )

        completed = self.run_onboard(
            "migrate-external-skills",
            "--source",
            "stable",
            "--global-skills-dir",
            str(self.skills_dir),
            "--yes",
            "--json",
        )

        self.assertNotEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "failed")
        self.assertTrue((self.skills_dir / "diagnose").exists())
        self.assertTrue((self.skills_dir / "to-prd").exists())
        self.assertFalse((self.skills_dir / "diagnosing-bugs").exists())
        self.assertTrue(
            any(
                item.get("name") == "to-prd"
                and item.get("status") == "failed"
                and item.get("phase") == "preflight-legacy-identity"
                for item in payload["results"]
            )
        )

    def test_migrate_external_skills_requires_confirmation_before_writes(
        self,
    ) -> None:
        self.write_valid_skill(self.skills_dir / "to-prd", "to-prd", "legacy")

        completed = self.run_onboard(
            "migrate-external-skills",
            "--source",
            "stable",
            "--global-skills-dir",
            str(self.skills_dir),
            "--json",
        )

        self.assertEqual(completed.returncode, 2, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "needs-confirmation")
        self.assertTrue((self.skills_dir / "to-prd").exists())
        self.assertFalse((self.skills_dir / "to-spec").exists())

    def test_stable_install_preserves_identity_conflicting_legacy_skill(self) -> None:
        self.write_valid_skill(
            self.skills_dir / "writing-great-skills",
            "user-owned-writing-skill",
            "must not be deleted",
        )

        completed = self.run_onboard(
            "install-external-skills",
            "--all",
            "--source",
            "stable",
            "--global-skills-dir",
            str(self.skills_dir),
            "--yes",
            "--json",
        )

        self.assertNotEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        self.assertFalse((self.skills_dir / "writing-for-agents").exists())
        self.assertTrue((self.skills_dir / "writing-great-skills").exists())
        self.assertTrue(
            any(
                item.get("name") == "writing-great-skills"
                and item.get("status") == "failed"
                and item.get("phase") == "preflight-legacy-identity"
                for item in payload["results"]
            )
        )
        self.assertEqual(list(self.skills_dir.glob(".sbtd-external-staging-*")), [])

    def test_reset_migration_removes_retired_writing_skill_when_replacement_exists(
        self,
    ) -> None:
        onboard = self.load_onboard_module()
        self.write_valid_skill(
            self.skills_dir / "writing-for-agents",
            "writing-for-agents",
            "replacement",
        )
        self.write_valid_skill(
            self.skills_dir / "writing-great-skills",
            "writing-great-skills",
            "retired canonical",
        )
        self.write_valid_skill(
            self.skills_dir / "write-a-skill",
            "write-a-skill",
            "older legacy alias",
        )

        plan = onboard.build_external_migration_plan(
            argparse.Namespace(global_skills_dir=str(self.skills_dir))
        )
        results = onboard.run_external_migration(plan)

        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["requiredCanonical"], ["writing-for-agents"])
        self.assertFalse((self.skills_dir / "writing-great-skills").exists())
        self.assertFalse((self.skills_dir / "write-a-skill").exists())
        self.assertEqual(
            {
                item["name"]
                for item in results
                if item.get("status") == "removed"
            },
            {"writing-great-skills", "write-a-skill"},
        )

    def test_reset_migration_preserves_identity_conflicting_legacy_skill(
        self,
    ) -> None:
        onboard = self.load_onboard_module()
        self.write_valid_skill(
            self.skills_dir / "writing-for-agents",
            "writing-for-agents",
            "replacement",
        )
        self.write_valid_skill(
            self.skills_dir / "writing-great-skills",
            "user-owned-writing-skill",
            "must not be deleted",
        )

        plan = onboard.build_external_migration_plan(
            argparse.Namespace(global_skills_dir=str(self.skills_dir))
        )
        results = onboard.run_external_migration(plan)

        self.assertTrue((self.skills_dir / "writing-great-skills").exists())
        self.assertTrue(
            any(
                item.get("name") == "writing-great-skills"
                and item.get("status") == "failed"
                and item.get("phase") == "preflight-legacy-identity"
                for item in results
            )
        )

    def test_reset_migration_rejects_dangling_legacy_symlink(self) -> None:
        onboard = self.load_onboard_module()
        self.write_valid_skill(
            self.skills_dir / "writing-for-agents",
            "writing-for-agents",
            "replacement",
        )
        legacy = self.skills_dir / "writing-great-skills"
        legacy.symlink_to(self.root / "missing-user-owned-skill")

        plan = onboard.build_external_migration_plan(
            argparse.Namespace(global_skills_dir=str(self.skills_dir))
        )
        results = onboard.run_external_migration(plan)

        self.assertEqual(plan["status"], "planned")
        self.assertTrue(legacy.is_symlink())
        self.assertTrue(
            any(
                item.get("name") == "writing-great-skills"
                and item.get("status") == "failed"
                and item.get("phase") == "preflight-legacy-identity"
                for item in results
            )
        )

    def test_commit_reports_cleanup_residue_without_undoing_new_install(self):
        onboard = self.load_onboard_module()
        migration_files = importlib.import_module("sbtd_migration_files")
        real_discard = migration_files.discard_withdrawn_directory
        for phase in ("staging", "rollback"):
            with self.subTest(phase=phase):
                slots = self.root / phase
                self.write_valid_skill(slots / "tdd", "tdd", "previous")

                def leave(path, expected, *, scope, prefix=".sbtd-external-" + phase + "-"):
                    if path.name.startswith(prefix) or path.parent.name.startswith(prefix):
                        raise PermissionError("test refused cleanup")
                    return real_discard(path, expected, scope=scope)

                with mock.patch.object(
                    migration_files, "discard_withdrawn_directory", side_effect=leave
                ):
                    results, tx = onboard.execute_external_skill_install(
                        argparse.Namespace(source="stable"), ["tdd"], slots
                    )
                self.assertEqual(tx["status"], "committed-cleanup-incomplete")
                self.assertFalse(tx["rolledBack"])
                retained = {Path(path) for path in tx["retainedPaths"]}
                holder, = slots.glob(".sbtd-external-" + phase + "-*")
                expected = {holder, holder / "tdd"} if phase == "rollback" else {holder}
                self.assertEqual(retained, expected)
                self.assertTrue(all(path.is_dir() for path in retained))
                if phase == "rollback":
                    self.assertIn(
                        "previous",
                        (holder / "tdd/SKILL.md").read_text(encoding="utf-8"),
                    )
                self.assertTrue(any(row["status"] == "failed" and row["phase"] == "cleanup" for row in results))
                self.assertTrue((slots / "tdd/SBTD-NOTICES/mattpocock-skills-LICENSE").is_file())

    @unittest.skipUnless(os.name == "posix", "POSIX read-only source directory")
    def test_owned_readonly_source_workspace_does_not_fail_committed_install(self):
        onboard = self.load_onboard_module()
        resolve = onboard.resolve_external_install_sources
        workspaces = []

        def resolve_with_readonly_files(selected, source, workspace):
            resolved = resolve(selected, source, workspace)
            directory = workspace / "readonly"
            directory.mkdir()
            (directory / "metadata").write_bytes(b"source material")
            directory.chmod(0o555)
            workspaces.append(workspace)
            return resolved

        with mock.patch.object(onboard, "resolve_external_install_sources", side_effect=resolve_with_readonly_files):
            results, tx = onboard.execute_external_skill_install(
                argparse.Namespace(source="stable"), ["tdd"], self.skills_dir
            )
        workspace, = workspaces
        if workspace.exists():
            self.addCleanup(shutil.rmtree, workspace)
            self.addCleanup((workspace / "readonly").chmod, 0o700)
        self.assertEqual(tx["status"], "committed")
        self.assertFalse(workspace.exists())
        self.assertFalse(tx.get("retainedPaths"))
        self.assertTrue(any(item["name"] == "tdd" and item["status"] == "installed" for item in results))
        self.assertTrue((self.skills_dir / "tdd/SBTD-NOTICES/mattpocock-skills-LICENSE").is_file())

    def test_source_workspace_cleanup_keeps_completed_install_receipt(self):
        onboard = self.load_onboard_module()
        remove = shutil.rmtree
        paths = []

        def fail_workspace(path, *args, **kwargs):
            if Path(path).name.startswith("sbtd-onboard-external-sources-"):
                paths.append(str(path))
                raise PermissionError("source workspace busy")
            return remove(path, *args, **kwargs)

        with mock.patch.object(shutil, "rmtree", side_effect=fail_workspace):
            results, tx = onboard.execute_external_skill_install(
                argparse.Namespace(source="stable"), ["tdd"], self.skills_dir
            )
        self.addCleanup(remove, paths[0])
        self.assertTrue((self.skills_dir / "tdd/SBTD-NOTICES/mattpocock-skills-LICENSE").is_file())
        self.assertEqual(tx["status"], "committed-cleanup-incomplete")
        self.assertFalse(tx["rolledBack"])
        self.assertEqual(tx["retainedPaths"], paths)
        self.assertTrue(any(item["name"] == "tdd" and item["status"] == "installed" for item in results))
        self.assertTrue(any(item["phase"] == "cleanup" and item["target"] == paths[0] for item in results))

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions")
    def test_prepare_failure_after_readonly_candidate_preserves_failure_and_stage(self):
        onboard = self.load_onboard_module()
        migration_files = importlib.import_module("sbtd_migration_files")
        real_discard = migration_files.discard_withdrawn_directory
        real_copy_notices = onboard.copy_notices
        selected = ["tdd", "shadcn"]
        for cleanup_fails in (False, True):
            with self.subTest(cleanup_fails=cleanup_fails):
                slots = self.root / f"prepare-{cleanup_fails}"
                old_target = self.write_valid_skill(slots / "tdd", "tdd", "previous target")
                old_bytes = (old_target / "SKILL.md").read_bytes()
                stages = []

                def fail_later_item(destination, overlay, stages=stages):
                    real_copy_notices(destination, overlay)
                    if destination.name == selected[0]:
                        destination.chmod(0o555)
                        stages.append(destination.parent)
                        return
                    raise OSError("primary notice failure")

                def refuse_stage(path, expected, *, scope, cleanup_fails=cleanup_fails):
                    if cleanup_fails and Path(path).name.startswith(".sbtd-external-staging-"):
                        raise PermissionError("cannot clear test stage")
                    return real_discard(path, expected, scope=scope)

                with (
                    mock.patch.object(onboard, "copy_notices", side_effect=fail_later_item),
                    mock.patch.object(
                        migration_files,
                        "discard_withdrawn_directory",
                        side_effect=refuse_stage,
                    ),
                ):
                    results, tx = onboard.execute_external_skill_install(
                        argparse.Namespace(source="stable"), selected, slots
                    )

                self.assertEqual((old_target / "SKILL.md").read_bytes(), old_bytes)
                primary_results = [row for row in results if row["phase"] == "prepare"]
                self.assertEqual(len(primary_results), len(selected))
                self.assertTrue(
                    all(
                        row["status"] == "failed"
                        and "primary notice failure" in row["error"]
                        for row in primary_results
                    )
                )
                self.assertEqual(len(stages), 1)
                stage = stages[0]
                expected_bytes = (
                    ONBOARD.parents[1] / "assets/external-skills/stable/skills/tdd/SKILL.md"
                ).read_bytes()
                if cleanup_fails:
                    self.addCleanup((stage / "tdd").chmod, 0o700)
                    self.assertEqual(
                        tx["status"], "aborted-before-commit-cleanup-incomplete", tx
                    )
                    self.assertEqual(tx["retainedPaths"], [str(stage)])
                    self.assertTrue(
                        any(
                            row["phase"] == "cleanup"
                            and row["status"] == "failed"
                            and row["target"] == str(stage)
                            for row in results
                        )
                    )
                    self.assertEqual(stat.S_IMODE((stage / "tdd").stat().st_mode), 0o555)
                    self.assertEqual((stage / "tdd/SKILL.md").read_bytes(), expected_bytes)
                    self.assertTrue((stage / "tdd/SBTD-NOTICES/mattpocock-skills-LICENSE").is_file())
                else:
                    self.assertEqual(tx["status"], "aborted-before-commit", tx)
                    self.assertFalse(tx.get("retainedPaths"))
                    self.assertFalse(stage.exists())
                    self.assertEqual(list(slots.glob(".sbtd-external-*")), [])

    def test_failure_before_first_withdrawal_does_not_claim_rollback(self) -> None:
        from onboard_contracts import ContractError
        import sbtd_migration_files as files

        onboard = self.load_onboard_module()
        resolved = {"tdd": {"repo": "fixture", "sourceUsed": "stable", "sourceRevision": "1" * 40}}
        target = self.write_valid_skill(self.skills_dir / "tdd", "tdd", "previous")
        original = (target / "SKILL.md").read_bytes()
        identity = target.stat()
        for owner, method, error in (
            (onboard, "check_skill_replacement_targets", OSError("preflight unavailable")),
            (files, "snapshot", ContractError("state-conflict", "snapshot unavailable")),
            (files, "rename_directory_exclusive", OSError("withdrawal refused")),
        ):
            with self.subTest(method=method):
                stage = self.root / f"stage-{method}"
                self.write_valid_skill(stage / "tdd", "tdd", "new")
                original_method = getattr(owner, method)

                def fail_target(first, *args, **kwargs):
                    if first == target or first == [target]:
                        raise error
                    return original_method(first, *args, **kwargs)

                with mock.patch.object(owner, method, side_effect=fail_target):
                    rows, tx = onboard.commit_external_skill_transaction(["tdd"], resolved, self.skills_dir, stage)
                self.assertEqual((tx["status"], tx["rolledBack"]), ("aborted-before-commit", False), tx)
                self.assertIn(str(error), rows[0]["error"])
                self.assertTrue(os.path.samestat(identity, target.stat()))
                self.assertEqual((target / "SKILL.md").read_bytes(), original)

    def test_first_publication_collision_preserves_occupant_and_reports_private_residue(self) -> None:
        import sbtd_migration_files as files

        onboard = self.load_onboard_module()
        resolved = {"tdd": {"repo": "fixture", "sourceUsed": "stable", "sourceRevision": "1" * 40}}
        move = files.rename_directory_exclusive
        for readonly in ((False, True) if os.name == "posix" else (False,)):
            with self.subTest(readonly=readonly):
                skills = self.root / f"skills-{readonly}"
                skills.mkdir()
                target = skills / "tdd"
                stage = self.root / f"stage-{readonly}"
                candidate = self.write_valid_skill(stage / "tdd", "tdd", "new")
                staged = (candidate / "SKILL.md").read_bytes()
                if readonly:
                    candidate.chmod(0o555)

                def occupy(source, destination):
                    if destination == target:
                        destination.mkdir()
                        (destination / "marker").write_bytes(b"operator")
                    move(source, destination)

                with mock.patch.object(files, "rename_directory_exclusive", side_effect=occupy):
                    _, tx = onboard.commit_external_skill_transaction(["tdd"], resolved, skills, stage)
                self.assertFalse(tx["rolledBack"], tx)
                self.assertEqual((target / "marker").read_bytes(), b"operator")
                self.assertEqual(tx["rollbackErrors"], [])
                self.assertIsNone(tx["rollbackPath"])
                if readonly:
                    self.assertEqual(tx["status"], "aborted-before-commit-cleanup-incomplete")
                    held, = map(Path, tx["retainedPaths"])
                    self.addCleanup(held.chmod, 0o700)
                    self.assertEqual((held / "SKILL.md").read_bytes(), staged)
                    self.assertEqual(stat.S_IMODE(held.stat().st_mode), 0o555)
                else:
                    self.assertEqual(tx["status"], "aborted-before-commit")
                    self.assertFalse(tx.get("retainedPaths"))

    def test_rollback_failure_retains_the_only_backup_copy(self) -> None:
        onboard = self.load_onboard_module()
        self.write_valid_skill(
            self.skills_dir / "diagnosing-bugs", "diagnosing-bugs", "old"
        )
        staging = self.root / "staging"
        self.write_valid_skill(staging / "diagnosing-bugs", "diagnosing-bugs", "new")
        resolved = {
            "diagnosing-bugs": {
                "repo": "fixture",
                "sourceUsed": "upstream",
                "sourceRevision": "1" * 40,
                "stableSet": None,
                "fallbackReason": None,
            }
        }
        migration_files = importlib.import_module("sbtd_migration_files")
        real_move = migration_files.rename_directory_exclusive
        move_count = 0

        def failing_move(source, destination):
            nonlocal move_count
            move_count += 1
            if move_count in {2, 3}:
                raise OSError("simulated commit/restore failure")
            return real_move(source, destination)

        with mock.patch.object(migration_files, "rename_directory_exclusive", side_effect=failing_move):
            _, transaction = onboard.commit_external_skill_transaction(
                ["diagnosing-bugs"], resolved, self.skills_dir, staging
            )

        self.assertEqual(transaction["status"], "rollback-failed")
        self.assertFalse(transaction["rolledBack"])
        rollback_path = Path(transaction["rollbackPath"])
        self.assertTrue((rollback_path / "diagnosing-bugs" / "SKILL.md").is_file())
        self.assertIn(
            "old", (rollback_path / "diagnosing-bugs" / "SKILL.md").read_text()
        )

    def test_init_and_reset_json_preserve_failed_rollback_recovery(self) -> None:
        for mode in ("init", "reset"):
            with self.subTest(mode=mode):
                onboard = self.load_onboard_module()
                skills_dir = self.root / mode / "skills"
                original = skills_dir / "diagnosing-bugs" / "SKILL.md"
                original.parent.mkdir(parents=True)
                original.write_text("previous payload", encoding="utf-8")
                (self.home / ".codex").mkdir(exist_ok=True)
                args = onboard.build_parser().parse_args(
                    [
                        mode,
                        "--global-skills-dir",
                        str(skills_dir),
                        "--global-agents-path",
                        str(self.home / "global.md"),
                        "--yes",
                        "--json",
                    ]
                )
                migration_files = importlib.import_module("sbtd_migration_files")
                real_move = migration_files.rename_directory_exclusive
                skills_root = skills_dir.resolve()

                def reject_install_and_restore(
                    source,
                    destination,
                    *args,
                    target_root=skills_root,
                    move=real_move,
                    **kwargs,
                ):
                    destination = Path(destination)
                    if (
                        destination.name == "diagnosing-bugs"
                        and destination.parent == target_root
                    ):
                        raise OSError("simulated install and restore failure")
                    return move(source, destination, *args, **kwargs)

                stdout = io.StringIO()
                stderr = io.StringIO()
                with (
                    mock.patch.dict(
                        os.environ,
                        {"HOME": str(self.home), "PATH": str(self.bin_dir)},
                        clear=True,
                    ),
                    mock.patch.object(
                        migration_files, "rename_directory_exclusive", side_effect=reject_install_and_restore
                    ),
                    contextlib.redirect_stdout(stdout),
                    contextlib.redirect_stderr(stderr),
                ):
                    code = onboard.run(mode, args)

                self.assertEqual(code, 4, stderr.getvalue())
                payload = json.loads(stdout.getvalue())
                transaction = payload["requiredExternalInstall"]["transaction"]
                self.assertEqual(transaction["status"], "rollback-failed")
                self.assertFalse(transaction["rolledBack"])
                recovery = (
                    Path(transaction["rollbackPath"]) / "diagnosing-bugs" / "SKILL.md"
                )
                self.assertEqual(
                    recovery.read_text(encoding="utf-8"), "previous payload"
                )

    def test_init_rechecks_live_registrations_after_required_skills_stage(self) -> None:
        onboard = self.load_onboard_module()
        codex_home = self.home / ".codex"
        codex_home.mkdir()
        config = codex_home / "config.toml"
        launcher = self.skills_dir / "sbtd-workflow-onboard/scripts/sbtd_graft_entry.py"
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"historical launcher; never execute\n")
        registration = (
            f"[mcp_servers.saved-during-staging]\ncommand = {json.dumps(sys.executable)}\n"
            f"args = [{json.dumps(str(launcher))}]\n"
        ).encode()
        stage = onboard.stage_external_skills

        def add_registration(*args):
            staged = stage(*args)
            config.write_bytes(registration)
            return staged

        parser = onboard.build_parser()
        flags = ["--platform", "codex", "--retirement-domain", "omp",
                 "--global-skills-dir", str(self.skills_dir), "--json"]
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {
                "HOME": str(self.home), "USERPROFILE": str(self.home), "CODEX_HOME": str(codex_home),
                "PI_CONFIG_DIR": ".omp", "OMP_PROFILE": "", "PI_PROFILE": "", "PI_CODING_AGENT_DIR": "",
                "PATH": str(self.bin_dir),
            }, clear=True),
            mock.patch.object(onboard, "stage_external_skills", side_effect=add_registration),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = onboard.run("plan", parser.parse_args(["plan", "--action", "init", *flags]))
            self.assertEqual(code, 0, out.getvalue())
            confirmation = json.loads(out.getvalue())["graftRetirement"]["confirmationId"]
            self.assertIsNotNone(confirmation)
            out.seek(0)
            out.truncate(0)
            args = parser.parse_args(["init", "--yes", "--confirm-retirement", confirmation, *flags])
            code = onboard.run(args.mode, args)
        self.assertEqual(code, 3, out.getvalue())
        result = json.loads(out.getvalue())
        row = next(row for row in result["operationResults"] if row["label"] == "global skill sbtd-workflow-onboard")
        self.assertEqual(row["status"], "failed")
        self.assertIn("Bind each affected domain", row["reason"])
        self.assertNotIn("retirementResult", result)
        self.assertEqual(config.read_bytes(), registration)
        self.assertEqual(launcher.read_bytes(), b"historical launcher; never execute\n")

    def test_reset_rechecks_skills_and_registrations_after_external_staging(self) -> None:
        import sbtd_global_agents
        import sbtd_migration_files
        from onboard_contracts import canonical_json_bytes, operation_id, resource_id
        from sbtd_migration_files import require_private_directory, snapshot

        onboard = self.load_onboard_module()
        cases = (
            ("writing-for-agents", "sbtd-workflow-onboard", True),
            ("diagnose", "sbtd-workflow-onboard", True),
            ("registration", "sbtd-workflow-onboard", True),
            ("registration", "diagnosing-bugs", False),
            ("launcher", "sbtd-workflow-onboard", True),
            ("fence", "sbtd-workflow-onboard", True),
            ("fence-created", "sbtd-workflow-onboard", True),
            ("fence-after-global-backup", "sbtd-workflow-onboard", True),
            ("fence-after-global-backup-occupied", "sbtd-workflow-onboard", True),
            ("fence-after-global-backup-replaced", "sbtd-workflow-onboard", True),
            ("fence-after-backup", "sbtd-workflow-onboard", True),
        )
        for changed, target_name, confirmed in cases:
            with self.subTest(changed=changed, target=target_name, confirmed=confirmed):
                root = self.root / f"{target_name}-{changed}"
                skills = root / "skills"
                target = skills / target_name
                entry = "scripts/sbtd_graft_entry.py" if confirmed else "scripts/old/sbtd_graft_entry.py"
                launcher = target / entry
                launcher.parent.mkdir(parents=True)
                launcher.write_bytes(b"old launcher; never execute\n")
                user_data = target / "user-note.txt"
                user_data.write_bytes(b"keep user data\n")
                for name in ("diagnosing-bugs", "writing-for-agents") if confirmed else (target_name,):
                    self.write_valid_skill(skills / name, name, "before")
                domain = root / "codex"
                domain.mkdir()
                config = domain / "config.toml"
                flags = ["--platform", "codex", "--retirement-domain", "omp",
                         "--global-skills-dir", str(skills), "--json"]
                project = root / "project"
                agents = project / "AGENTS.md"
                ordinary_rules = b"original project rules\n"
                fenced_rules = ordinary_rules + b"\n<!-- graft:start -->\nGraft rules\n<!-- graft:end -->\n"
                global_agents = domain / "AGENTS.md"
                global_original = b"original global rules\n"
                concurrent = b"concurrent global rules\n"
                original_identity = None
                if changed.startswith("fence"):
                    global_agents.write_bytes(global_original)
                    original_identity = global_agents.stat()
                    project.mkdir()
                    if changed != "fence-created":
                        agents.write_bytes(ordinary_rules)
                    flags += ["--projects-root", str(project)]
                if confirmed:
                    from tests.test_sbtd_retirement import released_codex_mcp_bytes

                    config.write_bytes(released_codex_mcp_bytes(b"", {"sbtd-graft": {
                        "command": sys.executable, "args": [
                            "-E", "-s", str(launcher), "mcp", "--node", str(root / "node"),
                            "--entry", str(root / "cli.js"),
                        ],
                    }}))
                    original_config = config.read_bytes()
                    vault = require_private_directory(root / "vault", create=True)
                    history = vault / "historical-result.json"
                    resource = resource_id("toml", str(config))
                    history.write_bytes(canonical_json_bytes({"graftWiring": {"operationResults": [{
                        "phase": "deploy", "resource_id": resource,
                        "operation_ids": [operation_id("deploy", resource, "graft-mcp")],
                        "dependent_projects": [], "status": "succeeded", "error": None,
                        "before": {"type": "absent", "checksum": None}, "backup_ref": None,
                        "after": snapshot(config),
                    }]}}))
                    descriptor = vault / "descriptor.json"
                    binding = {"schema": "sbtd-retirement-evidence/1",
                               "items": [{"kind": "operation-results", "path": str(history)}]}
                    descriptor.write_bytes(canonical_json_bytes({
                        "schema_version": 1, "payload": binding,
                        "descriptor_id": hashlib.sha256(canonical_json_bytes(binding)).hexdigest(),
                    }))
                    flags += ["--retirement-backup-root", str(vault), "--retirement-evidence", str(descriptor)]
                new_registration = (
                    f"[mcp_servers.saved-during-staging]\ncommand = {json.dumps(sys.executable)}\n"
                    f"args = [{json.dumps(str(launcher))}]\n"
                ).encode()
                stage = onboard.stage_external_skills
                rename_entry = sbtd_migration_files.rename_entry_exclusive
                real_publish = sbtd_global_agents._publish

                def change_after_backup(
                    source, destination, *, changed=changed, agents=agents, fenced_rules=fenced_rules,
                ):
                    rename_entry(source, destination)
                    if changed == "fence-after-backup" and source == agents:
                        agents.write_bytes(fenced_rules)

                def publish_with_race(
                    path, raw, before, stamp, parents, access, *, guard,
                    global_agents=global_agents, changed=changed, agents=agents,
                    fenced_rules=fenced_rules, concurrent=concurrent, domain=domain,
                    global_original=global_original, real_publish=real_publish,
                ):
                    if path == global_agents and changed.startswith("fence-after-global-backup"):
                        agents.write_bytes(fenced_rules)
                        if changed.endswith("-occupied"):
                            global_agents.write_bytes(concurrent)
                        elif changed.endswith("-replaced"):
                            # A foreign inode with the original bytes is not the backed-up original.
                            global_agents.rename(domain / "fixture-original.md")
                            global_agents.write_bytes(global_original)
                    return real_publish(path, raw, before, stamp, parents, access, guard=guard)

                def change_during_staging(*args):
                    staged = stage(*args)
                    if changed == "registration":
                        self.assertFalse(config.exists())
                        config.write_bytes(new_registration)
                    elif changed in {"fence", "fence-created"}:
                        agents.write_bytes(fenced_rules)
                    elif changed == "launcher":
                        replacement = launcher.with_suffix(".replacement")
                        replacement.write_bytes(launcher.read_bytes())
                        os.replace(replacement, launcher)
                    elif not changed.startswith("fence-after"):
                        self.write_valid_skill(skills / changed, changed, "concurrent change")
                    return staged

                parser = onboard.build_parser()
                environment = {
                    key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP")
                    if key in os.environ
                }
                environment.update(
                    HOME=str(self.home), USERPROFILE=str(self.home), CODEX_HOME=str(domain),
                    PATH=str(self.bin_dir), DO_NOT_TRACK="1",
                )
                with mock.patch.dict(os.environ, environment, clear=True):
                    stdout = io.StringIO()
                    with contextlib.redirect_stdout(stdout):
                        code = onboard.run("plan", parser.parse_args(["plan", "--action", "reset", *flags]))
                    self.assertEqual(code, 0, stdout.getvalue())
                    confirmation = json.loads(stdout.getvalue())["graftRetirement"]["confirmationId"]
                    self.assertIsNotNone(confirmation)
                    flags += ["--confirm-retirement", confirmation]
                    before = (skills / "diagnosing-bugs/SKILL.md").read_bytes()
                    stdout = io.StringIO()
                    with (
                        mock.patch.object(onboard, "stage_external_skills", side_effect=change_during_staging),
                        mock.patch.object(
                            sbtd_migration_files, "rename_directory_exclusive",
                            wraps=sbtd_migration_files.rename_directory_exclusive,
                        ) as move,
                        mock.patch.object(sbtd_migration_files, "rename_entry_exclusive", side_effect=change_after_backup),
                        mock.patch.object(sbtd_global_agents, "_publish", side_effect=publish_with_race),
                        contextlib.redirect_stdout(stdout),
                        contextlib.redirect_stderr(io.StringIO()),
                    ):
                        code = onboard.run("reset", parser.parse_args(["reset", "--yes", *flags]))

                payload = json.loads(stdout.getvalue())
                transaction = payload["requiredExternalInstall"]["transaction"]
                if changed.startswith("fence"):
                    self.assertEqual(code, 3, payload)
                    self.assertEqual(transaction["status"], "committed")
                    self.assertEqual(agents.read_bytes(), fenced_rules)
                    if changed.endswith("-occupied"):
                        self.assertEqual(global_agents.read_bytes(), concurrent)
                        self.assertNotEqual(global_agents.read_bytes(), onboard.GLOBAL_AGENTS_TEMPLATE.read_bytes())
                        self.assertEqual(list(domain.glob("AGENTS.md.*")), [])
                        (held_row,) = payload["backups"]
                        held = Path(held_row["backup"])
                        self.assertEqual(held_row["target"], str(global_agents))
                        self.assertTrue(held.is_relative_to(self.home / ".sbtd-global-agents"))
                        self.assertEqual(held.read_bytes(), global_original)
                        self.assertFalse(os.path.samestat(held.stat(), original_identity))
                    elif changed.endswith("-replaced"):
                        self.assertEqual(global_agents.read_bytes(), global_original)
                        self.assertFalse(os.path.samestat(global_agents.stat(), original_identity))
                        self.assertNotEqual(global_agents.read_bytes(), onboard.GLOBAL_AGENTS_TEMPLATE.read_bytes())
                        recovered = domain / "fixture-original.md"
                        self.assertTrue(os.path.samestat(recovered.stat(), original_identity))
                        self.assertEqual(list(domain.glob("AGENTS.md.*")), [])
                        (held_row,) = payload["backups"]
                        held = Path(held_row["backup"])
                        self.assertEqual(held.read_bytes(), global_original)
                        self.assertTrue(held.is_relative_to(self.home / ".sbtd-global-agents"))
                    elif changed == "fence-after-global-backup":
                        self.assertEqual(global_agents.read_bytes(), onboard.GLOBAL_AGENTS_TEMPLATE.read_bytes())
                        self.assertEqual(list(domain.glob("AGENTS.md.*")), [])
                        (held_row,) = payload["backups"]
                        held = Path(held_row["backup"])
                        self.assertEqual(held.read_bytes(), global_original)
                        self.assertTrue(held.is_relative_to(self.home / ".sbtd-global-agents"))
                    elif changed == "fence-after-backup":
                        self.assertEqual(global_agents.read_bytes(), onboard.GLOBAL_AGENTS_TEMPLATE.read_bytes())
                        self.assertEqual(list(domain.glob("AGENTS.md.*")), [])
                        vault_backups = [
                            Path(row["backup"]) for row in payload["backups"]
                            if Path(row["backup"]).is_relative_to(self.home / ".sbtd-global-agents")
                        ]
                        self.assertEqual([path.read_bytes() for path in vault_backups], [global_original])
                    else:
                        self.assertEqual(global_agents.read_bytes(), global_original)
                        self.assertTrue(os.path.samestat(global_agents.stat(), original_identity))
                        self.assertEqual(list(domain.glob("AGENTS.md.*")), [])
                        self.assertEqual(payload["backups"], [])
                    backups = list(project.glob("AGENTS.md.*"))
                    if changed != "fence-after-backup":
                        self.assertEqual(backups, [])
                    else:
                        (backup,) = backups
                        self.assertEqual(backup.read_bytes(), ordinary_rules)
                        denied = [row for row in payload["operationResults"] if row["target"] == str(agents)]
                        self.assertEqual([row["status"] for row in denied], ["failed"])
                elif changed == "registration" and confirmed:
                    # External staging completed, but the bundled launcher was not withdrawn.
                    self.assertEqual(code, 3, payload)
                    self.assertEqual(transaction["status"], "committed")
                    denied = [row for row in payload["operationResults"] if row["target"] == str(target)]
                    self.assertEqual([row["status"] for row in denied], ["failed"])
                else:
                    self.assertEqual(code, 4, payload)
                    self.assertEqual(transaction["status"], "aborted-before-commit")
                    move.assert_not_called()
                    self.assertEqual((skills / "diagnosing-bugs/SKILL.md").read_bytes(), before)
                if changed != "fence-after-backup":
                    self.assertEqual(launcher.read_bytes(), b"old launcher; never execute\n")
                    self.assertEqual(user_data.read_bytes(), b"keep user data\n")
                if changed == "registration":
                    self.assertEqual(config.read_bytes(), new_registration)
                elif changed == "launcher":
                    self.assertFalse(config.exists())
                elif not changed.startswith("fence"):
                    self.assertIn(b"concurrent change", (skills / changed / "SKILL.md").read_bytes())
                    self.assertFalse(config.exists())
                if confirmed:
                    retirement = payload["retirementResult"]
                    self.assertEqual(retirement["status"], "cleaned")
                    if changed.startswith("fence"):
                        self.assertFalse(config.exists())
                    self.assertTrue(Path(retirement["receipt_path"]).is_file())
                    self.assertTrue(any(
                        path.read_bytes() == original_config for path in vault.rglob("*") if path.is_file()
                    ))
                else:
                    self.assertNotIn("retirementResult", payload)

    def test_stable_manifest_v2_rejects_inconsistent_unmodified_pin(self) -> None:
        onboard = self.load_onboard_module()
        stable_root = self.root / "stable"
        shutil.copytree(onboard.EXTERNAL_STABLE_ROOT, stable_root)
        manifest_path = stable_root / "MANIFEST.json"
        manifest = json.loads(manifest_path.read_bytes())
        pin = manifest["skills"]["tdd"]
        overlay_path = stable_root / "OVERLAYS.json"
        overlays = json.loads(overlay_path.read_bytes())
        del overlays[pin["overlayId"]]
        overlay_path.write_text(json.dumps(overlays), encoding="utf-8")
        pin["overlayId"] = None
        pin["upstreamTreeSha256"] = pin["treeSha256"]

        with (
            mock.patch.object(onboard, "EXTERNAL_STABLE_ROOT", stable_root),
            mock.patch.object(onboard, "EXTERNAL_STABLE_MANIFEST", manifest_path),
        ):
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            onboard.load_external_stable_manifest()
            manifest["skills"]["tdd"]["upstreamTreeSha256"] = "0" * 64
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "tdd.*unmodified"):
                onboard.load_external_stable_manifest()

    def test_overlay_replay_changes_pristine_trees_once_and_refuses_late_drift(self) -> None:
        from apply_external_overlays import run

        onboard = self.load_onboard_module()
        stable = self.root / "overlay-stage"
        license_path = stable / "licenses/LICENSE"
        license_path.parent.mkdir(parents=True)
        license_path.write_text("fixture license", encoding="utf-8")
        repository = {
            "url": "https://example.invalid/workflow/skills.git",
            "revision": "a" * 40,
            "license": "MIT",
            "licenseFiles": [{"source": "LICENSE", "stablePath": "licenses/LICENSE"}],
            "upstreamBaseTag": "v1.0.0",
            "syncedAt": "2026-12-11",
        }
        manifest = {
            "schemaVersion": 2, "stableSet": "fixture", "promotedAt": "2026-12-11",
            "repositories": {"fixture": repository}, "skills": {},
        }
        overlays = {}
        for name in ("alpha", "omega"):
            source = stable / "skills" / name
            skill = self.write_valid_skill(source, name, "Upstream instruction.") / "SKILL.md"
            original = skill.read_bytes()
            expected = original.replace(b"Upstream instruction.", b"Local instruction.")
            self.assertNotEqual(original, expected)
            upstream_hash = onboard.external_tree_sha256(source)
            skill.write_bytes(expected)
            manifest["skills"][name] = {
                "repository": "fixture", "sourceSubpath": f"skills/{name}",
                "stablePath": f"skills/{name}", "upstreamTreeSha256": upstream_hash,
                "overlayId": f"{name}.v1", "treeSha256": onboard.external_tree_sha256(source),
            }
            skill.write_bytes(original)
            overlays[f"{name}.v1"] = {
                "skill": name,
                "files": {"SKILL.md": [{"before": "Upstream instruction.", "after": "Local instruction."}]},
            }
        (stable / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
        (stable / "OVERLAYS.json").write_text(json.dumps(overlays), encoding="utf-8")
        alpha = stable / "skills/alpha/SKILL.md"
        omega = stable / "skills/omega/SKILL.md"
        pristine = omega.read_bytes()
        omega.write_bytes(pristine + b"\nlocal drift")
        with self.assertRaisesRegex(RuntimeError, "omega.*pinned digest"):
            run(stable, apply=True)
        self.assertIn(b"Upstream instruction.", alpha.read_bytes())

        omega.write_bytes(pristine)
        self.assertEqual(run(stable, apply=True), (2, 2))
        self.assertIn(b"Local instruction.", alpha.read_bytes())
        self.assertIn(b"Local instruction.", omega.read_bytes())
        timestamp = alpha.stat().st_mtime_ns
        self.assertEqual(run(stable, apply=True), (2, 0))
        self.assertEqual(alpha.stat().st_mtime_ns, timestamp)
        self.assertEqual(run(stable, apply=False), (2, 0))

    def test_stable_manifest_paths_cannot_escape_the_declared_root(self) -> None:
        onboard = self.load_onboard_module()
        stable_root = self.root / "stable"
        stable_root.mkdir()
        outside = self.write_valid_skill(self.root / "outside", "diagnosing-bugs")
        manifest = {
            "stableSet": "fixture",
            "repositories": {
                "mattpocock-skills": {
                    "url": onboard.EXTERNAL_SKILL_SOURCES["diagnosing-bugs"]["repo"],
                    "revision": "1" * 40,
                }
            },
            "skills": {
                "diagnosing-bugs": {
                    "repository": "mattpocock-skills",
                    "stablePath": "../outside",
                    "treeSha256": onboard.external_tree_sha256(outside),
                }
            },
        }

        with self.assertRaisesRegex(RuntimeError, "relative path|declared root"):
            onboard.stable_external_skill_source(
                manifest, "diagnosing-bugs", stable_root
            )

        outside_license = self.root / "LICENSE"
        outside_license.write_text("fixture", encoding="utf-8")
        metadata = {
            "repositories": {
                "fixture": {
                    "revision": "1" * 40,
                    "licenseFiles": [{"source": "LICENSE", "stablePath": "../LICENSE"}],
                }
            }
        }
        with self.assertRaisesRegex(RuntimeError, "relative path|declared root"):
            onboard.validate_external_stable_metadata(metadata, stable_root)

    def test_promotion_rejects_source_subpath_outside_the_cloned_repository(
        self,
    ) -> None:
        onboard = self.load_onboard_module()
        stable_root = self.root / "stable"
        shutil.copytree(onboard.EXTERNAL_STABLE_ROOT, stable_root)
        manifest_path = stable_root / "MANIFEST.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        original_stable_set = manifest["stableSet"]
        outside = self.write_valid_skill(self.root / "outside-shadcn", "shadcn")
        manifest["skills"]["shadcn"]["sourceSubpath"] = str(outside)
        manifest_path.write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        fake_repo = self.root / "promotion-repo"
        fake_repo.mkdir()
        shutil.copy2(
            onboard.EXTERNAL_STABLE_ROOT
            / "licenses"
            / "shadcn-ui-LICENSE.md",
            fake_repo / "LICENSE.md",
        )

        def fake_clone(_repo, _revision, destination):
            shutil.copytree(fake_repo, destination, dirs_exist_ok=True)
            return True, ""

        args = argparse.Namespace(
            repository="shadcn-ui",
            revision="2" * 40,
            stable_set="fixture",
            yes=True,
            json=True,
        )
        with (
            mock.patch.object(onboard, "EXTERNAL_STABLE_ROOT", stable_root),
            mock.patch.object(onboard, "EXTERNAL_STABLE_MANIFEST", manifest_path),
            mock.patch.object(
                onboard, "clone_repo_at_revision", side_effect=fake_clone
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            status = onboard.promote_external_skills_stable(args)

        self.assertNotEqual(status, 0)
        self.assertEqual(
            json.loads(manifest_path.read_text(encoding="utf-8"))["stableSet"],
            original_stable_set,
        )

    def test_promotion_prunes_retired_stable_skill_directory(self) -> None:
        from apply_external_overlays import overlay_bytes, read_overlays

        onboard = self.load_onboard_module()
        stable_root = self.root / "stable"
        shutil.copytree(onboard.EXTERNAL_STABLE_ROOT, stable_root)
        manifest_path = stable_root / "MANIFEST.json"
        self.write_valid_skill(
            stable_root / "skills" / "writing-great-skills",
            "writing-great-skills",
            "retired stable content",
        )
        fake_repo = self.root / "promotion-repo"
        source = stable_root / "skills/shadcn"
        pristine = fake_repo / "skills/shadcn"
        shutil.copytree(source, pristine)
        for relative, data in overlay_bytes(source, read_overlays(stable_root)["shadcn"][1], reverse=True).items():
            if data is None:
                (pristine / relative).unlink()
            else:
                (pristine / relative).write_bytes(data)
        shutil.copy2(stable_root / "licenses/shadcn-ui-LICENSE.md", fake_repo / "LICENSE.md")

        def fake_clone(_repo, _revision, destination):
            shutil.copytree(fake_repo, destination, dirs_exist_ok=True)
            return True, ""

        args = argparse.Namespace(
            repository="shadcn-ui",
            revision="2" * 40,
            stable_set="fixture",
            yes=True,
            json=True,
        )
        with (
            mock.patch.object(onboard, "EXTERNAL_STABLE_ROOT", stable_root),
            mock.patch.object(onboard, "EXTERNAL_STABLE_MANIFEST", manifest_path),
            mock.patch.object(
                onboard, "clone_repo_at_revision", side_effect=fake_clone
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            status = onboard.promote_external_skills_stable(args)

        self.assertEqual(status, 0)
        self.assertFalse((stable_root / "skills" / "writing-great-skills").exists())

    def test_prune_rejects_symlinked_stable_skills_root(self) -> None:
        onboard = self.load_onboard_module()
        stable_root = self.root / "stable"
        stable_root.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (stable_root / "skills").symlink_to(outside, target_is_directory=True)

        with self.assertRaisesRegex(RuntimeError, "skills directory is invalid"):
            onboard.prune_unmanaged_stable_skill_directories(
                {"skills": {}}, stable_root
            )

    def test_bundled_legacy_link_is_not_migration_authority(self):
        onboard = self.load_onboard_module()
        args = argparse.Namespace(global_skills_dir=str(self.skills_dir))
        legacy = self.skills_dir / "kuno-workflow-onboard-skills"
        self.skills_dir.mkdir(exist_ok=True)
        outside = self.root / "operator"
        if os.name == "nt":
            self.write_valid_skill(outside, legacy.name, "keep")
            subprocess.run(["cmd", "/c", "mklink", "/J", str(legacy), str(outside)], check=True, capture_output=True)
            with self.assertRaises(OSError):
                onboard.remove_existing_target(legacy)
        else:
            legacy.symlink_to(outside, target_is_directory=True)
            self.assertEqual(onboard.build_bundled_skill_migration_plan("reset", args)["status"], "blocked")
            self.write_valid_skill(outside, legacy.name, "keep")
        self.assertEqual(onboard.build_bundled_skill_migration_plan("reset", args)["status"], "blocked")
        self.assertTrue(legacy.samefile(outside))
        self.assertIn("keep", (outside / "SKILL.md").read_text())

    def test_removed_legacy_alias_requires_sealed_absence(self):
        onboard = self.load_onboard_module()
        from sbtd_onboard_retirement import confirmed_skill_state

        target = self.skills_dir / "write-a-skill"
        self.skills_dir.mkdir(exist_ok=True)
        absent = confirmed_skill_state(target)
        self.write_valid_skill(target, target.name)
        present = confirmed_skill_state(target)
        shutil.rmtree(target)
        for sealed, failed in ((absent, False), (present, True)):
            with self.subTest(failed=failed):
                reset = onboard._ResetSkillCommit(lambda *_: None, {str(target): sealed})
                result = onboard.remove_legacy_external_targets(self.skills_dir, [], [target.name], reset=reset)
                if failed:
                    self.assertEqual(result[0]["status"], "failed")
                    self.assertEqual(result[0]["phase"], "remove-legacy")
                else:
                    self.assertEqual(result, [])

    def test_bundled_migration_reports_legacy_deletion_failure(self) -> None:
        onboard = self.load_onboard_module()
        canonical = self.write_valid_skill(
            self.skills_dir / "sbtd-workflow-onboard",
            "sbtd-workflow-onboard",
        )
        legacy = self.write_valid_skill(
            self.skills_dir / "kuno-workflow-onboard-skills",
            "kuno-workflow-onboard-skills",
        )
        plan = {
            "status": "required",
            "migrations": [
                {
                    "canonicalName": "sbtd-workflow-onboard",
                    "canonicalTarget": str(canonical),
                    "legacyTargets": [str(legacy)],
                }
            ],
        }

        with mock.patch.object(
            onboard,
            "remove_existing_target",
            side_effect=OSError("simulated deletion failure"),
        ):
            results = onboard.run_bundled_skill_migration(plan)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["target"], str(legacy))
        self.assertIn("simulated deletion failure", results[0]["error"])

    def test_invalid_canonical_skill_is_reinstalled_before_legacy_removal(self) -> None:
        onboard = self.load_onboard_module()
        self.write_valid_skill(self.skills_dir / "diagnose", "diagnose", "legacy")
        self.write_valid_skill(
            self.skills_dir / "diagnosing-bugs", "wrong-name", "invalid canonical"
        )
        args = argparse.Namespace(global_skills_dir=str(self.skills_dir))

        missing = onboard.missing_required_external_skills(args)

        self.assertIn("diagnosing-bugs", missing)
        plan = {
            "status": "planned",
            "targetDir": str(self.skills_dir),
            "removeLegacy": ["diagnose"],
        }
        results = onboard.run_external_migration(plan)
        self.assertTrue((self.skills_dir / "diagnose" / "SKILL.md").is_file())
        self.assertTrue(any(item.get("phase") == "preflight" for item in results))

    def test_auto_requires_the_stable_manifest_without_cloning_upstream(self) -> None:
        onboard = self.load_onboard_module()
        clone = mock.Mock(side_effect=AssertionError("upstream must not be cloned"))

        with (
            mock.patch.object(
                onboard, "EXTERNAL_STABLE_MANIFEST", self.root / "missing.json"
            ),
            mock.patch.object(onboard, "clone_repo", clone),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "cannot read stable External Skills manifest"
            ):
                onboard.resolve_external_install_sources(
                    ["diagnosing-bugs"], "auto", self.root / "workspace"
                )

        clone.assert_not_called()

    def test_upstream_does_not_mask_unexpected_internal_errors_with_stable(self) -> None:
        onboard = self.load_onboard_module()
        stable_loader = mock.Mock(side_effect=RuntimeError("stable should not load"))

        with (
            mock.patch.object(onboard, "clone_repo", return_value=(True, "")),
            mock.patch.object(onboard, "cloned_repo_revision", return_value="1" * 40),
            mock.patch.object(
                onboard,
                "source_dir_for_external_skill",
                side_effect=AssertionError("unexpected internal error"),
            ),
            mock.patch.object(onboard, "load_external_stable_manifest", stable_loader),
        ):
            with self.assertRaisesRegex(AssertionError, "unexpected internal error"):
                onboard.resolve_external_install_sources(
                    ["diagnosing-bugs"], "upstream", self.root / "workspace"
                )

        stable_loader.assert_not_called()

    def test_tree_digest_ignores_locally_generated_bytecode_caches(self) -> None:
        """A local pytest run must not change a pinned Skill's checksum.

        Every exclusion the digest declares is exercised, not a sample of them:
        an untested entry can be dropped from either the digest or the copy
        filter without a test noticing. The copy filter is asserted against the
        same fixture, because the two lists are only useful while they agree --
        a cache file the copy keeps but the digest ignores reaches an installed
        Skill without moving `treeSha256`, which is the drift these exclusions
        exist to prevent.
        """

        onboard = self.load_onboard_module()
        self.assertEqual(
            set(onboard.EXTERNAL_TREE_DIGEST_EXCLUDED_DIRS)
            | set(onboard.EXTERNAL_TREE_DIGEST_EXCLUDED_SUFFIXES),
            {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".pyc", ".pyo"},
            "this test enumerates the exclusions below; a new one needs a fixture here.",
        )

        skill_root = self.root / "digest-skill"
        (skill_root / "scripts" / "tests").mkdir(parents=True)
        (skill_root / "SKILL.md").write_text("# skill\n", encoding="utf-8")
        (skill_root / "scripts" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
        # A directory may legitimately be named like a bytecode file. It is real
        # content, so it is pinned here and must survive both filters.
        (skill_root / "scripts" / "pkg.pyc").mkdir()
        (skill_root / "scripts" / "pkg.pyc" / "module.py").write_text(
            "KEPT = True\n", encoding="utf-8"
        )

        pinned_digest = onboard.external_tree_sha256(skill_root)

        cache_files = []
        for cache_dir in (
            "scripts/__pycache__",
            "scripts/tests/__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            ".mypy_cache",
        ):
            target = skill_root / cache_dir
            target.mkdir(parents=True, exist_ok=True)
            entry = target / "core.cpython-313.pyc"
            entry.write_bytes(b"\x00compiled")
            cache_files.append(entry.relative_to(skill_root))
        for stray in ("scripts/stray.pyc", "scripts/stray.pyo"):
            entry = skill_root / stray
            entry.write_bytes(b"\x00compiled")
            cache_files.append(entry.relative_to(skill_root))

        self.assertEqual(
            onboard.external_tree_sha256(skill_root),
            pinned_digest,
            "bytecode and tool caches must not affect the external Skill tree digest.",
        )

        copied = self.root / "digest-skill-copy"
        shutil.copytree(skill_root, copied, ignore=onboard.external_copy_ignore())
        for relative in cache_files:
            with self.subTest(dropped=relative.as_posix()):
                self.assertFalse(
                    (copied / relative).exists(),
                    "a cache entry the digest ignores must not reach a copy.",
                )
        self.assertTrue(
            (copied / "scripts" / "pkg.pyc" / "module.py").is_file(),
            "a directory named like bytecode holds real content and must be copied.",
        )
        self.assertEqual(
            onboard.external_tree_sha256(copied),
            pinned_digest,
            "the copy filter and the digest must drop exactly the same entries.",
        )

        (skill_root / "scripts" / "core.py").write_text("VALUE = 2\n", encoding="utf-8")
        self.assertNotEqual(
            onboard.external_tree_sha256(skill_root),
            pinned_digest,
            "real source changes must still change the external Skill tree digest.",
        )


class StableSetCheckoutPortabilityTests(unittest.TestCase):
    """M01/M02 regression guard (2026-10-26 Windows migration).

    The stable set is pinned by raw-byte digests; cross-platform checkout
    portability comes from the committed root `.gitattributes` rule that
    disables text conversion for `sbtd-workflow-onboard/**`, not from
    digest-time line-ending normalization (decision recorded 2026-10-28:
    normalization was evaluated and rejected in favour of the raw-byte
    contract). These two tests pin both halves of that contract.
    """

    def load_module(self):
        module_name = f"onboard_portability_test_{id(self)}"
        spec = importlib.util.spec_from_file_location(module_name, ONBOARD)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load onboard module from {ONBOARD}")
        loader = cast(importlib.machinery.SourceFileLoader, spec.loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        self.addCleanup(sys.modules.pop, module_name, None)
        loader.exec_module(module)
        return module

    def test_every_stable_skill_matches_its_manifest_digest(self) -> None:
        onboard = self.load_module()
        stable_root = (
            ROOT / "sbtd-workflow-onboard" / "assets" / "external-skills" / "stable"
        )
        manifest = json.loads(
            (stable_root / "MANIFEST.json").read_text(encoding="utf-8")
        )
        skills = manifest["skills"]
        self.assertEqual(len(skills), 15)
        for name, skill in skills.items():
            with self.subTest(skill=name):
                actual = onboard.external_tree_sha256(
                    stable_root / skill["stablePath"]
                )
                self.assertEqual(
                    actual,
                    skill["treeSha256"],
                    "stable payload drifted from the pinned manifest digest.",
                )

    def test_shipped_overlays_validate_both_trees_and_invocation_policies(self) -> None:
        from apply_external_overlays import run

        path = ONBOARD.parents[1] / "assets/external-skills/stable"
        self.assertEqual(run(path, apply=False), (15, 0))

    def test_gitattributes_disables_text_conversion_for_pinned_payload(self) -> None:
        entries: list[tuple[str, set[str]]] = []
        for line in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pattern, _, attrs = line.partition(" ")
            entries.append((pattern, set(attrs.split())))

        def enables_text(attrs: set[str]) -> bool:
            return "text" in attrs or any(
                a.startswith(("text=", "eol")) for a in attrs
            )

        # git applies the last matching rule per attribute; a later rule that
        # re-enables text conversion must fail this guard instead of being
        # hidden by the earlier -text line still being present.
        def effective_text_attr(pattern: str) -> str | None:
            value: str | None = None
            for pat, attrs in entries:
                if pat != pattern:
                    continue
                if "-text" in attrs:
                    value = "-text"
                elif enables_text(attrs):
                    value = "text"
            return value

        for pattern in ("sbtd-workflow-onboard/**", "/LICENSE"):
            self.assertEqual(
                effective_text_attr(pattern),
                "-text",
                f"{pattern} must resolve to -text under last-match-wins so "
                "Windows autocrlf cannot rewrite raw-byte digests.",
            )
        seen_payload_rule = False
        for pattern, attrs in entries:
            if pattern == "sbtd-workflow-onboard/**":
                seen_payload_rule = True
                continue
            if seen_payload_rule and pattern.startswith("sbtd-workflow-onboard/"):
                self.assertFalse(
                    enables_text(attrs),
                    f"later rule {pattern} re-enables text conversion below the "
                    "pinned payload.",
                )


if __name__ == "__main__":
    unittest.main()
