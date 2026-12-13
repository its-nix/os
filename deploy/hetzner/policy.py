"""Pure checks for the Hetzner host: spec, approval, cap and drift. No I/O beyond reading files."""
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import math
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = HERE / 'host.json'
CLOUD_INIT = HERE / 'cloud-init.yaml'
TAILSCALE_PLACEHOLDER = '__TAILSCALE_AUTHKEY_FILE_CONTENT__'
APPROVAL_FIELDS = ('server_name', 'server_type', 'location', 'monthly_cap_eur', 'approved_by', 'approval_ref', 'expires')
MANAGED = 'managed-by=deploy-hetzner'
# The only inbound traffic: Tailscale and ICMP. SSH and admin go over the tailnet. Public ingress
# (for example Algua's HTTPS) needs its own reviewed change to this list, the host ufw and DNS.
ALLOWED_INBOUND = {('udp', '41641'), ('icmp', None)}
ANY = ['0.0.0.0/0', '::/0']


class Refused(Exception):
    pass


@contextmanager
def expected_shape(what):
    """Used as a decorator: valid JSON in a shape the code does not expect is a refusal, not a traceback."""
    try:
        yield
    except (AttributeError, KeyError, TypeError) as exc:
        raise Refused(f'{what} has an unexpected shape ({exc.__class__.__name__}: {exc})') from None


def read_text(path, what, secret=False):
    """File text. For secret files the error names only the variable, in case it holds the secret itself."""
    try:
        return Path(os.path.expanduser(str(path))).read_text()
    except (OSError, UnicodeError) as exc:
        raise Refused(f'cannot read {what}' + ('' if secret else f' {path}') + f': {exc.__class__.__name__}') from None


def public_key(spec):
    """The operator's public key, refusing anything that is not one line of `ssh-…` or `ecdsa-…`."""
    text = read_text(spec['ssh_key']['public_key_file'], 'operator public key file').strip()
    if '\n' in text or 'PRIVATE KEY' in text or not text.startswith(('ssh-', 'ecdsa-', 'sk-')):
        raise Refused('ssh_key.public_key_file must be a single OpenSSH public key, never a private key')
    return text


def read_json(path, what):
    try:
        data = json.loads(read_text(path, what))
    except ValueError:
        raise Refused(f'cannot read {what} {path}: malformed JSON') from None
    if not isinstance(data, dict):
        raise Refused(f'{what} {path} must be a JSON object')
    return data


def firewall_rules(spec):
    """Normalized rules exactly as Hetzner stores them; validation runs on this form."""
    rules = []
    for rule in spec['firewall']['rules']:
        out = {'direction': rule.get('direction'), 'protocol': rule.get('protocol'),
               'source_ips': sorted(rule.get('source_ips') or ANY), 'port': rule.get('port')}
        if out['direction'] != 'in' or (out['protocol'], out['port']) not in ALLOWED_INBOUND:
            raise Refused(f'inbound {out["protocol"]} port {out["port"]} is not allowed; SSH and admin go over the tailnet')
        rules.append(out)
    return rules


def _finite(value, minimum):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value >= minimum


