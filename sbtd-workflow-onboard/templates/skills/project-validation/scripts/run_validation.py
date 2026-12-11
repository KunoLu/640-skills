"""Run one non-interactive validation command with bounded terminal output."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import deque
from contextlib import suppress
from pathlib import Path

CASE = re.compile(r"^(?:FAIL(?:ED)?[: ]|ERROR[: ]|not ok |✖ |\d+\) \[)")
UNITTEST_FOOTER = re.compile(r"^FAILED \((?:failures|errors|skipped|expected failures|unexpected successes)=")
STACK = re.compile(r'^Traceback \(|^File ".+", line \d+|^at ')
EXCEPTION = re.compile(
    r'^E\s+|^(?:\S+:\d+: )?[\w.]*?(?:Error|Exception|Failure)(?::|$)'
)
ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def save_failure(raw_path: Path):
    cases: deque[str] = deque(maxlen=6)
    exceptions: deque[str] = deque(maxlen=2)
    frames: list[str] = []
    log_path = raw_path.with_suffix(".log")
    log = None
    try:
        with (
            open(
                log_path, "x", encoding="utf-8", newline="\n",
                opener=lambda path, flags: os.open(path, flags, 0o600),
            ) as log,
            raw_path.open(encoding="utf-8", errors="backslashreplace") as source,
        ):
            start_of_line = True
            while chunk := source.readline(4096):
                log.write(chunk)
                if start_of_line:
                    text = ANSI_CSI.sub("", chunk).strip()
                    if CASE.match(text) and not UNITTEST_FOOTER.match(text):
                        matches = cases
                    elif EXCEPTION.match(text):
                        matches = exceptions
                    elif len(frames) < 4 and STACK.match(text):
                        matches = frames
                    else:
                        matches = None
                    if matches is not None:
                        excerpt = "".join(char if char.isprintable() else " " for char in text[:200])
                        matches.append(excerpt + ("…" if len(text) > 200 else ""))
                start_of_line = chunk.endswith("\n")
    except OSError:
        if log is not None:
            with suppress(OSError):
                log_path.unlink()
        raise
    return log_path, cases, [*exceptions, *frames]


def main() -> int:
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-dir", required=True, type=Path, help="existing private log directory")
    parser.add_argument("command", nargs=argparse.REMAINDER, metavar="-- COMMAND [ARG ...]")
    args = parser.parse_args()
    if len(args.command) < 2 or args.command[0] != "--":
        parser.error("pass a command after --")
    command = args.command[1:]
    log_dir = args.log_dir.absolute()
    launch_error = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=log_dir, prefix="validation-", suffix=".raw", delete=False
        ) as capture:
            raw_path = Path(capture.name)
            try:
                if os.name == "nt":
                    executable = shutil.which(command[0])
                    if executable is None:
                        raise FileNotFoundError(command[0])
                    if Path(executable).suffix.lower() in {".bat", ".cmd"}:
                        raise OSError("use a native executable, not a Windows batch file")
                    command[0] = str(Path(executable).absolute())
                code = subprocess.run(
                    command, stdin=subprocess.DEVNULL, stdout=capture, stderr=subprocess.STDOUT,
                    check=False,
                ).returncode
            except OSError as exc:
                launch_error = "Could not start validation: " + str(exc)
                capture.write((launch_error + "\n").encode("utf-8", errors="backslashreplace"))
                code = 127
    except OSError as exc:
        print(f"Could not capture validation output: {exc}", file=sys.stderr)
        return 1

    log_path = raw_path
    cases, stack = (), ()
    if code:
        try:
            log_path, cases, stack = save_failure(raw_path)
        except OSError as exc:
            print(f"Could not normalize validation log: {exc}", file=sys.stderr)
    if not code or log_path != raw_path:
        try:
            raw_path.unlink()
        except OSError as exc:
            print(f"Could not remove private raw capture: {exc}", file=sys.stderr)
            if not code:
                return 1
    if not code:
        print("Validation passed.")
        return 0

    print(f"Validation failed (exit {code}).", file=sys.stderr)
    if launch_error:
        print(launch_error[:200], file=sys.stderr)
    if cases:
        print("Failed cases:", *cases, sep="\n", file=sys.stderr)
    if stack:
        print("Core stack:", *stack, sep="\n", file=sys.stderr)
    label = "Raw log" if log_path == raw_path else "Full log"
    print(f"{label}: {log_path}", file=sys.stderr)
    if code < 0:
        return 128 - code
    # Windows reports a DWORD; SystemExit takes a signed C long.
    if os.name == "nt" and code > 0x7FFFFFFF:
        return code - 0x100000000
    return code


if __name__ == "__main__":
    raise SystemExit(main())
