import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'skills/venture-factory/scripts/venture.py'
FOUNDER = '1' * 18
VENTURE_CHANNEL = '2' * 18
LNX_CHANNEL = '3' * 18
OTHER_USER = '4' * 18

# Stateful fake of the Hermes 0.23.0 CLI surface used by the scaffolder (formats observed live).
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, uuid
from pathlib import Path
home = Path(os.environ['HERMES_HOME']); a = sys.argv[1:]
log = home / 'calls.log'; log.parent.mkdir(parents=True, exist_ok=True)
with log.open('a') as f: f.write(json.dumps(a) + '\n')
profile = None
if a[:1] == ['-p']: profile, a = a[1], a[2:]
pdir = home / 'profiles' / profile if profile else home
boards = home / 'boards.json'
def load(p, d): return json.loads(p.read_text()) if p.exists() else d
if a[:1] == ['config'] and profile == 'default':
    config = home / 'config.json'
    values = load(config, {})
    key = a[2]
    if a[1] == 'set':
        values[key] = json.loads(a[3]); config.write_text(json.dumps(values)); sys.exit(0)
    if key not in values:
        print(f'Config key not set: {key}', file=sys.stderr); sys.exit(1)
    print(json.dumps(values[key])); sys.exit(0)
if a[:2] == ['profile', 'create']:
    d = home / 'profiles' / a[2]
    if d.exists(): print('exists', file=sys.stderr); sys.exit(1)
    d.mkdir(parents=True); (d / 'SOUL.md').write_text('stock soul'); sys.exit(0)
if a[:3] == ['kanban', 'boards', 'list']:
    print(json.dumps(load(boards, [{'slug': 'default', 'archived': False}]))); sys.exit(0)
if a[:3] == ['kanban', 'boards', 'create']:
    b = load(boards, [{'slug': 'default', 'archived': False}]); b.append({'slug': a[3], 'archived': False})
    boards.write_text(json.dumps(b)); sys.exit(0)
if a[:2] == ['kanban', '--board'] and a[3] == 'create':
    t = load(home / 'tasks.json', {}); key = a[a.index('--idempotency-key') + 1]
    t.setdefault(key, {'id': 't_' + uuid.uuid4().hex[:8], 'title': a[4], 'board': a[2],
                       'assignee': a[a.index('--assignee') + 1]})
    (home / 'tasks.json').write_text(json.dumps(t)); print(json.dumps(t[key])); sys.exit(0)
if a[:1] == ['cron']:
    store = pdir / 'cron' / 'jobs.json'; store.parent.mkdir(parents=True, exist_ok=True)
    data = load(store, {'jobs': []})
    if '--script' in a and a[a.index('--script') + 1] and not (pdir / 'scripts' / a[a.index('--script') + 1]).is_file():  # real cron refuses these
        print('Script file not found', file=sys.stderr); sys.exit(1)
    if a[1] == 'create':
        paused = '--paused' in a
        data['jobs'].append({'id': uuid.uuid4().hex[:12], 'name': a[a.index('--name') + 1], 'enabled': True,
                             'state': 'paused' if paused else 'scheduled', 'paused_at': 'x' if paused else None,
                             'skills': [a[i + 1] for i, v in enumerate(a) if v == '--skill'],
                             'script': a[a.index('--script') + 1] if '--script' in a else None})
    elif a[1] == 'edit':
        for j in data['jobs']:
            if j['id'] == a[2]:
                j['script'] = a[a.index('--script') + 1] or None  # an empty value clears the gate
    elif a[1] in ('pause', 'resume'):
        for j in data['jobs']:
            if j['id'] == a[2]:
                j['state'] = 'paused' if a[1] == 'pause' else 'scheduled'
                j['paused_at'] = 'x' if a[1] == 'pause' else None
    store.write_text(json.dumps(data)); sys.exit(0)
