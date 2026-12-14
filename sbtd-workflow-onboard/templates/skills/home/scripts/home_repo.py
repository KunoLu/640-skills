"""Home Repo core. No host, installer, or single-repository task dependencies."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import date
import errno
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shlex
import shutil
import stat
from string import Template
import subprocess
import sys
import time
from urllib.parse import unquote, urlsplit


META = '.sbtd-home'
MANIFEST = f'{META}/manifest.json'
OVERRIDES = f'{META}/local-overrides.json'
LOCK = f'{META}/.lock'
HANDOFFS = f'{META}/handoffs'
GROUPS = f'{META}/groups'
MODES = ('nested', 'symlink', 'pointer-only')
SCOPES = ('personal', 'team')
HOSTS = ('agy', 'antigravity', 'codex', 'kimi', 'claude', 'omp')
ANCHOR = ('<!-- SBTD-HOME:REPOS:START -->', '<!-- SBTD-HOME:REPOS:END -->')
IGNORE = ('# SBTD-HOME:IGNORE:START', '# SBTD-HOME:IGNORE:END')
TEMPLATES = Path(__file__).resolve().parents[1] / 'assets/templates'
TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?', re.IGNORECASE)
CONTROL = re.compile(r'[\x00-\x1f\x7f\ud800-\udfff]')
ORIGIN_CREDENTIALS = re.compile(
    r'^(?!ssh://[A-Za-z0-9._-]+@[^/?#@]*(?:[/?#]|$))[A-Za-z][A-Za-z0-9+.-]*://[^/?#]*@')
SHARED_TEXT = re.compile(r'[^:/\\%~<>`]*')
LOCAL_MARKDOWN_PATH = re.compile(r'(?<![\w:/.-])(?:file:|[a-z]:[/\\]|\\\\|~[/\\]|/(?=[^\s)>]))', re.IGNORECASE)
SCP = re.compile(r'([A-Za-z0-9._-]+)@([A-Za-z0-9.-]+):([A-Za-z0-9._/-]+)')
NETWORK_PATH = re.compile(r'[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*')
NETWORK_HOST = re.compile(r'[A-Za-z0-9.-]+')
DEFAULT_PORT = {'http': 80, 'https': 443, 'ssh': 22, 'git': 9418}
LEGACY_STAGE = re.compile(r'\.private-checkout-[0-9a-f]{24}-[0-9a-f]{24}')
PRIVATE_STAGE = re.compile(r'\.private-checkout-(?:(?:for-)?[0-9a-f]{24}-|fresh-)[0-9a-f]{24}')
CLEANUP_RECEIPT = re.compile(r'(\.private-checkout-(?:for-)?[0-9a-f]{24}-[0-9a-f]{24})'
                             r'\.([0-9a-f]+-[0-9a-f]+)\.receipt')
REGISTRY_HELP = 'Set SBTD_HOME_REGISTRY to a writable private registry file outside any worktree.'


class HomeError(Exception):
    """A refusal that can be displayed without a traceback."""


class ApplyError(HomeError):
    """An approved operation stopped; earlier steps may be published."""


def require(condition, message):
    if not condition:
        raise HomeError(message)


def token(value, label):
    require(isinstance(value, str) and TOKEN.fullmatch(value) and not value.endswith('.')
            and not DEVICE.fullmatch(value), f'Invalid {label}: use a portable identifier.')
    return value


def directory_name(value):
    require(isinstance(value, str) and 0 < len(value) <= 128 and not value.startswith('.')
            and not value.endswith((' ', '.')) and not DEVICE.fullmatch(value)
            and not CONTROL.search(value) and not re.search(r'[/\\:*?"<>|`{}]', value),
            'Invalid nested directory name.')
    return value


def shared_text(value, label, limit, *, empty=False):
    require(isinstance(value, str) and (empty or value.strip()) and len(value) <= limit
            and not CONTROL.search(value) and SHARED_TEXT.fullmatch(value), f'Invalid {label}: use text without local path syntax.')
    return value


def absolute(value):
    if not isinstance(value, str) or CONTROL.search(value):
        return False
    if value.startswith(('//', '\\\\')):
        return PureWindowsPath(value).is_absolute() and not value.replace('/', '\\').startswith(('\\\\?\\', '\\\\.\\'))
    return PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()


def path_from(value):
    path = Path(value).expanduser().absolute()
    require(not CONTROL.search(str(path)), 'Control characters are not allowed in paths.')
    return path


def physical(path):
    try:
        resolved = path.resolve()
        require(not CONTROL.search(str(resolved)), 'Path must be valid Unicode without control characters.')
        return resolved
    except (RuntimeError, OSError) as exc:
        raise HomeError(f'Cannot resolve path; check permissions or a cyclic symlink: {path}') from exc


def same(left, right):
    try:
        return left.samefile(right)
    except FileNotFoundError:
        return left == right


def inside(path, parent):
    return any(same(part, parent) for part in (path, *path.parents))


def entry(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def reparse(info):
    return info is not None and (stat.S_ISLNK(info.st_mode) or
                                getattr(info, 'st_file_attributes', 0) & 0x400)


def directories(path):
    for part in reversed((path, *path.parents)):
        info = entry(part)
        require(info is None or (stat.S_ISDIR(info.st_mode) and not reparse(info)),
                f'Unsafe directory or symlink: {part}')


def regular(path):
    directories(path.parent)
    info = entry(path)
    require(info is None or (stat.S_ISREG(info.st_mode) and not reparse(info) and info.st_nlink == 1),
            f'Unsafe file or link: {path}')
    return info


def file_bytes(path):
    return path.read_bytes() if regular(path) else None


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def digest(value):
    return hashlib.sha256(value).hexdigest() if value is not None else None


def json_object(raw, label):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), f'Duplicate keys in {label}.')
        return result

    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HomeError(f'Invalid UTF-8 JSON in {label}.') from exc
    require(isinstance(value, dict) and type(value.get('schema_version')) in (int, float)
            and value['schema_version'] == 1, f'Unknown or missing {label} schema_version (expected 1).')
    value['schema_version'] = 1
    return value


@contextmanager
def file_lock(path, before_create=None):
    regular(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    regular(path)
    flags = os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        if before_create is not None:
            before_create()
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            fd = os.open(path, flags)
    try:
        require(regular(path) is not None and os.path.samestat(os.fstat(fd), path.stat()),
                f'Lock file changed: {path}')
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            deadline = time.monotonic() + 10
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    require(time.monotonic() < deadline, f'Lock busy: {path}; preview again.')
                    time.sleep(0.05)
        require(os.path.samestat(os.fstat(fd), path.stat()), f'Lock file changed: {path}')
        yield
    finally:
        os.close(fd)


@contextmanager
def pinned_directory(path, *, create=True):
    directories(path)
    if create:
        path.mkdir(parents=True, exist_ok=True)
        directories(path)
    if os.name == 'nt':
        yield None, path.stat()
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, os.fstat(fd)
    finally:
        os.close(fd)


def verify_directory(path, original):
    directories(path)
    require(os.path.samestat(path.stat(), original), f'Directory changed after validation: {path}')


@contextmanager
def staged_file(path, content, mode, prefix='.home-write-', check=None):
    with pinned_directory(path.parent) as (parent, original):
        name = prefix + os.urandom(12).hex()
        temp = path.parent / name
        endpoint = name if parent is not None else temp
        handle = os.open(endpoint, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0),
                         mode, dir_fd=parent)
        try:
            with os.fdopen(handle, 'wb') as stream:
                verify_directory(path.parent, original)
                if check is not None:
                    check(temp)
                if parent is not None:
                    os.fchmod(stream.fileno(), mode)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            verify_directory(path.parent, original)
            yield temp, parent, original
        finally:
            if parent is None:
                verify_directory(path.parent, original)
            try:
                os.unlink(endpoint, dir_fd=parent)
            except FileNotFoundError:
                pass


def replace_file(path, before, after, *, private=False, check=None):
    if before == after:
        return
    info = regular(path)
    require(file_bytes(path) == before, f'File changed after preview: {path}')
    if after is None:
        with pinned_directory(path.parent) as (parent, original):
            verify_directory(path.parent, original)
            require(file_bytes(path) == before, f'File changed before removal: {path}')
            os.unlink(path.name if parent is not None else path, dir_fd=parent)
        return
    mode = 0o600 if private else (stat.S_IMODE(info.st_mode) if info else 0o644)
    with staged_file(path, after, mode, '.private-' if private else '.home-write-', check) as (temp, parent, original):
        verify_directory(path.parent, original)
        require(file_bytes(path) == before, f'File changed before publication: {path}')
        if parent is None:
            os.replace(temp, path)
        else:
            os.replace(temp.name, path.name, src_dir_fd=parent, dst_dir_fd=parent)


def git(path, *args, config=(), timeout=15, input_bytes=None):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1', LC_ALL='C')
    env['GIT_ALLOW_PROTOCOL'] = 'file:http:https:ssh:git' if args[0] == 'clone' else ''
    command = ['git', '--no-optional-locks', '-C', str(path), '-c', 'core.fsmonitor=false',
               '-c', 'core.hooksPath=' + os.devnull]
    for item in config:
        command.extend(('-c', item))
    try:
        return subprocess.run([*command, *args], env=env, input=input_bytes,
                              stdin=subprocess.DEVNULL if input_bytes is None else None,
                              capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise HomeError(f'Git {args[0]} timed out; inspect the target and preview again.') from exc
    except FileNotFoundError as exc:
        raise HomeError('Git is required on PATH.') from exc


def git_text(result):
    return result.stdout.decode('utf-8').rstrip('\r\n')


def git_root(path):
    result = git(path, 'rev-parse', '--show-toplevel')
    if result.returncode == 0:
        return physical(Path(git_text(result)))
    if b'not a git repository' in result.stderr or b'must be run in a work tree' in result.stderr:
        return None
    raise HomeError('Cannot safely inspect Git checkout; check repository ownership and permissions.')


def git_origin(path):
    result = git(path, 'config', '--null', '--get', 'remote.origin.url')
    require(result.returncode in (0, 1), 'Cannot safely read origin.')
    return result.stdout.removesuffix(b'\0').decode('utf-8') if result.returncode == 0 else None


def branch_name(path):
    result = git(path, 'symbolic-ref', '--quiet', '--short', 'HEAD')
    require(result.returncode in (0, 1), 'Cannot read checkout branch.')
    return git_text(result) if result.returncode == 0 else None


@dataclass(frozen=True)
class Checkout:
    path: Path
    admin: Path
    common: Path
    reciprocal: bool

    @property
    def linked(self):
        return not same(self.admin, self.common)


def checkout(path):
    if not path.is_dir():
        return None
    root = git_root(path)
    if root is None:
        return None
    require(inside(physical(path), root), 'Git reported a checkout outside the active path.')
    probe = git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir',
                '--absolute-git-dir', '--is-bare-repository')
    require(probe.returncode == 0, 'Cannot prove Git common-dir ownership.')
    rows = git_text(probe).splitlines()
    require(len(rows) == 3 and rows[2] == 'false' and all(absolute(s) for s in rows[:2]),
            'Expected a non-bare Git checkout with an absolute common-dir.')
    common, admin = (physical(Path(text)) for text in rows[:2])
    dotgit = root / '.git'
    if dotgit.is_dir():
        reciprocal = not reparse(entry(dotgit)) and same(dotgit, admin) and same(admin, common)
    else:
        pointer = file_bytes(dotgit)
        value = pointer.decode('utf-8').rstrip('\r\n') if pointer else ''
        reciprocal = value.startswith('gitdir: ') and same(physical(root / value[8:]), admin)
        if reciprocal and not same(admin, common):
            back = file_bytes(admin / 'gitdir')
            relative = back.decode('utf-8').rstrip('\r\n') if back else ''
            reciprocal = (bool(relative) and same(admin.parent, common / 'worktrees')
                          and same(physical(admin / relative), dotgit))
        elif reciprocal and common.name.lower() == '.git' and not same(common.parent, root):
            # A gitfile pointing at a conventional main's .git is not another owner.
            owner = git_root(common.parent)
            if owner and same(owner, common.parent):
                reciprocal = False
    return Checkout(root, admin, common, reciprocal)


def status_safe(path, seen):
    if path in seen:
        return
    seen.add(path)
    filters = git(path, 'config', '--name-only', '--get-regexp', r'^filter\..*\.(clean|process)$')
    require(filters.returncode == 1, 'Git status unavailable: configured external filters cannot run in a read-only probe.')
    index = git(path, 'ls-files', '--stage', '-z')
    require(index.returncode == 0, 'Cannot inspect Git index without optional locks.')
    for record in index.stdout.split(b'\0'):
        if record.startswith(b'160000 '):
            child = path / record.split(b'\t', 1)[1].decode('utf-8')
            directories(child)
            if entry(child / '.git') is not None:
                member = exact_checkout(child)
                require(member, 'Git status unavailable: cannot prove the nested submodule checkout.')
                status_safe(member.path, seen)


def read_status(path):
    status_safe(path, set())
    result = git(path, 'status', '--porcelain=v1')
    require(result.returncode == 0, 'Could not inspect Git status without optional locks.')
    return git_text(result)


def exact_checkout(path):
    value = checkout(path)
    return value if value and value.reciprocal and same(value.path, path) else None


def existing_parent(path):
    return next(part for part in (path, *path.parents) if part.is_dir())


def home_location(path, *, directory=True):
    start = path if directory else path.parent
    directories(start)
    parent = existing_parent(start)
    top = git_root(parent)
    require(top is None or same(top, path), 'Home must not write inside another Git checkout.')
    if top is None:
        require(git(parent, 'rev-parse', '--absolute-git-dir').returncode != 0,
                'Home must not write inside Git metadata or a bare repository.')


def valid_origin(value):
    return (isinstance(value, str) and 0 < len(value) <= 2048 and not value[0].isspace()
            and not CONTROL.search(value) and not ORIGIN_CREDENTIALS.match(value))


def network_remote(value):
    if not valid_origin(value):
        return None
    scp = SCP.fullmatch(value)
    if scp:
        host, name = scp[2], scp[3]
    else:
        scheme, _, address = value.partition('://')
        authority, slash, name = address.partition('/')
        if scheme not in DEFAULT_PORT or not slash:
            return None
        username, at, host_port = authority.rpartition('@')
        if at and (scheme != 'ssh' or not TOKEN.fullmatch(username)):
            return None
        host, colon, port = host_port.partition(':')
        if not NETWORK_HOST.fullmatch(host):
            return None
        if colon:
            significant = port.lstrip('0')
            if not re.fullmatch(r'[1-9][0-9]{0,4}', significant):
                return None
            number = int(significant)
            if number > 65535:
                return None
            if number != DEFAULT_PORT[scheme]:
                host = f'{host}:{number}'
    if not NETWORK_PATH.fullmatch(name) or any(part in ('.', '..') for part in name.split('/')):
        return None
    return host.lower(), name.removesuffix('.git')


def remote_key(value, base):
    if not valid_origin(value):
        return None
    network = network_remote(value)
    if network:
        return ('network', *network)
    if '://' in value:
        try:
            url = urlsplit(value)
        except ValueError:
            return None
        if (url.scheme != 'file' or url.query or url.fragment or '@' in url.netloc
                or (url.netloc not in ('', 'localhost') and os.name != 'nt')):
            return None
        value = unquote(url.path)
        if os.name == 'nt':
            if url.netloc not in ('', 'localhost'):
                value = f'//{url.netloc}{value}'
            elif re.match(r'/[A-Za-z]:', value):
                value = value[1:]
    elif not absolute(value) and (':' in value or value.startswith('~')):
        return None
    if CONTROL.search(value):
        return None
    return ('local', physical(base / value))


def validate_manifest(doc):
    require(set(doc) == {'schema_version', 'name', 'scope', 'default_mode', 'workspace_dir',
                        'progressive_disclosure_threshold', 'repos'}, 'Invalid manifest fields.')
    shared_text(doc['name'], 'Home name', 80)
    require(doc['scope'] in SCOPES and doc['default_mode'] in MODES, 'Invalid manifest scope or mode.')
    workspace = token(doc['workspace_dir'], 'workspace directory')
    require(workspace.casefold() not in {'agents.md', 'claude.md', 'gemini.md', 'ai', 'docs', 'specs',
                                         'glossary.md', 'glossary-map.md'}, 'Reserved workspace directory.')
    threshold = doc['progressive_disclosure_threshold']
    require(type(threshold) in (int, float) and 1 <= threshold <= 10 and int(threshold) == threshold,
            'Disclosure threshold must be an integer in 1..10.')
    doc['progressive_disclosure_threshold'] = int(threshold)
    require(isinstance(doc['repos'], list), 'Manifest repos must be an array.')
    aliases, locations, groups = set(), set(), {}
    base = {'alias', 'group', 'mode', 'remote', 'hint'}
    for row in doc['repos']:
        require(isinstance(row, dict) and base <= row.keys() and row['mode'] in MODES,
                'Invalid manifest member.')
        alias = token(row['alias'], 'alias').lower()
        group = token(row['group'], 'group')
        require(alias not in aliases and groups.setdefault(group.lower(), group) == group,
                'Duplicate alias or ambiguous group spelling.')
        aliases.add(alias)
        shared_text(row['hint'], 'hint', 160, empty=True)
        remote = row['remote']
        require(remote is None or valid_origin(remote), 'Invalid origin.')
        if doc['scope'] == 'team' and remote is not None:
            require(network_remote(remote), 'team origin must be a portable network Git locator; local paths are refused.')
        if row['mode'] == 'nested':
            require(set(row) == base | {'directory'}, 'Invalid nested member fields.')
            location = directory_name(row['directory']).casefold()
        elif doc['scope'] == 'personal':
            require(set(row) == base | {'local_path'} and absolute(row['local_path']),
                    'Personal external member requires an absolute local_path.')
            location = alias if row['mode'] == 'symlink' else None
        else:
            require(set(row) == base, 'team external paths belong only in local-overrides.json.')
            location = alias if row['mode'] == 'symlink' else None
        if location:
            require(location not in locations, 'Two member paths occupy the same workspace entry.')
            locations.add(location)
    return doc


def validate_overrides(raw):
    if raw is None:
        return {}
    doc = json_object(raw, 'local-overrides')
    require(set(doc) == {'schema_version', 'paths'} and isinstance(doc['paths'], dict),
            'Invalid local-overrides fields.')
    for alias, local in doc['paths'].items():
        token(alias, 'override alias')
        require(absolute(local), 'An override path must be absolute.')
    return doc['paths']


@dataclass
class Home:
    root: Path
    raw: bytes | None
    manifest: dict
    local_raw: bytes | None = None
    paths: dict = field(default_factory=dict)

    @property
    def workspace(self):
        return self.root / self.manifest['workspace_dir']

    def path(self, row):
        if row['mode'] == 'nested':
            return self.workspace / row['directory']
        value = row.get('local_path', self.paths.get(row['alias']))
        return Path(value) if value and Path(value).is_absolute() else None


def load_home(root):
    raw = file_bytes(root / MANIFEST)
    if raw is None:
        return None
    manifest = validate_manifest(json_object(raw, 'manifest'))
    if manifest['scope'] == 'team':
        local_raw = file_bytes(root / OVERRIDES)
        return Home(root, raw, manifest, local_raw, validate_overrides(local_raw))
    return Home(root, raw, manifest)


def registry_path():
    if override := os.environ.get('SBTD_HOME_REGISTRY'):
        return path_from(override)
    if os.name == 'nt':
        profile = os.environ.get('LOCALAPPDATA')
        require(profile, REGISTRY_HELP)
        config = Path(profile)
    else:
        config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return path_from(config / 'sbtd-home/registry.json')


def load_registry(path):
    try:
        raw = file_bytes(path)
    except PermissionError as exc:
        raise HomeError(f'Registry access denied. {REGISTRY_HELP}') from exc
    if raw is None:
        return None, []
    doc = json_object(raw, 'registry')
    require(set(doc) == {'schema_version', 'homes'} and isinstance(doc['homes'], list), 'Invalid registry fields.')
    for row in doc['homes']:
        require(isinstance(row, dict) and set(row) == {'name', 'path'} and absolute(row['path'])
                and Path(row['path']).is_absolute(), 'Invalid registered Home path.')
        shared_text(row['name'], 'registered Home name', 80)
    return raw, doc['homes']


def registered_homes():
    _, rows = load_registry(registry_path())
    homes, warnings = [], []
    for row in rows:
        try:
            home = load_home(physical(Path(row['path'])))
        except (HomeError, OSError):
            home = None
        if home is None or home.manifest['name'] != row['name']:
            warnings.append(f'Stale registry entry: {row["name"]} ({row["path"]}). Run setup at that Home to repair.')
        elif not any(same(previous.root, home.root) for previous in homes):
            homes.append(home)
    return homes, warnings


def explicit_roots(selector):
    path = path_from(selector)
    if path.is_dir() or Path(selector).is_absolute() or any(sep in selector for sep in ('/', '\\')):
        return [physical(path)]
    homes, _ = registered_homes()
    return [home.root for home in homes if home.manifest['name'] == selector]


def ancestors(cwd):
    logical = os.environ.get('PWD')
    candidates = [cwd]
    if logical and Path(logical).is_absolute() and same(Path(logical), cwd):
        candidates.insert(0, Path(logical))
    seen = set()
    for path in candidates:
        for parent in (path, *path.parents):
            if str(parent) not in seen:
                seen.add(str(parent))
                yield parent


def match(home, current, origin):
    if current is None:
        return None, None
    hint = None
    local_ok = home.local_raw is None or private_overrides_usable(home)
    for row in home.manifest['repos']:
        path = verified_member_path(home, row, local_ok)
        if path and current.reciprocal:
            main = path
            # A separate admin directory is never a main checkout merely because of its parent.
            if not current.linked and same(main, current.path):
                return row, main
            if current.linked and main.is_dir():
                owner = exact_checkout(main)
                if owner and not owner.linked and same(owner.common, current.common):
                    return row, main
        if origin and row['remote']:
            key = remote_key(row['remote'], path or home.root)
            if key == origin:
                hint = row
    return hint, None


def remote_hint(current):
    return remote_key(git_origin(current.path), current.path) if current else None


def matching_parent(args, cwd):
    current = checkout(cwd)
    if args.home:
        roots = explicit_roots(args.home)
        return choose_home([load_home(path) for path in roots], current, cwd, 'explicit', selected=True)
    if override := os.environ.get('SBTD_HOME_REPO'):
        home = load_home(physical(path_from(override)))
        require(home, 'SBTD_HOME_REPO does not name a valid Home.')
        return choose_home([home], current, cwd, 'environment', selected=True)
    for candidate in ancestors(cwd):
        home = load_home(physical(candidate))
        if home:
            return choose_home([home], current, cwd, 'ancestor', selected=True)
    homes, warnings = registered_homes()
    return choose_home(homes, current, cwd, 'registry', warnings=warnings)


def choose_home(homes, current, cwd, level, *, selected=False, warnings=()):
    hits = []
    for home in homes:
        if home is None:
            continue
        if same(home.root, cwd) or (current and same(current.path, home.root)):
            hits.append((home, None, None, 'home'))
            continue
        row, main = match(home, current, None)
        if main:
            hits.append((home, row, main, 'exact'))
    if not hits:
        origin = remote_hint(current)
        for home in homes:
            if home is not None:
                row = match(home, current, origin)[0]
                if row or selected:
                    hits.append((home, row, None, 'remote' if row else 'unproven'))
    if len(hits) > 1:
        return None, None, None, current, {'status': 'ambiguous', 'level': level, 'candidates': [
            {'home': str(home.root), 'name': home.manifest['name'], 'match': quality} for home, _, _, quality in hits
        ], 'next': 'Specify --home <name|path>.'}, 1
    if not hits:
        return None, None, None, current, {'status': 'not-found', 'warnings': list(warnings),
                'next': 'No proven Home. Use setup or explicitly register the main checkout with add.'}, 1
    home, row, main, quality = hits[0]
    result = {'status': 'found', 'home': str(home.root), 'name': home.manifest['name'],
              'level': level, 'match': quality}
    if quality in ('remote', 'unproven'):
        result['next'] = 'A locator is not membership proof; explicitly register the main checkout with add.'
    return home, row, main, current, result, 0


def scope_home(args, cwd):
    if not args.home and not os.environ.get('SBTD_HOME_REPO') and (local := load_home(cwd)):
        return local
    home, _, _, _, result, _ = matching_parent(args, cwd)
    require(home and (result['match'] in ('home', 'exact') or args.home),
            result.get('next', 'Select a Home with --home.'))
    return home


def templates(name):
    return (TEMPLATES / name).read_bytes().decode('utf-8')


def row_index(home, row):
    label = f'- `{row["alias"]}`'
    path = f' `{home.manifest["workspace_dir"]}/{row["directory"]}`' if row['mode'] == 'nested' else f' ({row["mode"]})'
    return label + path + (f' — {row["hint"]}' if row['hint'] else '')


def grouped(home):
    groups = {}
    if len(home.manifest['repos']) > home.manifest['progressive_disclosure_threshold']:
        for row in home.manifest['repos']:
            groups.setdefault(row['group'], []).append(row)
    return dict(sorted(groups.items()))


def anchor_replace(source, markers, content, *, label):
    start, finish = map(str.encode, markers)
    if source is None:
        return None
    if start not in source and finish not in source:
        return None
    starts = list(re.finditer(rb'^' + re.escape(start) + rb'\r?$', source, re.MULTILINE))
    ends = list(re.finditer(rb'^' + re.escape(finish) + rb'\r?$', source, re.MULTILINE))
    require(len(starts) == 1 and len(ends) == 1 and starts[0].end() < ends[0].start(),
            f'Broken {label} managed anchor; preserve original and repair the marker pair manually.')
    newline = b'\r\n' if starts[0][0].endswith(b'\r') else b'\n'
    return (source[:starts[0].end()] + newline + content.encode('utf-8').replace(b'\n', newline)
            + newline + source[ends[0].start():])


def group_markers(group):
    return tuple(f'<!-- SBTD-HOME:GROUP:{group}:{side} -->' for side in ('START', 'END'))


def rendering(home):
    groups = grouped(home)
    if groups:
        lines = [f'- [{group}]({GROUPS}/{group}.md) ({len(rows)})'
                 for group, rows in list(groups.items())[:10]]
        if len(groups) > 10:
            lines.append(f'- [All groups]({GROUPS}/) ({len(groups)} groups)')
    else:
        lines = [row_index(home, row) for row in home.manifest['repos']] or ['- No registered repositories.']
    return '\n'.join(lines), {f'{group}.md': Template(templates('repo-group.md.template')).substitute(
        group=group, index='\n'.join(row_index(home, row) for row in members)).encode('utf-8')
        for group, members in groups.items()}


def ignore_rules(home):
    return (f'/{home.manifest["workspace_dir"]}/', f'/{OVERRIDES}', f'/{HANDOFFS}/', f'/{LOCK}',
            f'/{META}/.private-*', f'/{META}/.home-write-*', f'/{GROUPS}/.home-write-*', '/.home-write-*')


def ignore_bytes(home, old):
    content = '\n'.join(ignore_rules(home))
    replacement = anchor_replace(old, IGNORE, content, label='.gitignore')
    if replacement is not None:
        return replacement
    block = '\n'.join((IGNORE[0], content, IGNORE[1], '')).encode('utf-8')
    return old + (b'' if old.endswith(b'\n') else b'\n') + block if old else block


def untracked_private(home):
    paths = (home.manifest['workspace_dir'], OVERRIDES, HANDOFFS, LOCK)
    result = git(home.root, 'ls-files', '-z', '--', *paths)
    require(result.returncode == 0 and not result.stdout,
            'Private Home paths or workspace entries are tracked; preserve originals and untrack separately.')


def verify_ignored(home, *, handoff=False, members=False):
    text = file_bytes(home.root / '.gitignore') or b''
    lines = text.decode('utf-8').splitlines()
    is_git = same_git_home(home)
    wanted = (f'/{HANDOFFS}/', f'/{LOCK}') if handoff else ignore_rules(home)
    for rule in wanted:
        require(rule in lines and (is_git or not any(
            line.startswith('!') for line in lines[lines.index(rule) + 1:]
        )), 'Required .gitignore protection is missing or overridden; use status --doctor.')
    if not is_git:
        return ['Home is not a Git repository; .gitignore protection was checked statically.']
    untracked_private(home)
    workspace = home.manifest['workspace_dir']
    probes = (f'{HANDOFFS}/home-probe.md', LOCK) if handoff else (
        f'{workspace}/home-probe', OVERRIDES, f'{HANDOFFS}/home-probe.md', LOCK,
        f'{META}/.private-probe',
    )
    if members:
        # A later exception can expose a member without affecting the workspace probe.
        probes += tuple(
            f'{workspace}/{row["directory"]}/' if row['mode'] == 'nested' else f'{workspace}/{row["alias"]}'
            for row in home.manifest['repos'] if row['mode'] != 'pointer-only'
        )
    paths = [path.encode('utf-8') for path in probes]
    result = git(home.root, 'check-ignore', '--no-index', '-z', '--stdin',
                 input_bytes=b'\0'.join(paths) + b'\0')
    require(result.returncode in (0, 1), 'Cannot verify Git ignore protection; use status --doctor.')
    ignored = set(result.stdout.split(b'\0'))
    for path, encoded in zip(probes, paths):
        require(encoded in ignored, f'Git does not ignore {path}; use status --doctor.')
    return []


def same_git_home(home):
    top = git_root(home.root)
    return top is not None and same(top, home.root)


def prove_ignored_file(home, path, *, directory=False):
    if same_git_home(home):
        relative = path.relative_to(home.root).as_posix() + ('/' if directory else '')
        result = git(home.root, 'check-ignore', '--quiet', '--', relative)
        require(result.returncode == 0, f'Private path is not ignored by Git: {relative}.')
    else:
        verify_ignored(home, handoff=path.parent == home.root / HANDOFFS)


def private_overrides_usable(home):
    try:
        verify_ignored(home)
    except HomeError:
        return False
    top = git_root(home.root)
    return top is None or same(top, home.root)


def verified_member_path(home, row, local_ok):
    path = home.path(row)
    if path is None:
        return None
    if row['mode'] == 'nested':
        if reparse(entry(home.workspace)) or reparse(entry(path)):
            return None
        target = physical(path)
        return target if same(target.parent, home.workspace) else None
    if not local_ok:
        return None
    target = physical(path)
    return target if not inside(home.root, target) and not inside(target, home.root) else None


@dataclass(frozen=True)
class FileChange:
    path: Path
    before: bytes | None
    after: bytes | None
    private: bool = False

    def action(self):
        return {'operation': 'remove-view' if self.after is None else 'write', 'path': str(self.path),
                'before': digest(self.before), 'after': digest(self.after)}

    def apply(self, check=None):
        replace_file(self.path, self.before, self.after, private=self.private, check=check)


def view_changes(home):
    index, groups = rendering(home)
    path = home.root / 'AGENTS.md'
    old = file_bytes(path)
    text = Template(templates('AGENTS.home.md.template')).substitute(index=index)
    content = anchor_replace(old, ANCHOR, index, label='AGENTS.md')
    if content is None:
        content = (old + b'\n\n' + text.split('\n\n', 1)[1].encode('utf-8')) if old else text.encode('utf-8')
    changes = [FileChange(path, old, content)]
    path = home.root / 'CLAUDE.md'
    old = file_bytes(path)
    content = templates('CLAUDE.home.md.template').encode('utf-8')
    require(old in (None, content), 'Unowned CLAUDE.md; preserve it and resolve the conflict manually.')
    changes.append(FileChange(path, old, content))
    directory = home.root / GROUPS
    directories(directory)
    for name, content in groups.items():
        path = directory / name
        old = file_bytes(path)
        if old is not None:
            markers = group_markers(path.stem)
            body = '\n'.join(content.decode('utf-8').splitlines()[1:-1])
            content = anchor_replace(old, markers, body, label=name)
            require(content is not None, f'Unowned group view: {name}; preserve it and resolve the conflict manually.')
        changes.append(FileChange(path, old, content))
    if directory.is_dir():
        for path in sorted(directory.glob('*.md')):
            if path.name not in groups and not reparse(entry(path)) and path.is_file():
                old = file_bytes(path)
                if old:
                    markers = group_markers(path.stem)
                    placeholder = anchor_replace(old, markers, '- No current members.', label=path.name)
                    if placeholder is not None:
                        baseline = anchor_replace(old, markers, '', label=path.name)
                        empty = '\n\n'.join(markers).encode('utf-8')
                        managed_only = baseline.replace(b'\r\n', b'\n').strip() == empty
                        changes.append(FileChange(path, old, None if managed_only else placeholder))
    if home.manifest['scope'] == 'team':
        for change in changes:
            require(change.after is None or not LOCAL_MARKDOWN_PATH.search(change.after.decode('utf-8')),
                    f'Team view contains local path syntax; preserve original and remove it manually: {change.path.name}')
    return changes


def repo_summary(home, row, local_ok=True):
    path = home.path(row) if local_ok or row['mode'] == 'nested' else None
    return {'alias': row['alias'], 'group': row['group'], 'mode': row['mode'], 'hint': row['hint'],
            'path': str(path) if path is not None else None}


def context_result(home, row, main, current, result, args):
    if (args.context or args.peer) and main is None:
        return {'status': 'unproven-member', 'home': str(home.root),
                'next': 'Register the verified main checkout with add before requesting context or peer.'}, 1
    if main is not None:
        result.update(member=row['alias'], registered_main_path=str(main),
                      active_checkout={'path': str(current.path), 'branch': branch_name(current.path)})
    local_ok = home.local_raw is None or private_overrides_usable(home)
    if args.context:
        groups = grouped(home)
        result['context'] = {'rules': 'Explicitly read the member repository AGENTS.md before entering or editing.',
                             'index': 'AGENTS.md', 'groups': list(groups)[:10],
                             'repos': [] if groups else [repo_summary(home, item, local_ok) for item in home.manifest['repos']]}
    if args.peer:
        peer = next((item for item in home.manifest['repos'] if item['alias'] == args.peer), None)
        require(peer, 'Unknown peer alias.')
        result['peer'] = repo_summary(home, peer, local_ok)
    return result, 0


def external_git_warning(home, current):
    if current and not inside(current.common, home.root):
        return f'Git common-dir is outside Home ({current.common}); sandbox metadata writes may be blocked.'
    return None


def doctor(home):
    warnings = []
    if entry(home.root / 'GEMINI.md') is not None:
        warnings.append('GEMINI.md may duplicate or shadow Home rules; it was not changed.')
    try:
        warnings.extend(verify_ignored(home, members=True))
    except HomeError as exc:
        warnings.append(str(exc))
    try:
        warnings.extend(f'Derived view needs repair: {change.path.relative_to(home.root)}'
                        for change in view_changes(home) if change.before != change.after)
    except HomeError as exc:
        warnings.append(str(exc))
    local_ok = home.local_raw is None or private_overrides_usable(home)
    for row in home.manifest['repos']:
        path = home.path(row)
        if path is None:
            warnings.append(f'Missing local override for {row["alias"]}.')
            continue
        try:
            safe_path = verified_member_path(home, row, local_ok)
            member = exact_checkout(safe_path) if safe_path is not None else None
            if member is None:
                warnings.append(f'Missing or unverified checkout: {row["alias"]}.')
            warning = external_git_warning(home, member)
            if warning:
                warnings.append(warning)
            if row['mode'] == 'symlink':
                link = home.workspace / row['alias']
                if not reparse(entry(link)) or not same(physical(link), physical(path)):
                    warnings.append(f'Missing or conflicting symlink: {row["alias"]}.')
        except (HomeError, OSError) as exc:
            warnings.append(str(exc))
    try:
        homes, issues = registered_homes()
        warnings.extend(issues)
        if not any(same(item.root, home.root) for item in homes):
            warnings.append('Home is not in the registry; rerun setup to repair it.')
    except HomeError as exc:
        warnings.append(str(exc))
    return warnings


def status(home, args):
    repos = []
    local_ok = not args.git or home.local_raw is None or private_overrides_usable(home)
    for row in home.manifest['repos']:
        output = repo_summary(home, row, local_ok)
        path = home.path(row)
        output['present'] = path is not None and path.is_dir()
        if args.git:
            output.update(branch=None, git_status=None)
            try:
                safe_path = verified_member_path(home, row, local_ok)
                member = exact_checkout(safe_path) if safe_path is not None else None
                if member is None:
                    raise HomeError('Git status unavailable: the member checkout is missing or unverified.')
                output['branch'] = branch_name(member.path)
                output['git_status'] = read_status(member.path)
            except (HomeError, OSError, UnicodeError) as exc:
                output['git_warning'] = str(exc)
        repos.append(output)
    return {'status': 'ok', 'home': str(home.root), 'name': home.manifest['name'], 'scope': home.manifest['scope'],
            'repos': repos, 'warnings': doctor(home) if args.doctor else []}


def launch(home, host, current):
    paths, warnings = [], ['Orca managed sessions: prefer nested mode or an Orca folder workspace.']
    if host == 'agy':
        warnings.append('Antigravity App can select a multi-folder Project.')
    if current and current.linked and match(home, current, None)[1] is not None:
        if warning := external_git_warning(home, current):
            warnings.append(warning)
        if not inside(current.path, home.root):
            paths.append(current.path)
    local_ok = home.local_raw is None or private_overrides_usable(home)
    for row in home.manifest['repos']:
        path = verified_member_path(home, row, local_ok)
        member = exact_checkout(path) if path is not None else None
        if member is None:
            continue
        if row['mode'] != 'nested' and not inside(path, home.root) and not any(same(path, p) for p in paths):
            paths.append(path)
        if (warning := external_git_warning(home, member)) and warning not in warnings:
            warnings.append(warning)
    argv = [host]
    if host in ('codex', 'kimi'):
        argv.extend(('-C' if host == 'codex' else '--work-dir', str(home.root)))
    for path in paths:
        argv.extend(('--add-dir', str(path)))
    def shell_arg(value):
        return "'" + value.replace("'", "''") + "'" if os.name == 'nt' else shlex.quote(value)
    command = ('& ' if os.name == 'nt' else '') + ' '.join(map(shell_arg, argv))
    return {'status': 'ok', 'cwd': str(home.root), 'argv': argv, 'command': command, 'warnings': warnings,
            'interactive': ['/add-dir ' + shell_arg(str(p)) for p in paths] if host in ('agy', 'claude') else []}


def target_safe(path, home_root):
    directories(path)
    # A pending publication may already own the checkout at path, never its parent.
    parent = existing_parent(path.parent)
    worktree = git_root(parent)
    require(worktree is None or same(worktree, home_root), 'New checkout target is inside another Git repository.')
    if worktree is None:
        require(git(parent, 'rev-parse', '--absolute-git-dir').returncode != 0,
                'New checkout target is inside Git metadata.')
    return entry(path)


def checkout_target(home, path):
    target = physical(path)
    require(not inside(home.root, target) and not inside(target, home.root / META),
            'A member cannot be Home itself, an ancestor, or Home metadata.')
    require(not any(PRIVATE_STAGE.fullmatch(part.name) for part in (target, *target.parents)),
            f'Cannot enroll private checkout staging; preserve {target}.')
    require(entry(target / MANIFEST) is None, 'A Home root cannot be enrolled as a child.')
    return target


@contextmanager
def checkout_directory(path):
    with pinned_directory(path, create=False) as (fd, original):
        if os.name != 'nt':
            yield fd, original
            return
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        open_directory = kernel.CreateFileW
        open_directory.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        open_directory.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        # Share reads and writes but deny rename/delete while the directory is pinned.
        handle = open_directory(str(path), 1, 3, None, 3, 0x02200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            verify_directory(path, original)
            yield None, original
        finally:
            kernel.CloseHandle(handle)


def rename_exclusive(source, target, source_fd, target_fd):
    if os.name == 'nt':
        os.rename(source, target)  # Windows rename refuses an existing entry.
        return
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin' and hasattr(libc, 'renameatx_np'):
        rename, exclusive = libc.renameatx_np, 0x4  # RENAME_EXCL
    elif sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        rename, exclusive = libc.renameat2, 1  # RENAME_NOREPLACE
    else:
        raise HomeError('Exclusive publication is unavailable on this platform.')
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    if rename(source_fd, os.fsencode(source.name), target_fd, os.fsencode(target.name), exclusive):
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise HomeError(f'Target appeared during publication: {target}')
        raise OSError(code, os.strerror(code), str(target))


def unlink_readonly(path):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    set_info = kernel.SetFileInformationByHandle
    set_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    set_info.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    # DELETE, OPEN_EXISTING, OPEN_REPARSE_POINT: delete this entry, never chmod its referent.
    handle = open_file(str(path), 0x10000, 7, None, 3, 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # FileDispositionInfoEx: DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE.
        flags = wintypes.DWORD(0x13)
        if not set_info(handle, 21, ctypes.byref(flags), ctypes.sizeof(flags)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def discard_checkout_stage(stage, original):
    verify_directory(stage, original)

    def onexc(function, filename, exc):
        if (function is not os.unlink or not isinstance(exc, PermissionError)
                or getattr(exc, 'winerror', None) != 5):
            raise exc
        path = Path(filename)
        require(stage in path.parents, f'Cannot clean outside private checkout staging: {path}')
        with ExitStack() as pins:
            for directory in reversed(path.parents[:len(path.relative_to(stage).parts)]):
                pins.enter_context(checkout_directory(directory))
            verify_directory(stage, original)
            info = regular(path)
            if info is None or info.st_mode & stat.S_IWRITE:
                raise exc
            unlink_readonly(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(stage, onexc=onexc)
    else:
        shutil.rmtree(stage, onerror=lambda function, path, error: onexc(function, path, error[1]))


def checkout_entry_digest(path):
    # A move preserves identity and mtime, but can change ctime on the moved entry.
    def visit(item, *, moved=False):
        info = item.lstat()
        key = (item.name, info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns, info.st_size,
               None if moved else info.st_ctime_ns)
        fingerprint.update(json.dumps(key, ensure_ascii=True, separators=(',', ':')).encode('ascii') + b'\0')
        if not reparse(info) and stat.S_ISDIR(info.st_mode):
            for child in sorted(item.iterdir()):
                visit(child)
        elif stat.S_ISLNK(info.st_mode):
            fingerprint.update(os.fsencode(os.readlink(item)) + b'\0')
        else:
            require(stat.S_ISREG(info.st_mode) and not reparse(info), 'Unexpected type in staged checkout.')

    fingerprint = hashlib.sha256()
    visit(path, moved=True)
    return fingerprint.hexdigest()


def checkout_layout(staged, target, entries):
    source = {item.name: item for item in staged.iterdir()} if staged is not None else {}
    published = {item.name: item for item in target.iterdir()}
    require(not (source.keys() & published.keys()) and (source.keys() | published.keys()) == entries.keys(),
            f'Checkout entries changed; preserve the target and private staging: {target}')
    for name, path in (source | published).items():
        require(checkout_entry_digest(path) == entries[name], f'Checkout entry changed: {path}')
    return tuple(sorted(published))


@dataclass(frozen=True)
class PendingCheckout:
    stage: Path
    receipt: str
    entries: dict
    published: tuple[str, ...]
    has_staged: bool = True
    cleanup: Path | None = None
    stage_present: bool = True


def legacy_staging_prefix(home, target):
    return '.private-checkout-' + digest(json_bytes([str(home.root), str(target)]))[:24] + '-'


def staging_prefix(target, siblings):
    # Key the adjacent staging by the target's actual directory entry, not by its Home.
    name = target.name
    if target.is_dir() and not any(path.name == name for path in siblings):
        for path in siblings:
            info = entry(path)
            if info and stat.S_ISDIR(info.st_mode) and not reparse(info) and same(path, target):
                name = path.name
                break
    return '.private-checkout-for-' + digest(os.fsencode(name))[:24] + '-'


def verify_checkout_staging(home, stage, *, directory=True):
    if inside(stage, home.root):
        # Git cannot re-include a child of an excluded directory.
        prove_ignored_file(home, stage, directory=directory)
    else:
        home_location(stage, directory=directory)


def checkout_receipts(home, target):
    try:
        siblings = list(target.parent.iterdir())
    except FileNotFoundError:
        return
    prefix = staging_prefix(target, siblings)
    legacy = legacy_staging_prefix(home, target)
    final_receipts = {path: match for path in siblings if (match := CLEANUP_RECEIPT.fullmatch(path.name))}
    final_stages = {match[1] for match in final_receipts.values()}
    for path in siblings:
        cleanup = final_receipts.get(path)
        if cleanup:
            stage, journal = path.with_name(cleanup[1]), path
        else:
            stage, journal = path, path / 'publication.json'
        known = stage.name.startswith((prefix, legacy))
        if not known and not LEGACY_STAGE.fullmatch(stage.name):
            continue
        try:
            raw = file_bytes(journal)
            if raw is None:
                if not cleanup and stage.name in final_stages:
                    continue  # The receipt was moved out before removing the empty directory.
                require(not known or (not cleanup and (not target.is_dir() or not any(target.iterdir()))),
                        'Checkout staging has no publication receipt.')
                continue
            if not known:
                # Older names are opaque across Homes. Inspect only adjacent legacy journals.
                value = json.loads(raw)
                job = value.get('job') if isinstance(value, dict) else None
                if not (isinstance(job, list) and len(job) == 5 and absolute(job[1])
                        and same(Path(job[1]).parent, target.parent) and same(Path(job[1]), target)):
                    continue
                known = True
            record = json_object(raw, 'checkout publication')
        except (HomeError, OSError, ValueError, RecursionError) as exc:
            if known:
                raise HomeError(f'{exc} Inspect and preserve the checkout and staging: {stage}.') from exc
            continue
        yield journal, raw, record


def refuse_pending_claim(home, target):
    receipt = next(checkout_receipts(home, target), None)
    if receipt is not None:
        raise HomeError(f'Pending checkout; preserve {receipt[0]}. Retry the original clone, '
                        'init, or sync --clone-missing operation with a fresh approved plan.')


def cleanup_stage_identity(info):
    return f'{info.st_dev:x}-{info.st_ino:x}'


def check_cleanup_stage(stage, binding):
    directories(stage)
    info = entry(stage)
    require(info is None or (cleanup_stage_identity(info) == binding and not any(stage.iterdir())),
            f'Checkout staging changed before cleanup; preserve {stage}.')
    return info


def verify_private_staging(path, info):
    require(os.name == 'nt' or (info.st_uid == os.geteuid() and not info.st_mode & 0o077),
            f'Checkout staging is not private: {path}')


def pending_checkout(home, target, identity, operation, source):
    pending = None
    for journal, raw, record in checkout_receipts(home, target):
        cleanup = CLEANUP_RECEIPT.fullmatch(journal.name)
        if cleanup:
            stage = journal.with_name(cleanup[1])
            info = check_cleanup_stage(stage, cleanup[2])
            verify_private_staging(journal, journal.lstat())
            verify_checkout_staging(home, journal, directory=False)
        else:
            stage, info = journal.parent, journal.parent.stat()
        if info is not None:
            verify_private_staging(stage, info)
            verify_checkout_staging(home, stage)
        require(pending is None and identity is not None and record.keys() == {'schema_version', 'job', 'entries'}
                and record['job'] == [str(home.root), str(target), list(identity), operation, source]
                and stage.name.startswith(('.private-checkout-for-', legacy_staging_prefix(home, target)))
                and isinstance(record['entries'], dict) and '.git' in record['entries'],
                f'Pending checkout no longer matches this target or operation; preserve {stage}.')
        staged = stage / 'checkout'
        has_staged = False
        if not cleanup:
            directories(staged)
            has_staged = entry(staged) is not None
            require({item.name for item in stage.iterdir()} == ({'publication.json', 'checkout'} if has_staged
                                                               else {'publication.json'}),
                    f'Unknown entries in checkout staging; preserve {stage}.')
        published = checkout_layout(staged if has_staged else None, target, record['entries'])
        if cleanup or '.git' in published:
            require(len(published) == len(record['entries']) and exact_checkout(target) is not None,
                    f'Incomplete or unverified published checkout; preserve {stage}.')
        pending = PendingCheckout(stage, digest(raw), record['entries'], published, has_staged,
                                  journal if cleanup else None, info is not None)
    return pending


def remove_checkout_receipt(home, pending):
    stage, final = pending.stage, pending.cleanup
    with pinned_directory(stage.parent, create=False) as (parent_fd, parent_info):
        if final is None:
            staged, journal = stage / 'checkout', stage / 'publication.json'
            with checkout_directory(stage) as (stage_fd, info):
                expected = {'publication.json', 'checkout'} if pending.has_staged else {'publication.json'}
                require({item.name for item in stage.iterdir()} == expected
                        and digest(file_bytes(journal)) == pending.receipt,
                        f'Checkout staging changed before cleanup; preserve {stage}.')
                if pending.has_staged:
                    staged.rmdir()
                require({item.name for item in stage.iterdir()} == {'publication.json'},
                        f'Checkout staging changed before cleanup; preserve {stage}.')
                binding = cleanup_stage_identity(info)
                final = stage.with_name(f'{stage.name}.{binding}.receipt')
                verify_checkout_staging(home, final, directory=False)
                verify_directory(stage.parent, parent_info)
                verify_directory(stage, info)
                # Keep proof of publication through rmdir, including if rmdir already succeeded.
                rename_exclusive(journal, final, stage_fd, parent_fd)
        else:
            binding = CLEANUP_RECEIPT.fullmatch(final.name)[2]
        verify_directory(stage.parent, parent_info)
        require(digest(file_bytes(final)) == pending.receipt,
                f'Checkout receipt changed before cleanup; preserve {final}.')
        info = check_cleanup_stage(stage, binding)
        require((info is not None) == pending.stage_present,
                f'Checkout staging changed before cleanup; preserve {final}.')
        if info is not None:
            stage.rmdir()
        verify_directory(stage.parent, parent_info)
        require(entry(stage) is None and digest(file_bytes(final)) == pending.receipt,
                f'Checkout staging changed during cleanup; preserve {final}.')
        final.unlink()


def finish_empty_checkout(staged, target, identity, stamp, pending):
    with checkout_directory(target) as (fd, original):
        require((original.st_dev, original.st_ino) == identity and original.st_ctime_ns == stamp,
                'Checkout target changed during publication.')
        layout = staged if pending.has_staged else None
        require(checkout_layout(layout, target, pending.entries) == pending.published,
                'Checkout progress changed after preview; preview again.')
        if '.git' not in pending.published:
            with checkout_directory(staged) as (source_fd, source_dir):
                for item in sorted(staged.iterdir(), key=lambda path: (path.name == '.git', path.name)):
                    verify_directory(staged, source_dir)
                    verify_directory(target, original)
                    if item.name == '.git':
                        require('.git' not in checkout_layout(staged, target, pending.entries),
                                'Unexpected Git metadata at checkout target.')
                    rename_exclusive(item, target / item.name, source_fd, fd)
        verify_directory(target, original)
        require(len(checkout_layout(layout, target, pending.entries)) == len(pending.entries)
                and exact_checkout(target) is not None, 'Checkout publication is incomplete or unverified.')


@dataclass(frozen=True)
class Job:
    operation: str
    path: Path
    source: str | None = None
    empty_identity: tuple[int, int] | None = None
    empty_stamp: int | None = None
    pending: PendingCheckout | None = None

    def action(self):
        return {'operation': self.operation, 'path': str(self.path), 'source': self.source,
                'empty_identity': self.empty_identity, 'empty_stamp': self.empty_stamp,
                'resume': (str(self.pending.stage), self.pending.receipt, self.pending.published,
                           self.pending.has_staged, str(self.pending.cleanup) if self.pending.cleanup else None,
                           self.pending.stage_present) if self.pending else None}

    def check_link_receipts(self, home):
        refuse_pending_claim(home, Path(self.source))
        refuse_pending_claim(home, self.path)

    def apply(self, plan):
        home = plan.home
        if self.operation == 'symlink':
            if self.source is None or not exact_checkout(Path(self.source)):
                raise HomeError('Symlink target no longer proves Git ownership.')
            self.check_link_receipts(home)
            with pinned_directory(self.path.parent) as (parent, original):
                verify_directory(self.path.parent, original)
                endpoint = self.path.name if parent is not None else self.path
                os.symlink(self.source, endpoint, target_is_directory=True, dir_fd=parent)
            return
        require(checkout_job(home, self.operation, self.path, self.source) == self,
                'Checkout target changed after preview.')
        if self.pending:
            stage = self.pending.stage
            info = stage.stat() if self.pending.stage_present else None
            finish_empty_checkout(stage / 'checkout', self.path, self.empty_identity, self.empty_stamp, self.pending)
            if info is not None:
                verify_directory(stage, info)
            remove_checkout_receipt(home, self.pending)
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with checkout_directory(self.path.parent) as (fd, original):
            # A missing target is published in one rename and never needs a journal.
            prefix = (staging_prefix(self.path, list(self.path.parent.iterdir()))
                      if self.empty_identity is not None else '.private-checkout-fresh-')
            name = prefix + os.urandom(12).hex()
            stage = self.path.parent / name
            os.mkdir(name if fd is not None else stage, 0o700, dir_fd=fd)
            info = os.stat(name if fd is not None else stage, dir_fd=fd, follow_symlinks=False)
            staged = stage / 'checkout'
            keep_stage = False
            try:
                verify_directory(self.path.parent, original)
                verify_directory(stage, info)
                verify_checkout_staging(home, stage)
                if self.operation == 'init':
                    result = git(stage, 'init', '--quiet', '--template=', '--', str(staged))
                else:
                    assert self.source is not None
                    result = git(stage, 'clone', '--quiet', '--no-local', '--template=', '--',
                                 self.source, str(staged), timeout=120)
                require(result.returncode == 0,
                        f'Git {self.operation} failed; inspect the source and retry with a fresh plan.')
                plan.check_checkout_prestate()
                require(checkout_job(home, self.operation, self.path, self.source) == self,
                        'Checkout target changed during Git operation.')
                verify_directory(self.path.parent, original)
                verify_directory(stage, info)
                verify_checkout_staging(home, stage)
                directories(staged / '.git')
                require((staged / '.git').is_dir(), 'Missing staged Git directory.')
                if self.empty_identity is None:
                    with checkout_directory(stage) as (stage_fd, stage_info):
                        require(os.path.samestat(stage_info, info), 'Checkout staging changed.')
                        staged_info = staged.stat()
                        rename_exclusive(staged, self.path, stage_fd, fd)
                        verify_directory(self.path, staged_info)
                else:
                    entries = {item.name: checkout_entry_digest(item) for item in staged.iterdir()}
                    raw = json_bytes({'schema_version': 1, 'job': [str(home.root), str(self.path),
                                     self.empty_identity, self.operation, self.source], 'entries': entries})
                    replace_file(stage / 'publication.json', None, raw, private=True)
                    keep_stage = True
                    pending = PendingCheckout(stage, digest(raw), entries, ())
                    finish_empty_checkout(staged, self.path, self.empty_identity, self.empty_stamp, pending)
                    verify_directory(stage, info)
                    remove_checkout_receipt(home, pending)
            finally:
                if not keep_stage:
                    discard_checkout_stage(stage, info)


def checkout_job(home, operation, path, source):
    info = target_safe(path, home.root)
    identity = (info.st_dev, info.st_ino) if info is not None else None
    pending = pending_checkout(home, path, identity, operation, source)
    if info is None:
        return Job(operation, path, source)
    require(pending is not None or next(path.iterdir(), None) is None, f'Checkout target must be empty: {path}')
    return Job(operation, path, source, identity, info.st_ctime_ns, pending)


def clone_source(value, base, *, explicit, resuming=False):
    if network_remote(value):
        return value
    if explicit or value.startswith('file://'):
        key = remote_key(value, base)
        if key and key[0] == 'local' and (resuming or key[1].is_dir()):
            return str(key[1])
    raise HomeError('Expected a network Git locator, a file:// Git source, or an existing checkout.')


def link_job(home, row, path, *, planned_checkout=False):
    if row['mode'] != 'symlink' or path is None:
        return None
    directories(home.workspace)
    link = home.workspace / row['alias']
    target = checkout_target(home, path)
    require(not inside(target, home.workspace) and not inside(link, target),
            'A symlink member must point outside the Home workspace without a cycle.')
    info = entry(link)
    if info is not None:
        require(reparse(info) and same(physical(link), target), f'Unowned or conflicting symlink: {link}')
        return None
    refuse_pending_claim(home, link)
    if not planned_checkout:
        refuse_pending_claim(home, target)
    if planned_checkout or exact_checkout(target):
        return Job('symlink', link, str(target))
    return None


def add_member(home, args, cwd):
    mode = args.mode or home.manifest['default_mode']
    supplied = None if args.init or '://' in args.target or SCP.fullmatch(args.target) else path_from(cwd / args.target)
    present = supplied is not None and entry(supplied) is not None
    existing = None
    if present:
        target = physical(supplied)
        refuse_pending_claim(home, target)
        existing = exact_checkout(target)
        require(existing and not existing.linked, 'Register a proven main checkout, not bare Git metadata or a linked worktree.')
    if args.init:
        token(args.target, 'new repository name')
    locator = None if args.init or existing else clone_source(args.target, cwd, explicit=False)
    if locator and home.manifest['scope'] == 'team':
        require(network_remote(locator), 'team origin must be a portable network Git locator; local paths are refused.')
    default_name = (existing.path.name if existing else
                    args.target if args.init else args.target.rstrip('/').rsplit('/', 1)[-1].rsplit(':', 1)[-1].removesuffix('.git'))
    alias = token(args.alias or default_name, 'alias')
    group = token(args.group, 'group')
    hint = shared_text(args.hint, 'hint', 160, empty=True)
    if existing:
        require(args.destination is None, '--destination is only for a new external checkout.')
        path = checkout_target(home, existing.path)
        remote = git_origin(path)
        require(remote is None or valid_origin(remote), 'Invalid origin.')
        if remote and home.manifest['scope'] == 'personal' and not network_remote(remote):
            key = remote_key(remote, path)
            if key and key[0] == 'local':
                remote = str(key[1])
    elif mode == 'nested':
        require(args.destination is None, 'A nested target belongs under the Home workspace.')
        path, remote = home.workspace / alias, locator
    else:
        require(args.destination, 'Choose an explicit empty --destination for a new external checkout.')
        path, remote = path_from(args.destination), locator
        require(not inside(physical(path), home.root), 'An external checkout destination must be outside Home.')
    if existing is None:
        directories(path)
    path = checkout_target(home, path)
    row = {'alias': alias, 'group': group, 'mode': mode, 'remote': remote, 'hint': hint}
    if mode == 'nested':
        directories(home.workspace)
        require(same(path.parent, home.workspace), 'A nested member must be an immediate child of the workspace directory.')
        row['directory'] = directory_name(path.name)
    else:
        require(not inside(path, home.root), 'An external member must be outside Home.')
        if home.manifest['scope'] == 'personal':
            row['local_path'] = str(path)
    prior = next((item for item in home.manifest['repos'] if item['alias'].lower() == alias.lower()), None)
    for item in home.manifest['repos']:
        previous = home.path(item)
        if previous is not None and (same(path, physical(previous)) or inside(path, physical(previous))
                                     or inside(physical(previous), path)):
            require(item is prior and item == row, 'The checkout is already registered or overlaps another member.')
    if prior is not None:
        require(prior == row and home.path(prior) is not None and same(path, home.path(prior)),
                'Alias already assigned to a different member.')
    else:
        home.manifest['repos'].append(row)
    if mode != 'nested' and home.manifest['scope'] == 'team':
        require(alias not in home.paths or same(Path(home.paths[alias]), path), 'Existing override belongs to another path.')
        home.paths[alias] = str(path)
    jobs = [] if existing else [checkout_job(home, 'init' if args.init else 'clone', path, locator)]
    if link := link_job(home, row, path, planned_checkout=bool(jobs)):
        jobs.append(link)
    info = path.stat() if existing else None
    witness = (str(path), info.st_dev, info.st_ino, str(existing.common)) if existing and info else None
    return jobs, witness


def sync_jobs(home, clone_missing):
    jobs = []
    for row in home.manifest['repos']:
        path = home.path(row)
        if path is not None:
            target = checkout_target(home, path)
            require(row['mode'] == 'nested' or not inside(target, home.root),
                    'An external member cannot be materialized inside Home.')
            if row['mode'] == 'nested':
                directories(path)
            clone = False
            if clone_missing:
                remote = row['remote']
                receipt = next(checkout_receipts(home, target), None)
                if receipt is not None:
                    require(remote is not None, f'Pending checkout has no registered origin; preserve {receipt[0]}.')
                clone = remote is not None and (receipt is not None or exact_checkout(target) is None)
                if clone:
                    directories(path)
                    source = clone_source(remote, home.root, explicit=True, resuming=receipt is not None)
                    jobs.append(checkout_job(home, 'clone', target, source))
            if link := link_job(home, row, path, planned_checkout=clone):
                jobs.append(link)
    return jobs


@dataclass
class Plan:
    home: Home
    command: str
    ignore: FileChange
    override: FileChange | None
    manifest: FileChange
    views: list[FileChange]
    jobs: list[Job]
    registry: FileChange | None
    witness: tuple | None

    def preview(self, initial_ignore=None):
        ordered = [initial_ignore or self.ignore, *(job for job in self.jobs if job.operation != 'symlink'),
                   self.override, self.manifest, *self.views,
                   *(job for job in self.jobs if job.operation == 'symlink'), self.registry]
        targets = [item.action() for item in ordered if item is not None]
        body = {'command': self.command, 'home': str(self.home.root), 'targets': targets, 'witness': self.witness}
        encoded = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        return {'status': 'preview', 'command': self.command, 'home': str(self.home.root),
                'plan_id': digest(encoded), 'actions': [item.action() for item in ordered
                    if item is not None and (isinstance(item, Job) or item.before != item.after)],
                'scope': self.home.manifest['scope'], 'default_mode': self.home.manifest['default_mode'],
                'member': str(self.witness[0]) if self.witness else None,
                'next': 'Apply only after user approval: repeat with --confirm-plan <plan_id>.'}

    def check_checkout_prestate(self):
        verify_ignored(self.home, members=True)
        # Ignore was already applied; no manifest, override, or view has been written yet.
        require(file_bytes(self.ignore.path) == self.ignore.after,
                '.gitignore changed during Git operation.')
        for change in (self.manifest, self.override, *self.views):
            if change is not None:
                require(file_bytes(change.path) == change.before,
                        f'File changed during Git operation: {change.path}')

    def apply(self):
        self.ignore.apply()
        verify_ignored(self.home, members=True)
        for job in self.jobs:
            if job.operation != 'symlink':
                job.apply(self)
        if self.witness:
            refuse_pending_claim(self.home, Path(self.witness[0]))
        for job in self.jobs:
            if job.operation == 'symlink':
                job.check_link_receipts(self.home)
        if self.override:
            self.override.apply(lambda path: prove_ignored_file(self.home, path))
        self.manifest.apply()
        for view in self.views:
            view.apply()
        for job in self.jobs:
            if job.operation == 'symlink':
                job.apply(self)
        if self.registry:
            try:
                self.registry.apply()
            except (OSError, HomeError) as exc:
                raise ApplyError(f'Home committed but registry update deferred: {exc}. {REGISTRY_HELP} Preview setup again.') from exc


def registration(home):
    path = registry_path()
    require(not path.name.lower().endswith('.lock'), 'Registry file names ending in .lock are reserved.')
    try:
        directories(path.parent)
        require(not inside(physical(path), home.root) and not inside(home.root, physical(path)),
                'Home and the registry must not overlap.')
        require(not any(entry(parent / MANIFEST) is not None for parent in path.parents),
                'Registry must be outside other Home roots.')
        parent = existing_parent(path.parent)
        require(git_root(parent) is None and git(parent, 'rev-parse', '--absolute-git-dir').returncode != 0,
                'Registry must be outside any Git checkout or metadata.')
        raw, rows = load_registry(path)
        rows = [row for row in rows if not same(physical(Path(row['path'])), home.root)]
        rows.append({'name': home.manifest['name'], 'path': str(home.root)})
        rows.sort(key=lambda row: (row['name'], row['path']))
        return FileChange(path, raw, json_bytes({'schema_version': 1, 'homes': rows}), private=True)
    except PermissionError as exc:
        raise HomeError(f'Registry access denied. {REGISTRY_HELP}') from exc


def create_plan(args, root, cwd):
    home_location(root)
    home = load_home(root)
    if args.action == 'setup':
        if home is None:
            manifest = {'schema_version': 1, 'name': root.name, 'scope': args.scope or 'personal',
                        'default_mode': args.mode or 'nested', 'workspace_dir': 'repos',
                        'progressive_disclosure_threshold': 10, 'repos': []}
            home = Home(root, None, validate_manifest(manifest))
        require(args.scope in (None, home.manifest['scope']) and args.mode in (None, home.manifest['default_mode']),
                'Setup does not change the scope or default mode of an existing Home.')
    require(home, 'No Home at this path; run setup first.')
    if root.is_dir() and same_git_home(home):
        untracked_private(home)
    jobs, witness = [], None
    if args.action == 'add':
        jobs, witness = add_member(home, args, cwd)
    elif args.action in ('sync', 'status'):
        jobs = sync_jobs(home, args.action == 'sync' and args.clone_missing)
    validate_manifest(home.manifest)
    ignore = file_bytes(root / '.gitignore')
    override = None
    if home.manifest['scope'] == 'team':
        content = json_bytes({'schema_version': 1, 'paths': home.paths}) if home.paths or home.local_raw else None
        override = FileChange(root / OVERRIDES, home.local_raw, content, private=True)
    return Plan(home, 'doctor --fix' if args.action == 'status' else args.action,
                FileChange(root / '.gitignore', ignore, ignore_bytes(home, ignore)), override,
                FileChange(root / MANIFEST, home.raw, json_bytes(home.manifest)), view_changes(home), jobs,
                registration(home) if args.action == 'setup' else None, witness)


def protect_before_home_lock(plan):
    change = plan.ignore
    if entry(plan.home.root / LOCK) is not None or not plan.home.root.is_dir() or not same_git_home(plan.home):
        return None
    try:
        if change.before is None:
            # An absent .gitignore is not approval to replace a newly created file.
            with staged_file(change.path, change.after, 0o644) as (temp, fd, original):
                verify_directory(change.path.parent, original)
                rename_exclusive(temp, change.path, fd, fd)
        else:
            change.apply()
        verify_ignored(plan.home)
    except (OSError, HomeError) as exc:
        raise ApplyError(f'{exc} Check .gitignore and preview again before creating the Home lock.') from exc
    return change


def mutate(args, cwd):
    if args.action == 'setup':
        require(not args.home or not args.path, 'Choose either setup --path or --home.')
        raw_root = path_from(args.path or args.home or cwd)
        directories(raw_root)
        root = physical(raw_root)
    else:
        root = scope_home(args, cwd).root
    plan = create_plan(args, root, cwd)
    preview = plan.preview()
    expected = args.confirm_plan
    if expected is None:
        if args.json or not (sys.stdin.isatty() and sys.stdout.isatty()):
            return preview, 2
        emit(preview, False)
        try:
            if input('Apply this exact plan? [y/N] ').lower().strip() != 'y':
                return {'status': 'not-approved'}, 2
        except EOFError:
            return {'status': 'not-approved'}, 2
        expected = preview['plan_id']
    require(expected == preview['plan_id'], 'Plan changed or approval does not match this operation; preview again.')
    initial_ignore = protect_before_home_lock(plan)

    def recheck(phase):
        current = create_plan(args, root, cwd)
        if initial_ignore is not None:
            require(current.ignore.before == current.ignore.after == initial_ignore.after,
                    'Plan changed: .gitignore differs from the approved protection; preview again.')
        require(expected == current.preview(initial_ignore)['plan_id'],
                f'Plan changed while waiting for the {phase} lock; preview again.')
        return current

    def check_lock_creation():
        if initial_ignore is not None:
            require(file_bytes(initial_ignore.path) == initial_ignore.after,
                    'Plan changed before Home lock creation; preview again.')
        if same_git_home(plan.home):
            prove_ignored_file(plan.home, root / LOCK)

    with file_lock(root / LOCK, check_lock_creation):
        plan = recheck('Home')
        lock = (file_lock(plan.registry.path.with_name(plan.registry.path.name + '.lock'))
                if plan.registry is not None else nullcontext())
        try:
            with lock:
                plan = recheck('registry') if plan.registry is not None else plan
                try:
                    plan.apply()
                except (OSError, HomeError) as exc:
                    raise ApplyError(f'{exc} Earlier steps may have been saved; inspect and preview again.') from exc
        except PermissionError as exc:
            raise HomeError(f'Cannot lock the registry. {REGISTRY_HELP}') from exc
    return {**preview, 'status': 'applied' if preview['actions'] else 'unchanged', 'next': None}, 0


def write_handoff(home: str | Path, task: str, session: str, content: str) -> dict:
    """Publish an explicitly requested private Home handoff without replacing a prior one."""
    root = path_from(home)
    home_location(root)
    task, session = token(task, 'handoff task'), token(session, 'handoff session')
    current = load_home(root)
    require(current, 'No Home at the requested handoff root.')
    verify_ignored(current, handoff=True)
    with file_lock(root / LOCK):
        current = load_home(root)
        require(current, 'Home disappeared while waiting for its lock.')
        warnings = verify_ignored(current, handoff=True)
        directory = root / HANDOFFS
        stem = f'{date.today():%Y_%m_%d}-{task}-{session}'
        path = directory / f'{stem}.md'
        def check(path):
            prove_ignored_file(current, path)
        with staged_file(path, content.encode('utf-8'), 0o600, '.private-handoff-', check) as (temp, parent, original):
            sequence = 1
            while True:
                check(path)
                verify_directory(directory, original)
                try:
                    if parent is None:
                        os.link(temp, path)
                    else:
                        os.link(temp.name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
                    break
                except FileExistsError:
                    sequence += 1
                    path = directory / f'{stem}-{sequence}.md'
    return {'path': str(path), 'warnings': warnings}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise HomeError(message)


def parser():
    common = Parser(add_help=False, allow_abbrev=False)
    common.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
    common.add_argument('--home', default=argparse.SUPPRESS)
    root = Parser(description=__doc__, parents=[common], allow_abbrev=False)
    root.set_defaults(action='identity')
    sub = root.add_subparsers(dest='name')

    def command(name, aliases=(), write=False):
        cmd = sub.add_parser(name, aliases=list(aliases), parents=[common], allow_abbrev=False)
        cmd.set_defaults(action=name)
        if write:
            cmd.add_argument('--confirm-plan', metavar='PLAN_ID')
        return cmd

    setup = command('setup', write=True)
    setup.add_argument('--path')
    setup.add_argument('--mode', choices=MODES)
    setup.add_argument('--scope', choices=SCOPES)
    add = command('add', ('link', 'clone', 'new'), write=True)
    add.add_argument('target')
    add.add_argument('--alias')
    add.add_argument('--mode', choices=MODES)
    add.add_argument('--group', default='default')
    add.add_argument('--hint', default='')
    add.add_argument('--init', action='store_true')
    add.add_argument('--destination')
    parent = command('parent', ('parant', 'context'))
    parent.add_argument('--context', action='store_true')
    parent.add_argument('--peer')
    state = command('status', ('list', 'doctor'), write=True)
    state.add_argument('--git', action='store_true')
    state.add_argument('--doctor', action='store_true')
    state.add_argument('--fix', action='store_true')
    command('sync', write=True).add_argument('--clone-missing', action='store_true')
    command('launch', ('env',)).add_argument('host', choices=HOSTS)
    return root


def dispatch(args, cwd):
    if args.action == 'status':
        args.doctor = args.doctor or args.name == 'doctor'
        require(not args.fix or args.doctor, '--fix requires --doctor.')
        require(args.fix or args.confirm_plan is None, '--confirm-plan requires --doctor --fix.')
    if args.action in ('setup', 'add', 'sync') or (args.action == 'status' and args.fix):
        return mutate(args, cwd)
    if args.action == 'status':
        return status(scope_home(args, cwd), args), 0
    if args.action == 'launch':
        host = 'agy' if args.host == 'antigravity' else args.host
        return launch(scope_home(args, cwd), host, checkout(cwd)), 0
    home, row, main, current, result, code = matching_parent(args, cwd)
    if args.action == 'identity':
        result['identity'] = ('home' if result.get('match') == 'home' else 'member' if main
                              else 'ambiguous' if result['status'] == 'ambiguous' else 'unmanaged')
        result.setdefault('next', 'Use status or add.' if home else 'Use setup to create a Home.')
        return result, 0
    args.context = args.context or args.name == 'context'
    return context_result(home, row, main, current, result, args) if not code else (result, code)


def emit(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
    elif 'command' in result and 'argv' in result:
        print(f'From {result["cwd"]}: {result["command"]}')
        for line in result['interactive'] + result['warnings']:
            print(line)
    else:
        for key, value in result.items():
            if value is not None:
                print(f'{key}: {json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value}')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parser().parse_args(argv)
        args.json = getattr(args, 'json', False)
        args.home = getattr(args, 'home', None)
        result, code = dispatch(args, physical(Path.cwd()))
    except ApplyError as exc:
        result, code = {'status': 'partial', 'error': str(exc)}, 3
    except (HomeError, OSError, UnicodeError, ValueError) as exc:
        result, code = {'status': 'error', 'error': str(exc)}, 1
    except KeyboardInterrupt:
        result, code = {'status': 'interrupted', 'next': 'Inspect state and preview again before retrying.'}, 130
    emit(result, '--json' in argv)
    return code


if __name__ == '__main__':
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
