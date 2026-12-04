import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

from automation.control import contracts, normalize, render, sources
from automation.control.__main__ import from_fixtures, main

RAW = Path(__file__).parent / 'fixtures' / 'control' / 'raw'
NOW = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def raw(name):
    return json.loads((RAW / f'{name}.json').read_text())


def snapshot():
    return normalize.build_snapshot(from_fixtures(RAW, NOW), NOW)


class TextTests(unittest.TestCase):
    def test_clean_text_strips_controls_bidi_and_newlines_and_truncates(self):
        self.assertEqual(normalize.clean_text('a\u202eb\x00c\nd\te'), 'abc d e')
        self.assertEqual(len(normalize.clean_text('x' * 500)), normalize.TEXT_LIMIT)
        self.assertIsNone(normalize.clean_text(42))
        self.assertIsNone(normalize.clean_text(' \n '))


class ApprovalTests(unittest.TestCase):
    def test_pending_only_revenue_first_then_oldest(self):
        section = normalize.approvals(raw('approvals'), NOW)
        self.assertEqual(section['status'], 'available')
        self.assertEqual([i['action_id'] for i in section['items']], ['older-revenue', 'new-revenue', 'old-normal'])
        self.assertFalse(section['items'][1]['delivered'])

    def test_private_receipt_fields_never_leave_the_normalizer(self):
        text = json.dumps(normalize.approvals(raw('approvals'), NOW))
        for private in ('SECRET PREVIEW', 'private email', 'lead record', 'preview', 'effect', 'target', 'cost'):
            self.assertNotIn(private, text)

    def test_invalid_receipts_make_the_section_partial(self):
        section = normalize.approvals({'receipts': [{'status': 'awaiting-founder'}, 'junk'], 'invalid': 0}, NOW)
        self.assertEqual((section['status'], section['invalid_count'], section['items']), ('partial', 2, []))
        self.assertEqual(normalize.approvals({'nope': 1}, NOW)['status'], 'unavailable')


class GithubTests(unittest.TestCase):
    def test_review_state_per_reviewer_title(self):
        section = normalize.github(raw('github'))
        states = {pr['number']: pr['review_state'] for pr in section['prs']}
        self.assertEqual(states, {201: 'green_awaiting_merge', 202: 'changes_requested', 203: 'waiting',
                                  204: 'founder_approval', 205: 'failing', 206: 'draft'})

    def test_latest_check_run_wins_and_summary_is_dropped(self):
        pr = normalize.github(raw('github'))['prs'][0]
        review = next(c for c in pr['checks'] if c['name'] == 'independent-review')
        self.assertEqual(review['title'], 'APPROVE by codex')
        self.assertNotIn('summary', json.dumps(pr))

    def test_transient_titles_wait_and_terminal_failures_fail(self):
        def state(title, conclusion='failure'):
            checks = {'verify': {'status': 'completed', 'conclusion': 'success'},
                      'independent-review': {'status': 'completed', 'conclusion': conclusion, 'title': title}}
            return normalize.review_state(False, None, checks)
        self.assertEqual(normalize.review_state(False, None, {'verify': {'status': 'completed', 'conclusion': 'success'}}),
                         'green_awaiting_merge')
        for title in ('No reviewer available', 'Base moved', 'Head moved', 'Re-review requested'):
            self.assertEqual(state(title), 'waiting', title)
        self.assertEqual(state('Not reviewable'), 'failing')
        self.assertEqual(normalize.review_state(False, 'CHANGES_REQUESTED', {}), 'changes_requested')
        self.assertEqual(normalize.review_state(False, None, {}), 'waiting')

    def test_unreachable_repo_is_partial_not_fatal(self):
        section = normalize.github(raw('github'))
        self.assertEqual(section['status'], 'partial')
        other = next(r for r in section['repos'] if r['repo'] == 'its-nix/other')
        self.assertEqual((other['status'], other['reason']), ('unavailable', 'command failed'))
        self.assertEqual(normalize.github({'repos': {}})['status'], 'unavailable')


