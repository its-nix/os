from contextlib import closing
import sqlite3
import importlib.util
import io
import json
from pathlib import Path
import os
import re
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class PublicationTests(unittest.TestCase):
    def module(self):
        spec = importlib.util.spec_from_file_location('full_create', ROOT / 'automation/recovery/full_create.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_create_repository_supplies_required_namespace_and_private_flag(self):
        module = self.module()
        class Hub:
            username = 'example'
            created = None
            def request(self, method, path, body=None):
                if method == 'POST':
                    self.created = body
                    return {}
                if self.created is None:
                    raise module.Refusal('Docker Hub request failed (HTTP 404)')
                return {'is_private': True}
        hub = Hub()
        module.create_private('docker.io/example/nixos-recovery', hub)
        self.assertEqual('example', hub.created['namespace'])
        self.assertIs(True, hub.created['is_private'])

    def test_database_probe_attaches_sql_stdin_without_network(self):
        module = self.module()
        with patch.object(module, 'run', return_value='NIXOS_RECOVERY_DB_OK') as run:
            module.postgres_check('example@sha256:abc', Path('/scratch/state'))
        argv = run.call_args.args[0]
        self.assertIn('--interactive', argv)
        self.assertEqual('none', argv[argv.index('--network') + 1])
        self.assertIn('SELECT', run.call_args.kwargs['input'])

    def test_frozen_paperclip_db_is_opened_once_then_skipped_until_bytes_change(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as td:
            restored = Path(td) / 'state'
            db = restored / 'paperclip/instances/default/db'
            db.mkdir(parents=True)
            (db / 'PG_VERSION').write_text('17\n')
            validated = Path(td) / 'paperclip-validated.json'
            with patch.object(module, 'postgres_check') as check:
                self.assertTrue(module.paperclip_check('img@sha256:a', restored, validated))
                self.assertFalse(module.paperclip_check('img@sha256:a', restored, validated))
                self.assertEqual(1, check.call_count)
                (db / 'PG_VERSION').write_text('18\n')
                self.assertTrue(module.paperclip_check('img@sha256:a', restored, validated))
                self.assertTrue(module.paperclip_check('img@sha256:b', restored, validated))
                self.assertTrue(module.paperclip_check('img@sha256:b', restored))  # no record: always
                self.assertEqual(4, check.call_count)

    def test_failed_paperclip_check_records_nothing(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as td:
            restored = Path(td) / 'state'
            (restored / 'paperclip').mkdir(parents=True)
            validated = Path(td) / 'paperclip-validated.json'
            with patch.object(module, 'postgres_check', side_effect=module.Refusal('bad')):
                with self.assertRaises(module.Refusal):
                    module.paperclip_check('img@sha256:a', restored, validated)
            self.assertFalse(validated.exists())

    def test_public_destination_failure_preserves_previous_success_and_never_captures(self):
        module = self.module()
        class Hub:
            username = 'example'
            def request(self, *args):
                return {'is_private': False}
        with tempfile.TemporaryDirectory() as td:
            root, status = Path(td) / 'live', Path(td) / 'receipts'
            root.mkdir(); status.mkdir()
            previous = status / 'last-success.json'
            previous.write_text('{"status":"published","manifest_digest":"previous"}')
            args = SimpleNamespace(root=root, status=status, publish=True, create_repository=False,
                                   image='docker.io/example/nixos-recovery')
            with patch.object(module, 'Hub', return_value=Hub()), patch.object(module, 'capture_lock') as capture, patch.object(module.subprocess, 'run', return_value=SimpleNamespace(returncode=0)):
                with self.assertRaises(module.Refusal):
                    module.build(args)
            capture.assert_not_called()
            self.assertEqual('previous', module.json.loads(previous.read_text())['manifest_digest'])
            self.assertEqual('failed', module.json.loads((status / 'last-attempt.json').read_text())['status'])
            # Authored refusal text is recorded so failures are diagnosable without logs.
            self.assertEqual('Recovery repository must exist and be explicitly private',
                             module.json.loads((status / 'last-attempt.json').read_text())['reason'])

    def test_public_repository_refuses_before_push(self):
        path = ROOT / 'automation/recovery/full_create.py'
        self.assertTrue(path.exists(), 'Daily full-state publisher is missing')
        spec = importlib.util.spec_from_file_location('full_create', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        calls = []
        def api(method, path, body=None):
            calls.append((method, path))
            return {'is_private': False}
        with self.assertRaises(module.Refusal):
            module.require_private('docker.io/example/nixos-recovery', api)
        self.assertEqual(1, len(calls))


class DiagnosticsTests(unittest.TestCase):
    def test_failed_command_names_only_program_and_subcommand(self):
        spec = importlib.util.spec_from_file_location('full_create', ROOT / 'automation/recovery/full_create.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with patch.object(module.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout='secret-output')):
            with self.assertRaises(module.Refusal) as caught:
                module.run(['docker', 'push', 'docker.io/acct/private:tag'])
        self.assertIn('docker push', str(caught.exception))
        self.assertNotIn('acct', str(caught.exception))
        self.assertNotIn('secret-output', str(caught.exception))


class CrmRecoveryTests(unittest.TestCase):
    def test_crm_containers_join_capture_only_when_enabled(self):
        spec = importlib.util.spec_from_file_location('full_create', ROOT / 'automation/recovery/full_create.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(module.CONTAINERS, module.containers(root))
            (root / 'twenty').mkdir()
            (root / 'twenty/ENABLED').write_text('')
            names = module.containers(root)
            self.assertEqual(module.CONTAINERS + module.CRM_CONTAINERS, names)


class CaptureTests(unittest.TestCase):
    def module(self):
        spec = importlib.util.spec_from_file_location('full_create', ROOT / 'automation/recovery/full_create.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def backup_tar(output, extra=None):
        with tarfile.open(fileobj=output, mode='w') as tf:
            for name, data in [('PG_VERSION', b'16\n'), ('backup_label', b'label'), ('tablespace_map', b''),
                               ('pg_wal', None), ('./pg_wal/archive_status', None),
                               ('pg_wal/' + '0' * 24, b'wal')]:
                member = tarfile.TarInfo(name)
                member.uid = member.gid = 123  # tar owner must never replace the live PGDATA owner
                member.mode = 0o700 if data is None else 0o600
                if data is None:
                    member.type = tarfile.DIRTYPE
                    tf.addfile(member)
                else:
                    member.size = len(data)
                    tf.addfile(member, io.BytesIO(data))
            if extra is not None:
                tf.addfile(extra)

    def test_pg_backup_rejects_unsafe_tar(self):
        module = self.module()
        for bad in ('../outside', 'tablespace_map', 'another/link'):
            with self.subTest(member=bad), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                tar = io.BytesIO()
                self.backup_tar(tar, tarfile.TarInfo(bad))
                tar.seek(0)
                with self.assertRaises(module.Refusal):
                    module.unpack_pg_backup(tar, root / 'new', root.stat())
                self.assertEqual([], list(root.iterdir()))

    def test_capture_refuses_disabled_crm_active_paperclip_and_low_disk(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for active, used, reason in [
                ('nixos-paperclip', 20, 'Paperclip'),
                ('nixos-twenty-db', 20, 'CRM.*disabled'),
                (None, 90, 'disk'),
            ]:
                with self.subTest(reason=reason), patch.object(module, 'running', side_effect=lambda name: name == active), \
                        patch.object(module, 'disk_used_percent', return_value=used), patch.object(module, 'run') as run:
                    with self.assertRaisesRegex(module.Refusal, reason):
                        with module.capture_lock(root, root, root / 'lock'):
                            self.fail('capture should be refused')
                    run.assert_not_called()

    def test_capture_refuses_when_a_core_service_is_stopped(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            def inspect(argv, **kwargs):
                return 'exited' if argv[-1] == 'nixos-t3' else 'running'
            with patch.object(module, 'running', return_value=False), \
                    patch.object(module, 'disk_used_percent', return_value=20), \
                    patch.object(module, 'run', side_effect=inspect):
                with self.assertRaisesRegex(module.Refusal, 'must be running'):
                    with module.capture_lock(root, root, root / 'lock'):
                        self.fail('capture should be refused')

    def test_approval_worker_cannot_run_while_capture_holds_the_lock(self):
        # The worker is the only writer of the approval status dir and queue database; holding its
        # lock for the whole capture makes those stores one consistent recovery point.
        module = self.module()
        unit = (ROOT / 'scripts/approval/nixos-approval.service').read_text()
        self.assertIn(f'flock -n -E 0 {module.DEPLOY_LOCK} /usr/bin/python3 -IB /opt/nix-clean-source/scripts/approval/worker.py', unit)
        source = (ROOT / 'automation/recovery/full_create.py').read_text()
        lock_body, snapshot_call = source.index('with capture_lock(root, work):'), source.index('state.snapshot(')
        self.assertLess(lock_body, snapshot_call)
        self.assertGreater(source.index('require_disk_headroom(work)\n            manifest'), snapshot_call)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(module, 'running', return_value=False), \
                    patch.object(module, 'disk_used_percent', return_value=20), \
                    patch.object(module, 'run', return_value='running'):
                with module.capture_lock(root, root, root / 'lock'), (root / 'lock').open('a') as worker:
                    with self.assertRaises(BlockingIOError):
                        module.fcntl.flock(worker, module.fcntl.LOCK_EX | module.fcntl.LOCK_NB)

    def test_capture_refuses_without_a_fresh_redis_dump_file(self):
        module = self.module()
        for age in (None, 2 * module.state.MAX_REDIS_DUMP_AGE):
            with self.subTest(age=age), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                (root / 'twenty/redis').mkdir(parents=True)
                (root / 'twenty/ENABLED').write_text('')
                if age:  # a recent LASTSAVE (e.g. after a restart) must not vouch for an old file
                    dump = root / 'twenty/redis/dump.rdb'
                    dump.write_text('old')
                    os.utime(dump, (module.time.time() - age,) * 2)
                with patch.object(module, 'running', return_value=False), \
                        patch.object(module, 'disk_used_percent', return_value=20), \
                        patch.object(module, 'run', return_value='running'), \
                        patch.object(module, 'refresh_redis_dump', return_value=int(module.time.time())):
                    with self.assertRaisesRegex(module.Refusal, 'fresh RDB'):
                        with module.capture_lock(root, root, root / 'lock'):
                            self.fail('capture should be refused')

    def test_dump_can_age_out_after_passing_preflight(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'live'
            dump = root / module.state.REDIS_DUMP
            dump.parent.mkdir(parents=True)
            dump.write_bytes(b'dump')
            (root / 'twenty/ENABLED').touch()
            with patch.object(module, 'running', return_value=False), \
                    patch.object(module, 'disk_used_percent', return_value=20), \
                    patch.object(module, 'run', return_value='running'), \
                    patch.object(module, 'refresh_redis_dump'):
                with module.capture_lock(root, root, Path(td) / 'lock'):
                    later = dump.stat().st_mtime + module.state.MAX_REDIS_DUMP_AGE + 1
                    with patch.object(module.state.time, 'time', return_value=later), \
                            self.assertRaisesRegex(module.Refusal, 'fresh RDB save at capture'):
                        module.state.snapshot(root, Path(td) / 'snapshot.tar.gz', pg_copies={})

    def test_failed_bgsave_reports_the_old_save_time(self):
        module = self.module()
        def redis(argv, **kwargs):
            if argv[-1] == 'BGSAVE':
                raise module.Refusal('bgsave failed')
            return '100'
        with patch.object(module, 'run', side_effect=redis):
            self.assertEqual(100, module.refresh_redis_dump())

    def test_hindsight_helper_puts_bundled_pg0_libraries_on_the_loader_path(self):
        module = self.module()
        self.assertIn("os.environ['LD_LIBRARY_PATH']", module.HINDSIGHT_PG)
        self.assertIn("install / 'lib'", module.HINDSIGHT_PG)
        self.assertLess(module.HINDSIGHT_PG.index('LD_LIBRARY_PATH'), module.HINDSIGHT_PG.index('os.execv'))

    def test_twenty_probe_image_is_the_deployed_database_image(self):
        module = self.module()
        self.assertIn(module.TWENTY_DB_IMAGE, (ROOT / 'deploy/compose.yaml').read_text())

    def test_base_backup_uses_a_fast_checkpoint(self):
        self.assertIn("'--checkpoint=fast'", (ROOT / 'automation/recovery/full_create.py').read_text())

    def test_disk_percent_matches_df_and_accounts_for_projected_write(self):
        module = self.module()
        stats = SimpleNamespace(f_blocks=1000, f_bfree=150, f_bavail=100, f_frsize=4096)
        with patch.object(module.os, 'statvfs', return_value=stats):
            self.assertEqual(90, module.disk_used_percent())
            self.assertEqual(95, module.disk_used_percent(extra=50 * 4096))

    def test_hot_build_restores_basebackups_and_redis_without_lifecycle_commands(self):
        module = self.module()
        calls = []

        def command(argv, **kwargs):
            calls.append(argv)
            if argv[0] == 'git':
                return 'test-revision'
            if argv[:2] == ['docker', 'inspect']:
                return 'running'
            if argv[3:] == ['redis-cli', 'LASTSAVE']:
                return str(int(module.time.time()) + len(calls))  # advances after BGSAVE
            return ''

        def subprocess_run(argv, **kwargs):
            calls.append(argv)
            if argv[:2] == ['docker', 'exec']:
                with (Path(td) / 'lock').open('a') as other_lock:
                    with self.assertRaises(BlockingIOError):
                        module.fcntl.flock(other_lock, module.fcntl.LOCK_EX | module.fcntl.LOCK_NB)
                self.backup_tar(kwargs['stdout'])
            return SimpleNamespace(returncode=0)

        with tempfile.TemporaryDirectory() as td:
            root, status = Path(td) / 'live', Path(td) / 'status'
            for name, content in {
                'hermes/config.yaml': 'synthetic',
                'versions.json': '{}', 'source-revision': 'test-revision',
                'twenty/ENABLED': '', 'twenty/db.env': 'synthetic', 'twenty/server.env': 'synthetic',
                'twenty/db/PG_VERSION': 'live', 'twenty/db/live-only': 'must not be captured',
                module.state.HINDSIGHT_DATA + '/PG_VERSION': 'live',
                'twenty/redis/appendonlydir/live.aof': 'must not be captured',
                'twenty/redis/dump.rdb': 'synthetic RDB', 'twenty/storage/attachment': 'file',
            }.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            writer = sqlite3.connect(root / 'hermes/state.db')
            self.addCleanup(writer.close)
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('CREATE TABLE events (id INTEGER)')
            writer.execute('INSERT INTO events VALUES (42)')
            writer.commit()
            self.assertGreater((root / 'hermes/state.db-wal').stat().st_size, 0)
            (root / 'twenty/db').chmod(0o700)
            model = {'services': {'hindsight': {'image': 'example-image'},
                                  'twenty-redis': {'image': 'example-redis'}}}
            args = SimpleNamespace(root=root, status=status, publish=False)
            with patch.object(module, 'DEPLOY_LOCK', Path(td) / 'lock'), \
                    patch.object(module, 'run', side_effect=command), \
                    patch.object(module, 'disk_used_percent', return_value=20), \
                    patch.object(module, 'deployment_model', return_value=model), \
                    patch.object(module.subprocess, 'run', side_effect=subprocess_run), \
                    patch.object(module, 'twenty_db_check') as twenty, \
                    patch.object(module, 'hindsight_db_check') as hindsight, \
                    patch.object(module, 'make_image') as image:
                def check_payload(tag, payload, versions):
                    manifest = json.loads((payload / 'manifest.json').read_text())
                    restored = Path(td) / 'restored'
                    module.state.restore_bundle(payload, restored)
                    rows = manifest['files']
                    self.assertEqual(2, manifest['schema_version'])
                    self.assertEqual('sqlite-backup', rows['hermes/state.db']['capture_method'])
                    self.assertNotIn('hermes/state.db-wal', rows)
                    self.assertNotIn('hermes/state.db-shm', rows)
                    with closing(sqlite3.connect(restored / 'state/hermes/state.db')) as db:
                        self.assertEqual([(42,)], db.execute('SELECT id FROM events').fetchall())
                    self.assertEqual('pg-basebackup', rows['twenty/db/PG_VERSION']['capture_method'])
                    self.assertEqual('pg-basebackup', rows[module.state.HINDSIGHT_DATA]['capture_method'])
                    self.assertEqual('file', rows['twenty/storage/attachment']['capture_method'])
                    self.assertNotIn('twenty/db/live-only', rows)
                    self.assertNotIn('twenty/redis/appendonlydir/live.aof', rows)
                    db = restored / 'state/twenty/db'
                    self.assertEqual('16\n', (db / 'PG_VERSION').read_text())
                    self.assertEqual(b'wal', (db / 'pg_wal' / ('0' * 24)).read_bytes())
                    self.assertEqual(0o700, db.stat().st_mode & 0o777)
                    self.assertEqual(0o600, (db / 'PG_VERSION').stat().st_mode & 0o777)
                    self.assertEqual((root / 'twenty/db').stat().st_uid, (db / 'PG_VERSION').stat().st_uid)
                    aof = restored / 'state/twenty/redis/appendonlydir'
                    self.assertEqual('synthetic RDB', (aof / 'appendonly.aof.1.base.rdb').read_text())
                image.side_effect = check_payload
                module.build(args)
            twenty.assert_called_once()
            hindsight.assert_called_once()
            self.assertEqual('verified_local', json.loads((status / 'last-attempt.json').read_text())['status'])
        execs = [argv for argv in calls if argv[:2] == ['docker', 'exec']]
        redis = [argv for argv in execs if argv[2] == 'nixos-twenty-redis']
        self.assertTrue(all(argv[3:] in (['redis-cli', 'LASTSAVE'], ['redis-cli', 'BGSAVE']) for argv in redis))
        backups = [argv for argv in execs if argv not in redis]
        self.assertEqual({'nixos-hindsight', 'nixos-twenty-db'}, {argv[4] for argv in backups})
        for argv in backups:
            self.assertIn('--wal-method=fetch', argv)
            self.assertIn('--no-password', argv)
        self.assertFalse(any(argv[0] == 'docker' and (argv[1] in ('stop', 'restart', 'start')
                             or (argv[1] == 'compose' and 'up' in argv)) for argv in calls))

    def test_twenty_worker_launches_node_directly_under_docker_init(self):
        compose = (ROOT / 'deploy/compose.yaml').read_text()
        worker = compose.split('\n  twenty-worker:', 1)[1].split('\nnetworks:', 1)[0]
        self.assertIn('\n    init: true\n', worker)
        self.assertIn('\n    command: [node, dist/queue-worker/queue-worker]\n', worker)

class NixKitOverrideTests(unittest.TestCase):
    def module(self):
        spec = importlib.util.spec_from_file_location('full_create', ROOT / 'automation/recovery/full_create.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_deployment_override_is_layered_exactly_like_the_deploy_does(self):
        module = self.module()
        deploy = (ROOT / 'scripts/deploy-os.py').read_text()
        self.assertIn("'--file', str(source / 'deploy/compose.yaml'), '--file', str(state / 'packs.compose.json')", deploy)
        with tempfile.TemporaryDirectory() as td:
            root, source = Path(td) / 'root', Path('/release')
            root.mkdir()
            with self.assertRaisesRegex(module.Refusal, 'override'):
                module.compose_files(root, source)
            (root / 'packs.compose.json').write_text('{}')
            self.assertEqual(['-f', '/release/deploy/compose.yaml', '-f', str(root / 'packs.compose.json')],
                             module.compose_files(root, source))

    def test_model_uses_the_override_so_skill_mounts_are_not_lost_or_refused(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'root'
            root.mkdir()
            (root / 'packs.compose.json').write_text('{}')
            source = Path(td) / 'src'
            (source / 'deploy/t3').mkdir(parents=True)
            (source / 'deploy/t3/Dockerfile').write_text('FROM x\n')
            calls = []
            def command(argv, **kwargs):
                calls.append(argv)
                if argv[:3] == ['docker', 'compose', '-f'] and 'config' in argv:
                    services = {}
                    for name in ['hermes', 't3', 'reviewer', 'hindsight']:
                        extra = [{'type': 'bind', 'source': str(root / 'pack-releases/k/skill'), 'target': '/skills/skill', 'read_only': True}] if name == 'hermes' else []
                        services[name] = {'container_name': 'nixos-' + name, 'image': 'img',
                                          'volumes': [{'type': 'bind', 'source': str(root / name), 'target': '/data'}] + extra}
                    return json.dumps({'services': services})
                name = argv[2].removeprefix('nixos-')
                mounts = [{'Type': 'bind', 'Source': str(root / name), 'Destination': '/data', 'RW': True}]
                if name == 'hermes':
                    mounts.append({'Type': 'bind', 'Source': str(root / 'pack-releases/k/skill'), 'Destination': '/skills/skill', 'RW': False})
                return json.dumps([{'Config': {'Image': 'img', 'Env': []}, 'Mounts': mounts}])
            with patch.object(module, 'run', side_effect=command), patch.object(module, 'crm_enabled', return_value=False):
                module.deployment_model(root, {'hermes': {'image': 'img'}}, source)
            compose = next(c for c in calls if c[:2] == ['docker', 'compose'])
            self.assertIn(str(root / 'packs.compose.json'), compose)
            calls.clear()
            (root / 'packs.compose.json').unlink()
            with patch.object(module, 'run', side_effect=command):
                with self.assertRaisesRegex(module.Refusal, 'override'):
                    module.deployment_model(root, {'hermes': {'image': 'img'}}, source)
            self.assertFalse([c for c in calls if c[:2] == ['docker', 'compose']])

class RecoveryUnitTests(unittest.TestCase):
    def test_failed_backups_have_bounded_retries(self):
        unit = (ROOT / 'automation/recovery/nixos-recovery.service').read_text()
        self.assertNotIn('StartLimitIntervalSec=0', unit)
        burst = int(unit.split('StartLimitBurst=')[1].split()[0])
        window = unit.split('StartLimitIntervalSec=')[1].split()[0]
        retry = unit.split('RestartSec=')[1].split()[0]
        self.assertEqual(('2h', '15min', 3), (window, retry, burst))
        # The burst (first run + retries) fits in the window, and the window is far shorter than
        # the 24h timer period, so the next daily run is never rejected by the rate limiter.
        self.assertLess((burst - 1) * 15, 120)
        self.assertLess(120, 24 * 60)

    def test_unexpected_exception_text_is_never_recorded(self):
        spec = importlib.util.spec_from_file_location('full_create', ROOT / 'automation/recovery/full_create.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as td:
            root, status = Path(td) / 'live', Path(td) / 'receipts'
            root.mkdir(); status.mkdir()
            args = SimpleNamespace(root=root, status=status, publish=True, create_repository=False,
                                   image='docker.io/example/nixos-recovery')
            with patch.object(module, 'Hub', side_effect=OSError('secret-bearing detail')), \
                    patch.object(module.subprocess, 'run', return_value=SimpleNamespace(returncode=0)):
                with self.assertRaises(OSError):
                    module.build(args)
            attempt = module.json.loads((status / 'last-attempt.json').read_text())
            self.assertEqual('failed', attempt['status'])
            self.assertNotIn('reason', attempt)


class CrmCoverageTests(unittest.TestCase):
    def module(self):
        spec = importlib.util.spec_from_file_location('full_create', ROOT / 'automation/recovery/full_create.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_twenty_worker_has_enough_memory_to_stay_running(self):
        # A worker restarting every ~30s (Node heap OOM at 768m) makes "all services running" a coin
        # flip, so the nightly capture would refuse at random.
        compose = (ROOT / 'deploy/compose.yaml').read_text()
        limit = lambda name: int(re.search(r'mem_limit: (\d+)m', compose.split(f'  {name}:', 1)[1]).group(1))
        self.assertGreaterEqual(limit('twenty-worker'), 1024)

    def test_twenty_probe_requires_the_migrated_core_schema(self):
        module = self.module()
        with patch.object(module, 'run', return_value='1: case = "NIXOS_TWENTY_DB_EMPTY"') as run:
            with self.assertRaises(module.Refusal):
                module.twenty_db_check('img@sha256:a', Path('/scratch/state'))
        self.assertIn("schema_name = 'core'", run.call_args.kwargs['input'])
        self.assertEqual('none', run.call_args.args[0][run.call_args.args[0].index('--network') + 1])
        with patch.object(module, 'run', return_value='1: case = "NIXOS_TWENTY_DB_OK"'):
            module.twenty_db_check('img@sha256:a', Path('/scratch/state'))

    def test_deployment_model_cross_checks_crm_images_and_mounts_when_enabled(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'root'
            (root / 'twenty').mkdir(parents=True)
            (root / 'twenty/ENABLED').write_text('')
            (root / 'packs.compose.json').write_text('{}')
            services = {}
            for name in ['hermes', 't3', 'reviewer', 'hindsight'] + module.CRM_SERVICES:
                services[name] = {'container_name': 'nixos-' + name, 'image': f'img-{name}',
                                  'volumes': [{'type': 'bind', 'source': str(root / name), 'target': '/data'}]}
            inspected = []
            def command(argv, **kwargs):
                if argv[:2] == ['docker', 'compose']:
                    return json.dumps({'services': services})
                name = argv[2].removeprefix('nixos-')
                inspected.append(name)
                return json.dumps([{'Config': {'Image': f'img-{name}', 'Env': ['A=1']},
                                    'Mounts': [{'Type': 'bind', 'Source': str(root / name), 'Destination': '/data', 'RW': True}]}])
            versions = {'hermes': {'image': 'img-hermes'}}
            (Path(td) / 'src/deploy/t3').mkdir(parents=True)
            (Path(td) / 'src/deploy/t3/Dockerfile').write_text('FROM x\n')
            with patch.object(module, 'run', side_effect=command):
                model = module.deployment_model(root, versions, Path(td) / 'src')
            self.assertEqual(['hermes', 't3', 'reviewer', 'hindsight'] + module.CRM_SERVICES, inspected)
            self.assertEqual({'A': '1'}, model['services']['twenty-db']['environment'])
            # a CRM container running another image, or with an unexpected mount, is refused
            def wrong_image(argv, **kwargs):
                out = command(argv, **kwargs)
                if argv[:3] == ['docker', 'inspect', 'nixos-twenty-db']:
                    return out.replace('img-twenty-db', 'img-other')
                return out
            with patch.object(module, 'run', side_effect=wrong_image):
                with self.assertRaisesRegex(module.Refusal, 'image pins'):
                    module.deployment_model(root, versions, Path(td) / 'src')
            def extra_mount(argv, **kwargs):
                out = command(argv, **kwargs)
                if argv[:3] == ['docker', 'inspect', 'nixos-twenty-server']:
                    row = json.loads(out)
                    row[0]['Mounts'].append({'Type': 'volume', 'Name': 'anon', 'Source': '/var/lib/docker/v', 'Destination': '/x', 'RW': True})
                    return json.dumps(row)
                return out
            with patch.object(module, 'run', side_effect=extra_mount):
                with self.assertRaisesRegex(module.Refusal, 'mounts differ'):
                    module.deployment_model(root, versions, Path(td) / 'src')
            # CRM disabled: only the core services are inspected
            (root / 'twenty/ENABLED').unlink()
            inspected.clear()
            with patch.object(module, 'run', side_effect=command):
                module.deployment_model(root, versions, Path(td) / 'src')
            self.assertEqual(['hermes', 't3', 'reviewer', 'hindsight'], inspected)
