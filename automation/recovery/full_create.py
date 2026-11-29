#!/usr/bin/env python3
"""Capture, restore-check and privately publish the running native OS. Preview by default."""

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import uuid

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
spec = importlib.util.spec_from_file_location('full_restore', HERE / 'full_restore.py')
state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(state)
Refusal = state.Refusal
CONTAINERS = ['nixos-hermes', 'nixos-t3', 'nixos-reviewer', 'nixos-hindsight']  # Paperclip retired: archived state only
CRM_CONTAINERS = ['nixos-twenty-worker', 'nixos-twenty-server', 'nixos-twenty-db', 'nixos-twenty-redis']
# Probe image for a restored Twenty database, independent of whether the profile is active now
# (a test keeps it equal to deploy/compose.yaml).
CRM_SERVICES = ['twenty-db', 'twenty-redis', 'twenty-server', 'twenty-worker']
TWENTY_DB_IMAGE = 'postgres@sha256:ce3efec6bc404f6b15ebf5d9bed6b45a9d4655aea238d7dacc3467ccb05a1175'


def crm_enabled(root=Path('/srv/nix-clean')):
    flag = root / 'twenty' / 'ENABLED'
    return flag.is_file() and not flag.is_symlink()


def containers(root=Path('/srv/nix-clean')):
    return CONTAINERS + (CRM_CONTAINERS if crm_enabled(root) else [])


# The restored CRM database must open AND carry Twenty's migrated `core` schema: an empty or
# freshly initialised cluster would also open, and would silently pass a bare SELECT.
TWENTY_DB_SQL = ("SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = 'core') "
                 "THEN 'NIXOS_TWENTY_DB_OK' ELSE 'NIXOS_TWENTY_DB_EMPTY' END;\n")


def twenty_db_check(image, restored):
    """Open the restored Twenty PostgreSQL in single-user mode, no network."""
    output = run(['docker', 'run', '--rm', '--interactive', '--network', 'none', '--user', '999:999',
                  '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--read-only',
                  '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777', '--tmpfs', '/var/run/postgresql:rw,mode=1777',
                  '--mount', f'type=bind,source={restored / "twenty/db"},target=/var/lib/postgresql/data',
                  '--entrypoint', 'postgres', image, '--single', '-D', '/var/lib/postgresql/data', 'default'],
                 input=TWENTY_DB_SQL)
    if 'NIXOS_TWENTY_DB_OK' not in output:
        raise Refusal('Restored Twenty database did not open with its migrated schema')


def run(argv, **kwargs):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=1800, **kwargs)
    if result.returncode:
        # Name only the program and its subcommand (e.g. "docker push"): never arguments or output.
        name = ' '.join(a for a in argv[:2] if re.fullmatch(r'[a-z][a-z-]*', a))
        raise Refusal(f'A native recovery command failed ({name or "unknown"}, exit {result.returncode}); '
                      'private diagnostics suppressed')
    return result.stdout.strip()


def image_parts(image):
    match = re.fullmatch(r'docker\.io/([a-z0-9][a-z0-9_-]*)/([a-z0-9][a-z0-9._-]*)', image)
    if not match:
        raise Refusal('Use docker.io/your-account/repository without a tag')
    return match.groups()


