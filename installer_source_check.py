"""Bootstrap the root installers without trusting an older source to gate writes."""
from __future__ import annotations

import ast
import sys
from pathlib import Path

# These are compatibility declarations, not authentication of untrusted code.
_FILE_WRITERS = ("sbtd_migration_files.py", "sbtd_retirement_permissions.py")
_RETIREMENT_WRITERS = (
    *_FILE_WRITERS, "sbtd_launcher_retirement.py", "sbtd_retirement.py", "sbtd_upgrade_hosts.py",
    "sbtd_cleanup_legacy.py", "sbtd_onboard_retirement.py", "sbtd_migration_plan.py", "sbtd_migration.py",
)
_CLEANUP_WRITERS = (*_RETIREMENT_WRITERS, "sbtd_trellis_uninstall.py", "sbtd_windows_cleanup_tree.py")
_UPGRADE_ENGINE = ("sbtd_upgrade.py", "sbtd_probe_links.py")
_MIGRATION_WRITERS = (
    *_CLEANUP_WRITERS, *_UPGRADE_ENGINE, "sbtd_deployment.py", "sbtd_migration_verify.py",
    "sbtd_cleanup_upgrade.py", "sbtd_deployment_smoke.py",
)
_GLOBAL_AGENTS_WRITERS = (*_FILE_WRITERS, "sbtd_global_agents.py")
_UPGRADE_WRITERS = (*_RETIREMENT_WRITERS, *_UPGRADE_ENGINE, "sbtd_upgrade_cli.py")
_WORKFLOW_VALIDATORS = {
    "setup": (*_CLEANUP_WRITERS, "sbtd_global_agents.py"),
    "cleanup-legacy": _CLEANUP_WRITERS,
    "migration": _MIGRATION_WRITERS,
    "upgrade": _UPGRADE_WRITERS,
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


def _has_write_contract(script: Path, name: str = "INSTALLER_WRITE_CONTRACT", version: int = 3) -> bool:
    # Inspect the declaration before importing anything from the selected package.
    tree = ast.parse(script.read_bytes(), filename=str(script))
    return any(
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == name
        and isinstance(node.value, ast.Constant)
        and type(node.value.value) is int
        and node.value.value == version
        for node in tree.body
    )


def _check_omp_contract(script: Path, writer: Path) -> bool:
    return script.parent == writer.parent and all(
        _has_write_contract(component, "INSTALLER_OMP_WRITE_CONTRACT", 7) for component in (script, writer)
    ) and all(_has_write_contract(script.with_name(name)) for name in _GLOBAL_AGENTS_WRITERS)


def main() -> int:
    if len(sys.argv) == 1:
        script = Path(__file__).resolve().parent / "sbtd-workflow-onboard/scripts/onboard.py"
        try:
            ready = _check_omp_contract(script, script.with_name("sbtd_installer_omp.py")) and all(
                _has_write_contract(script.with_name(name)) for name in (script.name, *_WORKFLOW_VALIDATORS["setup"])
            )
        except (OSError, RuntimeError, SyntaxError, ValueError):
            ready = False
        if not ready:
            print("The bundled Onboard does not provide the current installer write contracts.", file=sys.stderr)
            return 1
        print("Bundled Onboard installer write contracts verified.")
        return 0
    source, mode, *options = sys.argv[1:]
    if "--" in options:
        options = options[:options.index("--")]
    if mode not in {"setup", "omp-mcp"} and _legacy_read_only(mode, options):
        return 0
    script = Path(source).resolve()
    if mode == "omp-mcp":
        try:
            (writer,) = options
            if _check_omp_contract(script, Path(writer).resolve(strict=True)):
                return 0
        except (OSError, RuntimeError, SyntaxError, ValueError):
            pass
        print("The selected Onboard does not provide the current OMP MCP installer write contract.", file=sys.stderr)
        return 1
    if mode == "rollback-global-agents":
        try:
            if _check_omp_contract(script, script.with_name("sbtd_installer_omp.py")):
                return 0
        except (OSError, RuntimeError, SyntaxError, ValueError):
            pass
        print("The selected Onboard does not provide the current global rules rollback contract.", file=sys.stderr)
        return 1
    validators = _WORKFLOW_VALIDATORS.get(mode, ())
    if mode == "migration" and _selected_phase(options) == "reconcile":
        validators += ("sbtd_reconciliation.py",)
    if mode == "recovery":
        names = {option.partition("=")[0] for option in options}
        validators = (
            _UPGRADE_WRITERS
            if names & {"--upgrade-plan", "--upgrade-recovery-plan"}
            else (*_MIGRATION_WRITERS, "sbtd_recovery.py")
        )
    for name in (script.name, *validators):
        try:
            if _has_write_contract(script.with_name(name)):
                continue
        except (OSError, SyntaxError, ValueError):
            pass
        print(f"The selected Onboard does not provide the current installer write contract: {name}.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
