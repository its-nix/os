"""Session & outcome ledger: parsers, adapters, privacy, report contract and CLI."""
from datetime import datetime, timedelta, UTC
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from automation.ledger import cli, common, github, metrics, schema, store

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures' / 'ledger'
SENTINEL = 'SENTINEL-CONTENT-7f3'
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
REPO = 'its-nix/os'


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


class FakeClient:
    def __init__(self, responses, limit=None):
        self.responses, self.calls, self.limit = responses, [], limit

    def get(self, path, **params):
        if self.limit is not None and len(self.calls) >= self.limit:
            raise github.RateLimited('budget')
        self.calls.append((path, params))
        pulls = self.responses[f'/repos/{REPO}/pulls']
        if path == f'/repos/{REPO}/git/ref/heads/main':
            return {'object': {'sha': 'a' * 40}}
        if path == f'/repos/{REPO}/issues':
            hits = sorted((p for p in pulls if p['updated_at'] > params['since']), key=lambda p: p['updated_at'])
            offset = (params['page'] - 1) * params['per_page']
            return [dict(number=p['number'], updated_at=p['updated_at'], pull_request={})
                    for p in hits[offset:offset + params['per_page']]]
        if path == f'/repos/{REPO}/commits':
            offset = (params['page'] - 1) * params['per_page']
            return self.responses[path][offset:offset + params['per_page']]
        match = re.fullmatch(rf'/repos/{REPO}/pulls/(\d+)', path)
        if match:
            return next(p for p in pulls if p['number'] == int(match.group(1)))
        if path not in self.responses:
            raise RuntimeError(f'unexpected GET {path}')
        return self.responses[path]


def dump(conn):
    return '\n'.join(conn.iterdump())


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = schema.connect(Path(self.tmp.name) / 'ledger.sqlite3')
        self.addCleanup(self.conn.close)

    def populate(self):
        client = FakeClient(fixture('github.json'))
        counts = github.sync(self.conn, client, REPO, NOW)
        # Session and card rows as the T3 and Kanban adapters (follow-up PR) write them.
        store.upsert_session(self.conn, {
            'session_id': 'thr-s1', 'source': 't3', 'provider': 'claude', 'model': 'opus-2',
            'started_at': '2026-11-25T09:51:00Z', 'ended_at': '2026-11-25T11:20:00Z', 'runs': 2,
            'input_tokens': 1000, 'output_tokens': 200, 'cached_input_tokens': 50, 'card_id': 't_1234abcd'},
            [(REPO, 201)], NOW)
        store.upsert_session(self.conn, {
            'session_id': 'thr-s2', 'source': 't3', 'provider': 'codex', 'started_at': '2026-11-26T07:50:00Z',
            'input_tokens': 500, 'output_tokens': 100, 'cost_usd': 0.5}, [(REPO, 202)], NOW)
        store.upsert_card(self.conn, {'board': 'demo', 'card_id': 't_1234abcd', 'status': 'done',
                                      'completed_at': '2026-11-25T13:00:00Z'}, NOW)
        self.conn.commit()
        return client, counts


class SchemaTests(LedgerCase):
    def test_migrations_are_idempotent_and_versioned(self):
        self.assertEqual(self.conn.execute('PRAGMA user_version').fetchone()[0], len(schema.MIGRATIONS))
        self.assertEqual(schema.migrate(self.conn), len(schema.MIGRATIONS))
        tables = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue({'cards', 'sessions', 'prs', 'review_rounds', 'ci_runs', 'deploys', 'outcomes'} <= tables)

    def test_newer_schema_is_refused(self):
        self.conn.execute(f'PRAGMA user_version = {len(schema.MIGRATIONS) + 1}')
        with self.assertRaises(RuntimeError):
            schema.migrate(self.conn)

    def test_db_path_comes_from_env_and_never_the_repository(self):
        with self.assertRaises(ValueError):
            schema.resolve_db_path(str(ROOT / 'automation' / 'ledger' / 'ledger.sqlite3'))
        old = os.environ.pop('NIX_LEDGER_DB', None)
        try:
            with self.assertRaises(ValueError):
                schema.resolve_db_path()
            os.environ['NIX_LEDGER_DB'] = str(Path(self.tmp.name) / 'x.sqlite3')
            self.assertEqual(schema.resolve_db_path().name, 'x.sqlite3')
        finally:
            os.environ.pop('NIX_LEDGER_DB', None)
            if old is not None:
                os.environ['NIX_LEDGER_DB'] = old

    def test_gitignore_excludes_ledger_databases(self):
        result = subprocess.run(['git', 'check-ignore', '-q', 'automation/ledger/ledger.sqlite3'], cwd=ROOT)
        self.assertEqual(result.returncode, 0)


