"""Read-only OMP path resolution and MCP source discovery.

This module mirrors the pinned host's configuration selection without importing
or launching it. It parses declared files only; environment expansion,
provider commands, and every write stay out of this layer.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

import onboard_contracts as contracts
from sbtd_migration_files import read_file, snapshot
from sbtd_project import (
    TaskDataError,
    _build_safe_loader,
    _check_finite,
    _reject_json_constant,
    _reject_json_duplicates,
    require_dependency,
    validate_json_compatible,
)

__all__ = [
    "active_omp_agent_dir",
    "active_omp_paths",
    "discover_omp_sources",
    "omp_config_root",
]

_PROFILE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_RESERVED_PROFILE = re.compile(
    r"^(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?$", re.IGNORECASE
)
_NATIVE_EXTENSION_SWITCHES = ("disabledExtensions", "enabledExtensions")
_NON_NATIVE_EXTENSION_SWITCHES = frozenset({"disabled_extensions", "enabled_extensions"})
_EXTENSION_SWITCHES = _NON_NATIVE_EXTENSION_SWITCHES.union(_NATIVE_EXTENSION_SWITCHES)
_USER_SETTINGS_FILES = ("config.yml", "config.yaml", "settings.json")


def _fail(code: str, message: str) -> NoReturn:
    raise contracts.ContractError(code, message)


def _checked_profile(raw: str | None) -> str | None:
    """Validate one profile name (OMP ``Oz``); None for empty/'default'."""
    value = (raw or "").strip()
    if not value or value == "default":
        return None
    if (
        value in {".", ".."}
        or value.endswith(".")
        or not _PROFILE_NAME.fullmatch(value)
        or _RESERVED_PROFILE.fullmatch(value)
    ):
        _fail("invalid-config", "the active OMP profile name is invalid")
    return value


def _profile(environ: Mapping[str, str]) -> str | None:
    raw = (
        environ.get("OMP_PROFILE")
        if "OMP_PROFILE" in environ
        else environ.get("PI_PROFILE")
    )
    return _checked_profile(raw)


def omp_config_root(home: Path, environ: Mapping[str, str]) -> Path:
    """Mirror Node ``path.join(os.homedir(), PI_CONFIG_DIR || ".omp")``.

    OMP 18.19.0 (dirs.ts ``DA``/``MX``) validates nothing here: every value
    is appended to ``home``, so a leading separator does not discard it
    (unlike Python ``os.path.join``), and ``..`` segments normalize against
    ``home`` and may escape it. An empty value falls back to ``.omp``.
    """
    config_name = environ.get("PI_CONFIG_DIR") or ".omp"
    return Path(os.path.normpath(str(home) + "/" + config_name))


def _omp_config_root(
    *, home: Path, environ: Mapping[str, str]
) -> tuple[Path, str | None]:
    """Validate the home; return (config root, active profile)."""
    if not home.is_absolute():
        _fail("invalid-argument", "the user home must be absolute")
    return omp_config_root(home, environ), _profile(environ)


def active_omp_paths(
    *, home: Path, environ: Mapping[str, str]
) -> dict[str, Path | str | None]:
    """Resolve the active OMP user MCP target without creating directories."""
    config_root, profile = _omp_config_root(home=home, environ=environ)
    if profile is not None:
        config_root = config_root / "profiles" / profile
        agent = config_root / "agent"
    else:
        override = environ.get("PI_CODING_AGENT_DIR", "")
        derived = config_root / "profiles" / (environ.get("PI_PROFILE") or "") / "agent"
        agent = (
            Path(override).expanduser().resolve()
            if override.strip() and Path(override).expanduser().resolve() != derived
            else config_root / "agent"
        )
    return {
        "config_root": config_root,
        "agent_dir": agent,
        "target": agent / "mcp.json",
        "profile": profile,
    }


def _derived_default_agent(config_root: Path, environ: Mapping[str, str]) -> Path:
    """The agent directory OMP compares PI_CODING_AGENT_DIR against.

    Mirrors ``kHt``: only PI_PROFILE feeds the comparison (an invalid name
    is swallowed to no-profile), because the comparison exists to detect a
    variable merely restating the directory OMP would derive anyway.
    """
    try:
        name = _checked_profile(environ.get("PI_PROFILE"))
    except contracts.ContractError:
        name = None
    if name is None:
        return config_root / "agent"
    return config_root / "profiles" / name / "agent"


def active_omp_agent_dir(
    *, home: Path, environ: Mapping[str, str]
) -> dict[str, Path | str | bool | None]:
    """Resolve the agent directory the pinned OMP reads user AGENTS.md from.

    Mirrors OMP 18.19.0 settings semantics, which differ from the MCP resolver
    in one respect: a non-empty PI_CODING_AGENT_DIR is resolved lexically
    against the process current directory (Node ``path.resolve``), so a
    leading ``~`` is never expanded. A named profile (OMP_PROFILE before
    PI_PROFILE) selects ``profiles/<name>/agent`` and ignores the variable;
    a variable string equal to the derived default agent directory counts as
    unset; only an empty (unset) variable falls back to
    ``<config root>/agent`` -- a whitespace-only value is a real directory
    name to OMP. PI_CONFIG_DIR moves the config root per ``omp_config_root``.
    No directory is created.
    """
    config_root, profile = _omp_config_root(home=home, environ=environ)
    if profile is not None:
        return {
            "config_root": config_root,
            "agent_dir": config_root / "profiles" / profile / "agent",
            "profile": profile,
            "override": False,
        }
    default_agent = config_root / "agent"
    override = environ.get("PI_CODING_AGENT_DIR", "")
    if not override or override == str(_derived_default_agent(config_root, environ)):
        return {
            "config_root": config_root,
            "agent_dir": default_agent,
            "profile": None,
            "override": False,
        }
    return {
        "config_root": config_root,
        "agent_dir": Path(os.path.abspath(override)),
        "profile": None,
        "override": True,
    }


def _read_snapshot(path: Path, inputs: dict[str, dict[str, Any]]) -> bytes | None:
    state = snapshot(path)
    if state["type"] == "directory":
        _fail("invalid-config", "an OMP configuration source is a directory")
    key = str(path)
    previous = inputs.get(key)
    if previous is not None and previous["state"] != state:
        _fail("state-conflict", "one OMP configuration source has conflicting states")
    inputs[key] = {"path": key, "state": state}
    if state["type"] != "file":
        return None
    return read_file(path, state)


def _yaml_settings(raw: bytes) -> dict[str, Any]:
    try:
        yaml = require_dependency("yaml", "PyYAML")
    except TaskDataError:
        _fail(
            "validator-unavailable",
            "install the declared YAML dependency before OMP analysis",
        )
    try:
        value = yaml.load(
            raw.decode("utf-8", errors="strict"), Loader=_build_safe_loader(yaml)
        )
        validate_json_compatible(value, "OMP settings")
    except (UnicodeDecodeError, RecursionError, TaskDataError, yaml.YAMLError):
        _fail("invalid-config", "the active OMP settings are not strict YAML")
    if value is None:
        return {}
    if not isinstance(value, dict):
        _fail("invalid-config", "the active OMP settings must be an object")
    return value


def _omp_settings_document(raw: bytes, path: Path) -> dict[str, Any]:
    if path.suffix != ".json":
        return _yaml_settings(raw)
    settings = _strict_json(raw, "OMP settings")
    if not isinstance(settings, dict):
        _fail("invalid-config", "OMP settings must be an object")
    return settings


def _omp_user_settings(
    agent: Path, read_input: Callable[[Path], bytes | None], *, seal_alternates: bool = False,
) -> dict[str, Any]:
    # A main YAML shadows the entire legacy file, not just matching keys.
    settings = None
    for name in _USER_SETTINGS_FILES:
        path = agent / name
        raw = read_input(path)
        if raw is not None and settings is None:
            settings = _omp_settings_document(raw, path)
            if not seal_alternates:
                break
    return settings if settings is not None else {}


def _validate_omp_extension_switches(settings: Mapping[str, Any]) -> None:
    for key in _NATIVE_EXTENSION_SWITCHES:
        if key not in settings:
            continue
        values = settings[key]
        if not isinstance(values, list) or any(
            not isinstance(item, str) or not item.strip() for item in values
        ):
            _fail("invalid-config", f"OMP {key} must be a list of non-blank strings")


def _merge_omp_extension_settings(
    lower: Mapping[str, Any], higher: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge only the native extension switches; preserve missing vs empty."""
    _validate_omp_extension_switches(lower)
    _validate_omp_extension_switches(higher)
    merged: dict[str, Any] = {}
    for key in _NATIVE_EXTENSION_SWITCHES:
        if key in higher:
            upper = higher[key]
            if upper and key in lower:
                prior = lower[key]
                merged[key] = prior + upper if prior else upper
            else:
                merged[key] = upper
        elif key in lower:
            merged[key] = lower[key]
    return merged


