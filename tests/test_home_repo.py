"""AC-07/08/09: exercise the bundled Home core against real Git and the filesystem."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import stat
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / 'sbtd-workflow-onboard/templates/skills/home'
SCRIPT = CORE / 'scripts/home_repo.py'
META = '.sbtd-home'
MANIFEST = f'{META}/manifest.json'
OVERRIDES = f'{META}/local-overrides.json'
ORIGIN = 'https://example.invalid/acme/member.git'


def remove_fixture_tree(root):
    def onexc(function, path, exc):
        if not isinstance(exc, PermissionError) or function is not os.unlink:
            raise exc
        info = os.lstat(path)
        if (not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or info.st_mode & stat.S_IWRITE):
            raise exc
        os.chmod(path, stat.S_IWRITE)
        function(path)

    if os.name != 'nt':
        shutil.rmtree(root)
    elif sys.version_info >= (3, 12):
        shutil.rmtree(root, onexc=onexc)
    else:
        shutil.rmtree(root, onerror=lambda function, path, error: onexc(function, path, error[1]))


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob('*') if p.is_file() and not p.is_symlink()}


class HomeRepoTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='hr-')).resolve()
        self.addCleanup(remove_fixture_tree, self.base)
        self.home = self.base / 'home'
        self.home.mkdir()
        (self.base / 'config').mkdir()
        self.registry = self.base / 'config' / 'registry.json'
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(('GIT_', 'SBTD_HOME_'))}
        self.env.update(SBTD_HOME_REGISTRY=str(self.registry), PYTHONUTF8='1',
                        HOME=str(self.base), XDG_CONFIG_HOME=str(self.base / 'xdg'),
                        LOCALAPPDATA=str(self.base / 'appdata'), GIT_CONFIG_NOSYSTEM='1',
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_COUNT='3',
                        GIT_CONFIG_KEY_0='init.defaultBranch', GIT_CONFIG_VALUE_0='main',
                        GIT_CONFIG_KEY_1='maintenance.auto', GIT_CONFIG_VALUE_1='false',
                        GIT_CONFIG_KEY_2='gc.auto', GIT_CONFIG_VALUE_2='0',
                        GIT_AUTHOR_NAME='Home Contract', GIT_COMMITTER_NAME='Home Contract',
                        GIT_AUTHOR_EMAIL='home@example.invalid',
                        GIT_COMMITTER_EMAIL='home@example.invalid')

    def run_cli(self, *args, cwd=None, env=None, runner=None):
        return subprocess.run(
            [sys.executable, '-B', *(runner or [str(SCRIPT)]), '--json', *map(str, args)],
            cwd=cwd or self.home, env=env or self.env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding='utf-8', timeout=40,
        )

    def call(self, *args, code=0, **kwargs):
        result = self.run_cli(*args, **kwargs)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def apply(self, *args, **kwargs):
        preview = self.call(*args, code=2, **kwargs)
        self.assertEqual(preview['status'], 'preview')
        return self.call(*args, '--confirm-plan', preview['plan_id'], **kwargs)

    def git(self, directory, *args):
        return self.git_bytes(directory, *args).decode('utf-8').strip()

    def git_bytes(self, directory, *args):
        return subprocess.run(['git', '-C', str(directory), *map(str, args)], env=self.env,
                              check=True, capture_output=True).stdout

    def repo(self, path, origin=None, common=None):
        path.mkdir(parents=True)
        args = ('--separate-git-dir', common) if common else ()
        self.git(path, 'init', '-q', *args)
        # Git on Windows can convert text at checkout even with global settings disabled.
        (path / '.gitattributes').write_bytes(b'AGENTS.md text eol=lf\n')
        (path / 'AGENTS.md').write_bytes(b'Child rules\n')
        self.git(path, 'add', '.gitattributes', 'AGENTS.md')
        self.git(path, 'commit', '-qm', 'base')
        if origin:
            self.git(path, 'remote', 'add', 'origin', origin)
        return path

    def test_preview_requires_bound_approval(self):
        args = ('setup', '--scope', 'personal')
        first = self.call(*args, code=2)
        self.assertEqual(first['status'], 'preview')
        self.assertFalse(self.registry.exists())
        self.assertEqual(list(self.home.iterdir()), [])
        other = self.base / 'other'
        self.call(*args, '--path', other, '--confirm-plan', first['plan_id'], code=1)
        self.call(*args, '--confirm', first['plan_id'], code=1)
        self.call(*args, '--yes', code=1)
        self.assertFalse(other.exists())
        self.assertEqual(list(self.home.iterdir()), [])
        self.call(*args, '--confirm-plan', first['plan_id'])
        before = files(self.home)
        plain = subprocess.run([sys.executable, '-B', str(SCRIPT), 'new', 'fresh', '--init'],
                               cwd=self.home, env=self.env, stdin=subprocess.DEVNULL,
                               capture_output=True, encoding='utf-8', timeout=20)
        self.assertEqual(plain.returncode, 2, plain.stderr)
        self.assertIn('--confirm-plan', plain.stdout)
        self.call('new', 'fresh', '--init', code=2)
        self.assertEqual(files(self.home), before)
        self.assertFalse((self.home / 'repos/fresh').exists())
        self.call('doctor', '--fix', code=2)
        self.assertEqual(files(self.home), before)

    def test_parent_levels_and_linked_checkout(self):
        self.apply('setup')
        nested = self.repo(self.home / 'repos/web', ORIGIN)
        self.apply('add', nested, '--alias', 'frontend')
        child_dir = nested / 'src'
        child_dir.mkdir()
        level2 = self.call('context', '--peer', 'frontend', cwd=child_dir)
        self.assertEqual(level2['level'], 'ancestor')
        self.assertEqual(level2['peer']['alias'], 'frontend')
        self.assertEqual(self.call(cwd=child_dir)['identity'], 'member')
        self.assertEqual(self.call()['identity'], 'home')
        external = self.base / 'linked'
        self.git(nested, 'worktree', 'add', '-qb', 'topic', external)
        result = self.call('parent', '--context', cwd=external)
        self.assertEqual(result['level'], 'registry')
        self.assertEqual(result['registered_main_path'], str(nested))
        self.assertEqual(result['active_checkout'], {'path': str(external), 'branch': 'topic'})
        self.assertIn(str(external), self.call('launch', 'codex', cwd=external)['argv'])
        self.assertEqual(self.call('parent', cwd=self.home / 'repos')['home'], str(self.home))
        self.call('parent', '--context', cwd=self.home / 'repos', code=1)
        over = {**self.env, 'SBTD_HOME_REPO': str(self.home)}
        self.assertEqual(self.call('parant', cwd=child_dir, env=over)['level'], 'environment')
        self.registry.unlink()
        self.assertEqual(self.call('parent', cwd=external, code=1)['status'], 'not-found')
        self.assertFalse(self.registry.exists())
        gitfile = external / '.git'
        admin = Path(gitfile.read_text().split(': ', 1)[1].strip())
        (admin / 'gitdir').write_text(str(nested / '.git') + '\n', encoding='utf-8')
        self.call('parent', '--home', self.home, '--context', cwd=external, code=1)

    def test_remote_hints_ambiguity_and_explicit_membership(self):
        self.apply('setup')
        alt = self.base / 'alt'
        self.apply('setup', '--path', alt)
        exact = self.repo(self.base / 'exact', 'https://eXample.invalid:000443/acme/member.git')
        twin = self.repo(self.base / 'twin', 'git@example.invalid:acme/member')
        self.apply('add', exact, '--mode', 'pointer-only')
        self.apply('add', twin, '--mode', 'pointer-only', cwd=alt)
        self.assertEqual(self.call('parent', '--context', cwd=exact)['home'], str(self.home))
        foreign = self.repo(self.base / 'foreign', ORIGIN)
        report = self.call('parent', cwd=foreign, code=1)
        self.assertEqual(report['status'], 'ambiguous')
        self.assertEqual({row['home'] for row in report['candidates']}, {str(self.home), str(alt)})
        denied = self.call('parent', '--home', self.home, '--peer', 'exact', cwd=foreign, code=1)
        self.assertNotIn('peer', denied)
        self.assertNotIn('context', denied)
        self.apply('add', exact, '--mode', 'pointer-only', cwd=alt)
        exact_tie = self.call('parent', '--context', cwd=exact, code=1)
        self.assertEqual(exact_tie['status'], 'ambiguous')
        self.assertEqual(self.call('parent', '--home', 'alt', '--context', cwd=exact)['home'], str(alt))

    def test_separate_git_dir_requires_proof(self):
        self.apply('setup', '--scope', 'team')
        admin = self.base / 'admin/store'
        admin.parent.mkdir()
        child = self.repo(self.base / 'separate', ORIGIN, admin)
        self.assertEqual(Path(self.git(child, 'rev-parse', '--path-format=absolute', '--git-common-dir')), admin)
        self.call('add', admin, '--mode', 'pointer-only', code=1)
        self.call('parent', '--home', self.home, '--context', cwd=child, code=1)
        self.apply('add', child, '--mode', 'pointer-only')
        self.assertEqual(self.call('parent', '--context', cwd=child)['registered_main_path'], str(child))
        linked = self.base / 'linked-separate'
        self.git(child, 'worktree', 'add', '-q', '--detach', linked)
        self.assertEqual(self.call('parent', '--context', cwd=linked)['registered_main_path'], str(child))

    def test_team_payload_rejects_local_paths(self):
        self.apply('setup', '--scope', 'team')
        child = self.repo(self.base / '本地 child', ORIGIN)
        manifest = (self.home / MANIFEST).read_bytes()
        for value in (str(self.base / 'secret'), 'file:///srv/private', r'C:\Users\me\src', r'\\server\share',
                      '//server/share', '~/src', '../src', 'https://user:password@example.invalid/a',
                      'https://example.invalid/a%2fUsers%2fme'):
            with self.subTest(origin=value):
                self.git(child, 'remote', 'set-url', 'origin', value)
                self.call('add', child, '--alias', 'child', '--mode', 'pointer-only', code=1)
                self.assertEqual((self.home / MANIFEST).read_bytes(), manifest)
        self.git(child, 'remote', 'set-url', 'origin', ORIGIN)
        for hint in ('root /private/a', 'src C:/private', r'also \\srv\private', 'encoded %2Fprivate'):
            with self.subTest(hint=hint):
                self.call('add', child, '--alias', 'child', '--mode', 'pointer-only', '--hint', hint, code=1)
        self.assertFalse((self.home / OVERRIDES).exists())
        self.apply('add', child, '--alias', 'child', '--mode', 'pointer-only', '--hint', '中文说明')
        self.assertEqual(json.loads((self.home / OVERRIDES).read_bytes())['paths'], {'child': str(child)})
        agents = (self.home / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertNotIn(ORIGIN, agents)
        self.assertNotIn(str(self.base), (self.home / MANIFEST).read_text(encoding='utf-8') + agents)
        (self.home / OVERRIDES).unlink()
        self.call('parent', '--context', cwd=child, code=1)

    def test_team_origin_agrees_with_schema(self):
        self.apply('setup', '--scope', 'team')
        schema = json.loads((CORE / 'references/manifest.schema.json').read_bytes())
        validator = Draft202012Validator(schema)
        manifest = (self.home / MANIFEST).read_bytes()
        cases = (
            (' ' + ORIGIN, False), ('\u00a0' + ORIGIN, False), (ORIGIN + ' ', False),
            ('https://user:password@example.invalid/a', False),
            ('file:///srv/private', False), ('https://example.invalid/../private', False),
            (ORIGIN + '\n', False), (ORIGIN + '\n\n', False),
            ('https://example.invalid/acme/\tmember.git', False),
            ('HTTPS://example.invalid/acme/member.git', False),
            ('https://K.example/acme/member.git', False),
            ('https://[v1.example]/acme/member.git', False),
            ('https://[::1]/acme/member.git', False),
            ('https://example.invalid:/acme/member.git', False),
            ('https://example.invalid:0/acme/member.git', False),
            ('https://example.invalid:65536/acme/member.git', False),
            ('https://example.invalid:１２/acme/member.git', False),
            ('ssh://.git@example.invalid/acme/member.git', False),
            ('ssh://git:secret@example.invalid/acme/member.git', False),
            ('ssh://' + 'a' * 65 + '@example.invalid/member.git', False),
            ('https://example.invalid/acme/./member.git', False),
            ('https://example.invalid/acme//member.git', False),
            ('https://example.invalid/acme/member.git/', False),
            ('https://example.invalid/a%2fprivate', False),
            (ORIGIN, True), ('ssh://git@example.invalid:2222/acme/ssh.git', True),
            ('http://example.invalid/acme/http.git', True), ('git://example.invalid/acme/git.git', True),
            ('git@example.invalid:acme/scp.git', True),
            ('https://MiXeD.Example:000443/AcMe/Member.git', True),
            ('https://example.invalid:00065535/acme/member.git', True),
            ('ssh://' + 'a' * 64 + '@example.invalid/member.git', True),
            ('.git@MiXeD.Example:AcMe/member.git', True),
        )
        for index, (origin, valid) in enumerate(cases):
            with self.subTest(origin=origin):
                alias = f'child-{index}'
                child = self.repo(self.base / alias, origin)
                self.assertEqual(self.git_bytes(child, 'config', '--null', '--get', 'remote.origin.url'),
                                 origin.encode('utf-8') + b'\0')
                row = {'alias': alias, 'group': 'default', 'mode': 'pointer-only', 'remote': origin, 'hint': ''}
                self.assertEqual(validator.is_valid({**json.loads(manifest), 'repos': [row]}), valid)
                args = ('add', child, '--mode', 'pointer-only')
                if valid:
                    self.apply(*args)
                    data = json.loads((self.home / MANIFEST).read_bytes())
                    validator.validate(data)
                    self.assertEqual(data['repos'][-1]['remote'], origin)
                else:
                    self.call(*args, code=1)
                    self.assertEqual((self.home / MANIFEST).read_bytes(), manifest)

    def test_originless_git_checkout_writes_schema_valid_manifest(self):
        validator = Draft202012Validator(json.loads((CORE / 'references/manifest.schema.json').read_bytes()))
        source = self.repo(self.base / 'originless')
        self.assertEqual(self.git(source, 'remote'), '')
        for scope in ('team', 'personal'):
            with self.subTest(scope=scope):
                home = self.base / scope
                self.apply('setup', '--path', home, '--scope', scope)
                self.apply('add', source, '--mode', 'pointer-only', cwd=home)
                manifest = json.loads((home / MANIFEST).read_bytes())
                self.assertIsNone(manifest['repos'][0]['remote'])
                validator.validate(manifest)

    def test_personal_origin_keeps_valid_local_paths_and_rejects_raw_controls(self):
        self.apply('setup')
        upstream = self.repo(self.base / 'source with spaces')
        args = ('add', upstream, '--mode', 'pointer-only', '--alias', 'source')
        validator = Draft202012Validator(json.loads((CORE / 'references/manifest.schema.json').read_bytes()))
        cases = (
            (str(upstream), True), (upstream.as_uri(), True), (str(upstream) + '\n', False),
            (' ' + upstream.as_uri(), False), ('https://token@example.invalid/private.git', False),
        )
        for origin, valid in cases:
            with self.subTest(origin=origin):
                self.git(upstream, 'config', 'remote.origin.url', origin)
                self.assertEqual(self.git_bytes(upstream, 'config', '--null', '--get', 'remote.origin.url'),
                                 origin.encode('utf-8') + b'\0')
                before = (self.home / MANIFEST).read_bytes()
                candidate = json.loads(before)
                if candidate['repos']:
                    candidate['repos'][0]['remote'] = origin
                    self.assertEqual(validator.is_valid(candidate), valid)
                if not valid:
                    self.assertIn('Invalid origin', self.call(*args, code=1)['error'])
                    self.assertEqual((self.home / MANIFEST).read_bytes(), before)
                else:
                    self.apply(*args)
                    data = json.loads((self.home / MANIFEST).read_bytes())
                    self.assertEqual(data['repos'][0]['remote'], str(upstream))

    def test_launch_and_zero_write_git_probes(self):
        self.apply('setup', '--scope', 'team')
        git_store = self.base / 'store'
        child = self.repo(self.base / "Démo o'neil", ORIGIN, git_store)
        link = self.repo(self.base / 'linked-by-symlink', ORIGIN)
        self.apply('add', child, '--mode', 'pointer-only', '--alias', 'demo')
        self.apply('link', link, '--mode', 'symlink')
        alias = self.home / 'repos' / link.name
        self.assertEqual(alias.resolve(), link)
        self.assertEqual(self.call('parent', '--context', cwd=link,
                                   env={**self.env, 'PWD': str(alias)})['level'], 'ancestor')
        self.assertEqual(self.call('parent', '--context', cwd=link)['level'], 'registry')
        os.utime(child / 'AGENTS.md', (1, 1))
        baseline = files(git_store)
        self.assertEqual(self.call('status', '--git')['repos'][0]['git_status'], '')
        self.assertEqual(files(git_store), baseline)
        (child / 'AGENTS.md').write_text('modified child rule\n', encoding='utf-8')
        self.assertIn(' M AGENTS.md', self.call('status', '--git')['repos'][0]['git_status'])
        config = self.base / 'never-execute'
        self.git(child, 'config', 'core.fsmonitor', str(config))
        self.git(child, 'config', 'filter.bad.clean', 'false')
        (child / '.gitattributes').write_text('AGENTS.md filter=bad\n', encoding='utf-8')
        snapshots = tuple(map(files, (child, git_store, link)))
        env = {**self.env, 'PATH': str(self.base) + os.pathsep + self.env['PATH']}
        for runtime in ('agy', 'claude', 'codex', 'omp', 'kimi'):
            with self.subTest(runtime=runtime):
                route = self.call('env', runtime, env=env)
                self.assertEqual(route['argv'].count('--add-dir'), 2)
                self.assertIn(str(child), route['argv'])
                self.assertEqual(bool(route['interactive']), runtime in ('agy', 'claude'))
                self.assertTrue(any('common-dir' in line for line in route['warnings']))
        inspected = self.call('status', '--git', '--doctor')['repos'][0]
        self.assertEqual(inspected['branch'], 'main')
        self.assertIsNone(inspected['git_status'])
        self.assertIn('external filters', inspected['git_warning'])
        self.assertEqual(tuple(map(files, (child, git_store, link))), snapshots)
        self.assertIn('explicitly read', (self.home / 'AGENTS.md').read_text(encoding='utf-8'))
        alias.unlink()
        self.apply('sync')
        self.assertEqual(alias.resolve(), link)

    def test_launch_antigravity_matches_agy(self):
        self.apply('setup')
        canonical = self.run_cli('launch', 'agy')
        alias = self.run_cli('launch', 'antigravity')
        self.assertEqual(canonical.returncode, 0, canonical.stderr)
        self.assertEqual(alias.returncode, 0, alias.stderr)
        self.assertEqual(alias.stdout, canonical.stdout)

    def test_home_git_privacy_and_fold(self):
        self.git(self.home, 'init', '-q')
        self.apply('setup', '--scope', 'team')
        agents = self.home / 'AGENTS.md'
        agents.write_bytes(agents.read_bytes() + b'\nKeep custom bytes.\n')
        for i in range(11):
            self.apply('add', f'child-{i}', '--init', '--group', 'apps')
            if i == 9:
                self.assertIn(b'`repos/child-9`', agents.read_bytes())
        self.assertNotIn(b'`repos/child-9`', agents.read_bytes())
        self.assertIn(b'[apps](.sbtd-home/groups/apps.md)', agents.read_bytes())
        self.assertTrue(agents.read_bytes().endswith(b'\nKeep custom bytes.\n'))
        group = (self.home / META / 'groups/apps.md').read_text(encoding='utf-8')
        group_path = self.home / META / 'groups/apps.md'
        group_path.write_bytes(group_path.read_bytes() + b'\nKeep group notes.\n')
        self.assertIn('`repos/child-10`', group)
        self.assertNotIn(str(self.home), group)
        external = self.repo(self.base / 'private', ORIGIN)
        self.apply('add', external, '--mode', 'pointer-only', '--group', 'apps')
        self.assertTrue(group_path.read_bytes().endswith(b'\nKeep group notes.\n'))
        for index in ('repos/child-0/AGENTS.md', OVERRIDES, f'{META}/handoffs/proof.md', f'{META}/.lock'):
            self.assertTrue(self.git(self.home, 'check-ignore', '--no-index', '--', index))
        self.assertFalse(any(path in self.git(self.home, 'status', '--porcelain=v1', '-uall')
                             for path in ('repos/', 'local-overrides.json', '.lock', 'handoffs/')))
        self.assertTrue((self.home / 'repos/child-0/.git').is_dir())
        self.assertEqual((self.home / 'CLAUDE.md').read_bytes(), b'@AGENTS.md\n')
        self.assertFalse((self.home / 'GEMINI.md').exists())
        (self.home / 'GEMINI.md').write_text('keep', encoding='utf-8')
        self.assertTrue(any('GEMINI.md' in w for w in self.call('doctor')['warnings']))
        self.apply('doctor', '--fix')
        self.assertEqual((self.home / 'GEMINI.md').read_text(encoding='utf-8'), 'keep')

    def test_concurrent_writers_reject_stale_plan(self):
        self.apply('setup')
        jobs = [('add', alias, '--init') for alias in ('one', 'two')]
        requests = [(*args, '--confirm-plan', self.call(*args, code=2)['plan_id']) for args in jobs]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda args: self.run_cli(*args), requests))
        self.assertCountEqual([r.returncode for r in results], [0, 1])
        loser = jobs[[r.returncode for r in results].index(1)]
        self.apply(*loser)
        self.assertEqual({row['alias'] for row in self.call('status')['repos']}, {'one', 'two'})

    def test_registry_concurrent_setup_and_failed_publication(self):
        paths = [self.base / name for name in ('first', 'second')]
        jobs = [('setup', '--path', path) for path in paths]
        requests = [(*args, '--confirm-plan', self.call(*args, code=2)['plan_id']) for args in jobs]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda args: self.run_cli(*args), requests))
        self.assertCountEqual([r.returncode for r in results], [0, 1])
        loser = jobs[[r.returncode for r in results].index(1)]
        self.apply(*loser)
        self.assertEqual({row['path'] for row in json.loads(self.registry.read_bytes())['homes']}, set(map(str, paths)))
        args = ('setup',)
        preview = self.call(*args, code=2)
        runner = ['-c', '''import os, runpy, sys
from pathlib import Path
script = sys.argv.pop(1)
real = os.replace
def deny_registry(src, dst, **kwargs):
    if Path(dst).name == "registry.json":
        raise PermissionError("fixture refused registry publication")
    real(src, dst, **kwargs)
os.replace = deny_registry
runpy.run_path(script, run_name="__main__")
''', str(SCRIPT)]
        report = self.call(*args, '--confirm-plan', preview['plan_id'], code=3, runner=runner)
        self.assertIn('registry update deferred', report['error'])
        self.assertEqual(self.call()['identity'], 'home')
        self.apply(*args)
        self.assertEqual(len(json.loads(self.registry.read_bytes())['homes']), 3)

    def test_first_git_setup_protects_lock_before_registry_failure(self):
        for failure in ('busy-lock-path', 'exit'):
            with self.subTest(failure=failure):
                home = self.repo(self.base / failure)
                ignore = home / '.gitignore'
                original = b'# keep my rules\n/user-cache/\n'
                ignore.write_bytes(original)
                args = ('setup', '--path', home)
                preview = self.call(*args, code=2)
                self.assertEqual(ignore.read_bytes(), original)
                self.assertFalse((home / META / '.lock').exists())
                lock = self.registry.with_name('registry.json.lock')
                if failure == 'busy-lock-path':
                    lock.mkdir()
                    marker = lock / 'owner.txt'
                    marker.write_bytes(b'preserve')
                    self.call(*args, '--confirm-plan', preview['plan_id'], code=1)
                    self.assertEqual(marker.read_bytes(), b'preserve')
                    remove_fixture_tree(lock)
                else:
                    runner = ['-c', '''import os, runpy, sys
from pathlib import Path
script = sys.argv.pop(1)
open_file = os.open
def interrupt(path, flags, *args, **kwargs):
    if Path(path).name == 'registry.json.lock':
        os._exit(94)
    return open_file(path, flags, *args, **kwargs)
os.open = interrupt
runpy.run_path(script, run_name='__main__')
''', str(SCRIPT)]
                    result = self.run_cli(*args, '--confirm-plan', preview['plan_id'], runner=runner)
                    self.assertEqual(result.returncode, 94, result.stdout + result.stderr)
                self.assertFalse((home / MANIFEST).exists())
                self.assertFalse(self.registry.is_file() and any(
                    row['path'] == str(home) for row in json.loads(self.registry.read_bytes())['homes']))
                status = self.git(home, '--no-optional-locks', 'status', '--porcelain=v1', '-uall')
                self.assertNotIn(f'{META}/.lock', status)
                self.assertTrue(ignore.read_bytes().startswith(original))
                self.call(*args, '--confirm-plan', preview['plan_id'], code=1)
                self.apply(*args)

    def test_first_git_setup_refuses_unignored_lock(self):
        self.git(self.home, 'init', '-q')
        # First setup in a preconfigured Git worktree with a later exception.
        other = self.base / 'ignore-template'
        self.apply('setup', '--path', other)
        original = (other / '.gitignore').read_bytes() + b'!/.sbtd-home/.lock\n'
        ignore = self.home / '.gitignore'
        ignore.write_bytes(original)
        before = self.git(self.home, '--no-optional-locks', 'status', '--porcelain=v1', '-uall')
        preview = self.call('setup', code=2)
        denied = self.call('setup', '--confirm-plan', preview['plan_id'], code=3)
        self.assertIn('Git does not ignore .sbtd-home/.lock', denied['error'])
        self.assertEqual(ignore.read_bytes(), original)
        self.assertFalse((self.home / META).exists())
        self.assertEqual(self.git(self.home, '--no-optional-locks', 'status', '--porcelain=v1', '-uall'), before)

    def test_first_git_setup_rechecks_approval_after_ignore_publication(self):
        self.git(self.home, 'init', '-q')
        preview = self.call('setup', code=2)
        runner = ['-c', '''import runpy, sys
from pathlib import Path
script = sys.argv.pop(1)
main = runpy.run_path(script)['main']
rename = main.__globals__['rename_exclusive']
def change_plan(src, dst, *args):
    rename(src, dst, *args)
    if dst.name == '.gitignore':
        Path('AGENTS.md').write_bytes(b'user changed the plan')
main.__globals__['rename_exclusive'] = change_plan
raise SystemExit(main())
''', str(SCRIPT)]
        denied = self.call('setup', '--confirm-plan', preview['plan_id'], runner=runner, code=1)
        self.assertIn('Plan changed', denied['error'])
        self.assertEqual((self.home / 'AGENTS.md').read_bytes(), b'user changed the plan')
        self.assertFalse((self.home / MANIFEST).exists())
        self.assertFalse(self.registry.exists())
        self.assertNotIn(f'{META}/.lock', self.git(self.home, 'status', '--porcelain=v1', '-uall'))
        self.apply('setup')
        self.assertTrue((self.home / 'AGENTS.md').read_bytes().startswith(b'user changed the plan'))

    def test_first_git_setup_preserves_concurrent_ignore_change(self):
        self.git(self.home, 'init', '-q')
        ignore = self.home / '.gitignore'
        ignore.write_bytes(b'# owner rules\n')
        approval = self.call('setup', code=2)['plan_id']
        runner = ['-c', '''import os, runpy, sys
from pathlib import Path
script = sys.argv.pop(1)
fsync = os.fsync
def write_concurrently(fd):
    fsync(fd)
    Path('.gitignore').write_bytes(b'# owner rules\\n/new-private/\\n')
os.fsync = write_concurrently
runpy.run_path(script, run_name='__main__')
''', str(SCRIPT)]
        denied = self.call('setup', '--confirm-plan', approval, runner=runner, code=3)
        self.assertIn('File changed before publication', denied['error'])
        self.assertEqual(ignore.read_bytes(), b'# owner rules\n/new-private/\n')
        self.assertFalse((self.home / META / '.lock').exists())
        self.assertFalse(self.registry.exists())
        self.call('setup', '--confirm-plan', approval, code=1)
        self.apply('setup')
        self.assertTrue(ignore.read_bytes().startswith(b'# owner rules\n/new-private/\n'))

    def test_tracked_team_overrides_cannot_prove_membership(self):
        self.git(self.home, 'init', '-q')
        self.apply('setup', '--scope', 'team')
        member = self.repo(self.base / 'member', ORIGIN)
        self.apply('add', member, '--mode', 'pointer-only')
        self.git(self.home, 'add', '-f', OVERRIDES)
        denied = self.call('parent', '--home', self.home, '--context', cwd=member, code=1)
        self.assertNotIn('context', denied)
        self.assertTrue(any('tracked' in warning for warning in self.call('doctor')['warnings']))
        self.call('doctor', '--fix', code=1)

    def test_interrupted_publication_recovers_views(self):
        self.apply('setup')
        agents = self.home / 'AGENTS.md'
        agents.write_bytes(agents.read_bytes() + b'custom footer\n')
        before = agents.read_bytes()
        child = self.repo(self.base / 'member')
        args = ('add', child, '--mode', 'pointer-only')
        preview = self.call(*args, code=2)
        # Real process exit at the filesystem publication boundary, not a mock result.
        runner = ['-c', '''import os, runpy, sys
from pathlib import Path
script = sys.argv.pop(1)
real = os.replace
def interrupt(src, dst, **kwargs):
    if Path(dst).name == "AGENTS.md":
        os._exit(91)
    return real(src, dst, **kwargs)
os.replace = interrupt
runpy.run_path(script, run_name="__main__")
''', str(SCRIPT)]
        result = self.run_cli(*args, '--confirm-plan', preview['plan_id'], runner=runner)
        self.assertEqual(result.returncode, 91, result.stdout + result.stderr)
        self.assertEqual(agents.read_bytes(), before)
        self.assertEqual(self.call('parent', '--peer', 'member', cwd=child)['peer']['alias'], 'member')
        warnings = self.call('doctor')['warnings']
        self.assertTrue(any('AGENTS.md' in w for w in warnings), warnings)
        self.apply('sync')
        self.assertIn(b'`member`', agents.read_bytes())
        self.assertTrue(agents.read_bytes().endswith(b'custom footer\n'))
        self.assertFalse(any('AGENTS.md' in w for w in self.call('doctor')['warnings']))

    def test_handoff_privacy_and_concurrency(self):
        self.apply('setup')
        runner = ['-c', '''import json, runpy, sys
core = runpy.run_path(sys.argv[1])
try:
    print(json.dumps(core['write_handoff'](sys.argv[3], 'task', 'session', sys.argv[4])))
except core['HomeError'] as failure:
    print(json.dumps({'error': str(failure)}))
    sys.exit(1)
''', str(SCRIPT)]
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda i: self.call(self.home, str(i), runner=runner), range(4)))
        paths = [Path(row['path']) for row in results]
        self.assertEqual(len(set(paths)), 4)
        self.assertEqual({p.read_text(encoding='utf-8') for p in paths}, {'0', '1', '2', '3'})
        self.assertTrue(all('not a Git' in row['warnings'][0] for row in results))
        ignore = self.home / '.gitignore'
        self.git(self.home, 'init', '-q')
        self.git(self.home, 'add', '-f', paths[0].relative_to(self.home))
        self.call(self.home, 'never written', runner=runner, code=1)
        self.assertEqual(len(list(paths[0].parent.iterdir())), 4)
        self.assertIn(b'/.sbtd-home/handoffs/', ignore.read_bytes())
        self.call('handoff', code=1)

    def test_unsafe_targets_preserve_originals(self):
        child = self.repo(self.base / 'child')
        before = files(child)
        paths = {path.relative_to(child) for path in child.rglob('*')}
        self.call('setup', '--path', child / 'inside', code=1)
        self.apply('setup')
        self.call('add', self.home, '--mode', 'pointer-only', code=1)
        self.call('add', child, '--alias', 'CON', '--mode', 'pointer-only', code=1)
        loop = self.base / 'loop'
        loop.symlink_to(loop, target_is_directory=True)
        self.call('add', loop, '--alias', 'loop', '--mode', 'symlink', code=1)
        claimant = self.home / 'AGENTS.md'
        claimant.unlink()
        claimant.symlink_to(child / 'AGENTS.md')
        self.call('sync', code=1)
        self.assertTrue(claimant.is_symlink())
        self.assertEqual(files(child), before)
        self.assertEqual({path.relative_to(child) for path in child.rglob('*')}, paths)
        manifest = self.home / MANIFEST
        value = json.loads(manifest.read_bytes())
        value['schema_version'] = 2
        manifest.write_text(json.dumps(value), encoding='utf-8')
        self.call('setup', code=1)
        self.assertEqual(json.loads(manifest.read_bytes())['schema_version'], 2)

    def test_fixture_clone_checks_out_exact_bytes_with_crlf_default(self):
        source = self.repo(self.base / 'source')
        clone = self.base / 'clone'
        self.git(self.base, '-c', 'core.autocrlf=true', 'clone', '-q', '--', source, clone)
        self.assertEqual((clone / 'AGENTS.md').read_bytes(), b'Child rules\n')

    def test_git_fixture_commit_does_not_spawn_background_maintenance(self):
        trace = self.base / 'git.trace'
        self.env['GIT_TRACE2_EVENT'] = str(trace)
        self.repo(self.base / 'source')
        events = (json.loads(line) for line in trace.read_bytes().splitlines())
        maintenance = [event['argv'] for event in events if event['event'] == 'child_start'
                       and '--auto' in event['argv'] and {'maintenance', 'gc'}.intersection(event['argv'])]
        self.assertEqual(maintenance, [])

    def test_clone_missing_and_approved_empty_targets(self):
        self.apply('setup')
        source = self.repo(self.base / 'source')
        remote = source.as_uri()
        self.apply('clone', remote, '--alias', 'copy')
        checkout = self.home / 'repos/copy'
        self.assertEqual((checkout / 'AGENTS.md').read_bytes(), (source / 'AGENTS.md').read_bytes())
        remove_fixture_tree(checkout)
        checkout.mkdir()
        marker = checkout / 'owner.txt'
        marker.write_text('keep', encoding='utf-8')
        self.call('sync', '--clone-missing', code=1)
        self.assertEqual(marker.read_text(encoding='utf-8'), 'keep')
        marker.unlink()
        self.apply('sync', '--clone-missing')
        self.assertEqual(self.git(checkout, 'rev-parse', 'HEAD'), self.git(source, 'rev-parse', 'HEAD'))

    def test_portable_paths_and_encoding(self):
        named = self.base / 'Café 团队'
        self.apply('setup', '--path', named, '--scope', 'team')
        member = self.repo(self.base / '普通 checkout')
        self.apply('add', member, '--alias', 'member', '--mode', 'pointer-only', cwd=named)
        nested = self.repo(named / 'repos/前端 UI')
        self.apply('add', nested, '--alias', 'frontend', cwd=named)
        self.assertIn('`repos/前端 UI`', (named / 'AGENTS.md').read_text(encoding='utf-8'))
        if os.name == 'nt':
            alternate = member.with_name(member.name.upper())
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            if (ctypes.windll.kernel32.GetShortPathNameW(str(member), buf, len(buf))
                    and buf.value.casefold() != str(member).casefold()):
                self.assertEqual(self.call('parent', '--context', cwd=Path(buf.value))['home'], str(named))
            self.assertEqual(self.call('parent', '--context', cwd=alternate)['home'], str(named))
        else:
            actual = self.call('parent', '--context', cwd=member)
            self.assertTrue(Path(actual['registered_main_path']).samefile(member))
        (named / META / '.lock').unlink()
        self.assertEqual(self.call('status', cwd=named, env={**self.env, 'PATH': str(self.base)})['scope'], 'team')
        self.call('launch', 'codex', cwd=named)
        self.assertFalse((named / META / '.lock').exists())

    def test_assets_and_schema_contracts(self):
        self.apply('setup', '--scope', 'team')
        child = self.repo(self.base / 'private', ORIGIN)
        self.apply('add', child, '--mode', 'pointer-only')
        self.assertEqual((CORE / 'LICENSE').read_bytes(), (ROOT / 'LICENSE').read_bytes())
        canonical_notice = ROOT / 'sbtd-workflow-onboard/templates/skills/sbtd-task/NOTICE'
        self.assertEqual((CORE / 'NOTICE').read_bytes(), canonical_notice.read_bytes())
        for path in ('LICENSE', 'NOTICE'):
            source = CORE / path
            self.assertEqual(self.git(ROOT, 'ls-files', '--error-unmatch', source), source.relative_to(ROOT).as_posix())
        paths = CORE / 'assets/templates'
        self.assertEqual((paths / 'CLAUDE.home.md.template').read_bytes(), b'@AGENTS.md\n')
        agents = (paths / 'AGENTS.home.md.template').read_text(encoding='utf-8')
        self.assertNotIn('@[', agents)
        for link in ('GLOSSARY.md', 'GLOSSARY-MAP.md', 'docs/adr/', 'specs/'):
            self.assertIn(f']({link})', agents)
        self.assertIn('$index', (paths / 'repo-group.md.template').read_text(encoding='utf-8'))
        spec = (CORE / 'references/home-repo-spec.md').read_text(encoding='utf-8')
        for heading in ('AC-07', 'AC-08', 'AC-09'):
            self.assertIn(f'### {heading}', spec)
        for name in ('manifest', 'local-overrides'):
            schema = json.loads((CORE / 'references' / f'{name}.schema.json').read_bytes())
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema)
            data = json.loads((self.home / META / f'{name}.json').read_bytes())
            validator.validate(data)
            with self.assertRaises(ValidationError):
                validator.validate({**data, 'unexpected': True})
            if name == 'manifest':
                with self.assertRaises(ValidationError):
                    validator.validate({**data, 'repos': [{**data['repos'][0], 'local_path': '/secret'}]})
                for invalid in ({**data, 'name': '  '}, {**data, 'workspace_dir': 'Docs'},
                                {**data, 'repos': [{**data['repos'][0], 'alias': 'CON'}]},
                                {**data, 'repos': [{**data['repos'][0], 'remote': 'https://host:65536/r'}]}):
                    with self.assertRaises(ValidationError):
                        validator.validate(invalid)
            else:
                for absolute in ('/srv/项目', 'D:/Repo', r'D:\Repo', r'\\server\share\Repo'):
                    validator.validate({'schema_version': 1, 'paths': {'frontend': absolute}})
                with self.assertRaises(ValidationError):
                    validator.validate({'schema_version': 1, 'paths': {'frontend': 'D:relative'}})

    def test_interrupted_checkout_is_not_an_enrolled_member(self):
        self.git(self.home, 'init', '-q')
        self.apply('setup')
        source = self.repo(self.base / 'source')
        (source / 'nested').mkdir()
        (source / 'nested/data.txt').write_bytes(b'committed payload')
        self.git(source, 'add', 'nested')
        self.git(source, 'commit', '-qm', 'nested payload')
        runner = ['-c', '''import os, runpy, subprocess, sys
from pathlib import Path
script = sys.argv.pop(1)
main = runpy.run_path(script)['main']
run = subprocess.run
move = main.__globals__['rename_exclusive']
def observe(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if 'clone' in command and result.returncode == 0:
        staged = Path(command[-1])
        assert (staged / 'AGENTS.md').read_bytes() == b'Child rules\\n'
        assert (staged / '.git' / 'HEAD').is_file()
        if os.environ['EXIT_AT'] == 'staged':
            print('Real Git checkout has written AGENTS.md and .git/HEAD in staging', flush=True)
            os._exit(92)
    return result
def interrupt(src, dst, *args):
    move(src, dst, *args)
    if dst.name == 'atomic' and os.environ['EXIT_AT'] == 'atomic':
        assert (dst / '.git' / 'HEAD').is_file()
        os._exit(92)
    if dst.name == 'AGENTS.md':
        assert dst.read_bytes() == b'Child rules\\n'
        assert not (dst.parent / '.git').exists()
        print('Real Git worktree entry published; .git is still in private staging', flush=True)
        os._exit(92)
subprocess.run = observe
main.__globals__['rename_exclusive'] = interrupt
raise SystemExit(main())
''', str(SCRIPT)]
        for alias in ('missing', 'empty', 'sync'):
            with self.subTest(alias=alias):
                approved_empty = alias != 'missing'
                target = self.home / 'repos' / alias
                args = ('clone', source.as_uri(), '--alias', alias)
                if alias == 'sync':
                    self.apply(*args)
                    remove_fixture_tree(target)
                    args = ('sync', '--clone-missing')
                if approved_empty:
                    target.mkdir(parents=True)
                original = target.stat() if approved_empty else None
                preview = self.call(*args, code=2)
                env = {**self.env, 'EXIT_AT': 'publish' if approved_empty else 'staged'}
                result = self.run_cli(*args, '--confirm-plan', preview['plan_id'], runner=runner, env=env)
                self.assertEqual(result.returncode, 92, result.stdout + result.stderr)
                self.assertFalse((target / '.git').exists(), result.stdout)
                rows = {row['alias']: row for row in self.call('status', '--git')['repos']}
                if alias == 'sync':
                    self.assertIn('missing or unverified', rows[alias]['git_warning'])
                else:
                    self.assertNotIn(alias, rows)
                self.assertNotIn('.private-checkout-', self.git(self.home, 'status', '--porcelain=v1', '-uall'))
                if approved_empty:
                    retry = self.run_cli(*args)
                    self.assertEqual(retry.returncode, 2, result.stdout + retry.stdout + retry.stderr)
                    self.assertNotEqual(json.loads(retry.stdout)['plan_id'], preview['plan_id'])
                    self.call(*args, '--confirm-plan', preview['plan_id'], code=1)
                    self.call('add', target, code=1)
                    owner = target / 'owner.txt'
                    owner.write_bytes(b'preserve')
                    denied = self.call(*args, code=1)
                    self.assertIn('Checkout entries changed', denied['error'])
                    self.assertEqual(owner.read_bytes(), b'preserve')
                    owner.unlink()
                else:
                    self.assertFalse(target.exists())
                    staged, = target.parent.glob('.private-checkout-*/checkout')
                    self.assertIn('private checkout staging',
                                  self.call('add', staged, '--mode', 'pointer-only', code=1)['error'])
                self.apply(*args)
                self.assertEqual(self.git(target, 'rev-parse', 'HEAD'), self.git(source, 'rev-parse', 'HEAD'))
                self.assertEqual((target / 'nested/data.txt').read_bytes(), b'committed payload')
                if original is not None:
                    self.assertTrue(os.path.samestat(original, target.stat()))
        target = self.home / 'repos/atomic'
        args = ('clone', source.as_uri(), '--alias', 'atomic')
        approved = self.call(*args, code=2)['plan_id']
        interrupted = self.run_cli(*args, '--confirm-plan', approved, runner=runner,
                                   env={**self.env, 'EXIT_AT': 'atomic'})
        self.assertEqual(interrupted.returncode, 92, interrupted.stdout + interrupted.stderr)
        self.assertEqual(self.apply('add', target)['status'], 'applied')
        self.assertEqual(self.git(target, 'rev-parse', 'HEAD'), self.git(source, 'rev-parse', 'HEAD'))

    def test_sync_recovers_post_git_publication_receipts(self):
        self.git(self.home, 'init', '-q')
        self.apply('setup')
        source = self.repo(self.base / 'source')
        self.apply('clone', source.as_uri(), '--alias', 'copy')
        target = self.home / 'repos/copy'
        args = ('sync', '--clone-missing')
        manifest = (self.home / MANIFEST).read_bytes()
        self.assertEqual(self.apply(*args)['status'], 'unchanged')
        runner = ['-c', '''import os, runpy, sys
from pathlib import Path
script = sys.argv.pop(1)
main = runpy.run_path(script)['main']
move = main.__globals__['rename_exclusive']
remove = main.__globals__['remove_checkout_receipt']
rmdir = Path.rmdir
cut = os.environ['CUT']
def stop():
    print('Interrupted after real Git clone:', cut, flush=True)
    os._exit(92)
def after_move(src, dst, *args):
    move(src, dst, *args)
    if dst.name == '.git':
        if cut == 'after-git':
            stop()
        if cut == 'lost-at-final-check':
            (dst.parent / 'AGENTS.md').unlink()
def before_remove(*args):
    if cut == 'after-validation':
        stop()
    return remove(*args)
def after_rmdir(path):
    rmdir(path)
    if path.name == 'checkout' and cut == 'after-rmdir':
        stop()
main.__globals__['rename_exclusive'] = after_move
main.__globals__['remove_checkout_receipt'] = before_remove
Path.rmdir = after_rmdir
raise SystemExit(main())
''', str(SCRIPT)]
        scenarios = (
            ('after-git', None), ('after-validation', None), ('after-rmdir', None),
            ('lost-at-final-check', 'missing'), ('after-git', 'unknown'),
            ('after-git', 'tampered'), ('after-git', 'changed-after-approval'),
            ('after-rmdir', 'unknown-staging'), ('after-git', 'wrong-receipt'),
            ('after-git', 'wrong-identity'),
            ('after-git', 'no-registered-origin'),
        )
        for cut, damage in scenarios:
            with self.subTest(cut=cut, damage=damage):
                for leftover in target.parent.glob('.private-checkout-*'):
                    leftover.rename(Path(tempfile.mkdtemp(dir=self.base)) / leftover.name)
                remove_fixture_tree(target)
                target.mkdir()
                identity = target.stat()
                approval = self.call(*args, code=2)['plan_id']
                interrupted = self.run_cli(*args, '--confirm-plan', approval, runner=runner,
                                           env={**self.env, 'CUT': cut})
                self.assertEqual(interrupted.returncode, 3 if damage == 'missing' else 92,
                                 interrupted.stdout + interrupted.stderr)
                self.assertEqual(self.git(target, 'rev-parse', 'HEAD'), self.git(source, 'rev-parse', 'HEAD'))
                (receipt,) = target.parent.glob('.private-checkout-*/publication.json')
                stage = receipt.parent
                self.assertEqual((stage / 'checkout').exists(), cut != 'after-rmdir')
                if damage in ('tampered', 'changed-after-approval'):
                    if damage == 'changed-after-approval':
                        approval = self.call(*args, code=2)['plan_id']
                    changed = target / 'AGENTS.md'
                    changed.write_bytes(b'user edit\n')
                elif damage in ('unknown', 'unknown-staging'):
                    changed = (stage if damage == 'unknown-staging' else target) / 'owner.txt'
                    changed.write_bytes(b'preserve')
                elif damage == 'wrong-receipt':
                    changed = receipt
                    record = json.loads(receipt.read_bytes())
                    record['job'][-1] = 'different source'
                    changed.write_text(json.dumps(record), encoding='utf-8')
                elif damage == 'wrong-identity':
                    target.rename(target.with_name('original'))
                    self.git(target.parent, 'clone', '--quiet', '--', source, target)
                elif damage == 'no-registered-origin':
                    data = json.loads(manifest)
                    data['repos'][0]['remote'] = None
                    (self.home / MANIFEST).write_text(json.dumps(data), encoding='utf-8')
                before_manifest = (self.home / MANIFEST).read_bytes()
                before = files(target.parent)
                if damage:
                    confirm = ('--confirm-plan', approval) if damage == 'changed-after-approval' else ()
                    error = self.call(*args, *confirm, code=1)['error']
                    self.assertIn('Checkout', error.title())
                    self.assertEqual(files(target.parent), before)
                else:
                    preview = self.call(*args, code=2)
                    self.assertTrue(preview['actions'])
                    self.call(*args, '--confirm-plan', approval, code=1)
                    self.assertEqual(files(target.parent), before)
                    self.assertEqual(self.call(*args, '--confirm-plan', preview['plan_id'])['status'], 'applied')
                    self.assertFalse(stage.exists())
                    self.assertTrue(os.path.samestat(identity, target.stat()))
                    self.assertEqual((target / 'AGENTS.md').read_bytes(), b'Child rules\n')
                    self.assertEqual(self.apply(*args)['status'], 'unchanged')
                self.assertEqual((self.home / MANIFEST).read_bytes(), before_manifest)

    def test_receipt_cleanup_interruption_requires_verified_reapproval(self):
        source = self.repo(self.base / 'source')
        runner = ['-c', '''import os, runpy, sys
from pathlib import Path
script = sys.argv.pop(1)
rmdir = Path.rmdir
def interrupt(path):
    if os.environ['CUT'] == 'missing' and path.name == 'checkout':
        rmdir(path)
        (path.parent / 'publication.json').unlink()
    elif path.name.startswith('.private-checkout-') and not list(path.iterdir()):
        if os.environ['CUT'] == 'removed-stage':
            rmdir(path)
    else:
        return rmdir(path)
    print('Interrupted during final checkout receipt cleanup', flush=True)
    os._exit(92)
Path.rmdir = interrupt
runpy.run_path(script, run_name='__main__')
''', str(SCRIPT)]
        for cut in ('clone', 'removed-stage', 'init', 'sync', 'missing'):
            with self.subTest(cut=cut):
                home = self.base / cut
                self.apply('setup', '--path', home)
                target = home / 'repos/copy'
                args = ('clone', source.as_uri(), '--alias', 'copy')
                if cut == 'init':
                    args = ('add', 'copy', '--init')
                elif cut == 'sync':
                    target = self.base / 'external-copy'
                    self.apply(*args, '--mode', 'symlink', '--destination', target, cwd=home)
                    link = home / 'repos/copy'
                    link.unlink()
                    remove_fixture_tree(target)
                    args = ('sync', '--clone-missing')
                target.mkdir(parents=True)
                identity = target.stat()
                plan = self.call(*args, cwd=home, code=2)['plan_id']
                interrupted = self.run_cli(*args, '--confirm-plan', plan, cwd=home, runner=runner,
                                           env={**self.env, 'CUT': cut})
                self.assertEqual(interrupted.returncode, 92, interrupted.stdout + interrupted.stderr)
                self.assertTrue(Path(self.git(target, 'rev-parse', '--show-toplevel')).samefile(target))
                if cut != 'init':
                    self.assertEqual(self.git(target, 'rev-parse', 'HEAD'), self.git(source, 'rev-parse', 'HEAD'))
                before = files(home)
                entries = set(target.parent.iterdir())
                error = 'no publication receipt' if cut == 'missing' else 'Pending checkout'
                for claim in (('add', target), ('clone', target)):
                    with self.subTest(claim=claim[0]):
                        self.assertIn(error, self.call(*claim, cwd=home, code=1)['error'])
                self.call(*args, '--confirm-plan', plan, cwd=home, code=1)
                self.assertEqual(files(home), before)
                self.assertEqual(set(target.parent.iterdir()), entries)
                if cut == 'sync':
                    other = self.base / 'other'
                    self.apply('setup', '--path', other)
                    before_other = files(other)
                    alternate = self.base / 'alternate'
                    alternate.symlink_to(target, target_is_directory=True)
                    self.assertIn(error, self.call('add', alternate, '--mode', 'symlink',
                                                   cwd=other, code=1)['error'])
                    for repair in (('sync',), ('doctor', '--fix')):
                        self.assertIn(error, self.call(*repair, cwd=home, code=1)['error'])
                    self.assertFalse(link.exists())
                    self.assertEqual(files(other), before_other)
                if cut == 'missing':
                    self.assertIn(error, self.call(*args, cwd=home, code=1)['error'])
                    continue
                if cut == 'clone':
                    stage, = (path for path in entries if path != target and path.is_dir())
                    receipt, = entries - {stage, target}
                    raw = receipt.read_bytes()
                    owner = stage / 'owner.txt'
                    owner.write_bytes(b'preserve')
                    self.assertIn('staging changed', self.call(*args, cwd=home, code=1)['error'])
                    self.assertEqual(owner.read_bytes(), b'preserve')
                    owner.unlink()
                    saved = stage.rename(self.base / 'held-stage')
                    stage.mkdir()
                    self.assertIn('staging changed', self.call(*args, cwd=home, code=1)['error'])
                    stage.rmdir()
                    saved.rename(stage)
                    receipt.write_bytes(b'{')
                    self.assertIn('publication', self.call(*args, cwd=home, code=1)['error'])
                    self.assertEqual(receipt.read_bytes(), b'{')
                    receipt.write_bytes(raw)
                if cut == 'removed-stage':
                    # A receipt outside the removed stage still binds every published entry.
                    changed = target / 'AGENTS.md'
                    held = changed.rename(self.base / 'held-rules')
                    self.assertIn('Checkout entries changed', self.call(*args, cwd=home, code=1)['error'])
                    self.assertFalse(changed.exists())
                    held.rename(changed)
                self.assertEqual(self.apply(*args, cwd=home)['status'], 'applied')
                self.assertEqual(set(target.parent.glob('.private-checkout-*')), set())
                self.assertTrue(os.path.samestat(identity, target.stat()))
                self.assertEqual(self.call('status', cwd=home)['repos'][0]['alias'], 'copy')
                if cut == 'sync':
                    self.assertTrue(link.samefile(target))
                else:
                    self.apply('add', target, cwd=home)

    def interrupt_after_git_publication(self, args, target, *, cwd=None):
        target.mkdir(parents=True)
        approved = self.call(*args, cwd=cwd, code=2)['plan_id']
        runner = ['-c', '''import os, runpy, sys
script = sys.argv.pop(1)
main = runpy.run_path(script)['main']
rename = main.__globals__['rename_exclusive']
def interrupt(src, dst, *args):
    rename(src, dst, *args)
    if dst.name == '.git':
        print('Interrupted after publishing real Git metadata', flush=True)
        os._exit(92)
main.__globals__['rename_exclusive'] = interrupt
raise SystemExit(main())
''', str(SCRIPT)]
        result = self.run_cli(*args, '--confirm-plan', approved, cwd=cwd, runner=runner)
        self.assertEqual(result.returncode, 92, result.stdout + result.stderr)
        self.assertTrue(Path(self.git(target, 'rev-parse', '--show-toplevel')).samefile(target))
        return approved

    def test_add_refuses_to_claim_interrupted_nested_checkout(self):
        self.apply('setup')
        source = self.repo(self.base / 'source')
        target = self.home / 'repos/copy'
        args = ('clone', source.as_uri(), '--alias', 'copy')
        old_plan = self.interrupt_after_git_publication(args, target)
        receipt, = target.parent.glob('.private-checkout-*/publication.json')
        raw = receipt.read_bytes()
        published = target / 'AGENTS.md'
        saved = self.base / 'preserved-AGENTS.md'
        before = (self.home / MANIFEST).read_bytes()
        for damage in ('missing-entry', 'malformed-receipt', 'missing-receipt', 'intact'):
            with self.subTest(damage=damage):
                if damage == 'missing-entry':
                    published.rename(saved)
                    self.assertIn('Checkout entries changed', self.call(*args, code=1)['error'])
                elif damage == 'malformed-receipt':
                    receipt.write_bytes(b'{')
                elif damage == 'missing-receipt':
                    receipt.unlink()
                try:
                    prior = files(target.parent)
                    for claim in (('add', target), ('clone', 'repos/copy', '--alias', 'other')):
                        with self.subTest(claim=claim):
                            self.assertIn('preserve', self.call(*claim, code=1)['error'])
                    self.assertEqual(files(target.parent), prior)
                    self.assertEqual((self.home / MANIFEST).read_bytes(), before)
                finally:
                    if saved.exists():
                        saved.rename(published)
                    if damage in ('malformed-receipt', 'missing-receipt'):
                        receipt.write_bytes(raw)
        self.call(*args, '--confirm-plan', old_plan, code=1)
        self.assertEqual(self.apply(*args)['status'], 'applied')
        self.assertFalse(receipt.exists())
        self.assertEqual(self.git(target, 'rev-parse', 'HEAD'), self.git(source, 'rev-parse', 'HEAD'))
        ordinary = self.repo(target.parent / 'ordinary')
        self.assertEqual(self.apply('add', ordinary)['status'], 'applied')

    def test_pending_external_checkout_is_not_claimed_by_another_home(self):
        self.apply('setup')
        other = self.base / 'other'
        self.apply('setup', '--path', other)
        source = self.repo(self.base / 'source')
        target = self.base / 'copy'
        args = ('clone', source.as_uri(), '--mode', 'symlink', '--destination', target)
        self.apply(*args)
        link = self.home / 'repos/source'
        link.unlink()
        remove_fixture_tree(target)
        sync = ('sync', '--clone-missing')
        old_plan = self.interrupt_after_git_publication(sync, target)
        receipt, = target.parent.glob('.private-checkout-*/publication.json')
        journal = receipt.read_bytes()
        saved = self.base / 'original-home'
        alternate = self.base / 'physical-alias'
        alternate.symlink_to(target, target_is_directory=True)
        before = (other / MANIFEST).read_bytes()
        self.home.rename(saved)
        try:
            claim = ('link', alternate, '--mode', 'symlink')
            for raw in (journal, b'{'):
                receipt.write_bytes(raw)
                self.assertIn('preserve', self.call(*claim, cwd=other, code=1)['error'])
            receipt.write_bytes(journal)
            foreign = ('clone', source.as_uri(), '--mode', 'pointer-only', '--destination', target)
            self.assertIn('preserve', self.call(*foreign, cwd=other, code=1)['error'])
            self.assertEqual(receipt.read_bytes(), journal)
            self.assertEqual((other / MANIFEST).read_bytes(), before)
        finally:
            saved.rename(self.home)
        self.assertIn('preserve', self.call('add', target, '--alias', 'source', '--mode', 'symlink', code=1)['error'])
        for repair in (('sync',), ('doctor', '--fix')):
            self.assertIn('preserve', self.call(*repair, code=1)['error'])
            self.assertFalse(link.exists())
        twin = self.base / 'independent'
        self.git(self.base, 'clone', '--quiet', '--', source, twin)
        self.assertEqual(self.apply('add', twin, '--mode', 'pointer-only', cwd=other)['status'], 'applied')
        # Pre-fix stages keyed their directory name to both the Home and target.
        legacy_key = json.dumps([str(self.home), str(target)], ensure_ascii=False, indent=2) + '\n'
        legacy_prefix = hashlib.sha256(legacy_key.encode('utf-8')).hexdigest()[:24]
        legacy = receipt.parent.with_name(f'.private-checkout-{legacy_prefix}-' + 'a' * 24)
        receipt.parent.rename(legacy)
        self.assertIn('preserve', self.call('add', alternate, '--mode', 'pointer-only', cwd=other, code=1)['error'])
        self.call(*sync, '--confirm-plan', old_plan, code=1)
        self.assertEqual(self.apply(*sync)['status'], 'applied')
        self.assertTrue(link.samefile(target))
        self.assertFalse(legacy.exists())

    def test_pending_init_invalidates_existing_checkout_approval(self):
        self.apply('setup')
        target = self.home / 'repos/fresh'
        self.repo(target)
        claim = ('add', target)
        old_plan = self.call(*claim, code=2)['plan_id']
        target.rename(self.base / 'original')
        init = ('new', 'fresh', '--init')
        self.interrupt_after_git_publication(init, target)
        before = files(self.home)
        self.assertIn('preserve', self.call(*claim, '--confirm-plan', old_plan, code=1)['error'])
        self.assertIn('preserve', self.call('clone', target, code=1)['error'])
        self.assertEqual(files(self.home), before)
        self.assertEqual(self.apply(*init)['status'], 'applied')
        self.assertEqual(self.git(target, 'rev-parse', '--is-inside-work-tree'), 'true')

    def test_receipt_appearing_during_apply_preserves_claim_and_checkout(self):
        self.apply('setup')
        source = self.repo(self.base / 'source')
        target = self.home / 'repos/copy'
        clone = ('clone', source.as_uri(), '--alias', 'copy')
        self.interrupt_after_git_publication(clone, target)
        receipt, = target.parent.glob('.private-checkout-*/publication.json')
        raw = receipt.read_bytes()
        held = receipt.parent.rename(self.base / 'preserved-stage')
        claim = ('add', target)
        approved = self.call(*claim, code=2)['plan_id']
        manifest = (self.home / MANIFEST).read_bytes()
        runner = ['-c', '''import os, runpy, sys
from pathlib import Path
script = sys.argv.pop(1)
main = runpy.run_path(script)['main']
change = main.__globals__['FileChange']
apply = change.apply
def restore_receipt(self, *args):
    apply(self, *args)
    if self.path.name == '.gitignore':
        Path(os.environ['HELD_STAGE']).rename(os.environ['ACTIVE_STAGE'])
change.apply = restore_receipt
raise SystemExit(main())
''', str(SCRIPT)]
        env = {**self.env, 'HELD_STAGE': str(held), 'ACTIVE_STAGE': str(receipt.parent)}
        error = self.call(*claim, '--confirm-plan', approved, runner=runner, env=env, code=3)
        self.assertIn('preserve', error['error'])
        self.assertEqual((self.home / MANIFEST).read_bytes(), manifest)
        self.assertEqual(receipt.read_bytes(), raw)
        self.assertEqual((target / 'AGENTS.md').read_bytes(), b'Child rules\n')
        self.assertEqual(self.apply(*clone)['status'], 'applied')

    def test_clone_rechecks_home_before_publication(self):
        source = self.repo(self.base / 'source')
        runner = ['-c', '''import os, runpy, subprocess, sys
from pathlib import Path
script = sys.argv.pop(1)
run = subprocess.run
def race(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if 'clone' in command and result.returncode == 0:
        staged = Path(command[-1])
        assert (staged / 'AGENTS.md').read_bytes() == b'Child rules\\n'
        path = Path(os.environ['CHANGED'])
        path.write_bytes(path.read_bytes() + os.environ['APPEND'].encode() if path.exists()
                         else os.environ['APPEND'].encode())
        if os.environ.get('TRACK'):
            run(['git', 'add', '-f', '--', str(path)], cwd=Path.cwd(), check=True)
        if path.name == '.gitignore':
            assert run(['git', 'check-ignore', '-q', '--', str(staged.parent) + '/']).returncode == 0
    return result
subprocess.run = race
runpy.run_path(script, run_name='__main__')
''', str(SCRIPT)]
        args = ('clone', source.as_uri(), '--alias', 'copy')
        cases = (
            ('.gitignore', '# concurrent change\n', '.gitignore'),
            ('repos/.gitignore', '!/copy/\n', 'Git does not ignore repos/copy/'),
            ('AGENTS.md', '\nConcurrent user note.\n', 'AGENTS.md'),
            (MANIFEST, '\n', 'manifest.json'),
            ('repos/tracked.txt', 'concurrent tracked data\n', 'entries are tracked'),
        )
        for index, (relative, appended, message) in enumerate(cases):
            with self.subTest(path=relative):
                self.home = self.base / f'race-{index}'
                self.home.mkdir()
                self.git(self.home, 'init', '-q')
                self.apply('setup')
                self.git(self.home, 'add', '.gitignore', 'AGENTS.md', MANIFEST)
                index_before = self.git_bytes(self.home, 'ls-files', '--stage', '-z')
                ignore = self.home / '.gitignore'
                # Exclude members and staging, but allow rules within repos/ to take effect.
                approved_ignore = ignore.read_bytes() + b'!/repos/\n/repos/*\n'
                ignore.write_bytes(approved_ignore)
                workspace = self.home / 'repos'
                workspace.mkdir(exist_ok=True)
                manifest = (self.home / MANIFEST).read_bytes()
                agents = (self.home / 'AGENTS.md').read_bytes()
                path = self.home / relative
                original = path.read_bytes() if path.exists() else None
                preview = self.call(*args, code=2)
                env = {**self.env, 'CHANGED': str(path), 'APPEND': appended}
                if path.name == 'tracked.txt':
                    env['TRACK'] = '1'
                error = self.call(*args, '--confirm-plan', preview['plan_id'], runner=runner, env=env, code=3)
                self.assertIn(message, error['error'])
                self.assertEqual(path.read_bytes(), (original or b'') + appended.encode())
                if path == workspace / '.gitignore':
                    check = subprocess.run(['git', 'check-ignore', '-q', '--', 'repos/copy/'],
                                           cwd=self.home, env=self.env)
                    self.assertEqual(check.returncode, 1)
                    self.assertEqual(ignore.read_bytes(), approved_ignore)
                if path.name == 'tracked.txt':
                    self.assertEqual(self.git(self.home, 'ls-files', '--', path), 'repos/tracked.txt')
                else:
                    self.assertEqual(self.git_bytes(self.home, 'ls-files', '--stage', '-z'), index_before)
                self.assertFalse((workspace / 'copy').exists())
                self.assertEqual(list(workspace.glob('.private-checkout-*')), [])
                self.assertEqual((self.home / MANIFEST).read_bytes(),
                                 manifest + appended.encode() if relative == MANIFEST else manifest)
                self.assertEqual((self.home / 'AGENTS.md').read_bytes(),
                                 agents + appended.encode() if relative == 'AGENTS.md' else agents)

    def test_aborted_clone_removes_readonly_staging_but_keeps_user_files(self):
        self.apply('setup')
        source = self.repo(self.base / 'source')
        target = self.home / 'repos/copy'
        runner = ['-c', '''import errno, os, runpy, stat, subprocess, sys
from pathlib import Path
script, target = sys.argv.pop(1), Path(os.environ['TARGET'])
main = runpy.run_path(script)['main']
run, unlink = subprocess.run, os.unlink
def observe(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if 'clone' in command and result.returncode == 0:
        pack = Path(command[-1]) / '.git/objects/pack'
        readonly = pack / 'cleanup-probe.idx'
        readonly.write_bytes(b'staging')
        readonly.chmod(stat.S_IREAD)
        target.mkdir()
        owner = target / readonly.name
        owner.write_bytes(b'preserve')
        owner.chmod(stat.S_IREAD)
    return result
def deny_readonly(path, *args, **kwargs):
    if os.name != 'nt' and Path(path).name == 'cleanup-probe.idx':
        error = PermissionError(errno.EACCES, 'simulated readonly unlink', path)
        error.winerror = 5
        raise error
    return unlink(path, *args, **kwargs)
subprocess.run, os.unlink = observe, deny_readonly
if os.name != 'nt' and 'unlink_readonly' in main.__globals__:
    main.__globals__['unlink_readonly'] = unlink
raise SystemExit(main())
''', str(SCRIPT)]
        args = ('clone', source.as_uri(), '--alias', 'copy')
        before = (self.home / MANIFEST).read_bytes()
        approval = self.call(*args, code=2)['plan_id']
        result = self.call(*args, '--confirm-plan', approval, code=3, runner=runner,
                           env={**self.env, 'TARGET': str(target)})
        self.assertIn('Checkout target must be empty', result['error'])
        self.assertEqual(list(target.parent.glob('.private-checkout-*')), [])
        owner = target / 'cleanup-probe.idx'
        self.assertEqual(owner.read_bytes(), b'preserve')
        self.assertFalse(owner.stat().st_mode & 0o200)
        self.assertEqual((self.home / MANIFEST).read_bytes(), before)

    def test_sync_clone_rechecks_allow_earlier_jobs(self):
        self.git(self.home, 'init', '-q')
        self.apply('setup')
        source = self.repo(self.base / 'source')
        targets = [self.home / 'repos' / alias for alias in ('first', 'second')]
        for target in targets:
            self.apply('clone', source.as_uri(), '--alias', target.name)
            remove_fixture_tree(target)
        targets[1].mkdir()
        before = (self.home / MANIFEST).read_bytes()
        args = ('sync', '--clone-missing')
        self.assertEqual(self.apply(*args)['status'], 'applied')
        for target in targets:
            self.assertEqual(self.git(target, 'rev-parse', 'HEAD'), self.git(source, 'rev-parse', 'HEAD'))
        self.assertEqual(self.apply(*args)['status'], 'unchanged')
        self.assertEqual((self.home / MANIFEST).read_bytes(), before)

    def test_checkout_publication_never_overwrites_a_concurrent_target(self):
        self.apply('setup')
        source = self.repo(self.base / 'clone-source')
        runner = ['-c', '''import os, runpy, subprocess, sys
from pathlib import Path
script = sys.argv.pop(1)
target = Path(os.environ['TARGET'])
main = runpy.run_path(script)['main']
run = subprocess.run
move = main.__globals__['rename_exclusive']
def race(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if 'clone' in command and result.returncode == 0 and os.environ['RACE'] == 'replace':
        target.rename(target.with_suffix('.original'))
        target.mkdir()
    return result
def race_at_publication(src, dst, *args):
    if os.environ['RACE'] == 'missing':
        # Create an empty directory after the last Python preflight.
        target.mkdir()
    elif os.environ['RACE'] == 'populate' and dst.name == 'AGENTS.md':
        (target / 'owner.txt').write_bytes(b'preserve')
    move(src, dst, *args)
subprocess.run = race
main.__globals__['rename_exclusive'] = race_at_publication
raise SystemExit(main())
''', str(SCRIPT)]
        (self.home / 'repos').mkdir(exist_ok=True)
        for race in ('missing', 'replace', 'populate'):
            with self.subTest(race=race):
                target = self.home / 'repos' / race
                if race != 'missing':
                    target.mkdir()
                args = ('clone', source.as_uri(), '--alias', race)
                approval = self.call(*args, code=2)['plan_id']
                env = {**self.env, 'TARGET': str(target), 'RACE': race}
                self.call(*args, '--confirm-plan', approval, runner=runner, env=env, code=3)
                self.assertFalse((target / '.git').exists())
                if race == 'replace':
                    self.assertTrue(target.with_suffix('.original').is_dir())
                if race == 'populate':
                    self.assertEqual((target / 'owner.txt').read_bytes(), b'preserve')
                else:
                    self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(self.call('status')['repos'], [])

    def test_replaced_empty_clone_target_invalidates_approval(self):
        self.apply('setup')
        target = self.home / 'repos/empty'
        target.mkdir(parents=True)
        args = ('add', 'empty', '--init')
        preview = self.call(*args, code=2)
        target.rename(self.home / 'repos/original')
        target.mkdir()
        self.call(*args, '--confirm-plan', preview['plan_id'], code=1)
        self.assertTrue((self.home / 'repos/original').is_dir())
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(self.call('status')['repos'], [])

    def test_unignored_private_staging_refuses_payload(self):
        self.git(self.home, 'init', '-q')
        self.apply('setup', '--scope', 'team')
        member = self.repo(self.base / 'private')
        ignore = self.home / '.gitignore'
        ignore.write_bytes(ignore.read_bytes() + b'!/.sbtd-home/.private-*\n/.sbtd-home/.private-probe\n')
        args = ('add', member, '--mode', 'pointer-only')
        preview = self.call(*args, code=2)
        self.call(*args, '--confirm-plan', preview['plan_id'], code=3)
        self.assertFalse((self.home / OVERRIDES).exists())
        self.assertEqual(self.call('status')['repos'], [])
        self.assertEqual(list((self.home / META).glob('.private-*')), [])

    def test_unignored_workspace_members_refuse_publication(self):
        self.git(self.home, 'init', '-q')
        self.apply('setup', '--scope', 'team')
        child = self.repo(self.base / 'external', ORIGIN)
        ignore = self.home / '.gitignore'
        ignore.write_bytes(ignore.read_bytes() + b'!/repos/\n/repos/*\n!/repos/nested/\n!/repos/link\n')
        commands = (('add', 'nested', '--init'), ('link', child, '--alias', 'link', '--mode', 'symlink'))
        for args in commands:
            with self.subTest(args=args):
                preview = self.call(*args, code=2)
                denied = self.call(*args, '--confirm-plan', preview['plan_id'], code=3)
                self.assertIn('Git does not ignore repos/', denied['error'])
        self.assertFalse((self.home / 'repos/nested').exists())
        self.assertFalse((self.home / 'repos/link').is_symlink())
        self.assertFalse((self.home / OVERRIDES).exists())
        self.assertEqual(self.call('status')['repos'], [])

    def test_clone_staging_must_be_ignored_before_git_writes(self):
        self.git(self.home, 'init', '-q')
        self.apply('setup')
        source = self.repo(self.base / 'source')
        (self.home / 'keep.txt').write_bytes(b'owner content')
        ignore = self.home / '.gitignore'
        original = ignore.read_bytes() + b'!/repos/\n/repos/*\n!/repos/.private-checkout-*/\n'
        ignore.write_bytes(original)
        self.assertTrue(self.git(self.home, 'check-ignore', '--no-index', '--', 'repos/copy/'))
        runner = ['-c', '''import os, runpy, subprocess, sys
script = sys.argv.pop(1)
run = subprocess.run
def detect_clone(command, *args, **kwargs):
    if 'clone' in command:
        print('Unexpected Git clone into ' + command[-1], flush=True)
        os._exit(95)
    return run(command, *args, **kwargs)
subprocess.run = detect_clone
runpy.run_path(script, run_name='__main__')
''', str(SCRIPT)]
        args = ('clone', source.as_uri(), '--alias', 'copy')
        preview = self.call(*args, code=2)
        result = self.run_cli(*args, '--confirm-plan', preview['plan_id'], runner=runner)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('Private path is not ignored by Git: repos/.private-checkout-', json.loads(result.stdout)['error'])
        self.assertEqual(ignore.read_bytes(), original)
        self.assertEqual((self.home / 'keep.txt').read_bytes(), b'owner content')
        self.assertEqual(list((self.home / 'repos').iterdir()), [])
        self.assertEqual(self.call('status')['repos'], [])
