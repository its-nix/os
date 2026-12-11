"""Thin wrappers around the `hcloud` and `tailscale` CLIs. Every call goes through an injectable `run`."""
import importlib.util
import json
from pathlib import Path
import shlex
import subprocess
import time

_spec = importlib.util.spec_from_file_location('hetzner_policy', Path(__file__).resolve().parent / 'policy.py')
policy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(policy)
Refused = policy.Refused


class LocalToolUnavailable(Refused):
    """The operator's own CLI is missing or local Tailscale is not running. Waiting cannot fix it."""


JOIN_TIMEOUT = 1800  # first boot runs package_upgrade and the Docker install before the join
CALL_TIMEOUT = 120
CREATE_TIMEOUT = 900  # hcloud waits for the server create action, which can take minutes


def call_timeout(argv):
    return CREATE_TIMEOUT if argv[:3] == ['hcloud', 'server', 'create'] else CALL_TIMEOUT


def run(argv, env):
    timeout = call_timeout(argv)
    try:
        return subprocess.run(argv, env=env, text=True, capture_output=True, check=False, timeout=timeout)
    except FileNotFoundError:
        raise LocalToolUnavailable(f'{argv[0]} is not installed') from None
    except subprocess.TimeoutExpired:
        raise Refused(f'{shlex.join(argv[:3])} timed out after {timeout}s; the resource may exist now') from None


def parse(result, what):
    try:
        return json.loads(result.stdout or 'null')
    except ValueError:
        raise Refused(f'{what} returned malformed JSON') from None


# The exact "not found" line, recorded from hcloud 1.72.1 on 2026-12-06. Any other wording refuses
# rather than being read as "absent", which could otherwise buy a duplicate server.
NOT_FOUND = {'server': 'Server', 'firewall': 'Firewall', 'ssh-key': 'SSH Key', 'server-type': 'Server Type'}


def describe(run, env, resource, name):
    """The resource's JSON, or None only when hcloud says exactly that it does not exist."""
    result = run(['hcloud', resource, 'describe', name, '-o', 'json'], env)
    if result.returncode == 0:
        data = parse(result, f'hcloud {resource} describe')
        if not isinstance(data, dict):
            raise Refused(f'hcloud {resource} describe returned no object')
        return data
    label = NOT_FOUND.get(resource)
    if label and result.returncode == 1 and result.stderr.strip() == f'hcloud: {label} not found: {name}':
        return None
    raise Refused(f'could not look up {resource} {name}: {result.stderr.strip()[:300]}')


def live_server_type(run, env, name):
    if not isinstance(name, str) or not name:
        raise Refused('missing server type for live pricing')
    data = describe(run, env, 'server-type', name)
    if data is None or data.get('name') != name:
        raise Refused('could not read the live server price; nothing was created')
    return data


def new_server_cost(run, env, spec):
    return policy.monthly_cost(live_server_type(run, env, spec['server_type']), spec['location'], spec['backups'],
                               spec.get('ipv4_allowance_eur', 1.0))


@policy.expected_shape('hcloud server list')
def managed_monthly_total(run, env, spec, exclude):
    result = run(['hcloud', 'server', 'list', '-l', policy.MANAGED, '-o', 'json'], env)
    if result.returncode != 0:
        raise Refused('could not list managed servers; nothing was created')
    servers = parse(result, 'hcloud server list')
    if not isinstance(servers, list):
        raise Refused('hcloud server list did not return a list; nothing was created')
    total = 0.0
    for server in servers:
        if server.get('name') != exclude:
            server_type = live_server_type(run, env, (server.get('server_type') or {}).get('name'))
            total += policy.monthly_cost(server_type, policy.server_location(server),
                                         policy.backups_active(server), spec.get('ipv4_allowance_eur', 1.0))
    return round(total, 2)


@policy.expected_shape('hcloud image list')
def managed_snapshots(run, env):
    """Labelled manual snapshots. They are billed per GB outside the server cap until deleted."""
    result = run(['hcloud', 'image', 'list', '--type', 'snapshot', '-l', policy.MANAGED, '-o', 'json'], env)
    if result.returncode != 0:
        raise Refused('could not list managed snapshots; nothing was created')
    images = parse(result, 'hcloud image list')
    if not isinstance(images, list):
        raise Refused('hcloud image list did not return a list; nothing was created')
    return [f'{i.get("description") or i.get("id")} ({i.get("image_size") or "?"} GB)' for i in images]


def tailnet_peers(run, env):
    """Peers of a running, logged-in local Tailscale. `status --json` exits 0 even when stopped."""
    result = run(['tailscale', 'status', '--json'], env)
    if result.returncode != 0:
        raise Refused(f'tailscale status failed: {result.stderr.strip()[:200]}')
    status = parse(result, 'tailscale status')
    if not isinstance(status, dict) or status.get('BackendState') != 'Running':
        raise LocalToolUnavailable('local Tailscale is not running and logged in')
    peers = status.get('Peer') or {}
    if not isinstance(peers, dict) or not all(map(_valid_peer, peers.values())):
        raise Refused('tailscale status peers have an unexpected shape')
    return peers


def _valid_peer(peer):
    """The fields read below have the expected types, or are absent or null."""
    return isinstance(peer, dict) and all(isinstance(peer.get(field), (kind, type(None))) for field, kind in
                                          (('HostName', str), ('DNSName', str), ('Online', bool), ('Tags', list)))


def peer_online(name, peers, tag):
    """Exactly one online peer with this host name carries the tag, so a stale offline node of the same name
    does not hide the host. Assumes Tailscale suffixes only the DNS name on a collision and keeps HostName;
    the rehearsal records this."""
    matches = [p for p in peers.values() if p.get('HostName') == name and p.get('Online') is True
               and tag in (p.get('Tags') or [])]
    return len(matches) == 1


def peer_named(name, peers):
    """Any peer, online or not, whose host name or first DNS label is `name`."""
    return any(p.get('HostName') == name or (p.get('DNSName') or '').split('.')[0] == name for p in peers.values())


def wait_for_tailnet(name, tag, run, env, timeout=JOIN_TIMEOUT, sleep=time.sleep):
    """True once `name` is online carrying `tag`. Transient status errors are retried until the deadline."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            if peer_online(name, tailnet_peers(run, env), tag):
                return True
        except LocalToolUnavailable:
            raise
        except Refused:
            pass  # transient status or JSON errors are retried until the deadline
        if time.monotonic() >= deadline:
            return False
        sleep(15)