class Hub:
    """Read the selected native Docker store; never print or persist API tokens."""

    def __init__(self):
        config = Path(os.environ.get('DOCKER_CONFIG', str(Path.home() / '.docker'))) / 'config.json'
        data = json.loads(config.read_text())
        server = 'https://index.docker.io/v1/'
        helper = data.get('credHelpers', {}).get(server) or data.get('credsStore')
        if helper:
            entry = json.loads(run(['docker-credential-' + helper, 'get'], input=server))
            username, secret = entry['Username'], entry['Secret']
        else:
            entry = next((v for k, v in data.get('auths', {}).items() if k in
                          (server, 'docker.io', 'index.docker.io', 'registry-1.docker.io')), {})
            if entry.get('auth'):
                username, secret = base64.b64decode(entry['auth']).decode().split(':', 1)
            else:
                username, secret = '<token>', entry.get('identitytoken', '')
        if not secret:
            raise Refusal('Docker Hub login is required in the selected native Docker store')
        self._identifier, self._secret = username, secret
        self.token = secret
        try:
            self.username = self.request('GET', '/v2/user/')['username']
        except Refusal:
            if username == '<token>':
                raise Refusal('Hub management needs a PAT login: docker login --username YOUR_ACCOUNT') from None
            reply = self.request('POST', '/v2/auth/token', {'identifier': username, 'secret': secret}, authenticated=False)
            self.token = reply['access_token']
            self.username = self.request('GET', '/v2/user/')['username']

    def request(self, method, path, body=None, *, authenticated=True):
        headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        if authenticated:
            headers['Authorization'] = 'Bearer ' + self.token
        request = urllib.request.Request('https://hub.docker.com' + path, method=method, headers=headers,
                                         data=json.dumps(body).encode() if body is not None else None)
        for attempt in range(2):
            if authenticated:
                request.headers['Authorization'] = 'Bearer ' + self.token
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and authenticated and attempt == 0 and self._identifier != '<token>':
                    reply = self.request('POST', '/v2/auth/token',
                                         {'identifier': self._identifier, 'secret': self._secret}, authenticated=False)
                    self.token = reply['access_token']
                    continue
                raise Refusal(f'Docker Hub request failed (HTTP {exc.code}); no private diagnostics logged') from None


def require_private(image, api):
    owner, name = image_parts(image)
    result = api('GET', f'/v2/namespaces/{owner}/repositories/{name}')
    if result.get('is_private') is not True:
        raise Refusal('Recovery repository must exist and be explicitly private')


def create_private(image, hub):
    owner, name = image_parts(image)
    if owner != hub.username:
        raise Refusal('Recovery repository must belong to the authenticated personal account')
    path = f'/v2/namespaces/{owner}/repositories/{name}'
    try:
        require_private(image, hub.request)
        return
    except Refusal as exc:
        if 'HTTP 404' not in str(exc):
            raise
    hub.request('POST', f'/v2/namespaces/{owner}/repositories',
                {'name': name, 'namespace': owner, 'registry': 'docker.io', 'is_private': True,
                 'description': 'Private daily Nix OS state and recovery snapshots'})
    require_private(image, hub.request)


# Leave room below the host's 90% disk auto-prune threshold for ongoing production writes.
DISK_LIMIT_PERCENT = 85


