#!/usr/bin/env python3
"""Apply a verified main revision to existing native state; never prepare new homes."""

from datetime import date, datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile


def run(argv, input=None):
    # Native output can contain private knowledge or configuration. Keep it off CI logs.
    return subprocess.run(argv, check=True, capture_output=True, text=True, input=input).stdout.strip()


def write_json(path, payload):
    temporary = path.with_suffix(path.suffix + '.next')
    temporary.write_text(json.dumps(payload, indent=2) + '\n')
    temporary.chmod(0o600)
    if path.exists():
        stat = path.stat()
        os.chown(temporary, stat.st_uid, stat.st_gid)
    temporary.replace(path)


# Runtime images may change through normal deployment; other pins are installed native inputs.
# Paperclip is retired; its pin stays so that its archived state can be checked and started again from
# a recovery image. Hermes was removed on 2026-12-19: hosts and backups from before then still record its
# pin in their versions.json, which a deployment rewrites only after it succeeds.
RUNTIMES = ('hermes', 'paperclip', 't3')
T3_UID = T3_GID = 10010


def t3_build_tag(source):
    return hashlib.sha256((source / 'deploy/t3/Dockerfile').read_bytes()).hexdigest()[:16]


def ensure_t3_image(source, run):
    """Build the pinned T3 image only when its Dockerfile-hash tag is absent."""
    tag = 'nixos-t3:' + t3_build_tag(source)
    # `image ls -q` exits 0 with empty output for a missing tag; a daemon error still raises.
    if not run(['docker', 'image', 'ls', '--quiet', tag]).strip():
        run(['docker', 'build', '--tag', tag, str(source / 'deploy/t3')])


def ensure_t3_state(state):
    """New, empty T3 state directories only; existing state is never modified."""
    root = state / 't3'
    for path in (root, root / 'home', root / 'work'):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError('T3 state path is not a plain directory')
        if not path.exists():
            path.mkdir(mode=0o700)
            os.chown(path, T3_UID, T3_GID)


