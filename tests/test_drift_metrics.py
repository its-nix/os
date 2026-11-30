import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from automation.quality import metrics


def sample(commit, p90, complex_pct, repo='its-nix/os'):
    return {commit * 40: {
        'repo': repo, 'p90_complexity': p90, 'complex_functions_pct': complex_pct,
    }}


class MetricsTests(unittest.TestCase):
    def test_python_decisions_and_nested_scopes(self):
        symbols = metrics.python_symbols('''\
def outer(x):
    def inner():
        return [i for i in x if i]
    if x and inner():
        return 1
    return 0
''')
        self.assertEqual([('outer', 1, 6, 3), ('outer.inner', 2, 3, 3)], symbols)

    def test_js_functions_arrows_and_methods_ignore_comments_and_strings(self):
        symbols = metrics.javascript_symbols('''\
function outer(x) {
    const inner = (x) => x ? 1 : 2;
    if (x || inner(1)) return "if && ?";
    // if (another) return;
}
class Thing { run() { for (const x of xs) use(x); } }
''')
        self.assertEqual([('outer', 1, 5, 3), ('inner', 2, 2, 2), ('run', 6, 6, 2)], symbols)

    def test_typescript_return_annotation_and_branch_after_semicolonless_arrow(self):
        symbols = metrics.javascript_symbols('''\
function outer(x: number): number {
    const inner = () => { return 1 }
    if (x) return inner()
    return 0
}
''')
        self.assertEqual([('outer', 1, 5, 2), ('inner', 2, 2, 1)], symbols)

    def test_snapshot_reads_exact_commit_and_delta_reports_actual_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def git(*args):
                return subprocess.check_output(['git', '-C', temp, *args], text=True).strip()

            git('init', '-q')
            git('config', 'user.email', 'fixture@example.invalid')
            git('config', 'user.name', 'Fixture')
            source = root / 'tracked.py'
            source.write_text('def first():\n    pass\n')
            (root / 'link.py').symlink_to(source.name)
            git('add', '.')
            git('commit', '-qm', 'base')
            base = git('rev-parse', 'HEAD')
            source.write_text('def first():\n    if True:\n        pass\n')
            (root / 'broken.py').write_text('def')
            git('add', '.')
            git('commit', '-qm', 'head')
            head = git('rev-parse', 'HEAD')
            source.write_text('other worktree content')
            before = metrics.snapshot(root, base, 'its-nix/os')
            after = metrics.snapshot(root, head, 'its-nix/os')
            self.assertEqual(before, metrics.snapshot(root, base, 'its-nix/os'))
            self.assertEqual(1, before[base]['total_symbols'])
            self.assertEqual(2, after[head]['p90_complexity'])
            self.assertEqual(1, after[head]['unparsed_files'])
            self.assertEqual('tracked.py', after[head]['largest_functions'][0]['path'])
            self.assertIn('| P90 cyclomatic complexity | 1 | 2 | +1 |', metrics.delta_table(before, after))

    def test_nearest_rank_p90_and_strict_complexity_cutoff(self):
        symbols = [(str(i), 1, i, i) for i in range(1, 12)]
        result = metrics.summarize([('source.py', 22, symbols)], 0)
        self.assertEqual(10, result['p90_complexity'])
        self.assertEqual(6, result['mean_complexity'])
        self.assertEqual(2, result['lines_per_symbol'])
        self.assertEqual(9.0909, result['complex_functions_pct'])
        self.assertEqual('11', result['largest_functions'][0]['name'])


class HistoryTests(unittest.TestCase):
    def test_append_and_detect_same_repo_regression(self):
        before, middle, latest = sample('a', 4, 0), sample('b', 5, 0), sample('c', 6, 2)
        history = ''
        for entry in (before, sample('d', 100, 100, 'test/other'), middle, latest):
            history = metrics.append_snapshot(history, entry)
        self.assertEqual(history, metrics.append_snapshot(history, latest))
        self.assertEqual('code drift: its-nix/os p90 cx 5→6, complex% 0→2',
                         metrics.digest_line(history, 'its-nix/os'))
        proposal = metrics.regression_request(history, 'its-nix/os', 'os', 'lnx', window=3, percent=20)
        self.assertEqual(('os', 'lnx', False),
                         (proposal['board'], proposal['assignee'], proposal['requires_human_approval']))
        self.assertIn('4 → 6', proposal['body'])
        self.assertEqual(proposal,
                         metrics.regression_request(history, 'its-nix/os', 'os', 'lnx', window=3, percent=20))
        self.assertIsNone(metrics.regression_request(history, 'its-nix/os', 'os', 'lnx', window=4, percent=20))

    def test_threshold_is_strict(self):
        history = metrics.append_snapshot('', sample('a', 5, 10))
        history = metrics.append_snapshot(history, sample('b', 6, 12))
        self.assertIsNone(metrics.regression_request(history, 'its-nix/os', 'os', 'lnx', window=2, percent=20))

    def test_host_collection_is_opt_in_and_repeat_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'drift.jsonl'
            env = {**os.environ, 'NIX_DRIFT_HISTORY': str(path), 'NIX_DRIFT_ENABLED': '0'}
            cmd = [sys.executable, '-I', str(Path(metrics.__file__).resolve()), 'collect',
                   '--repo', 'its-nix/os', '--board', 'os', '--assignee', 'lnx']
            result = subprocess.run(cmd, env=env, check=True, capture_output=True, text=True, timeout=15)
            self.assertEqual({'result': 'disabled'}, json.loads(result.stdout))
            self.assertFalse(path.exists())
            env['NIX_DRIFT_ENABLED'] = '1'
            subprocess.run(cmd, env=env, check=True, capture_output=True, timeout=15)
            subprocess.run(cmd, env=env, check=True, capture_output=True, timeout=15)
            self.assertEqual(1, len(path.read_text().splitlines()))

    def test_truncated_history_does_not_get_overwritten(self):
        with self.assertRaises(ValueError):
            metrics.append_snapshot('{"incomplete"', sample('a', 1, 0))
        self.assertIsNone(metrics.digest_line('{"incomplete"', 'its-nix/os'))
