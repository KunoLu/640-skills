"""Evidence-only retirement report and authenticated candidate rendering.

A file checksum is not ownership of every matching shape inside it. An entry
is removable only when a bound receipt shows that exact entry changed between
the retained original and the live post-write bytes. Preexisting identical
shapes, no-op writes, mixed unknown edits, and unreadably linked paths are
not claimed. The captured POSIX mode or Windows owner, group and DACL describe
the live file, not the permissions at the time of the historical write.

Evidence and retained originals must be regular files inside the caller's
vault. A binding may explicitly select a private copy of a receipt's
``backup_ref``; the receipt path is an identity, not a path to open. The copy
proves bytes, not historical permissions. Symlinks, reparse points, hardlinks
and other noncanonical evidence paths fail closed. Documents
that establish authority also require private Windows ACLs; retained user
bytes supply content, not authority. Place an rc2 upgrade receipt at the
vault path its wrapper ``receipt_path`` names; that field must be the file
actually read, and ``status`` must equal the payload status. Historical plans
are not required to carry ``graftRetirement``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from codecs import BOM_UTF8
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from functools import cache
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
from subprocess import list2cmdline
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from onboard_contracts import (
    ContractError,
    canonical_json_bytes,
    operation_id,
    resource_id,
)
import sbtd_retirement_permissions as windows_permissions
from sbtd_retirement_paths import HISTORY_DIRS, LEGACY_LAUNCHER_RELATIVE

INSTALLER_WRITE_CONTRACT = 3

REPORT_SCHEMA = "sbtd-retirement/1"
RECEIPT_SCHEMA = "sbtd-retirement-receipt/1"
_INTENT_SCHEMA = "sbtd-retirement-intent/1"
DESCRIPTOR_SCHEMA = "sbtd-retirement-evidence/1"
_RETIRED_SKILL_ASSET = (
    Path(__file__).resolve().parents[1] / "assets/retired-skill-fingerprints.json"
)
RETIRED_SKILL_SCOPE = "Only exact published Skill identities are in scope; all other directories are preserved."


@cache
def published_retired_skill_fingerprints() -> dict[str, frozenset[str]]:
    with _RETIRED_SKILL_ASSET.open(encoding="utf-8") as handle:
        table = json.load(handle)
    pins = {name: set(hashes) for name, hashes in table["external"].items()}
    for release in table["caveman"].values():
        for name, digest in release["trees"].items():
            pins.setdefault(name, set()).add(digest)
    return {name: frozenset(hashes) for name, hashes in pins.items()}


def inspect_retired_skills(skills_root: Path) -> dict[str, list[dict[str, Any]]]:
    """Prove published ownership separately from the exact cleanup snapshot."""
    from sbtd_migration_files import _canonical, directory_snapshot, read_file

    candidates: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    try:
        _canonical(skills_root)
        pins = published_retired_skill_fingerprints()
        with os.scandir(skills_root) as entries:
            names = sorted(entry.name for entry in entries if entry.name in pins)
    except FileNotFoundError:
        return {"candidates": candidates, "blocked": blocked}
    except (ContractError, OSError) as error:
        reason = (
            error.message
            if isinstance(error, ContractError)
            else "Skills root could not be listed safely"
        )
        blocked.append({"path": str(skills_root), "reason": f"{reason}; preserved"})
        return {"candidates": candidates, "blocked": blocked}

    for name in names:
        path = skills_root / name
        item = {"kind": "skill-directory", "name": name, "path": str(path)}
        try:
            state, entries = directory_snapshot(path)
            if state["type"] == "absent":
                continue
            paths = [(PurePosixPath(entry["path"]), entry) for entry in entries]
            # Project only regular bytecode and its cache-only directories out
            # of ownership. The unfiltered snapshot still seals cleanup and rollback.
            bytecode = {
                relative
                for relative, entry in paths
                if entry["type"] == "file" and relative.suffix in {".pyc", ".pyo"}
            }
            non_cache_parents = {
                relative.parent for relative, _ in paths if relative not in bytecode
            }
            cache_parents = {relative.parent for relative in bytecode}
            ignored = bytecode | {
                parent
                for parent in cache_parents - non_cache_parents
                if parent.name == "__pycache__"
            }
            parents = {
                relative.parent for relative, _ in paths if relative not in ignored
            }
            digest = hashlib.sha256()
            for relative, entry in paths:
                if relative in ignored:
                    continue
                if entry["type"] == "directory":
                    # Release hashes do not encode directories; reject empty additions.
                    if relative not in parents:
                        raise ContractError(
                            "ownership-conflict", "extra empty directory in Skill tree"
                        )
                    continue
                encoded_path = entry["path"].encode("utf-8")
                content = read_file(
                    path / entry["path"],
                    {"type": "file", "checksum": entry["checksum"]},
                )
                digest.update(len(encoded_path).to_bytes(8, "big"))
                digest.update(encoded_path)
                digest.update(len(content).to_bytes(8, "big"))
                digest.update(content)
            fingerprint = digest.hexdigest()
            if fingerprint not in pins[name]:
                raise ContractError(
                    "ownership-conflict", "tree does not match a published fingerprint"
                )
            candidates.append(dict(item, fingerprint=fingerprint, before=state))
        except (ContractError, OSError, UnicodeError) as error:
            reason = (
                error.message
                if isinstance(error, ContractError)
                else "Skill tree could not be read safely"
            )
            blocked.append(dict(item, reason=f"{reason}; preserved"))
    return {"candidates": candidates, "blocked": blocked}


_PURPOSES = frozenset({"check", "plan", "reset", "upgrade", "cleanup"})
_EXECUTABLE = frozenset({"reset", "upgrade", "cleanup"})
_ROLES = frozenset({"codex-mcp", "codex-hooks", "omp-mcp"})
_HOST_ROLES = {"codex": frozenset({"codex-mcp", "codex-hooks"}), "omp": frozenset({"omp-mcp"})}
_SELECTORS = {
    "codex-mcp": ("toml", "graft-mcp"),
    "codex-hooks": ("json", "graft-hooks"),
    "omp-mcp": ("json", "graft-omp-mcp"),
    "agents-fence": ("markdown", "graft-agents"),
}
_RESULT_KEYS = frozenset({
    "phase", "resource_id", "operation_ids", "dependent_projects",
    "status", "backup_ref", "before", "after", "error",
})
_UPGRADE_WRAPPER = frozenset({"receipt_path", "status"})
_UPGRADE_ROW_KEYS = frozenset({
    "id", "kind", "target", "decision", "result", "before", "desired", "after",
    "mechanical_after", "mechanical_before", "backup_ref", "created_parents",
    "reason", "mutated",
})
_UPGRADE_BIND = ("kind", "target", "before", "desired", "decision")
_ROW_OPTIONAL = frozenset({
    "mode_before", "mode_after", "windows_acl_digest", "windows_acl_digest_after",
    "posix_owner", "posix_owner_after",
})
# Exact released bodies and their producer templates plus the separating newline.
_V20_FENCE_PREFIX_SHA = "67fe66b275abfd881352487d1d974a9a507ad1a5839beef756e103b240547964"
_V202_FENCE_BODY_SHA = "965b809409260a285d7c4b1083ba72a60e65db02a1707599632925ed2fcf968c"
_V20_FENCE_BODY_SHAS = frozenset({
    "bb248f94f87e023fb399137cc44d55eca9b330c8020d5f0c465fdf03ca7d6e34",  # v2.0.0
    _V202_FENCE_BODY_SHA,
})
_RC2_FENCE_PREFIX_SHA = "aad02ce66a32aa03dbaa793615ca0c34fd3730e67cd2adeb98b58dadec453f92"
_V22RC2_FENCE_BODY_SHA = "7a697bc2a19853aa0c63ea89198b656adb055e7d0a4cad6989f4cb70a241f3e9"
_RC2_FENCE_BODY_SHAS = frozenset({
    _V202_FENCE_BODY_SHA,  # v2.1.0-rc.2 reused the v2.0.2 body with the newer template.
    "8fae5c5517be8fd263af5443ac16918e9c9993c1af205cedfd4a4421a6ff12dd",  # v2.1.0
    _V22RC2_FENCE_BODY_SHA,
})
_FENCE_START = "<!-- graft:start -->"
_FENCE_END = "<!-- graft:end -->"
_FENCE_LINE = rf"^[ \t]*(?:\ufeff)?({re.escape(_FENCE_START)}|{re.escape(_FENCE_END)})[ \t]*\r?$"
_FENCE_START_BYTES = _FENCE_START.encode()
_FENCE_END_BYTES = _FENCE_END.encode()
_FENCE_BYTES = re.compile(_FENCE_LINE.replace(r"\ufeff", r"\xef\xbb\xbf").encode("ascii"), re.MULTILINE)
_INLINE_FENCE_START = re.compile(re.escape(_FENCE_START_BYTES) + rb"\r?\n")
_INLINE_FENCE_END = re.compile(rb"\n" + re.escape(_FENCE_END_BYTES))
_GLOBAL_KEY = "sbtd-graft"
_LAUNCHER_NAME = Path(LEGACY_LAUNCHER_RELATIVE).name
_PACKAGE_BIN = ("node_modules", "@nanonets", "graft", "dist", "bin", "graft.js")
_ENV = {"DO_NOT_TRACK": "1", "DNT": "1"}
_FLAGS = ("-E", "-s")
_HOME_PATH_VARS = frozenset({"HOME", "USERPROFILE"})
_OMP_VAR = re.compile(r"\$\{([^}:]+)(?::-([^}]*))?\}")
_HOOK_OPERATORS = "();<>|&"
# Keep quoted punctuation in its word; shlex's punctuation tokens lose this distinction.
_POSIX_SHELL_WORD = re.compile(
    r"""(?:[^'"\\`$();<>|&\0 \t\r\n]|\$(?!\()|'[^'\0]*'|"(?:[^"\\`$\0]|\$(?!\()|\\[^\0])*"|\\[^\0])+"""
)
_CMD_SHELL_WORD = re.compile(r'(?:[^"^()<>&|\0 \t\r\n]|"[^"\0]*"|\^[^\r\n\0])+')
_CMD_LITERAL = re.compile(r'"[^"]*"|\^[^\r\n]')
_POWERSHELL_WORD = re.compile(
    r"""(?:[^'"`$();{}<>|&\0 \t\r\n]|\$(?!\()|'(?:''|[^'\0])*'|"(?:[^"`$\0]|\$(?!\())*")+"""
)
_POWERSHELL_LITERAL = re.compile(r"""'(?:''|[^'])*'|"[^"]*" """, re.VERBOSE)
_REDIRECTION = re.compile(r">>|<>|>&|<&|[<>]")
_SHELL_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SHELL_COMPOUND = frozenset({
    "{", "}", "if", "then", "elif", "elseif", "else", "fi", "while", "until", "do", "done", "!",
})
_SHELL_OPAQUE = frozenset({
    "for", "foreach", "case", "switch", "select", "function", "time", "try", "catch", "finally", "[[", "]]",
    "coproc",
})
_CMD_OPAQUE = frozenset({"if", "else", "for", "goto", "shift", "set", "endlocal", "setlocal"})
_SHELL_CWD_COMMANDS = frozenset({"cd", "chdir", "pushd", "popd", "set-location", "push-location", "pop-location", "sl"})
_SHELL_DYNAMIC_CONTEXT = frozenset({".", "source", "export", "unset", "readonly", "declare", "typeset"})
_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "cmd", "powershell", "pwsh"})
_PYTHON_INTERPRETER = re.compile(r"(?:python|pypy)(?:\d+(?:\.\d+)*t?)?|py")
# CPython's short options without operands, excluding the no-execution modes.
_PYTHON_SWITCHES = frozenset("bBdEiIOPqRsStuvx")
_PYTHON_INFORMATION = frozenset({"--help", "--help-all", "--help-env", "--help-xoptions", "--version"})
_JS_INTERPRETER = frozenset({"node", "nodejs", "bun", "deno"})
_NPM_EXEC_COMMANDS = frozenset({"exec", "exe", "x"})
_NPM_RUN_COMMANDS = frozenset({"run", "run-script", "ru", "rum", "urn"})
_NPM_SCRIPT_COMMANDS = _NPM_RUN_COMMANDS | {"start", "stop", "restart", "test", "t", "tst"}
_NPM_INSTALL_COMMANDS = frozenset({"ci", "clean-install", "install-clean", "ic", "install", "i", "add", "rebuild", "rb"})
_NPM_QUERY_COMMANDS = frozenset({"view", "v", "show", "info", "ls", "list", "ll", "la", "search", "find", "help",
                                 "help-search", "explain", "why", "prefix", "root", "outdated", "ping", "whoami"})
_NESTED_EXECUTABLES = _JS_INTERPRETER | _SHELLS | {"npm", "npx", "env", "exec", "command", "call"}
_NPM_SHORT_OPTIONS = frozenset("?BCDEHLOPSacdfghlmnpqsvwy")
_NPM_VALUE_LONG = frozenset({
    "cache", "cafile", "globalconfig", "location", "loglevel", "message", "node-options",
    "otp", "prefix", "registry", "scope", "script-shell", "shell", "tag", "user-agent",
    "userconfig", "workspace",
})
# nopt leaves the next option in place for plain String, not for Path or union types.
_NPM_PLAIN_STRINGS = frozenset({"message", "m", "scope", "shell", "tag", "user-agent"})
_NPM_SWITCH_LONG = frozenset({
    "all", "audit", "no-audit", "dev", "dry-run", "force", "fund", "global", "help", "ignore-scripts", "json",
    "long", "no", "no-install", "offline", "parseable", "prefer-offline", "prefer-online",
    "production", "quiet", "save", "silent", "usage", "verbose", "version", "workspaces",
    "yes",
})
_NPM_VALUE_SHORT = frozenset("CLmw")
_NPM_SWITCH_SHORT = frozenset("?BHSabcdefghlopqsvy")
# npx always consumes the next token for these, even when it starts with "-".
_NPX_FORCED_VALUES = frozenset({
    "cache", "call", "n", "node-arg", "npm", "package", "shell", "userconfig", "c", "p",
})
_NPM_NAME_SPEC = re.compile(r"((?:@[\w~-][\w.~-]*/)?[\w~-][\w.~-]*)(?:@(.*))?\Z", re.ASCII)
_NPM_TARBALL_SUFFIXES = (".tgz", ".tar.gz", ".tar")
_POSIX_PLUS_FLAGS = re.compile(r"\+[abCcefhiklmnpqrstuvxBHIPT]+")
_NODE_ENV_FILES = frozenset({"--env-file", "--env-file-if-exists"})
_NODE_DATA_OPTIONS = frozenset({"--conditions", "--input-type"})
_NODE_SWITCHES = frozenset({
    "-c", "--check", "--enable-source-maps", "--no-warnings", "--trace-warnings",
    "--no-deprecation",
    "--preserve-symlinks", "--preserve-symlinks-main", "--trace-deprecation", "--trace-uncaught",
})
_POSIX_SHORT_FLAGS = re.compile(r"-[abCcefhiklmnpqrstuvxBHIPT]+")
_LITERAL_SHELL_MESSAGE = re.compile(r"(?:echo|printf)(?:[ \t]+[\w.,:/%=-]+)*[ \t]*")
_HOOK_FLAGS = ("--root", "--node", "--entry", "--event")
# The tagged Codex hook writer is identical from v2.0.0-rc.1 through v2.2.0-rc.2.
_RELEASED_HOOK_SPECS = {
    "SessionStart": ("session-start", "startup|resume|clear|compact", 10),
    "UserPromptSubmit": ("prompt", None, 15),
    "PostToolUse": ("post-edit", "apply_patch|Write|Edit|MultiEdit", 10),
    "Stop": ("stop", None, 130),
}
_HOOK_EVENTS = {flag: event for event, (flag, _, _) in _RELEASED_HOOK_SPECS.items()}
_HookPaths = tuple[str, str, str, str, str]  # Python, launcher, root, Node, CLI

__all__ = [
    "REPORT_SCHEMA",
    "inspect_retirement",
    "render_candidates",
    "render_candidate_bytes",
    "has_legacy_fence",
    "retirement_file_bytes",
    "backup_candidate",
    "capture_windows_permissions",
    "read_windows_permissions",
    "retain_windows_permissions",
    "retained_windows_permissions",
    "apply_candidate",
    "reconcile_candidate",
    "restore_candidate",
    "merge_reports",
]


@dataclass(frozen=True)
class _OmpObservation:
    environ: Mapping[str, str]
    cwds: tuple[Path, ...] | None
    config_dir: Path
    native_codex: bool
    claude_cwds: tuple[Path, ...] | None = None
    cursor_cwds: tuple[Path, ...] | None = None
    gemini_cwds: tuple[Path, ...] | None = None


def _fail(code: str, message: str) -> None:
    raise ContractError(code, message, exit_code=2)


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _files():
    try:
        from sbtd_migration_files import (
            _save_private_windows_file,
            assert_private_file,
            backup_reference,
            preflight_posix_permissions,
            read_file,
            remove_reference,
            require_private_directory,
            save_document,
            snapshot,
            write_file,
        )
    except ImportError as error:
        _fail("runtime-unavailable", "retirement file primitives are unavailable")
        raise error
    return {
        "assert_private_file": assert_private_file,
        "backup_reference": backup_reference,
        "preflight_posix_permissions": preflight_posix_permissions,
        "read_file": read_file,
        "remove_reference": remove_reference,
        "require_private_directory": require_private_directory,
        "save_document": save_document,
        "save_private_windows_file": _save_private_windows_file,
        "snapshot": snapshot,
        "write_file": write_file,
    }


def _as_path(value: Any, label: str) -> Path:
    if isinstance(value, Path):
        path = value
    elif isinstance(value, str) and value:
        path = Path(value)
    else:
        _fail("invalid-argument", f"{label} must be a path")
        raise AssertionError
    if not path.is_absolute():
        _fail("invalid-path", f"{label} must be absolute")
    return path


def _is_reparse(info: os.stat_result) -> bool:
    return bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _walk(path: Path) -> str:
    """Classify without following links. Unreadable and links are not absent."""
    if not path.is_absolute() or any(part in {".", ".."} for part in path.parts):
        return "invalid"
    current = Path(path.anchor)
    parts = path.parts[1:]
    if not parts:
        return "other"
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return "absent"
        except (OSError, ValueError):
            return "unreadable"
        if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
            return "unsafe"
        last = index == len(parts) - 1
        if last:
            if not stat.S_ISREG(info.st_mode):
                return "other"
            return "hardlink" if info.st_nlink > 1 else "file"
        if not stat.S_ISDIR(info.st_mode):
            return "other"
    return "absent"


def _alias(path: Path) -> bool:
    """True when the lexical spelling is not the physical path."""
    try:
        return os.path.realpath(path) != os.path.normpath(os.fspath(path))
    except OSError:
        return True


def _mode(path: Path) -> str | None:
    kind = _walk(path)
    if kind not in {"file", "other"}:
        return None
    try:
        return f"{stat.S_IMODE(path.lstat().st_mode):04o}"
    except OSError:
        return None


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _require_windows_digest(value: Any) -> None:
    if not _is_sha256(value):
        _fail("windows-permissions-unproven", "retirement requires a recorded Windows ACL digest")


def capture_windows_permissions(path: Path, expected_digest: str) -> bytes:
    """Read current native access only if it matches the sealed authority."""
    _require_windows_digest(expected_digest)
    raw = windows_permissions.capture(path)
    windows_permissions.require_private_file_replay(raw)
    if windows_permissions.digest(raw) != expected_digest:
        _fail("state-conflict", "the Windows ACL differs from the recorded state")
    return raw


