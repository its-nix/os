#!/usr/bin/env python3
"""Evidence collector and idle gate for the improvement and distillation loops. Stdlib only, no LLM.

Runs as the pre-run `--script` of a Hermes agent cron job. Hermes skips the agent entirely (no LLM
call) when the LAST non-empty stdout line is exactly {"wakeAgent": false}. Anything else wakes it
(including a successful empty output), so every failure here is fail-open: a source this gate's decision
REQUIRES that is missing, malformed or only partly read wakes the agent explicitly, and an internal
error prints a collector_error line and wakes. Incomplete evidence is never treated as idle.

Scripts run from the owning profile's `scripts/` and take no arguments, so the loop is chosen by the
installed file name (gate-outcome.py, gate-distill.py or gate-improvement.py) and the profile by its location. Manual use:
  collect_evidence.py [--gate outcome|distill|improvement] [--home DIR] [--now ISO] [--github OWNER/REPO]

Sources (all local, bounded, degrading to "unavailable"; formats checked against Hermes v0.23.0):
  cron/jobs.json, cron/usage_audit.jsonl, skills/.usage.json (root and per-profile), ventures/*/manifest.json
  and actions/*.json, Kanban via `hermes kanban --board B list|show --json` (the CLI refreshes ready-state,
  so this is not strictly read-only), and optionally two public GitHub REST calls for the improvement gate.
Untrusted card text is reduced to short lowercase signatures; raw titles and bodies never reach the prompt.
"""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request

SCHEMA = 1
WINDOW_DAYS = 14
HEARTBEAT_DAYS = 7          # outcome loop: a quiet venture still reviews its charter this often
MIN_REPEAT = 2              # a pattern or correction counts once it recurs this often
FAIL_STREAK = 2             # consecutive cron failures that count as a repeated problem
MAX_SHOW = 30               # Kanban cards inspected for review corrections
BUDGET_SECONDS = 45         # whole-run deadline, far below the Hermes script timeout
MAX_ITEMS = 5
MAX_BOARDS = 12
MAX_RECORDS = 500           # T3 launch records read for orchestration telemetry
REWORK_RATE = 0.5           # more verification failures plus recoveries per run than this marks rework
OPEN = ('triage', 'todo', 'scheduled', 'ready', 'running', 'review')  # blocked waits for input: not agent work
FAILURE_EVENTS = ('gave_up', 'crashed', 'spawn_failed', 'timed_out')
CORRECTION_EVENTS = ('changes_requested',)
CORRECTION_FIELDS = ('reason', 'comment', 'summary', 'message')
LOCAL_APPROVAL = ('queued-local', 'submitting')
KINDS = ('outcome', 'distill', 'improvement')
DEFAULT_REPO = 'its-nix/os'
UNSAFE_WORDS = {'ignore', 'disregard', 'instruction', 'instructions', 'system', 'prompt', 'override', 'jailbreak'}
INSTRUCTIONS = {
    'outcome': 'Work only the open cards or approvals listed; do not invent work.',
    'distill': ('Deterministic-first: for each repeated correction (>=2 sanitized examples) propose a script, '
                'CI check, lint or API constraint before any skill prose. Changes go through a T3 PR, never '
                'auto-applied. Never edit the tests or evaluator that judge your own change in the same PR. '
                'Title each distillation card "Distill: <signature>" so the gate sees it as covered.'),
    'improvement': ('Pick at most one pattern from repeated_patterns, repeated_corrections, failing_crons, '
                    'github or orchestration. Deterministic-first as for distill; PR via T3 only; metric fixed before '
                    'the change. For orchestration, judge merged outcomes per run, minutes and cost, not agent activity.'),
}


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return None


def load_json(path):
    """(data, state): state is 'ok', 'missing' (no such file) or 'invalid' (unreadable or not JSON)."""
    try:
        return json.loads(Path(path).read_text(encoding='utf-8')), 'ok'
    except FileNotFoundError:
        return None, 'missing'
    except (OSError, ValueError, RecursionError):
        return None, 'invalid'


