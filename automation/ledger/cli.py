"""`python3 -m automation.ledger <command>`: migrate, ingest, collect, outcome add, report."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

from automation.ledger import common, github, metrics, schema, store

DEFAULT_REPOS = 'its-nix/os'


def _token(path):
    """Optional GitHub token from a root-only file. Never printed or logged."""
    if not path:
        return None
    text = Path(path).read_text(encoding='ascii').strip()
    if not text or not text.isprintable() or ' ' in text:
        raise ValueError('GitHub token file is malformed')
    return text


def _record(conn, source, status, **detail):
    store.set_state(conn, f'status:{source}', json.dumps(
        dict({'status': status, 'at': common.iso(common.now_utc())}, **detail), sort_keys=True))
    conn.commit()


def _run_source(conn, source, action):
    try:
        counts = action()
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError, sqlite3.Error) as exc:
        # One failing source (HTTP, network, malformed payload) must not stop the others.
        conn.rollback()
        _record(conn, source, 'error', error=f'{type(exc).__name__}: {str(exc)[:200]}')
        print(f'{source}: error ({type(exc).__name__})', file=sys.stderr)
        return False
    status = 'partial' if counts.pop('partial', False) else 'ok'  # partial resumes on the next run
    _record(conn, source, status, counts=counts)
    print(f'{source}: {status} {json.dumps(counts, sort_keys=True)}')
    return True


def collect(conn, env, now):
    """Every configured source, for the host timer."""
    ok = True
    token = _token(env.get('NIX_LEDGER_GITHUB_TOKEN_FILE'))
    client = github.Client(token=token)
    for repo in [r.strip() for r in env.get('NIX_LEDGER_REPOS', DEFAULT_REPOS).split(',') if r.strip()]:
        ok &= _run_source(conn, f'github:{repo}', lambda repo=repo: github.sync(conn, client, repo, now))
    return ok


def parser():
    p = argparse.ArgumentParser(prog='python3 -m automation.ledger', description=__doc__)
    p.add_argument('--db', help='ledger database (default: $NIX_LEDGER_DB); must be outside the repository')
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('migrate', help='create or upgrade the schema')
    sub.add_parser('collect', help='ingest every source configured in the environment (host timer)')
    ingest = sub.add_parser('ingest', help='ingest one source').add_subparsers(dest='source', required=True)
    gh = ingest.add_parser('github')
    gh.add_argument('--repo', default=DEFAULT_REPOS)
    gh.add_argument('--token-file', default=os.environ.get('NIX_LEDGER_GITHUB_TOKEN_FILE'))
    gh.add_argument('--lookback-days', type=int, default=14)
    outcome = sub.add_parser('outcome', help='record an outcome by hand').add_subparsers(dest='action', required=True)
    add = outcome.add_parser('add')
    add.add_argument('--kind', required=True, choices=store.OUTCOME_KINDS)
    add.add_argument('--repo', default=DEFAULT_REPOS)
    add.add_argument('--pr', required=True, type=int, help='the merged PR the outcome traces back to')
    add.add_argument('--ref', required=True, help='short reference, e.g. an incident id or fix PR number')
    add.add_argument('--at', help='ISO time (default now)')
    add.add_argument('--note', help='short non-sensitive note (max 200 chars)')
    report = sub.add_parser('report', help='metrics for a window')
    report.add_argument('--since', default='7d', help='7d, 12h, 2w or an ISO date')
    report.add_argument('--until', help='ISO time (default now)')
    report.add_argument('--json', action='store_true', help='print the JSON contract (see README.md)')
    return p


def _text(report):
    m = report['merged_prs']
    lines = [f"Ledger {report['window']['since']} .. {report['window']['until']}",
             f"PRs opened {report['totals']['prs_opened']}, merged {m['count']}, review rounds "
             f"{report['totals']['review_rounds']}, deploys {report['totals']['deploys']}",
             f"time to merge median {m['time_to_merge_seconds']['median']}s, rounds/PR mean "
             f"{m['review_rounds_per_pr']['mean']}, revert rate {m['revert_rate']}, escaped {m['escaped_defects']}"]
    lines += [f"  builder {b['builder']}: merged {b['prs_merged']}, rounds {b['mean_review_rounds']}, "
              f"escaped {b['escaped_defects']}" for b in report['by_builder']]
    lines += [f"  reviewer {r['reviewer']}: rounds {r['rounds']} (approve {r['approve']}, changes "
              f"{r['request_changes']})" for r in report['by_reviewer']]
    return '\n'.join(lines)


def _until(text, now):
    until = common.to_dt(text) if text else now
    if until is None:
        raise ValueError('until must be an ISO date')
    return until


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        conn = schema.connect(schema.resolve_db_path(args.db))
    except (ValueError, RuntimeError) as exc:
        print(f'ledger: {exc}', file=sys.stderr)
        return 2
    now = common.now_utc()
    try:
        if args.command == 'migrate':
            print(f'ledger schema v{conn.execute("PRAGMA user_version").fetchone()[0]}')
        elif args.command == 'collect':
            return 0 if collect(conn, os.environ, now) else 1
        elif args.command == 'ingest' and args.source == 'github':
            client = github.Client(token=_token(args.token_file))
            return 0 if _run_source(conn, f'github:{args.repo}', lambda: github.sync(
                conn, client, args.repo, now, lookback_days=args.lookback_days)) else 1
        elif args.command == 'outcome':
            added = store.add_outcome(conn, args.kind, args.repo, args.pr, 'manual', args.ref[:80],
                                      args.at or now, args.note)
            conn.commit()
            print('recorded' if added else 'already recorded')
        elif args.command == 'report':
            until = _until(args.until, now)
            report = metrics.build(conn, common.parse_since(args.since, until), until)
            print(json.dumps(report, indent=2, sort_keys=True) if args.json else _text(report))
    except (ValueError, OSError) as exc:
        print(f'ledger: {exc}', file=sys.stderr)
        return 2
    finally:
        conn.close()
    return 0
