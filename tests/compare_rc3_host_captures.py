"""Compare isolated Codex/OMP check and plan captures at the same fixture paths.

Use 'record' under an isolated HOME with the selected package at a fixed path,
then 'compare' with both independently measured inventory baselines. The record
binds the actual invocation and stdout in one document. No host model is run.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path


def record(directory: Path, version: str, cli: Path, project: Path, skills: Path) -> None:
    for host in ("codex", "omp"):
        for action in ("check", "plan"):
            argv = [sys.executable, "-B", "-X", "utf8", str(cli.resolve()), action, "--platform", host,
                    "--projects-root", str(project.resolve()), "--global-skills-dir",
                    str(skills.resolve()), "--json"]
            completed = subprocess.run(argv, stdout=subprocess.PIPE, check=True)
            document = {"argv": completed.args, "result": json.loads(completed.stdout)}
            with (directory / f"{version}-{host}-{action}.json").open("x", encoding="utf-8") as stream:
                json.dump(document, stream, ensure_ascii=False)


def compare(directory: Path, host: str, action: str, baselines: tuple[str, str]) -> None:
    records = [
        json.loads((directory / f"{version}-{host}-{action}.json").read_bytes())
        for version in ("rc2", "rc3")
    ]
    for row in records:
        argv = row["argv"]
        if argv[5:8] != [action, "--platform", host] or row["result"]["mode"] != action:
            raise ValueError(f"{host} {action}: capture does not match its invocation")
    if records[0]["argv"] != records[1]["argv"]:
        raise ValueError("captures must use the same fixture paths and options")
    old, new = (row["result"] for row in records)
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
        if capture["contentAlignment"].pop("baseline") != expected:
            raise ValueError("capture does not identify its own package inventory")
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