def disk_used_percent(path='/', extra=0):
    """Use% as df reports it, with an optional estimate of upcoming writes."""
    st = os.statvfs(path)
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    visible = used + st.f_bavail * st.f_frsize
    return -(-100 * (used + extra) // visible) if visible else 100


def require_disk_headroom(work, extra=0):
    if max(disk_used_percent(), disk_used_percent(work, extra)) >= DISK_LIMIT_PERCENT:
        raise Refusal(f'Hot capture needs disk use below {DISK_LIMIT_PERCENT}% including backup scratch space')


def compose_files(root, source):
    """The files the deployment itself layers (scripts/deploy-os.py): the release's compose.yaml plus the
    pinned NixKit mounts it generated into the state root. Every deployment since #100 requires the
    override; without it Hermes/T3 would be described or recreated without their skill mounts, so a
    missing override is a refusal, never a silent fallback to compose.yaml alone."""
    packs = Path(root) / 'packs.compose.json'
    if not packs.is_file() or packs.is_symlink():
        raise Refusal('The deployment Compose override (NixKit mounts) is missing; redeploy before relying on recovery')
    return ['-f', str(source / 'deploy/compose.yaml'), '-f', str(packs)]


DEPLOY_LOCK = Path('/run/lock/nix-os-deploy.lock')
PAPERCLIP_DATA = 'paperclip/instances/default/db'


def running(name):
    return bool(run(['docker', 'ps', '--quiet', '--filter', f'name=^{name}$']))


@contextmanager
def capture_lock(root, work, lock_path=None):
    with (lock_path or DEPLOY_LOCK).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require_disk_headroom(work)
        if running('nixos-paperclip') or os.path.lexists(root / PAPERCLIP_DATA / 'postmaster.pid'):
            raise Refusal('Archived Paperclip PostgreSQL must be stopped before capture')
        if not crm_enabled(root) and any(running(name) for name in CRM_CONTAINERS):
            raise Refusal('CRM containers run while CRM is disabled; reconcile with a deployment first')
        statuses = [run(['docker', 'inspect', '--format', '{{.State.Status}}', name]) for name in containers(root)]
        if any(status != 'running' for status in statuses):
            raise Refusal('All OS services must be running before capture')
        if crm_enabled(root):
            refresh_redis_dump()
            # Judge the file actually archived: LASTSAVE resets on restart, and a failing BGSAVE would
            # otherwise keep shipping one old dump.rdb while every check passes.
            dump = root / 'twenty/redis/dump.rdb'
            if not dump.is_file() or time.time() - dump.stat().st_mtime > MAX_REDIS_DUMP_AGE:
                raise Refusal('Redis dump.rdb is missing or has no fresh RDB save; check BGSAVE before relying on recovery')
        yield


MAX_REDIS_DUMP_AGE = 3600


def refresh_redis_dump(wait_seconds=60):
    """Ask Redis for a fresh RDB without restarting it; return the last save time, or None if unknown."""
    def lastsave():
        try:
            return int(run(['docker', 'exec', 'nixos-twenty-redis', 'redis-cli', 'LASTSAVE']).strip())
        except (Refusal, ValueError, subprocess.SubprocessError, OSError):
            return None
    before = lastsave()
    if before is None:
        return None
    try:
        run(['docker', 'exec', 'nixos-twenty-redis', 'redis-cli', 'BGSAVE'])
    except (Refusal, subprocess.SubprocessError, OSError):
        return before
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        current = lastsave()
        if current is not None and current > before:
            return current
        time.sleep(1)
    return before


# Read pg0 credentials where they already live. Neither the password nor the login
# URI passes through Docker exec arguments, the host process, or recovery logs.
HINDSIGHT_PG = """
import json, os, sys
from pathlib import Path
instance = Path('/var/lib/hindsight/.pg0/instances/hindsight')
config = json.loads((instance / 'instance.json').read_text())
data = instance / 'data'
install = Path(config['installation_dir']) / config['version']
bin_dir = install / 'bin'
# pg0 puts its bundled ICU/libxml2 on the loader path before starting PostgreSQL; so must we.
os.environ['LD_LIBRARY_PATH'] = ':'.join(filter(None, [str(install / 'lib'), os.environ.get('LD_LIBRARY_PATH')]))
if sys.argv[1] == 'backup':
    pid = (data / 'postmaster.pid').read_text().splitlines()
    if not pid[4].startswith('/'):
        raise RuntimeError('Missing PostgreSQL socket')
    os.environ.update(PGPASSWORD=config['password'], PGUSER=config['username'],
                      PGHOST=pid[4], PGPORT=pid[3])
    binary = bin_dir / 'pg_basebackup'
    args = sys.argv[2:]
else:
    binary = bin_dir / 'postgres'
    args = ['--single', '-D', str(data), '-c', 'exit_on_error=on', config['database']]
os.execv(binary, [str(binary), *args])
"""


def pg_backup(container, source, destination):
    """Stage a single-tablespace physical backup without copying any live PGDATA file."""
    if source.resolve() != source or not source.is_dir():
        raise Refusal(f'Expected a plain PostgreSQL data directory for {container}')
    owner = source.stat()
    size = sum(p.st_size for p in state.file_stats(source) if stat.S_ISREG(p.st_mode))
    # The temporary tar and unpacked copy coexist, and the fetch includes new WAL.
    require_disk_headroom(destination.parent, 2 * size + 128 * 1024**2)
    args = ['--no-password', '--pgdata=-', '--format=tar', '--wal-method=fetch', '--no-manifest',
            '--checkpoint=fast']  # a spread checkpoint can hold the deploy lock for minutes
    command = ['docker', 'exec', '--user', f'{owner.st_uid}:{owner.st_gid}', container]
    if container == 'nixos-hindsight':
        command += ['/app/api/.venv/bin/python', '-c', HINDSIGHT_PG, 'backup', *args]
    else:
        command += ['sh', '-ec',
                    'socket=$(sed -n "5p" "${PGDATA:?}/postmaster.pid"); '
                    'test -n "$socket"; exec /usr/bin/pg_basebackup --host="$socket" '
                    '--username="${POSTGRES_USER:-postgres}" "$@"', 'pg-backup', *args]
    try:
        with tempfile.TemporaryFile(dir=destination.parent) as stream:
            result = subprocess.run(command, stdout=stream, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, timeout=1800)
            if result.returncode:
                raise Refusal(f'PostgreSQL base backup failed for {container}; private diagnostics suppressed')
            require_disk_headroom(destination.parent, stream.tell())
            stream.seek(0)
            unpack_pg_backup(stream, destination, owner)
    except (subprocess.TimeoutExpired, tarfile.TarError):
        raise Refusal(f'PostgreSQL base backup timed out or returned an invalid tar for {container}') from None
    return destination


def unpack_pg_backup(stream, destination, owner):
    with tarfile.open(fileobj=stream, mode='r:') as tf:
        seen = {}
        for member in tf:
            # PostgreSQL emits some synthetic directories with a single './' prefix.
            member.name = member.name.removeprefix('./')
            name = state.safe_name(member.name)
            if (name in seen or not (member.isfile() or member.isdir())
                    or (str(name) == 'tablespace_map' and (not member.isfile() or member.size))
                    or (name.parts[0] == 'pg_tblspc' and len(name.parts) > 1)
                    or (len(name.parts) > 1 and not seen.get(name.parent, False))):
                raise Refusal('Unexpected PostgreSQL backup tar member')
            seen[name] = member.isdir()
        files = {member.name for member in tf.getmembers() if member.isfile() and member.size}
        if (not {'PG_VERSION', 'backup_label'} <= files
                or not any(re.fullmatch(r'pg_wal/[0-9A-F]{24}', name) for name in files)):
            raise Refusal('PostgreSQL base backup lacks its version, backup label or WAL')
        destination.mkdir(mode=0o700)
        tf.extractall(destination, numeric_owner=False, filter='data')
        # PostgreSQL tars may not encode the cluster owner. Use the native PGDATA owner.
        for member in reversed(tf.getmembers()):
            path = destination / member.name
            os.chown(path, owner.st_uid, owner.st_gid)
            path.chmod(member.mode & 0o777)
        os.chown(destination, owner.st_uid, owner.st_gid)
        destination.chmod(stat.S_IMODE(owner.st_mode) & 0o777)


HINDSIGHT_DB_SQL = ("SELECT CASE WHEN to_regclass('banks') IS NOT NULL "
                    "THEN 'NIXOS_HINDSIGHT_DB_OK' ELSE 'NIXOS_HINDSIGHT_DB_EMPTY' END;\n")


def hindsight_db_check(image, restored):
    output = run(['docker', 'run', '--rm', '--interactive', '--network', 'none', '--user', '1000:1000',
                  '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--read-only',
                  '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777',
                  '--mount', f'type=bind,source={restored / "hindsight"},target=/var/lib/hindsight',
                  '--entrypoint', '/app/api/.venv/bin/python', image, '-c', HINDSIGHT_PG, 'probe'],
                 input=HINDSIGHT_DB_SQL)
    if 'NIXOS_HINDSIGHT_DB_OK' not in output:
        raise Refusal('Restored Hindsight database did not open with its banks schema')


def deployment_model(root, versions, deployed_source):
    env = dict(os.environ, NIX_CLEAN_ROOT=str(root), HERMES_IMAGE=versions['hermes']['image'],
               T3_BUILD_TAG=hashlib.sha256((deployed_source / 'deploy/t3/Dockerfile').read_bytes()).hexdigest()[:16])
    model = json.loads(run(['docker', 'compose', *compose_files(root, deployed_source),
                            *(['--profile', 'crm'] if crm_enabled(root) else []),
                            'config', '--format', 'json'], env=env))
    # Every running OS service is cross-checked against the compose model: image pin, and exactly
    # the declared binds under the captured root (no anonymous volumes, nothing outside it).
    checked = ['hermes', 't3', 'reviewer', 'hindsight'] + (CRM_SERVICES if crm_enabled(root) else [])
    for name in checked:
        actual = json.loads(run(['docker', 'inspect', model['services'][name]['container_name']]))[0]
        expected = versions.get(name, {}).get('image') or model['services'][name]['image']  # t3/reviewer: local build
        if actual['Config']['Image'] != expected:
            raise Refusal('Running runtime differs from the immutable OS image pins')
        environment = dict(row.split('=', 1) for row in actual['Config']['Env'] if '=' in row)
        model['services'][name]['environment'] = environment
        expected_mounts = {(str(Path(v['source']).resolve()), v['target'], not v.get('read_only', False))
                           for v in model['services'][name].get('volumes', [])}
        actual_mounts = {(str(Path(v['Source']).resolve()), v['Destination'], v['RW'])
                         for v in actual['Mounts'] if v['Type'] == 'bind'}
        if expected_mounts != actual_mounts or len(actual['Mounts']) != len(actual_mounts):
            raise Refusal('Actual native mounts differ from the captured deployment')
        for volume in model['services'][name].get('volumes', []):
            if volume.get('type') != 'bind' or not Path(volume['source']).is_relative_to(root):
                raise Refusal('A deployment mount is outside the captured native root')
    return model


def postgres_check(image, restored):
    command = 'postgres=$(find /app/node_modules -type f -path "*/native/bin/postgres" -print -quit); test -n "$postgres"; export LD_LIBRARY_PATH="$(dirname "$postgres")/../lib:${LD_LIBRARY_PATH:-}"; exec "$postgres" --single -D /paperclip/instances/default/db paperclip'
    sql = "SELECT CASE WHEN (SELECT count(*) FROM companies)>0 AND (SELECT count(*) FROM agents)>0 THEN 'NIXOS_RECOVERY_DB_OK' ELSE 'NIXOS_RECOVERY_DB_EMPTY' END;\n"
    output = run(['docker', 'run', '--rm', '--interactive', '--network', 'none', '--user', '1000:1000',
                  '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--read-only',
                  '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777', '--mount',
                  f'type=bind,source={restored / "paperclip"},target=/paperclip',
                  '--entrypoint', '/bin/sh', image, '-c', command], input=sql)
    if 'NIXOS_RECOVERY_DB_OK' not in output:
        raise Refusal('Restored Paperclip database did not validate its company and agent rows')


def tree_fingerprint(top):
    """Content hash of a restored tree: paths, types, link targets and file bytes (not mtimes)."""
    total = hashlib.sha256()
    for path in sorted(top.rglob('*')):
        rel = path.relative_to(top).as_posix()
        if path.is_symlink():
            total.update(b'L\0' + rel.encode() + b'\0' + os.readlink(path).encode() + b'\0')
        elif path.is_file():
            total.update(b'F\0' + rel.encode() + b'\0' + state.digest(path).encode() + b'\0')
        elif path.is_dir():
            total.update(b'D\0' + rel.encode() + b'\0')
    return total.hexdigest()


def paperclip_check(image, restored, validated=None):
    """Archived Paperclip state is frozen (retired 2026-11-23). Its database is opened with the
    17 GB Paperclip image only when the restored bytes differ from the last validated copy, so
    the image need not stay on disk; docker run pulls the pinned digest when a check is due."""
    fingerprint = tree_fingerprint(restored / 'paperclip')
    record = {'image': image, 'fingerprint': fingerprint}
    if validated and validated.is_file():
        try:
            if json.loads(validated.read_text()) == record:
                return False
        except (OSError, ValueError):
            pass
    postgres_check(image, restored)
    if validated:
        receipt(validated, record)
    return True


def verify_payload(payload, work, versions, validated=None):
    manifest = json.loads((payload / 'manifest.json').read_text())
    # The readback repeats this restore, so release this copy before building/pulling.
    require_disk_headroom(work, sum(row.get('size', 0) for row in manifest['files'].values()))
    with tempfile.TemporaryDirectory(prefix='restored-', dir=work) as scratch:
        restored = Path(scratch)
        state.restore_bundle(payload, restored)
        if (restored / 'state' / PAPERCLIP_DATA / 'PG_VERSION').is_file():
            # archived Paperclip stays restorable
            paperclip_check(versions['paperclip']['image'], restored / 'state', validated)
        if (restored / 'state/twenty/db/PG_VERSION').is_file():
            twenty_db_check(TWENTY_DB_IMAGE, restored / 'state')
        services = json.loads((payload / 'deployment.json').read_text())['services']
        if (restored / 'state' / state.HINDSIGHT_DATA / 'PG_VERSION').is_file():
            hindsight_db_check(services['hindsight']['image'], restored / 'state')
        if manifest.get('schema_version') == 2 and 'twenty/ENABLED' in manifest['files']:
            run(['docker', 'run', '--rm', '--network', 'none', '--read-only', '--user', '999:999',
                 '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                 '--mount', f'type=bind,source={restored / "state" / state.REDIS_DATA},target=/data,readonly',
                 '--entrypoint', 'redis-check-rdb', services['twenty-redis']['image'], '/data/dump.rdb'])
    return manifest


def make_image(tag, payload, versions):
    require_disk_headroom(payload, 2 * sum(path.stat().st_size for path in payload.iterdir()))
    holder = 'nixos-recovery-holder-' + uuid.uuid4().hex
    try:
        run(['docker', 'create', '--name', holder, '--network', 'none', versions['hermes']['image']])
        # docker commit excludes mounted volumes: the archive is explicitly copied into a NEW
        # holder's unmounted writable layer, never committed from a live application container.
        run(['docker', 'cp', str(payload), holder + ':/opt/nix-recovery'])
        run(['docker', 'commit', '--change', 'USER root', '--change',
             'ENTRYPOINT ["/opt/hermes/.venv/bin/python","/opt/nix-recovery/full_restore.py"]',
             '--change', 'CMD ["verify"]', '--change', 'LABEL org.its-nix.recovery=true', holder, tag])
    finally:
        run(['docker', 'rm', '-v', holder])


def verify_image(image):
    run(['docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
         '--cap-add', 'CHOWN', '--cap-add', 'DAC_OVERRIDE', '--cap-add', 'FOWNER',
         '--security-opt', 'no-new-privileges', '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777', image, 'verify'])


def remote_readback(image, work, versions, validated=None):
    run(['docker', 'pull', '--quiet', image])
    digests = json.loads(run(['docker', 'image', 'inspect', '--format', '{{json .RepoDigests}}', image]))
    repository = image.rsplit(':', 1)[0].removeprefix('docker.io/')
    ref = next((d for d in digests if d.removeprefix('docker.io/').startswith(repository + '@sha256:')), None)
    if not ref:
        raise Refusal('Published recovery manifest digest was not read back')
    verify_image(ref)
    holder = 'nixos-recovery-readback-' + uuid.uuid4().hex
    payload = work / 'remote-payload'
    require_disk_headroom(work, (work / 'payload' / 'snapshot.tar.gz').stat().st_size)
    try:
        run(['docker', 'create', '--name', holder, '--network', 'none', ref])
        run(['docker', 'cp', holder + ':/opt/nix-recovery', str(payload)])
        verify_payload(payload, work, versions, validated)
    finally:
        run(['docker', 'rm', '-v', holder])
    return ref


def receipt(path, data):
    temporary = path.with_suffix('.next')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)


