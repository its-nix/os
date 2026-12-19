#!/usr/bin/env python3
"""Count what a state root holds, and compare a restored copy with its source.

`count` writes a private JSON report: rows per table for every SQLite and PostgreSQL database, and files per
top-level store. It covers only what the recovery capture keeps and never opens a live database directly: each
one is copied through the capture's own online backup first. `compare` fails on anything missing, empty or
different. Neither command starts a service or changes the state root. See docs/DOCKERHUB-RECOVERY.md.
"""
import argparse
from contextlib import closing, contextmanager
from datetime import UTC, datetime
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile

_spec = importlib.util.spec_from_file_location('full_create', Path(__file__).resolve().parent / 'full_create.py')
create = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(create)
state = create.state
Refusal = create.Refusal

POSTGRES = {'hindsight': ('nixos-hindsight', state.HINDSIGHT_DATA), 'twenty': ('nixos-twenty-db', state.TWENTY_DATA)}
RESTORE_ONLY = {'APPROVAL-RESTORE-HOLD'}  # written by the restore itself
T3_USERDATA = 't3/home/.t3/userdata/'
T3_THREADS = ('projection_threads', 'orchestration_v2_projection_threads')  # the older and the current T3 schema
DRIFT_ROWS = 5  # in a drift comparison any other table may also lag by this many rows, but never be empty

# Single-user mode takes one statement per line. The second line lets parse_rows notice a lost table.
_TABLES = ("FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
           "WHERE c.relkind = 'r' AND n.nspname !~ '^(pg_|information_schema$)';\n")
ROWS_SQL = ("SELECT 'RB|' || n.nspname || '.' || c.relname || '|' || (xpath('/row/c/text()', query_to_xml("
            "format('select count(*) as c from %I.%I', n.nspname, c.relname), false, true, '')))[1]::text AS rb "
            + _TABLES + "SELECT 'RB_TABLES|' || count(*) AS rb " + _TABLES)


def parse_rows(output):
    tables = {name: int(rows) for name, rows in re.findall(r'= "RB\|(.+)\|(\d+)"', output)}
    total = re.search(r'= "RB_TABLES\|(\d+)"', output)
    if not total or int(total[1]) != len(tables):
        raise Refusal('PostgreSQL did not report every table')
    return tables


def hindsight_image(root, live):
    if live:
        return create.run(['docker', 'inspect', '--format', '{{.Config.Image}}', 'nixos-hindsight'])
    model = root.parent / 'compose.json'  # the restore writes it next to its state directory
    if not model.is_file():
        raise Refusal('no compose.json next to the state root; count the state/ directory the restore wrote')
    return json.loads(model.read_text())['services']['hindsight']['image']


