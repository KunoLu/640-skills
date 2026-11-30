import hashlib
import json
import os
import shutil
import subprocess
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

    def test_tagged_rule_hunks_leave_the_same_exact_body(self):
        git = shutil.which("git", path=os.defpath)
        if git is None:
            self.skipTest("local release fixture needs Git")
        try:
            write_capture.local_git(git, "cat-file", "-e", f"{write_capture.RC2}^{{commit}}")
        except subprocess.CalledProcessError:
            self.skipTest("local release commit unavailable in shallow checkout")
        for relative in write_capture.TEMPLATE_EDITS:
            with self.subTest(relative=relative):
                released = write_capture.local_git(git, "show", f"{write_capture.RC2}:{write_capture.PACKAGE}/{relative}")
                current = (write_capture.ROOT / write_capture.PACKAGE / relative).read_bytes()
                self.assertEqual(write_capture.rule_body(released, relative, "rc2"),
                                 write_capture.rule_body(current, relative, "rc3"))