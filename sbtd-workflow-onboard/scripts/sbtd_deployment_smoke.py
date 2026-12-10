"""Read-only project smoke for a fresh migration deployment.

The child is the installed ``scripts/onboard.py`` ``check-projects`` probe.
It is not Graft, not a host event, and not a business API pass. The sealed
record stores only a closed projection, never raw probe text or a project-tree
snapshot. Caller checks sealed deployment targets.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

import onboard_contracts as contracts
from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_migration_verify import (
    ONBOARD_CLI_SMOKE_BOUND_SCHEMA,
    ONBOARD_CLI_BOOTSTRAP,
    ONBOARD_CLI_SMOKE_SCHEMA,
    _ONBOARD_CLI_PYTHON_FLAGS,
    onboard_cli_smoke_command,
    onboard_cli_smoke_producer,
)

INSTALLER_WRITE_CONTRACT = 3

_DEADLINE_SECONDS = 120
_ABSENT = {"type": "absent", "checksum": None}
_KEEP_ENV = frozenset(
    {
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "SYSTEMROOT",
        "WINDIR",
    }
)
_DOCUMENT_KEYS = frozenset(
    {
        "schema",
        "projectRoot",
        "sourceRef",
        "sourceCommit",
        "startedAt",
        "finishedAt",
        "command",
        "exitCode",
        "status",
        "mockStrategy",
        "onboardVersion",
        "projection",
        "projectionSha256",
    }
)


def _fail(code: str, message: str, exit_code: int = 2) -> NoReturn:
    raise ContractError(code, message, exit_code=exit_code)


def _safe_directory(path: Path, label: str) -> Path:
    if not path.is_absolute() or path != path.resolve():
        _fail("unsafe-path", f"{label} must be an absolute canonical path")
    if path.is_symlink() or not path.is_dir():
        _fail("unsafe-path", f"{label} must be a real directory")
    if path == Path(path.anchor):
        _fail("unsafe-path", f"{label} must not be a filesystem root")
    return path


def _select_batch_git(roots: tuple[Path, ...], *, git: Path | None = None) -> Path:
    from onboard import _native_git_location

    if not roots:
        _fail("scope-conflict", "bound smoke requires a selected project")
    return _native_git_location(roots[0], git=git, other_roots=roots[1:])[0]


def _require_project_git_scope(root: Path, *, git: Path) -> None:
    from onboard import _smoke_git_config_scope

    if not _smoke_git_config_scope(root, git=git):
        _fail("unsafe-path", "the selected repository's Git configuration is outside the smoke scope")


def require_project_git_scopes(roots: Iterable[Path], *, git: Path | None = None) -> Path:
    """Select once outside the whole batch, then preflight each repository."""
    selected = tuple(_safe_directory(root, "project root") for root in roots)
    image = _select_batch_git(selected, git=git)
    for root in selected:
        _require_project_git_scope(root, git=image)
    return image


def require_project_smoke_revisions(projects: Sequence[Mapping[str, Any]], *, git: Path) -> None:
    """Recheck every sealed revision after the last project smoke."""
    from sbtd_migration import _project_revision

    roots = tuple(Path(project["root"]) for project in projects)
    require_project_git_scopes(roots, git=git)
    for root, project in zip(roots, projects, strict=True):
        if _project_revision(root, git=git) != (project["source_ref"], project["head"]):
            _fail("revision-conflict", "a selected project revision changed before evidence publication")


def require_project_smoke_roots(roots: Iterable[Path]) -> None:
    """Reject a selected HOME project before any smoke or deployment writes."""
    from sbtd_upgrade_paths import same_directory

    home, profile = os.environ.get("HOME"), os.environ.get("USERPROFILE")
    homes = [Path(home or profile or Path.home()).resolve()]
    if os.name == "nt" and home and profile and home != profile:
        homes.append(Path(profile).resolve())
    for root in roots:
        selected = _safe_directory(root, "project root")
        if any(str(selected) == str(protected) or same_directory(selected, protected) for protected in homes):
            _fail("unsafe-path", "project root must not be HOME")


def _source_identity(root: Path, *, git: Path) -> tuple[str, str | None]:
    from sbtd_migration import _project_revision

    _require_project_git_scope(root, git=git)
    if not os.path.lexists(root / ".git"):
        return "non-git", None
    branch, head = _project_revision(root, git=git)
    if head is None:
        return "non-git", None
    if branch is None:
        return "HEAD", head
    if not isinstance(branch, str) or any(character in branch for character in "\r\n\x00"):
        _fail("unknown-revision", "the selected project's branch name is not a closed label")
    return branch, head


def _child_environment(home: Path, git: Path, search_dir: Path) -> dict[str, str]:
    environment = {
        key: value for key, value in os.environ.items() if key in _KEEP_ENV
    }
    environment.update(
        PATH=str(search_dir),
        TMPDIR=str(home),
        TMP=str(home),
        TEMP=str(home),
        SBTD_PROJECT_SMOKE="1",
        SBTD_SMOKE_GIT=str(git),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        HOME=str(home),
        USERPROFILE=str(home),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_DATA_HOME=str(home / "data"),
        DO_NOT_TRACK="1",
        DNT="1",
        LC_ALL=environment.get("LC_ALL", "C.UTF-8"),
    )
    return environment


def require_project_smoke_runtime(private: Path, *, git: Path) -> None:
    """Prove the isolated check-projects interpreter matches the selected runtime."""
    from sbtd_migration import _PACKAGE

    expected = _installed_runtime_versions()

    try:
        result = subprocess.run(
            [
                sys.executable, *_ONBOARD_CLI_PYTHON_FLAGS, "-c",
                "import json,sys;sys.path.insert(0,sys.argv[1]);"
                "import yaml, jsonschema, markdown_it, tomlkit;"
                "from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey;"
                "from sbtd_deployment_smoke import _installed_runtime_versions;"
                "print(json.dumps(_installed_runtime_versions()))",
                str((_PACKAGE / "scripts").resolve()),
            ],
            cwd=private,
            env=_child_environment(private, git, git.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        observed = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        observed = None
    if observed is None:
        _fail(
            "isolated-dependencies-unavailable",
            "prepare the declared Python dependencies in the isolated check-projects interpreter",
        )
    if observed != expected:
        _fail(
            "version-conflict",
            "the isolated check-projects runtime differs from the selected runtime",
        )


def _installed_runtime_versions() -> dict[str, str]:
    from sbtd_migration import runtime_versions

    versions = runtime_versions()
    version = versions.get("onboard")
    if not isinstance(version, str) or not version.startswith("runtime-sha256:"):
        _fail("runtime-unavailable", "the installed Onboard version is not sealed")
    return versions


def _closed_projection(raw: str, root: Path) -> dict[str, Any]:
    try:
        document = json.loads(raw)
    except (json.JSONDecodeError, RecursionError, UnicodeError):
        _fail("invalid-document", "check-projects did not return one JSON object")
    projects = document.get("projects") if isinstance(document, dict) else None
    item = projects[0] if isinstance(projects, list) and len(projects) == 1 else None
    sbtd = item.get("sbtd") if isinstance(item, dict) else None
    projected = {
        "mode": "check-projects",
        "projects": [
            {
                "projectRoot": item.get("projectRoot") if isinstance(item, dict) else None,
                "sbtd": {"status": sbtd.get("status") if isinstance(sbtd, dict) else None},
            }
        ],
    }
    project = projected["projects"][0]
    if (
        not isinstance(document, dict)
        or document.get("mode") != "check-projects"
        or project["projectRoot"] != str(root)
        or not isinstance(project["sbtd"]["status"], str)
    ):
        _fail("scope-conflict", "check-projects did not return this exact project")
    return projected


def _bound_document(path: Path, kind: str) -> tuple[Path, dict[str, Any], bytes]:
    from sbtd_migration import _private_document
    from sbtd_migration_files import read_file, require_private_directory

    candidate = Path(path)
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        _fail("unsafe-path", f"migration {kind} must be an existing canonical file")
    if (
        not candidate.is_absolute()
        or candidate != resolved
        or candidate.is_symlink()
        or not candidate.is_file()
    ):
        _fail("unsafe-path", f"migration {kind} must be an existing canonical file")
    require_private_directory(candidate.parent)
    document, raw = _private_document(candidate, kind)
    if read_file(candidate) != raw:
        _fail("state-conflict", f"migration {kind} changed while being read")
    return candidate, document, raw


def _predecessor_project(
    manifest: Mapping[str, Any], previous: Mapping[str, Any], root: Path
) -> Mapping[str, Any]:
    payload = manifest["payload"]
    previous_payload = previous["payload"]
    if sorted(project["root"] for project in payload["projects"]) != sorted(
        project["root"] for project in previous_payload["projects"]
    ) or any(payload[field] != previous_payload[field] for field in ("backup_root", "custodian", "retention")):
        _fail("lineage-conflict", "the migration predecessor changed the authorized batch")
    matches = [project for project in previous_payload["projects"] if project["root"] == str(root)]
    if len(matches) != 1:
        _fail("scope-conflict", "the predecessor does not bind this exact project root")
    return matches[0]


class _BoundSmoke(NamedTuple):
    git: Path
    retained_state: dict[str, Any] | None
    manifest_id: str
    apply_id: str
    manifest_raw: bytes
    apply_raw: bytes


def _bound_smoke_context(
    root: Path, manifest_path: Path, apply_path: Path, *,
    current: Mapping[str, str] | None = None, git: Path | None = None,
) -> _BoundSmoke:
    """Prove the retained tree for this fresh probe, not for historical report reads."""
    import sbtd_migration as migration
    from sbtd_deployment import reject_legacy_execution
    from sbtd_migration_files import read_file, require_private_directory, snapshot
    from sbtd_migration_plan import (
        _check_agents_no_touch_untouched,
        _check_cleanup_operation,
        _inherited_agents_package,
        _validate_successor_project_operations,
        _verify_followup_predecessor,
        _verify_successor_predecessor,
    )

    selected = Path(root)
    require_project_smoke_roots((selected,))
    manifest_path, manifest, manifest_raw = _bound_document(manifest_path, "manifest")
    apply_path, applied, apply_raw = _bound_document(apply_path, "apply_receipt")
    contracts.validate_declared_bindings(
        manifest,
        {"apply_receipt": applied},
        {"manifest": manifest_raw, "apply_receipt": apply_raw},
    )
    contracts._bind_success_gate(applied, {"applied", "already-complete"})
    payload = manifest["payload"]
    projects = [project for project in payload["projects"] if project["root"] == str(selected)]
    if len(projects) != 1:
        _fail("scope-conflict", "the manifest does not bind this exact project root")
    project = projects[0]
    declaration = payload["deployment"]
    if (
        declaration is None
        or declaration["mode"] not in {"init", "init-projects"}
        or declaration["platform"] not in {"codex", "omp"}
    ):
        _fail("missing-deployment-plan", "bound smoke requires an executable deployment declaration")
    reject_legacy_execution(payload)
    current = _installed_runtime_versions() if current is None else current
    sealed = payload["tool_versions"]
    if sealed != current:
        predecessor, successor = migration._verified_runtime_pair()
        if (
            sealed.get("graft") != current.get("graft")
            or sealed.get("onboard") != predecessor
            or current.get("onboard") != successor
        ):
            _fail("version-conflict", "the migration plan belongs to a different installed implementation")
    migration._check_evidence_apply_boundary(manifest_path, manifest)
    require_private_directory(Path(payload["backup_root"]))
    migration._check_source_backups(manifest)
    migration._check_stage_backups({"apply": migration._result_index(applied)})
    roots = tuple(_safe_directory(Path(item["root"]), "project root") for item in payload["projects"])
    git = _select_batch_git(roots, git=git)
    _require_project_git_scope(selected, git=git)
    if migration._project_revision(selected, git=git) != (project["source_ref"], project["head"]):
        _fail("revision-conflict", "the selected project revision changed after planning")
    tree = selected / ".trellis"
    followup = payload.get("followup")
    successor = payload.get("successor")
    if followup is not None:
        if declaration["mode"] != "init" or declaration["platform"] != "omp":
            _fail("followup-conflict", "a followup smoke requires its sealed OMP deployment")
        (
            previous_manifest,
            _previous_apply,
            _previous_deployment,
            _previous_verification,
            previous_cleanup,
            _ancestors,
        ) = _verify_followup_predecessor(manifest)
        previous = _predecessor_project(manifest, previous_manifest, selected)
        if (
            project["sources"]
            or project["platforms"] != previous["platforms"]
            or project.get("agents_no_touch") != previous.get("agents_no_touch")
            or payload["publication_decisions"] != {"schema_version": 1, "items": []}
            or payload["routing_approvals"] is not None
            or any(
                operation["phase"] != "deploy"
                for item in payload["projects"]
                for operation in item["private_operations"]
            )
            or any(operation["phase"] != "deploy" for operation in payload["shared_operations"])
        ):
            _fail("followup-conflict", "the followup changed its inherited project scope")
        if project.get("agents_no_touch") is not None:
            _check_agents_no_touch_untouched(
                project,
                archived_package=_inherited_agents_package(
                    previous_manifest, current_onboard=current["onboard"],
                ),
            )
        cleanup = [operation for operation in previous["private_operations"] if operation["phase"] == "cleanup"]
        if (
            len(cleanup) != 1
            or len(previous["sources"]) != 1
            or Path(previous["sources"][0]["path"]) != tree
            or previous["sources"][0]["state"]["type"] != "directory"
        ):
            _fail("followup-conflict", "the predecessor lacks exact retained-tree cleanup ownership")
        _check_cleanup_operation(selected, cleanup[0], previous["sources"][0])
        outcome = migration._result_index(previous_cleanup).get(cleanup[0]["resource_id"])
        if (
            outcome is None
            or outcome["status"] != "succeeded"
            or outcome["after"] != _ABSENT
            or snapshot(tree) != _ABSENT
        ):
            _fail("state-conflict", "the confirmed predecessor cleanup no longer proves legitimate absence")
        state = None
    else:
        if successor is not None:
            previous_manifest, previous_apply = _verify_successor_predecessor(manifest)
            previous = _predecessor_project(manifest, previous_manifest, selected)
            if (
                project["sources"] != previous["sources"]
                or project["platforms"] != previous["platforms"]
                or project.get("agents_no_touch") != previous.get("agents_no_touch")
            ):
                _fail("lineage-conflict", "the successor changed its inherited project scope")
            _validate_successor_project_operations(
                selected, project,
                archived_package=_inherited_agents_package(
                    previous_manifest, current_onboard=current["onboard"],
                ) if project.get("agents_no_touch") is not None else None,
            )
            if [operation for operation in project["private_operations"] if operation["phase"] == "cleanup"] != [
                operation for operation in previous["private_operations"] if operation["phase"] == "cleanup"
            ]:
                _fail("lineage-conflict", "the successor changed retained-tree cleanup ownership")
            migration._check_source_backups(previous_manifest)
            migration._check_stage_backups({"apply": migration._result_index(previous_apply)})
        cleanup = [operation for operation in project["private_operations"] if operation["phase"] == "cleanup"]
        if len(cleanup) != 1 or len(project["sources"]) != 1:
            _fail("ownership-conflict", "the manifest lacks exact retained-tree cleanup ownership")
        source = project["sources"][0]
        if Path(source["path"]) != tree or source["state"]["type"] != "directory":
            _fail("ownership-conflict", "the retained tree is not the sealed legacy source")
        _check_cleanup_operation(selected, cleanup[0], source)
        state = snapshot(tree)
        if state["type"] != "directory" or state != source["state"]:
            _fail("state-conflict", "the retained tree is missing or differs from its sealed state")
    if read_file(manifest_path) != manifest_raw or read_file(apply_path) != apply_raw:
        _fail("state-conflict", "migration evidence changed during bound smoke validation")
    if snapshot(tree) != (state if state is not None else _ABSENT):
        _fail("state-conflict", "the retained tree changed during bound smoke validation")
    return _BoundSmoke(git, state, manifest["manifest_id"], applied["apply_id"], manifest_raw, apply_raw)


def bound_retained_tree(
    root: Path, manifest_path: Path, apply_path: Path, *, git: Path | None = None,
) -> dict[str, Any] | None:
    """Return the proven retained tree state, or None after proven followup cleanup."""
    return _bound_smoke_context(root, manifest_path, apply_path, git=git).retained_state


def require_retained_batch_trees(payload: Mapping[str, Any]) -> None:
    """Recheck the batch's live eligibility for retained-tree smoke."""
    from sbtd_migration_files import snapshot

    followup = payload.get("followup") is not None
    for project in payload["projects"]:
        retained = _ABSENT if followup else project["sources"][0]["state"]
        if snapshot(Path(project["root"]) / ".trellis") != retained:
            _fail("state-conflict", "the retained tree no longer matches the sealed deployment state")


