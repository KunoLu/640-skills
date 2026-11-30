"""Compare isolated POSIX Codex/OMP check and plan captures at the same fixture paths.

Use 'record' under an isolated HOME with the selected package at a fixed path,
then 'compare' with both independently measured inventory baselines. Preserve
stdout verbatim beside the invocation and its digest. No host model is run.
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


def fixture_state(roots: tuple[Path, ...], fixture: Path) -> str:
    """Hash final fixture paths, contents, ownership and mode without following links."""
    digest = hashlib.sha256()
    pending = list(roots)
    while pending:
        path = pending.pop()
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            value = os.readlink(path)
        elif stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
            value = None
        elif stat.S_ISREG(info.st_mode):
            value = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            raise ValueError(f"unsupported capture fixture entry: {path.relative_to(fixture)}")
        row = [path.relative_to(fixture).as_posix(), info.st_mode, info.st_uid, info.st_gid, value]
        digest.update(json.dumps(row, ensure_ascii=True).encode("ascii") + b"\n")
    return digest.hexdigest()


def record(directory: Path, version: str, cli: Path, project: Path, skills: Path) -> None:
    if os.name != "posix":
        raise ValueError("read-only host parity captures currently support POSIX only")
    output = directory.resolve(strict=True)
    package = cli.resolve(strict=True).parents[1]
    if any(package.samefile(parent) for parent in (output, *output.parents)):
        raise ValueError("capture output cannot be inside the package being measured")
    fixture = output.parent
    home = (fixture / "home").resolve(strict=True)
    temporary = (fixture / "tmp").resolve(strict=True)
    if not all(path.resolve(strict=True).is_relative_to(fixture) for path in (home, temporary, cli, project, skills)):
        raise ValueError("all selected capture paths must be inside the same private fixture")
    roots = tuple(sorted({p.resolve(strict=True) for p in (home, temporary, project, skills)}))
    roots = tuple(p for p in roots if not any(parent in roots for parent in p.parents))
    if any(output.is_relative_to(p) or p.is_relative_to(output) for p in roots):
        raise ValueError("capture output must be separate from the measured fixture")
    environment = dict(
        HOME=str(home), USERPROFILE=str(home), PATH="/usr/bin:/bin", TEMP=str(temporary), TMPDIR=str(temporary),
        TMP=str(temporary), CODEX_HOME=str(home / ".codex"), XDG_CONFIG_HOME=str(home / ".config"),
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, DO_NOT_TRACK="1", DNT="1",
        PYTHONDONTWRITEBYTECODE="1", NODE_DISABLE_COMPILE_CACHE="1",
    )
    for host in ("codex", "omp"):
        for action in ("check", "plan"):
            argv = [sys.executable, "-B", "-X", "utf8", str(cli.resolve()), action, "--platform", host,
                    "--projects-root", str(project.resolve()), "--global-skills-dir",
                    str(skills.resolve()), "--json"]
            before = fixture_state(roots, fixture)
            completed = subprocess.run(argv, cwd=fixture, env=environment, stdout=subprocess.PIPE, check=True)
            after = fixture_state(roots, fixture)
            stem = directory / f"{version}-{host}-{action}"
            with stem.with_suffix(".json").open("xb") as stream:
                stream.write(completed.stdout)
            with stem.with_suffix(".argv.json").open("x", encoding="utf-8") as stream:
                json.dump({"argv": argv, "sha256": hashlib.sha256(completed.stdout).hexdigest(),
                           "fixtureBefore": before, "fixtureAfter": after}, stream)
            if before != after:
                raise ValueError(f"{host} {action}: read-only invocation changed the fixture")


def compare(directory: Path, host: str, action: str, baselines: tuple[str, str]) -> None:
    if os.name != "posix":
        raise ValueError("read-only host parity comparison currently supports POSIX only")
    commands, results, endings, states = [], [], [], []
    for version in ("rc2", "rc3"):
        stem = directory / f"{version}-{host}-{action}"
        raw = stem.with_suffix(".json").read_bytes()
        receipt = json.loads(stem.with_suffix(".argv.json").read_bytes())
        argv = receipt["argv"]
        result = json.loads(raw)
        if result.get("platform") == "Windows":
            raise ValueError("read-only host parity does not support Windows captures")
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
    if commands[0] != commands[1] or endings[0] != endings[1] or states[0] != states[1]:
        raise ValueError("captures differ in invocation, line endings or fixture state")
    old, new = results
    # §7: the optional Graft tool and its wiring plan disappear. The replacement
    # report is additive and must not claim any targets in this empty fixture.
    tool = old.pop("graft")
    if action == "plan":
        old.pop("graftWiring", None)  # rc.2 omits a skipped wiring plan.
    else:
        old.pop("graftWiring")
    if action == "check":
        if old["tools"].count(tool) != 1 or tool["name"] != "graft":
            raise ValueError("unexpected rc.2 tool inventory")
        old["tools"].remove(tool)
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
    before, after = (json.dumps(obj, ensure_ascii=False, indent=2) for obj in (old, new))
    if before != after:
        raise ValueError("\n".join(difflib.unified_diff(
            before.splitlines(), after.splitlines(), "rc.2", "rc.3", lineterm="",
        )))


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
