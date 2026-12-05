"""Pure normalizers: raw source payloads in, bounded sanitized snapshot sections out.

No I/O happens here. Each normalizer returns a section dict with a "status" of
"available", "partial" or "unavailable". The adapters in sources.py produce the raw shapes.
Only allowlisted fields leave this module: no approval previews or effects, no card bodies,
no cron error text.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime

from .contracts import ContractError, validate_event_queue, validate_ledger_report

SCHEMA_VERSION = 1
TEXT_LIMIT = 120
MAX_ROWS = 200
SAFE_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$')
REPO = re.compile(r'^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$')
SHA = re.compile(r'^[0-9a-f]{40}$')

# Approval receipts: the same pending predicate and ordering as company-ops digest.py.
PENDING_APPROVAL = ('queued-local', 'submitting', 'awaiting-founder')
CLOSED_QUEUE = ('expired', 'closed')

# GitHub check titles published by the retired GitHub App.
REVIEW_CHECK = 'independent-review'
REQUIRED_CHECKS = ('verify',)
TRANSIENT_TITLES = ('No reviewer available', 'Base moved', 'Head moved', 'Re-review requested')
FOUNDER_TITLE = 'Founder approval required'
FAILED = ('failure', 'timed_out', 'action_required', 'cancelled', 'startup_failure', 'stale')
PR_STATES = ('founder_approval', 'changes_requested', 'failing', 'waiting', 'green_awaiting_merge', 'draft')

CARD_BUCKETS = {'blocked': 'blocked', 'running': 'running', 'in_progress': 'running', 'ready': 'ready'}
OK_CONTAINER = ('running', 'healthy', 'disabled')


def clean_text(value, limit=TEXT_LIMIT):
    """Printable single-line text: control, format (bidi) and separator characters removed."""
    if not isinstance(value, str):
        return None
    kept = ''.join(' ' if ch.isspace() else ch for ch in value
                   if ch.isspace() or unicodedata.category(ch)[0] not in 'CZ')
    text = ' '.join(kept.split())
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    return text or None


def safe_id(value):
    if type(value) is int and value >= 0:
        value = str(value)
    return value if isinstance(value, str) and SAFE_ID.fullmatch(value) else None


def parse_time(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = value / 1000 if value > 1e11 else value
        try:
            return datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def iso(value):
    parsed = parse_time(value)
    return parsed.isoformat() if parsed else None


def unavailable(reason):
    return {'status': 'unavailable', 'reason': clean_text(reason, 80) or 'unavailable'}


def _section(partial, reasons=(), **data):
    codes = {clean_text(code, 80) for code in reasons}
    codes.discard(None)
    reason = '; '.join(sorted(codes))
    return {'status': 'partial' if partial else 'available', 'reason': (reason or 'incomplete records') if partial else None, **data}


def _hours(now, then):
    parsed = parse_time(then)
    return round((now - parsed).total_seconds() / 3600, 1) if parsed else None


# --- founder approvals -------------------------------------------------------------------

def approvals(raw, now):
    """raw: {"receipts": [receipt dict, ...], "invalid": int}."""
    receipts = raw.get('receipts') if isinstance(raw, dict) else None
    if not isinstance(receipts, list):
        return unavailable('malformed approvals payload')
    invalid = raw.get('invalid', 0) if type(raw.get('invalid', 0)) is int else 1
    items = []
    for row in receipts:
        action = safe_id(row.get('action_id')) if isinstance(row, dict) else None
        if not action or row.get('status') not in (*PENDING_APPROVAL, 'closed', 'expired'):
            invalid += 1
            continue
        venture = safe_id(row.get('venture'))
        expires = parse_time(row.get('expires'))
        if (row.get('outcome') or row['status'] not in PENDING_APPROVAL
                or row.get('queue_status') in CLOSED_QUEUE or (expires and expires.date() < now.date())):
            continue
        task = row.get('todoist_task')
        items.append({
            'action_id': action, 'venture': venture, 'status': row['status'],
            'queue_status': safe_id(row.get('queue_status')),
            'revenue_blocking': row.get('revenue_blocking') is True,
            'requested_at': iso(row.get('requested_at')),
            'age_hours': _hours(now, row.get('requested_at')),
            'expires': expires.date().isoformat() if expires else None,
            'delivered': isinstance(task, str) and bool(task),
        })
    items.sort(key=lambda i: (not i['revenue_blocking'], -(i['age_hours'] or 0), i['action_id']))
    errors = raw.get('errors')
    return _section(invalid > 0, errors if isinstance(errors, list) else (), items=items[:MAX_ROWS], invalid_count=invalid)


# --- GitHub ------------------------------------------------------------------------------

def _latest_checks(payload):
    runs = payload.get('check_runs') if isinstance(payload, dict) else payload
    if not isinstance(runs, list):
        return None
    latest = {}
    for run in runs:
        name = clean_text(run.get('name'), 80) if isinstance(run, dict) else None
        if not name:
            continue
        rid = run.get('id') if type(run.get('id')) is int else 0
        if name not in latest or rid > latest[name]['_id']:
            output = run.get('output') if isinstance(run.get('output'), dict) else {}
            latest[name] = {'_id': rid, 'name': name, 'status': safe_id(run.get('status')) or 'unknown',
                            'conclusion': safe_id(run.get('conclusion')),
                            'title': clean_text(output.get('title'), 80)}
    return {name: {k: v for k, v in row.items() if k != '_id'} for name, row in sorted(latest.items())}


def review_state(draft, decision, checks):
    """Classify one PR from its latest check runs using historical App titles when available."""
    if draft:
        return 'draft'
    review = checks.get(REVIEW_CHECK) or {}
    done = review.get('status') == 'completed'
    title = review.get('title') or ''
    if done and title == FOUNDER_TITLE:
        return 'founder_approval'
    if (done and title.startswith('REQUEST_CHANGES by ')) or decision == 'CHANGES_REQUESTED':
        return 'changes_requested'
    for name, check in checks.items():
        transient = name == REVIEW_CHECK and title in TRANSIENT_TITLES
        if check['status'] == 'completed' and check['conclusion'] in FAILED and not transient:
            return 'failing'
    if all(checks.get(n, {}).get('status') == 'completed' and checks[n].get('conclusion') == 'success'
           for n in (*REQUIRED_CHECKS, *((REVIEW_CHECK,) if review else ()))):
        return 'green_awaiting_merge'
    return 'waiting'


def github(raw):
    """raw: {"repos": {"owner/name": {"prs": [gh pr list rows], "check_runs": {sha: payload}} | {"error": code}}}."""
    repos_raw = raw.get('repos') if isinstance(raw, dict) else None
    if not isinstance(repos_raw, dict) or not repos_raw:
        return unavailable('no repositories configured')
    repos, prs, partial = [], [], False
    for repo, data in sorted(repos_raw.items()):
        if not REPO.fullmatch(repo):
            continue
        if not isinstance(data, dict) or 'error' in data or not isinstance(data.get('prs'), list):
            reason = data.get('error') if isinstance(data, dict) else None
            repos.append({'repo': repo, 'status': 'unavailable', 'reason': clean_text(reason, 80) or 'unavailable'})
            partial = True
            continue
        repo_partial = False
        check_payloads = data.get('check_runs') if isinstance(data.get('check_runs'), dict) else {}
        for row in data['prs'][:MAX_ROWS]:
            number = row.get('number') if isinstance(row, dict) else None
            if type(number) is not int or number < 1:
                repo_partial = True
                continue
            head = row.get('headRefOid') if isinstance(row.get('headRefOid'), str) else ''
            head = head.lower() if SHA.fullmatch(head.lower()) else None
            checks = _latest_checks(check_payloads.get(head)) if head else None
            if checks is None:
                repo_partial, checks = True, {}
            author = row.get('author')
            prs.append({
                'repo': repo, 'number': number,
                'title': clean_text(row.get('title')) or f'#{number}',
                'url': f'https://github.com/{repo}/pull/{number}',
                'author': safe_id(author.get('login')) if isinstance(author, dict) else None,
                'draft': row.get('isDraft') is True, 'head_sha': head,
                'updated_at': iso(row.get('updatedAt')),
                'review_state': review_state(row.get('isDraft') is True, row.get('reviewDecision'), checks),
                'checks': list(checks.values()),
            })
        repos.append({'repo': repo, 'status': 'partial' if repo_partial else 'available',
                      'reason': 'incomplete PR or check data' if repo_partial else None})
        partial |= repo_partial
    return _section(partial, (r['reason'] for r in repos), repos=repos, prs=prs)


# --- Kanban ------------------------------------------------------------------------------

def kanban(raw):
    """raw: {"boards": [{"slug", "name", "archived", "tasks": [rows]} | {"slug", "error": code}]}."""
    boards_raw = raw.get('boards') if isinstance(raw, dict) else None
    if not isinstance(boards_raw, list):
        return unavailable('malformed kanban payload')
    boards, cards, partial = [], [], False
    for board in boards_raw:
        slug = safe_id(board.get('slug')) if isinstance(board, dict) else None
        if not slug:
            partial = True
            continue
        if board.get('archived') is True:
            continue
        if 'error' in board or not isinstance(board.get('tasks'), list):
            boards.append({'board': slug, 'status': 'unavailable',
                           'reason': clean_text(board.get('error'), 80) or 'unavailable', 'counts': {}})
            partial = True
            continue
        counts = {}
        for task in board['tasks']:
            tid = safe_id(task.get('id')) if isinstance(task, dict) else None
            status = task.get('status').lower() if tid and isinstance(task.get('status'), str) else None
            if not status:
                partial = True
                continue
            counts[status] = counts.get(status, 0) + 1
            bucket = CARD_BUCKETS.get(status)
            if bucket:
                cards.append({'board': slug, 'id': tid, 'bucket': bucket,
                              'title': clean_text(task.get('title')) or tid,
                              'assignee': safe_id(task.get('assignee')),
                              'updated_at': iso(task.get('updated_at') or task.get('created_at'))})
        boards.append({'board': slug, 'name': clean_text(board.get('name')) or slug,
                       'status': 'partial' if board.get('truncated') else 'available',
                       'reason': 'board row limit reached' if board.get('truncated') else None,
                       'counts': dict(sorted(counts.items()))})
        partial |= board.get('truncated') is True
    cards.sort(key=lambda c: (c['updated_at'] or '', c['board'], c['id']))
    return _section(partial, (b['reason'] for b in boards), boards=boards, cards=cards[:MAX_ROWS * 3])


# --- Hermes cron -------------------------------------------------------------------------

def cron(raw):
    """raw: {"profiles": {profile: <cron/jobs.json content> | {"error": code}}}.

    Hermes v0.23 stores are confirmed to carry id, name, enabled, state, paused_at,
    failure_streak and schedule.expr. last_run_at, last_status and next_run_at are read
    when present and reported as unknown otherwise. last_error is never copied.
    """
    profiles = raw.get('profiles') if isinstance(raw, dict) else None
    if not isinstance(profiles, dict):
        return unavailable('malformed cron payload')
    jobs, partial = [], False
    for profile, store in sorted(profiles.items()):
        rows = store.get('jobs') if isinstance(store, dict) else store
        if not safe_id(profile) or not isinstance(rows, list):
            partial = True
            continue
        for job in rows:
            if not isinstance(job, dict):
                partial = True
                continue
            schedule = job.get('schedule')
            expr = schedule.get('expr') if isinstance(schedule, dict) else schedule
            streak = job.get('failure_streak')
            jobs.append({
                'profile': profile, 'id': safe_id(job.get('id')),
                'name': clean_text(job.get('name'), 80) or safe_id(job.get('id')) or 'unnamed',
                'schedule': clean_text(expr, 60),
                'enabled': job.get('enabled', True) is not False and job.get('state') != 'paused'
                and not job.get('paused_at'),
                'last_run_at': iso(job.get('last_run_at')),
                'last_status': safe_id(job.get('last_status')),
                'next_run_at': iso(job.get('next_run_at')),
                'failure_streak': streak if type(streak) is int and streak >= 0 else None,
            })
    jobs.sort(key=lambda j: (not j['enabled'], j['next_run_at'] or '~', j['profile'], j['name']))
    errors = (p.get('error') for p in profiles.values() if isinstance(p, dict))
    return _section(partial, errors, jobs=jobs[:MAX_ROWS])


# --- monitoring health -------------------------------------------------------------------

def monitoring(raw, now, stale_minutes=30):
    """raw: {"health": <hermes/nix/health.json written by scripts/deploy-os.py publish_health>}."""
    health = raw.get('health') if isinstance(raw, dict) else None
    if not isinstance(health, dict):
        return unavailable('health snapshot missing')
    incidents = []

    def add(severity, summary):
        incidents.append({'severity': severity, 'source': 'monitoring', 'summary': clean_text(summary)})

    observed = parse_time(health.get('observed_at'))
    if not observed or (now - observed).total_seconds() > stale_minutes * 60:
        add('warning', 'Health snapshot is stale or undated')
    if health.get('deploy_attempt_status') == 'failed':
        add('high', 'Last deploy attempt failed')
    if health.get('backup_last_attempt_status') == 'failed':
        add('high', 'Last recovery capture attempt failed')
    containers = health.get('containers') if isinstance(health.get('containers'), dict) else {}
    for name, status in sorted(containers.items()):
        if safe_id(name) and status not in OK_CONTAINER:
            add('warning' if status == 'starting' else 'high', f'Container {name} is {safe_id(status) or "unknown"}')
    pool = health.get('reviewer_pool')
    if isinstance(pool, list) and not pool:
        add('high', 'Independent reviewer pool is empty')
    cooldowns = health.get('reviewer_cooldowns') if isinstance(health.get('reviewer_cooldowns'), dict) else {}
    for provider in sorted(cooldowns):
        if safe_id(provider):
            add('warning', f'Reviewer {provider} is cooling down until {iso(cooldowns[provider]) or "unknown"}')
    expires = parse_time(health.get('builder_pat_expires_on'))
    if expires and (expires - now).days < 14:
        add('high' if expires <= now else 'warning', f'Builder token expires on {expires.date().isoformat()}')
    level = 'critical' if any(i['severity'] == 'high' for i in incidents) else 'degraded' if incidents else 'ok'
    return _section(False, health=level, observed_at=observed.isoformat() if observed else None,
                    deployed_revision=health.get('deployed_revision') if SHA.fullmatch(
                        str(health.get('deployed_revision'))) else None,
                    incidents=incidents)


# --- placeholders for sibling sources ----------------------------------------------------

def events(raw):
    """raw: the event-router queue contract (contracts.py)."""
    try:
        rows = validate_event_queue(raw)
    except ContractError as exc:
        return unavailable(f'contract mismatch: {exc}')
    counts, items = {}, []
    for row in rows:
        counts[row['status']] = counts.get(row['status'], 0) + 1
        if row['status'] != 'routed':
            items.append({'id': clean_text(row['id'], 80), 'source': clean_text(row['source'], 40),
                          'kind': clean_text(row['kind'], 60), 'status': row['status'],
                          'received_at': iso(row['received_at']),
                          'title': clean_text(row.get('title')), 'target': clean_text(row.get('target'), 60)})
    items.sort(key=lambda i: (i['status'] not in ('dead_letter', 'failed'), i['received_at'] or ''))
    return _section(False, counts=dict(sorted(counts.items())), items=items[:MAX_ROWS])


def ledger(raw):
    """raw: the ledger report contract (contracts.py)."""
    try:
        rows = validate_ledger_report(raw)
    except ContractError as exc:
        return unavailable(f'contract mismatch: {exc}')
    sessions = []
    for row in rows:
        pr = row.get('pr')
        repo = pr['repo'] if pr and REPO.fullmatch(pr['repo']) else None
        sessions.append({'id': clean_text(row['id'], 80), 'state': row['state'],
                         'title': clean_text(row.get('title')), 'builder': clean_text(row.get('builder'), 40),
                         'started_at': iso(row['started_at']), 'ended_at': iso(row.get('ended_at')),
                         'outcome': clean_text(row.get('outcome'), 80),
                         'pr_url': f'https://github.com/{repo}/pull/{pr["number"]}' if repo and pr['number'] > 0 else None})
    sessions.sort(key=lambda s: (s['state'] != 'running', s['started_at'] or ''))
    return _section(False, sessions=sessions[:MAX_ROWS])


# --- snapshot ----------------------------------------------------------------------------

def views(sections):
    """The founder-facing lists the page renders, derived only from available data."""
    def rows(name, key):
        section = sections.get(name) or {}
        return section.get(key, []) if section.get('status') != 'unavailable' else []

    prs = rows('github', 'prs')
    needs = [dict(kind='approval', **item) for item in rows('approvals', 'items')]
    needs += [{'kind': 'pr_founder_approval', 'revenue_blocking': False, 'repo': pr['repo'],
               'number': pr['number'], 'title': pr['title'], 'url': pr['url'], 'age_hours': None}
              for pr in prs if pr['review_state'] == 'founder_approval']
    needs.sort(key=lambda n: (not n['revenue_blocking'], n['kind'] != 'approval', -(n.get('age_hours') or 0)))
    by_state = {state: [pr for pr in prs if pr['review_state'] == state] for state in PR_STATES}
    cards = rows('kanban', 'cards')
    running = [dict(source='ledger', **s) for s in rows('ledger', 'sessions') if s['state'] == 'running']
    running += [{'source': 'kanban', 'id': c['id'], 'state': 'running', 'title': c['title'],
                 'builder': c['assignee'], 'started_at': c['updated_at'], 'board': c['board']}
                for c in cards if c['bucket'] == 'running']
    incidents = list(rows('monitoring', 'incidents'))
    incidents += [{'severity': 'warning', 'source': 'cron',
                   'summary': f'Cron {j["profile"]}/{j["name"]} failing (streak {j["failure_streak"]})'}
                  for j in rows('cron', 'jobs') if j['enabled'] and (j['failure_streak'] or 0) > 0]
    incidents += [{'severity': 'warning', 'source': 'events',
                   'summary': f'Event {e["id"]} {e["status"]} ({e["kind"]})'}
                  for e in rows('events', 'items') if e['status'] in ('failed', 'dead_letter')]
    incidents += [{'severity': 'warning', 'source': 'ledger',
                   'summary': f'Session {s["id"]} failed' + (f': {s["outcome"]}' if s['outcome'] else '')}
                  for s in rows('ledger', 'sessions') if s['state'] == 'failed']
    incidents.sort(key=lambda i: i['severity'] != 'high')
    return {
        'needs_founder': needs,
        'blocked_cards': [c for c in cards if c['bucket'] == 'blocked'],
        'ready_cards': [c for c in cards if c['bucket'] == 'ready'],
        'prs_by_state': by_state,
        'running_sessions': running,
        'incoming_events': [e for e in rows('events', 'items') if e['status'] == 'pending'],
        'incidents': incidents,
        'schedule': rows('cron', 'jobs'),
    }


def build_snapshot(sections, now):
    """sections: {name: normalized section}. Missing names become unavailable sections."""
    full = {name: sections.get(name) or unavailable('source not configured') for name in SECTION_NAMES}
    return {'schema_version': SCHEMA_VERSION, 'generated_at': now.isoformat(),
            'sections': full, 'views': views(full)}


SECTION_NAMES = ('approvals', 'github', 'kanban', 'cron', 'monitoring', 'events', 'ledger')
