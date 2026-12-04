"""Show Me reports: snapshot, escaping, determinism and digest wiring tests (stdlib only)."""

import copy
from html.parser import HTMLParser
from datetime import datetime, timedelta, UTC
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import unittest

from automation.reports import change_map, common, digest_report

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/reports'
DIGEST_SCRIPT = ROOT / 'skills/company-ops/scripts/digest.py'
NOW = datetime(2026, 11, 24, 8, tzinfo=UTC)
EVIL = '<script>alert(1)</script><img src=x onerror=alert(2)>"\'&'


def load(name):
    return json.loads((FIXTURES / name).read_text())


def body_of(html):
    """The page without the shared <head>/CSS (asserted once in HeadTests) so snapshots stay reviewable."""
    return html.split('</head>\n', 1)[1]


def assert_snapshot(case, name, html):
    """Compare with a checked-in snapshot; UPDATE_SNAPSHOTS=1 rewrites it for review in the diff."""
    actual = body_of(html)
    path = FIXTURES / name
    if os.environ.get('UPDATE_SNAPSHOTS') == '1':
        path.write_text(actual)
    case.assertEqual(path.read_text(), actual, f'{name} differs; rerun with UPDATE_SNAPSHOTS=1 and review the diff')


ALLOWED_TAGS = {'html', 'head', 'meta', 'title', 'style', 'body', 'main', 'header', 'section', 'footer', 'h1', 'h2', 'h3',
                'p', 'div', 'span', 'ul', 'li', 'i', 'b', 'a', 'code', 'details', 'summary', 'svg', 'rect', 'polyline',
                'circle'}
ALLOWED_ATTRIBUTES = {'lang', 'charset', 'name', 'content', 'http-equiv', 'class', 'style', 'aria-hidden', 'aria-label',
                      'role', 'viewbox', 'preserveaspectratio', 'width', 'height', 'rx', 'x', 'y', 'cx', 'cy', 'r', 'points', 'href',
                      'rel'}


class TagAudit(HTMLParser):
    """Collect every tag and attribute name the browser would see (escaped text yields none)."""

    def __init__(self):
        super().__init__()
        self.tags, self.attributes = set(), set()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        self.attributes.update(name for name, _ in attrs)


class SafetyMixin:
    def assert_self_contained(self, html):
        self.assertTrue(html.startswith('<!doctype html>'))
        self.assertNotRegex(html, r'(?i)@import|url\(')
        self.assertNotIn('http://', html)
        parser = TagAudit()
        parser.feed(html)
        self.assertLessEqual(parser.tags, ALLOWED_TAGS)
        self.assertLessEqual(parser.attributes, ALLOWED_ATTRIBUTES)
        self.assertIn('width=device-width', html)
        self.assertIn('prefers-color-scheme:dark', html)
        self.assertIn("default-src 'none'", html)
        for href in re.findall(r'href="([^"]*)"', html):
            self.assertTrue(href.startswith('https://github.com/'), href)

    def assert_escaped(self, html):
        for raw in ('<script>', '<img src=x', 'onerror=alert(2)>'):
            self.assertNotIn(raw, html)
        self.assertIn('&lt;script&gt;', html)


class HeadTests(unittest.TestCase):
    def test_shared_head_and_css(self):
        head = common.page('Title', '', subtitle='').split('</head>')[0]
        for expected in ('<meta charset="utf-8">', 'width=device-width, initial-scale=1', 'prefers-color-scheme:dark',
                         'max-width:480px', '<title>Title</title>', 'noindex', "default-src 'none'"):
            self.assertIn(expected, head)
        self.assertNotIn('<script', head)


