"""Thin read-only adapters. Each returns the raw shape its normalizer expects or raises
SourceUnavailable with a fixed reason code; collect() turns any failure into an
"unavailable" section so one broken source never stops the page.

Read-only by construction: files are opened without following symlinks, SQLite boards are
opened immutable and only when their WAL is empty, the Hermes CLI is never invoked (its
Kanban listing refreshes ready-state and may initialize databases), and GitHub is read with
`gh pr list` and `gh api` GET requests only.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

from . import normalize

MAX_FILE_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
COMMAND_SECONDS = 30
OPEN_TASK_LIMIT = 2000
CLOSED_STATUSES = ('done', 'completed', 'archived', 'cancelled')
ROOT = Path(__file__).resolve().parents[2]


class SourceUnavailable(Exception):
    """Carries a short, fixed reason code; never paths or command output."""


def _plain(path, root):
    """True when every component from root to path is a real (non-symlink) entry."""
    current = Path(root)
    if current.is_symlink():
        return False
    for part in Path(path).relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            return False
    return True


def read_json_file(path, root, max_bytes=MAX_FILE_BYTES):
    path = Path(path)
    if not path.exists():
        raise SourceUnavailable('file missing')
    if not _plain(path, root):
        raise SourceUnavailable('symlinked path refused')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise SourceUnavailable('file unreadable') from None
    with os.fdopen(fd, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise SourceUnavailable('not a regular file')
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise SourceUnavailable('file too large')
    try:
        return json.loads(data)
    except ValueError:
        raise SourceUnavailable('invalid JSON') from None


def run_command(argv, cwd=None):
    """Bounded subprocess; returns stdout text or raises SourceUnavailable."""
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=COMMAND_SECONDS, cwd=cwd,
                                stdin=subprocess.DEVNULL, check=False)
    except FileNotFoundError:
        raise SourceUnavailable(f'{Path(argv[0]).name} not installed') from None
    except (OSError, subprocess.TimeoutExpired):
        raise SourceUnavailable('command failed or timed out') from None
    if result.returncode or len(result.stdout) > MAX_OUTPUT_BYTES:
        raise SourceUnavailable('command failed')
    return result.stdout


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        raise SourceUnavailable('invalid JSON output') from None


# --- adapters ----------------------------------------------------------------------------

def read_approvals(home):
    ventures = Path(home) / 'ventures'
    if not ventures.is_dir():
        raise SourceUnavailable('no venture registry')
    receipts, errors = [], []
    for path in sorted(ventures.glob('*/actions/*.json')):
        try:
            row = read_json_file(path, home, 64 * 1024)
        except SourceUnavailable as exc:
            errors.append(str(exc))
            continue
        receipts.append(row)
    return {'receipts': receipts, 'invalid': len(errors), 'errors': sorted(set(errors))}


def read_board_db(db_path, limit=OPEN_TASK_LIMIT):
    """Open tasks from one board without writing: immutable SQLite, refused while the WAL holds data."""
    wal = db_path.with_name(db_path.name + '-wal')
    if wal.exists() and wal.stat().st_size > 0:
        raise SourceUnavailable('wal_active')
    if db_path.is_symlink() or not db_path.is_file():
        raise SourceUnavailable('database missing')
    try:
        conn = sqlite3.connect(db_path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=0.2)
        try:
            conn.execute('PRAGMA query_only=ON')
            cols = {row[1] for row in conn.execute('PRAGMA table_info(tasks)')}
            if not {'id', 'status'} <= cols:
                raise SourceUnavailable('task schema incomplete')
            wanted = [c for c in ('id', 'title', 'status', 'assignee', 'created_at', 'started_at',
                                  'last_heartbeat_at') if c in cols]
            marks = ','.join('?' * len(CLOSED_STATUSES))
            sql = (f'SELECT {",".join(wanted)} FROM tasks WHERE LOWER(status) NOT IN ({marks}) '
                   'ORDER BY rowid DESC LIMIT ?')
            rows = [dict(zip(wanted, r, strict=True)) for r in conn.execute(sql, (*CLOSED_STATUSES, limit + 1))]
        finally:
            conn.close()
    except sqlite3.Error:
        raise SourceUnavailable('database unreadable') from None
    for row in rows:
        times = [t for t in (normalize.parse_time(row.get(k)) for k in
                             ('last_heartbeat_at', 'started_at', 'created_at')) if t]
        row['updated_at'] = max(times).isoformat() if times else None
    return rows[:limit], len(rows) > limit


def read_kanban(home, limit=OPEN_TASK_LIMIT):
    root = Path(home) / 'kanban' / 'boards'
    if not root.is_dir() or not _plain(root, home):
        raise SourceUnavailable('no kanban boards')
    boards = []
    for meta_path in sorted(root.glob('*/board.json')):
        directory = meta_path.parent
        if directory.name.startswith('_'):
            continue
        try:
            meta = read_json_file(meta_path, home, 64 * 1024)
            meta = meta if isinstance(meta, dict) else {}
            tasks, truncated = read_board_db(directory / 'kanban.db', limit)
        except SourceUnavailable as exc:
            boards.append({'slug': directory.name, 'error': str(exc)})
            continue
        boards.append({'slug': directory.name, 'name': meta.get('name'), 'archived': meta.get('archived') is True,
                       'tasks': tasks, 'truncated': truncated})
    return {'boards': boards}


def read_cron(home):
    home = Path(home)
    stores = {'default': home / 'cron' / 'jobs.json'}
    for path in sorted((home / 'profiles').glob('*/cron/jobs.json')):
        stores[path.parts[-3]] = path
    profiles = {}
    for profile, path in stores.items():
        if path.exists():
            try:
                profiles[profile] = read_json_file(path, home)
            except SourceUnavailable as exc:
                profiles[profile] = {'error': str(exc)}
    if not profiles:
        raise SourceUnavailable('no cron stores')
    return {'profiles': profiles}


def read_monitoring(home):
    return {'health': read_json_file(Path(home) / 'nix' / 'health.json', home)}


def read_github(repos, gh='gh', max_prs=50, run=run_command):
    fields = 'number,title,url,isDraft,headRefOid,author,updatedAt,reviewDecision'
    result = {}
    for repo in repos:
        if not normalize.REPO.fullmatch(repo):
            continue
        try:
            prs = _json(run([gh, 'pr', 'list', '--repo', repo, '--state', 'open', '--limit', str(max_prs),
                             '--json', fields]))
        except SourceUnavailable as exc:
            result[repo] = {'error': str(exc)}
            continue
        if not isinstance(prs, list):
            result[repo] = {'error': 'unexpected pr list'}
            continue
        checks = {}
        for pr in prs:
            head = pr.get('headRefOid') if isinstance(pr, dict) else None
            if isinstance(head, str) and normalize.SHA.fullmatch(head.lower()):
                # Missing checks leave this PR waiting and the repository partial.
                with suppress(SourceUnavailable):
                    checks[head.lower()] = _json(run([gh, 'api', '--method', 'GET',
                                                      f'repos/{repo}/commits/{head.lower()}/check-runs'
                                                      '?filter=latest&per_page=100']))
        result[repo] = {'prs': prs, 'check_runs': checks}
    return {'repos': result}


def read_contract(spec, run=run_command, root=ROOT):
    """A sibling report: a JSON file, or the module's CLI once that module exists in this checkout."""
    if spec.get('file'):
        return read_json_file(Path(spec['file']), Path(spec['file']).parent)
    module = spec.get('module')
    if not isinstance(module, str) or not (Path(root) / module.replace('.', '/')).is_dir():
        raise SourceUnavailable('not installed')
    bootstrap = ('import runpy, sys; r, m = sys.argv[1:3]; sys.path.append(r); sys.argv = [m] + sys.argv[3:]; '
                 'runpy.run_module(m, run_name="__main__", alter_sys=True)')
    return _json(run([sys.executable, '-I', '-B', '-c', bootstrap, str(root), module, *spec.get('argv', [])],
                     cwd=str(root)))