def _release_smoke_scratch(child_home: Path, home_identity: os.stat_result) -> tuple[str, str] | None:
    """Remove only the proved scratch directory. Leave a failed disposal for the operator."""
    try:
        current = child_home.lstat()
    except OSError:
        return "native-operation-failed", "the check-projects scratch directory identity could not be proved"
    if not os.path.samestat(home_identity, current):
        return "state-conflict", "the check-projects scratch directory was replaced"
    try:
        shutil.rmtree(child_home)
    except OSError:
        return "native-operation-failed", "the check-projects scratch directory could not be removed"
    return None


def run_project_smoke(
    root: Path,
    evidence_dir: Path,
    *,
    context_paths: tuple[Path, Path] | None = None,
    git: Path | None = None,
) -> list[dict[str, Any]]:
    """Run trusted check-projects and seal the closed projection. Raise on failure."""
    from onboard import _native_git_location
    from sbtd_migration_files import (
        _private_sibling,
        _save_private_windows_file, require_private_directory, save_document, snapshot, write_file,
    )

    selected = Path(root)
    require_project_smoke_roots((selected,))
    vault = require_private_directory(_safe_directory(Path(evidence_dir), "evidence directory"), darwin_acl=True)
    if selected == vault or selected.is_relative_to(vault) or vault.is_relative_to(selected):
        _fail("scope-conflict", "evidence directory must not overlap the project root")
    versions = _installed_runtime_versions()
    bound = (
        _bound_smoke_context(selected, *context_paths, current=versions, git=git)
        if context_paths is not None
        else None
    )
    if bound is None:
        git, search_dir = _native_git_location(selected, git=git)
    else:
        git, search_dir = bound.git, bound.git.parent
    source_ref, source_commit = _source_identity(selected, git=git)
    identity = versions["onboard"]
    started = datetime.now(timezone.utc)
    command = onboard_cli_smoke_command(selected, context_paths=context_paths)
    bootstrap = [*_ONBOARD_CLI_PYTHON_FLAGS, "-c", ONBOARD_CLI_BOOTSTRAP]
    if command[1 : len(bootstrap) + 1] != bootstrap:
        _fail("runtime-unavailable", "the installed check-projects command is not the sealed bootstrap")
    producer = (
        None if bound is None
        else onboard_cli_smoke_producer(
            command, identity, bound.manifest_id, bound.apply_id,
            context_bytes=(bound.manifest_raw, bound.apply_raw),
        )
    )
    command_failure = None
    completed = None
    try:
        child_home = _private_sibling(vault, "sbtd-smoke-home-", darwin_acl=True)
        home_identity = child_home.lstat()
    except OSError:
        _fail("native-operation-failed", "check-projects could not be started", 5)
    try:
        completed = subprocess.run(
            command,
            cwd=child_home,
            env=_child_environment(child_home, git, search_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=_DEADLINE_SECONDS,
            check=False,
        )
        if completed.returncode:
            command_failure = "check-projects did not exit cleanly"
    except subprocess.TimeoutExpired:
        command_failure = "check-projects did not finish before the deadline"
    except UnicodeError:
        command_failure = "check-projects output was not valid UTF-8"
    except (OSError, ValueError, IndexError):
        command_failure = "check-projects could not be started"
    finally:
        scratch_failure = _release_smoke_scratch(child_home, home_identity)
    if scratch_failure is not None:
        code, message = scratch_failure
        _fail(code, f"{command_failure}; {message}" if command_failure else message, 5)
    if command_failure:
        _fail("state-conflict" if completed is not None else "native-operation-failed", command_failure, 5)
    assert completed is not None
    if _installed_runtime_versions() != versions:
        _fail("state-conflict", "the installed Onboard version changed during check-projects", 5)
    if bound is not None and context_paths is not None:
        from sbtd_migration_files import read_file

        if read_file(context_paths[0]) != bound.manifest_raw or read_file(context_paths[1]) != bound.apply_raw:
            _fail("state-conflict", "migration evidence changed during check-projects", 5)
        expected_state = bound.retained_state if bound.retained_state is not None else _ABSENT
        if snapshot(selected / ".trellis") != expected_state:
            _fail("state-conflict", "the retained tree changed during check-projects", 5)
    raw = completed.stdout
    if not isinstance(raw, str):
        _fail("invalid-document", "check-projects stdout is not text")
    projection = _closed_projection(raw, selected)
    del raw
    if projection["projects"][0]["sbtd"]["status"] != "success":
        _fail(
            "state-conflict",
            "check-projects sbtd.status is not success; exit 0 or a plan is not enough",
            5,
        )
    finished = datetime.now(timezone.utc)
    if finished < started:
        _fail("state-conflict", "the smoke clock moved backwards")
    document = {
        "schema": ONBOARD_CLI_SMOKE_SCHEMA if bound is None else ONBOARD_CLI_SMOKE_BOUND_SCHEMA,
        "projectRoot": str(selected),
        "sourceRef": source_ref,
        "sourceCommit": source_commit,
        "startedAt": started.isoformat(),
        "finishedAt": finished.isoformat(),
        "command": command,
        "exitCode": completed.returncode,
        "status": "passed",
        "mockStrategy": "none",
        "onboardVersion": identity,
        "projection": projection,
        "projectionSha256": hashlib.sha256(canonical_json_bytes(projection)).hexdigest(),
    }
    expected_keys = _DOCUMENT_KEYS
    if bound is not None:
        document["manifestId"] = bound.manifest_id
        document["applyId"] = bound.apply_id
        document["producer"] = producer
        expected_keys = _DOCUMENT_KEYS | {"manifestId", "applyId", "producer"}
    if set(document) != expected_keys or command != onboard_cli_smoke_command(selected, context_paths=context_paths):
        _fail("invalid-document", "the smoke record is not the closed check-projects identity")
    stem = (
        "onboard-cli-smoke-"
        + hashlib.sha256(str(selected).encode("utf-8")).hexdigest()[:16]
        + "-"
        + started.strftime("%Y_%m_%d-%H_%M_%S-%f")
    )
    report_path = vault / f"{stem}.json"
    summary_path = vault / f"{stem}.md"
    summary = (
        "# Onboard check-projects 部署 smoke\n\n"
        "- 实际执行已安装的 scripts/onboard.py check-projects --json。只读探测。\n"
        "- 不启动 Graft，不调用 LLM 或 cloud，不执行项目脚本。\n"
        f"- 进程退出码：{completed.returncode}。sbtd.status=success。mockStrategy=none。\n"
        "- 证据只保存封闭投影 mode、projectRoot、sbtd.status 及其 canonical 摘要。\n"
        "- 不保存原始 stdout、stderr、stdin、凭证、项目脚本或项目树快照。\n"
        "- 此记录不是宿主事件验收，也不是业务 API 通过证明。\n"
    )
    if bound is not None and onboard_cli_smoke_producer(
        command, identity, bound.manifest_id, bound.apply_id,
        context_bytes=(bound.manifest_raw, bound.apply_raw),
    ) != producer:
        _fail("state-conflict", "the check-projects producer changed during execution", 5)
    if _source_identity(selected, git=git) != (source_ref, source_commit):
        _fail("revision-conflict", "the selected project revision changed during check-projects", 5)
    report_ref = save_document(report_path, document, private_root=vault)
    summary_bytes = summary.encode("utf-8")
    if os.name == "nt":
        summary_ref = _save_private_windows_file(summary_path, summary_bytes)
    else:
        write_file(summary_path, summary_bytes, _ABSENT, scope=vault)
        summary_ref = {"path": str(summary_path), "state": snapshot(summary_path)}
    return [report_ref, summary_ref]
