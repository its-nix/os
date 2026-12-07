import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('hetzner_policy_test', ROOT / 'deploy/hetzner/policy.py')
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

TODAY = dt.date(2026, 12, 5)
CX43 = {'name': 'cx43', 'prices': [{'location': 'fsn1', 'price_monthly': {'net': '9.0', 'gross': '10.71'}}]}


class HetznerPolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.spec = policy.load_spec()
        self.spec.update(server_type='cx43', backups=True)

    def write(self, name, data):
        path = Path(self.tmp.name) / name
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        return path

    def variant(self, **changes):
        spec = json.loads(json.dumps(self.spec))
        spec.update(changes)
        return self.write('spec.json', spec)

    def approval(self, **overrides):
        data = {'server_name': 'nix-os-1', 'server_type': 'cx43', 'location': 'fsn1', 'monthly_cap_eur': 25,
                'approved_by': 'founder', 'approval_ref': 'test', 'expires': '2026-12-31', **overrides}
        return self.write('approval.json', data)

    def test_only_tailscale_and_icmp_inbound_are_allowed(self):
        for rule in ({'direction': 'in', 'protocol': 'tcp', 'port': '22'},
                     {'direction': 'in', 'protocol': 'tcp', 'port': '22', 'source_ips': ['::/0']},
                     {'direction': 'in', 'protocol': 'tcp', 'port': '20-25', 'source_ips': ['10.0.0.1/32']},
                     {'direction': 'in', 'protocol': 'tcp', 'port': '443'},
                     {'direction': 'in', 'protocol': 'esp'},
                     {'direction': 'out', 'protocol': 'udp', 'port': '41641'}):
            firewall = {'name': 'nix-os-host', 'rules': [rule]}
            with self.subTest(rule=rule), self.assertRaisesRegex(policy.Refused, 'not allowed'):
                policy.load_spec(self.variant(firewall=firewall))

    def test_malformed_spec_values_are_refused_not_tracebacks(self):
        for changes, message in (({'firewall': {'rules': 'nope'}}, 'malformed'), ({'backups': 'false'}, 'true or false'),
                                 ({'ipv4_allowance_eur': -1}, 'at least 0'), ({'ipv4_allowance_eur': float('nan')}, 'finite'),
                                 ({'ipv4_allowance_eur': '1'}, 'finite'), ({'labels': {}}, 'managed-by'),
                                 ({'tailscale_tag': 'nix-os'}, 'tag:name'), ({'tailscale_tag': None}, 'tag:name'),
                                 ({'image': 'ubuntu-22.04'}, 'noble')):
            with self.subTest(changes=changes), self.assertRaisesRegex(policy.Refused, message):
                policy.load_spec(self.variant(**changes))
        for text, message in (('{not json', 'malformed JSON'), ('[1]', 'JSON object')):
            with self.subTest(text=text), self.assertRaisesRegex(policy.Refused, message):
                policy.load_spec(self.write('bad.json', text))
        bad = Path(self.tmp.name) / 'binary'
        bad.write_bytes(b'\xff\xfe')
        with self.assertRaisesRegex(policy.Refused, 'cannot read'):
            policy.read_text(bad, 'token')

    def test_approval_must_name_this_server_and_be_valid(self):
        policy.load_approval(self.approval(), self.spec, TODAY)
        for overrides, message in (({'server_name': 'nix-os-2'}, 'server_name'), ({'server_type': 'cx33'}, 'server_type'),
                                   ({'location': 'nbg1'}, 'location'), ({'approved_by': True}, 'missing approved_by'),
                                   ({'expires': '2026-12-01'}, 'expired'),
                                   ({'expires': 'soon'}, 'ISO date'), ({'expires': 20261231}, 'ISO date'),
                                   ({'monthly_cap_eur': 0}, 'positive'),
                                   ({'monthly_cap_eur': float('inf')}, 'finite'), ({'monthly_cap_eur': True}, 'positive'),
                                   ({'approved_by': ''}, 'missing approved_by'), ({'approval_ref': None}, 'missing approval_ref')):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(policy.Refused, message):
                policy.load_approval(self.approval(**overrides), self.spec, TODAY)

    def test_cost_math_and_price_errors(self):
        self.assertEqual(policy.monthly_cost(CX43, 'fsn1', True, 1.0), round(10.71 * 1.2 + 1.0, 2))
        self.assertEqual(policy.monthly_cost(CX43, 'fsn1', False, 0), 10.71)
        with self.assertRaisesRegex(policy.Refused, 'no price'):
            policy.monthly_cost(CX43, 'hel1', True, 1.0)
        with self.assertRaisesRegex(policy.Refused, 'malformed price'):
            policy.monthly_cost({'prices': [{'location': 'fsn1'}]}, 'fsn1', True, 1.0)
        self.assertEqual(policy.server_location({'location': {'name': 'fsn1'}}), 'fsn1')
        self.assertEqual(policy.server_location({'datacenter': {'location': {'name': 'nbg1'}}}), 'nbg1')

    def test_only_node_auth_keys_reach_user_data(self):
        text = policy.render_user_data('tskey-auth-test', 'nix-os-1')
        self.assertIn('--auth-key=file:/root/.tailscale-authkey --hostname=nix-os-1', text)
        self.assertIn('content: tskey-auth-test', text)
        for key in ('tskey-api-abc', 'tskey-client-abc', 'tskey-abc', 'tskey-auth-a b', '', 'tskey-auth-', 'tskey-auth-a"b',
                    'tskey-auth-a: b', 'tskey-auth-a#b'):
            with self.subTest(key=key), self.assertRaisesRegex(policy.Refused, 'node auth key'):
                policy.render_user_data(key, 'nix-os-1')

    def test_cloud_init_hardens_before_joining_and_keeps_no_secret(self):
        text = (ROOT / 'deploy/hetzner/cloud-init.yaml').read_text()
        for absent in ('tskey-', '--ssh', 'prune', '| sh', '/srv/nix-clean'):
            self.assertNotIn(absent, text)
        for needle in ('docker-buildx', 'PasswordAuthentication no', 'set -eu', 'ufw allow in on tailscale0',
                       "trap 'shred -u /root/.tailscale-authkey", 'DPkg::Lock::Timeout=300', 'curl -fsSL --retry 5',
                       'systemctl is-active --quiet nix-block-metadata.service',
                       'OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j REJECT',
                       'DOCKER-USER -d 169.254.169.254 -j REJECT', 'PartOf=docker.service',
                       'WantedBy=multi-user.target docker.service'):
            self.assertIn(needle, text)
        join = text.index('tailscale up')
        self.assertLess(text.index('ufw --force enable'), join)
        self.assertLess(text.index('is-active --quiet nix-block-metadata'), join)
        # The metadata rules are rechecked after ufw rewrites iptables and before the join.
        recheck = text.index('iptables -C OUTPUT', text.index('ufw --force enable'))
        self.assertLess(recheck, join)
        self.assertLess(text.index('iptables -C DOCKER-USER', recheck), join)
        # The docker group exists only after the package installs, so membership is added in runcmd, not in users.
        self.assertNotIn('groups: [docker]', text)
        self.assertIn('[usermod, -aG, docker, nixos]', text)

    def test_rendered_cloud_init_parses_as_yaml_with_the_expected_structure(self):
        if not shutil.which('ruby'):
            # Only a local machine without Ruby may skip; CI must parse it.
            self.assertFalse(os.environ.get('CI'), 'CI runner lacks Ruby, so the cloud-init YAML is unparsed')
            self.skipTest('needs a YAML parser; Ruby ships one on macOS and GitHub runners')
        text = policy.render_user_data('tskey-auth-test_1-x', 'nix-os-1')
        self.assertTrue(text.startswith('#cloud-config\n'))
        parsed = json.loads(subprocess.run(
            ['ruby', '-ryaml', '-rjson', '-e', 'puts JSON.generate(YAML.safe_load(STDIN.read))'],
            input=text, text=True, capture_output=True, check=True).stdout)
        self.assertEqual(set(parsed), {'package_update', 'package_upgrade', 'packages', 'users', 'swap',
                                       'write_files', 'runcmd'})
        self.assertIn('docker.io', parsed['packages'])
        files = {f['path']: f for f in parsed['write_files']}
        self.assertEqual(files['/root/.tailscale-authkey']['content'].strip(), 'tskey-auth-test_1-x')
        join = files['/usr/local/sbin/nix-join-tailnet']['content']
        self.assertIn('--hostname=nix-os-1', join)
        self.assertTrue(all(isinstance(step, (str, list)) for step in parsed['runcmd']))
        self.assertIn(['usermod', '-aG', 'docker', 'nixos'], parsed['runcmd'])
        # sysstat's install writes ENABLED="false", so collection is enabled after packages and before the service starts.
        enable = ['sed', '-i', 's/^ENABLED=.*/ENABLED="true"/', '/etc/default/sysstat']
        start = next(i for i, step in enumerate(parsed['runcmd']) if 'sysstat' in step and step[0] == 'systemctl')
        self.assertLess(parsed['runcmd'].index(enable), start)
        self.assertNotIn('/etc/default/sysstat', files)

    def test_inventory_gives_every_item_a_disposition(self):
        inventory = json.loads((ROOT / 'deploy/hetzner/inventory.json').read_text())
        allowed = set(inventory['dispositions'])
        for item in inventory['workloads'] + inventory['external_dependencies']:
            self.assertIn(item['disposition'], allowed, item['name'])
            self.assertTrue(item['verify'], item['name'])
        names = ' '.join(w['name'] for w in inventory['workloads'])
        for needle in ('hermes', 'twenty', 'nixos-recovery', 'nixos-approval', 'Algua', 'nixvert', 'T3 repositories',
                       'nixos-reviewer', 'Unleash'):
            self.assertIn(needle, names)
        deps = ' '.join(d['name'] for d in inventory['external_dependencies'])
        for needle in ('GitHub', 'Docker Hub', 'Tailscale', 'Discord', 'Todoist', 'Drive', 'DNS'):
            self.assertIn(needle, deps)
        for credential in inventory['credentials_by_reference']:
            self.assertIn(credential['disposition'], allowed, credential['what'])
            self.assertTrue(credential['where'] and credential['moves'] and credential['verify'])
        credentials = ' '.join(c['what'] for c in inventory['credentials_by_reference'])
        for required in ('DISCORD_BOT_TOKEN', 'Founder GitHub token', 'MCP_T3_API_KEY', 'TWENTY_API_KEY'):
            self.assertIn(required, credentials)


if __name__ == '__main__':
    unittest.main()