def _omp_disabled_extensions(settings: Mapping[str, Any]) -> set[str]:
    _validate_omp_extension_switches(settings)
    disabled = settings.get("disabledExtensions", ())
    enabled = settings.get("enabledExtensions", ())
    effective = set(disabled)
    effective.difference_update(enabled)
    return effective


def _provider_settings(settings: Mapping[str, Any]) -> dict[str, set[str]]:
    result = {"disabled_extensions": _omp_disabled_extensions(settings)}
    for source, target in (
        ("enabledProviders", "enabled"),
        ("disabledProviders", "disabled"),
    ):
        value = settings.get(source, [])
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in value
        ):
            _fail("invalid-config", "OMP provider settings are malformed")
        result[target] = set(value)
    if "native" in result["disabled"]:
        _fail("invalid-config", "the active OMP native provider is disabled")
    return result


def _guard_dynamic_sources(
    roots: Sequence[Path],
    agent: Path,
    read_input: Callable[[Path, Collection[str] | None], bytes | None],
    environ: Mapping[str, str],
    *,
    user_settings: Mapping[str, Any],
    claude_user_settings: Path | None,
) -> None:
    if environ.get("PI_CONFIG_FILES", "").strip():
        _fail("invalid-config", "OMP configuration overlays cannot be safely analyzed")
    if read_input(agent / ".env", None) is not None:
        _fail("invalid-config", "the active OMP agent environment is dynamic")
    if _NON_NATIVE_EXTENSION_SWITCHES & user_settings.keys():
        _fail("invalid-config", "OMP user extension settings cannot be safely analyzed")
    if claude_user_settings is not None:
        raw = read_input(claude_user_settings, None)
        if raw is not None:
            settings = _strict_json(raw, "Claude user settings")
            if not isinstance(settings, dict):
                _fail("invalid-config", "Claude user settings must be an object")
            if _EXTENSION_SWITCHES & settings.keys():
                _fail(
                    "invalid-config",
                    "Claude user extension settings cannot be safely analyzed",
                )
    for root in roots:
        projects = (str(root),)
        for path, parser in (
            (root / ".omp/config.yml", "yaml"),
            (root / ".omp/config.yaml", "yaml"),
            (root / ".omp/settings.json", "json"),
            (root / ".claude/settings.json", "json"),
        ):
            raw = read_input(path, projects)
            if raw is None:
                continue
            settings = (
                _yaml_settings(raw)
                if parser == "yaml"
                else _strict_json(raw, "OMP project settings")
            )
            if not isinstance(settings, dict):
                _fail("invalid-config", "OMP project settings must be an object")
            if _EXTENSION_SWITCHES & settings.keys():
                _fail("invalid-config", "OMP project extension settings cannot be safely analyzed")
            if {"enabledProviders", "disabledProviders"} & settings.keys():
                _fail(
                    "invalid-config",
                    "OMP project provider settings cannot be safely analyzed",
                )


