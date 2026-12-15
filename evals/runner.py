"""Run eval tasks: prepare a fresh tree, let the agent work, run the checks.

The agent is any command. Its argv may contain the placeholders `{brief_file}` and
`{workdir}`; it runs with the fresh tree as its working directory. It is never told where the
task directory is. The task's `verifier/` files are copied over the tree only after the agent
has finished, so it can neither read nor change the tests that judge it. A task passes only
when the agent exits 0 and every check exits 0. Each command runs in its own process group,
which is killed when the command ends. A child that leaves the group (for example with
`setsid`) is not tracked; containing that is the job of the surrounding container. Output goes to
log files, never into the results, so two runs of a deterministic agent produce identical
results.
"""
import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PLACEHOLDERS = ('brief_file', 'workdir')
_SETUP_TIMEOUT = 900
_PASSED_ENV = ('PATH', 'HOME', 'LANG', 'TMPDIR')
# Fixture commits use a fixed identity and date, and ignore the host's git config, hooks,
# signing and excludes entirely, so the base commit is the same on every host.
# Repository fetches keep host config, so system or global credential helpers still work.
_ISOLATED_GIT = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
                 'GIT_AUTHOR_NAME': 'eval', 'GIT_AUTHOR_EMAIL': 'eval@localhost',
                 'GIT_COMMITTER_NAME': 'eval', 'GIT_COMMITTER_EMAIL': 'eval@localhost',
                 'GIT_AUTHOR_DATE': '2000-01-01T00:00:00Z', 'GIT_COMMITTER_DATE': '2000-01-01T00:00:00Z'}
# Files a machine creates by itself, which would otherwise make base trees differ between hosts.
_LOCAL_JUNK = ('__pycache__', '*.pyc', '.DS_Store', '.pytest_cache', '.ruff_cache')
_ISOLATED_FLAGS = ['-c', 'core.hooksPath=' + os.devnull, '-c', 'commit.gpgsign=false',
                   '-c', 'core.excludesFile=' + os.devnull]


def environment(source=None):
    """The minimal environment every command gets: a few host variables, and no git prompts."""
    source = os.environ if source is None else source
    env = {key: source[key] for key in _PASSED_ENV if key in source}
    env['GIT_TERMINAL_PROMPT'] = '0'
    return env


def agent_argv(template, brief_file, workdir):
    """Split an agent command template and fill in only the known placeholders."""
    try:
        argv = shlex.split(template)
    except ValueError as error:
        raise ValueError(f'the agent command cannot be parsed: {error}') from error
    if not argv:
        raise ValueError('the agent command is empty')
    if any('{task_dir}' in part for part in argv):
        raise ValueError('{task_dir} is not available: it holds the solution and the hidden tests')
    values = {'{brief_file}': str(brief_file), '{workdir}': str(workdir)}
    filled = []
    for part in argv:
        for placeholder, value in values.items():
            part = part.replace(placeholder, value)
        filled.append(part)
    return filled


def check_agent(template):
    """Refuse an unusable agent command before any task runs."""
    agent_argv(template, 'brief', 'workdir')


def _git(args, cwd, env, log):
    with log.open('ab') as out:
        subprocess.run(['git', *args], cwd=cwd, env=env, check=True, timeout=600,
                       stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)


def prepare(task, workdir, env, log):
    """Create the task's starting tree in `workdir`.

    A fixture is copied and committed with host git config ignored. A repository is fetched
    at exactly `rev`, one commit deep and with no remote, so later history (such as the
    merged fix a task was harvested from) is not reachable from the tree. The task's setup
    commands then run in it, for example to install packages.
    """
    if task.fixture is not None:
        shutil.copytree(task.fixture, workdir, symlinks=True, ignore=shutil.ignore_patterns(*_LOCAL_JUNK))
        isolated = {**env, **_ISOLATED_GIT}
        _git([*_ISOLATED_FLAGS, 'init', '-q', '--template='], workdir, isolated, log)
        _git([*_ISOLATED_FLAGS, 'add', '-A', '-f'], workdir, isolated, log)
        _git([*_ISOLATED_FLAGS, 'commit', '-q', '--no-verify', '--allow-empty', '-m', 'base'],
             workdir, isolated, log)
    else:
        # Credentials still come from host config; hooks, templates and line endings do not.
        flags = ['-c', 'core.hooksPath=' + os.devnull, '-c', 'core.autocrlf=false', '-c', 'core.eol=lf']
        workdir.mkdir()
        _git([*flags, 'init', '-q', '--template='], workdir, env, log)
        _git([*flags, 'fetch', '-q', '--depth', '1', '--no-tags', task.repo, task.rev], workdir, env, log)
        _git([*flags, 'checkout', '-q', '--detach', 'FETCH_HEAD'], workdir, env, log)
        (workdir / '.git' / 'FETCH_HEAD').unlink(missing_ok=True)
    for argv in task.setup:
        status = _run(list(argv), workdir, _SETUP_TIMEOUT, env, log)
        if status != 0:
            raise subprocess.SubprocessError(f'setup command {argv[0]!r} ended with {status}')


