"""Filesystem fixtures for retirement tests that require eligible replay permissions."""

import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


def retirement_fixture_root(temporary: str | Path) -> Path:
    root = Path(temporary).resolve()
    if os.name == "nt":
        from sbtd_migration_files import require_private_directory

        # Never re-permission the runner's TEMP. New children inherit this DACL.
        return require_private_directory(root / "private-retirement-fixture", create=True)
    return root


@contextmanager
def observe_package_cutover(
    case, target, *, before_withdrawal=None, after_withdrawal=None, before_publication=None,
):
    """Observe the guarded package renames without replacing the native move."""
    import sbtd_migration_files as files

    windows = os.name == "nt"
    seam = "rename_directory_exclusive" if windows else "_rename_posix_entry"
    rename = getattr(files, seam)
    original = target.lstat()
    withdrawn = None

    def observe(source, destination, **fds):
        nonlocal withdrawn
        from_fd, to_fd = fds.get("from_fd"), fds.get("to_fd")
        if source == target and (windows or to_fd is not None):
            if not windows:
                case.assertIsNone(from_fd)
                case.assertEqual(destination, Path(destination.name))
            case.assertTrue(os.path.samestat(original, target.lstat()))
            if before_withdrawal is not None:
                before_withdrawal()
            result = rename(source, destination, **fds)
            with case.assertRaises(FileNotFoundError):
                target.lstat()
            held = destination.lstat() if windows else os.stat(destination, dir_fd=to_fd, follow_symlinks=False)
            case.assertTrue(os.path.samestat(original, held))
            withdrawn = destination
            if after_withdrawal is not None:
                after_withdrawal()
            return result
        # POSIX restores have a source fd; Windows restores use the withdrawn path.
        if (before_publication is not None and withdrawn is not None and destination == target
                and from_fd is None and to_fd is None and source != withdrawn):
            with case.assertRaises(FileNotFoundError):
                target.lstat()
            before_publication()
        return rename(source, destination, **fds)

    with patch.object(files, seam, new=observe):
        yield
