#!/usr/bin/env python3
"""Generic, idempotent venture lifecycle for one multi-profile Hermes runtime.

Runs inside the Hermes container (HERMES_HOME). The registry is native runtime state at
$HERMES_HOME/ventures/<id>/; Git holds only this tool and its templates. Every native
cron mutation goes through the `hermes` CLI. Board admission uses the pinned Kanban store.

  venture.py create  --id ID --name NAME --mission TEXT --approval-ref REF [--prd F] [--gtm F]
                     [--pack P ...] [--crm] [--repo OWNER/NAME] [--timezone TZ] [--dry-run]
  venture.py bind-discord ID --channel CHANNEL_ID
  venture.py pause|resume|retire --id ID [--reason TEXT]
  venture.py stage   --id ID --to operating|scaling|pivoting
  venture.py reconcile --id ID
  venture.py release --id ID TASK_ID [TASK_ID ...]
  venture.py status  [--id ID]

No venture name is built in. A pre-existing profile that this registry did not create is
never adopted, so historical/legacy profiles cannot be reactivated by a new venture.
"""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import string
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE.parent / 'templates'
GATE_SOURCE = HERE.parent.parent / 'company-ops' / 'scripts' / 'collect_evidence.py'
SCHEMA_VERSION = 1
ID_RE = re.compile(r'[a-z][a-z0-9]{1,23}')
DISCORD_ID_RE = re.compile(r'[1-9][0-9]{14,19}')
# Names that already mean something in Hermes or in the company runtime.
RESERVED = {'default', 'lnx', 'personal', 'engineer', 'reviewer', 'root', 'admin', 'hermes', 'nix'}
LIFECYCLE = ('approved', 'incubating', 'operating', 'scaling', 'pivoting', 'paused', 'retired')
ACTIVE = {'incubating', 'operating', 'scaling', 'pivoting'}
CORE_PACKS = ['core']
DEFAULT_PACKS = ['core', 'product', 'research', 'growth', 'sales']
PACKS = {'core', 'engineering', 'product', 'growth', 'sales', 'content', 'design', 'research',
         'operations', 'data-ai'}
MARKER = 'nix-venture.json'
BUDGETS = {
    'max_cards_per_window': 3, 'max_attempt_minutes': 5, 'failure_limit': 2,
    'max_work_minutes_per_window': 30, 'max_concurrent_workers': 1, 'spend_limit': 0,
}
FACTORY = '/opt/data/skills/nix-os/venture-factory/scripts/venture.py'
CONSTRAINT = re.compile(r'^#{1,6} Current constraint\s*$', re.MULTILINE)
# A card that failed the doctrine's money test (venture-lead/DOCTRINE.md) is never released.
POTENTIAL = re.compile(r'^#{1,6} Potential\s*$', re.MULTILINE)
RETIRED_KEYS = re.compile(r'^\s*(?:export\s+)?(?:MCP_T3_API_KEY|TWENTY_API_KEY)\s*=')
VAULT_SCRIPT = HERE.parent.parent / 'google-drive' / 'scripts' / 'vault.py'
VAULT_RECEIPT = 'knowledge-vault.json'