def postgres_rows(name, root, work, live):
    """Rows per table, read from a throwaway copy in single-user mode with no network."""
    container, data = POSTGRES[name]
    copy = work / name
    if live and name == 'hindsight':  # the archived Twenty is stopped, so its files are copied as they are
        create.pg_backup(container, root / data, copy)
    else:
        size = sum(p.st_size for p in state.file_stats(root / data) if stat.S_ISREG(p.st_mode))
        create.require_disk_headroom(work, size)
        create.run(['cp', '-a', str(root / data), str(copy)])
    command = ['docker', 'run', '--rm', '--interactive', '--network', 'none', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--read-only', '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777']
    if name == 'twenty':
        command += ['--user', '999:999', '--tmpfs', '/var/run/postgresql:rw,mode=1777',
                    '--mount', f'type=bind,source={copy},target=/var/lib/postgresql/data', '--entrypoint', 'postgres',
                    create.TWENTY_DB_IMAGE, '--single', '-D', '/var/lib/postgresql/data', 'default']
    else:  # the server's own files stay read-only; only the copied data directory is writable
        command += ['--user', '1000:1000',
                    '--mount', f'type=bind,source={root / "hindsight"},target=/var/lib/hindsight,readonly',
                    '--mount', f'type=bind,source={copy},target=/var/lib/{state.HINDSIGHT_DATA}',
                    '--entrypoint', '/app/api/.venv/bin/python', hindsight_image(root, live),
                    '-c', create.HINDSIGHT_PG, 'probe']
    return parse_rows(create.run(command, input=ROWS_SQL))


def sqlite_rows(path, original, work):
    copy = work / 'copy.sqlite'
    state.sqlite_backup(path, original, copy, lambda extra: create.require_disk_headroom(work, extra))
    try:
        with closing(sqlite3.connect(copy)) as conn:
            # Ordinary tables only. Search (virtual) tables and their shadow tables are skipped, so text held
            # only in a search table is not counted; the restore's integrity and hash checks still cover it.
            names = [row[1] for row in conn.execute('PRAGMA table_list')
                     if row[0] == 'main' and row[2] == 'table' and not row[1].startswith('sqlite_')]
            quoted = {name: name.replace('"', '""') for name in names}
            return {name: conn.execute(f'SELECT count(*) FROM "{quoted[name]}"').fetchone()[0] for name in sorted(names)}
    finally:
        copy.unlink(missing_ok=True)


def count_files(root, work, live, report):
    """Files per top-level store, plus rows for each file whose header says SQLite."""
    for path in state.durable_paths(root, skip=tuple(data for _, data in POSTGRES.values()), hot=True):
        rel = path.relative_to(root).as_posix()
        try:
            mode = path.lstat().st_mode
            if path.name in state.INERT or rel in RESTORE_ONLY or not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                continue
            if stat.S_ISREG(mode):
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as original:
                    if original.read(len(state.SQLITE_HEADER)) == state.SQLITE_HEADER:
                        report['databases'][rel] = sqlite_rows(path, original, work)
        except FileNotFoundError:
            if live and not os.path.lexists(path):
                continue  # a live runtime can remove scratch files
            raise Refusal(f'{rel} or its scratch copy disappeared while counting') from None
        except OSError as exc:
            raise Refusal(f'cannot read {rel}: {exc.__class__.__name__}') from None
        except Refusal as exc:  # capture refusals are fixed texts
            raise Refusal(f'cannot count {rel}: {exc}') from None
        except sqlite3.Error as exc:  # SQLite's own text can quote private names
            raise Refusal(f'cannot count {rel}: {exc.__class__.__name__}') from None
        store = rel.split('/')[0]
        report['files'][store] = report['files'].get(store, 0) + 1


@contextmanager
def deploy_lock(live):
    """Hold off deployments and the nightly capture while the live system is counted."""
    if not live:
        yield
        return
    with create.DEPLOY_LOCK.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refusal('a deployment or capture is running; try again later') from None
        yield


def count(root, work, live):
    if sqlite3.sqlite_version_info < (3, 37):  # older versions ignore PRAGMA table_list and would report no tables
        raise Refusal('SQLite 3.37 or newer is required')
    root, work = Path(root).resolve(), Path(work).resolve()
    if work.is_relative_to(root):
        raise Refusal('the work directory must be outside the state root')
    if not work.is_dir():
        raise Refusal('the work directory does not exist; pass --work')
    report = {'schema_version': 1, 'counted_at': datetime.now(UTC).isoformat(), 'live': live,
              'crm': (root / 'twenty/ENABLED').is_file(), 'databases': {}, 'files': {}}
    names = [name for name, (_, data) in POSTGRES.items() if (root / data / 'PG_VERSION').is_file()]
    if not live and any(os.path.lexists(root / POSTGRES[name][1] / 'postmaster.pid') for name in names):
        raise Refusal('PostgreSQL runs on this state root; pass --live')
    if 'twenty' in names and os.path.lexists(root / state.TWENTY_DATA / 'postmaster.pid'):
        raise Refusal('the archived Twenty CRM must be stopped before counting')
    with deploy_lock(live), tempfile.TemporaryDirectory(prefix='nixos-readback-', dir=work) as scratch:
        for name in names:
            report['databases']['postgres:' + name] = postgres_rows(name, root, Path(scratch), live)
        count_files(root, Path(scratch), live, report)
    return report


def key_table(database, table):
    """The name of a table where every row matters, however few there are, or None."""
    if database.startswith(T3_USERDATA) and table in T3_THREADS:
        return 'T3 threads'
    return {('postgres:hindsight', 'public.banks'): 'Hindsight banks',
            ('postgres:twenty', 'core.workspace'): 'Twenty workspaces'}.get((database, table))


def key_counts(report):
    """Rows that must exist on either side, so an empty source can never match an empty restore."""
    counts = {'T3 threads': 0, 'Hermes rows': 0, 'Hindsight banks': 0}
    if report['crm']:
        counts['Twenty workspaces'] = 0
    for database, tables in report['databases'].items():
        for table, rows in tables.items():
            name = 'Hermes rows' if database.startswith('hermes/') else key_table(database, table)
            if name in counts:
                counts[name] += rows
    return counts


def differs(want, have, drift, margin=0):
    """Exact without drift. With drift only a loss counts, because a running source may also delete rows."""
    if not drift:
        return want != have
    lost = want - have
    return lost > margin and lost * 100 > drift * want


def compare_tables(name, want, have, drift):
    problems = [f'{name}: {table} is missing' for table in sorted(want.keys() - have.keys())]
    if not drift:
        problems += [f'{name}: {table} is unexpected' for table in sorted(have.keys() - want.keys())]
    for table in sorted(want.keys() & have.keys()):
        emptied = want[table] and not have[table]
        margin = 0 if key_table(name, table) else DRIFT_ROWS
        if emptied or differs(want[table], have[table], drift, margin):
            problems.append(f'{name}: {table} has {have[table]} rows, expected {want[table]}')
    return problems


def compare(expected, actual, drift=0):
    """Every difference, as text. `drift` is the allowed loss in percent when the source kept running after the capture."""
    problems = []
    for side, report in (('expected', expected), ('actual', actual)):
        if report.get('schema_version') != 1:
            raise Refusal(f'the {side} file is not a readback report')
        problems += [f'{side}: {name} is missing or empty' for name, rows in key_counts(report).items() if not rows]
    if drift and not (expected['live'] and not actual['live']):
        raise Refusal('--drift-percent needs the live report first and the restored report second')
    if expected['crm'] != actual['crm']:
        problems.append('the CRM enable flag differs')
    want, have = expected['databases'], actual['databases']
    problems += [f'{name}: database is missing' for name in sorted(want.keys() - have.keys())]
    if not drift:
        problems += [f'{name}: database is unexpected' for name in sorted(have.keys() - want.keys())]
    for name in sorted(want.keys() & have.keys()):
        problems += compare_tables(name, want[name], have[name], drift)
    for store in sorted(expected['files'].keys() | actual['files'].keys()):
        files, found = expected['files'].get(store, 0), actual['files'].get(store, 0)
        if differs(files, found, drift):
            problems.append(f'files in {store}: {found}, expected {files}')
    return problems


@contextmanager
def private_file(path, root):
    """A new mode-0600 file outside the state root, claimed before the work starts and removed if it fails."""
    if path.resolve().is_relative_to(root.resolve()):
        raise Refusal('the report must be outside the state root')
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Refusal('the report file already exists; choose a new path') from None
    try:
        with os.fdopen(descriptor, 'w') as handle:
            yield handle
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def drift_percent(text):
    value = int(text)
    if not 0 <= value <= 50:
        raise argparse.ArgumentTypeError('must be between 0 and 50')
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest='command', required=True)
    counting = commands.add_parser('count')
    counting.add_argument('--root', type=Path, required=True)
    counting.add_argument('--out', type=Path, required=True, help='new private report file')
    counting.add_argument('--work', type=Path, default=Path('/var/lib/nixos-recovery'), help='scratch space outside the root')
    counting.add_argument('--live', action='store_true', help='the OS services are running on this root')
    comparing = commands.add_parser('compare')
    comparing.add_argument('expected', type=Path, help='report of the source (live) root')
    comparing.add_argument('actual', type=Path, help='report of the restored root')
    comparing.add_argument('--drift-percent', type=drift_percent, default=0,
                           help='allowed loss per table when the source kept running after the capture; a loss of up to '
                                f'{DRIFT_ROWS} rows also passes, except in threads, banks and workspaces or when it '
                                'empties the table (default: exact)')
    args = parser.parse_args(argv)
    try:
        if args.command == 'count':
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # a stopped run still removes its private copies
            with private_file(args.out, args.root) as handle:
                report = count(args.root, args.work, args.live)
                handle.write(json.dumps(report, indent=2) + '\n')
            print(f'counted {len(report["databases"])} databases, {sum(report["files"].values())} files')
            return 0
        expected, actual = (json.loads(path.read_text()) for path in (args.expected, args.actual))
        problems = compare(expected, actual, args.drift_percent)
        restored = key_counts(actual)
        for name, rows in key_counts(expected).items():
            print(f'{name}: expected {rows}, restored {restored.get(name, 0)}')
    except Refusal as exc:
        print(f'refused: {exc}', file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.SubprocessError) as exc:
        print(f'readback failed: {exc.__class__.__name__}', file=sys.stderr)  # no private paths or output
        return 1
    for problem in problems:
        print(problem, file=sys.stderr)
    print('readback FAILED' if problems else 'readback passed')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
