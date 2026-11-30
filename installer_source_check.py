"""Bootstrap the root installers without trusting an older source to gate writes."""

import ast
import sys
from pathlib import Path

# Require the selected writer and, for upgrade, its CLI and host adapters.
_WORKFLOW_VALIDATORS = {
    "cleanup-legacy": ("sbtd_cleanup_legacy.py",),
    "migration": ("sbtd_migration.py",),
    "upgrade": ("sbtd_upgrade_cli.py", "sbtd_upgrade.py", "sbtd_upgrade_hosts.py"),
}


def _legacy_read_only(mode: str, options: list[str]) -> bool:
    # The released parser honors exact phase tokens and rejects duplicates.
    if "-h" in options or "--help" in options:
        return True
    phase = _selected_phase(options)
    names = {arg.partition("=")[0] for arg in options}
    return (
        (mode == "migration" and phase == "verify")
        or (mode == "upgrade" and phase == "verify" and "--probe" not in names)
        or (mode == "recovery" and phase == "plan" and "--output" not in names)
    )


def _selected_phase(options: list[str]) -> str | None:
    phases = []
    for index, option in enumerate(options):
        if option.startswith("--phase="):
            phases.append(option.partition("=")[2])
        elif option == "--phase":
            phases.append(options[index + 1] if index + 1 < len(options) else "")
    return phases[0] if len(phases) == 1 else None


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
    source, mode, *options = sys.argv[1:]
    if "--" in options:
        options = options[:options.index("--")]
    if mode != "setup" and _legacy_read_only(mode, options):
        return 0
    script = Path(source).resolve()
    validators = _WORKFLOW_VALIDATORS.get(mode, ())
    if mode == "migration" and _selected_phase(options) == "reconcile":
        validators += ("sbtd_reconciliation.py",)
    if mode == "recovery":
        names = {option.partition("=")[0] for option in options}
        validators = (
            ("sbtd_upgrade_cli.py", "sbtd_upgrade.py")
            if names & {"--upgrade-plan", "--upgrade-recovery-plan"}
            else ("sbtd_recovery.py",)
        )
    try:
        compatible = _has_write_contract(script) and all(
            _has_write_contract(script.with_name(name)) for name in validators
        )
    except (OSError, SyntaxError, ValueError):
        compatible = False
    if not compatible:
        print("The selected Onboard does not provide the current installer write contract.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
