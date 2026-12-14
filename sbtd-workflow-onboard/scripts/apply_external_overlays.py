#!/usr/bin/env python3
"""Verify a stable mirror, or replay its declared overlays on a pristine staging tree."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import stat
import sys
from pathlib import Path
from typing import Any

from sbtd_skill_layout import source_skill_entry

MANUAL = frozenset(
    {
        "diagnosing-bugs",
        "grill-me",
        "grill-with-docs",
        "handoff",
        "i-have-adhd",
        "ponytail-audit",
        "to-spec",
        "to-tickets",
        "writing-for-agents",
    }
)
AUTOMATIC = frozenset(
    {"grilling", "domain-modeling", "codebase-design", "tdd", "impeccable", "shadcn"}
)
GLOSSARY = ("domain-modeling", "grill-with-docs", "diagnosing-bugs", "tdd")
HANDOFF_SECTIONS = (
    "Current & Next SBTD Gate",
    "Goals",
    "Verified Decisions",
    "Exact File Paths",
)
PATCH_PATHS = {"SKILL.md", "agents/openai.yaml"}
HEX64 = re.compile(r"[0-9a-f]{64}")

SHADCN_DESCRIPTION = "Use only when the project contains components.json or the user explicitly mentions shadcn or --preset."


def parse_lock_json(data: bytes) -> Any:
    from sbtd_project import _reject_json_constant, _reject_json_duplicates

    return json.loads(
        data,
        object_pairs_hook=_reject_json_duplicates,
        parse_constant=_reject_json_constant,
    )


def read_overlays(stable_root: Path) -> dict[str, tuple[str, dict]]:
    path = stable_root / "OVERLAYS.json"
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("stable overlay declaration must be a regular file")
    try:
        raw = parse_lock_json(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"cannot read stable overlay declarations: {exc}") from exc
    if not isinstance(raw, dict):
        raise TypeError("stable overlay declarations must be an object")
    overlays = {}
    for overlay_id, spec in raw.items():
        if not isinstance(spec, dict) or set(spec) != {"skill", "files"}:
            raise RuntimeError(f"invalid stable overlay: {overlay_id}")
        name, files = spec["skill"], spec["files"]
        if (
            not isinstance(name, str)
            or name in overlays
            or re.fullmatch(re.escape(name) + r"\.v[1-9][0-9]*", overlay_id) is None
            or not isinstance(files, dict)
            or not files
            or not files.keys() <= PATCH_PATHS
        ):
            raise RuntimeError(f"invalid stable overlay: {overlay_id}")
        for edits in files.values():
            if not isinstance(edits, list) or not edits:
                raise RuntimeError(f"missing patch operations: {overlay_id}")
            for edit in edits:
                if not isinstance(edit, dict) or set(edit) != {"before", "after"}:
                    raise RuntimeError(f"invalid patch operation: {overlay_id}")
                before, after = edit["before"], edit["after"]
                if (
                    not isinstance(after, str)
                    or not after
                    or before == after
                    or (before is None and len(edits) != 1)
                    or (
                        before is not None
                        and (not isinstance(before, str) or not before)
                    )
                ):
                    raise RuntimeError(f"invalid patch anchors: {overlay_id}")
        overlays[name] = (overlay_id, files)
    return overlays


def valid_base_tag(tag: object) -> bool:
    return (
        isinstance(tag, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/@+-]*", tag) is not None
    )


def manifest_overlays(
    manifest: Any,
    stable_root: Path,
    *,
    allow_unregistered: bool = False,
) -> dict[str, tuple[str, dict]]:
    """Keep the historical v1 reader; v2 requires both digests and explicit provenance."""
    if (
        not isinstance(manifest, dict)
        or type(manifest.get("schemaVersion")) is not int
        or manifest["schemaVersion"] not in (1, 2)
    ):
        raise RuntimeError("invalid stable manifest schemaVersion")
    if manifest["schemaVersion"] == 1:
        return {}
    if set(manifest) != {
        "schemaVersion",
        "stableSet",
        "promotedAt",
        "repositories",
        "skills",
    }:
        raise RuntimeError("invalid stable manifest fields")
    repos, skills = manifest["repositories"], manifest["skills"]
    if not isinstance(repos, dict) or not isinstance(skills, dict):
        raise TypeError("stable manifest repositories and skills must be objects")
    overlays = read_overlays(stable_root)
    unregistered = overlays.keys() - skills.keys()
    if unregistered and not allow_unregistered:
        raise RuntimeError(
            f"stable overlays lack matching Skills: {sorted(unregistered)}"
        )
    for key, repo in repos.items():
        if (
            not isinstance(repo, dict)
            or set(repo)
            != {
                "url",
                "revision",
                "license",
                "licenseFiles",
                "upstreamBaseTag",
                "syncedAt",
            }
            or not valid_base_tag(repo["upstreamBaseTag"])
        ):
            raise RuntimeError(
                f"{key}: invalid stable repository metadata or upstreamBaseTag"
            )
        day = repo["syncedAt"]
        try:
            if (
                not isinstance(day, str)
                or dt.date.fromisoformat(day).isoformat() != day
            ):
                raise ValueError
        except ValueError:
            raise RuntimeError(f"{key}: invalid syncedAt date") from None
    for name, pin in skills.items():
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
            or not isinstance(pin, dict)
            or set(pin)
            != {
                "repository",
                "sourceSubpath",
                "stablePath",
                "upstreamTreeSha256",
                "overlayId",
                "treeSha256",
            }
            or pin["stablePath"] != f"skills/{name}"
        ):
            raise RuntimeError(f"{name}: invalid stable Skill fields or path")
        if not isinstance(pin["repository"], str) or pin["repository"] not in repos:
            raise RuntimeError(f"{name}: invalid stable repository reference")
        for field in ("upstreamTreeSha256", "treeSha256"):
            if not isinstance(pin[field], str) or not HEX64.fullmatch(pin[field]):
                raise RuntimeError(f"{name}: invalid {field}")
        overlay_id = overlays[name][0] if name in overlays else None
        if pin["overlayId"] != overlay_id:
            raise RuntimeError(f"{name}: overlayId does not match the declaration")
        equal = pin["upstreamTreeSha256"] == pin["treeSha256"]
        if overlay_id is None and not equal:
            raise RuntimeError(f"{name}: unmodified Skill must have equal tree digests")
        if overlay_id is not None and equal:
            raise RuntimeError(f"{name}: declared overlay must change the tree digest")
    return overlays


def _patch(
    text: str | None, edits: list[dict], path: Path, *, reverse: bool
) -> str | None:
    for edit in reversed(edits) if reverse else edits:
        old, new = edit["before"], edit["after"]
        if reverse:
            old, new = new, old
        if old is None:
            if text is not None:
                raise RuntimeError(f"overlay would overwrite an upstream file: {path}")
            text = new
        elif new is None:
            if text != old:
                raise RuntimeError(
                    f"overlay file does not match the declaration: {path}"
                )
            text = None
        else:
            start = text.find(old) if text is not None else -1
            if text is None or start == -1 or text.find(old, start + 1) != -1:
                raise RuntimeError(f"overlay anchor missing or ambiguous: {path}")
            text = text[:start] + new + text[start + len(old) :]
    return text


def _patch_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise RuntimeError(f"overlay requires a regular, unshared file: {path}")
    return True


def overlay_bytes(
    root: Path, files: dict, *, reverse: bool = False
) -> dict[str, bytes | None]:
    """Resolve exact anchors in order, or invert them to authenticate a final tree."""
    changes = {}
    for relative, edits in files.items():
        path = source_skill_entry(root) if relative == "SKILL.md" else root / relative
        if path.parent != root and path.parent.is_symlink():
            raise RuntimeError(f"unsafe overlay parent: {path.parent}")
        original = path.read_bytes().decode("utf-8") if _patch_file(path) else None
        text = _patch(original, edits, path, reverse=reverse)
        if not reverse and _patch(text, edits, path, reverse=True) != original:
            raise RuntimeError(f"overlay is not reversible: {path}")
        changes[relative] = text.encode("utf-8") if text is not None else None
    return changes


def write_overlay(root: Path, changes: dict[str, bytes | None]) -> None:
    for relative, content in changes.items():
        if content is None:
            raise RuntimeError("forward overlays cannot remove files")
        path = source_skill_entry(root) if relative == "SKILL.md" else root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        _patch_file(path)
        path.write_bytes(content)


def check_policy(name: str, root: Path, changes: dict[str, bytes | None]) -> None:
    from sbtd_project import _load_safe_yaml, parse_task_frontmatter

    if name not in MANUAL | AUTOMATIC:
        return

    def text(relative: str) -> str:
        path = source_skill_entry(root) if relative == "SKILL.md" else root / relative
        data = changes[relative] if relative in changes else path.read_bytes()
        if data is None:
            raise RuntimeError(f"{name}: missing required {relative}")
        return data.decode("utf-8")

    skill = text("SKILL.md")
    frontmatter = parse_task_frontmatter(skill, name)
    openai_yaml = text("agents/openai.yaml")
    metadata = _load_safe_yaml(openai_yaml, name)
    policy = metadata.get("policy") if isinstance(metadata, dict) else None
    manual = name in MANUAL
    implicit = not manual
    if (
        not isinstance(policy, dict)
        or policy.get("allow_implicit_invocation") is not implicit
    ):
        raise RuntimeError(f"{name}: invalid Codex invocation policy")
    if manual:
        prefix = f"Manual-only (/{name} or ${name}). Never auto-invoke."
        description = frontmatter.get("description")
        if (
            frontmatter.get("disable-model-invocation") is not True
            or not isinstance(description, str)
            or not description.startswith(prefix + " ")
        ):
            raise RuntimeError(f"{name}: missing manual-only frontmatter lock")
    elif frontmatter.get("disable-model-invocation") is True:
        raise RuntimeError(f"{name}: automatic Skill is locked")
    if name == "shadcn":
        if frontmatter.get("user-invocable") is not False:
            raise RuntimeError("shadcn: upstream user-invocable: false is required")
        if frontmatter.get("description") != SHADCN_DESCRIPTION:
            raise RuntimeError("shadcn: the narrowed description is required")
    if name in GLOSSARY and ("GLOSSARY.md" not in skill or "CONTEXT.md" in skill):
        raise RuntimeError(f"{name}: the active Skill must use GLOSSARY.md")
    if name == "impeccable":
        if not all((root / path).is_dir() for path in ("reference", "scripts")):
            raise RuntimeError(
                "impeccable: expected the full reference and scripts trees"
            )
        if not re.match(
            r"# SBTD local addition \(\d{4}-\d{2}-\d{2}\): [^\r\n]+", openai_yaml
        ):
            raise RuntimeError(
                "impeccable: agents/openai.yaml needs a dated addition notice"
            )
        header = skill.split("\n---", 1)[0]
        gate = skill.partition("\n## Rendered evidence gate\n")[2]
        if not re.search(
            r"# SBTD local modification \(\d{4}-\d{2}-\d{2}\):", header
        ) or not all(
            term in gate
            for term in ("PNG", "key frames", "Vision", "truncation", "misalignment")
        ):
            raise RuntimeError(
                "impeccable: the modification notice and rendered evidence gate are required"
            )
    if name == "handoff":
        unquoted = re.sub(r"`[^`\n]+`", "", skill)
        if re.search(r"(?<![\w@])@[\w./-]+", unquoted):
            raise RuntimeError("handoff: wrap literal @paths in backticks")
        headings = tuple(re.findall(r"^## (.+)$", skill, flags=re.MULTILINE))
        if (
            headings != HANDOFF_SECTIONS
            or re.search(r"\bat most 35 lines\b", skill) is None
        ):
            raise RuntimeError(
                "handoff: expected the four-section, 35-line summary contract"
            )


def run(stable_root: Path, *, apply: bool) -> tuple[int, int]:
    from onboard import (
        external_tree_sha256,
        validate_external_skill_source,
        validate_external_stable_metadata,
    )

    manifest_path = stable_root / "MANIFEST.json"
    if (
        stable_root.is_symlink()
        or not manifest_path.is_file()
        or manifest_path.is_symlink()
    ):
        raise RuntimeError(
            "stable root and manifest must be regular entries, not links"
        )
    manifest = parse_lock_json(manifest_path.read_bytes())
    overlays = manifest_overlays(manifest, stable_root)
    if manifest["schemaVersion"] != 2:
        raise RuntimeError("overlay replay requires stable manifest schemaVersion 2")
    validate_external_stable_metadata(manifest, stable_root)
    skills_root = stable_root / "skills"
    if skills_root.is_symlink() or {p.name for p in skills_root.iterdir()} != set(
        manifest["skills"]
    ):
        raise RuntimeError("stable skills tree does not match MANIFEST.json")
    pending = []
    for name, pin in manifest["skills"].items():
        source = stable_root / pin["stablePath"]
        validate_external_skill_source(name, source, packaged=True)
        digest = external_tree_sha256(source, layout="skill")
        upstream, final = pin["upstreamTreeSha256"], pin["treeSha256"]
        files = overlays[name][1] if name in overlays else {}
        if digest == final:
            if (
                files
                and external_tree_sha256(
                    source, replacements=overlay_bytes(source, files, reverse=True), layout="skill"
                )
                != upstream
            ):
                raise RuntimeError(
                    f"{name}: reverse replay does not match upstreamTreeSha256"
                )
            check_policy(name, source, {})
        elif apply and digest == upstream:
            changes = overlay_bytes(source, files)
            if external_tree_sha256(source, replacements=changes, layout="skill") != final:
                raise RuntimeError(f"{name}: forward replay does not match treeSha256")
            check_policy(name, source, changes)
            pending.append((source, changes))
        else:
            raise RuntimeError(
                f"{name}: tree does not match the required pinned digest"
            )
    for source, changes in pending:
        write_overlay(source, changes)
    return len(manifest["skills"]), len(pending)


def main() -> int:
    from sbtd_project import TaskDataError

    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check",
        action="store_true",
        help="Verify final digests and reverse replay without writing.",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Replay into a pristine staging tree; final trees are left unchanged.",
    )
    parser.add_argument(
        "--stable-root",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "assets/external-skills/stable",
    )
    args = parser.parse_args()
    try:
        count, changed = run(args.stable_root, apply=args.apply)
    except (OSError, ValueError, TypeError, RuntimeError, TaskDataError) as exc:
        print(f"external overlays: {exc}", file=sys.stderr)
        return 1
    print(f"External overlays: {count} Skills verified; {changed} patched.")
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