def _user_enabled(
    provider: str, settings: Mapping[str, set[str]], environ: Mapping[str, str]
) -> bool:
    if provider in settings["disabled"]:
        return False
    if provider == "claude" and environ.get("CLAUDE_CONFIG_DIR", "").strip():
        return True
    return bool(settings["enabled"] & {provider, "*", "all"})


def _strict_json(raw: bytes, label: str) -> Any:
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        _fail("invalid-utf8", f"the {label} is not strict UTF-8")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_reject_json_duplicates,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, RecursionError):
        _fail("invalid-json", f"the {label} is not strict JSON")
    if not _check_finite(value):
        _fail("invalid-json", f"the {label} contains a non-finite number")
    return value


def _reject_dynamic(value: Any) -> None:
    if isinstance(value, str) and re.search(r"\$\{[^}:]+(?::-[^}]*)?\}", value):
        _fail("invalid-config", "OMP configuration contains unsupported dynamic values")
    if isinstance(value, list):
        for item in value:
            _reject_dynamic(item)
    elif isinstance(value, dict):
        for item in value.values():
            _reject_dynamic(item)


def _servers(document: Any, label: str) -> dict[str, Mapping[str, Any]]:
    if not isinstance(document, dict):
        _fail("invalid-config", f"the {label} must be a JSON object")
    servers = document.get("mcpServers", {})
    if not isinstance(servers, dict) or any(
        not isinstance(name, str) or not isinstance(server, Mapping)
        for name, server in servers.items()
    ):
        _fail("invalid-config", f"the {label} MCP server section is malformed")
    _reject_dynamic(servers)
    return servers


