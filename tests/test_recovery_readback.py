from contextlib import closing
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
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


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / 'live'
        for name, text in {'hermes/config.yaml': 'x', 'twenty/ENABLED': '', 'twenty/db.env': 'x', 'twenty/server.env': 'x',
                           'twenty/db/PG_VERSION': '16', 'twenty/redis/dump.rdb': 'REDIS',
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
        self.assertEqual(report['files']['twenty'], 4)  # PostgreSQL's own files are counted as rows instead
        self.assertEqual(list(self.work.iterdir()), [])

    def test_a_real_capture_and_restore_round_trip_matches_exactly(self):
        # The fixture's PostgreSQL directories stand in for base backups.
        state = readback.state
        archive = self.tmp / 'snapshot.tar.gz'
        copies = {name: self.root / name for name in (state.HINDSIGHT_DATA, state.TWENTY_DATA)}
        inventory = state.snapshot(self.root, archive, pg_copies=copies)
        restored = self.tmp / 'restored/state'
        state.restore(archive, {'schema_version': 2, 'archive_sha256': state.digest(archive), 'files': inventory},
                      restored, preserve_owner=False)
        (restored / 'APPROVAL-RESTORE-HOLD').write_text('hold')  # restore_bundle adds both of these
        state.seed_redis_aof(restored / state.REDIS_DUMP)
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

    def test_drift_allows_small_changes_but_never_an_emptied_or_missing_table(self):
        older, live = self.count(), self.count()
        live['databases']['hermes/sessions'].update(messages=104, new=1)
        self.assertEqual(readback.compare(live, older, drift=10), ['hermes/sessions: new is missing'])
        del live['databases']['hermes/sessions']['new']
        self.assertEqual(readback.compare(live, older, drift=10), [])
        self.assertEqual(len(readback.compare(live, older, drift=1)), 1)
        older['databases']['postgres:hindsight']['public.memory_units'] = 0
        self.assertIn('memory_units has 0 rows, expected 40', '\n'.join(readback.compare(live, older, drift=50)))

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

    def test_an_unreadable_database_stops_the_count(self):
        (self.root / 'hermes/bad.db').write_bytes(b'SQLite format 3\x00' + b'\xff' * 200)
        with patch.object(readback.state.time, 'sleep'), self.assertRaisesRegex(Refusal, 'hermes/bad.db'):
            self.count()

    def test_command_line_writes_a_private_report_once(self):
        a, b = self.tmp / 'a.json', self.tmp / 'b.json'
        run = lambda *argv: readback.main([str(v) for v in argv])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            for out in (a, b):
                self.assertEqual(run('count', '--root', self.root, '--work', self.work, '--out', out), 0)
            self.assertEqual(os.stat(a).st_mode & 0o777, 0o600)
            self.assertEqual(run('compare', a, b), 0)
            self.assertEqual(run('count', '--root', self.root, '--work', self.work, '--out', a), 1)
            report = json.loads(b.read_text())
            report['databases']['hermes/sessions']['messages'] = 1
            b.write_text(json.dumps(report))
            self.assertEqual(run('compare', a, b), 1)
        self.assertIn('messages has 1 rows, expected 100', err.getvalue())


if __name__ == '__main__':
    unittest.main()
