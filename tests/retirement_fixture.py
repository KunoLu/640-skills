"""Filesystem fixtures for retirement tests that require eligible replay permissions."""

import os
from pathlib import Path


def retirement_fixture_root(temporary: str | Path) -> Path:
    root = Path(temporary).resolve()
    if os.name == "nt":
        from sbtd_migration_files import require_private_directory

        # Never re-permission the runner's TEMP. New children inherit this DACL.
        return require_private_directory(root / "private-retirement-fixture", create=True)
    return root