def _json_servers(raw: bytes, label: str) -> dict[str, Mapping[str, Any]]:
    document = _strict_json(raw, label)
    servers = _servers(document, label)
    result: dict[str, Mapping[str, Any]] = {}
    for name, server in servers.items():
        enabled = server.get("enabled")
        if isinstance(enabled, str):
            lowered = enabled.lower()
            if lowered in {"false", "0"}:
                enabled = False
            elif lowered in {"true", "1"}:
                enabled = True
        if enabled is not None and not isinstance(enabled, bool):
            _fail("invalid-config", f"the {label} MCP enabled flag is malformed")
        converted = dict(server)
        result[name] = {**converted, "enabled": enabled is not False}
    return result


def _toml_servers(raw: bytes, path: Path) -> dict[str, Mapping[str, Any]]:
    try:
        import tomlkit
        from tomlkit.exceptions import TOMLKitError
    except ImportError:
        _fail(
            "validator-unavailable",
            "install the declared TOML dependency before OMP analysis",
        )
    try:
        document = tomlkit.parse(raw.decode("utf-8", errors="strict")).unwrap()
    except (ValueError, RecursionError, TOMLKitError, UnicodeDecodeError):
        _fail("invalid-toml", "an inherited Codex MCP configuration is malformed")
    servers = document.get("mcp_servers", {})
    if not isinstance(servers, dict):
        _fail("invalid-config", "an inherited Codex MCP section is malformed")
    result: dict[str, Mapping[str, Any]] = {}
    for name, server in servers.items():
        if not isinstance(name, str) or not isinstance(server, dict):
            _fail("invalid-config", "an inherited Codex MCP server is malformed")
        if any(
            key in server
            for key in ("env_vars", "env_http_headers", "bearer_token_env_var")
        ):
            _fail(
                "invalid-config",
                "an inherited Codex MCP server uses dynamic environment input",
            )
        cwd = server.get("cwd")
        if cwd is not None and not isinstance(cwd, str):
            _fail("invalid-config", "an inherited Codex MCP cwd is malformed")
        resolved_cwd = (
            str((path.parent / cwd).resolve())
            if isinstance(cwd, str) and cwd and not os.path.isabs(cwd)
            else cwd
        )
        command = server.get("command")
        if command is not None and not isinstance(command, str):
            _fail("invalid-config", "an inherited Codex MCP command is malformed")
        if isinstance(command, str) and command and not os.path.isabs(command):
            base = Path(resolved_cwd) if isinstance(resolved_cwd, str) else path.parent
            command = str((base / command).resolve())
        args = server.get("args", [])
        env = server.get("env", {})
        if (
            not isinstance(args, list)
            or any(not isinstance(item, str) for item in args)
            or not isinstance(env, dict)
            or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in env.items()
            )
        ):
            _fail("invalid-config", "an inherited Codex MCP server is malformed")
        enabled = server.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            _fail("invalid-config", "an inherited Codex MCP enabled flag is malformed")
        result[name] = {
            "type": "http" if server.get("url") else "stdio",
            "command": command,
            "args": args,
            "cwd": resolved_cwd,
            "env": env,
            "enabled": enabled is not False,
        }
    return result