def parse_ts(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def signature(text, words=8):
    """Short lowercase letters-only fingerprint of untrusted text (ids, numbers, urls, emails removed)."""
    text = re.sub(r'https?://\S+|\S+@\S+|\b[0-9a-f]{7,}\b|\bt_\w+', ' ', str(text or '').lower())
    tokens = [t[:16] for t in re.findall(r'[a-z]{3,}', text) if t not in UNSAFE_WORDS]
    return ' '.join(tokens[:words])


def default_home():
    """The profile that owns this installed copy (<home>/scripts/nix-gates/gate-*.py), else $HERMES_HOME."""
    here = Path(__file__).resolve()
    if here.parent.name in ('nix-gates', 'nix-os') and here.parent.parent.name == 'scripts':
        return here.parents[2]
    return Path(os.environ.get('HERMES_HOME', '/opt/data'))


def roots(home):
    """(root, [(profile, profile_home), ...]) — the default profile first; named profiles beside it."""
    home = Path(home)
    root = home.parent.parent if home.parent.name == 'profiles' else home
    named = sorted(p for p in (root / 'profiles').glob('*') if p.is_dir()) if (root / 'profiles').is_dir() else []
    return root, [('default', root)] + [(p.name, p) for p in named]


def cron_sources(homes, now):
    """Job summary, failing jobs, id->name map and whether any job store was unreadable or malformed."""
    jobs, failing, names, invalid = [], [], {}, False
    for profile, phome in homes:
        data, state = load_json(phome / 'cron' / 'jobs.json')
        if state == 'invalid':
            invalid = True
        listed = data.get('jobs') if isinstance(data, dict) else data
        if state == 'ok' and not (isinstance(listed, list) and all(isinstance(j, dict) for j in listed)):
            invalid, listed = True, []
        for job in listed or []:
            if not job.get('name'):
                continue
            names[(profile, job.get('id'))] = job['name']
            jobs.append((profile, job))
            streak = job.get('failure_streak') if isinstance(job.get('failure_streak'), int) else 0
            if streak >= FAIL_STREAK and job.get('enabled', True):
                failing.append({'job': job['name'], 'profile': profile, 'streak': streak,
                                'error': signature(job.get('last_error'))})
    summary = {'jobs': len(jobs), 'enabled': sum(1 for _, j in jobs if j.get('enabled', True))}
    return summary, sorted(failing, key=lambda f: (-f['streak'], f['profile'], f['job']))[:MAX_ITEMS], names, invalid


def usage_sources(homes, names, now):
    """Aggregate cron/usage_audit.jsonl (one row per real agent fire) over the window."""
    cutoff = now - timedelta(days=WINDOW_DAYS)
    by_job, last_fire, status = {}, {}, 'unavailable'
    for profile, phome in homes:
        path = phome / 'cron' / 'usage_audit.jsonl'
        try:
            lines = path.read_text(encoding='utf-8').splitlines()[-2000:]
        except OSError:
            continue
        status = 'ok'
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            ts = parse_ts(row.get('ts')) if isinstance(row, dict) else None
            if ts is None:
                continue
            name = names.get((profile, row.get('job_id')), 'unknown')
            if ts > last_fire.get((profile, name), ts - timedelta(seconds=1)):
                last_fire[(profile, name)] = ts
            if ts < cutoff:
                continue
            tokens = row.get('total_tokens') if isinstance(row.get('total_tokens'), int) else 0
            item = by_job.setdefault((profile, name), {'job': name, 'profile': profile, 'runs': 0, 'tokens': 0,
                                                       'silent_runs': 0, 'silent_tokens': 0, 'errors': 0})
            item['runs'] += 1
            item['tokens'] += tokens
            item['errors'] += 1 if row.get('error') else 0
            if row.get('response_silent'):
                item['silent_runs'] += 1
                item['silent_tokens'] += tokens
    rows = sorted(by_job.values(), key=lambda r: (-r['tokens'], r['profile'], r['job']))
    total = {'runs': sum(r['runs'] for r in rows), 'tokens': sum(r['tokens'] for r in rows),
             'silent_tokens': sum(r['silent_tokens'] for r in rows)}
    return {'status': status, 'window_days': WINDOW_DAYS, 'total': total, 'by_job': rows[:MAX_ITEMS]}, last_fire


def skill_sources(homes):
    skills, status = {}, 'unavailable'
    for _, phome in homes:
        data = read_json(phome / 'skills' / '.usage.json')
        if not isinstance(data, dict):
            continue
        status = 'ok'
        for name, rec in data.items():
            if isinstance(rec, dict) and re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,63}', str(name)):
                item = skills.setdefault(name, {'skill': name, 'use': 0, 'view': 0, 'patch': 0})
                for key, field in (('use', 'use_count'), ('view', 'view_count'), ('patch', 'patch_count')):
                    item[key] += rec.get(field) if isinstance(rec.get(field), int) else 0
    rows = sorted(skills.values(), key=lambda r: (-(r['use'] + r['view'] + r['patch']), r['skill']))
    return {'status': status, 'top': rows[:MAX_ITEMS]}