def _state(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or set(value) != {"type", "checksum"}:
        return None
    kind = value.get("type")
    checksum = value.get("checksum")
    if kind == "absent" and checksum is None:
        return {"type": "absent", "checksum": None}
    if (
        kind == "file"
        and isinstance(checksum, str)
        and len(checksum) == 64
        and all(char in "0123456789abcdef" for char in checksum.lower())
    ):
        return {"type": "file", "checksum": checksum.lower()}
    return None


def _presence(path: str) -> str:
    kind = _walk(Path(path))
    if kind in {"unsafe", "invalid"} and _abs(path):
        # Resolve launcher aliases only for dependency reporting, never for a target or backup.
        try:
            kind = _walk(Path(os.path.realpath(path)))
        except (OSError, ValueError, RuntimeError):
            return "unknown"
    if kind == "file":
        return "present"
    if kind == "absent":
        return "absent"
    return "unknown"


def launcher_availability_matches(path: str, expected: str) -> bool:
    """Require a known recorded availability, not merely an unverified pathname."""
    return expected in ("absent", "present") and _presence(path) == expected


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {}
    for key, value in pairs:
        if key in document:
            raise ValueError("duplicate key")
        document[key] = value
    return document


def _constant(_value: str) -> None:
    raise ValueError("non-finite")


def _finite(value: Any) -> bool:
    if isinstance(value, float):
        return value == value and value not in (float("inf"), float("-inf"))
    if isinstance(value, list):
        return all(_finite(item) for item in value)
    if isinstance(value, dict):
        return all(_finite(item) for item in value.values())
    return True


def _strict_json(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        _fail("invalid-config", "a selected file is not strict UTF-8")
    try:
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, RecursionError):
        _fail("invalid-config", "a selected file is not strict JSON")
        raise AssertionError
    if not _finite(value):
        _fail("invalid-config", "a selected file contains a non-finite number")
    return value


def _read_bytes(path: Path, *, vault: Path | None = None) -> bytes:
    if _walk(path) != "file":
        _fail("unsafe-path", "retirement can read only a regular file")
    return _files()["read_file"](path, darwin_private_root=vault)


def _snapshot(path: Path, *, vault: Path | None = None) -> dict[str, Any]:
    if sys.platform == "darwin" and vault is not None:
        from sbtd_migration_files import _snapshot_private_darwin_file

        return _snapshot_private_darwin_file(path, vault)
    return _files()["snapshot"](path)


def _selections(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail("invalid-argument", "selections must be a mapping")
    unknown = set(value) - {
        "host", "configs", "projects", "vault", "retiring_launchers", "replacement_roots",
        "omp_environ", "codex_environ",
    }
    if unknown:
        _fail("invalid-argument", "selections contain an unknown field")
    host = value.get("host")
    if host not in {None, "codex", "omp"}:
        _fail("invalid-argument", "retirement host must be codex, omp, or absent")
    omp_environ = value.get("omp_environ")
    codex_environ = value.get("codex_environ")
    for environ, platform in ((omp_environ, "OMP"), (codex_environ, "Codex")):
        if environ is not None and (
            not isinstance(environ, Mapping)
            or set(environ) - _HOME_PATH_VARS
            or any(not _abs(item) or "\x00" in item for item in environ.values())
        ):
            _fail("invalid-argument", f"{platform} observation accepts only selected home paths")
    configs = value.get("configs", [])
    projects = value.get("projects", [])
    launchers = value.get("retiring_launchers", [])
    replacement_roots = value.get("replacement_roots", [])
    if any(isinstance(item, (str, bytes)) or not isinstance(item, Sequence)
           for item in (configs, projects, launchers, replacement_roots)):
        _fail("invalid-argument", "retirement selections are not the closed domain")
    parsed_configs = []
    seen: list[Path] = []
    for item in configs:
        if (
            not isinstance(item, Mapping)
            or not {"role", "path"} <= set(item)
            or set(item) - {
                "role", "path", "aliases", "project_local", "omp_cwds", "omp_claude_cwds", "omp_cursor_cwds",
                "omp_gemini_cwds", "codex_cwds",
            }
        ):
            _fail("invalid-argument", "a selected config must name its role and path")
        role = item.get("role")
        if role not in _ROLES or (host is not None and role not in _HOST_ROLES[host]):
            _fail("invalid-argument", "a selected config role is not valid for the host")
        path = _as_path(item.get("path"), "config path")
        project_local = item.get("project_local", False)
        if type(project_local) is not bool:
            _fail("invalid-argument", "project_local must be a boolean")
        is_codex = role in _HOST_ROLES["codex"]
        codex_cwds = item.get("codex_cwds", projects) if is_codex else ()
        if (
            ("codex_cwds" in item and not is_codex)
            or isinstance(codex_cwds, (str, bytes)) or not isinstance(codex_cwds, Sequence)
        ):
            _fail("invalid-argument", "Codex observation needs absolute session directories")
        observation = None
        foreign_json_cwds = ("omp_claude_cwds", "omp_cursor_cwds", "omp_gemini_cwds")
        if any(field in item for field in foreign_json_cwds) and role != "omp-mcp":
            _fail("invalid-argument", "foreign MCP observation requires an OMP JSON input")
        if omp_environ is not None and (role == "omp-mcp" or role == "codex-mcp" and "omp_cwds" in item):
            cwd_groups = {}
            for field in ("omp_cwds", *foreign_json_cwds):
                if field not in item:
                    continue
                cwds = item[field]
                if isinstance(cwds, (str, bytes)) or not isinstance(cwds, Sequence):
                    _fail("invalid-argument", "OMP observation needs absolute session directories")
                cwd_groups[field] = tuple(_as_path(cwd, "OMP session cwd") for cwd in cwds)
            observation = _OmpObservation(
                omp_environ, cwd_groups.get("omp_cwds", None if cwd_groups else ()),
                path.parent, host == "codex", claude_cwds=cwd_groups.get("omp_claude_cwds"),
                cursor_cwds=cwd_groups.get("omp_cursor_cwds"),
                gemini_cwds=cwd_groups.get("omp_gemini_cwds"),
            )
        elif any(field in item for field in ("omp_cwds", *foreign_json_cwds)):
            _fail("invalid-argument", "OMP observation needs a selected environment")
        aliases = item.get("aliases", ())
        if isinstance(aliases, (str, bytes)) or not isinstance(aliases, Sequence):
            _fail("invalid-argument", "selected config aliases must be a list")
        from sbtd_upgrade_paths import same_file_entry

        parsed_aliases = []
        for spelling in aliases:
            alias = _as_path(spelling, "config alias")
            # A case alias proves historical spelling, not a second write target.
            original = _file_stat(path, canonical=False)
            alternate = _file_stat(alias, canonical=False)
            if (
                original is None or alternate is None or not same_file_entry(path, alias)
            ):
                _fail("scope-conflict", "a selected config alias does not name the same file")
            parsed_aliases.append(alias)
        parsed_configs.append({
            "role": role, "path": path, "aliases": parsed_aliases,
            "project_local": project_local, "omp_observation": observation,
            "codex_cwds": tuple(str(_as_path(cwd, "Codex session cwd")) for cwd in codex_cwds),
        })
        seen.append(path)
    parsed_projects = []
    for item in projects:
        path = _as_path(item, "project root")
        target = path / "AGENTS.md"
        if seen:
            from sbtd_upgrade_paths import paths_overlap

            if any(paths_overlap(target, other) for other in seen):
                _fail("scope-conflict", "selected retirement targets must be distinct and non-nested")
        seen.append(target)
        parsed_projects.append(path)
    vault = value.get("vault")
    return {
        "host": host,
        "configs": parsed_configs,
        "projects": parsed_projects,
        "vault": None if vault is None else _as_path(vault, "vault"),
        "retiring_launchers": [str(_as_path(item, "retiring launcher")) for item in launchers],
        "replacement_roots": sorted({str(_as_path(item, "replacement root")) for item in replacement_roots}),
        "codex_environ": codex_environ,
    }


def _blank(status: str = "absent") -> dict[str, Any]:
    return {
        "schema": REPORT_SCHEMA,
        "status": status,
        "items": [],
        "errors": [],
        "manual": [],
        "proof_gap": None,
        "evidence_descriptor": None,
        "retiring_launchers": [],
        "mode_scope": "lstat-imode",
    }


def _overlap(vault: Path, selections: Mapping[str, Any]) -> None:
    targets = [item["path"] for item in selections["configs"]] + list(selections["projects"])
    for path in targets:
        if path == vault or path.is_relative_to(vault) or vault.is_relative_to(path):
            _fail("scope-conflict", "the retirement vault overlaps a selected path")


def _contained(path: Path, vault: Path) -> None:
    if path == vault or not path.is_relative_to(vault):
        _fail("scope-conflict", "retirement evidence must be a regular file inside the vault")
    if _walk(path) != "file" or _alias(path) or _alias(vault):
        _fail("unsafe-path", "retirement evidence must be a canonical regular file")


def _private_parents(path: Path, vault: Path) -> None:
    if sys.platform == "darwin":
        from sbtd_migration_files import _require_private_darwin_parents

        _require_private_darwin_parents(path, vault)
        return
    require = _files()["require_private_directory"]
    parent = vault
    for part in path.relative_to(vault).parts[:-1]:
        parent /= part
        require(parent)


def _evidence_document(path: Path, vault: Path, expected: Mapping[str, Any] | None = None) -> Any:
    _contained(path, vault)
    if os.name == "nt":
        _private_parents(path, vault)
        _files()["assert_private_file"](path)
    raw = _read_bytes(path, vault=vault)
    if expected is not None and expected != {"type": "file", "checksum": _sha(raw)}:
        _fail("binding-violation", "retirement evidence bytes differ from their bound reference")
    return _strict_json(raw)


def _private_permissions_path(path: Path, private_root: Path) -> Path:
    files = _files()
    private_root = files["require_private_directory"](private_root)
    path = _as_path(path, "Windows ACL backup")
    if path == private_root or not path.is_relative_to(private_root):
        _fail("scope-conflict", "the Windows ACL backup is outside the private vault")
    _private_parents(path, private_root)
    return path


def read_windows_permissions(path: Path, expected_digest: str, *, private_root: Path) -> bytes:
    """Read a private native descriptor whose semantics still match the seal."""
    _require_windows_digest(expected_digest)
    path = _private_permissions_path(path, private_root)
    _contained(path, private_root)
    _files()["assert_private_file"](path)
    raw = _read_bytes(path)
    if windows_permissions.digest(raw) != expected_digest:
        _fail("backup-conflict", "the Windows ACL backup differs from its recorded state")
    windows_permissions.require_private_file_replay(raw)
    return raw


def retain_windows_permissions(path: Path, raw: bytes, expected_digest: str, *, private_root: Path) -> None:
    """Retain descriptor bytes, not the source file's security on the sidecar."""
    _require_windows_digest(expected_digest)
    if windows_permissions.digest(raw) != expected_digest:
        _fail("state-conflict", "the captured Windows ACL differs from the recorded state")
    windows_permissions.require_private_file_replay(raw)
    path = _private_permissions_path(path, private_root)
    if _walk(path) == "absent":
        _files()["save_private_windows_file"](path, raw)
    read_windows_permissions(path, expected_digest, private_root=private_root)


def retained_windows_permissions(backup: Mapping[str, Any], expected_digest: str, *, vault: Path) -> bytes:
    path = _as_path(backup.get("path"), "backup")
    _contained(path, vault)
    _files()["assert_private_file"](path)
    return read_windows_permissions(path.with_name(path.name + ".windows-acl"), expected_digest, private_root=vault)


def _sealed(document: Any, id_key: str, *, extra: frozenset[str] = frozenset()) -> dict[str, Any]:
    required = {"schema_version", "payload", id_key}
    if (
        not isinstance(document, dict)
        or not required <= set(document)
        or set(document) - required - extra
    ):
        _fail("binding-violation", "retirement evidence is not a sealed document")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1 or not isinstance(document.get("payload"), dict):
        _fail("binding-violation", "retirement evidence is not a sealed document")
    if document.get(id_key) != _digest(document["payload"]):
        _fail("binding-violation", "retirement evidence digest does not match its payload")
    return document["payload"]


def _result(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or set(value) != _RESULT_KEYS or value.get("phase") != "deploy":
        return None
    if value.get("status") != "succeeded" or value.get("error") is not None:
        return None
    before = _state(value.get("before"))
    after = _state(value.get("after"))
    operations = value.get("operation_ids")
    resource = value.get("resource_id")
    if (
        before is None
        or after is None
        or not isinstance(operations, list)
        or not operations
        or not all(_is_sha256(item) for item in operations)
        or len(set(operations)) != len(operations)
        or not _is_sha256(resource)
    ):
        return None
    backup = value.get("backup_ref")
    parsed_backup = None
    if backup is not None:
        if not isinstance(backup, dict) or set(backup) != {"path", "state"}:
            return None
        state = _state(backup.get("state"))
        if state is None or state != before:
            return None
        parsed_backup = {"path": backup["path"], "state": state}
    elif before["type"] != "absent":
        return None
    return {
        "resource_id": resource,
        "operation_ids": operations,
        "before": before,
        "after": after,
        "backup_ref": parsed_backup,
    }


def _operation_results(document: Any) -> list[dict[str, Any]]:
    found: list[Any] = []
    if isinstance(document, dict):
        for envelope in (document, document.get("graftWiring")):
            if not isinstance(envelope, dict):
                continue
            # A migration retry copies observation rows, even when publishing
            # its nested deployment evidence fails.
            if envelope.keys() & {"deploymentEvidence", "migration", "reconciliation"}:
                _fail("binding-violation", "migration operation results require a bound manifest and deployment")
            if isinstance(envelope.get("operationResults"), list):
                found.extend(envelope["operationResults"])
    results = [item for item in (_result(value) for value in found) if item is not None]
    if not results:
        _fail("binding-violation", "operation evidence does not contain a bound write result")
    return results


def _stage_rows(payload: Mapping[str, Any], suffix: str) -> Iterator[tuple[str | None, Any]]:
    shared = payload.get(f"shared_{suffix}")
    if isinstance(shared, list):
        yield from ((None, row) for row in shared)
    projects = payload.get("projects")
    if isinstance(projects, list):
        for project in projects:
            private = project.get(f"private_{suffix}") if isinstance(project, dict) else None
            if isinstance(private, list):
                root = project.get("root")
                root = root if isinstance(root, str) else ""
                yield from ((root, row) for row in private)


def _dependencies(paths: Any) -> set[str] | None:
    if not isinstance(paths, list) or not paths or not all(_abs(path) for path in paths):
        return None
    distinct = set(paths)
    return distinct if len(distinct) == len(paths) else None


def _declared_operations(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    owners = {selector: owner for owner, selector in _SELECTORS.values()}
    declared = {}
    other_deploy = set()
    apply_resources = set()
    for root, operation in _stage_rows(payload, "operations"):
        if not isinstance(operation, dict):
            continue
        resource, target, selector, phase = (
            operation.get(key) for key in ("resource_id", "target", "selector", "phase")
        )
        change = operation.get("change")
        if not isinstance(change, dict) or change.get("kind") != "configure-graft":
            if phase == "deploy" and isinstance(resource, str):
                other_deploy.add(resource)
            prior_owner = operation.get("owner_kind")
            if (
                phase == "apply"
                and all(isinstance(value, str) and value for value in (resource, target, selector, prior_owner))
                and resource == resource_id(prior_owner, target)
                and operation.get("operation_id") == operation_id("apply", resource, selector)
            ):
                apply_resources.add((root, resource, target))
            continue
        owner = owners.get(selector) if isinstance(selector, str) else None
        dependencies = _dependencies(operation.get("dependent_projects"))
        if (
            owner is None or operation.get("owner_kind") != owner or phase != "deploy"
            or not _abs(target) or os.path.normpath(target) != target
            or resource != resource_id(owner, target)
            or operation.get("operation_id") != operation_id("deploy", resource, selector)
            or dependencies is None
            or (selector == "graft-agents" and (
                not _abs(root) or target != str(Path(root) / "AGENTS.md") or dependencies != {root}
            ))
            or (selector != "graft-agents" and root is not None)
        ):
            _fail("binding-violation", "manifest does not declare an exact Graft deployment operation")
        if resource in declared:
            _fail("binding-violation", "manifest declares conflicting Graft deployment operations")
        declared[resource] = {
            "operation_id": operation["operation_id"],
            "target": target,
            "selector": selector,
            "root": root,
            "dependencies": dependencies,
            "requirement": operation.get("before_requirement"),
        }
    if declared.keys() & other_deploy:
        _fail("binding-violation", "manifest declares conflicting Graft deployment operations")
    for resource, operation in declared.items():
        requirement = operation.pop("requirement")
        before = _state(requirement.get("state")) if isinstance(requirement, dict) else None
        if before is not None and requirement == {"kind": "state", "state": before}:
            operation["before"] = before
        elif requirement == {"kind": "phase-after", "phase": "apply", "resource_id": resource} and (
            operation["root"], resource, operation["target"]
        ) in apply_resources:
            # The deployment and retained original, not this requirement,
            # must still establish that the Graft write took place.
            operation["before"] = None
        else:
            _fail("binding-violation", "manifest does not bind the Graft deployment before-state")
    return declared


def _deployment_results(
    payload: Mapping[str, Any], declared: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if "reconciliation" in payload:
        # A successful current-state observation does not establish who wrote it.
        return []
    declared_ids = {operation["operation_id"] for operation in declared.values()}
    results = []
    seen = set()
    for root, value in _stage_rows(payload, "results"):
        if not isinstance(value, dict):
            continue
        resource = value.get("resource_id")
        operations = value.get("operation_ids")
        operation = declared.get(resource) if isinstance(resource, str) else None
        if operation is not None:
            if (
                resource in seen or root != operation["root"] or value.get("phase") != "deploy"
                or operations != [operation["operation_id"]]
                or _dependencies(value.get("dependent_projects")) != operation["dependencies"]
            ):
                _fail("binding-violation", "deployment evidence does not match its manifest operation")
            seen.add(resource)
        elif isinstance(operations, list) and any(
            isinstance(item, str) and item in declared_ids for item in operations
        ):
            _fail("binding-violation", "deployment evidence assigns a Graft operation to the wrong resource")
        result = _result(value)
        if result is not None:
            if operation is not None and operation["before"] is not None and result["before"] != operation["before"]:
                _fail("binding-violation", "deployment evidence does not match its manifest before-state")
            results.append(result)
    if not results:
        _fail("binding-violation", "deployment evidence does not contain a bound write result")
    return results


def _proof_targets(selections: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    targets = {str(root / "AGENTS.md"): ("agents-fence", str(root / "AGENTS.md")) for root in selections["projects"]}
    for config in selections["configs"]:
        if config["project_local"]:
            continue
        target = (config["role"], str(config["path"]))
        for path in (config["path"], *config["aliases"]):
            if targets.setdefault(str(path), target) != target:
                _fail("scope-conflict", "a retirement proof spelling names conflicting targets")
    return targets


def _bind_copy_source(
    known_sources: Mapping[str, object], sources: dict[str, tuple[str, str]],
    backup: Any, before: Mapping[str, Any], resource: str,
) -> None:
    original = backup.get("path") if isinstance(backup, dict) else None
    if not isinstance(original, str) or original not in known_sources:
        return
    if before["type"] != "file" or set(backup) != {"path", "state"} or _state(backup["state"]) != before:
        _fail("binding-violation", "a selected copy has no valid retained original state")
    bound = (resource, before["checksum"])
    if sources.setdefault(original, bound) != bound:
        _fail("binding-violation", "a selected copy matches conflicting receipt originals")


def _proof_backup_location(
    proof: Mapping[str, Any], target: Path, vault: Path | None = None,
) -> tuple[Path, Path | None]:
    backup = proof.get("backup_ref")
    if not isinstance(backup, dict) or set(backup) != {"path", "state"}:
        _fail("binding-violation", "an edit has no verified retained original")
    state = _state(backup["state"])
    if state is None or state["type"] != "file":
        _fail("binding-violation", "retirement requires a retained original file")
    path = _as_path(backup["path"], "backup")
    copy = proof.get("backup_copy")
    if copy is not None and (
        not isinstance(copy, dict) or set(copy) != {"source_id", "vault"} or not _is_sha256(copy["source_id"])
    ):
        _fail("binding-violation", "retirement copy provenance is not bound to a receipt original")
    root = None if copy is None else _as_path(copy["vault"], "copy vault")
    if root is not None:
        if vault is not None and root != vault:
            _fail("scope-conflict", "retirement copy is not bound to this vault")
        vault = _files()["require_private_directory"](root)
    if vault is not None:
        _contained(path, vault)
    elif _walk(path) != "file" or _alias(path):
        _fail("unsafe-path", "the retained original is not a canonical regular file")
    if _same_file(path, target):
        _fail("unsafe-path", "a retained original is a link to the live target")
    if root is not None:
        _private_parents(path, root)
        if os.name == "nt":
            _files()["assert_private_file"](path)
        else:
            info = _file_stat(path)
            if info is None or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                _fail("privacy-unproven", "retirement original copy is not a private file")
    return path, vault


def _read_proof_backup(proof: Mapping[str, Any], target: Path, vault: Path | None = None) -> bytes:
    path, vault = _proof_backup_location(proof, target, vault)
    raw = _read_bytes(path, vault=vault)
    if _sha(raw) != proof["backup_ref"]["state"]["checksum"]:
        _fail("binding-violation", "retained original bytes do not match the recorded state")
    return raw


def _bind_results(
    results: Sequence[Mapping[str, Any]],
    selections: Mapping[str, Any],
    kind: str,
    paths: tuple[str, ...],
    known_sources: Mapping[str, object],
    sources: dict[str, tuple[str, str]],
    declared: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    proofs = []
    targets = {}
    for spelling, (role, target) in _proof_targets(selections).items():
        owner, selector = _SELECTORS[role]
        targets[resource_id(owner, spelling)] = (spelling, role, target, selector)
    for result in results:
        identity = result["resource_id"]
        operation = None if declared is None else declared.get(identity)
        if declared is not None and operation is None:
            continue
        before, after, backup = (result[key] for key in ("before", "after", "backup_ref"))
        if after["type"] != "file":
            continue
        if backup is not None and isinstance(backup["path"], str) and backup["path"] in known_sources:
            if operation is not None or any(
                result["operation_ids"] == [operation_id("deploy", identity, graft_selector)]
                for _, graft_selector in _SELECTORS.values()
            ):
                _bind_copy_source(known_sources, sources, backup, before, identity)
        if identity not in targets:
            continue
        spelling, role, target, selector = targets[identity]
        if operation is not None and (operation["target"] != spelling or operation["selector"] != selector):
            _fail("binding-violation", "deployment evidence does not match its manifest operation")
        if result["operation_ids"] != [operation_id("deploy", identity, selector)]:
            continue
        if before == after:
            continue
        proofs.append({
            "kind": kind,
            "paths": paths,
            "target": target,
            "recorded_target": spelling,
            "role": role,
            "before": before,
            "after": after,
            "operation": "install" if before["type"] == "absent" else "replace",
            "backup_ref": backup,
        })
    return proofs


def _upgrade_wrapper(document: Mapping[str, Any], path: Path, payload: Mapping[str, Any]) -> None:
    if "status" in document and document["status"] != payload.get("status"):
        _fail("binding-violation", "upgrade receipt wrapper status does not match its payload")
    if "receipt_path" not in document:
        return
    declared = _as_path(document["receipt_path"], "receipt_path")
    if declared != path or _walk(declared) != "file" or _alias(declared):
        _fail("binding-violation", "upgrade receipt_path is not the file that was read")


def _upgrade_rows(
    receipt: Mapping[str, Any], plan_id: str, resources: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    if receipt.get("receipt_schema") != "upgrade-receipt" or receipt.get("plan_id") != plan_id:
        _fail("binding-violation", "upgrade receipt is not bound to its plan")
    rows = receipt.get("resources")
    if not isinstance(rows, list):
        _fail("binding-violation", "upgrade evidence is not a plan and apply receipt")
    bound = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("id"), str)
            or _UPGRADE_ROW_KEYS - set(row)
            or set(row) - _UPGRADE_ROW_KEYS - _ROW_OPTIONAL
            or not isinstance(row.get("created_parents"), list)
            or row["id"] in bound
        ):
            _fail("binding-violation", "upgrade receipt row is not the producer shape")
        resource = resources.get(row["id"])
        if resource is None or any(row.get(key) != resource.get(key) for key in _UPGRADE_BIND):
            _fail("binding-violation", "upgrade receipt row is not bound to its plan resource")
        bound[row["id"]] = row
    return bound


def _carried_upgrade_paths(
    row: dict[str, Any],
    receipt: Mapping[str, Any],
    resources: Mapping[str, Mapping[str, Any]],
    receipt_path: Path,
    vault: Path,
    cached: dict[str, tuple[dict[str, Any], dict[str, dict[str, Any]]]],
) -> tuple[str, ...] | None:
    paths = []
    while row["result"] == "skipped-complete":
        prior_id = receipt.get("previous_receipt_id")
        sequence = receipt.get("sequence")
        if not _is_sha256(prior_id) or type(sequence) is not int or sequence < 1:
            return None
        prior_path = receipt_path.with_name(f"upgrade-receipt-{prior_id}.json")
        if prior_id not in cached:
            document = _optional_document(prior_path, vault)
            if document is None:
                return None
            prior = _sealed(document, "receipt_id", extra=_UPGRADE_WRAPPER)
            _upgrade_wrapper(document, prior_path, prior)
            if document["receipt_id"] != prior_id:
                _fail("binding-violation", "upgrade predecessor digest does not match its receipt link")
            cached[prior_id] = prior, _upgrade_rows(prior, receipt["plan_id"], resources)
        prior, rows = cached[prior_id]
        earlier = rows.get(row["id"])
        if (
            type(prior.get("sequence")) is not int or prior["sequence"] != sequence - 1
            or any(prior.get(key) != receipt.get(key) for key in ("backup_root", "baseline_id"))
            or earlier is None or earlier["result"] not in ("succeeded", "skipped-complete")
            or not _same_value(row, {**earlier, "result": "skipped-complete"})
        ):
            return None
        paths.append(str(prior_path))
        row, receipt = earlier, prior
    return tuple(paths)


def _upgrade_proofs(
    plan: Mapping[str, Any],
    receipt: Mapping[str, Any],
    selections: Mapping[str, Any],
    paths: tuple[str, ...],
    vault: Path,
    known_sources: Mapping[str, object],
    sources: dict[str, tuple[str, str]],
) -> list[dict[str, Any]]:
    resources = plan.get("resources")
    if plan.get("plan_schema") != "upgrade-plan" or not isinstance(resources, list):
        _fail("binding-violation", "upgrade evidence is not a plan and apply receipt")
    by_id: dict[str, Mapping[str, Any]] = {}
    for resource in resources:
        if not isinstance(resource, dict) or not isinstance(resource.get("id"), str) or resource["id"] in by_id:
            _fail("binding-violation", "upgrade plan resources are not the producer shape")
        by_id[resource["id"]] = resource
    selected = _proof_targets(selections)
    proofs = []
    receipt_path = Path(paths[1])
    cached: dict[str, tuple[dict[str, Any], dict[str, dict[str, Any]]]] = {}
    for row in _upgrade_rows(receipt, _digest(plan), by_id).values():
        if row["result"] not in ("succeeded", "skipped-complete") or row["mutated"] is not True:
            continue
        if row["kind"] not in ("agents", "mcp") or row["decision"] not in ("install", "replace"):
            continue
        after = _state(row.get("after"))
        before = _state(row.get("before"))
        desired = _state(row.get("desired")) if row.get("desired") is not None else None
        if after is None or before is None or desired != after or after["type"] != "file" or before == after:
            continue
        if _state(row.get("mechanical_before")) != before or _state(row.get("mechanical_after")) != after:
            continue
        backup = row.get("backup_ref")
        spelling = row["target"]
        is_selected = isinstance(spelling, str) and spelling in selected
        ancestry = ()
        if row["result"] == "skipped-complete":
            source_path = backup.get("path") if isinstance(backup, dict) else None
            if not is_selected and not (isinstance(source_path, str) and source_path in known_sources):
                continue
            ancestry = _carried_upgrade_paths(row, receipt, by_id, receipt_path, vault, cached)
            if ancestry is None:
                continue
        if row["decision"] == "replace":
            _bind_copy_source(known_sources, sources, backup, before, row["id"])
        if not is_selected:
            continue
        role, target = selected[spelling]
        if row["kind"] != ("agents" if role == "agents-fence" else "mcp"):
            continue
        if row["decision"] != ("install" if before["type"] == "absent" else "replace"):
            _fail("binding-violation", "upgrade mutation contradicts its recorded before state")
        if ".." in Path(spelling).parts:
            _fail("unsafe-path", "upgrade evidence target is not canonical")
        if before["type"] != "absent":
            if not isinstance(backup, dict) or set(backup) != {"path", "state"} or _state(backup.get("state")) != before:
                _fail("binding-violation", "upgrade receipt backup is not the recorded original")
            backup = {"path": backup["path"], "state": before}
        elif backup is not None:
            continue
        resource = by_id[row["id"]]
        details = resource.get("details") if isinstance(resource.get("details"), dict) else {}
        launcher = details.get("launcher") if isinstance(details.get("launcher"), dict) else {}
        launcher_path = launcher.get("path")
        if isinstance(launcher_path, str) and (not _abs(launcher_path) or ".." in Path(launcher_path).parts):
            launcher_path = None
        prior_digest, managed_digest = details.get("before_managed_digest"), details.get("managed_digest")
        replacement = (
            row["kind"] == "mcp" and row["decision"] == "replace"
            and row["id"] == resource_id("upgrade-host", spelling)
            # The rc.2 host inventory string is normalized to a reference
            # before the plan is sealed; the launcher state lives in details.
            and launcher_path and resource.get("source") == {"path": launcher_path, "state": None}
            and _is_sha256(prior_digest) and _is_sha256(managed_digest)
        )
        proofs.append({
            "kind": "upgrade-plan-apply",
            "paths": (*paths, *ancestry),
            "target": target,
            "recorded_target": spelling,
            "role": role,
            "before": before,
            "after": after,
            "operation": row["decision"],
            "backup_ref": backup,
            "launcher": launcher_path if isinstance(launcher_path, str) else None,
            **({"mcp_replacement": [launcher_path, prior_digest, managed_digest]} if replacement else {}),
        })
    return proofs


def _binding_paths(item: Mapping[str, Any], vault: Path) -> tuple[str, ...]:
    kind = item.get("kind")
    keys = {
        "operation-results": ("path",),
        "manifest-deployment": ("manifest", "deployment"),
        "upgrade-plan-apply": ("plan", "receipt"),
    }.get(kind) if isinstance(kind, str) else None
    if keys is None or not {"kind", *keys} <= set(item) or set(item) - {"kind", "backup_copies", *keys}:
        _fail("binding-violation", "retirement evidence binding is not a recognized shape")
    paths = tuple(_as_path(item.get(key), key) for key in keys)
    if any(path == vault or not path.is_relative_to(vault) for path in paths):
        _fail("scope-conflict", "retirement evidence must be inside the vault")
    return tuple(str(path) for path in paths)


def _binding_copies(item: Mapping[str, Any], vault: Path) -> dict[str, Path]:
    value = item.get("backup_copies", {})
    if not isinstance(value, Mapping):
        _fail("binding-violation", "retirement backup copies must map original paths to copy paths")
    copies = {}
    for original, copy in value.items():
        if not isinstance(original, str) or not isinstance(copy, str):
            _fail("binding-violation", "retirement backup copies require path strings")
        source = _as_path(original, "receipt backup path")
        path = _as_path(copy, "backup copy")
        if any(
            raw != str(candidate) or "\x00" in raw or ".." in candidate.parts
            for raw, candidate in ((original, source), (copy, path))
        ) or source == path:
            _fail("binding-violation", "retirement backup copy paths are not distinct canonical spellings")
        if path == vault or not path.is_relative_to(vault):
            _fail("scope-conflict", "retirement backup copies must be inside the vault")
        copies[original] = path
    return copies


def _proofs_from_binding(
    item: Mapping[str, Any], selections: Mapping[str, Any], vault: Path,
    copies: Mapping[str, Path], known_sources: dict[str, tuple[str, str] | None],
) -> list[dict[str, Any]]:
    paths = _binding_paths(item, vault)
    kind = item["kind"]
    sources: dict[str, tuple[str, str]] = {}
    if kind == "operation-results":
        results = _operation_results(_evidence_document(Path(paths[0]), vault))
        proofs = _bind_results(results, selections, kind, paths, known_sources, sources)
    elif kind == "manifest-deployment":
        manifest_doc = _evidence_document(Path(paths[0]), vault)
        manifest = _sealed(manifest_doc, "manifest_id")
        deployment = _sealed(_evidence_document(Path(paths[1]), vault), "deployment_id")
        if deployment.get("manifest_id") != _digest(manifest):
            _fail("binding-violation", "deployment evidence is not bound to its manifest")
        declared = _declared_operations(manifest)
        proofs = _bind_results(
            _deployment_results(deployment, declared), selections, kind, paths, known_sources, sources, declared,
        )
        for proof in proofs:
            if proof["role"] == "agents-fence":
                proof["fence_manifest"] = manifest_doc
                proof["fence_vault"] = vault
    else:
        receipt_path = Path(paths[1])
        receipt_document = _evidence_document(receipt_path, vault)
        plan = _sealed(_evidence_document(Path(paths[0]), vault), "plan_id")
        receipt = _sealed(receipt_document, "receipt_id", extra=_UPGRADE_WRAPPER)
        _upgrade_wrapper(receipt_document, receipt_path, receipt)
        proofs = _upgrade_proofs(plan, receipt, selections, paths, vault, known_sources, sources)
    if not copies.keys() <= sources.keys():
        _fail("binding-violation", "a selected copy does not match an original in its receipt")
    for original, binding in sources.items():
        prior = known_sources[original]
        if prior is not None and prior != binding:
            _fail("binding-violation", "a selected copy matches conflicting receipt originals")
        known_sources[original] = binding
    for proof in proofs:
        backup = proof["backup_ref"]
        if backup is None:
            continue
        original = _as_path(backup["path"], "backup")
        target = Path(proof["target"])
        if original == target or original == Path(proof["recorded_target"]):
            _fail("unsafe-path", "a retained original names the live target")
        if backup["path"] in copies:
            proof["backup_ref"] = {**backup, "path": str(copies[backup["path"]])}
            proof["backup_copy"] = {"source_id": _digest(backup["path"]), "vault": str(vault)}
        path, root = _proof_backup_location(proof, target, vault)
        if backup["state"] != proof["before"] or _snapshot(path, vault=root) != proof["before"]:
            _fail("binding-violation", "a retained original does not match its recorded state")
    return proofs


def _load_evidence(
    evidence: Sequence[Any], selections: Mapping[str, Any], vault: Path | None
) -> tuple[list[dict[str, Any]], dict[str, str] | None]:
    if not evidence:
        return [], None
    if vault is None:
        _fail("invalid-argument", "retirement evidence requires a private vault")
    descriptor = None
    if len(evidence) == 1 and isinstance(evidence[0], Mapping) and evidence[0].get("kind") == "descriptor":
        if set(evidence[0]) != {"kind", "path"}:
            _fail("binding-violation", "retirement evidence descriptor is malformed")
        path = _as_path(evidence[0].get("path"), "descriptor")
        payload = _sealed(_evidence_document(path, vault), "descriptor_id")
        if payload.get("schema") != DESCRIPTOR_SCHEMA or not isinstance(payload.get("items"), list):
            _fail("binding-violation", "retirement evidence descriptor is malformed")
        evidence = payload["items"]
        descriptor = {"path": str(path), "descriptor_id": _digest(payload)}
    locations: dict[str, Path] = {}
    bindings = []
    for item in evidence:
        if not isinstance(item, Mapping):
            _fail("binding-violation", "retirement evidence binding is not a recognized shape")
        copies = _binding_copies(item, vault)
        for original, copy in copies.items():
            if locations.setdefault(original, copy) != copy:
                _fail("binding-violation", "a retained original names conflicting private copies")
        bindings.append((item, copies))
    known_sources: dict[str, tuple[str, str] | None] = dict.fromkeys(locations)
    proofs = []
    for item, copies in bindings:
        proofs.extend(_proofs_from_binding(item, selections, vault, copies, known_sources))
    return proofs, descriptor


def _fixed_key(root: str) -> str:
    return f"{_GLOBAL_KEY}-{hashlib.sha256(root.encode('utf-8')).hexdigest()[:16]}"


def _abs(value: object) -> bool:
    return isinstance(value, str) and os.path.isabs(value)


def _producer_payload(launcher: str, node: str, cli: str) -> bool:
    return (
        all(_abs(path) and "\x00" not in path and ".." not in Path(path).parts for path in (launcher, node, cli))
        and Path(launcher).name == _LAUNCHER_NAME
        and (Path(cli).name == "cli.js" or Path(cli).parts[-len(_PACKAGE_BIN):] == _PACKAGE_BIN)
    )


def _mcp_launcher(key: str, entry: Mapping[str, Any], *, omp: bool) -> str | None:
    """Return the launcher only for the producer argv, never a name-only key."""
    if key != _GLOBAL_KEY and not key.startswith(f"{_GLOBAL_KEY}-"):
        return None
    args = entry.get("args")
    command = entry.get("command")
    if not _abs(command) or not isinstance(args, list) or any(not isinstance(token, str) for token in args):
        return None
    if entry.get("env") != _ENV:
        return None
    base = {"type", "command", "args", "env"} if omp else {"command", "args", "env"}
    if omp and entry.get("type") != "stdio":
        return None
    if omp and any(_OMP_VAR.search(value) for value in (command, *args)):
        return None
    if (
        set(entry) == base and key == _GLOBAL_KEY
        and len(args) == 8 and args[:2] == list(_FLAGS) and args[3] == "mcp"
        and args[4::2] == ["--node", "--entry"] and _producer_payload(args[2], args[5], args[7])
    ):
        return args[2]
    if set(entry) != base | {"cwd"} or len(args) != 10 or args[:2] != list(_FLAGS) or args[3] != "mcp":
        return None
    if args[4::2] != ["--root", "--node", "--entry"]:
        return None
    root, launcher, node, cli = args[5], args[2], args[7], args[9]
    if _abs(root) and entry.get("cwd") == root and key == _fixed_key(root) and _producer_payload(launcher, node, cli):
        return launcher
    return None


def _cmd_split(command: str, *, punctuation: str = "") -> list[str]:
    argv: list[str] = []
    index = 0
    while index < len(command):
        while index < len(command) and command[index] in " \t":
            index += 1
        if index >= len(command):
            break
        if command[index] in punctuation:
            end = index + 1
            while end < len(command) and command[end] in punctuation:
                end += 1
            argv.append(command[index:end])
            index = end
            continue
        token: list[str] = []
        quoted = False
        while index < len(command):
            char = command[index]
            if char == '"':
                quoted = not quoted
                index += 1
                continue
            if not quoted and (char in " \t" or char in punctuation):
                break
            token.append(char)
            index += 1
        argv.append("".join(token))
    return argv


def _hook_argv(command: str) -> list[str] | None:
    if os.name != "nt":
        try:
            return shlex.split(command)
        except ValueError:
            return None
    # The tagged writer counts matches using Windows C runtime quoting, not shell operators.
    argv = []
    index = 0
    while index < len(command):
        while index < len(command) and command[index] in " \t":
            index += 1
        if index == len(command):
            break
        token = []
        quoted = False
        while index < len(command):
            start = index
            while index < len(command) and command[index] == "\\":
                index += 1
            backslashes = index - start
            if index < len(command) and command[index] == '"':
                token.append("\\" * (backslashes // 2))
                if backslashes % 2:
                    token.append('"')
                elif quoted and command[index:index + 2] == '""':
                    token.append('"')
                    index += 1
                else:
                    quoted = not quoted
                index += 1
                continue
            token.append("\\" * backslashes)
            if index == len(command) or (not quoted and command[index] in " \t"):
                break
            token.append(command[index])
            index += 1
        argv.append("".join(token))
    return argv


def _hook_dependency_tokens(command: str) -> list[str] | None:
    """Read shell words and operators without interpreting or executing them."""
    if os.name == "nt":
        return _cmd_split(command, punctuation=_HOOK_OPERATORS)
    lexer = shlex.shlex(command, posix=True, punctuation_chars=_HOOK_OPERATORS)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return None


def _hook_flag_binding(
    argv: list[str] | None, *, reordered: bool = False,
) -> tuple[bool, str, str, str, str, str, str] | None:
    if argv is None:
        return None
    isolated = len(argv) == 13 and argv[1:3] == list(_FLAGS) and argv[4] == "hook"
    if isolated:
        flags, launcher = argv[5:], argv[3]
    elif len(argv) == 11 and argv[2] == "hook":
        flags, launcher = argv[3:], argv[1]
    else:
        return None
    names = flags[::2]
    if set(names) != set(_HOOK_FLAGS) or (not reordered and tuple(names) != _HOOK_FLAGS):
        return None
    values = dict(zip(names, flags[1::2]))
    root, node, cli, event = (values[name] for name in _HOOK_FLAGS)
    return (isolated, argv[0], launcher, root, node, cli, event) if event in _HOOK_EVENTS else None


def _hook_binding(
    command: str, *, reordered: bool = False, check_shell: bool = True,
) -> tuple[bool, str, str, str, str, str, str] | None:
    argv = _hook_argv(command)
    binding = _hook_flag_binding(argv, reordered=reordered)
    if binding is None:
        return None
    _, python, launcher, root, node, cli, _ = binding
    if (
        not _abs(python) or not _abs(root) or not _producer_payload(launcher, node, cli)
        or (check_shell and _hook_dependency_tokens(command) != argv)
    ):
        return None
    return binding


def _hook_identity(command: str, *, reordered: bool = False) -> tuple[str, str] | None:
    binding = _hook_binding(command, reordered=reordered)
    return (_HOOK_EVENTS[binding[-1]], binding[2]) if binding is not None else None


def _hook_entry(event: str, command: str) -> str:
    # The full command identifies a hook without disclosing its arguments.
    return f"{event}:{_digest(command)}"


def _toml_document(raw: bytes) -> dict[str, Any]:
    if not raw.strip():
        return {}
    try:
        from tomllib import loads
    except ImportError:  # Python 3.10: use the package's declared TOML reader.
        try:
            from tomlkit import loads
        except ImportError:
            _fail("toml-reader-unavailable", "the TOML reader is unavailable")
    try:
        document = loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        _fail("invalid-config", "a selected file is not strict TOML")
        raise AssertionError
    return document.unwrap() if hasattr(document, "unwrap") else dict(document)


def _json_document(raw: bytes, *, omp: bool = False) -> dict[str, Any]:
    if omp:
        raw = raw.removeprefix(BOM_UTF8)
    if not raw.strip():
        return {}
    document = _strict_json(raw)
    if not isinstance(document, dict):
        _fail("invalid-config", "a selected MCP document is not an object")
    return document


def _servers(document: Mapping[str, Any], *, omp: bool) -> dict[str, Any]:
    key = _table_key(document, omp=omp)
    servers = document.get(key, {})
    if not isinstance(servers, dict):
        _fail("invalid-config", "a selected MCP table is not a table")
    return servers


def _plain(value: Any) -> Any:
    if hasattr(value, "unwrap"):
        value = value.unwrap()
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _same_value(before: Any, after: Any) -> bool:
    if type(before) is not type(after):
        return False
    if isinstance(before, dict):
        return before.keys() == after.keys() and all(
            _same_value(value, after[key]) for key, value in before.items()
        )
    if isinstance(before, list):
        return len(before) == len(after) and all(
            _same_value(left, right) for left, right in zip(before, after)
        )
    return before == after


def _table_key(document: Mapping[str, Any], *, omp: bool) -> str:
    if not omp and "mcp_servers" in document and "mcpServers" in document:
        _fail("invalid-config", "a selected Codex file has ambiguous MCP server tables")
    return "mcpServers" if omp or "mcpServers" in document else "mcp_servers"


def _foreign_same(before: Mapping[str, Any], after: Mapping[str, Any], table: str) -> bool:
    before_keys = set(before) - {table}
    after_keys = set(after) - {table}
    if before_keys != after_keys:
        return False
    return all(_same_value(_plain(before[key]), _plain(after[key])) for key in before_keys)


def _released_codex_mcp_write(
    before: bytes | None, after: bytes, entries: Mapping[str, Any],
    changed: Sequence[tuple[str, str]], removed: Sequence[str] = (),
    *, single_write: bool,
) -> bool:
    """Rebuild the historical TOML edit; parsed equality cannot prove trivia."""
    try:
        import tomlkit
        from tomlkit.container import OutOfOrderTableProxy
        from tomlkit.exceptions import TOMLKitError
        from tomlkit.items import Table
    except ImportError:
        return False
    try:
        document = tomlkit.parse((before or b"").decode("utf-8"))
        servers = document.get("mcp_servers")
        if servers is None:
            servers = tomlkit.table(is_super_table=True)
            document["mcp_servers"] = servers
        elif not isinstance(servers, (Table, OutOfOrderTableProxy)):
            return False
        runtime: tuple[str, str, str, str] | None = None
        for key in removed:
            if Path(servers[key]["args"][-1]).name != "cli.js":
                return False
            del servers[key]
        for key, _ in changed:
            record = entries[key]
            args = record["args"]
            identity = record["command"], args[2], args[-3], args[-1]
            if single_write and runtime is not None and runtime != identity:
                return False
            runtime = identity
            entry = tomlkit.table()
            entry["command"] = record["command"]
            entry["args"] = record["args"]
            if "cwd" in record:
                if key in servers:
                    return False  # The former fixed-root writer only appended.
                entry["cwd"] = record["cwd"]
            env = tomlkit.table()
            for name, value in _ENV.items():
                env[name] = value
            entry["env"] = env
            servers[key] = entry
        return tomlkit.dumps(document).encode("utf-8") == after
    except (TOMLKitError, ValueError, KeyError, RecursionError):
        return False


def _attribute_mcp(
    before: bytes | None, after: bytes, *, omp: bool, toml: bool, fixed_additions_only: bool = False,
    single_write: bool = True,
) -> tuple[list[tuple[str, str]], bool] | None:
    after_document = _toml_document(after) if toml else _json_document(after, omp=omp)
    if omp:
        # Fixed-root, global deployment and upgrade claim writers shared this
        # serialization. The live OMP reader is more tolerant than any writer.
        if before is not None and (not before.strip() or before.startswith(BOM_UTF8)):
            return None
        try:
            if after != canonical_json_bytes(after_document):
                return None
        except ContractError:
            return None
    table = _table_key(after_document, omp=omp)
    if toml and table != "mcp_servers":
        return None
    disabled: Sequence[str] = ()
    if fixed_additions_only:
        if omp and (blocked := after_document.get("disabledServers")) is not None:
            if not isinstance(blocked, list) or any(not isinstance(key, str) for key in blocked):
                return None
            disabled = blocked
    after_servers = _servers(after_document, omp=omp)
    if before is None:
        if set(after_document) - {table}:
            return None
        managed = []
        for key, entry in after_servers.items():
            if not isinstance(entry, Mapping) or fixed_additions_only and (key == _GLOBAL_KEY or key in disabled):
                return None
            launcher = _mcp_launcher(key, _plain(entry), omp=omp)
            if launcher is None:
                return None
            managed.append((key, launcher))
        if toml and _GLOBAL_KEY in after_servers and len(managed) != 1:
            return None
        if toml and managed and not _released_codex_mcp_write(None, after, after_servers, managed, single_write=single_write):
            return None
        return (managed, True) if managed else None
    before_document = _toml_document(before) if toml else _json_document(before, omp=omp)
    if not _foreign_same(before_document, after_document, table):
        return None
    before_servers = _servers(before_document, omp=omp) if table in before_document or omp else {}
    attributable = []
    for key, entry in after_servers.items():
        plain = _plain(entry)
        launcher = _mcp_launcher(key, plain, omp=omp) if isinstance(plain, Mapping) else None
        previous = before_servers.get(key)
        if launcher is None:
            if key not in before_servers or not _same_value(_plain(previous), plain):
                return None
            continue
        if _same_value(_plain(previous), plain):
            continue
        if fixed_additions_only and (key == _GLOBAL_KEY or key in before_servers or key in disabled):
            return None
        attributable.append((key, launcher))
    removed = []
    for key, entry in before_servers.items():
        if key not in after_servers:
            if fixed_additions_only or _mcp_launcher(key, _plain(entry) if isinstance(entry, Mapping) else {}, omp=omp) is None:
                return None
            removed.append(key)
    if toml and attributable:
        replaces_global = len(attributable) == 1 and attributable[0][0] == _GLOBAL_KEY
        if (
            (_GLOBAL_KEY in after_servers and any(key.startswith(f"{_GLOBAL_KEY}-") for key in after_servers))
            or (removed and (not replaces_global or _GLOBAL_KEY in removed))
        ):
            return None
        if not _released_codex_mcp_write(before, after, after_servers, attributable, removed, single_write=single_write):
            return None
    if table not in before_document and table in after_document and not attributable:
        return None
    return attributable, False


def _managed_hook_group(group: Mapping[str, Any]) -> bool:
    return not (group.keys() - {"matcher", "hooks"})


def _group_hooks(group: Any) -> list[dict[str, Any]] | None:
    if (
        not isinstance(group, dict)
        or (group.get("matcher") is not None and not isinstance(group["matcher"], str))
    ):
        return None
    if not _managed_hook_group(group) and "hooks" not in group:
        return None
    hooks = group.get("hooks", [])
    if not isinstance(hooks, list):
        return None
    for hook in hooks:
        if not isinstance(hook, dict):
            return None
        if hook.get("type") == "mcp_tool":
            continue
        variants = (hook.get("command"), hook.get("commandWindows"))
        if not any(isinstance(value, str) for value in variants) or any(
            value is not None and not isinstance(value, str) for value in variants
        ):
            return None
    return hooks


def _hook_groups(document: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    hooks = document.get("hooks")
    if hooks is None:
        return {}
    if not isinstance(hooks, dict):
        _fail("invalid-config", "a selected Codex hooks table is malformed")
    normalized = {}
    for event, groups in hooks.items():
        if groups is None and event in _RELEASED_HOOK_SPECS:
            groups = []
        if not isinstance(groups, list):
            _fail("invalid-config", "a selected Codex hook event is malformed")
        if any(_group_hooks(group) is None for group in groups):
            _fail("invalid-config", "a selected Codex hook group is malformed")
        normalized[event] = groups
    return normalized


def _effective_hook_command(hook: Mapping[str, Any]) -> str | None:
    if hook.get("type") == "mcp_tool":
        return None
    windows = hook.get("commandWindows")
    return windows if os.name == "nt" and windows is not None else hook.get("command")


def _owned_hook_command(hook: Mapping[str, Any]) -> str | None:
    # The released writers never emitted Windows overrides or foreign handler metadata.
    if hook.get("type", "command") != "command" or hook.keys() - {"command", "timeout", "type"}:
        return None
    return hook.get("command")


def _hook_commands(document: Mapping[str, Any]) -> dict[str, list[str]]:
    return {
        event: [command for group in groups for hook in group.get("hooks", [])
                if (command := _effective_hook_command(hook)) is not None]
        for event, groups in _hook_groups(document).items()
    }


def _strict_groups(groups: Any) -> list[str] | None:
    if not isinstance(groups, list):
        return None
    commands = []
    for group in groups:
        hooks = _group_hooks(group)
        if hooks is None:
            return None
        if not _managed_hook_group(group):
            continue
        commands.extend(command for hook in hooks if (command := _owned_hook_command(hook)) is not None)
    return commands


def _retained_hook_groups(groups: list, commands: set[str], *, keep_slots: bool = False) -> list[dict[str, Any]]:
    retained = []
    for group in groups:
        if not _managed_hook_group(group):
            retained.append(group)
            continue
        original = group.get("hooks", [])
        hooks = [hook for hook in original if (command := _owned_hook_command(hook)) is None or command in commands]
        if not original:
            retained.append(group)
        elif hooks or keep_slots:
            retained.append({**group, "hooks": hooks})
    return retained


def _released_hook_handler(paths: _HookPaths, flag: str, timeout: int) -> dict[str, Any] | None:
    python, launcher, root, node, cli = paths
    argv = [python, *_FLAGS, launcher, "hook", "--root", root, "--node", node, "--entry", cli, "--event", flag]
    if any("\x00" in path for path in paths) or (os.name == "nt" and any(
        ch in '&|<>^%!()"' or (ord(ch) < 32 and ch != "\t") for path in paths for ch in path
    )):
        return None
    command = list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
    return {"type": "command", "command": command, "timeout": timeout}


def _released_hook_group(event: str, group: Mapping[str, Any]) -> _HookPaths | None:
    hooks = group.get("hooks", [])
    if len(hooks) != 1:
        return None
    command = _owned_hook_command(hooks[0])
    binding = _hook_binding(command, check_shell=False) if command is not None else None
    flag, matcher, timeout = _RELEASED_HOOK_SPECS[event]
    if binding is None or not binding[0] or binding[-1] != flag:
        return None
    paths = binding[1:-1]
    desired = {"hooks": [_released_hook_handler(paths, flag, timeout)]}
    if matcher is not None:
        desired["matcher"] = matcher
    return paths if _same_value(group, desired) else None


def _replay_released_hook_write(
    document: dict[str, Any], bindings: dict[tuple[str, str], _HookPaths],
) -> bytes | None:
    """Replay complete bindings against the parsed original without running historical code."""
    hooks = document.get("hooks")
    if hooks is None:
        hooks = document["hooks"] = {}
    for event, (flag, matcher, timeout) in _RELEASED_HOOK_SPECS.items():
        groups = hooks.get(event)
        if groups is None:
            groups = hooks[event] = []
        matches = {}
        for group in groups:
            handlers = group.get("hooks", [])
            for handler in handlers:
                command = handler.get("command")
                old = _hook_flag_binding(_hook_argv(command), reordered=True) if isinstance(command, str) else None
                if old is None or old[-1] != flag:
                    continue
                key = old[2], old[3]
                paths = bindings.get(key)
                if paths is None:
                    continue
                if (
                    key in matches or not _managed_hook_group(group) or len(handlers) != 1
                    or old != (True, *paths, flag) or handler.get("type") != "command"
                ):
                    return None
                matches[key] = group
        for key, paths in bindings.items():
            handler = _released_hook_handler(paths, flag, timeout)
            if handler is None:
                return None
            group = matches.get(key)
            if group is None:
                group = {} if matcher is None else {"matcher": matcher}
                group["hooks"] = [handler]
                groups.append(group)
            else:
                group["hooks"][0] = handler
                if matcher is None:
                    group.pop("matcher", None)
                else:
                    group["matcher"] = matcher
    try:
        return (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    except (ValueError, RecursionError):
        return None


def _attribute_hooks(
    before: bytes | None, after: bytes, *, single_write: bool = True,
) -> tuple[list[tuple[str, str]], bool] | None:
    after_hooks = _json_document(after).get("hooks")
    before_document = _json_document(before) if before is not None else {}
    before_hooks = before_document.get("hooks")
    if before_hooks is None:
        before_hooks = {}
    if not isinstance(before_hooks, dict) or not isinstance(after_hooks, dict):
        return None
    attributable = []
    runtime: tuple[str, str, str, str] | None = None
    order = TopologicalSorter()
    for event in _RELEASED_HOOK_SPECS:
        previous = before_hooks.get(event)
        if previous is None:
            previous = []
        current = after_hooks.get(event)
        if (
            not isinstance(previous, list) or not isinstance(current, list) or len(current) < len(previous)
            or any(_group_hooks(group) is None for group in (*previous, *current))
        ):
            return None
        appended = None
        for index, group in enumerate(current):
            unchanged = index < len(previous) and _same_value(previous[index], group)
            handlers = group.get("hooks", [])
            if unchanged and (len(handlers) != 1 or tuple(handlers[0]) == tuple(previous[index]["hooks"][0])):
                continue
            paths = _released_hook_group(event, group)
            if paths is None:
                return None
            python, launcher, _, node, cli = paths
            active = python, launcher, node, cli
            if single_write and runtime is not None and active != runtime:
                return None
            runtime = active
            order.add(paths)
            if index >= len(previous):
                # Existing hits keep their positions; only appends reveal a batch's binding order.
                if appended is not None:
                    order.add(paths, appended)
                appended = paths
            if not unchanged:
                attributable.append((_hook_entry(event, handlers[0]["command"]), launcher))
    if not attributable:
        return None
    try:
        ordered = tuple(order.static_order())
    except CycleError:
        return None
    bindings = {(paths[1], paths[2]): paths for paths in ordered}
    # Replay also requires every unchanged companion group to match the producer exactly.
    if len(bindings) != len(ordered) or _replay_released_hook_write(before_document, bindings) != after:
        return None
    return attributable, before is None


def _fence_span(text: str) -> tuple[int, int] | None:
    # The released renderer counts exact marker substrings, not Markdown lines.
    if text.count(_FENCE_START) != 1 or text.count(_FENCE_END) != 1:
        return None
    start, end = text.index(_FENCE_START), text.index(_FENCE_END)
    return (start, end + len(_FENCE_END)) if start < end else None


def _producer_prefix(text: str) -> str:
    prefix = text
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n"
    return prefix


def _pinned_fence_span(text: str, *, archived_template: bool = False) -> tuple[int, int] | None:
    span = _fence_span(text)
    if span is None:
        return None
    start, end = span
    inner = text[start + len(_FENCE_START):end - len(_FENCE_END)]
    if not inner.startswith("\n") or not inner.endswith("\n"):
        return None
    body = _sha(inner[1:-1].encode())
    if not archived_template:
        return span if body in _V20_FENCE_BODY_SHAS or body in _RC2_FENCE_BODY_SHAS else None
    prefix = _sha(text[:start].encode())
    if (
        (prefix == _V20_FENCE_PREFIX_SHA and body in _V20_FENCE_BODY_SHAS)
        or (prefix == _RC2_FENCE_PREFIX_SHA and body in _RC2_FENCE_BODY_SHAS)
    ):
        return span
    return None


def has_legacy_fence(raw: bytes) -> bool:
    """Preserve standalone markers or the released multiline boundary shape."""
    if _FENCE_BYTES.search(raw):
        return True
    # Quoted markers inside the block cannot defeat preservation; ownership
    # still requires a unique pair.
    start = _INLINE_FENCE_START.search(raw)
    return start is not None and _INLINE_FENCE_END.search(raw, start.end() - 1) is not None


def _archived_fence_prefix(raw: bytes, before: bytes | None) -> bytes | None:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    span = _pinned_fence_span(text, archived_template=True)
    if span is None or text[span[1]:] != "\n":
        return None
    if before is not None and text[span[0]:span[1]].encode() in before:
        return None
    return text[:span[0]].encode()


def _retire_fence(
    before: bytes | None, after: bytes, *, require_change: bool = False,
) -> tuple[bytes, bool] | None:
    if require_change and before == after:
        return None
    try:
        text = after.decode("utf-8")
    except UnicodeDecodeError:
        return None
    span = _pinned_fence_span(text)
    if span is None:
        return None
    start, end = span
    if before is None:
        return (b"", True) if start == 0 and text[end:] == "\n" else None
    try:
        original = before.decode("utf-8")
    except UnicodeDecodeError:
        return None
    before_span = _fence_span(original)
    if before_span is not None:
        left, right = before_span
        if left == start and original[:left] == text[:start] and original[right:] == text[end:]:
            return (text[:start] + text[end:]).encode(), False
        return None
    if _FENCE_START in original or _FENCE_END in original:
        return None
    prefix = _producer_prefix(original)
    if start != len(prefix) or text[end:] != "\n" or not text.startswith(prefix):
        return None
    return before, False


def _pause_stripped_body(original: bytes) -> bytes | None:
    from sbtd_migration_plan import _PAUSE_ASSET

    pause = _read_bytes(_PAUSE_ASSET)
    return original[len(pause):].removeprefix(b"\n") if original.startswith(pause) else None


def _signed_fence_source(
    manifest: Mapping[str, Any], target: str, before: Mapping[str, Any], vault: Path,
) -> dict[str, Any] | None:
    from sbtd_migration_plan import _verify_successor_predecessor

    payload = manifest["payload"]
    successor = payload.get("successor")
    if successor is not None:
        try:
            for key in ("manifest_ref", "apply_receipt_ref"):
                ref = successor[key]
                path = _as_path(ref["path"], "predecessor evidence")
                _evidence_document(path, vault, ref["state"])
            origin, _receipt = _verify_successor_predecessor(manifest)
            payload = origin["payload"]
        except (ContractError, KeyError, TypeError):
            return None
    approval = payload.get("routing_approvals")
    if not isinstance(approval, dict) or set(approval) != {"path", "state"} or _state(approval["state"]) is None:
        return None
    rows = [
        operation for root, operation in _stage_rows(payload, "operations")
        if root == str(Path(target).parent) and isinstance(operation, dict) and operation.get("target") == target
        and operation.get("phase") == "apply" and operation.get("selector") == "approved-routing-replacement"
    ]
    if len(rows) != 1:
        return None
    row = rows[0]
    resource = resource_id("markdown", target)
    change = row.get("change")
    candidate = change.get("source_ref") if isinstance(change, dict) else None
    requirement = row.get("before_requirement")
    prior = _state(requirement.get("state")) if isinstance(requirement, dict) else None
    if (
        row.get("owner_kind") != "markdown" or row.get("resource_id") != resource
        or row.get("operation_id") != operation_id("apply", resource, "approved-routing-replacement")
        or not isinstance(candidate, dict) or set(candidate) != {"path", "state"}
        or candidate["state"] != before
        or prior is None or prior["type"] != "file" or requirement != {"kind": "state", "state": prior}
        or change != {"kind": "copy-file", "source_ref": candidate}
        or row.get("ownership") != {
            "kind": "approved-candidate", "reference": candidate, "approval_ref": approval, "role": "demo-project",
        }
    ):
        return None
    return {"approval": approval, "candidate": candidate, "prior": prior, "vault": str(vault)}


def _signed_fence_body(
    original: bytes, target: str, source: Mapping[str, Any], *, vault: Path | None = None,
) -> bytes | None:
    from sbtd_migration_plan import _verify_routing_approval_signature

    approval = source["approval"]
    root = _as_path(source["vault"], "approval vault")
    if vault is not None and root != vault:
        _fail("scope-conflict", "the routing approval is not in the selected vault")
    root = _files()["require_private_directory"](root)
    document = _evidence_document(_as_path(approval["path"], "routing approval"), root, approval["state"])
    if (
        not isinstance(document, dict) or set(document) != {"schema_version", "items", "signature"}
        or type(document["schema_version"]) is not int or document["schema_version"] != 1
        or not isinstance(document["items"], list)
    ):
        return None
    _verify_routing_approval_signature(document)
    rows = [row for row in document["items"] if isinstance(row, dict) and row.get("target_path") == target]
    candidate = source["candidate"]
    if (
        len(rows) != 1 or set(rows[0]) != {"role", "target_path", "before", "candidate_ref", "basis"}
        or rows[0]["role"] != "demo-project" or rows[0]["candidate_ref"] != candidate
        or rows[0]["before"] != source["prior"]
        or not isinstance(rows[0]["basis"], str) or not rows[0]["basis"].strip()
        or candidate["state"] != {"type": "file", "checksum": _sha(original)}
    ):
        return None
    # The retained original already proves the candidate bytes; never open the archival candidate pathname.
    return _pause_stripped_body(original)


def _item(
    *,
    role: str,
    path: str,
    entry: str,
    status: str,
    reason: str,
    write: bool,
    global_effect: bool,
    mode: str | None,
    windows_acl_digest: str | None,
    action: str | None,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    desired: dict[str, Any] | None,
    launcher: str | None,
    presence: str | None,
    evidence: Mapping[str, Any] | None,
    recognized: bool,
    body: str,
    points: bool,
    backup_ref: dict[str, Any] | None,
) -> dict[str, Any]:
    ownership = status
    if mode is None or (os.name == "nt" and windows_acl_digest is None):
        write = False
    if presence == "absent":
        status = "dangling"
    writable = write and ownership == "proven" and isinstance(mode, str)
    at_risk = not writable and (points or presence == "absent")
    return {
        "id": _digest([role, path, entry]),
        "role": role,
        "path": path,
        "entry": entry,
        "status": status,
        "classification": status,
        "verification": ownership,
        "write_authority": writable,
        "reason": reason,
        "global_effect": global_effect,
        "guidance": "Do not delete this entry by name." if not writable else None,
        "launcher": None if launcher is None else {"path": launcher, "present": presence == "present", "presence": presence},
        "historical_mode": "unknown",
        "mode": mode,
        **({"windows_acl_digest": windows_acl_digest} if os.name == "nt" else {}),
        "action": action if writable else None,
        "before": before,
        "recorded_after": after,
        "desired": desired if writable else None,
        "backup_ref": backup_ref if writable else None,
        **({"backup_copy": evidence["backup_copy"]}
           if writable and evidence and "backup_copy" in evidence else {}),
        **({key: evidence[key] for key in ("mcp_replacement", "fence_approval", "producer_originals") if key in evidence}
           if writable and evidence else {}),
        "evidence_kind": None if evidence is None else evidence["kind"],
        "evidence_paths": [] if evidence is None else list(evidence["paths"]),
        "body_policy": body,
        "recognized": recognized,
        "at_risk": at_risk,
    }


def _equivalent_proof(matched: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    if len({proof["launcher"] for proof in matched if proof.get("launcher")}) > 1:
        return None
    if len({tuple(proof["mcp_replacement"]) for proof in matched if proof.get("mcp_replacement")}) > 1:
        return None
    if any(proof.get("backup_copy") for proof in matched) and len({
        proof["backup_copy"]["source_id"] if "backup_copy" in proof else _digest(proof["backup_ref"]["path"])
        for proof in matched
    }) > 1:
        return None
    # Use the stricter binding when equivalent evidence omits a launcher or record digest.
    return min(matched, key=lambda proof: (
        not proof.get("mcp_replacement"), not proof.get("launcher"), proof["kind"], proof["paths"],
    ))


def _proof_for(proofs: Sequence[Mapping[str, Any]], target: str) -> Mapping[str, Any] | None:
    transitions: dict[tuple, list[Mapping[str, Any]]] = {}
    for proof in proofs:
        if proof["target"] == target:
            key = (proof["role"], proof["operation"], proof["before"]["checksum"], proof["after"]["checksum"])
            transitions.setdefault(key, []).append(proof)
    if not transitions:
        return None
    steps = []
    for group in transitions.values():
        step = _equivalent_proof(group)
        if step is None:
            return {"conflict": True}
        steps.append(step)
    if len(steps) == 1:
        return steps[0]
    # Hook and fixed-root MCP runs can extend a file. Consume every edge of one unique,
    # acyclic chain; a fork, merge, disconnected edge or cycle proves nothing.
    before = {step["before"]["checksum"]: step for step in steps}
    after = {step["after"]["checksum"] for step in steps}
    starts = before.keys() - after
    role = steps[0]["role"]
    if (
        role not in _ROLES or any(step["role"] != role for step in steps)
        or (role != "codex-hooks" and any(
            step["kind"] not in {"operation-results", "manifest-deployment"} for step in steps
        ))
        or len(before) != len(steps) or len(after) != len(steps) or len(starts) != 1
    ):
        return {"conflict": True}
    chain = []
    current = starts.pop()
    while current in before:
        step = before.pop(current)
        chain.append(step)
        current = step["after"]["checksum"]
    if before:
        return {"conflict": True}
    return {
        **chain[0],
        "after": chain[-1]["after"],
        "paths": tuple(dict.fromkeys(path for step in chain for path in step["paths"])),
        "chain": chain,
    }


def _matches_proof_chain(
    role: str, originals: Sequence[Mapping[str, Any]], original: bytes | None, live: bytes, path: Path,
    *, vault: Path | None = None,
) -> bool:

    def matches(before: bytes | None, after: bytes) -> bool:
        if role == "codex-hooks":
            return _attribute_hooks(before, after) is not None
        attributed = _attribute_mcp(
            before, after, omp=role == "omp-mcp", toml=role == "codex-mcp", fixed_additions_only=True,
        )
        return bool(attributed and attributed[0])

    for step in originals:
        intermediate = _read_proof_backup(step, path, vault)
        if not matches(original, intermediate):
            return False
        original = intermediate
    return matches(original, live)


def _absolute_launch_path(path: str) -> bool:
    # Older Windows Python treats drive-less rooted paths as absolute in isabs().
    return Path(path).is_absolute() if os.name == "nt" else os.path.isabs(path)


def _launcher_paths(launcher: str) -> set[str]:
    """Alternate spellings for dependency reporting only; never a file authority."""
    if not _absolute_launch_path(launcher) or "\x00" in launcher:
        return set()
    try:
        return {os.path.realpath(launcher)}
    except (OSError, ValueError, RuntimeError):
        return {os.path.normpath(launcher)}


def _retiring_paths(launchers: Sequence[str]) -> set[str]:
    return {path for launcher in launchers for path in _launcher_paths(launcher)}


def _matching_launcher_path(paths: set[str], retiring: set[str]) -> bool:
    if paths & retiring:
        return True
    for path in paths:
        for target in retiring:
            if path.casefold() != target.casefold():
                continue
            try:
                left, right = os.stat(path), os.stat(target)
                if left.st_nlink == right.st_nlink == 1 and left.st_ino and os.path.samestat(left, right):
                    return True
            except (OSError, ValueError):
                continue
    return False


def _in_replacement(launcher: str, paths: set[str], roots: Sequence[Path]) -> bool:
    if not roots or not paths:
        return False
    # Check the public spelling too: resolving a withdrawn entry cannot recover its old identity.
    lexical = os.path.normpath(launcher)
    from sbtd_upgrade_paths import path_contains

    return any(path_contains(Path(path), root) for path in paths | {launcher, lexical} for root in roots)


def _launcher_token(
    values: Sequence[Any], retiring: set[str], *,
    cwds: Sequence[str] = (), replacement_roots: Sequence[Path] = (),
    observe_named: bool = False,
) -> str | None:
    missing = None
    observed = None
    for value in values:
        if not isinstance(value, str) or not value or "\x00" in value:
            continue
        candidates = (value,) if _absolute_launch_path(value) else (os.path.join(cwd, value) for cwd in cwds)
        for path in candidates:
            paths = _launcher_paths(path)
            if not paths:
                continue
            if _matching_launcher_path(paths, retiring) or (
                (not isinstance(value, _WrapperArgument) or Path(path).name.casefold() == _LAUNCHER_NAME.casefold())
                and _in_replacement(path, paths, replacement_roots)
            ):
                return path
            if any(Path(Path(p).name) == Path(_LAUNCHER_NAME) for p in paths) or (
                observe_named and Path(Path(path).name) == Path(_LAUNCHER_NAME)
            ):
                if missing is None and _presence(path) == "absent":
                    missing = path
                if observe_named and observed is None:
                    observed = path
    return missing or observed


def _points_at_retiring(
    launcher: str, retiring: set[str], *, replacement_roots: Sequence[Path] = (),
) -> bool:
    if not retiring and not replacement_roots:
        return False
    paths = _launcher_paths(launcher)
    return _matching_launcher_path(paths, retiring) or _in_replacement(launcher, paths, replacement_roots)


def _omp_path(value: Any, environ: Mapping[str, str]) -> str | None:
    if not isinstance(value, str):
        return None

    def substitute(match: re.Match[str]) -> str:
        name, fallback = match.groups()
        if name not in _HOME_PATH_VARS or (name not in environ and fallback is None):
            raise ValueError
        return environ.get(name, fallback) if fallback is not None else environ[name]

    try:
        return _OMP_VAR.sub(substitute, value)
    except ValueError:
        return None


def _mcp_home_paths(server_env: Any, inherited: Mapping[str, str]) -> Mapping[str, str]:
    """Use only explicitly configured public home paths as launch context."""
    if not isinstance(server_env, Mapping):
        return inherited
    homes = dict(inherited)
    overridden: set[str] = set()
    for key, value in server_env.items():
        name = key.upper() if os.name == "nt" else key
        if name not in _HOME_PATH_VARS:
            continue
        homes.pop(name, None)
        if (
            name not in overridden and isinstance(value, str) and Path(value).is_absolute()
            and not any(ch in value for ch in "\x00\r\n$`%!")
        ):
            homes[name] = value
        overridden.add(name)
    return homes


def _mcp_remote(entry: Mapping[str, Any], *, omp_json: bool) -> bool:
    # The released Codex TOML provider ignores type and derives transport from url.
    return entry.get("type") in ("http", "sse") if omp_json else bool(entry.get("url"))



def _omp_launch_args(args: Sequence[Any]) -> Iterator[str]:
    # Port values are data, not launcher operands. Unknown options may select paths.
    options = True
    port_value = False
    for arg in args:
        if not isinstance(arg, str):
            continue
        if options:
            if port_value and not arg.startswith("-"):
                port_value = False
                continue
            port_value = False
            if arg == "--":
                options = False
                continue
            if arg.startswith("-"):
                option, equals, value = arg.partition("=")
                if option in ("--port", "--inspect-port"):
                    port_value = not equals
                    continue
                if equals and not _OMP_VAR.search(option):
                    arg = value
                elif not _OMP_VAR.search(arg) and Path(arg).name == arg:
                    continue
        yield arg


def _omp_registration_launch(
    entry: Mapping[str, Any], environ: Mapping[str, str], config_dir: Path, *,
    inherited_codex: bool, ignore_cwd: bool, wrapper_args: bool,
) -> tuple[Iterator[_LaunchOperand], Any]:
    """Shared provider semantics for withdrawal and the isolated host probe."""
    args = entry.get("args")
    argv = [entry.get("command"), *(args if isinstance(args, list) else ())]
    # Claude passes the actual session cwd rather than consuming entry.cwd.
    cwd = None if ignore_cwd else entry.get("cwd")
    shell_environ = _mcp_home_paths(entry.get("env"), environ)
    if inherited_codex:
        # The released provider bases relative cwd and commands at config.toml;
        # relative args without an explicit cwd still depend on the session.
        if isinstance(cwd, str) and cwd:
            cwd = os.path.normpath(config_dir / cwd)
        command = argv[0]
        if isinstance(command, str) and command and not _abs(command):
            argv[0] = os.path.normpath(Path(cwd or config_dir) / command)
        operands = _launch_operands(argv, wrapper_args=wrapper_args, shell_environ=shell_environ, server_env=entry.get("env"))
    else:
        operands = _omp_launch_operands(argv, environ, wrapper_args=wrapper_args,
                                        shell_environ=shell_environ, server_env=entry.get("env"))
        if isinstance(cwd, str):
            expanded = _omp_path(cwd, environ)
            cwd = _UNPROVEN_ENTRY if expanded is None else expanded
    return operands, cwd


def _omp_dependency(
    entry: Mapping[str, Any], retiring: set[str], observation: _OmpObservation, *,
    inherited_codex: bool, replacement_roots: Sequence[Path], session_cwds: Sequence[Path], ignore_cwd: bool,
    entry_name: str | None = None,
) -> tuple[str | None, bool]:
    if _mcp_remote(entry, omp_json=not inherited_codex):
        return None, False
    operands, cwd = _omp_registration_launch(
        entry, observation.environ, observation.config_dir,
        inherited_codex=inherited_codex, ignore_cwd=ignore_cwd, wrapper_args=True,
    )
    return _codex_dependency(
        operands, retiring, {}, cwds=tuple(map(str, session_cwds)), cwd=cwd,
        replacement_roots=replacement_roots,
        entry_name=entry_name,
        # Standalone cleanup observes stored launchers without write authority.
        observe_named=not (retiring or replacement_roots),
    )


def _codex_path(value: str, environ: Mapping[str, str]) -> str | None:
    """Resolve only explicit home prefixes; never look up another user."""
    spelling = value.replace("\\", "/") if os.name == "nt" else value
    prefix, _, tail = spelling.partition("/")
    if not prefix.startswith(("~", "$", "%")):
        return value
    if prefix == "~":
        name = "USERPROFILE" if os.name == "nt" else "HOME"
    elif prefix.startswith("${") and prefix.endswith("}"):
        name = prefix[2:-1]
    elif os.name == "nt" and prefix.startswith("%") and prefix.endswith("%"):
        name = prefix[1:-1].upper()
    elif os.name == "nt" and prefix.casefold().startswith("$env:"):
        name = prefix[5:].upper()
    elif prefix.startswith("$"):
        name = prefix[1:]
    else:
        return None
    if name not in environ or "$" in tail or (os.name == "nt" and "%" in tail):
        return None
    return environ[name] + value[len(prefix):]


def _executable_name(command: str) -> str:
    return re.sub(r"\.(?:exe|cmd|bat|ps1)$", "", re.split(r"[/\\]", command)[-1].casefold())


_DATACLASS_SLOTS = {"slots": True} if sys.version_info >= (3, 10) else {}


@dataclass(frozen=True, **_DATACLASS_SLOTS)
class _CwdRelativeOperand:
    """An execution path, not merely a candidate wrapper argument."""

    path: str | None
    package_cwd: bool = False


class _WrapperArgument(str):
    """An untyped wrapper argument, not a known executable or script operand."""


class _EnvironmentPreload(str):
    """Compare this path privately; never publish paths taken from a server's environment."""


class _RegistryOperand(str):
    """An npm registry spec, not a filesystem path."""


class _InvocationRelativeOperand(_CwdRelativeOperand):
    """An npm source or child execution path that needs a proven invocation cwd."""


class _UnprovenEntry:
    """A registered executable input is unknown, not an opaque data argument."""


_UNPROVEN_ENTRY = _UnprovenEntry()
if TYPE_CHECKING:
    _LaunchOperand = str | _CwdRelativeOperand | _UnprovenEntry | None


def _operand_path(operand: _LaunchOperand, *, for_probe: bool = False) -> str | None:
    if isinstance(operand, _UnprovenEntry):
        return None
    if isinstance(operand, _CwdRelativeOperand):
        # A host-wide probe cannot assume a registration's working directory.
        return None if for_probe and operand.package_cwd else operand.path
    return operand



def _shell_operands(
    command: str, *, cmd: bool, powershell: bool = False, wrapper_args: bool = False, depth: int = 0,
    uncertain_cwd: bool = False,
    shell_environ: Mapping[str, str] | None = None,
    server_env: Any = None,
) -> Iterator[_LaunchOperand]:
    """Recognize simple shell invocations; opaque syntax is not negative evidence."""
    words = _CMD_SHELL_WORD if cmd else _POWERSHELL_WORD if powershell else _POSIX_SHELL_WORD
    separators = "();|&\n\r" if not cmd else "()|&\n\r"
    expansion = "%!" if cmd else "$`"
    argv: list[str] = []
    command_env = server_env
    list_env = server_env
    redirect = False
    offset = 0
    posix_shell = not cmd and not powershell
    # && and || condition only the next pipeline. ;, &, and a real newline end
    # that list. A newline after &&, ||, or | is a linebreak, not a separator.
    # if, subshell, group, and pipe uncertainty survives those separators.
    chain_conditional = False
    compound_depth = 0
    segment_uncertain = False
    pending_continuation = False

    def operands() -> Iterator[_LaunchOperand]:
        nonlocal uncertain_cwd, shell_environ, server_env
        if not argv:
            return
        # A leading cmd @ suppresses echo only; it does not change the command.
        command = argv[0].lstrip("@").casefold() if cmd else argv[0].casefold() if powershell else argv[0]
        nested = argv[1] if len(argv) >= 2 and command in {"builtin", "command"} else ""
        if nested == "--" and len(argv) >= 3:
            nested = argv[2]
        if (
            command in _SHELL_CWD_COMMANDS or nested in _SHELL_CWD_COMMANDS
            or (cmd and re.fullmatch(r"[a-z]:", command))
        ):
            uncertain_cwd = True
            return
        if not cmd and not powershell:
            # Builtins modify the persistent shell environment, not just the
            # prefix environment of this command. Never expose their arguments.
            start = (2 if argv[1:2] == ["--"] else 1) if nested else 0
            builtin = nested or command
            if builtin in {"export", "unset", "declare", "typeset", "readonly"}:
                flags = {arg for arg in argv[start + 1:] if arg.startswith("-")}
                if "-p" in flags or (builtin == "unset" and "-f" in flags):
                    return
                for arg in argv[start + 1:]:
                    key, equals, value = arg.partition("=")
                    if key in _HOME_PATH_VARS or "$" in key:
                        shell_environ = {} if shell_environ is not None else None
                    if key.rstrip("+") != "NODE_OPTIONS" and not any(ch in key for ch in "$`"):
                        continue
                    if chain_conditional or compound_depth or segment_uncertain or key != "NODE_OPTIONS":
                        server_env = {"NODE_OPTIONS": _UNPROVEN_ENTRY}
                    elif builtin == "unset":
                        server_env = None
                    elif equals:
                        server_env = {"NODE_OPTIONS": value}
                    else:
                        # An unassigned export can expose an earlier shell-local value.
                        server_env = {"NODE_OPTIONS": _UNPROVEN_ENTRY}
                return
        for operand in _launch_operands(
            argv, wrapper_args=wrapper_args, depth=depth, uncertain_cwd=uncertain_cwd,
            shell_environ=shell_environ, server_env=command_env,
        ):
            # Never treat a remaining expansion as part of a literal path.
            path = _operand_path(operand)
            if path is not None and not isinstance(path, _EnvironmentPreload) and any(mark in path for mark in expansion):
                yield None if isinstance(operand, _WrapperArgument) else _UNPROVEN_ENTRY
            else:
                yield operand
        if command in _SHELL_DYNAMIC_CONTEXT or (cmd and command == "call"):
            uncertain_cwd = True
            shell_environ = {} if shell_environ is not None else None
            server_env = {"NODE_OPTIONS": _UNPROVEN_ENTRY}

    if len(command) > 65536:
        yield None
        return
    bounded_words = 0
    while offset < len(command):
        char = command[offset]
        if bounded_words >= 1024:
            yield None
            return
        if char in " \t":
            offset += 1
            continue
        if not cmd and char == "#":
            end = command.find("\n", offset)
            offset = len(command) if end < 0 else end
            continue
        if char in separators:
            if posix_shell and char in "\r\n" and pending_continuation:
                offset += 1
                continue
            chain = command.startswith(("&&", "||"), offset)
            pipe = posix_shell and not chain and char == "|"
            background = posix_shell and not chain and char == "&"
            if pipe or background:
                segment_uncertain = True
            yield from operands()
            if posix_shell:
                if chain:
                    chain_conditional = True
                    segment_uncertain = False
                    pending_continuation = True
                elif pipe:
                    segment_uncertain = True
                    pending_continuation = True
                elif char in ";\n\r&":
                    chain_conditional = False
                    segment_uncertain = False
                    pending_continuation = False
                if char == "(":
                    compound_depth += 1
                    pending_continuation = False
                elif char == ")":
                    compound_depth = max(0, compound_depth - 1)
            if not argv and command_env is not server_env:
                # A standalone assignment may persist across shell branches.
                server_env = {"NODE_OPTIONS": _UNPROVEN_ENTRY}
            if posix_shell and not compound_depth and not chain and char in ";\r\n&":
                if background:
                    # The whole asynchronous list ran in a child environment.
                    server_env = list_env
                else:
                    list_env = server_env
            command_env = server_env
            argv.clear()
            redirect = False
            if char in "(){}":
                uncertain_cwd = True
                shell_environ = {} if shell_environ is not None else None
            offset += 2 if chain else 1
            continue
        if char in "<>":
            op = _REDIRECTION.match(command, offset)
            if command.startswith(("<<", "<(", ">("), offset):
                yield None
                return
            redirect = True
            assert op is not None
            offset = op.end()
            continue
        match = words.match(command, offset)
        if match is None:
            yield _UNPROVEN_ENTRY if "NODE_OPTIONS" in command else None
            return
        raw = match[0]
        offset = match.end()
        pending_continuation = False
        bounded_words += 1
        if redirect:
            redirect = False
        elif raw.isascii() and raw.isdigit() and command[offset:offset + 1] in ("<", ">"):
            continue  # An adjacent descriptor is not an argument.
        else:
            if not argv:
                literal = raw.lstrip("@").casefold() if cmd else raw.casefold() if powershell else raw
                if cmd and literal in _CMD_OPAQUE:
                    yield None
                    return
                if not cmd and literal in _SHELL_COMPOUND:
                    uncertain_cwd = True
                    shell_environ = {} if shell_environ is not None else None
                    if literal in {"{", "if", "while", "until"}:
                        compound_depth += 1
                    elif literal in {"}", "fi", "done"}:
                        compound_depth = max(0, compound_depth - 1)
                    continue
                if not cmd and literal in _SHELL_OPAQUE:
                    yield None
                    return
                if not cmd and not powershell and _SHELL_ASSIGNMENT.match(raw):
                    if raw.partition("=")[0] in _HOME_PATH_VARS:
                        shell_environ = {} if shell_environ is not None else None
                    elif raw.startswith("NODE_OPTIONS="):
                        command_env = {"NODE_OPTIONS": shlex.split(raw)[0].partition("=")[2]}
                    continue
            if cmd:
                word = _CMD_LITERAL.sub(lambda part: part[0][1:-1] if part[0][0] == '"' else part[0][1:], raw)
                argv.append(word if argv else word.lstrip("@"))
            elif powershell:
                argv.append(_POWERSHELL_LITERAL.sub(
                    lambda part: part[0][1:-1].replace("''", "'") if part[0][0] == "'" else part[0][1:-1], raw,
                ))
            else:
                argv.extend(shlex.split(raw))
    yield from operands()


def _shell_invocation_operands(
    name: str, args: list[str], *, wrapper_args: bool, depth: int, uncertain_cwd: bool,
    shell_environ: Mapping[str, str] | None, resolve_script: Callable[[str], _LaunchOperand],
    server_env: Any = None,
) -> Iterator[_LaunchOperand]:
    # Support only an unambiguous invocation prefix. In particular, a
    # non-flag word after an unknown flag might be that flag's value, not a script.
    # POSIX sh and bash keep parsing options after a lone -c. -- ends that
    # scan; the following word is the command string, not the option --.
    cmd = name == "cmd"
    powershell = name in {"powershell", "pwsh"}
    posix = not (cmd or powershell)
    login = stdin = opaque_options = saw_command = False
    i = 0

    def command_body(expression: str) -> Iterator[_LaunchOperand]:
        if opaque_options and not _LITERAL_SHELL_MESSAGE.fullmatch(expression.strip(" \t")):
            yield None
            return
        yield from _shell_operands(
            expression, cmd=cmd, powershell=powershell, wrapper_args=wrapper_args,
            depth=depth + 1, uncertain_cwd=uncertain_cwd or login,
            shell_environ={} if login or shell_environ is None else shell_environ,
            server_env=server_env,
        )

    while i < len(args):
        arg = args[i]
        flag = arg.casefold() if cmd or powershell else arg
        if (cmd and flag in {"/d", "/s", "/q", "/v:on", "/v:off"}) or (
            powershell and flag in {"-noprofile", "-nologo", "-noninteractive"}
        ) or (posix and not saw_command and name == "bash" and flag in {"--noprofile", "--norc"}):
            i += 1
            continue
        if (cmd and flag in {"/c", "/k"}) or (powershell and flag in {"-command", "-c"}):
            if i + 1 >= len(args) or depth >= 4:
                yield None
                return
            expression = args[i + 1]
            if i + 2 < len(args):
                expression += " " + list2cmdline(args[i + 2:])
            yield from command_body(expression)
            return
        if not posix:
            break
        if flag in {"-o", "+o"} or (name == "bash" and flag in {"-O", "+O"}):
            # Named shell options can change interpretation of the body.
            opaque_options = flag in {"-O", "+O"} or opaque_options
            if i + 1 >= len(args):
                yield None
                return
            i += 2
            continue
        if flag == "--":
            i += 1
            if saw_command:
                break
            if i < len(args) and not stdin and not opaque_options:
                yield resolve_script(args[i])
                return
            break
        if _POSIX_SHORT_FLAGS.fullmatch(flag) or _POSIX_PLUS_FLAGS.fullmatch(flag):
            login |= "l" in flag
            stdin |= "s" in flag
            saw_command = saw_command or "c" in flag
            i += 1
            continue
        if saw_command:
            if flag.startswith("-"):
                yield None
                return
            break
        if not stdin and not opaque_options and not flag.startswith(("-", "+")):
            yield resolve_script(arg)
            return
        break

    if saw_command:
        if i >= len(args) or depth >= 4:
            yield None
            return
        yield from command_body(args[i])
        return
    # Substring absence cannot clear a shell invocation with unparsed options
    # or input. In withdrawal scopes the caller treats it as unresolved.
    yield None


def _python_launch_operands(args: Iterator[Any], *, wrapper_args: bool) -> Iterator[str | None]:
    for arg in args:
        if not isinstance(arg, str) or arg in {"", "-"}:
            yield None
            return
        if arg == "--":
            script = next(args, None)
            yield script if isinstance(script, str) and script not in {"", "-"} else None
            return
        if arg in _PYTHON_INFORMATION or (os.name == "nt" and arg == "/?"):
            return
        if arg == "--check-hash-based-pycs":
            if next(args, None) not in ("default", "always", "never"):
                yield None
                return
            continue
        if wrapper_args and arg.startswith("--entry="):
            yield arg.partition("=")[2] or None
            return
        if not arg.startswith("-"):
            yield arg  # All remaining arguments are script data.
            return
        for index in range(1, len(arg)):
            flag = arg[index]
            if flag in _PYTHON_SWITCHES:
                continue
            if flag in "hV?":
                return
            if flag in "WX":
                # A value-taking option consumes the rest of the group or the
                # next token. Its value is never reinterpreted as an option.
                if not arg[index + 1:] and not isinstance(next(args, None), str):
                    yield None
                    return
                break
            # Neither inline source nor import-based execution has a proven
            # script path. In particular -m searches configurable sys.path.
            yield None
            return
    # An invocation without a script operand does not name a launcher path.


def _npm_call_option(arg: str) -> bool:
    if not arg.startswith("-"):
        return False
    option = arg.lstrip("-").partition("=")[0]
    return option in {"call", "cal"} or ("c" in option and all(flag in _NPM_SHORT_OPTIONS for flag in option))


def _npm_flag_name(arg: str) -> tuple[str, bool, str]:
    option, separator, value = arg.partition("=")
    name = option[2:] if option.startswith("--") else option[1:]
    return name, bool(separator), value


def _npm_selects_package(name: str, *, npm: bool) -> bool:
    # npx -p selects a package; npm -p is the boolean parseable option.
    return name == "package" or (not npm and name == "p")


def _npm_takes_value(name: str, *, npm: bool) -> bool:
    return name in _NPM_VALUE_LONG or name in _NPM_VALUE_SHORT or (not npm and name in _NPX_FORCED_VALUES)


def _npm_is_switch(name: str, *, npm: bool) -> bool:
    if name == "p" and not npm:
        return False
    if name in _NPM_SWITCH_LONG or name in _NPM_SWITCH_SHORT:
        return True
    return not npm and name in {"no-install", "q", "quiet", "v", "version", "h", "help"}


@dataclass(**_DATACLASS_SLOTS)
class _NpmInvocation:
    packages: list[str]
    command: list[str]
    shell: str | None = None
    node_options: str = ""
    workspace: bool = False
    call: bool = False


def _npx_option_end(argv: Sequence[str]) -> int:
    """Find where npx inserts --, before npm's separate typed option pass."""
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg == "--" or not arg.startswith("-"):
            break
        name, attached, _ = _npm_flag_name(arg)
        index += 1
        if not attached and index < len(argv) and not _npm_is_switch(name, npm=False):
            if name in _NPX_FORCED_VALUES or not argv[index].startswith("-"):
                index += 1
    return index


def _npm_invocation(argv: Sequence[Any], *, npm: bool) -> _NpmInvocation | None:
    """Separate npm options from the child's argv without invoking a package manager."""
    if any(not isinstance(arg, str) for arg in argv):
        return None
    parsed = _NpmInvocation([], [])
    subcommand = None if npm else "exec"
    ignore_scripts = False
    unknown_option = False
    index = 1
    option_end = len(argv) if npm else _npx_option_end(argv)
    while index < len(argv):
        arg = argv[index]
        index += 1
        if not npm and index - 1 == option_end and arg != "--":
            parsed.command.extend(argv[option_end:])
            break
        if arg == "--":
            if subcommand is None and index < len(argv):
                subcommand = argv[index]
                index += 1
            parsed.command.extend(argv[index:])
            break
        if not arg.startswith("-"):
            if subcommand is None:
                subcommand = arg
                if arg in _NPM_QUERY_COMMANDS:
                    return _NpmInvocation([], [])
            else:
                parsed.command.append(arg)
            continue

        name, attached, value = _npm_flag_name(arg)
        following = argv[index] if index < option_end else None
        call = _npm_call_option(arg)
        package = _npm_selects_package(name, npm=npm)
        if call or package or _npm_takes_value(name, npm=npm):
            if not attached:
                value = ""
                if isinstance(following, str) and following != "--" and (
                    not following.startswith("-") or (not npm and name in _NPX_FORCED_VALUES)
                    or name not in _NPM_PLAIN_STRINGS
                ):
                    value = following
                    index += 1
            if call:
                parsed.call = True
            elif package:
                if not value:
                    return None
                parsed.packages.append(value)
            elif name == "script-shell" or (not npm and name == "shell"):
                parsed.shell = value or None
            elif name == "node-options":
                parsed.node_options = value
            elif name in {"workspace", "w"}:
                parsed.workspace = True
            continue
        if _npm_is_switch(name, npm=npm) or name == "no-ignore-scripts":
            # Loglevel shorthands inject their own value. npx puts a delimiter
            # before a separate literal true/false, unlike npm's Boolean parser.
            boolean = name not in {"d", "q", "s", "quiet", "silent", "verbose"}
            nullable = name in {"yes", "y", "no", "n", "production", "workspaces"}
            if not attached and boolean and (following in ("true", "false") or (nullable and following == "null")):
                value = following
                index += 1
            if name == "workspaces" and value not in {"false", "null"}:
                parsed.workspace = True
            if name in {"ignore-scripts", "no-ignore-scripts"}:
                ignore_scripts = (name == "ignore-scripts" and value in {"", "true"}) or (
                    name == "no-ignore-scripts" and value == "false"
                )
            continue
        if not attached:
            return None  # Unknown arity must not shift the executable boundary.
        unknown_option = True
    if subcommand in _NPM_INSTALL_COMMANDS:
        if ignore_scripts and not unknown_option:
            # No lifecycle shell, but a named install source can still be local.
            return _NpmInvocation(parsed.command if subcommand in {"i", "add", "install"} else [], [])
        parsed.call = True
        return parsed
    if subcommand in _NPM_SCRIPT_COMMANDS and (subcommand not in _NPM_RUN_COMMANDS or parsed.command):
        # npm executes a package-defined script (and possibly pre/post scripts).
        # Do not read its manifest or treat the event name and its data as argv.
        parsed.call = True
        return parsed
    if subcommand in _NPM_EXEC_COMMANDS:
        return parsed
    if subcommand is None or subcommand in _NPM_QUERY_COMMANDS or subcommand in _NPM_RUN_COMMANDS:
        return _NpmInvocation([], [])
    return None  # An unclassified npm operation is not proof of a read-only query.


def _package_file(value: str) -> bool:
    return value.startswith((".", "~", "$", "%")) or "/" in value or "\\" in value or bool(Path(value).drive)


def _npm_package_source(spec: str) -> str | _UnprovenEntry | None:
    """Return registry identity, local source, no local source (remote), or unknown."""
    match = _NPM_NAME_SPEC.fullmatch(spec)
    name, source = match.groups() if match else (None, spec)
    if source is None:
        # npm treats a bare tarball filename as a file, not a package name.
        if not spec.startswith("@") and spec.lower().endswith(_NPM_TARBALL_SUFFIXES):
            return spec
        return _RegistryOperand(spec)
    lower = source.lower()
    if lower.startswith("npm:"):
        alias = _NPM_NAME_SPEC.fullmatch(source[4:])
        if alias and not re.search(r"[/\\:]", alias[2] or ""):
            return _RegistryOperand(alias[1])
        return _UNPROVEN_ENTRY
    if lower.startswith(("https://", "http://", "git+https://", "git+http://", "git+ssh://", "git://")):
        return None
    repository = lower.removeprefix("github:").partition("#")[0]
    if not repository.startswith((".", "~", "@")) and re.fullmatch(r"[\w-]+/[\w.-]+", repository, re.ASCII):
        return None  # hosted-git-info recognizes owner/repo before local directory fallback.
    if lower.startswith("file:"):
        return source
    if re.match(r"^[a-z][a-z+.-]+:", lower):
        return _UNPROVEN_ENTRY  # Unsupported source scheme is not a cwd-relative file.
    if source.startswith(".") or "/" in source or "\\" in source or lower.endswith(_NPM_TARBALL_SUFFIXES):
        return source
    if name and ":" not in source:
        return _RegistryOperand(name)
    return _UNPROVEN_ENTRY


def _rebase_operand(operand: _LaunchOperand, base: _LaunchOperand) -> _LaunchOperand:
    """Only rebase execution paths. PATH commands, registry specs and data keep their meaning."""
    if not isinstance(operand, _CwdRelativeOperand) or operand.path is None:
        return operand
    path = _operand_path(base)
    if not path:
        return _CwdRelativeOperand(None, package_cwd=True)
    # Path elides "." without collapsing ".." across a potential link.
    joined = str(Path(path) / operand.path)
    return joined if _absolute_launch_path(joined) else _CwdRelativeOperand(joined, package_cwd=True)


def _npm_child_operand(operand: _LaunchOperand, workspace: bool) -> _LaunchOperand:
    if operand is None:
        return _UNPROVEN_ENTRY
    if isinstance(operand, _CwdRelativeOperand):
        if workspace:
            return _CwdRelativeOperand(None, package_cwd=True)
        if not operand.package_cwd:
            return _InvocationRelativeOperand(operand.path)
    return operand


def _local_file_spec(spec: str, *, npm: bool) -> str | _UnprovenEntry:
    """Resolve local file: syntax only. Never inspect a URL authority or use this process's cwd."""
    raw = spec[5:]
    if npm:
        # npm-package-arg escapes literal %, # and ? before URL parsing.
        # Keep those characters in directory names, unlike an ESM module URL.
        path = re.sub(r"^/{1,3}(?=\.{1,2}(?:/|$))", "", raw)
        if path.startswith("///"):
            path = path[2:]
        elif os.name == "nt" and re.match(r"^//[A-Za-z]:/", path):
            path = path[2:]
        if path.startswith(("//", "~")):
            return _UNPROVEN_ENTRY
    else:
        try:
            parts = urlsplit(spec.replace("\\", "/"))
            encoded_separator = r"%2f|%5c" if os.name == "nt" else r"%2f"
            if parts.netloc.lower() not in {"", "localhost"} or re.search(encoded_separator, parts.path, re.I):
                return _UNPROVEN_ENTRY
            path = unquote(parts.path, errors="strict")
        except (UnicodeError, ValueError):
            return _UNPROVEN_ENTRY
    if not path or "\x00" in path or path.startswith(("//", "\\\\")):
        return _UNPROVEN_ENTRY
    if os.name == "nt":
        if re.match(r"^/[A-Za-z]:/", path):
            path = path[1:]
        # Do not look up the updater's current drive or per-drive cwd.
        if (Path(path).drive or Path(path).root) and not Path(path).is_absolute():
            return _UNPROVEN_ENTRY
    return path if _absolute_launch_path(path) else os.path.join(".", path)


def _node_env_words(value: str) -> list[str] | None:
    """NODE_OPTIONS separates on spaces; only double quotes group and enable backslash escapes."""
    words: list[str] = []
    word: list[str] = []
    quoted = False
    chars = iter(value)
    for char in chars:
        if char == '"':
            quoted = not quoted
        elif quoted and char == "\\":
            escaped = next(chars, None)
            if escaped is None:
                return None
            word.append(escaped)
        elif not quoted and char == " ":
            if word:
                words.append("".join(word))
                word.clear()
        else:
            word.append(char)
    if quoted:
        return None
    if word:
        words.append("".join(word))
    return words


def _js_entrypoints(
    args: Iterator[str], name: str, *, wrapper_args: bool, options_only: bool = False,
) -> tuple[list[str | _UnprovenEntry | None], str | None]:
    # Bun applies its cwd to preloads as well, including ones preceding the option.
    paths: list[str | _UnprovenEntry | None] = []
    cwd = None
    for arg in args:
        option, equals, value = arg.partition("=")
        if name == "bun" and option == "--cwd":
            cwd = value if equals else next(args, "")
        elif option in {"--eval", "--print"} or arg.startswith(("-e", "-p")) or (
            name in {"bun", "deno"} and arg in {"eval", "repl", "x", "exec"}
        ):
            paths.append(None)
            break
        elif name in {"deno", "bun"} and arg == "run":
            continue
        elif name in {"bun", "deno"} and option in {"-c", "--config"}:
            if name == "deno" and not equals:
                next(args, None)
        elif name in {"node", "nodejs"} and option in _NODE_ENV_FILES:
            if not equals:
                next(args, None)
            paths.append(_UNPROVEN_ENTRY)  # The unopened file can itself configure Node startup.
        elif name in {"node", "nodejs"} and (option in _NODE_DATA_OPTIONS or arg == "-C"):
            if not equals:
                next(args, None)
        elif ((name in {"node", "nodejs"} and arg in _NODE_SWITCHES)
              or (name == "deno" and arg in {"-A", "--allow-all"})):
            continue
        elif arg in {"--port", "--inspect-port"}:
            next(args, None)
        elif option in {"-r", "--require", "--import", "--loader", "--experimental-loader", "--preload"} or (
            arg.startswith("-r") and len(arg) > 2
        ):
            if arg.startswith("-r") and option != "-r":
                spec = arg[2:]
            else:
                spec = value if equals else next(args, "")
            esm_option = name in {"node", "nodejs"} and option in {"--import", "--loader", "--experimental-loader"}
            if esm_option and spec.lower().startswith("file:"):
                paths.append(_local_file_spec(spec, npm=False))
            elif name in {"node", "nodejs"} and spec.startswith("node:"):
                continue  # A builtin module is not a local preload.
            elif name in {"node", "nodejs"} and not (_absolute_launch_path(spec) or spec.startswith(("./", "../", ".\\", "..\\"))):
                paths.append(_UNPROVEN_ENTRY)  # Bare modules need the runtime's module resolution.
            else:
                paths.append(spec or None)
        elif options_only:
            paths.append(_UNPROVEN_ENTRY)
            break
        elif arg == "--":
            paths.append(next(args, "") or None)
            break
        elif wrapper_args and arg.startswith("--entry="):
            paths.append(value or None)
        elif not arg.startswith("-"):
            paths.append(arg)
            break  # The script's remaining arguments are data.
        elif not equals or name in {"node", "nodejs"}:
            paths.append(None)
            break
    return paths, cwd


def _launch_operands(
    argv: Sequence[Any], *, wrapper_args: bool = False, depth: int = 0, uncertain_cwd: bool = False,
    shell_environ: Mapping[str, str] | None = None,
    direct_environ: Mapping[str, str] | None = None,
    server_env: Any = None,
) -> Iterator[_LaunchOperand]:
    if not argv or not isinstance(command := argv[0], str) or not command:
        return
    operand_environ = shell_environ if direct_environ is None else direct_environ

    def at_cwd(value: str, *, file_operand: bool = False, wrapper_argument: bool = False,
               rebase: bool = False) -> _LaunchOperand:
        if operand_environ is not None:
            if (resolved := _codex_path(value, operand_environ)) is None:
                if not wrapper_argument and _OMP_VAR.search(value):
                    return _UNPROVEN_ENTRY
                return None
            value = resolved
        if value and not _absolute_launch_path(value) and not wrapper_argument and (
            file_operand or os.path.dirname(value) or value.casefold() == _LAUNCHER_NAME
        ):
            if uncertain_cwd and not rebase:
                return None
            return _CwdRelativeOperand(value)
        return _WrapperArgument(value) if wrapper_argument else value

    def preloads(options: Any, *, workspace: bool = False, private: bool = False) -> Iterator[_LaunchOperand]:
        if not isinstance(options, str) or (private and (
            "$" in options or (os.name == "nt" and re.search(r"%[A-Za-z_]\w*%", options))
        )):
            yield _UNPROVEN_ENTRY
            return
        words = _node_env_words(options)
        if words is None:
            yield _UNPROVEN_ENTRY
            return
        paths, _ = _js_entrypoints(iter(words), "node", wrapper_args=False, options_only=True)
        for path in paths:
            if not isinstance(path, str):
                yield _UNPROVEN_ENTRY
            else:
                operand = _npm_child_operand(at_cwd(path, file_operand=True, rebase=workspace), workspace)
                if private and isinstance(operand, str):
                    operand = _EnvironmentPreload(operand)
                elif private and isinstance(operand, _CwdRelativeOperand) and operand.path is not None:
                    operand = type(operand)(_EnvironmentPreload(operand.path), package_cwd=operand.package_cwd)
                yield operand

    yield at_cwd(command)
    name = _executable_name(command)
    if name in {"node", "nodejs", "npm", "npx"} and server_env is not None:
        if not isinstance(server_env, Mapping):
            yield _UNPROVEN_ENTRY
        else:
            keys = [k for k in server_env if (k.upper() if os.name == "nt" else k) == "NODE_OPTIONS"]
            if len(keys) > 1:
                yield _UNPROVEN_ENTRY
            elif keys:
                yield from preloads(server_env[keys[0]], private=True)
    if name in {"echo", "printf", "write-host", "write-output"}:
        return
    if name in {"eval", "invoke-expression", "iex"}:
        yield None
        return
    if name in {".", "source"}:
        if len(argv) > 1 and isinstance(argv[1], str):
            yield at_cwd(argv[1], file_operand=True)
        return
    args = (arg for arg in argv[1:] if isinstance(arg, str))
    if name in {"exec", "env", "command", "call"}:
        for arg in args:
            if name == "command" and arg in {"-v", "-V"}:
                return
            if arg == "--" and name != "env":
                continue
            wrapped_environ = shell_environ
            if name == "env":
                cleared = arg in {"-i", "--ignore-environment"}
                # Do not model an environment wrapper's assignments; stale home
                # context cannot be evidence that its child launch is unrelated.
                while arg == "--" or _SHELL_ASSIGNMENT.match(arg) or cleared:
                    if cleared or arg.partition("=")[0] in _HOME_PATH_VARS:
                        wrapped_environ = {}
                    if cleared:
                        server_env = None
                    elif (arg.upper() if os.name == "nt" else arg).startswith("NODE_OPTIONS="):
                        server_env = {"NODE_OPTIONS": arg.partition("=")[2]}
                    arg = next(args, "")
                    if not arg:
                        return
                    cleared = arg in {"-i", "--ignore-environment"}
            if depth < 4 and not arg.startswith("-"):
                yield from _launch_operands(
                    (arg, *args), wrapper_args=wrapper_args, depth=depth + 1, uncertain_cwd=uncertain_cwd,
                    shell_environ=wrapped_environ, direct_environ=direct_environ, server_env=server_env,
                )
            else:
                yield None
            return
        return
    if name in {"npm", "npx"}:
        invocation = _npm_invocation(argv, npm=name == "npm")
        if invocation is None or depth >= 4:
            yield _UNPROVEN_ENTRY
            return

        def package_source(source: str | _UnprovenEntry | None) -> Iterator[_LaunchOperand]:
            if source is None:
                return
            if isinstance(source, (_RegistryOperand, _UnprovenEntry)):
                yield source
                return
            local = source.lower().startswith("file:")
            paths: list[str | _UnprovenEntry] = [_local_file_spec(source, npm=True) if local else source]
            if local and any(ch in source for ch in "%?#"):
                # Older npm-package-arg resolves these as URL components. The
                # registration does not pin the npm version; protect either target.
                alternative = _local_file_spec(source, npm=False)
                if alternative != paths[0]:
                    paths.append(alternative)
            for path in paths:
                if isinstance(path, _UnprovenEntry):
                    yield path
                    continue
                # Package directories resolve before launching in the workspace.
                operand = at_cwd(path, file_operand=True)
                if isinstance(operand, _CwdRelativeOperand):
                    yield _InvocationRelativeOperand(operand.path)
                else:
                    yield _UNPROVEN_ENTRY if operand is None else operand

        for spec in invocation.packages:
            yield from package_source(_npm_package_source(spec))
        if invocation.shell:
            shell = at_cwd(invocation.shell, file_operand=_package_file(invocation.shell), rebase=invocation.workspace)
            yield _rebase_operand(shell, None) if invocation.workspace else shell
        if invocation.node_options:
            yield from preloads(invocation.node_options, workspace=invocation.workspace)
        if invocation.call:
            yield _UNPROVEN_ENTRY
            return
        child = invocation.command
        if not child:
            return
        binary = child[0]
        if not invocation.packages:
            source = _npm_package_source(binary)
            if isinstance(source, _RegistryOperand):
                # A bare executable can come from PATH. For a package selector,
                # preserve its identity and recurse only for known runtime bins.
                if binary.startswith("@") or source != binary:
                    yield source
                    if source not in {"node", "bun", "deno"}:
                        return
                    binary = child[0] = str(source)
            else:
                # npm can infer a package from a plain local directory. A path
                # to an interpreter can also execute a script, so observe both.
                yield from package_source(source)
                kind = _executable_name(binary)
                if source != binary or (kind not in _NESTED_EXECUTABLES and not _PYTHON_INTERPRETER.fullmatch(kind)):
                    return
        child_name = _executable_name(binary)
        if child_name in _NESTED_EXECUTABLES or _PYTHON_INTERPRETER.fullmatch(child_name):
            for operand in _launch_operands(child, wrapper_args=wrapper_args, depth=depth + 1,
                                           uncertain_cwd=uncertain_cwd and not invocation.workspace, shell_environ=shell_environ,
                                           direct_environ=direct_environ,
                                           server_env=None if invocation.node_options else server_env):
                yield _npm_child_operand(operand, invocation.workspace)
        else:
            executable = at_cwd(binary, file_operand=_package_file(binary), rebase=invocation.workspace)
            yield _rebase_operand(executable, None) if invocation.workspace else executable
        return
    if name in _SHELLS:
        yield from _shell_invocation_operands(
            name, list(args), wrapper_args=wrapper_args, depth=depth,
            uncertain_cwd=uncertain_cwd, shell_environ=shell_environ,
            server_env=server_env,
            resolve_script=lambda path: at_cwd(path, file_operand=True),
        )
        return
    # The released isolated launcher argv did not constrain the interpreter basename.
    produced = (
        len(argv) >= 5 and tuple(argv[1:3]) == _FLAGS and isinstance(argv[3], str)
        and _executable_name(argv[3]) == _LAUNCHER_NAME.casefold() and argv[4] in ("mcp", "hook")
    )
    if produced or _PYTHON_INTERPRETER.fullmatch(name):
        for operand in _python_launch_operands(iter(argv[1:]), wrapper_args=wrapper_args):
            yield at_cwd(operand, file_operand=True) if operand is not None else None
        return
    if name not in _JS_INTERPRETER:
        if wrapper_args:
            yield from (at_cwd(arg, wrapper_argument=True) for arg in _omp_launch_args(tuple(args)))
        return
    paths, cwd = _js_entrypoints(args, name, wrapper_args=wrapper_args)
    base = at_cwd(cwd, file_operand=True) if cwd else None
    for path in paths:
        if isinstance(path, _UnprovenEntry):
            yield path
            continue
        operand = at_cwd(path, file_operand=True, rebase=cwd is not None) if path else None
        if cwd is not None:
            operand = _rebase_operand(operand, base)
        yield _npm_child_operand(operand, False) if name in {"node", "nodejs"} else operand


def _omp_launch_operands(
    argv: Sequence[Any], environ: Mapping[str, str], *, wrapper_args: bool = False,
    shell_environ: Mapping[str, str] | None = None,
    server_env: Any = None,
) -> Iterator[_LaunchOperand]:
    # Substitute only selected home paths. Unbound placeholders in data
    # arguments do not matter, but an indeterminate executable operand does.
    expanded = [value if (path := _omp_path(value, environ)) is None else path for value in argv]
    for operand in _launch_operands(expanded, wrapper_args=wrapper_args, shell_environ=shell_environ, server_env=server_env):
        path = _operand_path(operand)
        if isinstance(path, _EnvironmentPreload):
            yield operand  # Already interpreted; preserve its privacy marker.
            continue
        expanded_path = _omp_path(path, environ)
        if expanded_path == path:
            yield operand
        elif expanded_path is None and not isinstance(operand, _WrapperArgument):
            yield _UNPROVEN_ENTRY  # Failed interpolation of an executable, not a data argument.
        elif expanded_path is not None and isinstance(operand, _CwdRelativeOperand):
            yield type(operand)(expanded_path, package_cwd=operand.package_cwd)
        elif expanded_path is not None and isinstance(operand, _WrapperArgument):
            yield _WrapperArgument(expanded_path)
        else:
            yield expanded_path


def _codex_hook_operands(command: str, environ: Mapping[str, str]) -> Iterator[_LaunchOperand]:
    yield from _shell_operands(command, cmd=os.name == "nt", wrapper_args=True, shell_environ=environ)


def _codex_mcp_operands(
    entry: Mapping[str, Any], context: Mapping[str, str], *, wrapper_args: bool = True,
) -> Iterator[_LaunchOperand]:
    # Codex resolves direct paths in its own account. A child shell expands
    # its body in the process environment, including explicit server overrides.
    args = entry.get("args")
    return _launch_operands(
        [entry.get("command"), *(args if isinstance(args, list) else ())], wrapper_args=wrapper_args,
        direct_environ=context, shell_environ=_mcp_home_paths(entry.get("env"), context),
        server_env=entry.get("env"),
    )


def _launch_cwds(cwds: Sequence[str], cwd: Any, context: Mapping[str, str]) -> Sequence[str]:
    if cwd is None or cwd == "":
        return cwds
    directory = _codex_path(cwd, context) if isinstance(cwd, str) else None
    if directory is None:
        return ()
    return (directory,) if _absolute_launch_path(directory) else tuple(os.path.join(root, directory) for root in cwds)


def _codex_dependency(
    operands: Iterator[_LaunchOperand], retiring: set[str], context: Mapping[str, str], *,
    cwds: Sequence[str], replacement_roots: Sequence[Path], cwd: Any = None,
    observe_named: bool = False,
    entry_name: str | None = None,
) -> tuple[str | None, bool]:
    cwds = _launch_cwds(cwds, cwd, context)
    values = []
    unresolved = False
    withdrawing = bool(retiring or replacement_roots)
    for operand in operands:
        if replacement_roots and isinstance(operand, _UnprovenEntry):
            raise ContractError("launch-entry-unproven", "a registered executable dependency cannot be determined before replacement",
                                details={"entry": entry_name} if entry_name is not None else None)
        package_relative = isinstance(operand, _CwdRelativeOperand) and (
            operand.package_cwd or isinstance(operand, _InvocationRelativeOperand)
        )
        spelling = _operand_path(operand)
        if isinstance(operand, _RegistryOperand):
            continue
        if spelling is not None and "\x00" in spelling:
            continue
        path = _codex_path(spelling, context) if spelling is not None else None
        unbased = path is None or (not _absolute_launch_path(path) and (
            not cwds or (os.name == "nt" and any(not _absolute_launch_path(os.path.join(root, path)) for root in cwds))
        ))
        if package_relative and unbased and replacement_roots:
            _fail("launch-cwd-unproven", "a relative execution path depends on an unverified working directory")
        if spelling is None:
            unresolved = True
            continue
        # Only execution paths need a proved base regardless of basename.
        # Tentative wrapper arguments retain the narrower legacy-name check.
        if unbased and (
            (withdrawing and isinstance(operand, _CwdRelativeOperand))
            or ((withdrawing or observe_named) and Path(spelling).name.casefold() == _LAUNCHER_NAME.casefold())
        ):
            unresolved = True
        if path is not None:
            if isinstance(spelling, _EnvironmentPreload):
                if _launcher_token((path,), retiring, cwds=cwds, replacement_roots=replacement_roots, observe_named=observe_named):
                    if withdrawing:
                        _fail("launch-entry-unproven", "a registered environment preload cannot be safely retained")
                    unresolved = True
                continue
            # A bare command is resolved on PATH; only an explicit file operand
            # is known to be relative to the launch directory.
            if (not isinstance(operand, _CwdRelativeOperand) and not os.path.dirname(path)
                    and path.casefold() != _LAUNCHER_NAME.casefold()):
                continue
            values.append(_WrapperArgument(path) if isinstance(operand, _WrapperArgument) else path)
    return _launcher_token(
        values, retiring, cwds=cwds, replacement_roots=replacement_roots, observe_named=observe_named,
    ), unresolved


def _watch(
    raw: bytes, role: str, retiring: set[str], *, observation: _OmpObservation | None = None,
    codex_cwds: Sequence[str] = (), replacement_roots: Sequence[Path] = (),
    codex_environ: Mapping[str, str] | None = None,
    observe_named: bool = False,
    absent_repair_primary: str | None = None,
    mcp_slot: str | None = None, mcp_case_insensitive: bool = False,
) -> tuple[list[tuple[str, str]], list[tuple[str, str | None]]]:
    """Separate producer shapes from dependency observations; keep unknowns alongside path hits."""
    recognized: list[tuple[str, str]] = []
    pointed: list[tuple[str, str | None]] = []
    context = {} if codex_environ is None else codex_environ

    def record(entry: str, launcher: str | None, unresolved: bool) -> None:
        if unresolved:
            pointed.append((entry, None))
        if launcher is not None:
            pointed.append((entry, launcher))

    def record_recognized(entry: str, launcher: str, executables: Sequence[str]) -> None:
        if launcher != absent_repair_primary:
            recognized.append((entry, launcher))
        # Even if init cannot withdraw the already absent *primary* entry,
        # inspect every other executable role before accepting the repair.
        if replacement_roots and (
            launcher == absent_repair_primary
            or not _points_at_retiring(launcher, retiring, replacement_roots=replacement_roots)
        ):
            for path in executables:
                if _in_replacement(path, _launcher_paths(path), replacement_roots):
                    pointed.append((entry, path))
                    break

    if role == "agents-fence":
        return recognized, pointed
    if role == "codex-hooks":
        for event, groups in _hook_groups(_json_document(raw)).items():
            for group in groups:
                for hook in group.get("hooks", []):
                    command = _effective_hook_command(hook)
                    if command is None:
                        continue
                    owned_command = _owned_hook_command(hook)
                    binding = (
                        _hook_binding(owned_command, reordered=True)
                        if owned_command is not None and _managed_hook_group(group) else None
                    )
                    if binding and _HOOK_EVENTS[binding[-1]] == event:
                        _, python, launcher, _, node, cli, _ = binding
                        record_recognized(_hook_entry(event, command), launcher, (python, node, cli))
                        continue
                    launcher, unresolved = _codex_dependency(
                        _codex_hook_operands(command, context), retiring, {},
                        cwds=codex_cwds, replacement_roots=replacement_roots, observe_named=observe_named,
                    )
                    if launcher is not None or unresolved:
                        entry = (
                            _hook_entry(event, command) if owned_command is not None and _managed_hook_group(group)
                            else f"{event}:{_digest(hook)}"
                        )
                        record(entry, launcher, unresolved)
        return recognized, pointed
    omp = role == "omp-mcp"
    document = _toml_document(raw) if role == "codex-mcp" else _json_document(raw, omp=omp)
    if mcp_case_insensitive:
        aliases = [key for key in document if key.casefold() == "mcpservers"]
        if len(aliases) > 1:
            _fail("invalid-config", "the selected MCP document has ambiguous server tables")
        if aliases:
            document["mcpServers"] = document[aliases[0]]
        if mcp_slot is not None:
            mcp_slot = mcp_slot.casefold()
    for key, entry in _servers(document, omp=omp).items():
        if mcp_slot is not None and (key.casefold() if mcp_case_insensitive else key) != mcp_slot:
            continue
        if not isinstance(entry, Mapping):
            continue
        plain = _plain(entry)
        launcher = _mcp_launcher(key, plain, omp=omp)
        if launcher:
            args = plain["args"]
            runtime = (args[i + 1] for i in range(4, len(args) - 1, 2) if args[i] in {"--node", "--entry"})
            record_recognized(key, launcher, (plain["command"], *runtime))
            continue
        if observation is not None:
            launcher = None
            unresolved = False
            for cwds, ignore_cwd in (
                (observation.cwds, False),
                (observation.claude_cwds, True),
                (observation.cursor_cwds, True),
                (observation.gemini_cwds, True),
            ):
                if cwds is None:
                    continue
                candidate, unknown = _omp_dependency(
                    plain, retiring, observation, inherited_codex=not omp, replacement_roots=replacement_roots,
                    session_cwds=cwds, ignore_cwd=ignore_cwd,
                    entry_name=key,
                )
                unresolved |= unknown
                if candidate and _points_at_retiring(
                    candidate, retiring, replacement_roots=replacement_roots,
                ):
                    launcher = candidate
                    break
                if candidate and (launcher is None or _presence(candidate) == "absent"):
                    launcher = candidate
            if launcher is not None or unresolved:
                record(key, launcher, unresolved)
            if launcher is not None or unresolved or not observation.native_codex:
                continue
        if omp and _mcp_remote(plain, omp_json=True):
            continue
        if omp:
            args = plain.get("args")
            argv = [plain.get("command"), *(args if isinstance(args, list) else ())]
            operands = _omp_launch_operands(argv, {}, wrapper_args=True, shell_environ=_mcp_home_paths(plain.get("env"), {}),
                                            server_env=plain.get("env"))
        else:
            operands = _codex_mcp_operands(plain, context)
        launcher, unresolved = _codex_dependency(
            operands, retiring, context, cwds=codex_cwds, cwd=plain.get("cwd"),
            replacement_roots=replacement_roots, observe_named=observe_named,
            entry_name=key,
        )
        record(key, launcher, unresolved)
    return recognized, pointed


def _host_role(candidate: Mapping[str, Any]) -> str:
    role = candidate.get("role")
    if role == "agents-fence" or candidate.get("format") == "agents":
        return "agents-fence"
    if role == "codex-hooks":
        return "codex-hooks"
    if role == "codex-mcp" or candidate.get("format") == "toml":
        return "codex-mcp"
    return "omp-mcp"


def _json_drop(raw: bytes, table: str, keys: Sequence[str]) -> bytes | None:
    document = _json_document(raw, omp=True)
    if not isinstance(document.get(table), dict):
        return None
    edited = {key: value for key, value in document.items() if key != table}
    servers = {key: value for key, value in document[table].items() if key not in set(keys)}
    if servers:
        edited[table] = servers
    return _json_like(raw, document, edited)


def _json_like(raw: bytes, document: Mapping[str, Any], edited: Mapping[str, Any]) -> bytes | None:
    prefix = BOM_UTF8 if raw.startswith(BOM_UTF8) else b""
    raw = raw.removeprefix(prefix)
    if canonical_json_bytes(document) == raw:
        return prefix + canonical_json_bytes(edited)
    text = json.dumps(document, indent=2, ensure_ascii=False)
    if raw.endswith(b"\n"):
        text += "\n"
    if text.encode() != raw:
        return None
    rendered = json.dumps(edited, indent=2, ensure_ascii=False)
    if raw.endswith(b"\n"):
        rendered += "\n"
    return prefix + rendered.encode()


def _toml_drop(raw: bytes, table: str, keys: Sequence[str]) -> bytes | None:
    try:
        import tomlkit
    except ImportError:
        return None
    try:
        document = tomlkit.parse(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    servers = document.get(table)
    if servers is None:
        return None
    for key in keys:
        if key in servers:
            del servers[key]
    try:
        rendered = tomlkit.dumps(document).encode()
    except (ValueError, RecursionError, UnicodeError):
        return None
    before = _toml_document(raw)
    after = _toml_document(rendered)
    remaining = {key: value for key, value in before[table].items() if key not in keys}
    if not _foreign_same(before, after, table) or not _same_value(remaining, after.get(table, {})):
        return None
    return rendered


def _drop_hooks(raw: bytes, keys: Sequence[str]) -> bytes | None:
    document = _json_document(raw)
    hooks = _hook_groups(document)
    removed = set(keys)
    edited = dict(document)
    edited["hooks"] = {}
    for event, groups in hooks.items():
        commands = _strict_groups(groups)
        if commands is None:
            return None
        kept = {command for command in commands if _hook_entry(event, command) not in removed}
        # Empty groups retain the positions of later foreign groups.
        edited["hooks"][event] = (
            _retained_hook_groups(groups, kept, keep_slots=True) if document["hooks"][event] is not None else None
        )
    return _json_like(raw, document, edited)


def _foreign_hook_slots(raw: bytes, keys: set[str]) -> dict[tuple[str, int, int], list[Any]]:
    result = {}
    for event, groups in _hook_groups(_json_document(raw)).items():
        for group_index, group in enumerate(groups):
            matcher = {key: value for key, value in group.items() if key != "hooks"}
            for hook_index, hook in enumerate(group.get("hooks", [])):
                command = _owned_hook_command(hook) if _managed_hook_group(group) else None
                if command is None or _hook_entry(event, command) not in keys:
                    result[event, group_index, hook_index] = [matcher, hook]
    return result


def _selective_remove(live: bytes, role: str, keys: Sequence[str]) -> bytes | None:
    if role == "omp-mcp":
        return _json_drop(live, "mcpServers", keys)
    if role == "codex-mcp":
        return _toml_drop(live, _table_key(_toml_document(live), omp=False), keys)
    return None


def _safe_retired(
    original: bytes, live: bytes, role: str, keys: Sequence[str], retiring: set[str],
    *, replacement: Any = None, replacement_roots: Sequence[Path] = (), codex_cwds: Sequence[str] = (),
) -> bytes | None:
    recognized_live, pointed_live = _watch(live, role, retiring, replacement_roots=replacement_roots, codex_cwds=codex_cwds)
    live_entries = set(recognized_live)
    # Replay cannot introduce an unresolved path. Existing siblings are
    # checked against selected home context by inspection, not stored here.
    unresolved_live = {entry for entry, launcher in pointed_live if launcher is None}
    hook_keys = set(keys)
    foreign_hooks = _foreign_hook_slots(live, hook_keys) if role == "codex-hooks" else None

    def safe(rendered: bytes) -> bool:
        if foreign_hooks is not None and not _same_value(foreign_hooks, _foreign_hook_slots(rendered, hook_keys)):
            return False
        recognized, pointed = _watch(rendered, role, retiring, replacement_roots=replacement_roots, codex_cwds=codex_cwds)
        return not (any(launcher is not None or entry not in unresolved_live for entry, launcher in pointed)
                    or set(recognized) - live_entries or any(
            entry in keys or _points_at_retiring(launcher, retiring, replacement_roots=replacement_roots)
            or _presence(launcher) == "absent"
            for entry, launcher in recognized
        ))

    replace_key = False
    if role in {"omp-mcp", "codex-mcp"}:
        omp = role == "omp-mcp"
        previous_document = _json_document(original, omp=True) if omp else _toml_document(original)
        previous = _servers(previous_document, omp=omp)
        replace_key = bool(previous.keys() & set(keys))
        if replace_key:
            # Only the rc.2 upgrade producer could replace a proven global key.
            # Its two record digests identify the exact old and new records.
            if (
                not isinstance(replacement, list) or len(replacement) != 3 or set(keys) != {_GLOBAL_KEY}
                or any(key.startswith(f"{_GLOBAL_KEY}-") for key in previous)
            ):
                return None
            old = previous[_GLOBAL_KEY]
            live_document = _json_document(live, omp=True) if omp else _toml_document(live)
            new = _servers(live_document, omp=omp)[_GLOBAL_KEY]
            launcher = _mcp_launcher(_GLOBAL_KEY, new, omp=omp)
            if not isinstance(old, dict) or not launcher or replacement != [launcher, _digest(old), _digest(new)]:
                return None
            if omp:
                # Match rc.2's prior-record constraints before ignoring fields
                # it already replaced. These fields never confer live ownership.
                # Null envPolicy uses the default; "literal" changes the
                # exact key set and the released prior-record check rejected it.
                enabled = old.get("enabled")
                if isinstance(enabled, str):
                    enabled = {"true": True, "1": True, "false": False, "0": False}.get(enabled.lower(), enabled)
                disabled = previous_document.get("disabledServers") or []
                forced = previous_document.get("enabledServers") or []
                if (
                    any(old.get(field) is not None for field in ("cwd", "auth", "oauth", "envPolicy"))
                    or old.get("requestIdFormat", "number") != "number" or old.get("envLiteralKeys", []) != []
                    or (enabled is not None and type(enabled) is not bool)
                    or not isinstance(disabled, list) or _GLOBAL_KEY in disabled
                    or not isinstance(forced, list) or (enabled is False and _GLOBAL_KEY not in forced)
                ):
                    return None
                old = {
                    "type": old.get("type", "stdio"),
                    **{field: old.get(field) for field in ("command", "args", "env")},
                }
            old_launcher = _mcp_launcher(_GLOBAL_KEY, old, omp=omp)
            # Unlike the writer, rc.2's prior-record predicates accepted only cli.js.
            if not old_launcher or Path(old["args"][-1]).name != "cli.js" or (not omp and (
                Path(launcher).parent.name != "scripts"
                or not Path(old_launcher).is_relative_to(Path(launcher).parent.parent)
            )):
                return None

    if not replace_key and safe(original):
        return original
    rendered = _drop_hooks(live, keys) if role == "codex-hooks" else _selective_remove(live, role, keys)
    return rendered if rendered is not None and rendered != live and safe(rendered) else None


def _retired_from_candidate(
    original: bytes, live: bytes, candidate: Mapping[str, Any], *, vault: Path | None = None,
) -> bytes:
    role = _host_role(candidate)
    originals = candidate.get("producer_originals", ())
    if originals and not _matches_proof_chain(role, originals, original, live, Path(candidate["path"]), vault=vault):
        _fail("binding-violation", "retirement no longer proves every recorded producer write")
    if role == "codex-hooks":
        attributed = _attribute_hooks(original, live, single_write=not originals)
    else:
        attributed = _attribute_mcp(original, live, omp=role == "omp-mcp", toml=role == "codex-mcp", single_write=not originals)
    if not attributed or attributed[1]:
        _fail("ownership-conflict", "live bytes are not an attributable edit of the retained original")
    keys = [item.get("entry") for item in candidate.get("entries") or [] if isinstance(item, Mapping)]
    if set(keys) != {entry for entry, _launcher in attributed[0]}:
        _fail("binding-violation", "retirement candidate entries differ from the proved changes")
    retiring = _retiring_paths(candidate.get("retiring_launchers", []))
    replacement = candidate.get("mcp_replacement") if candidate.get("evidence_kind") == "upgrade-plan-apply" else None
    rendered = _safe_retired(
        original, live, role, keys, retiring, replacement=replacement,
        replacement_roots=tuple(_as_path(root, "replacement root") for root in candidate.get("replacement_roots", [])),
        codex_cwds=candidate.get("codex_cwds", ()),
    )
    if rendered is None:
        if role == "codex-hooks":
            _fail("unsupported-operation", "retirement cannot preserve foreign hook trust or would leave a launcher dependency")
        _fail("unsupported-operation", "retirement would leave or restore obsolete Graft instructions or a launcher dependency")
    return rendered


def _classify_file(
    path: Path,
    role: str,
    raw: bytes,
    proof: Mapping[str, Any] | None,
    retiring: set[str],
    errors: list[dict[str, str]],
    *,
    vault: Path | None = None,
    project_local: bool = False,
    observation: _OmpObservation | None = None,
    codex_cwds: Sequence[str] = (),
    codex_environ: Mapping[str, str] | None = None,
    replacement_roots: Sequence[Path] = (),
    live_replacement: bool = False,
    absent_repair_primary: str | None = None,
) -> list[dict[str, Any]]:
    mode = _mode(path)
    live = {"type": "file", "checksum": _sha(raw)}
    toml = role == "codex-mcp"
    omp = role == "omp-mcp"
    original = None
    fence = None
    if proof and proof.get("backup_ref"):
        retained, root = _proof_backup_location(proof, path, vault)
        original = _read_bytes(retained, vault=root)
        if _sha(original) != proof["before"]["checksum"] or proof["backup_ref"]["state"] != proof["before"]:
            proof = {"conflict": True}
    if proof and proof.get("chain") and proof["after"] == live:
        originals = [
            {key: step[key] for key in ("backup_ref", "backup_copy") if key in step}
            for step in proof["chain"][1:]
        ]
        if _matches_proof_chain(role, originals, original, raw, path, vault=vault):
            proof = {**proof, "producer_originals": originals}
        else:
            proof = {"conflict": True}
    single_write = not (proof and proof.get("producer_originals"))
    if absent_repair_primary is not None:
        attributed = None  # This init-only observation never consumes ownership evidence.
    elif role == "codex-hooks":
        attributed = _attribute_hooks(original, raw, single_write=single_write)
    elif role == "agents-fence":
        fence = _retire_fence(original, raw, require_change=True)
        if fence is None and proof and proof.get("fence_manifest") and proof["after"] == live:
            manifest = proof["fence_manifest"]
            if manifest["payload"].get("followup") is None:
                try:
                    source = None if original is None else _signed_fence_source(
                        manifest, str(path), proof["before"], proof["fence_vault"],
                    )
                    if source is None:
                        template = _archived_fence_prefix(raw, original)
                        if template is not None:
                            fence = template, False
                    else:
                        body = _signed_fence_body(original, str(path), source)
                        if body is not None:
                            fence = _retire_fence(body, raw, require_change=True)
                            if fence is not None:
                                proof = {**proof, "fence_approval": source}
                except ContractError:
                    proof = {"conflict": True}
        attributed = None if fence is None else ([("graft-fence", "")], fence[1])
    else:
        attributed = _attribute_mcp(original, raw, omp=omp, toml=toml, single_write=single_write)
    entries = attributed[0] if attributed else []
    created_only = bool(attributed and attributed[1])
    proven = bool(
        proof
        and not proof.get("conflict")
        and proof["after"] == live
        and entries
        and (proof["before"]["type"] == "absent" or original is not None)
    )
    if original is None and not created_only and fence is None:
        proven = False
    file_safe = None if fence is None else fence[0]
    replay_blocked = False
    if proven and original is not None and not created_only and role != "agents-fence":
        file_safe = _safe_retired(
            original, raw, role, [entry for entry, _launcher in entries], retiring,
            replacement=proof.get("mcp_replacement"), replacement_roots=replacement_roots, codex_cwds=codex_cwds,
        )
        if file_safe is None:
            replay_blocked = True
            proven = False
    recognized_live, pointed = _watch(
        raw, role, retiring, observation=observation, codex_cwds=codex_cwds, replacement_roots=replacement_roots,
        codex_environ=codex_environ,
        observe_named=not (retiring or replacement_roots),
        absent_repair_primary=absent_repair_primary,
    )
    shown = {entry: launcher for entry, launcher in recognized_live}
    shown.update({entry: launcher for entry, launcher in pointed})
    recognized_names = {entry for entry, _launcher in entries}
    recognized_names.update(entry for entry, _launcher in recognized_live)
    for entry, launcher in entries:
        if proven:
            shown[entry] = launcher
        else:
            # A recognized shape alone must not hide its observed executable dependency.
            shown.setdefault(entry, launcher)
    if role == "agents-fence" and (fence is not None or has_legacy_fence(raw)):
        shown.setdefault("graft-fence", "")
    if not shown:
        return []
    upgrade_launcher = None if not proof or proof.get("conflict") else proof.get("launcher")
    writable = {
        entry for entry, launcher in entries
        if proven and (not upgrade_launcher or not launcher or upgrade_launcher == launcher)
    }
    unresolved = {entry for entry, launcher in pointed if launcher is None}
    availability = {entry: _presence(launcher) for entry, launcher in shown.items() if launcher}
    unknown = {entry for entry in writable if availability.get(entry) == "unknown"}
    risks = (unresolved if live_replacement else set()) | unknown | {
        entry for entry, launcher in shown.items()
        if launcher and (
            _points_at_retiring(launcher, retiring, replacement_roots=replacement_roots)
            or availability[entry] == "absent"
        )
    }
    # One atomic edit may preserve safe unowned siblings, never a live unsafe dependency.
    whole_file_writable = not (risks - writable or unknown)
    acl_digest = None
    if os.name == "nt" and writable and whole_file_writable:
        try:
            raw_permissions = windows_permissions.capture(path)
            windows_permissions.require_private_file_replay(raw_permissions)
            acl_digest = windows_permissions.digest(raw_permissions)
        except (ContractError, OSError) as error:
            privacy = getattr(error, "code", None) == windows_permissions.WINDOWS_STAGE_PRIVACY_CODE
            errors.append({
                "path": str(path),
                "code": windows_permissions.WINDOWS_STAGE_PRIVACY_CODE if privacy else "windows-permissions-unproven",
                "reason": (
                    windows_permissions.WINDOWS_STAGE_PRIVACY_REASON if privacy else
                    "Windows owner, group and DACL could not be verified; preserve this file."
                ),
            })
    items = []
    for entry, launcher in sorted(shown.items()):
        this_write = entry in writable
        if proof and not proof.get("conflict") and proof["after"] != live:
            status, reason, this_write = "drifted", "live bytes differ from the recorded post-write state", False
        elif this_write:
            status = "proven"
            reason = ("the bound receipt shows this entry was created" if original is None
                      else "the retained original shows this entry changed")
        elif proof and proof.get("conflict"):
            status, reason = "not-verified", "retirement evidence disagrees or does not match the retained original"
        elif replay_blocked:
            status = "unproven"
            reason = "retirement would leave or restore an older launcher dependency"
            if role == "codex-hooks":
                reason = "retirement cannot preserve foreign hook trust or would leave a launcher dependency"
        elif entry in unresolved:
            status, reason = "unproven", "a launch path could not be resolved safely"
        else:
            status, reason = "unproven", "no attributable managed change was proven"
        if entry in unknown:
            reason = "the launcher's availability cannot be proved for rollback"
        elif this_write and not whole_file_writable:
            reason = "another entry in this file has an unproven launcher dependency"
        if this_write and whole_file_writable and os.name == "nt" and acl_digest is None:
            reason = "the Windows permissions could not be verified"
        action = "remove-file" if this_write and created_only else "edit" if this_write else None
        desired = {"type": "absent", "checksum": None} if action == "remove-file" else (
            {"type": "file", "checksum": _sha(file_safe)} if action == "edit" and file_safe is not None else None
        )
        if live_replacement and entry in unresolved and launcher is not None and not _points_at_retiring(
            launcher, retiring, replacement_roots=replacement_roots,
        ):
            # The withdrawal guard reads either a confirmed target or an unresolved risk, not an unrelated hit.
            launcher = None
        item = _item(
            role="fixed-root-mcp" if entry in recognized_names and entry.startswith(f"{_GLOBAL_KEY}-") else role,
            path=str(path), entry=entry, status=status, reason=reason, write=this_write and whole_file_writable,
            global_effect=role != "agents-fence" and not project_local,
            mode=mode, windows_acl_digest=acl_digest, action=action, before=live,
            after=None if not proof or proof.get("conflict") else proof["after"],
            desired=desired, launcher=launcher or None,
            presence=availability.get(entry) if launcher else None,
            evidence=None if not this_write or not proof or proof.get("conflict") else proof,
            recognized=entry in recognized_names,
            body="remove" if action == "remove-file" else "preserve",
            points=entry in risks,
            backup_ref=None if not this_write or not proof or proof.get("conflict") else proof.get("backup_ref"),
        )
        if item["write_authority"] and codex_cwds:
            item["codex_cwds"] = list(codex_cwds)
        items.append(item)
    return items


def _inspect_path(path: Path, errors: list[dict[str, str]]) -> bytes | None:
    kind = _walk(path)
    if kind == "absent":
        return None
    if kind != "file":
        errors.append({
            "path": str(path),
            "code": "unsafe-path",
            "reason": "selected path is not a readable regular file",
        })
        return None
    try:
        return _read_bytes(path)
    except ContractError as error:
        errors.append({"path": str(path), "code": error.code, "reason": error.message})
        return None


def _manual(projects: Sequence[Path]) -> list[dict[str, Any]]:
    """Display manual commands; never probe npm or the user's telemetry file."""
    found = []
    powershell = os.name == "nt"
    for root in projects:
        if _walk(root) != "other":
            continue
        for name in HISTORY_DIRS:
            child = root / name
            if _walk(child) == "other" and child.is_dir():
                found.append({
                    "kind": "graph" if name == "graft" else "graph-state",
                    "path": str(child),
                    "cwd": str(root),
                    "command": (f"Remove-Item -LiteralPath '.\\{name}' -Recurse -Confirm"
                                if powershell else f"rm -ri -- ./{name}"),
                })
    found.append({"kind": "npm", "path": "<npm root -g>/@nanonets/graft",
                  "command": "npm uninstall -g @nanonets/graft"})
    found.append({
        "kind": "telemetry",
        "path": "~/.graft/telemetry.json",
        "command": ('Remove-Item -LiteralPath "$HOME/.graft/telemetry.json" -Confirm'
                    if powershell else 'rm -i -- "$HOME/.graft/telemetry.json"'),
    })
    return found


def inspect_retirement(
    *,
    selections: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]] = (),
    allow_unavailable_toml: bool = False,
    launcher_was_live: bool = False,
    init_repair_original: Path | None = None,
) -> dict[str, Any]:
    """Read-only report. A missing file is absent; a link is not.

    A withdrawal may carry forward risk observed before the launcher moved.
    """
    parsed = _selections(selections)
    absent_repair_primary = None
    if init_repair_original is not None:
        roots = parsed["replacement_roots"]
        if evidence or parsed["vault"] or parsed["projects"] or parsed["retiring_launchers"] or len(roots) != 1:
            _fail("invalid-argument", "an init dependency check cannot authorize retirement")
        primary = str(Path(roots[0]) / LEGACY_LAUNCHER_RELATIVE)
        original = str(init_repair_original / LEGACY_LAUNCHER_RELATIVE)
        if _presence(primary) == "absent" and (original == primary or _presence(original) == "absent"):
            absent_repair_primary = primary
    if not any(parsed[key] for key in ("configs", "projects", "retiring_launchers", "replacement_roots")) and not evidence:
        return _blank()
    vault = parsed["vault"]
    if vault is not None or evidence:
        if vault is None:
            _fail("invalid-argument", "retirement evidence requires a private vault")
        vault = _files()["require_private_directory"](vault, darwin_acl=True)
        _overlap(vault, parsed)
    proofs, descriptor = _load_evidence(evidence, parsed, vault)
    retiring = _retiring_paths(parsed["retiring_launchers"])
    replacement_roots = tuple(map(Path, parsed["replacement_roots"]))
    # Unbound interpolation is a risk only when the planned work could withdraw a live launcher.
    live_replacement = launcher_was_live
    if not live_replacement:
        possible_launchers = set(parsed["retiring_launchers"])
        possible_launchers.update(str(root / LEGACY_LAUNCHER_RELATIVE) for root in replacement_roots)
        live_replacement = any(_presence(path) != "absent" for path in possible_launchers)
    items: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    unverified: list[dict[str, str]] = []
    for config in parsed["configs"]:
        raw = _inspect_path(config["path"], errors)
        if raw is None:
            continue
        try:
            items.extend(_classify_file(
                config["path"], config["role"], raw,
                None if config["project_local"] else _proof_for(proofs, str(config["path"])),
                retiring, errors, project_local=config["project_local"], observation=config["omp_observation"],
                codex_cwds=config["codex_cwds"], replacement_roots=replacement_roots,
                codex_environ=parsed["codex_environ"],
                live_replacement=live_replacement, vault=vault,
                absent_repair_primary=absent_repair_primary,
            ))
        except ContractError as error:
            if (
                allow_unavailable_toml and error.code == "toml-reader-unavailable"
                and not evidence and not retiring and not replacement_roots
            ):
                unverified.append({"path": str(config["path"]), "code": error.code, "reason": error.message})
                continue
            if error.code not in {"invalid-config", "launch-cwd-unproven", "launch-entry-unproven"}:
                raise
            details = error.details or {}
            errors.append({"path": str(config["path"]), "code": error.code, "reason": error.message,
                           **({"entry": details["entry"]} if error.code == "launch-entry-unproven" and "entry" in details else {})})
    for root in parsed["projects"]:
        agents = root / "AGENTS.md"
        raw = _inspect_path(agents, errors)
        if raw is None:
            continue
        items.extend(_classify_file(
            agents, "agents-fence", raw, _proof_for(proofs, str(agents)), retiring, errors,
            vault=vault,
        ))
    items.sort(key=lambda item: (item["path"], item["role"], item["entry"]))
    report = _blank("blocked" if errors else "reported")
    report.update(
        items=items,
        errors=errors,
        manual=_manual(parsed["projects"]),
        evidence_descriptor=descriptor,
        retiring_launchers=list(parsed["retiring_launchers"]),
        **({"replacement_roots": parsed["replacement_roots"]} if replacement_roots else {}),
    )
    if unverified:
        report["unverifiedConfigs"] = unverified
    return report


def _candidate(
    group: Sequence[Mapping[str, Any]], launchers: Sequence[str], replacement_roots: Sequence[str],
) -> dict[str, Any] | None:
    first = group[0]
    if any(any(item.get(key) != first.get(key) for key in (
        "action", "before", "desired", "mode", "backup_ref", "backup_copy", "codex_cwds",
        "producer_originals",
    )) for item in group[1:]):
        return None
    path = Path(str(first["path"]))
    observed = _file_stat(path)
    if observed is None:
        return None
    if f"{stat.S_IMODE(observed.st_mode):04o}" != first.get("mode"):
        _fail("state-conflict", "captured mode does not match the live file")
    if _snapshot(path) != first.get("before"):
        return None
    acl_digest = first.get("windows_acl_digest")
    if os.name == "nt":
        if not _is_sha256(acl_digest) or any(item.get("windows_acl_digest") != acl_digest for item in group):
            return None
        try:
            capture_windows_permissions(path, acl_digest)
        except (ContractError, OSError):
            return None
    identity = _stat_identity(observed)
    if _file_identity(path) != identity:
        return None
    entries = [{"role": item["role"], "entry": item["entry"]} for item in group]
    return {
        "id": _digest([first["path"], entries]),
        "kind": "graft-retire",
        "path": first["path"],
        "target": first["path"],
        "role": first["role"],
        "entry": first["entry"] if len(entries) == 1 else "multiple",
        "entries": entries,
        "format": "agents" if first["role"] == "agents-fence" else "toml" if path.suffix == ".toml" else "json",
        "action": first.get("action"),
        "decision": "remove",
        "classification": "dangling" if any(item["status"] == "dangling" for item in group) else "proven",
        "verification": first.get("verification"),
        "status": "dangling" if any(item["status"] == "dangling" for item in group) else "proven",
        "write_authority": True,
        "global_effect": any(item.get("global_effect") for item in group),
        "guidance": first.get("guidance"),
        "launcher": first.get("launcher"),
        "historical_mode": "unknown",
        "mode": first.get("mode"),
        "identity_before": identity,
        **({"windows_acl_digest": acl_digest} if os.name == "nt" else {}),
        **({"posix_owner": [observed.st_uid, observed.st_gid]} if os.name == "posix" else {}),
        **({"retiring_launchers": list(launchers)} if launchers else {}),
        **({"replacement_roots": list(replacement_roots)} if replacement_roots else {}),
        **({"codex_cwds": first["codex_cwds"]} if "codex_cwds" in first else {}),
        "before": first.get("before"),
        "desired": first.get("desired"),
        "recorded_after": first.get("recorded_after"),
        "backup_ref": first.get("backup_ref"),
        **({"backup_copy": first["backup_copy"]} if "backup_copy" in first else {}),
        **({key: first[key] for key in ("mcp_replacement", "fence_approval", "producer_originals") if key in first}),
        "evidence_kind": first.get("evidence_kind"),
        "evidence_paths": list(first.get("evidence_paths") or []),
        "reason": first.get("reason"),
        "body_policy": first.get("body_policy"),
        "at_risk": False,
    }


def render_candidates(report: Mapping[str, Any], *, purpose: str) -> dict[str, Any]:
    """Group an inspection. A drifted reread does not become a new authority."""
    if purpose not in _PURPOSES:
        _fail("invalid-argument", "retirement purpose is not recognized")
    if not isinstance(report, Mapping) or report.get("schema") != REPORT_SCHEMA or not isinstance(report.get("items"), list):
        _fail("invalid-argument", "retirement report is not recognized")
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for item in report["items"]:
        if isinstance(item, Mapping) and isinstance(item.get("path"), str):
            grouped.setdefault(item["path"], []).append(item)
    candidates = []
    preserved = []
    drifted = False
    drifted_items: list[Mapping[str, Any]] = []
    for group in grouped.values():
        writable = [item for item in group if item.get("write_authority") is True]
        unchanged = [item for item in group if item.get("write_authority") is not True]
        if not writable or (unchanged and (
            writable[0].get("action") == "remove-file" or any(item.get("at_risk") for item in unchanged)
        )):
            preserved.extend(group)
            continue
        preserved.extend(unchanged)
        candidate = _candidate(writable, report.get("retiring_launchers") or [], report.get("replacement_roots") or [])
        if candidate is None:
            drifted = True
            preserved.extend(writable)
            drifted_items.extend(writable)
            continue
        candidates.append(candidate)
    errors = list(report.get("errors") or [])
    blocked = [item for item in report["items"] if isinstance(item, Mapping) and item.get("at_risk")]
    blocked.extend(drifted_items)
    for error in errors:
        if isinstance(error, Mapping):
            blocked.append({
                "path": error.get("path"),
                "target": error.get("path"),
                **({"entry": error["entry"], "launcher": None} if "entry" in error else {}),
                "status": "blocked",
                "classification": "blocked",
                "verification": "unproven",
                "at_risk": True,
                "write_authority": False,
                "reason": error.get("reason"),
                "guidance": "Do not delete this entry by name.",
                "global_effect": False,
            })
    unsafe = drifted or bool(errors) or report.get("status") == "blocked"
    at_risk = any(isinstance(item, Mapping) and item.get("at_risk") for item in report.get("items", []))
    stop = (purpose in {"reset", "upgrade"} and at_risk) or (purpose in _EXECUTABLE and unsafe)
    if stop and not blocked:
        blocked.append({
            "path": None,
            "status": "blocked",
            "verification": "unproven",
            "at_risk": True,
            "write_authority": False,
            "reason": "A selected path could not be inspected safely.",
            "guidance": "Do not delete this entry by name.",
        })
    if stop and any(error.get("code") == windows_permissions.WINDOWS_STAGE_PRIVACY_CODE for error in errors):
        reason = windows_permissions.WINDOWS_STAGE_PRIVACY_REASON
    elif purpose in {"reset", "upgrade"} and at_risk and stop:
        reason = "An unproven entry points at a retiring or missing launcher."
    elif drifted and stop:
        reason = "The inspected file changed before a candidate was sealed."
    elif stop:
        reason = "A selected path could not be inspected safely."
    else:
        reason = None
    return {
        "purpose": purpose,
        "schema": REPORT_SCHEMA,
        "candidates": candidates,
        "preserved": preserved,
        "blocked": blocked,
        "global_effects": sorted({item["path"] for item in report["items"] if isinstance(item, Mapping) and item.get("global_effect")}),
        "stop": stop,
        "stop_reason": reason,
        "manual": list(report.get("manual") or []),
        "proof_gap": report.get("proof_gap"),
        "errors": errors,
    }


def render_candidate_bytes(
    raw: bytes, candidate: Mapping[str, Any], *, vault: Path | None = None,
) -> bytes:
    """Render a selective edit from live bytes and its verified retained original."""
    if not isinstance(raw, (bytes, bytearray)) or not candidate.get("write_authority"):
        _fail("ownership-conflict", "retirement rendering requires write authority")
    if candidate.get("action") == "remove-file":
        _fail("unsupported-operation", "a created file is removed, not rewritten empty")
    if (candidate.get("before") or {}).get("checksum") != _sha(bytes(raw)):
        _fail("state-conflict", "live bytes differ from the captured candidate")
    raw = bytes(raw)
    original = None
    if candidate.get("backup_ref") is not None:
        original = _read_proof_backup(candidate, Path(candidate["path"]), vault)
    if _host_role(candidate) == "agents-fence":
        source = candidate.get("fence_approval")
        base = original if source is None or original is None else _signed_fence_body(
            original, candidate["path"], source, vault=vault,
        )
        edit = _retire_fence(base, raw, require_change=True)
        rendered = None if edit is None or edit[1] else edit[0]
        if rendered is None and source is None and candidate.get("evidence_kind") == "manifest-deployment":
            rendered = _archived_fence_prefix(raw, original)
        if (
            rendered is None
            or candidate.get("entries") != [{"role": "agents-fence", "entry": "graft-fence"}]
        ):
            _fail("ownership-conflict", "retirement has no attributable fence")
    elif original is None:
        _fail("ownership-conflict", "retirement requires a retained original")
    else:
        rendered = _retired_from_candidate(original, raw, candidate, vault=vault)
    if (candidate.get("desired") or {}).get("checksum") != _sha(rendered):
        _fail("unsupported-operation", "removal would not preserve the retained original bytes")
    return rendered


def retirement_file_bytes(*, report: Mapping[str, Any], purpose: str, target: str, before: bytes) -> bytes:
    """Render an attributable edit from the report and its verified evidence.

    ``before`` is the live file, not a caller-supplied backup.
    """
    if purpose not in _EXECUTABLE:
        _fail("invalid-argument", "retirement rendering is not executable for this purpose")
    if not isinstance(before, (bytes, bytearray)):
        _fail("invalid-argument", "retirement rendering requires live bytes")
    view = render_candidates(report, purpose=purpose)
    candidate = next((item for item in view["candidates"] if item.get("path") == target), None)
    if candidate is None:
        _fail("ownership-conflict", "a target has an entry without write authority")
    return render_candidate_bytes(before, candidate)


def _expected_file(expected: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    state = _state({"type": expected.get("type"), "checksum": expected.get("checksum")})
    mode = expected.get("mode")
    if (
        state is None or state["type"] != "file"
        or not isinstance(mode, str) or len(mode) != 4 or any(char not in "01234567" for char in mode)
    ):
        _fail("invalid-argument", "expected retirement state must include type, checksum, and mode")
    return state, mode


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samestat(left.lstat(), right.lstat())
    except OSError:
        return False


def _is_posix_owner(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(type(item) is int and item >= 0 for item in value)


def _require_posix_owner(value: Any) -> list[int]:
    if not _is_posix_owner(value):
        _fail("posix-ownership-unrecorded", "retirement requires the original POSIX owner and group")
    return value


def backup_candidate(
    candidate: Mapping[str, Any], *, destination: Path, vault: Path,
) -> dict[str, Any]:
    """Keep original bytes separate from the original's private ACL proof."""
    files = _files()
    target = _as_path(candidate.get("path"), "target")
    state = candidate["before"]
    mode = candidate["mode"]
    observed = _candidate_stat(candidate, target)
    if _snapshot(target) != state or f"{stat.S_IMODE(observed.st_mode):04o}" != mode:
        _fail("state-conflict", "captured bytes or mode changed since planning")
    raw = None
    if os.name == "nt":
        destination = _private_permissions_path(destination, vault)
        raw = capture_windows_permissions(target, candidate.get("windows_acl_digest"))
    elif os.name == "posix":
        owner = _require_posix_owner(candidate.get("posix_owner"))
        if owner != [observed.st_uid, observed.st_gid]:
            _fail("state-conflict", "captured owner or group changed since planning")
        if sys.platform.startswith("linux"):
            from sbtd_migration_files import _require_plain_linux_file_acl

            _require_plain_linux_file_acl(target, observed)
        files["preflight_posix_permissions"](target, tuple(owner), int(mode, 8), **_native_file_write_options({}))
    _candidate_stat(candidate, target)
    backup = files["backup_reference"](
        {"path": str(target), "state": state}, destination, private_root=vault, darwin_acl=True,
    )
    _assert_backup(backup, state, mode, vault, target)
    if raw is not None:
        retain_windows_permissions(
            destination.with_name(destination.name + ".windows-acl"),
            raw, candidate["windows_acl_digest"], private_root=vault,
        )
    return backup


def _target_scope(target: Path, scope: Path, vault: Path) -> None:
    if (
        target == scope or not target.is_relative_to(scope)
        or _walk(scope) != "other" or not scope.is_dir() or _alias(scope)
        or any(part in {".", ".."} for part in target.parts)
    ):
        _fail("scope-violation", "retirement target is outside its canonical scope")
    if target.is_relative_to(vault) or vault.is_relative_to(target):
        _fail("scope-conflict", "the retirement target overlaps the private vault")


def _candidate_binding(
    candidate: Mapping[str, Any], target: Path, scope: Path, vault: Path,
    expected: Mapping[str, Any], receipt: Path, backup_path: Path | None, plan_id: str,
) -> dict[str, Any]:
    if candidate.get("write_authority") is not True or candidate.get("target") not in {None, candidate.get("path")}:
        _fail("ownership-conflict", "retirement apply requires write authority")
    _target_scope(target, scope, vault)
    state, mode = _expected_file(expected)
    if candidate.get("before") != state or candidate.get("mode") != mode:
        _fail("state-conflict", "expected state does not match the captured candidate")
    acl_digest = expected.get("windows_acl_digest")
    if os.name == "nt":
        _require_windows_digest(acl_digest)
        if candidate.get("windows_acl_digest") != acl_digest:
            _fail("state-conflict", "expected Windows ACL does not match the captured candidate")
    owner = None
    if os.name == "posix":
        owner = _require_posix_owner(candidate.get("posix_owner"))
        if "posix_owner" in expected and not _same_value(expected["posix_owner"], owner):
            _fail("state-conflict", "expected POSIX owner or group does not match the candidate")
    provenance = expected.get("darwin_provenance")
    if "darwin_provenance" in expected and (
        sys.platform != "darwin" or provenance is not None and not _is_sha256(provenance)
    ):
        _fail("tree-permissions-unproven", "retirement has invalid Darwin file metadata")
    action = candidate.get("action")
    if action not in {"remove-file", "edit"}:
        _fail("unsupported-operation", "retirement candidate action is not recognized")
    desired = _state(candidate.get("desired"))
    if desired is None or desired == state or desired["type"] != ("absent" if action == "remove-file" else "file"):
        _fail("binding-violation", "retirement desired state does not match its action")
    if not _is_sha256(plan_id):
        _fail("binding-violation", "retirement requires a sealed plan identifier")
    if backup_path is None:
        suffix = _digest([plan_id, str(target), state, mode, acl_digest])[:32]
        backup_path = vault / f"retirement-backup-{suffix}"
    backup_path = _as_path(backup_path, "backup")
    if backup_path == vault or not backup_path.is_relative_to(vault):
        _fail("scope-conflict", "retirement backup is outside the private vault")
    return {
        "plan_id": plan_id,
        "candidate_id": candidate["id"],
        "candidate_digest": _digest(dict(candidate)),
        "scope": str(scope),
        "target": str(target),
        "receipt_path": str(receipt),
        "before": state,
        "mode_before": mode,
        "after": desired,
        "mode_after": None if action == "remove-file" else mode,
        "historical_mode": "unknown",
        "mode_scope": "lstat-imode",
        **({
            "windows_acl_digest": acl_digest,
            "windows_acl_digest_after": None if action == "remove-file" else acl_digest,
        } if os.name == "nt" else {}),
        **({
            "posix_owner": owner,
            "posix_owner_after": None if action == "remove-file" else owner,
        } if owner is not None else {}),
        **({"darwin_provenance": provenance} if "darwin_provenance" in expected else {}),
        **({"linux_plain_file_acl": True} if sys.platform.startswith("linux") else {}),
        "backup_ref": {"path": str(backup_path), "state": state},
        "action": action,
    }


def _intent_path(receipt: Path) -> Path:
    return receipt.with_name(receipt.name + ".intent")


def _optional_document(path: Path, vault: Path) -> dict[str, Any] | None:
    if path == vault or not path.is_relative_to(vault):
        _fail("scope-conflict", "retirement journal is outside the private vault")
    kind = _walk(path)
    if kind not in {"file", "absent"} or _alias(path):
        _fail("scope-conflict", "retirement journal is not a canonical file inside the vault")
    if kind == "absent":
        return None
    if os.name == "posix":
        if sys.platform != "darwin":
            _private_parents(path, vault)
        info = path.lstat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
            _fail("privacy-unproven", "retirement journal cannot be written by other users")
    document = _evidence_document(path, vault)
    if not isinstance(document, dict):
        _fail("binding-violation", "retirement journal is not a sealed document")
    return document


def _file_stat(path: Path, *, canonical: bool = True) -> os.stat_result | None:
    if _walk(path) != "file":
        return None
    try:
        info = path.lstat()
        if canonical:
            physical = os.path.realpath(path)
            spelling = os.path.normpath(os.fspath(path))
            if physical != spelling and not (
                os.name == "nt"
                and os.path.normcase(physical) == os.path.normcase(spelling)
                and os.path.samestat(info, os.lstat(physical))
            ):
                return None
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or _is_reparse(info) or info.st_nlink != 1 or not info.st_ino:
        return None
    return info


def _stat_identity(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]


def _file_identity(path: Path) -> list[int] | None:
    info = _file_stat(path)
    return None if info is None else _stat_identity(info)


def _candidate_stat(candidate: Mapping[str, Any], target: Path) -> os.stat_result:
    observed = _file_stat(target)
    if observed is None or not _same_value(candidate.get("identity_before"), _stat_identity(observed)):
        _fail("state-conflict", "captured file identity changed before retirement")
    return observed


def _publication_guard(
    target: Path, observed: os.stat_result | None, mode: str | None, acl_digest: str | None,
) -> dict[str, Any]:
    if observed is None or f"{stat.S_IMODE(observed.st_mode):04o}" != mode:
        _fail("state-conflict", "the publication target does not match the recorded mode")
    if os.name == "nt":
        native_identity = windows_permissions.file_identity(target)
        if _file_identity(target) != _stat_identity(observed):
            _fail("state-conflict", "the publication target changed while capturing its Windows file identity")
        return {
            "expected_windows_identity": native_identity,
            "expected_windows_digest": acl_digest,
            "expected_windows_mode": stat.S_IMODE(observed.st_mode),
        }
    return {"expected_posix_identity": observed}


def _record(document: Mapping[str, Any], key: str) -> dict[str, Any]:
    return {"schema_version": 1, "payload": document, key: _digest(document)}


def _completion_body(intent: Mapping[str, Any], identity_after: str | list[int] | None = None) -> dict[str, Any]:
    return {
        "schema": RECEIPT_SCHEMA,
        **intent["transition"],
        "intent_id": _digest(intent),
        **({"windows_identity_after": identity_after} if isinstance(identity_after, str) else {}),
        **({"posix_identity_after": identity_after} if isinstance(identity_after, list) else {}),
        "writes": 1,
    }


def _is_windows_commit_identity(identity: Any) -> bool:
    return isinstance(identity, str) and re.fullmatch(r"[0-9a-f]{48}", identity) is not None


def _committed_retirement(
    intent: Mapping[str, Any], observation: os.stat_result | str, receipt: Path, vault: Path,
    save: Callable[..., Any],
) -> dict[str, Any]:
    if os.name == "nt" and _is_windows_commit_identity(observation):
        identity = observation
    elif os.name == "posix" and isinstance(observation, os.stat_result) and observation.st_ino:
        if not stat.S_ISREG(observation.st_mode):
            _fail("state-conflict", "retirement publication did not produce a regular file")
        identity = [observation.st_dev, observation.st_ino]
    else:
        _fail("state-conflict", "retirement publication lacks its verified object identity")
    return _save_retirement_completion(_completion_body(intent, identity), receipt, vault, save)


def _save_retirement_completion(
    body: Mapping[str, Any], receipt: Path, vault: Path, save: Callable[..., Any],
) -> dict[str, Any]:
    document = _record(body, "receipt_id")
    try:
        save(receipt, document, private_root=vault, darwin_acl=True)
    except (ContractError, OSError):
        pass
    try:
        if _same_value(_optional_document(receipt, vault), document):
            return _apply_row(body, receipt, writes=1, result="retired")
    except (ContractError, OSError):
        pass
    # The private cumulative receipt can retain this measured transition.
    return _apply_row(body, None, writes=1, result="retired", completion=document)


def _journal(
    receipt: Path, vault: Path, embedded: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    if sys.platform == "darwin":
        _files()["require_private_directory"](vault, darwin_acl=True)
    intended = _optional_document(_intent_path(receipt), vault)
    intent = None
    if intended is not None:
        intent = _sealed(intended, "intent_id")
        if (
            set(intent) != {"schema", "transition", "identity_before"}
            or intent["schema"] != _INTENT_SCHEMA
            or not isinstance(intent["transition"], dict)
            or intent["transition"].get("receipt_path") != str(receipt)
            or not isinstance(intent["identity_before"], list)
            or len(intent["identity_before"]) != 4
            or any(type(value) is not int for value in intent["identity_before"])
        ):
            _fail("binding-violation", "retirement intent is not bound to this receipt")
    saved = _optional_document(receipt, vault)
    if saved is not None and embedded is not None and not _same_value(saved, embedded):
        _fail("binding-violation", "saved retirement receipt differs from its recorded completion")
    document = saved if saved is not None else embedded
    if document is None:
        return intent, None, False
    completed = _sealed(document, "receipt_id")
    windows_identity = completed.get("windows_identity_after")
    posix_identity = completed.get("posix_identity_after")
    if (
        completed.get("schema") != RECEIPT_SCHEMA
        or type(completed.get("writes")) is not int or completed["writes"] != 1
        or ("windows_identity_after" in completed and (
            os.name != "nt" or intent is None or completed.get("action") != "edit"
            or not _is_windows_commit_identity(windows_identity)
        ))
        or ("posix_identity_after" in completed and (
            os.name != "posix" or intent is None or completed.get("action") != "edit"
            or not isinstance(posix_identity, list) or len(posix_identity) != 2
            or any(type(value) is not int for value in posix_identity) or not posix_identity[1]
        ))
        or (intent is not None and not _same_value(completed, _completion_body(intent, windows_identity or posix_identity)))
        or (intent is None and (embedded is not None or "plan_id" in completed or "intent_id" in completed))
    ):
        _fail("binding-violation", "retirement receipt does not bind an executed transition")
    return intent, completed, saved is not None


def _retirement_backup_paths(binding: Mapping[str, Any]) -> tuple[Path, ...]:
    backup = Path(binding["backup_ref"]["path"])
    return (backup, backup.with_name(backup.name + ".windows-acl")) if os.name == "nt" else (backup,)


def _retirement_guards(
    intent: Mapping[str, Any], receipt: Path, vault: Path,
    get_measured: Callable[[], Mapping[str, Any] | None],
    *, backup_identities: tuple[list[int] | None, ...] | None = None,
    publishing_receipt: bool = False,
) -> dict[str, Any]:
    """Bind the rollback evidence before commit and through held original disposal."""
    from sbtd_migration_files import _hold_private_windows_evidence, require_private_directory

    binding = intent["transition"]
    target = Path(binding["target"])
    backup_paths = _retirement_backup_paths(binding)
    proof_paths = (_intent_path(receipt), *backup_paths)
    if backup_identities is None:
        backup_identities = tuple(_file_identity(path) for path in backup_paths)
    proof_identities = (_file_identity(proof_paths[0]), *backup_identities)

    @contextmanager
    def hold(completion: Mapping[str, Any] | None) -> Iterator[Callable[[], None]]:
        paths, identities = proof_paths, proof_identities
        if completion is not None:
            observed = _file_identity(receipt)
            if observed is None:
                _fail("retirement-interrupted", "the original cannot be disposed without a durable completion")
            paths += (receipt,)
            identities += (observed,)
        native = (
            _hold_private_windows_evidence(vault, paths, publishing_receipt=publishing_receipt)
            if os.name == "nt" else nullcontext()
        )
        with native as recheck_native:
            require_private_directory(vault, darwin_acl=True)
            _private_parents(backup_paths[0], vault)
            _verified_backup(binding, vault, target)
            current, completed, _saved = _journal(receipt, vault)
            if not _same_value(current, intent) or not _same_value(completed, completion):
                _fail("binding-violation", "the retirement journal changed before publication or original disposal")

            def recheck() -> None:
                if recheck_native is None:
                    require_private_directory(vault, darwin_acl=True)
                    _private_parents(backup_paths[0], vault)
                    _private_parents(proof_paths[0], vault)
                if any(value is None for value in identities) or tuple(_file_identity(path) for path in paths) != identities:
                    _fail("state-conflict", "retirement intent, backup or completion changed during final proof")
                if recheck_native is not None:
                    recheck_native()

            yield recheck

    def before_cutover() -> None:
        with hold(None) as recheck:
            recheck()

    def before_dispose():
        measured = get_measured()
        if measured is None:
            _fail("retirement-interrupted", "the original cannot be disposed without a measured completion")
        return hold(measured["completion_body"])

    return {"before_cutover": before_cutover, "before_dispose": before_dispose}


def _original_matches(target: Path, binding: Mapping[str, Any], identity: list[int] | None) -> bool:
    try:
        observed = _file_stat(target)
        if observed is None or identity != _stat_identity(observed):
            return False
        if _snapshot(target) != binding["before"] or f"{stat.S_IMODE(observed.st_mode):04o}" != binding["mode_before"]:
            return False
        if os.name == "posix" and not _same_value(binding.get("posix_owner"), [observed.st_uid, observed.st_gid]):
            return False
        if os.name == "nt":
            capture_windows_permissions(target, binding["windows_acl_digest"])
        if not _native_file_metadata_matches(target, binding["before"], binding):
            return False
        return _file_identity(target) == identity
    except (ContractError, OSError):
        return False


def _interrupted(receipt: Path) -> None:
    raise ContractError(
        "retirement-interrupted",
        "retirement intent has no proven completion and the original cannot be verified; preserve the target and backup",
        exit_code=3, details={"writes": None, "retirement_intent": str(_intent_path(receipt))},
    )


def _outcome(
    target: Path, receipt: Path, vault: Path, binding: Mapping[str, Any],
    intent: Mapping[str, Any] | None, completed: Mapping[str, Any] | None, saved: bool,
) -> dict[str, Any] | None:
    if intent is not None and not _same_value(intent["transition"], binding):
        _fail("binding-violation", "retirement intent does not match the sealed plan resource")
    if completed is not None and intent is None:
        _fail("binding-violation", "retirement receipt has no intent bound to the sealed plan")
    if completed is not None:
        if not _matches_after(target, completed):
            _fail("state-conflict", "an existing retirement receipt does not match the live target")
        _verified_backup(completed, vault, target)
        return _apply_row(
            completed, receipt if saved else None, writes=0, result="skipped-complete",
            completion=None if saved else _record(completed, "receipt_id"),
        )
    if intent is None:
        return None
    if not _original_matches(target, binding, intent["identity_before"]):
        _interrupted(receipt)
    _verified_backup(binding, vault, target)
    return {"result": "retryable-before", "writes": 0}


def reconcile_candidate(
    candidate: Mapping[str, Any],
    *,
    scope: Path,
    vault: Path,
    expected: Mapping[str, Any],
    receipt_path: Path,
    backup_path: Path | None,
    plan_id: str,
    retirement_completion: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Observe a confirmed plan's journal without adopting a matching user edit.

    An embedded completion must come from an authenticated cumulative receipt.
    """
    vault = _files()["require_private_directory"](vault, darwin_acl=True)
    target = _as_path(candidate.get("path"), "target")
    receipt = _as_path(receipt_path, "receipt")
    binding = _candidate_binding(candidate, target, _as_path(scope, "scope"), vault, expected, receipt, backup_path, plan_id)
    return _outcome(target, receipt, vault, binding, *_journal(receipt, vault, retirement_completion))



def apply_candidate(
    candidate: Mapping[str, Any],
    *,
    scope: Path,
    vault: Path,
    expected: Mapping[str, Any],
    receipt_path: Path,
    backup_path: Path | None = None,
    plan_id: str,
) -> dict[str, Any]:
    """Retire one resource from a caller-validated plan behind an immutable intent."""
    files = _files()
    scope = _as_path(scope, "scope")
    vault = files["require_private_directory"](vault, darwin_acl=True)
    target = _as_path(candidate.get("path"), "target")
    receipt = _as_path(receipt_path, "receipt")
    binding = _candidate_binding(candidate, target, scope, vault, expected, receipt, backup_path, plan_id)
    intent, completed, saved = _journal(receipt, vault)
    outcome = _outcome(target, receipt, vault, binding, intent, completed, saved)
    if outcome is not None and outcome["result"] == "skipped-complete":
        return outcome

    observed = _candidate_stat(candidate, target)
    identity = _stat_identity(observed)
    if (
        (intent is not None and intent["identity_before"] != identity)
        or f"{stat.S_IMODE(observed.st_mode):04o}" != binding["mode_before"]
        or not _original_matches(target, binding, identity)
    ):
        _fail("state-conflict", "captured bytes or mode changed since planning")
    if intent is None:
        _private_parents(receipt, vault)
    metadata_options = _native_file_write_options(binding)
    if intent is None and backup_path is None:
        backup_candidate(candidate, destination=Path(binding["backup_ref"]["path"]), vault=vault)
    if metadata_options or os.name == "posix" and binding["action"] == "remove-file" and (
        intent is not None or backup_path is not None
    ):
        files["preflight_posix_permissions"](
            target, tuple(binding["posix_owner"]), int(binding["mode_before"], 8), **metadata_options,
        )
    original_proof = tuple(_file_identity(path) for path in _retirement_backup_paths(binding))
    intent_path = _intent_path(receipt)
    retained = _verified_backup(binding, vault, target)
    action, state, mode = (binding[key] for key in ("action", "before", "mode_before"))
    rendered = None if action == "remove-file" else render_candidate_bytes(files["read_file"](target, state), candidate, vault=vault)
    if intent is None:
        intent = {"schema": _INTENT_SCHEMA, "transition": binding, "identity_before": identity}
        intent_document = _record(intent, "intent_id")
        files["save_document"](intent_path, intent_document, private_root=vault, darwin_acl=True)
        if not _same_value(_evidence_document(intent_path, vault), intent_document):
            _fail("binding-violation", "saved retirement intent differs from the sealed transition")

    measured = None

    def on_commit(observation: os.stat_result | str) -> None:
        nonlocal measured
        measured = _committed_retirement(intent, observation, receipt, vault, files["save_document"])

    def on_withdrawal() -> None:
        nonlocal measured
        measured = _save_retirement_completion(_completion_body(intent), receipt, vault, files["save_document"])

    try:
        retirement_guards = _retirement_guards(intent, receipt, vault, lambda: measured, backup_identities=original_proof)
        if not _original_matches(target, binding, identity):
            _interrupted(receipt)
        native_options = _publication_guard(target, observed, mode, binding.get("windows_acl_digest"))
        if os.name == "nt" and action == "edit":
            native_options.update(
                windows_permissions=retained, windows_mode=int(mode, 8), on_commit=on_commit,
            )
        elif os.name == "posix" and action == "edit":
            native_options.update(posix_owner=tuple(binding["posix_owner"]), on_commit=on_commit)
        if metadata_options:
            native_options.update(metadata_options)
        native_options.update(retirement_guards)
        if action == "remove-file":
            files["remove_reference"](target, state, scope=scope, on_commit=on_withdrawal, **native_options)
        else:
            files["write_file"](target, rendered, state, scope=scope, **native_options)
        if measured is None:
            _fail("retirement-interrupted", "retirement has no native publication witness")
        if not _matches_after(target, measured["completion_body"]):
            _fail("state-conflict", "retirement did not preserve its intended bytes and permissions")
    except (ContractError, OSError) as error:
        if measured is not None:
            details = {**(getattr(error, "details", None) or {}), "writes": 1, "retirement_outcome": measured}
            if isinstance(error, ContractError):
                error.details = details
                raise
            raise ContractError("operation-failed", "retirement publication succeeded but cleanup failed",
                                exit_code=3, details=details) from error
        writes = 0 if _original_matches(target, binding, identity) else None
        details = {**(getattr(error, "details", None) or {}), "writes": writes, "retirement_intent": str(_intent_path(receipt))}
        if isinstance(error, ContractError):
            error.details = details
            raise
        raise ContractError("operation-failed", "retirement could not prove its outcome", exit_code=3, details=details) from error

    return measured


def _assert_backup(backup: Any, state: Any, mode: str | None, vault: Path, target: Path) -> None:
    if (
        _state(state) is None or state["type"] != "file"
        or not isinstance(backup, dict) or set(backup) != {"path", "state"}
        or backup["state"] != state
    ):
        _fail("binding-violation", "retained original state does not match the recorded before state")
    path = _as_path(backup.get("path"), "backup")
    _contained(path, vault)
    if _same_file(path, target):
        _fail("unsafe-path", "a retained original is a link to the live target")
    if _snapshot(path, vault=vault) != state:
        _fail("backup-conflict", "retained original bytes differ from the recorded state")
    if mode is not None and _mode(path) != mode:
        _fail("state-conflict", "retained original mode differs from the recorded mode")


def _native_file_write_options(binding: Mapping[str, Any]) -> dict[str, Any]:
    if sys.platform.startswith("linux"):
        return {"require_plain_linux_acl": True}
    if "darwin_provenance" not in binding:
        return {}
    return {"expected_darwin_provenance": (binding["darwin_provenance"],)}


def _native_file_metadata_matches(path: Path, state: Mapping[str, Any], binding: Mapping[str, Any]) -> bool:
    if sys.platform.startswith("linux"):
        from sbtd_migration_files import _require_plain_linux_file_acl

        _require_plain_linux_file_acl(path)
    if "darwin_provenance" not in binding:
        return True
    from sbtd_migration_files import _snapshot_darwin_file_provenance

    return _snapshot_darwin_file_provenance(path, state) == binding["darwin_provenance"]


def _verified_backup(payload: Mapping[str, Any], vault: Path, target: Path) -> bytes | None:
    backup = payload.get("backup_ref")
    _assert_backup(backup, payload.get("before"), payload.get("mode_before"), vault, target)
    if not _native_file_metadata_matches(Path(backup["path"]), payload["before"], payload):
        _fail("backup-conflict", "retained original Darwin metadata differs from the sealed plan")
    if os.name == "nt":
        return retained_windows_permissions(backup, payload.get("windows_acl_digest"), vault=vault)
    return None


def _matches_after(target: Path, payload: Mapping[str, Any]) -> bool:
    after = _state(payload.get("after"))
    if after is None:
        return False
    acl_digest = payload.get("windows_acl_digest")
    if os.name == "nt" and (
        not _is_sha256(acl_digest)
        or "windows_acl_digest_after" not in payload
        or payload["windows_acl_digest_after"] != (None if after["type"] == "absent" else acl_digest)
        or payload.get("mode_after") != (None if after["type"] == "absent" else payload.get("mode_before"))
    ):
        return False
    if os.name == "posix" and (
        not _is_posix_owner(payload.get("posix_owner"))
        or "posix_owner_after" not in payload
        or not _same_value(payload["posix_owner_after"], None if after["type"] == "absent" else payload["posix_owner"])
    ):
        return False
    if after["type"] == "absent":
        return _walk(target) == "absent" and not _alias(target) and payload.get("mode_after") is None
    observed = _file_stat(target)
    if (
        observed is None or _snapshot(target) != after
        or f"{stat.S_IMODE(observed.st_mode):04o}" != payload.get("mode_after")
        or (os.name == "posix" and payload["posix_owner_after"] != [observed.st_uid, observed.st_gid])
    ):
        return False
    if os.name == "nt":
        identity = payload.get("windows_identity_after")
        if identity is not None and windows_permissions.file_identity(target) != identity:
            return False
        capture_windows_permissions(target, acl_digest)
    elif "posix_identity_after" in payload and [observed.st_dev, observed.st_ino] != payload["posix_identity_after"]:
        return False
    return _native_file_metadata_matches(target, after, payload) and _stat_identity(observed) == _file_identity(target)


def _apply_row(
    payload: Mapping[str, Any], receipt: Path | None, *, writes: int, result: str,
    completion: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "result": result,
        "writes": writes,
        "receipt_path": None if receipt is None else str(receipt),
        **({"retirement_completion": completion} if completion is not None else {}),
        **({key: payload[key] for key in ("windows_identity_after", "posix_identity_after") if key in payload}),
        "completion_body": payload,
        "target": payload["target"],
        "before": payload.get("before"),
        "after": payload.get("after"),
        "mode_before": payload.get("mode_before"),
        "mode_after": payload.get("mode_after"),
        **({key: payload[key] for key in ("windows_acl_digest", "windows_acl_digest_after")} if os.name == "nt" else {}),
        **({key: payload[key] for key in ("posix_owner", "posix_owner_after")} if os.name == "posix" else {}),
        "backup_ref": payload.get("backup_ref"),
        "historical_mode": "unknown",
        "mode_scope": "lstat-imode",
    }


def restore_candidate(
    receipt_path: Path,
    *,
    scope: Path,
    vault: Path,
    expected: Mapping[str, Any],
    target: Path,
    plan_id: str | None = None,
    backup_path: Path | None = None,
    retirement_completion: Mapping[str, Any] | None = None,
    before_publish: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Restore only after the backup matches the receipt, and only that target."""
    files = _files()
    vault = files["require_private_directory"](vault, darwin_acl=True)
    scope = _as_path(scope, "scope")
    receipt = _as_path(receipt_path, "receipt")
    allowed = _as_path(target, "target")
    _target_scope(allowed, scope, vault)
    if retirement_completion is not None and plan_id is None:
        _fail("binding-violation", "embedded retirement completion requires a sealed plan")
    intent, payload, _saved = _journal(receipt, vault, retirement_completion)
    if payload is None:
        if intent is not None:
            _interrupted(receipt)
        _fail("scope-conflict", "retirement receipt must be a regular file inside the vault")
    backup = payload.get("backup_ref")
    if (
        payload.get("target") != str(allowed)
        or (intent is not None and payload.get("scope") != str(scope))
        or (plan_id is not None and payload.get("plan_id") != plan_id)
        or (backup_path is not None and (not isinstance(backup, dict) or backup.get("path") != str(backup_path)))
    ):
        _fail("binding-violation", "retirement receipt is not bound to the allowed resource")
    if sys.platform.startswith("linux") and payload.get("linux_plain_file_acl") is not True:
        _fail("linux-file-acl-unproven", "retirement recovery requires a proven plain Linux file ACL")
    if not isinstance(payload.get("mode_before"), str):
        _fail("state-conflict", "retirement recovery has no recorded mode")
    owner = _require_posix_owner(payload.get("posix_owner")) if os.name == "posix" else None
    after = payload.get("after")
    if (
        not isinstance(after, dict)
        or set(after) - {"type", "checksum"}
        or expected.get("type") != after.get("type")
        or expected.get("checksum") != after.get("checksum")
        or expected.get("mode") != payload.get("mode_after")
        or (os.name == "nt" and expected.get("windows_acl_digest") != payload.get("windows_acl_digest_after"))
        or (owner is not None and "posix_owner" in expected and not _same_value(expected["posix_owner"], owner))
        or _native_file_write_options(expected) != _native_file_write_options(payload)
    ):
        _fail("state-conflict", "restore expected state does not match the receipt")
    native_options = {}
    if after.get("type") == "file":
        native_options = _publication_guard(
            allowed, _file_stat(allowed), payload["mode_after"], payload.get("windows_acl_digest_after"),
        )
    if not _matches_after(allowed, payload):
        _fail("state-conflict", "the current target differs from the recorded post-retirement state")
    retained = _verified_backup(payload, vault, allowed)
    mode = int(payload["mode_before"], 8)
    if os.name == "nt":
        native_options.update(windows_permissions=retained, windows_mode=mode)
    elif owner is not None:
        native_options.update(posix_mode=mode, posix_owner=tuple(owner))
    metadata_options = _native_file_write_options(payload)
    native_options.update(metadata_options)
    original = files["read_file"](Path(payload["backup_ref"]["path"]), payload["before"], darwin_private_root=vault)

    def recheck_rollback_authority() -> None:
        if before_publish is not None:
            before_publish()
        _verified_backup(payload, vault, allowed)
        current, completed, saved = _journal(receipt, vault, retirement_completion)
        if not _same_value(current, intent) or not _same_value(completed, payload) or saved != _saved:
            _fail("binding-violation", "the retirement journal changed before rollback")

    native_options["before_publish"] = recheck_rollback_authority
    files["write_file"](allowed, original, after, scope=scope, **native_options)
    if os.name == "nt":
        capture_windows_permissions(allowed, payload["windows_acl_digest"])
    restored = _snapshot(allowed)
    restored_mode = _mode(allowed)
    if owner is not None:
        observed = _file_stat(allowed)
        if observed is None or [observed.st_uid, observed.st_gid] != owner:
            _fail("state-conflict", "restored owner or group differs from the retained original")
    if restored != payload["before"] or restored_mode != payload["mode_before"] or not _native_file_metadata_matches(
        allowed, payload["before"], payload,
    ):
        _fail("state-conflict", "restored bytes or mode differ from the retained original")
    return {
        "result": "restored",
        "target": str(allowed),
        "before": payload.get("before"),
        "after": restored,
        "mode_before": payload["mode_before"],
        "mode_after": restored_mode,
        **({"windows_acl_digest": payload["windows_acl_digest_after"],
            "windows_acl_digest_after": payload["windows_acl_digest"]} if os.name == "nt" else {}),
        **({"posix_owner": payload["posix_owner_after"], "posix_owner_after": owner} if owner is not None else {}),
        "historical_mode": "unknown",
        "mode_scope": "lstat-imode",
    }


def merge_reports(reports: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Collapse identical item ids. Disagreement fails closed."""
    if not reports:
        return _blank()
    merged = _blank("reported")
    seen: dict[str, Mapping[str, Any]] = {}
    manual: dict[bytes, Mapping[str, Any]] = {}
    descriptors = []
    for report in reports:
        if not isinstance(report, Mapping) or report.get("schema") != REPORT_SCHEMA:
            _fail("invalid-argument", "retirement report is not recognized")
        if report.get("status") == "blocked":
            merged["status"] = "blocked"
        for item in report.get("items", []):
            if not isinstance(item, Mapping) or not isinstance(item.get("id"), str):
                _fail("invalid-argument", "retirement report is not recognized")
            prior = seen.get(item["id"])
            if prior is not None and any(not _same_value(prior.get(key), item.get(key)) for key in (
                "status", "write_authority", "path", "entry", "windows_acl_digest",
                "mode", "before", "recorded_after", "desired", "action", "codex_cwds",
            )):
                _fail("state-conflict", "retirement reports disagree on one entry")
            if prior is not None and prior.get("backup_copy") != item.get("backup_copy"):
                _fail("state-conflict", "retirement reports disagree on private copy provenance")
            if prior is not None and (prior.get("backup_ref") or {}).get("state") != (item.get("backup_ref") or {}).get("state"):
                _fail("state-conflict", "retirement reports disagree on the retained original")
            if prior is None:
                seen[item["id"]] = item
            elif item.get("at_risk") and not prior.get("at_risk"):
                seen[item["id"]] = {**prior, "at_risk": True}
        merged["errors"].extend(report.get("errors") or [])
        if report.get("unverifiedConfigs"):
            merged.setdefault("unverifiedConfigs", []).extend(report["unverifiedConfigs"])
        merged["retiring_launchers"].extend(report.get("retiring_launchers") or [])
        if report.get("replacement_roots"):
            merged.setdefault("replacement_roots", []).extend(report["replacement_roots"])
        for entry in report.get("manual") or []:
            manual.setdefault(canonical_json_bytes(entry), entry)
        if report.get("evidence_descriptor"):
            descriptors.append(report["evidence_descriptor"])
    merged["items"] = sorted(seen.values(), key=lambda item: (item["path"], item["role"], item["entry"]))
    merged["manual"] = [manual[key] for key in sorted(manual)]
    merged["retiring_launchers"] = sorted(set(merged["retiring_launchers"]))
    if "replacement_roots" in merged:
        merged["replacement_roots"] = sorted(set(merged["replacement_roots"]))
    merged["evidence_descriptor"] = descriptors[0] if len(descriptors) == 1 else None
    if len(descriptors) > 1:
        merged["evidence_descriptors"] = descriptors
    if not merged["items"] and merged["status"] != "blocked" and all(report.get("status") == "absent" for report in reports):
        merged["status"] = "absent"
    return merged
