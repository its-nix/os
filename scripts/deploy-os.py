#!/usr/bin/env python3
"""Apply a verified main revision to existing native state; never prepare new homes."""

from contextlib import ExitStack
import ctypes
from datetime import date, datetime, timedelta, timezone
import errno
import hashlib
import importlib.util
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


TWENTY_DB_OWNER, TWENTY_APP_OWNER = (999, 999), (1000, 1000)  # postgres / node users of the pinned images


def crm_enabled(state):
    """Twenty runs only after an operator records that a venture needs a CRM."""
    flag = state / 'twenty' / 'ENABLED'
    return flag.is_file() and not flag.is_symlink()


def ensure_twenty_state(state, token=None):
    """Create missing Twenty directories and secrets; never modify existing ones."""
    import secrets as _secrets
    token = token or (lambda: _secrets.token_hex(32))
    root = state / 'twenty'
    if root.is_symlink():
        raise ValueError('Twenty state path is not a plain directory')
    for name, (uid, gid) in (('db', TWENTY_DB_OWNER), ('storage', TWENTY_APP_OWNER), ('redis', TWENTY_DB_OWNER)):
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError('Twenty state path is not a plain directory')
        if not path.exists():
            path.mkdir(mode=0o700)
            os.chown(path, uid, gid)
    db_env, server_env = root / 'db.env', root / 'server.env'
    if not db_env.exists() and not server_env.exists():
        if any((root / 'db').iterdir()):
            raise ValueError('Twenty database exists but its secrets are missing; restore them, never regenerate')
        password = token()
        for path, body in ((db_env, f'POSTGRES_DB=default\nPOSTGRES_USER=twenty\nPOSTGRES_PASSWORD={password}\n'),
                           (server_env, f'PG_DATABASE_URL=postgres://twenty:{password}@twenty-db:5432/default\n'
                                        f'APP_SECRET={token()}\nENCRYPTION_KEY={token()}\n')):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w') as handle:
                handle.write(body)
    elif not (db_env.exists() and server_env.exists()):
        raise ValueError('Twenty secrets are half-present; restore them from recovery, do not regenerate')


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
def _token_module():
    spec = importlib.util.spec_from_file_location('hermes_token', Path(__file__).resolve().parents[1] / 'deploy/t3/hermes_token.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def renew_t3_credential(state):
    module = _token_module()
    renewed = module.ensure(state / 'hermes')
    return module.share_with_leads(state / 'hermes') or renewed


def register_t3_for_leads(state, run):
    """Install T3 after sharing the credential, and verify Hermes enabled it."""
    endpoint = 'http://127.0.0.1:3773/mcp'
    pending = state / '.t3-registration-reload'
    for profile in _token_module().venture_profiles(state / 'hermes'):
        if (profile / 'gateway.parked').exists():
            continue
        cli = ['docker', 'exec', '-u', '10000', 'nixos-hermes', 'hermes', '-p', profile.name]
        key = 'mcp_servers.t3'
        try:
            server = json.loads(run(cli + ['config', 'get', '--json', key]))
        except subprocess.CalledProcessError as exc:
            diagnostic = (exc.stdout or '') + (exc.stderr or '')
            if exc.returncode != 1 or diagnostic.strip() != f'Config key not set: {key}':
                raise
            server = None
        if server is not None:
            if server.get('url') != endpoint:
                raise ValueError('Venture T3 registration uses an unexpected endpoint')
            if server.get('enabled', True):
                continue
            # The old deployment saved exactly these fields after failed discovery.
            # Leave disabled entries with operator-supplied options or filters alone.
            if set(server) != {'url', 'headers', 'enabled'} or set(server['headers']) != {'Authorization'}:
                continue
            if '✓ Tools discovered:' not in run(cli + ['mcp', 'test', 't3']):
                raise ValueError('Hermes could not discover venture T3 tools')
        _root_write(state, pending.name, '', 0o600)
        if server is None:
            run(['docker', 'exec', '-i', '-u', '10000', 'nixos-hermes', 'sh', '-c',
                 'printf "Y\\nY\\n" | hermes -p "$1" mcp add t3 --url "$2" --auth header',
                 'register-t3', profile.name, endpoint])
        else:
            run(cli + ['config', 'set', '--force', key + '.enabled', 'true'])
        if run(cli + ['config', 'get', '--json', key + '.enabled']) != 'true':
            raise ValueError('Hermes did not enable the venture T3 registration')
    return pending


# Hindsight memory (PRD 7.4). The server is the `hindsight` Compose service; each Hermes profile
# gets the catalog plugin in local_external mode with its OWN bank. Existing memory config is
# validated, never rewritten. Pins: the image digest (compose.yaml, equal to this constant by test)
# and the plugin commit (checked in the Hermes image's catalog BEFORE install, installed with --ref,
# checked again after install, and only then made the active provider).
#
# Threat model (deploy/hindsight/README.md). Banks separate profiles ORGANIZATIONALLY, like Kanban
# boards; they are not a confidentiality boundary between Hermes profiles. Every profile runs in the
# one nixos-hermes container as uid 10000 and can read every other profile's files, including its
# hindsight/config.json (bank and API key), so any Hermes process can address any bank, `personal`
# included. Hard isolation would need a separate container and uid per profile: out of scope (PRD).
# The server's API key keeps NON-Hermes host processes out. T3 and the reviewer cannot reach the
# loopback-published port at all (own bridge networks; probed on the VPS).
HINDSIGHT_IMAGE = ('ghcr.io/vectorize-io/hindsight-api@sha256:'
                   'ef1a5ac515a7652fbff605277d44a39e7616e421503c61841189e63ef6db6705')
HINDSIGHT_PLUGIN_SHA = 'f14cc1eb5624b0374cb4d82768eb2e0b9c21ae24'
HINDSIGHT_PLUGIN_FILES = Path(__file__).resolve().parents[1] / 'deploy/hindsight/plugin-files.json'
HINDSIGHT_URL = 'http://127.0.0.1:18888'
HINDSIGHT_UID = HINDSIGHT_GID = 1000  # the image's unprivileged `hindsight` user
HINDSIGHT_CATALOG = ('repo: https://github.com/vectorize-io/hindsight', 'sha: ' + HINDSIGHT_PLUGIN_SHA,
                     'subdir: hindsight-integrations/hermes')
HINDSIGHT_KEY_NAME = 'HINDSIGHT_API_TENANT_API_KEY'
REDACTION_PROBE_OK = 'redaction-probe: ok'
# Keys that would widen what a profile reads or writes beyond its own bank.
HINDSIGHT_CROSS_BANK_KEYS = ('additional_banks', 'recall_additional_banks', 'recallAdditionalBanks',
                             'trusted_project_dirs', 'mirror_to_own_bank', 'bank_id_template')
FIXED_BANKS = {'default': 'lnx', 'engineer': 'engineer', 'reviewer': 'reviewer', 'personal': 'personal'}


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
    """The server's API key. It keeps non-Hermes host processes out; it is not a boundary between
    Hermes profiles, which can all read it (see the threat model above)."""
    key_file = state / 'hindsight.env'
    if key_file.is_symlink() or not key_file.is_file():
        raise ValueError('Hindsight API key file is missing or not a plain file')
    match = re.fullmatch(re.escape(HINDSIGHT_KEY_NAME) + r'=([0-9a-f]{64})\n', key_file.read_text())
    if not match:
        raise ValueError('Hindsight API key file is malformed; reconcile it by hand')
    return match.group(1)


def probe_hermes_redaction(source, image, run):
    """Refuse the rollout unless the Hermes image about to start scrubs credentials from every
    memory-provider hand-off (deploy/hindsight/redaction_probe.py). Runs in a throwaway container
    with no network, before `compose up`, so a failure changes nothing that is running."""
    probe = (source / 'deploy/hindsight/redaction_probe.py').read_text()
    output = run(['docker', 'run', '--rm', '--network', 'none', '--user', '10000', '--cap-drop', 'ALL',
                  '--security-opt', 'no-new-privileges', '--entrypoint', '/opt/hermes/.venv/bin/python',
                  image, '-c', probe])
    if output.splitlines()[-1:] != [REDACTION_PROBE_OK]:
        raise ValueError('The Hermes image does not scrub secrets before memory hand-off; memory stays off')


def memory_banks(state):
    """(profile, Hermes home, bank) for every profile that gets memory. A profile not listed here
    (an ad-hoc clone, say) is left without a provider rather than guessed into a shared bank."""
    hermes = state / 'hermes'
    found = [('default', hermes, FIXED_BANKS['default'])]
    ventures = {path.name for path in _token_module().venture_profiles(hermes)}
    profiles = hermes / 'profiles'
    if profiles.is_dir() and not profiles.is_symlink():
        for home in sorted(profiles.iterdir()):
            if home.is_symlink() or not home.is_dir():
                continue
            if home.name in ventures:
                found.append((home.name, home, 'venture-' + home.name))
            elif home.name in FIXED_BANKS:
                found.append((home.name, home, FIXED_BANKS[home.name]))
    banks = [bank for _, _, bank in found]
    if len(set(banks)) != len(banks):
        raise ValueError('Two Hermes profiles would share one memory bank')
    return found


def hindsight_profile_config(profile, bank, api_key):
    return {
        'mode': 'local_external', 'api_url': HINDSIGHT_URL, 'bank_id': bank, 'api_key': api_key,
        'memory_mode': 'hybrid', 'auto_recall': True, 'auto_retain': True, 'retain_cron': False,
        # Discord/customer channels must not show "👁️ Hindsight" status lines.
        'recall_indicator': False, 'retain_indicator': False,
        'retain_context': f'conversation with the Nix OS {profile} Hermes profile',
        'additional_banks': [], 'recall_additional_banks': [], 'trusted_project_dirs': [],
        'mirror_to_own_bank': False,
    }


def check_hindsight_config(config, bank, api_key):
    """An existing profile config must still be ours: loopback server, own bank, nothing shared."""
    if config.get('mode') != 'local_external' or config.get('api_url') != HINDSIGHT_URL \
            or config.get('bank_id') != bank or config.get('api_key') != api_key \
            or config.get('apiKey', api_key) != api_key:
        raise ValueError('A profile memory config points away from its own local Hindsight bank; reconcile it by hand')
    if any(config.get(key) for key in HINDSIGHT_CROSS_BANK_KEYS):
        raise ValueError('A profile memory config reaches other banks; reconcile it by hand')


def _has_hindsight_override(home, hermes, run):
    if not os.path.lexists(home / '.env'):
        return False
    env = Path('/opt/data') / home.relative_to(hermes) / '.env'
    probe = ("import json, sys; from dotenv import dotenv_values; "
             "print(json.dumps(any(k.startswith('HINDSIGHT_') for k in dotenv_values(sys.argv[1]))))")
    result = run(['docker', 'exec', '-u', '10000', 'nixos-hermes', '/opt/hermes/.venv/bin/python',
                  '-I', '-B', '-c', probe, str(env)])
    return json.loads(result)


def _config_value(run, cli, key):
    try:
        return json.loads(run(cli + ['config', 'get', '--json', key]))
    except subprocess.CalledProcessError as exc:
        diagnostic = (exc.stdout or '') + (exc.stderr or '')
        if exc.returncode != 1 or diagnostic.strip() != f'Config key not set: {key}':
            raise
        return None


def check_hindsight_catalog(run):
    """The Hermes image's catalog entry must name the reviewed repository, commit and directory
    BEFORE anything is downloaded, its dependencies installed or the plugin enabled."""
    entry = run(['docker', 'exec', '-u', '10000', 'nixos-hermes', 'cat', '/opt/hermes/plugin-catalog/hindsight.yaml'])
    lines = {line.strip().strip('"') for line in entry.splitlines()}
    lines |= {line.replace('"', '') for line in lines}
    if not all(expected in lines for expected in HINDSIGHT_CATALOG):
        raise ValueError('The Hermes catalog does not pin the reviewed Hindsight plugin; memory stays off')


def check_installed_plugin(home):
    plugin = home / 'plugins' / 'hindsight'
    catalog = plugin / '.hermes-catalog.json'
    if home.is_symlink() or plugin.parent.is_symlink() or plugin.is_symlink() or catalog.is_symlink() \
            or not catalog.is_file() or json.loads(catalog.read_text()).get('sha') != HINDSIGHT_PLUGIN_SHA:
        raise ValueError('Installed Hindsight plugin is not the reviewed commit')
    # Generated from every tracked file in hindsight-integrations/hermes at HINDSIGHT_PLUGIN_SHA.
    # The installer adds only its catalog sidecar. Extra code (including bytecode) also fails.
    expected = json.loads(HINDSIGHT_PLUGIN_FILES.read_text())
    if plugin_file_hashes(plugin) != expected:
        raise ValueError('Installed Hindsight plugin contents differ from the reviewed revision')


def plugin_file_hashes(plugin):
    hashes = {}
    for path in plugin.rglob('*'):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError('Installed Hindsight plugin contains a non-regular entry')
        if path.is_file() and path != plugin / '.hermes-catalog.json':
            hashes[path.relative_to(plugin).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def shared_hindsight_config(hermes):
    directory = hermes / '.hindsight'
    return directory.is_symlink() or os.path.lexists(directory / 'config.json')


def preflight_memory(source, state, image, run):
    hermes = state / 'hermes'
    profiles = hermes / 'profiles'
    banks = {home: bank for _, home, bank in memory_banks(state)}
    if profiles.is_symlink() or shared_hindsight_config(hermes):
        raise ValueError('Shared Hindsight config or linked profile directory')
    homes = [hermes] + (sorted(profiles.iterdir()) if profiles.exists() else [])
    probe = (source / 'deploy/hindsight/active_provider.py').read_text()
    key = hindsight_api_key(state)
    for home in homes:
        if home.is_symlink():
            raise ValueError('Cannot validate a linked Hermes profile')
        if not home.is_dir():
            continue
        container_home = Path('/opt/data') / home.relative_to(hermes)
        result = run(['docker', 'run', '--rm', '--network', 'none', '--user', '10000', '--cap-drop', 'ALL',
                      '--security-opt', 'no-new-privileges', '--env', f'HERMES_HOME={container_home}',
                      '--mount', f'type=bind,source={hermes},target=/opt/data,readonly',
                      '--entrypoint', '/opt/hermes/.venv/bin/python', image, '-B', '-P', '-s', '-c', probe])
        provider, overrides = json.loads(result)
        if overrides and (home in banks or provider == 'hindsight'):
            raise ValueError('A profile .env sets HINDSIGHT_* values')
        if provider != 'hindsight':
            continue
        path = home / 'hindsight/config.json'
        if home not in banks or path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            raise ValueError('Invalid active Hindsight profile configuration')
        check_hindsight_config(json.loads(path.read_text()), banks[home], key)
        check_installed_plugin(home)


def _write_in_hermes(hermes, parts, name, text, mode):
    """Write hermes/<parts...>/<name> as root without trusting any path the Hermes user controls.

    Every component is opened relative to its parent descriptor with O_NOFOLLOW (a swapped-in
    symlink fails instead of redirecting root), directories this call creates and the staged file
    get the Hermes owner through their descriptors, and the final rename stays within the opened
    directory."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptors = []
    try:
        descriptors.append(os.open(hermes, flags))
        owner = os.fstat(descriptors[0])
        for part in parts:
            created = False
            try:
                os.mkdir(part, 0o700, dir_fd=descriptors[-1])
                created = True
            except FileExistsError:
                pass
            descriptors.append(os.open(part, flags, dir_fd=descriptors[-1]))
            if created:
                os.fchown(descriptors[-1], owner.st_uid, owner.st_gid)
        directory = descriptors[-1]
        staged = '.' + name + '.' + secrets.token_hex(8)
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=directory)
        try:
            with os.fdopen(fd, 'w') as handle:
                handle.write(text)
                os.fchmod(handle.fileno(), mode)
                os.fchown(handle.fileno(), owner.st_uid, owner.st_gid)
            os.rename(staged, name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            try:
                os.unlink(staged, dir_fd=directory)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise ValueError('Profile memory config paths must be real directories') from exc
    finally:
        for descriptor in descriptors:
            os.close(descriptor)


def configure_memory(state, run):
    """Give each profile the pinned plugin and its own bank. Returns the restart marker: the running
    gateway imports the plugin's client only after a restart.

    Order per new profile: catalog pin checked, config written, plugin installed DISABLED at the
    exact commit (--ref, --no-enable), installed commit checked, and only then memory.provider set.
    A per-profile marker in a root-only directory outside the Hermes home (state/hindsight-enable/)
    tells an interrupted run that the disabled plugin is ours to finish, not an operator's
    `hermes memory off`; the Hermes user cannot forge it."""
    hermes = state / 'hermes'
    pending = state / '.hindsight-plugin-reload'
    if shared_hindsight_config(hermes):
        # The plugin's shared fallback would hand one config (and one bank) to every profile.
        raise ValueError('A shared ~/.hindsight/config.json exists; remove it after review')
    api_key = hindsight_api_key(state)
    owner = hermes.stat()
    catalog_checked = False
    for profile, home, bank in memory_banks(state):
        if _has_hindsight_override(home, hermes, run):
            raise ValueError('A profile .env sets HINDSIGHT_* values, which override its bank or server')
        cli = ['docker', 'exec', '-u', '10000', 'nixos-hermes', 'hermes', '-p', profile]
        provider = _config_value(run, cli, 'memory.provider')
        catalog = home / 'plugins' / 'hindsight' / '.hermes-catalog.json'
        directory, path = home / 'hindsight', home / 'hindsight' / 'config.json'
        enabling = state / 'hindsight-enable' / profile
        if directory.is_symlink() or path.is_symlink():
            raise ValueError('Profile memory config paths must not be symlinks')
        set_up = catalog.exists() or catalog.is_symlink()
        if provider not in (None, '', 'hindsight') or (set_up and provider != 'hindsight' and not enabling.exists()):
            continue  # another provider, or `hermes memory off` after setup: an operator decision
        if not set_up and not catalog_checked:
            check_hindsight_catalog(run)  # before any write, download, dependency install or enable
            catalog_checked = True
        if path.exists():
            check_hindsight_config(json.loads(path.read_text()), bank, api_key)
        else:
            _write_in_hermes(hermes, [*home.relative_to(hermes).parts, 'hindsight'], 'config.json',
                             json.dumps(hindsight_profile_config(profile, bank, api_key), indent=2) + '\n', 0o600)
        if not set_up:
            markers = enabling.parent
            if markers.is_symlink() or (markers.exists() and not markers.is_dir()):
                raise ValueError('The Hindsight enable marker directory must be a real directory')
            markers.mkdir(mode=0o700, exist_ok=True)
            _root_write(markers, enabling.name, '', 0o600)
            _root_write(state, pending.name, '', 0o600)
            run(cli + ['plugins', 'install', 'hindsight', '--ref', HINDSIGHT_PLUGIN_SHA, '--no-deps', '--no-enable'])
        check_installed_plugin(home)
        if _config_value(run, cli, 'memory.provider') != 'hindsight':
            _root_write(state, pending.name, '', 0o600)
            run(cli + ['config', 'set', 'memory.provider', 'hindsight'])
            if _config_value(run, cli, 'memory.provider') != 'hindsight':
                raise ValueError('Hermes did not activate the Hindsight memory provider')
        enabling.unlink(missing_ok=True)
    return pending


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


def confirm_t3_credential(state):
    _token_module().mark_loaded(state / 'hermes')


def ensure_approval_state(state):
    """Only the outbox is writable in Hermes, and neither mounted directory can be listed."""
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


# First-party OS skills. The deployment is the ONLY writer of each profile's `skills/nix-os/`
# category; NixKit owns its own skill directories. Copies (not links) pin the reviewed revision.
OS_SKILLS = ('venture-factory', 'venture-lead', 't3-delegate', 'crm-lead-ops', 'company-ops', 'google-drive')
OS_SKILL_CATEGORY = 'nix-os'


def _plain_dir_within(path, root):
    """True only for a real directory reached from root without any symlink component."""
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if current.is_symlink() or not current.is_dir():
            return False
    return path.resolve().is_relative_to(root.resolve())


def os_skill_targets(state):
    """Default (LNX) profile plus every profile created by the venture registry."""
    hermes = state / 'hermes'
    targets = [hermes / 'skills']
    profiles = hermes / 'profiles'
    if profiles.is_dir() and not profiles.is_symlink():
        for marker in sorted(profiles.glob('*/nix-venture.json')):
            if not marker.is_file() or marker.is_symlink():
                continue
            try:
                owner = json.loads(marker.read_text()).get('venture')
            except (OSError, ValueError):
                continue
            if owner == marker.parent.name:  # `profile create --clone-all` copies markers verbatim
                targets.append(marker.parent / 'skills')
    return [t for t in targets if _plain_dir_within(t, hermes)]


def sync_os_skills(source, state):
    owner = (state / 'hermes').stat()
    for skills in os_skill_targets(state):
        final, staged, old = (skills / OS_SKILL_CATEGORY, skills / ('.' + OS_SKILL_CATEGORY + '.next'),
                              skills / ('.' + OS_SKILL_CATEGORY + '.prev'))
        for path in (final, staged, old):
            if path.is_symlink():
                raise ValueError('The nix-os skill category paths must not be symlinks')
        if old.exists() and not final.exists():
            old.replace(final)  # a previous run died between its two renames: restore first
        for leftover in (staged, old):
            if leftover.exists():
                shutil.rmtree(leftover)
        staged.mkdir(mode=0o755)
        for name in OS_SKILLS:
            shutil.copytree(source / 'skills' / name, staged / name, symlinks=False)
        for path in [staged, *staged.rglob('*')]:
            os.chown(path, owner.st_uid, owner.st_gid, follow_symlinks=False)
        if final.exists() and not final.is_dir():
            raise ValueError('The nix-os skill category is not a deployment-owned directory')
        if final.exists():
            final.replace(old)
        try:
            staged.replace(final)
        except OSError:
            old.replace(final)
            raise
        if old.exists():
            shutil.rmtree(old)


PERSONAL_MANIFEST = 'deploy/profiles/personal.json'
PERSONAL_STAGING_SUFFIX = 'setup'
PERSONAL_RECORD = 'personal.json'
HERMES_HOME = '/opt/data'  # where the Hermes container sees its data
HERMES_UID = HERMES_GID = 10000
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _personal_contract(source):
    """Validate the whole personal-profile contract up front; every schema fault is a ValueError."""
    def need(ok, what):
        if not ok:
            raise ValueError('Personal profile contract: ' + what)

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def contained(relative, what):
        need(text(relative), what + ' must be a path')
        path = (source / relative).resolve()
        need(path.is_relative_to(source.resolve()) and path.is_file(), what + ' must be a file inside the release')
        return path

    try:
        manifest = json.loads((source / PERSONAL_MANIFEST).read_text())
        need(isinstance(manifest, dict), 'the manifest must be an object')
        name = manifest.get('profile')
        need(isinstance(name, str) and re.fullmatch(r'[a-z][a-z0-9]{1,23}', name) and name != 'default',
             'profile name is invalid')
        need(text(manifest.get('description')), 'description is required')
        role = contained(manifest.get('role_file'), 'role_file').read_text()
        need(text(role), 'the role file is empty')
        model = manifest.get('model')
        need(isinstance(model, dict), 'model must be an object')
        pilot = json.loads(contained(model.get('source'), 'model.source').read_text())
        need(isinstance(pilot, dict) and isinstance(pilot.get('model'), dict), 'the pilot model is missing')
        provider, default = pilot['model'].get('provider'), pilot['model'].get('default')
        need(text(provider) and text(default), 'the pilot model needs provider and default')
        config = manifest.get('config')
        first = ('platforms.discord.enabled', 'approvals.mode', 'approvals.cron_mode')
        need(isinstance(config, dict), 'config must be an object')
        need(config.keys() <= {*first, 'terminal.cwd'}, 'config includes an unsupported key')
        need(config.get('platforms.discord.enabled') is False, 'Discord must be declared disabled')
        need(config.get('approvals.mode') == 'manual', 'approvals.mode must be manual')
        need(config.get('approvals.cron_mode') == 'deny', 'approvals.cron_mode must be deny')
        need(config.get('terminal.cwd') == f'{HERMES_HOME}/workspaces/{name}', 'terminal.cwd must be the profile workspace')
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError('Personal profile contract: unexpected structure (' + type(exc).__name__ + ')') from exc
    # Apply the restrictive settings first.
    settings = {key: config[key] for key in first}
    settings.update({'model.provider': provider, 'model.default': default, 'terminal.cwd': config['terminal.cwd']})
    return {'name': name, 'description': manifest['description'], 'role': role, 'settings': settings}


def _directory_identity(path, *, dir_fd=None):
    """[device, inode] of a real directory, None when absent; a symlink or file there is an error."""
    try:
        info = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f'{Path(path).name} must be a real directory')
    return [info.st_dev, info.st_ino]


def _personal_record(state, name):
    path = state / 'provisioning' / PERSONAL_RECORD
    if path.parent.exists() or path.parent.is_symlink():
        info = path.parent.stat(follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != ROOT_UID or info.st_mode & 0o077:
            raise ValueError('The personal provisioning directory must be root-private')
    if path.is_symlink():
        raise ValueError('The personal provisioning record must not be a symlink')
    if not path.exists():
        return {'state': 'none'}
    record = json.loads(path.read_text())
    ok = (isinstance(record, dict) and record.get('profile') == name
          and record.get('state') in ('creating', 'staged', 'prepared', 'complete'))
    if ok and record['state'] in ('staged', 'prepared'):
        fields = ('identity', 'workspace') if record['state'] == 'prepared' else ('identity',)
        ok = all(isinstance(record.get(key), list) and len(record[key]) == 2
                 and all(type(n) is int for n in record[key]) for key in fields)
    if not ok:
        raise ValueError('The personal provisioning record is unreadable')
    return record


def _save_personal_record(state, name, phase, **fields):
    directory = state / 'provisioning'
    directory.mkdir(mode=0o700, exist_ok=True)
    payload = {'profile': name, 'state': phase, 'updated': datetime.now(timezone.utc).isoformat(), **fields}
    _root_write(directory, PERSONAL_RECORD, json.dumps(payload) + '\n', 0o600)


def _rename_directory_noreplace(src_fd, src, dst_fd, dst):
    # Linux deploy hosts use renameat2. macOS has the equivalent for local tests.
    libc = ctypes.CDLL(None, use_errno=True)
    rename, flag = (libc.renameatx_np, 4) if sys.platform == 'darwin' else (libc.renameat2, 1)
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), flag):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _build_personal_profile(source, home, contract, staging, run):
    # Only the disposable CLI container sees this home. It never mounts the live Hermes tree.
    image = json.loads((source / 'deploy/versions.json').read_text())['hermes']['image']
    container = ['docker', 'run', '--rm', '--init', '--pull', 'never', '--network', 'none', '--read-only',
                 '--tmpfs', '/tmp', '--user', f'{HERMES_UID}:{HERMES_GID}',
                 '--env', f'HERMES_HOME={HERMES_HOME}', '--env', f'HOME={HERMES_HOME}',
                 '--mount', f'type=bind,source={home},target={HERMES_HOME}']

    def execute(program, *args):
        return run(container + ['--entrypoint', program, image, *args])

    def cli(*args):
        return execute('/opt/hermes/.venv/bin/hermes', *args)

    name = contract['name']
    cli('profile', 'create', staging, '--no-alias')
    settings = contract['settings']
    for key, value in settings.items():
        cli('-p', staging, 'config', 'set', key, json.dumps(value) if isinstance(value, bool) else value)
    for key, value in settings.items():
        if json.loads(cli('-p', staging, 'config', 'get', '--json', key)) != value:
            raise ValueError('Hermes did not apply the personal profile setting ' + key)
    soul = f'{HERMES_HOME}/profiles/{staging}/SOUL.md'
    execute('sh', '-c', 'umask 022; printf %s "$1" > "$2.next" && mv -f "$2.next" "$2"',
            'write-soul', contract['role'], soul)
    if execute('cat', soul).strip() != contract['role'].strip():
        raise ValueError('The personal role instructions did not read back')
    identity = _directory_identity(home / 'profiles' / staging)
    if identity is None:
        raise ValueError('Hermes did not create the personal staging profile')
    cli('profile', 'rename', staging, name)
    if _directory_identity(home / 'profiles' / name) != identity:
        raise ValueError('Hermes did not rename the verified personal staging profile')
    cli('profile', 'describe', name, '--text', contract['description'])
    return identity


def ensure_personal_profile(source, state, run):
    """Build in a private home, then publish only the verified directory without replacing a name."""
    contract = _personal_contract(source)
    name = contract['name']
    staging = name + PERSONAL_STAGING_SUFFIX
    hermes = state / 'hermes'
    record = _personal_record(state, name)
    if record['state'] == 'complete':
        return 'present'

    with ExitStack() as stack:
        def open_directory(path, parent=None):
            try:
                fd = os.open(path, DIRECTORY_FLAGS, dir_fd=parent)
            except OSError as exc:
                raise ValueError('The personal provisioning path must be real directories') from exc
            stack.callback(os.close, fd)
            return fd

        home_fd = open_directory(hermes)
        profiles_fd = open_directory('profiles', home_fd)
        target_id = _directory_identity(name, dir_fd=profiles_fd)
        prepared = record['state'] == 'prepared'
        if target_id is not None and (not prepared or target_id != record['identity']):
            return 'present'
        if _directory_identity(staging, dir_fd=profiles_fd) is not None and target_id is None:
            raise ValueError('A personal staging profile already exists in the live Hermes home')
        try:
            os.mkdir('workspaces', 0o755, dir_fd=home_fd)
        except FileExistsError:
            pass
        workspaces_fd = open_directory('workspaces', home_fd)
        workspace_id = _directory_identity(name, dir_fd=workspaces_fd)
        if workspace_id is not None and (not prepared or workspace_id != record['workspace']):
            raise ValueError('The personal workspace exists without a matching deployment record')

        def verify_live_layout():
            for fd, path, parent in ((home_fd, hermes, None), (profiles_fd, 'profiles', home_fd),
                                     (workspaces_fd, 'workspaces', home_fd)):
                info = os.fstat(fd)
                if _directory_identity(path, dir_fd=parent) != [info.st_dev, info.st_ino]:
                    raise ValueError('The live Hermes directory layout changed during provisioning')

        if target_id is None:
            directory = state / 'provisioning'
            directory.mkdir(mode=0o700, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=directory, prefix='.personal-build-') as temporary:
                build = Path(temporary)
                home = build / 'home'
                home.mkdir(mode=0o700)
                os.chown(home, HERMES_UID, HERMES_GID)
                target_id = _build_personal_profile(source, home, contract, staging, run)
                build_fd = open_directory(build)
                built_profiles_fd = open_directory(home / 'profiles')
                if _directory_identity(name, dir_fd=built_profiles_fd) != target_id:
                    raise ValueError('The built personal profile changed before publication')
                new_workspace = workspace_id is None
                if new_workspace:
                    workspace = build / 'workspace'
                    workspace.mkdir(mode=0o700)
                    os.chown(workspace, HERMES_UID, HERMES_GID)
                    workspace_id = _directory_identity(workspace)

                verify_live_layout()
                _save_personal_record(state, name, 'prepared', identity=target_id, workspace=workspace_id)
                if new_workspace:
                    _rename_directory_noreplace(build_fd, 'workspace', workspaces_fd, name)
                if _directory_identity(name, dir_fd=workspaces_fd) != workspace_id:
                    raise ValueError('The personal workspace changed before publication')
                _rename_directory_noreplace(built_profiles_fd, name, profiles_fd, name)

        verify_live_layout()
        if (workspace_id is None or _directory_identity(name, dir_fd=workspaces_fd) != workspace_id
                or _directory_identity(name, dir_fd=profiles_fd) != target_id):
            raise ValueError('The published personal profile or workspace changed during provisioning')
        _save_personal_record(state, name, 'complete', identity=target_id, workspace=workspace_id)
        return 'resumed' if prepared else 'created'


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


HEALTH_SERVICES = ('hermes', 't3', 'hindsight',
                   'twenty-db', 'twenty-redis', 'twenty-server', 'twenty-worker')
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


def container_health(crm):
    # Only fixed container names and Docker state/health enums cross this boundary.
    services = {name: 'disabled' if name.startswith('twenty-') and not crm else 'unavailable'
                for name in HEALTH_SERVICES}
    names = ['nixos-' + name for name, status in services.items() if status != 'disabled']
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
    """Non-secret status for the no-agent company health loop (Hermes cannot read root receipts).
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
                  'observed_at': now.isoformat(), 'containers': container_health(crm_enabled(state)),
                  'approval_worker_last_success': health_record(
                      state / 'approvals/state/last-success.json').get('completed_at'),
                  'pack_sync': pack_health(state), 't3_provider_auth': t3_auth_presence(state / 't3/home')}
        expiry = health_metadata(pat_expiry, 11).strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', expiry):
            try:
                status['builder_pat_expires_on'] = date.fromisoformat(expiry).isoformat()
            except ValueError:
                pass
        text = json.dumps(status, indent=2) + '\n'
        try:
            if (state / 'health').is_dir():
                _root_write(state / 'health', 'health.json', text, 0o644)  # read by the T3 health workflow
        except (OSError, ValueError):
            print('Health publication for T3 failed.', file=sys.stderr)
        _write_in_hermes(state / 'hermes', ['nix'], 'health.json', text, 0o644)
    except (OSError, ValueError):
        print('Health status publication failed; deployment outcome unchanged.', file=sys.stderr)


GATE_LOOPS = ('outcome', 'distill', 'improvement')
# Gate files belong to the Hermes user. Deployment-owned cron scripts live in a sibling directory.
INSTALL_SCRIPT = '\n'.join((
    'set -e; umask 022; dir="$1"; name="$2"; mode="$3"; scripts="${dir%/*}"; profile="${scripts%/*}"',
    # Never follow a link out of the profile: refuse before any write.
    'for p in "$profile" "$scripts" "$dir"; do',
    '  if [ -L "$p" ]; then echo "refusing symlinked $p" >&2; exit 1; fi',
    'done',
    'mkdir -p "$dir"; cd -P "$dir"',
    'if [ "$(pwd -P)" != "$dir" ]; then echo "refusing $dir: resolves elsewhere" >&2; exit 1; fi',
    # Stage with noclobber (O_EXCL) inside the verified directory and rename within it.
    'set -C; tmp=".$name.$$"; trap \'rm -f "$tmp"\' EXIT; cat > "$tmp"; chmod "$mode" "$tmp"; '
    # os.replace renames onto the exact path; mv -f would drop the file inside a directory at the destination.
    'python3 -c "import os, sys; os.replace(sys.argv[1], sys.argv[2])" "$tmp" "$name"',
))


def _hermes_install(run, home, name, text, mode):
    """Write one file below `home` (a path inside the Hermes container) as uid 10000, content over stdin."""
    run(['docker', 'exec', '-i', '-u', '10000', 'nixos-hermes', 'sh', '-c', INSTALL_SCRIPT,
         'install-script', f'{home}/scripts/nix-gates', name, mode], input=text)


def install_gate_scripts(source, state, run=run):
    """Refresh Hermes-owned idle gates in each registered profile."""
    hermes = state / 'hermes'
    collector = (source / 'skills/company-ops/scripts/collect_evidence.py').read_text()
    homes = [HERMES_HOME] + [f'{HERMES_HOME}/profiles/{t.parent.name}' for t in os_skill_targets(state) if t.parent != hermes]
    for home in homes:
        for loop in GATE_LOOPS:
            _hermes_install(run, home, f'gate-{loop}.py', collector, '755')


NIXKIT_SKILLS = '/opt/data/skills/nixkit'  # default profile: only core skills it has no native copy of
LEAD_SKILLS = '/opt/nixkit-core'  # every core skill, read-only, outside any profile's own skills tree


def lead_core_volumes(core, names):
    """Read-only binds of the complete core selection for venture leads' `skills.external_dirs`."""
    missing = [name for name in names if not (core / name / 'SKILL.md').is_file()]
    if missing:
        raise ValueError('The pack release lacks core skills: ' + ', '.join(missing))
    return [{'type': 'bind', 'source': str(core / name), 'target': f'{LEAD_SKILLS}/{name}', 'read_only': True,
             'bind': {'create_host_path': False}} for name in sorted(names)]


def pack_volumes(core, selected, core_names):
    """Compose volumes per service: the missing-core binds mounts.py selected for each native home,
    every core skill for venture leads (hermes) and the whole pack release for T3 (/opt/nixkit)."""
    allowed = set(core_names)
    volumes = {}
    for service, target in (('hermes', NIXKIT_SKILLS), ('t3', '/var/lib/t3/.agents/skills')):
        names = selected[service]
        if not isinstance(names, list) or any(not isinstance(n, str) or not re.fullmatch(r'[a-z0-9-]+', n)
                                              or n not in allowed for n in names):
            raise ValueError('Invalid core mount selection')
        volumes[service] = {'volumes': [
            {'type': 'bind', 'source': str(core / name), 'target': target + '/' + name, 'read_only': True,
             'bind': {'create_host_path': False}} for name in names]}
    volumes['hermes']['volumes'] += lead_core_volumes(core, allowed)
    volumes['t3']['volumes'].append({'type': 'bind', 'source': str(core), 'target': '/opt/nixkit',
                                     'read_only': True, 'bind': {'create_host_path': False}})
    return volumes


def share_core_skills(state, run=run):
    """Give each venture lead the complete NixKit core: put the read-only LEAD_SKILLS mount in its
    `skills.external_dirs`, keeping other entries and replacing the partial default-profile directory
    an earlier deployment added. Profile-local skills still win."""
    hermes = state / 'hermes'
    for target in os_skill_targets(state):
        if target.parent == hermes:
            continue
        cli = ['docker', 'exec', '-u', '10000', 'nixos-hermes', 'hermes', '-p', target.parent.name]
        key = 'skills.external_dirs'
        current = _config_value(run, cli, key)
        current = [] if current is None else [current] if isinstance(current, str) else current
        if not isinstance(current, list) or not all(isinstance(entry, str) for entry in current):
            raise ValueError('A venture skills.external_dirs value is not a list of paths')
        if LEAD_SKILLS in current and NIXKIT_SKILLS not in current:
            continue  # already complete, and no partial default-profile entry left to replace
        wanted = [entry for entry in current if entry not in (NIXKIT_SKILLS, LEAD_SKILLS)] + [LEAD_SKILLS]
        run(cli + ['config', 'set', key, json.dumps(wanted)])
        if _config_value(run, cli, key) != wanted:
            raise ValueError('Hermes did not record the NixKit skills directory for a venture lead')


def install_company_scripts(source, state):
    """Deployment-owned copies for Hermes' no-agent crons (scripts/nix-os/)."""
    hermes = state / 'hermes'
    scripts = hermes / 'scripts'
    owner = hermes.stat()
    if scripts.is_symlink():
        raise ValueError('Hermes scripts path must not be a symlink')
    if not scripts.exists():
        scripts.mkdir(mode=0o755)
        os.chown(scripts, owner.st_uid, owner.st_gid)
    target = scripts / 'nix-os'
    if target.is_symlink():
        raise ValueError('Hermes scripts/nix-os must not be a symlink')
    target.mkdir(mode=0o755, exist_ok=True)
    for skill, name in (('company-ops', 'health.py'), ('company-ops', 'digest.py'), ('crm-lead-ops', 'crm.py')):
        _root_write(target, name, (source / 'skills' / skill / 'scripts' / name).read_text(), 0o755)
    _root_write(target, 'drift_metrics.py', (source / 'automation/quality/metrics.py').read_text(), 0o755)


def apply(revision, source, state, current, run=run, t3_credential=renew_t3_credential,
          t3_loaded=confirm_t3_credential, units=sync_recovery_units, memory=configure_memory,
          login=install_hindsight_login, redaction=probe_hermes_redaction, personal=ensure_personal_profile,
          memory_preflight=preflight_memory, retire_drive=retire_drive_bridge):
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('An exact commit SHA is required')
    if not state.is_dir() or state.is_symlink():
        raise ValueError('Existing native state root is required')
    candidate = state / ('.deployment-' + revision + '.env')
    attempt = {'revision': revision, 'started_at': datetime.now(timezone.utc).isoformat(), 'status': 'deploying'}
    write_json(state / 'deployment-attempt.json', attempt)
    try:
        if not all((state / name).is_dir() and not (state / name).is_symlink()
                   for name in ('hermes', 'knowledge/company')):
            raise ValueError('Existing native state and KB are required')
        if current.exists() and not current.is_symlink():
            raise ValueError('Operator must adopt the existing source directory as a symlink first')
        desired = native_inputs(source)
        if json.loads((state / 'installed-inputs.json').read_text()) != desired:
            raise ValueError('Native inputs changed; refresh KB, Kit, profiles or instructions explicitly first')
        versions = json.loads((source / 'deploy/versions.json').read_text())
        installed = json.loads((state / 'hermes/nix/versions.json').read_text())
        if {k: v for k, v in installed.items() if k not in RUNTIMES} != desired['dependencies']:
            raise ValueError('Installed native dependency pins do not match the reviewed source')
        base_image = versions['hermes']['base_image']
        if not re.fullmatch(r'nousresearch/hermes-agent@sha256:[0-9a-f]{64}', base_image):
            raise ValueError('Only digest-pinned official images may deploy')
        hermes_image = versions['hermes']['image']
        recipe = (source / 'deploy/hermes/Dockerfile').read_bytes()
        if hermes_image != 'nixos-hermes:' + hashlib.sha256(recipe).hexdigest()[:16] or \
                recipe.decode().splitlines()[0] != 'FROM ' + base_image:
            raise ValueError('Hermes runtime recipe differs from its declared image pins')
        if not run(['docker', 'image', 'ls', '--quiet', hermes_image]).strip():
            run(['docker', 'build', '--tag', hermes_image, str(source / 'deploy/hermes')])
        candidate.write_text(''.join(key + '=' + json.dumps(value) + '\n' for key, value in {
            'NIX_CLEAN_ROOT': str(state), 'HERMES_IMAGE': hermes_image,
            'T3_BUILD_TAG': t3_build_tag(source),
        }.items()))
        ensure_t3_state(state)
        ensure_approval_state(state)
        ensure_hindsight_state(state)
        candidate.chmod(0o600)
        crm = crm_enabled(state)
        if crm:
            ensure_twenty_state(state)
        else:
            # A disabled CRM must not keep writing: stop (never remove) any running Twenty container.
            running = set(run(['docker', 'ps', '--format', '{{.Names}}', '--filter', 'name=^nixos-twenty-']).split())
            for name in ('nixos-twenty-worker', 'nixos-twenty-server', 'nixos-twenty-db', 'nixos-twenty-redis'):
                if name in running:  # apps drain before their datastores stop
                    run(['docker', 'stop', '--time', '90', name])
        ensure_t3_image(source, run)
        run(['python3', str(source / 'scripts/deploy-os.py'), '--prepare-packs', revision, str(source)])
        compose = ['docker', 'compose', '--project-name', 'nixos', '--env-file', str(candidate),
                   '--file', str(source / 'deploy/compose.yaml'), '--file', str(state / 'packs.compose.json')] + (['--profile', 'crm'] if crm else [])
        run(compose + ['config', '--quiet'])
        run(compose + ['pull', '--ignore-buildable'])
        memory_preflight(source, state, hermes_image, run)
        redaction(source, hermes_image, run)  # before up: a failure changes nothing running
        ensure_t3_workflow_inputs(source, state)  # a running T3 reloads these at once, so after every check
        run(compose + ['up', '--detach', '--wait', '--wait-timeout', '300'])
        # Paperclip is retired (no work since 2026-11-23): stop, never remove; its state stays under
        # NIX_CLEAN_ROOT/paperclip and in every recovery image for rollback.
        if run(['docker', 'ps', '--quiet', '--filter', 'name=^nixos-paperclip$']).strip():
            run(['docker', 'stop', '--time', '90', 'nixos-paperclip'])
        observed = run(['docker', 'inspect', '--format', '{{.Config.Image}} {{.State.Health.Status}}', 'nixos-hermes'])
        if observed != hermes_image + ' healthy':
            raise ValueError('Native image or health readback differs from the declared deployment')
        if run(['docker', 'inspect', '--format', '{{.Config.Image}} {{.State.Health.Status}}', 'nixos-t3']) \
                != 'nixos-t3:' + t3_build_tag(source) + ' healthy':
            raise ValueError('T3 image or health readback differs from the declared deployment')
        if run(['docker', 'inspect', '--format', '{{.Config.Image}} {{.State.Health.Status}}', 'nixos-hindsight']) \
                != HINDSIGHT_IMAGE + ' healthy':
            raise ValueError('Hindsight image or health readback differs from the declared deployment')
        if crm and run(['docker', 'inspect', '--format', '{{.State.Health.Status}}', 'nixos-twenty-server']) != 'healthy':
            raise ValueError('Twenty CRM health readback failed')
        listeners = run(['ss', '-lntH']).splitlines()
        for port in ('18642', '19119', '3773', '18888') + (('3020',) if crm else ()):
            addresses = [line.split()[3] for line in listeners if len(line.split()) >= 5
                         and line.split()[3].rsplit(':', 1)[-1] == port]
            if addresses != ['127.0.0.1:' + port]:
                raise ValueError('A pilot listener is missing or is not exclusively loopback')
        run(['docker', 'exec', '-u', '10000', '-w', '/knowledge/company', 'nixos-hermes',
             '/opt/data/nix/kb/.venv/bin/python', '-m', 'unittest', 'discover', '-s', 'tests', '-q'])
        credential_changed = t3_credential(state)
        registration_pending = register_t3_for_leads(state, run)
        try:
            personal(source, state, run)
        except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
            # Additive and retried by every deployment: never block the company runtime on it. Only our
            # own validation messages are printed; native command output and argv can hold role text.
            detail = f': {exc}' if type(exc) is ValueError else ''
            print('Personal profile provisioning failed; deployment continues and retries next run' + detail,
                  file=sys.stderr)
        memory_pending = memory(state, run)
        if credential_changed or registration_pending.exists() or memory_pending.exists():
            # Hermes reads MCP_T3_API_KEY from its private .env at start (renewals are ~monthly), and
            # imports a newly installed memory plugin's client only in a new gateway process.
            run(['docker', 'restart', '--timeout', '60', 'nixos-hermes'])
            run(compose + ['up', '--detach', '--wait', '--wait-timeout', '300'])
            t3_loaded(state)  # only after a healthy restart; an interrupted run retries the restart
            registration_pending.unlink(missing_ok=True)
            memory_pending.unlink(missing_ok=True)
        units(source, run)
        login(source)
        retire_drive(state, run)
        sync_os_skills(source, state)
        install_company_scripts(source, state)
        install_gate_scripts(source, state, run)
        share_core_skills(state, run)
        link = current.with_name(current.name + '.next')
        if link.is_symlink():
            link.unlink()  # Recover a temporary pointer left by an interrupted deployment.
        link.symlink_to(source)
        link.replace(current)
        candidate.replace(state / 'deployment.env')
        write_json(state / 'hermes/nix/versions.json', versions)
        write_json(state / 'versions.json', versions)
        (state / 'source-revision').write_text(revision + '\n')
        receipt = dict(attempt, status='healthy', completed_at=datetime.now(timezone.utc).isoformat(),
                       images={'hermes': hermes_image, 't3': 'nixos-t3:' + t3_build_tag(source)})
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
    selected = {}
    for service, uid, home in [('hermes', '10000', state / 'hermes'), ('t3', '10010', state / 't3/home')]:
        selected[service] = json.loads(subprocess.check_output([*runner, '--read-only', '--network=none', '--user', uid,
                                                               '-v', f'{home}:/native:ro', '-v', f'{core}:/core:ro',
                                                               image, '/release/deploy/packs/mounts.py', service]))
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