def _clear(path):
    """Remove whatever is at `path` without following a symlink."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def overlay(source, workdir):
    """Copy every file of `source` over `workdir`, replacing what the agent left there.

    A symlink or file the agent put where a directory belongs is replaced, so nothing is
    written outside the tree.
    """
    for entry in sorted(source.rglob('*')):  # A directory sorts before its contents.
        target = workdir / entry.relative_to(source)
        if entry.is_dir():
            if target.is_symlink() or not target.is_dir():
                _clear(target)
                target.mkdir()
        else:
            _clear(target)
            shutil.copy(entry, target)


def _kill_group(process):
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def _run(argv, cwd, timeout_s, env, log):
    """Run one command in its own process group. Return its exit code, 'timeout' or 'not-runnable'."""
    with log.open('ab') as out:
        try:
            process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        except (OSError, ValueError) as error:
            message = f'not runnable: {argv[0]}: {error}'
            out.write(message.encode('utf-8', 'replace') + b'\n')
            print(message, file=sys.stderr)
            return 'not-runnable'
        try:
            return process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return 'timeout'
        finally:
            _kill_group(process)
            process.wait()


def _tail(path, limit=400):
    try:
        return path.read_text(encoding='utf-8', errors='replace')[-limit:].strip()
    except OSError:
        return ''


def _attempt(task, agent, env, scratch, log_dir):
    """Prepare, run the agent and run the checks. Return the result fields."""
    workdir, brief_file = scratch / 'work', scratch / 'brief.md'
    brief_file.write_text(task.brief, encoding='utf-8')
    try:
        prepare(task, workdir, env, log_dir / 'prepare.log')
    except (OSError, subprocess.SubprocessError) as error:
        with (log_dir / 'prepare.log').open('a', encoding='utf-8') as log:
            log.write(f'prepare failed: {error}\n')
        print(f'{task.id}: prepare failed: {error}; {_tail(log_dir / "prepare.log")}', file=sys.stderr)
        return {'passed': False, 'agent': 'not-run', 'checks': [], 'error': 'prepare-failed'}
    status = _run(agent_argv(agent, brief_file, workdir), workdir, task.timeout_s, env, log_dir / 'agent.log')
    if workdir.is_symlink() or not workdir.is_dir():
        # The agent removed its own tree. That is its failure, not the host's.
        return {'passed': False, 'agent': status,
                'checks': [{'name': c.name, 'status': 'not-run', 'passed': False} for c in task.checks]}
    if task.verifier is not None:
        overlay(task.verifier, workdir)
    checks = []
    for check in task.checks:
        code = _run(list(check.argv), workdir, check.timeout_s, env, log_dir / f'check-{check.name}.log')
        checks.append({'name': check.name, 'status': code, 'passed': code == 0})
    result = {'agent': status, 'checks': checks, 'passed': status == 0 and all(c['passed'] for c in checks)}
    if status == 'not-runnable':
        result['error'] = 'agent-not-runnable'
    elif any(c['status'] == 'not-runnable' and '/' not in check.argv[0]
             for c, check in zip(checks, task.checks, strict=True)):
        # A bare program name is looked up on the host PATH, so its absence is the host's
        # fault. A missing in-tree script may have been removed by the agent, so it stays a failure.
        result['error'] = 'check-not-runnable'
    return result


def run_task(task, agent, env, logs=None):
    """Run one task in temporary directories. Return (result, seconds).

    Any filesystem error during the task becomes a failed result, never an exception, so
    one bad task cannot discard the results of the others. Logs live outside the agent's
    scratch directory.
    """
    started = time.monotonic()
    result = {'task': task.id, 'venture': task.venture, 'split': task.split}
    with tempfile.TemporaryDirectory(prefix='nix-eval-logs-', ignore_cleanup_errors=True) as log_root, \
            tempfile.TemporaryDirectory(prefix='nix-eval-', ignore_cleanup_errors=True) as scratch:
        log_dir = Path(log_root)
        try:
            result.update(_attempt(task, agent, env, Path(scratch), log_dir))
        except (OSError, UnicodeError) as error:
            print(f'{task.id}: runner error: {error}', file=sys.stderr)
            result.update(passed=False, agent='not-run', checks=[], error='runner-error')
        if logs is not None:
            _keep_logs(log_dir, Path(logs) / task.id, task.id)
    return result, time.monotonic() - started


LOG_MARKER = '.nix-eval-logs'


def reusable_log_target(target):
    """True when `target` is absent, or is a log directory this runner wrote earlier."""
    return not target.exists() or (target.is_dir() and not target.is_symlink() and (target / LOG_MARKER).is_file())


def _keep_logs(log_dir, target, task_id):
    """Replace `target` with this run's logs, but only if the runner owns it."""
    try:
        if not reusable_log_target(target):
            print(f'{task_id}: logs not kept: {target} exists and was not written by this runner', file=sys.stderr)
            return
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(log_dir, target)
        (target / LOG_MARKER).write_text('', encoding='utf-8')
    except OSError as error:
        print(f'{task_id}: logs not kept: {error}', file=sys.stderr)