class GitHubParserTests(unittest.TestCase):
    def test_builder_matches_reviewer_aliases(self):
        self.assertEqual(github.builder_of('x\nBuilder: Claude (Opus)\n'), 'claude')
        self.assertEqual(github.builder_of('Builder: codex'), 'codex')
        self.assertEqual(github.builder_of('Builder: claude + agy'), 'antigravity+claude')
        self.assertIsNone(github.builder_of('Built by claude'))
        self.assertEqual(common.provider('claudeAgent'), 'claude')

    def test_revert_detection(self):
        self.assertEqual(github.revert_target('Revert "x"', 'Reverts its-nix/os#201', REPO), 201)
        self.assertEqual(github.revert_target('Revert "feat: thing (#201)"', '', REPO), 201)
        self.assertEqual(github.revert_target('Revert "feat: thing (#201)" (#203)', '', REPO), 201)
        self.assertIsNone(github.revert_target('Revert "x"', 'Reverts other/repo#5', REPO))
        self.assertIsNone(github.revert_target('feat: revert handling (#9)', '', REPO))
        self.assertEqual(github.reverted_shas('This reverts commit ' + '2' * 40 + '.'), ['2' * 40])

    def test_review_rounds_only_count_verdict_titles(self):
        base = {'id': 1, 'name': 'independent-review', 'head_sha': 'a' * 40, 'status': 'completed',
                'external_id': 'v:ordinary:x:repo:its-nix/os:ref:main:pr:7'}
        for title in ('No reviewer available', 'Base moved', 'Head moved', 'Re-review requested',
                      'Not reviewable', 'Founder approval required'):
            ci, review = github.parse_check_run(dict(base, output={'title': title}, conclusion='failure'), REPO)
            self.assertIsNone(review, title)
            self.assertEqual(ci['pr_number'], 7)
        _, review = github.parse_check_run(dict(base, output={'title': 'APPROVE by codex'}, conclusion='failure'), REPO)
        self.assertEqual((review['verdict'], review['reviewer'], review['conclusion']), ('APPROVE', 'codex', 'failure'))
        _, review = github.parse_check_run(dict(base, name='verify', output={'title': 'APPROVE by x'}), REPO)
        self.assertIsNone(review)
        ci, _ = github.parse_check_run(dict(base, external_id='v:ordinary:x:repo:other/r:ref:main:pr:7'), REPO)
        self.assertIsNone(ci['pr_number'])


