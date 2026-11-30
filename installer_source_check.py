"""Bootstrap the root installers without trusting an older source to gate writes."""

import ast
import sys
from pathlib import Path

# Validate the selected writer as well as its entrypoint. Updating just
# onboard.py on top of a historical cleanup runtime is not a compatible source.
_WORKFLOW_VALIDATORS = {
    "cleanup-legacy": "sbtd_cleanup_legacy.py",
    "migration": "sbtd_migration.py",
}


def _legacy_read_only(mode: str, args: list[str]) -> bool:
    # The released parser honors exact phase tokens and rejects duplicates.
    options = args[:args.index("--")] if "--" in args else args
    if "-h" in options or "--help" in options:
        return True
    phases = []
    names = set()
    for index, option in enumerate(options):
        flag, equals, value = option.partition("=")
        names.add(flag)
        if flag == "--phase":
            phases.append(value if equals else options[index + 1] if index + 1 < len(options) else "")
    if len(phases) != 1:
        return False
    phase = phases[0]
    return (
        (mode == "migration" and phase == "verify")
        or (mode == "upgrade" and phase == "verify" and "--probe" not in names)
        or (mode == "recovery" and phase == "plan" and "--output" not in names)
    )


def _has_write_contract(script: Path) -> bool:
    # Inspect the declaration before importing anything from the selected package.
    tree = ast.parse(script.read_bytes(), filename=str(script))
    return any(
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "INSTALLER_WRITE_CONTRACT"
        and isinstance(node.value, ast.Constant)
        and type(node.value.value) is int
        and node.value.value == 1
        for node in tree.body
    )


def main() -> int:
    source, mode, *args = sys.argv[1:]
    if mode != "setup" and _legacy_read_only(mode, args):
        return 0
    script = Path(source).resolve()
    validator = _WORKFLOW_VALIDATORS.get(mode)
    try:
        compatible = _has_write_contract(script) and (
            validator is None or _has_write_contract(script.with_name(validator))
        )
    except (OSError, SyntaxError, ValueError):
        compatible = False
    if not compatible:
        print("The selected Onboard does not provide the current installer write contract.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