def _append_source(
    sources: list[dict[str, Any]],
    *,
    name: str,
    path: Path,
    enabled: bool,
    raw: bytes | None,
    parser: str,
) -> None:
    if raw is None:
        return
    servers = _json_servers(raw, name) if parser == "json" else _toml_servers(raw, path)
    if servers:
        sources.append(
            {"source": name, "path": str(path), "enabled": enabled, "servers": servers}
        )


def _workspace_plugin_anchor(root: Path, config_name: str) -> Path | None:
    ancestry = (root, *root.parents)
    return next(
        (path for path in ancestry if (path / config_name).is_dir()), None,
    ) or next((path for path in ancestry if (path / ".git").exists()), None)


def _guard_claude_plugin_sources(
    roots: Sequence[Path],
    home: Path,
    environ: Mapping[str, str],
    paths: Mapping[str, Path | str | None],
    read_input: Callable[[Path, Collection[str] | None], bytes | None],
    *,
    track_scopes: bool,
) -> None:
    # Pinned OMP discovers project and OMP-origin plugins without a user
    # provider opt-in. Until manifests are modeled, a registry is a conflict.
    config_name = environ.get("PI_CONFIG_DIR") or ".omp"
    override = environ.get("CLAUDE_CONFIG_DIR", "").strip()
    claude_root = (
        Path(override).expanduser().resolve() if override else home / ".claude"
    )
    config_root = paths["config_root"]
    assert isinstance(config_root, Path)
    registries: dict[Path, set[str] | None] = dict.fromkeys((
        claude_root / "plugins/installed_plugins.json",
        home / config_name / "plugins/installed_plugins.json",
        config_root / "plugins/installed_plugins.json",
    ))
    xdg = environ.get("XDG_DATA_HOME", "")
    if xdg:
        xdg_root = Path(xdg).expanduser().resolve() / "omp"
        profile = paths["profile"]
        if isinstance(profile, str):
            xdg_root = xdg_root / "profiles" / profile
        registries[xdg_root / "plugins/installed_plugins.json"] = None
    for root in roots:
        anchor = _workspace_plugin_anchor(root, config_name)
        if anchor is not None:
            registry = anchor / config_name / "plugins/installed_plugins.json"
            if registry not in registries:
                registries[registry] = {str(root)} if track_scopes else None
            elif (projects := registries[registry]) is not None:
                projects.add(str(root))
    for path in sorted(registries):
        if read_input(path, registries[path]) is not None:
            _fail("invalid-config", "Plugin MCP sources cannot be safely analyzed")