class DigestReportTests(SafetyMixin, unittest.TestCase):
    def test_sparkline_preserves_unit_change_above_float_precision(self):
        adjacent = [9007199254740992.0, 9007199254740993]
        self.assertIn('points="4,24 116,4"', common.sparkline(adjacent, 'Metric'))
        self.assertIn('points="4,4 116,24"', common.sparkline(adjacent[::-1], 'Metric'))


    def test_snapshot(self):
        html = digest_report.render_digest(load('digest-report.json'))
        assert_snapshot(self, 'digest.body.html', html)
        self.assert_self_contained(html)

    def test_content_and_status_chips(self):
        html = digest_report.render_digest(load('digest-report.json'))
        self.assertIn('Needs attention · 6', html)
        self.assertIn('Revenue blocker', html)
        self.assertIn('Action needed', html)  # health flag + revenue blocker carry a label, not only a colour
        self.assertIn('CRM disabled', html)
        self.assertIn('Code drift · 1 sample', html)
        self.assertIn('unavailable', html)  # missing merged PR count is not rendered as zero
        self.assertEqual(3, html.count('class="spark"'))  # revenue history + two factory series
        self.assertIn('<polyline', html)

    def test_all_clear_needs_verified_health(self):
        empty = digest_report.render_digest({'schema': digest_report.SCHEMA})
        self.assertNotIn('All clear', empty)  # no data is not a clean bill of health
        self.assertIn('Not enough data to say', empty)
        self.assertIn('No venture manifests found.', empty)
        verified = {'schema': digest_report.SCHEMA, 'health': {'incidents': 0}}
        self.assertIn('All clear', digest_report.render_digest(verified))
        for invalid in (-1, True, 'none', float('nan')):  # an invalid count is unavailable, never a clean zero
            html = digest_report.render_digest({'schema': digest_report.SCHEMA, 'health': {'incidents': invalid}})
            self.assertNotIn('All clear', html)
            self.assertNotIn('Action needed', html)
            self.assertIn('Not enough data to say', html)
        flags_only = digest_report.render_digest({'schema': digest_report.SCHEMA, 'health': {'incidents': -1, 'flags': ['x']}})
        self.assertIn('Action needed', flags_only)
        broken = {'schema': digest_report.SCHEMA, 'health': {'incidents': 2}}  # incidents without any flag text
        html = digest_report.render_digest(broken)
        self.assertNotIn('All clear', html)
        self.assertIn('Needs attention · 1', html)
        self.assertIn('Company health incidents = 2', html)

    def test_rejects_unknown_schema(self):
        with self.assertRaises(ValueError):
            digest_report.render_digest({'schema': 'something/else'})
        with self.assertRaises(ValueError):
            digest_report.render_digest([])

    def test_malformed_values_never_raise(self):
        report = {'schema': digest_report.SCHEMA, 'ventures': [None, 5, {'metrics': 'x', 'crm': []},
                                                               {'id': 'a', 'metrics': [None, {'value': float('nan')},
                                                                                       {'value': 'high', 'history': 'no'}]}],
                  'decisions': [None, {'age_hours': 'old'}], 'health': {'flags': 3}, 'factory': {'series': [{'values': ['x']}]}}
        self.assertIn('</html>', digest_report.render_digest(report))

    def test_unhashable_keys_and_fuzzed_input_never_raise(self):
        for key in ([], {}, ['blocked'], {'a': 1}, 7, None):
            report = {'schema': digest_report.SCHEMA, 'ventures': [{'metrics': [{'key': key, 'value': 5, 'previous': 1}]}]}
            self.assertIn('</html>', digest_report.render_digest(report))
        rng = random.Random(7)
        scalars = [None, True, 0, 3, -2.5, float('inf'), 'x', '', EVIL, [], {}, [1, 2, 3], {'a': 1}]

        def mutate(node):
            if isinstance(node, dict):
                return {key: mutate(value) if rng.random() < .7 else rng.choice(scalars) for key, value in node.items()}
            if isinstance(node, list):
                return [mutate(value) if rng.random() < .7 else rng.choice(scalars) for value in node]
            return node
        base = load('digest-report.json')
        for _ in range(300):
            html = digest_report.render_digest({**mutate(base), 'schema': digest_report.SCHEMA})
            self.assertNotIn('<script>', html)

    def test_escapes_untrusted_text_everywhere(self):
        report = copy.deepcopy(load('digest-report.json'))
        report['ventures'][0].update(id=EVIL, lifecycle=EVIL)
        report['ventures'][0]['metrics'][0]['label'] = EVIL
        report['ventures'][0]['crm']['stages'][EVIL] = 3
        report['decisions'][0].update(venture=EVIL, step=EVIL, task=EVIL)
        report['health'].update(flags=[EVIL], revision=EVIL, notes=[EVIL])
        report['factory'].update(title=EVIL, window=EVIL)
        report['factory']['series'][0].update(label=EVIL, unit=EVIL)
        report['factory']['bars'][0].update(label=EVIL, unit=EVIL)
        report['generated_at'] = EVIL
        html = digest_report.render_digest(report)
        self.assert_escaped(html)
        self.assert_self_contained(html)

    def test_timestamps_outside_the_utc_range_do_not_raise(self):
        for stamp in ('0001-01-01T00:00:00+01:00', '9999-12-31T23:59:59-05:00', '2026-13-45', '', None, 5):
            self.assertIsInstance(common.when(stamp), str)
        html = digest_report.render_digest({'schema': digest_report.SCHEMA, 'generated_at': '0001-01-01T00:00:00+01:00'})
        self.assertIn('0001-01-01T00:00:00+01:00', html)

    def test_deterministic(self):
        report = load('digest-report.json')
        self.assertEqual(digest_report.render_digest(report), digest_report.render_digest(copy.deepcopy(report)))


