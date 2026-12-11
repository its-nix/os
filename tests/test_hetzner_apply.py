import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('hetzner_provision_test', ROOT / 'deploy/hetzner/provision.py')
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)
Refused = provision.Refused

CX43 = {'name': 'cx43', 'prices': [{'location': 'fsn1', 'price_monthly': {'net': '9.0', 'gross': '10.71'}}]}
CX33 = {'name': 'cx33', 'prices': [{'location': 'fsn1', 'price_monthly': {'net': '5.0', 'gross': '6.00'}}]}
PUBKEY = 'ssh-ed25519 AAAAC3Nz operator@test'
LABELS = {'owner': 'nix-os', 'role': 'company-host', 'managed-by': 'deploy-hetzner'}
ONE = round(10.71 * 1.2 + 1.0, 2)
# A string Tags would otherwise match the wanted tag as a substring.
ODD_PEERS = ({'n1': 'odd'}, {'n1': {'DNSName': 5}}, {'n1': {'HostName': []}}, {'n1': {'Tags': 5}}, {'n1': {'Online': 'yes'}},
             {'n1': {'HostName': 'nix-os-1', 'Online': True, 'Tags': 'tag:nix-os'}})


def done(argv, code=0, out='', err=''):
    return subprocess.CompletedProcess(argv, code, out, err)


def server(name='nix-os-1', backups=False, firewalls=(7,), server_type=CX43, location='fsn1', image='ubuntu-24.04',
           labels=LABELS, legacy=False):
    where = {'datacenter': {'location': {'name': location}}} if legacy else {'location': {'name': location}}
    return {'name': name, 'server_type': server_type, 'backup_window': '22-02' if backups else None, **where,
            'image': {'name': image}, 'labels': dict(labels), 'public_net': {'firewalls': [{'id': f} for f in firewalls]}}


class Fake:
    """In-memory Hetzner project and tailnet. `tailnet` lists successive `tailscale status` results (the last
    repeats): True = our host listed and online, False = not listed, None = command fails, 'NeedsLogin' = exit 0
    but not running. `other_peer` lists an online peer that already uses the host name."""

    def __init__(self, existing=None, others=(), tailnet=(False, True), fail_create=None, describe_error=None,
                 other_peer=False, snapshots=(), server_type=CX43):
        self.calls, self.envs = [], []
        self.server_type = server_type
        self.snapshots = list(snapshots)
        self.resources = json.loads(json.dumps(existing or {}))
        self.others, self.tailnet, self.other_peer = list(others), list(tailnet), other_peer
        self.fail_create, self.describe_error = fail_create, describe_error

    def tailscale(self, argv):
        state = self.tailnet.pop(0) if len(self.tailnet) > 1 else self.tailnet[0]
        if state is None:
            return done(argv, 1, err='failed')
        if state == 'NeedsLogin':
            return done(argv, out=json.dumps({'BackendState': 'NeedsLogin', 'Peer': None}))
        listed = state is True or self.other_peer
        peers = {'n1': {'HostName': 'nix-os-1', 'Online': True, 'Tags': ['tag:nix-os']}} if listed else None
        if isinstance(state, dict):  # a raw peer list, for malformed shapes
            peers = state
        return done(argv, out=json.dumps({'BackendState': 'Running', 'Peer': peers}))

    def create(self, argv, kind):
        if kind == self.fail_create:
            return done(argv, 1, err='boom')
        if kind == 'server':
            path = Path(argv[argv.index('--user-data-from-file') + 1])
            self.user_data, self.user_data_mode = path.read_text(), path.stat().st_mode & 0o777
            self.resources['server'] = server(server_type=self.server_type)
        elif kind == 'firewall':
            self.rules = json.loads(Path(argv[argv.index('--rules-file') + 1]).read_text())
            self.resources['firewall'] = {'id': 7, 'rules': self.rules, 'labels': dict(LABELS)}
        else:
            self.resources[kind] = {'public_key': PUBKEY, 'labels': dict(LABELS)}
        return done(argv)

    def __call__(self, argv, env):
        self.calls.append(argv)
        self.envs.append((argv[0], env))
        if argv[0] == 'tailscale':
            return self.tailscale(argv)
        kind, verb = argv[1], argv[2]
        if (kind, verb) == ('server-type', 'describe'):
            return done(argv, out=json.dumps({'cx33': CX33, 'cx43': CX43}[argv[3]]))
        if (kind, verb) == ('server', 'list'):
            return done(argv, out=json.dumps(self.others))
        if (kind, verb) == ('image', 'list'):
            return done(argv, out=json.dumps(self.snapshots))
        if verb == 'describe':
            if kind == self.describe_error:
                return done(argv, 1, err='hcloud: unauthorized')
            if kind in self.resources:
                return done(argv, out=json.dumps(self.resources[kind]))
            label = {'server': 'Server', 'firewall': 'Firewall', 'ssh-key': 'SSH Key'}[kind]
            return done(argv, 1, err=f'hcloud: {label} not found: {argv[3]}\n')
        if verb == 'create':
            return self.create(argv, kind)
        if verb == 'enable-backup':
            self.resources['server']['backup_window'] = '22-02'
            return done(argv)
        raise AssertionError(argv)

    def mutations(self):
        return [c[1:3] for c in self.calls if c[0] == 'hcloud' and c[2] in ('create', 'enable-backup')]


class HetznerApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp = Path(self.tmp.name)
        (tmp / 'token').write_text('hc-secret-token\n')
        (tmp / 'authkey').write_text('tskey-auth-test\n')
        (tmp / 'id.pub').write_text(PUBKEY + '\n')
        self.spec = provision.policy.load_spec()
        # Pin a fixture with backups on so the backup path stays covered whatever host.json ships.
        self.spec.update(server_type='cx43', backups=True)
        self.spec['ssh_key']['public_key_file'] = str(tmp / 'id.pub')
        env = patch.dict(os.environ, {'HCLOUD_TOKEN_FILE': str(tmp / 'token'), 'TAILSCALE_AUTHKEY_FILE': str(tmp / 'authkey')})
        env.start()
        self.addCleanup(env.stop)

    def approval_file(self, **overrides):
        data = {'server_name': 'nix-os-1', 'server_type': 'cx43', 'location': 'fsn1', 'monthly_cap_eur': 25,
                'approved_by': 'founder', 'approval_ref': 'test', 'expires': '2026-12-31', **overrides}
        path = Path(self.tmp.name) / 'approval.json'
        path.write_text(json.dumps(data))
        return path

    def boot_record(self, **overrides):
        path = Path(self.tmp.name) / 'boot.json'
        path.write_text(json.dumps({'cloud_init_sha256': provision.policy.cloud_init_sha256(), 'image': self.spec['image'],
                                    'tailnet_joined': True, 'tag_seen_from_operator': self.spec['tailscale_tag'],
                                    'nixos_in_docker_group': True, 'booted_on': '2026-12-05', **overrides}))
        return path

    def apply(self, fake, join_timeout=0, **overrides):
        path = self.approval_file(**overrides)
        with contextlib.redirect_stdout(io.StringIO()):
            return provision.apply(self.spec, path, self.boot_record(), run=fake, today=dt.date(2026, 12, 5),
                                   sleep=lambda s: None, join_timeout=join_timeout)

    def test_plan_is_offline(self):
        with patch.object(subprocess, 'run', side_effect=AssertionError('plan must not execute')):
            text = provision.plan(self.spec)
        for needle in ('hcloud ssh-key create', 'hcloud firewall create', 'hcloud server create', 'enable-backup',
                       '--type cx43', '--firewall nix-os-host', 'online or not', 'every run', 'describe every resource'):
            self.assertIn(needle, text)

    def test_shipped_spec_is_a_lean_coordinator_without_hetzner_backups(self):
        spec = provision.policy.load_spec()
        self.assertEqual((spec['server_type'], spec['backups']), ('cx33', False))
        spec['ssh_key']['public_key_file'] = self.spec['ssh_key']['public_key_file']
        with patch.object(subprocess, 'run', side_effect=AssertionError('plan must not execute')):
            text = provision.plan(spec)
        self.assertIn('--type cx33', text)
        self.assertNotIn('enable-backup', text)
        # The recorded live price must fit the €12 cap recommended to the CEO in SCALE-READINESS.
        live = spec['sizing']['live_price']
        price = {'name': 'cx33', 'prices': [{'location': live['location'],
                                             'price_monthly': {'gross': str(live['monthly_gross_eur'])}}]}
        cost = provision.policy.monthly_cost(price, spec['location'], spec['backups'], spec['ipv4_allowance_eur'])
        self.assertEqual(cost, live['with_ipv4_allowance_eur'])
        self.assertLessEqual(cost, 12)

    def test_new_host_is_built_in_order_and_joins(self):
        fake = Fake()
        self.assertEqual(self.apply(fake), ONE)
        self.assertEqual(fake.mutations(), [['ssh-key', 'create'], ['firewall', 'create'], ['server', 'create'],
                                            ['server', 'enable-backup']])
        self.assertEqual((fake.calls[0][0], fake.calls[-1][0]), ('tailscale', 'tailscale'))
        self.assertIn('tskey-auth-test', fake.user_data)
        self.assertEqual(fake.user_data_mode, 0o600)
        self.assertEqual([r['protocol'] for r in fake.rules], ['udp', 'icmp'])
        for tool, env in fake.envs:
            self.assertEqual('HCLOUD_TOKEN' in env, tool == 'hcloud')
            if tool == 'hcloud':
                self.assertTrue(env['HCLOUD_CONFIG'].startswith(env['HOME']))
                self.assertNotEqual(env['HOME'], os.environ.get('HOME'))
        self.assertFalse(any('hc-secret-token' in arg for call in fake.calls for arg in call))

    def test_rerun_changes_nothing_and_still_checks_the_join(self):
        built = Fake()
        self.apply(built)
        again = Fake(existing=built.resources, tailnet=(True,))
        self.apply(again)
        self.assertEqual(again.mutations(), [])
        with self.assertRaisesRegex(Refused, 'not online.*billed.*cannot repair'):
            self.apply(Fake(existing=built.resources, tailnet=(False,)))

    def test_a_rerun_turns_on_backups_that_an_interrupted_run_left_off(self):
        built = Fake()
        self.apply(built)
        built.resources['server']['backup_window'] = None
        rerun = Fake(existing=built.resources, tailnet=(True,))
        self.apply(rerun)
        self.assertEqual(rerun.mutations(), [['server', 'enable-backup']])

    def test_preflight_refusals_buy_nothing(self):
        for fake, message in ((Fake(describe_error='server'), 'could not look up server'),
                              (Fake(other_peer=True), 'already exists'),
                              (Fake(tailnet=(None,)), 'tailscale status failed'),
                              (Fake(tailnet=('NeedsLogin',)), 'not running'),
                              (Fake(others=[server(name='nix-os-2', backups=True, legacy=True)]), 'exceeds the approved cap')):
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.apply(fake)
            self.assertEqual(fake.mutations(), [])
        self.assertEqual(self.apply(Fake(others=[server(name='nix-os-2', backups=True)]), monthly_cap_eur=40),
                         round(2 * ONE, 2))

    def test_only_hcloud_exact_not_found_line_means_absent(self):
        describe = provision.clients.describe
        answer = lambda code, err: (lambda argv, env: done(argv, code, err=err))
        fixture = json.loads((ROOT / 'deploy/hetzner/fixtures/hcloud-1.72.1-not-found.json').read_text())
        self.assertEqual(set(fixture['results']), set(provision.clients.NOT_FOUND))
        for resource, real in fixture['results'].items():
            with self.subTest(recorded=resource):
                self.assertIsNone(describe(answer(real['exit'], real['stderr'] + '\n'), {}, resource,
                                           'nix-os-fixture-absent'))
        self.assertIsNone(describe(answer(1, 'hcloud: SSH Key not found: k1\n'), {}, 'ssh-key', 'k1'))
        for code, err in ((1, 'hcloud: server not found'), (1, 'hcloud: Server not found: other'),
                          (2, 'hcloud: Server not found: nix-os-1'), (1, 'error: resource not found (nix-os-1)')):
            with self.subTest(err=err), self.assertRaisesRegex(Refused, 'could not look up server'):
                describe(answer(code, err), {}, 'server', 'nix-os-1')

    def test_other_server_price_is_fetched_when_list_omits_prices(self):
        other = server(name='existing', server_type={'name': 'cx33', 'prices': None})
        self.assertEqual(self.apply(Fake(others=[other])), round(ONE + 7.0, 2))
        over = Fake(others=[other])
        with self.assertRaisesRegex(Refused, 'exceeds the approved cap'):
            self.apply(over, monthly_cap_eur=20)
        self.assertEqual(over.mutations(), [])

    def test_leftover_managed_snapshots_are_reported_before_building(self):
        fake = Fake(snapshots=[{'id': 9, 'description': 'pre-cutover', 'image_size': 31.5}])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            provision.apply(self.spec, self.approval_file(), self.boot_record(), run=fake, today=dt.date(2026, 12, 5),
                            sleep=lambda s: None, join_timeout=0)
        self.assertIn('1 managed snapshot(s) are billed outside the cap until deleted: pre-cutover (31.5 GB)', out.getvalue())
        self.assertIn('boot record: sha256 ', out.getvalue())

    def test_a_purchase_without_a_usable_boot_record_creates_nothing(self):
        note = Path(self.tmp.name) / 'note.log'
        note.write_text('tailnet join: ok\n')
        cases = [(None, 'needs --boot-record'), (note, 'malformed JSON'),
                 (Path(self.tmp.name) / 'absent.json', 'cannot read boot record')]
        for field, value in (('cloud_init_sha256', '0' * 64), ('image', 'ubuntu-22.04'), ('tailnet_joined', False),
                             ('tailnet_joined', 1), ('tag_seen_from_operator', None), ('nixos_in_docker_group', False),
                             ('booted_on', 'yesterday'), ('booted_on', None), ('booted_on', '2026-11-20'),
                             ('booted_on', '2026-12-07')):
            cases.append((lambda f=field, v=value: self.boot_record(**{f: v}), field))
        for record, message in cases:
            record = record() if callable(record) else record
            fake = Fake()
            with self.subTest(record=record), self.assertRaisesRegex(Refused, message), \
                    contextlib.redirect_stdout(io.StringIO()):
                provision.apply(self.spec, self.approval_file(), record, run=fake, today=dt.date(2026, 12, 5))
            self.assertEqual(fake.mutations(), [])
        # 2026-11-20 above is 15 days before the test date; exactly 14 days is still accepted.
        self.assertEqual(len(provision.policy.check_boot_record(self.boot_record(booted_on='2026-11-21'), self.spec,
                                                                dt.date(2026, 12, 5))), 64)

    def test_vm_user_data_uses_a_distinct_hostname_and_the_same_template(self):
        out = Path(self.tmp.name) / 'vm-user-data.yaml'
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            provision.render_vm(self.spec, 'nix-os-vm', out)
        text = out.read_text()
        self.assertIn('--hostname=nix-os-vm', text)
        self.assertNotIn('--hostname=nix-os-1', text)
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        self.assertIn(provision.policy.cloud_init_sha256(), printed.getvalue())
        self.assertNotIn('tskey-auth-test', printed.getvalue())
        for hostname, path, message in (('nix-os-1', Path(self.tmp.name) / 'a.yaml', 'other than nix-os-1'),
                                        ('Bad_Name', Path(self.tmp.name) / 'b.yaml', 'DNS label'),
                                        ('nix-os-vm', out, 'already exists'), ('nix-os-vm', None, 'needs --out'),
                                        ('nix-os-vm', Path(self.tmp.name) / 'missing' / 'c.yaml', 'cannot create')):
            with self.subTest(hostname=hostname), self.assertRaisesRegex(Refused, message):
                provision.render_vm(self.spec, hostname, path)

    def test_a_rerun_on_an_existing_server_needs_no_boot_record(self):
        built = Fake()
        self.apply(built)
        rerun = Fake(existing=built.resources, tailnet=(True,))
        with contextlib.redirect_stdout(io.StringIO()):
            provision.apply(self.spec, self.approval_file(), None, run=rerun, today=dt.date(2026, 12, 5),
                            sleep=lambda s: None, join_timeout=0)
        self.assertEqual(rerun.mutations(), [])

    def test_the_shipped_spec_buys_cx33_without_backups_and_reruns_cleanly(self):
        self.spec.update(server_type='cx33', backups=False)
        shipped = provision.policy.load_spec()
        self.assertEqual({k: shipped[k] for k in ('server_type', 'backups')}, {'server_type': 'cx33', 'backups': False})
        built = Fake(server_type=CX33)
        self.assertEqual(self.apply(built, server_type='cx33', monthly_cap_eur=12), 7.0)
        self.assertEqual(built.mutations(), [['ssh-key', 'create'], ['firewall', 'create'], ['server', 'create']])
        create = next(c for c in built.calls if c[1:3] == ['server', 'create'])
        self.assertEqual(create[create.index('--type') + 1], 'cx33')
        rerun = Fake(existing=built.resources, tailnet=(True,), server_type=CX33)
        self.assertEqual(self.apply(rerun, server_type='cx33', monthly_cap_eur=12), 7.0)
        self.assertEqual(rerun.mutations(), [])

    def test_an_existing_server_missing_its_key_or_firewall_is_refused_not_repaired(self):
        built = Fake()
        self.apply(built)
        for missing in ('ssh-key', 'firewall'):
            partial = Fake(existing={k: v for k, v in built.resources.items() if k != missing}, tailnet=(True,))
            with self.subTest(missing=missing), self.assertRaisesRegex(Refused, f'its {missing} does not'):
                self.apply(partial)
            self.assertEqual(partial.mutations(), [])

    def test_a_key_without_the_spec_tag_never_counts_as_joined(self):
        self.spec['tailscale_tag'] = 'tag:other'
        with self.assertRaisesRegex(Refused, 'not online as a unique peer carrying tag:other.*billed'):
            self.apply(Fake())

    def test_join_wait_retries_and_billed_messages(self):
        self.assertEqual(self.apply(Fake(tailnet=(False, None, False, True)), join_timeout=60), ONE)
        # Local Tailscale logging out during the wait stops at once and says why, instead of blaming the host.
        logged_out = Fake(tailnet=(False, 'NeedsLogin'))
        with self.assertRaisesRegex(Refused, 'local Tailscale is not running.*cannot be checked.*billed'):
            self.apply(logged_out, join_timeout=60)
        self.assertEqual(sum(c[0] == 'tailscale' for c in logged_out.calls), 2)
        with self.assertRaisesRegex(Refused, 'server nix-os-1 failed.*may exist and be billed'):
            self.apply(Fake(fail_create='server'))
        early = Fake(fail_create='firewall')
        with self.assertRaises(Refused) as caught:
            self.apply(early)
        self.assertNotIn('billed', str(caught.exception))
        self.assertNotIn(['server', 'create'], early.mutations())

    def test_any_failure_during_the_join_wait_says_the_server_may_be_billed(self):
        for failure, message in ((KeyboardInterrupt(), 'interrupted'), (TypeError('odd'), 'unexpected TypeError: odd')):
            with self.subTest(message), patch.object(provision.clients, 'wait_for_tailnet', side_effect=failure), \
                    self.assertRaisesRegex(Refused, f'{message}.*may exist and be billed'):
                self.apply(Fake())
        # A peer list in an unexpected shape is retried like any other transient status error.
        self.assertEqual(self.apply(Fake(tailnet=(False, *ODD_PEERS, True)), join_timeout=60), ONE)

    def test_unexpected_cli_shapes_before_a_purchase_are_refused_and_create_nothing(self):
        built = Fake()
        self.apply(built)
        existing = lambda kind, **change: {**built.resources, kind: {**built.resources[kind], **change}}
        for fake in (Fake(existing=existing('server', labels='odd')), Fake(existing=existing('server', public_net='odd')),
                     Fake(existing=existing('firewall', rules=['odd'])), Fake(others=['odd']),
                     Fake(others=[{'name': 'nix-os-2', 'server_type': 'odd'}]), Fake(snapshots=['odd']),
                     *(Fake(tailnet=(peers,)) for peers in ODD_PEERS)):
            with self.subTest(resources=fake.resources, others=fake.others), \
                    self.assertRaisesRegex(Refused, 'unexpected shape'):
                self.apply(fake)
            self.assertEqual(fake.mutations(), [])


if __name__ == '__main__':
    unittest.main()