class KanbanTests(unittest.TestCase):
    def test_buckets_counts_and_unavailable_board(self):
        section = normalize.kanban(raw('kanban'))
        self.assertEqual(section['status'], 'partial')
        boards = {b['board']: b for b in section['boards']}
        self.assertNotIn('old', boards)
        self.assertEqual(boards['busy']['reason'], 'wal_active')
        self.assertEqual(boards['demo']['counts'], {'blocked': 1, 'ready': 1, 'running': 1, 'todo': 1})
        self.assertEqual(sorted(c['bucket'] for c in section['cards']), ['blocked', 'ready', 'running'])

    def test_card_titles_are_single_line_and_bodies_dropped(self):
        section = normalize.kanban(raw('kanban'))
        blocked = next(c for c in section['cards'] if c['bucket'] == 'blocked')
        self.assertEqual(blocked['title'], 'Waiting on <b>pricing</b> decision second line')
        self.assertEqual(blocked['updated_at'], '2025-11-29T08:00:00+00:00')
        self.assertNotIn('PRIVATE CARD BODY', json.dumps(section))


class CronTests(unittest.TestCase):
    def test_jobs_enabled_state_and_no_error_text(self):
        section = normalize.cron(raw('cron'))
        jobs = {j['name']: j for j in section['jobs']}
        self.assertTrue(jobs['company-health']['enabled'])
        self.assertFalse(jobs['demo-outcome']['enabled'])
        self.assertEqual(jobs['company-health']['next_run_at'], '2026-11-30T12:00:00+00:00')
        self.assertIsNone(jobs['daily-digest']['last_status'])
        self.assertNotIn('abc123', json.dumps(section))
        self.assertNotIn('example.invalid', json.dumps(section))

    def test_malformed_store_is_partial(self):
        self.assertEqual(normalize.cron({'profiles': {'default': {'error': 'invalid JSON'}}})['status'], 'partial')


class MonitoringTests(unittest.TestCase):
    def test_incidents_from_health_snapshot(self):
        section = normalize.monitoring(raw('monitoring'), NOW)
        summaries = [i['summary'] for i in section['incidents']]
        self.assertEqual(section['health'], 'critical')
        self.assertIn('Last recovery capture attempt failed', summaries)
        self.assertIn('Container reviewer is exited', summaries)
        self.assertIn('Builder token expires on 2026-12-05', summaries)
        self.assertTrue(any(s.startswith('Reviewer codex is cooling down') for s in summaries))
        self.assertFalse(any('twenty-db' in s or 'hermes' in s for s in summaries))

    def test_stale_or_missing_snapshot(self):
        stale = normalize.monitoring({'health': {'observed_at': '2026-11-29T00:00:00+00:00'}}, NOW)
        self.assertEqual((stale['health'], stale['incidents'][0]['summary']),
                         ('degraded', 'Health snapshot is stale or undated'))
        self.assertEqual(normalize.monitoring({}, NOW)['status'], 'unavailable')


class ContractTests(unittest.TestCase):
    def test_fixtures_satisfy_the_contracts(self):
        self.assertEqual(len(contracts.validate_event_queue(raw('events'))), 3)
        self.assertEqual(len(contracts.validate_ledger_report(raw('ledger'))), 3)

    def test_mismatched_contract_is_unavailable_not_a_crash(self):
        for bad in (None, [], {'schema_version': 2, 'queue': []}, {'schema_version': 1},
                    {'schema_version': 1, 'queue': [{'id': 'x'}]},
                    {'schema_version': 1, 'queue': [dict(raw('events')['queue'][0], status='weird')]}):
            section = normalize.events(bad)
            self.assertEqual(section['status'], 'unavailable')
            self.assertTrue(section['reason'].startswith('contract mismatch'))
        bad_pr = {'schema_version': 1, 'sessions': [{'id': 's', 'state': 'running', 'started_at': 'x', 'pr': 'oops'}]}
        self.assertEqual(normalize.ledger(bad_pr)['status'], 'unavailable')

    def test_events_and_ledger_normalize(self):
        events = normalize.events(raw('events'))
        self.assertEqual(events['counts'], {'dead_letter': 1, 'pending': 1, 'routed': 1})
        self.assertEqual([e['id'] for e in events['items']], ['ev-2', 'ev-1'])
        ledger = normalize.ledger(raw('ledger'))
        self.assertEqual(ledger['sessions'][0]['pr_url'], 'https://github.com/its-nix/os/pull/201')


