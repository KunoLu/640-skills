"""Project package-internal Skill entries to their on-disk publication names."""
from __future__ import annotations

import shutil
from collections.abc import Iterable
from pathlib import Path

DISCOVERY_ENTRY = "SKILL.md"
TEMPLATE_ENTRY = "SKILL.md.sbtd-template"


def skill_layout(source: Path, package: Path) -> str:
    if source == package:
        return "package"
    return "skill" if source.is_relative_to(package) else "physical"


def layout_path(relative: str, layout: str) -> str:
    parent, sep, name = relative.rpartition("/")
    if layout == "package" and sep and name == DISCOVERY_ENTRY:
        return parent + sep + TEMPLATE_ENTRY
    if layout == "skill" and name == TEMPLATE_ENTRY:
        return parent + sep + DISCOVERY_ENTRY
    return relative


def projected_paths(paths: Iterable[str], layout: str) -> dict[str, str]:
    projected: dict[str, str] = {}
    for path in paths:
        name = layout_path(path, layout)
        if name in projected:
            raise RuntimeError(f"conflicting packaged Skill entries: {name}")
        projected[name] = path
    return projected


def source_skill_entry(source: Path) -> Path:
    """Read either packaging form, but never resolve two entries by precedence."""
    live = source / DISCOVERY_ENTRY
    encoded = source / TEMPLATE_ENTRY
    if encoded.exists() or encoded.is_symlink():
        if live.exists() or live.is_symlink():
            raise RuntimeError(f"conflicting packaged Skill entries: {source}")
        return encoded
    return live


def copy_skill_tree(source: Path, target: Path, layout: str, **kwargs) -> None:
    if layout == "physical":
        shutil.copytree(source, target, **kwargs)
        return

    def copy_file(raw_source, raw_target):
        src, dst = Path(raw_source), Path(raw_target)
        if src.name in {DISCOVERY_ENTRY, TEMPLATE_ENTRY}:
            relative = src.relative_to(source).as_posix()
            projected = layout_path(relative, layout)
            if projected != relative:
                alternate = source / projected
                if alternate.exists() or alternate.is_symlink():
                    raise RuntimeError(f"conflicting packaged Skill entries: {projected}")
                dst = target / projected
        return shutil.copy2(src, dst)

    shutil.copytree(source, target, copy_function=copy_file, **kwargs)