def load_spec(path=SPEC):
    spec = read_json(path, 'host spec')
    try:
        for key in ('name', 'server_type', 'image', 'location', 'labels', 'firewall', 'ssh_key', 'backups', 'tailscale_tag'):
            if key not in spec:
                raise Refused(f'host spec is missing {key}')
        if not re.fullmatch(r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?', str(spec['name'])):
            raise Refused('host spec name must be a lowercase DNS label; it is written into a root shell script')
        if spec['labels'].get('managed-by') != MANAGED.split('=')[1]:
            raise Refused(f'host spec labels must include {MANAGED}')
        if not isinstance(spec['tailscale_tag'], str) or not re.fullmatch(r'tag:[a-z0-9][a-z0-9-]*', spec['tailscale_tag']):
            raise Refused('host spec tailscale_tag must look like tag:name; the node key must carry it')
        if spec['image'] != 'ubuntu-24.04':
            raise Refused('host spec image must be ubuntu-24.04: cloud-init.yaml installs Tailscale from its noble repository')
        if not isinstance(spec['backups'], bool):
            raise Refused('host spec backups must be true or false')
        if not _finite(spec.get('ipv4_allowance_eur', 1.0), 0):
            raise Refused('host spec ipv4_allowance_eur must be a finite number of at least 0')
        spec['ssh_key']['name'], spec['ssh_key']['public_key_file'], spec['firewall']['name']
        firewall_rules(spec)
    except (KeyError, TypeError, AttributeError) as exc:
        raise Refused(f'host spec is malformed: {exc.__class__.__name__} {exc}') from None
    return spec


def load_approval(path, spec, today=None):
    """Return the approval when it covers this exact server and has not expired."""
    approval = read_json(path, 'approval')
    missing = [f for f in APPROVAL_FIELDS if not isinstance(approval.get(f), (str, int, float)) or approval.get(f) == ''
               or (f != 'monthly_cap_eur' and isinstance(approval.get(f), bool))]
    if missing:
        raise Refused(f'approval is missing {", ".join(missing)}')
    for field, key in (('server_name', 'name'), ('server_type', 'server_type'), ('location', 'location')):
        if approval[field] != spec[key]:
            raise Refused(f'approval covers {field}={approval[field]}, spec has {spec[key]}')
    if not isinstance(approval['expires'], str):
        raise Refused('approval expires must be an ISO date')
    try:
        expires = dt.date.fromisoformat(approval['expires'])
    except ValueError:
        raise Refused('approval expires must be an ISO date') from None
    if expires < (today or dt.date.today()):
        raise Refused(f'approval expired on {approval["expires"]}')
    if not _finite(approval['monthly_cap_eur'], 0) or approval['monthly_cap_eur'] == 0:
        raise Refused('monthly_cap_eur must be a positive finite number')
    return approval


def monthly_price(server_type_json, location):
    try:
        for price in (server_type_json or {}).get('prices', []):
            if price.get('location') == location:
                value = float(price['price_monthly']['gross'])
                break
        else:
            value = None
    except (KeyError, TypeError, AttributeError, ValueError):
        raise Refused('hcloud returned a malformed price list') from None
    if value is None:
        raise Refused(f'no price for {(server_type_json or {}).get("name")} in {location}')
    if not _finite(value, 0):
        raise Refused('hcloud returned a malformed price list')
    return value


def backups_active(server):
    """The Hetzner Cloud API documents `backup_window` as null when backups are disabled. Null and an empty
    string both count as off. This is not yet pinned by a real server fixture, which needs a purchased server;
    the rehearsal records one. A wrong guess fails safe: a rerun refuses as drift and the cost is overstated."""
    return bool(server.get('backup_window'))


def monthly_cost(server_type_json, location, backups, ipv4_allowance_eur):
    """Gross monthly EUR (Hetzner bills in EUR) for one server: list price, +20% backups, + IPv4.

    The primary IPv4 is billed apart from the server type; `ipv4_allowance_eur` is a deliberate
    margin above its published price rather than a live read.
    """
    return round(monthly_price(server_type_json, location) * (1.2 if backups else 1.0) + ipv4_allowance_eur, 2)


def server_location(server):
    """Location name from either API shape: top-level `location` or the older `datacenter.location`."""
    return ((server.get('location') or {}).get('name')
            or ((server.get('datacenter') or {}).get('location') or {}).get('name'))


def check_cap(cost, approval):
    if cost > approval['monthly_cap_eur']:
        raise Refused(f'estimated €{cost}/month exceeds the approved cap €{approval["monthly_cap_eur"]}')
    return cost


@expected_shape('an existing hcloud resource')
def check_existing(resource, current, spec, firewall_id=None):
    """Refuse to adopt a resource that differs from the spec, including its managed labels."""
    labels = current.get('labels') or {}
    if any(labels.get(k) != v for k, v in spec['labels'].items()):
        raise Refused(f'{resource} exists without the managed labels')
    if resource == 'ssh-key':
        local = read_text(spec['ssh_key']['public_key_file'], 'public key').split()[:2]
        if (current.get('public_key') or '').split()[:2] != local:
            raise Refused('ssh-key exists with a different public key')
    elif resource == 'firewall':
        live = sorted(json.dumps({'direction': r.get('direction'), 'protocol': r.get('protocol'),
                                  'source_ips': sorted(r.get('source_ips') or []), 'port': r.get('port')},
                                 sort_keys=True) for r in current.get('rules') or [])
        if live != sorted(json.dumps(r, sort_keys=True) for r in firewall_rules(spec)):
            raise Refused('firewall exists with different rules; reconcile it by hand after review')
    elif resource == 'server':
        if not spec['backups'] and backups_active(current):
            raise Refused('server has active backups outside the spec; reconcile the budget before applying')
        checks = {
            'type': ((current.get('server_type') or {}).get('name'), spec['server_type']),
            'location': (server_location(current), spec['location']),
            'image': ((current.get('image') or {}).get('name'), spec['image']),
            'firewalls': (sorted(f.get('id') for f in (current.get('public_net') or {}).get('firewalls') or []), [firewall_id]),
        }
        for what, (have, want) in checks.items():
            if have != want:
                raise Refused(f'server exists with a different {what}: {have!r}, expected {want!r}')


def cloud_init_sha256():
    return hashlib.sha256(CLOUD_INIT.read_bytes()).hexdigest()


BOOT_RECORD_MAX_AGE_DAYS = 14


def check_boot_record(path, spec, today=None):
    """The operator's JSON record of a local VM boot of this cloud-init and its tailnet join.

    It is still the operator's own statement, so it cannot prove the boot happened. It does refuse a
    record from an older template, another image or tag, a failed join, or a tag the operator machine
    could not see, which the post-purchase join check depends on. Returns the record's SHA-256."""
    if not path:
        raise Refused('buying a server needs --boot-record: boot the rendered cloud-init in a local VM and record '
                      'the join first; nothing was created')
    record = read_json(path, 'boot record')
    expected = {'cloud_init_sha256': cloud_init_sha256(), 'image': spec['image'], 'tailnet_joined': True,
                'tag_seen_from_operator': spec['tailscale_tag'], 'nixos_in_docker_group': True}
    for field, value in expected.items():
        if record.get(field) != value or type(record.get(field)) is not type(value):
            raise Refused(f'boot record {field} must be {json.dumps(value)}; boot the current cloud-init again and '
                          'record the result; nothing was created')
    if not isinstance(record.get('booted_on'), str):
        raise Refused('boot record booted_on must be an ISO date; nothing was created')
    try:
        booted = dt.date.fromisoformat(record['booted_on'])
    except ValueError:
        raise Refused('boot record booted_on must be an ISO date; nothing was created') from None
    age = ((today or dt.date.today()) - booted).days
    if not -1 <= age <= BOOT_RECORD_MAX_AGE_DAYS:  # one day ahead tolerates time-zone skew
        raise Refused(f'boot record booted_on must be within the last {BOOT_RECORD_MAX_AGE_DAYS} days; boot the current '
                      'cloud-init again; nothing was created')
    return hashlib.sha256(Path(os.path.expanduser(str(path))).read_bytes()).hexdigest()


def render_user_data(authkey, hostname):
    text = CLOUD_INIT.read_text()
    if TAILSCALE_PLACEHOLDER not in text or '__HOSTNAME__' not in text:
        raise Refused('cloud-init template lost its placeholders')
    # Only a node auth key: API tokens (tskey-api-) and OAuth secrets (tskey-client-) must never
    # reach user-data, which stays readable on the host.
    # The key lands in a YAML scalar, so allow only the characters Tailscale keys use.
    if not re.fullmatch(r'tskey-auth-[A-Za-z0-9_-]+', authkey):
        raise Refused('TAILSCALE_AUTHKEY_FILE must hold a single-use node auth key (tskey-auth-…)')
    return text.replace(TAILSCALE_PLACEHOLDER, authkey).replace('__HOSTNAME__', hostname)
