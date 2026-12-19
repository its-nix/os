from pathlib import Path
import subprocess
import tempfile
import unittest

from automation.quality import metrics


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
