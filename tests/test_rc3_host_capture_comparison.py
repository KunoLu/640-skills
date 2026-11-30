import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import compare_rc3_host_captures as read_capture
from tests import compare_rc3_write_captures as write_capture


class ReadOnlyCaptureComparisonTests(unittest.TestCase):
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