class ViewTests(unittest.TestCase):
    def test_views_merge_sources(self):
        views = snapshot()['views']
        self.assertEqual([n.get('action_id') or n.get('number') for n in views['needs_founder']],
                         ['older-revenue', 'new-revenue', 'old-normal', 204])
        self.assertEqual([c['id'] for c in views['blocked_cards']], ['t_blocked'])
        self.assertEqual({s['source'] for s in views['running_sessions']}, {'ledger', 'kanban'})
        self.assertEqual([e['id'] for e in views['incoming_events']], ['ev-1'])
        self.assertEqual(views['incidents'][0]['severity'], 'high')
        sources_seen = {i['source'] for i in views['incidents']}
        self.assertEqual(sources_seen, {'monitoring', 'cron', 'events', 'ledger'})
        self.assertEqual(len(views['prs_by_state']['green_awaiting_merge']), 1)

    def test_every_missing_source_is_unavailable(self):
        snap = normalize.build_snapshot({}, NOW)
        self.assertEqual(set(snap['sections']), set(normalize.SECTION_NAMES))
        self.assertTrue(all(s['status'] == 'unavailable' for s in snap['sections'].values()))
        self.assertEqual(snap['views']['needs_founder'], [])
        page = render.render(snap)
        self.assertIn('approvals unavailable: source not configured', page)


