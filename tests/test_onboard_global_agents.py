"""Five-host global rules: discovery, protection, vault, and rollback.

Direct CLI plan tests do not write. Writes use the approved apply seam or one
isolated init, never the operator's host directories.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"))

import sbtd_global_agents as rules
from test_onboard_agy_platform import TEMPLATE, IsolatedOnboardTests, snapshot

CUSTOM = b"user-rules-not-template\n"


class GlobalAgentsTests(IsolatedOnboardTests):
    def plan(self, platform: str, *extra: str):
        completed = self.run_onboard(
            "plan", "--action", "init", "--platform", platform, "--json", *extra,
        )
        agents, payload = self.global_agents(completed)
        return completed, agents, payload

    def make_root(self, relative: str) -> Path:
        path = self.home / relative
        path.mkdir(parents=True)
        return path

    def test_plan_reports_five_native_roots_and_env_sources(self) -> None:
        cases = (
            ("codex", ".codex", "AGENTS.md", "default", {}),
            ("oh-my-pi", ".omp/agent", "AGENTS.md", "default", {}),
            ("antigravity", ".gemini/config", "AGENTS.md", "default", {}),
            ("claude", ".claude", "CLAUDE.md", "default", {}),
            ("kimi", ".kimi-code", "AGENTS.md", "default", {}),
            ("codex", "codex env", "AGENTS.md", "CODEX_HOME", {"CODEX_HOME": "codex env"}),
            ("claude", "claude env", "CLAUDE.md", "CLAUDE_CONFIG_DIR", {"CLAUDE_CONFIG_DIR": "claude env"}),
            ("kimi", "kimi env", "AGENTS.md", "KIMI_CODE_HOME", {"KIMI_CODE_HOME": "kimi env"}),
            ("oh-my-pi", "agent env", "AGENTS.md", "PI_CODING_AGENT_DIR", {"PI_CODING_AGENT_DIR": "agent env"}),
            ("oh-my-pi", ".omp/profiles/work/agent", "AGENTS.md", "OMP_PROFILE", {"OMP_PROFILE": "work"}),
            ("oh-my-pi", "named-omp/agent", "AGENTS.md", "PI_CONFIG_DIR", {"PI_CONFIG_DIR": "named-omp"}),
        )
        for platform, relative, filename, source, env in cases:
            with self.subTest(platform=platform, source=source):
                for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "KIMI_CODE_HOME",
                             "PI_CODING_AGENT_DIR", "OMP_PROFILE", "PI_PROFILE", "PI_CONFIG_DIR"):
                    self.env.pop(name, None)
                root = self.make_root(relative)
                for name, value in env.items():
                    if name in {"OMP_PROFILE", "PI_CONFIG_DIR"}:
                        self.env[name] = value
                    elif name in {"CODEX_HOME", "PI_CODING_AGENT_DIR"}:
                        # Codex's existing config safety preview also consumes the literal value.
                        self.env[name] = str(root)
                    else:
                        self.env[name] = f"  {self.home / value}  "
                before = snapshot(self.home)
                completed, agents, payload = self.plan(platform)
                self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
                row = self.target(agents, platform)
                self.assertEqual(row["path"], str(root / filename))
                self.assertEqual(row["source"], source)
                self.assertEqual(row["action"], "write")
                self.assertEqual(row["state"], "missing")
                self.assertFalse(agents["blocked"])
                default_skills = self.home / ".agents/skills" if platform in {"kimi", "oh-my-pi"} else root / "skills"
                self.assertEqual(payload["globalSkillsDir"], str(default_skills))
                self.assertEqual(snapshot(self.home), before)

    def test_orca_managed_codex_home_is_labeled_from_the_path(self) -> None:
        root = self.make_root(".orca/codex")
        self.env["CODEX_HOME"] = str(root)
        completed, agents, _payload = self.plan("codex")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        row = self.target(agents, "codex")
        self.assertEqual(row["source"], "CODEX_HOME (Orca-managed)")
        self.assertEqual(row["path"], str(root / "AGENTS.md"))
        self.assertFalse((root / "AGENTS.md").exists())

    def test_exclusive_path_hides_other_hosts_and_missing_root_still_blocks(self) -> None:
        self.make_root(".codex")
        (self.home / ".codex" / "AGENTS.md").write_bytes(CUSTOM)
        explicit_parent = self.make_root("only")
        explicit = explicit_parent / "AGENTS.md"
        self.make_root(".gemini/config")
        completed, agents, _payload = self.plan("agy", "--global-agents-path", str(explicit))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual([row["platform"] for row in agents["targets"]], ["explicit"])
        row = agents["targets"][0]
        self.assertEqual(row["source"], "argument")
        self.assertEqual(row["path"], os.path.abspath(explicit))
        self.assertEqual(row["action"], "write")
        self.assertNotIn(str(self.home / ".codex" / "AGENTS.md"), json.dumps(agents))
        self.assertEqual((self.home / ".codex" / "AGENTS.md").read_bytes(), CUSTOM)
        self.assertFalse(explicit.exists())
        (self.home / ".gemini").rename(self.root / "saved-gemini")
        blocked = self.run_onboard(
            "plan", "--action", "init", "--platform", "agy", "--global-agents-path", str(explicit), "--json",
        )
        self.assertEqual(blocked.returncode, 2, blocked.stderr)
        refused, _payload = self.global_agents(blocked)
        self.assertTrue(refused["blocked"])
        self.assertEqual(self.target(refused, "antigravity")["state"], "missing-root")
        self.assertFalse(explicit.exists())

    def test_explicit_codex_rules_never_inspect_gemini_metadata(self) -> None:
        codex = self.make_root(".codex")
        gemini = self.make_root(".gemini/config").parent
        explicit = self.home / "explicit.md"

        def deny_gemini(inspect):
            def guarded(path, *args, **kwargs):
                if path == gemini or gemini in path.parents:
                    raise AssertionError(f"probed an unselected host: {path}")
                return inspect(path, *args, **kwargs)
            return guarded

        with (
            mock.patch.object(Path, "lstat", deny_gemini(Path.lstat)),
            mock.patch.object(Path, "stat", deny_gemini(Path.stat)),
        ):
            plan = rules.discover(CUSTOM, platform="codex", home=self.home,
                                  environ={"CODEX_HOME": str(codex)}, explicit=str(explicit))
        self.assertFalse(plan.blocked)
        self.assertEqual([row.path for row in plan.writes], [explicit])

    def test_explicit_rules_cannot_occupy_an_absent_gemini_parent(self) -> None:
        self.make_root(".codex")
        gemini = self.home / ".gemini"
        completed, agents, _ = self.plan("codex", "--global-agents-path", str(gemini))
        self.assertEqual(completed.returncode, 2, completed.stderr or completed.stdout)
        self.assertIn("not a native rule destination", self.target(agents, "explicit")["reason"])
        self.assertFalse(gemini.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX symbolic link")
    def test_explicit_path_rejects_gemini_through_home_and_target_aliases(self) -> None:
        codex = self.make_root(".codex")
        config = self.make_root(".gemini/config")
        home_alias = self.root / "home-alias"
        home_alias.symlink_to(self.home, target_is_directory=True)
        parent_alias = self.home / "config-alias"
        parent_alias.symlink_to(config, target_is_directory=True)
        file_alias = self.home / "file-alias"
        file_alias.symlink_to(config / "GEMINI.md")
        for path in (config / "GEMINI.md", config / "MCP_CONFIG.JSON",
                     config.parent / "AGENTS.md", config.parent / "GEMINI.md",
                     parent_alias / "GEMINI.md", file_alias):
            with self.subTest(path=path):
                plan = rules.discover(CUSTOM, platform="codex", home=home_alias,
                                      environ={"CODEX_HOME": str(codex)}, explicit=str(path))
                self.assertTrue(plan.blocked)
                self.assertEqual(plan.targets[0].action, "blocked")

    def test_explicit_gemini_paths_are_prohibited_case_insensitively(self) -> None:
        config = self.make_root(".gemini/config")
        (config / "GEMINI.md").write_bytes(CUSTOM)
        for forbidden in (config / "MCP_CONFIG.JSON", config / "gemini.md"):
            with self.subTest(path=forbidden):
                before = snapshot(self.home)
                completed, agents, _ = self.plan("agy", "--global-agents-path", str(forbidden))
                self.assertEqual(completed.returncode, 2, completed.stderr or completed.stdout)
                row = self.target(agents, "explicit")
                self.assertEqual((row["state"], row["action"]), ("unsafe", "blocked"))
                self.assertIn("not a native rule destination", row["reason"])
                self.assertEqual(snapshot(self.home), before)

    def test_selected_scope_deduplicates_native_roots_with_a_shared_file(self) -> None:
        shared = self.make_root(".codex")
        self.env["KIMI_CODE_HOME"] = "~/.codex"
        completed, agents, _ = self.plan("kimi", "--sync-detected-hosts")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual([(row["platform"], row["path"]) for row in agents["targets"]],
                         [("kimi", str(shared / "AGENTS.md"))])

    @unittest.skipUnless(os.name == "posix", "POSIX symbolic link")
    def test_parent_traversal_after_a_symlink_is_not_folded_away(self) -> None:
        selected = self.make_root(".codex")
        other = self.make_root("other/nested")
        (selected / "linked").symlink_to(other, target_is_directory=True)
        target = selected / "linked/../AGENTS.md"
        completed, agents, _ = self.plan("codex", "--global-agents-path", str(target))
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertEqual(self.target(agents, "explicit")["state"], "unsafe")
        self.assertFalse((selected / "AGENTS.md").exists())
        self.assertFalse((other.parent / "AGENTS.md").exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "native Linux default POSIX ACL")
    def test_missing_rules_with_inherited_linux_acl_are_blocked_during_plan(self) -> None:
        from test_sbtd_cleanup_legacy import _linux_named_access_acl

        root = self.make_root(".codex")
        with _linux_named_access_acl(root, default=True):
            completed, agents, _ = self.plan("codex")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        row = self.target(agents, "codex")
        self.assertEqual((row["state"], row["action"]), ("unsafe", "blocked"))
        self.assertIn("default POSIX ACL", row["reason"])
        self.assertFalse((root / "AGENTS.md").exists())

    def test_project_only_does_not_probe_or_create_global_roots(self) -> None:
        project = self.root / "project"
        project.mkdir()
        before = snapshot(self.home)
        completed = self.run_onboard(
            "init-projects", "--projects-root", str(project), "--platform", "agy", "--yes", "--json",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertNotIn("globalAgents", payload)
        self.assertEqual(snapshot(self.home), before)
        self.assertTrue((project / "AGENTS.md").is_file())
        self.assertFalse((self.home / ".gemini").exists())

    def test_init_blocks_rules_inside_the_skill_root_without_writing(self) -> None:
        self.make_root(".codex")
        skills = self.make_root("skills")
        target = skills / "AGENTS.md"
        target.write_bytes(CUSTOM)
        before = snapshot(self.home)
        refused = self.run_onboard(
            "init", "--platform", "codex", "--yes", "--json",
            "--global-skills-dir", str(skills), "--global-agents-path", str(target),
        )
        self.assertEqual(refused.returncode, 2, refused.stdout or refused.stderr)
        agents, _payload = self.global_agents(refused)
        self.assertTrue(agents["blocked"])
        self.assertIn("The global rule, Skill and vault targets must be disjoint.",
                      [row["reason"] for row in agents["targets"]])
        self.assertEqual(snapshot(self.home), before)

    def test_same_byte_replacement_after_backup_does_not_authorize_overwrite(self) -> None:
        live = self.make_root(".codex") / "AGENTS.md"
        live.write_bytes(CUSTOM)
        replacement = live.with_name("replacement")
        replacement.write_bytes(CUSTOM)
        observed = replacement.stat()
        plan = rules.discover(TEMPLATE.read_bytes(), platform="codex", home=self.home, environ=self.env)
        backup_reference = rules.backup_reference

        def replace_after_backup(*args, **kwargs):
            backup_reference(*args, **kwargs)
            replacement.replace(live)

        with mock.patch.object(rules, "backup_reference", replace_after_backup):
            receipt, results = rules.apply(plan, self.home, lambda _path: None)
        self.assertEqual(results[0]["status"], "failed")
        self.assertTrue(os.path.samestat(observed, live.stat()))
        self.assertEqual(live.read_bytes(), CUSTOM)
        self.assertFalse((receipt.parent / "0.written.json").exists())
        self.assertEqual(rules.rollback(receipt, self.home)[0]["status"], "unproven")

    def test_symlink_parent_and_hardlink_are_blocked_without_writes(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX link fixtures")
        referent = self.make_root("dotfiles/config")
        (referent / "keep").write_bytes(b"keep\n")
        config = self.home / ".gemini" / "config"
        config.parent.mkdir()
        config.symlink_to(referent, target_is_directory=True)
        blocked = self.run_onboard("plan", "--action", "init", "--platform", "agy", "--json")
        self.assertEqual(blocked.returncode, 2, blocked.stderr)
        agents, _payload = self.global_agents(blocked)
        self.assertTrue(agents["blocked"])
        self.assertEqual(agents["targets"][0]["state"], "unsafe")
        self.assertEqual((referent / "keep").read_bytes(), b"keep\n")
        self.assertFalse((referent / "AGENTS.md").exists())
        codex = self.make_root(".codex")
        original = codex / "AGENTS.md"
        original.write_bytes(CUSTOM)
        alias = codex / "AGENTS-link.md"
        os.link(original, alias)
        # The selected file itself is the hardlink. Replace the name Onboard reads.
        original_bytes = original.read_bytes()
        linked = self.home / ".claude"
        linked.mkdir()
        live = linked / "CLAUDE.md"
        live.write_bytes(CUSTOM)
        os.link(live, linked / "CLAUDE-hardlink.md")
        # nlink > 1 on the rules file.
        self.assertGreater(live.stat().st_nlink, 1)
        refused = self.run_onboard("plan", "--action", "init", "--platform", "claude", "--json")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        report, _payload = self.global_agents(refused)
        self.assertEqual(self.target(report, "claude")["action"], "blocked")
        self.assertEqual(live.read_bytes(), CUSTOM)
        self.assertEqual(original.read_bytes(), original_bytes)

    def test_plan_classifies_identical_and_custom_without_writing(self) -> None:
        template = TEMPLATE.read_bytes()
        codex = self.make_root(".codex")
        claude = self.make_root(".claude")
        (codex / "AGENTS.md").write_bytes(template)
        (claude / "CLAUDE.md").write_bytes(CUSTOM)
        override = codex / "AGENTS.override.md"
        override.write_bytes(b"shadow\n")
        before = snapshot(self.home)
        completed, agents, _payload = self.plan("codex")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        selected = self.target(agents, "codex")
        other = self.target(agents, "claude")
        self.assertEqual(selected["state"], "identical")
        self.assertEqual(selected["action"], "skipped-already-valid")
        self.assertEqual(other["state"], "custom")
        self.assertEqual(other["action"], "needs-sync")
        self.assertIn(str(override), "\n".join(agents["warnings"]))
        synced = self.run_onboard(
            "plan", "--action", "init", "--platform", "codex", "--sync-detected-hosts", "--json",
        )
        self.assertEqual(synced.returncode, 0, synced.stderr)
        approved, _payload = self.global_agents(synced)
        self.assertEqual(self.target(approved, "claude")["action"], "write")
        self.assertEqual(self.target(approved, "codex")["action"], "skipped-already-valid")
        self.assertEqual(snapshot(self.home), before)

    def test_apply_writes_plain_bytes_and_cli_rollback_removes_an_absent_original(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX vault mode")
        root = self.make_root(".codex")
        plan = rules.discover(TEMPLATE.read_bytes(), platform="codex", home=self.home, environ=self.env)
        self.assertEqual(plan.writes[0].action, "write")
        receipt, results = rules.apply(plan, self.home, lambda _path: None)
        self.assertIsNotNone(receipt)
        self.assertEqual(results[0]["status"], "written")
        live = root / "AGENTS.md"
        info = live.lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertFalse(stat.S_ISLNK(info.st_mode))
        self.assertEqual(info.st_nlink, 1)
        self.assertEqual(live.read_bytes(), TEMPLATE.read_bytes())
        self.assertEqual(stat.S_IMODE(receipt.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(receipt.parent.parent.stat().st_mode), 0o700)
        uncertainty = receipt.parent / "0.uncertain.json"
        document = rules.load_document(receipt.read_bytes(), "global_rules_receipt")
        rules.save_document(
            uncertainty,
            {"schema_version": 1, "receipt_id": document["receipt_id"], "index": 0, "error": "uncertain cutover"},
            private_root=receipt.parent,
            darwin_acl=True,
        )
        disputed = self.run_onboard("rollback-global-agents", "--receipt", str(receipt), "--yes", "--json")
        self.assertEqual(disputed.returncode, 2, disputed.stdout)
        self.assertEqual(json.loads(disputed.stdout)["results"][0]["status"], "unproven")
        self.assertEqual(live.read_bytes(), TEMPLATE.read_bytes())
        uncertainty.unlink()
        rolled = self.run_onboard(
            "rollback-global-agents", "--receipt", str(receipt), "--yes", "--json",
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr or rolled.stdout)
        report = json.loads(rolled.stdout)
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["results"][0]["status"], "restored")
        self.assertFalse(live.exists())

    def test_rollback_keeps_drift_missing_receipt_and_unproven_partial_writes(self) -> None:
        codex = self.make_root(".codex")
        claude = self.make_root(".claude")
        (codex / "AGENTS.md").write_bytes(CUSTOM)
        (claude / "CLAUDE.md").write_bytes(b"claude-custom\n")
        if os.name == "posix":
            (codex / "AGENTS.md").chmod(0o640)
        plan = rules.discover(
            TEMPLATE.read_bytes(), platform="codex", home=self.home, environ=self.env, sync=True,
        )
        self.assertEqual([row.platform for row in plan.writes], ["codex", "claude"])
        original = rules._publish
        calls = {"count": 0}

        def fail_second(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] >= 2:
                raise OSError("injected publish failure")
            return original(*args, **kwargs)

        with mock.patch.object(rules, "_publish", fail_second):
            receipt, results = rules.apply(plan, self.home, lambda _path: None)
        self.assertEqual([row["status"] for row in results], ["written", "failed"])
        self.assertTrue((receipt.parent / "0.written.json").is_file())
        self.assertFalse((receipt.parent / "1.written.json").exists())
        self.assertEqual((claude / "CLAUDE.md").read_bytes(), b"claude-custom\n")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE((codex / "AGENTS.md").stat().st_mode), 0o640)
        partial = rules.rollback(receipt, self.home)
        by_target = {row["target"]: row for row in partial}
        self.assertEqual(by_target[str(claude / "CLAUDE.md")]["status"], "unproven")
        self.assertEqual(by_target[str(codex / "AGENTS.md")]["status"], "restored")
        self.assertEqual((codex / "AGENTS.md").read_bytes(), CUSTOM)
        self.assertEqual((claude / "CLAUDE.md").read_bytes(), b"claude-custom\n")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE((codex / "AGENTS.md").stat().st_mode), 0o640)

        again = rules.discover(TEMPLATE.read_bytes(), platform="codex", home=self.home, environ=self.env)
        receipt, written = rules.apply(again, self.home, lambda _path: None)
        self.assertEqual(written[0]["status"], "written")
        live = codex / "AGENTS.md"
        live.write_bytes(b"drifted-after-write\n")
        drifted = self.run_onboard(
            "rollback-global-agents", "--receipt", str(receipt), "--yes", "--json",
        )
        self.assertEqual(drifted.returncode, 2, drifted.stdout)
        body = json.loads(drifted.stdout)
        self.assertEqual(body["status"], "partial")
        self.assertEqual(body["results"][0]["status"], "conflict")
        self.assertEqual(live.read_bytes(), b"drifted-after-write\n")
        self.assertTrue((receipt.parent / "0.original").is_file())

        missing = self.run_onboard(
            "rollback-global-agents", "--receipt", str(self.root / "missing" / "receipt.json"),
            "--yes", "--json",
        )
        self.assertEqual(missing.returncode, 2, missing.stdout)
        self.assertEqual(json.loads(missing.stdout)["status"], "blocked")
        self.assertEqual(live.read_bytes(), b"drifted-after-write\n")

    def test_known_template_classification_uses_only_three_pinned_digests(self) -> None:
        self.assertEqual(rules.KNOWN_RULES, {
            "d897ec732d1e3e162bf6bc78b402a2b38f10c3b8ff5eb85e69d32f0659de3a96",
            "8a1b912a43151d5e1402ecd74d6e0aafe9ef784bcc9b337c69e3f9d3cbcc9ffb",
            "bb30484a3aecad5cd22908556095d9853073408c1fc16a51cc907aec41c5ab67",
        })
        raw = b"synthetic historical template without a heading or marker\n"
        root = self.make_root(".claude")
        (root / "CLAUDE.md").write_bytes(raw)
        self.make_root(".codex")
        with mock.patch.object(rules, "KNOWN_RULES", {hashlib.sha256(raw).hexdigest()}):
            plan = rules.discover(TEMPLATE.read_bytes(), platform="codex", home=self.home, environ=self.env)
        self.assertFalse(plan.blocked)
        other = self.target(plan.report(), "claude")
        self.assertEqual(other["state"], "known-template")
        self.assertEqual(other["action"], "write")
        self.assertEqual((root / "CLAUDE.md").read_bytes(), raw)
