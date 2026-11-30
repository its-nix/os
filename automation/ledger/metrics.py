"""Report queries. The returned dict is the stable JSON contract documented in README.md."""
from __future__ import annotations

import json
import math

from automation.ledger import common

SCHEMA_VERSION = 1
UNKNOWN = 'unknown'


def _median(values):
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _p90(values):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]


def _mean(values):
    return round(sum(values) / len(values), 3) if values else None


def _rate(part, whole):
    return round(part / whole, 4) if whole else None


def _seconds(start, end):
    a, b = common.to_dt(start), common.to_dt(end)
    return int((b - a).total_seconds()) if a and b else None


def _sum_or_none(values):
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def _in(ts, since, until):
    return ts is not None and since <= ts < until


def build(conn, since, until):
    since_s, until_s = common.iso(since), common.iso(until)
    prs = [dict(r) for r in conn.execute(
        'SELECT repo, number, builder, state, created_at, merged_at, card_id FROM prs '
        'WHERE (created_at >= ? AND created_at < ?) OR (merged_at >= ? AND merged_at < ?) '
        'ORDER BY repo, number', (since_s, until_s, since_s, until_s))]
    rounds = {}
    for r in conn.execute('SELECT repo, pr_number, head_sha, reviewer, verdict, completed_at FROM review_rounds '
                          'WHERE pr_number IS NOT NULL ORDER BY completed_at, check_run_id'):
        rounds.setdefault((r['repo'], r['pr_number']), []).append(
            {'head_sha': r['head_sha'], 'reviewer': r['reviewer'], 'verdict': r['verdict'],
             'completed_at': r['completed_at']})
    outcomes = {}
    for r in conn.execute('SELECT repo, pr_number, kind, source, source_ref, occurred_at FROM outcomes '
                          'ORDER BY occurred_at, id'):
        outcomes.setdefault((r['repo'], r['pr_number']), []).append(
            {'kind': r['kind'], 'source': r['source'], 'source_ref': r['source_ref'],
             'occurred_at': r['occurred_at']})
    usage = {}
    for r in conn.execute('SELECT sp.repo, sp.number, s.session_id, s.input_tokens, s.output_tokens, '
                          's.cached_input_tokens, s.cost_usd FROM session_prs sp '
                          'JOIN sessions s ON s.session_id = sp.session_id'):
        usage.setdefault((r['repo'], r['number']), []).append(dict(r))
    # A deploy is linked to the PR whose squash merge it shipped. On a squash-only main it also ships
    # every PR merged before that one; deploys of SHAs that are no PR's merge commit count for none.
    deploys = [dict(r) for r in conn.execute(
        "SELECT d.repo, coalesce(d.completed_at, d.created_at) AS at, p.merged_at AS shipped_through "
        "FROM deploys d JOIN prs p ON p.repo = d.repo AND p.number = d.pr_number "
        "WHERE d.state = 'success' AND p.merged_at IS NOT NULL ORDER BY at")]

    pr_rows = []
    for pr in prs:
        key = (pr['repo'], pr['number'])
        verdicts, links, linked = rounds.get(key, []), outcomes.get(key, []), usage.get(key, [])
        deployed = next((d['at'] for d in deploys if d['repo'] == pr['repo'] and pr['merged_at']
                         and d['shipped_through'] >= pr['merged_at']), None)
        pr_rows.append({
            'repo': pr['repo'], 'number': pr['number'], 'builder': pr['builder'] or UNKNOWN,
            'state': pr['state'], 'created_at': pr['created_at'], 'merged_at': pr['merged_at'],
            'time_to_merge_seconds': _seconds(pr['created_at'], pr['merged_at']),
            'review_rounds': len(verdicts), 'verdicts': verdicts, 'outcomes': links, 'card_id': pr['card_id'],
            'sessions': len(linked),
            'input_tokens': _sum_or_none(s['input_tokens'] for s in linked),
            'output_tokens': _sum_or_none(s['output_tokens'] for s in linked),
            'cost_usd': _sum_or_none(s['cost_usd'] for s in linked),
            'deployed_at': deployed,
            '_merged_in_window': _in(pr['merged_at'], since_s, until_s),
            '_opened_in_window': _in(pr['created_at'], since_s, until_s),
        })

    merged = [p for p in pr_rows if p['_merged_in_window']]

    reverted, escaped, reviewed, first_ok = _summary(merged)
    ttm = [p['time_to_merge_seconds'] for p in merged if p['time_to_merge_seconds'] is not None]
    round_counts = [p['review_rounds'] for p in merged]
    with_tokens = [p for p in merged if p['input_tokens'] is not None or p['output_tokens'] is not None]
    with_cost = [p['cost_usd'] for p in merged if p['cost_usd'] is not None]

    by_builder = _by_builder(pr_rows)
    by_reviewer, window_round_count = _by_reviewer(conn, pr_rows, since_s, until_s)

    def count(sql, *args):
        return conn.execute(sql, args).fetchone()[0]

    for p in pr_rows:
        p.pop('_merged_in_window')
        p.pop('_opened_in_window')
    return {
        'schema_version': SCHEMA_VERSION,
        'generated_at': common.iso(common.now_utc()),
        'window': {'since': since_s, 'until': until_s},
        'totals': {
            'prs_opened': sum(1 for p in pr_rows if _in(p['created_at'], since_s, until_s)),
            'prs_merged': len(merged),
            'review_rounds': window_round_count,
            'ci_runs': count('SELECT count(*) FROM ci_runs WHERE completed_at >= ? AND completed_at < ?',
                             since_s, until_s),
            'deploys': count('SELECT count(*) FROM deploys WHERE created_at >= ? AND created_at < ?', since_s, until_s),
            'deploys_failed': count("SELECT count(*) FROM deploys WHERE created_at >= ? AND created_at < ? "
                                    "AND state IN ('failure', 'error')", since_s, until_s),
            'sessions': count('SELECT count(*) FROM sessions WHERE started_at >= ? AND started_at < ?',
                              since_s, until_s),
            'cards_completed': count('SELECT count(*) FROM cards WHERE completed_at >= ? AND completed_at < ?',
                                     since_s, until_s),
        },
        'merged_prs': {
            'count': len(merged),
            'time_to_merge_seconds': {'median': _median(ttm), 'p90': _p90(ttm), 'mean': _mean(ttm)},
            'review_rounds_per_pr': {'median': _median(round_counts), 'mean': _mean(round_counts),
                                     'max': max(round_counts) if round_counts else None},
            'first_round_approval_rate': _rate(len(first_ok), len(reviewed)),
            'reverted': len(reverted), 'revert_rate': _rate(len(reverted), len(merged)),
            'escaped_defects': len(escaped), 'escaped_defect_rate': _rate(len(escaped), len(merged)),
            'with_session_data': len(with_tokens),
            'tokens_per_merged_pr': {
                'input': _mean([p['input_tokens'] or 0 for p in with_tokens]),
                'output': _mean([p['output_tokens'] or 0 for p in with_tokens]),
            } if with_tokens else None,
            'cost_usd_per_merged_pr': _mean(with_cost),
        },
        'by_builder': by_builder,
        'by_reviewer': by_reviewer,
        'prs': pr_rows,
        'sources': _sources(conn),
    }