class ChangeMapTests(SafetyMixin, unittest.TestCase):
    def render(self, **kw):
        return change_map.build_change_map(load('compare.json'), load('check-runs.json'), load('pull.json'), **kw)

    def test_snapshot(self):
        html = self.render()
        assert_snapshot(self, 'change-map.body.html', html)
        self.assert_self_contained(html)

    def test_model(self):
        model = change_map.summarize(load('compare.json'), load('check-runs.json'), load('pull.json'))
        self.assertEqual((12, 4 * 0 + 210 + 320 + 41 + 8 + 190 + 80 + 55 + 2 + 3 + 4 + 1, 6 + 1 + 2 + 3 + 1 + 2 + 12 + 0 + 0 + 0),
                         (model['files'], model['add'], model['del'] + 0 * 1 + 0))
        names = [area['name'] for area in model['areas']]
        self.assertIn('automation/reports', names)
        self.assertIn('skills/company-ops', names)
        self.assertIn('(repo root)', names)
        self.assertIn('.github/workflows', names)
        self.assertEqual('ok', model['tests'][0])
        self.assertEqual('medium', model['risk']['tier'])  # label beats the body line
        self.assertEqual([row['name'] for row in model['checks']], ['verify', 'independent-review', 'lint-extra'])
        self.assertEqual('ok', model['checks'][1]['state'])  # historical review re-run with the higher id wins
        self.assertEqual('pending', model['checks'][2]['state'])
        self.assertFalse(model['truncated'])

    def test_kinds_and_areas(self):
        for path, kind in {'tests/test_x.py': 'tests', 'a/b.test.mjs': 'tests', 'deploy/reviewer/reviewer.test.mjs': 'tests',
                           'tests/fixtures/x.json': 'tests', 'docs/a.json': 'docs', 'README.md': 'docs',
                           'scripts/a.sh': 'code', 'nix-os.yaml': 'config', '.github/workflows/ci.yml': 'config'}.items():
            self.assertEqual(kind, change_map.kind_of(path), path)
        self.assertEqual('automation/reports', change_map.area_of('automation/reports/x.py'))
        self.assertEqual('scripts', change_map.area_of('scripts/x.py'))
        self.assertEqual('docs', change_map.area_of('docs/plans/x.md'))
        self.assertEqual('(repo root)', change_map.area_of('README.md'))

    def test_risk_sources_and_states(self):
        pr = {'labels': [{'name': 'bug'}], 'body': 'Risk tier: T3\n'}
        self.assertEqual('high', change_map.risk_tier({'body': 'Details\r\nRisk tier: high\r\nEnd'}))
        self.assertEqual('T3', change_map.risk_tier(pr))
        self.assertEqual('T1', change_map.risk_tier(pr, 'T1'))
        self.assertIsNone(change_map.risk_tier({'body': 'no risk here, norisk: x'}))
        self.assertEqual('high', change_map.risk_tier({'labels': ['risk/high']}))
        self.assertEqual(['bad', 'warn', 'ok', 'unknown'],
                         [change_map.risk_state(t) for t in ('T3', 'medium', 'low', 'purple')])
        self.assertIn('Risk tier: not set', change_map.build_change_map({}, {}, {}))

    def test_checks_gate_semantics(self):
        compare = load('compare.json')
        red = {'check_runs': [{'id': 1, 'name': 'verify', 'status': 'completed', 'conclusion': 'failure'}]}
        html = change_map.build_change_map(compare, red, {})
        self.assertIn('Required checks not green', html)
        self.assertIn('Not reported', change_map.build_change_map(compare, {}, {}))
        green = {'check_runs': [{'id': i, 'name': n, 'status': 'completed', 'conclusion': 'success'}
                                for i, n in enumerate(change_map.REQUIRED_CHECKS)]}
        self.assertIn('Required checks green', change_map.build_change_map(compare, green, {}))
        # a bare list (gh api --jq '.check_runs') is accepted too
        self.assertIn('Required checks green', change_map.build_change_map(compare, green['check_runs'], {}))

    def test_completed_check_with_non_string_conclusion(self):
        for conclusion in ([], {}):
            with self.subTest(conclusion=conclusion):
                run = {'name': 'verify', 'status': 'completed', 'conclusion': conclusion}
                self.assertEqual('bad', change_map.check_state(run))
                self.assertIn('Required checks not green', change_map.build_change_map({}, [run], {}))

    def test_tests_vs_code_verdicts(self):
        def verdict(*files):
            rows = [{'filename': n, 'additions': a, 'deletions': 0, 'status': 'added'} for n, a in files]
            return change_map.summarize({'files': rows}, {})['tests']
        self.assertEqual('warn', verdict(('a.py', 5))[0])
        self.assertEqual('ok', verdict(('a.py', 5), ('tests/test_a.py', 5))[0])
        self.assertEqual('unknown', verdict(('README.md', 5))[0])

    def test_truncation_and_caps(self):
        rows = [{'filename': f'src/f{i}.py', 'additions': 1, 'deletions': 0, 'status': 'added'} for i in range(300)]
        html = change_map.build_change_map({'files': rows}, {}, {})
        self.assertIn('at most 300 files', html)
        self.assertIn('+ 260 more files in this area', html)

    def test_malformed_inputs_never_raise(self):
        html = change_map.build_change_map({'files': [None, {'filename': 5}, {'filename': 'a', 'additions': 'x'}]},
                                           {'check_runs': [None, {'name': 3}, {'name': 'v', 'id': 'z'}]}, {'labels': 5})
        self.assertIn('</html>', html)

    def test_escapes_malicious_pr_title_and_everything_else(self):
        compare = copy.deepcopy(load('compare.json'))
        compare['files'][0].update(filename=f'{EVIL}/x.py')
        compare['files'][1].update(previous_filename=EVIL)
        compare['html_url'] = 'javascript:alert(1)'
        checks = copy.deepcopy(load('check-runs.json'))
        checks['check_runs'][0]['name'] = EVIL
        retained = next(run for run in checks['check_runs'] if run['id'] == 2)
        retained['output'] = {'title': 'Check title ' + EVIL, 'summary': 'Check summary ' + EVIL}
        pr = copy.deepcopy(load('pull.json'))
        pr.update(title=EVIL, html_url='javascript:alert(1)')
        pr.update(user={'login': EVIL}, base={'ref': EVIL}, head={'ref': EVIL, 'sha': EVIL})
        pr['labels'] = [{'name': EVIL}, {'name': 'risk:' + EVIL}]
        html = change_map.build_change_map(compare, checks, pr, risk=EVIL)
        self.assertIn('Check title ' + common.esc(EVIL), html)
        self.assertIn('Check summary ' + common.esc(EVIL), html)
        self.assert_escaped(html)
        self.assert_self_contained(html)
        self.assertNotIn('javascript:', html)  # non-GitHub URLs never become links
        body_title = change_map.build_change_map({}, {}, {'title': EVIL, 'body': 'Risk tier: <b>x</b>'})
        self.assert_escaped(body_title)
        self.assertNotIn('<b>x</b>', body_title)

    def test_invisible_and_bidi_characters_are_stripped(self):
        html = change_map.build_change_map({}, {}, {'title': 'safe‮gnp.exe\x00​'})
        self.assertIn('safegnp.exe', html)
        self.assertNotRegex(html, '[‮\x00​]')

    def test_deterministic(self):
        self.assertEqual(self.render(), self.render())


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, '-m', 'automation.reports', *args], cwd=ROOT,
                              capture_output=True, text=True)

    def test_digest_and_pr_commands_write_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / 'nested/digest.html'
            result = self.run_cli('digest', '--report', str(FIXTURES / 'digest-report.json'), '--out', str(out))
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual((FIXTURES / 'digest.body.html').read_text(), body_of(out.read_text()))
            self.assertEqual([out.name], [path.name for path in out.parent.iterdir()])
            self.assertEqual(0o600, out.stat().st_mode & 0o777)  # founder data stays private

    def test_file_output_tolerates_surrogates_and_unrepresentable_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, out = root / 'input.json', root / 'out.html'
            report = {'schema': digest_report.SCHEMA, 'ventures': [
                {'id': 'before'+chr(0xd800)+'after', 'metrics': [{'label': 'Revenue', 'value': 10**400, 'previous': 1.0}]}]}
            source.write_text(json.dumps(report))
            result = self.run_cli('digest', '--report', str(source), '--out', str(out))
            self.assertEqual(0, result.returncode, result.stderr)
            html = out.read_text(encoding='utf-8')
            self.assertIn('beforeafter', html)
            self.assertIn('unavailable', html)
            self.assertIn('no comparison', html)

    def test_out_may_not_overwrite_the_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'report.json'
            source.write_bytes((FIXTURES / 'digest-report.json').read_bytes())
            alias = Path(directory) / 'alias.json'
            alias.symlink_to(source)
            for out in (source, alias):
                result = self.run_cli('digest', '--report', str(source), '--out', str(out))
                self.assertEqual(2, result.returncode)
                self.assertIn('must not be the --report input', result.stderr)
            self.assertEqual((FIXTURES / 'digest-report.json').read_bytes(), source.read_bytes())

    def test_write_keeps_private_mode_and_reads_are_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'report.html'
            target.write_text('old')
            os.chmod(target, 0o600)
            previous = os.umask(0)  # a permissive umask must not widen the report
            try:
                common.write_atomic(target, 'new')
            finally:
                os.umask(previous)
            self.assertEqual(('new', 0o600), (target.read_text(), target.stat().st_mode & 0o777))
            big = Path(directory) / 'big.json'
            big.write_text('[' + '0,' * 50 + '0]')
            with self.assertRaisesRegex(ValueError, 'exceeds'):
                common.read_json_file(big, limit=20)
            self.assertEqual(51, len(common.read_json_file(big)))

    def test_pr_command_renders_change_map(self):
        result = self.run_cli('pr', '--compare', str(FIXTURES / 'compare.json'), '--checks',
                              str(FIXTURES / 'check-runs.json'), '--pr', str(FIXTURES / 'pull.json'), '--out', '-')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual((FIXTURES / 'change-map.body.html').read_text(), body_of(result.stdout))

    def test_bad_inputs_fail_without_echoing_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / 'bad.json'
            bad.write_text('{"secret-looking": ')
            result = self.run_cli('digest', '--report', str(bad), '--out', str(Path(directory) / 'o.html'))
            self.assertEqual(2, result.returncode)
            self.assertIn('not valid JSON', result.stderr)
            self.assertNotIn('secret-looking', result.stderr)
            self.assertFalse((Path(directory) / 'o.html').exists())
            missing = self.run_cli('digest', '--report', str(Path(directory) / 'none.json'), '--out', '-')
            self.assertEqual(2, missing.returncode)


