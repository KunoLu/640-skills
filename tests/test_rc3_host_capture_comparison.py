import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from tests import compare_rc3_host_captures as read_capture
from tests import compare_rc3_write_captures as write_capture


class ReadOnlyCaptureComparisonTests(unittest.TestCase):
    def record_fixture(self, root, body):
        fixture = root / "fixture"
        source = fixture / "package" / "scripts" / "onboard.py"
        source.parent.mkdir(parents=True)
        source.write_text(body, encoding="utf-8")
        for name in ("home", "tmp", "project", "skills"):
            (fixture / name).mkdir()
        output = root / "captures"
        output.mkdir()
        return fixture, source, output

    @unittest.skipUnless(os.name == "posix", "POSIX read capture")
    def test_read_capture_rejects_cwd_and_package_side_effects(self):
        for destination in ("Path.cwd()", "Path(__file__).parents[1]"):
            with self.subTest(destination=destination), tempfile.TemporaryDirectory() as directory:
                fixture, source, output = self.record_fixture(
                    Path(directory).resolve(),
                    "from pathlib import Path\n"
                    f"({destination} / 'unexpected').write_bytes(b'side effect')\n"
                    "print('{}')\n",
                )
                with self.assertRaisesRegex(ValueError, "changed the fixture or package"):
                    read_capture.record(output, "rc2", source, fixture / "project", fixture / "skills")
                receipt = json.loads((output / "rc2-codex-check.argv.json").read_bytes())
                before = "fixtureBefore" if destination == "Path.cwd()" else "packageBefore"
                self.assertNotEqual(receipt[before], receipt[before.removesuffix("Before") + "After"])
                self.assertEqual((output / "rc2-codex-check.json").read_bytes(), b"{}\n")

    @unittest.skipUnless(os.name == "posix", "POSIX read capture")
    def test_read_capture_refuses_results_inside_measured_fixture_before_spawn(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture, source, _ = self.record_fixture(Path(directory).resolve(), "raise RuntimeError('must not start')\n")
            for output in (fixture, fixture / "project", source.parent, fixture.parent):
                with self.subTest(output=output), self.assertRaisesRegex(ValueError, "outside the measured fixture"):
                    read_capture.record(output, "rc2", source, fixture / "project", fixture / "skills")

    @unittest.skipUnless(os.name == "posix", "POSIX capture reader")
    def test_compare_rejects_pre_whole_fixture_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            stdout = b'{\n  "mode": "plan",\n  "platform": "Darwin"\n}\n'
            (output / "rc2-codex-plan.json").write_bytes(stdout)
            (output / "rc2-codex-plan.argv.json").write_text(json.dumps({
                "argv": [sys.executable, "-B", "-X", "utf8", "onboard.py", "plan", "--platform", "codex"],
                "sha256": hashlib.sha256(stdout).hexdigest(),
                "fixtureBefore": "0" * 64, "fixtureAfter": "0" * 64,
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "whole-fixture capture provenance"):
                read_capture.compare(output, "codex", "plan", ("", ""))

    @unittest.skipUnless(os.name == "posix", "POSIX capture reader")
    def test_windows_record_is_explicitly_unsupported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stdout = json.dumps({"mode": "plan", "platform": "Windows"}, indent=2).replace("\n", "\r\n").encode() + b"\r\n"
            (root / "rc2-codex-plan.json").write_bytes(stdout)
            (root / "rc2-codex-plan.argv.json").write_text(json.dumps({
                "argv": ["python", "-B", "-X", "utf8", "onboard.py", "plan", "--platform", "codex"],
                "sha256": hashlib.sha256(stdout).hexdigest(),
                "fixtureBefore": "0" * 64,
                "fixtureAfter": "0" * 64,
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not support Windows captures"):
                read_capture.compare(root, "codex", "plan", ("", ""))


class WriteCaptureBoundaryTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "POSIX write capture")
    def test_top_level_writes_and_unexpected_private_evidence_cannot_be_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            vault = work / "vault"
            known = write_capture.write(vault / "receipt.json", b"{}")
            before = write_capture.user_tree(work, vault)
            write_capture.write(work / "surprise.txt", b"user scope")
            after = write_capture.user_tree(work, vault)
            self.assertIn("surprise.txt", after)
            with self.assertRaisesRegex(ValueError, "outside the selected fixture targets"):
                write_capture.require_untouched_sections(before, after, "home", "project", "skills")
            write_capture.private_tree(vault, [known])
            write_capture.write(vault / "extra" / "receipt.json", b"not an authorized path")
            with self.assertRaisesRegex(ValueError, "unexpected private evidence entries"):
                write_capture.private_tree(vault, [known])

    @unittest.skipUnless(os.name == "posix", "POSIX write capture")
    def test_write_capture_rejects_output_inside_the_fixture_and_preserves_raw_crlf(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve() / "fixture"
            output = work.parent / "results"
            work.mkdir()
            output.mkdir()
            raw = b'{"blocked": false}\r\n'
            argv = [sys.executable, "-IB", "-c", f"import sys; sys.stdout.buffer.write({raw!r})"]
            with self.assertRaisesRegex(ValueError, "outside the measured fixture"):
                write_capture.capture(work, "apply", argv, work=work, env={})
            self.assertEqual(list(work.iterdir()), [])
            with self.assertRaisesRegex(ValueError, "exact single JSON representation"):
                write_capture.capture(output, "apply", argv, work=work, env={})
            self.assertEqual((output / "apply.json").read_bytes(), b'{"blocked": false}\r\n')

    def test_exact_json_bytes_distinguish_unicode_separators_and_boolean_numbers(self):
        for old, new in (
            ({"value": "a\u2028b"}, {"value": "a\u2029b"}),
            ({"stop": False}, {"stop": 0}),
            ({"a": 1, "b": 2}, {"b": 2, "a": 1}),
        ):
            with self.subTest(old=old, new=new), self.assertRaisesRegex(ValueError, "unexpected difference"):
                write_capture.same(old, new, "normalized stdout")
        with self.assertRaisesRegex(ValueError, "unexpected difference"):
            write_capture.same({"stop": False}, {"stop": 0}, "retirement disclosure", canonical=True)

    @unittest.skipUnless(hasattr(os, "chflags") and hasattr(stat, "UF_NODUMP"), "native BSD file flags")
    def test_nodump_change_is_visible_without_mode_or_content_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "file"
            target.write_bytes(b"unchanged data")
            prior = target.stat()
            before = read_capture.fixture_state(root)
            os.chflags(target, prior.st_flags ^ stat.UF_NODUMP)
            try:
                self.assertEqual(target.stat().st_mode, prior.st_mode)
                self.assertEqual(target.read_bytes(), b"unchanged data")
                self.assertNotEqual(read_capture.fixture_state(root), before)
            finally:
                os.chflags(target, prior.st_flags)

    def test_installed_payload_requires_every_released_path_and_mode(self):
        name = write_capture.PACKAGE
        root = [stat.S_IFDIR | 0o755, 1, 1, None]
        content = write_capture.digest(b"trusted inert bytes")
        expected_file = [stat.S_IFREG | 0o644, 1, 1, content]
        source = {".": root, "SKILL.md": expected_file}
        installed = {name: root, f"{name}/SKILL.md": expected_file}
        write_capture.verify_installed_payload(installed, source)
        for corrupt in (
            {**installed, f"{name}/unexpected": expected_file},
            {**installed, f"{name}/SKILL.md": [stat.S_IFREG | 0o600, 1, 1, content]},
            {**installed, f"{name}/SKILL.md": [*expected_file[:3], write_capture.digest(b"different")]},
            {name: root},
        ):
            with self.subTest(corrupt=corrupt), self.assertRaisesRegex(ValueError, "independently inventoried source"):
                write_capture.verify_installed_payload(corrupt, source)
        # The installed package root sorts before its children, but "." does
        # not sort before every possible relative file name in a worktree.
        write_capture.verify_installed_payload(
            {name: root, f"{name}/!new.py": expected_file}, {"!new.py": expected_file, ".": root},
        )

    def test_installed_delta_sorts_added_and_removed_paths_without_masking_drift(self):
        name = write_capture.PACKAGE
        root = [stat.S_IFDIR | 0o755, 1, 1, None]
        file = [stat.S_IFREG | 0o644, 1, 1, write_capture.digest(b"fixture bytes")]
        drift = [*file[:3], write_capture.digest(b"changed bytes")]
        old_source = {".": root, "a-removed.py": file, "m-unchanged.py": file}
        new_source = {".": root, "m-unchanged.py": file, "z-added.py": file}
        unrelated = "other-skill/SKILL.md"
        removed, added = f"{name}/a-removed.py", f"{name}/z-added.py"
        old = {name: root, removed: file, f"{name}/m-unchanged.py": file, unrelated: file}
        new = {name: root, f"{name}/m-unchanged.py": file, added: file, unrelated: file}
        for invalid in ({**new, removed: file}, {**new, added: drift}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "does not match its source delta"):
                write_capture.installed_delta(old.copy(), invalid, old_source, new_source)
        retained = "m-unchanged.py"
        executable = [stat.S_IFREG | 0o755, *file[1:]]
        with self.assertRaises(ValueError):
            write_capture.installed_delta(
                old.copy(), {**new, f"{name}/{retained}": executable},
                old_source, {**new_source, retained: executable},
            )

        write_capture.installed_delta(old, new, old_source, new_source)
        self.assertEqual(list(old), sorted(old))
        self.assertEqual(old[removed], ["<versioned source>", file, None])
        self.assertEqual(new[added], ["<versioned source>", None, file])
        write_capture.same(old, new, "normalized installed inventory")

        new[unrelated] = drift
        with self.assertRaisesRegex(ValueError, "unexpected difference"):
            write_capture.same(old, new, "normalized installed inventory")


class WriteCaptureRuleComparisonTests(unittest.TestCase):
    def test_matching_the_candidate_source_does_not_allow_unrelated_rule_drift(self):
        path = write_capture.ROOT / write_capture.PACKAGE / write_capture.GLOBAL_RULES
        raw = path.read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / path.name
            altered.write_bytes(raw + b"\nUnrelated global policy drift.\n")
            expected, unexpected = write_capture.file_row(path), write_capture.file_row(altered)
            write_capture.normalize_copy(expected, path, write_capture.GLOBAL_RULES, "rc3")
            write_capture.normalize_copy(unexpected, altered, write_capture.GLOBAL_RULES, "rc3")
            with self.assertRaisesRegex(ValueError, "unexpected difference"):
                write_capture.same(expected[3], unexpected[3], "retained rule body")

    def test_even_one_changed_byte_in_the_allowed_rule_hunk_is_refused(self):
        relative = write_capture.GLOBAL_RULES
        path = write_capture.ROOT / write_capture.PACKAGE / relative
        changed = "空结果或exit 0不证明无影响".encode()
        raw = path.read_bytes()
        self.assertIn(changed, raw)
        with self.assertRaisesRegex(ValueError, "reviewed Graft rule hunk differs"):
            write_capture.rule_body(raw.replace(changed, b"unexpected", 1), relative, "rc3")

    def test_released_rule_hunks_leave_pinned_exact_body(self):
        # SHA-256 of the raw bodies after removing the explicit rc.2 hunks
        # from commit d8b2191204e368035fd69544aa74c6600961a2f6. Keep these
        # inert release fixtures available in shallow CI without network.
        released_bodies = {
            "templates/agents/AGENTS.global.md": "aea562d36200e54973bd14a9a96ea5b53c83cce14967943500effad2bb913a83",
            "templates/agents/AGENTS.project.md": "c9ac37f610ed9060b3addde77ca0407b0545c87939b8a6c42d0d4e98044f9783",
            "templates/project/.gitignore": "ce130909829513377f92e9f5985efd164f5db8871bb49bc75bb905456c23c950",
            "templates/skills/sbtd-task/SKILL.md": "bc3990dbf902be4557acbee02c1fb9543d6b1fdb8ae766398d4bf8de5e9354a6",
            "templates/skills/sbtd-task/references/tooling.md": "fb76a98cf4f3a0730bae97d50011692ef1d74c528a3608b2491143b79bd9e2f4",
        }
        self.assertEqual(released_bodies.keys(), write_capture.TEMPLATE_EDITS.keys())
        for relative, expected in released_bodies.items():
            with self.subTest(relative=relative):
                current = (write_capture.ROOT / write_capture.PACKAGE / relative).read_bytes()
                self.assertEqual(write_capture.digest(write_capture.rule_body(current, relative, "rc3")), expected)