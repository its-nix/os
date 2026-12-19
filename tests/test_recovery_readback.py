from contextlib import closing
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('recovery_readback', ROOT / 'automation/recovery/readback.py')
readback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(readback)
Refusal = readback.Refusal

# Single-user output recorded from the pinned Twenty PostgreSQL image on 2026-12-11, with the total line added.
PG_OUTPUT = '''PostgreSQL stand-alone backend 16.16 (Debian 16.16-1.pgdg12+1)
backend> \t 1: rb\t(typeid = 25, len = -1, typmod = -1, byval = f)
\t----
\t 1: rb = "RB|core.workspace|5"\t(typeid = 25, len = -1, typmod = -1, byval = f)
\t----
\t 1: rb = "RB|core.empty|0"\t(typeid = 25, len = -1, typmod = -1, byval = f)
\t----
backend> \t 1: rb\t(typeid = 25, len = -1, typmod = -1, byval = f)
\t----
\t 1: rb = "RB_TABLES|2"\t(typeid = 25, len = -1, typmod = -1, byval = f)
\t----
backend> '''


def database(path, table, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute(f'CREATE TABLE {table} (id INTEGER)')
        conn.executemany(f'INSERT INTO {table} VALUES (?)', [(n,) for n in range(rows)])
        conn.commit()


def fake_postgres(name, *_):
    return {'hindsight': {'public.banks': 2, 'public.memory_units': 40},
            'twenty': {'core.workspace': 1, 'workspace_a.person': 7}}[name]


class PostgresCommandTests(unittest.TestCase):
    """The real postgres_rows, with only the commands it runs replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.work = Path(tmp.name).resolve() / 'state', Path(tmp.name).resolve() / 'work'
        for path in (self.root, self.work):
            path.mkdir()
        self.calls = []

    def rows(self, name, live):
        def run(argv, **kwargs):
            self.calls.append((argv, kwargs))
            return 'live-image' if argv[1] == 'inspect' else PG_OUTPUT
        with patch.multiple(readback.create, run=run, require_disk_headroom=lambda *_: None,
                            pg_backup=lambda *args: self.calls.append((['pg_backup', *args], {}))):
            return readback.postgres_rows(name, self.root, self.work, live)

    def test_databases_are_counted_from_a_copy_in_a_locked_down_container(self):
        (self.root.parent / 'compose.json').write_text(json.dumps({'services': {'hindsight': {'image': 'restored-image'}}}))
        for name, data, image in (('twenty', 'twenty/db', readback.create.TWENTY_DB_IMAGE),
                                  ('hindsight', readback.state.HINDSIGHT_DATA, None)):
            for live in (False, True):
                with self.subTest(name=name, live=live):
                    self.calls.clear()
                    self.assertEqual(self.rows(name, live), {'core.workspace': 5, 'core.empty': 0})
                    source, copy = self.root / data, self.work / name
                    container = readback.POSTGRES[name][0]
                    # The archived Twenty is stopped, so even a live count copies its files as they are.
                    self.assertEqual(self.calls[0][0], ['pg_backup', container, source, copy] if live and name == 'hindsight'
                                     else ['cp', '-a', str(source), str(copy)])
                    argv, kwargs = self.calls[-1]
                    joined = ' '.join(argv)
                    for flag in ('--network none', '--cap-drop ALL', '--security-opt no-new-privileges', '--read-only'):
                        self.assertIn(flag, joined)
                    self.assertIn(image or ('live-image' if live else 'restored-image'), argv)
                    writable = [a for a in argv if a.startswith('type=bind') and not a.endswith(',readonly')]
                    self.assertEqual([a.split(',')[1] for a in writable], [f'source={copy}'])
                    self.assertEqual(kwargs['input'], readback.ROWS_SQL)

    def test_a_restore_without_its_compose_file_is_refused(self):
        with self.assertRaisesRegex(Refusal, 'compose.json'):
            self.rows('hindsight', False)

    def test_live_counting_refuses_while_a_deployment_holds_the_lock(self):
        lock = self.work / 'deploy.lock'
        with patch.object(readback.create, 'DEPLOY_LOCK', lock):
            with readback.deploy_lock(True), self.assertRaisesRegex(Refusal, 'try again later'), readback.deploy_lock(True):
                self.fail('the lock was taken twice')
            with readback.deploy_lock(True):  # released afterwards
                pass


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / 'live'
        for name, text in {'hermes/config.yaml': 'x', 'twenty/ENABLED': '', 'twenty/db.env': 'x', 'twenty/server.env': 'x',
                           'twenty/db/PG_VERSION': '16', 'twenty/redis/dump.rdb': 'REDIS',
                           'twenty/redis/appendonlydir/appendonly.aof.1.base.rdb': 'REDIS',
                           'hindsight/.pg0/instances/hindsight/data/PG_VERSION': '18',
                           'todoist/token': 'secret', 't3/work/repo/file': 'x'}.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        database(self.root / 't3/home/.t3/userdata/statev2.sqlite', 'orchestration_v2_projection_threads', 3)
        database(self.root / 'hermes/sessions', 'messages', 100)  # no .db suffix: found by its header
        self.work = self.tmp / 'work'
        self.work.mkdir()
        for target, replacement in ((readback, {'postgres_rows': fake_postgres}),
                                    (readback.create, {'require_disk_headroom': lambda *_: None})):
            patcher = patch.multiple(target, **replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def count(self, root=None, live=False):
        return readback.count(root or self.root, self.work, live)

    def test_counts_rows_by_header_and_only_what_capture_keeps(self):
        report = self.count()
        self.assertEqual(report['databases']['hermes/sessions'], {'messages': 100})
        self.assertEqual(report['databases']['postgres:twenty']['workspace_a.person'], 7)
        self.assertEqual(report['files']['hermes'], 2)  # config.yaml and the database, no -wal or -shm
        self.assertNotIn('todoist', report['files'])
        self.assertEqual(report['files']['t3'], 1)  # the work clone is rebuildable
        self.assertEqual(report['files']['twenty'], 5)  # PostgreSQL's own files are counted as rows instead
        self.assertEqual(list(self.work.iterdir()), [])

    def test_a_real_capture_and_restore_round_trip_matches_exactly(self):
        # The fixture's Hindsight directory stands in for its base backup. The archived Twenty is plain files.
        state = readback.state
        payload, restored = self.tmp / 'payload', self.tmp / 'restored/state'
        payload.mkdir()
        (self.root / 'approvals').mkdir()
        copies = {state.HINDSIGHT_DATA: self.root / state.HINDSIGHT_DATA}
        inventory = state.snapshot(self.root, payload / 'snapshot.tar.gz', pg_copies=copies)
        (payload / 'deployment.json').write_text('{"services": {}}')
        (payload / 'manifest.json').write_text(json.dumps({
            'schema_version': 2, 'state_root': str(self.root), 'files': inventory,
            'archive_sha256': state.digest(payload / 'snapshot.tar.gz'),
            'deployment_sha256': state.digest(payload / 'deployment.json')}))
        state.restore_bundle(payload, restored.parent)
        # What the restore itself adds must not count as a difference.
        self.assertTrue((restored / 'APPROVAL-RESTORE-HOLD').is_file())
        self.assertTrue((restored / 'twenty/redis/appendonlydir').is_dir())
        before, after = self.count(), self.count(restored)
        self.assertEqual(readback.compare(before, after), [])
        with closing(sqlite3.connect(restored / 'hermes/sessions')) as conn:
            conn.execute('DELETE FROM messages WHERE id = 0')
            conn.commit()
        self.assertEqual(readback.compare(before, self.count(restored)),
                         ['hermes/sessions: messages has 99 rows, expected 100'])

    def test_compare_reports_every_kind_of_loss(self):
        good = self.count()

        def changed(edit):
            report = copy.deepcopy(good)
            edit(report)
            return readback.compare(good, report)
        for edit, message in (
                (lambda r: r['databases'].pop('hermes/sessions'), 'hermes/sessions: database is missing'),
                (lambda r: r['databases']['hermes/sessions'].pop('messages'), 'messages is missing'),
                (lambda r: r['databases']['hermes/sessions'].update(extra=1), 'extra is unexpected'),
                (lambda r: r['databases'].update(other={}), 'other: database is unexpected'),
                (lambda r: r['files'].pop('hermes'), 'files in hermes: 0, expected 2'),
                (lambda r: r['databases']['postgres:twenty'].update({'core.workspace': 0}), 'Twenty workspaces'),
                (lambda r: r['databases'].pop('postgres:hindsight'), 'Hindsight banks'),
                (lambda r: r['databases'].pop('t3/home/.t3/userdata/statev2.sqlite'), 'T3 threads'),
                (lambda r: r.update(crm=False), 'CRM')):
            with self.subTest(message):
                self.assertIn(message, '\n'.join(changed(edit)))

    def test_an_empty_or_broken_source_never_passes_against_itself(self):
        report = self.count()
        report['databases']['postgres:twenty'] = {}
        self.assertTrue(any('Twenty' in p for p in readback.compare(report, report)))
        with self.assertRaisesRegex(Refusal, 'report'):
            readback.compare({}, report)

    def test_key_tables_are_matched_by_database_and_exact_name(self):
        t3 = 't3/home/.t3/userdata/statev2.sqlite'
        for database, table, name in ((t3, 'projection_threads', 'T3 threads'),
                                      (t3, 'orchestration_v2_projection_threads', 'T3 threads'),
                                      (t3, 'x_projection_threads', None), ('hermes/state.db', 'projection_threads', None),
                                      ('postgres:hindsight', 'public.banks', 'Hindsight banks'),
                                      ('postgres:twenty', 'public.banks', None),
                                      ('postgres:twenty', 'core.workspace', 'Twenty workspaces'),
                                      ('postgres:twenty', 'xcore.workspace', None)):
            with self.subTest(database=database, table=table):
                self.assertEqual(readback.key_table(database, table), name)

    def test_drift_allows_small_changes_but_never_an_emptied_or_missing_table(self):
        older, live = self.count(), dict(self.count(), live=True)
        with self.assertRaisesRegex(Refusal, 'live report first'):
            readback.compare(older, live, drift=10)
        live['databases']['hermes/sessions'].update(messages=104, new=1)
        self.assertEqual(readback.compare(live, older, drift=10), ['hermes/sessions: new is missing'])
        del live['databases']['hermes/sessions']['new']
        self.assertEqual(readback.compare(live, older, drift=10), [])
        live['databases']['hermes/sessions'].update(messages=10)  # rows deleted on the source since the capture
        self.assertEqual(readback.compare(live, older, drift=10), [])
        # A large table cannot hide a loss in a smaller one.
        live['databases']['hermes/sessions'].update(messages=100000, notes=300)
        older['databases']['hermes/sessions'].update(messages=99000, notes=200)
        self.assertEqual(readback.compare(live, older, drift=10), ['hermes/sessions: notes has 200 rows, expected 300'])
        # A few rows may lag, but not in the tables where a few rows are everything.
        live['databases']['hermes/sessions'].update(notes=5)
        older['databases']['hermes/sessions'].update(notes=1)
        self.assertEqual(readback.compare(live, older, drift=10), [])
        older['databases']['postgres:hindsight']['public.banks'] = 1
        self.assertEqual(readback.compare(live, older, drift=10), ['postgres:hindsight: public.banks has 1 rows, expected 2'])
        older['databases']['postgres:hindsight']['public.memory_units'] = 0
        self.assertIn('memory_units has 0 rows, expected 40', '\n'.join(readback.compare(live, older, drift=50)))
        older['files']['hermes'] = 1
        self.assertIn('files in hermes: 1, expected 2', '\n'.join(readback.compare(live, older, drift=10)))
        for value in ('-1', '51', 'x'):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                readback.main(['compare', 'a', 'b', '--drift-percent', value])

    def test_postgres_output_must_account_for_every_table(self):
        self.assertEqual(readback.parse_rows(PG_OUTPUT), {'core.workspace': 5, 'core.empty': 0})
        for broken in ('', PG_OUTPUT.replace('RB|core.empty|0', 'x'), PG_OUTPUT.replace('RB_TABLES|2', 'x')):
            with self.assertRaisesRegex(Refusal, 'every table'):
                readback.parse_rows(broken)

    def test_refuses_to_copy_a_running_database_or_work_inside_the_state(self):
        (self.root / 'twenty/db/postmaster.pid').write_text('1')
        with self.assertRaisesRegex(Refusal, '--live'):
            self.count()
        with self.assertRaisesRegex(Refusal, 'outside'):
            readback.count(self.root, self.root, False)
        with self.assertRaisesRegex(Refusal, 'does not exist'):
            readback.count(self.root, self.tmp / 'absent', False)

    def test_a_live_count_holds_the_deployment_lock_and_tolerates_vanishing_files(self):
        lock = self.tmp / 'deploy.lock'
        held = []

        def postgres(name, root, work, live):
            with self.assertRaisesRegex(Refusal, 'try again later'), readback.deploy_lock(True):
                self.fail('the lock was free during a live count')
            held.append((name, live))
            return fake_postgres(name)
        (self.root / readback.state.HINDSIGHT_DATA / 'postmaster.pid').write_text('1')
        paths = readback.state.durable_paths
        vanishing = lambda *args, **kwargs: [*paths(*args, **kwargs), self.root / 'hermes/gone.tmp']
        with patch.object(readback.create, 'DEPLOY_LOCK', lock), patch.object(readback, 'postgres_rows', postgres), \
                patch.object(readback.state, 'durable_paths', vanishing):
            report = self.count(live=True)
            (self.root / readback.state.HINDSIGHT_DATA / 'postmaster.pid').unlink()
            with self.assertRaisesRegex(Refusal, 'gone.tmp .*disappeared'), patch.object(readback, 'postgres_rows', fake_postgres):
                self.count()
        self.assertEqual(held, [('hindsight', True), ('twenty', True)])
        self.assertTrue(report['live'])
        self.assertEqual(report['files']['hermes'], 2)
        (self.root / 'twenty/db/postmaster.pid').write_text('1')  # a Twenty started by hand
        with patch.object(readback.create, 'DEPLOY_LOCK', lock), \
                self.assertRaisesRegex(Refusal, 'Twenty CRM must be stopped'):
            self.count(live=True)

    def test_an_old_sqlite_is_refused_instead_of_reporting_no_tables(self):
        with patch.object(readback.sqlite3, 'sqlite_version_info', (3, 36, 0)), self.assertRaisesRegex(Refusal, '3.37'):
            self.count()

    def test_a_failed_database_copy_is_never_skipped(self):
        for failure, message in ((Refusal('no headroom'), 'no headroom'),
                                 (PermissionError(), 'cannot read hermes/sessions: PermissionError'),
                                 (FileNotFoundError(), 'scratch copy disappeared')):
            for live in (False, True):
                with self.subTest(message, live=live), patch.object(readback.create, 'DEPLOY_LOCK', self.tmp / 'deploy.lock'), \
                        patch.object(readback.state, 'sqlite_backup', side_effect=failure), \
                        self.assertRaisesRegex(Refusal, message):
                    self.count(live=live)

    def test_counting_a_restored_tree_changes_nothing_in_it(self):
        def tree():
            return {path: (path.lstat().st_mtime_ns, path.lstat().st_mode, path.is_file() and path.read_bytes())
                    for path in self.root.rglob('*')}
        database = self.root / 'hermes/sessions'
        # The capture stores databases in DELETE mode. A cold capture can also hold a closed WAL database.
        for mode, header in (('WAL', b'\x02\x02'), ('DELETE', b'\x01\x01')):
            with self.subTest(mode):
                with closing(sqlite3.connect(database)) as conn:
                    conn.execute(f'PRAGMA journal_mode={mode}')
                self.assertEqual(database.read_bytes()[18:20], header)
                before = tree()
                self.count()
                self.assertEqual(tree(), before)

    def test_an_unreadable_database_stops_the_count(self):
        (self.root / 'hermes/bad.db').write_bytes(b'SQLite format 3\x00' + b'\xff' * 200)
        with patch.object(readback.state.time, 'sleep'), self.assertRaisesRegex(Refusal, 'hermes/bad.db'):
            self.count()

    def test_a_terminated_count_removes_its_copies_and_report(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        def terminated(name, root, work, live):
            (work / name).mkdir()
            os.kill(os.getpid(), signal.SIGTERM)
        out = self.tmp / 'report.json'
        with patch.object(readback, 'postgres_rows', terminated), self.assertRaises(SystemExit):
            readback.main(['count', '--root', str(self.root), '--work', str(self.work), '--out', str(out)])
        self.assertEqual((list(self.work.iterdir()), out.exists()), ([], False))

    def test_command_line_writes_a_private_report_once(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        a, b = self.tmp / 'a.json', self.tmp / 'b.json'
        run = lambda *argv: readback.main([str(v) for v in argv])
        with contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(io.StringIO()) as err:
            for out in (a, b):
                self.assertEqual(run('count', '--root', self.root, '--work', self.work, '--out', out), 0)
            self.assertEqual(os.stat(a).st_mode & 0o777, 0o600)
            self.assertEqual(run('compare', a, b), 0)
            with patch.object(readback, 'count', side_effect=AssertionError('counted before checking the report path')):
                for out in (a, self.root / 'report.json'):
                    self.assertEqual(run('count', '--root', self.root, '--work', self.work, '--out', out), 1)
            failed = self.tmp / 'failed.json'
            with patch.object(readback, 'count', side_effect=Refusal('no')):
                self.assertEqual(run('count', '--root', self.root, '--work', self.work, '--out', failed), 1)
            self.assertFalse(failed.exists())
            report = json.loads(b.read_text())
            report['databases']['hermes/sessions']['messages'] = 1
            b.write_text(json.dumps(report))
            self.assertEqual(run('compare', a, b), 1)
        self.assertIn('messages has 1 rows, expected 100', err.getvalue())
        self.assertIn('T3 threads: expected 3, restored 3', printed.getvalue())
        self.assertIn('Hermes rows: expected 100, restored 1', printed.getvalue())


if __name__ == '__main__':
    unittest.main()