def _summary(group):
    reverted = [p for p in group if any(o['kind'] == 'revert' for o in p['outcomes'])]
    escaped = [p for p in group if p['outcomes']]
    reviewed = [p for p in group if p['verdicts']]
    first_ok = [p for p in reviewed if p['verdicts'][0]['verdict'] == 'APPROVE']
    return reverted, escaped, reviewed, first_ok


def _by_builder(pr_rows):
    builders = {}
    for p in pr_rows:
        builders.setdefault(p['builder'], []).append(p)
    by_builder = []
    for name in sorted(builders):
        group = builders[name]
        done = [p for p in group if p['_merged_in_window']]
        b_rev, b_esc, b_reviewed, b_first = _summary(done)
        by_builder.append({
            'builder': name, 'prs_opened': sum(p['_opened_in_window'] for p in group), 'prs_merged': len(done),
            'median_time_to_merge_seconds': _median([p['time_to_merge_seconds'] for p in done
                                                     if p['time_to_merge_seconds'] is not None]),
            'mean_review_rounds': _mean([p['review_rounds'] for p in done]),
            'first_round_approval_rate': _rate(len(b_first), len(b_reviewed)),
            'reverted': len(b_rev), 'escaped_defects': len(b_esc), 'escaped_defect_rate': _rate(len(b_esc), len(done)),
            'sessions': sum(p['sessions'] for p in group),
            'input_tokens': _sum_or_none(p['input_tokens'] for p in group),
            'output_tokens': _sum_or_none(p['output_tokens'] for p in group),
            'cost_usd': _sum_or_none(p['cost_usd'] for p in group),
        })
    return by_builder


def _by_reviewer(conn, pr_rows, since_s, until_s):
    escaped_keys = {(p['repo'], p['number']) for p in pr_rows if p['outcomes']}
    reviewers = {}
    window_rounds = conn.execute(
        'SELECT repo, pr_number, reviewer, verdict FROM review_rounds WHERE completed_at >= ? AND completed_at < ?',
        (since_s, until_s)).fetchall()
    for r in window_rounds:
        entry = reviewers.setdefault(r['reviewer'] or UNKNOWN, {'rounds': 0, 'approve': 0, 'request_changes': 0,
                                                                'prs': set(), 'approved_escaped': set()})
        entry['rounds'] += 1
        entry['approve' if r['verdict'] == 'APPROVE' else 'request_changes'] += 1
        entry['prs'].add((r['repo'], r['pr_number']))
        if r['verdict'] == 'APPROVE' and (r['repo'], r['pr_number']) in escaped_keys:
            entry['approved_escaped'].add((r['repo'], r['pr_number']))
    by_reviewer = [{'reviewer': name, 'rounds': e['rounds'], 'approve': e['approve'],
                    'request_changes': e['request_changes'], 'prs_reviewed': len(e['prs']),
                    'approved_prs_with_escaped_defects': len(e['approved_escaped'])}
                   for name, e in sorted(reviewers.items())]
    return by_reviewer, len(window_rounds)


def _sources(conn):
    sources = {}
    for key, value in conn.execute("SELECT key, value FROM sync_state WHERE key LIKE 'status:%' ORDER BY key"):
        try:
            sources[key[len('status:'):]] = json.loads(value)
        except ValueError:
            continue
    return sources
