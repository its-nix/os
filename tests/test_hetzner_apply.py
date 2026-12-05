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
                 other_peer=False):
        self.calls, self.envs = [], []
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
        return done(argv, out=json.dumps({'BackendState': 'Running', 'Peer': peers}))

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
        if verb == 'describe':
            if kind == self.describe_error:
                return done(argv, 1, err='hcloud: unauthorized')
            if kind in self.resources:
                return done(argv, out=json.dumps(self.resources[kind]))
            return done(argv, 1, err=f'hcloud: {kind} not found')
        if verb == 'create':
            if kind == self.fail_create:
                return done(argv, 1, err='boom')
            if kind == 'server':
                path = Path(argv[argv.index('--user-data-from-file') + 1])
                self.user_data, self.user_data_mode = path.read_text(), path.stat().st_mode & 0o777
                self.resources['server'] = server()
            elif kind == 'firewall':
                self.rules = json.loads(Path(argv[argv.index('--rules-file') + 1]).read_text())
                self.resources['firewall'] = {'id': 7, 'rules': self.rules, 'labels': dict(LABELS)}
            else:
                self.resources[kind] = {'public_key': PUBKEY, 'labels': dict(LABELS)}
            return done(argv)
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
        self.spec['ssh_key']['public_key_file'] = str(tmp / 'id.pub')
        env = patch.dict(os.environ, {'HCLOUD_TOKEN_FILE': str(tmp / 'token'), 'TAILSCALE_AUTHKEY_FILE': str(tmp / 'authkey')})
        env.start()
        self.addCleanup(env.stop)

    def apply(self, fake, join_timeout=0, **overrides):
        data = {'server_name': 'nix-os-1', 'server_type': 'cx43', 'location': 'fsn1', 'monthly_cap_eur': 25,
                'approved_by': 'founder', 'approval_ref': 'test', 'expires': '2026-12-31', **overrides}
        path = Path(self.tmp.name) / 'approval.json'
        path.write_text(json.dumps(data))
        with contextlib.redirect_stdout(io.StringIO()):
            return provision.apply(self.spec, path, run=fake, today=dt.date(2026, 12, 5),
                                   sleep=lambda s: None, join_timeout=join_timeout)

    def test_plan_is_offline(self):
        with patch.object(subprocess, 'run', side_effect=AssertionError('plan must not execute')):
            text = provision.plan(self.spec)
        for needle in ('hcloud ssh-key create', 'hcloud firewall create', 'hcloud server create', 'enable-backup',
                       '--type cx43', '--firewall nix-os-host', 'online or not', 'every run', 'describe every resource'):
            self.assertIn(needle, text)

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

    def test_preflight_refusals_buy_nothing(self):
        for fake, message in ((Fake(describe_error='server'), 'could not look up server'),
                              (Fake(other_peer=True), 'already exists'),
                              (Fake(tailnet=(None,)), 'not running'),
                              (Fake(tailnet=('NeedsLogin',)), 'not running'),
                              (Fake(others=[server(name='nix-os-2', backups=True, legacy=True)]), 'exceeds the approved cap')):
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.apply(fake)
            self.assertEqual(fake.mutations(), [])
        self.assertEqual(self.apply(Fake(others=[server(name='nix-os-2', backups=True)]), monthly_cap_eur=40),
                         round(2 * ONE, 2))

    def test_other_server_price_is_fetched_when_list_omits_prices(self):
        other = server(name='existing', server_type={'name': 'cx33', 'prices': None})
        self.assertEqual(self.apply(Fake(others=[other])), round(ONE + 7.0, 2))
        over = Fake(others=[other])
        with self.assertRaisesRegex(Refused, 'exceeds the approved cap'):
            self.apply(over, monthly_cap_eur=20)
        self.assertEqual(over.mutations(), [])

    def test_join_wait_retries_and_billed_messages(self):
        self.assertEqual(self.apply(Fake(tailnet=(False, None, 'NeedsLogin', False, True)), join_timeout=60), ONE)
        with self.assertRaisesRegex(Refused, 'server nix-os-1 failed.*may exist and be billed'):
            self.apply(Fake(fail_create='server'))
        early = Fake(fail_create='firewall')
        with self.assertRaises(Refused) as caught:
            self.apply(early)
        self.assertNotIn('billed', str(caught.exception))
        self.assertNotIn(['server', 'create'], early.mutations())


if __name__ == '__main__':
    unittest.main()
