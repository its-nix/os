from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class FullRecoveryTests(unittest.TestCase):
    def module(self):
        spec = importlib.util.spec_from_file_location('full_restore', ROOT / 'automation/recovery/full_restore.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_unsafe_links_and_archive_paths_refused(self):
        recovery = self.module()
        for name in ('../outside', '/absolute', 'hermes/../outside', 'hermes//bad', 'hermes/./bad'):
            with self.subTest(name=name), self.assertRaises(recovery.Refusal):
                recovery.safe_name(name)
        for name, target in [('hermes/link', '../../outside'), ('hermes/link', '/etc/passwd'),
                             ('hermes/nix/kb/.venv/bin/python', '/opt/hermes/../../etc/passwd')]:
            with self.subTest(target=target), self.assertRaises(recovery.Refusal):
                recovery.safe_link(name, target)
        recovery.safe_link('hermes/nix/kb/.venv/bin/python', '/opt/hermes/tools/python/bin/python')
        # Hermes-managed install environments link into the same pinned runtime.
        for name in ('hermes/installs/351f81cc/environments/20ce4c50/venv/bin/python',
                     'hermes/profiles/engineer/installs/ab12/environments/cd34/venv/bin/python3'):
            recovery.safe_link(name, '/opt/hermes/tools/python-3.14.9/bin/python3')
        for name, target in [('hermes/installs/x/environments/y/venv/bin/python', '/usr/bin/python3'),
                             ('hermes/installs/x/environments/y/venv/lib/evil', '/opt/hermes/tools/python'),
                             ('hermes/installs/x/environments/y/venv/bin/sub/python', '/opt/hermes/x'),
                             ('hermes/workspace/installs/x/environments/y/venv/bin/python', '/opt/hermes/x'),
                             ('paperclip/installs/x/environments/y/venv/bin/python', '/opt/hermes/x')]:
            with self.subTest(name=name, target=target), self.assertRaises(recovery.Refusal):
                recovery.safe_link(name, target)

    def test_restore_refuses_archived_link_outside_runtime(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'live'
            for name in ('hermes/config.yaml', 'paperclip/instances/default/db/PG_VERSION',
                         'paperclip/instances/default/secrets/master.key'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('x')
            link = root / 'hermes/installs/a/environments/b/venv/bin/python'
            link.parent.mkdir(parents=True)
            link.symlink_to('/opt/hermes/tools/python3')
            archive = Path(td) / 'snapshot.tar.gz'
            inventory = recovery.snapshot(root, archive)
            # Tamper: the archive+manifest now claim an escaping target.
            import tarfile
            tampered = Path(td) / 'tampered.tar.gz'
            with tarfile.open(archive) as src, tarfile.open(tampered, 'w:gz') as dst:
                for member in src.getmembers():
                    if member.issym():
                        member.linkname = '/etc/shadow'
                    dst.addfile(member, src.extractfile(member) if member.isfile() else None)
            inventory['hermes/installs/a/environments/b/venv/bin/python']['target'] = '/etc/shadow'
            manifest = {'archive_sha256': recovery.digest(tampered), 'files': inventory}
            with self.assertRaises(recovery.Refusal):
                recovery.restore(tampered, manifest, Path(td) / 'restored', preserve_owner=False)
            self.assertFalse((Path(td) / 'restored').exists())

    def test_rebuildable_t3_worktrees_and_caches_are_not_captured(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ('t3/home/.t3/userdata/state.json', 't3/home/.codex/auth.json',
                         't3/work/repo/node_modules/x/index.js', 't3/home/.cache/big.bin',
                         't3/home/.codex/tmp/arg0/codex', 't3/home/.t3/worktrees/os/t_1/venv/x'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('x')
            (root / 't3/work/repo/node_modules/.bin').mkdir()
            (root / 't3/work/repo/node_modules/.bin/tool').symlink_to('/usr/bin/env')  # would be refused
            rels = {p.relative_to(root).as_posix() for p in recovery.durable_paths(root)}
            self.assertIn('t3/home/.t3/userdata/state.json', rels)
            self.assertIn('t3/home/.codex/auth.json', rels)
            self.assertIn('t3/work', rels)
            self.assertFalse(any(r.startswith(('t3/work/', 't3/home/.cache/', 't3/home/.codex/tmp/', 't3/home/.t3/worktrees/')) for r in rels))

    def test_approval_state_is_captured_without_the_host_token(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'state'
            persisted = ('hermes/config.yaml', 'approvals/outbox/request.json', 'approvals/status/state.json',
                         'approvals/state/queue.sqlite3', 'todoist/project-id')
            for name in (*persisted, 'todoist/token'):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture')
            inventory = recovery.snapshot(root, Path(td) / 'snapshot.tar.gz')
            self.assertTrue(set(persisted).issubset(inventory))
            self.assertNotIn('todoist/token', inventory)

    def test_snapshot_without_paperclip_is_valid_but_partial_archive_is_not(self):
        recovery = self.module()
        recovery.require_state({'hermes': {'type': 'directory'}, 'hermes/config.yaml': {'type': 'file'}})
        with self.assertRaises(recovery.Refusal):
            recovery.require_state({'hermes': {'type': 'directory'}, 'hermes/config.yaml': {'type': 'file'},
                                    'paperclip': {'type': 'directory'},
                                    'paperclip/instances': {'type': 'directory'},
                                    'paperclip/instances/default': {'type': 'directory'},
                                    'paperclip/instances/default/db': {'type': 'directory'},
                                    'paperclip/instances/default/db/PG_VERSION': {'type': 'file'}})

    def test_missing_state_or_key_material_refused(self):
        recovery = self.module()
        with self.assertRaises(recovery.Refusal):
            recovery.require_state({})
        with self.assertRaises(recovery.Refusal):
            recovery.require_state({'hermes/config.yaml': {'type': 'file'},
                                    'paperclip/instances/default/db/PG_VERSION': {'type': 'file'}})

    def test_twenty_flag_database_and_keys_must_travel_together(self):
        recovery = self.module()
        base = {'hermes': {'type': 'directory'}, 'hermes/config.yaml': {'type': 'file'}, 'twenty': {'type': 'directory'},
                'twenty/db': {'type': 'directory'}}
        full = dict(base, **{'twenty/ENABLED': {'type': 'file', 'size': 0},
                             'twenty/db/PG_VERSION': {'type': 'file', 'size': 3},
                             'twenty/db.env': {'type': 'file', 'size': 90},
                             'twenty/server.env': {'type': 'file', 'size': 200}})
        recovery.require_state(full)
        recovery.require_state(base)  # CRM never enabled: nothing required
        for missing in ('twenty/db/PG_VERSION', 'twenty/db.env', 'twenty/server.env'):
            partial = {k: v for k, v in full.items() if k != missing}
            with self.assertRaises(recovery.Refusal, msg=missing):
                recovery.require_state(partial)
        with self.assertRaises(recovery.Refusal):  # empty key file
            recovery.require_state(dict(full, **{'twenty/server.env': {'type': 'file', 'size': 0}}))
        flag_only = {k: v for k, v in full.items() if k != 'twenty/db/PG_VERSION'}
        with self.assertRaises(recovery.Refusal):
            recovery.require_state(flag_only)
        for missing in ('twenty/ENABLED',):  # database and keys without the flag would restore a disabled CRM
            with self.assertRaises(recovery.Refusal, msg=missing):
                recovery.require_state({k: v for k, v in full.items() if k != missing})

    def test_retired_reviewer_is_excluded_from_new_captures(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ('reviewer/secrets/app.pem', 'reviewer/home/login', 'hermes/profiles/reviewer/role'):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture')
            for hot in (True, False):
                rels = {p.relative_to(root).as_posix() for p in recovery.durable_paths(root, hot=hot)}
                self.assertFalse(any(p == 'reviewer' or p.startswith('reviewer/') for p in rels))
                self.assertIn('hermes/profiles/reviewer/role', rels)

    def test_hindsight_codex_login_is_captured_but_its_runtime_temp_links_are_not(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'hindsight/codex').mkdir(parents=True)
            (root / 'hindsight/codex/auth.json').write_text('x')
            helper = root / 'hindsight/codex/tmp/arg0-linux/codex-arg0x'
            helper.mkdir(parents=True)
            (helper / 'apply_patch').symlink_to('/usr/local/lib/node_modules/@openai/codex/bin/codex')
            (root / 'hindsight/codex/.tmp').mkdir()
            (root / 'hindsight/codex/.tmp/y').write_text('x')
            rels = {p.relative_to(root).as_posix() for p in recovery.durable_paths(root)}
        self.assertIn('hindsight/codex/auth.json', rels)
        self.assertFalse(any(r.startswith(('hindsight/codex/tmp/', 'hindsight/codex/.tmp/')) for r in rels))

    def test_unit_has_no_container_lifecycle_hook(self):
        unit = (ROOT / 'automation/recovery/nixos-recovery.service').read_text()
        self.assertNotIn('ExecStopPost=', unit)
        for command in ('docker stop', 'docker start', 'docker restart', 'compose'):
            self.assertNotIn(command, unit)

    def test_twenty_database_redis_storage_and_env_are_captured_cold_state(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ('twenty/ENABLED', 'twenty/db.env', 'twenty/server.env', 'twenty/db/PG_VERSION',
                         'twenty/db/base/1/1259', 'twenty/db/postmaster.pid', 'twenty/redis/appendonlydir/a.aof',
                         'twenty/storage/attachment/f.bin'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('x')
            rels = {p.relative_to(root).as_posix() for p in recovery.durable_paths(root)}
            self.assertTrue({'twenty/ENABLED', 'twenty/db.env', 'twenty/server.env', 'twenty/db/PG_VERSION',
                             'twenty/db/base/1/1259', 'twenty/redis/appendonlydir/a.aof',
                             'twenty/storage/attachment/f.bin'} <= rels)
        # a live PostgreSQL pid file must never be revived on a restored host
        self.assertIn('postmaster.pid', recovery.INERT)

    def test_hot_capture_keeps_the_stopped_twenty_as_plain_files(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'live'
            for name in ('hermes/config.yaml', 'twenty/ENABLED', 'twenty/db.env', 'twenty/server.env',
                         'twenty/db/PG_VERSION', 'twenty/db/base/1/1259', 'twenty/redis/appendonlydir/a.aof',
                         'twenty/redis/temp.rdb', 'twenty/storage/attachment/f.bin'):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('x')
            # No staged base backup and no Redis dump: the archived CRM needs neither.
            inventory = recovery.snapshot(root, Path(td) / 'snapshot.tar.gz', pg_copies={})
            for name in ('twenty/db/PG_VERSION', 'twenty/db/base/1/1259', 'twenty/redis/appendonlydir/a.aof',
                         'twenty/redis/temp.rdb', 'twenty/storage/attachment/f.bin'):
                self.assertEqual('file', inventory[name]['capture_method'], name)
            manifest = {'schema_version': 2, 'files': inventory,
                        'archive_sha256': recovery.digest(Path(td) / 'snapshot.tar.gz')}
            recovery.restore(Path(td) / 'snapshot.tar.gz', manifest, Path(td) / 'restored', preserve_owner=False)
            self.assertEqual('x', (Path(td) / 'restored/twenty/redis/appendonlydir/a.aof').read_text())
            # Older images held the database as a base backup; they still restore. Elsewhere it stays invalid.
            older = dict(inventory, **{'twenty/db/PG_VERSION': dict(inventory['twenty/db/PG_VERSION'],
                                                                     capture_method='pg-basebackup')})
            recovery.restore(Path(td) / 'snapshot.tar.gz', dict(manifest, files=older), Path(td) / 'older',
                             preserve_owner=False)
            wrong = dict(inventory, **{'twenty/db.env': dict(inventory['twenty/db.env'], capture_method='pg-basebackup')})
            with self.assertRaisesRegex(recovery.Refusal, 'capture method'):
                recovery.restore(Path(td) / 'snapshot.tar.gz', dict(manifest, files=wrong), Path(td) / 'wrong')
        # A CRM snapshot without Redis data in either form is refused.
        with self.assertRaisesRegex(recovery.Refusal, 'Redis'):
            recovery.require_redis_dump({'twenty/ENABLED': {'type': 'file'}})
        recovery.require_redis_dump({'twenty/ENABLED': {'type': 'file'},
                                     recovery.REDIS_DUMP: {'type': 'file', 'size': 9}})

    def test_snapshot_refuses_to_file_copy_live_postgres(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'live'
            db = root / recovery.HINDSIGHT_DATA
            db.mkdir(parents=True)
            (db / 'PG_VERSION').write_text('18')
            with self.assertRaisesRegex(recovery.Refusal, 'requires a staged base backup'):
                recovery.snapshot(root, Path(td) / 'snapshot.tar.gz', pg_copies={})

    def test_cold_snapshot_keeps_stopped_postgres_redis_aof_and_sidecars(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'stopped'
            db = root / recovery.HINDSIGHT_DATA
            db.mkdir(parents=True)
            (db / 'PG_VERSION').write_text('18')
            aof = root / 'twenty/redis/appendonlydir'
            aof.mkdir(parents=True)
            (aof / 'appendonly.aof.manifest').write_text('file x seq 1 type b\n')
            (root / 'hermes').mkdir()
            (root / 'hermes/state.db').write_bytes(recovery.SQLITE_HEADER + b'\0' * 100)
            (root / 'hermes/state.db-wal').write_bytes(b'')
            (root / 'hermes/config.yaml').write_text('model: x\n')
            inventory = recovery.snapshot(root, Path(td) / 'snapshot.tar.gz')  # the cold creator's call
        for rel in (recovery.HINDSIGHT_DATA + '/PG_VERSION', 'twenty/redis/appendonlydir/appendonly.aof.manifest',
                    'hermes/state.db-wal'):
            self.assertIn(rel, inventory)
        self.assertEqual('file', inventory['hermes/state.db']['capture_method'])

    def test_online_backup_reads_committed_wal_while_writer_has_uncommitted_changes(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'live'
            path = root / 'hermes/extensionless'
            path.parent.mkdir(parents=True)
            (path.parent / 'config.yaml').write_text('synthetic')
            writer_code = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA journal_mode=WAL')
db.execute('PRAGMA wal_autocheckpoint=0')
db.execute('CREATE TABLE entries (value TEXT)')
db.execute("INSERT INTO entries VALUES ('committed')")
db.commit()
db.execute("INSERT INTO entries VALUES ('uncommitted')")
print('writing', flush=True)
sys.stdin.read()
"""
            with subprocess.Popen([sys.executable, '-c', writer_code, str(path)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as writer:
                try:
                    self.assertEqual('writing', writer.stdout.readline().strip())
                    archive = Path(td) / 'snapshot.tar.gz'
                    inventory = recovery.snapshot(root, archive, pg_copies={})
                    manifest = {'schema_version': 2, 'archive_sha256': recovery.digest(archive), 'files': inventory}
                    self.assertEqual('sqlite-backup', inventory['hermes/extensionless']['capture_method'])
                    self.assertFalse(any(name.endswith(('-wal', '-shm')) for name in inventory))
                    restored = Path(td) / 'restored'
                    recovery.restore(archive, manifest, restored, preserve_owner=False)
                    with closing(sqlite3.connect(restored / 'hermes/extensionless')) as conn:
                        self.assertEqual([('committed',)], conn.execute('SELECT value FROM entries').fetchall())
                    self.assertIsNone(writer.poll())
                finally:
                    writer.stdin.close()
                    writer.wait(timeout=5)

    def test_checkpointed_wal_backup_opens_read_only_without_creating_sidecars(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'live'
            path = root / 'hermes/db'
            path.parent.mkdir(parents=True)
            (path.parent / 'config.yaml').write_text('synthetic')
            with closing(sqlite3.connect(path)) as conn:
                conn.execute('PRAGMA journal_mode=WAL')
                conn.execute('CREATE TABLE entries (value TEXT)')
            before = set(path.parent.iterdir())
            self.assertEqual({'db', 'config.yaml'}, {p.name for p in before})
            with patch.object(recovery.sqlite3, 'connect', wraps=sqlite3.connect) as opened:
                inventory = recovery.snapshot(root, Path(td) / 'snapshot.tar.gz', pg_copies={})
            uri = path.resolve().as_uri() + '?mode=ro&immutable=1'
            opened.assert_any_call(uri, uri=True, timeout=1)
            self.assertEqual(before, set(path.parent.iterdir()))
            self.assertEqual('sqlite-backup', inventory['hermes/db']['capture_method'])

    def test_read_only_failure_retries_then_refuses_instead_of_file_copy(self):
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'live'
            path = root / 'hermes/db'
            path.parent.mkdir(parents=True)
            (path.parent / 'config.yaml').write_text('synthetic')
            with closing(sqlite3.connect(path)) as conn:
                conn.execute('CREATE TABLE entries (value TEXT)')
            with patch.object(recovery.time, 'sleep'), \
                    patch.object(recovery.sqlite3, 'connect', side_effect=sqlite3.OperationalError) as opened:
                with self.assertRaisesRegex(recovery.Refusal, 'read-only online backup failed after retries'):
                    recovery.snapshot(root, Path(td) / 'snapshot.tar.gz', pg_copies={})
            self.assertEqual(3, opened.call_count)
            self.assertEqual({'db', 'config.yaml'}, {p.name for p in path.parent.iterdir()})

    def test_legacy_bundle_restores_without_capture_methods(self):
        import tarfile
        recovery = self.module()
        with tempfile.TemporaryDirectory() as td:
            payload = Path(td) / 'bundle'
            payload.mkdir()
            hermes = Path(td) / 'hermes'
            hermes.mkdir()
            config = hermes / 'config.yaml'
            config.write_text('model: legacy')
            archive = payload / 'snapshot.tar.gz'
            with tarfile.open(archive, 'w:gz') as tf:
                tf.add(hermes, arcname='hermes')
            files = {}
            for path in (hermes, config):
                info = path.stat()
                entry = dict(mode=info.st_mode & 0o777, uid=info.st_uid, gid=info.st_gid)
                if path.is_file():
                    entry.update(type='file', size=info.st_size, sha256=recovery.digest(path))
                else:
                    entry.update(type='directory')
                files[path.relative_to(td).as_posix()] = entry
            deployment = payload / 'deployment.json'
            deployment.write_text('{"services":{}}')
            manifest = dict(schema_version=1, files=files, archive_sha256=recovery.digest(archive),
                            deployment_sha256=recovery.digest(deployment))
            (payload / 'manifest.json').write_text(json.dumps(manifest))
            restored = Path(td) / 'restored'
            recovery.restore_bundle(payload, restored)
            self.assertEqual('model: legacy', (restored / 'state/hermes/config.yaml').read_text())

    def test_complete_restore_preserves_learning_and_controller_state(self):
        path = ROOT / 'automation/recovery/full_restore.py'
        self.assertTrue(path.exists(), 'Full-system recovery implementation is missing')
        spec = importlib.util.spec_from_file_location('full_restore', path)
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'live'
            for name, content in {
                'hermes/config.yaml': 'model: example',
                'hermes/memories/MEMORY.md': 'durable learned context',
                'hermes/profiles/engineer/skills/learned/SKILL.md': '# Learned procedure',
                'paperclip/instances/default/db/PG_VERSION': '18',
                'paperclip/instances/default/secrets/master.key': 'synthetic-key',
                'paperclip/instances/default/locks/directory-merge/' + 'a' * 64 + '.lock.sqlite': '',
                't3/home/.t3/userdata/server-owner.sqlite': '',
                'knowledge/company/START-HERE.md': '# Company knowledge',
            }.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            managed = root / 'hermes/installs/351f81cc/environments/20ce4c50/venv/bin/python'
            managed.parent.mkdir(parents=True)
            managed.symlink_to('/opt/hermes/tools/python-3.14.9/bin/python3')
            with closing(sqlite3.connect(root / 'hermes/state.db')) as conn:
                conn.execute('CREATE TABLE memories (body TEXT)')
                conn.execute('INSERT INTO memories VALUES (?)', ('learned result',))
                conn.commit()
            archive = Path(td) / 'snapshot.tar.gz'
            inventory = recovery.snapshot(root, archive)
            manifest = {'archive_sha256': recovery.digest(archive), 'files': inventory}
            restored = Path(td) / 'restored'
            legacy = {name: {k: v for k, v in record.items() if k != 'capture_method'}
                      for name, record in inventory.items()}
            recovery.restore(archive, dict(manifest, schema_version=1, files=legacy), restored, preserve_owner=False)
            recovery.restore(archive, dict(manifest, schema_version=2), Path(td) / 'v2', preserve_owner=False)
            with self.assertRaisesRegex(recovery.Refusal, 'manifest version'):
                recovery.restore(archive, dict(manifest, schema_version=3), Path(td) / 'unknown', preserve_owner=False)
            self.assertEqual('durable learned context', (restored / 'hermes/memories/MEMORY.md').read_text())
            self.assertEqual('synthetic-key', (restored / 'paperclip/instances/default/secrets/master.key').read_text())
            lock = restored / 'paperclip/instances/default/locks/directory-merge' / ('a' * 64 + '.lock.sqlite')
            self.assertEqual(0, lock.stat().st_size)
            self.assertEqual(0, (restored / 't3/home/.t3/userdata/server-owner.sqlite').stat().st_size)
            with closing(sqlite3.connect(restored / 'hermes/state.db')) as conn:
                self.assertEqual([('learned result',)], conn.execute('SELECT body FROM memories').fetchall())
            self.assertTrue((restored / 'hermes/profiles/engineer/skills/learned/SKILL.md').is_file())
            self.assertEqual('/opt/hermes/tools/python-3.14.9/bin/python3',
                             os.readlink(restored / 'hermes/installs/351f81cc/environments/20ce4c50/venv/bin/python'))
            with self.assertRaises(recovery.Refusal):
                recovery.restore(archive, manifest, restored, preserve_owner=False)
            # Both outer corruption and an internally inconsistent inventory must fail.
            bad_manifest = dict(manifest, archive_sha256='0' * 64)
            with self.assertRaises(recovery.Refusal):
                recovery.restore(archive, bad_manifest, Path(td) / 'bad-hash', preserve_owner=False)
            inventory['hermes/memories/MEMORY.md']['sha256'] = '0' * 64
            with self.assertRaises(recovery.Refusal):
                recovery.restore(archive, manifest, Path(td) / 'bad-file', preserve_owner=False)
            del inventory['hermes/memories/MEMORY.md']
            with self.assertRaises(recovery.Refusal):
                recovery.restore(archive, manifest, Path(td) / 'bad-coverage', preserve_owner=False)


class SidecarTests(unittest.TestCase):
    def test_only_sqlite_sidecars_are_dropped(self):
        recovery = FullRecoveryTests.module(self)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'hermes').mkdir()
            (root / 'hermes/state.db').write_bytes(recovery.SQLITE_HEADER + b'\0' * 100)
            (root / 'hermes/state.db-wal').write_bytes(b'live wal')
            (root / 'hermes/notes').write_text('plain text, not sqlite')
            (root / 'hermes/notes-journal').write_text('a journal the founder wrote')
            rels = {p.relative_to(root).as_posix() for p in recovery.durable_paths(root, hot=True)}
        self.assertIn('hermes/state.db', rels)
        self.assertNotIn('hermes/state.db-wal', rels)
        self.assertIn('hermes/notes-journal', rels)

    def test_sidecar_probe_keeps_files_of_empty_fifo_and_symlinked_bases(self):
        recovery = FullRecoveryTests.module(self)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'notes').write_bytes(b'')  # empty, not SQLite
            (root / 'notes-journal').write_text('founder text')
            os.mkfifo(root / 'pipe')  # a FIFO base must never block the scan
            (root / 'pipe-wal').write_text('x')
            (root / 'real.db').write_bytes(recovery.SQLITE_HEADER + b'\0' * 100)
            (root / 'link').symlink_to(root / 'real.db')
            (root / 'link-wal').write_text('x')
            (root / 'empty.db').write_bytes(b'')
            (root / 'empty.db-wal').write_bytes(b'\x37\x7f\x06\x82' + b'\0' * 28)  # real WAL header
            for name, dropped in (('notes-journal', False), ('pipe-wal', False), ('link-wal', False),
                                  ('empty.db-wal', True)):
                with self.subTest(name=name):
                    self.assertEqual(dropped, recovery.sqlite_sidecar(root / name))
