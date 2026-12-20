from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('deployment', ROOT / 'scripts/deploy-os.py')
deployment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deployment)
deployment.T3_UID, deployment.T3_GID = os.getuid(), os.getgid()
deployment.ROOT_UID, deployment.ROOT_GID = os.getuid(), os.getgid()  # Tests run unprivileged.
deployment.HINDSIGHT_UID, deployment.HINDSIGHT_GID = os.getuid(), os.getgid()


_real_apply = deployment.apply


def apply(*args, **kwargs):
    kwargs.setdefault('units', lambda source, run: False)
    kwargs.setdefault('retire_drive', lambda state, run: None)
    kwargs.setdefault('login', lambda source: None)
    with patch.object(deployment, 'container_health', return_value={}):
        return _real_apply(*args, **kwargs)


def tree(path):
    """Every entry below path with its bytes and metadata, to prove that nothing changed."""
    rows = {}
    for entry in sorted(path.rglob('*')):
        info = entry.lstat()
        rows[entry.relative_to(path).as_posix()] = (info.st_mode, info.st_mtime_ns, info.st_ino,
                                                    entry.read_bytes() if entry.is_file() else None)
    return rows


class DeploymentTests(unittest.TestCase):
    def prepare_state(self, td):
        state = Path(td) / 'state'
        (state / 'paperclip').mkdir(parents=True)
        (state / 'paperclip/memory.md').write_text('Learning must survive failed deployment')
        (state / 'versions.json').write_text((ROOT / 'deploy/versions.json').read_text())
        (state / 'installed-inputs.json').write_text(json.dumps(deployment.native_inputs(ROOT)))
        return state

    def healthy_runner(self, calls):
        def healthy(argv, input=None):
            calls.append(argv)
            if argv[:3] == ['docker', 'image', 'ls']:
                return 'sha256:present'
            if argv[:2] == ['docker', 'inspect']:
                name = argv[-1].removeprefix('nixos-')
                if name == 't3':
                    return 'nixos-t3:' + deployment.t3_build_tag(ROOT) + ' healthy'
                if name == 'hindsight':
                    return deployment.HINDSIGHT_IMAGE + ' healthy'
                raise AssertionError('unexpected readback of ' + name)
            if argv == ['ss', '-lntH']:
                return '\n'.join('LISTEN 0 128 127.0.0.1:' + port + ' 0.0.0.0:*'
                                 for port in ('18642', '13100', '3773', '18888'))
            return ''
        return healthy

    def test_deploy_refreshes_the_brain_once_with_an_argument_list(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            calls = []
            healthy = self.healthy_runner(calls)
            seen = []

            def runner(argv, input=None):
                if argv[-1] == 'refresh':  # by now the healthy receipt must already be on disk
                    seen.append(json.loads((state / 'deployment.json').read_text())['status'])
                return healthy(argv, input)

            apply('d' * 40, ROOT, state, Path(td) / 'current', run=runner)
            self.assertEqual(['healthy'], seen)
            self.assertEqual('refresh', calls[-1][-1])  # after every read-back, the listener check and the receipt
            refreshes = [c for c in calls if c[-1] == 'refresh']
            self.assertEqual([['timeout', '120'] + deployment.BRAIN_REFRESH], refreshes)
            self.assertEqual(['docker', 'exec', 'nixos-t3', 'node', '/var/lib/t3/.nix/brain/bin/brain', 'refresh'],
                             refreshes[0][2:])
            self.assertEqual('healthy', json.loads((state / 'deployment.json').read_text())['status'])

    def test_a_failing_brain_refresh_never_fails_the_deploy(self):
        for failure in (subprocess.CalledProcessError(1, deployment.BRAIN_REFRESH), OSError('no docker'),
                        subprocess.CalledProcessError(124, deployment.BRAIN_REFRESH)):
            with self.subTest(failure=type(failure).__name__), tempfile.TemporaryDirectory() as td:
                state = self.prepare_state(td)
                calls = []
                healthy = self.healthy_runner(calls)

                def runner(argv, input=None, failure=failure, healthy=healthy):
                    if argv[-1] == 'refresh':
                        raise failure
                    return healthy(argv, input)

                apply('e' * 40, ROOT, state, Path(td) / 'current', run=runner)
                receipt = json.loads((state / 'deployment.json').read_text())
                self.assertEqual(('healthy', 'e' * 40), (receipt['status'], receipt['revision']))

    def test_no_brain_refresh_when_the_deploy_fails(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            calls = []

            def unhealthy(argv, input=None):
                calls.append(argv)
                if 'up' in argv:
                    raise subprocess.CalledProcessError(1, ['docker', 'compose', 'up'])
                return ''

            with self.assertRaises(subprocess.CalledProcessError):
                apply('f' * 40, ROOT, state, Path(td) / 'current', run=unhealthy)
            self.assertFalse([c for c in calls if c[-1] == 'refresh'])

    def test_failed_rollout_preserves_native_state_and_successful_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            memory = state / 'paperclip/memory.md'
            receipt = state / 'deployment.json'
            receipt.write_text('{"revision":"previous-good-revision"}\n')
            previous = receipt.read_bytes()

            def unhealthy(argv, input=None):
                if 'up' in argv:
                    raise subprocess.CalledProcessError(1, ['docker', 'compose', 'up'])
                return ''

            with self.assertRaises(subprocess.CalledProcessError):
                apply('a' * 40, ROOT, state, Path(td) / 'current', run=unhealthy)
            self.assertEqual(previous, receipt.read_bytes())
            self.assertEqual('Learning must survive failed deployment', memory.read_text())
            self.assertEqual('failed', json.loads((state / 'deployment-attempt.json').read_text())['status'])

    def test_success_records_only_after_native_readback_and_preserves_state(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            calls = []
            current = Path(td) / 'current'
            apply('b' * 40, ROOT, state, current, run=self.healthy_runner(calls))
            receipt = json.loads((state / 'deployment.json').read_text())
            self.assertEqual('b' * 40, receipt['revision'])
            self.assertEqual('healthy', receipt['status'])
            self.assertEqual({'t3': 'nixos-t3:' + deployment.t3_build_tag(ROOT)}, receipt['images'])
            self.assertEqual(json.loads((ROOT / 'deploy/versions.json').read_text()),
                             json.loads((state / 'versions.json').read_text()))
            self.assertEqual(ROOT, current.resolve())
            self.assertFalse(any('down' in call or '--volumes' in call or '--remove-orphans' in call for call in calls))

    def test_leftover_hermes_state_is_never_read_or_written(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            (state / 'hermes').mkdir()  # until it is deleted by hand after this deploy
            (state / 'hermes/state.db').write_bytes(b'final Hermes state')
            before = tree(state / 'hermes')
            calls = []
            apply('b' * 40, ROOT, state, Path(td) / 'current', run=self.healthy_runner(calls))
            self.assertEqual(before, tree(state / 'hermes'))  # nothing deleted, moved, added or rewritten
            self.assertFalse([c for c in calls if any('hermes' in str(arg) for arg in c)])
            self.assertEqual(['t3', 'hindsight'],
                             [c[-1].removeprefix('nixos-') for c in calls if c[:2] == ['docker', 'inspect']])
        compose = (ROOT / 'deploy/compose.yaml').read_text()
        self.assertNotIn('hermes:', compose)
        self.assertNotIn('}/hermes', compose)

    def test_retired_twenty_is_never_started_and_its_state_is_never_touched(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            (state / 'twenty/db').mkdir(parents=True)
            (state / 'twenty/ENABLED').write_text('needed by a venture')  # an old flag no longer starts it
            (state / 'twenty/db/PG_VERSION').write_text('16')
            before = tree(state / 'twenty')
            calls = []
            apply('1' * 40, ROOT, state, Path(td) / 'current', run=self.healthy_runner(calls))
            self.assertEqual(before, tree(state / 'twenty'))
            self.assertFalse(any('--profile' in c for c in calls))
            self.assertFalse([c for c in calls if c[:2] == ['docker', 'inspect'] and 'twenty' in c[-1]])
        compose = (ROOT / 'deploy/compose.yaml').read_text()
        self.assertNotIn('twenty', compose)
        self.assertNotIn('crm', compose.split('networks:\n  coding:')[1])

    def test_retired_containers_are_stopped_never_removed(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            (state / 'paperclip/archived.db').write_text('history')
            calls = []
            runner = self.healthy_runner(calls)
            def with_leftovers(argv, input=None):
                if argv[:2] == ['docker', 'ps']:
                    calls.append(argv)
                    self.assertEqual(['docker', 'ps', '--format', '{{.Names}}', '--filter', 'name=^nixos-'], argv)
                    return 'nixos-t3\nnixos-twenty-db\nnixos-paperclip\nnixos-twenty-worker'
                return runner(argv)
            apply('6' * 40, ROOT, state, Path(td) / 'current', run=with_leftovers)
            stops = [c[-1] for c in calls if c[:2] == ['docker', 'stop']]
            # Apps drain before their datastores stop.
            self.assertEqual(['nixos-twenty-worker', 'nixos-twenty-db', 'nixos-paperclip'], stops)
            self.assertFalse(any(c[:2] == ['docker', 'rm'] or 'down' in c for c in calls))
            self.assertEqual('history', (state / 'paperclip/archived.db').read_text())
        self.assertNotIn('paperclip:', (ROOT / 'deploy/compose.yaml').read_text())

    def test_changed_native_inputs_refuse_before_running_commands(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            (state / 'installed-inputs.json').write_text('{}')
            (state / 'deployment-attempt.json').write_text('{"status":"healthy","revision":"previous"}')
            calls = []
            with self.assertRaisesRegex(ValueError, 'Native inputs changed'):
                apply('c' * 40, ROOT, state, Path(td) / 'current', run=calls.append)
            self.assertEqual([], calls)
            self.assertFalse((state / 'deployment.json').exists())
            attempt = json.loads((state / 'deployment-attempt.json').read_text())
            self.assertEqual('failed', attempt['status'])
            self.assertEqual('c' * 40, attempt['revision'])

    def test_interrupted_source_pointer_can_be_reconciled(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            current = Path(td) / 'current'
            current.with_name('current.next').symlink_to('/abandoned/release')
            apply('d' * 40, ROOT, state, current, run=self.healthy_runner([]))
            self.assertEqual(ROOT, current.resolve())
            self.assertFalse(current.with_name('current.next').is_symlink())
            self.assertEqual('healthy', json.loads((state / 'deployment-attempt.json').read_text())['status'])

    def test_t3_is_built_pinned_and_isolated(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            calls = []
            apply('f' * 40, ROOT, state, Path(td) / 'current', run=self.healthy_runner(calls))
            self.assertTrue((state / 't3/home').is_dir() and (state / 't3/work').is_dir())
            self.assertIn(['docker', 'image', 'ls', '--quiet', 'nixos-t3:' + deployment.t3_build_tag(ROOT)], calls)
            self.assertFalse(any('build' in c for c in calls))  # tag present: never rebuilt
            self.assertFalse(any(c[:2] == ['docker', 'restart'] for c in calls))
        compose = (ROOT / 'deploy/compose.yaml').read_text()
        t3 = compose.split('  t3:', 1)[1]
        self.assertIn('127.0.0.1:3773:3773', t3)
        self.assertIn('cap_drop: [ALL]', t3)
        self.assertNotIn('docker.sock', compose)
        self.assertNotIn('network_mode: host', compose)
        self.assertNotIn('\n    build:', t3)  # a per-release build context would recreate T3 every deploy
        self.assertNotIn('/hermes', t3.split('networks:\n  coding')[0])

    def test_pack_volumes_give_t3_its_missing_core_skills_and_the_release_read_only(self):
        names = json.loads((ROOT / 'deploy/packs/packs.json').read_text())['packs']['core']
        core = Path('/pack-releases/k')
        volumes = deployment.pack_volumes(core, ['grilling'], names)
        self.assertEqual(['t3'], list(volumes))
        self.assertEqual(['/var/lib/t3/.agents/skills/grilling', '/opt/nixkit'],
                         [v['target'] for v in volumes['t3']['volumes']])
        self.assertTrue(all(v['read_only'] and v['type'] == 'bind' for v in volumes['t3']['volumes']))
        for wrong in (['not-core'], 'grilling', [1]):
            with self.assertRaises(ValueError):
                deployment.pack_volumes(core, wrong, names)

    def test_missing_t3_image_is_built_from_the_release(self):
        calls = []
        def runner(argv, input=None):
            calls.append(argv)
            return ''  # tag absent
        deployment.ensure_t3_image(ROOT, runner)
        self.assertEqual(['docker', 'build', '--tag', 'nixos-t3:' + deployment.t3_build_tag(ROOT),
                          str(ROOT / 'deploy/t3')], calls[-1])
        def daemon_down(argv, input=None):
            raise subprocess.CalledProcessError(1, argv)
        with self.assertRaises(subprocess.CalledProcessError):
            deployment.ensure_t3_image(ROOT, daemon_down)

    def test_t3_state_paths_must_be_plain_directories(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            (state / 't3').symlink_to(td)
            with self.assertRaisesRegex(ValueError, 'T3 state path'):
                apply('a' * 40, ROOT, state, Path(td) / 'current', run=self.healthy_runner([]))

    def test_workflow_inputs_are_synced_in_place_and_keep_one_key(self):
        with tempfile.TemporaryDirectory() as td, patch.object(deployment.os, 'chown'):
            state, source = Path(td) / 'state', Path(td) / 'source'
            state.mkdir()
            reviewed = source / 'deploy/t3/workflows'
            (reviewed / 'lib').mkdir(parents=True)
            (reviewed / 'a.ts').write_text('one')
            (reviewed / 'lib/helper.ts').write_text('help')
            deployment.ensure_t3_workflow_inputs(source, state)
            target, key = state / 't3-workflows', state / 't3-hook/github-key'
            inode, first = target.stat().st_ino, key.read_text()
            self.assertRegex(first, r'^[0-9a-f]{64}\n$')
            self.assertEqual(0o400, key.stat().st_mode & 0o777)
            (reviewed / 'a.ts').write_text('two')
            (reviewed / 'lib/helper.ts').unlink()
            deployment.ensure_t3_workflow_inputs(source, state)
            self.assertEqual('two', (target / 'a.ts').read_text())
            self.assertFalse((target / 'lib/helper.ts').exists())
            self.assertEqual(inode, target.stat().st_ino)  # a replaced directory would leave T3 on the old mount
            self.assertEqual(first, key.read_text())
            # Wrong modes and links left by hand are repaired; a link in the reviewed source is refused.
            (target / 'a.ts').chmod(0o600)
            (target / 'stray.ts').symlink_to(key)
            deployment.os.chown.reset_mock()
            deployment.ensure_t3_workflow_inputs(source, state)
            self.assertEqual(0o644, (target / 'a.ts').stat().st_mode & 0o777)
            self.assertFalse((target / 'stray.ts').is_symlink())
            deployment.os.chown.assert_called_once_with(key, deployment.T3_UID, deployment.T3_GID)
            (reviewed / 'link.ts').symlink_to(key)
            with self.assertRaisesRegex(ValueError, 'must not contain links'):
                deployment.ensure_t3_workflow_inputs(source, state)
            (reviewed / 'link.ts').unlink()
            key.chmod(0o600)
            key.write_text('short')
            with self.assertRaisesRegex(ValueError, 'webhook key'):
                deployment.ensure_t3_workflow_inputs(source, state)
            key.unlink()
            (state / 't3-hook').rmdir()
            (state / 't3-hook').symlink_to(td)
            with self.assertRaises(ValueError):
                deployment.ensure_t3_workflow_inputs(source, state)

    def test_versions_manifest_matches_t3_dockerfile_pins(self):
        versions = json.loads((ROOT / 'deploy/versions.json').read_text())['t3']
        dockerfile = (ROOT / 'deploy/t3/Dockerfile').read_text()
        self.assertIn('ARG T3_VERSION=' + versions['version'], dockerfile)
        self.assertIn('ARG T3_SHA256=' + versions['sha256'], dockerfile)
        names = {'claude-code': 'CLAUDE_CODE', 'codex': 'CODEX', 'opencode': 'OPENCODE',
                 'antigravity-cli': 'AGY', 'grok': 'GROK', 'gh': 'GH'}
        for key, arg in names.items():
            self.assertIn(f'ARG {arg}_VERSION={versions["harnesses"][key]}', dockerfile)

    def test_installed_recovery_units_follow_the_reviewed_release(self):
        with tempfile.TemporaryDirectory() as td:
            units = Path(td) / 'units'
            units.mkdir()
            calls = []
            self.assertFalse(deployment.sync_recovery_units(ROOT, calls.append, units))  # not adopted: untouched
            self.assertEqual([], list(units.iterdir()))
            (units / 'nixos-recovery.service').write_text('old hook without t3')
            self.assertTrue(deployment.sync_recovery_units(ROOT, calls.append, units))
            self.assertEqual((ROOT / 'automation/recovery/nixos-recovery.service').read_text(),
                             (units / 'nixos-recovery.service').read_text())
            self.assertEqual([['systemctl', 'daemon-reload']], calls)
            self.assertFalse((units / 'nixos-recovery.timer').exists())

    def test_deploy_retires_the_drive_bridge_and_removes_the_empty_vault_once(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            current = Path(td) / 'current'
            vault = state / 'vault'
            for name in ('Workspace', 'Policies (from Git)'):
                (vault / name).mkdir(parents=True)
            bin_dir, unit_dir, sudoers_dir = [Path(td) / name for name in ('bin', 'units', 'sudoers')]
            for directory in (bin_dir, unit_dir, sudoers_dir):
                directory.mkdir()
            timer, service = unit_dir / 'nix-drive.timer', unit_dir / 'nix-drive.service'
            artifacts = (timer, service, bin_dir / 'nix-drive', sudoers_dir / 'nix-drive-login')
            for path in artifacts:
                path.touch()

            commands = []
            healthy = self.healthy_runner([])

            def run(argv, input=None):
                if argv[0] == 'systemctl':
                    commands.append(argv)
                    installed = argv[-1] != 'daemon-reload'
                    self.assertEqual(installed, timer.exists())
                    self.assertEqual(installed, service.exists())
                return healthy(argv)

            def retire_drive(state, run):
                deployment.retire_drive_bridge(state, run, bin_dir=bin_dir, unit_dir=unit_dir,
                                               sudoers_dir=sudoers_dir)

            for revision in ('a' * 40, 'b' * 40):
                apply(revision, ROOT, state, current, run=run, retire_drive=retire_drive)
                self.assertFalse(any(path.exists() for path in artifacts))
                self.assertFalse(vault.exists())
            self.assertEqual([
                ['systemctl', 'disable', '--now', timer.name],
                ['systemctl', 'stop', service.name],
                ['systemctl', 'daemon-reload'],
            ], commands)

    def test_drive_bridge_retirement_preserves_files_and_does_not_follow_vault_links(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / 'vault'
            (vault / 'Workspace').mkdir(parents=True)
            note = vault / 'Workspace/note.md'
            note.write_text('keep this')
            destination = root / 'elsewhere'
            (destination / 'Workspace').mkdir(parents=True)
            (vault / 'Policies (from Git)').symlink_to(destination, target_is_directory=True)
            linked = root / 'symlink-test'
            linked.mkdir()
            (linked / 'vault').symlink_to(destination, target_is_directory=True)

            calls = []
            for state in (root, linked):
                deployment.retire_drive_bridge(state, calls.append, bin_dir=root, unit_dir=root, sudoers_dir=root)
            self.assertEqual('keep this', note.read_text())
            self.assertTrue((vault / 'Policies (from Git)').is_symlink())
            self.assertTrue((destination / 'Workspace').is_dir())
            self.assertEqual([], calls)

    def test_health_publication_refuses_a_linked_directory_and_never_fails_deploy(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            outside = Path(td) / 'outside'
            outside.mkdir()
            (state / 'health').symlink_to(outside)
            with patch.object(deployment, 'container_health', return_value={}):
                deployment.publish_health(state, {'status': 'healthy', 'revision': 'r'})  # no exception
            self.assertEqual([], list(outside.iterdir()))
            (state / 'health').unlink()
            (state / 'health').mkdir()
            with patch.object(deployment, 'container_health', return_value={}), \
                    patch.object(deployment, '_root_write', side_effect=OSError('read-only')):
                deployment.publish_health(state, {'status': 'healthy', 'revision': 'r'})  # no exception
            unit = (ROOT / 'scripts/approval/nixos-approval.service').read_text()
            self.assertIn(' -/srv/nix-clean/health\n', unit)  # the timer refreshes this copy too
            self.assertNotIn('/srv/nix-clean/hermes', unit)

    def test_health_refresh_publishes_only_operational_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            state = self.prepare_state(td)
            (state / 'health').mkdir()
            compose = (ROOT / 'deploy/compose.yaml').read_text()
            self.assertCountEqual(deployment.HEALTH_SERVICES, [
                line.split('nixos-', 1)[1] for line in compose.splitlines()
                if line.startswith('    container_name: nixos-')
            ])
            now = datetime.now(timezone.utc)
            stamp = now.isoformat()
            auth_home = state / 't3/home'
            generation = 'a' * 64
            core = state / 'pack-releases' / generation
            core.mkdir(parents=True)
            for path, content in {
                state / 'deployment.json': json.dumps({'revision': 'b' * 40, 'completed_at': stamp}),
                state / 'deployment-attempt.json': json.dumps({'revision': 'c' * 40, 'status': 'failed'}),
                state / 'recovery/last-success.json': json.dumps({'completed_at': stamp}),
                state / 'recovery/last-attempt.json': json.dumps({'status': 'published'}),
                state / 'approvals/state/last-success.json': json.dumps({'completed_at': stamp}),
                state / 'packs.compose.json': json.dumps({'services': {'t3': {'volumes': [
                    {'source': str(core), 'target': '/opt/nixkit'}
                ]}}}),
                state / 'builder-pat-expiry': '2030-01-02\n',
                auth_home / '.codex/auth.json': 'private-marker',
                auth_home / '.t3/userdata/providers/antigravity/instance/antigravity-acp/acp_token.json':
                    'private-marker',
            }.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            docker = subprocess.CompletedProcess([], 1, '/nixos-t3 exited unhealthy\n')
            with patch.object(deployment.subprocess, 'run', return_value=docker) as inspect:
                deployment.publish_health(state, recovery=state / 'recovery', pat_expiry=state / 'builder-pat-expiry')
                inspect.assert_called_once()
                self.assertEqual(['nixos-t3', 'nixos-hindsight'],
                                 inspect.call_args.args[0][5:])
            output = (state / 'health/health.json').read_text()
            self.assertNotIn('private-marker', output)
            self.assertNotIn(str(core), output)
            snapshot = json.loads(output)
            self.assertEqual({'t3': 'exited', 'hindsight': 'unavailable'}, snapshot['containers'])
            self.assertEqual(stamp, snapshot['backup_last_success'])
            self.assertEqual(stamp, snapshot['approval_worker_last_success'])
            self.assertEqual('failed', snapshot['deploy_attempt_status'])
            self.assertEqual('b' * 40, snapshot['deployed_revision'])
            self.assertEqual({'claude': False, 'codex': True, 'opencode': False, 'grok': False,
                              'antigravity': True}, snapshot['t3_provider_auth'])
            self.assertEqual(generation, snapshot['pack_sync']['generation'])
            self.assertEqual('2030-01-02', snapshot['builder_pat_expires_on'])

    def test_approval_unit_refreshes_health_even_without_credentials(self):
        unit = (ROOT / 'scripts/approval/nixos-approval.service').read_text()
        self.assertNotIn('ExecCondition=', unit)  # a skipped unit would never run ExecStopPost
        start = next(line for line in unit.splitlines() if line.startswith('ExecStart='))
        self.assertIn('/srv/nix-clean/todoist/token', start)
        self.assertIn('|| exit 0', start)
        self.assertIn('--refresh-health', next(line for line in unit.splitlines() if line.startswith('ExecStopPost=')))

    def test_launcher_rejects_shell_commands_refs_and_malformed_hashes(self):
        for value in ('main', 'a' * 39, 'a' * 41, 'a' * 40 + '; id', '--help', '$(id)'):
            with self.subTest(value=value):
                result = subprocess.run(['sh', str(ROOT / 'scripts/deploy-os.sh'), value],
                                        capture_output=True, text=True)
                self.assertNotEqual(0, result.returncode)



class DriveCredentialIsolationTests(unittest.TestCase):
    def test_no_deployed_service_can_reach_the_drive_credential(self):
        import re
        compose = (ROOT / 'deploy/compose.yaml').read_text()
        self.assertEqual(['t3', 'hindsight'], re.findall(r'^  ([\w-]+):\n', compose.split('\nnetworks:\n')[0], re.M))
        for service in ('t3', 'hindsight'):
            section = re.search(rf'^  {service}:\n(.*?)(?=^  [\w-]+:|\Z)', compose, re.M | re.S)[1]
            mounts = re.findall(r'^        source: (.+)$', section, re.M)
            self.assertTrue(mounts, service)
            for source in mounts:
                self.assertRegex(source, r'^\$\{NIX_CLEAN_ROOT:[^}]+\}/[\w(]')
                path = Path(source.split('}/', 1)[1])
                self.assertNotIn('..', path.parts)
                self.assertNotEqual(path.parts[0], 'hermes', service + ' must not mount Hermes state (Drive credential)')
                self.assertNotEqual(path.parts[0], 'drive', service + ' must not mount the legacy Drive bridge state')
            for forbidden in ('docker.sock', '.config/gws', 'GOOGLE_WORKSPACE_CLI', 'rclone.conf'):
                self.assertNotIn(forbidden, section, service)


if __name__ == '__main__':
    unittest.main()
