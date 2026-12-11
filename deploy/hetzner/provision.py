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
import re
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
             '# 3. list labelled snapshots, which are billed outside the cap',
             '# 4. describe every resource first; refuse if any existing one differs from the spec',
             '# 5. before buying a server: require --boot-record matching this cloud-init (sha256 '
             f'{policy.cloud_init_sha256()}), image {spec["image"]} and tag {spec["tailscale_tag"]}; '
             'format in deploy/hetzner/README.md#provision']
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
    except (Exception, KeyboardInterrupt) as exc:  # no failure or Ctrl-C may hide that a server may be billed
        if not attempted:
            raise
        what = 'interrupted' if isinstance(exc, KeyboardInterrupt) else f'unexpected {exc.__class__.__name__}: {exc}'
        raise Refused(f'{what}. {BILLED}') from None


def check_before_create(spec, current, firewall_id, peers_before, boot_record, today):
    """Refuse before any create: partial state, drift, a name already on the tailnet, or no usable boot record."""
    for resource in ('firewall', 'ssh-key'):
        if current['server'] is not None and current[resource] is None:
            raise Refused(f'server exists but its {resource} does not; reconcile by hand after review')
    for resource in current:
        if current[resource] is not None:
            policy.check_existing(resource, current[resource], spec, firewall_id)
    if current['server'] is None and clients.peer_named(spec['name'], peers_before):
        raise Refused(f'a tailnet peer named {spec["name"]} already exists (online or not); remove it in the Tailscale '
                      'admin console before buying a new host')
    if current['server'] is None:
        # Only a purchase needs the boot record; reruns that check an existing server do not.
        print(f'boot record: sha256 {policy.check_boot_record(boot_record, spec, today)}')


def build(spec, run, env, tmp, user_data_text, peers_before, boot_record=None, today=None):
    """Validate every existing resource, then create what is missing."""
    current = {resource: clients.describe(run, env, resource, name) for resource, name, _ in commands(spec)}
    firewall_id = (current['firewall'] or {}).get('id')
    check_before_create(spec, current, firewall_id, peers_before, boot_record, today)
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
    if spec['backups'] and not policy.backups_active(current['server']):
        with billing_warning(True):
            result = run(['hcloud', 'server', 'enable-backup', spec['name']], env)
            if result.returncode != 0:
                raise Refused(f'enabling backups failed: {result.stderr.strip()[:300]}')
            print(f'backups {spec["name"]}: enabled')


def render_vm(spec, hostname, out):
    """Write user-data for the local VM rehearsal under a hostname distinct from the real host, so the test
    node never collides with it. Uses the same template, so the boot record's cloud-init hash still matches."""
    if not re.fullmatch(r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?', hostname or '') or hostname == spec['name']:
        raise Refused(f'--hostname must be a lowercase DNS label other than {spec["name"]}')
    if not out:
        raise Refused('render-vm needs --out')
    authkey_file = os.environ.get('TAILSCALE_AUTHKEY_FILE')
    if not authkey_file:
        raise Refused('set TAILSCALE_AUTHKEY_FILE to a test node key; secrets are never passed as arguments')
    authkey = policy.read_text(authkey_file, 'TAILSCALE_AUTHKEY_FILE', secret=True).strip()
    text = policy.render_user_data(authkey, hostname)
    out = os.path.expanduser(str(out))
    try:  # exclusive create, mode 0600: never overwrites or exposes the key
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Refused(f'{out} already exists; choose a new path') from None
    except OSError as exc:
        raise Refused(f'cannot create {out}: {exc.__class__.__name__}') from None
    with os.fdopen(fd, 'w') as handle:
        handle.write(text)
    print(f'wrote VM user-data for {hostname} to {out} (mode 0600, holds the test key); '
          f'cloud-init sha256 {policy.cloud_init_sha256()}')


def apply(spec, approval_path, boot_record=None, run=clients.run, today=None, sleep=time.sleep,
          join_timeout=clients.JOIN_TIMEOUT):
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
        snapshots = clients.managed_snapshots(run, env)
        if snapshots:
            print(f'warning: {len(snapshots)} managed snapshot(s) are billed outside the cap until deleted: '
                  + '; '.join(snapshots))
        build(spec, run, env, tmp, user_data_text, peers_before, boot_record, today)
    with billing_warning(True):
        try:
            joined = clients.wait_for_tailnet(spec['name'], spec['tailscale_tag'], run, ts_env, join_timeout, sleep)
        except clients.LocalToolUnavailable as exc:
            raise Refused(f'{exc}, so the join cannot be checked from this machine') from None
        if not joined:
            raise Refused(f'{spec["name"]} is not online as a unique peer carrying {spec["tailscale_tag"]}. Likely '
                          'causes: the node key lacks that tag, was already used or has expired; the tailnet ACL hides '
                          'tagged nodes from this machine; or a name collision renamed the node')
    print(f'tailnet {spec["name"]}: online')
    return total


def apply_approved(spec, approval, boot_record):
    if not approval:
        raise Refused('apply needs --approval; the CEO has not approved a purchase')
    apply(spec, approval, boot_record)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=['plan', 'apply', 'render-vm'])
    parser.add_argument('--hostname', help='render-vm: test hostname, distinct from the real host')
    parser.add_argument('--out', type=Path, help='render-vm: new file for the VM user-data')
    parser.add_argument('--spec', type=Path, default=policy.SPEC)
    parser.add_argument('--approval', type=Path, help='CEO purchase approval JSON (required for apply)')
    parser.add_argument('--boot-record', type=Path,
                        help='operator record of the local VM boot and tailnet join (required for apply)')
    args = parser.parse_args(argv)
    try:
        spec = policy.load_spec(args.spec)
        if args.command == 'plan':
            print(plan(spec))
        elif args.command == 'render-vm':
            render_vm(spec, args.hostname, args.out)
        else:
            apply_approved(spec, args.approval, args.boot_record)
    except Refused as exc:
        print(f'refused: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