def _readable_directory(path):
    path.mkdir(exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ValueError('T3 workflow input path is not a plain directory')
    path.chmod(0o755)


def ensure_t3_workflow_inputs(source, state):
    """What T3 workflows read: their reviewed code, the webhook key and the health snapshot directory.
    Files are replaced one by one inside a fixed directory: T3 reloads them, and the mounts stay valid."""
    reviewed, target = source / 'deploy/t3/workflows', state / 't3-workflows'
    if any(path.is_symlink() for path in (reviewed, *reviewed.rglob('*'))):
        raise ValueError('Reviewed T3 workflows must not contain links')
    for path in (target, state / 't3-hook', state / 'health'):
        _readable_directory(path)
    key = state / 't3-hook/github-key'
    if not key.exists() and not key.is_symlink():
        _root_write(key.parent, key.name, secrets.token_hex(32) + '\n', 0o400)
    if key.is_symlink() or not key.is_file() or not re.fullmatch(r'[0-9a-f]{64}\n', key.read_text()):
        raise ValueError('The webhook key is not a plain key file; restore or remove it')
    os.chown(key, T3_UID, T3_GID)  # every run: an interrupted first run leaves it to root
    key.chmod(0o400)
    wanted = {path.relative_to(reviewed) for path in reviewed.rglob('*') if path.is_file()}
    for path in sorted(target.rglob('*')):
        if path.is_symlink() or (path.is_file() and path.relative_to(target) not in wanted):
            path.unlink()
    for path in sorted(path for path in reviewed.rglob('*') if path.is_dir()):
        _readable_directory(target / path.relative_to(reviewed))
    # Helpers and configuration first, so a reloaded workflow never sees an older one.
    for path in sorted(wanted, key=lambda item: (-len(item.parts), item)):
        text, copy = (reviewed / path).read_text(), target / path
        if not copy.is_file() or copy.read_text() != text:
            _root_write(copy.parent, copy.name, text, 0o644)
        copy.chmod(0o644)


ROOT_UID = ROOT_GID = 0


# Hindsight memory server (the `hindsight` Compose service). T3 agents reach it over its MCP
# endpoint with the key in hindsight.env. Pin: the image digest, equal to compose.yaml by test.
HINDSIGHT_IMAGE = ('ghcr.io/vectorize-io/hindsight-api@sha256:'
                   'ef1a5ac515a7652fbff605277d44a39e7616e421503c61841189e63ef6db6705')
HINDSIGHT_UID = HINDSIGHT_GID = 1000  # the image's unprivileged `hindsight` user
HINDSIGHT_KEY_NAME = 'HINDSIGHT_API_TENANT_API_KEY'


def ensure_hindsight_state(state):
    """New, empty Hindsight directories only: the server's home (its database is created there as
    .pg0 on first start) and its own Codex login. The root-only state parent keeps host users out.
    Also the server's API key, generated once into a root-only env file that Compose reads."""
    root = state / 'hindsight'
    for path in (root, root / 'codex'):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError('Hindsight state path is not a plain directory')
        if not path.exists():
            path.mkdir(mode=0o700)
            os.chown(path, HINDSIGHT_UID, HINDSIGHT_GID)
    key_file = state / 'hindsight.env'
    if not key_file.exists() and not key_file.is_symlink():
        _root_write(state, key_file.name, f'{HINDSIGHT_KEY_NAME}={secrets.token_hex(32)}\n', 0o600)
    hindsight_api_key(state)


def hindsight_api_key(state):
    """The server's API key. T3 reads the same file, so its MCP settings name the variable, never the value."""
    key_file = state / 'hindsight.env'
    if key_file.is_symlink() or not key_file.is_file():
        raise ValueError('Hindsight API key file is missing or not a plain file')
    match = re.fullmatch(re.escape(HINDSIGHT_KEY_NAME) + r'=([0-9a-f]{64})\n', key_file.read_text())
    if not match:
        raise ValueError('Hindsight API key file is malformed; reconcile it by hand')
    return match.group(1)


def retire_drive_bridge(state, run, *, bin_dir=Path('/usr/local/sbin'),
                        unit_dir=Path('/etc/systemd/system'), sudoers_dir=Path('/etc/sudoers.d')):
    """Remove the old bridge, preserving any vault contents."""
    timer, service = (unit_dir / f'nix-drive.{kind}' for kind in ('timer', 'service'))
    wrapper, sudoers = bin_dir / 'nix-drive', sudoers_dir / 'nix-drive-login'
    if timer.exists() or timer.is_symlink():
        run(['systemctl', 'disable', '--now', timer.name])
    if service.exists() or service.is_symlink():
        run(['systemctl', 'stop', service.name])
    if any(path.exists() or path.is_symlink() for path in (timer, service, wrapper, sudoers)):
        timer.unlink(missing_ok=True)
        service.unlink(missing_ok=True)
        run(['systemctl', 'daemon-reload'])
        # Keep the host files until reload succeeds so an interrupted run retries it.
        sudoers.unlink(missing_ok=True)
        wrapper.unlink(missing_ok=True)

    vault = state / 'vault'
    if not vault.is_symlink():
        for path in (vault / 'Workspace', vault / 'Policies (from Git)', vault):
            try:
                path.rmdir()
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ENOTEMPTY, errno.EEXIST):
                    raise


def install_hindsight_login(source, bin_dir=Path('/usr/local/bin'), tmpfiles_dir=Path('/etc/tmpfiles.d'), run=run):
    """Root-owned copy of the founder's one-time Hindsight sign-in, runnable by the `nixos` operator
    (who cannot read the release directory)."""
    # Recovery runs with UMask=0077 and can be first after boot. Give the Docker
    # operator read access to the same inode even then. tmpfiles 'f' never truncates it.
    rule = 'nix-os-deploy-lock.conf'
    _root_write(tmpfiles_dir, rule, 'f /run/lock/nix-os-deploy.lock 0640 root docker -\n', 0o644)
    run(['systemd-tmpfiles', '--create', str(tmpfiles_dir / rule)])
    _root_write(bin_dir, 'nix-hindsight-login', (source / 'deploy/hindsight/codex-login.sh').read_text(), 0o755)