def venture_sources(root, only=None):
    """Active ventures (id, board), their approval receipts by status, the count not yet delivered and the
    problems (unreadable or malformed manifest or receipt) that make this evidence incomplete."""
    ventures, undelivered, receipts, problems = [], {}, {}, set()
    manifests = sorted((root / 'ventures').glob('*/manifest.json'))
    if only and not any(m.parent.name == only for m in manifests):
        problems.add('manifest unreadable')  # a venture gate must find its own venture
    for manifest in manifests:
        if only and manifest.parent.name != only:
            continue
        data, state = load_json(manifest)
        vid, board = (data.get('id'), data.get('board')) if isinstance(data, dict) else (None, None)
        if not (isinstance(vid, str) and isinstance(board, str)):
            problems.add('manifest unreadable')
            continue
        if data.get('lifecycle') in ('paused', 'retired'):
            continue
        if only and vid != only:
            continue
        ventures.append((vid, board))
        for action in sorted((manifest.parent / 'actions').glob('*.json')):
            receipt, state = load_json(action)
            status = receipt.get('status') if isinstance(receipt, dict) else None
            if not (isinstance(status, str) and re.fullmatch(r'[a-z-]{1,24}', status)):
                problems.add('receipts unreadable')
                continue
            counts = receipts.setdefault(vid, {})
            counts[status] = counts.get(status, 0) + 1
            if status in LOCAL_APPROVAL:
                undelivered[vid] = undelivered.get(vid, 0) + 1
    return ventures, undelivered, receipts, problems


def _median(values):
    values = sorted(values)
    if not values:
        return None
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


def attempt_spend(receipts):
    """Tokens and cost across every attempt of a card, so recovered work is not counted as free."""
    def number(value, kinds):
        return value if isinstance(value, kinds) and not isinstance(value, bool) else 0
    return {'tokens': sum(number(r.get('tokens'), int) for r in receipts),
            'costUsd': float(sum(number(r.get('costUsd'), (int, float)) for r in receipts))}


