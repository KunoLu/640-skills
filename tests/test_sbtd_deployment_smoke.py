"""Consumer tests for the trusted check-projects smoke. No Graft."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "sbtd-workflow-onboard" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from onboard import native_git_argv
from onboard_contracts import ContractError, canonical_json_bytes
from sbtd_deployment_smoke import run_project_smoke
from sbtd_migration import apply_migration, runtime_versions
from sbtd_migration_files import require_private_directory, snapshot
from sbtd_migration_plan import plan_migration
from sbtd_migration_verify import (
    ONBOARD_CLI_BOOTSTRAP,
    ONBOARD_CLI_SMOKE_BOUND_SCHEMA,
    ONBOARD_CLI_SMOKE_SCHEMA,
    onboard_cli_smoke_command,
)
from tests.test_sbtd_migration_apply import legacy_project


def _private(path: Path) -> Path:
    path.mkdir(mode=0o700)
    return path


class DeploymentSmokeTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "requires Windows HOME and USERPROFILE semantics")
    def test_windows_smoke_rejects_both_configured_home_roots(self):
        from sbtd_deployment_smoke import require_project_smoke_roots

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            home, profile, project, evidence = (
                base / name for name in ("home", "profile", "project", "evidence")
            )
            for path in (home, profile, project, evidence):
                path.mkdir()
            with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(profile)}):
                require_project_smoke_roots((project,))
                for root in (home, profile):
                    with self.subTest(root=root.name):
                        with self.assertRaises(ContractError) as caught:
                            run_project_smoke(root, evidence)
                        self.assertEqual(caught.exception.code, "unsafe-path")
                        self.assertIn("must not be HOME", caught.exception.message)
            self.assertEqual(list(evidence.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "requires native Windows case-sensitive directories")
    def test_windows_smoke_refuses_case_distinct_excludes_file(self):
        from onboard import GITIGNORE_PROBE_ERROR, gitignore_verdicts, project_git_environment

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            subprocess.run(
                ["fsutil", "file", "setCaseSensitiveInfo", str(base), "enable"],
                check=True, capture_output=True, timeout=30,
            )
            project, outside, home = base / "Project", base / "project", base / "home"
            for path in (project, outside, home):
                path.mkdir()
            self.assertFalse(project.samefile(outside))
            source = outside / "fixture-excludes"
            local = project / source.name
            for path in (source, local):
                path.write_text("/probe-only\n", encoding="utf-8")
            self.assertTrue(source.resolve().is_relative_to(project.resolve()))
            env = project_git_environment(smoke=True)
            env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home))
            with mock.patch.dict(os.environ, env, clear=True):
                def git(*args):
                    subprocess.run(native_git_argv(project, *args), env=env, check=True, timeout=10)

                git("init", "--quiet", "--template=")
                git("config", "core.excludesFile", str(source))
                self.assertEqual(gitignore_verdicts(project, ("probe-only",), smoke=True), GITIGNORE_PROBE_ERROR)
                git("config", "core.excludesFile", str(local))
                verdicts = gitignore_verdicts(project, ("probe-only",), smoke=True)
                self.assertIsInstance(verdicts, dict)
                self.assertTrue(verdicts["probe-only"].ignored)
            self.assertEqual(source.read_text(encoding="utf-8"), "/probe-only\n")

    @unittest.skipUnless(os.name == "nt", "requires native Windows DACLs")
    def test_windows_smoke_publishes_protected_json_and_markdown(self):
        import re

        import sbtd_migration_files as files
        from tests.retirement_fixture import retirement_fixture_root
        from tests.test_sbtd_retirement import native_file_acl

        for inheritable in (True, False):
            with self.subTest(inheritable=inheritable), tempfile.TemporaryDirectory() as raw:
                base = retirement_fixture_root(raw)
                project, evidence = base / "project", base / "evidence"
                project.mkdir()
                with files._windows_private_creation(inheritable=inheritable) as (attributes, _):
                    files._windows_create_private_directory(evidence, attributes)
                evidence_acl = native_file_acl(evidence)
                owner = evidence_acl.split("G:", 1)[0].removeprefix("O:")
                evidence_dacl = evidence_acl.split("D:", 1)[1]
                flags = "OICI" if inheritable else ""
                self.assertTrue(
                    evidence_dacl.startswith("P") and evidence_dacl.partition("(")[2] == f"A;{flags};FA;;;{owner})",
                    "evidence fixture has the wrong ACL inheritance policy",
                )
                real_run = subprocess.run
                command = onboard_cli_smoke_command(project)
                homes = []

                def observe_scratch(argv, **kwargs):
                    if argv == command:
                        env = kwargs["env"]
                        home = Path(env["HOME"])
                        homes.append(home)
                        self.assertEqual(home.parent, evidence)
                        self.assertEqual(kwargs["cwd"], home)
                        self.assertEqual(list(home.iterdir()), [])
                        for key in ("USERPROFILE", "TMPDIR", "TMP", "TEMP"):
                            self.assertEqual(Path(env[key]), home)
                        home_acl = native_file_acl(home)
                        self.assertTrue(home_acl.startswith(f"O:{owner}G:"), "child HOME owner differs from the fixture owner")
                        home_dacl = home_acl.split("D:", 1)[1]
                        self.assertTrue(
                            home_dacl.startswith("P") and home_dacl.partition("(")[2] == f"A;OICI;FA;;;{owner})",
                            "child HOME lacks a protected, inheritable owner-only DACL",
                        )

                        # Exercise inheritance and cleanup for ordinary child TEMP output.
                        nested = Path(env["TEMP"]) / "temp-output"
                        nested.mkdir()
                        nested_dacl = native_file_acl(nested).split("D:", 1)[1]
                        self.assertTrue(
                            re.fullmatch(rf"[^()]*\(A;[A-Z]*ID[A-Z]*;FA;;;{re.escape(owner)}\)", nested_dacl),
                            "nested TEMP directory did not inherit only the fixture owner's access",
                        )
                        (nested / "marker").write_bytes(b"fixture output")
                    return real_run(argv, **kwargs)

                with mock.patch.object(subprocess, "run", side_effect=observe_scratch):
                    report, summary = run_project_smoke(project, evidence)
                json_path, markdown_path = Path(report["path"]), Path(summary["path"])
                self.assertEqual(markdown_path, json_path.with_suffix(".md"))
                report_dacl = native_file_acl(json_path).split("D:", 1)[1]
                summary_dacl = native_file_acl(markdown_path).split("D:", 1)[1]
                self.assertTrue(report_dacl.startswith("P"), "JSON report DACL is not protected")
                self.assertTrue(
                    summary_dacl.startswith("P") and summary_dacl.partition("(")[2] == report_dacl.partition("(")[2],
                    "Markdown report DACL differs from the protected JSON report policy",
                )
                self.assertEqual(summary["state"], snapshot(markdown_path))
                self.assertEqual(len(homes), 1)
                self.assertFalse(homes[0].exists())
                self.assertCountEqual(evidence.iterdir(), (json_path, markdown_path))
                self.assertTrue(native_file_acl(evidence) == evidence_acl, "evidence directory ACL changed")

    @unittest.skipUnless(os.name == "nt", "requires native Windows DACLs")
    def test_windows_smoke_refuses_unproven_markdown_without_publishing_it(self):
        import sbtd_migration_files as files
        from tests.retirement_fixture import retirement_fixture_root

        for phase in ("home", "markdown"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as raw:
                base = retirement_fixture_root(raw)
                project = base / "project"
                project.mkdir()
                evidence = require_private_directory(base / "evidence", create=True)
                prove_acl = files._win32_acl_private
                before = snapshot(project)
                reports_at_refusal = []

                def refuse_at_phase(handle, me, trusted, *, protected=False):
                    proven = prove_acl(handle, me, trusted, protected=protected)
                    if not protected or not proven:
                        return proven
                    entries = list(evidence.iterdir())
                    reports = [path for path in entries if path.suffix == ".json"]
                    if (phase == "home" and any(path.is_dir() for path in entries)) or (
                        phase == "markdown" and reports
                    ):
                        reports_at_refusal.append(reports)
                        return False
                    return proven

                with (
                    mock.patch.object(files, "_win32_acl_private", side_effect=refuse_at_phase),
                    self.assertRaises(ContractError) as refused,
                ):
                    run_project_smoke(project, evidence)
                self.assertEqual(refused.exception.code, "privacy-unproven")
                published = list(evidence.iterdir())
                if phase == "home":
                    self.assertEqual(published, [], "unproven child HOME must not publish evidence")
                else:
                    self.assertEqual(len(published), 1, "Markdown refusal must preserve only the proven JSON report")
                    report = published[0]
                    self.assertEqual(report.suffix, ".json")
                    self.assertEqual(json.loads(report.read_bytes())["status"], "passed")
                self.assertEqual(reports_at_refusal, [published], "the selected ACL proof must refuse")
                self.assertEqual(snapshot(project), before)

    def test_isolated_check_projects_seals_closed_projection(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw).resolve()
            project = base / "project"
            evidence = _private(base / "evidence")
            project.mkdir()
            marker = project / "marker.txt"
            marker.write_bytes(b"keep-me\n")
            leak = "LEAK-TOKEN-9f3a"
            (project / "package.json").write_text(
                json.dumps({"scripts": {"secret-smoke-cmd": f"echo {leak}"}}),
                encoding="utf-8",
            )
            unrelated = base / "outside-secret.txt"
            unrelated.write_text("SYMLINK-SECRET-not-inspected\n", encoding="utf-8")
            link = project / "unrelated.link"
            link.symlink_to(unrelated)
            before = marker.read_bytes()
            refs = run_project_smoke(project, evidence)
            self.assertEqual(len(refs), 2)
            report, summary = refs
            for ref in refs:
                path = Path(ref["path"])
                self.assertTrue(path.is_relative_to(evidence))
                self.assertEqual(ref["state"]["type"], "file")
                self.assertEqual(
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    ref["state"]["checksum"],
                )
            self.assertEqual(summary["path"], str(Path(report["path"]).with_suffix(".md")))
            report_bytes = Path(report["path"]).read_bytes()
            summary_bytes = Path(summary["path"]).read_bytes()
            for secret in (leak.encode(), b"secret-smoke-cmd", b"SYMLINK-SECRET-not-inspected"):
                self.assertNotIn(secret, report_bytes)
                self.assertNotIn(secret, summary_bytes)
            document = json.loads(report_bytes)
            self.assertEqual(set(document), {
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
            })
            self.assertNotIn("stdout", document)
            self.assertNotIn("stdoutSha256", document)
            self.assertEqual(document["schema"], ONBOARD_CLI_SMOKE_SCHEMA)
            self.assertNotIn("schemaVersion", document)
            self.assertEqual(document["projectRoot"], str(project))
            self.assertEqual(document["sourceRef"], "non-git")
            self.assertIsNone(document["sourceCommit"])
            self.assertEqual(document["status"], "passed")
            self.assertEqual(document["exitCode"], 0)
            self.assertEqual(document["mockStrategy"], "none")
            self.assertEqual(document["onboardVersion"], runtime_versions()["onboard"])
            command = document["command"]
            self.assertEqual(command, onboard_cli_smoke_command(project))
            self.assertEqual(command[1:6], ["-I", "-B", "-X", "utf8", "-c"])
            projection = document["projection"]
            self.assertEqual(projection, {
                "mode": "check-projects",
                "projects": [{"projectRoot": str(project), "sbtd": {"status": "success"}}],
            })
            self.assertEqual(
                document["projectionSha256"],
                hashlib.sha256(canonical_json_bytes(projection)).hexdigest(),
            )
            self.assertEqual(marker.read_bytes(), before)
            self.assertTrue(link.is_symlink())
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "SYMLINK-SECRET-not-inspected\n")
            self.assertFalse(any(path.suffix == ".err" for path in evidence.iterdir()))
            self.assertEqual(sorted(path.suffix for path in evidence.iterdir()), [".json", ".md"])

    def test_native_git_ignores_checkout_path_and_cli_uses_private_scratch(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw).resolve()
            project = base / "project"
            project.mkdir()
            evidence = _private(base / "evidence")
            git = Path(native_git_argv(project)[0])
            subprocess.run(native_git_argv(project, "init", "-b", "main"), check=True, capture_output=True)
            subprocess.run(native_git_argv(project, "-c", "user.name=Fixture", "-c",
                                           "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                                           "commit", "--allow-empty", "-m", "fixture"),
                           check=True, capture_output=True)
            head = subprocess.check_output(native_git_argv(project, "rev-parse", "HEAD"), text=True).strip()
            project_bin = project / "bin"
            project_bin.mkdir()
            alias_dir = base / "native-bin"
            alias_dir.mkdir()
            (alias_dir / git.name).symlink_to(git)
            path = os.pathsep.join((str(project_bin), "bin", "", str(alias_dir)))
            real_run = subprocess.run
            git_calls = []
            scratch_dirs = []

            def observe_call(argv, **kwargs):
                if argv[6:7] == [ONBOARD_CLI_BOOTSTRAP]:
                    scratch = Path(kwargs["env"]["HOME"])
                    scratch_dirs.append(scratch)
                    self.assertEqual(scratch.parent, evidence)
                    self.assertEqual(kwargs["cwd"], scratch)
                    self.assertEqual(kwargs["env"]["PATH"], str(alias_dir))
                    self.assertEqual(kwargs["env"]["SBTD_SMOKE_GIT"], str(git))
                    self.assertEqual(kwargs["env"]["SBTD_PROJECT_SMOKE"], "1")
                    for key in ("TMPDIR", "TMP", "TEMP"):
                        self.assertEqual(kwargs["env"][key], str(scratch))
                else:
                    git_calls.append(Path(argv[0]))
                    self.assertEqual(Path(argv[0]), git)
                    cwd = Path(kwargs["cwd"])
                    if kwargs["env"].get("GIT_DIR") == os.devnull:
                        self.assertFalse(cwd.is_relative_to(project))
                        self.assertNotIn("-C", argv)
                        self.assertEqual(kwargs["env"]["PATH"], str(git.parent))
                    else:
                        self.assertEqual(cwd, git.parent)
                    self.assertFalse(kwargs.get("shell", False))
                return real_run(argv, **kwargs)

            with (
                mock.patch.dict(os.environ, {"PATH": path, "SBTD_PROJECT_SMOKE": "0"}),
                mock.patch.object(subprocess, "run", side_effect=observe_call),
            ):
                reports = run_project_smoke(project, evidence)
            self.assertEqual(len(reports), 2)
            self.assertIn(git, git_calls)
            self.assertEqual(json.loads(Path(reports[0]["path"]).read_bytes())["sourceCommit"], head)
            self.assertEqual(len(scratch_dirs), 1)
            self.assertFalse(scratch_dirs[0].exists())

    def test_linked_checkout_keeps_selected_git_when_verifying_main_checkout(self):
        import shutil
        from sbtd_migration import _project_revision

        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw).resolve()
            main, linked = base / "main", base / "linked"
            main.mkdir()
            image = Path(native_git_argv(main)[0])
            for args in (
                ("init", "-b", "main"),
                ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "fixture"),
                ("worktree", "add", "-b", "topic", str(linked)),
            ):
                subprocess.run(native_git_argv(main, *args), capture_output=True, check=True)
            head = subprocess.check_output(native_git_argv(main, "rev-parse", "HEAD"), text=True).strip()
            other = linked / "tools"
            other.mkdir()
            alternate = other / ("git.exe" if os.name == "nt" else "git")
            shutil.copyfile(image, alternate)
            alternate.chmod(0o700)
            execute = subprocess.run

            def checked_run(argv, **kwargs):
                self.assertEqual(Path(argv[0]), image)
                return execute(argv, **kwargs)

            with (mock.patch.dict(os.environ, PATH=str(other)),
                  mock.patch.object(subprocess, "run", side_effect=checked_run)):
                self.assertEqual(_project_revision(linked, git=image), ("topic", head))

    def test_ref_or_head_change_after_real_check_prevents_publication(self):
        for change in ("ref", "head"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as raw:
                base = Path(raw).resolve()
                project = base / "project"
                project.mkdir()
                evidence = _private(base / "evidence")
                real_run = subprocess.run

                def git(*args):
                    return real_run(
                        native_git_argv(project, *args), check=True, capture_output=True,
                    )

                def commit(message):
                    git(
                        "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", message,
                    )

                git("init", "-b", "main")
                commit("before check")
                checked = []

                def change_after_check(argv, **kwargs):
                    result = real_run(argv, **kwargs)
                    if argv[6:7] == [ONBOARD_CLI_BOOTSTRAP]:
                        self.assertEqual(result.returncode, 0)
                        checked.append(True)
                        if change == "ref":
                            git("symbolic-ref", "HEAD", "refs/heads/other")
                            git("update-ref", "HEAD", "refs/heads/main")
                        else:
                            commit("after check")
                    return result

                with (
                    mock.patch.object(subprocess, "run", side_effect=change_after_check),
                    self.assertRaises(ContractError) as failure,
                ):
                    run_project_smoke(project, evidence)
                self.assertEqual(failure.exception.code, "revision-conflict")
                self.assertEqual(checked, [True])
                self.assertEqual(list(evidence.iterdir()), [])

    def test_unsafe_root_and_unsuccessful_child_write_nothing(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw).resolve()
            evidence = _private(base / "evidence")
            target = base / "real"
            target.mkdir()
            link = base / "link"
            link.symlink_to(target, target_is_directory=True)
            with self.assertRaises(ContractError):
                run_project_smoke(link, evidence)
            self.assertFalse(any(evidence.iterdir()))
            blocked = base / "blocked"
            blocked.mkdir()
            (blocked / ".trellis").mkdir()
            with self.assertRaises(ContractError) as raised:
                run_project_smoke(blocked, evidence)
            self.assertNotEqual(raised.exception.code, "report-acceptance")
            self.assertNotEqual(raised.exception.exit_code, 0)
            self.assertFalse(any(path.suffix == ".json" for path in evidence.iterdir()))
            self.assertFalse((blocked / "AGENTS.md").exists())

    def test_failed_scratch_cleanup_does_not_sign_a_pass(self):
        import shutil
        from tests.retirement_fixture import retirement_fixture_root

        stdout_secret = "STDOUT-SECRET-7c1e"
        fault_secret = "FAULT-SECRET-91ab"
        exit_failure = "check-projects did not exit cleanly"
        disposal = "the check-projects scratch directory could not be removed"
        replaced = "the check-projects scratch directory was replaced"

        def projection(project: Path) -> str:
            return json.dumps({
                "mode": "check-projects",
                "leak": stdout_secret,
                "projects": [{"projectRoot": str(project), "sbtd": {"status": "success"}}],
            })

        def run_case(child, *, cleanup, replace=False):
            with tempfile.TemporaryDirectory() as raw:
                base = retirement_fixture_root(raw)
                project = base / "project"
                project.mkdir()
                evidence = require_private_directory(base / "evidence", create=True)
                home = _private(base / "home")
                command = onboard_cli_smoke_command(project)
                seen = []
                real_run = subprocess.run
                real_remove = shutil.rmtree

                def fake_run(argv, **kwargs):
                    if argv != command:
                        return real_run(argv, **kwargs)
                    scratch = Path(kwargs["cwd"])
                    seen.append(scratch)
                    (scratch / "operator-marker").write_bytes(b"retain")
                    if replace:
                        displaced = scratch.with_name(scratch.name + "-kept")
                        scratch.rename(displaced)
                        scratch.mkdir(mode=0o700)
                        seen.append(displaced)
                    return child(argv, kwargs, project)

                def remove(path, *args, **kwargs):
                    if cleanup == "fail":
                        raise OSError(fault_secret)
                    return real_remove(path, *args, **kwargs)

                with (
                    mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}),
                    mock.patch.object(subprocess, "run", side_effect=fake_run),
                    mock.patch("sbtd_deployment_smoke.shutil.rmtree", side_effect=remove),
                ):
                    with self.assertRaises(ContractError) as caught:
                        run_project_smoke(project, evidence)
                error = caught.exception
                self.assertTrue(seen, error.message)  # A preflight refusal isn't disposal evidence.
                self.assertEqual(error.exit_code, 5)
                self.assertIsNone(error.__cause__)
                self.assertNotIn(stdout_secret, error.message)
                self.assertNotIn(fault_secret, error.message)
                self.assertNotIn(str(seen[0]), error.message)
                self.assertFalse(any(path.suffix in {".json", ".md"} for path in evidence.iterdir()))
                present = seen[0].exists()
                marker = present and (seen[0] / "operator-marker").is_file()
                displaced = len(seen) > 1 and seen[1].exists() and (seen[1] / "operator-marker").is_file()
                return error, present, marker, displaced

        def completed(argv, kwargs, project):
            return subprocess.CompletedProcess(argv, 0, stdout=projection(project), stderr=stdout_secret)

        def nonzero(argv, kwargs, project):
            return subprocess.CompletedProcess(argv, 3, stdout=stdout_secret, stderr=stdout_secret)

        with self.subTest(stage="completed-disposal"):
            error, present, marker, _ = run_case(completed, cleanup="fail")
            self.assertEqual((error.code, error.message), ("native-operation-failed", disposal))
            self.assertTrue(present and marker)

        with self.subTest(stage="nonzero-disposal"):
            error, present, marker, _ = run_case(nonzero, cleanup="fail")
            self.assertEqual(error.code, "native-operation-failed")
            self.assertEqual(error.message, f"{exit_failure}; {disposal}")
            self.assertTrue(present and marker)

        with self.subTest(stage="completed-replaced"):
            error, present, marker, displaced = run_case(completed, cleanup="ok", replace=True)
            self.assertEqual((error.code, error.message), ("state-conflict", replaced))
            self.assertTrue(present and displaced)
            self.assertFalse(marker)


def _migration_arguments(manifest_path: Path, apply_path: Path) -> list[str]:
    return [
        "--migration-manifest",
        str(manifest_path),
        "--migration-apply-receipt",
        str(apply_path),
    ]


def _run_cli(root: Path, home: Path, extra: list[str] | None = None):
    environment = {
        key: os.environ[key]
        for key in (
            "PATH",
            "LANG",
            "LC_ALL",
            "LC_CTYPE",
            "SYSTEMROOT",
            "WINDIR",
            "TMPDIR",
            "TMP",
            "TEMP",
        )
        if key in os.environ
    }
    environment.update(
        HOME=str(home),
        USERPROFILE=str(home),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_DATA_HOME=str(home / "data"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
    )
    return subprocess.run(
        onboard_cli_smoke_command(root) + (extra or []),
        cwd=home,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="strict",
        timeout=120,
        check=False,
    )


def _applied_retained_project(base: Path, name: str = "project", *, git_repository: bool = False):
    root = legacy_project(base, name)
    home = _private(base / "home")
    _private(home / ".codex")
    environment = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "SystemRoot", "WINDIR", "PATHEXT", "TMPDIR", "TMP", "TEMP")
        if key in os.environ
    }
    environment.update(
        HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
        AGENT_SKILLS_DIR=str(home / ".agent/skills"),
        GIT_CONFIG_NOSYSTEM="1",
    )
    if git_repository:
        subprocess.run(native_git_argv(root, "init", "--quiet", "-b", "main"), env=environment, check=True)
        subprocess.run(
            native_git_argv(
                root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "base",
            ),
            env=environment,
            check=True,
        )
    vault_path = base / "vault"
    vault = require_private_directory(vault_path, create=True) if os.name == "nt" else _private(vault_path)
    evidence_path = base / "evidence"
    evidence = require_private_directory(evidence_path, create=True) if os.name == "nt" else _private(evidence_path)
    with mock.patch.dict(os.environ, environment, clear=True):
        manifest = plan_migration(
            [root], vault, "fixture-custodian", None, tool_versions=runtime_versions(),
            deployment_mode="init", deployment_platform="codex",
        )
        payload = manifest["payload"]
        for operations in (payload["shared_operations"], *(p["private_operations"] for p in payload["projects"])):
            for operation in operations:
                if not Path(operation["target"]).resolve().is_relative_to(base.resolve()):
                    raise AssertionError("migration fixture planned a write outside its temporary directory")
        manifest_path = evidence / "manifest.json"
        manifest_path.write_bytes(canonical_json_bytes(manifest))
        applied, code = apply_migration(
            manifest_path, confirmed=True, no_routing_approvals=True
        )
    if code != 0 or applied.get("status") != "applied":
        raise AssertionError(applied)
    receipt = applied["migration"]["apply_receipt"]
    apply_path = evidence / f"apply-{receipt['apply_id']}.json"
    if not apply_path.is_file() or json.loads(apply_path.read_text()) != receipt:
        raise AssertionError("the real apply receipt was not saved")
    return root, evidence, manifest_path, apply_path


class BoundMigrationSmokeTests(unittest.TestCase):
    def test_missing_pinned_git_returns_a_blocked_cli_document(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            home, project = base / "home", base / "project"
            home.mkdir()
            project.mkdir()
            env = {name: os.environ[name] for name in ("PATH", "SystemRoot", "WINDIR") if name in os.environ}
            env.update(HOME=str(home), USERPROFILE=str(home), TMPDIR=str(home), SBTD_PROJECT_SMOKE="1",
                       SBTD_SMOKE_GIT=str(base / "missing-git"))
            result = subprocess.run(onboard_cli_smoke_command(project), cwd=home, env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 2, result.stderr)
            state = json.loads(result.stdout)["projects"][0]["sbtd"]
            self.assertEqual(state["status"], "blocked")
            self.assertIsNone(state["legacyPresent"])
            self.assertEqual(list(project.iterdir()), [])

    def test_bound_batch_pins_only_one_git_outside_every_selected_root(self):
        import contextlib
        import io

        import onboard
        from tests.test_sbtd_migration_rc3_deploy import _Batch

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            sibling = legacy_project(base, "sibling")
            roots = [batch.root, sibling]
            mode = "init-projects"
            environment = {
                key: os.environ[key]
                for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                if key in os.environ
            } | batch.environment
            with mock.patch.dict(os.environ, environment, clear=True):
                image = Path(native_git_argv(batch.root)[0])
                for args in (
                    ("init", "--quiet", "-b", "main"),
                    ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "fixture"),
                ):
                    subprocess.run(
                        native_git_argv(batch.root, *args, git=image),
                        env=onboard.project_git_environment(smoke=True), check=True, capture_output=True,
                    )
                manifest = plan_migration(
                    roots, batch.vault, "fixture", None, tool_versions=runtime_versions(), deployment_mode=mode,
                )
                manifest_path, apply_path = batch.apply(manifest, "plan")

            tools = sibling / "tools"
            tools.mkdir()
            candidate = tools / ("git.exe" if os.name == "nt" else "git")
            with image.open("rb") as stream:
                candidate.write_bytes(stream.read(4))  # A native header, not runnable code.
            candidate.chmod(0o700)
            environment["PATH"] = os.pathsep.join((str(tools), environment.get("PATH", "")))
            real_run, real_locate = subprocess.run, onboard._native_git_location
            discoveries, git_calls, children = [], [], []

            def locate(root, *args, **kwargs):
                if kwargs.get("git") is None and os.environ.get("SBTD_PROJECT_SMOKE") != "1":
                    discoveries.append(root)
                return real_locate(root, *args, **kwargs)

            def observe(argv, **kwargs):
                if Path(argv[0]) == Path(sys.executable):
                    self.assertEqual(kwargs["env"]["SBTD_SMOKE_GIT"], str(image))
                    if ONBOARD_CLI_BOOTSTRAP in argv:
                        children.append(argv)
                else:
                    self.assertEqual(Path(argv[0]), image, argv)
                    git_calls.append(argv)
                return real_run(argv, **kwargs)

            def cli(*args):
                discoveries.clear()
                git_calls.clear()
                children.clear()
                with (mock.patch.object(sys, "argv", ["onboard", *args, "--json"]),
                      contextlib.redirect_stdout(io.StringIO()) as stdout):
                    code = onboard.main()
                return code, json.loads(stdout.getvalue())

            def verify(evidence):
                code, verified = cli(
                    "migration", "--phase", "verify", "--manifest", str(manifest_path),
                    "--apply-receipt", str(apply_path), "--deployment-evidence", str(evidence),
                )
                self.assertEqual((code, verified["status"]), (0, "verified"), verified)
                self.assertEqual(discoveries, [batch.root])
                self.assertTrue(any("ls-files" in args for args in git_calls))
                self.assertFalse(children, "verification must not rerun smoke")

            output = batch.evidence / "deployment.json"
            reconciled = batch.evidence / "reconciled.json"
            context = _migration_arguments(manifest_path, apply_path)
            with (mock.patch.dict(os.environ, environment, clear=True),
                  mock.patch.object(onboard, "_native_git_location", side_effect=locate),
                  mock.patch.object(subprocess, "run", side_effect=observe)):
                code, deployed = cli(
                    mode, "--yes", "--projects-root", ",".join(map(str, roots)), *context,
                    "--deployment-evidence-out", str(output),
                )
                self.assertEqual((code, deployed["status"]), (0, "succeeded"), deployed)
                self.assertEqual(discoveries, [batch.root])
                self.assertEqual(len(children), 2)
                self.assertTrue(any("config" in args for args in git_calls))
                self.assertTrue(any("ls-files" in args for args in git_calls))
                self.assertTrue(any("symbolic-ref" in args for args in git_calls))
                verify(output)

                output.unlink()
                code, observation = cli(
                    "migration", "--phase", "reconcile", "--yes",
                    "--manifest", str(manifest_path), "--apply-receipt", str(apply_path),
                    "--missing-deployment-evidence", str(output), "--deployment-evidence-out", str(reconciled),
                )
                self.assertEqual((code, observation["status"]), (0, "reconciled"), observation)
                self.assertEqual(discoveries, [batch.root])
                self.assertEqual(len(children), 2)
                verify(reconciled)

                check = ("check-projects", "--projects-root", str(batch.root), *context)
                code, project = cli(*check)
                self.assertEqual((code, project["projects"][0]["sbtd"]["status"]), (0, "success"), project)
                self.assertEqual(discoveries, [batch.root])
                with mock.patch.dict(os.environ, SBTD_PROJECT_SMOKE="1", SBTD_SMOKE_GIT=str(candidate)):
                    code, refused = cli(*check)
                self.assertEqual((code, refused["projects"][0]["sbtd"]["status"]), (2, "blocked"), refused)
                self.assertFalse(git_calls)
            self.assertFalse(output.exists())
            self.assertTrue(reconciled.is_file())

    def test_second_project_git_scope_checked_before_revision_and_again_before_write(self):
        from sbtd_deployment import execute_migration_deployment, load_deployment_context
        from tests.test_sbtd_migration_rc3_deploy import _Batch

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            batch = _Batch(base)
            roots = [batch.root, legacy_project(base, "project-two")]
            environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP") if key in os.environ}
            with mock.patch.dict(os.environ, environment | batch.environment, clear=True):
                manifest = plan_migration(
                    roots, batch.vault, "fixture", None, tool_versions=runtime_versions(),
                    deployment_mode="init", deployment_platform="codex",
                )
                inputs = batch.apply(manifest, "plan")
                output = batch.evidence / "deployment.json"

                def load():
                    return load_deployment_context(*inputs, output, previous_path=None, mode="init",
                                                   roots=roots, hooks_authorized=False)

                context = load()
                admin = roots[1] / ".git"
                admin.mkdir()
                (admin / "config").write_text('[include]\n\tpath = ../outside-config\n', encoding="utf-8")
                before = snapshot(base)
                with mock.patch("sbtd_migration._project_revision", side_effect=AssertionError("unexpected revision read")):
                    with self.assertRaises(ContractError) as refused:
                        load()
                    self.assertEqual(refused.exception.code, "unsafe-path")
                with self.assertRaises(ContractError) as refused:
                    execute_migration_deployment(context)
                self.assertEqual(refused.exception.code, "unsafe-path")
                self.assertEqual(snapshot(base), before)

    def test_non_migration_retained_tree_is_real_cli_exit_two(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = base / "project"
            (root / ".trellis").mkdir(parents=True)
            home = _private(base / "home")
            before = snapshot(root)
            completed = _run_cli(root, home)
            self.assertEqual(completed.returncode, 2, completed)
            document = json.loads(completed.stdout)
            self.assertEqual(document["mode"], "check-projects")
            self.assertEqual(len(document["projects"]), 1)
            project = document["projects"][0]
            self.assertEqual(project["projectRoot"], str(root))
            self.assertEqual(project["sbtd"]["status"], "needs-user")
            self.assertTrue(project["sbtd"]["legacyPresent"])
            self.assertEqual(snapshot(root), before)

    def test_real_bound_apply_succeeds_without_project_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest_path, apply_path = _applied_retained_project(base, "项目-é")
            cli_home = _private(base / "cli-home")
            arguments = _migration_arguments(manifest_path, apply_path)
            retained_before = snapshot(root / ".trellis")
            before = snapshot(root)
            manifest_before = manifest_path.read_bytes()
            apply_before = apply_path.read_bytes()

            completed = _run_cli(root, cli_home, arguments)
            self.assertEqual(completed.returncode, 0, completed)
            checked = json.loads(completed.stdout)["projects"][0]
            self.assertEqual(checked["projectRoot"], str(root))
            self.assertEqual(checked["sbtd"]["status"], "success")
            self.assertTrue(checked["sbtd"]["legacyPresent"])
            self.assertEqual(snapshot(root), before)

            retained = str(root / ".trellis")
            with (
                mock.patch.dict(os.environ, {key: retained for key in ("TMPDIR", "TMP", "TEMP")}),
                mock.patch.object(tempfile, "tempdir", retained),
            ):
                refs = run_project_smoke(
                    root, evidence, context_paths=(manifest_path, apply_path)
                )
            self.assertEqual(len(refs), 2)
            document = json.loads(Path(refs[0]["path"]).read_bytes())
            self.assertEqual(document["schema"], ONBOARD_CLI_SMOKE_BOUND_SCHEMA)
            producer = document["producer"]
            self.assertEqual(
                set(producer), {"imageSha256", "invocationSha256", "manifestSha256", "applySha256"}
            )
            self.assertEqual(producer["manifestSha256"], hashlib.sha256(manifest_before).hexdigest())
            self.assertEqual(producer["applySha256"], hashlib.sha256(apply_before).hexdigest())
            self.assertEqual(document["projectRoot"], str(root))
            self.assertEqual(document["status"], "passed")
            self.assertEqual(document["exitCode"], 0)
            self.assertEqual(
                document["command"], onboard_cli_smoke_command(root) + arguments
            )
            self.assertEqual(
                document["projection"],
                {
                    "mode": "check-projects",
                    "projects": [
                        {"projectRoot": str(root), "sbtd": {"status": "success"}}
                    ],
                },
            )
            self.assertTrue((root / ".trellis").is_dir())
            self.assertEqual(snapshot(root / ".trellis"), retained_before)
            self.assertEqual(snapshot(root), before)
            self.assertEqual(manifest_path.read_bytes(), manifest_before)
            self.assertEqual(apply_path.read_bytes(), apply_before)

    def _assert_bound_smoke_blocked(
        self,
        root: Path,
        evidence: Path,
        manifest_path: Path,
        apply_path: Path,
    ):
        retained_before = snapshot(root / ".trellis")
        with self.assertRaises(ContractError) as raised:
            run_project_smoke(
                root, evidence, context_paths=(manifest_path, apply_path)
            )
        self.assertNotEqual(raised.exception.exit_code, 0)
        self.assertEqual(snapshot(root / ".trellis"), retained_before)
        self.assertEqual(list(evidence.glob("onboard-cli-smoke-*")), [])

    def test_drift_foreign_root_and_bad_receipts_cannot_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest_path, apply_path = _applied_retained_project(base)

            foreign = base / "foreign"
            (foreign / ".trellis").mkdir(parents=True)
            self._assert_bound_smoke_blocked(
                foreign, evidence, manifest_path, apply_path
            )

            bad_path = evidence / "bad-apply.json"
            bad_path.write_bytes(b"{")
            self._assert_bound_smoke_blocked(root, evidence, manifest_path, bad_path)

            incomplete_path = evidence / "incomplete-apply.json"
            incomplete_path.write_bytes(
                canonical_json_bytes(
                    {"apply_id": json.loads(apply_path.read_text())["apply_id"]}
                )
            )
            self._assert_bound_smoke_blocked(
                root, evidence, manifest_path, incomplete_path
            )

            linked_path = evidence / "linked-apply.json"
            linked_path.symlink_to(apply_path)
            self._assert_bound_smoke_blocked(root, evidence, manifest_path, linked_path)
            self.assertTrue(linked_path.is_symlink())

            journal = root / ".trellis/workspace/dev01/journal-1.md"
            journal.write_bytes(journal.read_bytes() + b"unrecorded drift\n")
            self._assert_bound_smoke_blocked(root, evidence, manifest_path, apply_path)

    def test_links_and_active_state_errors_cannot_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest_path, apply_path = _applied_retained_project(base)
            pointer = root / ".sbtd/active-task.json"
            self.assertFalse(pointer.exists())

            pointer.write_bytes(b"{")
            self._assert_bound_smoke_blocked(root, evidence, manifest_path, apply_path)
            self.assertEqual(pointer.read_bytes(), b"{")

            pointer.unlink()
            outside = base / "outside-active.json"
            outside.write_bytes(b"{}\n")
            pointer.symlink_to(outside)
            self._assert_bound_smoke_blocked(root, evidence, manifest_path, apply_path)
            self.assertTrue(pointer.is_symlink())
            self.assertEqual(outside.read_bytes(), b"{}\n")

    def test_bound_cli_contains_optional_project_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, _, manifest, applied = _applied_retained_project(base)
            home = _private(base / "cli-home")
            arguments = _migration_arguments(manifest, applied)
            outside = base / "metadata"
            (outside / "tests/e2e").mkdir(parents=True)
            package = root / "package.json"
            data = json.dumps({
                "dependencies": {"react": "fixture", "@playwright/test": "fixture"},
                "scripts": {"e2e": "playwright test --fixture-only"},
            })
            (outside / package.name).write_text(data, encoding="utf-8")
            package.symlink_to(outside / package.name)
            (root / "components.json").write_text("{}", encoding="utf-8")
            (outside / "playwright.config.ts").touch()
            (root / "playwright.config.ts").symlink_to(outside / "playwright.config.ts")
            (root / "tests").symlink_to(outside / "tests", target_is_directory=True)
            (outside / "python-project").touch()
            (root / "pyproject.toml").symlink_to(outside / "python-project")
            completed = _run_cli(root, home, arguments)
            self.assertEqual(completed.returncode, 0, completed)
            project = json.loads(completed.stdout)["projects"][0]
            self.assertFalse(project["playwright"]["applicable"])
            self.assertFalse(project["reactBits"]["applicable"])
            self.assertNotIn("playwright test --fixture-only", completed.stdout)
            self.assertFalse(any("pyproject.toml" in row["markers"] for row in project["languages"]))

            ordinary = _run_cli(root, home, ())
            unbound = json.loads(ordinary.stdout)["projects"][0]
            self.assertTrue(unbound["playwright"]["installed"])
            self.assertTrue(unbound["reactBits"]["applicable"])
            self.assertTrue(any("pyproject.toml" in row["markers"] for row in unbound["languages"]))

            package.unlink()
            (root / "local-package.json").write_text(data, encoding="utf-8")
            package.symlink_to("local-package.json")
            completed = _run_cli(root, home, arguments)
            self.assertEqual(completed.returncode, 0, completed)
            project = json.loads(completed.stdout)["projects"][0]
            self.assertTrue(project["playwright"]["installed"])
            self.assertEqual(project["playwright"]["configPaths"], [])
            self.assertEqual(project["playwright"]["e2ePaths"], [])
            self.assertTrue(project["reactBits"]["applicable"])

    def test_bound_smoke_refuses_new_ancestor_before_querying_its_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest, applied = _applied_retained_project(base)
            ancestor_git = base / ".git"
            ancestor_git.mkdir()
            with mock.patch("sbtd_migration._project_revision", side_effect=AssertionError("unexpected Git query")):
                with self.assertRaises(ContractError) as refused:
                    run_project_smoke(root, evidence, context_paths=(manifest, applied))
            self.assertEqual(refused.exception.code, "unsafe-path")
            self.assertEqual(list(ancestor_git.iterdir()), [])

    def test_directory_form_git_rejects_external_common_dir_before_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest, applied = _applied_retained_project(base, git_repository=True)
            external = base / "unselected-admin"
            external.mkdir()
            pointer = root / ".git/commondir"
            pointer.write_text(str(external) + "\n", encoding="utf-8")
            with mock.patch("sbtd_migration._project_revision", side_effect=AssertionError("unexpected Git query")):
                with self.assertRaises(ContractError) as refused:
                    run_project_smoke(root, evidence, context_paths=(manifest, applied))
            self.assertEqual(refused.exception.code, "unsafe-path")
            self.assertEqual(list(external.iterdir()), [])

    def test_bound_smoke_refuses_symlinked_repository_config(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest, applied = _applied_retained_project(base, git_repository=True)
            config = root / ".git/config"
            outside = base / "external-git-config"
            config.rename(outside)
            config.symlink_to(outside)
            before = outside.read_bytes()
            with self.assertRaises(ContractError) as refused:
                run_project_smoke(root, evidence, context_paths=(manifest, applied))
            self.assertEqual(refused.exception.code, "unsafe-path")
            self.assertEqual(outside.read_bytes(), before)
            self.assertTrue(config.is_symlink())

    def test_complete_ignore_rules_do_not_bypass_git_include_preflight(self):
        for relative, key in (("config", "include.path"), ("config.worktree", "includeIf.onbranch:main.path")):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                root, evidence, manifest, applied = _applied_retained_project(base, git_repository=True)
                outside = base / "not-in-project"
                outside.write_bytes(b"[core]\n\tfilemode = true\n")
                subprocess.run(native_git_argv(root, "config", "--file", str(root / ".git" / relative),
                                               key, str(outside)), check=True)
                with self.assertRaises(ContractError) as refused:
                    run_project_smoke(root, evidence, context_paths=(manifest, applied))
                self.assertEqual(refused.exception.code, "unsafe-path")
                self.assertEqual(outside.read_bytes(), b"[core]\n\tfilemode = true\n")

    def test_bound_smoke_does_not_accept_an_external_repository_excludes_file(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, _, manifest, applied = _applied_retained_project(base, git_repository=True)
            home = _private(base / "cli-home")
            rules = root / ".gitignore"
            lines = rules.read_text(encoding="utf-8").splitlines()
            rules.write_text("\n".join(line for line in lines if line != "/graft") + "\n", encoding="utf-8")
            (root / "graft").mkdir()
            outside = base / "external-ignore"
            outside.write_text("/graft\n", encoding="utf-8")
            subprocess.run(native_git_argv(root, "config", "core.excludesFile", str(outside)), check=True)
            checked = _run_cli(root, home, _migration_arguments(manifest, applied))
            self.assertEqual(checked.returncode, 2, checked)
            self.assertNotEqual(json.loads(checked.stdout)["projects"][0]["sbtd"]["status"], "success")
            self.assertEqual(outside.read_bytes(), b"/graft\n")

            subprocess.run(native_git_argv(root, "config", "--unset", "core.excludesFile"), check=True)
            info_exclude = root / ".git/info/exclude"
            info_exclude.unlink(missing_ok=True)
            info_exclude.symlink_to(outside)
            linked = _run_cli(root, home, _migration_arguments(manifest, applied))
            self.assertEqual(linked.returncode, 2, linked)
            self.assertNotEqual(json.loads(linked.stdout)["projects"][0]["sbtd"]["status"], "success")
            self.assertTrue(info_exclude.is_symlink())
            self.assertEqual(outside.read_bytes(), b"/graft\n")

    def test_bound_smoke_reads_split_index_without_refreshing_live_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest, applied = _applied_retained_project(base, git_repository=True)
            home = _private(base / "cli-home")
            # Use a repository exclude so the missing template rule triggers both checks.
            ignore = root / ".gitignore"
            rules = ignore.read_text(encoding="utf-8").splitlines()
            ignore.write_text("\n".join(rule for rule in rules if rule != "/graft") + "\n", encoding="utf-8")
            (root / ".git/info/exclude").write_text("/graft\n", encoding="utf-8")
            entry = root / "graft/example"
            entry.parent.mkdir()
            entry.write_text("retained content\n", encoding="utf-8")

            def git(*args):
                return subprocess.check_output(native_git_argv(root, *args), encoding="utf-8").strip()

            git("add", ".gitignore")
            git("update-index", "--split-index")

            def live_index_times():
                shared = Path(git("rev-parse", "--path-format=absolute", "--shared-index-path"))
                self.assertTrue(shared.is_file(), shared)
                os.utime(shared, (946684800, 946684800))
                return {path: path.stat().st_mtime_ns for path in (shared, root / ".git/index")}

            before = live_index_times()
            refs = run_project_smoke(root, evidence, context_paths=(manifest, applied))
            self.assertEqual(len(refs), 2)
            self.assertEqual({path: path.stat().st_mtime_ns for path in before}, before)

            git("add", "-f", "--", "graft/example")
            before = live_index_times()
            completed = _run_cli(root, home, _migration_arguments(manifest, applied))
            self.assertEqual(completed.returncode, 2, completed)
            state = json.loads(completed.stdout)["projects"][0]["sbtd"]
            self.assertIn("data is tracked", state["reason"])
            self.assertEqual({path: path.stat().st_mtime_ns for path in before}, before)


    @unittest.skipUnless(sys.platform == "darwin", "requires native Darwin ACLs")
    def test_darwin_bound_smoke_refuses_unproved_child_home_before_launch(self):
        from tests.test_sbtd_native_cleanup_privacy import _darwin_acl, _set_darwin_acl

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root, evidence, manifest, applied = _applied_retained_project(base, git_repository=True)
            output = _private(base / "smoke")
            home = base / "home"
            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(home),
                "CODEX_HOME": str(home / ".codex"),
                "AGENT_SKILLS_DIR": str(home / ".agent/skills"),
                "TMPDIR": str(base),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
            }
            context = (manifest, applied)
            command = onboard_cli_smoke_command(root, context_paths=context)
            run, mkdtemp = subprocess.run, tempfile.mkdtemp
            rule = "everyone allow readattr"
            original = snapshot(root)
            retained = snapshot(base / "vault")
            artifacts = snapshot(evidence)

            def refuse_child(argv, **kwargs):
                self.assertNotEqual(argv, command, "unproved child HOME reached check-projects")
                return run(argv, **kwargs)

            def create_home_with_acl(*args, **kwargs):
                created = mkdtemp(*args, **kwargs)
                if Path(created).parent == output:
                    _set_darwin_acl(Path(created), rule)
                return created

            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch.object(subprocess, "run", refuse_child):
                    for phase, setup in (
                        ("evidence directory", _darwin_acl(output, rule)),
                        ("new child HOME", mock.patch.object(tempfile, "mkdtemp", create_home_with_acl)),
                    ):
                        with self.subTest(phase=phase), setup:
                            with self.assertRaises(ContractError) as refused:
                                run_project_smoke(root, output, context_paths=context)
                            self.assertEqual(refused.exception.code, "privacy-unproven")
                            self.assertEqual(list(output.iterdir()), [])
                            self.assertEqual(snapshot(root), original)
                            self.assertEqual(snapshot(base / "vault"), retained)
                            self.assertEqual(snapshot(evidence), artifacts)
                reports = run_project_smoke(root, output, context_paths=context)
            self.assertEqual(json.loads(Path(reports[0]["path"]).read_bytes())["status"], "passed")
            self.assertCountEqual(output.iterdir(), [Path(report["path"]) for report in reports])
            self.assertEqual(snapshot(root), original)
            self.assertEqual(snapshot(base / "vault"), retained)
            self.assertEqual(snapshot(evidence), artifacts)


if __name__ == "__main__":
    unittest.main()