class Refusal(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def atomic_write(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.')
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class Hermes:
    """Thin CLI wrapper; tests substitute HERMES_BIN with a fake."""

    def __init__(self, home, binary=None, dry_run=False):
        self.home = Path(home).expanduser().absolute()
        self.binary = binary or os.environ.get('HERMES_BIN', 'hermes')
        self.dry_run = dry_run
        self.planned = []

    def run(self, *argv, profile=None, board=None, mutate=True, missing_config=None):
        cmd = [self.binary]
        if profile:
            cmd += ['-p', profile]
        if board:
            cmd += ['kanban', '--board', board]
        cmd += list(argv)
        if mutate and self.dry_run:
            self.planned.append(cmd)
            return ''
        env = dict(os.environ, HERMES_HOME=str(self.home))
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=300)
        except subprocess.TimeoutExpired:
            raise Refusal(f'hermes command timed out: {" ".join(cmd[1:4])} …') from None
        if result.returncode:
            if missing_config and result.stderr.rstrip().endswith(f'Config key not set: {missing_config}'):
                return None  # absent, which is distinct from an explicitly configured JSON null
            raise Refusal(f'hermes command failed: {" ".join(cmd[1:4])} …')
        return result.stdout

    def config_get(self, key, optional=False, missing=None):
        out = self.run('config', 'get', key, '--json', '--raw', profile='default',
                       mutate=False, missing_config=key if optional else None)
        return missing if out is None else json.loads(out)

    def profile_dir(self, name):
        return self.home / 'profiles' / name

    def boards(self):
        if self.dry_run:
            # Read-only: board metadata files only (the CLI listing may initialize databases).
            found = {}
            for meta in sorted((self.home / 'kanban' / 'boards').glob('*/board.json')):
                data = json.loads(meta.read_text())
                found[meta.parent.name] = {'slug': meta.parent.name, 'archived': bool(data.get('archived'))}
            return found
        return {b['slug']: b for b in json.loads(self.run('kanban', 'boards', 'list', '--json', '--all', mutate=False) or '[]')}

    def cron_jobs(self, profile):
        store = self.profile_dir(profile) / 'cron' / 'jobs.json'
        if not store.exists():
            return []
        data = json.loads(store.read_text())
        jobs = data.get('jobs', []) if isinstance(data, dict) else data
        return jobs


class Registry:
    def __init__(self, home):
        # Agent-owned runtime state. ($HERMES_HOME/nix is root-owned deployment metadata.)
        self.root = Path(home) / 'ventures'

    def path(self, vid):
        return self.root / vid

    def load(self, vid):
        manifest = self.path(vid) / 'manifest.json'
        return json.loads(manifest.read_text()) if manifest.exists() else None

    def save(self, manifest):
        current = self.load(manifest['id'])
        if current == manifest:
            return
        manifest['updated_at'] = now()
        atomic_write(self.path(manifest['id']) / 'manifest.json', json.dumps(manifest, indent=2) + '\n')

    def all(self):
        if not self.root.is_dir():
            return []
        return [json.loads(p.read_text()) for p in sorted(self.root.glob('*/manifest.json'))]


def render(name, values):
    return string.Template((TEMPLATES / name).read_text()).substitute(values)


def loops(manifest):
    """Logical loop templates as native cron jobs owned by the lead profile."""
    vid = manifest['id']
    budget = manifest['budgets']
    guard = (f'Read /opt/data/ventures/{vid}/manifest.json first. Stop unless its lifecycle is '
             'incubating, operating, scaling or pivoting.')
    return [
        {'name': f'{vid}-outcome', 'schedule': '0 7 * * *', 'script': 'nix-gates/gate-outcome.py',
         'prompt': (f'Venture outcome loop for {vid}. {guard} Work the open cards or undelivered approvals in the evidence bundle. '
                    'On a charter review wake, record the next priorities or that nothing is worth doing. '
                    'Read CHARTER.md, measure its outcome metrics '
                    'at their sources, and rank eligible Kanban cards with the Current constraint first. '
                    f'Release up to {budget["max_cards_per_window"]} via python3 {FACTORY} release '
                    f'--id {vid} TASK_ID [TASK_ID ...], in rank and dependency order. '
                    f'Reserve {budget["max_attempt_minutes"]} minutes per attempt with failure limit '
                    f'{budget["failure_limit"]}, up to {budget["max_work_minutes_per_window"]} work minutes '
                    f'per window, {budget["max_concurrent_workers"]} worker per lead and zero spend. '
                    'Leave unselected cards unassigned. Let native Kanban run the batch and advance dependencies. '
                    'Review the previous results and blockers on evidence. Queue founder-gated actions.')},
        {'name': f'{vid}-distill', 'schedule': '0 6 * * 1', 'script': 'nix-gates/gate-distill.py',
         'prompt': (f'Weekly workflow-distillation review for {vid}. {guard} Find a procedure that succeeded '
                    'at least twice. If a deterministic script, skill or workflow would remove repeated reasoning, '
                    'open an unassigned Kanban card for the outcome loop to rank. Do not change the metric '
                    'that judges it. Distill through a PR with tests. Deterministic-first: a correction that '
                    'recurs (>=2 sanitized examples in the evidence bundle) gets a script, CI check, lint or '
                    'API constraint before any skill prose. Never auto-apply; never edit the tests or metric '
                    'that judge your own change in the same PR.')},
    ]


def hermes_root(home):
    """The registry is runtime-wide: resolve a named profile's home to the Hermes root."""
    path = Path(home)
    return str(path.parent.parent) if path.parent.name == 'profiles' else str(path)


def validate_id(vid):
    if not ID_RE.fullmatch(vid or '') or vid in RESERVED:
        raise Refusal('Venture id must be 2-24 lowercase letters/digits, start with a letter, and not be reserved')


@contextmanager
def venture_lock(registry, vid):
    """Serialize all operations on one venture (create, lifecycle) across processes."""
    directory = registry.path(vid)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / '.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def marker_ok(hermes, vid):
    directory, marker = hermes.profile_dir(vid), hermes.profile_dir(vid) / MARKER
    if directory.is_symlink() or not directory.is_dir() or marker.is_symlink() or not marker.is_file():
        return False
    try:
        return json.loads(marker.read_text()).get('venture') == vid
    except (OSError, json.JSONDecodeError):
        return False


def require_owned(hermes, manifest):
    if not marker_ok(hermes, manifest['lead_profile']):
        raise Refusal(f'Profile {manifest["lead_profile"]} is not the registry-owned lead; refusing to act on it')


def discord_founder(hermes):
    allowed = hermes.config_get('DISCORD_ALLOWED_USERS', optional=True)
    if not allowed:
        for key in ('discord.allow_from', 'platforms.discord.extra.allow_from',
                    'platforms.discord.extra.allowed_users'):
            allowed = hermes.config_get(key, optional=True)
            if allowed is not None:
                break
    entries = allowed if isinstance(allowed, list) else str(allowed or '').split(',')
    users = {str(entry).strip() for entry in entries if str(entry).strip()}
    if len(users) != 1 or not DISCORD_ID_RE.fullmatch(next(iter(users))):
        raise Refusal('The default Discord bot allowlist must identify exactly one numeric founder user ID')
    return next(iter(users))


MISSING = object()


def discord_routes(hermes, manifest, channel, enabled):
    """Plan an edit to this venture's row in the default gateway's shared route table."""
    key = 'profile_routes'
    current = hermes.config_get(key, optional=True, missing=MISSING)
    if current is MISSING:
        key = 'gateway.profile_routes'
        current = hermes.config_get(key, optional=True, missing=MISSING)
        if current is MISSING:
            current = []  # no route table yet: the first bind creates it
    # An explicit null (or any non-list) is a malformed table and is refused below.
    if not isinstance(current, list) or any(not isinstance(row, dict) for row in current):
        raise Refusal('The default gateway profile route table is invalid')
    lead = manifest['lead_profile']
    name = f'nix-venture-{manifest["id"]}'
    owned = [row for row in current if row.get('name') == name]
    if len(owned) > 1 or any(row.get('platform') != 'discord' or row.get('profile') != lead
                             or row.get('bot_profile') not in (None, '', 'default') for row in owned):
        raise Refusal('The venture Discord route name is already in use')
    if enabled:
        if hermes.config_get('gateway.multiplex_profiles') is not True:
            raise Refusal('Venture Discord routing requires the default multiplexed gateway')
        homes = (hermes.config_get('DISCORD_HOME_CHANNEL', optional=True),
                 hermes.config_get('platforms.discord.home_channel.chat_id', optional=True))
        if any(str(home or '').strip().rstrip('/').rsplit('/', 1)[-1] == channel for home in homes):
            raise Refusal('The existing LNX home channel cannot be bound to a venture')
        desired = {'name': name, 'platform': 'discord', 'profile': lead, 'chat_id': channel,
                   'user_id': discord_founder(hermes), 'enabled': True}
    else:
        desired = {**owned[0], 'enabled': False} if owned else None

    leftovers = 0
    for row in current:
        if (row in owned or row.get('platform') != 'discord'
                or row.get('bot_profile') not in (None, '', 'default')):
            continue
        if row.get('profile') == lead:
            if enabled:
                raise Refusal('An unmanaged Discord route already targets this venture lead')
            leftovers += 1  # disabling never fails on operator rows; they are reported below
        if enabled and channel in (str(row.get('chat_id')), str(row.get('thread_id'))):
            raise Refusal('This Discord channel already has a gateway profile route')

    if leftovers:
        print(f'Warning: {leftovers} unmanaged Discord route(s) still target {lead}; '
              'disable them by hand if the lead must be unreachable.', file=sys.stderr)
    if owned:
        updated = [desired if row in owned else row for row in current]
    else:
        updated = [*current, desired] if desired else current
    return key, current, updated


def apply_discord(hermes, registry, manifest, channel, configured, routes):
    key, current, updated = routes
    if updated != current:
        hermes.run('config', 'set', key, json.dumps(updated), profile='default')
        if hermes.config_get(key) != updated:
            raise Refusal('Discord route configuration did not match its readback')
    discord = manifest['integrations']['discord']
    state = {'channel': channel, 'status': 'configured' if configured else 'disabled'}
    if updated != current or any(discord.get(field) != value for field, value in state.items()):
        discord.update(state, receipt={'at': now(), **state})
        registry.save(manifest)
    print('Discord route configuration read back. Restart the shared Hermes gateway to apply it.',
          file=sys.stderr)


def bind_discord(args, hermes, registry):
    channel = args.channel
    if not DISCORD_ID_RE.fullmatch(channel):
        raise Refusal('Supply a numeric Discord channel ID')
    with venture_lock(registry, args.id), venture_lock(registry, '.discord'):
        manifest = registry.load(args.id)
        if manifest is None or manifest['lifecycle'] not in ACTIVE:
            raise Refusal('Only a provisioned, active venture can bind a Discord channel')
        require_owned(hermes, manifest)
        routes = discord_routes(hermes, manifest, channel, enabled=True)
        discord = manifest['integrations'].setdefault('discord', {})
        if discord.get('channel') != channel:
            discord.update(channel=channel, status='pending')
            registry.save(manifest)
        apply_discord(hermes, registry, manifest, channel, True, routes)
        return manifest


def reconcile_discord(hermes, registry, manifest, active):
    channel = manifest.get('integrations', {}).get('discord', {}).get('channel')
    if channel:
        with venture_lock(registry, '.discord'):
            routes = discord_routes(hermes, manifest, channel, enabled=active)
            apply_discord(hermes, registry, manifest, channel, active, routes)


def own_profile(hermes, registry, manifest):
    """Create the lead profile, or confirm this registry created it. Never adopt foreign profiles."""
    vid = manifest['id']
    directory = hermes.profile_dir(vid)
    if marker_ok(hermes, vid):
        return
    if directory.exists() or directory.is_symlink():
        claim = manifest.get('provisioning', {}).get('profile_claimed_at')
        # Crash between `profile create` and the marker write: adopt only a real directory that
        # appeared after this registry recorded its claim (legacy profiles predate any claim).
        marker = directory / MARKER
        if (claim and not directory.is_symlink() and directory.is_dir() and not marker.is_symlink()
                and not marker.exists()
                and directory.stat().st_mtime >= datetime.fromisoformat(claim).timestamp() - 1):
            atomic_write(directory / MARKER, json.dumps({'venture': vid, 'created_at': now()}) + '\n')
            return
        raise Refusal(f'Profile {vid} already exists and is not owned by the venture registry; refusing to adopt it')
    if hermes.dry_run:
        hermes.run('profile', 'create', vid)
        return
    manifest.setdefault('provisioning', {})['profile_claimed_at'] = now()
    registry.save(manifest)
    hermes.run('profile', 'create', vid, '--no-alias', '--description',
               f'Accountable lead for venture {manifest["name"]}: {manifest["mission"][:160]}')
    atomic_write(directory / MARKER, json.dumps({'venture': vid, 'created_at': now()}) + '\n')


def ensure_soul(hermes, manifest):
    directory = hermes.profile_dir(manifest['id'])
    soul = directory / 'SOUL.md'
    text = render('SOUL.md', {
        'id': manifest['id'], 'name': manifest['name'], 'mission': manifest['mission'],
        'registry': f'/opt/data/ventures/{manifest["id"]}', 'board': manifest['board'],
        'packs': ', '.join(manifest['packs']),
    })
    recorded = manifest.get('soul_sha256')
    current = sha256(soul.read_text()) if soul.exists() and not soul.is_symlink() else None
    if soul.is_symlink():
        raise Refusal('Lead SOUL.md is a symlink; refusing to write through it')
    if recorded and current not in (None, recorded):
        manifest.setdefault('drift', {})['soul'] = 'locally modified; left unchanged'
        return
    if hermes.dry_run:
        hermes.planned.append(['write', str(soul)])
        return
    atomic_write(soul, text, 0o644)
    manifest['soul_sha256'] = sha256(text)
    manifest.get('drift', {}).pop('soul', None)


def ensure_board(hermes, registry, manifest):
    slug = manifest['board']
    boards = hermes.boards()
    claim = manifest.get('provisioning', {}).get('board_claimed_at')
    if slug in boards and claim and not manifest['provisioning'].get('board_created'):
        created = boards[slug].get('created_at')
        if isinstance(created, (int, float)) and created >= datetime.fromisoformat(claim).timestamp() - 1:
            manifest['provisioning']['board_created'] = True  # crash after create, before recording
            registry.save(manifest)
    if slug in boards:
        if not manifest.get('provisioning', {}).get('board_created'):
            raise Refusal(f'Board {slug} already exists and was not created by this venture; refusing to reuse it')
        if boards[slug].get('archived'):
            raise Refusal(f'Board {slug} is archived; restore it deliberately before reuse')
        return
    if not hermes.dry_run:
        manifest.setdefault('provisioning', {})['board_claimed_at'] = now()
        registry.save(manifest)
    hermes.run('kanban', 'boards', 'create', slug, '--name', manifest['name'],
               '--description', f'Venture board for {manifest["name"]} (organizational, not an access boundary)')
    if not hermes.dry_run:
        manifest.setdefault('provisioning', {})['board_created'] = True
        registry.save(manifest)


def install_gates(hermes, vid, want):
    """Install idle gates under the lead profile's scripts/nix-gates/ before naming them in a cron job. The deployment refreshes these
    copies. Returns False, leaving the loops ungated, when the collector or a safe target is unavailable or
    any write fails: gating is best effort and must never block cron lifecycle changes."""
    if not GATE_SOURCE.is_file():
        return False
    target = hermes.profile_dir(vid) / 'scripts' / 'nix-gates'
    if any(p.is_symlink() for p in (target.parent, target)):
        return False
    if not hermes.dry_run:
        try:
            text = GATE_SOURCE.read_text()
            for loop in want:
                path = target / Path(loop['script']).name
                if not path.is_file() or path.read_text() != text:
                    atomic_write(path, text, 0o755)
        except (OSError, UnicodeError):
            return False
    return True


def reconcile_budgets(manifest):
    budget = manifest.setdefault('budgets', {})
    for key, value in BUDGETS.items():
        budget.setdefault(key, value)
        if type(budget[key]) is not int or not (0 < budget[key] <= value or budget[key] == value == 0):
            raise Refusal(f'Invalid venture budget: {key}')
    return budget


def cron_enabled(job):
    return job.get('enabled', True) and job.get('state') != 'paused' and not job.get('paused_at')


def ensure_loops(hermes, registry, manifest, activate):
    """Reconcile factory jobs by name in place and record the verified spec for each job ID."""
    vid = manifest['id']
    reconcile_budgets(manifest)
    want = loops(manifest)
    manifest['loops'] = [loop['name'] for loop in want]
    gated = install_gates(hermes, vid, want)
    for loop in want:
        name, schedule, prompt = (loop[key] for key in ('name', 'schedule', 'prompt'))
        tz = manifest.get('timezone')
        jobs = [job for job in hermes.cron_jobs(vid) if job.get('name') == name]
        if len(jobs) > 1:
            raise Refusal(f'Ambiguous venture cron job: {name}')
        job = jobs[0] if jobs else None
        flags = ['--skill', 'venture-lead', '--catch-up', 'off']
        script = loop['script'] if gated else None
        current_script = job.get('script') if job else None
        if not gated and current_script not in (loop['script'], 'nix-os/' + Path(loop['script']).name):
            script = current_script  # Only clear factory-managed gates on installation failure.
        spec = (schedule, prompt, ['venture-lead'], tz, False, script)
        changed = job is None or cron_spec(job) != spec
        if job is None:
            hermes.run('cron', 'create', schedule, prompt, '--name', name, *flags,
                       '--paused', '--paused-reason', 'venture provisioning',
                       *(['--timezone', tz] if tz else []), *(['--script', script] if script else []), profile=vid)
        elif changed:
            edits = []
            if cron_spec(job)[:-1] != spec[:-1]:
                edits.extend(['--schedule', schedule, '--prompt', prompt, *flags, '--timezone', tz or ''])
            if current_script != script:
                edits.extend(['--script', script or ''])
            hermes.run('cron', 'edit', job['id'], *edits, profile=vid)
        if hermes.dry_run:
            continue
        actual = next((j for j in hermes.cron_jobs(vid) if j.get('name') == name), None)
        if actual is None or cron_spec(actual) != spec:
            raise Refusal(f'Cron job {name} did not read back with the expected spec')
        receipt = {'job_id': actual['id'], 'spec_sha256': sha256(json.dumps(spec))}
        receipts = manifest.setdefault('loop_reconciliation', {})
        previous = receipts.get(name, {})
        if changed or any(previous.get(key) != value for key, value in receipt.items()):
            receipts[name] = dict(receipt, reconciled_at=now())
            registry.save(manifest)
        if activate and not cron_enabled(actual):
            hermes.run('cron', 'resume', actual['id'], profile=vid)
        elif not activate and cron_enabled(actual):
            hermes.run('cron', 'pause', actual['id'], profile=vid)


def cron_spec(job):
    return ((job.get('schedule') or {}).get('expr'), job.get('prompt'), job.get('skills'),
            job.get('timezone'), job.get('catch_up'), job.get('script'))


def board_paths(hermes, manifest):
    slug = manifest['board']
    if slug != manifest['id'] or not manifest.get('provisioning', {}).get('board_created'):
        raise Refusal('Venture board ownership is required')
    root = hermes.home / 'kanban' / 'boards'
    return root / slug, root / '_archived' / f'nix-hold-{slug}'


class ShutdownErrors:
    """Finish independent operations, then report every failed action to the caller."""

    def __init__(self):
        self.errors = []

    def attempt(self, label, action, *args, **kwargs):
        try:
            action(*args, **kwargs)
        except (ValueError, OSError, KeyError, sqlite3.Error) as exc:
            self.errors.append(f'{label}: {exc}')

    def check(self):
        if self.errors:
            raise Refusal('; '.join(self.errors))


@contextmanager
def dispatch_lock(directory):
    with (directory / 'kanban.db.dispatch.lock').open('ab') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def connect_board(directory):
    db = sqlite3.connect((directory / 'kanban.db').as_uri() + '?mode=rw', uri=True)
    db.row_factory = sqlite3.Row
    return db


def hold_board(hermes, registry, manifest):
    board, held = board_paths(hermes, manifest)
    if board.exists():
        if held.exists() or board.is_symlink() or not (board / 'kanban.db').is_file():
            raise Refusal('Venture board hold conflicts with existing board state')
        metadata = json.loads((board / 'board.json').read_text())
        if metadata.get('archived') and metadata.get('nix_venture_hold') != manifest['id']:
            raise Refusal('Venture board is already archived outside the factory')
        # Match Hermes' archive directory layout and serialize against its native dispatch tick.
        with dispatch_lock(board):
            errors = ShutdownErrors()
            metadata['archived'] = True
            metadata['nix_venture_hold'] = manifest['id']
            errors.attempt('archive metadata', atomic_write, board / 'board.json', json.dumps(metadata) + '\n')
            with closing(connect_board(board)) as db:
                errors.attempt('reclaims', reclaim_claims, db, hermes, manifest)
            errors.check()  # keep the CLI-addressable board for retry until every claim is clear
            held.parent.mkdir(exist_ok=True)
            board.rename(held)
    if not (held / 'kanban.db').is_file():
        raise Refusal('Venture board database is missing')
    # The archived directory is enough to exclude the board; no live metadata remains.
    receipt = str(held.relative_to(hermes.home))
    if manifest.get('held_board') != receipt:
        manifest['held_board'] = receipt
        registry.save(manifest)


UNRESERVED = """NOT EXISTS (SELECT 1 FROM task_events e
                WHERE e.task_id=tasks.id AND e.kind='venture_released')"""
CLAIMED = "(status='running' OR claim_lock IS NOT NULL) AND status NOT IN ('done','archived')"


def reclaim_claims(db, hermes, manifest, *, legacy_only=False):
    predicate = CLAIMED + (' AND ' + UNRESERVED if legacy_only else '')
    errors = ShutdownErrors()
    for row in db.execute('SELECT id FROM tasks WHERE ' + predicate).fetchall():
        tid = row['id']
        try:
            hermes.run('reclaim', tid, '--reason', 'venture admission control', board=manifest['board'])
        except (Refusal, OSError) as exc:
            # The worker can finish while the CLI is opening the board.
            if db.execute('SELECT 1 FROM tasks WHERE id=? AND ' + predicate, (tid,)).fetchone():
                errors.errors.append(f'reclaim {tid}: {exc}')
    if db.execute('SELECT 1 FROM tasks WHERE ' + predicate).fetchone() and not errors.errors:
        raise Refusal('Board still has claims to reclaim')
    errors.check()


def normalize_assignments(db, hermes, manifest):
    # Commit the disarm before invoking reclaim on a separate CLI connection. A
    # failed reclaim remains identifiable by its claim, even after losing its assignee.
    with db:
        db.execute("UPDATE tasks SET assignee=NULL WHERE assignee IS NOT NULL "
                   "AND status NOT IN ('done','archived') AND " + UNRESERVED)
    reclaim_claims(db, hermes, manifest, legacy_only=True)


def restore_board(hermes, manifest):
    board, held = board_paths(hermes, manifest)
    directory = held if held.exists() else board
    if directory.is_symlink() or (directory == held and board.exists()):
        raise Refusal('Venture board restore conflicts with existing board state')
    with dispatch_lock(directory):
        metadata = json.loads((directory / 'board.json').read_text())
        owned_hold = metadata.get('nix_venture_hold') == manifest['id']
        if (directory == held or metadata.get('archived')) and not owned_hold:
            raise Refusal('Venture board hold ownership is required')
        if directory == held:
            held.rename(board)  # keep archived and carry the locked inode to the live CLI path
        with closing(connect_board(board)) as db:
            normalize_assignments(db, hermes, manifest)
        check_dispatch_config(hermes, manifest['budgets'])
        if owned_hold:
            metadata.pop('nix_venture_hold')
            metadata['archived'] = False
            atomic_write(board / 'board.json', json.dumps(metadata) + '\n')
    manifest.pop('held_board', None)


def suspend_cron(hermes, registry, manifest):
    vid = manifest['id']
    jobs = hermes.cron_jobs(vid)
    recorded = set(manifest.get('suspended_cron', []))
    managed = {f'{vid}-outcome', f'{vid}-distill'}
    errors = ShutdownErrors()
    newly_enabled = {job['id'] for job in jobs if job.get('name') not in managed and cron_enabled(job)} - recorded
    if newly_enabled:
        manifest['suspended_cron'] = sorted(recorded | newly_enabled)
        # A custom pause depends on its resume receipt. Cancellation is independent.
        errors.attempt('record enabled custom jobs', registry.save, manifest)
    receipt_failed = bool(errors.errors)
    for job in jobs:
        tid = job['id']
        if cron_enabled(job) and not (receipt_failed and tid in newly_enabled):
            errors.attempt(f'pause {tid}', hermes.run, 'cron', 'pause', tid, profile=vid)
        errors.attempt(f'cancel {tid}', hermes.run, 'cron', 'cancel', tid, '--reason',
                       'venture lifecycle hold', profile=vid)
    errors.check()


def retire_profile(hermes, manifest):
    profile = hermes.profile_dir(manifest['lead_profile'])
    parked = profile / 'gateway.parked'
    errors = ShutdownErrors()
    errors.attempt('park gateway', park_gateway, parked)
    errors.attempt('strip credentials', strip_credentials, profile / '.env')
    errors.check()


def park_gateway(parked):
    if not parked.exists():
        atomic_write(parked, '')


def strip_credentials(env):
    if env.is_symlink():
        raise Refusal('Retired profile .env is a symlink')
    if env.exists():
        with env.open(newline='') as handle:
            current = handle.read()
        kept = ''.join(line for line in current.splitlines(keepends=True) if not RETIRED_KEYS.match(line))
        if kept != current:
            atomic_write(env, kept)


def activate_venture(hermes, registry, manifest):
    reconcile_budgets(manifest)
    restore_board(hermes, manifest)
    ensure_loops(hermes, registry, manifest, activate=True)
    for job in hermes.cron_jobs(manifest['id']):
        if job['id'] in manifest.get('suspended_cron', []) and not cron_enabled(job):
            hermes.run('cron', 'resume', job['id'], profile=manifest['id'])
    manifest.pop('suspended_cron', None)


def reconcile_lifecycle(hermes, registry, manifest):
    state = manifest['lifecycle']
    if state in {'paused', 'retired'}:
        errors = ShutdownErrors()
        errors.attempt('disable Discord', reconcile_discord, hermes, registry, manifest, active=False)
        errors.attempt('hold board', hold_board, hermes, registry, manifest)
        if state == 'retired':
            errors.attempt('retire profile', retire_profile, hermes, manifest)
        errors.attempt('suspend cron', suspend_cron, hermes, registry, manifest)
        errors.check()
    elif state in ACTIVE:
        activate_venture(hermes, registry, manifest)
    else:
        raise Refusal('Venture provisioning is incomplete; retry create')


def release(hermes, registry, vid, ranked):
    """Admit a ranked batch, reserving its worst-case minutes in native task events."""
    with venture_lock(registry, vid):
        manifest = registry.load(vid)
        if not manifest or manifest['lifecycle'] not in ACTIVE or manifest.get('held_board'):
            raise Refusal('Venture is not admitting work')
        require_owned(hermes, manifest)
        budget = reconcile_budgets(manifest)
        zone = ZoneInfo(manifest.get('timezone') or 'UTC')
        # Use read/write mode so a missing or held board can never become an empty live board.
        board, _ = board_paths(hermes, manifest)
        if board.is_symlink():
            raise Refusal('Venture board is a symlink')
        with dispatch_lock(board), closing(connect_board(board)) as db:
            metadata = json.loads((board / 'board.json').read_text())
            if metadata.get('archived') or metadata.get('nix_venture_hold'):
                raise Refusal('Venture board is held')
            normalize_assignments(db, hermes, manifest)
            check_dispatch_config(hermes, budget)
            with db:
                db.execute('BEGIN IMMEDIATE')
                window = datetime.now(zone).date().isoformat()
                return release_batch(db, manifest['lead_profile'], window, budget, ranked)


def check_dispatch_config(hermes, budget):
    config = json.loads(hermes.run('config', 'get', 'kanban', '--json', profile='default', mutate=False))
    if (config.get('max_in_progress_per_profile') != budget['max_concurrent_workers']
            or config.get('max_in_progress') not in (1, 2) or config.get('default_assignee')):
        raise Refusal('Set a shared Kanban cap of 1 or 2, one worker per profile and no default assignee, '
                      'then reload the gateway before releasing work')


def release_batch(db, lead, window, budget, ranked):
    cards = {row['id']: row for row in db.execute(
        'SELECT id, body, status, assignee, priority FROM tasks')}
    open_states = {'ready', 'todo', 'running', 'review'}
    reservations = {}
    for event in db.execute("SELECT task_id, payload FROM task_events WHERE kind = 'venture_released'"):
        reservations[event['task_id']] = json.loads(event['payload'])
    charged = [record for tid, record in reservations.items()
               if record['window'] == window or (tid in cards and cards[tid]['status'] not in {'done', 'archived'})]
    minutes = budget['max_attempt_minutes'] * budget['failure_limit']
    remaining = min(budget['max_cards_per_window'] - len(charged),
                    (budget['max_work_minutes_per_window'] - sum(r['minutes'] for r in charged)) // minutes)
    # Refuse if an external CLI writer assigned new work since normalization.
    if any(card['assignee'] and card['status'] not in {'done', 'archived'} and tid not in reservations
           for tid, card in cards.items()):
        raise Refusal('Board assignments changed during admission; retry release')

    # The constraint card is the doctrine's top priority by definition; a Potential marker on it is a
    # ranking error, and skipping it would silently let unrelated work through.
    if any(CONSTRAINT.search(card['body'] or '') and POTENTIAL.search(card['body'] or '')
           for card in cards.values() if card['status'] not in {'done', 'archived'}):
        raise Refusal('A Current constraint card is also marked Potential; resolve the conflict before releasing')
    candidates = {tid for tid, card in cards.items()
                  if card['status'] in {'ready', 'todo', 'review'} and not card['assignee'] and tid not in reservations
                  and not POTENTIAL.search(card['body'] or '')}
    constraints = sorted((tid for tid in candidates if CONSTRAINT.search(cards[tid]['body'] or '')),
                         key=lambda tid: (-cards[tid]['priority'], tid))
    parents = {}
    for link in db.execute('SELECT parent_id, child_id FROM task_links'):
        parents.setdefault(link['child_id'], []).append(link['parent_id'])
    viable = {tid for tid, card in cards.items()
              if card['status'] in {'done', 'archived'} or (tid in reservations and card['status'] in open_states)}
    released = []
    priority = max((card['priority'] for card in cards.values()), default=0) + max(remaining, 0)
    for tid in dict.fromkeys([*constraints, *ranked]):
        if len(released) >= remaining:
            break
        if tid not in candidates or not all(parent in viable for parent in parents.get(tid, [])):
            continue
        # The pinned CLI has no edit flags for attempt limits on existing cards. Commit the
        # native assignment, limits and reservation together before the dispatcher can claim.
        db.execute('UPDATE tasks SET assignee=?, max_runtime_seconds=?, max_retries=?, priority=? WHERE id=?',
                   (lead, 60 * budget['max_attempt_minutes'], budget['failure_limit'], priority, tid))
        db.execute("INSERT INTO task_events(task_id, kind, payload, created_at) VALUES (?, 'venture_released', ?, ?)",
                   (tid, json.dumps({'window': window, 'minutes': minutes, 'assignee': lead}),
                    int(datetime.now(timezone.utc).timestamp())))
        released.append(tid)
        viable.add(tid)
        priority -= 1
    return {'window': window, 'released': released}


def ensure_mission(hermes, registry, manifest):
    if manifest.get('first_task'):
        return  # created once; reruns never reopen or duplicate it
    vid = manifest['id']
    body = render('MISSION.md', {'id': vid, 'name': manifest['name'], 'mission': manifest['mission'],
                                 'registry': f'/opt/data/ventures/{vid}'})
    out = hermes.run('create', f'Mission 1: {manifest["mission"][:80]}', '--body', body,
                     '--idempotency-key', f'venture:{vid}:mission:1', '--created-by', 'venture-factory',
                     '--json', board=manifest['board'])
    if hermes.dry_run:
        return
    try:
        task = json.loads(out).get('id')
    except (json.JSONDecodeError, AttributeError):
        task = None
    if not task:
        raise Refusal('Mission card creation returned no task id')
    manifest['first_task'] = task
    registry.save(manifest)


def ensure_knowledge_vault(hermes, registry, manifest):
    """Reconcile the private Drive projection from the approved registry package."""
    vid = manifest['id']
    if hermes.dry_run:
        hermes.planned.append(['vault', 'ensure-venture', vid])
        return

    directory = registry.path(vid)
    receipt_path = directory / VAULT_RECEIPT
    if receipt_path.is_symlink():
        raise Refusal('Knowledge vault receipt path is a symlink; refusing to write through it')

    summary = {'status': 'pending', 'path': f'Nix/Ventures/{vid}', 'receipt': VAULT_RECEIPT}
    script = Path(os.environ.get('VAULT_SCRIPT', str(VAULT_SCRIPT)))
    cmd = [sys.executable, str(script), 'ensure-venture', vid,
           f'--name={manifest["name"]}', f'--mission={manifest["mission"]}', '--receipt', str(receipt_path),
           '--prd', str(directory / 'PRD.md'), '--gtm', str(directory / 'GTM.md')]
    reason = 'vault helper script not installed'
    if script.is_file():
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                                    env=dict(os.environ, HERMES_HOME=str(hermes.home)))
            if result.returncode == 0:
                data = json.loads(result.stdout)
                if not isinstance(data, dict) or data.get('status') not in ('provisioned', 'cached'):
                    raise ValueError('Invalid vault result')
                # The helper validates and redacts cached data before emitting it.
                summary.update({k: data[k] for k in ('status', 'folder_id_sha256', 'index_note',
                                                    'recorded_at', 'documents') if k in data})
            elif result.returncode == 2:
                reason = 'Drive unavailable or unauthenticated'
            else:
                reason = f'vault provisioning failed (exit {result.returncode})'
        except (OSError, subprocess.TimeoutExpired):
            reason = 'vault helper unavailable'
        except ValueError:
            reason = 'vault helper returned an invalid result'

    if summary['status'] == 'pending':
        summary.update(reason=reason, recorded_at=now())
        if not receipt_path.exists():
            pending = {**summary, 'schema_version': SCHEMA_VERSION, 'venture': vid}
            atomic_write(receipt_path, json.dumps(pending, indent=2) + '\n')
        print(f'venture: knowledge vault {summary["path"]} pending ({reason})', file=sys.stderr)
    manifest.setdefault('provisioning', {})['knowledge_vault'] = summary
    registry.save(manifest)


def create(args, hermes, registry):
    validate_id(args.id)
    packs = sorted(set(CORE_PACKS) | set(args.pack or DEFAULT_PACKS))
    if unknown := set(packs) - PACKS:
        raise Refusal('Unknown packs: ' + ', '.join(sorted(unknown)))
    if not (args.approval_ref or '').strip():
        raise Refusal('Founder strategic approval reference is required (message link or decision note)')
    documents = decision_package(registry, args)  # validated before any side effect
    if hermes.dry_run:
        return plan(args, hermes, registry, packs)
    with venture_lock(registry, args.id):
        existing = registry.load(args.id)  # reloaded under the lock: never act on stale state
        if existing and existing['lifecycle'] == 'retired':
            raise Refusal('Venture is retired; history is preserved and it is not re-created')
        if existing and (existing['name'], existing['mission']) != (args.name, args.mission):
            raise Refusal('A venture with this id exists with a different name/mission; use stage/pivot instead')
        profile = hermes.profile_dir(args.id)
        if existing is None and (profile.exists() or profile.is_symlink()):
            raise Refusal(f'Profile {args.id} already exists and is not owned by the venture registry; refusing to adopt it')
        manifest = existing or new_manifest(args, packs)
        directory = registry.path(args.id)
        if existing is None:
            registry.save(manifest)  # intent is durable before any native side effect
        for name, text in documents.items():
            current = (directory / name).read_text() if (directory / name).is_file() else None
            if current != text:
                atomic_write(directory / name, text)
        if not (directory / 'CHARTER.md').exists():
            atomic_write(directory / 'CHARTER.md', render('CHARTER.md', {
                'id': args.id, 'name': args.name, 'mission': args.mission,
                'approval': manifest['approval']['ref'], 'packs': ', '.join(packs),
                'crm': 'yes' if args.crm else 'not needed yet'}))
        own_profile(hermes, registry, manifest)
        ensure_soul(hermes, manifest)
        registry.save(manifest)
        if manifest['lifecycle'] == 'paused':
            reconcile_lifecycle(hermes, registry, manifest)
            ensure_knowledge_vault(hermes, registry, manifest)
            registry.save(manifest)
            return manifest
        if not manifest.get('held_board'):
            ensure_board(hermes, registry, manifest)
        ensure_knowledge_vault(hermes, registry, manifest)
        if manifest['lifecycle'] == 'approved':
            ensure_loops(hermes, registry, manifest, activate=False)  # pre-commit: created paused
        ensure_mission(hermes, registry, manifest)
        if manifest['lifecycle'] == 'approved':
            manifest['lifecycle'] = 'incubating'
            manifest['history'].append({'at': now(), 'to': 'incubating', 'by': 'venture-factory'})
            manifest.pop('provisioning_incomplete', None)
            registry.save(manifest)  # commit point: routines start only after this
        reconcile_lifecycle(hermes, registry, manifest)
        registry.save(manifest)
        return manifest


def decision_package(registry, args):
    """The exact PRD/GTM text the lead will read: a non-empty registry copy wins (reruns need no
    scratch files); otherwise the supplied file must be non-empty."""
    documents = {}
    for name, source in (('PRD.md', args.prd), ('GTM.md', args.gtm)):
        held = registry.path(args.id) / name
        text = held.read_text() if held.is_file() and not held.is_symlink() else ''
        if not text.strip() and source and Path(source).is_file():
            text = Path(source).read_text()
        if not text.strip():
            raise Refusal(f'The approved {name[:-3]} is missing or empty: provision only from a decision package')
        documents[name] = text
    return documents


def new_manifest(args, packs):
    return {
        'schema_version': SCHEMA_VERSION, 'id': args.id, 'name': args.name, 'mission': args.mission,
        'lifecycle': 'approved', 'lead_profile': args.id, 'board': args.id, 'packs': packs,
        'approval': {'ref': args.approval_ref.strip(), 'recorded_at': now()},
        'memory': {'provider': 'hindsight', 'bank': f'venture-{args.id}', 'status': 'pending'},
        'integrations': {'crm': {'enabled': bool(args.crm), 'workspace': None},
                         'discord': {'channel': None, 'status': 'unbound'},
                         'github_repo': args.repo, 'knowledge_folder': f'Ventures/{args.id}'},
        'budgets': dict(BUDGETS), 'timezone': args.timezone, 'created_at': now(), 'history': [], 'provisioning': {},
    }


def plan(args, hermes, registry, packs):
    """Dry run: report the native actions without writing anything."""
    existing = registry.load(args.id)
    manifest = existing or new_manifest(args, packs)
    if existing and existing['lifecycle'] == 'retired':
        raise Refusal('Venture is retired; history is preserved and it is not re-created')
    directory = hermes.profile_dir(args.id)
    if (directory.exists() or directory.is_symlink()) and not marker_ok(hermes, args.id):
        raise Refusal(f'Profile {args.id} already exists and is not owned by the venture registry; refusing to adopt it')
    if not directory.exists():
        hermes.run('profile', 'create', args.id)
    ensure_soul(hermes, manifest)
    ensure_board(hermes, registry, manifest)
    ensure_knowledge_vault(hermes, registry, manifest)
    ensure_loops(hermes, registry, manifest, activate=False)
    ensure_mission(hermes, registry, manifest)
    return {'dry_run': True, 'planned': [' '.join(c[1:6]) for c in hermes.planned]}


def transition(args, hermes, registry, target):
    with venture_lock(registry, args.id):
        manifest = registry.load(args.id)
        if manifest is None:
            raise Refusal('Unknown venture')
        require_owned(hermes, manifest)
        state = manifest['lifecycle']
        if target is not None and target != state and (target != 'resume' or state not in ACTIVE):
            if state == 'retired':
                raise Refusal('Venture is retired')
            if target == 'resume':
                if state != 'paused':
                    raise Refusal('Only a paused venture can resume')
                target = manifest.get('resume_to', 'incubating')
                # Helper receipts may save the manifest. Keep its durable lifecycle paused
                # until every admission prerequisite has succeeded under the venture lock.
                try:
                    reconcile_discord(hermes, registry, manifest, active=True)
                    activate_venture(hermes, registry, manifest)
                except Exception:
                    reconcile_lifecycle(hermes, registry, manifest)  # restore the paused controls
                    raise
            elif target == 'paused':
                if state not in ACTIVE:
                    raise Refusal('Only an active venture can pause')
                manifest['resume_to'] = state
            elif target in ('operating', 'scaling', 'pivoting') and state not in ACTIVE:
                raise Refusal('Resume the venture before changing its stage')
            manifest['lifecycle'] = target
            manifest['history'].append({'at': now(), 'to': target, 'reason': getattr(args, 'reason', None)})
            registry.save(manifest)
            if args.command == 'resume':
                return manifest  # activation already succeeded before this commit
        elif target == 'resume' and state in ACTIVE:
            reconcile_discord(hermes, registry, manifest, active=True)
        reconcile_lifecycle(hermes, registry, manifest)
        registry.save(manifest)
        return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--home', default=hermes_root(os.environ.get('HERMES_HOME', str(Path.home() / '.hermes'))))
    sub = parser.add_subparsers(dest='command', required=True)
    c = sub.add_parser('create')
    c.add_argument('--id', required=True)
    c.add_argument('--name', required=True)
    c.add_argument('--mission', required=True, help='First measurable commercial/operational uncertainty')
    c.add_argument('--approval-ref', required=True)
    # Required: leads judge every loop against the approved PRD/GTM. Observed 2026-11-23: a lead
    # provisioned without them had no source-of-truth metric and correctly blocked its first mission.
    c.add_argument('--prd', help='approved PRD file (required unless the registry already holds a non-empty copy)')
    c.add_argument('--gtm', help='approved GTM file (required unless the registry already holds a non-empty copy)')
    c.add_argument('--pack', action='append')
    c.add_argument('--crm', action='store_true')
    c.add_argument('--repo')
    c.add_argument('--timezone')
    c.add_argument('--dry-run', action='store_true')
    d = sub.add_parser('bind-discord')
    d.add_argument('id')
    d.add_argument('--channel', required=True)
    for name in ('pause', 'resume', 'retire'):
        p = sub.add_parser(name)
        p.add_argument('--id', required=True)
        p.add_argument('--reason')
    s = sub.add_parser('stage')
    s.add_argument('--id', required=True)
    s.add_argument('--to', required=True, choices=['operating', 'scaling', 'pivoting'])
    s.add_argument('--reason')
    rec = sub.add_parser('reconcile')
    rec.add_argument('--id', required=True)
    rel = sub.add_parser('release')
    rel.add_argument('--id', required=True)
    rel.add_argument('tasks', nargs='+')
    st = sub.add_parser('status')
    st.add_argument('--id')
    args = parser.parse_args(argv)
    hermes = Hermes(args.home, dry_run=getattr(args, 'dry_run', False))
    registry = Registry(args.home)
    try:
        if args.command == 'create':
            result = create(args, hermes, registry)
        elif args.command == 'bind-discord':
            validate_id(args.id)
            result = bind_discord(args, hermes, registry)
        elif args.command == 'status':
            result = registry.load(args.id) if args.id else [
                {k: v[k] for k in ('id', 'name', 'lifecycle', 'board')} for v in registry.all()]
        elif args.command == 'release':
            validate_id(args.id)
            result = release(hermes, registry, args.id, args.tasks)
        else:
            validate_id(args.id)
            target = {'reconcile': None, 'pause': 'paused', 'resume': 'resume', 'retire': 'retired', 'stage': None}[args.command]
            result = transition(args, hermes, registry, target if args.command != 'stage' else args.to)
    except (Refusal, OSError, json.JSONDecodeError, KeyError, sqlite3.Error) as exc:
        print(f'venture: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
