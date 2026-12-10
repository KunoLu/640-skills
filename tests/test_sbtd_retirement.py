"""Retirement proof must be an attributable change, not a matching shape."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from codecs import BOM_UTF8
from contextlib import contextmanager, redirect_stdout
from ctypes import wintypes as w
from functools import cache
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from onboard_contracts import ContractError, archived_graft_policy, canonical_json_bytes, operation_id, resource_id
from sbtd_migration_files import require_private_directory, save_document, snapshot
from sbtd_retirement import (
    apply_candidate,
    backup_candidate,
    inspect_retirement,
    merge_reports,
    reconcile_candidate,
    render_candidate_bytes,
    render_candidates,
    restore_candidate,
    retirement_file_bytes,
)
from sbtd_retirement_paths import HISTORY_DIRS, LEGACY_LAUNCHER_RELATIVE
from tests.retirement_fixture import retirement_fixture_root


# Exact fence from v2.2.0-rc.2:sbtd-workflow-onboard/assets/graft-instructions.txt.
RC2_GRAFT_FENCE = (
    b"<!-- graft:start -->\n"
    b"## Graft structural evidence (managed)\n\n"
    b"This project is wired to the pinned local Graft CLI (@nanonets/graft@0.29.0) by the "
    b"SBTD onboard CLI, the only writer of this fence, host MCP entries, and Codex hook "
    b"entries. The managed launcher proves the selected graph before forwarding each MCP "
    b"request; native post-launch refresh remains disabled.\n\n"
    b"- Use the enabled global managed launcher (`sbtd_graft_entry.py`) in the active host "
    b"configuration. Its normal name is `sbtd-graft`; it has no fixed cwd/root argument "
    b"and selects the nearest initialized Git repository/worktree from the MCP process's "
    b"actual startup cwd. Confirm this connection's project before relying on its results. "
    b"Project-only setup prepares the graph, not host registration; if the global connection "
    b"is unavailable, use source/LSP evidence. Never spawn upstream `graft`/`npx` servers "
    b"or hook shims directly. The launcher revalidates graph data before every request.\n"
    b"- Each connection locks one repository root for its entire lifetime. Shell cwd changes "
    b"do not retarget it; start a new host connection for another project. HOME, missing "
    b"project context, missing/old graph state and uninitialized nested repositories fail "
    b"closed, never borrowing a demo, parent or sibling graph. A real external Git executable "
    b"must be available on an absolute PATH entry; project-local and relative PATH entries "
    b"cannot provide the root proof.\n"
    b"- If the managed launcher fails its guard (fixed stderr message, exit 2), stop using "
    b"Graft here and ask the user for an explicit wiring re-init through the onboard CLI. "
    b"Never repair, bypass or replace the guard, never run upstream "
    b"`graft init`/`mcp`/hook shims, and never hand-edit MCP/hook configuration as a workaround.\n"
    b"- Always prohibited: telemetry, `--deep`, `blast --name` or any other LLM symbol naming, "
    b"brain/trail connect, signup, pull or other cloud activation, automatic LLM enrichment, "
    b"and publishing graphs, blasts, code or query output to PRs, public viewers or knowledge "
    b"services. Do not set, print or persist `GRAFT_API_KEY` or other provider keys; managed "
    b"children start with Python startup environment isolation (`-E -s`), run with "
    b"`DO_NOT_TRACK=1`, and use a scrubbed LLM/cloud environment.\n"
    b"- Graft output is downgradable structural evidence, never proof: an empty result or "
    b"exit 0 does not prove no impact, and conclusions still need source/LSP confirmation. "
    b"If the graph is missing, stale or blocked, continue with source reading and report "
    b"Graft as skipped/blocked. Hooks are a separate persisted opt-in; absent hooks are not "
    b"a failure and must not be fabricated.\n"
    b"<!-- graft:end -->\n"
)

# The older release assets differ from rc.2 only in the package version.
V210_GRAFT_FENCE = RC2_GRAFT_FENCE.replace(b"@nanonets/graft@0.29.0", b"@nanonets/graft@0.28.0")
V200_GRAFT_FENCE = RC2_GRAFT_FENCE.replace(b"@nanonets/graft@0.29.0", b"@nanonets/graft@0.21.1")
V202_GRAFT_FENCE = RC2_GRAFT_FENCE.replace(b"@nanonets/graft@0.29.0", b"@nanonets/graft@0.22.0")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _mode(path: Path) -> str:
    return f"{stat.S_IMODE(path.lstat().st_mode):04o}"


def _seal(payload, key):
    return {
        "schema_version": 1,
        "payload": payload,
        key: _sha(canonical_json_bytes(payload)),
    }


def released_codex_mcp_bytes(before: bytes, records, *, remove=()) -> bytes:
    """The rc.2 table/trivia writer at d8b2191, without its live runtime gate."""
    import tomlkit

    document = tomlkit.parse(before.decode("utf-8"))
    if "mcp_servers" not in document:
        document["mcp_servers"] = tomlkit.table(is_super_table=True)
    entries = document["mcp_servers"]
    for key in remove:
        del entries[key]
    for key, record in records.items():
        entry = tomlkit.table()
        for field in ("command", "args", "cwd"):
            if field in record:
                entry[field] = record[field]
        entry["env"] = tomlkit.table()
        entry["env"]["DO_NOT_TRACK"] = "1"
        entry["env"]["DNT"] = "1"
        entries[key] = entry
    return tomlkit.dumps(document).encode("utf-8")


def released_codex_hook_groups(launcher: Path, root: Path, node: str | Path, cli: str | Path) -> dict[str, dict]:
    """One binding from the shared v2.0.0–v2.2.0-rc.2 Codex hook writer."""
    join = subprocess.list2cmdline if os.name == "nt" else shlex.join
    groups = {}
    for event, matcher, timeout, flag in (
        ("SessionStart", "startup|resume|clear|compact", 10, "session-start"),
        ("UserPromptSubmit", None, 15, "prompt"),
        ("PostToolUse", "apply_patch|Write|Edit|MultiEdit", 10, "post-edit"),
        ("Stop", None, 130, "stop"),
    ):
        command = join([
            sys.executable, "-E", "-s", str(launcher), "hook", "--root", str(root),
            "--node", str(node), "--entry", str(cli), "--event", flag,
        ])
        group = {} if matcher is None else {"matcher": matcher}
        group["hooks"] = [{"type": "command", "command": command, "timeout": timeout}]
        groups[event] = group
    return groups


def released_codex_hooks_bytes(document: dict) -> bytes:
    return (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


@cache
def _native_acl_witness_api():
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    pointer = ctypes.c_void_p
    out = ctypes.POINTER(pointer)

    def bind(name, result, *args):
        function = getattr(security, name)
        function.restype = result
        function.argtypes = args

    bind("GetTokenInformation", w.BOOL, w.HANDLE, ctypes.c_int, pointer, w.DWORD, w.LPDWORD)
    bind("ConvertSidToStringSidW", w.BOOL, pointer, out)
    bind("ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL, w.LPCWSTR, w.DWORD, out, w.LPDWORD)
    bind("GetSecurityDescriptorDacl", w.BOOL, pointer, w.LPBOOL, out, w.LPBOOL)
    bind("SetNamedSecurityInfoW", w.DWORD, w.LPWSTR, ctypes.c_int, w.DWORD, pointer, pointer, pointer, pointer)
    bind("GetNamedSecurityInfoW", w.DWORD, w.LPCWSTR, ctypes.c_int, w.DWORD, out, out, out, out, out)
    bind("ConvertSecurityDescriptorToStringSecurityDescriptorW", w.BOOL, pointer, w.DWORD, w.DWORD, out, w.LPDWORD)
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = (pointer,)
    free.restype = pointer
    return security, free


def _set_native_fixture_dacl(path: str, world_rights: str, security, free) -> None:
    # FileSystemAccessRule includes SYNCHRONIZE in allow ACEs.
    mask = {"ReadAttributes": 0x80, "ReadData": 0x1, "ReadPermissions": 0x20000}[world_rights] | 0x100000
    token = ctypes.c_void_p(-6)  # GetCurrentThreadEffectiveToken(), no handle to close.
    length = w.DWORD()
    security.GetTokenInformation(token, 1, None, 0, ctypes.byref(length))  # TokenUser
    if not length.value:
        raise ctypes.WinError(ctypes.get_last_error())
    user = ctypes.create_string_buffer(length.value)
    if not security.GetTokenInformation(token, 1, user, length.value, ctypes.byref(length)):
        raise ctypes.WinError(ctypes.get_last_error())

    # TOKEN_USER starts with its SID pointer.
    sid = ctypes.c_void_p()
    if not security.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(user), ctypes.byref(sid)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # Deny Guests WriteAttributes; allow the test user full control and Everyone the selected rights.
        sddl = f"D:P(D;;0x100;;;BG)(A;;FA;;;{ctypes.wstring_at(sid)})(A;;0x{mask:x};;;WD)"
    finally:
        free(sid)

    descriptor = ctypes.c_void_p()
    if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        dacl = ctypes.c_void_p()
        present, defaulted = w.BOOL(), w.BOOL()
        if not security.GetSecurityDescriptorDacl(
            descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if not dacl.value:
            raise AssertionError("Windows ACL fixture did not produce a DACL")
        # Replace only the protected DACL; leave owner and group untouched.
        status = security.SetNamedSecurityInfoW(path, 1, 0x80000004, None, None, dacl, None)
        if status:
            raise ctypes.WinError(status)
    finally:
        free(descriptor)


def native_file_acl(path: Path, *, world_rights: str = "") -> str:
    """Independent Win32 fixture readback, without a PowerShell launch or production helpers."""
    security, free = _native_acl_witness_api()
    name = str(path)
    if world_rights:
        _set_native_fixture_dacl(name, world_rights, security, free)

    sections = 0x7  # Owner, group and DACL.
    descriptor, text = ctypes.c_void_p(), ctypes.c_void_p()
    status = security.GetNamedSecurityInfoW(name, 1, sections, None, None, None, None, ctypes.byref(descriptor))
    if status:
        raise ctypes.WinError(status)
    try:
        if not security.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, sections, ctypes.byref(text), None,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        free(descriptor)
    try:
        sddl = ctypes.wstring_at(text)
    finally:
        free(text)
    if not sddl.startswith("O:") or "G:" not in sddl or "D:" not in sddl:
        raise AssertionError("Windows ACL witness readback lacked owner, group or DACL")
    if world_rights and "D:P" not in sddl:
        raise AssertionError("Windows ACL fixture DACL is not protected")
    return sddl


def _result(target: str, owner: str, selector: str, before: dict, after: dict, backup=None):
    identity = resource_id(owner, target)
    return {
        "phase": "deploy",
        "resource_id": identity,
        "operation_ids": [operation_id("deploy", identity, selector)],
        "dependent_projects": [str(Path(target).parent)],
        "status": "succeeded",
        "backup_ref": backup,
        "before": before,
        "after": after,
        "error": None,
    }


def _configure_operation(target: Path, owner: str, selector: str, result: dict):
    return {
        "phase": "deploy",
        "resource_id": result["resource_id"],
        "operation_id": result["operation_ids"][0],
        "owner_kind": owner,
        "target": str(target),
        "selector": selector,
        "change": {"kind": "configure-graft"},
        "before_requirement": {"kind": "state", "state": result["before"]},
        "dependent_projects": result["dependent_projects"],
    }


class RetirementProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = retirement_fixture_root(self.tmp.name)
        self.vault = require_private_directory(self.root / "vault", create=True)
        self.home = self.root / "home"
        self.home.mkdir()
        self.launcher = self.home / "skills" / "sbtd-workflow-onboard" / LEGACY_LAUNCHER_RELATIVE
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_bytes(b"launcher")
        self.node = self.home / "node"
        self.cli = self.home / "cli.js"
        self.node.write_bytes(b"node")
        self.cli.write_bytes(b"cli")

    def tearDown(self):
        self.tmp.cleanup()

    def _global(self):
        return ["-E", "-s", str(self.launcher), "mcp", "--node", str(self.node), "--entry", str(self.cli)]

    def _fixed(self, root: Path):
        return [
            "-E", "-s", str(self.launcher), "mcp", "--root", str(root),
            "--node", str(self.node), "--entry", str(self.cli),
        ]

    def _server(self, args, *, cwd=None):
        entry = {"type": "stdio", "command": str(self.home / "python"), "args": args, "env": {"DO_NOT_TRACK": "1", "DNT": "1"}}
        if cwd is not None:
            entry["cwd"] = cwd
        return entry

    def _write(self, path: Path, document: dict, mode=0o640, *, omp_output=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = canonical_json_bytes(document) if omp_output else (json.dumps(document, indent=2) + "\n").encode()
        path.write_bytes(raw)
        path.chmod(mode)
        return raw

    def _released_hooks(self, root=None, *, launcher=None):
        return released_codex_hook_groups(launcher or self.launcher, root or self.home, self.node, self.cli)

    def _write_hooks(self, path, events):
        raw = released_codex_hooks_bytes({"hooks": events})
        path.write_bytes(raw)
        path.chmod(0o640)
        return raw

    def _evidence(self, result, name="operation-results.json"):
        path = self.vault / name
        path.write_bytes(json.dumps({"operationResults": [result]}).encode())
        return [{"kind": "operation-results", "path": str(path)}]

    def _select(self, config: Path, *, host="omp"):
        return {
            "host": host,
            "configs": [{"role": "omp-mcp", "path": str(config)}],
            "projects": [],
            "vault": str(self.vault),
            "retiring_launchers": [str(self.launcher)],
        }

    def _onboard_cli(self, *args, **environment):
        from onboard import main

        env = {
            name: os.environ[name] for name in ("SystemRoot", "WINDIR", "COMSPEC", "TEMP", "TMP")
            if name in os.environ
        }
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), PATH=str(self.root / "empty-bin"))
        env.update(environment)
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "argv", ["onboard.py", *args, "--json"]),
            redirect_stdout(io.StringIO()) as out,
        ):
            code = main()
        return code, json.loads(out.getvalue())

    def _execution(self, candidate, name):
        return {
            "scope": Path(candidate["path"]).parent,
            "vault": self.vault,
            "expected": {**candidate["before"], "mode": candidate["mode"],
                         "windows_acl_digest": candidate.get("windows_acl_digest")},
            "receipt_path": self.vault / f"{name}.json",
            "plan_id": _sha(name.encode()),
            "backup_path": self.vault / f"{name}.backup",
        }

    def _bound_row(self, resource, *, result="succeeded", mutated=True, backup=None):
        after = resource["desired"]
        return {
            "id": resource["id"],
            "kind": resource["kind"],
            "target": resource["target"],
            "decision": resource["decision"],
            "result": result,
            "before": resource["before"],
            "desired": resource["desired"],
            "after": after,
            "mechanical_after": after,
            "mechanical_before": resource["before"],
            "backup_ref": backup,
            "created_parents": [],
            "reason": None,
            "mutated": mutated,
        }

    def _upgrade(self, resource, row, *, status="complete", previous=None, sequence=0):
        plan_payload = {"plan_schema": "upgrade-plan", "status": "planned", "resources": [resource]}
        plan_id = hashlib.sha256(canonical_json_bytes(plan_payload)).hexdigest()
        receipt_payload = {
            "receipt_schema": "upgrade-receipt",
            "plan_id": plan_id,
            "previous_receipt_id": previous,
            "sequence": sequence,
            "backup_root": str(self.vault),
            "baseline_id": _sha(b"upgrade baseline"),
            "status": status,
            "resources": [row],
        }
        receipt_id = hashlib.sha256(canonical_json_bytes(receipt_payload)).hexdigest()
        plan_path = self.vault / "upgrade-plan.json"
        receipt_path = self.vault / f"upgrade-receipt-{receipt_id}.json"
        plan_path.write_bytes(canonical_json_bytes({
            "schema_version": 1, "payload": plan_payload, "plan_id": plan_id,
        }))
        receipt_path.write_bytes(canonical_json_bytes({
            "schema_version": 1,
            "receipt_path": str(receipt_path),
            "status": status,
            "payload": receipt_payload,
            "receipt_id": receipt_id,
        }))
        return [{"kind": "upgrade-plan-apply", "plan": str(plan_path), "receipt": str(receipt_path)}]


    def test_length_8_created_file_is_removed_and_restore_checks_backup_first(self):
        args = self._global()
        self.assertEqual(len(args), 8)
        self.assertEqual(args[7], str(self.cli))
        config = self.home / ".omp" / "agent" / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(args)}}, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp",
            {"type": "absent", "checksum": None},
            {"type": "file", "checksum": _sha(raw)},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        self.assertNotIn(b"DO_NOT_TRACK", json.dumps(report).encode())
        item = report["items"][0]
        self.assertEqual(item["status"], "proven")
        self.assertEqual(item["historical_mode"], "unknown")
        self.assertTrue(item["write_authority"])
        view = render_candidates(report, purpose="reset")
        candidate = view["candidates"][0]
        self.assertEqual(candidate["action"], "remove-file")
        self.assertEqual(candidate["before"]["checksum"], _sha(raw))
        apply_candidate(
            candidate, scope=config.parent, vault=self.vault,
            expected={**candidate["before"], "mode": candidate["mode"],
                      "windows_acl_digest": candidate.get("windows_acl_digest")},
            receipt_path=self.vault / "receipt.json",
            plan_id=_sha(b"receipt plan"),
        )
        self.assertFalse(config.exists())
        again = apply_candidate(
            candidate, scope=config.parent, vault=self.vault,
            expected={**candidate["before"], "mode": candidate["mode"],
                      "windows_acl_digest": candidate.get("windows_acl_digest")},
            receipt_path=self.vault / "receipt.json",
            plan_id=_sha(b"receipt plan"),
        )
        self.assertEqual(again["writes"], 0)
        backup = Path(again["backup_ref"]["path"])
        if os.name == "nt":
            backup.write_bytes(backup.read_bytes() + b"x")
        else:
            os.chmod(backup, 0o600)
        with self.assertRaises(Exception):
            restore_candidate(
                self.vault / "receipt.json", scope=config.parent, vault=self.vault,
                expected={"type": "absent", "checksum": None, "mode": None}, target=config,
            )
        self.assertFalse(config.exists())

    def test_same_bytes_do_not_authorize_a_replacement_file(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        (candidate,) = render_candidates(report, purpose="reset")["candidates"]
        execution = self._execution(candidate, "stale")
        replacement = config.with_suffix(".incoming")
        replacement.write_bytes(raw)
        replacement.chmod(stat.S_IMODE(config.stat().st_mode))
        replacement.replace(config)

        with self.assertRaises(ContractError) as backup:
            backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
        self.assertEqual(backup.exception.code, "state-conflict")
        with self.assertRaises(ContractError) as apply:
            apply_candidate(candidate, **execution)
        self.assertEqual(apply.exception.code, "state-conflict")
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(set(self.vault.iterdir()), {Path(evidence[0]["path"])})

    def test_reset_and_cleanup_confirmation_do_not_follow_an_equal_replacement(self):
        from sbtd_cleanup_legacy import apply_cleanup_legacy, plan_cleanup_legacy, plan_reset_retirement

        environ = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        for purpose in ("reset", "cleanup"):
            with self.subTest(purpose=purpose):
                project = self.root / purpose
                project.mkdir()
                agents = project / "AGENTS.md"
                original = self.vault / f"{purpose}-original"
                original.write_bytes(b"# User rules\n")
                raw = original.read_bytes() + b"\n" + RC2_GRAFT_FENCE
                agents.write_bytes(raw)
                before = snapshot(original)
                evidence = self._evidence(_result(
                    str(agents), "markdown", "graft-agents",
                    before, snapshot(agents), {"path": str(original), "state": before},
                ), name=f"{purpose}-operations.json")
                if purpose == "reset":
                    options = {
                        "selections": {
                            "host": None, "configs": [], "projects": [str(project)],
                            "vault": str(self.vault), "retiring_launchers": [],
                        },
                        "evidence": evidence, "vault": self.vault, "environ": environ,
                    }
                    planned = plan_reset_retirement(**options)
                    self.assertEqual(planned, plan_reset_retirement(**options))
                else:
                    descriptor = self.vault / "cleanup-evidence.json"
                    save_document(descriptor, _seal({
                        "schema": "sbtd-retirement-evidence/1", "items": evidence,
                    }, "descriptor_id"), private_root=self.vault)
                    planned, code = plan_cleanup_legacy(
                        [project], self.vault, skills_root=self.home / "skills",
                        environ=environ, retirement_evidence=str(descriptor),
                    )
                    self.assertEqual(code, 0, planned)
                self.assertEqual(planned["status"], "planned", planned)

                replacement = project / "incoming"
                replacement.write_bytes(raw)
                replacement.chmod(stat.S_IMODE(agents.stat().st_mode))
                replacement.replace(agents)
                current = agents.stat()
                files = set(self.vault.iterdir())
                if purpose == "reset":
                    with self.assertRaises(ContractError) as stale:
                        plan_reset_retirement(**options, confirm=planned["plan_id"])
                    self.assertEqual(stale.exception.code, "confirmation-required")
                else:
                    refused, code = apply_cleanup_legacy(
                        Path(planned["cleanup_legacy"]["plan_path"]),
                        confirm_cleanup=planned["plan_id"], environ=environ,
                    )
                    self.assertEqual((code, refused["status"]), (2, "blocked"), refused)
                self.assertTrue(os.path.samestat(agents.stat(), current))
                self.assertEqual(agents.read_bytes(), raw)
                self.assertEqual(set(self.vault.iterdir()), files)

    @unittest.skipUnless(os.name == "posix", "POSIX captured file semantics")
    def test_remove_preserves_same_byte_replacement_or_mode_drift_at_capture(self):
        for change in ("identity", "mode"):
            with self.subTest(change=change):
                config = self.home / f"{change}.json"
                raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
                evidence = self._evidence(_result(
                    str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
                ))
                report = inspect_retirement(selections=self._select(config), evidence=evidence)
                (candidate,) = render_candidates(report, purpose="reset")["candidates"]
                execution = self._execution(candidate, change)
                backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
                replacement = config.with_suffix(".incoming")
                replacement.write_bytes(raw)
                replacement.chmod(0o640)
                wanted = replacement.lstat() if change == "identity" else config.lstat()
                from sbtd_migration_files import rename_entry_exclusive

                def drift_at_capture(source, destination):
                    if Path(source) == config:
                        if change == "identity":
                            replacement.replace(config)
                        else:
                            config.chmod(0o600)
                    return rename_entry_exclusive(source, destination)

                with patch("sbtd_migration_files.rename_entry_exclusive", side_effect=drift_at_capture):
                    with self.assertRaises(ContractError):
                        apply_candidate(candidate, **execution)
                self.assertEqual(config.read_bytes(), raw)
                self.assertTrue(os.path.samestat(wanted, config.lstat()))
                self.assertEqual(_mode(config), "0640" if change == "identity" else "0600")
                self.assertFalse(execution["receipt_path"].exists())
                self.assertEqual(execution["backup_path"].read_bytes(), raw)

    @unittest.skipUnless(os.name == "posix", "POSIX staged file semantics")
    def test_edit_and_restore_preserve_mode_changes_during_staging(self):
        from sbtd_migration_files import _stage

        historic = self.vault / "historical-config.json"
        old = self._write(historic, {"theme": "dark"})
        before = snapshot(historic)
        for phase in ("edit", "restore"):
            with self.subTest(phase=phase):
                config = self.home / f"{phase}.json"
                raw = self._write(config, {
                    "theme": "dark", "mcpServers": {"sbtd-graft": self._server(self._global())},
                }, omp_output=True)
                evidence = self._evidence(_result(
                    str(config), "json", "graft-omp-mcp", before, snapshot(config),
                    {"path": str(historic), "state": before},
                ))
                report = inspect_retirement(selections=self._select(config), evidence=evidence)
                (candidate,) = render_candidates(report, purpose="reset")["candidates"]
                execution = self._execution(candidate, phase)
                backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
                after = apply_candidate(candidate, **execution)["after"] if phase == "restore" else None
                incoming, retained = (raw, old) if phase == "restore" else (old, raw)

                def change_mode(parent, content, **kwargs):
                    staged = _stage(parent, content, **kwargs)
                    if content == incoming:
                        config.chmod(0o600)
                    return staged

                original = config.lstat()
                with patch("sbtd_migration_files._stage", side_effect=change_mode), self.assertRaises(ContractError):
                    if phase == "restore":
                        restore_candidate(
                            execution["receipt_path"], target=config, scope=config.parent, vault=self.vault,
                            expected={**after, "mode": candidate["mode"]},
                            plan_id=execution["plan_id"], backup_path=execution["backup_path"],
                        )
                    else:
                        apply_candidate(candidate, **execution)
                self.assertTrue(os.path.samestat(original, config.lstat()))
                self.assertEqual((config.read_bytes(), _mode(config)), (retained, "0600"))
                self.assertEqual(execution["backup_path"].read_bytes(), raw)
                self.assertEqual(execution["receipt_path"].exists(), phase == "restore")

    @unittest.skipUnless(os.name == "nt" or sys.platform == "darwin" or sys.platform.startswith("linux"), "native file cutover")
    def test_native_retirement_requires_intent_and_backup_at_cutover(self):
        import sbtd_migration_files as native

        previous = {"theme": "dark"}
        historic = self.vault / "historic.json"
        old = self._write(historic, previous, omp_output=True)
        faults = ["intact", "missing-intent", "different-intent", "missing-backup"]
        if os.name == "nt":
            faults.append("missing-acl")
        for action in ("edit", "remove-file"):
            for fault in faults:
                with self.subTest(action=action, fault=fault):
                    name = f"{action}-{fault}"
                    config = self.home / f"{name}.json"
                    original = previous if action == "edit" else {}
                    raw = self._write(config, {
                        **original, "mcpServers": {"sbtd-graft": self._server(self._global())},
                    }, omp_output=True)
                    before = snapshot(historic) if original else {"type": "absent", "checksum": None}
                    evidence = self._evidence(_result(
                        str(config), "json", "graft-omp-mcp", before, snapshot(config),
                        {"path": str(historic), "state": before} if original else None,
                    ))
                    report = inspect_retirement(selections=self._select(config), evidence=evidence)
                    (candidate,) = render_candidates(report, purpose="reset")["candidates"]
                    self.assertEqual(candidate["action"], action)
                    execution = self._execution(candidate, name)
                    if sys.platform == "darwin":
                        execution["expected"]["darwin_provenance"] = native._snapshot_darwin_file_provenance(
                            config, candidate["before"],
                        )
                    backup, receipt = execution["backup_path"], execution["receipt_path"]
                    intent = receipt.with_name(receipt.name + ".intent")
                    backup_candidate(candidate, destination=backup, vault=self.vault)
                    original_id = config.lstat()

                    if os.name == "nt":
                        reader = "_windows_handle_checksum"

                        def at_cutoff(_fd, result):
                            return result == candidate["before"]["checksum"]
                    elif sys.platform == "darwin":
                        reader = "_darwin_member_provenance"

                        def at_cutoff(path, _result):
                            if action == "remove-file":
                                return path.name == "original" and path.parent.name.startswith(".sbtd-migration-held-")
                            return path == config and any(config.parent.glob(".sbtd-retirement-stage-*"))
                    elif action == "edit":
                        reader = "_require_plain_linux_file_acl"

                        def at_cutoff(path, _result):
                            return path == config and any(config.parent.glob(".sbtd-retirement-stage-*"))
                    else:
                        reader = "_hash_file"

                        def at_cutoff(path, _result):
                            return path.name == "original" and path.parent.name.startswith(".sbtd-migration-held-")

                    read = getattr(native, reader)
                    checked = False

                    def after_native_read(operand, *args, **kwargs):
                        nonlocal checked
                        result = read(operand, *args, **kwargs)
                        if not checked and at_cutoff(operand, result):
                            checked = True
                            self.assertTrue(intent.is_file())
                            self.assertEqual(backup.read_bytes(), raw)
                            if fault == "different-intent":
                                altered = json.loads(intent.read_bytes())["payload"]
                                altered["transition"]["plan_id"] = _sha(b"other fixture plan")
                                intent.write_bytes(canonical_json_bytes(_seal(altered, "intent_id")))
                            elif fault != "intact":
                                withdrawn = {
                                    "missing-intent": intent,
                                    "missing-backup": backup,
                                    "missing-acl": backup.with_name(backup.name + ".windows-acl"),
                                }[fault]
                                withdrawn.rename(withdrawn.with_suffix(".unavailable"))
                        return result

                    with patch.object(native, reader, side_effect=after_native_read):
                        if fault == "intact":
                            result = apply_candidate(candidate, **execution)
                        else:
                            with self.assertRaises(ContractError) as refused:
                                apply_candidate(candidate, **execution)
                    self.assertTrue(checked)
                    if fault == "intact":
                        self.assertEqual((result["writes"], result["receipt_path"]), (1, str(receipt)))
                        self.assertEqual(backup.read_bytes(), raw)
                        self.assertEqual(reconcile_candidate(candidate, **execution)["result"], "skipped-complete")
                        if action == "edit":
                            self.assertEqual(config.read_bytes(), old)
                        else:
                            self.assertFalse(config.exists())
                    else:
                        self.assertFalse(receipt.exists())
                        self.assertNotIn("retirement_outcome", refused.exception.details)
                        self.assertEqual(config.read_bytes(), raw)
                        self.assertEqual(_mode(config), candidate["mode"])
                        self.assertTrue(os.path.samestat(original_id, config.lstat()))

    def test_later_plan_with_same_candidate_id_keeps_separate_backups(self):
        config = self.home / "mcp.json"
        retained = []
        ids = set()
        for index in (1, 2):
            args = self._global()
            args[-1] = str(self.home / f"runtime-{index}" / "cli.js")
            raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(args)}}, omp_output=True)
            evidence = self._evidence(_result(
                str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
            ), name=f"history-{index}.json")
            report = inspect_retirement(selections=self._select(config), evidence=evidence)
            (candidate,) = render_candidates(report, purpose="reset")["candidates"]
            ids.add(candidate["id"])
            execution = self._execution(candidate, f"plan-{index}")
            del execution["backup_path"]
            outcome = apply_candidate(candidate, **execution)
            self.assertEqual(outcome["writes"], 1)
            self.assertFalse(config.exists())
            retained.append((Path(outcome["backup_ref"]["path"]), raw))
        self.assertEqual(len(ids), 1)
        self.assertNotEqual(retained[0][0], retained[1][0])
        for path, raw in retained:
            self.assertEqual(path.read_bytes(), raw)

    def _retirement_edit_fixture(self):
        config = self.home / "mcp.json"
        previous = self.vault / "previous.json"
        desired = self._write(previous, {"theme": "dark"}, omp_output=True)
        raw = self._write(config, {
            "theme": "dark", "mcpServers": {"sbtd-graft": self._server(self._global())},
        }, omp_output=True)
        original = config.stat()
        state = snapshot(previous)
        evidence = self._evidence(_result(str(config), "json", "graft-omp-mcp", state, snapshot(config),
                                          {"path": str(previous), "state": state}))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        candidate, = render_candidates(report, purpose="reset")["candidates"]
        execution = self._execution(candidate, "edit")
        backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
        return config, original, raw, desired, candidate, execution

    def test_restore_rechecks_intent_and_completion_after_the_publish_callback(self):
        import sbtd_retirement as retirement

        config, _, original, desired, candidate, execution = self._retirement_edit_fixture()
        outcome = apply_candidate(candidate, **execution)
        receipt = execution["receipt_path"]
        intent = receipt.with_name(receipt.name + ".intent")
        options = {
            **execution, "target": config,
            "expected": {**outcome["after"], "mode": candidate["mode"],
                         **({"windows_acl_digest": candidate["windows_acl_digest"]} if os.name == "nt" else {})},
        }
        published = config.stat()
        read = retirement._optional_document
        for unavailable in (intent, receipt):
            with self.subTest(evidence=unavailable.name):
                at_publish = False

                def external_check():
                    nonlocal at_publish
                    at_publish = True

                def observe(path, vault):
                    return None if at_publish and path == unavailable else read(path, vault)

                with patch.object(retirement, "_optional_document", side_effect=observe):
                    with self.assertRaises(ContractError) as refused:
                        restore_candidate(**options, before_publish=external_check)
                self.assertTrue(at_publish)
                self.assertEqual(refused.exception.code, "binding-violation")
                self.assertEqual(config.read_bytes(), desired)
                self.assertTrue(os.path.samestat(published, config.stat()))
        restore_candidate(**options)
        self.assertEqual(config.read_bytes(), original)

    @unittest.skipUnless(os.name == "posix", "POSIX original custody")
    def test_edit_keeps_exact_original_if_saved_completion_cannot_be_rechecked(self):
        import sbtd_retirement as retirement

        config, original, raw, desired, candidate, execution = self._retirement_edit_fixture()
        journal = retirement._journal

        def unavailable_after_save(path, *args):
            if path == execution["receipt_path"] and path.is_file():
                raise OSError("isolated journal unavailable during disposal")
            return journal(path, *args)

        with patch.object(retirement, "_journal", side_effect=unavailable_after_save), self.assertRaises(ContractError) as refused:
            apply_candidate(candidate, **execution)
        self.assertTrue(execution["receipt_path"].is_file())
        self.assertEqual(config.read_bytes(), desired)
        retained, = refused.exception.retained_refs
        held = Path(retained["path"])
        self.assertTrue(os.path.samestat(original, held.stat()))
        self.assertEqual(held.read_bytes(), raw)

    @unittest.skipUnless(os.name == "posix", "POSIX original custody")
    def test_edit_never_reports_an_unverified_retained_location(self):
        import sbtd_migration_files as files
        import sbtd_retirement as retirement

        config, original, raw, desired, candidate, execution = self._retirement_edit_fixture()
        journal, lstat = retirement._journal, files._lstat
        unlocatable = False

        def unavailable(path, *args):
            nonlocal unlocatable
            if path == execution["receipt_path"] and path.is_file():
                unlocatable = True
                raise OSError("isolated journal read unavailable")
            return journal(path, *args)

        def locate(path):
            if unlocatable and path.name.startswith(".sbtd-retirement-stage-"):
                return None
            return lstat(path)

        with (
            patch.object(retirement, "_journal", side_effect=unavailable),
            patch.object(files, "_lstat", side_effect=locate),
            self.assertRaises(ContractError) as refused,
        ):
            apply_candidate(candidate, **execution)
        self.assertTrue(unlocatable)
        self.assertEqual(refused.exception.code, "foreign-content-conflict")
        self.assertFalse(getattr(refused.exception, "retained_refs", []))
        self.assertEqual(config.read_bytes(), desired)
        held, = config.parent.glob(".sbtd-retirement-stage-*/*")
        self.assertTrue(os.path.samestat(original, held.stat()))
        self.assertEqual(held.read_bytes(), raw)

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "native ACL proof")
    def test_edit_refuses_unproved_metadata_on_the_captured_original(self):
        import sbtd_migration_files as files

        config, original, raw, desired, candidate, execution = self._retirement_edit_fixture()
        if sys.platform == "darwin":
            execution["expected"]["darwin_provenance"] = files._snapshot_darwin_file_provenance(
                config, candidate["before"],
            )
        check = "_require_plain_linux_acl" if sys.platform.startswith("linux") else "_require_plain_posix_permissions"
        native = getattr(files, check)
        declined = False

        def inspect(fd, *args, **kwargs):
            nonlocal declined
            if os.path.samestat(original, os.fstat(fd)) and not os.path.samestat(original, config.stat()):
                declined = True
                raise ContractError("privacy-unproven", "fixture cannot prove native metadata", exit_code=3)
            return native(fd, *args, **kwargs)

        with patch.object(files, check, side_effect=inspect), self.assertRaises(ContractError) as refused:
            apply_candidate(candidate, **execution)
        self.assertTrue(declined)
        self.assertFalse(execution["receipt_path"].exists())
        self.assertEqual(config.read_bytes(), desired)
        retained, = refused.exception.retained_refs
        held = Path(retained["path"])
        self.assertTrue(os.path.samestat(original, held.stat()))
        self.assertEqual(held.read_bytes(), raw)

    @unittest.skipUnless(os.name == "posix", "POSIX readback identity")
    def test_edit_does_not_persist_a_witness_for_a_changed_readback(self):
        import sbtd_migration_files as files

        config, original, raw, _, candidate, execution = self._retirement_edit_fixture()
        verify, lstat = files._verify_posix_permissions, files._lstat
        readback_finished = False

        def verified(info, *args):
            nonlocal readback_finished
            verify(info, *args)
            if info and os.path.samestat(config.stat(), info) and not os.path.samestat(original, info):
                readback_finished = True

        def observe(path):
            info = lstat(path)
            if readback_finished and path == config and info is not None:
                fields = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
                fields["st_mtime_ns"] += 1  # A different observation, without modifying the file.
                return os.stat_result(tuple(info), fields)
            return info

        with (
            patch.object(files, "_verify_posix_permissions", side_effect=verified),
            patch.object(files, "_lstat", side_effect=observe),
            self.assertRaises(ContractError) as refused,
        ):
            apply_candidate(candidate, **execution)
        self.assertTrue(readback_finished)
        self.assertFalse(execution["receipt_path"].exists())
        retained, = refused.exception.retained_refs
        held = Path(retained["path"])
        self.assertTrue(os.path.samestat(original, held.stat()))
        self.assertEqual(held.read_bytes(), raw)

    def test_receipt_save_failure_retains_a_measured_completion_for_rollback(self):
        for action in ("remove-file", "edit"):
            with self.subTest(action=action):
                self._assert_receipt_save_failure_keeps_original(action)

    def _assert_receipt_save_failure_keeps_original(self, action):
        config = self.home / "mcp.json"
        previous = self.vault / "previous.json"
        if action == "edit":
            self._write(previous, {"theme": "dark"}, omp_output=True)
        before = snapshot(previous)
        raw = self._write(config, {
            **({"theme": "dark"} if action == "edit" else {}),
            "mcpServers": {"sbtd-graft": self._server(self._global())},
        }, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", before, snapshot(config),
            {"path": str(previous), "state": before} if action == "edit" else None,
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        (candidate,) = render_candidates(report, purpose="reset")["candidates"]
        self.assertEqual(candidate["action"], action)
        execution = self._execution(candidate, action)
        backup = backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
        original = config.lstat()
        receipt = execution["receipt_path"]
        intent = receipt.with_name(receipt.name + ".intent")

        def persist(path, document, **kwargs):
            if path == receipt:
                self.assertEqual(config.exists(), action == "edit")
                raise OSError("injected receipt write failure")
            if path == intent:
                self.assertEqual(config.read_bytes(), raw)
            return save_document(path, document, **kwargs)

        with patch("sbtd_migration_files.save_document", side_effect=persist):
            with self.assertRaises(ContractError) as refused:
                apply_candidate(candidate, **execution)
        outcome = refused.exception.details["retirement_outcome"]
        retained, = refused.exception.retained_refs
        held = Path(retained["path"])
        self.assertEqual(held.read_bytes(), raw)
        self.assertTrue(os.path.samestat(original, held.lstat()))
        self.assertEqual((outcome["writes"], outcome["receipt_path"]), (1, None))
        self.assertEqual(outcome["backup_ref"], backup)
        self.assertEqual(snapshot(config), candidate["desired"])
        intended = json.loads(intent.read_bytes())["payload"]["transition"]
        self.assertEqual(intended["plan_id"], execution["plan_id"])
        self.assertEqual(intended["backup_ref"], backup)
        self.assertEqual(intended["mode_before"], candidate["mode"])
        self.assertEqual(intended["after"], candidate["desired"])
        if os.name == "nt":
            self.assertEqual(intended["windows_acl_digest"], candidate["windows_acl_digest"])
            self.assertEqual(
                intended["windows_acl_digest_after"], candidate["windows_acl_digest"] if action == "edit" else None,
            )
        elif os.name == "posix":
            self.assertEqual(intended["posix_owner"], [original.st_uid, original.st_gid])
            self.assertEqual(intended["posix_owner_after"], [original.st_uid, original.st_gid] if action == "edit" else None)
        self.assertFalse(receipt.exists())

        with self.assertRaises(ContractError) as interrupted:
            reconcile_candidate(candidate, **execution)
        self.assertEqual(interrupted.exception.code, "retirement-interrupted")
        completion = outcome["retirement_completion"]
        skipped = reconcile_candidate(candidate, **execution, retirement_completion=completion)
        self.assertEqual((skipped["result"], skipped["writes"]), ("skipped-complete", 0))
        restore = {
            "scope": config.parent, "vault": self.vault, "target": config, "backup_path": execution["backup_path"],
            "expected": {
                **candidate["desired"], "mode": candidate["mode"] if action == "edit" else None,
                **({"windows_acl_digest": candidate["windows_acl_digest"]} if action == "edit" and os.name == "nt" else {}),
            },
            "retirement_completion": completion,
        }
        with self.assertRaises(ContractError) as wrong_plan:
            restore_candidate(receipt, **restore, plan_id=_sha(b"different plan"))
        self.assertEqual(wrong_plan.exception.code, "binding-violation")
        self.assertEqual(snapshot(config), candidate["desired"])
        restore_candidate(receipt, **restore, plan_id=execution["plan_id"])
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(_mode(config), candidate["mode"])
        if os.name == "posix":
            restored_stat = config.lstat()
            self.assertEqual((restored_stat.st_uid, restored_stat.st_gid), (original.st_uid, original.st_gid))

    def test_intent_does_not_claim_a_users_matching_edit(self):
        config = self.home / "mcp.json"
        previous = {"theme": "dark"}
        historic = self.vault / "historic.json"
        old = self._write(historic, previous)
        raw = self._write(config, {**previous, "mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        before = snapshot(historic)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", before, snapshot(config),
            {"path": str(historic), "state": before},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        (candidate,) = render_candidates(report, purpose="reset")["candidates"]
        execution = self._execution(candidate, "interrupted")
        backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
        with patch("sbtd_migration_files.write_file", side_effect=OSError("injected interruption")):
            with self.assertRaises(ContractError) as error:
                apply_candidate(candidate, **execution)
        self.assertEqual(error.exception.details["writes"], 0)
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(reconcile_candidate(candidate, **execution)["result"], "retryable-before")

        config.write_bytes(old)
        with self.assertRaises(ContractError) as conflict:
            reconcile_candidate(candidate, **execution)
        self.assertEqual(conflict.exception.code, "retirement-interrupted")
        self.assertIsNone(conflict.exception.details["writes"])
        self.assertFalse(execution["receipt_path"].exists())
        with self.assertRaises(ContractError) as restore:
            restore_candidate(
                execution["receipt_path"], target=config, scope=config.parent, vault=self.vault,
                plan_id=execution["plan_id"], backup_path=execution["backup_path"],
                expected={**candidate["desired"], "mode": candidate["mode"],
                          "windows_acl_digest": candidate.get("windows_acl_digest")},
            )
        self.assertEqual(restore.exception.code, "retirement-interrupted")
        self.assertEqual(config.read_bytes(), old)
        self.assertEqual(execution["backup_path"].read_bytes(), raw)

    @unittest.skipUnless(os.name == "nt", "Windows ACL semantics")
    def test_windows_remove_and_restore_preserves_native_descriptor(self):
        import sbtd_retirement_permissions as native

        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        original_mode = _mode(config)
        original_acl = native_file_acl(config, world_rights="ReadAttributes")
        self.assertTrue("D:P" in original_acl and "(D;" in original_acl and ";;;WD)" in original_acl)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        candidate = render_candidates(report, purpose="reset")["candidates"][0]
        self.assertEqual(candidate["windows_acl_digest"], report["items"][0]["windows_acl_digest"])
        old_report = {**report, "items": [
            {key: value for key, value in item.items() if key != "windows_acl_digest"} for item in report["items"]
        ]}
        self.assertFalse(render_candidates(old_report, purpose="check")["stop"])
        self.assertTrue(render_candidates(old_report, purpose="reset")["stop"])
        expected = {**candidate["before"], "mode": original_mode, "windows_acl_digest": candidate["windows_acl_digest"]}
        receipt = self.vault / "retirement.json"
        plan_id = _sha(b"native retirement plan")
        with self.assertRaises(ContractError):
            apply_candidate(
                candidate, scope=config.parent, vault=self.vault,
                expected={**candidate["before"], "mode": original_mode}, receipt_path=receipt,
                plan_id=plan_id,
            )
        changed_acl = native_file_acl(config, world_rights="ReadData")
        self.assertTrue(changed_acl != original_acl)
        self.assertEqual(_mode(config), original_mode)
        self.assertEqual(config.read_bytes(), raw)
        self.assertTrue(render_candidates(report, purpose="reset")["stop"])
        with self.assertRaises(ContractError):
            apply_candidate(
                candidate, scope=config.parent, vault=self.vault, expected=expected,
                receipt_path=receipt, plan_id=plan_id,
            )
        self.assertTrue(config.is_file())
        self.assertTrue(native_file_acl(config, world_rights="ReadAttributes") == original_acl)
        original_id = native.file_identity(config)
        disposed = []

        def dispose_after_witness(handle, *, read_only):
            if native._file_identity(handle) == original_id:
                self.assertFalse(config.exists())
                completed = json.loads(receipt.read_bytes())
                self.assertEqual(completed, _seal(completed["payload"], "receipt_id"))
                intent = json.loads(receipt.with_name(receipt.name + ".intent").read_bytes())
                self.assertEqual(completed["payload"]["intent_id"], intent["intent_id"])
                self.assertEqual(completed["payload"]["after"], {"type": "absent", "checksum": None})
                self.assertEqual(Path(completed["payload"]["backup_ref"]["path"]).read_bytes(), raw)
                disposed.append(True)
            delete(handle, read_only=read_only)

        delete = native._delete_handle
        with patch.object(native, "_delete_handle", side_effect=dispose_after_witness):
            retired = apply_candidate(
                candidate, scope=config.parent, vault=self.vault, expected=expected,
                receipt_path=receipt, plan_id=plan_id,
            )
        self.assertEqual(disposed, [True])
        self.assertEqual(list(config.parent.glob(".sbtd-migration-held-*")), [])
        self.assertFalse(config.exists())
        backup = Path(retired["backup_ref"]["path"])
        sidecar = backup.with_name(backup.name + ".windows-acl")
        self.assertTrue(sidecar.is_file())
        self.assertFalse(";;;WD)" in native_file_acl(backup))
        self.assertFalse(";;;WD)" in native_file_acl(sidecar))
        previous = apply_candidate(
            candidate, scope=config.parent, vault=self.vault, expected=expected,
            receipt_path=receipt, plan_id=plan_id,
        )
        self.assertEqual(previous["result"], "skipped-complete")
        after = {"type": "absent", "checksum": None, "mode": None}
        old_receipt = self.vault / "mode-only-retirement.json"
        old_payload = json.loads(receipt.read_bytes())["payload"]
        for key in ("plan_id", "candidate_digest", "scope", "receipt_path", "intent_id"):
            del old_payload[key]
        del old_payload["windows_acl_digest"], old_payload["windows_acl_digest_after"]
        old_receipt.write_bytes(canonical_json_bytes({
            "schema_version": 1,
            "payload": old_payload,
            "receipt_id": _sha(canonical_json_bytes(old_payload)),
        }))
        with self.assertRaises(ContractError) as error:
            restore_candidate(old_receipt, scope=config.parent, vault=self.vault, expected=after, target=config)
        self.assertEqual(error.exception.code, "state-conflict")
        self.assertFalse(config.exists())
        descriptor = sidecar.read_bytes()
        sidecar.write_bytes(b"not a security descriptor")
        with self.assertRaises(ContractError):
            restore_candidate(receipt, scope=config.parent, vault=self.vault, expected=after, target=config)
        self.assertFalse(config.exists())
        sidecar.write_bytes(descriptor)
        restore_candidate(receipt, scope=config.parent, vault=self.vault, expected=after, target=config)
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(_mode(config), original_mode)
        self.assertTrue(native_file_acl(config) == original_acl, "Windows owner, group and DACL changed")

    def _windows_private_artifact_fixture(self, label):
        parent = require_private_directory(self.vault / label, create=True)
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = """
$ErrorActionPreference = 'Stop'
$path = $env:SBTD_ACL_PATH
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl = Get-Acl -LiteralPath $path
$acl.SetSecurityDescriptorSddlForm("D:P(A;;FA;;;$me)", 'Access')
Set-Acl -LiteralPath $path -AclObject $acl
"""
        subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
            env={**os.environ, "SBTD_ACL_PATH": str(parent)}, check=True, capture_output=True, timeout=12,
        )
        dacl = native_file_acl(parent).split("D:", 1)[1]
        self.assertTrue(dacl.startswith("P") and dacl[dacl.index("("):].startswith("(A;;FA;;;"),
                        "fixture does not have a protected, non-inheritable allow ACE")

        config = self.home / f"{label}.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ), name=f"{label}-evidence.json")
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        candidate, = render_candidates(report, purpose="reset")["candidates"]
        execution = {**self._execution(candidate, label),
                     "receipt_path": parent / "receipt.json", "backup_path": parent / "original"}
        return config, raw, candidate, execution, dacl[dacl.index("("):]

    @unittest.skipUnless(os.name == "nt", "Windows ACL semantics")
    def test_windows_retirement_artifacts_use_protected_dacls_without_inheritance(self):
        config, raw, candidate, execution, owner_ace = self._windows_private_artifact_fixture("artifacts")
        backup, receipt = execution["backup_path"], execution["receipt_path"]
        backup_candidate(candidate, destination=backup, vault=self.vault)
        applied = apply_candidate(candidate, **execution)
        self.assertEqual((applied["writes"], applied["receipt_path"]), (1, str(receipt)))
        self.assertFalse(config.exists())
        self.assertEqual(backup.read_bytes(), raw)
        for artifact in (backup, backup.with_suffix(".windows-acl"), receipt.with_suffix(".json.intent"), receipt):
            with self.subTest(artifact=artifact.name):
                dacl = native_file_acl(artifact).split("D:", 1)[1]
                self.assertTrue(dacl.startswith("P") and dacl[dacl.index("("):] == owner_ace,
                                "artifact was not protected with only the fixture owner's ACE")
        self.assertEqual(apply_candidate(candidate, **execution)["result"], "skipped-complete")

    def test_disposal_refuses_a_changed_original_after_final_evidence_check(self):
        self._check_disposal_after_final_evidence_check("stat")

    @unittest.skipUnless(os.name == "nt", "requires native Windows original and published handles")
    def test_windows_disposal_refuses_changed_permissions_even_with_unchanged_stamp(self):
        self._check_disposal_after_final_evidence_check("permissions")

    def _check_disposal_after_final_evidence_check(self, signal):
        import sbtd_migration_files as files
        import sbtd_retirement as retirement
        import sbtd_retirement_permissions as windows

        for action in (("remove-file", "edit") if os.name == "nt" else ("remove-file",)):
            with self.subTest(action=action):
                if action == "edit":
                    config, original, raw, desired, candidate, execution = self._retirement_edit_fixture()
                else:
                    config = self.home / "cutoff-remove.json"
                    raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
                    evidence = self._evidence(_result(
                        str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
                    ))
                    report = inspect_retirement(selections=self._select(config), evidence=evidence)
                    candidate, = render_candidates(report, purpose="reset")["candidates"]
                    execution = self._execution(candidate, "cutoff-remove")
                    original = config.stat()
                    backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
                guards = retirement._retirement_guards
                checked = False
                observed_change = False

                def instrument(*args, **kwargs):
                    result = guards(*args, **kwargs)
                    dispose = result["before_dispose"]

                    @contextmanager
                    def final_guard():
                        with dispose() as recheck:
                            def finish():
                                nonlocal checked
                                recheck()
                                checked = True
                            yield finish

                    return {**result, "before_dispose": final_guard}

                if os.name == "nt":
                    identity = windows.file_identity(config)
                    reader = "_capture_file_permissions" if signal == "permissions" else "_basic_information"
                    read = getattr(windows, reader)

                    def observe(handle):
                        nonlocal observed_change
                        info = read(handle)
                        if checked and windows._file_identity(handle) == identity:
                            observed_change = True
                            if signal == "permissions":
                                return info + b"changed"  # Simulate a mismatch, never change an ACL.
                            info.ChangeTime += 1
                        return info

                    observation = patch.object(windows, reader, side_effect=observe)
                else:
                    read = files._lstat

                    def observe(path):
                        nonlocal observed_change
                        info = read(path)
                        if checked and info and os.path.samestat(info, original):
                            observed_change = True
                            return os.stat_result(tuple(info), {"st_mtime_ns": info.st_mtime_ns + 1})
                        return info

                    observation = patch.object(files, "_lstat", side_effect=observe)

                with patch.object(retirement, "_retirement_guards", side_effect=instrument), observation:
                    with self.assertRaises(ContractError) as refusal:
                        apply_candidate(candidate, **execution)
                self.assertTrue(observed_change)
                retained, = refusal.exception.retained_refs
                held = Path(retained["path"])
                self.assertTrue(os.path.samestat(original, held.stat()))
                self.assertEqual(held.read_bytes(), raw)
                self.assertTrue(execution["receipt_path"].is_file())
                if action == "edit":
                    self.assertEqual(config.read_bytes(), desired)
                else:
                    self.assertFalse(config.exists())

    @unittest.skipUnless(os.name == "nt", "Windows native evidence handles")
    def test_windows_retirement_keeps_original_when_disposal_evidence_changes(self):
        import sbtd_migration_files as files
        import sbtd_retirement_permissions as native

        read_original = files._require_windows_original
        read_stamp = native._basic_information
        for artifact in ("backup", "sidecar", "intent", "completion"):
            with self.subTest(artifact=artifact):
                config, raw, candidate, execution, _ = self._windows_private_artifact_fixture(f"late-{artifact}")
                backup, receipt = execution["backup_path"], execution["receipt_path"]
                backup_candidate(candidate, destination=backup, vault=self.vault)
                original = config.lstat()
                artifact_path = {
                    "backup": backup, "sidecar": backup.with_suffix(".windows-acl"),
                    "intent": receipt.with_suffix(".json.intent"), "completion": receipt,
                }[artifact]
                late = False
                changed = []

                def measure_live(*args):
                    nonlocal late
                    read_original(*args)
                    late = receipt.is_file()

                def observe_stamp(handle):
                    info = read_stamp(handle)
                    if late and native._file_identity(handle) == native.file_identity(artifact_path):
                        # Simulate a change signal without modifying the fixture DACL or bytes.
                        info.ChangeTime += 1
                        changed.append(True)
                    return info

                with (
                    patch.object(files, "_require_windows_original", side_effect=measure_live),
                    patch.object(native, "_basic_information", side_effect=observe_stamp),
                    self.assertRaises(ContractError) as refused,
                ):
                    apply_candidate(candidate, **execution)
                self.assertTrue(changed)
                outcome = refused.exception.details["retirement_outcome"]
                self.assertEqual((outcome["writes"], outcome["receipt_path"]), (1, str(receipt)))
                self.assertFalse(config.exists())
                retained, = refused.exception.retained_refs
                held = Path(retained["path"])
                self.assertTrue(os.path.samestat(original, held.lstat()))
                self.assertEqual((held.read_bytes(), backup.read_bytes()), (raw, raw))

    @unittest.skipUnless(os.name == "nt", "Windows ACL semantics")
    def test_windows_retirement_refuses_unproved_artifact_without_writing_bytes(self):
        import ctypes
        from ctypes import wintypes

        import sbtd_migration_files as files
        import sbtd_retirement_permissions as permissions

        api = files._win32()
        create, security, dispose = api.CreateFileW, api.GetSecurityInfo, permissions._delete_handle
        size = ctypes.WinDLL("kernel32", use_last_error=True).GetFileSizeEx
        size.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_longlong)]
        size.restype = wintypes.BOOL
        for artifact, attempt in (("backup", 1), ("sidecar", 2), ("intent", 1), ("completion", 2)):
            with self.subTest(artifact=artifact):
                config, raw, candidate, execution, _ = self._windows_private_artifact_fixture(artifact)
                backup, receipt = execution["backup_path"], execution["receipt_path"]
                parent = backup.parent
                if artifact in {"intent", "completion"}:
                    backup_candidate(candidate, destination=backup, vault=self.vault)
                created, denied, refused_sizes = [], [], []

                def observe_creation(name, access, share, attributes, disposition, flags, template):
                    handle = create(name, access, share, attributes, disposition, flags, template)
                    if disposition == 1 and Path(name).parent.name == parent.name:
                        if handle not in (None, ctypes.c_void_p(-1).value):
                            created.append(handle)
                    return handle

                def refuse_readback(handle, *args):
                    if len(created) == attempt and created[-1] == handle and not denied:
                        denied.append(handle)
                        return 5  # ERROR_ACCESS_DENIED; leave the actual DACL unchanged.
                    return security(handle, *args)

                def measure_before_disposal(handle, *, read_only):
                    if denied == [handle] and not refused_sizes:
                        length = ctypes.c_longlong()
                        self.assertTrue(size(handle, ctypes.byref(length)), "cannot measure the refused file")
                        refused_sizes.append(length.value)
                    dispose(handle, read_only=read_only)

                with (
                    patch.object(api, "CreateFileW", side_effect=observe_creation),
                    patch.object(api, "GetSecurityInfo", side_effect=refuse_readback),
                    patch.object(permissions, "_delete_handle", side_effect=measure_before_disposal),
                ):
                    if artifact == "completion":
                        with self.assertRaises(ContractError) as refused:
                            apply_candidate(candidate, **execution)
                        applied = refused.exception.details["retirement_outcome"]
                        retained, = refused.exception.retained_refs
                        self.assertEqual(Path(retained["path"]).read_bytes(), raw)
                        self.assertEqual((applied["writes"], applied["receipt_path"]), (1, None))
                    else:
                        with self.assertRaises(ContractError) as refused:
                            if artifact == "intent":
                                apply_candidate(candidate, **execution)
                            else:
                                backup_candidate(candidate, destination=backup, vault=self.vault)
                        self.assertEqual(refused.exception.code, "privacy-unproven")

                self.assertEqual(refused_sizes, [0])
                preserved = []
                if artifact != "backup":
                    preserved.append(backup)
                    self.assertEqual(backup.read_bytes(), raw)
                if artifact in {"intent", "completion"}:
                    preserved.append(backup.with_suffix(".windows-acl"))
                if artifact == "completion":
                    preserved.append(receipt.with_suffix(".json.intent"))
                    self.assertFalse(config.exists())
                    reconciled = reconcile_candidate(
                        candidate, **execution, retirement_completion=applied["retirement_completion"],
                    )
                    self.assertEqual((reconciled["result"], reconciled["writes"]), ("skipped-complete", 0))
                else:
                    self.assertEqual(config.read_bytes(), raw)
                self.assertCountEqual(list(parent.iterdir()), preserved)

    @unittest.skipUnless(os.name == "nt", "Windows ACL semantics")
    def test_windows_authority_documents_require_private_files_and_every_vault_parent(self):
        first = require_private_directory(self.vault / "first", create=True)
        second = require_private_directory(first / "second", create=True)
        config = self.home / "mcp.json"
        before = self.vault / "user-backup.json"
        self._write(before, {"theme": "dark"})
        native_file_acl(before, world_rights="ReadAttributes")
        original = snapshot(before)
        raw = self._write(config, {
            "theme": "dark", "mcpServers": {"sbtd-graft": self._server(self._global())},
        }, omp_output=True)
        native_file_acl(config, world_rights="ReadAttributes")
        result = _result(str(config), "json", "graft-omp-mcp", original, snapshot(config),
                         {"path": str(before), "state": original})
        nested = self._evidence(result, name="first/second/results.json")
        separate = self._evidence(result, name="other-results.json")
        self.assertEqual(Path(nested[0]["path"]).parent, second)
        report = inspect_retirement(selections=self._select(config), evidence=nested)
        self.assertTrue(report["items"][0]["write_authority"])

        native_file_acl(first, world_rights="ReadAttributes")
        native_file_acl(Path(separate[0]["path"]), world_rights="ReadAttributes")
        for evidence in (nested, separate):
            with self.subTest(evidence=evidence), self.assertRaises(ContractError) as error:
                inspect_retirement(selections=self._select(config), evidence=evidence)
            self.assertEqual(error.exception.code, "privacy-unproven")
        self.assertEqual(config.read_bytes(), raw)

    def test_preexisting_same_shape_and_noop_are_not_claimed(self):
        config = self.home / "mcp.json"
        root = self.home / "project"
        root.mkdir()
        key = "sbtd-graft-" + hashlib.sha256(str(root).encode()).hexdigest()[:16]
        document = {"mcpServers": {key: self._server(self._fixed(root), cwd=str(root)), "other": {"type": "stdio", "command": "keep"}}}
        raw = self._write(config, document)
        backup = self.vault / "original.json"
        backup.write_bytes(raw)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp",
            snapshot(config), snapshot(config),
            {"path": str(backup), "state": snapshot(config)},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        self.assertFalse(any(item.get("write_authority") for item in report["items"]))
        self.assertEqual(config.read_bytes(), raw)

    def test_noop_accepts_a_bound_backup_copy_without_claiming_the_entry(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}})
        state = snapshot(config)
        original = self.home / "never-opened-rc2-original"
        copy = self.vault / "original-copy"
        copy.write_bytes(raw)
        copy.chmod(0o600)
        (binding,) = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", state, state, {"path": str(original), "state": state},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=[
            {**binding, "backup_copies": {str(original): str(copy)}},
        ])
        (item,) = report["items"]
        self.assertEqual(item["verification"], "unproven")
        self.assertFalse(item["write_authority"])
        self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
        self.assertFalse(original.exists())
        self.assertEqual(config.read_bytes(), raw)

    def test_same_post_state_with_conflicting_originals_is_not_verified_in_either_order(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        before = self.vault / "prior.json"
        self._write(before, {})
        original = snapshot(before)
        after = snapshot(config)
        creation = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, after,
        ), name="created.json")
        replacement = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", original, after, {"path": str(before), "state": original},
        ), name="changed.json")
        self.assertEqual(render_candidates(
            inspect_retirement(selections=self._select(config), evidence=creation), purpose="reset",
        )["candidates"][0]["action"], "remove-file")
        self.assertEqual(render_candidates(
            inspect_retirement(selections=self._select(config), evidence=replacement), purpose="reset",
        )["candidates"][0]["action"], "edit")
        for evidence in (creation + replacement, replacement + creation):
            report = inspect_retirement(selections=self._select(config), evidence=evidence)
            (item,) = report["items"]
            self.assertEqual(item["verification"], "not-verified")
            self.assertFalse(item["write_authority"])
            view = render_candidates(report, purpose="reset")
            self.assertTrue(view["stop"])
            self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_current_state_deployment_observation_does_not_prove_a_write(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        result = _result(str(config), "json", "graft-omp-mcp",
                         {"type": "absent", "checksum": None}, snapshot(config))
        manifest = _seal({
            "shared_operations": [_configure_operation(config, "json", "graft-omp-mcp", result)],
            "projects": [],
        }, "manifest_id")
        manifest_file = self.vault / "manifest.json"
        manifest_file.write_bytes(canonical_json_bytes(manifest))
        historical = {"manifest_id": manifest["manifest_id"], "shared_results": [result], "projects": []}
        observed = {**historical, "reconciliation": {"kind": "current-state", "historical_execution": "unknown"}}
        for phase, payload in (("executed", historical), ("observed", observed)):
            file = self.vault / f"{phase}.json"
            file.write_bytes(canonical_json_bytes(_seal(payload, "deployment_id")))
            evidence = [{"kind": "manifest-deployment", "manifest": str(manifest_file), "deployment": str(file)}]
            report = inspect_retirement(selections=self._select(config), evidence=evidence)
            (item,) = report["items"]
            self.assertEqual(item["write_authority"], phase == "executed")
        self.assertEqual(config.read_bytes(), raw)

    def test_manifest_deployment_requires_one_exact_successful_operation(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        row = _result(str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config))
        operation = _configure_operation(config, "json", "graft-omp-mcp", row)
        other = operation_id("deploy", row["resource_id"], "graft-hooks")
        manifest_path, deployment_path = self.vault / "manifest.json", self.vault / "deployment.json"
        evidence = [{"kind": "manifest-deployment", "manifest": str(manifest_path), "deployment": str(deployment_path)}]
        selections = self._select(config)
        for name, operations, results in (
            ("exact", [operation], [row]),
            ("misdeclared", [{**operation, "operation_id": other}], [
                {**row, "operation_ids": [other, operation["operation_id"]]},
            ]),
            ("extra-operation", [operation], [{**row, "operation_ids": [*row["operation_ids"], other]}]),
            ("duplicate-declaration", [operation, operation], [row]),
            ("contradictory-declaration", [operation, {
                **operation, "operation_id": other, "selector": "graft-hooks", "change": {"kind": "copy-file"},
            }], [row]),
            ("contradictory-result", [operation], [row, {**row, "status": "failed", "error": "write failed"}]),
            ("failed", [operation], [{**row, "status": "failed", "error": "write failed"}]),
            ("different-before", [{
                **operation, "before_requirement": {"kind": "state", "state": {"type": "file", "checksum": _sha(b"old")}},
            }], [row]),
            ("different-dependents", [operation], [{**row, "dependent_projects": [str(self.root / "other")]}]),
        ):
            with self.subTest(name=name):
                manifest = _seal({"shared_operations": operations, "projects": []}, "manifest_id")
                deployment = _seal({
                    "manifest_id": manifest["manifest_id"], "shared_results": results, "projects": [],
                }, "deployment_id")
                manifest_path.write_bytes(canonical_json_bytes(manifest))
                deployment_path.write_bytes(canonical_json_bytes(deployment))
                if name == "exact":
                    report = inspect_retirement(selections=selections, evidence=evidence)
                    (candidate,) = render_candidates(report, purpose="reset")["candidates"]
                    self.assertEqual(candidate["action"], "remove-file")
                else:
                    with self.assertRaises(ContractError) as rejected:
                        inspect_retirement(selections=selections, evidence=evidence)
                    self.assertEqual(rejected.exception.code, "binding-violation")
                self.assertEqual(config.read_bytes(), raw)

    def test_manifest_graft_edit_follows_the_exact_declared_apply_resource(self):
        project = self.home / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        original = self.vault / "agents-before.md"
        body = b"# User rules\n"
        original.write_bytes(body)
        agents.write_bytes(body + b"\n" + RC2_GRAFT_FENCE)
        before = snapshot(original)
        row = _result(
            str(agents), "markdown", "graft-agents",
            before, snapshot(agents), {"path": str(original), "state": before},
        )
        configure = _configure_operation(agents, "markdown", "graft-agents", row)
        resource = row["resource_id"]
        prior = {
            **configure, "phase": "apply", "selector": "whole-resource",
            "operation_id": operation_id("apply", resource, "whole-resource"),
            "change": {"kind": "copy-file", "source_ref": {"path": str(original), "state": before}},
            "before_requirement": {"kind": "state", "state": {"type": "absent", "checksum": None}},
        }
        configure["before_requirement"] = {"kind": "phase-after", "phase": "apply", "resource_id": resource}
        manifest_path, deployment_path = self.vault / "manifest.json", self.vault / "deployment.json"
        evidence = [{"kind": "manifest-deployment", "manifest": str(manifest_path), "deployment": str(deployment_path)}]
        selections = {"projects": [str(project)], "vault": str(self.vault)}
        for predecessor in (prior, {**prior, "operation_id": configure["operation_id"]}):
            with self.subTest(phase_id=predecessor["operation_id"]):
                manifest = _seal({"projects": [{
                    "root": str(project), "private_operations": [predecessor, configure],
                }]}, "manifest_id")
                deployment = _seal({
                    "manifest_id": manifest["manifest_id"],
                    "projects": [{"root": str(project), "private_results": [row]}],
                }, "deployment_id")
                manifest_path.write_bytes(canonical_json_bytes(manifest))
                deployment_path.write_bytes(canonical_json_bytes(deployment))
                if predecessor is prior:
                    report = inspect_retirement(selections=selections, evidence=evidence)
                    self.assertEqual(retirement_file_bytes(
                        report=report, purpose="cleanup", target=str(agents), before=agents.read_bytes(),
                    ), body)
                else:
                    with self.assertRaises(ContractError) as rejected:
                        inspect_retirement(selections=selections, evidence=evidence)
                    self.assertEqual(rejected.exception.code, "binding-violation")

    def test_migration_cli_rows_require_bound_deployment_evidence(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}})
        row = _result(str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config))
        receipt = self.vault / "migration-retry.json"
        binding = {"kind": "operation-results", "path": str(receipt)}
        deployment = _seal({
            "shared_results": [row],
            "reconciliation": {"kind": "current-state", "historical_execution": "unknown"},
        }, "deployment_id")
        for output in (
            {"deploymentEvidence": {"evidence": deployment}, "operationResults": [row]},
            {"deploymentEvidence": None, "operationResults": [row]},
            {"graftWiring": {"deploymentEvidence": {"evidence": deployment}, "operationResults": [row]}},
        ):
            with self.subTest(output=output):
                receipt.write_bytes(canonical_json_bytes(output))
                with self.assertRaises(ContractError) as rejected:
                    inspect_retirement(selections=self._select(config), evidence=[binding])
                self.assertEqual(rejected.exception.code, "binding-violation")
        self.assertEqual(config.read_bytes(), raw)

    def test_rollback_refuses_an_outside_backup_after_matching_the_post_state(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        (candidate,) = render_candidates(report, purpose="reset")["candidates"]
        execution = self._execution(candidate, "real-retirement")
        backup = backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
        outcome = apply_candidate(candidate, **execution)
        self.assertFalse(config.exists())
        outside = self.home / "original-outside-vault"
        outside.write_bytes(raw)
        outside.chmod(int(candidate["mode"], 8))
        self.assertEqual(snapshot(outside), backup["state"])
        legacy_payload = json.loads(Path(outcome["receipt_path"]).read_bytes())["payload"]
        for key in ("plan_id", "candidate_digest", "scope", "receipt_path", "intent_id"):
            del legacy_payload[key]
        legacy_payload["backup_ref"]["path"] = str(outside)
        moved_receipt = self.vault / "legacy-restore.json"
        moved_receipt.write_bytes(canonical_json_bytes(_seal(legacy_payload, "receipt_id")))
        after = {"type": "absent", "checksum": None, "mode": None}
        with self.assertRaises(ContractError) as error:
            restore_candidate(moved_receipt, scope=config.parent, vault=self.vault, expected=after, target=config)
        self.assertEqual(error.exception.code, "scope-conflict")
        self.assertFalse(config.exists())
        self.assertEqual(outside.read_bytes(), raw)
        restore_candidate(
            execution["receipt_path"], scope=config.parent, vault=self.vault, expected=after, target=config,
            plan_id=execution["plan_id"], backup_path=execution["backup_path"],
        )
        self.assertEqual(config.read_bytes(), raw)

    def test_vault_overlap_is_refused(self):
        config = self.home / "mcp.json"
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None},
            {"type": "file", "checksum": _sha(b"not installed")},
        ))
        with self.assertRaises(ContractError) as error:
            inspect_retirement(selections={
                "host": "omp",
                "configs": [{"role": "omp-mcp", "path": str(config)}],
                "projects": [str(self.root)],
                "vault": str(self.vault),
                "retiring_launchers": [],
            }, evidence=evidence)
        self.assertEqual(error.exception.code, "scope-conflict")

    def test_launcher_alias_is_reported_without_authorizing_a_config(self):
        config = self.home / "mcp.json"
        alias = self.home / "launcher-alias"
        try:
            alias.symlink_to(self.launcher)
        except OSError as error:
            if os.name == "nt" and error.winerror == 1314:
                self.skipTest("the Windows test user cannot create symbolic links")
            raise
        raw = self._write(config, {"mcpServers": {"custom": {"command": str(alias)}}})
        report = inspect_retirement(selections=self._select(config))
        view = render_candidates(report, purpose="reset")
        (item,) = view["blocked"]
        self.assertEqual((item["entry"], item["launcher"]["path"]), ("custom", str(alias)))
        self.assertFalse(item["recognized"])
        self.assertFalse(item["write_authority"])
        self.assertTrue(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

        self.launcher.unlink()
        selections = {**self._select(config), "retiring_launchers": []}
        dormant = inspect_retirement(selections=selections)
        for purpose in ("reset", "upgrade"):
            with self.subTest(purpose=purpose):
                view = render_candidates(dormant, purpose=purpose)
                (item,) = view["blocked"]
                self.assertEqual((item["status"], item["launcher"]["path"]), ("dangling", str(alias)))
                self.assertFalse(item["write_authority"])
                self.assertTrue(view["stop"])
                self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_launcher_case_alias_depends_on_physical_identity(self):
        config = self.home / "mcp.json"
        alias = self.launcher.with_name(self.launcher.name.upper())
        same = alias.exists()
        if not same:
            alias.write_bytes(self.launcher.read_bytes())
        raw = self._write(config, {"mcpServers": {"custom": {"command": str(alias)}}})
        report = inspect_retirement(selections=self._select(config))
        view = render_candidates(report, purpose="reset")
        self.assertEqual(view["stop"], same)
        self.assertEqual(view["candidates"], [])
        if same:
            (blocked,) = view["blocked"]
            self.assertEqual(blocked["launcher"]["path"], str(alias))
            self.assertFalse(blocked["write_authority"])
        else:
            self.assertEqual(view["blocked"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_distinct_hardlink_name_is_not_a_retiring_directory_entry(self):
        config = self.home / "mcp.json"
        alternate = self.launcher.with_name("keep-launcher.py")
        os.link(self.launcher, alternate)
        self.assertTrue(os.path.samefile(self.launcher, alternate))
        raw = self._write(config, {"mcpServers": {"custom": {"command": str(alternate)}}})
        report = inspect_retirement(selections=self._select(config))
        view = render_candidates(report, purpose="reset")
        self.assertFalse(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_other_script_with_producer_argv_is_not_claimed(self):
        config = self.home / "mcp.json"
        args = self._global()
        other = self.home / "third-party.py"
        other.write_bytes(b"inert fixture")
        args[2] = str(other)
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(args)}}, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        view = render_candidates(report, purpose="reset")
        self.assertFalse(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_project_registration_is_observation_only_even_with_a_receipt(self):
        config = self.home / "project" / ".omp" / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        selected = self._select(config)
        selected["configs"][0]["project_local"] = True
        report = inspect_retirement(selections=selected, evidence=evidence)
        view = render_candidates(report, purpose="upgrade")
        (blocked,) = view["blocked"]
        self.assertTrue(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(view["global_effects"], [])
        self.assertFalse(blocked["write_authority"])
        self.assertEqual(config.read_bytes(), raw)

    def test_replacement_cannot_restore_an_older_launcher_under_the_same_entry(self):
        config = self.home / "mcp.json"
        original_args = self._global()
        original_args[-1] = str(self.home / "older-cli.js")
        original = self.vault / "previous.json"
        old = self._write(original, {"mcpServers": {"sbtd-graft": self._server(original_args)}})
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        before = snapshot(original)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", before, snapshot(config),
            {"path": str(original), "state": before},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        view = render_candidates(report, purpose="reset")
        self.assertTrue(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertIn("older launcher dependency", view["blocked"][0]["reason"])
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(original.read_bytes(), old)

    def test_bound_upgrade_removes_the_replaced_key_without_replaying_old_launcher(self):
        older_args = self._global()
        older_args[5] = str(self.home / "old-node")
        project = self.root / "project"
        project.mkdir()
        descriptor = self.vault / "retirement-evidence.json"
        selections_by_host = {
            "omp": (".omp/agent/mcp.json", "omp-mcp"),
            "codex": (".codex/config.toml", "codex-mcp"),
        }
        for host, (name, role) in selections_by_host.items():
            config = self.home / name
            previous = self.vault / config.name
            config.parent.mkdir(parents=True, exist_ok=True)
            old_entry, new_entry = self._server(older_args), self._server(self._global())
            new_entry["args"][-1] = str(self.home / "node_modules/@nanonets/graft/dist/bin/graft.js")
            if host == "omp":
                # OMP's verified prior entry can rely on the default transport.
                del old_entry["type"]
                old_entry["enabled"] = "true"
                old_entry["envPolicy"] = None
                other = {"other": {"command": "keep"}}
                expected = canonical_json_bytes({"theme": "dark", "mcpServers": other})
                old = self._write(previous, {"theme": "dark", "mcpServers": {**other, "sbtd-graft": old_entry}})
                raw = canonical_json_bytes({"theme": "dark", "mcpServers": {**other, "sbtd-graft": new_entry}})
            else:
                del old_entry["type"], new_entry["type"]
                expected = b'# Keep comment\nmodel = "keep"\n[mcp_servers.other]\ncommand = "keep"\n'

                def configured(entry, env):
                    return expected + (
                        '\n[mcp_servers.sbtd-graft]\ncommand = ' + json.dumps(entry["command"])
                        + "\nargs = " + json.dumps(entry["args"]) + "\n" + env
                    ).encode()

                old = configured(old_entry, 'env = { DO_NOT_TRACK = "1", DNT = "1" }\n')
                raw = released_codex_mcp_bytes(old, {"sbtd-graft": new_entry})
                previous.write_bytes(old)
            config.write_bytes(raw)
            backup = {"path": str(previous), "state": snapshot(previous)}
            details = {
                "launcher": {
                    "path": str(self.launcher), "state": snapshot(self.launcher), "desired": snapshot(self.launcher),
                },
                "managed_digest": _sha(canonical_json_bytes(new_entry)),
                "before_managed_digest": _sha(canonical_json_bytes(old_entry)),
            }
            resource = {
                "id": resource_id("upgrade-host", str(config)), "kind": "mcp",
                "target": str(config), "source": {"path": str(self.launcher), "state": None},
                "classification": "unknown-drift", "decision": "replace",
                "before": snapshot(previous), "desired": snapshot(config), "details": details,
            }
            selections = self._select(config, host=host)
            selections["configs"] = [{"role": role, "path": str(config)}]
            for changed in (
                {"source": str(self.launcher)},
                {"source": {"path": str(self.home / "other-launcher"), "state": None}},
                {"details": {**details, "before_managed_digest": "0" * 64}},
            ):
                with self.subTest(host=host, changed=tuple(changed)):
                    bad = {**resource, **changed}
                    evidence = self._upgrade(bad, self._bound_row(bad, backup=backup))
                    view = render_candidates(
                        inspect_retirement(selections=selections, evidence=evidence), purpose="upgrade",
                    )
                    self.assertTrue(view["stop"])
                    self.assertEqual(view["candidates"], [])
                    self.assertEqual(config.read_bytes(), raw)
            if host == "omp":
                for before_bytes, after_bytes in ((BOM_UTF8 + old, raw), (old, raw + b"\n")):
                    # A BOM or noncanonical post-write JSON was not produced by the rc.2 claim.
                    with self.subTest(host=host, bom_before=before_bytes.startswith(BOM_UTF8)):
                        previous.write_bytes(before_bytes)
                        config.write_bytes(after_bytes)
                        bad_backup = {"path": str(previous), "state": snapshot(previous)}
                        bad = {**resource, "before": bad_backup["state"], "desired": snapshot(config)}
                        evidence = self._upgrade(bad, self._bound_row(bad, backup=bad_backup))
                        view = render_candidates(
                            inspect_retirement(selections=selections, evidence=evidence), purpose="upgrade",
                        )
                        self.assertTrue(view["stop"])
                        self.assertEqual(view["candidates"], [])
                previous.write_bytes(old)
                config.write_bytes(raw)
                # rc.2 treated literal policy as all env keys literal, not its default interpolation.
                literal = {**old_entry, "envPolicy": "literal"}
                self._write(previous, {"theme": "dark", "mcpServers": {**other, "sbtd-graft": literal}})
                bad_backup = {"path": str(previous), "state": snapshot(previous)}
                bad = {**resource, "before": bad_backup["state"], "details": {
                    **details, "before_managed_digest": _sha(canonical_json_bytes(literal)),
                }}
                evidence = self._upgrade(bad, self._bound_row(bad, backup=bad_backup))
                rejected = render_candidates(inspect_retirement(selections=selections, evidence=evidence), purpose="upgrade")
                self.assertTrue(rejected["stop"])
                self.assertEqual(rejected["candidates"], [])
                self.assertEqual(config.read_bytes(), raw)
                previous.write_bytes(old)
            else:
                changed_raw = raw.replace(b"# Keep comment", b"# An unrelated new comment")
                config.write_bytes(changed_raw)
                bad = {**resource, "desired": snapshot(config)}
                evidence = self._upgrade(bad, self._bound_row(bad, backup=backup))
                rejected = render_candidates(inspect_retirement(selections=selections, evidence=evidence), purpose="upgrade")
                self.assertTrue(rejected["stop"])
                self.assertEqual(rejected["candidates"], [])
                self.assertEqual(config.read_bytes(), changed_raw)
                config.write_bytes(raw)

            # rc.2 sealed the reference after normalization and recorded the
            # original file hash and the hash of the renderer's exact output.
            evidence = self._upgrade(resource, self._bound_row(resource, backup=backup))
            descriptor.write_bytes(canonical_json_bytes(_seal({
                "schema": "sbtd-retirement-evidence/1", "items": evidence,
            }, "descriptor_id")))
            code, planned = self._onboard_cli(
                "cleanup-legacy", "--phase", "plan", "--projects-root", str(project),
                "--backup-root", str(self.vault), "--global-skills-dir", str(self.home / "skills"),
                "--retirement-evidence", str(descriptor),
            )
            self.assertEqual((code, planned["status"]), (0, "planned"), planned)
            plan = planned["cleanup_legacy"]
            (candidate,) = plan["plan"]["payload"]["graftRetirement"]["candidates"]
            self.assertEqual(candidate["path"], str(config))
            self.assertEqual(candidate["entries"], [{"role": role, "entry": "sbtd-graft"}])
            self.assertEqual(config.read_bytes(), raw)
            code, applied = self._onboard_cli(
                "cleanup-legacy", "--phase", "apply", "--plan", plan["plan_path"],
                "--confirm-cleanup", planned["plan_id"],
            )
            self.assertEqual((code, applied["status"]), (0, "cleaned"), applied)
            (result,) = applied["cleanup_legacy"]["receipt"]["payload"]["results"]
            self.assertEqual((result["path"], result["status"]), (str(config), "succeeded"))
            self.assertIs(result["writes"], True)
            retired = config.read_bytes()
            if host == "omp":
                self.assertEqual(retired, expected)
            else:
                self.assertIn(expected, retired)
                self.assertNotIn(b"sbtd-graft", retired)
            self.assertEqual(previous.read_bytes(), old)
            config.unlink()

    def test_matcher_only_group_preserves_detection_of_a_sibling_hook(self):
        config = self.home / "hooks.json"
        managed = self._released_hooks()
        matcher = {"matcher": "startup"}
        handler = managed["SessionStart"]
        self._write_hooks(config, {"SessionStart": [matcher, handler]})
        selections = self._select(config, host="codex")
        selections["configs"] = [{"role": "codex-hooks", "path": str(config)}]
        view = render_candidates(inspect_retirement(selections=selections), purpose="reset")
        (blocked,) = view["blocked"]
        self.assertTrue(view["stop"])
        self.assertEqual(blocked["launcher"]["path"], str(self.launcher))

        original = self.vault / "hooks-backup.json"
        old = self._write(original, {"hooks": {"SessionStart": [matcher]}})
        raw = self._write_hooks(config, {
            "SessionStart": [matcher, handler],
            **{event: [group] for event, group in managed.items() if event != "SessionStart"},
        })
        before = snapshot(original)
        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks", before, snapshot(config),
            {"path": str(original), "state": before},
        ))
        report = inspect_retirement(selections=selections, evidence=evidence)
        self.assertEqual(retirement_file_bytes(report=report, purpose="reset", target=str(config), before=raw), old)
        for malformed in ({"hooks": None}, {"hooks": ["invalid"]}, {"matcher": 3}, {"hook": [handler]}):
            unsafe = self._write(config, {"hooks": {"SessionStart": [malformed, handler]}})
            with self.subTest(malformed=malformed):
                report = inspect_retirement(selections=selections)
                self.assertEqual(report["status"], "blocked")
                self.assertEqual([(e["path"], e["code"]) for e in report["errors"]], [(str(config), "invalid-config")])
                self.assertTrue(render_candidates(report, purpose="reset")["stop"])
                self.assertEqual(config.read_bytes(), unsafe)

    def test_adjacent_hook_redirection_reports_dependency_without_ownership(self):
        config = self.home / "hooks.json"
        quote = (lambda value: f'"{value}"') if os.name == "nt" else shlex.quote
        launcher = f'"{self.launcher}">out'
        for tail in ("", f" hook --root {quote(str(self.home))} --node {quote(str(self.node))}"
                        f" --entry {quote(str(self.cli))} --event session-start"):
            with self.subTest(tail=tail):
                command = f"{quote(sys.executable)} -E -s {launcher}{tail}"
                raw = self._write(config, {"hooks": {"SessionStart": [{"hooks": [{"command": command}]}]}})
                evidence = self._evidence(_result(
                    str(config), "json", "graft-hooks", {"type": "absent", "checksum": None}, snapshot(config),
                ))
                selected = self._select(config, host="codex")
                selected["configs"] = [{"role": "codex-hooks", "path": str(config)}]
                report = inspect_retirement(selections=selected, evidence=evidence)
                view = render_candidates(report, purpose="reset")
                (blocked,) = view["blocked"]
                self.assertTrue(view["stop"])
                self.assertEqual(view["candidates"], [])
                self.assertEqual(blocked["launcher"]["path"], str(self.launcher))
                self.assertFalse(blocked["recognized"])
                self.assertFalse(blocked["write_authority"])
                self.assertEqual(config.read_bytes(), raw)

    def test_effective_codex_hook_variant_uses_selected_session_cwd_without_ownership(self):
        config = self.home / "hooks.json"
        outside = self.home / "other-project"
        project = self.home / "project"
        outside.mkdir()
        launcher = project / "tools with spaces" / self.launcher.name
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"launcher")
        join = subprocess.list2cmdline if os.name == "nt" else shlex.join
        relative = join([sys.executable, str(launcher.relative_to(project))])
        for handler, expected in (
            ({"command": relative}, True),
            ({"command": "unrelated", "commandWindows": relative}, os.name == "nt"),
            ({"command": relative, "commandWindows": "unrelated"}, os.name != "nt"),
        ):
            with self.subTest(handler=handler):
                raw = self._write(config, {"hooks": {"SessionStart": [{"hooks": [{"type": "command", **handler}]}]}})
                evidence = self._evidence(_result(
                    str(config), "json", "graft-hooks", {"type": "absent", "checksum": None}, snapshot(config),
                ))
                report = inspect_retirement(selections={
                    **self._select(config, host="codex"),
                    "configs": [{"role": "codex-hooks", "path": str(config), "codex_cwds": [str(outside), str(project)]}],
                    "retiring_launchers": [str(launcher)],
                }, evidence=evidence)
                view = render_candidates(report, purpose="reset")
                self.assertEqual(view["errors"], [])
                self.assertEqual(view["stop"], expected)
                self.assertEqual(view["candidates"], [])
                if expected:
                    (item,) = view["blocked"]
                    self.assertEqual(item["launcher"]["path"], str(launcher))
                    self.assertFalse(item["recognized"])
                    self.assertFalse(item["write_authority"])
                self.assertEqual(config.read_bytes(), raw)

    def test_global_only_codex_home_and_relative_launchers_block_withdrawal(self):
        from sbtd_onboard_retirement import require_reset_launcher_dependencies_clear

        domain = self.root / "codex-selected-elsewhere"
        domain.mkdir()
        target = self.launcher.parent.parent
        environ = {"HOME": str(self.home), "USERPROFILE": str(self.home), "CODEX_HOME": str(domain)}
        home_prefix = "%USERPROFILE%" if os.name == "nt" else "$HOME"
        relative = self.launcher.relative_to(self.home).as_posix()
        cases = [
            ("codex-hooks", f'python -E -s "{home_prefix}/{relative}"', (), None, self.launcher),
            ("codex-mcp", "python", ("~/" + relative,), None, self.launcher),
            ("codex-mcp", "python", (relative,), "~", self.launcher),
            ("codex-mcp", "python", ("./" + relative,), None, None),
        ]
        if os.name == "posix":
            cases.append(("codex-hooks", f"""sh -c 'python "{home_prefix}/{relative}"'""", (), None, self.launcher))
        for role, command, args, cwd, expected in cases:
            with self.subTest(role=role, command=command, args=args):
                path = domain / ("hooks.json" if role == "codex-hooks" else "config.toml")
                if role == "codex-hooks":
                    raw = self._write(path, {"hooks": {"SessionStart": [{"hooks": [{"command": command}]}]}})
                else:
                    raw = (
                        f"[mcp_servers.custom]\ncommand = {json.dumps(command)}\nargs = {json.dumps(args)}\n"
                        + (f"cwd = {json.dumps(cwd)}\n" if cwd is not None else "")
                    ).encode()
                    path.write_bytes(raw)
                code, preview = self._onboard_cli(
                    "plan", "--action", "reset", "--platform", "codex",
                    "--global-skills-dir", str(self.home / "skills"), **environ,
                )
                self.assertEqual(code, 2, preview)
                self.assertTrue(preview["graftRetirement"]["blocked"])
                (item,) = preview["graftRetirement"]["items"]
                self.assertEqual(Path(item["launcher"]["path"]) if item["launcher"] else None, expected)
                self.assertTrue(item["at_risk"])
                self.assertFalse(item["write_authority"])
                selections = {"host": "codex", "projects": [], "configs": [{"role": role, "path": str(path)}]}
                for context in (environ, {}):
                    with self.assertRaises(ContractError) as caught:
                        require_reset_launcher_dependencies_clear(target, selections=selections, home=self.home, environ=context)
                    self.assertEqual(caught.exception.code, "launcher-dependency")
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(self.launcher.read_bytes(), b"launcher")
                path.unlink()

    @unittest.skipUnless(os.name == "posix", "POSIX hook quoting")
    def test_opaque_bash_options_do_not_clear_a_plausible_launcher(self):
        from sbtd_onboard_retirement import require_reset_launcher_dependencies_clear

        hooks = self.home / ".codex" / "hooks.json"
        selections = {"host": "codex", "projects": [], "configs": [{"role": "codex-hooks", "path": str(hooks)}]}
        target = self.launcher.parent.parent
        launch = shlex.join(["python", str(self.launcher)])
        literal = shlex.join(["echo", str(self.launcher)])
        ordinary = self.home / "ordinary.py"
        ordinary.write_bytes(b"# Inert fixture; never executed\n")
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            for options, body, blocked in (
                (["-O", "extglob", "-c"], launch, True),
                (["--noprofile", "-c"], literal, False),
                (["-O", "extglob", "-c"], "echo ordinary", False),
                (["-euc"], '"${UNBOUND_COMMAND}"', True),
                (["-ec"], "python -c 0", True),
                (["--unknown-mode"], "opaque-input", True),
                (["-euc"], literal, False),
                (["-e", "-u", "-c"], shlex.join(["python", str(ordinary), str(self.launcher)]), False),
            ):
                with self.subTest(options=options, blocked=blocked):
                    command = shlex.join(["bash", *options, body])
                    raw = self._write(hooks, {"hooks": {"SessionStart": [{"hooks": [{"command": command}]}]}})
                    report = inspect_retirement(selections={**selections, "retiring_launchers": [str(self.launcher)]})
                    view = render_candidates(report, purpose="reset")
                    self.assertEqual(view["stop"], blocked)
                    self.assertEqual(view["candidates"], [])
                    if blocked:
                        (item,) = view["blocked"]
                        self.assertIsNone(item["launcher"])
                        self.assertFalse(item["write_authority"])
                        with self.assertRaises(ContractError) as denied:
                            require_reset_launcher_dependencies_clear(target, selections=selections, home=self.home, environ={})
                        self.assertEqual(denied.exception.code, "launcher-dependency")
                    else:
                        self.assertEqual(report["items"], [])
                        require_reset_launcher_dependencies_clear(target, selections=selections, home=self.home, environ={})
                    self.assertEqual(hooks.read_bytes(), raw)
                    self.assertEqual(self.launcher.read_bytes(), b"launcher")

    def test_global_only_codex_literal_arguments_do_not_block_withdrawal(self):
        from sbtd_onboard_retirement import require_reset_launcher_dependencies_clear

        relative = "~/" + self.launcher.relative_to(self.home).as_posix()
        hooks = self.home / "hooks.json"
        config = self.home / "config.toml"
        ordinary = self.home / "ordinary.py"
        ordinary.write_bytes(b"# Inert fixture; never executed\n")
        home_ref = "%USERPROFILE%" if os.name == "nt" else "$HOME"
        separator = "&" if os.name == "nt" else ";"
        launcher_data = f'{home_ref}/{self.launcher.relative_to(self.home).as_posix()}'
        self._write(hooks, {"hooks": {"SessionStart": [{"hooks": [
            {"command": f'echo "{relative}"'},
            {"command": f'echo "{launcher_data}" {separator} echo ready'},
            {"command": f'echo "{self.launcher}" > out'},
            {"command": f'python "{ordinary}" "{relative}"'},
        ]}]}})
        config.write_bytes((
            '[mcp_servers.ordinary]\ncommand = "python"\n'
            f'args = {json.dumps([str(ordinary), relative, "${OPTION}"])}\n'
        ).encode())
        selections = {"host": "codex", "projects": [], "configs": [
            {"role": "codex-hooks", "path": str(hooks)}, {"role": "codex-mcp", "path": str(config)},
        ], "retiring_launchers": [str(self.launcher)]}
        self.assertEqual(inspect_retirement(selections=selections)["items"], [])
        require_reset_launcher_dependencies_clear(
            self.launcher.parent.parent, selections=selections, home=self.home, environ={},
        )

    @unittest.skipUnless(os.name == "posix", "POSIX hook environment assignments")
    def test_codex_shell_home_override_cannot_clear_a_launcher_dependency(self):
        from sbtd_onboard_retirement import require_reset_launcher_dependencies_clear

        target = self.launcher.parent.parent
        hooks = self.home / ".codex" / "hooks.json"
        selected = {"host": "codex", "projects": [], "configs": [{"role": "codex-hooks", "path": str(hooks)}]}
        environ = {"HOME": str(self.home)}
        operand = f'$HOME/{self.launcher.relative_to(target).as_posix()}'
        prefix = shlex.quote(str(target))
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            for command, blocked in (
                (f'HOME={prefix} sh -c {shlex.quote(f"python {operand}")}', True),
                (f'HOME={prefix}; sh -c {shlex.quote(f"python {operand}")}', True),
                (f'HOME={prefix} echo "{operand}"', False),
            ):
                with self.subTest(blocked=blocked):
                    raw = self._write(hooks, {"hooks": {"SessionStart": [{"hooks": [{"command": command}]}]}})
                    if blocked:
                        with self.assertRaises(ContractError) as denied:
                            require_reset_launcher_dependencies_clear(target, selections=selected, home=self.home, environ=environ)
                        self.assertEqual(denied.exception.code, "launcher-dependency")
                    else:
                        require_reset_launcher_dependencies_clear(target, selections=selected, home=self.home, environ=environ)
                    self.assertEqual(hooks.read_bytes(), raw)
                    self.assertEqual(self.launcher.read_bytes(), b"launcher")

    def test_changed_fixed_root_restores_original_and_keeps_third_party(self):
        config = self.home / "mcp.json"
        root = self.home / "project"
        root.mkdir()
        key = "sbtd-graft-" + hashlib.sha256(str(root).encode()).hexdigest()[:16]
        before = {"mcpServers": {"other": {"type": "stdio", "command": "keep"}}}
        after = {"mcpServers": {"other": before["mcpServers"]["other"], key: self._server(self._fixed(root), cwd=str(root))}}
        before_raw = (json.dumps(before, indent=2) + "\n").encode()
        backup = self.vault / "original.json"
        backup.write_bytes(before_raw)
        raw = self._write(config, after, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp",
            {"type": "file", "checksum": _sha(before_raw)},
            {"type": "file", "checksum": _sha(raw)},
            {"path": str(backup), "state": {"type": "file", "checksum": _sha(before_raw)}},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        item = next(row for row in report["items"] if row["entry"] == key)
        self.assertTrue(item["write_authority"])
        (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
        apply_candidate(
            candidate, scope=config.parent, vault=self.vault,
            expected={**candidate["before"], "mode": candidate["mode"],
                      "windows_acl_digest": candidate.get("windows_acl_digest")},
            receipt_path=self.vault / "fixed-receipt.json",
            plan_id=_sha(b"fixed retirement plan"),
        )
        restored = json.loads(config.read_text())
        self.assertEqual(restored["mcpServers"], {"other": {"type": "stdio", "command": "keep"}})
        self.assertEqual(_mode(config), candidate["mode"])

    def test_other_table_blocks_created_file_removal(self):
        config = self.home / "config.toml"
        text = (
            "[mcp_servers.sbtd-graft]\ncommand = \"/bin/python\"\nargs = "
            + json.dumps(self._global())
            + "\n[mcp_servers.sbtd-graft.env]\nDO_NOT_TRACK = \"1\"\nDNT = \"1\"\n\n[other]\nkeep = true\n"
        )
        config.write_bytes(text.encode())
        evidence = self._evidence(_result(
            str(config), "toml", "graft-mcp",
            {"type": "absent", "checksum": None}, snapshot(config),
        ))
        selections = self._select(config, host="codex")
        selections["configs"] = [{"role": "codex-mcp", "path": str(config)}]
        report = inspect_retirement(selections=selections, evidence=evidence)
        self.assertFalse(any(item.get("action") == "remove-file" for item in report["items"]))
        self.assertEqual(config.read_bytes(), text.encode())

    def test_symlink_is_not_reported_absent_and_missing_parent_is_not_blocked(self):
        target = self.home / "real.json"
        target.write_bytes(b'{"mcpServers":{"sbtd-graft":{"command":"x"}}}\n')
        link = self.home / "link.json"
        link.symlink_to(target)
        missing = self.home / "missing-parent" / "mcp.json"
        report = inspect_retirement(selections={
            "host": "omp",
            "configs": [{"role": "omp-mcp", "path": str(link)}, {"role": "omp-mcp", "path": str(missing)}],
            "projects": [],
            "vault": None,
            "retiring_launchers": [],
        })
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["errors"][0]["path"], str(link))
        self.assertFalse(any(item.get("path") == str(target) for item in report["items"]))
        self.assertNotIn("absent", {item.get("status") for item in report["items"]})
        fresh = inspect_retirement(selections={
            "host": "codex",
            "configs": [{"role": "codex-mcp", "path": str(missing)}, {"role": "codex-hooks", "path": str(missing)}],
            "projects": [],
            "vault": None,
            "retiring_launchers": [],
        })
        self.assertEqual(fresh["status"], "reported")
        self.assertEqual(fresh["items"], [])
        self.assertEqual(fresh["errors"], [])

    def test_present_retiring_launcher_blocks_unproven_entry(self):
        config = self.home / "mcp.json"
        self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global()), "other": {"command": "keep"}}})
        report = inspect_retirement(selections=self._select(config))
        self.assertTrue(report["items"][0]["at_risk"])
        self.assertFalse(report["items"][0]["write_authority"])
        view = render_candidates(report, purpose="reset")
        self.assertTrue(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), self.home.joinpath("mcp.json").read_bytes())

    def test_nested_launcher_under_replacement_footprint_blocks_without_ownership(self):
        config = self.home / "mcp.json"
        replacement = self.home / "skills" / "other-skill"
        launcher = replacement / "cache" / "old-onboard" / LEGACY_LAUNCHER_RELATIVE
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"launcher")
        args = self._global()
        args[2] = str(launcher)
        for key, recognized in (("sbtd-graft", True), ("foreign", False)):
            with self.subTest(key=key):
                raw = self._write(config, {"mcpServers": {key: self._server(args)}})
                report = inspect_retirement(selections={
                    **self._select(config), "replacement_roots": [str(replacement)],
                })
                view = render_candidates(report, purpose="upgrade")
                (item,) = view["blocked"]
                self.assertTrue(view["stop"])
                self.assertEqual(item["launcher"]["path"], str(launcher))
                self.assertIs(item["recognized"], recognized)
                self.assertFalse(item["write_authority"])
                self.assertEqual(view["candidates"], [])
                self.assertEqual(config.read_bytes(), raw)
                self.assertEqual(launcher.read_bytes(), b"launcher")

    def test_retirement_replay_refuses_a_new_alias_into_the_replacement_footprint(self):
        config = self.home / "mcp.json"
        backup = self.vault / "original-mcp.json"
        replacement = self.home / "skills" / "other-skill"
        launcher = replacement / "old-onboard" / LEGACY_LAUNCHER_RELATIVE
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"launcher")
        alias = self.home / "selected-alias"
        try:
            alias.symlink_to(self.node)
        except OSError as error:
            if os.name == "nt" and error.winerror == 1314:
                self.skipTest("the Windows test user cannot create symbolic links")
            raise
        original = {"mcpServers": {"foreign": {"command": str(alias)}}}
        old = self._write(backup, original)
        raw = self._write(config, {"mcpServers": {
            **original["mcpServers"], "sbtd-graft": self._server(self._global()),
        }}, omp_output=True)
        state = snapshot(backup)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", state, snapshot(config),
            {"path": str(backup), "state": state},
        ))
        report = inspect_retirement(selections={
            **self._select(config), "retiring_launchers": [], "replacement_roots": [str(replacement)],
        }, evidence=evidence)
        (candidate,) = render_candidates(merge_reports([report]), purpose="upgrade")["candidates"]
        self.assertEqual(render_candidate_bytes(raw, candidate), old)
        alias.unlink()
        alias.symlink_to(launcher)
        with self.assertRaises(ContractError) as caught:
            render_candidate_bytes(raw, candidate)
        self.assertEqual(caught.exception.code, "unsupported-operation")
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(backup.read_bytes(), old)

    def test_omp_bom_is_parsed_without_normalizing_retirement_evidence(self):
        config = self.home / "mcp.json"
        backup = self.vault / "original-mcp.json"
        old = b'{\n  "mcpServers": {"foreign": {"command": "keep"}}\n}\n'
        foreign = json.loads(old)["mcpServers"]
        root = self.home / "project é"
        root.mkdir()
        for key, record in (
            ("sbtd-graft", self._server(self._global())),
            (f"sbtd-graft-{_sha(str(root).encode())[:16]}", self._server(self._fixed(root), cwd=str(root))),
        ):
            output = canonical_json_bytes({"mcpServers": {**foreign, key: record}})
            for prior, raw, allowed in (
                (old, output, True),
                (BOM_UTF8 + old, output, False),
                (old, BOM_UTF8 + output, False),
                (BOM_UTF8 + old, BOM_UTF8 + output, False),
                (old, output + b"\n", False),
            ):
                with self.subTest(key=key, prior_bom=prior.startswith(BOM_UTF8), raw=raw == output, allowed=allowed):
                    config.write_bytes(raw)
                    backup.write_bytes(prior)
                    selections = self._select(config)
                    report = inspect_retirement(selections=selections)
                    self.assertEqual(report["errors"], [])
                    (item,) = render_candidates(report, purpose="reset")["blocked"]
                    self.assertEqual(item["before"]["checksum"], _sha(raw))
                    self.assertFalse(item["write_authority"])
                    state = snapshot(backup)
                    evidence = self._evidence(_result(
                        str(config), "json", "graft-omp-mcp", state, snapshot(config),
                        {"path": str(backup), "state": state},
                    ))
                    report = inspect_retirement(selections=selections, evidence=evidence)
                    view = render_candidates(report, purpose="reset")
                    self.assertEqual(view["errors"], [])
                    if allowed:
                        (candidate,) = view["candidates"]
                        self.assertEqual(render_candidate_bytes(raw, candidate), old)
                    else:
                        self.assertTrue(view["stop"])
                        self.assertEqual(view["candidates"], [])
                        self.assertFalse(report["items"][0]["write_authority"])
                    self.assertEqual(config.read_bytes(), raw)
                    self.assertEqual(backup.read_bytes(), prior)

    def test_drift_after_inspect_does_not_become_authority(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}}, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp",
            {"type": "absent", "checksum": None}, {"type": "file", "checksum": _sha(raw)},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        config.write_bytes(raw + b"\n")
        view = render_candidates(report, purpose="reset")
        self.assertEqual(view["candidates"], [])
        self.assertTrue(view["stop"])

    def test_manifest_mismatch_and_upgrade_reconcile_do_not_authorize(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}})
        manifest = {"schema_version": 1, "payload": {"shared_operations": []}, "manifest_id": "0" * 64}
        deployment = {
            "schema_version": 1,
            "payload": {"manifest_id": "1" * 64, "shared_results": [], "projects": []},
            "deployment_id": "2" * 64,
        }
        manifest_path = self.vault / "manifest.json"
        deployment_path = self.vault / "deployment.json"
        manifest_path.write_bytes(json.dumps(manifest).encode())
        deployment_path.write_bytes(json.dumps(deployment).encode())
        with self.assertRaises(Exception):
            inspect_retirement(selections=self._select(config), evidence=[{
                "kind": "manifest-deployment", "manifest": str(manifest_path), "deployment": str(deployment_path),
            }])
        plan_payload = {
            "plan_schema": "upgrade-plan",
            "resources": [{
                "id": "resource",
                "kind": "mcp",
                "target": str(config),
                "before": {"type": "absent", "checksum": None},
                "desired": {"type": "file", "checksum": _sha(raw)},
                "details": {"launcher": {"path": str(self.launcher)}},
            }],
        }
        from onboard_contracts import canonical_json_bytes
        plan = {"schema_version": 1, "payload": plan_payload, "plan_id": hashlib.sha256(canonical_json_bytes(plan_payload)).hexdigest()}
        receipt_payload = {
            "receipt_schema": "upgrade-receipt",
            "plan_id": plan["plan_id"],
            "resources": [{
                "id": "resource",
                "result": "reconciled",
                "mutated": False,
                "after": {"type": "file", "checksum": _sha(raw)},
                "backup_ref": None,
            }],
        }
        receipt = {
            "schema_version": 1,
            "payload": receipt_payload,
            "receipt_id": hashlib.sha256(canonical_json_bytes(receipt_payload)).hexdigest(),
        }
        plan_path = self.vault / "plan.json"
        receipt_path = self.vault / "upgrade-receipt.json"
        plan_path.write_bytes(json.dumps(plan).encode())
        receipt_path.write_bytes(json.dumps(receipt).encode())
        with self.assertRaises(ContractError) as caught:
            inspect_retirement(selections=self._select(config), evidence=[{
                "kind": "upgrade-plan-apply", "plan": str(plan_path), "receipt": str(receipt_path),
            }])
        self.assertEqual(caught.exception.code, "binding-violation")
        resource = {
            "id": "resource",
            "kind": "mcp",
            "target": str(config),
            "before": {"type": "absent", "checksum": None},
            "desired": {"type": "file", "checksum": _sha(raw)},
            "decision": "install",
            "details": {"launcher": {"path": str(self.launcher)}},
        }
        report = inspect_retirement(selections=self._select(config), evidence=self._upgrade(
            resource, self._bound_row(resource, result="reconciled", mutated=False),
        ))
        self.assertFalse(any(item.get("write_authority") for item in report["items"]))

    def test_fence_splice_preserves_project_body(self):
        project = self.home / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        body = b"user rules\n"
        produced = body + b"\n" + RC2_GRAFT_FENCE
        agents.write_bytes(produced)
        before = self.vault / "agents-before"
        before.write_bytes(body)
        evidence = self._evidence(_result(
            str(agents), "markdown", "graft-agents",
            {"type": "file", "checksum": _sha(body)},
            snapshot(agents),
            {"path": str(before), "state": {"type": "file", "checksum": _sha(body)}},
        ))
        report = inspect_retirement(selections={
            "host": None,
            "configs": [],
            "projects": [str(project)],
            "vault": str(self.vault),
            "retiring_launchers": [],
        }, evidence=evidence)
        self.assertEqual(report["items"][0]["path"], str(agents))
        self.assertEqual(report["items"][0]["body_policy"], "preserve")
        self.assertTrue(report["items"][0]["write_authority"])
        rendered = retirement_file_bytes(
            report=report, purpose="cleanup", target=str(agents), before=produced,
        )
        self.assertEqual(rendered, body)
        self.assertIn(HISTORY_DIRS[0], ("graft", ".graft"))

    def test_released_inline_fence_requires_bound_splice_and_preserves_wrapper_text(self):
        project = self.home / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        original = self.vault / "inline-fence-original.md"
        left = b"# Local rules\n\n<div data-source='retained'>"
        right = b"</div> trailing text\r\n"
        before_raw = left + b"<!-- graft:start -->\nstale producer body\n<!-- graft:end -->" + right
        live = left + RC2_GRAFT_FENCE.removesuffix(b"\n") + right
        original.write_bytes(before_raw)
        agents.write_bytes(live)
        selections = {"projects": [str(project)], "vault": str(self.vault)}
        report = inspect_retirement(selections=selections)
        (item,) = report["items"]
        self.assertEqual((item["entry"], item["write_authority"]), ("graft-fence", False))
        before = snapshot(original)
        receipt = self._evidence(_result(
            str(agents), "markdown", "graft-agents", before, snapshot(agents), {"path": str(original), "state": before},
        ))
        report = inspect_retirement(selections=selections, evidence=receipt)
        (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
        self.assertEqual(render_candidate_bytes(live, candidate), left + right)
        self.assertEqual(original.read_bytes(), before_raw)
        self.assertEqual(agents.read_bytes(), live)

        altered = live.replace(b"0.29.0", b"0.27.0")
        agents.write_bytes(altered)
        receipt = self._evidence(_result(
            str(agents), "markdown", "graft-agents", before, snapshot(agents), {"path": str(original), "state": before},
        ))
        report = inspect_retirement(selections=selections, evidence=receipt)
        (item,) = report["items"]
        self.assertEqual((item["entry"], item["write_authority"]), ("graft-fence", False))
        self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
        self.assertEqual(agents.read_bytes(), altered)

        ambiguous = altered.replace(b"\n\n", b"\n\nSee `<!-- graft:start -->` in the guide.\n", 1)
        agents.write_bytes(ambiguous)
        receipt = self._evidence(_result(
            str(agents), "markdown", "graft-agents", before, snapshot(agents), {"path": str(original), "state": before},
        ))
        report = inspect_retirement(selections=selections, evidence=receipt)
        (item,) = report["items"]
        self.assertFalse(item["write_authority"])
        self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
        self.assertEqual(agents.read_bytes(), ambiguous)

    def test_released_v210_fence_needs_matching_receipt_and_exact_body(self):
        project = self.home / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        original = self.vault / "fence-original.md"
        body = b"# User rules\n"
        original.write_bytes(body)
        before = snapshot(original)
        selections = {"projects": [str(project)], "vault": str(self.vault)}
        for fence, permitted in (
            (V200_GRAFT_FENCE, True),
            (V202_GRAFT_FENCE, True),
            (V210_GRAFT_FENCE, True),
            (V210_GRAFT_FENCE.replace(b"0.28.0", b"0.27.0"), False),
        ):
            with self.subTest(permitted=permitted):
                raw = body + b"\n" + fence
                agents.write_bytes(raw)
                unbound = inspect_retirement(selections=selections)
                self.assertEqual(render_candidates(unbound, purpose="cleanup")["candidates"], [])
                evidence = self._evidence(_result(
                    str(agents), "markdown", "graft-agents", before, snapshot(agents),
                    {"path": str(original), "state": before},
                ))
                report = inspect_retirement(selections=selections, evidence=evidence)
                view = render_candidates(report, purpose="cleanup")
                if permitted:
                    (candidate,) = view["candidates"]
                    self.assertEqual(render_candidate_bytes(raw, candidate), body)
                else:
                    self.assertEqual(view["candidates"], [])
                self.assertEqual(agents.read_bytes(), raw)

    def test_migration_template_fence_preserves_the_ordinary_body(self):
        project = self.home / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        prefix = b"# Frozen producer template\n\n"
        manifest_path, deployment_path = self.vault / "manifest.json", self.vault / "deployment.json"
        binding = {
            "kind": "manifest-deployment", "manifest": str(manifest_path), "deployment": str(deployment_path),
        }
        selections = {"projects": [str(project)], "vault": str(self.vault)}

        def evidence(raw, *, prior=None):
            agents.write_bytes(raw)
            backup = None
            before = {"type": "absent", "checksum": None}
            if prior is not None:
                previous = self.vault / "before-template.md"
                previous.write_bytes(prior)
                before = snapshot(previous)
                backup = {"path": str(previous), "state": before}
            row = _result(str(agents), "markdown", "graft-agents", before, snapshot(agents), backup)
            manifest = _seal({"projects": [{"root": str(project), "private_operations": [
                _configure_operation(agents, "markdown", "graft-agents", row),
            ]}]}, "manifest_id")
            deployment = _seal({"manifest_id": manifest["manifest_id"], "projects": [
                {"root": str(project), "private_results": [row]},
            ]}, "deployment_id")
            manifest_path.write_bytes(canonical_json_bytes(manifest))
            deployment_path.write_bytes(canonical_json_bytes(deployment))
            return self._evidence(row)

        # Substitute a compact template pin; use the actual archived fence bytes.
        with patch("sbtd_retirement._RC2_FENCE_PREFIX_SHA", _sha(prefix)):
            for raw in (
                b"user-owned prefix\n\n" + RC2_GRAFT_FENCE,
                prefix + RC2_GRAFT_FENCE + b"user suffix\n",
                prefix + V200_GRAFT_FENCE,
            ):
                evidence(raw)
                report = inspect_retirement(selections=selections, evidence=[binding])
                self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
            raw = prefix + RC2_GRAFT_FENCE
            loose = evidence(raw)
            report = inspect_retirement(selections=selections, evidence=loose)
            self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
            report = inspect_retirement(selections=selections, evidence=[binding])
            (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
            self.assertEqual((candidate["action"], candidate["body_policy"]), ("edit", "preserve"))
            self.assertIsNone(candidate["backup_ref"])
            self.assertEqual(retirement_file_bytes(report=report, purpose="upgrade", target=str(agents), before=raw), prefix)
            execution = self._execution(candidate, "created-fence")
            backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
            outcome = apply_candidate(candidate, **execution)
            self.assertEqual(agents.read_bytes(), prefix)
            restore_candidate(
                execution["receipt_path"], target=agents, scope=project, vault=self.vault,
                expected={**outcome["after"], "mode": candidate["mode"],
                          "windows_acl_digest": outcome.get("windows_acl_digest_after")},
                plan_id=execution["plan_id"], backup_path=execution["backup_path"],
            )
            self.assertEqual(agents.read_bytes(), raw)
            evidence(raw, prior=b"# Superseded by the rc.2 migration template\n")
            report = inspect_retirement(selections=selections, evidence=[binding])
            (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
            self.assertEqual(render_candidate_bytes(raw, candidate), prefix)
            # The template pin cannot launder the identical fence in a paused original.
            pause = (SCRIPTS.parent / "assets" / "migration-paused-agents.txt").read_bytes()
            evidence(raw, prior=pause + b"\n" + raw)
            report = inspect_retirement(selections=selections, evidence=[binding])
            self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
        with patch("sbtd_retirement._V20_FENCE_PREFIX_SHA", _sha(prefix)):
            for fence in (V200_GRAFT_FENCE, V202_GRAFT_FENCE):
                raw = prefix + fence
                evidence(raw)
                report = inspect_retirement(selections=selections, evidence=[binding])
                (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
                self.assertEqual(render_candidate_bytes(raw, candidate), prefix)
                self.assertEqual(agents.read_bytes(), raw)

        # The published pre-release uses v2.0.2's body with the newer template,
        # not the older template that originally shipped that same body.
        template = Path(__file__).with_name("fixtures") / "retirement-v2.1.0-rc.2-agents.txt"
        released_prefix = template.read_bytes().replace(b"\r\n", b"\n") + b"\n"
        for label, raw, permitted in (
            ("published", released_prefix + V202_GRAFT_FENCE, True),
            ("different-release-body", released_prefix + V200_GRAFT_FENCE, False),
            ("edited-template", released_prefix + b"\n" + V202_GRAFT_FENCE, False),
        ):
            with self.subTest(label=label):
                loose = evidence(raw)
                report = inspect_retirement(selections=selections, evidence=loose)
                self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
                report = inspect_retirement(selections=selections, evidence=[binding])
                view = render_candidates(report, purpose="cleanup")
                if permitted:
                    (candidate,) = view["candidates"]
                    self.assertEqual(candidate["action"], "edit")
                    self.assertEqual(render_candidate_bytes(raw, candidate), released_prefix)
                else:
                    self.assertEqual(view["candidates"], [])
                self.assertEqual(agents.read_bytes(), raw)

    def test_migration_fence_authenticates_the_signed_pause_stripped_body(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        project = self.home / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        body = "# Approved 项目规则\n".encode()
        pause = (SCRIPTS.parent / "assets" / "migration-paused-agents.txt").read_bytes() + b"\n"
        original, approval = (self.vault / name for name in ("paused-before", "approvals.json"))
        old_state = {"type": "file", "checksum": _sha(b"pre-approval rules")}
        fenced = body + b"\n" + RC2_GRAFT_FENCE
        manifest_path, deployment_path = (self.vault / name for name in ("manifest.json", "deployment.json"))
        binding = {"kind": "manifest-deployment", "manifest": str(manifest_path), "deployment": str(deployment_path)}
        selections = {"projects": [str(project)], "vault": str(self.vault)}
        key = Ed25519PrivateKey.generate()
        with (
            patch("sbtd_migration_plan._routing_approval_public_key", return_value=key.public_key()),
            patch("sbtd_retirement._RC2_FENCE_PREFIX_SHA", _sha(body + b"\n")),
        ):
            for name, approved, raw, rendered in (
                ("inserted", body, fenced, body),
                ("replaced", body + b"\n" + V210_GRAFT_FENCE, fenced, body + b"\n\n"),
                ("preexisting", fenced, fenced, None),
                ("invalid signature", body, fenced, None),
                ("changed body", body, b"# Another body\n\n" + RC2_GRAFT_FENCE, None),
            ):
                with self.subTest(name=name):
                    original.write_bytes(pause + approved)
                    candidate_ref = {"path": str(self.vault / "offline-signed-candidate"), "state": snapshot(original)}
                    backup = {"path": str(original), "state": snapshot(original)}
                    approval_payload = {"schema_version": 1, "items": [{
                        "role": "demo-project", "target_path": str(agents), "before": old_state,
                        "candidate_ref": candidate_ref, "basis": "fixture approval",
                    }]}
                    signature = base64.b64encode(key.sign(canonical_json_bytes(approval_payload))).decode()
                    agents.write_bytes(raw)
                    approval.write_bytes(canonical_json_bytes({
                        **approval_payload, "signature": "AA==" if name == "invalid signature" else signature,
                    }))
                    approval_ref = {"path": str(approval), "state": snapshot(approval)}
                    row = _result(str(agents), "markdown", "graft-agents", snapshot(original), snapshot(agents), backup)
                    deploy = _configure_operation(agents, "markdown", "graft-agents", row)
                    policy = archived_graft_policy()
                    deploy["change"]["source_ref"] = policy
                    deploy["ownership"] = {"kind": "template-source", "reference": policy}
                    deploy["before_requirement"] = {"kind": "phase-after", "phase": "apply", "resource_id": row["resource_id"]}
                    apply = {
                        **deploy, "phase": "apply", "selector": "approved-routing-replacement",
                        "operation_id": operation_id("apply", row["resource_id"], "approved-routing-replacement"),
                        "change": {"kind": "copy-file", "source_ref": candidate_ref},
                        "ownership": {
                            "kind": "approved-candidate", "reference": candidate_ref,
                            "approval_ref": approval_ref, "role": "demo-project",
                        },
                        "before_requirement": {"kind": "state", "state": old_state},
                    }
                    manifest = _seal({"routing_approvals": approval_ref, "projects": [{
                        "root": str(project), "private_operations": [apply, deploy],
                    }]}, "manifest_id")
                    manifest_path.write_bytes(canonical_json_bytes(manifest))
                    deployment_path.write_bytes(canonical_json_bytes(_seal({
                        "manifest_id": manifest["manifest_id"],
                        "projects": [{"root": str(project), "private_results": [row]}],
                    }, "deployment_id")))
                    report = inspect_retirement(selections=selections, evidence=[binding])
                    view = render_candidates(report, purpose="cleanup")
                    if rendered is None:
                        self.assertEqual(view["candidates"], [])
                        (item,) = view["preserved"]
                        self.assertFalse(item["write_authority"])
                    else:
                        (candidate,) = view["candidates"]
                        self.assertEqual(candidate["entries"], [{"role": "agents-fence", "entry": "graft-fence"}])
                        self.assertEqual(render_candidate_bytes(raw, candidate), rendered)
                    self.assertEqual(agents.read_bytes(), raw)
                    self.assertFalse(Path(candidate_ref["path"]).exists())

    def test_only_a_proven_fence_replacement_is_removed_without_replaying_old_body(self):
        project = self.home / "project"
        project.mkdir()
        agents = project / "AGENTS.md"
        backup = self.vault / "agents-before"
        body = b"user rules\n\n"
        older = b"<!-- graft:start -->\nprior rules\n<!-- graft:end -->\n"
        suffix = b"second user rules\n"
        selections = {"projects": [str(project)], "vault": str(self.vault)}
        for before, installed, expected in (
            (body, body + older, None),
            (body + older + suffix, body + RC2_GRAFT_FENCE + suffix, body + b"\n" + suffix),
            (body + older + suffix, body + RC2_GRAFT_FENCE + b"changed user rules\n", None),
            (body + older + older, body + RC2_GRAFT_FENCE, None),
        ):
            with self.subTest(installed_size=len(installed), expected=expected):
                backup.write_bytes(before)
                agents.write_bytes(installed)
                state = snapshot(backup)
                evidence = self._evidence(_result(
                    str(agents), "markdown", "graft-agents",
                    state, snapshot(agents), {"path": str(backup), "state": state},
                ))
                report = inspect_retirement(selections=selections, evidence=evidence)
                view = render_candidates(report, purpose="cleanup")
                if expected is None:
                    self.assertEqual(view["candidates"], [])
                    self.assertFalse(view["preserved"][0]["write_authority"])
                else:
                    (candidate,) = view["candidates"]
                    self.assertEqual(render_candidate_bytes(installed, candidate), expected)
                self.assertEqual(agents.read_bytes(), installed)

    def test_rc2_project_original_copy_preserves_live_mode_and_rollback(self):
        project = self.home / "project"
        agents = project / "AGENTS.md"
        identity = resource_id("markdown", str(agents))
        original = project / ".sbtd" / "installation-originals" / "20260101-020304-000000" / identity
        original.parent.mkdir(parents=True)
        body = b"# User rules\n"
        original.write_bytes(body)
        original.chmod(0o644)
        before = snapshot(original)
        installed = body + b"\n" + RC2_GRAFT_FENCE
        agents.write_bytes(installed)
        agents.chmod(0o640)
        live_mode = _mode(agents)
        result = _result(
            str(agents), "markdown", "graft-agents",
            before, snapshot(agents), {"path": str(original), "state": before},
        )
        receipt = self.vault / "rc2-output.json"
        receipt.write_bytes(canonical_json_bytes({"graftWiring": {"status": "success", "operationResults": [result]}}))
        binding = {"kind": "operation-results", "path": str(receipt)}
        selections = {"projects": [str(project)], "vault": str(self.vault)}
        with self.assertRaises(ContractError) as outside:
            inspect_retirement(selections=selections, evidence=[binding])
        self.assertEqual(outside.exception.code, "scope-conflict")
        copy = self.vault / "custodian-copy"
        copy.write_bytes(original.read_bytes())
        copy.chmod(0o600)
        original.unlink()
        payload = {
            "schema": "sbtd-retirement-evidence/1",
            "items": [{**binding, "backup_copies": {str(original): str(copy)}}],
        }
        descriptor = self.vault / "descriptor.json"
        descriptor.write_bytes(canonical_json_bytes(_seal(payload, "descriptor_id")))
        lstat = Path.lstat

        def do_not_probe_originals(path):
            self.assertFalse(path.is_relative_to(original.parents[1]), "inspected a project original")
            return lstat(path)

        with patch.object(Path, "lstat", do_not_probe_originals):
            report = inspect_retirement(selections=selections, evidence=[{"kind": "descriptor", "path": str(descriptor)}])
        (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
        self.assertEqual(candidate["backup_ref"], {"path": str(copy), "state": before})
        self.assertEqual(candidate["historical_mode"], "unknown")
        self.assertEqual(candidate["mode"], live_mode)
        if os.name == "posix":
            copy.chmod(0o644)
            with self.assertRaises(ContractError) as privacy:
                render_candidate_bytes(installed, candidate, vault=self.vault)
            self.assertEqual(privacy.exception.code, "privacy-unproven")
            copy.chmod(0o600)
        elif os.name == "nt":
            exposed = self.vault / "exposed-copy"
            exposed.write_bytes(body)
            native_file_acl(exposed, world_rights="ReadAttributes")
            with self.assertRaises(ContractError) as privacy:
                inspect_retirement(selections=selections, evidence=[
                    {**binding, "backup_copies": {str(original): str(exposed)}},
                ])
            self.assertEqual(privacy.exception.code, "privacy-unproven")
        execution = self._execution(candidate, "fence-retirement")
        backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
        outcome = apply_candidate(candidate, **execution)
        self.assertEqual(outcome["writes"], 1)
        self.assertEqual(agents.read_bytes(), body)
        self.assertEqual(_mode(agents), live_mode)
        restore_candidate(
            execution["receipt_path"], target=agents, scope=project, vault=self.vault,
            expected={**outcome["after"], "mode": live_mode,
                      "windows_acl_digest": outcome.get("windows_acl_digest_after")},
            plan_id=execution["plan_id"], backup_path=execution["backup_path"],
        )
        self.assertEqual(agents.read_bytes(), installed)
        self.assertEqual(_mode(agents), live_mode)
        self.assertEqual(copy.read_bytes(), body)
        self.assertFalse(original.exists())

    def test_copy_bindings_require_exact_unambiguous_receipt_sources_and_bytes(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {
            "theme": "dark", "mcpServers": {"sbtd-graft": self._server(self._global())},
        }, omp_output=True)
        copy = self.vault / "copy.json"
        before = self._write(copy, {"theme": "dark"}, mode=0o600)
        original = str(self.home / "historical-original")
        state = {"type": "file", "checksum": _sha(before)}
        result = _result(
            str(config), "json", "graft-omp-mcp",
            state, snapshot(config), {"path": original, "state": state},
        )
        (binding,) = self._evidence(result)
        receipt = Path(binding["path"])
        other_state = {"type": "file", "checksum": _sha(b"unselected bytes")}
        unrelated = _result(
            str(self.home / "unselected.json"), "json", "graft-omp-mcp",
            other_state, snapshot(config), {"path": original, "state": other_state},
        )
        selections = self._select(config)
        missing = str(self.vault / "unselected-copy")
        unknown = str(self.home / "unknown-original")
        for rows, copies, code in (
            ([result], {unknown: str(copy)}, "binding-violation"),
            ([result], {original: str(copy), unknown: missing}, "binding-violation"),
            ([result, unrelated], {original: str(copy)}, "binding-violation"),
            ([result], {original: str(config)}, "scope-conflict"),
        ):
            with self.subTest(rows=len(rows), copies=copies):
                receipt.write_bytes(canonical_json_bytes({"operationResults": rows}))
                with self.assertRaises(ContractError) as refused:
                    inspect_retirement(selections=selections, evidence=[{**binding, "backup_copies": copies}])
                self.assertEqual(refused.exception.code, code)
        conflicting = self._evidence(unrelated, name="conflicting-receipt.json")
        receipt.write_bytes(canonical_json_bytes({"operationResults": [result]}))
        mapped = {**binding, "backup_copies": {original: str(copy)}}
        for evidence in ([mapped, *conflicting], [*conflicting, mapped]):
            with self.assertRaises(ContractError) as refused:
                inspect_retirement(selections=selections, evidence=evidence)
            self.assertEqual(refused.exception.code, "binding-violation")
        unrelated["backup_ref"]["path"] = unknown
        receipt.write_bytes(canonical_json_bytes({"operationResults": [result, unrelated]}))
        evidence = [{**binding, "backup_copies": {original: str(copy), unknown: missing}}]
        report = inspect_retirement(selections=selections, evidence=evidence)
        self.assertTrue(report["items"][0]["write_authority"])
        alternate_source = str(self.home / "alternate-original")
        alternate = {**result, "backup_ref": {"path": alternate_source, "state": state}}
        (alternate_binding,) = self._evidence(alternate, name="alternate-receipt.json")
        conflict = inspect_retirement(selections=selections, evidence=[
            mapped, {**alternate_binding, "backup_copies": {alternate_source: str(copy)}},
        ])
        self.assertEqual(conflict["items"][0]["verification"], "not-verified")
        self.assertEqual(render_candidates(conflict, purpose="reset")["candidates"], [])
        manifest = _seal({"shared_operations": [
            _configure_operation(config, "json", "graft-omp-mcp", result),
        ]}, "manifest_id")
        deployment = _seal({"manifest_id": manifest["manifest_id"], "shared_results": [result]}, "deployment_id")
        manifest_path, deployment_path = self.vault / "manifest.json", self.vault / "deployment.json"
        manifest_path.write_bytes(canonical_json_bytes(manifest))
        deployment_path.write_bytes(canonical_json_bytes(deployment))
        report = inspect_retirement(selections=selections, evidence=[{
            "kind": "manifest-deployment", "manifest": str(manifest_path), "deployment": str(deployment_path),
            "backup_copies": {original: str(copy)},
        }])
        self.assertEqual(retirement_file_bytes(report=report, purpose="cleanup", target=str(config), before=raw), before)
        copy.write_bytes(b"changed bytes")
        with self.assertRaises(ContractError) as refused:
            inspect_retirement(selections=selections, evidence=evidence)
        self.assertEqual(refused.exception.code, "binding-violation")
        self.assertEqual(config.read_bytes(), raw)

    def test_rc2_upgrade_receipt_admits_bound_mutation_and_restores_original(self):
        config = self.home / "mcp.json"
        before_doc = {"theme": "dark"}
        before_raw = (json.dumps(before_doc, indent=2) + "\n").encode()
        backup = self.vault / "original.json"
        backup.write_bytes(before_raw)
        raw = canonical_json_bytes({"theme": "dark", "mcpServers": {"sbtd-graft": self._server(self._global())}})
        config.write_bytes(raw)
        before_state = {"type": "file", "checksum": _sha(before_raw)}
        after_state = {"type": "file", "checksum": _sha(raw)}
        resource = {
            "id": resource_id("upgrade-host", str(config)),
            "kind": "mcp",
            "target": str(config),
            "source": {"path": str(self.launcher), "state": None},
            "before": before_state,
            "desired": after_state,
            "decision": "replace",
            "details": {"launcher": {"path": str(self.launcher)}},
        }
        row = self._bound_row(resource, backup={"path": str(backup), "state": before_state})
        report = inspect_retirement(selections=self._select(config), evidence=self._upgrade(resource, row))
        item = report["items"][0]
        self.assertEqual(item["verification"], "proven")
        self.assertTrue(item["write_authority"])
        rendered = retirement_file_bytes(report=report, purpose="upgrade", target=str(config), before=raw)
        self.assertEqual(rendered, before_raw)

        moved_from = str(self.home / "retained" / "original.json")
        row["backup_ref"]["path"] = moved_from
        (binding,) = self._upgrade(resource, row)
        backup.chmod(0o600)
        report = inspect_retirement(selections=self._select(config), evidence=[
            {**binding, "backup_copies": {moved_from: str(backup)}},
        ])
        self.assertEqual(
            retirement_file_bytes(report=report, purpose="upgrade", target=str(config), before=raw), before_raw,
        )

    def test_cumulative_upgrade_receipt_requires_an_original_successful_write(self):
        config = self.home / "mcp.json"
        backup = self.vault / "original.json"
        original = self._write(backup, {"theme": "dark"})
        raw = canonical_json_bytes({"theme": "dark", "mcpServers": {"sbtd-graft": self._server(self._global())}})
        config.write_bytes(raw)
        resource = {
            "id": resource_id("upgrade-host", str(config)), "kind": "mcp", "target": str(config), "decision": "replace",
            "source": {"path": str(self.launcher), "state": None},
            "before": snapshot(backup), "desired": snapshot(config),
        }
        row = self._bound_row(resource, backup={"path": str(backup), "state": resource["before"]})

        def save(result, *, previous=None, sequence=0, **changes):
            (binding,) = self._upgrade(
                resource, {**row, **changes, "result": result}, previous=previous, sequence=sequence,
            )
            return binding, Path(binding["receipt"]).stem.removeprefix("upgrade-receipt-")

        success, success_id = save("succeeded")
        first, first_id = save("skipped-complete", previous=success_id, sequence=1)
        latest, _ = save("skipped-complete", previous=first_id, sequence=2)
        report = inspect_retirement(selections=self._select(config), evidence=[latest])
        (candidate,) = render_candidates(report, purpose="upgrade")["candidates"]
        self.assertEqual(candidate["evidence_paths"], [latest["plan"], latest["receipt"], first["receipt"], success["receipt"]])
        self.assertEqual(retirement_file_bytes(report=report, purpose="upgrade", target=str(config), before=raw), original)

        _observed, observed_id = save("reconciled")
        _first_observed, first_observed_id = save("skipped-complete", previous=observed_id, sequence=1)
        for previous, sequence, changes in (
            (first_observed_id, 2, {}),
            ("0" * 64, 1, {}),
            (success_id, 2, {}),
            (success_id, 1, {"created_parents": [str(self.home)]}),
        ):
            with self.subTest(previous=previous, sequence=sequence, changes=changes):
                binding, _ = save("skipped-complete", previous=previous, sequence=sequence, **changes)
                report = inspect_retirement(selections=self._select(config), evidence=[binding])
                self.assertEqual(render_candidates(report, purpose="upgrade")["candidates"], [])
                self.assertFalse(report["items"][0]["write_authority"])
        self.assertEqual(config.read_bytes(), raw)

    def test_upgrade_kind_mismatch_and_outside_backup_fail(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global())}})
        before_state = {"type": "absent", "checksum": None}
        after_state = {"type": "file", "checksum": _sha(raw)}
        resource = {
            "id": "mcp", "kind": "mcp", "target": str(config),
            "before": before_state, "desired": after_state, "decision": "install",
        }
        row = self._bound_row(resource)
        row["kind"] = "shell"
        with self.assertRaises(ContractError) as caught:
            inspect_retirement(selections=self._select(config), evidence=self._upgrade(resource, row))
        self.assertEqual(caught.exception.code, "binding-violation")
        outside = self.home / "outside.json"
        outside.write_bytes(b"{}\n")
        outside_state = {"type": "file", "checksum": _sha(b"{}\n")}
        replaced = {
            "id": "mcp", "kind": "mcp", "target": str(config),
            "before": outside_state, "desired": after_state, "decision": "replace",
        }
        with self.assertRaises(ContractError) as caught:
            inspect_retirement(selections=self._select(config), evidence=self._upgrade(
                replaced, self._bound_row(replaced, backup={"path": str(outside), "state": outside_state}),
            ))
        self.assertEqual(caught.exception.code, "scope-conflict")

    def test_missing_launcher_does_not_change_unproven_ownership(self):
        config = self.home / "mcp.json"
        self._write(config, {"mcpServers": {"sbtd-graft": self._server(self._global()), "other": {"command": "keep"}}})
        self.launcher.unlink()
        report = inspect_retirement(selections=self._select(config))
        item = report["items"][0]
        self.assertEqual(item["status"], "dangling")
        self.assertEqual(item["launcher"]["presence"], "absent")
        self.assertEqual(item["verification"], "unproven")
        self.assertFalse(item["write_authority"])
        view = render_candidates(report, purpose="reset")
        self.assertTrue(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(render_candidates(report, purpose="check")["stop"], False)

    def test_third_party_name_is_not_authorized(self):
        config = self.home / "mcp.json"
        self._write(config, {"mcpServers": {"sbtd-graft": {"type": "stdio", "command": "keep", "args": [], "env": {}}}})
        self.launcher.unlink()
        report = inspect_retirement(selections=self._select(config))
        self.assertFalse(any(item.get("write_authority") for item in report["items"]))
        self.assertFalse(any(item.get("status") == "dangling" for item in report["items"]))
        self.assertFalse(any(item.get("recognized") for item in report["items"]))

    def test_first_server_on_existing_object_restores_exact_original(self):
        config = self.home / "mcp.json"
        before_raw = (json.dumps({"theme": "dark"}, indent=2) + "\n").encode()
        backup = self.vault / "theme.json"
        backup.write_bytes(before_raw)
        raw = self._write(config, {
            "theme": "dark", "mcpServers": {"sbtd-graft": self._server(self._global())},
        }, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp",
            {"type": "file", "checksum": _sha(before_raw)},
            {"type": "file", "checksum": _sha(raw)},
            {"path": str(backup), "state": {"type": "file", "checksum": _sha(before_raw)}},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        self.assertTrue(report["items"][0]["write_authority"])
        self.assertEqual(
            retirement_file_bytes(report=report, purpose="upgrade", target=str(config), before=raw),
            before_raw,
        )

    def test_fixed_root_rewrite_does_not_resurrect_old_key(self):
        config = self.home / "mcp.json"
        root = self.home / "project"
        root.mkdir()
        key = "sbtd-graft-" + hashlib.sha256(str(root).encode()).hexdigest()[:16]
        before = {"mcpServers": {"other": {"command": "keep"}, key: self._server(self._fixed(root), cwd=str(root))}}
        after = {"mcpServers": {"other": {"command": "keep"}, "sbtd-graft": self._server(self._global())}}
        before_raw = (json.dumps(before, indent=2) + "\n").encode()
        backup = self.vault / "fixed.json"
        backup.write_bytes(before_raw)
        raw = self._write(config, after, omp_output=True)
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp",
            {"type": "file", "checksum": _sha(before_raw)},
            {"type": "file", "checksum": _sha(raw)},
            {"path": str(backup), "state": {"type": "file", "checksum": _sha(before_raw)}},
        ))
        report = inspect_retirement(selections=self._select(config), evidence=evidence)
        rendered = retirement_file_bytes(report=report, purpose="cleanup", target=str(config), before=raw)
        restored = json.loads(rendered)
        self.assertNotIn(key, restored["mcpServers"])
        self.assertNotIn("sbtd-graft", restored["mcpServers"])
        self.assertEqual(restored["mcpServers"]["other"], {"command": "keep"})

    @patch.dict(sys.modules, {"tomllib": None})
    def test_codex_fixed_root_retirement_serializes_toml_and_preserves_neighbors(self):
        config = self.home / "config.toml"
        root = self.home / "project"
        root.mkdir()
        fixed_key = "sbtd-graft-" + _sha(str(root).encode())[:16]
        neighbors = (
            '# Retain this user comment.\nmodel = "selected"  # retain inline trivia\n\n'
            '[mcp_servers.context7]\ncommand = "keep"\nargs = ["one", "two"]\n'
        )
        features = '[features]\nshell_tool = false # preserve this choice\n'
        sibling = '[mcp_servers.second]\ncommand = "another-tool" # keep this table\n'

        def table(key, argv, cwd=None):
            return (
                f"\n[mcp_servers.{key}]\ncommand = {json.dumps(str(self.home / 'python'))}\n"
                f"args = {json.dumps(argv)}\n"
                + (f"cwd = {json.dumps(str(cwd))}\n" if cwd is not None else "")
                + f"\n{features}\n[mcp_servers.{key}.env]\nDO_NOT_TRACK = '1'\nDNT = '1'\n\n{sibling}"
            )

        backup = self.vault / "fixed.toml"
        backup.write_bytes((neighbors + table(fixed_key, self._fixed(root), root)).encode())
        raw = released_codex_mcp_bytes(
            backup.read_bytes(), {"sbtd-graft": self._server(self._global())}, remove=(fixed_key,),
        )
        config.write_bytes(raw)
        before = snapshot(backup)
        evidence = self._evidence(_result(
            str(config), "toml", "graft-mcp", before, snapshot(config),
            {"path": str(backup), "state": before},
        ))
        selections = self._select(config, host="codex")
        selections["configs"] = [{"role": "codex-mcp", "path": str(config)}]
        hand_edit = (neighbors + table("sbtd-graft", self._global())).encode()
        for unexpected in (hand_edit, raw.replace(b"# retain inline trivia", b"# unrelated new comment")):
            config.write_bytes(unexpected)
            bad = self._evidence(_result(
                str(config), "toml", "graft-mcp", before, snapshot(config), {"path": str(backup), "state": before},
            ), name="unproven-toml-edit.json")
            report = inspect_retirement(selections=selections, evidence=bad)
            self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
            self.assertEqual(config.read_bytes(), unexpected)
        config.write_bytes(raw)
        report = inspect_retirement(selections=selections, evidence=evidence)
        (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
        self.assertEqual(candidate["action"], "edit")
        apply_candidate(
            candidate, scope=config.parent, vault=self.vault,
            expected={**candidate["before"], "mode": candidate["mode"],
                      "windows_acl_digest": candidate.get("windows_acl_digest")},
            receipt_path=self.vault / "toml-retirement.json",
            plan_id=_sha(b"toml retirement plan"),
        )
        retired = config.read_text(encoding="utf-8")
        for retained in (neighbors, features, sibling):
            self.assertIn(retained, retired)
        self.assertNotIn("sbtd-graft", retired)

    def test_renamed_mcp_key_is_watched_but_never_owned(self):
        config = self.home / "mcp.json"
        raw = self._write(config, {"mcpServers": {
            "renamed": self._server(self._global()),
            "unrelated": {"command": "elsewhere", "env": 7},
        }})
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        selections = self._select(config)
        report = inspect_retirement(selections=selections, evidence=evidence)
        (item,) = render_candidates(report, purpose="reset")["blocked"]
        self.assertEqual((item["entry"], item["verification"]), ("renamed", "unproven"))
        self.assertFalse(item["write_authority"])
        self.launcher.unlink()
        selections["retiring_launchers"] = []
        report = inspect_retirement(selections=selections, evidence=evidence)
        (item,) = report["items"]
        self.assertEqual((item["entry"], item["status"], item["verification"]), ("renamed", "dangling", "unproven"))
        self.assertTrue(render_candidates(report, purpose="reset")["stop"])
        self.assertEqual(config.read_bytes(), raw)

    def test_relative_execution_operands_need_a_proven_cwd(self):
        session = self.home / "session"
        (session / "bin").mkdir(parents=True)
        (session / "bin/fixture-tool").write_bytes(b"inert executable fixture\n")
        (session / "fixture-worker.py").write_bytes(b"# Inert fixture; never executed\n")
        executable = ["bin/fixture-tool"]
        python = str(self.home / "python")
        scripts = [[python, "-W", "ignore", "fixture-worker.py", "data.txt"]]
        if os.name == "nt":
            _, drive_less = os.path.splitdrive(session / "fixture-worker.py")
            scripts.append([python, drive_less])
        join = subprocess.list2cmdline if os.name == "nt" else shlex.join
        with patch.object(subprocess, "Popen", side_effect=AssertionError("inspection must not spawn")):
            for role, name, cwd_key, commands in (
                ("codex-hooks", "hooks.json", "codex_cwds", (executable, *scripts)),
                ("codex-mcp", "config.toml", "codex_cwds", (executable, *scripts)),
                ("omp-mcp", "mcp.json", "omp_cwds", (executable, *scripts)),
                ("codex-mcp", "config.toml", "omp_cwds", scripts),
            ):
                config = self.home / name
                for argv in commands:
                    with self.subTest(role=role, cwd_key=cwd_key, argv=argv):
                        command, *args = argv
                        if role == "codex-hooks":
                            raw = self._write(config, {"hooks": {"SessionStart": [{"hooks": [{"command": join(argv)}]}]}})
                        elif role == "codex-mcp":
                            raw = (
                                f'[mcp_servers.fixture]\ncommand = {json.dumps(command)}\nargs = {json.dumps(args)}\n'
                            ).encode()
                            config.write_bytes(raw)
                        else:
                            raw = self._write(config, {"mcpServers": {"fixture": {"command": command, "args": args}}})
                        row = {"role": role, "path": str(config), cwd_key: []}
                        selections = {"configs": [row], "retiring_launchers": [str(self.launcher)]}
                        if cwd_key == "omp_cwds":
                            selections["omp_environ"] = {"HOME": str(self.home)}
                        report = inspect_retirement(selections=selections)
                        (item,) = report["items"]
                        self.assertIsNone(item["launcher"])
                        self.assertTrue(item["at_risk"])
                        self.assertFalse(item["write_authority"])
                        self.assertTrue(render_candidates(report, purpose="reset")["stop"])

                        row[cwd_key] = [str(session)]
                        self.assertEqual(inspect_retirement(selections=selections)["items"], [])
                        self.assertEqual(config.read_bytes(), raw)

    def test_custom_mcp_entry_with_relative_launcher_and_explicit_cwd_is_watched(self):
        config = self.home / "mcp.json"
        path = self.launcher
        raw = self._write(config, {"mcpServers": {
            "custom": {"command": str(self.home / "python"), "cwd": str(path.parent), "args": [path.name]},
        }})
        report = inspect_retirement(selections=self._select(config))
        (item,) = render_candidates(report, purpose="reset")["blocked"]
        self.assertEqual((item["entry"], item["launcher"]["path"]), ("custom", str(path)))
        self.assertFalse(item["write_authority"])
        self.assertEqual(config.read_bytes(), raw)

    def test_codex_mcp_relative_args_use_only_selected_session_cwds(self):
        config = self.home / "config.toml"
        project = self.launcher.parent
        other = self.home / "other"
        other.mkdir()
        (other / self.launcher.name).write_bytes(b"unrelated installation")
        raw = (
            '[mcp_servers.sbtd-graft]\ncommand = "fixture-only"\n'
            f'args = [{json.dumps(self.launcher.name)}]\n'
        ).encode()
        config.write_bytes(raw)
        evidence = self._evidence(_result(
            str(config), "toml", "graft-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        row = {"role": "codex-mcp", "path": str(config)}
        selections = {
            **self._select(config, host="codex"), "configs": [row], "projects": [str(other), str(project)],
        }
        for selected, at_risk in (
            (selections, True),
            ({**selections, "projects": [], "configs": [{**row, "codex_cwds": [str(project)]}]}, True),
            ({**selections, "projects": [str(other)]}, False),
        ):
            with self.subTest(selected=selected):
                report = inspect_retirement(selections=selected, evidence=evidence)
                view = render_candidates(report, purpose="reset")
                self.assertEqual(view["errors"], [])
                self.assertEqual(view["stop"], at_risk)
                self.assertEqual(view["candidates"], [])
                if at_risk:
                    (item,) = view["blocked"]
                    self.assertEqual(item["launcher"]["path"], str(self.launcher))
                    self.assertFalse(item["recognized"])
                    self.assertFalse(item["write_authority"])
                else:
                    self.assertEqual(view["preserved"], [])
                self.assertEqual(config.read_bytes(), raw)

        explicit = raw + f"cwd = {json.dumps(str(other))}\n".encode()
        config.write_bytes(explicit)
        report = inspect_retirement(selections=selections)
        self.assertFalse(render_candidates(report, purpose="reset")["stop"])
        self.assertEqual(config.read_bytes(), explicit)

    def test_omp_expansion_and_relative_cwd_are_observation_only(self):
        config = self.home / "mcp.json"
        project = self.home / "projects" / "active"
        project.mkdir(parents=True)
        args = self._global()
        args[2] = "${HOME}/" + self.launcher.relative_to(self.home).as_posix()
        selections = self._select(config)
        selections["omp_environ"] = {"HOME": str(self.home)}
        selections["configs"][0]["omp_cwds"] = [str(project)]
        for entry, expected in (
            (self._server(args), str(self.launcher)),
            ({"command": "python", "args": ["${USERPROFILE:-" + str(self.launcher) + "}"]}, str(self.launcher)),
            ({"command": "python", "args": [self.launcher.name],
              "cwd": os.path.relpath(self.launcher.parent, project)}, str(self.launcher)),
            ({"command": "python", "args": ["${UNPROVEN_LAUNCHER}"]}, None),
        ):
            with self.subTest(entry=entry):
                raw = self._write(config, {"mcpServers": {"sbtd-graft": entry}})
                evidence = self._evidence(_result(
                    str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
                ))
                report = inspect_retirement(selections=selections, evidence=evidence)
                view = render_candidates(report, purpose="upgrade")
                (item,) = view["blocked"]
                self.assertTrue(view["stop"])
                self.assertFalse(item["recognized"])
                self.assertFalse(item["write_authority"])
                self.assertEqual(os.path.normpath(item["launcher"]["path"]) if item["launcher"] else None, expected)
                self.assertNotIn("UNPROVEN_LAUNCHER", json.dumps(report))
                self.assertNotIn("omp_environ", report)
                self.assertEqual(config.read_bytes(), raw)

    def test_omp_scalar_options_do_not_hide_real_launcher_operands(self):
        config = self.home / "mcp.json"
        selections = {
            **self._select(config),
            "omp_environ": {"HOME": str(self.home)},
            "retiring_launchers": [],
            "replacement_roots": [str(self.launcher.parent.parent)],
        }
        selections["configs"][0]["omp_cwds"] = [str(self.launcher.parent)]
        harmless = {
            "command": str(self.home / "third-party-fixture"),
            "args": ["--port=${MCP_PORT:-3000}", "--inspect-port", "${MCP_INSPECT_PORT:-9229}", "--verbose"],
            "cwd": "${UNRESOLVED_CWD}",
            "env": {"FIXTURE_MODE": "${MCP_MODE:-local}"},
        }
        raw = self._write(config, {"mcpServers": {"unrelated": harmless}})
        report = inspect_retirement(selections=selections)
        view = render_candidates(report, purpose="reset")
        self.assertFalse(view["stop"])
        self.assertEqual(view["preserved"], [])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)
        launcher = "${HOME}/" + self.launcher.relative_to(self.home).as_posix()
        for entry, expected in (
            ({"command": "${UNRESOLVED_BIN}"}, None),
            ({"command": "python", "args": ["${UNRESOLVED_LAUNCHER}"]}, None),
            ({"command": "python", "args": ["--entry=${UNRESOLVED_LAUNCHER}"]}, None),
            ({"command": "python", "args": ["--entry=" + launcher]}, self.launcher),
        ):
            with self.subTest(entry=entry):
                raw = self._write(config, {"mcpServers": {"unrelated": harmless, "dependent": entry}})
                report = inspect_retirement(selections=selections)
                view = render_candidates(report, purpose="reset")
                (item,) = view["blocked"]
                self.assertTrue(view["stop"])
                self.assertEqual(view["candidates"], [])
                self.assertEqual(item["entry"], "dependent")
                self.assertEqual(Path(item["launcher"]["path"]) if item["launcher"] else None, expected)
                self.assertFalse(item["write_authority"])
                self.assertNotIn("UNRESOLVED", json.dumps(report))
                self.assertEqual(config.read_bytes(), raw)

    def test_cleanup_observes_existing_unlisted_omp_launcher_without_ownership(self):
        config = self.home / "mcp.json"
        selections = {**self._select(config), "omp_environ": {"HOME": str(self.home)}, "retiring_launchers": []}
        launcher = "${HOME}/" + self.launcher.relative_to(self.home).as_posix()
        raw = self._write(config, {"mcpServers": {"gitnexus": {"command": "python", "args": [launcher]}}})
        evidence = self._evidence(_result(
            str(config), "json", "graft-omp-mcp", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        report = inspect_retirement(selections=selections, evidence=evidence)
        view = render_candidates(report, purpose="cleanup")
        (item,) = view["preserved"]
        self.assertEqual((item["entry"], item["verification"]), ("gitnexus", "unproven"))
        self.assertEqual(Path(item["launcher"]["path"]), self.launcher)
        self.assertTrue(item["launcher"]["present"])
        self.assertFalse(item["recognized"])
        self.assertFalse(item["write_authority"])
        self.assertFalse(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_rootless_omp_observes_only_launcher_operands_without_authority(self):
        config = self.home / "mcp.json"
        shell = "cmd.exe" if os.name == "nt" else "sh"
        switch = ["/d", "/s", "/c"] if os.name == "nt" else ["-c"]
        invocation = f'python -E -s "{self.launcher}"'
        relative = f"./scripts/{self.launcher.name}"
        ordinary = self.home / "ordinary.py"
        ordinary.write_bytes(b"# Inert fixture; never executed\n")
        selections = {**self._select(config), "omp_environ": {"HOME": str(self.home)}}
        for entry, blocked, expected in (
            ({"command": "python", "args": [relative]}, True, None),
            ({"command": shell, "args": [*switch, invocation]}, True, self.launcher),
            ({"command": shell, "args": [*switch, f'echo "{self.launcher}"']}, False, None),
            ({"command": "python", "args": ["-W", "ignore", str(ordinary), relative]}, False, None),
            ({"command": str(self.home / "node"), "args": ["--inspect-port", "9229", str(ordinary), relative]},
             False, None),
            ({"command": str(self.home / "fixture-tool"), "args": ["--config=./settings.json", "data.txt"]}, False, None),
        ):
            with self.subTest(entry=entry):
                raw = self._write(config, {"mcpServers": {"unowned": entry}})
                report = inspect_retirement(selections=selections)
                view = render_candidates(report, purpose="reset")
                self.assertEqual(view["stop"], blocked)
                self.assertEqual(view["candidates"], [])
                if blocked:
                    (item,) = view["blocked"]
                    self.assertEqual(item["entry"], "unowned")
                    self.assertFalse(item["write_authority"])
                    self.assertEqual(Path(item["launcher"]["path"]) if item["launcher"] else None, expected)
                else:
                    self.assertEqual(report["items"], [])
                self.assertEqual(config.read_bytes(), raw)

    def test_js_registration_checks_inline_source_and_preloads_without_running_them(self):
        config = self.home / "mcp.json"
        independent = str(self.cli)
        for executable, args, blocked in (
            ("node", ["-e", "0"], True), ("node", ["--eval=0"], True),
            ("nodejs", ["-p", "0"], True), ("bun", ["--print=0"], True),
            ("deno", ["eval", "0"], True), ("deno", ["repl"], True),
            ("node", [f"--require={self.launcher}", independent], True),
            ("node", [f"-r={self.launcher}", independent], True),
            ("bun", [f"--import={self.launcher}", independent], True),
            ("node", ["--loader", str(self.launcher), independent], True),
            ("node", ["--require="], True),
            ("node", ["--require", independent, independent], False),
            ("node", [independent, "--eval=0"], False),
        ):
            with self.subTest(executable=executable, args=args):
                raw = self._write(config, {"mcpServers": {"selected": {"command": executable, "args": args}}})
                report = inspect_retirement(selections=self._select(config))
                view = render_candidates(report, purpose="reset")
                self.assertEqual(view["stop"], blocked)
                self.assertEqual(view["candidates"], [])
                self.assertEqual(config.read_bytes(), raw)

    def test_npm_shell_call_registrations_are_unresolved_without_authority(self):
        config = self.home / "mcp.json"
        selections = self._select(config)
        message = "echo fixture"
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            for command, args, blocked in (
                ("npx", ["-c", message], True),
                ("npx", ["--package=fixture-package", f"--call={message}"], True),
                ("npx", ["--cache", "fixture-cache", "--call", message], True),
                ("npm", ["exec", f"-c={message}"], True),
                ("npm", ["x", "--call", message], True),
                ("npm", ["--quiet", "exec", "-yc", message], True),
                ("npm", ["--call", message, "--silent", "exec", "fixture-tool"], True),
                ("npm", ["-p", "--call", message, "exec"], True),
                ("npm", ["exec", "-p", "--call", message], True),
                ("npx", ["-p", "fixture-package", "fixture-tool"], False),
                ("npm", ["--silent", "view", "exec", "--call", message], False),
                ("npx", ["--package", "fixture-package", "fixture-tool"], False),
                ("npx", ["-y", "fixture-tool", "--call", message], False),
                ("npm", ["exec", "--", "fixture-tool", "--call", message], False),
                ("npm", ["--version"], False),
            ):
                with self.subTest(command=command, args=args):
                    raw = self._write(config, {"mcpServers": {"wrapper": {"command": command, "args": args}}})
                    report = inspect_retirement(selections=selections)
                    view = render_candidates(report, purpose="reset")
                    self.assertEqual(view["stop"], blocked)
                    self.assertEqual(view["candidates"], [])
                    if blocked:
                        (item,) = view["blocked"]
                        self.assertIsNone(item["launcher"])
                        self.assertFalse(item["write_authority"])
                    else:
                        self.assertEqual(report["items"], [])
                    self.assertEqual(config.read_bytes(), raw)

    def test_npm_global_options_preserve_exec_script_dependencies(self):
        config = self.home / "mcp.json"
        for args, expected in (
            (["--yes", "exec", str(self.launcher)], True),
            (["--silent", "exec", "--", str(self.launcher)], True),
            (["--prefix", str(self.home), "-y", "x", str(self.launcher)], True),
            (["-p", "exec", "--", str(self.cli)], False),
            (["--yes", "exec", "--", str(self.cli), str(self.launcher)], False),
            (["--silent", "view", str(self.launcher)], False),
        ):
            with self.subTest(args=args):
                raw = self._write(config, {"mcpServers": {"selected": {"command": "npm", "args": args}}})
                view = render_candidates(inspect_retirement(selections=self._select(config)), purpose="reset")
                self.assertEqual(view["stop"], expected)
                self.assertEqual(view["candidates"], [])
                if expected:
                    item, = view["blocked"]
                    self.assertEqual(item["launcher"]["path"], str(self.launcher))
                self.assertEqual(config.read_bytes(), raw)

    def test_npm_exec_npx_option_arity_and_package_separators(self):
        from sbtd_upgrade_hosts import _argv_invokes_removed_runtime

        config = self.home / "mcp.json"
        launcher = str(self.launcher)
        ordinary = str(self.home / "ordinary-tool")
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            for label, command, args, blocked, seen in (
                ("npm-prefix-script", "npm", ["exec", "--prefix", str(self.home), launcher], True, launcher),
                ("npm-prefix-separator", "npm", ["exec", "--prefix", str(self.home), "--", launcher], True, launcher),
                ("npm-post-bin-package", "npm", ["exec", "fixture-tool", "--package", launcher], True, launcher),
                ("npx-post-bin-package", "npx", ["fixture-tool", "--package", launcher], False, None),
                ("npm-workspace-short", "npm", ["exec", "-w", "fixture-workspace", launcher], True, launcher),
                ("npm-prefix-short", "npm", ["exec", "-C", str(self.home), launcher], True, launcher),
                ("npx-prefix-script", "npx", ["--prefix", str(self.home), launcher], True, launcher),
                ("npx-workspace-script", "npx", ["-w", "fixture-workspace", launcher], True, launcher),
                ("npm-prefix-before-exec", "npm", ["-w", "fixture-workspace", "exec", launcher], True, launcher),
                ("npm-prefix-is-data", "npm", ["exec", "--prefix", launcher, "fixture-tool"], False, None),
                ("npx-workspace-is-data", "npx", ["-w", launcher, "fixture-tool"], False, None),
                ("known-switch-unrelated", "npm", ["exec", "--yes", "fixture-tool"], False, None),
                ("npx-stops-at-bin", "npx", ["-y", "fixture-tool", "--call", "echo fixture"], False, None),
                ("attached-unknown-keeps-command", "npx", ["--not-a-real-option=1", "fixture-tool"], False, None),
                ("npm-unknown-arity", "npm", ["exec", "--not-a-real-option", "fixture-tool"], True, None),
                ("npx-unknown-arity", "npx", ["--not-a-real-option", ordinary], True, None),
            ):
                with self.subTest(label=label):
                    raw = self._write(config, {"mcpServers": {"selected": {"command": command, "args": args}}})
                    view = render_candidates(inspect_retirement(selections=self._select(config)), purpose="reset")
                    self.assertEqual(view["stop"], blocked)
                    self.assertEqual(view["candidates"], [])
                    if blocked:
                        item, = view["blocked"]
                        self.assertFalse(item["write_authority"])
                        self.assertEqual(item["launcher"]["path"] if item["launcher"] else None, seen)
                    else:
                        self.assertEqual(view["blocked"], [])
                    self.assertEqual(config.read_bytes(), raw)
            self.assertTrue(_argv_invokes_removed_runtime(
                ["npm", "exec", "fixture-tool", "--package=@nanonets/graft"],
            ))
            self.assertFalse(_argv_invokes_removed_runtime(
                ["npx", "fixture-tool", "--package=@nanonets/graft"],
            ))
            self.assertFalse(_argv_invokes_removed_runtime(
                ["npm", "exec", "--", "fixture-tool", "--package=@nanonets/graft"],
            ))
            self.assertTrue(_argv_invokes_removed_runtime(
                ["npx", "--package", "@nanonets/graft", "fixture-tool"],
            ))
            raw = self._write(config, {"mcpServers": {"selected": {
                "command": "npm", "args": ["exec", "fixture-tool", "--package=@nanonets/graft"],
            }}})
            view = render_candidates(inspect_retirement(selections=self._select(config)), purpose="reset")
            # The host probe must not run this package. Withdrawing a local
            # launcher, however, does not uninstall a registry package.
            self.assertFalse(view["stop"])
            self.assertEqual(config.read_bytes(), raw)

    def test_package_invocation_preserves_child_script_not_its_data(self):
        self._assert_package_dependencies([
            ("npm", ["exec", "--", "node", str(self.launcher)], True),
            ("npx", ["node", "--require", str(self.launcher), "other.js"], True),
            ("npm", ["exec", "--", "node", str(self.home / "other.js"), str(self.launcher)], False),
            ("npm", ["exec", "--", "fixture-tool", str(self.launcher)], False),
        ])

    def test_package_shell_is_an_execution_dependency(self):
        self._assert_package_dependencies([
            ("npm", ["--script-shell", str(self.launcher), "exec", "--", "fixture-tool"], True),
            ("npm", ["exec", "--script-shell=" + str(self.launcher), "fixture-tool"], True),
            ("npx", ["--shell", str(self.launcher), "fixture-tool"], True),
            ("npx", ["--shell=" + str(self.launcher), "fixture-tool"], True),
            ("npx", ["fixture-tool", "--shell", str(self.launcher)], False),
            ("npm", ["exec", "--", "fixture-tool", "--script-shell", str(self.launcher)], False),
        ])

    def test_package_working_directory_is_not_the_registration_directory(self):
        root = self.launcher.parent
        self._assert_package_dependencies([
            ("bun", [f"--cwd={root}", "run", "./" + self.launcher.name], True),
            ("bun", ["--preload", "./" + self.launcher.name, f"--cwd={root}", "other.js"], True),
            ("bun", [f"--cwd={self.home}", "other.js", str(self.launcher)], False),
            ("npm", ["-w", "selected", "exec", "--", "node", "./worker.js"], True),
            ("npm", ["exec", "--workspace=selected", "--", "node", str(self.home / "other.js")], False),
            ("npx", ["-w", "selected", "@scope/fixture-tool"], False),
        ])

    def test_ordinary_replacement_requires_known_npm_entry(self):
        outside = str(self.home / "app.js")
        root = self.home / "custom-skill"
        root.mkdir()
        script = str(root / "worker.js")
        self._assert_package_dependencies([
            ("npm", ["--no-audit", "exec", "--", "node", script], True),
            ("npm", ["--no-audit", "exec", "--", "node", outside, script], False),
            ("npm", ["exec", "--unmodeled-option", "--", "node", outside], True),
            ("npx", ["--unmodeled-option", "value", "node", outside], True),
        ], ordinary_root=root)

    def test_npm_child_interpreter_must_prove_its_entry(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        script = str(root / "worker.js")
        outside = str(self.home / "app.js")
        self._assert_package_dependencies([
            ("npm", ["exec", "--", "node", "--trace-uncaught", script], True),
            ("npm", ["exec", "--", "node", "--trace-uncaught", outside, script], False),
            ("npx", ["node", "--unmodeled-switch", outside], True),
            ("npx", ["env", "node", "--unmodeled-switch", script], True),
            ("npx", ["node", outside, "--unmodeled-switch", script], False),
        ], ordinary_root=root)

    def test_npm_node_options_protect_preloads_not_child_data(self):
        root = self.home / "local modules"
        root.mkdir()
        module = root / "preload #1.js"
        outside = self.home / "app.js"
        # Forward slashes avoid quoted backslash escapes on Windows too.
        require = '--require "' + module.as_posix() + '"'
        self._assert_package_dependencies([
            ("npm", ["exec", "--node-options=" + require, "--", "node", str(outside)], True),
            ("npm", ["--node-options", "--import=" + module.as_uri(), "exec", "--", "node", str(outside)], True),
            ("npx", ["--node-options=--trace-warnings --require=" + outside.as_posix(), "node", str(outside)], False),
            ("npm", ["exec", "--", "node", str(outside), "--node-options=" + require], False),
            ("npm", ["exec", "--node-options=--unknown-option=x", "--", "node", str(outside)], True),
            ("npm", ["exec", '--node-options=--require "unfinished', "--", "node", str(outside)], True),
            ("npm", ["exec", "-w", "app", "--node-options=--import=./relative.mjs", "--", "node", str(outside)], True),
        ], ordinary_root=root)

    def test_named_npm_packages_preserve_local_source(self):
        root = self.home / "vendor" / "tool"
        root.mkdir(parents=True)
        self._assert_package_dependencies([
            ("npm", ["exec", "--package=tool@file:" + root.as_posix(), "--", "fixture-bin"], True),
            ("npx", ["--package", "tool@" + str(root), "fixture-bin"], True),
            ("npx", ["--package", "@scope/tool@file:./vendor/tool", "fixture-bin"], True),
            ("npx", ["tool@./vendor/tool"], True),
            ("npm", ["exec", "-w", "app", "--package=tool@file:./vendor/tool", "--", "fixture-bin"], True),
            ("npm", ["exec", "--package=tool@file:./outside", "--", "fixture-bin"], False),
        ], ordinary_root=root)
        self._assert_package_dependencies([
            ("npx", ["archive.tgz"], True),  # The relative file needs an invocation cwd.
        ], ordinary_root=root, with_cwd=False)

    def test_remote_npm_sources_do_not_require_a_local_cwd(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        url = "https://registry.example.invalid/tool/-/tool-1.tgz"
        self._assert_package_dependencies([
            ("npm", ["exec", "--package=" + url, "--", "fixture-bin"], False),
            ("npx", ["--package", "@scope/tool@" + url, "fixture-bin"], False),
            ("npx", [url], False),
            ("npm", ["exec", "--package=" + url, "--", "node", str(root / "worker.js")], True),
            ("npm", ["exec", "--package=file:./local", "--", "fixture-bin"], True),
        ], ordinary_root=root, with_cwd=False)

    def test_file_operands_follow_their_runtime_grammar(self):
        root = self.home / "local modules"
        root.mkdir()
        module = root / "preload #1.mjs"
        module.touch()
        outside = self.home / "app.mjs"
        self._assert_package_dependencies([
            ("node", ["--import=" + module.as_uri() + "?v=1#init", str(outside)], True),
            ("node", ["--loader", module.as_uri(), str(outside)], True),
            ("node", ["--import", outside.as_uri(), str(outside), module.as_uri()], False),
            ("npx", ["--package", "file:" + root.as_posix(), "fixture-tool"], True),
            ("npm", ["exec", "--package=file:./local modules", "--", "fixture-tool"], True),
            ("npx", ["file:./local modules"], True),
            ("npx", ["--package", "file:./local%20modules", "fixture-tool"], True),
            ("npx", ["--package", "file:./other%20modules", "fixture-tool"], False),
        ], ordinary_root=root)
        # npm-package-arg 14 preserves percent escapes; older versions decode.
        literal_root = self.home / "local%20modules"
        literal_root.mkdir()
        self._assert_package_dependencies([
            ("npx", ["--package=file:./local%20modules", "fixture-tool"], True),
            ("node", ["--import", module.as_uri(), str(outside)], False),
        ], ordinary_root=literal_root)
        if os.name == "nt":
            self._assert_package_dependencies([
                ("npx", ["--package=file://" + root.as_posix(), "fixture-tool"], True),
                ("npx", ["--package=file://" + outside.as_posix(), "fixture-tool"], False),
            ], ordinary_root=root)

    def test_workspace_keeps_local_package_at_invoking_cwd(self):
        root = self.home / "vendor-tool"
        root.mkdir()
        self._assert_package_dependencies([
            ("npm", ["exec", "-w", "app", "--package=./other-tool", "--", "fixture-tool"], False),
            ("npm", ["exec", "-w", "app", "--package=./vendor-tool", "--", "fixture-tool"], True),
            ("npm", ["exec", "-w", "app", "--package=./other-tool", "--", "node", "./entry.js"], True),
            ("npm", ["exec", "-w", "app", "--package=file:./other-tool", "--", "node", str(self.node)], False),
        ], ordinary_root=root)

    def test_npm_consumes_boolean_and_string_arguments_by_type(self):
        script = str(self.launcher)
        self._assert_package_dependencies([
            ("npm", ["--yes", "true", "exec", "--", script], True),
            ("npm", ["exec", "--yes", "false", "--", script], True),
            ("npm", ["exec", "--tag", "--package", script, "fixture-tool"], True),
            ("npm", ["--scope", "--package=" + script, "exec", "--", "fixture-tool"], True),
            ("npm", ["exec", "--tag", script, "fixture-tool"], False),
            ("npm", ["--yes", "null", "exec", "--", script], True),
            ("npx", ["--workspace", "--tag", script], True),
            ("npx", ["--prefix", "--tag", "fixture-tool", "--package", script], True),
            ("npx", ["--yes", "true", script], False),  # npx inserts -- before the first positional.
        ])

    def test_direct_node_unknown_execution_protects_ordinary_skill(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        inside = str(root / "worker.js")
        outside = str(self.home / "app.js")
        self._assert_package_dependencies([
            ("node", ["--unknown-execution", outside], True),
            ("node", ["--no-deprecation", inside], True),
            ("node", ["--no-deprecation", outside, inside], False),
            ("node", ["--trace-warnings", outside], False),
            ("node", ["--trace-warnings", inside], True),
        ], ordinary_root=root)

    def test_registration_env_node_options_are_load_dependencies(self):
        root = self.home / "local modules"
        root.mkdir()
        inside = (root / "private-preload-canary.js").as_posix()
        outside = (self.home / "app.js").as_posix()
        entry = str(self.home / "entry.js")
        self._assert_package_dependencies([
            ("node", [entry], True),
            ("npm", ["view", "fixture-tool"], True),
            ("env", ["node", entry], True),
            ("env", ["-i", "node", entry], False),
        ], ordinary_root=root, env={"NODE_OPTIONS": '--require "' + inside + '"'})
        self._assert_package_dependencies([
            ("node", [entry], False),
            ("npm", ["list"], False),
        ], ordinary_root=root, env={"NODE_OPTIONS": "--require=" + outside})
        self._assert_package_dependencies([
            ("node", [entry], True),
        ], ordinary_root=root, env={"NODE_OPTIONS": '--require "unfinished'})
        if os.name == "posix":
            self._assert_package_dependencies([
                ("sh", ["-c", 'NODE_OPTIONS= node app.js; node app.js'], True),
                ("sh", ["-c", 'NODE_OPTIONS= node app.js'], False),
            ], ordinary_root=root, env={"NODE_OPTIONS": '--require "' + inside + '"'})

    def test_npm_lifecycle_preserves_shell_preloads_and_opaque_script(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        shell = str(root / "run.sh")
        preload = (root / "preload.js").as_posix()
        outside_shell = str(self.home / "safe-shell")
        outside_preload = (self.home / "app.js").as_posix()
        self._assert_package_dependencies([
            ("npm", ["run", "build"], True),
            ("npm", ["start"], True),
            ("npm", ["test"], True),
            ("npm", ["--script-shell", shell, "run", "build"], True),
            ("npm", ["--node-options=--require=" + preload, "start"], True),
            ("npm", ["--script-shell", outside_shell, "test"], True),
            ("npm", ["--node-options=--require=" + outside_preload, "run", "lint"], True),
            ("npm", ["view", "fixture-tool"], False),
            ("npm", ["--script-shell", shell, "run"], False),
            ("npm", ["run-script", "--json"], False),
            ("npm", ["list"], False),
            ("npm", ["ls"], False),
            ("npm", ["--script-shell", shell, "view", "fixture-tool"], False),
            ("npm", ["--node-options=--require=" + preload, "list"], False),
        ], ordinary_root=root)

    def test_implicit_npx_directory_needs_proven_invocation_cwd(self):
        root = self.home / "local-tool"
        root.mkdir()
        self._assert_package_dependencies([
            ("npx", ["./local-tool"], True),
            ("npx", ["."], True),
        ], ordinary_root=root, with_cwd=False)
        self._assert_package_dependencies([
            ("npx", ["."], True),
            ("npx", ["./local-tool"], True),
        ], ordinary_root=root, cwd=root)
        self._assert_package_dependencies([
            ("npx", ["."], False),
            ("npx", ["./other-tool"], False),
            ("npx", ["./local-tool"], True),
        ], ordinary_root=root, cwd=self.home)

    def test_github_shorthand_is_remote_and_dot_slash_is_local(self):
        root = self.home / "owner" / "repo"
        root.mkdir(parents=True)
        inside = str(root / "worker.js")
        outside = str(self.home / "app.js")
        self._assert_package_dependencies([
            ("npx", ["owner/repo"], False),
            ("npx", ["github:owner/repo"], False),
            ("npm", ["exec", "--package=github:owner/repo", "--", "node", outside], False),
            ("npm", ["exec", "--package=owner/repo", "--", "node", inside], True),
            ("npx", ["--package", "github:owner/repo", "node", "./worker.js"], True),
            ("npx", ["./owner/repo"], True),
        ], ordinary_root=root, with_cwd=False)
        self._assert_package_dependencies([
            ("npx", ["./owner/repo"], True),
            ("npx", ["owner/repo"], False),
            ("npx", ["github:owner/repo"], False),
            ("npm", ["exec", "--package=github:owner/repo", "--", "node", "./owner/repo/worker.js"], True),
            ("npm", ["exec", "--package=owner/repo", "--", "node", "./app.js"], False),
        ], ordinary_root=root, cwd=self.home)
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        self._assert_package_dependencies([
            ("npx", ["./owner/repo"], False),
            ("npm", ["exec", "--package=github:owner/repo", "--", "node", inside], True),
        ], ordinary_root=root, cwd=elsewhere)

    def test_node_bare_module_preloads_are_unknown_like_options(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        inside = str(root / "preload.js")
        outside = str(self.home / "app.js")
        self._assert_package_dependencies([
            ("node", ["-r", "bare-mod", outside], True),
            ("node", ["-rbare-mod", outside], True),
            ("node", ["--import", "bare-mod", outside], True),
            ("node", ["--require=bare-mod", outside], True),
            ("npm", ["exec", "--", "node", "-r", "bare-mod", outside], True),
            ("npx", ["node", "--import", "bare-mod", outside], True),
            ("node", ["-r", "node:fs", outside], False),
            ("node", ["--import", "node:module", outside], False),
            ("npm", ["exec", "--", "node", "--import", "node:fs", outside], False),
            ("node", ["--require", outside, outside], False),
            ("node", ["-r", inside, outside], True),
            ("node", [outside, "--require", "bare-mod"], False),
            ("node", ["--import", "./preload.js", outside], False),
        ], ordinary_root=root)
        self._assert_package_dependencies([
            ("node", ["--import", "./preload.js", outside], True),
        ], ordinary_root=root, cwd=root)
        self._assert_package_dependencies([
            ("node", [outside], True),
            ("npm", ["exec", "--", "node", outside], True),
        ], ordinary_root=root, env={"NODE_OPTIONS": "--require bare-mod"})
        self._assert_package_dependencies([
            ("node", [outside], False),
            ("npx", ["node", outside], False),
        ], ordinary_root=root, env={"NODE_OPTIONS": "--require node:fs --import " + outside})

    def test_node_env_file_is_unopened_startup_input(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        outside = str(self.home / "app.js")
        dotenv = self.home / "secret.env"
        missing = self.home / "missing.env"
        canary = "dotenv-secret-canary"
        payload = f"NODE_OPTIONS=--require {canary}\n".encode()
        dotenv.write_bytes(payload)
        banned = {os.path.normcase(os.path.normpath(path)) for path in (dotenv, missing)}
        real_open = os.open

        def guarded(path, flags, *args, **kwargs):
            if os.path.normcase(os.path.normpath(os.fspath(path))) in banned:
                raise AssertionError("retirement must not read dotenv")
            return real_open(path, flags, *args, **kwargs)

        cases = [
            ("node", ["--env-file", str(dotenv), outside], True),
            ("node", ["--env-file-if-exists", str(dotenv), outside], True),
            ("node", ["--env-file=" + str(dotenv), outside], True),
            ("node", ["--env-file-if-exists=" + str(missing), outside], True),
            ("node", [outside, "--env-file", str(dotenv)], False),
        ]
        with patch.object(os, "open", guarded):
            self._assert_package_dependencies(cases, ordinary_root=root, hidden=(canary,))
        self.assertEqual(dotenv.read_bytes(), payload)
        self.assertFalse(missing.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX shell export")
    def test_posix_export_node_options_persists_without_disclosure(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        canary = "private-preload-canary"
        inside = '--require "' + (root / (canary + ".js")).as_posix() + '"'
        outside = '--require "' + (self.home / "app.js").as_posix() + '"'
        literal = "export NODE_OPTIONS=" + shlex.quote(inside)
        disjoint = "NODE_OPTIONS=" + shlex.quote(outside)
        node = "node " + shlex.quote((self.home / "app.js").as_posix())
        self._assert_package_dependencies([
            ("sh", ["-c", f"{literal}; {node}"], True),
            ("sh", ["-c", f"export {disjoint} && {node}"], False),
            ("sh", ["-c", f"condition && {literal}; {node}"], True),
            ("sh", ["-c", f"{literal}; unset NODE_OPTIONS; {node}"], False),
            ("sh", ["-c", f"{literal}; {disjoint} {node}"], False),
            ("sh", ["-c", f"{literal}; {disjoint} {node}; {node}"], True),
            ("sh", ["-c", "export UNRELATED=" + shlex.quote(inside) + "; " + node], False),
            ("sh", ["-c", f'export NODE_OPTIONS="${canary}"; {node}'], True),
            ("sh", ["-c", f"export NODE_OPTIONS; {node}"], True),
            ("sh", ["-c", f"condition && {literal}; unset NODE_OPTIONS; {node}"], False),
            ("sh", ["-c", f"condition || {literal}\nunset NODE_OPTIONS\n{node}"], False),
            ("sh", ["-c", f"condition || {literal}; export {disjoint}; {node}"], False),
            ("sh", ["-c", f"{literal} &&\nunset NODE_OPTIONS; {node}"], True),
            ("sh", ["-c", f"{literal}; if condition; then true && unset NODE_OPTIONS; fi; {node}"], True),
            ("sh", ["-c", f"{literal}; (true; unset NODE_OPTIONS); {node}"], True),
            ("sh", ["-c", f"{literal} | unset NODE_OPTIONS; {node}"], True),
            ("sh", ["-c", f"( {literal} ); unset NODE_OPTIONS; {node}"], False),
            ("sh", ["-c", f"{literal}; unset NODE_OPTIONS && true & {node}"], True),
            ("sh", ["-c", f"unset NODE_OPTIONS; {literal} && true & {node}"], False),
        ], ordinary_root=root, hidden=(canary,))

    def test_npm_install_commands_need_verified_script_suppression(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        shell = str(root / "run.sh")
        preload = (root / "preload.js").as_posix()
        outside_shell = str(self.home / "safe-shell")
        outside_preload = (self.home / "app.js").as_posix()
        self._assert_package_dependencies([
            ("npm", ["ci"], True),
            ("npm", ["install"], True),
            ("npm", ["rebuild"], True),
            ("npm", ["--ignore-scripts", "ci"], False),
            ("npm", ["install", "--ignore-scripts"], False),
            ("npm", ["rebuild", "--ignore-scripts=true"], False),
            ("npm", ["ci", "--ignore-scripts=false"], True),
            ("npm", ["--script-shell", shell, "ci"], True),
            ("npm", ["--node-options=--require=" + preload, "install"], True),
            ("npm", ["--ignore-scripts", "--script-shell", shell, "ci"], False),
            ("npm", ["--ignore-scripts", "--node-options=--require=" + preload, "install"], False),
            ("npm", ["--ignore-scripts", "--script-shell", outside_shell, "rebuild"], False),
            ("npm", ["--ignore-scripts", "--node-options=--require=" + outside_preload, "ci"], False),
            ("npm", ["install", "--ignore-scripts", "./ordinary-skill"], True),
            ("npm", ["--ignore-scripts", "--unknown-option=x", "ci"], True),
            ("npm", ["ci", "--ignore-scripts", "--no-ignore-scripts"], True),
            ("npm", ["exec", "--", "node", outside_preload, "--ignore-scripts"], False),
            ("npm", ["view", "fixture-tool"], False),
            ("npm", ["list"], False),
            ("npm", ["outdated"], False),
            ("npm", ["--script-shell", shell, "view", "fixture-tool"], False),
            ("npm", ["--node-options=--require=" + preload, "ping"], False),
        ], ordinary_root=root)

    def test_omp_unresolved_execution_paths_block_ordinary_replacement(self):
        root = self.home / "ordinary-skill"
        root.mkdir()
        outside = str(self.home / "app.py")
        absolute_bin = str(self.home / "${UNBOUND_BIN}")
        absolute_script = str(self.home / "${UNBOUND_SCRIPT}.py")
        self._assert_package_dependencies([
            ("python", [absolute_bin, outside], True),
            ("./${UNBOUND_BIN}", [outside], True),
            (absolute_bin, [outside], True),
            ("python", [absolute_script], True),
            ("python", ["./${UNBOUND_SCRIPT}.py"], True),
            ("node", [absolute_script, outside], True),
            ("python", [outside, "${UNBOUND_DATA}"], False),
            ("python", [outside, "./${UNBOUND_DATA}.txt"], False),
        ], ordinary_root=root)


    def _assert_package_dependencies(self, cases, *, ordinary_root=None, with_cwd=True, cwd=None, env=None, hidden=()):
        config = self.home / "mcp.json"
        selections = self._select(config)
        if ordinary_root is not None:
            selections.update(retiring_launchers=[], replacement_roots=[str(ordinary_root)])
        for command, args, blocked in cases:
            with self.subTest(command=command, args=args):
                entry = {"command": command, "args": args}
                if with_cwd:
                    entry["cwd"] = str(self.home if cwd is None else cwd)
                if env is not None:
                    entry["env"] = env
                raw = self._write(config, {"mcpServers": {"selected": entry}})
                report = inspect_retirement(selections=selections)
                rendered = json.dumps(report)
                if env is not None:
                    self.assertNotIn("private-preload-canary", rendered)
                for secret in hidden:
                    self.assertNotIn(secret, rendered)
                view = render_candidates(report, purpose="reset")
                self.assertEqual(view["stop"], blocked)
                self.assertFalse(view["candidates"])
                self.assertEqual(config.read_bytes(), raw)

    def test_shell_home_and_js_launch_flags(self):
        config = self.home / "mcp.json"
        ordinary = self.home / "ordinary.js"
        ordinary.write_bytes(b"// inert fixture; never executed\n")
        relative = self.launcher.relative_to(self.home).as_posix()
        home_ref = "%USERPROFILE%" if os.name == "nt" else "$HOME"
        selections = {**self._select(config), "omp_environ": {
            "HOME": str(self.home), "USERPROFILE": str(self.home),
        }}
        cases = [
            ("node-input-type-eval", "node", ["--input-type", "module", "-e", "0"], True, None),
            ("node-input-type-script", "node", ["--input-type=module", str(ordinary)], False, None),
            ("node-env-file-is-data", "node", ["--env-file", str(self.launcher), str(ordinary)], True, None),
            ("node-env-file-then-script", "node", ["--env-file", str(ordinary), str(self.launcher)], True, str(self.launcher)),
            ("node-conditions-data", "node", ["--conditions", "development", str(ordinary)], False, None),
            ("node-conditions-short-script", "node", ["-C", "development", str(self.launcher)], True, str(self.launcher)),
            ("unknown-node-option-arity", "node", ["--unknown-flag", str(ordinary), str(self.launcher)], True, None),
            ("node-boolean-switch", "node", ["--trace-warnings", str(ordinary)], False, None),
            ("deno-config-then-script", "deno", ["-c", "deno.json", str(self.launcher)], True, str(self.launcher)),
            ("bun-explicit-config-script", "bun", ["-c=bunfig.toml", str(self.launcher)], True, str(self.launcher)),
            ("bun-config-space-is-script", "bun", ["-c", str(self.launcher)], True, str(self.launcher)),
            ("bun-config-space-unrelated", "bun", ["-c", str(ordinary)], False, None),
            ("bun-config-then-eval", "bun", ["-c=/dev/null", "-e", "0"], True, None),
            ("bun-run-script", "bun", ["run", str(self.launcher)], True, str(self.launcher)),
            ("bun-run-unrelated", "bun", ["run", str(ordinary)], False, None),
            ("deno-run-allow-script", "deno", ["run", "-A", str(self.launcher)], True, str(self.launcher)),
            ("deno-run-allow-unrelated", "deno", ["run", "-A", str(ordinary)], False, None),
            ("deno-run-config-is-data", "deno", ["run", "-c", str(self.launcher), str(ordinary)], False, None),
            ("home-npx-script", "npx", [f"{home_ref}/{relative}"], True, str(self.launcher)),
            ("tilde-npx-script", "npx", [f"~/{relative}"], True, str(self.launcher)),
            ("registry-name-not-file", "npx", ["@scope/fixture-tool"], False, None),
        ]
        if os.name == "posix":
            cases.extend((
                ("sh-c-e-script", "sh", ["-c", "-e", shlex.join(["python", str(self.launcher)])], True, str(self.launcher)),
                ("sh-c-e-echo", "sh", ["-c", "-e", shlex.join(["echo", str(self.launcher)])], False, None),
                ("bash-c-end-script", "bash", ["-c", "--", shlex.join(["python", str(self.launcher)])], True, str(self.launcher)),
                ("bash-c-end-echo", "bash", ["-c", "--", shlex.join(["echo", str(self.launcher)])], False, None),
                ("cd-relative-npx", "sh", ["-c", f'cd "{self.launcher.parent}" && npx "./{self.launcher.name}"'], True, None),
                ("cd-registry-npx", "sh", ["-c", f'cd "{self.home}" && npx @scope/fixture-tool'], False, None),
            ))
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            for label, command, args, blocked, seen in cases:
                with self.subTest(label=label):
                    raw = self._write(config, {"mcpServers": {"selected": {"command": command, "args": args}}})
                    view = render_candidates(inspect_retirement(selections=selections), purpose="reset")
                    self.assertEqual(view["stop"], blocked)
                    self.assertEqual(view["candidates"], [])
                    if blocked:
                        item, = view["blocked"]
                        self.assertFalse(item["write_authority"])
                        actual = item["launcher"]["path"] if item["launcher"] else None
                        self.assertEqual(os.path.normpath(actual) if actual is not None else None, seen)
                    else:
                        self.assertEqual(view["blocked"], [])
                    self.assertEqual(config.read_bytes(), raw)
                    self.assertEqual(self.launcher.read_bytes(), b"launcher")

    def test_omp_shell_cwd_and_unknown_operands_block_launcher_withdrawal(self):
        from sbtd_onboard_retirement import require_reset_launcher_dependencies_clear

        config = self.home / ".omp" / "agent" / "mcp.json"
        project = self.home / "selected-project"
        project.mkdir()
        environ = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        selections = {**self._select(config), "projects": [str(project)]}
        target = self.launcher.parent.parent
        shell, flags, cd, separator = (
            ("cmd.exe", ["/d", "/s", "/c"], "cd /d", "&")
            if os.name == "nt" else ("sh", ["-c"], "cd", ";")
        )
        change = f'{cd} "{self.launcher.parent}" && '
        missing = self.home / "unrelated-missing" / self.launcher.name
        unknown = 'python "${UNBOUND_LAUNCHER}"'
        ordinary = self.home / "ordinary.py"
        ordinary.write_bytes(b"# Inert fixture; never executed\n")
        cases = [
            ("relative-after-cd", change + f'python "{self.launcher.name}"', True, None),
            ("ordinary-absolute-after-cd", change + f'python "{ordinary}"', False, None),
            ("missing-plus-unknown", f'python "{missing}" {separator} {unknown}', True, None),
            ("known-plus-unknown", f'python "{self.launcher}" {separator} {unknown}', True, self.launcher),
            ("literal-after-cd", change + f'echo "{self.launcher.name}"', False, None),
        ]
        if os.name == "posix":
            alias = self.home / "worker.py"
            alias.symlink_to(self.launcher)
            cases.append(("bare-alias-after-cd", f'cd "{alias.parent}" && python "{alias.name}"', True, None))
            cases.extend((
                ("relative-in-brace-group", "{ " + change + f'python "{self.launcher.name}"; ' + "}", True, None),
                ("literal-in-brace-group", "{ echo " + f'"{self.launcher.name}"; ' + "}", False, None),
                ("ordinary-relative-argument", "{ echo ./ordinary.txt; }", False, None),
            ))
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            for label, command, blocked, launcher in cases:
                with self.subTest(label=label):
                    raw = self._write(config, {"mcpServers": {"wrapper": {
                        "command": shell, "args": [*flags, command],
                    }}})
                    report = inspect_retirement(selections={
                        **selections, "omp_environ": environ,
                        "configs": [{**selections["configs"][0], "omp_cwds": [str(project)]}],
                    })
                    view = render_candidates(report, purpose="reset")
                    self.assertEqual(view["stop"], blocked)
                    self.assertEqual(view["candidates"], [])
                    if blocked:
                        (item,) = view["blocked"]
                        self.assertEqual(item["entry"], "wrapper")
                        self.assertEqual(item["verification"], "unproven")
                        self.assertFalse(item["write_authority"])
                        self.assertEqual(Path(item["launcher"]["path"]) if item["launcher"] else None, launcher)
                        with self.assertRaises(ContractError) as denied:
                            require_reset_launcher_dependencies_clear(target, selections=selections, home=self.home, environ=environ)
                        self.assertEqual(denied.exception.code, "launcher-dependency")
                    else:
                        require_reset_launcher_dependencies_clear(target, selections=selections, home=self.home, environ=environ)
                    self.assertEqual(config.read_bytes(), raw)
                    self.assertEqual(self.launcher.read_bytes(), b"launcher")

    @unittest.skipUnless(os.name == "posix", "POSIX shell control syntax")
    def test_omp_unsupported_shell_control_preserves_only_plausible_launcher_operands(self):
        config = self.home / "mcp.json"
        project = self.home / "project"
        project.mkdir()
        ordinary = project / "ordinary.py"
        ordinary.write_bytes(b"# Inert fixture; never executed\n")
        selections = {**self._select(config), "omp_environ": {"HOME": str(self.home)}}
        selections["configs"][0]["omp_cwds"] = [str(project)]
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            for command, blocked in (
                (f'if true; then python "{self.launcher.name}"; fi', True),
                (f'if true; then echo "{self.launcher.name}"; fi', False),
                (f'if true; then python "{ordinary}"; fi', False),
            ):
                with self.subTest(command=command):
                    raw = self._write(config, {"mcpServers": {"wrapper": {"command": "sh", "args": ["-c", command]}}})
                    report = inspect_retirement(selections=selections)
                    view = render_candidates(report, purpose="reset")
                    self.assertEqual(view["stop"], blocked)
                    self.assertEqual(view["candidates"], [])
                    if blocked:
                        (item,) = view["blocked"]
                        self.assertIsNone(item["launcher"])
                        self.assertFalse(item["write_authority"])
                    else:
                        self.assertEqual(report["items"], [])
                    self.assertEqual(config.read_bytes(), raw)

    def test_omp_shell_uses_only_selected_server_home_for_dependency_observation(self):
        from sbtd_onboard_retirement import require_reset_launcher_dependencies_clear

        config = self.home / ".omp" / "agent" / "mcp.json"
        skills = self.launcher.parent.parent
        path_var = "%USERPROFILE%" if os.name == "nt" else "$HOME"
        shell, flags = ("cmd.exe", ["/c"]) if os.name == "nt" else ("sh", ["-c"])
        home_key = "USERPROFILE" if os.name == "nt" else "HOME"
        account = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        operand = f"{path_var}/{self.launcher.relative_to(skills).as_posix()}"
        selections = self._select(config)
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            for server_home, command, blocked, launcher in (
                (str(skills), f'python "{operand}"', True, self.launcher),
                ("${PRIVATE_PATH}", f'python "{operand}"', True, None),
                (str(skills), f'echo "{operand}"', False, None),
            ):
                with self.subTest(server_home=server_home, blocked=blocked):
                    raw = self._write(config, {"mcpServers": {"wrapper": {
                        "command": shell, "args": [*flags, command],
                        "env": {home_key: server_home, "UNRELATED_ENV": "never-in-report"},
                    }}})
                    report = inspect_retirement(selections={**selections, "omp_environ": account})
                    view = render_candidates(report, purpose="upgrade")
                    self.assertEqual(view["stop"], blocked)
                    self.assertEqual(view["candidates"], [])
                    if blocked:
                        (item,) = view["blocked"]
                        self.assertFalse(item["write_authority"])
                        self.assertEqual(Path(item["launcher"]["path"]) if item["launcher"] else None, launcher)
                        with self.assertRaises(ContractError) as denied:
                            require_reset_launcher_dependencies_clear(skills, selections=selections, home=self.home, environ=account)
                        self.assertEqual(denied.exception.code, "launcher-dependency")
                    else:
                        require_reset_launcher_dependencies_clear(skills, selections=selections, home=self.home, environ=account)
                    self.assertNotIn("PRIVATE_PATH", json.dumps(report))
                    self.assertNotIn("never-in-report", json.dumps(report))
                    self.assertEqual(config.read_bytes(), raw)
                    self.assertEqual(self.launcher.read_bytes(), b"launcher")

    def test_relative_claude_override_does_not_remove_cursor_from_withdrawal_scope(self):
        from sbtd_onboard_retirement import require_reset_launcher_dependencies_clear

        config = self.home / ".omp" / "agent" / "mcp.json"
        config.parent.mkdir(parents=True)
        settings = config.with_name("config.yml")
        settings.write_text("enabledProviders: [cursor]\n", encoding="utf-8")
        project = self.root / "project"
        (project / ".omp").mkdir(parents=True)
        (project / ".omp" / "config.yml").write_text("enabledProviders: []\n", encoding="utf-8")
        cursor = self.home / ".cursor" / "mcp.json"
        raw = self._write(cursor, {"mcpServers": {"retained": self._server(self._global())}})
        selections = {**self._select(config), "projects": [str(project)]}
        environ = {"HOME": str(self.home), "USERPROFILE": str(self.home), "CLAUDE_CONFIG_DIR": "selected-claude"}
        with patch.object(subprocess, "Popen", side_effect=AssertionError("retirement must not spawn")):
            with self.assertRaises(ContractError) as denied:
                require_reset_launcher_dependencies_clear(
                    self.launcher.parent.parent, selections=selections, home=self.home, environ=environ,
                )
            self.assertEqual(denied.exception.code, "launcher-dependency")
            settings.write_text("enabledProviders: [cursor]\ndisabledProviders: [cursor]\n", encoding="utf-8")
            require_reset_launcher_dependencies_clear(
                self.launcher.parent.parent, selections=selections, home=self.home, environ=environ,
            )
        self.assertEqual(cursor.read_bytes(), raw)
        self.assertEqual(self.launcher.read_bytes(), b"launcher")

    def test_omp_inherited_codex_bases_explicit_cwd_at_the_config(self):
        config = self.home / ".codex" / "config.toml"
        config.parent.mkdir()
        project = self.home / "project"
        project.mkdir()
        cwd = os.path.relpath(self.launcher.parent, config.parent)
        raw = (
            '[mcp_servers.inherited]\ncommand = "python"\n'
            f'args = [{json.dumps(self.launcher.name)}]\ncwd = {json.dumps(cwd)}\n'
        ).encode()
        config.write_bytes(raw)
        selections = {
            **self._select(config), "host": "codex", "omp_environ": {"HOME": str(self.home)},
            "configs": [{"role": "codex-mcp", "path": str(config), "omp_cwds": [str(project)]}],
        }
        report = inspect_retirement(selections=selections)
        (item,) = render_candidates(report, purpose="reset")["blocked"]
        self.assertEqual(item["launcher"]["path"], str(self.launcher))
        self.assertFalse(item["write_authority"])
        self.assertEqual(config.read_bytes(), raw)

        # The released OMP inheritance reader chooses transport from url, not type.
        selections["host"] = None
        for extra, blocked, expected in (
            (b'type = "http"\n', True, self.launcher),
            (b'url = "https://example.invalid/mcp"\n', False, None),
            (b'url = ""\ntype = "sse"\n', True, self.launcher),
            (b'enabled = false\nurl = "https://example.invalid/mcp"\n', False, None),
        ):
            with self.subTest(extra=extra):
                config.write_bytes(raw + extra)
                view = render_candidates(inspect_retirement(selections=selections), purpose="reset")
                self.assertEqual(view["stop"], blocked)
                self.assertEqual(view["candidates"], [])
                if blocked:
                    (item,) = view["blocked"]
                    self.assertEqual(Path(item["launcher"]["path"]), expected)
                    self.assertFalse(item["write_authority"])
                self.assertEqual(config.read_bytes(), raw + extra)
        config.write_bytes(raw)
        selections["retiring_launchers"] = []
        (item,) = inspect_retirement(selections=selections)["items"]
        self.assertEqual(Path(item["launcher"]["path"]), self.launcher)
        self.assertFalse(item["write_authority"])

    def test_ambiguous_codex_mcp_tables_refuse_retirement(self):
        config = self.home / "config.toml"
        raw = (
            "[mcpServers.unrelated]\ncommand = 'keep'\n"
            "[mcp_servers.custom]\ncommand = " + json.dumps(str(self.launcher)) + "\n"
        ).encode()
        config.write_bytes(raw)
        selections = self._select(config, host="codex")
        selections["configs"] = [{"role": "codex-mcp", "path": str(config)}]
        report = inspect_retirement(selections=selections)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual([(e["path"], e["code"]) for e in report["errors"]], [(str(config), "invalid-config")])
        view = render_candidates(report, purpose="reset")
        self.assertTrue(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_nested_unowned_json_type_changes_block_attribution(self):
        config = self.home / "mcp.json"
        backup = self.vault / "original.json"
        for location in ("top-level", "neighbor"):
            with self.subTest(location=location):
                before = {"mcpServers": {}}
                after = {"mcpServers": {"sbtd-graft": self._server(self._global())}}
                left = before if location == "top-level" else before["mcpServers"]
                right = after if location == "top-level" else after["mcpServers"]
                left["foreign"] = {"nested": [True, {"fallback": False}]}
                right["foreign"] = {"nested": [1, {"fallback": 0}]}
                self._write(backup, before)
                raw = self._write(config, after, omp_output=True)
                original = snapshot(backup)
                evidence = self._evidence(_result(
                    str(config), "json", "graft-omp-mcp", original, snapshot(config),
                    {"path": str(backup), "state": original},
                ))
                report = inspect_retirement(selections=self._select(config), evidence=evidence)
                self.assertEqual(render_candidates(report, purpose="reset")["candidates"], [])
                self.assertTrue(render_candidates(report, purpose="reset")["stop"])
                self.assertEqual(config.read_bytes(), raw)

    def test_merge_preserves_deduplicated_manual_disclosures(self):
        first, second = self.home / "first", self.home / "second"
        (first / "graft").mkdir(parents=True)
        (first / ".graft").mkdir()
        (second / "graft").mkdir(parents=True)
        left = inspect_retirement(selections={"projects": [str(first)]})
        right = inspect_retirement(selections={"projects": [str(first), str(second)]})
        expected = {
            ("graph", str(first / "graft")), ("graph-state", str(first / ".graft")),
            ("graph", str(second / "graft")), ("npm", "<npm root -g>/@nanonets/graft"),
            ("telemetry", "~/.graft/telemetry.json"),
        }
        manual = render_candidates(merge_reports([left, right]), purpose="cleanup")["manual"]
        self.assertEqual({(row["kind"], row["path"]) for row in manual}, expected)
        self.assertEqual(len(manual), len(expected))
        self.assertEqual(merge_reports([right, left])["manual"], manual)

    def test_path_escape_and_arbitrary_created_fence_fail(self):
        config = self.home / "mcp.json"
        self._write(config, {"mcpServers": {}})
        with self.assertRaises(ContractError):
            inspect_retirement(selections=self._select(config), evidence=[{
                "kind": "operation-results", "path": str(self.vault / ".." / "outside.json"),
            }])
        project = self.home / "fenced"
        project.mkdir()
        agents = project / "AGENTS.md"
        agents.write_bytes(b"<!-- graft:start -->\nsecrets\n<!-- graft:end -->\n")
        evidence = self._evidence(_result(
            str(agents), "markdown", "graft-agents",
            {"type": "absent", "checksum": None}, snapshot(agents),
        ), name="fence-results.json")
        report = inspect_retirement(selections={
            "host": None, "configs": [], "projects": [str(project)],
            "vault": str(self.vault), "retiring_launchers": [],
        }, evidence=evidence)
        self.assertFalse(any(item.get("write_authority") for item in report["items"]))
        self.assertFalse(any(item.get("action") == "remove-file" for item in report["items"]))

    def test_empty_hook_group_does_not_authorize(self):
        config = self.home / "hooks.json"
        before_raw = (json.dumps({"other": True}, indent=2) + "\n").encode()
        backup = self.vault / "hooks-before.json"
        backup.write_bytes(before_raw)
        raw = self._write(config, {"other": True, "hooks": {"SessionStart": [{"hooks": []}]}})
        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks",
            {"type": "file", "checksum": _sha(before_raw)},
            {"type": "file", "checksum": _sha(raw)},
            {"path": str(backup), "state": {"type": "file", "checksum": _sha(before_raw)}},
        ), name="hook-results.json")
        selections = self._select(config, host="codex")
        selections["configs"] = [{"role": "codex-hooks", "path": str(config)}]
        report = inspect_retirement(selections=selections, evidence=evidence)
        self.assertFalse(any(item.get("write_authority") for item in report["items"]))
        self.assertEqual(config.read_bytes(), raw)

    def test_same_event_hook_commands_have_distinct_identities_and_risks(self):
        config = self.home / "hooks.json"
        safe = self.home / "other-installation" / LEGACY_LAUNCHER_RELATIVE
        safe.parent.mkdir(parents=True)
        safe.write_bytes(b"keep")
        bindings = [
            self._released_hooks(root, launcher=launcher)
            for launcher, root in ((self.launcher, self.home / "a"), (safe, self.home / "a"), (safe, self.home / "b"))
        ]
        managed = bindings[0]
        created = self._write_hooks(config, {event: [group] for event, group in managed.items()})
        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        selections = self._select(config, host="codex")
        selections["configs"] = [{"role": "codex-hooks", "path": str(config)}]
        report = inspect_retirement(selections=selections, evidence=evidence)
        (candidate,) = render_candidates(report, purpose="reset")["candidates"]
        self.assertEqual(candidate["action"], "remove-file")
        self.assertEqual(len(candidate["entries"]), 4)
        self.assertEqual(config.read_bytes(), created)

        groups = [binding["SessionStart"] for binding in bindings]
        raw = self._write_hooks(config, {"SessionStart": groups})
        report = inspect_retirement(selections=selections)
        self.assertEqual(len({item["id"] for item in report["items"]}), 3)
        view = render_candidates(report, purpose="reset")
        self.assertTrue(view["stop"])
        self.assertEqual([item["launcher"]["path"] for item in view["blocked"]], [str(self.launcher)])

        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks", {"type": "absent", "checksum": None}, snapshot(config),
        ))
        report = inspect_retirement(selections=selections, evidence=evidence)
        self.assertEqual(render_candidates(report, purpose="reset")["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

        backup = self.vault / "old-hooks.json"
        self._write_hooks(backup, {"SessionStart": groups[1:]})
        companions = {event: [group] for event, group in managed.items() if event != "SessionStart"}
        self._write_hooks(config, {"SessionStart": groups, **companions})
        original = snapshot(backup)
        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks", original, snapshot(config),
            {"path": str(backup), "state": original},
        ))
        report = inspect_retirement(selections=selections, evidence=evidence)
        self.assertEqual(render_candidates(report, purpose="reset")["candidates"], [])  # Not an append.
        raw = self._write_hooks(config, {"SessionStart": [*groups[1:], groups[0]], **companions})
        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks", original, snapshot(config),
            {"path": str(backup), "state": original},
        ))
        report = inspect_retirement(selections=selections, evidence=evidence)
        view = render_candidates(report, purpose="reset")
        self.assertFalse(view["stop"])
        (candidate,) = view["candidates"]
        self.assertEqual(len(candidate["entries"]), 4)
        self.assertEqual(render_candidate_bytes(raw, candidate), backup.read_bytes())
        self.assertEqual(len(view["preserved"]), 2)
        self.assertTrue(all(not item["write_authority"] for item in view["preserved"]))

    def test_hook_receipt_requires_complete_bindings_and_released_serialization(self):
        config = self.home / "hooks.json"
        selections = {**self._select(config, host="codex"), "configs": [{"role": "codex-hooks", "path": str(config)}]}
        first = self._released_hooks(self.home / "café project")
        second = self._released_hooks(self.home / "another project")
        live = {event: [group] for event, group in first.items()}
        pair = {event: [group, second[event]] for event, group in first.items()}
        first_group = first["SessionStart"]
        handler = first_group["hooks"][0]
        for label, raw, allowed in (
            ("released", released_codex_hooks_bytes({"hooks": live}), True),
            ("released-pair", released_codex_hooks_bytes({"hooks": pair}), True),
            ("one-event", released_codex_hooks_bytes({"hooks": {"SessionStart": live["SessionStart"]}}), False),
            ("other-root", released_codex_hooks_bytes({"hooks": {**live, "Stop": [second["Stop"]]}}), False),
            ("extra-root-event", released_codex_hooks_bytes({"hooks": {**live, "Stop": pair["Stop"]}}), False),
            ("inconsistent-binding-order", released_codex_hooks_bytes({"hooks": {
                **pair, "Stop": list(reversed(pair["Stop"])),
            }}), False),
            ("new-handler-metadata", released_codex_hooks_bytes({"hooks": {
                **live, "SessionStart": [{**first_group, "hooks": [dict(handler, statusMessage="operator")]}],
            }}), False),
            ("new-trust-state", released_codex_hooks_bytes({"hooks": live, "trust": {"SessionStart": True}}), False),
            ("reordered-group-fields", released_codex_hooks_bytes({"hooks": {
                **live, "SessionStart": [{"hooks": [handler], "matcher": first_group["matcher"]}],
            }}), False),
            ("escaped-unicode", (json.dumps({"hooks": live}, indent=2) + "\n").encode(), False),
            ("compact", json.dumps({"hooks": live}, ensure_ascii=False).encode(), False),
        ):
            with self.subTest(label=label):
                config.write_bytes(raw)
                evidence = self._evidence(_result(
                    str(config), "json", "graft-hooks", {"type": "absent", "checksum": None}, snapshot(config),
                ))
                view = render_candidates(inspect_retirement(selections=selections, evidence=evidence), purpose="reset")
                self.assertEqual(view["stop"], not allowed)
                if allowed:
                    (candidate,) = view["candidates"]
                    self.assertEqual(candidate["action"], "remove-file")
                    self.assertEqual(len(candidate["entries"]), 8 if label == "released-pair" else 4)
                else:
                    self.assertEqual(view["candidates"], [])
                self.assertEqual(config.read_bytes(), raw)

    def test_consecutive_hook_receipts_preserve_unchanged_group_multiplicity(self):
        config = self.home / "hooks.json"
        first, second = (self._released_hooks(self.home / root) for root in ("a", "b"))

        common = {"type": "command", "command": "foreign-fixture"}
        foreign = [{"matcher": matcher, "hooks": [common]} for matcher in ("startup", "resume", "resume")]
        initial = {"SessionStart": foreign}
        original, intermediate = (self.vault / name for name in ("hooks-initial", "hooks-intermediate"))
        old = self._write_hooks(original, initial)
        self._write_hooks(intermediate, {event: [*initial.get(event, []), group] for event, group in first.items()})
        raw = self._write_hooks(config, {
            event: [*initial.get(event, []), group, second[event]] for event, group in first.items()
        })
        selections = self._select(config, host="codex")
        selections["configs"] = [{"role": "codex-hooks", "path": str(config)}]

        def evidence(previous, after, name):
            before = snapshot(previous)
            return self._evidence(_result(
                str(config), "json", "graft-hooks", before, after, {"path": str(previous), "state": before},
            ), name=name)

        earlier = evidence(original, snapshot(intermediate), "first-hook-result.json")
        later = evidence(intermediate, snapshot(config), "second-hook-result.json")
        for bindings in (earlier + later, later + earlier):
            report = inspect_retirement(selections=selections, evidence=bindings)
            (candidate,) = render_candidates(report, purpose="reset")["candidates"]
            self.assertEqual(len(candidate["entries"]), 8)
            self.assertEqual(render_candidate_bytes(raw, candidate), old)
        # Safe-looking net changes cannot hide a fork or an edit between receipts.
        conflict = evidence(original, snapshot(config), "conflicting-hook-result.json")
        report = inspect_retirement(selections=selections, evidence=later + conflict + earlier)
        self.assertEqual(render_candidates(report, purpose="reset")["candidates"], [])
        self._write_hooks(intermediate, {
            event: [*(foreign[:-1] if event == "SessionStart" else []), group] for event, group in first.items()
        })
        tampered = evidence(intermediate, snapshot(config), "mismatched-hook-result.json")
        invalid = evidence(original, snapshot(intermediate), "foreign-change-hook-result.json")
        for bindings in (earlier + tampered, invalid + tampered):
            report = inspect_retirement(selections=selections, evidence=bindings)
            self.assertEqual(render_candidates(report, purpose="reset")["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_consecutive_fixed_root_receipts_require_an_exact_producer_write_on_each_edge(self):
        for role, owner, selector in (
            ("codex-mcp", "toml", "graft-mcp"), ("omp-mcp", "json", "graft-omp-mcp"),
        ):
            with self.subTest(role=role):
                omp = role == "omp-mcp"
                config = self.home / ("mcp.json" if omp else "config.toml")
                original, intermediate = [self.vault / f"{owner}-{name}" for name in ("initial", "intermediate")]
                roots = (self.home / "first", self.home / "second")
                keys = [f"sbtd-graft-{_sha(str(root).encode())[:16]}" for root in roots]

                def render(count, *, neighbor="fixture"):
                    rows = {key: self._server(self._fixed(root), cwd=str(root))
                            for key, root in zip(keys[:count], roots[:count])}
                    if omp:
                        return canonical_json_bytes({"mcpServers": {"neighbor": {"command": neighbor}, **rows}})
                    text = f"[mcp_servers.neighbor]\ncommand = {json.dumps(neighbor)}\n".encode()
                    for key, server in rows.items():
                        text = released_codex_mcp_bytes(text, {key: server})
                    return text

                original.write_bytes(render(0))
                intermediate.write_bytes(render(1))
                raw = render(2)
                config.write_bytes(raw)
                selections = {**self._select(config), "host": "omp" if omp else "codex",
                              "configs": [{"role": role, "path": str(config)}]}

                def evidence(previous, after, name):
                    before = snapshot(previous)
                    return self._evidence(_result(
                        str(config), owner, selector, before, snapshot(after),
                        {"path": str(previous), "state": before},
                    ), name=f"{owner}-{name}.json")

                first = evidence(original, intermediate, "first")
                second = evidence(intermediate, config, "second")
                report = inspect_retirement(selections=selections, evidence=second + first)
                (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
                self.assertEqual({item["entry"] for item in candidate["entries"]}, set(keys))
                self.assertEqual(render_candidate_bytes(raw, candidate), original.read_bytes())
                execution = self._execution(candidate, f"{owner}-fixed-chain")
                backup_candidate(candidate, destination=execution["backup_path"], vault=self.vault)
                result = apply_candidate(candidate, **execution)
                self.assertEqual(config.read_bytes(), original.read_bytes())
                self.assertEqual(Path(result["backup_ref"]["path"]).read_bytes(), raw)
                config.write_bytes(raw)

                fork = evidence(original, config, "fork")
                report = inspect_retirement(selections=selections, evidence=first + second + fork)
                self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
                intermediate.write_bytes(render(1, neighbor="foreign edit"))
                first = evidence(original, intermediate, "changed-first")
                second = evidence(intermediate, config, "changed-second")
                report = inspect_retirement(selections=selections, evidence=first + second)
                self.assertEqual(render_candidates(report, purpose="cleanup")["candidates"], [])
                self.assertEqual(config.read_bytes(), raw)

    def test_same_command_hook_metadata_cannot_change_with_managed_addition(self):
        config = self.home / "hooks.json"
        backup = self.vault / "hooks-before.json"
        managed = self._released_hooks()
        other = {"type": "command", "command": "foreign-hook", "timeout": True}
        self._write(backup, {"hooks": {"SessionStart": [{"hooks": [other]}]}})
        raw = self._write_hooks(config, {
            **{event: [group] for event, group in managed.items()},
            "SessionStart": [{"hooks": [dict(other, timeout=1)]}, managed["SessionStart"]],
        })
        original = snapshot(backup)
        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks", original, snapshot(config),
            {"path": str(backup), "state": original},
        ))
        selections = self._select(config, host="codex")
        selections["configs"] = [{"role": "codex-hooks", "path": str(config)}]
        view = render_candidates(inspect_retirement(selections=selections, evidence=evidence), purpose="reset")
        self.assertTrue(view["stop"])
        self.assertEqual(view["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_receipt_attributes_matcher_only_rewrite_and_keeps_foreign_mcp_hook_position(self):
        config = self.home / "hooks.json"
        backup = self.vault / "hooks-original.json"
        managed = self._released_hooks()
        handler = managed["SessionStart"]["hooks"][0]
        foreign = {"matcher": "startup", "hooks": [{"type": "mcp_tool", "server": "fixture", "tool": "record"}]}
        companions = {event: [group] for event, group in managed.items() if event != "SessionStart"}
        # The writer preserves the existing group's key order, then rewrites its handler.
        stop_handler = managed["Stop"]["hooks"][0]
        original = {
            "Stop": [{"hooks": [dict(reversed(tuple(stop_handler.items())))]}],
            "SessionStart": [{"hooks": [handler], "matcher": "resume"}, foreign],
            "UserPromptSubmit": companions["UserPromptSubmit"],
            "PostToolUse": companions["PostToolUse"],
        }
        updated = {"hooks": [handler], "matcher": managed["SessionStart"]["matcher"]}
        edited = {**original, "SessionStart": [updated, foreign], "Stop": companions["Stop"]}
        old = self._write_hooks(backup, original)
        raw = self._write_hooks(config, edited)
        state = snapshot(backup)
        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks", state, snapshot(config), {"path": str(backup), "state": state},
        ))
        selections = {
            **self._select(config, host="codex"), "configs": [{"role": "codex-hooks", "path": str(config)}],
            "retiring_launchers": [],
        }
        report = inspect_retirement(selections=selections, evidence=evidence)
        view = render_candidates(report, purpose="reset")
        self.assertFalse(view["stop"])
        (candidate,) = view["candidates"]
        self.assertEqual(json.loads(render_candidate_bytes(raw, candidate)), {
            "hooks": {**edited, "SessionStart": [{**updated, "hooks": []}, foreign]},
        })
        self.assertEqual(len(candidate["entries"]), 1)
        self.assertEqual(len(view["preserved"]), 3)
        self.assertTrue(all(not item["write_authority"] for item in view["preserved"]))
        self.assertEqual(config.read_bytes(), raw)
        self.assertEqual(backup.read_bytes(), old)

        # A duplicate match on an unchanged event would make the whole batch fail.
        duplicates = companions["UserPromptSubmit"] * 2
        self._write_hooks(backup, {**original, "UserPromptSubmit": duplicates})
        raw = self._write_hooks(config, {**edited, "UserPromptSubmit": duplicates})
        state = snapshot(backup)
        evidence = self._evidence(_result(
            str(config), "json", "graft-hooks", state, snapshot(config), {"path": str(backup), "state": state},
        ))
        report = inspect_retirement(selections=selections, evidence=evidence)
        self.assertEqual(render_candidates(report, purpose="reset")["candidates"], [])
        self.assertEqual(config.read_bytes(), raw)

    def test_rc2_hook_receipt_proves_initialization_of_null_sections(self):
        config = self.home / "hooks.json"
        backup = self.vault / "hooks-null.json"
        managed = {event: [group] for event, group in self._released_hooks().items()}
        foreign = {"hooks": [{"type": "mcp_tool", "server": "fixture", "tool": "record"}]}
        selections = {
            **self._select(config, host="codex"), "configs": [{"role": "codex-hooks", "path": str(config)}],
        }
        for old_hooks, installed in (
            (None, managed),
            ({"SessionStart": None, "Stop": [foreign]}, {
                "SessionStart": managed["SessionStart"], "Stop": [foreign, *managed["Stop"]],
                "UserPromptSubmit": managed["UserPromptSubmit"], "PostToolUse": managed["PostToolUse"],
            }),
        ):
            with self.subTest(old_hooks=old_hooks):
                old = self._write(backup, {"fixture": True, "hooks": old_hooks})
                raw = released_codex_hooks_bytes({"fixture": True, "hooks": installed})
                config.write_bytes(raw)
                state = snapshot(backup)
                evidence = self._evidence(_result(
                    str(config), "json", "graft-hooks", state, snapshot(config),
                    {"path": str(backup), "state": state},
                ))
                unwritten = render_candidates(inspect_retirement(selections=selections), purpose="cleanup")
                self.assertEqual(unwritten["candidates"], [])
                report = inspect_retirement(selections=selections, evidence=evidence)
                (candidate,) = render_candidates(report, purpose="cleanup")["candidates"]
                self.assertEqual(candidate["action"], "edit")
                self.assertEqual(len(candidate["entries"]), 4)
                self.assertEqual(render_candidate_bytes(raw, candidate), old)
                self.assertEqual(backup.read_bytes(), old)
                self.assertEqual(config.read_bytes(), raw)

    def test_rc2_hook_timeout_normalization_needs_sealed_exact_change_and_keeps_foreign_slots(self):
        config = self.home / "hooks.json"
        backup = self.vault / "hooks-original.json"
        manifest_path = self.vault / "manifest.json"
        deployment_path = self.vault / "deployment.json"
        join = subprocess.list2cmdline if os.name == "nt" else shlex.join
        launch = [sys.executable, "-E", "-s", str(self.launcher), "hook"]
        managed = self._released_hooks()
        handler = managed["SessionStart"]["hooks"][0]
        # The released merger compares flag names and values, then rewrites argv in producer order.
        previous = {**handler, "command": join([
            *launch, "--event", "session-start", "--node", str(self.node),
            "--root", str(self.home), "--entry", str(self.cli),
        ])}
        matcher = "startup|resume|clear|compact"
        foreign = {"matcher": "startup", "retainedMetadata": {"flag": True}, "hooks": [
            {"type": "mcp_tool", "server": "fixture", "tool": "record"},
            {"type": "command", "command": "foreign-fixture", "timeout": 20},
        ]}
        withdrawn = {event: [{**group, "hooks": []}] for event, group in managed.items()}
        withdrawn["SessionStart"].append(foreign)
        old = self._write(backup, {"hooks": {"SessionStart": [
            {"matcher": "resume", "hooks": [dict(previous, timeout=11, statusMessage="custom prior status")]}, foreign,
        ]}})
        state = snapshot(backup)
        selections = {
            **self._select(config, host="codex"), "configs": [{"role": "codex-hooks", "path": str(config)}],
        }
        evidence = [{"kind": "manifest-deployment", "manifest": str(manifest_path), "deployment": str(deployment_path)}]
        for timeout, live_matcher, live_foreign, expected in (
            (10, matcher, foreign, True),
            (10.0, matcher, foreign, False),
            (12, matcher, foreign, False),
            (10, "startup", foreign, False),
            (10, matcher, {**foreign, "matcher": "resume"}, False),
            (10, matcher, {**foreign, "retainedMetadata": {"flag": 1}}, False),
        ):
            with self.subTest(timeout=timeout, matcher=live_matcher, foreign=live_foreign):
                raw = self._write_hooks(config, {
                    **{event: [group] for event, group in managed.items()},
                    "SessionStart": [{"matcher": live_matcher, "hooks": [dict(handler, timeout=timeout)]}, live_foreign],
                })
                result = _result(
                    str(config), "json", "graft-hooks", state, snapshot(config), {"path": str(backup), "state": state},
                )
                manifest = _seal({"shared_operations": [
                    _configure_operation(config, "json", "graft-hooks", result),
                ]}, "manifest_id")
                deployment = _seal({"manifest_id": manifest["manifest_id"], "shared_results": [result]}, "deployment_id")
                manifest_path.write_bytes(canonical_json_bytes(manifest))
                deployment_path.write_bytes(canonical_json_bytes(deployment))
                report = inspect_retirement(selections=selections, evidence=evidence)
                view = render_candidates(report, purpose="reset")
                self.assertEqual(view["stop"], not expected)
                if expected:
                    (candidate,) = view["candidates"]
                    self.assertEqual(json.loads(render_candidate_bytes(raw, candidate)), {"hooks": withdrawn})
                    unbound = render_candidates(inspect_retirement(selections=selections), purpose="reset")
                    self.assertTrue(unbound["stop"])
                    self.assertEqual(unbound["candidates"], [])
                    config.write_bytes(raw + b"\n")
                    drifted = inspect_retirement(selections=selections, evidence=evidence)
                    self.assertEqual(drifted["items"][0]["verification"], "drifted")
                    self.assertEqual(render_candidates(drifted, purpose="reset")["candidates"], [])
                    self.assertEqual(config.read_bytes(), raw + b"\n")
                else:
                    self.assertEqual(view["candidates"], [])
                    self.assertEqual(config.read_bytes(), raw)
                self.assertEqual(backup.read_bytes(), old)

    def test_rc2_receipt_proves_a_singleton_rewrite_that_dropped_command_windows(self):
        config = self.home / "hooks.json"
        backup = self.vault / "windows-handler"
        managed = self._released_hooks()
        command = managed["SessionStart"]["hooks"][0]["command"]
        foreign = {"matcher": "startup", "hooks": [{"type": "mcp_tool", "server": "fixture", "tool": "record"}]}
        raw = self._write_hooks(config, {
            **{event: [group] for event, group in managed.items()},
            "SessionStart": [managed["SessionStart"], foreign],
        })
        withdrawn = {event: [{**group, "hooks": []}] for event, group in managed.items()}
        withdrawn["SessionStart"].append(foreign)
        selections = {**self._select(config, host="codex"), "configs": [{"role": "codex-hooks", "path": str(config)}]}
        self.assertEqual(render_candidates(inspect_retirement(selections=selections), purpose="reset")["candidates"], [])
        for previous_command in (command, "foreign-fixture"):
            with self.subTest(previous_command=previous_command):
                override = "foreign-windows-fixture" if previous_command == command else command
                old = self._write(backup, {"hooks": {"SessionStart": [
                    {"matcher": "resume", "hooks": [{
                        "type": "command", "command": previous_command, "commandWindows": override, "timeout": 11,
                    }]}, foreign,
                ]}})
                before = snapshot(backup)
                evidence = self._evidence(_result(
                    str(config), "json", "graft-hooks", before, snapshot(config),
                    {"path": str(backup), "state": before},
                ))
                report = inspect_retirement(selections=selections, evidence=evidence)
                view = render_candidates(report, purpose="reset")
                if previous_command == command:
                    (candidate,) = view["candidates"]
                    self.assertEqual(json.loads(render_candidate_bytes(raw, candidate)), {"hooks": withdrawn})
                else:
                    self.assertEqual(view["candidates"], [])
                    self.assertTrue(view["stop"])
                self.assertEqual(config.read_bytes(), raw)
                self.assertEqual(backup.read_bytes(), old)

    def test_retirement_refuses_managed_hook_inserted_inside_a_foreign_group(self):
        config = self.home / "hooks.json"
        backup = self.vault / "hooks-original.json"
        foreign = {"type": "mcp_tool", "server": "fixture", "tool": "record"}
        managed = self._released_hooks()
        group = {"matcher": "startup|resume|clear|compact", "hooks": [foreign]}
        old = self._write(backup, {"hooks": {"SessionStart": [group]}})
        handler = managed["SessionStart"]
        state = snapshot(backup)
        selections = {**self._select(config, host="codex"), "configs": [{"role": "codex-hooks", "path": str(config)}]}
        for groups, allowed in (
            ([{**group, "hooks": [*handler["hooks"], foreign]}], False),
            ([{**group, "hooks": [foreign, *handler["hooks"]]}], False),
            ([handler, group], False),
            ([group, handler], True),
        ):
            with self.subTest(allowed=allowed):
                raw = self._write_hooks(config, {
                    **{event: [group] for event, group in managed.items()}, "SessionStart": groups,
                })
                evidence = self._evidence(_result(
                    str(config), "json", "graft-hooks", state, snapshot(config), {"path": str(backup), "state": state},
                ))
                report = inspect_retirement(selections=selections, evidence=evidence)
                view = render_candidates(report, purpose="reset")
                self.assertEqual(view["errors"], [])
                self.assertEqual(view["stop"], not allowed)
                if allowed:
                    (candidate,) = view["candidates"]
                    self.assertEqual(render_candidate_bytes(raw, candidate), old)
                else:
                    self.assertEqual(view["candidates"], [])
                    self.assertEqual(len(view["blocked"]), 4)
                    self.assertTrue(all(not item["write_authority"] for item in view["blocked"]))
                self.assertEqual(config.read_bytes(), raw)
                self.assertEqual(backup.read_bytes(), old)


if __name__ == "__main__":
    unittest.main()
