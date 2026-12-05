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

JOIN_TIMEOUT = 900
CALL_TIMEOUT = 120


def run(argv, env):
    try:
        return subprocess.run(argv, env=env, text=True, capture_output=True, check=False, timeout=CALL_TIMEOUT)
    except FileNotFoundError:
        raise Refused(f'{argv[0]} is not installed') from None
    except subprocess.TimeoutExpired:
        raise Refused(f'{shlex.join(argv[:3])} timed out after {CALL_TIMEOUT}s') from None


def parse(result, what):
    try:
        return json.loads(result.stdout or 'null')
    except ValueError:
        raise Refused(f'{what} returned malformed JSON') from None


def describe(run, env, resource, name):
    """The resource's JSON, or None only when hcloud says it does not exist."""
    result = run(['hcloud', resource, 'describe', name, '-o', 'json'], env)
    if result.returncode == 0:
        data = parse(result, f'hcloud {resource} describe')
        if not isinstance(data, dict):
            raise Refused(f'hcloud {resource} describe returned no object')
        return data
    if 'not found' in result.stderr.lower():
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
                                         server.get('backup_window') is not None, spec.get('ipv4_allowance_eur', 1.0))
    return round(total, 2)


def tailnet_peers(run, env):
    """Peers of a running, logged-in local Tailscale. `status --json` exits 0 even when stopped."""
    result = run(['tailscale', 'status', '--json'], env)
    status = parse(result, 'tailscale status') if result.returncode == 0 else None
    if not isinstance(status, dict) or status.get('BackendState') != 'Running':
        raise Refused('local Tailscale is not running and logged in')
    return status.get('Peer') or {}


def peer_online(name, peers):
    matches = [p for p in peers.values() if p.get('HostName') == name]
    return (len(matches) == 1 and matches[0].get('Online') is True
            and 'tag:nix-os' in (matches[0].get('Tags') or []))


def peer_named(name, peers):
    """Any peer, online or not, whose host name or first DNS label is `name`."""
    return any(p.get('HostName') == name or (p.get('DNSName') or '').split('.')[0] == name for p in peers.values())


def wait_for_tailnet(name, run, env, timeout=JOIN_TIMEOUT, sleep=time.sleep):
    """True once `name` is online. Transient status errors are retried until the deadline."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            if peer_online(name, tailnet_peers(run, env)):
                return True
        except Refused:
            pass
        if time.monotonic() >= deadline:
            return False
        sleep(15)
