#!/usr/bin/env python3
"""Provision the Nix OS host on Hetzner Cloud with the official `hcloud` CLI.

`plan` is offline. `apply` needs a token file, a node auth key, a running local Tailscale, a CEO
approval for this server and live prices within its total cap. It validates every existing resource
before the first create and ends every run by confirming the host is online on the tailnet. Nothing
here deletes, rebuilds or resizes a server. See README.md.
"""
import argparse
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time

_spec = importlib.util.spec_from_file_location('hetzner_clients', Path(__file__).resolve().parent / 'clients.py')
clients = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clients)
policy = clients.policy  # one module instance, so Refused is the same class everywhere
Refused = policy.Refused

BILLED = ('The server may exist and be billed. Rerunning apply never buys a second server, but it cannot repair a host '
          'that failed to join; see "Break-glass access" in deploy/hetzner/README.md')


def commands(spec, user_data='<rendered cloud-init>'):
    """The ordered hcloud steps: (resource, name, create argv). Each is created only when absent."""
    fw, key = spec['firewall'], spec['ssh_key']
    labels = [a for k, v in sorted(spec['labels'].items()) for a in ('--label', f'{k}={v}')]
    return [
        ('ssh-key', key['name'], ['hcloud', 'ssh-key', 'create', '--name', key['name'],
                                  '--public-key-from-file', os.path.expanduser(key['public_key_file']), *labels]),
        ('firewall', fw['name'], ['hcloud', 'firewall', 'create', '--name', fw['name'],
                                  '--rules-file', '<firewall rules>', *labels]),
        ('server', spec['name'], ['hcloud', 'server', 'create', '--name', spec['name'], '--type', spec['server_type'],
                                  '--image', spec['image'], '--location', spec['location'], '--ssh-key', key['name'],
                                  '--firewall', fw['name'], '--user-data-from-file', user_data, *labels]),
    ]


def plan(spec):
    lines = [f'# Hetzner plan for {spec["name"]} ({spec["server_type"]}, {spec["location"]}); nothing is executed',
             '# 1. confirm local Tailscale is Running and no peer, online or not, already uses the host name',
             f'# 2. read live prices and every server labelled {policy.MANAGED}; refuse above the approved total cap',
             '# 3. describe every resource first; refuse if any existing one differs from the spec']
    for resource, name, create in commands(spec):
        lines += [f'# {resource} {name}: create only if `hcloud {resource} describe {name} -o json` says not found',
                  shlex.join(create)]
    if spec['backups']:
        lines.append(f'hcloud server enable-backup {spec["name"]}  # only while backups are off')
    lines.append(f'# finally, on every run: wait up to {clients.JOIN_TIMEOUT // 60} min for `{spec["name"]}` '
                 'to be online in `tailscale status --json` (it joins after the join script hardens the host)')
    lines.append('# firewall rules: ' + json.dumps(policy.firewall_rules(spec)))
    return '\n'.join(lines)


@contextmanager
def billing_warning(attempted):
    try:
        yield
    except Refused as exc:
        raise Refused(f'{exc}. {BILLED}' if attempted else str(exc)) from None
    except Exception as exc:  # unexpected hcloud output must not hide that a server may be billed
        if not attempted:
            raise
        raise Refused(f'unexpected {exc.__class__.__name__}: {exc}. {BILLED}') from None