def ensure_approval_state(state):
    """Only the outbox is writable in T3, and neither mounted directory can be listed."""
    for name, mode in (('approvals', 0o700), ('approvals/outbox', 0o733),
                       ('approvals/status', 0o711), ('approvals/state', 0o700), ('todoist', 0o700)):
        path = state / name
        path.mkdir(mode=mode, exist_ok=True)
        meta = path.lstat()
        if not path.is_dir() or path.is_symlink() or (meta.st_uid, meta.st_gid) != (ROOT_UID, ROOT_GID):
            raise ValueError('Approval state must use root-owned plain directories')
        path.chmod(mode)


RECOVERY_UNITS = ('nixos-recovery.service', 'nixos-recovery.timer')


def sync_recovery_units(source, run, unit_dir=Path('/etc/systemd/system')):
    """Keep adopted host timers equal to the reviewed release."""
    changed = False
    reviewed_units = [source / 'automation/recovery' / name for name in RECOVERY_UNITS]
    reviewed_units += [source / 'scripts/approval' / name
                       for name in ('nixos-approval.service', 'nixos-approval.timer')]
    for reviewed in reviewed_units:
        installed = unit_dir / reviewed.name
        if not installed.exists():
            continue  # first-time activation is an operator step
        if installed.read_bytes() != reviewed.read_bytes():
            shutil.copyfile(reviewed, installed)
            installed.chmod(0o644)
            changed = True
    if changed:
        run(['systemctl', 'daemon-reload'])
    return changed


def native_inputs(source):
    versions = json.loads((source / 'deploy/versions.json').read_text())
    files = ['deploy/pilot.json', 'scripts/prepare-clean-os.py']
    files += ['deploy/roles/' + role + '.md' for role in ('lead', 'engineer', 'reviewer')]
    return {
        'dependencies': {k: v for k, v in versions.items() if k not in RUNTIMES},
        'instructions': {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in files},
    }


def _root_write(directory, name, text, mode):
    """Root-safe write: refuse symlinked directories, random O_EXCL staging file, atomic rename."""
    import tempfile
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f'{directory.name} must be a real directory')
    fd, temporary = tempfile.mkstemp(dir=directory, prefix='.' + name + '.')
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, directory / name)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


HEALTH_SERVICES = ('t3', 'hindsight')
# Retired: Paperclip since 2026-11-23, the Twenty CRM since 2026-12-19. Their state stays on disk and in
# every recovery image. Apps drain before their datastores stop.
RETIRED_CONTAINERS = ('nixos-twenty-worker', 'nixos-twenty-server', 'nixos-twenty-db', 'nixos-twenty-redis',
                      'nixos-paperclip')
AUTH_FILES = {
    'claude': '.claude/.credentials.json',
    'codex': '.codex/auth.json',
    'opencode': '.local/share/opencode/auth.json',
    'grok': '.grok/auth.json',
    'antigravity': '.gemini/antigravity-cli/antigravity-oauth-token',
}


