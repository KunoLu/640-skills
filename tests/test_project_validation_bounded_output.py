from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNNER = (
    Path(__file__).resolve().parents[1]
    / "sbtd-workflow-onboard/templates/skills/project-validation/scripts/run_validation.py"
)


class BoundedValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        sandbox = tempfile.TemporaryDirectory(prefix="sbtd-validation-")
        self.addCleanup(sandbox.cleanup)
        self.logs = Path(sandbox.name) / "logs with spaces"
        self.logs.mkdir(mode=0o700)

    def run_validation(
        self, *command: str, io_encoding: str = "utf-8",
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(RUNNER), "--log-dir", str(self.logs), "--", *command],
            check=False, capture_output=True, encoding="utf-8", timeout=10,
            env={
                **os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": io_encoding,
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )

    def test_success_keeps_native_artifact_but_not_noisy_capture(self) -> None:
        report = self.logs.parent / "native result.txt"
        result = self.run_validation(
            sys.executable, "-B", "-c",
            "from pathlib import Path; import sys; "
            "Path(sys.argv[1]).write_text(sys.argv[2], encoding='utf-8', newline='\\n'); "
            "print('stdout' * 100_000); print('stderr' * 100_000, file=sys.stderr)",
            str(report), "verbatim argument & no shell",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Validation passed.\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(list(self.logs.iterdir()), [])
        self.assertEqual(report.read_bytes(), b"verbatim argument & no shell")

    def test_failure_keeps_all_output_but_only_prints_case_stack_and_log_path(self) -> None:
        case = "\x1b[31mFAIL: test_checkout\x1b[0m\r\n"
        stack = (
            'Traceback (most recent call last):\r\n  File "checkout.py", line 42, in test_checkout\r\n'
            "AssertionError: 金额不一致\r\n"
        )
        payload = self.logs.parent / "fixture.py"
        payload.write_text(
            "import sys\n"
            "noise = b'runner noise ' * 60_000 + b'\\r\\n'\n"
            f"sys.stdout.buffer.write(noise + {case.encode()!r})\n"
            "sys.stdout.buffer.flush()\n"
            f"sys.stderr.buffer.write({stack.encode()!r} + noise + b'stderr end\\r\\n')\n"
            "raise SystemExit(7)\n",
            encoding="utf-8", newline="\n",
        )
        result = self.run_validation(sys.executable, "-B", str(payload))
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("FAIL: test_checkout", result.stderr)
        self.assertIn('File "checkout.py", line 42', result.stderr)
        self.assertIn("AssertionError: 金额不一致", result.stderr)
        self.assertNotIn("\x1b", result.stderr)
        self.assertNotIn("stderr end", result.stderr)
        self.assertLess(len(result.stderr), 800)
        (log,) = self.logs.iterdir()
        self.assertIn(str(log), result.stderr)
        noise = "runner noise " * 60_000 + "\r\n"
        expected = noise + case + stack + noise + "stderr end\r\n"
        self.assertEqual(log.read_bytes(), expected.replace("\r\n", "\n").encode())
        if os.name == "posix":
            self.assertEqual(log.stat().st_mode & 0o077, 0)

    def test_exception_survives_a_long_stack_with_ascii_stdio_config(self) -> None:
        result = self.run_validation(
            sys.executable, "-B", "-c",
            "import sys; sys.stdout.buffer.write('Error: 金额不一致\\n'.encode('utf-8')); "
            "sys.stdout.buffer.write(b''.join(f'    at checkout.js:{n}:1\\n'.encode() for n in range(10))); "
            "raise SystemExit(3)",
            io_encoding="ascii",
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("Error: 金额不一致", result.stderr)
        self.assertIn("at checkout.js:0:1", result.stderr)
        self.assertNotIn("at checkout.js:9:1", result.stderr)
        (log,) = self.logs.iterdir()
        self.assertIn("at checkout.js:9:1", log.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "Windows native exit statuses")
    def test_preserves_unsigned_windows_exit_status(self) -> None:
        result = self.run_validation(
            sys.executable, "-B", "-c", "import os; os._exit(-1073741819)",
        )
        self.assertEqual(result.returncode, 0xC0000005, result.stderr)
        self.assertIn("Validation failed (exit 3221225477).", result.stderr)

    def test_many_long_failures_are_bounded_and_previous_logs_are_preserved(self) -> None:
        old = self.logs / "validation-old.log"
        old.write_text("previous failure\n", encoding="utf-8", newline="\n")
        result = self.run_validation(
            sys.executable, "-B", "-c",
            "for i in range(300): print(f'FAILED test_checkout_{i}: ' + 'x' * 9000)\n"
            "print('FAILED (failures=300)'); raise SystemExit(1)",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        excerpts = result.stderr.splitlines()[2:-1]
        self.assertEqual(len(excerpts), 6)
        self.assertEqual(
            [line.split(":")[0] for line in excerpts],
            [f"FAILED test_checkout_{i}" for i in range(294, 300)],
        )
        self.assertTrue(all(len(line) <= 201 for line in excerpts))
        self.assertEqual(old.read_bytes(), b"previous failure\n")
        (log,) = set(self.logs.iterdir()) - {old}
        self.assertIn(str(log), result.stderr)
        self.assertEqual(log.read_bytes().count(b"FAILED test_checkout_"), 300)

    @unittest.skipUnless(os.name == "posix", "POSIX directory write permissions")
    def test_log_conversion_failure_preserves_raw_capture_and_exit_status(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can still write to a read-only log directory")
        self.addCleanup(self.logs.chmod, 0o700)
        result = self.run_validation(
            sys.executable, "-B", "-c",
            "import os, sys; print('FAIL: test_checkout'); "
            "os.chmod(sys.argv[1], 0o500); raise SystemExit(7)",
            str(self.logs),
        )
        self.assertEqual(result.returncode, 7, result.stderr)
        (raw_log,) = self.logs.iterdir()
        self.assertIn(f"Raw log: {raw_log}", result.stderr)
        self.assertEqual(raw_log.read_bytes(), b"FAIL: test_checkout\n")

    def test_missing_command_reports_launch_error_with_log(self) -> None:
        result = self.run_validation(str(self.logs.parent / "missing validation command"))
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertIn("Could not start validation", result.stderr)
        (log,) = self.logs.iterdir()
        self.assertIn(str(log), result.stderr)
        self.assertIn("missing validation command", log.read_text(encoding="utf-8"))
