import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import compare_rc3_host_captures as read_capture
from tests import compare_rc3_write_captures as write_capture


class ReadOnlyCaptureComparisonTests(unittest.TestCase):
    def record_fixture(self, root, body):
        fixture = root / "fixture"
        source = fixture / "package" / "scripts" / "onboard.py"
        source.parent.mkdir(parents=True)
        source.write_text(body, encoding="utf-8")
        for name in ("home", "tmp", "project", "skills"):
            (fixture / name).mkdir()
        output = root / "captures"
        output.mkdir()
        return fixture, source, output

    @unittest.skipUnless(os.name == "posix", "POSIX read capture")
    def test_read_capture_rejects_cwd_and_package_side_effects(self):
        for destination in ("Path.cwd()", "Path(__file__).parents[1]"):
            with self.subTest(destination=destination), tempfile.TemporaryDirectory() as directory:
                fixture, source, output = self.record_fixture(
                    Path(directory).resolve(),
                    "from pathlib import Path\n"
                    f"({destination} / 'unexpected').write_bytes(b'side effect')\n"
                    "print('{}')\n",
                )
                with self.assertRaisesRegex(ValueError, "changed the fixture or package"):
                    read_capture.record(output, "rc2", source, fixture / "project", fixture / "skills")
                receipt = json.loads((output / "rc2-codex-check.argv.json").read_bytes())
                before = "fixtureBefore" if destination == "Path.cwd()" else "packageBefore"
                self.assertNotEqual(receipt[before], receipt[before.removesuffix("Before") + "After"])
                self.assertEqual((output / "rc2-codex-check.json").read_bytes(), b"{}\n")

    @unittest.skipUnless(os.name == "posix", "POSIX read capture")
    def test_read_capture_refuses_results_inside_measured_fixture_before_spawn(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture, source, _ = self.record_fixture(Path(directory).resolve(), "raise RuntimeError('must not start')\n")
            for output in (fixture, fixture / "project", source.parent, fixture.parent):
                with self.subTest(output=output), self.assertRaisesRegex(ValueError, "outside the measured fixture"):
                    read_capture.record(output, "rc2", source, fixture / "project", fixture / "skills")

    @unittest.skipUnless(os.name == "posix", "POSIX read capture")
    def test_record_exposes_only_native_git_on_path(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture, source, output = self.record_fixture(
                Path(directory).resolve(),
                "import json, os, shutil\n"
                "from pathlib import Path\n"
                "search = os.get_exec_path()\n"
                "git = shutil.which('git')\n"
                "print(json.dumps({'tools': sorted(p.name for p in Path(search[0]).iterdir()) "
                "if len(search) == 1 else [], 'git': str(Path(git).resolve()) if git else None}))\n",
            )
            read_capture.record(output, "rc2", source, fixture / "project", fixture / "skills")
            native = shutil.which("git", path=os.defpath)
            self.assertIsNotNone(native)
            for host in ("codex", "omp"):
                for action in ("check", "plan"):
                    observed = json.loads((output / f"rc2-{host}-{action}.json").read_bytes())
                    self.assertEqual(observed, {"tools": ["git"], "git": str(Path(native).resolve())})

    @unittest.skipUnless(os.name == "posix", "POSIX read capture")
    def test_record_refuses_fixture_path_with_path_separator(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / f"path{os.pathsep}entry"
            fixture, source, output = self.record_fixture(root, "print('{}')\n")
            with self.assertRaisesRegex(ValueError, "cannot be represented as one PATH entry"):
                read_capture.record(output, "rc2", source, fixture / "project", fixture / "skills")
            self.assertEqual(list(output.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX archive evidence")
    def test_compare_rejects_unchanged_package_outside_declared_archive(self):
        git = write_capture.native_git()
        commit = write_capture.local_git(git, "rev-parse", "HEAD").decode().strip()
        tree = write_capture.local_git(git, "rev-parse", f"{commit}:{write_capture.PACKAGE}").decode().strip()
        with tempfile.TemporaryDirectory() as directory:
            fixture, source, output = self.record_fixture(
                Path(directory).resolve(),
                "import json, sys\nprint(json.dumps({'mode': sys.argv[1]}, indent=2))\n",
            )
            read_capture.record(output, "rc2", source, fixture / "project", fixture / "skills")
            receipt_path = output / "rc2-codex-plan.argv.json"
            receipt = json.loads(receipt_path.read_bytes())
            self.assertEqual(receipt["packageBefore"], receipt["packageAfter"])
            archived = write_capture.archived_package(git, commit, tree, extract_to=fixture.parent)
            with self.assertRaisesRegex(ValueError, "does not match the declared Git archive"):
                read_capture.verify_package_capture(output, "rc2", archived)

            measured = write_capture.tree(fixture.parent / write_capture.PACKAGE)
            (output / "rc2-package-tree.json").write_bytes(write_capture.encode(measured, indent=2))
            digest = read_capture.verify_package_capture(output, "rc2", archived)
            with self.assertRaisesRegex(ValueError, "does not match its archive-bound inventory"):
                read_capture.compare(output, "codex", "plan", ("", ""), (digest, ""))

    @unittest.skipUnless(os.name == "posix", "POSIX capture reader")
    def test_compare_rejects_pre_whole_fixture_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            stdout = b'{\n  "mode": "plan",\n  "platform": "Darwin"\n}\n'
            (output / "rc2-codex-plan.json").write_bytes(stdout)
            (output / "rc2-codex-plan.argv.json").write_text(json.dumps({
                "argv": [sys.executable, "-B", "-X", "utf8", "onboard.py", "plan", "--platform", "codex"],
                "sha256": hashlib.sha256(stdout).hexdigest(),
                "fixtureBefore": "0" * 64, "fixtureAfter": "0" * 64,
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "whole-fixture capture provenance"):
                read_capture.compare(output, "codex", "plan", ("", ""), ("", ""))

    @unittest.skipUnless(os.name == "posix", "POSIX capture reader")
    def test_windows_record_is_explicitly_unsupported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stdout = json.dumps({"mode": "plan", "platform": "Windows"}, indent=2).replace("\n", "\r\n").encode() + b"\r\n"
            (root / "rc2-codex-plan.json").write_bytes(stdout)
            (root / "rc2-codex-plan.argv.json").write_text(json.dumps({
                "argv": ["python", "-B", "-X", "utf8", "onboard.py", "plan", "--platform", "codex"],
                "sha256": hashlib.sha256(stdout).hexdigest(),
                "fixtureBefore": "0" * 64,
                "fixtureAfter": "0" * 64,
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not support Windows captures"):
                read_capture.compare(root, "codex", "plan", ("", ""), ("", ""))


class WriteCaptureBoundaryTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "POSIX write capture")
    def test_write_capture_refuses_scratch_with_path_separator(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scratch = root / f"tmp{os.pathsep}split"
            scratch.mkdir()
            output = root / "results"
            # No repository or release tags: path refusal must not depend on Git.
            with mock.patch.object(tempfile, "tempdir", str(scratch)), mock.patch.object(write_capture, "ROOT", root):
                with self.assertRaisesRegex(ValueError, "cannot be represented as one PATH entry"):
                    write_capture.write_parity(output, None)
            self.assertFalse(output.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX write capture")
    def test_top_level_writes_and_unexpected_private_evidence_cannot_be_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            vault = work / "vault"
            known = write_capture.write(vault / "receipt.json", b"{}")
            before = write_capture.user_tree(work, vault)
            write_capture.write(work / "surprise.txt", b"user scope")
            after = write_capture.user_tree(work, vault)
            self.assertIn("surprise.txt", after)
            with self.assertRaisesRegex(ValueError, "outside the selected fixture targets"):
                write_capture.require_untouched_sections(before, after, "home", "project", "skills")
            write_capture.private_tree(vault, [known])
            write_capture.write(vault / "extra" / "receipt.json", b"not an authorized path")
            with self.assertRaisesRegex(ValueError, "unexpected private evidence entries"):
                write_capture.private_tree(vault, [known])

    @unittest.skipUnless(os.name == "posix", "POSIX write capture")
    def test_write_capture_rejects_output_inside_the_fixture_and_preserves_raw_crlf(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve() / "fixture"
            output = work.parent / "results"
            work.mkdir()
            output.mkdir()
            raw = b'{"blocked": false}\r\n'
            argv = [sys.executable, "-IB", "-c", f"import sys; sys.stdout.buffer.write({raw!r})"]
            with self.assertRaisesRegex(ValueError, "outside the measured fixture"):
                write_capture.capture(work, "apply", argv, work=work, env={})
            self.assertEqual(list(work.iterdir()), [])
            with self.assertRaisesRegex(ValueError, "exact single JSON representation"):
                write_capture.capture(output, "apply", argv, work=work, env={})
            self.assertEqual((output / "apply.json").read_bytes(), b'{"blocked": false}\r\n')

    def test_exact_json_bytes_distinguish_unicode_separators_and_boolean_numbers(self):
        for old, new in (
            ({"value": "a\u2028b"}, {"value": "a\u2029b"}),
            ({"stop": False}, {"stop": 0}),
            ({"a": 1, "b": 2}, {"b": 2, "a": 1}),
        ):
            with self.subTest(old=old, new=new), self.assertRaisesRegex(ValueError, "unexpected difference"):
                write_capture.same(old, new, "normalized stdout")
        with self.assertRaisesRegex(ValueError, "unexpected difference"):
            write_capture.same({"stop": False}, {"stop": 0}, "retirement disclosure", canonical=True)

    def test_upgrade_checksum_allowlist_preserves_nested_key_order(self):
        def captured(checksum, package_checksum, *, shuffle=None, extra=None):
            desired = {"type": "file", "checksum": checksum}
            row = {
                "desired": {"checksum": checksum, "type": "file"},
                "after": desired.copy(),
                "mechanical_after": desired.copy(),
            }
            resource = {"source": {"state": desired.copy()}, "desired": desired.copy()}
            executor = {"package_state": {"type": "directory", "checksum": package_checksum}}
            states = {
                "plan source": resource["source"]["state"], "plan desired": resource["desired"],
                "executor": executor["package_state"], **row,
            }
            if shuffle is not None:
                state = states[shuffle]
                first = next(iter(state))
                state[first] = state.pop(first)
            if extra is not None:
                states[extra]["unreviewed"] = True
            write_capture.normalize_upgrade_states(resource, row, executor, desired, package_checksum)
            return resource, row, executor

        released = captured("1" * 64, "2" * 64)
        self.assertEqual(write_capture.encode(released), write_capture.encode(captured("3" * 64, "4" * 64)))
        for field in ("plan source", "plan desired", "desired", "after", "mechanical_after", "executor"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "unexpected difference"):
                write_capture.same(released, captured("3" * 64, "4" * 64, shuffle=field), "upgrade parity")
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "differs from"):
                captured("3" * 64, "4" * 64, extra=field)

    def test_upgrade_baseline_parity_preserves_order_and_verified_version_deltas(self):
        def file(body):
            return [stat.S_IFREG | 0o644, 1, 1, hashlib.sha256(body).hexdigest(), 0]

        sources = {
            "rc2": {"scripts/onboard.py": file(b"released"), "scripts/retired.py": file(b"old")},
            "rc3": {"scripts/added.py": file(b"new"), "scripts/extra.py": file(b"extra"),
                    "scripts/onboard.py": file(b"candidate")},
        }

        def capture(version):
            checksum = hashlib.sha256(version.encode()).hexdigest()
            return {
                "schema_version": 1,
                "baseline_id": f"sha256:{checksum}",
                "source": {"path": "/fixture/package", "state": {"type": "directory", "checksum": checksum}},
                "catalog": {"sha256": hashlib.sha256(b"unchanged catalog").hexdigest(), "entries": [
                    {"id": "agent:codex-global", "kind": "agent-template", "targetRole": "codex-global-agents",
                     "source": {"path": write_capture.GLOBAL_RULES, "sha256": checksum}},
                    {"id": "skill:sbtd-workflow-onboard", "kind": "bundled-skill",
                     "targetRole": "skill:sbtd-workflow-onboard",
                     "source": {"path": ".", "tree_sha256": checksum, "file_count": len(sources[version])}},
                ]},
                "runtime": {
                    "onboard_contracts_schema_sha256": checksum,
                    "implementation": {path: row[3] for path, row in sources[version].items()},
                },
            }

        def retained(baseline):
            write_capture.normalize_upgrade_baseline(baseline)
            return {"plan": {"plan": {"payload": {"baseline": baseline}}}}

        released = retained(capture("rc2"))

        def compare(candidate):
            write_capture.compare_upgrade_evidence(released, retained(candidate), "upgrade parity", sources)

        compare(capture("rc3"))
        for path, label in (
            ((), "parent keys at runtime"),
            (("source", "state"), "source"),
            (("catalog", "entries", 0, "source"), "catalog"),
            (("runtime", "implementation"), "rc3 runtime implementation vs measured source"),
        ):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, f"{label}: unexpected difference"):
                candidate = target = capture("rc3")
                for key in path:
                    target = target[key]
                first = next(iter(target))
                target[first] = target.pop(first)
                compare(candidate)

        candidate = capture("rc3")
        candidate["catalog"]["entries"][0]["targetRole"] = "project-agents"
        with self.assertRaisesRegex(ValueError, "catalog: unexpected difference"):
            compare(candidate)

        candidate = capture("rc3")
        candidate["runtime"]["implementation"]["scripts/extra.py"] = file(b"not the measured script")[3]
        with self.assertRaisesRegex(ValueError, "rc3 runtime implementation vs measured source: unexpected difference"):
            compare(candidate)

    @unittest.skipUnless(hasattr(os, "chflags") and hasattr(stat, "UF_NODUMP"), "native BSD file flags")
    def test_nodump_change_is_visible_without_mode_or_content_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "file"
            target.write_bytes(b"unchanged data")
            prior = target.stat()
            before = read_capture.fixture_state(root)
            os.chflags(target, prior.st_flags ^ stat.UF_NODUMP)
            try:
                self.assertEqual(target.stat().st_mode, prior.st_mode)
                self.assertEqual(target.read_bytes(), b"unchanged data")
                self.assertNotEqual(read_capture.fixture_state(root), before)
            finally:
                os.chflags(target, prior.st_flags)

    def test_installed_payload_requires_every_released_path_and_mode(self):
        name = write_capture.PACKAGE
        root = [stat.S_IFDIR | 0o755, 1, 1, None]
        content = write_capture.digest(b"trusted inert bytes")
        expected_file = [stat.S_IFREG | 0o644, 1, 1, content]
        source = {".": root, "SKILL.md": expected_file}
        installed = {name: root, f"{name}/SKILL.md": expected_file}
        write_capture.verify_installed_payload(installed, source)
        for corrupt in (
            {**installed, f"{name}/unexpected": expected_file},
            {**installed, f"{name}/SKILL.md": [stat.S_IFREG | 0o600, 1, 1, content]},
            {**installed, f"{name}/SKILL.md": [*expected_file[:3], write_capture.digest(b"different")]},
            {name: root},
        ):
            with self.subTest(corrupt=corrupt), self.assertRaisesRegex(ValueError, "independently inventoried source"):
                write_capture.verify_installed_payload(corrupt, source)
        # The installed package root sorts before its children, but "." does
        # not sort before every possible relative file name in a worktree.
        write_capture.verify_installed_payload(
            {name: root, f"{name}/!new.py": expected_file}, {"!new.py": expected_file, ".": root},
        )

    def test_installed_delta_sorts_added_and_removed_paths_without_masking_drift(self):
        name = write_capture.PACKAGE
        root = [stat.S_IFDIR | 0o755, 1, 1, None]
        file = [stat.S_IFREG | 0o644, 1, 1, write_capture.digest(b"fixture bytes")]
        drift = [*file[:3], write_capture.digest(b"changed bytes")]
        old_source = {".": root, "a-removed.py": file, "m-unchanged.py": file}
        new_source = {".": root, "m-unchanged.py": file, "z-added.py": file}
        unrelated = "other-skill/SKILL.md"
        removed, added = f"{name}/a-removed.py", f"{name}/z-added.py"
        old = {name: root, removed: file, f"{name}/m-unchanged.py": file, unrelated: file}
        new = {name: root, f"{name}/m-unchanged.py": file, added: file, unrelated: file}
        for invalid in ({**new, removed: file}, {**new, added: drift}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "does not match its source delta"):
                write_capture.installed_delta(old.copy(), invalid, old_source, new_source)
        retained = "m-unchanged.py"
        executable = [stat.S_IFREG | 0o755, *file[1:]]
        with self.assertRaises(ValueError):
            write_capture.installed_delta(
                old.copy(), {**new, f"{name}/{retained}": executable},
                old_source, {**new_source, retained: executable},
            )

        write_capture.installed_delta(old, new, old_source, new_source)
        self.assertEqual(list(old), sorted(old))
        self.assertEqual(old[removed], ["<versioned source>", file, None])
        self.assertEqual(new[added], ["<versioned source>", None, file])
        write_capture.same(old, new, "normalized installed inventory")

        new[unrelated] = drift
        with self.assertRaisesRegex(ValueError, "unexpected difference"):
            write_capture.same(old, new, "normalized installed inventory")


class WriteCaptureRuleComparisonTests(unittest.TestCase):
    def reverse_t14(self, raw, relative):
        """Reverse only the reviewed T1.4 edits; leave all other bytes in place."""
        # Like the tooling reversal below, this projects the current template
        # to the historical contract; it does not widen the rc.2/rc.3 capture.
        fixture = Path(__file__).with_name("fixtures") / "rc1-t14-agents-reverse.json"
        hunks = json.loads(fixture.read_bytes())[relative]
        lines = raw.splitlines(keepends=True)
        for start, count, expected, original in reversed(hunks):
            self.assertEqual(
                write_capture.digest(b"".join(lines[start:start + count])),
                expected,
                f"{relative}:{start + 1}: T1.4 hunk differs",
            )
            lines[start:start + count] = original.encode("utf-8").splitlines(keepends=True)
        return b"".join(lines)

    def test_t14_reversal_rejects_edits_inside_an_allowed_hunk(self):
        for relative in (write_capture.GLOBAL_RULES, write_capture.PROJECT_RULES):
            with self.subTest(relative=relative):
                raw = (write_capture.ROOT / write_capture.PACKAGE / relative).read_bytes()
                self.assertIn(b"PNG", raw)
                with self.assertRaisesRegex(AssertionError, "T1.4 hunk differs"):
                    self.reverse_t14(raw.replace(b"PNG", b"JPG", 1), relative)

    def test_matching_the_candidate_source_does_not_allow_unrelated_rule_drift(self):
        relative = write_capture.GLOBAL_RULES
        path = write_capture.ROOT / write_capture.PACKAGE / relative
        raw = path.read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "original.md"
            altered = Path(directory) / "altered.md"
            original.write_bytes(self.reverse_t14(raw, relative))
            altered.write_bytes(
                self.reverse_t14(raw + b"\nUnrelated global policy drift.\n", relative)
            )
            expected, unexpected = write_capture.file_row(original), write_capture.file_row(altered)
            write_capture.normalize_copy(expected, original, relative, "rc3")
            write_capture.normalize_copy(unexpected, altered, relative, "rc3")
            with self.assertRaisesRegex(ValueError, "unexpected difference"):
                write_capture.same(expected[3], unexpected[3], "retained rule body")

    def test_even_one_changed_byte_in_the_allowed_rule_hunk_is_refused(self):
        relative = write_capture.GLOBAL_RULES
        path = write_capture.ROOT / write_capture.PACKAGE / relative
        changed = "空结果或exit 0不证明无影响".encode()
        raw = self.reverse_t14(path.read_bytes(), relative)
        self.assertIn(changed, raw)
        with self.assertRaisesRegex(ValueError, "reviewed Graft rule hunk differs"):
            write_capture.rule_body(raw.replace(changed, b"unexpected", 1), relative, "rc3")

    def test_released_rule_hunks_leave_pinned_exact_body(self):
        # SHA-256 of the raw bodies after removing the explicit rc.2 hunks
        # from commit d8b2191204e368035fd69544aa74c6600961a2f6. Keep these
        # inert release fixtures available in shallow CI without network.
        released_bodies = {
            "templates/agents/AGENTS.global.md": "aea562d36200e54973bd14a9a96ea5b53c83cce14967943500effad2bb913a83",
            "templates/agents/AGENTS.project.md": "c9ac37f610ed9060b3addde77ca0407b0545c87939b8a6c42d0d4e98044f9783",
            "templates/project/.gitignore": "ce130909829513377f92e9f5985efd164f5db8871bb49bc75bb905456c23c950",
            "templates/skills/sbtd-task/SKILL.md": "bc3990dbf902be4557acbee02c1fb9543d6b1fdb8ae766398d4bf8de5e9354a6",
            "templates/skills/sbtd-task/references/tooling.md": "fb76a98cf4f3a0730bae97d50011692ef1d74c528a3608b2491143b79bd9e2f4",
        }
        self.assertEqual(released_bodies.keys(), write_capture.TEMPLATE_EDITS.keys())
        for relative, expected in released_bodies.items():
            with self.subTest(relative=relative):
                current = (
                    write_capture.ROOT / write_capture.PACKAGE / relative
                ).read_bytes()
                if relative == write_capture.TASK_TOOLING:
                    # Reverse only the exact v2.3.0-rc.1 retirement paragraph.
                    # Keep the released body pin and the rc.2/rc.3 allowlist intact.
                    lines = current.splitlines(keepends=True)
                    self.assertEqual(
                        write_capture.digest(lines[10]),
                        "9fbf8cfbeed64ef58fb11c8bb3cccc2e2bf01fd370d44689dbb793844fa11275",
                    )
                    lines[10] = (
                        b"Onboard owns installation, update/reset, canonical Skills, paths and source integrity. "
                        b"An ordinary task is not permission to install runtimes/global packages, overwrite global "
                        b"rules, migrate user data or change an external provider. Preserve the managed stable "
                        b"external set and licenses, the Ponytail provider-conflict boundary, optional Caveman "
                        b"installation/known-family maintenance, and explicit style activation; do not fork mirrors "
                        b"or silently switch to upstream/latest. Check is read-only, not repair.\n"
                    )
                    current = b"".join(lines)
                elif relative in (write_capture.GLOBAL_RULES, write_capture.PROJECT_RULES):
                    current = self.reverse_t14(current, relative)
                self.assertEqual(
                    write_capture.digest(
                        write_capture.rule_body(current, relative, "rc3")
                    ),
                    expected,
                )