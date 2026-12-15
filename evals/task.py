"""Eval task format, version 1, and its validation.

A task is one JSON file. It states a brief, a starting tree and the checks that decide
whether an agent's work passed. Checks are argv lists run without a shell.
"""
import json
import re
from dataclasses import dataclass
from pathlib import Path

VERSION = 1
SPLITS = ('train', 'heldout')
_ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,79}$')
_REV = re.compile(r'^[0-9a-f]{40}$')
_MAX_TIMEOUT = 3600


class TaskError(ValueError):
    """A task file that does not follow the format."""


@dataclass(frozen=True)
class Check:
    name: str
    argv: tuple
    timeout_s: int


@dataclass(frozen=True)
class Task:
    path: Path
    id: str
    venture: str
    split: str
    brief: str
    fixture: Path | None
    repo: str | None
    rev: str | None
    checks: tuple
    timeout_s: int
    verifier: Path | None = None
    setup: tuple = ()

    @property
    def directory(self):
        return self.path.parent

    @property
    def solution(self):
        """The reference change as a patch. It proves the task can be solved; agents never get it."""
        return self.directory / 'solution.patch'


def _timeout(value, where):
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= _MAX_TIMEOUT:
        raise TaskError(f'{where}: timeout_s must be an integer from 1 to {_MAX_TIMEOUT}')
    return value


def _argv(raw, at):
    if not isinstance(raw, list) or not raw or not all(isinstance(a, str) and a and '\0' not in a for a in raw):
        raise TaskError(f'{at} must be a nonempty list of nonempty strings without NUL')
    return tuple(raw)


def _checks(raw, where):
    if not isinstance(raw, list) or not raw:
        raise TaskError(f'{where}: checks must be a nonempty list')
    checks, names = [], set()
    for index, item in enumerate(raw):
        at = f'{where}: checks[{index}]'
        if not isinstance(item, dict) or set(item) - {'name', 'run', 'timeout_s'}:
            raise TaskError(f'{at}: expected an object with name, run and optional timeout_s')
        name, argv = item.get('name'), _argv(item.get('run'), f'{at}: run')
        if not isinstance(name, str) or not _ID.fullmatch(name) or name in names:
            raise TaskError(f'{at}: name must be a unique lowercase identifier')
        names.add(name)
        checks.append(Check(name, argv, _timeout(item.get('timeout_s', 300), at)))
    return tuple(checks)


def _setup(raw, where):
    if not isinstance(raw, list):
        raise TaskError(f'{where}: setup must be a list of commands')
    return tuple(_argv(item, f'{where}: setup[{index}]') for index, item in enumerate(raw))


def _tree(value, directory, where, field):
    """A real directory strictly below the task directory, containing no symlinks."""
    if not isinstance(value, str) or not value or '\0' in value or Path(value).is_absolute():
        raise TaskError(f'{where}: {field} must be a relative path inside the task directory')
    root = directory.resolve()
    path = (directory / value).resolve()
    if path == root or root not in path.parents or (directory / value).is_symlink():
        raise TaskError(f'{where}: {field} must be a subdirectory of the task directory')
    if not path.is_dir():
        raise TaskError(f'{where}: {field} {value!r} is not a directory')
    for entry in path.rglob('*'):
        if entry.is_symlink():
            raise TaskError(f'{where}: {field} contains a symlink: {entry.relative_to(path)}')
        if entry.name == '.git':
            raise TaskError(f'{where}: {field} contains git metadata: {entry.relative_to(path)}')
    return path


def _verifier(value, directory, where):
    path = _tree(value, directory, where, 'verifier')
    if not any(entry.is_file() for entry in path.rglob('*')):
        raise TaskError(f'{where}: verifier holds no files')
    return path


def _base(raw, directory, where):
    if not isinstance(raw, dict):
        raise TaskError(f'{where}: base must be an object')
    if set(raw) == {'fixture'}:
        return _tree(raw['fixture'], directory, where, 'base.fixture'), None, None
    if set(raw) == {'repo', 'rev'}:
        repo, rev = raw['repo'], raw['rev']
        if not isinstance(repo, str) or not repo.startswith('https://github.com/') \
                or any(c.isspace() or c == '\0' for c in repo):
            raise TaskError(f'{where}: base.repo must be an https://github.com/ URL without spaces or NUL')
        if not isinstance(rev, str) or not _REV.fullmatch(rev):
            raise TaskError(f'{where}: base.rev must be a full 40-character commit')
        return None, repo, rev
    raise TaskError(f'{where}: base must be {{"fixture"}} or {{"repo", "rev"}}')


def load(path):
    """Read and validate one task file."""
    path = Path(path)
    where = str(path)
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise TaskError(f'{where}: unreadable task: {error}') from error
    try:
        return _parse(raw, path, where)
    except (OSError, ValueError) as error:
        if isinstance(error, TaskError):
            raise
        raise TaskError(f'{where}: invalid task: {error}') from error


def _parse(raw, path, where):
    allowed = {'version', 'id', 'venture', 'split', 'source', 'brief', 'base', 'setup', 'verifier',
               'checks', 'timeout_s'}
    if not isinstance(raw, dict):
        raise TaskError(f'{where}: a task must be a JSON object')
    if set(raw) - allowed:
        raise TaskError(f'{where}: unknown fields {sorted(set(raw) - allowed)}')
    if type(raw.get('version')) is not int or raw['version'] != VERSION:
        raise TaskError(f'{where}: version must be the integer {VERSION}')
    for field in ('id', 'venture'):
        if not isinstance(raw.get(field), str) or not _ID.fullmatch(raw[field]):
            raise TaskError(f'{where}: {field} must be a lowercase identifier')
    if raw.get('split') not in SPLITS:
        raise TaskError(f'{where}: split must be one of {SPLITS}')
    brief = raw.get('brief')
    if not isinstance(brief, str) or not brief.strip():
        raise TaskError(f'{where}: brief must be nonempty text')
    try:
        brief.encode('utf-8')
    except UnicodeEncodeError as error:
        raise TaskError(f'{where}: brief is not valid Unicode text') from error
    fixture, repo, rev = _base(raw.get('base'), path.parent, where)
    verifier = _verifier(raw['verifier'], path.parent, where) if 'verifier' in raw else None
    return Task(path, raw['id'], raw['venture'], raw['split'], brief, fixture, repo, rev,
                _checks(raw.get('checks'), where), _timeout(raw.get('timeout_s', 900), where),
                verifier, _setup(raw.get('setup', []), where))


def _task_files(root):
    """Every `task.json` under root, not descending into a directory that is itself a task."""
    if not root.is_dir():
        return []
    if (root / 'task.json').is_file():
        return [root / 'task.json']
    found = []
    try:
        children = sorted(root.iterdir())
    except OSError as error:
        raise TaskError(f'{root}: cannot list directory: {error}') from error
    for child in children:
        if child.is_symlink():
            if child.is_dir():
                raise TaskError(f'{child}: symlinked task directories are not followed')
            continue
        if child.is_dir():
            found.extend(_task_files(child))
    return found


def discover(roots):
    """Load every `task.json` under the given directories, refusing duplicate IDs."""
    tasks, seen = [], {}
    if not roots:
        raise TaskError('no task directories given')
    for root in roots:
        found = _task_files(Path(root).resolve())
        if not found:
            raise TaskError(f'no task.json found under {root}')
        for path in found:
            task = load(path)
            if task.id in seen:
                raise TaskError(f'{path}: duplicate task id {task.id!r} (also in {seen[task.id]})')
            seen[task.id] = path
            tasks.append(task)
    return tasks