class RenderTests(unittest.TestCase):
    def test_untrusted_titles_are_escaped(self):
        page = render.render(snapshot())
        self.assertNotIn('<script>', page)
        self.assertNotIn('<b>pricing', page)
        self.assertNotIn('" onmouseover', page.replace('&quot; onmouseover', ''))
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt; &quot;onmouseover=x', page)
        self.assertIn('Waiting on &lt;b&gt;pricing&lt;/b&gt;', page)

    def test_only_github_pull_links_become_hrefs(self):
        self.assertEqual(render.link('javascript:alert(1)', 'x'), 'x')
        self.assertEqual(render.link('https://github.com.evil/a/b/pull/1', 'x'), 'x')
        self.assertEqual(render.link('https://github.com/a/b/pull/1"><x', 'y'), 'y')
        self.assertIn('href="https://github.com/its-nix/os/pull/201"', render.render(snapshot()))

    def test_page_is_self_contained_responsive_and_themed(self):
        page = render.render(snapshot())
        self.assertIn("default-src 'none'", page)
        self.assertIn('name="viewport"', page)
        self.assertIn('prefers-color-scheme:dark', page)
        self.assertNotIn('<script', page)
        self.assertNotIn('src=', page.replace("default-src", '').replace('style-src', ''))
        for heading in ('Needs founder', 'Blocked cards', 'Changes requested', 'Green, awaiting merge',
                        'Waiting for checks or review', 'Running sessions', 'Recent incidents', 'Schedule',
                        'Incoming events'):
            self.assertIn(heading, page)
        self.assertLess(page.index('older-revenue'), page.index('old-normal'))
        self.assertIn('its-nix/other unavailable: command failed', page)

    def test_unavailable_section_is_labelled_not_empty(self):
        sections = from_fixtures(RAW, NOW)
        sections['kanban'] = normalize.unavailable('wal_active')
        page = render.render(normalize.build_snapshot(sections, NOW))
        self.assertIn('kanban unavailable: wal_active', page)
        self.assertNotIn('No blocked cards.', page)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, data):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return path

    def board(self, slug, rows, columns=('id', 'title', 'status', 'assignee', 'created_at')):
        directory = self.home / 'kanban' / 'boards' / slug
        directory.mkdir(parents=True)
        (directory / 'board.json').write_text(json.dumps({'name': slug.title()}))
        db = sqlite3.connect(directory / 'kanban.db')
        db.execute(f'CREATE TABLE tasks ({", ".join(columns)})')
        db.executemany(f'INSERT INTO tasks VALUES ({",".join("?" * len(columns))})', rows)
        db.commit()
        db.close()
        return directory

    def test_kanban_reads_open_tasks_immutably(self):
        directory = self.board('demo', [('t1', 'Blocked', 'blocked', 'demo', 1764403200),
                                        ('t2', 'Done', 'done', 'demo', 1764403200)])
        before = sorted(p.name for p in directory.iterdir())
        result = sources.read_kanban(self.home)
        self.assertEqual(sorted(p.name for p in directory.iterdir()), before)
        board = result['boards'][0]
        self.assertEqual([t['id'] for t in board['tasks']], ['t1'])
        self.assertFalse(board['truncated'])

    def test_kanban_refuses_active_wal_and_missing_title_column(self):
        busy = self.board('busy', [('t1', 'blocked')], columns=('id', 'status'))
        (busy / 'kanban.db-wal').write_bytes(b'x')
        self.board('lean', [('t2', 'running')], columns=('id', 'status'))
        boards = {b['slug']: b for b in sources.read_kanban(self.home)['boards']}
        self.assertEqual(boards['busy']['error'], 'wal_active')
        self.assertEqual(normalize.kanban({'boards': [boards['lean']]})['cards'][0]['title'], 't2')

    def test_symlinked_receipt_is_refused(self):
        outside = Path(self.tmp.name) / 'outside.json'
        outside.write_text(json.dumps({'action_id': 'leak', 'status': 'awaiting-founder'}))
        actions = self.home / 'ventures' / 'demo' / 'actions'
        actions.mkdir(parents=True)
        (actions / 'leak.json').symlink_to(outside)
        self.write('ventures/demo/actions/ok.json', {'action_id': 'ok', 'status': 'awaiting-founder'})
        result = sources.read_approvals(self.home)
        self.assertEqual(([r['action_id'] for r in result['receipts']], result['invalid']), (['ok'], 1))

    def test_collect_survives_every_missing_source(self):
        sections = sources.collect({'hermes_home': str(self.home / 'absent'), 'github': {'repos': ['its-nix/os'],
                                    'gh': str(self.home / 'no-gh')}, 'events': {'module': 'automation.not_here'},
                                    'ledger': {'file': str(self.home / 'missing.json')}}, NOW)
        self.assertEqual(set(sections), set(normalize.SECTION_NAMES))
        self.assertEqual(sections['github']['status'], 'partial')
        self.assertEqual(sections['events']['reason'], 'not installed')
        self.assertEqual(sections['ledger']['reason'], 'file missing')
        for name in ('approvals', 'kanban', 'cron', 'monitoring'):
            self.assertEqual(sections[name]['status'], 'unavailable', name)

    def test_live_adapter_failures_explain_partial_views(self):
        busy = self.board('busy', [('t1', 'Hidden', 'blocked', 'demo', 1764403200)])
        (busy / 'kanban.db-wal').write_bytes(b'x')
        invalid = self.write('ventures/demo/actions/invalid.json', {})
        invalid.write_text('{')
        config = {'hermes_home': str(self.home), 'github': {'gh': str(self.home / 'no-gh'),
                                                            'repos': ['its-nix/os']}}
        def page():
            return render.render(normalize.build_snapshot(sources.collect(config, NOW), NOW))
        result = page()
        for name, detail in [('kanban', 'wal_active'), ('approvals', 'invalid JSON'), ('github', 'no-gh not installed')]:
            self.assertIn(f'{name} partial: {detail}', result)
        for empty in ['Nothing waiting on the founder.', 'No blocked cards.', 'No ready cards.', '>None.<']:
            self.assertNotIn(empty, result)
        self.board('healthy', [('t2', 'Visible blocked card', 'blocked', 'demo', 1764403200)])
        self.write('ventures/demo/actions/good.json', {'action_id': 'action-good', 'status': 'awaiting-founder'})
        result = page()
        for text in ('Visible blocked card', 'action-good', 'wal_active', 'invalid JSON'):
            self.assertIn(text, result)

    def test_collect_reads_a_full_home(self):
        self.write('ventures/demo/actions/a.json', {'action_id': 'a', 'status': 'awaiting-founder',
                                                    'requested_at': '2026-11-30T09:00:00+00:00'})
        self.write('cron/jobs.json', {'jobs': [{'id': 'j', 'name': 'health', 'schedule': {'expr': '0 * * * *'}}]})
        self.write('profiles/demo/cron/jobs.json', [{'id': 'k', 'name': 'outcome'}])
        self.write('nix/health.json', {'observed_at': NOW.isoformat()})
        self.board('demo', [('t1', 'Blocked', 'blocked', 'demo', 1764403200)])
        sections = sources.collect({'hermes_home': str(self.home)}, NOW)
        self.assertEqual(sections['approvals']['items'][0]['action_id'], 'a')
        self.assertEqual({j['profile'] for j in sections['cron']['jobs']}, {'default', 'demo'})
        self.assertEqual(sections['monitoring']['health'], 'ok')
        self.assertEqual(sections['kanban']['cards'][0]['title'], 'Blocked')

    def test_github_adapter_uses_read_only_commands(self):
        calls = []

        def fake(argv, cwd=None):
            calls.append(argv)
            if argv[1] == 'pr':
                return json.dumps([{'number': 7, 'title': 't', 'headRefOid': 'a' * 40}])
            return json.dumps({'check_runs': [{'id': 1, 'name': 'verify', 'status': 'completed',
                                               'conclusion': 'success'}]})
        result = sources.read_github(['its-nix/os', 'not a repo'], run=fake)
        self.assertEqual(list(result['repos']), ['its-nix/os'])
        self.assertEqual(calls[0][:3], ['gh', 'pr', 'list'])
        self.assertEqual(calls[1][1:4], ['api', '--method', 'GET'])
        self.assertIn('filter=latest', calls[1][-1])

    def test_contract_module_runs_only_when_present(self):
        root = self.home / 'repo'
        (root / 'automation' / 'ledger').mkdir(parents=True)
        (root / 'automation' / 'ledger' / '__main__.py').write_text(
            'import json, sys\nprint(json.dumps({"schema_version": 1, "generated_at": "x", "sessions": [],'
            ' "argv": sys.argv[1:]}))\n')
        out = sources.read_contract({'module': 'automation.ledger', 'argv': ['report', '--json']}, root=root)
        self.assertEqual(out['argv'], ['report', '--json'])
        with self.assertRaises(sources.SourceUnavailable):
            sources.read_contract({'module': 'automation.events'}, root=root)