class GitHubSyncTests(LedgerCase):
    def test_sync_links_prs_reviews_reverts_and_deploys(self):
        client, counts = self.populate()
        self.assertEqual(counts['prs'], 5)  # #150 predates the cursor
        prs = {r['number']: dict(r) for r in self.conn.execute('SELECT * FROM prs')}
        self.assertEqual(prs[201]['builder'], 'claude')
        self.assertEqual(prs[201]['card_id'], 't_1234abcd')
        self.assertEqual(prs[203]['reverts_pr'], 201)
        self.assertEqual(prs[204]['state'], 'open')
        rounds = self.conn.execute('SELECT pr_number, reviewer, verdict FROM review_rounds ORDER BY check_run_id').fetchall()
        self.assertEqual([tuple(r) for r in rounds], [(201, 'codex', 'REQUEST_CHANGES'), (201, 'codex', 'APPROVE'),
                                                      (202, 'claude', 'APPROVE'), (203, 'grok', 'APPROVE')])
        self.assertIsNone(self.conn.execute('SELECT 1 FROM ci_runs WHERE check_run_id = 15').fetchone())
        heads = {r[0] for r in self.conn.execute('SELECT sha FROM pr_heads WHERE number = 201')}
        self.assertEqual(heads, {'a' * 39 + '1', 'a' * 39 + '2'})
        outcomes = {tuple(r) for r in self.conn.execute('SELECT kind, pr_number, source FROM outcomes')}
        # #206 reverts #202 by exact title only; its squash commit on main is not a second revert.
        self.assertEqual(outcomes, {('revert', 201, 'github-revert-pr'), ('revert', 202, 'github-revert-pr'),
                                    ('follow_up_fix', 202, 'github-follow-up')})
        self.assertEqual(store.record_revert_commit(self.conn, REPO, 'e' * 40, '2' * 40, NOW), 0)
        self.assertEqual(store.record_revert_commit(self.conn, REPO, '7' * 40, '2' * 40, NOW), 1)  # a direct revert
        deploys = {r[0]: tuple(r)[1:] for r in self.conn.execute('SELECT deploy_id, state, pr_number FROM deploys')}
        self.assertEqual(deploys, {9001: ('success', 201), 9002: ('failure', 202), 9003: ('success', 203),
                                   9004: ('success', None)})
        self.assertTrue(all(not params.get('method') for _, params in client.calls))

    def test_resync_is_idempotent_and_skips_final_deploys(self):
        self.populate()
        before = dump(self.conn)
        store.set_state(self.conn, f'github:{REPO}:cursor', '2026-11-16T12:00:00Z')
        client = FakeClient(fixture('github.json'))
        github.sync(self.conn, client, REPO, NOW)
        self.assertFalse(any('/statuses' in path for path, _ in client.calls))
        strip = lambda text: '\n'.join(l for l in text.splitlines()
                                      if 'sync_state' not in l and 'sqlite_sequence' not in l)
        self.assertEqual(strip(before), strip(dump(self.conn)))

    def test_rate_limited_runs_resume_without_losing_work(self):
        full = schema.connect(Path(self.tmp.name) / 'full.sqlite3')
        self.addCleanup(full.close)
        github.sync(full, FakeClient(fixture('github.json')), REPO, NOW)
        runs = 0
        while True:  # each run gets only 6 requests, like a nearly exhausted unauthenticated quota
            runs += 1
            counts = github.sync(self.conn, FakeClient(fixture('github.json'), limit=6), REPO, NOW)
            if not counts['partial']:
                break
            self.assertIsNotNone(store.get_state(self.conn, f'github:{REPO}:cursor'))  # progress is kept
            self.assertLess(runs, 20)
        self.assertGreater(runs, 2)
        for table in ('prs', 'review_rounds', 'ci_runs', 'outcomes', 'deploys'):
            query = f'SELECT * FROM {table} ORDER BY 1, 2'
            strip = lambda rows: [tuple(v for k, v in dict(r).items() if k not in ('synced_at', 'id')) for r in rows]
            self.assertEqual(strip(self.conn.execute(query)), strip(full.execute(query)), table)

    def test_same_second_backlog_progresses_with_one_listing_page_per_run(self):
        responses = fixture('github.json')
        pulls = responses[f'/repos/{REPO}/pulls']
        model = next(p for p in pulls if p['number'] == 201)
        for number in range(300, 357):
            pulls.append(dict(model, number=number))
            responses[f'/repos/{REPO}/pulls/{number}/commits'] = []
        for _ in range(8):
            if not github.sync(self.conn, FakeClient(responses), REPO, NOW, max_pages=1)['partial']:
                break
        else:
            self.fail('Fixed one-page budget never cleared the backlog')
        numbers = self.conn.execute('SELECT number FROM prs WHERE number >= 300 ORDER BY number')
        self.assertEqual([row[0] for row in numbers], list(range(300, 357)))

    def test_completed_boundary_scan_restarts_before_an_edited_closed_pr(self):
        responses = fixture('github.json')
        base = f'/repos/{REPO}'
        model = next(p for p in responses[base + '/pulls'] if p['number'] == 201)
        pulls = [dict(model, number=n) for n in range(300, 350)]
        responses[base + '/pulls'] = pulls
        for pr in pulls:
            responses[f'{base}/pulls/{pr["number"]}/commits'] = []
        client = FakeClient(responses)
        self.assertFalse(github.sync(self.conn, client, REPO, NOW)['partial'])
        self.assertIn(2, [params['page'] for path, params in client.calls if path.endswith('/issues')])
        pulls[0].update(title='Edited after terminal page', updated_at=common.iso(NOW))
        next_client = FakeClient(responses)
        self.assertFalse(github.sync(self.conn, next_client, REPO, NOW + timedelta(hours=1))['partial'])
        pages = [params['page'] for path, params in next_client.calls if path.endswith('/issues')]
        self.assertEqual(pages[0], 1)
        self.assertEqual(self.conn.execute('SELECT title FROM prs WHERE number=300').fetchone()[0], pulls[0]['title'])

    def test_distinct_update_times_restart_at_page_one_and_incremental_sync_is_complete(self):
        responses = fixture('github.json')
        pulls = responses[f'/repos/{REPO}/pulls']
        model = next(p for p in pulls if p['number'] == 201)
        def add(number, stamp):
            pulls.append(dict(model, number=number, updated_at=common.iso(stamp)))
            responses[f'/repos/{REPO}/pulls/{number}/commits'] = []

        for index in range(123):
            add(300 + index, NOW - timedelta(hours=2) + timedelta(seconds=index))
        # A legacy page number alone must never be reused with a different timestamp.
        key = f'github:{REPO}:cursor'
        store.set_state(self.conn, key, common.iso(NOW - timedelta(days=14)))
        store.set_state(self.conn, key + ':page', '3')
        seen_queries = []
        for _ in range(5):
            client = FakeClient(responses)
            result = github.sync(self.conn, client, REPO, NOW, max_pages=1)
            seen_queries.extend((p['since'], p['page']) for path, p in client.calls if path.endswith('/issues'))
            if not result['partial']:
                break
        self.assertFalse(result['partial'])
        self.assertGreaterEqual(len(seen_queries), 3)
        self.assertEqual([page for _, page in seen_queries], [1] * len(seen_queries))
        dates = [since for since, _ in seen_queries]
        self.assertEqual(dates, sorted(set(dates)))
        self.assertEqual([r[0] for r in self.conn.execute('SELECT number FROM prs WHERE number >= 300 ORDER BY number')],
                         list(range(300, 423)))
        single_run = schema.connect(Path(self.tmp.name) / 'single-run.sqlite3')
        self.addCleanup(single_run.close)
        single_client = FakeClient(responses)
        self.assertFalse(github.sync(single_run, single_client, REPO, NOW)['partial'])
        queries = [(p['since'], p['page']) for path, p in single_client.calls if path.endswith('/issues')]
        self.assertEqual(queries, seen_queries)
        for table in ('prs', 'review_rounds', 'ci_runs', 'outcomes'):
            query = f'SELECT * FROM {table} ORDER BY 1, 2'
            self.assertEqual(self.conn.execute(query).fetchall(), single_run.execute(query).fetchall())
        add(423, NOW)
        existing = next(p for p in pulls if p['number'] == 301)
        existing.update(title='Edited after the initial sync', updated_at=common.iso(NOW))
        result = github.sync(self.conn, FakeClient(responses), REPO, NOW + timedelta(hours=1))
        self.assertFalse(result['partial'])
        self.assertEqual(self.conn.execute('SELECT title FROM prs WHERE number=301').fetchone()[0], existing['title'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM prs WHERE number >= 300').fetchone()[0], 124)

    def test_commit_cursor_waits_for_every_page(self):
        responses = fixture('github.json')
        responses[f'/repos/{REPO}/commits'] = [{'sha': f'{i:040x}', 'commit': {'message': 'x'}} for i in range(100)]
        responses[f'/repos/{REPO}/commits'].append({
            'sha': '7' * 40, 'commit': {'message': 'This reverts commit ' + '2' * 40,
                                        'committer': {'date': '2026-11-29T06:00:00Z'}}})
        counts = github.sync(self.conn, FakeClient(responses), REPO, NOW, max_pages=1)
        self.assertTrue(counts['partial'])
        self.assertIsNone(store.get_state(self.conn, f'github:{REPO}:commits_cursor'))
        client = FakeClient(responses)
        github.sync(self.conn, client, REPO, NOW, max_pages=1)
        pages = [params['page'] for path, params in client.calls if path == f'/repos/{REPO}/commits']
        self.assertEqual(pages, [2])
        row = self.conn.execute("SELECT pr_number FROM outcomes WHERE source = 'github-revert-commit'").fetchone()
        self.assertEqual(row[0], 202)
        self.assertIsNotNone(store.get_state(self.conn, f'github:{REPO}:commits_cursor'))

    def test_open_prs_are_refetched_for_late_verdicts(self):
        self.populate()
        responses = fixture('github.json')
        late = {'id': 41, 'name': 'independent-review', 'head_sha': 'd' * 39 + '1', 'status': 'completed',
                'conclusion': 'success', 'external_id': f'v:ordinary:x:repo:{REPO}:ref:main:pr:204',
                'output': {'title': 'APPROVE by grok'}, 'completed_at': '2026-11-30T11:00:00Z'}
        responses[f'/repos/{REPO}/commits/{"d" * 39 + "1"}/check-runs'] = {'check_runs': [late]}
        client = FakeClient(responses)
        github.sync(self.conn, client, REPO, NOW)
        self.assertIn((f'/repos/{REPO}/pulls/204', {}), client.calls)
        self.assertEqual(self.conn.execute('SELECT reviewer FROM review_rounds WHERE pr_number = 204').fetchone()[0],
                         'grok')

    def test_rate_limited_open_pr_refresh_eventually_records_every_late_review(self):
        responses = fixture('github.json')
        base = f'/repos/{REPO}'
        pulls = responses[base + '/pulls']
        original = next(p for p in pulls if p['number'] == 204)
        numbers = [204, 301, 302]
        for number in numbers[1:]:
            sha = f'{number:040x}'
            pulls.append(dict(original, number=number, head={'sha': sha}))
            responses[f'{base}/pulls/{number}/commits'] = []
            responses[f'{base}/commits/{sha}/check-runs'] = {'check_runs': []}
        github.sync(self.conn, FakeClient(responses), REPO, NOW)
        for pr in (p for p in pulls if p['number'] in numbers):
            number, sha = pr['number'], pr['head']['sha']
            responses[f'{base}/commits/{sha}/check-runs'] = {'check_runs': [{
                'id': 1000 + number, 'name': 'independent-review', 'head_sha': sha,
                'status': 'completed', 'conclusion': 'success', 'output': {'title': 'APPROVE by grok'},
                'external_id': f'v:ordinary:x:repo:{REPO}:ref:main:pr:{number}'}]}
        for _ in range(5):
            result = github.sync(self.conn, FakeClient(responses, limit=6), REPO, NOW)
            if not result['partial']:
                break
        self.assertFalse(result['partial'])
        rows = self.conn.execute('SELECT pr_number FROM review_rounds WHERE check_run_id >= 1000 ORDER BY pr_number')
        self.assertEqual([row[0] for row in rows], numbers)
        client = FakeClient(responses)
        github.sync(self.conn, client, REPO, NOW)
        self.assertIn((f'{base}/pulls/204', {}), client.calls)

    def test_revert_pr_squash_commit_is_not_a_second_revert(self):
        self.populate()
        rows = self.conn.execute("SELECT source FROM outcomes WHERE kind = 'revert' AND pr_number = 201").fetchall()
        self.assertEqual([r[0] for r in rows], ['github-revert-pr'])

    def test_only_fixes_pr_marks_a_follow_up_defect(self):
        self.assertEqual(github.follow_up_target('Fixes-PR: #202', REPO), 202)
        self.assertIsNone(github.follow_up_target('Follow-up to: #150', REPO))
        self.assertIsNone(github.follow_up_target('Follow-up-to: #150', REPO))


REPORT_KEYS = {'schema_version', 'generated_at', 'window', 'totals', 'merged_prs', 'by_builder', 'by_reviewer',
               'prs', 'sources'}
TOTALS_KEYS = {'prs_opened', 'prs_merged', 'review_rounds', 'ci_runs', 'deploys', 'deploys_failed', 'sessions',
               'cards_completed'}
MERGED_KEYS = {'count', 'time_to_merge_seconds', 'review_rounds_per_pr', 'first_round_approval_rate', 'reverted',
               'revert_rate', 'escaped_defects', 'escaped_defect_rate', 'with_session_data', 'tokens_per_merged_pr',
               'cost_usd_per_merged_pr'}
BUILDER_KEYS = {'builder', 'prs_opened', 'prs_merged', 'median_time_to_merge_seconds', 'mean_review_rounds',
                'first_round_approval_rate', 'reverted', 'escaped_defects', 'escaped_defect_rate', 'sessions',
                'input_tokens', 'output_tokens', 'cost_usd'}
REVIEWER_KEYS = {'reviewer', 'rounds', 'approve', 'request_changes', 'prs_reviewed',
                 'approved_prs_with_escaped_defects'}
PR_KEYS = {'repo', 'number', 'builder', 'state', 'created_at', 'merged_at', 'time_to_merge_seconds', 'review_rounds',
           'verdicts', 'outcomes', 'card_id', 'sessions', 'input_tokens', 'output_tokens', 'cost_usd', 'deployed_at'}


class ReportTests(LedgerCase):
    def report(self):
        return metrics.build(self.conn, common.parse_since('7d', NOW), NOW)

    def test_empty_ledger_reports_nulls_not_zeros(self):
        report = self.report()
        self.assertEqual(set(report), REPORT_KEYS)
        self.assertEqual(set(report['totals']), TOTALS_KEYS)
        self.assertEqual(set(report['merged_prs']), MERGED_KEYS)
        self.assertIsNone(report['merged_prs']['revert_rate'])
        self.assertIsNone(report['merged_prs']['time_to_merge_seconds']['median'])
        self.assertIsNone(report['merged_prs']['tokens_per_merged_pr'])
        self.assertEqual(report['window'], {'since': '2026-11-23T12:00:00Z', 'until': '2026-11-30T12:00:00Z'})

    def test_metrics_on_fixture(self):
        self.populate()
        report = self.report()
        self.assertEqual(set(report), REPORT_KEYS)
        merged = report['merged_prs']
        self.assertEqual(set(merged), MERGED_KEYS)
        self.assertEqual(merged['count'], 4)
        self.assertEqual(merged['time_to_merge_seconds'], {'median': 3600.0, 'p90': 14400, 'mean': 5850.0})
        self.assertEqual(merged['review_rounds_per_pr'], {'median': 1.0, 'mean': 1.0, 'max': 2})
        self.assertEqual(merged['first_round_approval_rate'], 0.6667)
        self.assertEqual((merged['reverted'], merged['revert_rate']), (2, 0.5))
        self.assertEqual((merged['escaped_defects'], merged['escaped_defect_rate']), (2, 0.5))
        self.assertEqual(merged['tokens_per_merged_pr'], {'input': 750.0, 'output': 150.0})
        self.assertEqual(merged['cost_usd_per_merged_pr'], 0.5)
        self.assertEqual(report['totals'], {'prs_opened': 5, 'prs_merged': 4, 'review_rounds': 4, 'ci_runs': 6,
                                            'deploys': 4, 'deploys_failed': 1, 'sessions': 2, 'cards_completed': 1})
        builders = {b['builder']: b for b in report['by_builder']}
        self.assertEqual(set(builders['claude']), BUILDER_KEYS)
        self.assertEqual((builders['claude']['prs_opened'], builders['claude']['prs_merged']), (3, 2))
        self.assertEqual(builders['codex']['escaped_defects'], 1)
        reviewers = {r['reviewer']: r for r in report['by_reviewer']}
        self.assertEqual(set(reviewers['codex']), REVIEWER_KEYS)
        self.assertEqual((reviewers['codex']['rounds'], reviewers['codex']['request_changes']), (2, 1))
        self.assertEqual(reviewers['codex']['approved_prs_with_escaped_defects'], 1)
        self.assertEqual(reviewers['grok']['approved_prs_with_escaped_defects'], 0)
        prs = {p['number']: p for p in report['prs']}
        self.assertEqual(set(prs[201]), PR_KEYS)
        # A later successful deploy of #203 does not turn #202's failed deployment into a success.
        self.assertEqual({n: prs[n]['deployed_at'] for n in (201, 202, 203, 206)},
                         {201: '2026-11-25T14:09:00Z', 202: None, 203: '2026-11-27T08:45:00Z', 206: None})
        self.assertEqual((prs[201]['sessions'], prs[201]['input_tokens']), (1, 1000))
        self.assertEqual([o['kind'] for o in prs[202]['outcomes']], ['follow_up_fix', 'revert'])  # by time

    def test_no_content_reaches_the_ledger_or_report(self):
        self.populate()
        self.assertNotIn(SENTINEL, dump(self.conn))
        self.assertNotIn(SENTINEL, json.dumps(self.report()))

    def test_manual_incident_counts_as_escaped(self):
        self.populate()
        self.assertEqual(store.add_outcome(self.conn, 'incident', REPO, 203, 'manual', 'inc-1', NOW), 1)
        self.assertEqual(store.add_outcome(self.conn, 'incident', REPO, 203, 'manual', 'inc-1', NOW), 0)
        with self.assertRaises(ValueError):
            store.add_outcome(self.conn, 'bug', REPO, 203, 'manual', 'x')
        self.assertEqual(self.report()['merged_prs']['escaped_defects'], 3)


class CliTests(unittest.TestCase):
    def run_cli(self, *argv, env=None):
        # Same form as the host unit: WorkingDirectory=<release>, python3 -B -m automation.ledger.
        return subprocess.run([sys.executable, '-B', '-m', 'automation.ledger', *argv], cwd=ROOT,
                              capture_output=True, text=True, env=dict(os.environ, **(env or {})), timeout=60)

    def test_report_json_from_the_module_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / 'ledger.sqlite3')
            out = self.run_cli('report', '--since', '7d', '--json', env={'NIX_LEDGER_DB': db})
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(set(json.loads(out.stdout)), REPORT_KEYS)
            added = self.run_cli('--db', db, 'outcome', 'add', '--kind', 'incident', '--pr', '5', '--ref', 'inc-9')
            self.assertEqual(added.stdout.strip(), 'recorded')

    def test_refuses_a_database_inside_the_repository(self):
        out = self.run_cli('--db', str(ROOT / 'ledger.sqlite3'), 'migrate')
        self.assertEqual(out.returncode, 2)
        self.assertFalse((ROOT / 'ledger.sqlite3').exists())

    def test_collect_records_source_status_and_keeps_going(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = schema.connect(Path(tmp) / 'l.sqlite3')
            env = {'NIX_LEDGER_REPOS': 'not a repo,its-nix/os'}
            original = github.Client
            github.Client = lambda token=None: FakeClient(fixture('github.json'))
            try:
                self.assertFalse(cli.collect(conn, env, NOW))
            finally:
                github.Client = original
            self.assertEqual(json.loads(store.get_state(conn, 'status:github:not a repo'))['status'], 'error')
            status = json.loads(store.get_state(conn, 'status:github:its-nix/os'))
            self.assertEqual((status['status'], status['counts']['prs']), ('ok', 5))
            self.assertEqual(set(metrics.build(conn, NOW, NOW)['sources']), {'github:not a repo', 'github:its-nix/os'})
            conn.close()

    def test_host_units_ship_disabled_and_read_only(self):
        service = (ROOT / 'automation/ledger/nixos-ledger.service').read_text()
        self.assertIn('WorkingDirectory=/opt/nix-clean-source', service)
        self.assertIn('-m automation.ledger collect', service)
        self.assertIn('ReadOnlyPaths=/srv/nix-clean', service)
        self.assertIn('StateDirectory=nix-ledger', service)
        deploy = (ROOT / 'scripts/deploy-os.py').read_text()
        self.assertNotIn('nixos-ledger', deploy)  # never installed or enabled by deployment


if __name__ == '__main__':
    unittest.main()