def build(args):
    root = args.root.resolve()
    if root.is_relative_to(REPO) or REPO.is_relative_to(root):
        raise Refusal('State and backup work must be outside the source checkout')
    status = args.status.resolve()
    if status.is_relative_to(root) or status.is_relative_to(REPO):
        raise Refusal('Backup work and receipts must be outside captured state and source')
    args.status.mkdir(mode=0o700, parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    tag = (args.image if args.publish else 'nixos-recovery-local') + ':' + timestamp
    attempt = {'started_at': timestamp, 'image': tag, 'status': 'running'}
    receipt(args.status / 'last-attempt.json', attempt)
    try:
        hub = Hub() if args.publish else None
        if hub:
            if image_parts(args.image)[0] != hub.username:
                raise Refusal('Destination is not the authenticated personal account')
            create_private(args.image, hub) if args.create_repository else require_private(args.image, hub.request)
        with tempfile.TemporaryDirectory(prefix='nixos-recovery-', dir=args.status) as td:
            work = Path(td)
            payload = work / 'payload'
            payload.mkdir(mode=0o700)
            with capture_lock(root, work):
                versions = json.loads((root / 'versions.json').read_text())
                # Resolve after taking the shared lock: a deployment may have advanced
                # the source pointer while this backup process was waiting.
                deployed_source = Path('/opt/nix-clean-source').resolve()
                revision = run(['git', '-C', str(deployed_source), 'rev-parse', 'HEAD'])
                if (root / 'source-revision').read_text().strip() != revision:
                    raise Refusal('Deployed source and native state revision differ')
                model = deployment_model(root, versions, deployed_source)
                (payload / 'deployment.json').write_text(json.dumps(model))
                with tempfile.TemporaryDirectory(prefix='pg-', dir=work) as pg_work:
                    databases = {'nixos-hindsight': state.HINDSIGHT_DATA}
                    if crm_enabled(root):
                        databases['nixos-twenty-db'] = state.TWENTY_DATA
                    copies = {name: pg_backup(container, root / name, Path(pg_work) / container)
                              for container, name in databases.items()}
                    files = state.snapshot(root, payload / 'snapshot.tar.gz', pg_copies=copies,
                                           check_space=lambda extra: require_disk_headroom(work, extra))
            require_disk_headroom(work)
            manifest = {'schema_version': 2, 'created_at': timestamp, 'state_root': str(root),
                        'os_revision': revision,
                        'backup_tool_revision': run(['git', '-C', str(REPO), 'rev-parse', 'HEAD']), 'versions': versions,
                        'archive_sha256': state.digest(payload / 'snapshot.tar.gz'), 'files': files,
                        'deployment_sha256': state.digest(payload / 'deployment.json')}
            (payload / 'manifest.json').write_text(json.dumps(manifest))
            for name in ['full_restore.py', 'recovery.py']:
                shutil.copyfile(HERE / name, payload / name)
            validated = args.status / 'paperclip-validated.json'
            verify_payload(payload, work, versions, validated)
            make_image(tag, payload, versions)
            verify_image(tag)
            if hub:
                require_private(args.image, hub.request)
                run(['docker', 'push', tag])
                require_private(args.image, hub.request)
                remote_digest = remote_readback(tag, work, versions, validated)
                require_private(args.image, hub.request)
                result = dict(attempt, status='published', manifest_digest=remote_digest,
                              completed_at=datetime.now(timezone.utc).isoformat(), entries=len(files))
                receipt(args.status / 'last-success.json', result)
            else:
                result = dict(attempt, status='verified_local', entries=len(files))
                receipt(args.status / 'last-local-check.json', result)
            receipt(args.status / 'last-attempt.json', result)
            print('Full OS recovery ' + result['status'] + ': ' + tag)
    except Exception as exc:
        failed = dict(attempt, status='failed')
        if isinstance(exc, Refusal):
            # Refusal messages are authored, fixed, non-secret strings; record them so the
            # next failure is diagnosable. Arbitrary exceptions/stderr are never recorded.
            failed['reason'] = str(exc)
        receipt(args.status / 'last-attempt.json', failed)
        raise
    finally:
        # No BuildKit cache is created. Remove only this job's local recovery tag/layer;
        # cleanup failure must not relabel a verified remote backup as unsuccessful.
        try:
            result = subprocess.run(['docker', 'image', 'rm', tag], capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            result = None
        if result is None or result.returncode not in (0, 1):
            print('Local recovery-image cleanup needs attention; private output suppressed.', file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/srv/nix-clean'))
    parser.add_argument('--status', type=Path, default=Path('/var/lib/nixos-recovery'))
    parser.add_argument('--image', help='docker.io/account/nixos-recovery')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--create-repository', action='store_true')
    args = parser.parse_args(argv)
    if not args.apply:
        print('Preview: hot native state capture, isolated restore/database checks, and private publication if requested.')
        return 0
    try:
        if args.publish:
            image_parts(args.image or '')
        build(args)
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, tarfile.TarError, subprocess.SubprocessError):
        print('Full OS backup failed; inspect native login/state and last-attempt receipt. Private diagnostics suppressed.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