def orchestration_sources(root, now):
    """T3 launch records (t3-delegate launch_guard.py) updated in the window, summarized by orchestration
    pattern and builder model: runs, merged outcomes, rework, verification failures, minutes to merge, tokens
    and cost. Returns (summary, problems). Instruction text and briefs never leave the records."""
    since, patterns, models, problems, unverified, records = now - timedelta(days=WINDOW_DAYS), {}, {}, set(), 0, 0
    paths = []
    for path in (root / 'ventures').glob('*/t3/*.json'):
        try:
            paths.append((-path.stat().st_mtime, str(path), path))
        except OSError:
            problems.add('orchestration records unreadable')
    paths.sort()
    if len(paths) > MAX_RECORDS and -paths[MAX_RECORDS - 1][0] >= since.timestamp():
        # Unread records are older by mtime; they matter only while the last one read is still in the window.
        problems.add('orchestration records truncated')
    for _, _, path in paths[:MAX_RECORDS]:
        record, state = load_json(path)
        if state != 'ok' or not isinstance(record, dict) or not isinstance(record.get('attempt', 1), int):
            problems.add('orchestration records unreadable')
            continue
        updated = parse_ts(record.get('updatedAt') or record.get('createdAt'))
        if updated is None or updated < since:
            continue
        records += 1
        receipt = record.get('receipt') if isinstance(record.get('receipt'), dict) else {}
        metrics = record.get('metrics') if isinstance(record.get('metrics'), dict) else {}
        failures = sum(v for v in (metrics.get('ciFailures'), metrics.get('reviewFailures')) if isinstance(v, int))
        spent = attempt_spend([receipt] + [old.get('receipt') for old in record.get('history') or []
                                           if isinstance(old, dict) and isinstance(old.get('receipt'), dict)])
        recoveries = max(record.get('attempt', 1) - 1, 0)
        merged = receipt.get('merge') == 'merged'
        unverified += merged and not receipt.get('reviewer') and receipt.get('riskTier') != 'low'
        started, finished = parse_ts(record.get('createdAt')), parse_ts(record.get('mergedAt'))
        name = record.get('pattern') if isinstance(record.get('pattern'), str) and re.fullmatch(r'[a-z+-]{1,80}', record['pattern']) else 'unrecorded'
        model = record.get('model') if isinstance(record.get('model'), str) and re.fullmatch(r'[\w.-]{1,100}', record['model']) else 'unrecorded'
        for key, table in ((name, patterns), (model, models)):
            row = table.setdefault(key, {'runs': 0, 'merged': 0, 'verification_failures': 0, 'recoveries': 0,
                                         'tokens': 0, 'cost_usd': 0.0, 'minutes': []})
            row['runs'] += 1
            row['merged'] += merged
            row['verification_failures'] += failures
            row['recoveries'] += recoveries
            row['tokens'] += spent['tokens']
            row['cost_usd'] += spent['costUsd']
            if merged and started and finished:
                row['minutes'].append(round((finished - started).total_seconds() / 60))

    def rows(table, label):
        out = [{label: key, **{k: v for k, v in row.items() if k != 'minutes'}, 'cost_usd': round(row['cost_usd'], 2),
                'median_minutes_to_merge': _median(row['minutes'])} for key, row in table.items()]
        return sorted(out, key=lambda r: (-r['runs'], r[label]))

    by_pattern = rows(patterns, 'pattern')  # signals use every pattern; the bundle shows the busiest
    signals = sorted(
        # A rate, not a count: a busy, healthy pattern must not wake the loop every week.
        [f'rework:{r["pattern"]}' for r in by_pattern if r['runs'] >= MIN_REPEAT and
         r['verification_failures'] + r['recoveries'] > REWORK_RATE * r['runs']] +
        [f'no_outcome:{r["pattern"]}' for r in by_pattern
         if r['pattern'] not in ('direct', 'unrecorded') and r['runs'] >= MIN_REPEAT and not r['merged']] +
        (['unverified_merge'] if unverified else []))
    return {'status': 'ok', 'records': records, 'by_pattern': by_pattern[:MAX_ITEMS],
            'by_model': rows(models, 'model')[:MAX_ITEMS], 'unverified_merges': unverified,
            'signals': signals[:MAX_ITEMS * 3]}, problems