def discover_omp_sources(
    roots: Sequence[Path],
    *,
    home: Path,
    environ: Mapping[str, str],
    input_paths: Collection[str] | None = None,
    input_scopes: dict[str | None, set[str]] | None = None,
) -> dict[str, Any]:
    """Return active target metadata and every source snapshot without writes.

    If supplied, populate input_scopes with ambient inputs under None and
    per-project input paths under the respective root string.
    """
    paths = active_omp_paths(home=home, environ=environ)
    inputs: dict[str, dict[str, Any]] = {}
    if input_scopes is not None:
        input_scopes[None] = set()
        input_scopes.update((str(root), set()) for root in roots)

    def read_input(path: Path, projects: Collection[str] | None = None) -> bytes | None:
        key = str(path)
        if input_paths is not None and key not in input_paths:
            _fail("state-conflict", "the sealed OMP configuration sources have drifted (unsealed input)")
        if input_scopes is not None:
            for project in (None,) if projects is None else projects:
                input_scopes[project].add(key)
        return _read_snapshot(path, inputs)

    sources: list[dict[str, Any]] = []
    agent = paths["agent_dir"]
    assert isinstance(agent, Path)
    target = paths["target"]
    assert isinstance(target, Path)
    user_settings = _omp_user_settings(agent, read_input, seal_alternates=True)
    settings = _provider_settings(user_settings)
    _guard_claude_plugin_sources(
        roots, home, environ, paths, read_input, track_scopes=input_scopes is not None,
    )
    claude_override = environ.get("CLAUDE_CONFIG_DIR", "").strip()
    claude_dir = (
        Path(claude_override).expanduser().resolve()
        if claude_override
        else home / ".claude"
    )
    claude_json = (
        claude_dir / ".claude.json" if claude_override else home / ".claude.json"
    )
    claude_enabled = _user_enabled("claude", settings, environ)
    _guard_dynamic_sources(
        roots,
        agent,
        read_input,
        environ,
        user_settings=user_settings,
        claude_user_settings=claude_dir / "settings.json" if claude_enabled else None,
    )

    codex_project_enabled = "codex" not in settings["disabled"]
    claude_project_enabled = "claude" not in settings["disabled"]
    codex_user = home / ".codex/config.toml"
    codex_raw = None
    if _user_enabled("codex", settings, environ):
        codex_raw = read_input(codex_user)
    _append_source(
        sources,
        name="codex-user",
        path=codex_user,
        enabled=True,
        raw=codex_raw,
        parser="toml",
    )
    claude_raw: dict[Path, bytes | None] = {}
    if claude_enabled:
        claude_raw = {
            path: read_input(path)
            for path in (claude_json, claude_dir / "mcp.json")
        }
    user_alternate_raw = read_input(agent / ".mcp.json")
    if user_alternate_raw is not None:
        _append_source(
            sources,
            name="native-user-alternate",
            path=agent / ".mcp.json",
            enabled=True,
            raw=user_alternate_raw,
            parser="json",
        )
    for name, path in (
        ("claude-user-json", claude_json),
        ("claude-user", claude_dir / "mcp.json"),
    ):
        raw = claude_raw.get(path)
        added = len(sources)
        _append_source(
            sources, name=name, path=path, enabled=True, raw=raw, parser="json"
        )
        if len(sources) != added:
            break

    for root in roots:
        projects = (str(root),)
        root = root.resolve(strict=True)
        codex_project = root / ".codex/config.toml"
        _append_source(
            sources,
            name="codex-project",
            path=codex_project,
            enabled=codex_project_enabled,
            raw=read_input(codex_project, projects),
            parser="toml",
        )
        claude_project = (root / ".claude/.mcp.json", root / ".claude/mcp.json")
        project_raw = [(path, read_input(path, projects)) for path in claude_project]
        for path, raw in project_raw:
            added = len(sources)
            _append_source(
                sources,
                name="claude-project",
                path=path,
                enabled=claude_project_enabled,
                raw=raw,
                parser="json",
            )
            if len(sources) != added:
                break
        for name, path in (
            ("native-project", root / ".omp/mcp.json"),
            ("native-project", root / ".omp/.mcp.json"),
        ):
            _append_source(
                sources,
                name=name,
                path=path,
                enabled=True,
                raw=read_input(path, projects),
                parser="json",
            )
    return {
        "target": str(target),
        "profile": paths["profile"],
        "config_root": str(paths["config_root"]),
        "agent_dir": str(agent),
        "inputs": [inputs[key] for key in sorted(inputs)],
        "sources": sources,
        "disabled_extensions": sorted(settings["disabled_extensions"]),
    }