class CliTests(unittest.TestCase):
    def test_writes_snapshot_and_page(self):
        with tempfile.TemporaryDirectory() as out:
            self.assertEqual(main(['--fixtures', str(RAW), '--out', out, '--now', NOW.isoformat()]), 0)
            snap = json.loads((Path(out) / 'snapshot.json').read_text())
            self.assertEqual(snap['schema_version'], 1)
            self.assertIn('Factory control plane', (Path(out) / 'index.html').read_text())
            self.assertEqual(sorted(p.name for p in Path(out).iterdir()), ['index.html', 'snapshot.json'])

    def test_print_mode(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            main(['--fixtures', str(RAW), '--now', NOW.isoformat()])
        self.assertEqual(json.loads(buffer.getvalue())['generated_at'], NOW.isoformat())


class JobDefinitionTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_job_ships_disabled(self):
        unit = (self.ROOT / 'automation/control/systemd/nixos-control-plane.service').read_text()
        self.assertIn("test -f /etc/nixos/control-plane.json || exit 0", unit)
        self.assertIn('ReadWritePaths=/srv/nix-clean/control\n', unit)
        self.assertNotIn('/srv/nix-clean/hermes', unit.split('ReadWritePaths=')[1])
        # Deployment never installs or enables it; activation is a separate operator step.
        self.assertNotIn('nixos-control-plane', (self.ROOT / 'scripts/deploy-os.py').read_text())

    def test_example_config_has_every_source(self):
        config = json.loads((self.ROOT / 'automation/control/control.example.json').read_text())
        self.assertEqual(set(config), {'hermes_home', 'github', 'events', 'ledger'})


if __name__ == '__main__':
    unittest.main()