def hermes_json(*argv):
    result = subprocess.run([os.environ.get('HERMES_BIN', 'hermes'), 'kanban', *argv, '--json'],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError('kanban')
    if not result.stdout.strip():
        raise RuntimeError('kanban: blank output')  # blank is not an empty board: an empty list prints as []
    return json.loads(result.stdout)


DISTILL_PREFIX = 'Distill: '


def normalize(text):
    """Lowercase, punctuation stripped, whitespace collapsed: the full text, never a fuzzy fingerprint."""
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', str(text or '').lower()).split())


def distilled_signatures(tasks):
    """Normalized signatures of existing distillation cards. Only the exact `Distill: ` title prefix counts."""
    return {normalize(t['title'][len(DISTILL_PREFIX):]) for t in tasks
            if isinstance(t.get('title'), str) and t['title'].startswith(DISTILL_PREFIX)} - {''}


def correction_text(payload):
    """The text of a correction payload, or None when it is not a dict of string fields with at least one present."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return None
    if not isinstance(payload, dict):
        return None
    given = [payload[k] for k in CORRECTION_FIELDS if k in payload]
    if not given or not all(isinstance(v, str) for v in given) or not any(v.strip() for v in given):
        return None  # Hermes always emits a nonblank reason; blank text proves nothing
    return ' '.join(given)


def board_evidence(board, now, deadline, list_tasks, show_task):
    """Counts, repeated successful card patterns and repeated review corrections for one board."""
    try:
        tasks = list_tasks(board)
        if not (isinstance(tasks, list) and all(isinstance(t, dict) and isinstance(t.get('id'), str)
                                                 and isinstance(t.get('status'), str) for t in tasks)):
            raise ValueError('malformed board list')
    except Exception:  # unreadable or malformed board: report it, never fail
        return {'board': board, 'status': 'unavailable'}, [], []
    counts, done = {}, []
    for task in tasks:
        counts[task.get('status')] = counts.get(task.get('status'), 0) + 1
        finished = parse_ts(task.get('completed_at'))
        if task.get('status') == 'done' and (finished is None or now - finished <= timedelta(days=WINDOW_DAYS)):
            done.append(task)
    groups = {}
    for task in done:
        sig = signature(task.get('title'))
        if sig:
            groups.setdefault(sig, []).append(str(task.get('id')))
    covered = distilled_signatures(tasks)
    patterns = [{'board': board, 'signature': sig, 'count': len(ids), 'cards': sorted(ids)[:3]}
                for sig, ids in groups.items() if len(ids) >= MIN_REPEAT and normalize(sig) not in covered]
    corrections, failures, partial, invalid = {}, {}, False, 0
    newest = sorted((t for t in tasks if t.get('status') != 'archived'),
                    key=lambda t: (-(t['created_at'] if isinstance(t.get('created_at'), (int, float)) else 0), t['id']))
    partial_scan = len(newest) > MAX_SHOW  # cards beyond the cap are never read: idle cannot be proven
    for task in newest[:MAX_SHOW]:
        if time.monotonic() > deadline:
            partial = True
            break
        try:
            detail = show_task(board, task['id'])
            events = detail.get('events') if isinstance(detail, dict) else None
            if not isinstance(events, list):  # a missing `events` field is not "no events"
                raise ValueError('malformed card detail')
        except Exception:  # a card whose events could not be read: the corrections are not fully known
            partial = True
            continue
        for event in events:
            happened = parse_ts(event.get('created_at')) if isinstance(event, dict) else None
            if happened is None:  # malformed event or no usable timestamp: its window cannot be judged
                partial = True
                continue
            kind = event.get('kind')
            text = None
            if not (isinstance(kind, str) and kind.strip()):  # an event of unknown kind cannot be classified
                invalid += 1
                continue
            if kind in CORRECTION_EVENTS:
                text = correction_text(event.get('payload'))
                if text is None:  # a correction that cannot be read is not "no correction"
                    invalid += 1
                    continue
            if now - happened > timedelta(days=WINDOW_DAYS):
                continue  # only the window counts, so an old correction cannot wake the loop forever
            if kind in FAILURE_EVENTS:
                failures[kind] = failures.get(kind, 0) + 1
            if text is not None:
                sig = signature(text)
                # Covered only by a `Distill: ` card carrying exactly this signature, never by partial overlap.
                if sig and sig not in covered:
                    corrections.setdefault(sig, set()).add(str(task['id']))
    repeated = [{'board': board, 'signature': sig, 'count': len(ids), 'cards': sorted(ids)[:3]}
                for sig, ids in corrections.items() if len(ids) >= MIN_REPEAT]
    info = {'board': board, 'status': 'partial' if partial or invalid else 'ok', 'counts': dict(sorted(counts.items(), key=lambda kv: str(kv[0]))),
            'open': sum(counts.get(s, 0) for s in OPEN), 'failure_events': dict(sorted(failures.items()))}
    if partial:
        info['unread'] = True
    if invalid:
        info['invalid_events'] = invalid
    if partial_scan:
        info['partial_scan'] = True
    return info, patterns, repeated


def fetch_github(repo, now):
    """Two unauthenticated public REST calls; any failure marks the source unavailable."""
    def get(path):
        request = urllib.request.Request(f'https://api.github.com/repos/{repo}/{path}',
                                         headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'nix-os-evidence'})
        with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310 - fixed https host
            return json.loads(response.read(1_000_000))
    cutoff = now - timedelta(days=WINDOW_DAYS)
    pulls = get('pulls?state=closed&sort=updated&direction=desc&per_page=30')
    runs = get('actions/runs?status=completed&per_page=30').get('workflow_runs', [])
    recent = [p for p in pulls if (parse_ts(p.get('closed_at')) or cutoff) >= cutoff]
    failed = [r for r in runs if r.get('conclusion') == 'failure' and (parse_ts(r.get('created_at')) or cutoff) >= cutoff]
    return {'status': 'ok', 'repo': repo, 'prs_merged': sum(1 for p in recent if p.get('merged_at')),
            'prs_closed_unmerged': sum(1 for p in recent if not p.get('merged_at')),
            'ci_runs': len([r for r in runs if (parse_ts(r.get('created_at')) or cutoff) >= cutoff]),
            'ci_failures': len(failed), 'ci_failure_workflows': sorted({signature(r.get('name'), 4) for r in failed})[:MAX_ITEMS]}


def collect(home, kind, now=None, list_tasks=None, show_task=None, github=None, repo=None):
    """Build the bounded evidence bundle and the idle-gate decision for one loop kind."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    root, homes = roots(home)
    mine = Path(home).name if Path(home).parent.name == 'profiles' else None
    scope = [h for h in homes if mine is None or h[1] == Path(home)] if kind != 'improvement' else homes
    deadline = time.monotonic() + BUDGET_SECONDS
    list_tasks = list_tasks or (lambda board: hermes_json('--board', board, 'list'))
    show_task = show_task or (lambda board, task: hermes_json('--board', board, 'show', task))
    ventures, undelivered, receipts, problems = venture_sources(root, only=mine if kind != 'improvement' else None)
    boards = sorted({b for _, b in ventures} | ({'default'} if kind == 'improvement' else set()))
    cron, failing, names, cron_invalid = cron_sources(homes, now)
    usage, last_fire = usage_sources(scope, names, now)
    boards_info, patterns, corrections = [], [], []
    for board in boards[:MAX_BOARDS]:
        info, found, repeated = board_evidence(board, now, deadline, list_tasks, show_task)
        boards_info.append(info)
        patterns += found
        corrections += repeated
    bundle = {'schema': SCHEMA, 'gate': kind, 'generated_at': now.isoformat(), 'window_days': WINDOW_DAYS,
              'instruction': INSTRUCTIONS[kind], 'cron': dict(cron, failing=failing), 'usage': usage,
              'skills': skill_sources(scope), 'boards': boards_info, 'approvals': {v: dict(sorted(c.items())) for v, c in sorted(receipts.items())},
              'approvals_undelivered': dict(sorted(undelivered.items())),
              'repeated_patterns': sorted(patterns, key=lambda p: (-p['count'], p['board'], p['signature']))[:MAX_ITEMS],
              'repeated_corrections': sorted(corrections, key=lambda p: (-p['count'], p['board'], p['signature']))[:MAX_ITEMS],
              'github': {'status': 'disabled'}, 'orchestration': {'status': 'disabled'}}
    if kind == 'improvement':
        bundle['orchestration'], orchestration_problems = orchestration_sources(root, now)
        problems |= orchestration_problems
    if kind == 'improvement' and github is not False:
        try:
            bundle['github'] = (github or fetch_github)(repo or DEFAULT_REPO, now)
        except Exception:
            bundle['github'] = {'status': 'unavailable'}
    # Fail open: when a source this gate decides on is incomplete, idle cannot be proven, so wake.
    reasons = sorted(problems)
    if any(b['status'] == 'unavailable' for b in boards_info):
        reasons.append('board unreadable')
    if len(boards) > MAX_BOARDS:
        reasons.append('board limit exceeded')
    if kind == 'outcome':
        if sum(b.get('open', 0) for b in boards_info):
            reasons.append('open cards')
        if undelivered:
            reasons.append('undelivered approvals')
        profile = mine or 'default'
        fired = last_fire.get((profile, f'{profile}-outcome'))
        if fired is None or now - fired > timedelta(days=HEARTBEAT_DAYS):
            reasons.append('charter review due')
    else:
        if any(b.get('unread') for b in boards_info):
            reasons.append('card details incomplete')  # corrections need every card's events
        if any(b.get('invalid_events') for b in boards_info):
            reasons.append('invalid_event')  # an event without a kind or a readable correction proves nothing
        if any(b.get('partial_scan') for b in boards_info):
            reasons.append('partial_scan')  # more live cards than the scan cap: some were never read
        if kind == 'improvement' and cron_invalid:
            reasons.append('cron store unreadable')  # failing-cron evidence needs every job store
        if bundle['repeated_patterns']:
            reasons.append('repeated pattern')
        if bundle['repeated_corrections']:
            reasons.append('repeated correction')
        if kind == 'improvement':
            if failing:
                reasons.append('failing cron')
            if bundle['github'].get('ci_failures', 0) >= MIN_REPEAT:
                reasons.append('repeated CI failure')
            if bundle['orchestration']['signals']:
                reasons.append('orchestration evidence')
    bundle['wake_reasons'] = sorted(set(reasons))
    return bundle, bool(reasons)


def render(bundle, wake):
    gate = json.dumps({'wakeAgent': wake})
    if not wake:
        return gate
    return json.dumps(bundle, sort_keys=True, indent=1) + '\n' + gate


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    opts = {'--gate': None, '--home': None, '--now': None, '--github': None}
    while argv and argv[0] in opts and len(argv) > 1:
        opts[argv[0]] = argv[1]
        argv = argv[2:]
    stem = Path(sys.argv[0]).stem
    kind = opts['--gate'] or (stem[5:] if stem.startswith('gate-') else 'improvement')
    try:
        if kind not in KINDS or argv:
            raise ValueError('usage')
        home = Path(opts['--home']) if opts['--home'] else default_home()
        now = parse_ts(opts['--now']) if opts['--now'] else None
        github = False if os.environ.get('NIX_EVIDENCE_GITHUB') == '0' else None
        bundle, wake = collect(home, kind, now, github=github, repo=opts['--github'])
        print(render(bundle, wake))
    except Exception as exc:  # fail open: an unreadable source must never silence a loop
        print(json.dumps({'collector_error': type(exc).__name__}))
        print(json.dumps({'wakeAgent': True}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