# --- orchestration -----------------------------------------------------------------------

def collect(config, now, run=run_command):
    """Normalized sections for every configured source. Never raises for a source failure."""
    home = config.get('hermes_home')
    plans = {}
    if home:
        plans['approvals'] = lambda: normalize.approvals(read_approvals(home), now)
        plans['kanban'] = lambda: normalize.kanban(read_kanban(home))
        plans['cron'] = lambda: normalize.cron(read_cron(home))
        plans['monitoring'] = lambda: normalize.monitoring(read_monitoring(home), now)
    gh = config.get('github')
    if isinstance(gh, dict) and gh.get('repos'):
        plans['github'] = lambda: normalize.github(read_github(gh['repos'], gh.get('gh', 'gh'),
                                                               int(gh.get('max_prs', 50)), run))
    for name, normalizer in (('events', normalize.events), ('ledger', normalize.ledger)):
        spec = config.get(name)
        if isinstance(spec, dict):
            plans[name] = lambda spec=spec, normalizer=normalizer: normalizer(read_contract(spec, run))
    sections = {}
    for name, plan in plans.items():
        try:
            sections[name] = plan()
        except SourceUnavailable as exc:
            sections[name] = normalize.unavailable(str(exc))
        except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError, RuntimeError,
                sqlite3.Error, subprocess.SubprocessError) as exc:
            sections[name] = normalize.unavailable(f'error: {type(exc).__name__}')
    return sections
