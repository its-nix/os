import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('health', ROOT / 'skills/company-ops/scripts/health.py')
health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(health)
NOW = datetime(2026, 11, 24, 8, tzinfo=timezone.utc)
SCRIPTS = ROOT / 'skills/company-ops/scripts'


class DigestTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name)
        self.manifest = {'id': 'demo', 'board': 'demo', 'lifecycle': 'operating',
                         'integrations': {'crm': {'enabled': False}}, 'outcome_metrics': {'revenue': 0}}
        self.write('ventures/demo/manifest.json', self.manifest)

    def write(self, relative, data):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def run_digest(self, now=NOW, *args, script=SCRIPTS / 'digest.py', **env):
        defaults = dict(os.environ, HERMES_HOME=str(self.home), HERMES_BIN='/missing-hermes',
                        TWENTY_API_KEY='unused-fixture-key')
        return subprocess.run([sys.executable, str(script), '--at', now.isoformat(), *args],
                              env={**defaults, **env}, capture_output=True, text=True)

    def test_scorecard_tracks_previous_value_and_distinguishes_zero_from_unknown(self):
        first = self.run_digest()
        self.assertEqual(0, first.returncode, first.stderr)
        self.assertIn('| Revenue | 0 | unavailable | unavailable |', first.stdout)
        self.assertIn('| Paying customers | unavailable | unavailable | unavailable |', first.stdout)
        self.assertIn('| Blocked cards | unavailable | unavailable | unavailable |', first.stdout)
        self.assertLess(first.stdout.index('| Revenue'), first.stdout.index('| Blocked cards'))
        self.assertIn('CRM disabled', first.stdout)
        self.manifest['outcome_metrics']['revenue'] = 12
        self.write('ventures/demo/manifest.json', self.manifest)
        second = self.run_digest(NOW + timedelta(days=1), '--preview')
        self.assertEqual(0, second.returncode, second.stderr)
        self.assertIn('| Revenue | 12 | 0 | +12 |', second.stdout)
        self.assertEqual(second.stdout, self.run_digest(NOW + timedelta(days=1), '--preview').stdout)

    def test_installed_digest_uses_venture_credentials_and_renders_crm(self):
        self.manifest.update(lead_profile='demo', integrations={'crm': {'enabled': True}})
        self.write('ventures/demo/manifest.json', self.manifest)
        installed = self.home / 'scripts/nix-os'
        installed.mkdir(parents=True)
        for name in ('digest.py', 'health.py'):
            shutil.copyfile(SCRIPTS / name, installed / name)
        shutil.copyfile(ROOT / 'skills/crm-lead-ops/scripts/crm.py', installed / 'crm.py')
        profile = self.home / 'profiles/demo'
        profile.mkdir(parents=True)
        settings = profile / '.env'
        settings.write_text('TWENTY_API_KEY=\n')
        script = installed / 'digest.py'
        result = self.run_digest(NOW, '--preview', script=script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('CRM unavailable', result.stdout)

        requests = []

        class Endpoint(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.headers.get('Authorization'))
                obj = self.path.split('?', 1)[0].rsplit('/', 1)[-1]
                rows = ([{'id': 'one', 'stage': 'SCREENING', 'createdAt': (NOW - timedelta(hours=1)).isoformat()}]
                        if obj == 'opportunities' else [])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({'data': {obj: rows}}).encode())

            def log_message(self, *args):
                pass

        with HTTPServer(('127.0.0.1', 0), Endpoint) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                settings.write_text(f'TWENTY_URL=http://127.0.0.1:{server.server_port}\nTWENTY_API_KEY="profile-key"\n')
                result = self.run_digest(NOW, '--preview', script=script)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(requests), {'Bearer profile-key'})
        for expected in ('| New leads | 1 |', '| Qualified leads | 1 |', 'CRM stages · NEW 0, SCREENING 1'):
            self.assertIn(expected, result.stdout)
        self.assertNotIn('profile-key', result.stdout + result.stderr)

    def test_oldest_revenue_decision_first_with_receipt_timings(self):
        for action, hours, revenue, extra in (
            ('routine', 48, False, {}), ('recent-sale', 2, True, {}),
            ('avery-chen-proposal', 30, True, {'todoist_task': 'avery-chen'}), ('sent', 6, True, {
                'status': 'closed', 'outcome': 'executed', 'recorded_at': '2026-11-24T06:00:00Z',
                'lead_received_at': '2026-11-24T01:00:00Z', 'draft_ready_at': '2026-11-24T01:30:00Z',
                'founder_sent_at': '2026-11-24T03:00:00Z'}),
        ):
            self.write(f'ventures/demo/actions/{action}.json', {
                'action_id': action, 'status': 'awaiting-founder', 'requested_at': (NOW - timedelta(hours=hours)).isoformat(),
                'revenue_blocking': revenue, 'preview': 'private fixture preview', **extra})
        text = self.run_digest().stdout
        pending = [line for line in text.splitlines() if line.startswith('- demo ·')]
        self.assertEqual(pending, [
            '- demo · 30 h · revenue blocker · founder to decide',
            '- demo · 2 h · revenue blocker · founder to decide',
            '- demo · 48 h · founder to decide',
        ])
        self.assertNotIn('avery-chen', text)
        self.assertIn('30 h', text)
        self.assertIn('| Executed approvals | 1 |', text)
        self.assertIn('| Lead received → draft ready (min) | 30 |', text)
        self.assertIn('| Draft ready → founder sent (min) | 90 |', text)
        self.assertNotIn('private fixture preview', text)

    def test_only_matching_queue_record_supplies_task_reference(self):
        spec = importlib.util.spec_from_file_location('digest', SCRIPTS / 'digest.py')
        digest = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'health': health}):
            spec.loader.exec_module(digest)
        key = 'a' * 32
        row = {'action_id': 'sale', 'status_key': key, 'todoist_task': 'legacy-name'}
        record = {'status': 'open', 'action_id': 'sale', 'venture': 'demo'}
        with patch.object(digest, 'QUEUE', self.home):
            for fields, expected in (({}, None), ({'todoist_task': '12345'}, '12345'),
                                     ({'venture': 'other', 'todoist_task': '12345'}, None)):
                self.write(f'{key}.json', {**record, **fields})
                self.assertEqual(digest.receipt_status(row, 'demo')[1], expected)

    def test_missing_and_empty_receipt_directories_are_distinct(self):
        missing = self.run_digest(NOW, '--preview')
        (self.home / 'ventures/demo/actions').mkdir()
        empty = self.run_digest(NOW, '--preview')
        for metric in ('Pending decisions', 'Requested approvals', 'Executed approvals', 'Declined approvals'):
            self.assertIn(f'| {metric} | unavailable |', missing.stdout)
            self.assertIn(f'| {metric} | 0 |', empty.stdout)

    def test_existing_cron_migrates_without_recreating_or_rescheduling(self):
        self.write('cron/jobs.json', {'jobs': [{'id': 'existing', 'name': 'nix-founder-digest', 'no_agent': False},
                                               {'name': 'nix-company-health'}, {'name': 'nix-improvement'}]})
        spec = importlib.util.spec_from_file_location('setup_loops', SCRIPTS / 'setup_loops.py')
        setup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup)
        with patch.dict(os.environ, {'HERMES_HOME': str(self.home), 'HERMES_BIN': 'hermes'}), \
                patch.object(setup.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(0, setup.main(['--reconcile']))
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(['hermes', '-p', 'default', 'cron', 'edit', 'existing'], command[:6])
        self.assertIn('--no-agent', command)
        self.assertNotIn('--schedule', command)

    def test_native_board_health_and_optional_github_counts(self):
        self.manifest['integrations']['github_repo'] = 'fixture/sample'
        self.write('ventures/demo/manifest.json', self.manifest)
        self.write('ventures/other/manifest.json', {'id': 'other', 'board': 'other', 'lifecycle': 'retired'})
        self.write('nix/health.json', {'backup_last_success': (NOW - timedelta(days=2)).isoformat(),
                                      'deployed_at': (NOW - timedelta(hours=1)).isoformat(),
                                      'deployed_revision': 'a' * 40, 'deploy_attempt_status': 'failed'})
        cli = self.home / 'hermes'
        board = [{'status': 'blocked'}, {'status': 'done'}, {'status': 'in_progress',
                 'started_at': (NOW - timedelta(hours=25)).timestamp()},
                 {'status': 'running', 'started_at': (NOW - timedelta(hours=30)).timestamp()},  # live Hermes state
                 {'status': 'running', 'started_at': 0}]  # unset start is not stalled
        cli.write_text(f'#!/bin/sh\ncase "$5" in\n demo) printf "%s\\n" \'{json.dumps(board)}\';;\n'
                       ' other) printf "[]\\n";;\n *) exit 2;;\nesac\n')
        gh = self.home / 'gh'
        gh.write_text('#!/bin/sh\nprintf \'[{"number":2,"mergedAt":"2026-11-24T00:00:00Z"}]\\n\'\n')
        for executable in (cli, gh):
            executable.chmod(0o755)
        result = self.run_digest(HERMES_BIN=str(cli), PATH=f'{self.home}{os.pathsep}{os.environ["PATH"]}')
        self.assertEqual(0, result.returncode, result.stderr)
        for line in ('| Blocked cards | 1 |', '| Stalled cards | 2 |', '| Done cards | 1 |',
                     '| Blocked cards | 0 |', '| Health incidents | 2 |', '| Merged PRs | 1 |',
                     '## other · retired', 'Last verified deployed revision · aaaaaaaaaaaa'):
            self.assertIn(line, result.stdout)


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.home = Path(self.td.name)
        (self.home / 'nix').mkdir()

    def tearDown(self):
        self.td.cleanup()

    def status(self, backup_hours=4, deploy_hours=3, attempt='healthy'):
        (self.home / 'nix/health.json').write_text(json.dumps({
            'backup_last_success': (NOW - timedelta(hours=backup_hours)).isoformat(),
            'backup_last_attempt_status': 'published',
            'deployed_at': (NOW - timedelta(hours=deploy_hours)).isoformat(), 'deploy_attempt_status': attempt}))

    def run_check(self, **kw):
        kw.setdefault('kanban', lambda board: [])
        kw.setdefault('t3_ok', True)
        kw.setdefault('disk', 0.5)
        return health.check(self.home, NOW, **kw)

    def test_healthy_company_is_silent(self):
        self.status()
        self.assertEqual([], self.run_check())

    def test_stale_backup_deploy_failure_disk_and_t3_are_reported(self):
        self.status(backup_hours=40, attempt='failed')
        problems = self.run_check(t3_ok=False, disk=0.95)
        text = '\n'.join(problems)
        for needle in ('backup stale', 'deployment attempt failed', 'disk 95%', 'T3 Code is unreachable'):
            self.assertIn(needle, text)

    def test_venture_blockers_and_undelivered_approvals(self):
        self.status()
        venture = self.home / 'ventures/acme'
        (venture / 'actions').mkdir(parents=True)
        (venture / 'manifest.json').write_text(json.dumps({'id': 'acme', 'lifecycle': 'operating', 'board': 'acme'}))
        (venture / 'actions/acme-x-1.json').write_text(json.dumps({'action_id': 'acme-x-1', 'status': 'queued-local'}))
        old = (NOW - timedelta(hours=30)).timestamp()
        recent = (NOW - timedelta(minutes=5)).timestamp()
        quiet = self.run_check(kanban=lambda b: [{'id': 't_0', 'status': 'blocked', 'title': 'new', 'created_at': old,
                                                  'blocked_since': recent}])
        self.assertFalse(any('t_0' in p for p in quiet))  # old card, blocked just now: no alert
        problems = self.run_check(kanban=lambda b: [{'id': 't_1', 'status': 'blocked', 'title': 'waiting', 'blocked_since': old}])
        self.assertTrue(any('not delivered' in p for p in problems))
        self.assertTrue(any('t_1 blocked >24h' in p for p in problems))

    def test_unreadable_board_and_bad_timestamps_do_not_hide_other_findings(self):
        (self.home / 'nix/health.json').write_text(json.dumps({'backup_last_success': 'garbage', 'deployed_at': None}))
        venture = self.home / 'ventures/acme'
        venture.mkdir(parents=True)
        (venture / 'manifest.json').write_text(json.dumps({'id': 'acme', 'lifecycle': 'operating', 'board': 'acme'}))
        def broken(board):
            raise RuntimeError('timeout')
        problems = '\n'.join(self.run_check(kanban=broken, t3_ok=False))
        for needle in ('backup stale', 'No healthy deployment', 'board acme unreadable', 'T3 Code is unreachable'):
            self.assertIn(needle, problems)

    def test_paused_ventures_are_ignored(self):
        self.status()
        venture = self.home / 'ventures/old'
        venture.mkdir(parents=True)
        (venture / 'manifest.json').write_text(json.dumps({'id': 'old', 'lifecycle': 'paused', 'board': 'old'}))
        self.assertEqual([], self.run_check(kanban=lambda b: self.fail('paused boards are not read')))

    def write(self, relative, data):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def host_status(self, **updates):
        self.status()
        path = self.home / 'nix/health.json'
        self.write('nix/health.json', dict(json.loads(path.read_text()), **updates))

    def test_container_health_and_each_missing_auth_are_reported(self):
        self.host_status(containers={'hermes': 'healthy', 'reviewer': 'running', 't3': 'exited',
                                     'twenty-server': 'disabled'},
                         t3_provider_auth={'codex': True, **dict.fromkeys(
                             ('claude', 'opencode', 'grok', 'antigravity'), False)})
        self.assertCountEqual(
            ['Container t3 degraded (exited)'] +
            [f'T3 provider {p}: missing auth state' for p in ('claude', 'opencode', 'grok', 'antigravity')],
            self.run_check(),
        )

    def test_reviewer_alerts_only_when_the_configured_pool_is_exhausted(self):
        future = (NOW + timedelta(hours=1)).isoformat()
        past = (NOW - timedelta(minutes=1)).isoformat()
        self.host_status(reviewer_pool=['claude', 'codex'], reviewer_cooldowns={'claude': future, 'codex': past})
        self.assertEqual([], self.run_check())
        self.host_status(reviewer_pool=['claude'], reviewer_cooldowns={'claude': future})
        self.assertEqual([f'Reviewer cooldowns exhausted the pool: claude until {future}'], self.run_check())

    def test_healthy_freshness_and_pat_reminders(self):
        self.host_status(observed_at=NOW.isoformat(), approval_worker_last_success=NOW.isoformat(),
                         pack_sync={'generation': 'a' * 64, 'synced_at': NOW.isoformat()},
                         builder_pat_expires_on='2026-12-20')
        self.assertEqual([], self.run_check())
        self.host_status(observed_at=(NOW - timedelta(hours=3)).isoformat(), approval_worker_last_success=None,
                         pack_sync=None, builder_pat_expires_on='2026-11-30')
        self.assertEqual(['Host health snapshot stale or unavailable',
                          'Approval worker stale: last success unknown',
                          'NixKit pack sync stale or unavailable',
                          'Builder PAT expires on 2026-11-30'], self.run_check())

    def test_cron_failure_streak_on_active_profiles(self):
        self.status()
        self.write('ventures/acme/manifest.json', {'id': 'acme', 'lifecycle': 'operating',
                                                   'board': 'acme', 'lead_profile': 'lead'})
        self.write('ventures/old/manifest.json', {'id': 'old', 'lifecycle': 'paused', 'board': 'old'})
        self.write('cron/jobs.json', {'jobs': [{'name': 'paused', 'enabled': False, 'failure_streak': 9},
                                             {'name': 'healthy', 'failure_streak': 0}]})
        self.write('profiles/old/cron/jobs.json', [{'name': 'historical', 'failure_streak': 1}])
        self.write('profiles/lead/cron/jobs.json', [{'name': 'venture-cron', 'failure_streak': 2}])
        self.assertEqual(['lead: cron venture-cron failing (streak 2)'], self.run_check())

    def test_stuck_card_is_measured_from_latest_claim(self):
        self.status()
        (self.home / 'kanban.db').touch()
        old = (NOW - timedelta(hours=25)).timestamp()
        boundary = (NOW - timedelta(hours=24)).timestamp()
        tasks = [{'id': 't_recent', 'status': 'running', 'created_at': old, 'started_at': old},
                 {'id': 't_stuck', 'status': 'running', 'started_at': old}]
        details = [{'task': task, 'events': [{'kind': 'claimed', 'created_at': old}]} for task in tasks]
        details[0]['events'].append({'kind': 'claimed', 'created_at': boundary})
        outputs = [type('Result', (), {'returncode': 0, 'stdout': json.dumps(data)})
                   for data in (tasks, *details)]
        with patch.object(health.subprocess, 'run', side_effect=outputs):
            self.assertEqual(['default: card t_stuck in_progress >24h'],
                             self.run_check(kanban=health.board_tasks))

    def test_usage_spikes_require_a_positive_baseline(self):
        self.status()
        audit = self.home / 'cron/usage_audit.jsonl'
        audit.parent.mkdir()
        current = (NOW - timedelta(days=1)).isoformat()
        baseline = (NOW - timedelta(days=8)).isoformat()
        latest = json.dumps({'ts': current, 'total_tokens': 250_000})
        audit.write_text(latest + '\n')
        self.assertEqual([], self.run_check())
        audit.write_text(latest + '\nmalformed\n' + json.dumps({'ts': baseline, 'total_tokens': 100_000}) + '\n')
        self.assertEqual(['Weekly token spike: 250,000 vs 100,000 in the previous week'], self.run_check())

        with sqlite3.connect(self.home / 'state.db') as db:
            db.execute('CREATE TABLE session_model_usage (first_seen REAL, last_seen REAL, '
                       'actual_cost_usd REAL, estimated_cost_usd REAL)')
            before = (NOW - timedelta(days=8)).timestamp()
            after = (NOW - timedelta(days=1)).timestamp()
            db.executemany('INSERT INTO session_model_usage VALUES (?, ?, ?, ?)',
                           [(before, before, 3, 30), (after, after, 0, 9), (before, after, 100, 100)])
        self.assertEqual(['Weekly token spike: 250,000 vs 100,000 in the previous week',
                          'Weekly cost spike: $9.00 vs $3.00 in the previous week'], self.run_check())


if __name__ == '__main__':
    unittest.main()