def build(spec, run, env, tmp, user_data_text, peers_before):
    """Validate every existing resource, then create what is missing."""
    current = {resource: clients.describe(run, env, resource, name) for resource, name, _ in commands(spec)}
    firewall_id = (current['firewall'] or {}).get('id')
    if current['server'] is not None and current['firewall'] is None:
        raise Refused('server exists but its firewall does not; reconcile by hand after review')
    for resource in current:
        if current[resource] is not None:
            policy.check_existing(resource, current[resource], spec, firewall_id)
    if current['server'] is None and clients.peer_named(spec['name'], peers_before):
        raise Refused(f'a tailnet peer named {spec["name"]} already exists (online or not); remove it in the Tailscale '
                      'admin console before buying a new host')
    user_data, rules = Path(tmp) / 'user-data.yaml', Path(tmp) / 'rules.json'
    user_data.touch(mode=0o600)
    user_data.write_text(user_data_text)
    rules.write_text(json.dumps([{k: v for k, v in r.items() if v is not None} for r in policy.firewall_rules(spec)]))
    attempted = current['server'] is not None
    for resource, name, create in commands(spec, str(user_data)):
        if current[resource] is not None:
            print(f'{resource} {name}: exists and matches')
            continue
        attempted = attempted or resource == 'server'
        with billing_warning(attempted):
            result = run([str(rules) if a == '<firewall rules>' else a for a in create], env)
            if result.returncode != 0:
                raise Refused(f'{resource} {name} failed: {result.stderr.strip()[:500]}')
            current[resource] = clients.describe(run, env, resource, name)
            if current[resource] is None:
                raise Refused(f'{resource} {name} was not readable after create')
            firewall_id = (current['firewall'] or {}).get('id')
            policy.check_existing(resource, current[resource], spec, firewall_id)
            print(f'{resource} {name}: created')
    if spec['backups'] and current['server'].get('backup_window') is None:
        with billing_warning(True):
            result = run(['hcloud', 'server', 'enable-backup', spec['name']], env)
            if result.returncode != 0:
                raise Refused(f'enabling backups failed: {result.stderr.strip()[:300]}')
            print(f'backups {spec["name"]}: enabled')


def apply(spec, approval_path, run=clients.run, today=None, sleep=time.sleep, join_timeout=clients.JOIN_TIMEOUT):
    token_file, authkey_file = os.environ.get('HCLOUD_TOKEN_FILE'), os.environ.get('TAILSCALE_AUTHKEY_FILE')
    if not token_file or not authkey_file:
        raise Refused('set HCLOUD_TOKEN_FILE and TAILSCALE_AUTHKEY_FILE; secrets are never passed as arguments')
    token = policy.read_text(token_file, 'HCLOUD_TOKEN_FILE', secret=True).strip()
    if not token:
        raise Refused('HCLOUD_TOKEN_FILE is empty')
    policy.public_key(spec)
    approval = policy.load_approval(approval_path, spec, today)
    authkey = policy.read_text(authkey_file, 'TAILSCALE_AUTHKEY_FILE', secret=True).strip()
    user_data_text = policy.render_user_data(authkey, spec['name'])
    ts_env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': os.environ.get('HOME', '/tmp')}
    peers_before = clients.tailnet_peers(run, ts_env)
    with tempfile.TemporaryDirectory() as tmp:
        # An empty, private config: hcloud can only use this token, never an active local context.
        env = {'PATH': ts_env['PATH'], 'HOME': tmp, 'HCLOUD_CONFIG': str(Path(tmp) / 'cli.toml'), 'HCLOUD_TOKEN': token}
        new = clients.new_server_cost(run, env, spec)
        total = policy.check_cap(round(new + clients.managed_monthly_total(run, env, spec, spec['name']), 2), approval)
        print(f'price check: €{total}/month for all managed servers, within cap €{approval["monthly_cap_eur"]} '
              f'({approval["approval_ref"]})')
        build(spec, run, env, tmp, user_data_text, peers_before)
    if not clients.wait_for_tailnet(spec['name'], run, ts_env, join_timeout, sleep):
        raise Refused(f'{spec["name"]} is not online on the tailnet, so its join script did not finish. {BILLED}')
    print(f'tailnet {spec["name"]}: online')
    return total


def apply_approved(spec, approval):
    if not approval:
        raise Refused('apply needs --approval; the CEO has not approved a purchase')
    apply(spec, approval)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=['plan', 'apply'])
    parser.add_argument('--spec', type=Path, default=policy.SPEC)
    parser.add_argument('--approval', type=Path, help='CEO purchase approval JSON (required for apply)')
    args = parser.parse_args(argv)
    try:
        spec = policy.load_spec(args.spec)
        if args.command == 'plan':
            print(plan(spec))
        else:
            apply_approved(spec, args.approval)
    except Refused as exc:
        print(f'refused: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