def health_metadata(path, limit):
    """Read a small metadata file without following links or opening a blocking stream."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as handle:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                contents = handle.read(limit + 1)
                if len(contents) <= limit:
                    return contents.decode('utf-8')
    except (OSError, ValueError):
        pass
    return ''


def health_record(path):
    try:
        record = json.loads(health_metadata(path, 65536))
        return record if isinstance(record, dict) else {}
    except (ValueError, RecursionError):
        return {}


def container_health():
    # Only fixed container names and Docker state/health enums cross this boundary.
    services = dict.fromkeys(HEALTH_SERVICES, 'unavailable')
    names = ['nixos-' + name for name in services]
    try:
        result = subprocess.run(
            ['docker', 'inspect', '--type=container', '--format',
             '{{.Name}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}', *names],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return services
    # Docker still returns rows for the existing containers if one is missing.
    allowed = {'running', 'created', 'restarting', 'removing', 'paused', 'exited', 'dead',
               'healthy', 'starting', 'unhealthy'}
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) in (2, 3) and fields[0].removeprefix('/') in names:
            status = fields[-1] if fields[1] == 'running' else fields[1]
            if status in allowed:
                services[fields[0].removeprefix('/nixos-')] = status
    return services


def t3_auth_presence(home):
    def present(path):
        try:
            return stat.S_ISREG(path.lstat().st_mode)
        except OSError:
            return False

    auth = {provider: present(home / path) for provider, path in AUTH_FILES.items()}
    instances = home / '.t3/userdata/providers/antigravity'
    auth['antigravity'] |= any(present(path) for path in instances.glob('*/antigravity-acp/acp_token.json'))
    return auth


def pack_health(state):
    override = state / 'packs.compose.json'
    try:
        mounts = health_record(override)['services']['t3']['volumes']
        mount = next(row for row in mounts if row['target'] == '/opt/nixkit')
        core = Path(mount['source'])
        if (core.parent == state / 'pack-releases' and re.fullmatch(r'[a-f0-9]{64}', core.name)
                and core.is_dir() and not core.is_symlink()):
            return {'generation': core.name, 'synced_at': datetime.fromtimestamp(
                override.stat().st_mtime, timezone.utc).isoformat()}
    except (KeyError, TypeError, StopIteration, OSError, ValueError):
        pass
    return None


def publish_health(state, receipt=None, recovery=Path('/var/lib/nixos-recovery'),
                   pat_expiry=Path('/etc/nixos/builder-pat-expiry')):
    """Non-secret status for the T3 health workflow, which cannot read root receipts.
    Best effort: a failure here never changes the deployment outcome."""
    try:
        now = datetime.now(timezone.utc)
        previous = health_record(state / 'deployment.json')
        receipt = receipt if receipt is not None else health_record(state / 'deployment-attempt.json')
        success = health_record(recovery / 'last-success.json')
        attempt = health_record(recovery / 'last-attempt.json')
        status = {'deployed_revision': previous.get('revision'), 'deployed_at': previous.get('completed_at'),
                  'deploy_attempt_status': receipt.get('status'), 'deploy_attempt_revision': receipt.get('revision'),
                  'backup_last_success': success.get('completed_at'),
                  'backup_last_attempt_status': attempt.get('status'),
                  'observed_at': now.isoformat(), 'containers': container_health(),
                  'approval_worker_last_success': health_record(
                      state / 'approvals/state/last-success.json').get('completed_at'),
                  'pack_sync': pack_health(state), 't3_provider_auth': t3_auth_presence(state / 't3/home')}
        expiry = health_metadata(pat_expiry, 11).strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', expiry):
            try:
                status['builder_pat_expires_on'] = date.fromisoformat(expiry).isoformat()
            except ValueError:
                pass
        if (state / 'health').is_dir():
            _root_write(state / 'health', 'health.json', json.dumps(status, indent=2) + '\n', 0o644)
    except (OSError, ValueError):
        print('Health status publication failed; deployment outcome unchanged.', file=sys.stderr)


def pack_volumes(core, names, core_names):
    """T3's Compose volumes: the missing-core binds mounts.py selected for its home, and the whole
    pack release at /opt/nixkit."""
    if not isinstance(names, list) or any(not isinstance(n, str) or not re.fullmatch(r'[a-z0-9-]+', n)
                                          or n not in set(core_names) for n in names):
        raise ValueError('Invalid core mount selection')
    volumes = [{'type': 'bind', 'source': str(core / name), 'target': '/var/lib/t3/.agents/skills/' + name,
                'read_only': True, 'bind': {'create_host_path': False}} for name in names]
    volumes.append({'type': 'bind', 'source': str(core), 'target': '/opt/nixkit',
                    'read_only': True, 'bind': {'create_host_path': False}})
    return {'t3': {'volumes': volumes}}


# Keeps the Nix brain current in every harness inside nixos-t3. The wizard installs it once by hand
# (docs/runbooks/BRAIN-ON-T3.md); this only refreshes it. `brain refresh` limits itself to once every 6 hours.
BRAIN_REFRESH = ['docker', 'exec', 'nixos-t3', 'node', '/var/lib/t3/.nix/brain/bin/brain', 'refresh']


def refresh_brain(run):
    """Best effort: a deploy never depends on the brain."""
    try:
        run(['timeout', '120'] + BRAIN_REFRESH)  # a slow network must not hold the deploy
    except (OSError, ValueError, subprocess.CalledProcessError):  # ValueError: output that is not UTF-8
        print('brain refresh skipped: the brain is not installed in nixos-t3, or it failed', file=sys.stderr)


def apply(revision, source, state, current, run=run, units=sync_recovery_units,
          login=install_hindsight_login, retire_drive=retire_drive_bridge):
    """Deploy T3 and Hindsight. The Twenty CRM is retired: the deploy never starts, configures or
    checks it, and leaves its state directory untouched."""
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('An exact commit SHA is required')
    if not state.is_dir() or state.is_symlink():
        raise ValueError('Existing native state root is required')
    candidate = state / ('.deployment-' + revision + '.env')
    attempt = {'revision': revision, 'started_at': datetime.now(timezone.utc).isoformat(), 'status': 'deploying'}
    write_json(state / 'deployment-attempt.json', attempt)
    try:
        if current.exists() and not current.is_symlink():
            raise ValueError('Operator must adopt the existing source directory as a symlink first')
        desired = native_inputs(source)
        if json.loads((state / 'installed-inputs.json').read_text()) != desired:
            raise ValueError('Native inputs changed; refresh KB, Kit, profiles or instructions explicitly first')
        versions = json.loads((source / 'deploy/versions.json').read_text())
        installed = json.loads((state / 'versions.json').read_text())
        if {k: v for k, v in installed.items() if k not in RUNTIMES} != desired['dependencies']:
            raise ValueError('Installed native dependency pins do not match the reviewed source')
        candidate.write_text(''.join(key + '=' + json.dumps(value) + '\n' for key, value in {
            'NIX_CLEAN_ROOT': str(state), 'T3_BUILD_TAG': t3_build_tag(source),
        }.items()))
        ensure_t3_state(state)
        ensure_approval_state(state)
        ensure_hindsight_state(state)
        candidate.chmod(0o600)
        ensure_t3_image(source, run)
        run(['python3', str(source / 'scripts/deploy-os.py'), '--prepare-packs', revision, str(source)])
        compose = ['docker', 'compose', '--project-name', 'nixos', '--env-file', str(candidate),
                   '--file', str(source / 'deploy/compose.yaml'), '--file', str(state / 'packs.compose.json')]
        run(compose + ['config', '--quiet'])
        run(compose + ['pull', '--ignore-buildable'])
        ensure_t3_workflow_inputs(source, state)  # a running T3 reloads these at once, so after every check
        # No --remove-orphans: the stopped Twenty containers are left as they are.
        run(compose + ['up', '--detach', '--wait', '--wait-timeout', '300'])
        # A retired runtime must not keep writing to its archived state: stop it, never remove it.
        running = set(run(['docker', 'ps', '--format', '{{.Names}}', '--filter', 'name=^nixos-']).split())
        for name in RETIRED_CONTAINERS:
            if name in running:
                run(['docker', 'stop', '--time', '90', name])
        if run(['docker', 'inspect', '--format', '{{.Config.Image}} {{.State.Health.Status}}', 'nixos-t3']) \
                != 'nixos-t3:' + t3_build_tag(source) + ' healthy':
            raise ValueError('T3 image or health readback differs from the declared deployment')
        if run(['docker', 'inspect', '--format', '{{.Config.Image}} {{.State.Health.Status}}', 'nixos-hindsight']) \
                != HINDSIGHT_IMAGE + ' healthy':
            raise ValueError('Hindsight image or health readback differs from the declared deployment')
        listeners = run(['ss', '-lntH']).splitlines()
        for port in ('3773', '18888'):
            addresses = [line.split()[3] for line in listeners if len(line.split()) >= 5
                         and line.split()[3].rsplit(':', 1)[-1] == port]
            if addresses != ['127.0.0.1:' + port]:
                raise ValueError('A pilot listener is missing or is not exclusively loopback')
        units(source, run)
        login(source)
        retire_drive(state, run)
        link = current.with_name(current.name + '.next')
        if link.is_symlink():
            link.unlink()  # Recover a temporary pointer left by an interrupted deployment.
        link.symlink_to(source)
        link.replace(current)
        candidate.replace(state / 'deployment.env')
        write_json(state / 'versions.json', versions)
        (state / 'source-revision').write_text(revision + '\n')
        receipt = dict(attempt, status='healthy', completed_at=datetime.now(timezone.utc).isoformat(),
                       images={'t3': 'nixos-t3:' + t3_build_tag(source)})
        write_json(state / 'deployment.json', receipt)
        write_json(state / 'deployment-attempt.json', receipt)
        publish_health(state, receipt)
        print('Healthy deployment recorded: ' + revision)
    except Exception:
        write_json(state / 'deployment-attempt.json', dict(attempt, status='failed'))
        publish_health(state, dict(attempt, status='failed'))
        raise
    finally:
        candidate.unlink(missing_ok=True)
    refresh_brain(run)  # only a healthy, recorded deploy gets here; the failure path re-raises


def prepare_packs(release, state, image):
    pack_dir = release / 'deploy/packs'
    kit = json.loads((release / 'deploy/versions.json').read_text())['kit']['revision']
    key = hashlib.sha256(kit.encode() + (pack_dir / 'packs.json').read_bytes() +
                         (pack_dir / 'build.py').read_bytes() + (pack_dir / 'worktree.py').read_bytes()).hexdigest()
    store = state / 'pack-releases'
    store.mkdir(mode=0o755, exist_ok=True)
    if store.is_symlink() or store.stat().st_uid != 0 or store.stat().st_mode & 0o022:
        raise ValueError('Unsafe pack release store')
    core = store / key
    runner = ['docker', 'run', '--rm', '--cap-drop=ALL', '--security-opt=no-new-privileges',
              '-v', f'{release}/deploy:/release/deploy:ro', '--entrypoint', 'python3']
    if not core.exists():
        with tempfile.TemporaryDirectory(dir=store) as tmp:
            archive = Path(tmp) / 'kit.tar'
            subprocess.run(['git', '-C', str(state / 'inputs/kit'), 'archive', '--format=tar',
                            '--output', archive, kit], check=True)
            archive.chmod(0o644)
            output = Path(tmp) / 'out'
            output.mkdir()
            os.chown(output, 65534, 65534)
            subprocess.run([*runner, '--user', '65534:65534', '-v', f'{archive}:/kit.tar:ro',
                            '-v', f'{output}:/out', image, '/release/deploy/packs/build.py',
                            '/kit.tar', '/out/core', '--runtime'], check=True)
            built = output / 'core'
            for entry in [built, *built.rglob('*')]:
                if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
                    raise ValueError('Invalid pack release entry')
                os.chown(entry, 0, 0)
                # Skillshare preserves directory modes when copying into a task worktree.
                # The store is root-owned and every harness mount is read-only.
                entry.chmod(0o755 if entry.is_dir() or entry.stat().st_mode & 0o111 else 0o644)
            built.rename(core)
    selected = json.loads(subprocess.check_output([*runner, '--read-only', '--network=none', '--user', str(T3_UID),
                                                   '-v', f'{state / "t3/home"}:/native:ro', '-v', f'{core}:/core:ro',
                                                   image, '/release/deploy/packs/mounts.py', 't3']))
    volumes = pack_volumes(core, selected, json.loads((pack_dir / 'packs.json').read_text())['packs']['core'])
    override = state / 'packs.compose.json'
    with tempfile.NamedTemporaryFile(dir=store, mode='w', delete=False) as tmp:
        json.dump({'services': volumes}, tmp)
    os.replace(tmp.name, override)


def main():
    if sys.argv[1:] == ['--refresh-health']:
        publish_health(Path('/srv/nix-clean'))
        return
    pack_build = sys.argv[1:2] == ['--prepare-packs']
    if pack_build:
        del sys.argv[1]
    if len(sys.argv) != 3 or not re.fullmatch(r'[0-9a-f]{40}', sys.argv[1]):
        raise ValueError('Deployment requires an exact verified revision and its root-owned release')
    revision, source = sys.argv[1], Path(sys.argv[2]).resolve()
    if source != Path('/opt/nix-os/releases') / revision or source != Path(__file__).resolve().parents[1]:
        raise ValueError('Deployment source must be the verified release')
    if pack_build:
        prepare_packs(source, Path('/srv/nix-clean'), 'nixos-t3:' + t3_build_tag(source))
        return
    apply(revision, source, Path('/srv/nix-clean'), Path('/opt/nix-clean-source'))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else 'Native deployment command failed; inspect the VPS locally'
        print('Deployment failed: ' + message, file=sys.stderr)
        sys.exit(1)