def run(tasks, agent, env, split='all', logs=None, on_result=None):
    """Run the selected tasks in order. Return (results, seconds per task id).

    `on_result` is called with each result as soon as its task finishes.
    """
    results, seconds = [], {}
    for task in select(tasks, split):
        result, elapsed = run_task(task, agent, env, logs)
        results.append(result)
        seconds[task.id] = round(elapsed, 3)
        if on_result is not None:
            on_result(result)
    return results, seconds


def prove(task, env, logs=None):
    """Show that a task can tell solved from unsolved. Return one JSON-ready result.

    The checks must fail on the untouched base tree, and pass once the task's
    `solution.patch` is applied. A task that cannot show both is not worth running.
    """
    result = {'task': task.id, 'proven': False}
    if not task.solution.is_file():
        return {**result, 'reason': 'no solution.patch'}
    before, _ = run_task(task, 'true', env, logs and Path(logs) / 'untouched')
    if 'error' in before:
        return {**result, 'reason': before['error']}
    if before['passed']:
        return {**result, 'reason': 'checks pass on the untouched tree'}
    apply = shlex.join(['git', 'apply', '--whitespace=nowarn', str(task.solution.resolve())])
    after, _ = run_task(task, apply, env, logs and Path(logs) / 'solved')
    if not after['passed']:
        return {**result, 'reason': after.get('error', 'checks fail with the solution applied')}
    return {**result, 'proven': True}


def select(tasks, split):
    return [t for t in tasks if split == 'all' or t.split == split]


def summary(results):
    """Pass counts overall and per venture.

    `errors` counts tasks that failed for infrastructure reasons (the base could not be
    prepared, the agent program or a check program on PATH could not be started, or the
    runner hit a filesystem error), so they can be told apart from agent failures before a keep-or-revert decision.
    """
    by_venture = {}
    for result in results:
        entry = by_venture.setdefault(result['venture'], {'tasks': 0, 'passed': 0, 'errors': 0})
        entry['tasks'] += 1
        entry['passed'] += int(result['passed'])
        entry['errors'] += int('error' in result)
    total = sum(e['tasks'] for e in by_venture.values())
    passed = sum(e['passed'] for e in by_venture.values())
    return {'tasks': total, 'passed': passed, 'errors': sum(e['errors'] for e in by_venture.values()),
            'pass_rate': round(passed / total, 4) if total else None,
            'by_venture': dict(sorted(by_venture.items()))}