class DigestHtmlWiringTests(SafetyMixin, unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name)
        self.write('ventures/demo/manifest.json', {
            'id': 'demo', 'board': 'demo', 'lifecycle': 'operating',
            'integrations': {'crm': {'enabled': False}}, 'outcome_metrics': {'revenue': 12}})
        self.write('ventures/demo/actions/sale.json', {
            'action_id': 'sale', 'status': 'awaiting-founder', 'revenue_blocking': True,
            'requested_at': (NOW - timedelta(hours=5)).isoformat()})
        self.write('nix/health.json', {'backup_last_success': (NOW - timedelta(hours=100)).isoformat(),
                                       'deployed_at': NOW.isoformat(), 'deployed_revision': 'a' * 40})
        self.write('founder-digest.json', {'at': (NOW - timedelta(days=1)).isoformat(),
                                           'ventures': {'demo': {'revenue': 2}}, 'health': {'incidents': 0}})

    def write(self, relative, data):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def digest(self, *args, script=DIGEST_SCRIPT):
        env = dict(os.environ, HERMES_HOME=str(self.home), HERMES_BIN='/missing-hermes', TWENTY_API_KEY='unused')
        return subprocess.run([sys.executable, str(script), '--at', NOW.isoformat(), *args], env=env,
                              capture_output=True, text=True)

    def test_html_is_optional_and_discord_text_is_unchanged(self):
        plain = self.digest('--preview')
        out = self.home / 'out/digest.html'
        with_html = self.digest('--preview', '--html', str(out))
        self.assertEqual(0, with_html.returncode, with_html.stderr)
        self.assertEqual(plain.stdout, with_html.stdout)
        html = out.read_text()
        self.assert_self_contained(html)
        for expected in ('demo', 'Revenue', 'Revenue blocker', 'Recovery backup stale', 'aaaaaaaaaaaa', '+10'):
            self.assertIn(expected, html)
        self.assertFalse((self.home / 'out/.report-').exists())
        self.assertEqual(plain.stdout, self.digest('--preview').stdout)

    def test_html_refuses_to_clobber_state_lock_stdout_or_other_files(self):
        state = self.home / 'founder-digest.json'
        lock = self.home / 'founder-digest.lock'
        lock.write_text('lock')
        other = self.home / 'nix/health.json'
        link = self.home / 'link.html'
        link.symlink_to(state)
        before = {path: path.read_bytes() for path in (state, lock, other)}
        plain = self.digest('--preview')
        for target in (state, lock, other, link, self.home / 'nix', '-'):
            for flags in (('--preview',), ()):
                result = self.digest(*flags, '--html', str(target))
                self.assertEqual(2, result.returncode, (target, result.stderr))
                self.assertIn('--html', result.stderr)
                self.assertEqual('', result.stdout)  # refused before anything ran or printed
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        self.assertEqual(plain.stdout, self.digest('--preview').stdout)
        unrelated = self.home / 'unrelated.html'
        unrelated.write_text('<!DOCTYPE html><html><body>nix-show-me-report</body></html>')
        result = self.digest('--preview', '--html', str(unrelated))
        self.assertEqual((2, '<!DOCTYPE html><html><body>nix-show-me-report</body></html>'),
                         (result.returncode, unrelated.read_text()))
        if hasattr(os, 'mkfifo'):  # must be refused without ever opening (and blocking on) it
            fifo = self.home / 'pipe.html'
            os.mkfifo(fifo)
            result = subprocess.run([sys.executable, str(DIGEST_SCRIPT), '--at', NOW.isoformat(), '--preview',
                                     '--html', str(fifo)], env=dict(os.environ, HERMES_HOME=str(self.home)),
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(2, result.returncode)
            self.assertIn('regular file', result.stderr)
        # an earlier report may be replaced; the page never lands on stdout
        report = self.home / 'out.html'
        self.assertEqual(0, self.digest('--preview', '--html', str(report)).returncode)
        again = self.digest('--preview', '--html', str(report))
        self.assertEqual((0, plain.stdout), (again.returncode, again.stdout))
        self.assertNotIn('<!doctype', again.stdout)

    def test_new_destination_appearing_during_collection_survives(self):
        module = load_digest_module()
        target = self.home / 'later.html'
        expected = module.html_target(str(target), self.home / 'founder-digest.json')
        target.write_text('another writer')
        with self.assertRaises(FileExistsError):
            module.write_html({'schema': digest_report.SCHEMA}, target, expected)
        self.assertEqual('another writer', target.read_text())

    def test_report_matches_renderer_contract(self):
        self.assertEqual(digest_report.SCHEMA, load_digest_module().REPORT_SCHEMA)

    def test_without_html_flag_nothing_is_written_and_state_still_advances(self):
        before = (self.home / 'founder-digest.json').read_text()
        result = self.digest()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotEqual(before, (self.home / 'founder-digest.json').read_text())
        self.assertEqual([], list(self.home.glob('**/*.html')))

    def test_installed_copy_reports_missing_renderer_but_keeps_text(self):
        installed = self.home / 'scripts/nix-os'
        installed.mkdir(parents=True)
        for name in ('digest.py', 'health.py'):
            (installed / name).write_text((ROOT / 'skills/company-ops/scripts' / name).read_text())
        plain = self.digest('--preview', script=installed / 'digest.py')
        result = self.digest('--preview', '--html', str(self.home / 'x.html'), script=installed / 'digest.py')
        self.assertEqual(1, result.returncode)
        self.assertEqual(plain.stdout, result.stdout)
        self.assertIn('HTML report not written', result.stderr)
        self.assertFalse((self.home / 'x.html').exists())


def load_digest_module():
    import importlib.util
    sys.path.insert(0, str(ROOT / 'skills/company-ops/scripts'))
    try:
        spec = importlib.util.spec_from_file_location('digest_for_reports', DIGEST_SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(ROOT / 'skills/company-ops/scripts'))
    return module


if __name__ == '__main__':
    unittest.main()
