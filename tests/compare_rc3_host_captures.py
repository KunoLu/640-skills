"""Compare isolated POSIX Codex/OMP check and plan captures at the same fixture paths.

Use 'record' with an isolated fixture containing home/, tmp/, the selected
project and Skills, and a sibling package directory. Write captures to an
existing directory outside the fixture, then 'compare' with independently
measured inventory baselines. No host model is run.
Final-state evidence covers path, bytes (or link text), uid/gid, lstat mode
and native st_flags where exposed by Python (e.g. BSD/macOS). It does not
attest timestamps, extended attributes, ACLs, or reverted transient writes.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

FIXTURE_STATE_SCOPE = "path-content-owner-mode-st_flags-v1"


def fixture_state(fixture: Path, *, exclude: Path | None = None) -> str:
    """Hash the entire writable fixture, not the separate versioned package."""
    digest = hashlib.sha256()
    pending = [fixture]
    while pending:
        path = pending.pop()
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            value = os.readlink(path)
        elif stat.S_ISDIR(info.st_mode):
            pending.extend(sorted((child for child in path.iterdir() if child != exclude), reverse=True))
            value = None
        elif stat.S_ISREG(info.st_mode):
            value = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            raise ValueError(f"unsupported capture fixture entry: {path.relative_to(fixture)}")
        row = [path.relative_to(fixture).as_posix(), info.st_mode, info.st_uid, info.st_gid,
               getattr(info, "st_flags", None), value]
        digest.update(json.dumps(row, ensure_ascii=True).encode("ascii") + b"\n")
    return digest.hexdigest()


def record(directory: Path, version: str, cli: Path, project: Path, skills: Path) -> None:
    if os.name != "posix":
        raise ValueError("read-only host parity captures currently support POSIX only")
    output = directory.resolve(strict=True)
    cli, project, skills = (path.resolve(strict=True) for path in (cli, project, skills))
    package = cli.parents[1]
    fixture = package.parent
    if output.is_relative_to(fixture) or fixture.is_relative_to(output):
        raise ValueError("capture output must be outside the measured fixture")
    home = (fixture / "home").resolve(strict=True)
    temporary = (fixture / "tmp").resolve(strict=True)
    if not all(path != fixture and path.is_relative_to(fixture) and not path.is_relative_to(package)
               for path in (home, temporary, project, skills)):
        raise ValueError("all selected capture paths must be inside the fixture and outside the package")
    package_before = fixture_state(package)
    environment = dict(
        HOME=str(home), USERPROFILE=str(home), PATH="/usr/bin:/bin", TEMP=str(temporary), TMPDIR=str(temporary),
        TMP=str(temporary), CODEX_HOME=str(home / ".codex"), XDG_CONFIG_HOME=str(home / ".config"),
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, DO_NOT_TRACK="1", DNT="1",
        PYTHONDONTWRITEBYTECODE="1", NODE_DISABLE_COMPILE_CACHE="1",
    )
    for host in ("codex", "omp"):
        for action in ("check", "plan"):
            argv = [sys.executable, "-B", "-X", "utf8", str(cli), action, "--platform", host,
                    "--projects-root", str(project), "--global-skills-dir", str(skills), "--json"]
            before = fixture_state(fixture, exclude=package)
            completed = subprocess.run(argv, cwd=fixture, env=environment, capture_output=True, timeout=60)
            after = fixture_state(fixture, exclude=package)
            package_after = fixture_state(package)
            stem = output / f"{version}-{host}-{action}"
            with stem.with_suffix(".json").open("xb") as stream:
                stream.write(completed.stdout)
            with stem.with_suffix(".stderr").open("xb") as stream:
                stream.write(completed.stderr)
            with stem.with_suffix(".argv.json").open("x", encoding="utf-8") as stream:
                json.dump({
                    "argv": argv, "sha256": hashlib.sha256(completed.stdout).hexdigest(),
                    "stderr_sha256": hashlib.sha256(completed.stderr).hexdigest(),
                    "returncode": completed.returncode, "fixture": str(fixture),
                    "fixtureStateScope": FIXTURE_STATE_SCOPE,
                    "fixtureBefore": before, "fixtureAfter": after,
                    "packageBefore": package_before, "packageAfter": package_after,
                }, stream)
            if completed.returncode:
                raise ValueError(f"{host} {action}: CLI exited {completed.returncode}; see raw capture")
            if before != after or package_before != package_after:
                raise ValueError(f"{host} {action}: read-only invocation changed the fixture or package")


def compare(directory: Path, host: str, action: str, baselines: tuple[str, str]) -> None:
    if os.name != "posix":
        raise ValueError("read-only host parity comparison currently supports POSIX only")
    commands, results, endings, states, diagnostics = [], [], [], [], []
    for version in ("rc2", "rc3"):
        stem = directory / f"{version}-{host}-{action}"
        raw = stem.with_suffix(".json").read_bytes()
        receipt = json.loads(stem.with_suffix(".argv.json").read_bytes())
        argv = receipt["argv"]
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError(f"{version} {host} {action}: stdout is not a JSON object")
        if result.get("platform") == "Windows":
            raise ValueError("read-only host parity does not support Windows captures")
        fixture = receipt.get("fixture")
        rc = receipt.get("returncode")
        package_before = receipt.get("packageBefore")
        if (not isinstance(fixture, str) or not Path(fixture).is_absolute()
                or receipt.get("fixtureStateScope") != FIXTURE_STATE_SCOPE
                or not isinstance(argv, list) or len(argv) < 8 or not isinstance(argv[4], str)
                or Path(argv[4]).parents[2:3] != (Path(fixture),) or type(rc) is not int or rc != 0
                or not isinstance(package_before, str) or not re.fullmatch(r"[a-f0-9]{64}", package_before)
                or receipt.get("packageAfter") != package_before):
            raise ValueError(f"{version} {host} {action}: missing or changed whole-fixture capture provenance")
        stderr = stem.with_suffix(".stderr").read_bytes()
        if hashlib.sha256(stderr).hexdigest() != receipt.get("stderr_sha256"):
            raise ValueError(f"{version} {host} {action}: stderr does not match the invocation")
        diagnostics.append(stderr)
        before = receipt.get("fixtureBefore")
        if not isinstance(before, str) or not re.fullmatch(r"[a-f0-9]{64}", before) or receipt.get("fixtureAfter") != before:
            raise ValueError(f"{version} {host} {action}: missing or changed filesystem state")
        states.append(before)
        if hashlib.sha256(raw).hexdigest() != receipt["sha256"] or (
            argv[5:8] != [action, "--platform", host] or result["mode"] != action
        ):
            raise ValueError(f"{version} {host} {action}: stdout does not match the invocation")
        # The producer uses indent=2, literal UTF-8 and one trailing newline.
        # Prove the input representation before deleting the allowlisted fields;
        # parsing alone would discard whitespace, escaping and duplicate keys.
        encoded = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode()
        crlf = raw.endswith(b"\r\n")
        if raw != (encoded.replace(b"\n", b"\r\n") if crlf else encoded):
            raise ValueError(f"{version} {host} {action}: stdout serialization differs")
        commands.append(argv)
        results.append(result)
        endings.append(crlf)
    if commands[0] != commands[1] or endings[0] != endings[1] or states[0] != states[1] or diagnostics[0] != diagnostics[1]:
        raise ValueError("captures differ in invocation, line endings, stderr or fixture state")
    old, new = results
    # §7: the optional Graft tool and its wiring plan disappear. The replacement
    # report is additive and must not claim any targets in this empty fixture.
    tool = old.pop("graft")
    if action == "plan":
        old.pop("graftWiring", None)  # rc.2 omits a skipped wiring plan.
    else:
        old.pop("graftWiring")
    if action == "check":
        matching = [index for index, entry in enumerate(old["tools"])
                    if json.dumps(entry, sort_keys=True) == json.dumps(tool, sort_keys=True)]
        if len(matching) != 1 or tool["name"] != "graft":
            raise ValueError("unexpected rc.2 tool inventory")
        old["tools"].pop(matching[0])
    retirement = new.pop("graftRetirement")
    expected_report = {
        "schema": "sbtd-retirement/1", "status": "reported", "items": [], "errors": [],
        "manual": [
            {"kind": "npm", "path": "<npm root -g>/@nanonets/graft",
             "command": "npm uninstall -g @nanonets/graft"},
            {"kind": "telemetry", "path": "~/.graft/telemetry.json",
             "command": 'rm -i -- "$HOME/.graft/telemetry.json"'},
        ],
        "proof_gap": None, "evidence_descriptor": None, "retiring_launchers": [],
        "mode_scope": "lstat-imode", "blocked": False, "reason": None, "globalEffects": [],
        "targetsToRetire": [], "directoryOverlaps": [], "skipTemplateWrites": [],
        "confirmationId": None,
    }
    if json.dumps(retirement, sort_keys=True) != json.dumps(expected_report, sort_keys=True):
        raise ValueError(f"{host} {action}: unexpected retirement disclosure for empty fixture")
    for capture, expected in zip((old, new), baselines, strict=True):
        # Content alignment hashes package bytes, including the removed runtime.
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", expected):
            raise ValueError("invalid independently supplied inventory baseline")
        if capture["contentAlignment"]["baseline"] != expected:
            raise ValueError("capture does not identify its own package inventory")
        capture["contentAlignment"]["baseline"] = "<verified package inventory>"
    # Dict equality loses output order and treats JSON true as equal to 1.
    before, after = ((json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode() for obj in (old, new))
    if before != after:
        diff = difflib.unified_diff(before.decode().split("\n"), after.decode().split("\n"), "rc.2", "rc.3", lineterm="")
        raise ValueError("\n".join(diff))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("record")
    for name in ("directory", "cli", "project", "skills"):
        capture.add_argument(name, type=Path)
    capture.add_argument("version", choices=("rc2", "rc3"))
    compare_cmd = commands.add_parser("compare")
    compare_cmd.add_argument("directory", type=Path)
    compare_cmd.add_argument("rc2_baseline")
    compare_cmd.add_argument("rc3_baseline")
    args = parser.parse_args()
    if args.command == "record":
        record(args.directory, args.version, args.cli, args.project, args.skills)
    else:
        for host in ("codex", "omp"):
            for action in ("check", "plan"):
                compare(args.directory, host, action, (args.rc2_baseline, args.rc3_baseline))
                print(f"{host} {action}: matched")
