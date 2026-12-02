"""Run §7 write parity on POSIX: python -B tests/compare_rc3_write_captures.py NEW_DIRECTORY.

Use an interpreter with Onboard's existing requirements (also visible under -I).
The only program put on the fixture PATH is native local Git. No host CLI, Graft,
npm, upstream fetch, deployment, or runtime probe is requested. For kernel-level
network isolation, run the command inside an offline sandbox.
By default the candidate includes tracked and unignored worktree files.
Use --candidate-ref only when the complete candidate is in that Git revision.

Selected-host upgrade preserves Codex/OMP MCP bytes and writes only rules.
Migration covers each host's owned project routing removal, not deployment.
Released rc.2 requires verified_runtime() before migration deployment; that
path cannot run in this Graft-free fixture.

Each version receives the same absolute paths and starting user tree. Retain raw
commands, stdout, stderr, and measured path/byte/owner/mode/flag inventories. Compare
confirmed write responses, authorization inputs, user trees, and private originals.
Each apply uses its own validated plan. Private upgrade evidence is measured
and checked against its allowed artifact paths, not compared as equal
protocols. No live-host or Windows ACL claims.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "sbtd-workflow-onboard"
RC2 = "d8b2191204e368035fd69544aa74c6600961a2f6"
RC2_PACKAGE_TREE = "ee258029333a234543f127ad1db55c8b72245db9"
GLOBAL_RULES = "templates/agents/AGENTS.global.md"
PROJECT_RULES = "templates/agents/AGENTS.project.md"
PROJECT_IGNORE = "templates/project/.gitignore"
TASK_RULES = "templates/skills/sbtd-task/SKILL.md"
TASK_TOOLING = "templates/skills/sbtd-task/references/tooling.md"
HOST_CONFIGS = {"codex": (".codex", "config.toml"), "omp": (".omp", "agent/mcp.json")}
# rc.2 migration matches these paths by platform prefix and template hash.
LEGACY_AGENTS = {
    "codex": ("codex", ".codex/agents/trellis-implement.toml", b'name = "trellis-implement"\n'),
    "omp": ("oh-my-pi", ".omp/agents/trellis-implement.md", b"# Generated OMP Trellis agent.\n"),
}
MANUAL_RETIREMENT = [
    {"kind": "npm", "path": "<npm root -g>/@nanonets/graft", "command": "npm uninstall -g @nanonets/graft"},
    {"kind": "telemetry", "path": "~/.graft/telemetry.json", "command": 'rm -i -- "$HOME/.graft/telemetry.json"'},
]
USER_RULES = b"# Existing operator rules\n"
LEGACY_IDENTITY = b"name=dev01\ninitialized_at=2026-09-01T12:00:00\n"
CASES = [(host, action) for host in ("codex", "omp") for action in ("init", "reset")] + [
    (host, action) for action in ("upgrade", "migration") for host in (None, "codex", "omp")
]

# Exact Graft-to-structural-evidence hunks: v2.2.0-rc.2 to
# 116787985d24e706e6e653b491de23c88b5c2ee4 (after the DNT wording repair).
# Entries are (zero-based start, line count, digest) for rc.2 and rc.3.
TEMPLATE_EDITS = {
    GLOBAL_RULES: (
        ((32, 1, "2d8d0867a23cf89635dddb7c5da602e33fbf1991e2f01d7cead688b800a98c91"),
         (32, 1, "a4d28a46c9e4f32ef6abdc6a1ae8f4b90fd25356fab224a2e45b88b5facc4c75")),
    ),
    PROJECT_RULES: (
        ((48, 1, "d6d1ebd6cf6f742c28eb2cc60393ddc7ea23d391e801d2759c53e6a5b0b1c134"),
         (48, 1, "2e57025e5de5faf7608031430cc5cde4b00ffa389a52a31f7d0d95da3b2db71d")),
    ),
    PROJECT_IGNORE: (
        ((61, 1, "899effa6d3c9c24ec8385903973a3129d7e89e6214cb10dc5949b66bcaa0c254"),
         (61, 1, "e50f33fbcf1bb60fa2f4df6dadd602114b5a500660da56c37bfeca73563e8631")),
    ),
    TASK_RULES: (
        ((45, 1, "e763acc07baabd0e4cb3bef109d174be93c352c9612adc0ea0b3cbd02f1b7c97"),
         (45, 1, "07267b76f5f3bfa08a83dddd43fa938caa7d5db346ce1305dfff7860e18acb4e")),
    ),
    TASK_TOOLING: (
        ((22, 13, "bc8676d9ba96c83311f8fde851c344c21970cbf75d0192ed261cfe3721237f53"),
         (22, 11, "d000f7350fa56446f7f0c349925c769a396b5298faa6213e8460362e9f053245")),
        ((65, 1, "ac4ed771b21f37a93179ce5a5debe5b8f1676effc8378c69e6ab1fa1cfd4945a"),
         (63, 1, "3806eb415cd3e017e9ed69dd5cf37a02a83303f09773de9ab1524990cd37938b")),
    ),
}


def encode(value, *, canonical=False, indent=None):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=indent,
                      sort_keys=canonical, separators=(",", ":") if canonical else None).encode("utf-8")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def same(old, new, label, *, canonical=False, indent=2):
    before, after = (encode(value, canonical=canonical, indent=indent) + b"\n" for value in (old, new))
    if before != after:
        diff = difflib.unified_diff(*(encode(value, canonical=canonical, indent=2).decode().split("\n")
                                      for value in (old, new)), "rc.2", "rc.3", lineterm="")
        raise ValueError(f"{label}: unexpected difference\n" + "\n".join(diff))


def file_row(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode), f"unexpected fixture entry: {path}")
    return [info.st_mode, info.st_uid, info.st_gid, digest(path.read_bytes()) if stat.S_ISREG(info.st_mode) else None,
            getattr(info, "st_flags", 0)]


def tree(root):
    rows = {}
    pending = [root]
    while pending:
        path = pending.pop()
        row = file_row(path)
        rows[path.relative_to(root).as_posix()] = row
        if stat.S_ISDIR(row[0]):
            pending.extend(path.iterdir())
    return dict(sorted(rows.items()))


def user_tree(work, *private):
    # Section the inventory by top-level entry, including paths that did not
    # exist at seed time. Only exact separately checked evidence roots are skipped.
    return {".": file_row(work), **{
        path.name: tree(path) for path in sorted(work.iterdir()) if path not in private
    }}


def private_tree(root, files, *, subtrees=()):
    """Refuse even unknown additions inside a private evidence directory."""
    expected = {"."}
    for path in (*files, *(path for path, _ in subtrees)):
        relative = path.relative_to(root)
        expected.add(relative.as_posix())
        expected.update(parent.as_posix() for parent in relative.parents)
    for path, contents in subtrees:
        prefix = path.relative_to(root)
        expected.update((prefix / child).as_posix() for child in contents)
    actual = tree(root)
    require(set(actual) == expected, f"{root.name}: unexpected private evidence entries: {sorted(set(actual) ^ expected)}")
    require(all(stat.S_ISREG(actual[path.relative_to(root).as_posix()][0]) for path in files),
            f"{root.name}: a private evidence file is not regular")


def require_untouched_sections(before, after, *changed):
    require({key: value for key, value in before.items() if key not in changed} ==
            {key: value for key, value in after.items() if key not in changed},
            "unexpected write outside the selected fixture targets")


def timestamp(value, window):
    parsed = dt.datetime.fromisoformat(value)
    require(parsed.utcoffset() is not None and window[0] <= parsed <= window[1], "timestamp outside its CLI invocation")
    return parsed


def capture(out, name, argv, *, work, env, canonical=False, indent=None):
    require(out.resolve() == out and not out.is_relative_to(work) and not work.is_relative_to(out),
            "capture output must be outside the measured fixture")
    outputs = [out / f"{name}{suffix}" for suffix in (".json", ".stderr", ".argv.json")]
    require(not any(os.path.lexists(path) for path in outputs), "capture output already exists")
    started = dt.datetime.now(dt.timezone.utc)
    result = subprocess.run(argv, cwd=work, env=env, capture_output=True, timeout=60, umask=0o022)
    finished = dt.datetime.now(dt.timezone.utc)
    write(outputs[0], result.stdout)
    write(outputs[1], result.stderr)
    write(outputs[2], encode({
        "argv": argv, "cwd": str(work), "returncode": result.returncode,
        "started_at": started.isoformat(), "finished_at": finished.isoformat(),
        "stdout_sha256": digest(result.stdout), "stderr_sha256": digest(result.stderr),
    }, indent=2) + b"\n")
    require(result.returncode == 0 and result.stderr == b"", f"{out.name}/{name}: {result.returncode}; see raw captures")
    body = json.loads(result.stdout)
    require(type(body) is dict and encode(body, canonical=canonical, indent=indent) + b"\n" == result.stdout,
            f"{out.name}/{name}: stdout is not the exact single JSON representation")
    return body, (started, finished)


def sealed(document, key):
    identity = document[key]
    require(identity == digest(encode(document["payload"], canonical=True)), f"{key} does not identify its payload")
    return identity


def write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)
    return path


def seed(work, host, action, released_ignore, git, env):
    for name in ("home", "project", "skills", "tmp", "vault", "evidence"):
        (work / name).mkdir(mode=0o700, parents=True)
    home = work / "home"
    write(home / ".codex/config.toml", b'[mcp_servers.foreign]\ncommand = "inert-parity-tool"\n')
    write(home / ".omp/agent/mcp.json", b'{"mcpServers":{"foreign":{"command":"inert-parity-tool"}}}\n')
    write(work / "project/AGENTS.md", USER_RULES).chmod(0o640)
    write(work / "home/.codex/AGENTS.md", USER_RULES).chmod(0o600)
    if action in ("init", "reset"):
        subprocess.run([git, "init", "--quiet", "--template=", "--initial-branch=fixture", work / "project"],
                       env=env, check=True, capture_output=True, timeout=10, umask=0o022)
        write(home / ".omp/agent/AGENTS.md", USER_RULES).chmod(0o640)
        write(work / "skills/seo-geo/SKILL.md", b"---\nname: seo-geo\n---\n\nOperator content.\n")
        if action == "reset":
            write(work / "project/.gitignore", released_ignore).chmod(0o640)
    if action == "upgrade" and host == "omp":
        write(home / ".omp/agent/AGENTS.md", USER_RULES).chmod(0o640)
        # An OMP native sidecar exercises discovery beyond the selected file.
        write(home / ".omp/agent/.mcp.json", b'{"mcpServers":{"alternate":{"command":"inert-alt"}}}\n').chmod(0o640)
    if action == "migration":
        legacy = work / "project/.trellis"
        generated = {
            ".trellis/workflow.md": b"# generated workflow\n", ".trellis/config.yaml": b"workflow: native\n",
            ".trellis/scripts/task.py": b"# inert generated legacy entrypoint\n",
            ".trellis/agents/implement.md": b"# generated agent\n",
        }
        if host is not None:
            _, relative, raw = LEGACY_AGENTS[host]
            generated[relative] = raw
        for path, raw in generated.items():
            write(work / "project" / path, raw)
        write(legacy / ".template-hashes.json", encode({"__version": 2, "hashes": {
            name: digest(raw) for name, raw in generated.items()
        }}, canonical=True))
        write(legacy / ".version", b"0.6.17\n")
        write(legacy / ".developer", LEGACY_IDENTITY).chmod(0o600)
        write(work / "project/.gitignore", b".trellis/\n.gitnexus/\n").chmod(0o640)


def absent_graft(document, cli, *, check=False):
    tool = document.pop("graft")
    same(tool, {
        "name": "graft", "category": "cli", "installed": False, "path": None, "version": None,
        "globalInstall": f'python "{cli}" install-graft --yes', "projectInstall": None, "optional": True,
        "advice": "Install the pinned Graft CLI with the managed install-graft flow after explicit confirmation; it fetches the frozen @nanonets/graft@0.29.0 tarball, verifies its integrity, and disables anonymous telemetry.",
        "packagePresent": False, "packageVersion": None, "identity": None, "status": "not-available",
        "reason": "no graft executable or package found",
        "nextStep": "Ask for confirmation, then run the managed install-graft flow to install the pinned @nanonets/graft@0.29.0.",
        "pinnedVersion": "0.29.0", "node": {"path": None, "version": None, "compatible": None},
    }, "rc.2 absent Graft runtime")
    if check:
        require(document["tools"].count(tool) == 1, "rc.2 nested tool inventory does not match its Graft field")
        document["tools"].remove(tool)


def rule_body(raw, relative, version):
    """Return the non-allowlisted bytes after checking the exact versioned hunks."""
    lines = raw.splitlines(keepends=True)
    side = ("rc2", "rc3").index(version)
    for pair in reversed(TEMPLATE_EDITS[relative]):
        start, count, expected = pair[side]
        require(digest(b"".join(lines[start:start + count])) == expected,
                f"{version} {relative}: reviewed Graft rule hunk differs")
        del lines[start:start + count]
    return b"".join(lines)


def normalize_copy(row, source, relative, version):
    raw = source.read_bytes()
    require(row[3] == digest(raw), f"{relative} does not match its versioned template")
    row[3] = digest(rule_body(raw, relative, version))


def verify_installed_payload(skills, source):
    """Check every installed path and metadata row against its own source."""
    prefix = PACKAGE + "/"
    installed = {("." if key == PACKAGE else key.removeprefix(prefix)): value for key, value in skills.items()
                 if key == PACKAGE or key.startswith(prefix)}
    same(source, installed, "installed Onboard does not equal its independently inventoried source", canonical=True)
    return installed


def installed_delta(old, new, old_source, new_source):
    """Account for each installed difference at an exact authorized source path."""
    prefix = PACKAGE + "/"
    for relative in sorted(old_source.keys() | new_source.keys()):
        source_before, source_after = old_source.get(relative), new_source.get(relative)
        if source_before == source_after:
            continue
        path = PACKAGE if relative == "." else prefix + relative
        require(old.get(path) == source_before and new.get(path) == source_after,
                f"installed difference does not match its source delta: {path}")
        if source_before is not None and source_after is not None:
            same(source_before[:3] + source_before[4:], source_after[:3] + source_after[4:],
                 f"retained package path type, mode, owner and BSD flags: {path}")
        # Keep the verified change explicit in the two compared inventories,
        # including which exact source path and states explain it.
        bound = ["<versioned source>", source_before, source_after]
        old[path] = bound
        new[path] = bound
    # Added and removed paths were inserted at the end of different inventories.
    for inventory in (old, new):
        ordered = sorted(inventory.items())
        inventory.clear()
        inventory.update(ordered)


def setup_write(run, work, package, source, measured, version, host, action, before, released_ignore):
    skills = work / "skills"
    body, window = run(action, [action, "--platform", host, "--projects-root", str(work / "project"),
                                "--global-skills-dir", str(skills), "--yes", "--json"], indent=2)
    require(body["mode"] == action, "wrong install mode in stdout")
    require(body["unverifiedChecks"] == [], "install did not verify the resulting Git ignore rules")
    post = body["requiredExternalInstall"]["postCheck"]
    baseline = measured["baseline"]["baseline_id"]
    for report in (body, post):
        require(report["contentAlignment"]["baseline"] == baseline, "install referenced an unmeasured package baseline")
        report["contentAlignment"]["baseline"] = "<measured package baseline>"
    if version == "rc2":
        absent_graft(body, package / "scripts/onboard.py")
        absent_graft(post, package / "scripts/onboard.py", check=True)
        same(body.pop("graftWiring"), {
            "status": "not-available", "reason": "the pinned native Graft installation must be available before deployment",
            "nextStep": "Continue with source/LSP; install the pinned Graft only after separate confirmation.", "hooks": "not-installed",
        }, "rc.2 did not take the runtime-unavailable branch")
    elif action == "reset":
        catalog = json.loads((package / "catalog.json").read_bytes())
        names = {row["id"].removeprefix("skill:") for row in catalog["entries"]
                 if row["kind"] in {"bundled-skill", "external-skill"}}
        names.update(("diagnose", "write-a-skill", "writing-great-skills", "to-prd", "to-issues"))
        expected = {
            "schema": "sbtd-retirement/1", "status": "reported", "items": [], "errors": [],
            "manual": MANUAL_RETIREMENT,
            "proof_gap": None, "evidence_descriptor": None,
            "retiring_launchers": [str(skills / PACKAGE / "scripts/sbtd_graft_entry.py")], "mode_scope": "lstat-imode",
            "replacement_roots": [str(skills / name) for name in sorted(names)],
            "blocked": False, "reason": None, "globalEffects": [], "targetsToRetire": [], "directoryOverlaps": [],
            "skipTemplateWrites": [], "confirmationId": None,
        }
        require(encode(body.pop("graftRetirement"), canonical=True) == encode(expected, canonical=True),
                "rc.3 reset reported unexpected retirement in a Graft-free input; see raw stdout")

    after = user_tree(work)
    raw_after = encode(after, indent=2)
    require_untouched_sections(before, after, "home", "project", "skills")
    expected_backups = {}
    for domain, relative, template in (
        ("home", ".codex/AGENTS.md", GLOBAL_RULES), ("home", ".omp/agent/AGENTS.md", GLOBAL_RULES),
        ("project", "AGENTS.md", PROJECT_RULES),
    ):
        normalize_copy(after[domain][relative], package / template, template, version)
        target = work / domain / relative
        backup = Path(next(row["backup"] for row in body["backups"] if row["target"] == str(target)))
        require(backup in {target.with_name(f"{target.name}.{date.date()}-1") for date in window},
                "install backup does not bind to the target and invocation date")
        key = backup.relative_to(work / domain).as_posix()
        require(after[domain].pop(key) == before[domain][relative], f"original bytes or mode changed: {target}")
        canonical = f"{relative}.<invocation-date>-1"
        after[domain][canonical] = before[domain][relative]
        expected_backups[str(target)] = (str(backup), str(work / domain / canonical))
    require(len(body["backups"]) == len(expected_backups), "unexpected install backup rows")
    for record in [*body["backups"], *(row for row in body["operationResults"] if "backup" in row)]:
        actual, canonical = expected_backups[record["target"]]
        require(record["backup"] == actual, "an install result references the wrong original")
        record["backup"] = canonical
    require((work / "home/.codex/config.toml").is_file() and all(
        before["home"][name] == after["home"][name] for name in (".codex/config.toml", ".omp/agent/mcp.json")
    ), "ordinary install modified an unrelated registration")
    if action == "reset":
        require((work / "project/.gitignore").read_bytes() == released_ignore and
                after["project"][".gitignore"] == before["project"][".gitignore"], "reset rewrote an aligned rc.2 ignore file")
    else:
        normalize_copy(after["project"][".gitignore"], package / PROJECT_IGNORE, PROJECT_IGNORE, version)
        require(after["skills"]["seo-geo/SKILL.md"] == before["skills"]["seo-geo/SKILL.md"], "init replaced a valid custom Skill")
    if action == "reset":
        require(after["skills"]["seo-geo/SKILL.md"] == file_row(package / "templates/skills/seo-geo/SKILL.md"),
                "reset did not replace the valid custom Skill")
    for relative in (TASK_RULES, TASK_TOOLING):
        installed_name = relative.removeprefix("templates/skills/")
        normalize_copy(after["skills"][installed_name], package / relative, relative, version)
    verify_installed_payload(after["skills"], source)
    return body, after, raw_after, {}


def selected_upgrade_scope(work, package, host):
    directory, name = HOST_CONFIGS[host]
    config_home = work / "home" / directory
    config = config_home / name
    # The tag's renderer accepts absolute paths without running a runtime.
    # Preserve the existing config; don't authorize the rendered Graft bytes.
    runtime = {name: str(work / "unavailable-runtime" / name) for name in ("python", "node", "cli")}
    return {
        "id": f"fixture-{host}", "platform": host, "config_home": str(config_home), "config": str(config),
        "skills_roots": [], "runtime": runtime, "project_roots": [str(work / "project")],
        # rc.2 needs exact package and launcher identity when no Skills root changes.
        "onboard_root": str(package),
    }


def rc2_preserved_mcp(resources, package, host, baseline, work, before):
    index = next(index for index, row in enumerate(resources) if row["target"] == host["config"])
    resource = resources.pop(index)
    config = Path(host["config"])
    state = {"type": "file", "checksum": before["home"][config.relative_to(work / "home").as_posix()][3]}
    launcher = str(package / "scripts/sbtd_graft_entry.py")
    launcher_state = {"type": "file", "checksum": digest(Path(launcher).read_bytes())}
    runtime = host["runtime"]
    managed = {
        "command": runtime["python"], "args": ["-E", "-s", launcher, "mcp", "--node", runtime["node"], "--entry", runtime["cli"]],
        "env": {"DO_NOT_TRACK": "1", "DNT": "1"},
    }
    effective_inputs = []
    if host["platform"] == "omp":
        # rc.2 discover_omp_sources seals these inputs even when they are absent.
        managed["type"] = "stdio"
        agent, omp = config.parent, Path(host["config_home"])
        project = work / "project"
        inputs = [
            omp / "plugins/installed_plugins.json", work / "home/.claude/plugins/installed_plugins.json",
            *(agent / name for name in ("config.yml", "config.yaml", ".env", "settings.json", ".mcp.json")),
            *(project / name for name in (
                ".omp/config.yml", ".omp/config.yaml", ".omp/settings.json", ".claude/settings.json",
                ".codex/config.toml", ".claude/.mcp.json", ".claude/mcp.json", ".omp/mcp.json", ".omp/.mcp.json",
            )),
        ]
        alternate = (agent / ".mcp.json").relative_to(work / "home").as_posix()
        effective_inputs = [
            {"path": str(path), "state": (
                {"type": "file", "checksum": before["home"][alternate][3]}
                if path == agent / ".mcp.json" else {"type": "absent", "checksum": None}
            )}
            for path in sorted(inputs)
        ]
    resource_id = digest(encode(["upgrade-host", host["config"]], canonical=True))
    expected = {
        "id": resource_id, "kind": "mcp", "target": host["config"],
        "source": {"path": launcher, "state": None},
        "host": {key: host[key] for key in ("id", "platform", "config_home", "config", "project_roots", "onboard_root")},
        "before": state, "desired": None, "classification": "unknown-drift", "decision": "preserve",
        "details": {
            "package_root": str(package), "launcher": {"path": launcher, "state": launcher_state, "desired": launcher_state},
            "launcher_source": {"path": launcher, "state": launcher_state}, "runtime": runtime,
            "onboard_payload_digest": baseline["source"]["state"]["checksum"],
            "managed_digest": digest(encode(managed, canonical=True)), "before_managed_digest": None,
            "legacy": [], "legacy_discovered": True, "effective_inputs": effective_inputs,
        },
    }
    require(encode(resource, canonical=True) == encode(expected, canonical=True),
            "released preserve plan differs from the exact retired host MCP renderer row")
    return resource_id, state


def normalize_upgrade_states(resource, row, executor, desired, package_checksum):
    # The isolated executor reads canonical plan JSON; fresh snapshots have
    # their own key order. Do not rebuild these objects or share one across them.
    for name, state in (
        ("plan source state", resource["source"]["state"]),
        ("plan desired", resource["desired"]),
        *((name, row[name]) for name in ("desired", "after", "mechanical_after")),
    ):
        require(state == desired, f"upgrade {name} differs from the live template goal")
        state["checksum"] = "<measured global rules template>"
    package_state = executor["package_state"]
    require(package_state == {"type": "directory", "checksum": package_checksum},
            "upgrade executor package state differs from the measured package")
    package_state["checksum"] = "<measured package>"


def normalize_upgrade_baseline(baseline):
    # Normalize only versioned leaves after the ordered archive-inventory check.
    def normalize_digest(mapping, key, pattern=r"[a-f0-9]{64}"):
        value = mapping[key]
        require(isinstance(value, str) and re.fullmatch(pattern, value) is not None,
                f"invalid measured upgrade baseline {key}")
        mapping[key] = "<measured versioned digest>"

    normalize_digest(baseline, "baseline_id", r"sha256:[a-f0-9]{64}")
    normalize_digest(baseline["source"]["state"], "checksum")
    normalize_digest(baseline["runtime"], "onboard_contracts_schema_sha256")
    for entry in baseline["catalog"]["entries"]:
        entry_id, source = entry["id"], entry["source"]
        if entry_id in ("agent:codex-global", "agent:project", "project:gitignore"):
            normalize_digest(source, "sha256")
        elif entry_id in ("skill:sbtd-workflow-onboard", "skill:sbtd-task"):
            normalize_digest(source, "tree_sha256")
            if entry_id == "skill:sbtd-workflow-onboard":
                count = source["file_count"]
                require(type(count) is int and count >= 0, "invalid measured upgrade package file count")
                source["file_count"] = "<measured package file count>"


def compare_upgrade_evidence(old, new, label, sources):
    # Only this branch can change key membership. Check its ancestors' order
    # and all siblings byte-for-byte, then check every script against its source.
    for field in ("plan", "plan", "payload", "baseline", "runtime", "implementation"):
        same(list(old), list(new), f"{label} parent keys at {field}")
        for key, value in old.items():
            if key != field:
                same(value, new[key], f"{label} {key}")
        old, new = old[field], new[field]
    for version, actual in (("rc2", old), ("rc3", new)):
        expected = {path: row[3] for path, row in sources[version].items()
                    if path.startswith("scripts/") and path.count("/") == 1
                    and path.endswith(".py") and stat.S_ISREG(row[0])}
        same(expected, actual, f"{label} {version} runtime implementation vs measured source")


def upgrade_write(run, work, package, measured, version, host, before):
    vault = work / "vault"
    rules = ".omp/agent/AGENTS.md" if host == "omp" else ".codex/AGENTS.md"
    target = work / "home" / rules
    plan_path = vault / "confirmation.json"
    scope_data = {"schema_version": 1, "agents_targets": [str(target)], "decisions": {str(target): "replace"}}
    selected = selected_upgrade_scope(work, package, host) if host is not None else None
    if selected is not None:
        scope_data["hosts"] = [selected]
        scope_data["decisions"][selected["config"]] = "preserve"
    expected_scope = encode(scope_data, canonical=True)
    scope = write(work / "scope.json", expected_scope)
    vault_before = file_row(vault)
    plan_before = user_tree(work, vault)
    envelope, _ = run("plan", ["upgrade", "--phase", "plan", "--scope", str(scope), "--backup-root", str(vault),
                               "--output", str(plan_path), "--json"])
    plan = envelope["plan"]
    plan_id = sealed(plan, "plan_id")
    payload = plan["payload"]
    binding = measured["baseline"]
    same(binding, payload["baseline"], "upgrade plan baseline vs measured package")
    require(payload["status"] == "planned" and payload["backup_root"] == str(vault)
            and envelope["plan_path"] == str(plan_path) and plan_path.read_bytes() == encode(plan, canonical=True),
            "upgrade confirmation is not bound to the measured package and saved plan")
    resources = payload["resources"][:]
    preserved_mcp = rc2_preserved_mcp(resources, package, selected, binding, work, before) if selected and version == "rc2" else None
    resource, = resources
    desired = {"type": "file", "checksum": digest((package / GLOBAL_RULES).read_bytes())}
    require((resource["kind"], resource["target"], resource["decision"], resource["desired"]) ==
            ("agents", str(target), "replace", desired), "upgrade plan did not select the sole approved AGENTS write")
    require(user_tree(work, vault) == plan_before and file_row(vault) == vault_before,
            "upgrade plan modified a user or temporary path")
    private_tree(vault, [plan_path])
    body, _ = run("apply", ["upgrade", "--phase", "apply", "--plan", str(plan_path),
                             "--confirm-plan", plan_id, "--yes", "--json"])
    require(scope.read_bytes() == expected_scope, "upgrade changed its private scope input")
    receipt_id = sealed(body, "receipt_id")
    saved = vault / f"upgrade-receipt-{receipt_id}.json"
    receipt = body["payload"]
    require(body["receipt_path"] == str(saved) and saved.read_bytes() == encode(body, canonical=True)
            and receipt["plan_id"] == plan_id and receipt["baseline_id"] == binding["baseline_id"]
            and body["status"] == receipt["status"] == "complete", "upgrade returned an unbound completion receipt")
    # Consume the unmodified on-disk artifacts with this release's own reader.
    # Do not confirm recovery or ask the planner to write its result.
    recovery, _ = run("recovery-plan", [
        "recovery", "--phase", "plan", "--upgrade-plan", str(plan_path),
        "--upgrade-receipt", str(saved), "--json",
    ])
    inverse = recovery["plan"]
    sealed(inverse, "recovery_id")
    require(inverse["payload"]["status"] == "planned" and recovery["plan_path"] is None
            and inverse["payload"]["plan_id"] == plan_id and inverse["payload"]["receipt_id"] == receipt_id
            and inverse["payload"]["upgrade_plan"] == plan and inverse["payload"]["upgrade_receipt"] == body,
            "the native recovery planner did not accept the exact completed upgrade")
    if preserved_mcp is not None:
        resource_id, state = preserved_mcp
        index = next(i for i, row in enumerate(receipt["resources"]) if row["id"] == resource_id)
        same(receipt["resources"].pop(index), {
            "id": resource_id, "kind": "mcp", "target": selected["config"], "decision": "preserve",
            # The isolated executor reads before from canonical plan JSON;
            # after and mechanical_after are fresh, ordered snapshots.
            "result": "preserved", "before": {"checksum": state["checksum"], "type": "file"}, "desired": None, "after": state,
            "mechanical_after": state, "mechanical_before": {"type": "absent", "checksum": None},
            "backup_ref": None, "created_parents": [], "reason": None, "mutated": False,
        }, "released host preserve receipt")
    row, = receipt["resources"]
    require((vault / f"upgrade-plan-{plan_id}.json").read_bytes() == plan_path.read_bytes(),
            "the executor did not save the exact confirmed plan")
    require(row["id"] == resource["id"] and row["target"] == str(target) and row["result"] == "succeeded"
            and row["before"]["checksum"] == before["home"][rules][3], "wrong upgrade result")
    retained = vault / "originals" / plan_id[:16] / digest(row["id"].encode())[:32]
    require(row["backup_ref"] == {"path": str(retained), "state": row["before"]}
            and file_row(retained) == before["home"][rules], "upgrade original bytes or mode changed")
    executor = receipt["executor"]
    package_checksum = binding["source"]["state"]["checksum"]
    require(isinstance(package_checksum, str) and re.fullmatch(r"[a-f0-9]{64}", package_checksum) is not None,
            "invalid measured upgrade package checksum")
    stage = vault / "self" / f"package-{package_checksum}"
    same(executor, {"isolated": True, "runner": str(stage / "scripts/sbtd_upgrade.py"),
                    "package_state": binding["source"]["state"]},
         "upgrade executor binding", canonical=True)
    staged = tree(stage)
    require(staged == tree(package), "staged executor paths, permissions or bytes differ from the measured package")
    intent = vault / "intents" / f"intent-{plan_id[:16]}-{digest(encode(row['id'], canonical=True))[:32]}.json"
    proofs = []
    if version == "rc3":
        expected = {"schema": "sbtd-retirement/1", "purpose": "upgrade", "stop": False,
                    "stop_reason": None, "global_effects": [], "proof_gap": None,
                    "disclosure": "Removing a host configuration entry affects every project that uses this host account. The displayed plan is the confirmation for that global effect. Entries without write authority are not deleted by name.",
                    "candidates": [], "blocked": [], "preserved": [], "manual": MANUAL_RETIREMENT if selected else []}
        same(receipt.pop("graftRetirement"), expected, "upgrade receipt retirement disclosure", canonical=True)
        same(payload["graftRetirement"], expected, "upgrade plan retirement disclosure", canonical=True)
        require(payload["scope"].pop("retirement_evidence") == [], "fixture upgrade selected retirement evidence")
        attempt = row.pop("attempt_id")
        require(re.fullmatch(r"[a-f0-9]{64}", attempt) is not None, "invalid upgrade write attempt binding")
        intent = intent.with_name(f"{intent.stem}-{attempt}.json")
        info = target.lstat()
        identity = digest(encode([info.st_dev, info.st_ino, info.st_ctime_ns], canonical=True))
        require(row.pop("commit_identity") == identity, "upgrade completion does not identify its written object")
        proof = intent.with_name(f"commit-{intent.name}")
        same(json.loads(proof.read_bytes()), {"schema_version": 1,
            "intent_id": digest(encode(json.loads(intent.read_bytes())["payload"], canonical=True)),
            "identity": identity, "created_parents": row["created_parents"]},
            "upgrade intent completion proof", canonical=True)
        proofs.append(proof)
    write_intent = json.loads(intent.read_bytes())["payload"]
    require((write_intent["plan_id"], write_intent["resource_id"], write_intent["target"], write_intent["backup_ref"]) ==
            (plan_id, row["id"], row["target"], row["backup_ref"]), "upgrade intent does not bind the live write")
    checkpoint, = (path for path in vault.glob("upgrade-receipt-*.json") if path != saved)
    checkpoint_doc = json.loads(checkpoint.read_bytes())
    checkpoint_id = sealed(checkpoint_doc, "receipt_id")
    require(checkpoint.name == f"upgrade-receipt-{checkpoint_id}.json"
            and checkpoint.read_bytes() == encode(checkpoint_doc, canonical=True)
            and checkpoint_doc["payload"]["plan_id"] == plan_id and checkpoint_doc["status"] == "partial",
            "upgrade checkpoint does not identify this write batch")
    private_tree(vault, [plan_path, vault / f"upgrade-plan-{plan_id}.json", checkpoint, saved, retained, intent, *proofs],
                 subtrees=[(stage, staged)])
    normalize_upgrade_states(resource, row, executor, desired, package_checksum)
    row["backup_ref"]["path"] = str(vault / "originals/<bound-plan>" / retained.name)
    executor["runner"] = str(vault / "self/<bound-package>/scripts/sbtd_upgrade.py")
    body["receipt_id"] = "<sealed receipt>"
    body["receipt_path"] = str(vault / "upgrade-receipt-<sealed-receipt>.json")
    receipt["plan_id"], receipt["baseline_id"] = "<confirmed plan>", "<measured package baseline>"
    after = user_tree(work, vault)
    require_untouched_sections(plan_before, after, "home")
    require(file_row(vault) == vault_before and
            {key for key in before["home"] | after["home"] if before["home"].get(key) != after["home"].get(key)} ==
            {rules}, "upgrade changed more than its sole confirmed user target")
    raw_after = encode(after, indent=2)
    normalize_copy(after["home"][rules], package / GLOBAL_RULES, GLOBAL_RULES, version)
    normalize_upgrade_baseline(payload["baseline"])
    payload.pop("graftRetirement", None)
    plan["plan_id"] = "<confirmed plan>"
    payload["resources"] = resources
    changed, = resource["details"]["changed"]
    require(changed["desired_sha256"] == desired["checksum"] and
            changed["before_sha256"] == row["before"]["checksum"], "upgrade plan change details are not bound")
    changed["desired_sha256"] = row["desired"]["checksum"]
    return body, after, raw_after, {"plan": envelope, "original": file_row(retained),
                                  "receiptMode": stat.S_IMODE(saved.stat().st_mode)}


def migration_write(run, work, measured, version, host, before):
    project, vault, evidence = (work / name for name in ("project", "vault", "evidence"))
    envelope, planned = run("plan", ["migration", "--phase", "plan", "--projects-root", str(project),
                                     "--backup-root", str(vault), "--custodian", "fixture-custodian", "--json"], canonical=True)
    manifest = envelope["migration"]["manifest"]
    manifest_id = sealed(manifest, "manifest_id")
    payload = manifest["payload"]
    created = timestamp(payload["created_at"], planned)
    record, = payload["projects"]
    operations = {row["resource_id"]: row for row in record["private_operations"] if row["phase"] == "apply"}
    expected_targets = {str(project / name) for name in (".gitignore", ".sbtd/developer")}
    platform, legacy_agent, _ = LEGACY_AGENTS.get(host, (None, None, None))
    expected_platforms = [platform] if platform else []
    if legacy_agent:
        expected_targets.add(str(project / legacy_agent))
    require(envelope["manifest_id"] == manifest_id and envelope["status"] == "planned" and
            encode(payload["tool_versions"], canonical=True) == encode(measured["migrationRuntime"], canonical=True)
            and payload["backup_root"] == str(vault) and
            payload["deployment"] is None and not payload["shared_operations"] and record["root"] == str(project) and
            record["platforms"] == expected_platforms and {row["target"] for row in operations.values()} == expected_targets
            and not any(row["phase"] == "deploy" for row in record["private_operations"]),
            "expected a deployment-less migration with only its selected local writes")
    require((payload["tool_versions"].get("graft") == "0.29.0") if version == "rc2" else
            ("graft" not in payload["tool_versions"]), "unexpected migration runtime contract")
    require(re.fullmatch(r"runtime-sha256:[a-f0-9]{64}", payload["tool_versions"]["onboard"]) is not None,
            "migration did not seal a native runtime identity")
    require(user_tree(work) == before, "migration plan wrote to the fixture")
    path = write(evidence / "manifest.json", encode(manifest, canonical=True))
    path.chmod(0o600)
    evidence_before = file_row(evidence)
    vault_before = file_row(vault)
    body, applied = run("apply", ["migration", "--phase", "apply", "--manifest", str(path),
                                   "--no-routing-approvals", "--yes", "--json"], canonical=True)
    receipt = body["migration"]["apply_receipt"]
    apply_id = sealed(receipt, "apply_id")
    result = receipt["payload"]
    saved = evidence / f"apply-{apply_id}.json"
    require(saved.read_bytes() == encode(receipt, canonical=True) and body["status"] == result["status"] == "applied"
            and body["manifest_id"] == result["manifest_id"] == manifest_id and
            body["nextStep"] == f"Cumulative receipt saved privately at {saved}.", "wrong migration completion binding")
    started, finished = (timestamp(result[key], applied) for key in ("started_at", "finished_at"))
    require(created <= started <= finished, "migration timestamps are out of order")
    applied_project, = result["projects"]
    rows = applied_project["private_results"]
    require(applied_project["root"] == str(project) and len(rows) == len(operations) and
            set(row["resource_id"] for row in rows) == set(operations) and not result["shared_results"],
            "wrong migration resource set")
    backups = {}
    originals = []
    expected_originals = {".gitignore"}
    if legacy_agent:
        expected_originals.add(legacy_agent)
    for row in rows:
        operation = operations[row["resource_id"]]
        target = Path(operation["target"])
        relative = target.relative_to(project).as_posix()
        if relative == legacy_agent:
            require(operation["change"] == {"kind": "remove"} and not target.exists(),
                    "migration did not remove the hash-claimed host routing file")
            live_state = {"type": "absent", "checksum": None}
        else:
            live_state = {"type": "file", "checksum": digest(target.read_bytes())}
        require(row["status"] == "succeeded" and row["operation_ids"] == [operation["operation_id"]]
                and row["after"] == live_state, "migration result is not bound to the actual file state")
        if (ref := row["backup_ref"]) is not None:
            original = vault / manifest_id / "apply" / row["resource_id"]
            require(ref["path"] == str(original) and ref["state"] == row["before"] and
                    file_row(original) == before["project"][relative], "migration original bytes or mode changed")
            backups[relative] = file_row(original)
            originals.append(original)
            ref["path"] = str(vault / "<bound-manifest>" / "apply" / original.name)
    legacy = project / ".trellis"
    original = vault / manifest_id / "originals" / digest(str(legacy).encode())
    preserved = tree(original)
    require(preserved == tree(legacy), "retained migration tree differs from its live original")
    private_tree(vault, originals, subtrees=[(original, preserved)])
    private_tree(evidence, [path, saved])
    require(file_row(vault) == vault_before and file_row(evidence) == evidence_before
            and path.read_bytes() == encode(manifest, canonical=True), "migration changed its vault or evidence input")
    require(set(backups) == expected_originals, "migration did not retain every existing confirmed file")
    require((project / ".sbtd/developer").read_bytes() == b"name=dev01\n", "migration did not write the selected identity")
    for row in (result, body):
        row["manifest_id"] = "<sealed manifest>"
    for field in ("started_at", "finished_at"):
        result[field] = f"<measured {field}>"
    receipt["apply_id"] = "<sealed apply receipt>"
    body["nextStep"] = f"Cumulative receipt saved privately at {evidence}/apply-<sealed-apply-receipt>.json."
    after = user_tree(work, vault, evidence)
    require_untouched_sections({key: value for key, value in before.items() if key not in ("vault", "evidence")},
                              after, "project")
    require({key for key in before["project"] | after["project"]
             if before["project"].get(key) != after["project"].get(key)} ==
            ({".gitignore", ".sbtd", ".sbtd/developer"} | (expected_originals - {".gitignore"})),
            "migration changed something outside the declared project writes")
    payload["created_at"] = "<measured plan time>"
    payload["tool_versions"] = {"onboard": "<measured runtime>"}
    envelope["manifest_id"] = manifest["manifest_id"] = "<sealed manifest>"
    return body, after, encode(after, indent=2), {"plan": envelope, "original": preserved, "backups": backups,
                                               "receiptMode": stat.S_IMODE(saved.stat().st_mode)}


def native_git():
    git = shutil.which("git", path=os.defpath)
    require(git is not None, "native Git must be available in the system search path")
    return Path(git).resolve()


def local_git(git, *args):
    return subprocess.run([git, "-C", ROOT, *args], env={
        "PATH": os.defpath, "HOME": os.environ["HOME"], "XDG_CONFIG_HOME": os.environ["HOME"],
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_ALLOW_PROTOCOL": "",
    }, capture_output=True, check=True, timeout=30).stdout


def archive_revisions(git, candidate_ref):
    require(local_git(git, "rev-parse", "v2.2.0-rc.2^{commit}").decode().strip() == RC2,
            "local v2.2.0-rc.2 tag must identify the released commit")
    commit = local_git(git, "rev-parse", "--verify", "--end-of-options", f"{candidate_ref or 'HEAD'}^{{commit}}").decode().strip()
    old_tree = local_git(git, "rev-parse", f"{RC2}:{PACKAGE}").decode().strip()
    require(old_tree == RC2_PACKAGE_TREE, "released tag does not bind the pinned Onboard package tree")
    new_tree = local_git(git, "rev-parse", f"{commit}:{PACKAGE}").decode().strip() if candidate_ref else None
    return commit, old_tree, new_tree


def archived_package(git, revision, verified_tree, *, extract_to=None):
    # Bind each archive member and Git executable bit independently of the
    # package's own inventory implementation.
    entries = local_git(git, "ls-tree", "-r", "-t", "-z", verified_tree)
    expected = {PACKAGE: ("040000", None)}
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        header, name = entry.split(b"\t", 1)
        mode, kind, identity = header.decode("ascii").split()
        require((mode, kind) in {("040000", "tree"), ("100644", "blob"), ("100755", "blob")},
                "the selected Git package tree contains a link or special entry")
        expected[f"{PACKAGE}/{os.fsdecode(name)}"] = (mode, identity if kind == "blob" else None)
    raw = local_git(git, "-c", "tar.umask=0022", "archive", "--format=tar", revision, PACKAGE)
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        members = archive.getmembers()
        require(len(members) == len(expected) and {entry.name for entry in members} == expected.keys(),
                "package archive paths differ from the selected Git tree")
        verified = {}
        for member in members:
            mode, identity = expected[member.name]
            if mode == "040000":
                require(member.isdir() and member.mode == 0o755, f"incorrect archived directory: {member.name}")
                kind, checksum = stat.S_IFDIR, None
            else:
                require(member.isfile() and member.mode == int(mode[-3:], 8), f"incorrect archived file mode: {member.name}")
                with archive.extractfile(member) as stream:
                    body = stream.read()
                git_blob = hashlib.sha1(f"blob {len(body)}\0".encode("ascii") + body, usedforsecurity=False).hexdigest()
                require(git_blob == identity, f"archive does not match selected Git blob: {member.name}")
                kind, checksum = stat.S_IFREG, digest(body)
            relative = Path(member.name).relative_to(PACKAGE).as_posix()
            verified[relative] = [kind | member.mode, checksum]
        if extract_to is not None:
            archive.extractall(extract_to, filter="data")
    return dict(sorted(verified.items()))


def snapshot_worktree(git, package):
    # Include the entire local source diff, including new unignored files, but
    # don't ship ignored local products or credentials as package contents.
    files = local_git(git, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", PACKAGE)
    verified = {}
    owner = os.geteuid(), package.parent.stat().st_gid
    for raw in sorted(set(files.split(b"\0")) - {b""}):
        relative = Path(os.fsdecode(raw)).relative_to(PACKAGE)
        source = ROOT / PACKAGE / relative
        require(source.resolve() == source, f"candidate source passes through a link: {relative}")
        try:
            info = source.lstat()
        except FileNotFoundError:
            continue  # A tracked deletion in the current worktree.
        require(stat.S_ISREG(info.st_mode), f"candidate source is not a regular file: {relative}")
        raw_content = source.read_bytes()
        staged = write(package / relative, raw_content)
        mode = 0o755 if info.st_mode & stat.S_IXUSR else 0o644
        staged.chmod(mode)
        verified[relative.as_posix()] = [stat.S_IFREG | mode, *owner, digest(raw_content), 0]
        for directory in relative.parents:
            if directory.as_posix() not in verified:
                verified[directory.as_posix()] = [stat.S_IFDIR | 0o755, *owner, None, 0]
                (package / directory).chmod(0o755)
    return dict(sorted(verified.items()))


def write_parity(output, candidate_ref):
    require(os.name == "posix" and hasattr(tarfile, "data_filter"), "requires POSIX and Python's safe tar data filter")
    output = output.parent.resolve(strict=True) / output.name
    require(not output.is_relative_to(ROOT / PACKAGE), "capture output cannot be inside the candidate package")
    with tempfile.TemporaryDirectory(prefix="sbtd-parity-write-") as temporary:
        base = Path(temporary).resolve()
        search, work, package = (base / name for name in ("bin", "fixture", PACKAGE))
        require(os.pathsep not in str(search), "scratch path cannot be represented as one PATH entry")
        require(not output.is_relative_to(base) and not base.is_relative_to(output),
                "capture output must be outside the measured scratch tree")
        git = native_git()
        commit, old_tree, new_tree = archive_revisions(git, candidate_ref)
        released_ignore = local_git(git, "show", f"{RC2}:{PACKAGE}/{PROJECT_IGNORE}")
        output.mkdir(mode=0o700)
        (output / "sources.json").write_bytes(encode({"rc2": RC2, "candidateCommit": commit,
            "candidateSource": "git archive" if candidate_ref else "tracked and unignored worktree files",
            "rc2PackageTree": old_tree, "candidatePackageTree": new_tree,
            "nativeGit": str(git), "python": sys.executable}, indent=2) + b"\n")
        old = {}
        search.mkdir()
        (search / "git").symlink_to(git)
        git_link = search / "git"
        scratch_before = file_row(base), file_row(search), git_link.lstat().st_mode, os.readlink(git_link)
        home = work / "home"
        env = dict(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"), PATH=str(search),
                   PI_CONFIG_DIR=".omp", XDG_CONFIG_HOME=str(home / ".config"), TMPDIR=str(work / "tmp"),
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0",
                   DO_NOT_TRACK="1", DNT="1", NODE_DISABLE_COMPILE_CACHE="1", PYTHONNOUSERSITE="1", TZ="UTC")
        source_by_version = {}
        unchanged_rules = {}
        for version, revision in (("rc2", RC2), ("rc3", commit if candidate_ref else None)):
            if revision:
                archived = archived_package(git, revision, old_tree if version == "rc2" else new_tree, extract_to=base)
                owner = os.geteuid(), base.stat().st_gid
                package_before = {path: [mode, *owner, checksum, 0] for path, (mode, checksum) in archived.items()}
            else:
                package_before = snapshot_worktree(git, package)
            same(package_before, tree(package), "staged package differs from the independent source inventory")
            source_by_version[version] = package_before
            bodies = {path: rule_body((package / path).read_bytes(), path, version) for path in TEMPLATE_EDITS}
            if version == "rc2":
                unchanged_rules = bodies
            else:
                require(bodies == unchanged_rules, "source rule text differs outside reviewed Graft hunks")
            out = output / version
            out.mkdir()
            (out / "package-tree.json").write_bytes(encode(package_before, indent=2))
            if version == "rc3":
                released = source_by_version["rc2"]
                source_delta = {path: [released.get(path), package_before.get(path)]
                                for path in sorted(released.keys() | package_before.keys())
                                if released.get(path) != package_before.get(path)}
                (output / "package-delta.json").write_bytes(encode(source_delta, indent=2))
            cli = [sys.executable, "-B", "-X", "utf8", str(package / "scripts/onboard.py")]
            for host, action in CASES:
                label = f"{host}-{action}" if host is not None else action
                folder = out / label
                folder.mkdir()
                seed(work, host, action, released_ignore, search / "git", env)
                before = user_tree(work)
                (folder / "before-tree.json").write_bytes(encode(before, indent=2))
                if (host, action) == CASES[0]:
                    # Measure each package separately from the write-mode producer.
                    probe = (
                        "import json,sys; sys.path.insert(0,sys.argv[1]); "
                        "from sbtd_upgrade_inventory import build_inventory; from sbtd_migration import runtime_versions; "
                        "print(json.dumps({'baseline':build_inventory({'schema_version':1,'agents_targets':[sys.argv[2]]})['baseline'],"
                        "'migrationRuntime':runtime_versions()},ensure_ascii=False,allow_nan=False))"
                    )
                    measured, _ = capture(out, "inventory", [sys.executable, "-IB", "-X", "utf8", "-c", probe,
                                          str(package / "scripts"), str(home / ".codex/AGENTS.md")], work=work, env=env)
                    require(user_tree(work) == before and tree(package) == package_before, "inventory probe mutated its inputs")

                def run(name, arguments, **formatting):
                    return capture(folder, name, [*cli, *arguments], work=work, env=env, **formatting)

                try:
                    if action in ("init", "reset"):
                        stdout, after, raw, retained = setup_write(
                            run, work, package, package_before, measured, version, host, action, before, released_ignore,
                        )
                    elif action == "upgrade":
                        stdout, after, raw, retained = upgrade_write(run, work, package, measured, version, host, before)
                    else:
                        stdout, after, raw, retained = migration_write(run, work, measured, version, host, before)
                finally:
                    # Keep actual post-state even if a decoder or comparison rejects it.
                    (folder / "after-tree.json").write_bytes(encode(user_tree(work), indent=2))
                    for name in ("vault", "evidence"):
                        (folder / f"{name}-tree.json").write_bytes(encode(tree(work / name), indent=2))
                require(tree(package) == package_before, "a write invocation mutated the source package")
                require(set(base.iterdir()) == {search, work, package} and set(search.iterdir()) == {git_link}
                        and (file_row(base), file_row(search), git_link.lstat().st_mode, os.readlink(git_link)) == scratch_before,
                        "a write invocation changed the scratch boundary outside the CLI fixture")
                private = {"upgrade": (work / "vault",), "migration": (work / "vault", work / "evidence")}.get(action, ())
                require(encode(user_tree(work, *private), indent=2) == raw, "fixture changed while comparing it")
                measured_outcome = (before, stdout, after, retained)
                if version == "rc2":
                    old[label] = measured_outcome
                else:
                    if action in ("init", "reset"):
                        installed_delta(old[label][2]["skills"], after["skills"], source_by_version["rc2"], package_before)
                    for earlier, current, part in zip(old[label], measured_outcome,
                                                      ("starting tree", "write stdout", "written tree", "plan and retained originals"), strict=True):
                        if part == "write stdout":
                            same(earlier, current, f"{label} {part}", canonical=action == "migration",
                                 indent=2 if action in ("init", "reset") else None)
                        elif action == "upgrade" and part == "plan and retained originals":
                            compare_upgrade_evidence(earlier, current, f"{label} {part}", source_by_version)
                        else:
                            same(earlier, current, f"{label} {part}")
                    print(f"{label}: matched")
                shutil.rmtree(work)
            shutil.rmtree(package)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new private directory for raw captures")
    parser.add_argument("--candidate-ref", help="archive this local Git revision instead of copying the candidate worktree")
    args = parser.parse_args()
    write_parity(args.output, args.candidate_ref)