print('unexpected', a, file=sys.stderr); sys.exit(2)
'''


class VentureFactoryTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.home = Path(self.td.name) / 'home'
        self.home.mkdir()
        fake = Path(self.td.name) / 'hermes'
        fake.write_text(FAKE)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.env = patch_env({'HERMES_BIN': str(fake), 'GWS_BIN': str(Path(self.td.name) / 'no-gws')})
        self.env.__enter__()
        spec = importlib.util.spec_from_file_location('venture', TOOL)
        self.v = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.v)

    def tearDown(self):
        self.env.__exit__(None, None, None)
        self.td.cleanup()

    def call(self, *argv):
        return self.v.main(['--home', str(self.home), *argv])

    def create(self, vid='acme', *extra):
        prd, gtm = Path(self.td.name) / 'PRD.md', Path(self.td.name) / 'GTM.md'
        prd.write_text('# PRD\nMetric: 5 paying shops in 30 days.')
        gtm.write_text('# GTM\nChannel: direct visits.')
        return self.call('create', '--id', vid, '--name', 'Acme Widgets', '--mission',
                         'Validate that 5 shops will pay for widget restocking', '--approval-ref',
                         'founder decision 2026-11-23', '--prd', str(prd), '--gtm', str(gtm), *extra)

    def calls(self):
        log = self.home / 'calls.log'
        return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []

    def jobs(self, vid='acme'):
        return json.loads((self.home / f'profiles/{vid}/cron/jobs.json').read_text())['jobs']

    def manifest(self, vid='acme'):
        return json.loads((self.home / f'ventures/{vid}/manifest.json').read_text())

    def test_create_scaffolds_lead_board_loops_and_mission_generically(self):
        self.assertEqual(0, self.create())
        m = self.manifest()
        self.assertEqual(('incubating', 'acme', 'acme'), (m['lifecycle'], m['lead_profile'], m['board']))
        self.assertIn('core', m['packs'])
        self.assertEqual('venture-acme', m['memory']['bank'])
        self.assertFalse(m['integrations']['crm']['enabled'])
        self.assertEqual({'channel': None, 'status': 'unbound'}, m['integrations']['discord'])
        soul = (self.home / 'profiles/acme/SOUL.md').read_text()
        self.assertIn('Acme Widgets', soul)
        self.assertIn('Founder-gated', soul)
        self.assertTrue((self.home / 'ventures/acme/CHARTER.md').is_file())
        self.assertEqual({'acme-outcome', 'acme-distill'}, {j['name'] for j in self.jobs()})
        self.assertTrue(all(j['state'] == 'scheduled' and j['skills'] == ['venture-lead'] for j in self.jobs()))
        self.assertTrue(m['first_task'].startswith('t_'))

    def test_loops_carry_an_idle_gate_and_the_distillation_rule_and_existing_jobs_get_the_gate(self):
        self.assertEqual(0, self.create())
        self.assertEqual({'acme-outcome': 'nix-gates/gate-outcome.py', 'acme-distill': 'nix-gates/gate-distill.py'},
                         {j['name']: j['script'] for j in self.jobs()})
        self.assertFalse(any(c[:2] == ['-p', 'acme'] and c[2:4] == ['cron', 'edit'] for c in self.calls()))
        collector = (ROOT / 'skills/company-ops/scripts/collect_evidence.py').read_text()
        for name in ('gate-outcome.py', 'gate-distill.py'):  # installed before the jobs that name them
            gate = self.home / 'profiles/acme/scripts/nix-gates' / name
            self.assertEqual((collector, 0o755), (gate.read_text(), gate.stat().st_mode & 0o777))
        distill = next(c for c in self.calls() if 'acme-distill' in c)
        prompt = distill[distill.index('create') + 2]
        for needle in ('Deterministic-first', 'script, CI check, lint or API constraint', 'Never auto-apply',
                       'never edit the tests or metric'):
            self.assertIn(needle, prompt)
        store = self.home / 'profiles/acme/cron/jobs.json'
        data = json.loads(store.read_text())
        for job in data['jobs']:  # earlier releases used the shared directory or had no gate
            job['script'] = 'nix-os/gate-outcome.py' if job['name'].endswith('outcome') else None
        store.write_text(json.dumps(data))
        self.assertEqual(0, self.create())  # rerun reconciles exactly the script field
        edits = [c for c in self.calls() if c[2:4] == ['cron', 'edit']]
        self.assertEqual(2, len(edits))
        self.assertTrue(all(c[5] == '--script' and len(c) == 7 for c in edits))
        self.assertEqual(['nix-gates/gate-outcome.py', 'nix-gates/gate-distill.py'], sorted(j['script'] for j in self.jobs())[::-1])
        self.assertEqual(0, self.create())
        self.assertEqual(2, len([c for c in self.calls() if c[2:4] == ['cron', 'edit']]))  # no further edits

    def test_loops_are_created_ungated_when_the_collector_or_a_safe_target_is_missing(self):
        self.v.GATE_SOURCE = self.home / 'missing-collector.py'
        self.assertEqual(0, self.create('beta'))
        self.assertEqual([None, None], [j['script'] for j in self.jobs('beta')])
        self.assertFalse(any('--script' in c for c in self.calls()))
        self.assertFalse((self.home / 'profiles/beta/scripts').exists())

    def test_a_failed_gate_installation_never_blocks_pause_retire_or_creation(self):
        import unittest.mock as mock
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.call('stage', '--id', 'acme', '--to', 'operating'))
        real_write = self.v.atomic_write
        def denied(path, text, mode=0o600):
            if 'nix-gates' in path.parts:
                raise PermissionError('read-only profile scripts')
            return real_write(path, text, mode)
        with mock.patch.object(self.v, 'atomic_write', denied):
            self.assertEqual(0, self.call('pause', '--id', 'acme', '--reason', 'hold'))
            self.assertTrue(all(j['state'] == 'paused' for j in self.jobs()))  # lifecycle applied regardless
            for job in self.jobs():
                self.assertIsNotNone(job['script'])  # already-gated jobs keep their gate
            self.assertEqual(0, self.call('retire', '--id', 'acme', '--reason', 'done'))
            self.assertTrue(all(j['state'] == 'paused' for j in self.jobs()))
            self.assertEqual('retired', self.manifest()['lifecycle'])
            self.assertEqual(0, self.create('beta'))  # a new venture is created ungated, not refused
        self.assertEqual([None, None], [j['script'] for j in self.jobs('beta')])
        self.assertTrue(all(j['state'] == 'scheduled' for j in self.jobs('beta')))

    def test_pause_and_retire_do_not_touch_gates_or_wait_on_a_failing_script_edit(self):
        import unittest.mock as mock
        self.assertEqual(0, self.create())
        store = self.home / 'profiles/acme/cron/jobs.json'
        data = json.loads(store.read_text())
        for job in data['jobs']:
            job['script'] = None  # an old job that would need `cron edit --script` on activation
        store.write_text(json.dumps(data))
        before = len(self.calls())
        real_run = self.v.Hermes.run
        def no_edit(h, *argv, **kw):
            if argv[:2] == ('cron', 'edit'):
                raise self.v.Refusal('injected')
            return real_run(h, *argv, **kw)
        with mock.patch.object(self.v.Hermes, 'run', no_edit):
            self.assertEqual(0, self.call('pause', '--id', 'acme'))
        self.assertTrue(all(j['state'] == 'paused' for j in self.jobs()))
        self.assertFalse(any(c[2:4] == ['cron', 'edit'] for c in self.calls()[before:]))

    def test_pause_with_a_missing_job_never_installs_gates_or_creates_jobs(self):
        import unittest.mock as mock
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.call('stage', '--id', 'acme', '--to', 'operating'))
        store = self.home / 'profiles/acme/cron/jobs.json'
        data = json.loads(store.read_text())
        data['jobs'] = [j for j in data['jobs'] if j['name'] != 'acme-distill']  # one job went missing
        store.write_text(json.dumps(data))
        gate = self.home / 'profiles/acme/scripts/nix-gates/gate-outcome.py'
        gate.unlink()  # and its gate file: a pause must not recreate it either
        before = len(self.calls())
        real_write = self.v.atomic_write
        def only_state(path, text, mode=0o600):  # the manifest is saved; nothing may reach the gate directory
            self.assertNotIn('nix-gates', path.parts)
            return real_write(path, text, mode)
        with mock.patch.object(self.v, 'install_gates', side_effect=AssertionError('gates installed')), \
                mock.patch.object(self.v, 'atomic_write', only_state):
            self.assertEqual(0, self.call('pause', '--id', 'acme', '--reason', 'hold'))
            self.assertEqual(0, self.call('retire', '--id', 'acme', '--reason', 'done'))
        self.assertEqual(['acme-outcome'], [j['name'] for j in self.jobs()])
        self.assertEqual('paused', self.jobs()[0]['state'])
        self.assertFalse(gate.exists())
        self.assertEqual([], [c for c in self.calls()[before:] if c[2:3] == ['cron'] and c[3] not in ('pause',)])

    def test_activation_after_a_failed_gate_installation_clears_the_stale_gate(self):
        import unittest.mock as mock
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.call('pause', '--id', 'acme', '--reason', 'hold'))
        self.assertTrue(all(j['script'] for j in self.jobs()))  # the gated jobs sit paused with their gate
        store = self.home / 'profiles/acme/cron/jobs.json'
        data = json.loads(store.read_text())
        data['jobs'][0]['script'] = data['jobs'][0]['script'].replace('nix-gates/', 'nix-os/')
        store.write_text(json.dumps(data))
        real_write = self.v.atomic_write
        def denied(path, text, mode=0o600):
            if 'nix-gates' in path.parts:
                raise PermissionError('read-only profile scripts')
            return real_write(path, text, mode)
        (self.home / 'profiles/acme/scripts/nix-gates/gate-outcome.py').write_text('stale')  # stale gate content
        with mock.patch.object(self.v, 'atomic_write', denied):
            self.assertEqual(0, self.call('resume', '--id', 'acme'))
        self.assertTrue(all(j['state'] == 'scheduled' for j in self.jobs()))
        self.assertEqual([None, None], [j['script'] for j in self.jobs()])  # no stale gate suppresses a run
        edits = [c for c in self.calls() if c[2:4] == ['cron', 'edit']]
        self.assertEqual(2, len(edits))
        self.assertTrue(all(c[5:] == ['--script', ''] for c in edits))
        self.assertEqual(0, self.call('resume', '--id', 'acme'))  # installation works again: gated once more
        self.assertEqual(['nix-gates/gate-distill.py', 'nix-gates/gate-outcome.py'], sorted(j['script'] for j in self.jobs()))

    def test_create_is_idempotent(self):
        self.assertEqual(0, self.create())
        first = self.manifest()
        self.assertEqual(0, self.create())
        second = self.manifest()
        self.assertEqual(first['first_task'], second['first_task'])
        self.assertEqual(2, len(self.jobs()))
        self.assertEqual(1, sum(c[:2] == ['profile', 'create'] for c in self.calls()))
        self.assertEqual(1, sum(c[:3] == ['kanban', 'boards', 'create'] for c in self.calls()))
        self.assertEqual(1, len(second['history']))

    def discord_config(self, **overrides):
        path = self.home / 'config.json'
        config = {'gateway.multiplex_profiles': True, 'gateway.profile_routes': [],
                  'DISCORD_HOME_CHANNEL': LNX_CHANNEL, 'DISCORD_ALLOWED_USERS': FOUNDER}
        config.update(overrides)
        path.write_text(json.dumps(config))

    def discord_routes(self):
        return json.loads((self.home / 'config.json').read_text())['gateway.profile_routes']

    def bind(self, channel=VENTURE_CHANNEL, venture='acme'):
        return self.call('bind-discord', venture, '--channel', channel)

    def test_bind_discord_is_idempotent_and_records_receipt_for_existing_manifest(self):
        self.assertEqual(0, self.create())
        path = self.home / 'ventures/acme/manifest.json'
        legacy = self.manifest()
        del legacy['integrations']['discord']
        path.write_text(json.dumps(legacy))
        self.discord_config()
        self.assertEqual(0, self.bind())
        first = path.read_bytes()
        self.assertEqual(0, self.bind())
        self.assertEqual(first, path.read_bytes())
        binding = self.manifest()['integrations']['discord']
        self.assertEqual(VENTURE_CHANNEL, binding['channel'])
        self.assertEqual('configured', binding['status'])
        self.assertTrue(binding['receipt']['at'])
        self.assertEqual(VENTURE_CHANNEL, binding['receipt']['channel'])
        self.assertEqual(1, len(self.discord_routes()))
        self.assertEqual(1, sum(c[:5] == ['-p', 'default', 'config', 'set', 'gateway.profile_routes']
                                for c in self.calls()))

    def test_discord_route_matches_only_founder_in_venture_channel_and_preserves_lnx(self):
        lnx = {'name': 'lnx', 'platform': 'discord', 'profile': 'default', 'chat_id': LNX_CHANNEL}
        self.discord_config(**{'gateway.profile_routes': [lnx], 'DISCORD_ALLOWED_USERS': '',
                               'discord.allow_from': [FOUNDER]})
        self.assertEqual(0, self.create())
        self.assertEqual(1, self.bind(LNX_CHANNEL))
        self.assertEqual(0, self.bind())
        preserved, route = self.discord_routes()
        self.assertEqual(lnx, preserved)
        # Hermes matches all declared fields together. A miss remains on the receiving bot.
        self.assertEqual({'name': 'nix-venture-acme', 'platform': 'discord', 'profile': 'acme',
                          'chat_id': VENTURE_CHANNEL, 'user_id': FOUNDER, 'enabled': True}, route)
        self.assertNotEqual(OTHER_USER, route['user_id'])
        self.assertNotEqual(LNX_CHANNEL, route['chat_id'])
        self.assertEqual(0, self.create('another'))
        self.assertEqual(1, self.bind(venture='another'))
        self.assertEqual([lnx, route], self.discord_routes())

    def test_pause_resume_and_retire_reconcile_discord_route(self):
        self.discord_config()
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.bind())
        original = self.discord_routes()[0]
        for command, status, enabled in (('pause', 'disabled', False),
                                         ('resume', 'configured', True),
                                         ('retire', 'disabled', False)):
            with self.subTest(command=command):
                self.assertEqual(0, self.call(command, '--id', 'acme'))
                self.assertEqual([{**original, 'enabled': enabled}], self.discord_routes())
                binding = self.manifest()['integrations']['discord']
                self.assertEqual(VENTURE_CHANNEL, binding['channel'])
                self.assertEqual(status, binding['receipt']['status'])
        self.assertEqual(1, self.call('resume', '--id', 'acme'))
        self.assertEqual(1, self.bind())

    def test_first_bind_creates_a_missing_route_table(self):
        self.assertEqual(0, self.create())
        self.discord_config()
        config = json.loads((self.home / 'config.json').read_text())
        del config['gateway.profile_routes']
        (self.home / 'config.json').write_text(json.dumps(config))
        self.assertEqual(0, self.bind())
        self.assertEqual(1, len(self.discord_routes()))
        self.assertTrue(self.discord_routes()[0]['enabled'])

    def test_pause_disables_owned_route_despite_an_unmanaged_route_to_the_lead(self):
        self.discord_config()
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.bind())
        owned = self.discord_routes()[0]
        operator = {'name': 'operator-extra', 'platform': 'discord', 'profile': owned['profile'],
                    'chat_id': '222222222222222222', 'enabled': True}
        config = json.loads((self.home / 'config.json').read_text())
        config['gateway.profile_routes'].append(operator)
        (self.home / 'config.json').write_text(json.dumps(config))
        self.assertEqual(0, self.call('pause', '--id', 'acme'))
        self.assertEqual([{**owned, 'enabled': False}, operator], self.discord_routes())
        self.assertEqual(0, self.call('retire', '--id', 'acme'))
        self.assertEqual([{**owned, 'enabled': False}, operator], self.discord_routes())

    def test_explicit_null_route_table_is_refused_not_replaced(self):
        self.assertEqual(0, self.create())
        for key in ('profile_routes', 'gateway.profile_routes'):
            with self.subTest(key=key):
                self.discord_config()
                config = json.loads((self.home / 'config.json').read_text())
                if key == 'profile_routes':
                    config['profile_routes'] = None
                else:
                    config['gateway.profile_routes'] = None
                (self.home / 'config.json').write_text(json.dumps(config))
                self.assertEqual(1, self.bind())
                self.assertIsNone(json.loads((self.home / 'config.json').read_text())[key])

    def test_resume_with_an_invalid_route_stays_paused_with_routines_stopped(self):
        self.discord_config()
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.bind())
        self.assertEqual(0, self.call('pause', '--id', 'acme'))
        self.discord_config(**{'gateway.profile_routes': self.discord_routes(),
                               'DISCORD_ALLOWED_USERS': f'{FOUNDER},{OTHER_USER}'})
        self.assertEqual(1, self.call('resume', '--id', 'acme'))
        self.assertEqual('paused', self.manifest()['lifecycle'])
        self.assertTrue(all(job['state'] == 'paused' for job in self.jobs()))
        self.assertFalse(self.discord_routes()[0]['enabled'])

    def test_failed_route_write_on_resume_leaves_venture_paused_and_can_retry(self):
        self.discord_config()
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.bind())
        self.assertEqual(0, self.call('pause', '--id', 'acme'))
        real_run = self.v.Hermes.run

        def failing(hermes, *args, **kwargs):
            if args[:2] == ('config', 'set'):
                raise self.v.Refusal('injected route write failure')
            return real_run(hermes, *args, **kwargs)

        with patch.object(self.v.Hermes, 'run', failing):
            self.assertEqual(1, self.call('resume', '--id', 'acme'))
        self.assertEqual('paused', self.manifest()['lifecycle'])
        self.assertTrue(all(job['state'] == 'paused' for job in self.jobs()))
        self.assertFalse(self.discord_routes()[0]['enabled'])
        self.assertEqual(0, self.call('resume', '--id', 'acme'))
        self.assertTrue(self.discord_routes()[0]['enabled'])
        self.assertTrue(all(job['state'] == 'scheduled' for job in self.jobs()))

    def test_bind_requires_one_numeric_founder(self):
        self.assertEqual(0, self.create())
        for allowed in (None, '*', f'{FOUNDER},{OTHER_USER}'):
            with self.subTest(allowed=allowed):
                self.discord_config(DISCORD_ALLOWED_USERS=allowed)
                self.assertEqual(1, self.bind())
                self.assertEqual([], self.discord_routes())
                self.assertEqual('unbound', self.manifest()['integrations']['discord']['status'])

    def test_pause_reconciles_discord_after_failed_config_write(self):
        self.discord_config()
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.bind())
        real_run = self.v.Hermes.run

        def failing(hermes, *args, **kwargs):
            if args[:2] == ('config', 'set'):
                raise self.v.Refusal('injected')
            return real_run(hermes, *args, **kwargs)

        with patch.object(self.v.Hermes, 'run', failing):
            self.assertEqual(1, self.call('pause', '--id', 'acme'))
        self.assertTrue(all(job['state'] == 'paused' for job in self.jobs()))
        self.assertEqual(0, self.call('pause', '--id', 'acme'))
        self.assertFalse(self.discord_routes()[0]['enabled'])

    def test_foreign_or_legacy_profile_is_never_adopted(self):
        (self.home / 'profiles/legacy').mkdir(parents=True)
        (self.home / 'profiles/legacy/SOUL.md').write_text('old venture memory')
        self.assertEqual(1, self.create('legacy'))
        self.assertEqual('old venture memory', (self.home / 'profiles/legacy/SOUL.md').read_text())
        self.assertFalse((self.home / 'ventures/legacy/manifest.json').exists())
        self.assertFalse(any(c[:2] == ['-p', 'legacy'] for c in self.calls()))

    def test_reserved_invalid_and_unapproved_ids_refused(self):
        for vid in ('default', 'personal', 'Bad', '1x', 'a', 'has-dash'):
            with self.subTest(vid=vid):
                self.assertEqual(1, self.create(vid))
        prd = Path(self.td.name) / 'p.md'
        prd.write_text('x')
        self.assertEqual(1, self.call('create', '--id', 'acme', '--name', 'A', '--mission', 'm',
                                      '--approval-ref', '  ', '--prd', str(prd), '--gtm', str(prd)))
        self.assertFalse((self.home / 'profiles/acme').exists())

    def test_pause_resume_retire_control_routines_and_keep_history(self):
        self.create()
        self.assertEqual(0, self.call('stage', '--id', 'acme', '--to', 'operating'))
        self.assertEqual(0, self.call('pause', '--id', 'acme', '--reason', 'founder hold'))
        self.assertTrue(all(j['state'] == 'paused' for j in self.jobs()))
        self.assertEqual(0, self.call('resume', '--id', 'acme'))
        self.assertEqual('operating', self.manifest()['lifecycle'])
        self.assertTrue(all(j['state'] == 'scheduled' for j in self.jobs()))
        self.assertEqual(0, self.call('retire', '--id', 'acme', '--reason', 'no traction'))
        self.assertTrue(all(j['state'] == 'paused' for j in self.jobs()))
        self.assertEqual(1, self.call('resume', '--id', 'acme'))
        self.assertEqual(1, self.create())  # retired ventures are not re-created
        self.assertTrue((self.home / 'profiles/acme').is_dir())
        self.assertEqual(['incubating', 'operating', 'paused', 'operating', 'retired'],
                         [h['to'] for h in self.manifest()['history']])

    def test_locally_modified_soul_is_preserved(self):
        self.create()
        (self.home / 'profiles/acme/SOUL.md').write_text('lead refined its own contract')
        self.create()
        self.assertEqual('lead refined its own contract', (self.home / 'profiles/acme/SOUL.md').read_text())
        self.assertIn('soul', self.manifest()['drift'])

    def test_dry_run_changes_nothing(self):
        self.assertEqual(0, self.create('acme', '--dry-run'))
        self.assertFalse((self.home / 'profiles/acme').exists())
        self.assertFalse((self.home / 'nix').exists())
        self.assertFalse((self.home / 'calls.log').exists())  # no Hermes command runs at all

    def test_crash_after_profile_create_is_adopted_but_symlinks_are_not(self):
        # Simulate: intent recorded, `profile create` ran, process died before the marker write.
        self.create()
        (self.home / 'profiles/acme' / self.v.MARKER).unlink()
        self.assertEqual(0, self.create())
        self.assertTrue((self.home / 'profiles/acme' / self.v.MARKER).is_file())
        # A marker reached through a symlinked profile is never trusted.
        real = self.home / 'elsewhere'
        (self.home / 'profiles/acme').rename(real)
        (self.home / 'profiles/acme').symlink_to(real)
        self.assertEqual(1, self.call('pause', '--id', 'acme'))

    def test_failed_activation_leaves_routines_paused_and_retry_completes(self):
        import unittest.mock as mock
        real_run = self.v.Hermes.run
        def failing(h, *argv, **kw):
            if argv[:2] == ('cron', 'resume'):
                raise self.v.Refusal('injected')
            return real_run(h, *argv, **kw)
        with mock.patch.object(self.v.Hermes, 'run', failing):
            self.assertEqual(1, self.create())
        self.assertTrue(all(j['state'] == 'paused' for j in self.jobs()))  # never half-active
        self.assertEqual(['acme-outcome', 'acme-distill'], self.manifest()['loops'])  # pause can find them
        self.assertEqual(0, self.create())
        self.assertTrue(all(j['state'] == 'scheduled' for j in self.jobs()))
        self.assertEqual(1, sum(c[:3] == ['kanban', '--board', 'acme'] for c in self.calls()))

    def test_failed_retire_is_retried_to_completion(self):
        import unittest.mock as mock
        self.create()
        real_run = self.v.Hermes.run
        calls = {'n': 0}
        def flaky(h, *argv, **kw):
            if argv[:2] == ('cron', 'pause'):
                calls['n'] += 1
                if calls['n'] == 2:
                    raise self.v.Refusal('injected')
            return real_run(h, *argv, **kw)
        with mock.patch.object(self.v.Hermes, 'run', flaky):
            self.assertEqual(1, self.call('retire', '--id', 'acme'))
        self.assertEqual('retired', self.manifest()['lifecycle'])
        self.assertEqual(0, self.call('retire', '--id', 'acme'))  # retry reconciles
        self.assertTrue(all(j['state'] == 'paused' for j in self.jobs()))

    def test_create_rerun_never_pauses_an_active_venture(self):
        self.create()
        self.create()
        self.assertFalse(any(c[:3] == ['-p', 'acme', 'cron'] and c[3] == 'pause' for c in self.calls()))

    def test_preexisting_board_is_not_reused(self):
        (self.home / 'boards.json').write_text(json.dumps([{'slug': 'default', 'archived': False},
                                                           {'slug': 'acme', 'archived': False}]))
        self.assertEqual(1, self.create())
        self.assertFalse((self.home / 'profiles/acme/cron').exists())

    def test_provisioning_requires_a_nonempty_decision_package(self):
        empty = Path(self.td.name) / 'empty.md'
        empty.write_text('  ')
        prd = Path(self.td.name) / 'prd.md'
        prd.write_text('# PRD')
        missing = str(Path(self.td.name) / 'missing.md')
        for prd_arg, gtm_arg in ((str(prd), str(empty)), (str(prd), missing), (str(empty), str(prd)), (missing, str(prd))):
            with self.subTest(prd=prd_arg, gtm=gtm_arg):
                self.assertEqual(1, self.call('create', '--id', 'acme', '--name', 'A', '--mission', 'm',
                                              '--approval-ref', 'ok', '--prd', prd_arg, '--gtm', gtm_arg))
        self.assertEqual([], [p.name for p in self.home.iterdir()])  # no manifest, lock or Hermes call

    def test_rerun_uses_registry_copies_and_blank_registry_copy_is_refused(self):
        self.assertEqual(0, self.create())
        self.assertEqual(0, self.call('create', '--id', 'acme', '--name', 'Acme Widgets', '--mission',
                                      'Validate that 5 shops will pay for widget restocking',
                                      '--approval-ref', 'founder decision 2026-11-23'))
        (self.home / 'ventures/acme/GTM.md').write_text('   ')
        self.assertEqual(1, self.call('create', '--id', 'acme', '--name', 'Acme Widgets', '--mission',
                                      'Validate that 5 shops will pay for widget restocking',
                                      '--approval-ref', 'founder decision 2026-11-23'))

    def test_no_venture_names_hardcoded_in_generic_code(self):
        text = (TOOL.read_text() + (ROOT / 'skills/venture-factory/SKILL.md').read_text()).lower()
        for legacy in ('pulse', 'algua', 'meabeclick', 'nixvert'):
            self.assertNotIn(legacy, text)

    def _fake_drive(self):
        spec = importlib.util.spec_from_file_location('test_vault_helper', ROOT / 'tests/test_vault.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        drive_dir = Path(self.td.name) / 'drive'
        drive_dir.mkdir(exist_ok=True)
        return mod.FakeDriveHarness(drive_dir)

    def test_vault_provisioning_accepts_dash_prefixed_name_and_mission(self):
        drive = self._fake_drive()
        with patch_env({'PATH': f"{drive.bin_dir}:{os.environ['PATH']}", 'GWS_BIN': None,
                        'FAKE_GWS_STATE': str(drive.state_path), 'FAKE_GWS_LOG': str(drive.log_path)}):
            self.assertEqual(0, self.create('acme', '--name=-Pilot', '--mission=-Explore'))
        self.assertEqual('provisioned', self.manifest()['provisioning']['knowledge_vault']['status'])
        note = drive.find_by_path('Nix/Ventures/acme/README.md')['content']
        self.assertIn('-Pilot', note)
        self.assertIn('-Explore', note)

    def test_create_provisions_drive_folder_records_redacted_receipt_and_reuses_on_retry(self):
        drive = self._fake_drive()
        with patch_env({
            'PATH': f"{drive.bin_dir}:{os.environ.get('PATH', '')}",
            'FAKE_GWS_STATE': str(drive.state_path),
            'FAKE_GWS_LOG': str(drive.log_path),
            'GWS_BIN': None,
        }):
            self.assertEqual(0, self.create())
            m = self.manifest()
            kv = m['provisioning']['knowledge_vault']
            self.assertEqual('provisioned', kv['status'])
            self.assertEqual('Nix/Ventures/acme', kv['path'])
            self.assertEqual(64, len(kv['folder_id_sha256']))
            receipt_file = self.home / 'ventures/acme/knowledge-vault.json'
            self.assertTrue(receipt_file.is_file())
            raw_receipt = receipt_file.read_text()
            raw_manifest = (self.home / 'ventures/acme/manifest.json').read_text()
            for fid in drive.all_ids():
                self.assertNotIn(fid, raw_receipt)
                self.assertNotIn(fid, raw_manifest)
            readme = drive.find_by_path('Nix/Ventures/acme/README.md')
            self.assertIsNotNone(readme)
            self.assertIn('[PRD](PRD.md)', readme['content'])
            self.assertIn('[GTM](GTM.md)', readme['content'])

            self.discord_config()
            self.assertEqual(0, self.bind())
            binding = self.manifest()['integrations']['discord']
            routes = self.discord_routes()

            # Retry verifies Drive without duplicating artifacts or disturbing the binding.
            drive.clear_calls()
            self.assertEqual(0, self.create())
            self.assertEqual(binding, self.manifest()['integrations']['discord'])
            self.assertEqual(routes, self.discord_routes())
            self.assertTrue(drive.calls())
            self.assertFalse(any(c[:3] == ['drive', 'files', 'create'] for c in drive.calls()))
            self.assertEqual(kv['folder_id_sha256'], self.manifest()['provisioning']['knowledge_vault']['folder_id_sha256'])

            # Lifecycle transitions reconcile Discord while leaving the vault alone.
            drive.clear_calls()
            receipt = receipt_file.read_bytes()
            for command, enabled in (('pause', False), ('resume', True), ('retire', False)):
                with self.subTest(command=command):
                    self.assertEqual(0, self.call(command, '--id', 'acme'))
                    self.assertEqual([{**routes[0], 'enabled': enabled}], self.discord_routes())
                    self.assertEqual(receipt, receipt_file.read_bytes())
                    self.assertEqual([], drive.calls())
            self.assertIsNotNone(drive.find_by_path('Nix/Ventures/acme/README.md'))

    def test_create_retries_missing_vault_path_and_reports_ambiguous_root(self):
        drive = self._fake_drive()
        with patch_env(dict(drive.env(), GWS_BIN=str(drive.bin_dir / 'gws'))):
            self.assertEqual(0, self.create())
            original = self.manifest()['provisioning']['knowledge_vault']['folder_id_sha256']
            state = drive.load_state()
            old_folder = drive.find_by_path('Nix/Ventures/acme')
            state['files'][old_folder['id']]['parents'] = ['root']
            drive.reset_state(state)
            self.assertEqual(0, self.create())
            repaired = self.manifest()['provisioning']['knowledge_vault']
            self.assertEqual('provisioned', repaired['status'])
            self.assertNotEqual(original, repaired['folder_id_sha256'])
            self.assertIsNotNone(drive.find_by_path('Nix/Ventures/acme/README.md'))

            state = drive.load_state()
            repaired_folder = drive.find_by_path('Nix/Ventures/acme')
            state['files'][repaired_folder['id']]['trashed'] = True
            drive.reset_state(state)
            self.assertEqual(0, self.create())
            self.assertNotEqual(repaired['folder_id_sha256'],
                                self.manifest()['provisioning']['knowledge_vault']['folder_id_sha256'])

            drive.add_item('drv_other_root', 'Nix', 'application/vnd.google-apps.folder', 'root')
            drive.clear_calls()
            self.assertEqual(0, self.create())
            self.assertEqual('pending', self.manifest()['provisioning']['knowledge_vault']['status'])
            self.assertFalse(any(c[:3] == ['drive', 'files', 'create'] for c in drive.calls()))

    def test_create_reports_cached_when_offline_without_copying_untrusted_receipt_fields(self):
        drive = self._fake_drive()
        with patch_env(dict(drive.env(), GWS_BIN=str(drive.bin_dir / 'gws'))):
            self.assertEqual(0, self.create())
            receipt = self.home / 'ventures/acme/knowledge-vault.json'
            data = json.loads(receipt.read_text())
            raw_id = drive.find_by_path('Nix/Ventures/acme')['id']
            data.update(index_note=raw_id, recorded_at=raw_id, extra=raw_id)
            receipt.write_text(json.dumps(data))
            with patch_env({'FAKE_GWS_EXIT': '2'}):
                self.assertEqual(0, self.create())
            kv = self.manifest()['provisioning']['knowledge_vault']
            self.assertEqual('cached', kv['status'])
            self.assertNotIn(raw_id, json.dumps(kv))

    def test_create_projects_approved_package_without_overwriting_founder_edits(self):
        drive = self._fake_drive()
        with patch_env(dict(drive.env(), GWS_BIN=str(drive.bin_dir / 'gws'))):
            self.assertEqual(0, self.create())
            directory = self.home / 'ventures/acme'
            for name in ('PRD.md', 'GTM.md'):
                projected = drive.find_by_path(f'Nix/Ventures/acme/{name}')
                self.assertIsNotNone(projected)
                self.assertEqual((directory / name).read_text(), projected['content'])
                receipt = json.loads((directory / 'knowledge-vault.json').read_text())
                self.assertEqual('created', receipt['documents'][name]['action'])
                self.assertEqual(hashlib.sha256((directory / name).read_bytes()).hexdigest(),
                                 receipt['documents'][name]['expected_sha256'])

            prd = drive.find_by_path('Nix/Ventures/acme/PRD.md')
            custom = '# Founder-edited PRD\n'
            state = drive.load_state()
            state['files'][prd['id']]['content'] = custom
            drive.reset_state(state)
            self.assertEqual(0, self.create())
            self.assertEqual(custom, drive.find_by_path('Nix/Ventures/acme/PRD.md')['content'])
            self.assertNotEqual(custom, (directory / 'PRD.md').read_text())
            documents = self.manifest()['provisioning']['knowledge_vault']['documents']
            self.assertEqual('differs', documents['PRD.md']['action'])
            self.assertEqual(hashlib.sha256(custom.encode()).hexdigest(), documents['PRD.md']['actual_sha256'])
            self.assertEqual('unchanged', documents['GTM.md']['action'])

    def test_create_tolerates_gws_unavailable_and_reconciles_pending_on_retry(self):
        # Default setUp points GWS_BIN to a missing binary: create succeeds and records pending.
        self.assertEqual(0, self.create())
        m = self.manifest()
        self.assertEqual('pending', m['provisioning']['knowledge_vault']['status'])
        receipt = json.loads((self.home / 'ventures/acme/knowledge-vault.json').read_text())
        self.assertEqual('pending', receipt['status'])

        # Once gws is available on PATH, retry reconciles pending -> provisioned.
        drive = self._fake_drive()
        with patch_env({
            'PATH': f"{drive.bin_dir}:{os.environ.get('PATH', '')}",
            'FAKE_GWS_STATE': str(drive.state_path),
            'FAKE_GWS_LOG': str(drive.log_path),
            'GWS_BIN': None,
        }):
            self.assertEqual(0, self.create())
            self.assertEqual('provisioned', self.manifest()['provisioning']['knowledge_vault']['status'])
            self.assertIsNotNone(drive.find_by_path('Nix/Ventures/acme/README.md'))

    def test_create_reuses_partially_provisioned_drive_folder_and_dry_run_skips_gws(self):
        drive = self._fake_drive()
        drive.add_item('drv_ventures', 'Ventures', 'application/vnd.google-apps.folder', 'drv_nix_owned')
        drive.add_item('drv_acme', 'acme', 'application/vnd.google-apps.folder', 'drv_ventures')
        with patch_env({
            'PATH': f"{drive.bin_dir}:{os.environ.get('PATH', '')}",
            'FAKE_GWS_STATE': str(drive.state_path),
            'FAKE_GWS_LOG': str(drive.log_path),
            'GWS_BIN': None,
        }):
            self.assertEqual(0, self.create('acme', '--dry-run'))
            self.assertEqual([], drive.calls())
            self.assertFalse((self.home / 'ventures/acme/knowledge-vault.json').exists())

            self.assertEqual(0, self.create('acme'))
            acme_folders = [
                f for f in drive.load_state()['files'].values()
                if f['name'] == 'acme' and f['mimeType'] == 'application/vnd.google-apps.folder'
            ]
            self.assertEqual(1, len(acme_folders))
            self.assertIsNotNone(drive.find_by_path('Nix/Ventures/acme/README.md'))
            self.assertEqual('provisioned', self.manifest()['provisioning']['knowledge_vault']['status'])


class patch_env:
    def __init__(self, values):
        self.values, self.saved = values, {}

    def __enter__(self):
        for k, v in self.values.items():
            self.saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


if __name__ == '__main__':
    unittest.main()
