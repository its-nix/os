"""Drift, input and post-create edge cases for the Hetzner host (the main flow is in test_hetzner_apply)."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_hetzner_apply as base

provision, Refused, server, LABELS, PUBKEY = base.provision, base.Refused, base.server, base.LABELS, base.PUBKEY
policy, clients = provision.policy, provision.clients


class SameNamePeer(base.Fake):
    def tailscale(self, argv):
        peers = {'old': {'HostName': 'something-else', 'DNSName': 'nix-os-1.tail.ts.net.', 'Online': False}}
        return base.done(argv, out=json.dumps({'BackendState': 'Running', 'Peer': peers}))


class BrokenAfterCreate(base.Fake):
    """The server is created, then hcloud describes it in an unexpected shape."""

    def __call__(self, argv, env):
        result = super().__call__(argv, env)
        if argv[:3] == ['hcloud', 'server', 'describe'] and 'server' in self.resources:
            return base.done(argv, out=json.dumps({'labels': LABELS, 'public_net': 'unexpected'}))
        return result


class BackupFails(base.Fake):
    def __call__(self, argv, env):
        if argv[1:3] == ['server', 'enable-backup']:
            self.calls.append(argv)
            return base.done(argv, 1, err='quota')
        return super().__call__(argv, env)


class HetznerPreflightTest(unittest.TestCase):
    setUp = base.HetznerApplyTest.setUp
    apply = base.HetznerApplyTest.apply
    approval_file = base.HetznerApplyTest.approval_file
    boot_record = base.HetznerApplyTest.boot_record

    def test_drift_is_refused_before_anything_is_created(self):
        built = base.Fake()
        self.apply(built)
        open_ssh = {'direction': 'in', 'protocol': 'tcp', 'port': '22', 'source_ips': ['0.0.0.0/0']}
        cases = {
            'rules': {'firewall': {**built.resources['firewall'], 'rules': built.rules + [open_ssh]}},
            'firewall labels': {'firewall': {**built.resources['firewall'], 'labels': {}}},
            'key labels': {'ssh-key': {'public_key': PUBKEY, 'labels': {}}},
            'key': {'ssh-key': {'public_key': 'ssh-ed25519 OTHER x', 'labels': LABELS}},
            'type': {'server': server(backups=True, server_type=base.CX33)},
            'location': {'server': server(backups=True, location='nbg1')},
            'image': {'server': server(backups=True, image='debian-12')},
            'firewall missing': {'server': server(backups=True, firewalls=(99,))},
            'extra firewall': {'server': server(backups=True, firewalls=(7, 99))},
            'server labels': {'server': server(backups=True, labels={'owner': 'x'})},
        }
        for label, drift in cases.items():
            fake = base.Fake(existing={**built.resources, **drift}, tailnet=(True,))
            with self.subTest(label), self.assertRaises(Refused):
                self.apply(fake)
            self.assertEqual(fake.mutations(), [])
        fake = base.Fake(existing={'server': server(server_type=base.CX33)})
        with self.assertRaises(Refused):
            self.apply(fake)
        self.assertEqual(fake.mutations(), [])

    def test_online_requires_a_unique_host_with_the_approved_tag(self):
        peer = {'HostName': 'nix-os-1', 'Online': True}
        self.assertFalse(clients.peer_online('nix-os-1', {'a': peer}, 'tag:nix-os'))
        tagged = {**peer, 'Tags': ['tag:nix-os']}
        self.assertTrue(clients.peer_online('nix-os-1', {'a': tagged}, 'tag:nix-os'))
        self.assertFalse(clients.peer_online('nix-os-1', {'a': tagged}, 'tag:other'))
        # A stale offline node with the same name does not hide the new host; two online tagged hosts do.
        stale = {**tagged, 'Online': False}
        self.assertTrue(clients.peer_online('nix-os-1', {'a': peer, 'b': tagged, 'c': stale}, 'tag:nix-os'))
        self.assertFalse(clients.peer_online('nix-os-1', {'a': tagged, 'b': dict(tagged)}, 'tag:nix-os'))

    def test_join_wait_stops_at_once_when_tailscale_is_missing(self):
        def missing(argv, env):
            raise clients.LocalToolUnavailable('tailscale is not installed')
        slept = []
        with self.assertRaisesRegex(Refused, 'not installed'):
            clients.wait_for_tailnet('nix-os-1', 'tag:nix-os', missing, {}, timeout=1800, sleep=slept.append)
        self.assertEqual(slept, [])
        # The real runner raises that type for a missing binary.
        with patch.object(subprocess, 'run', side_effect=FileNotFoundError()), \
                self.assertRaises(clients.LocalToolUnavailable):
            clients.run(['tailscale', 'status', '--json'], {})

    def test_offline_peer_with_the_host_name_blocks_a_purchase(self):
        fake = SameNamePeer()
        with self.assertRaisesRegex(Refused, 'already exists \\(online or not\\)'):
            self.apply(fake)
        self.assertEqual(fake.mutations(), [])

    def test_active_backups_outside_spec_block_reuse(self):
        built = base.Fake()
        self.apply(built)
        self.spec['backups'] = False
        fake = base.Fake(existing=built.resources, tailnet=(True,))
        with self.assertRaisesRegex(Refused, 'active backups'):
            self.apply(fake)
        self.assertEqual(fake.mutations(), [])

    def test_unexpected_output_after_create_still_warns_about_billing(self):
        with self.assertRaisesRegex(Refused, 'unexpected .*may exist and be billed'):
            self.apply(BrokenAfterCreate())

    def test_failed_backup_enable_reports_a_billed_server(self):
        with self.assertRaisesRegex(Refused, 'enabling backups failed: quota.*billed'):
            self.apply(BackupFails())

    def test_bad_secrets_refuse_before_any_call_and_never_echo_the_value(self):
        tmp, secret = Path(self.tmp.name), 'hc-a-token-pasted-by-mistake'
        (tmp / 'empty').write_text('\n')
        for env, message in (({'HCLOUD_TOKEN_FILE': str(tmp / 'empty')}, 'empty'),
                             ({'HCLOUD_TOKEN_FILE': secret}, 'cannot read HCLOUD_TOKEN_FILE:'),
                             ({'TAILSCALE_AUTHKEY_FILE': secret}, 'cannot read TAILSCALE_AUTHKEY_FILE:'),
                             ({'TAILSCALE_AUTHKEY_FILE': ''}, 'set HCLOUD_TOKEN_FILE')):
            fake = base.Fake()
            with self.subTest(env=list(env)), patch.dict(os.environ, env), self.assertRaisesRegex(Refused, message) as c:
                self.apply(fake)
            self.assertNotIn(secret, str(c.exception))
            self.assertEqual([call for call in fake.calls if call[0] == 'hcloud'], [])

    def test_spec_name_and_public_key_are_validated(self):
        for name in ('nix-os-1; rm -rf /', 'Nix', '-bad', 'a' * 64):
            spec = json.loads(json.dumps(self.spec))
            spec['name'] = name
            path = Path(self.tmp.name) / 'spec.json'
            path.write_text(json.dumps(spec))
            with self.subTest(name=name), self.assertRaisesRegex(Refused, 'DNS label'):
                policy.load_spec(path)
        private = '-----BEGIN OPENSSH ' + 'PRIVATE KEY-----\nabc\n'  # split so the repo secret scan stays quiet
        for text in (private, 'not a key', 'ssh-ed25519 A x\nssh-rsa B y'):
            Path(self.spec['ssh_key']['public_key_file']).write_text(text)
            fake = base.Fake()
            with self.subTest(text=text[:12]), self.assertRaisesRegex(Refused, 'single OpenSSH public key'):
                self.apply(fake)
            self.assertEqual(fake.calls, [])

    def test_cli_output_shapes_and_failures_are_refusals(self):
        with self.assertRaisesRegex(Refused, 'did not return a list'):
            clients.managed_monthly_total(lambda argv, env: base.done(argv, out=''), {}, self.spec, 'nix-os-1')
        bad = {'name': 'cx43', 'prices': [{'location': 'fsn1', 'price_monthly': {'gross': 'nan'}}]}
        with self.assertRaisesRegex(Refused, 'malformed price'):
            policy.monthly_cost(bad, 'fsn1', True, 1.0)
        for error in (FileNotFoundError(), subprocess.TimeoutExpired(['hcloud'], 120)):
            with self.subTest(error=type(error).__name__), patch.object(subprocess, 'run', side_effect=error), \
                    self.assertRaises(Refused):
                clients.run(['hcloud', 'server', 'list'], {})
        # Creating a server waits for Hetzner's action, so it gets a longer limit than lookups.
        self.assertEqual(clients.call_timeout(['hcloud', 'server', 'create', '--name', 'x']), clients.CREATE_TIMEOUT)
        self.assertEqual(clients.call_timeout(['hcloud', 'server', 'list']), clients.CALL_TIMEOUT)
        with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired(['hcloud'], 900)) as called, \
                self.assertRaisesRegex(Refused, 'timed out after 900s; the resource may exist now'):
            clients.run(['hcloud', 'server', 'create', '--name', 'x'], {})
        self.assertEqual(called.call_args.kwargs['timeout'], clients.CREATE_TIMEOUT)

    def test_cli_refusals_exit_2_without_tracebacks(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(provision.main(['apply']), 2)
            self.assertEqual(provision.main(['plan', '--spec', str(Path(self.tmp.name) / 'missing.json')]), 2)
        self.assertIn('refused: apply needs --approval', err.getvalue())
        self.assertIn('refused: cannot read host spec', err.getvalue())


if __name__ == '__main__':
    unittest.main()
