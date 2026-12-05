"""Risk-tiered change gate: classifier, PR body checker, CLI and post-merge sampling."""

from datetime import UTC, datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RISK = ROOT / 'automation/risk'
FIXTURES = json.loads((ROOT / 'tests/fixtures/risk/cases.json').read_text(encoding='utf-8'))
SCRIPTS = ROOT / 'skills/company-ops/scripts'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


classify = load('risk_classify', RISK / 'classify.py')
RULES = classify.compile_rules(json.loads((RISK / 'rules.json').read_text(encoding='utf-8')))
GOOD_ROLLBACK = ('Revert the squash commit on main; the next deploy restores the previous reviewer image '
                 'and no persisted state changes, so nothing needs restoring.')
GOOD_MIGRATION = ('Existing files keep loading: the reader accepts version 1 and 2, and the writer only '
                  'writes version 2 after the deploy is healthy.')


HEAD = 'a' * 40


def attestation(head=HEAD, reviewer='claude-sonnet-5-5', builders='gpt-6.2-sol'):
    return f'Independent-review: APPROVE by {reviewer} at {head} builders={builders}'


# What every consequential (medium or high tier) PR description carries. Step tests swap HEAD for the real head.
CONSEQUENTIAL = ('## Acceptance criteria\n`python3 -m unittest tests.test_export` passes and the exported CSV '
                 f'header is unchanged.\n\n{attestation()}\n\n')


def result(tier='high', migration_plan=False):
    return {'tier': tier, 'migration_plan': migration_plan, 'hits': []}


class ClassifierTests(unittest.TestCase):
    def test_shared_glob_cases(self):
        for case in FIXTURES['globs']:
            with self.subTest(case):
                matched = bool(classify.re.fullmatch(classify.glob_regex(case["glob"]), case["path"]))
                self.assertEqual(case['match'], matched)

    def test_shared_classification_cases_against_live_rules(self):
        for case in FIXTURES['cases']:
            with self.subTest(case['name']):
                got = classify.classify(case['files'], RULES)
                self.assertEqual(case['tier'], got['tier'])
                self.assertEqual(case['migration_plan'], got['migration_plan'])
                self.assertEqual(case['rules'], [hit['id'] for hit in got['hits']])

    def test_rules_reject_unportable_or_incomplete_entries(self):
        base = {'id': 'x', 'tier': 'high', 'reason': 'r', 'paths': ['a/**']}
        for bad in ({**base, 'patch': '(?i)secret'}, {**base, 'patch': '(?<=a)b'}, {**base, 'tier': 'low'},
                    {**base, 'reason': ' '}, {**base, 'typo': 1}, {k: v for k, v in base.items() if k != 'paths'},
                    {**base, 'paths': ['']}, {**base, 'patch': '('}, {**base, 'id': 'Bad Id'},
                    {**base, 'migration_plan': 'yes'}):
            with self.subTest(bad), self.assertRaises(classify.RulesError):
                classify.compile_rules({'version': 1, 'rules': [bad]})
        with self.assertRaises(classify.RulesError):
            classify.compile_rules({'version': 1, 'rules': [base, base]})
        with self.assertRaises(classify.RulesError):
            classify.compile_rules({'version': 2, 'rules': [base]})
        self.assertEqual('x', classify.compile_rules({'version': 1, 'rules': [base]})[0]['id'])

    def test_live_rules_cover_every_high_category_the_gate_promises(self):
        ids = {rule['id'] for rule in RULES if rule['tier'] == 'high'}
        self.assertLessEqual({'schema-files', 'state-format', 'credentials', 'deploy-recovery', 'public-contract',
                              'ci-ruleset', 'reviewer'}, ids)
        self.assertTrue(all(rule['reason'] for rule in RULES))

    def test_changed_lines_skip_headers_and_context(self):
        patch_text = '--- a/x\n+++ b/x\n@@ -1,3 +1,3 @@\n keep\n-old\n+new\n\\ No newline at end of file'
        self.assertEqual(['old', 'new'], classify.changed_lines(patch_text))

    def test_parse_diff_reads_adds_deletes_binaries_and_spaces(self):
        text = ('diff --git a/docs/a b.md b/docs/a b.md\nnew file mode 100644\n--- /dev/null\n+++ b/docs/a b.md\n'
                '@@ -0,0 +1 @@\n+hello\n'
                'diff --git a/img.png b/img.png\nBinary files a/img.png and b/img.png differ\n'
                'diff --git a/gone.sql b/gone.sql\ndeleted file mode 100644\n--- a/gone.sql\n+++ /dev/null\n'
                '@@ -1 +0,0 @@\n-DROP TABLE t;\n')
        files = classify.parse_diff(text)
        self.assertEqual(['docs/a b.md', 'img.png', 'gone.sql'], [f['path'] for f in files])
        self.assertEqual(['hello'], classify.changed_lines(files[0]['patch']))
        self.assertEqual('', files[1]['patch'])
        self.assertEqual('high', classify.classify(files, RULES)['tier'])

    def test_quoted_headers_decode_escapes_and_octal_bytes(self):
        text = ('diff --git "a/deploy/x\\ty\\"z\\\\.yaml" "b/deploy/x\\ty\\"z\\\\.yaml"\n'
                '--- "a/deploy/x\\ty\\"z\\\\.yaml"\n+++ "b/deploy/x\\ty\\"z\\\\.yaml"\n@@ -1 +1 @@\n-a\n+b\n'
                'diff --git "a/docs/caf\\303\\251\\n.md" "b/docs/caf\\303\\251\\n.md"\nnew file mode 100644\n'
                '--- /dev/null\n+++ "b/docs/caf\\303\\251\\n.md"\n@@ -0,0 +1 @@\n+x\n')
        self.assertEqual(['deploy/x\ty"z\\.yaml', 'docs/caf\u00e9\n.md'], [f['path'] for f in classify.parse_diff(text)])
        with self.assertRaises(ValueError):
            classify.parse_diff('diff --git "a/x" "b/y"\nBinary files differ\n')

    def test_parse_diff_reads_unusual_names_from_real_git(self):
        names = ['deploy/tab\there.yaml', 'docs/quote"d.md', 'docs/back\\slash.md', 'docs/new\nline.md',
                 'docs/space name.md', 'docs/caf\u00e9.md', '.github/workflows/archive\nnotes.md']
        with tempfile.TemporaryDirectory() as directory:
            git = ['git', '-C', directory, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                   '-c', 'commit.gpgsign=false']
            subprocess.run([*git, 'init', '-q'], check=True)
            Path(directory, 'README').write_text('base\n')
            subprocess.run([*git, 'add', '.'], check=True)
            subprocess.run([*git, 'commit', '-qm', 'base'], check=True)
            for name in names:
                Path(directory, name).parent.mkdir(parents=True, exist_ok=True)
                Path(directory, name).write_text('x\n')
            subprocess.run([*git, 'add', '.'], check=True)
            subprocess.run([*git, 'commit', '-qm', 'head'], check=True)
            diff = subprocess.run([*git, '-c', 'core.quotePath=false', 'diff', '--no-renames', '--no-color',
                                   '--no-ext-diff', 'HEAD~1...HEAD'], capture_output=True, text=True, check=True).stdout
        files = classify.parse_diff(diff)
        self.assertEqual(sorted(names), sorted(f['path'] for f in files))
        protected = [f for f in files if f['path'] == '.github/workflows/archive\nnotes.md']
        self.assertEqual(['ci-ruleset'], [hit['id'] for hit in classify.classify(protected, RULES)['hits']])
        self.assertEqual(['x'], classify.changed_lines(files[0]['patch']))

    def test_parse_diff_from_real_git(self):
        with tempfile.TemporaryDirectory() as directory:
            git = ['git', '-C', directory, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                   '-c', 'commit.gpgsign=false']
            subprocess.run([*git, 'init', '-q'], check=True)
            Path(directory, 'docs').mkdir()
            Path(directory, 'docs/x.md').write_text('a\n')
            subprocess.run([*git, 'add', '.'], check=True)
            subprocess.run([*git, 'commit', '-qm', 'base'], check=True)
            Path(directory, 'deploy').mkdir()
            Path(directory, 'deploy/compose.yaml').write_text('services: {}\n')
            Path(directory, 'docs/x.md').write_text('b\n')
            subprocess.run([*git, 'add', '.'], check=True)
            subprocess.run([*git, 'commit', '-qm', 'head'], check=True)
            diff = subprocess.run([*git, '-c', 'core.quotePath=false', 'diff', '--no-renames', '--no-color',
                                   '--no-ext-diff', 'HEAD~1...HEAD'], capture_output=True, text=True, check=True).stdout
        got = classify.classify(classify.parse_diff(diff), RULES)
        self.assertEqual('high', got['tier'])
        self.assertEqual(['deploy-recovery'], [hit['id'] for hit in got['hits']])


class BodyTests(unittest.TestCase):
    def test_low_needs_nothing(self):
        self.assertEqual([], classify.body_problems(None, result('low')))

    def test_consequential_changes_need_acceptance_criteria_and_a_cross_model_review_of_the_head(self):
        self.assertEqual(['missing a `## Acceptance criteria` section', 'missing an `Independent-review:` line: run '
                          'NixKit pre-push-review `attest` after the reviewed push and paste its line'],
                         classify.body_problems(None, result('medium')))
        self.assertEqual([], classify.body_problems(CONSEQUENTIAL, result('medium'), HEAD))
        thin = classify.body_problems(f'## Acceptance criteria\nTBD\n\n{attestation()}', result('medium'))
        self.assertEqual(1, len(thin))
        self.assertIn('objective checks', thin[0])
        stale = classify.body_problems(CONSEQUENTIAL, result('medium'), 'b' * 40)
        self.assertEqual(1, len(stale))
        self.assertIn('another commit', stale[0])
        own = CONSEQUENTIAL.replace(attestation(), attestation(builders='claude-sonnet-5-5,gpt-6.2-sol'))
        self.assertIn('different model', classify.body_problems(own, result('medium'), HEAD)[0])
        for forged in ('Independent-review: APPROVE by me', f'Independent-review: REQUEST_CHANGES by x at {HEAD} builders=y',
                       f'> {attestation()}', f'<!--\n{attestation()}\n-->', f'```\n{attestation()}\n```'):
            self.assertEqual(1, len(classify.body_problems(CONSEQUENTIAL.replace(attestation(), forged), result('medium'))))
        # An older line may stay beside the current one.
        both = CONSEQUENTIAL + attestation(head='b' * 40) + '\n'
        self.assertEqual([], classify.body_problems(both, result('medium'), HEAD))

    def test_high_needs_a_substantive_rollback_plan(self):
        self.assertEqual(['missing a `## Rollback plan` section'], classify.body_problems(CONSEQUENTIAL, result()))
        self.assertEqual([], classify.body_problems(f'{CONSEQUENTIAL}## Rollback plan\n\n{GOOD_ROLLBACK}\n', result()))
        for thin in ('N/A', 'TBD', 'Revert the PR.', 'none', 'TODO TODO TODO TODO TODO TODO TODO TODO TODO',
                     '<!-- describe how to undo this change in detail with all the steps -->'):
            with self.subTest(thin):
                problems = classify.body_problems(f'{CONSEQUENTIAL}## Rollback plan\n{thin}\n## Testing\n{GOOD_ROLLBACK}', result())
                self.assertEqual(1, len(problems))
                self.assertIn('too thin', problems[0])

    def test_section_bounds_crlf_and_heading_variants(self):
        body = (f'## rollback plan:\r\n### Steps\r\n{GOOD_ROLLBACK}\r\n# Next\r\nignored\r\n')
        self.assertTrue(classify.section(body, 'Rollback plan').startswith('### Steps'))
        self.assertNotIn('ignored', classify.section(body, 'Rollback plan'))
        self.assertIsNone(classify.section('### Rollback plan\nlong enough text here', 'Rollback plan'))
        self.assertIsNone(classify.section('## Rollback planning\nx', 'Rollback plan'))
        self.assertIsNone(classify.section('<!--\n## Rollback plan\n-->', 'Rollback plan'))

    def test_state_format_hits_also_need_a_migration_plan(self):
        body = f'{CONSEQUENTIAL}## Rollback plan\n{GOOD_ROLLBACK}\n'
        self.assertEqual(['missing a `## Migration plan` section'], classify.body_problems(body, result(migration_plan=True)))
        self.assertEqual([], classify.body_problems(body + f'## Migration plan\n{GOOD_MIGRATION}\n', result(migration_plan=True)))


class CliTests(unittest.TestCase):
    def run_cli(self, diff, body, *extra, rules=None, env_extra=()):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / 'pr.diff').write_text(diff)
            if rules is not None:
                (folder / 'rules.json').write_text(rules)
                extra = ('--rules', str(folder / 'rules.json'), *extra)
            summary, output = folder / 'summary.md', folder / 'output'
            env = {k: v for k, v in os.environ.items() if k not in ('GITHUB_ACTIONS', 'HEAD_SHA')}
            env.update(PR_BODY=body, GITHUB_STEP_SUMMARY=str(summary), GITHUB_OUTPUT=str(output), **dict(env_extra))
            run = subprocess.run([sys.executable, '-I', str(RISK / 'classify.py'), '--diff', str(folder / 'pr.diff'),
                                  '--check-body', *extra], env=env, capture_output=True, text=True)
            read = lambda path: path.read_text() if path.exists() else ''
            return run, read(summary), read(output)

    def test_high_tier_without_plan_fails_and_lists_rules(self):
        diff = 'diff --git a/deploy/roles/reviewer.md b/deploy/roles/reviewer.md\n@@ -1 +1 @@\n-a\n+b\n'
        run, summary, output = self.run_cli(diff, 'Builder: claude\n$(touch /tmp/pwned) `whoami`')
        self.assertEqual(classify.GATE_FAILED, run.returncode, run.stderr)
        self.assertEqual('tier=high\n', output)
        for text in ('Risk tier: high', '`reviewer` (high)', 'missing a `## Rollback plan`',
                     'Edit the PR description'):
            self.assertIn(text, summary)
        run, summary, _ = self.run_cli(diff, f'{CONSEQUENTIAL}## Rollback plan\n{GOOD_ROLLBACK}')
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn('required sections are present', summary)

    def test_medium_tier_cli_binds_the_review_to_the_head_from_ci(self):
        diff = 'diff --git a/automation/reports/common.py b/automation/reports/common.py\n@@ -1 +1 @@\n-a\n+b\n'
        run, summary, output = self.run_cli(diff, CONSEQUENTIAL, '--head', 'b' * 40)
        self.assertEqual((classify.GATE_FAILED, 'tier=medium\n'), (run.returncode, output), run.stderr)
        self.assertIn('another commit', summary)
        run, summary, _ = self.run_cli(diff, CONSEQUENTIAL, '--head', HEAD)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertIn('cross-model review of this head are present', summary)
        run, summary, _ = self.run_cli(diff, CONSEQUENTIAL, env_extra={'HEAD_SHA': HEAD}.items())
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)  # CI supplies the head through HEAD_SHA
        run, summary, _ = self.run_cli(diff, CONSEQUENTIAL, env_extra={'GITHUB_ACTIONS': 'true'}.items())
        self.assertEqual(classify.GATE_FAILED, run.returncode, run.stderr)  # no head in CI fails closed
        self.assertIn('PR head is unknown', summary)
        docs = 'diff --git a/docs/a.md b/docs/a.md\n@@ -1 +1 @@\n-a\n+b\n'
        self.assertEqual(0, self.run_cli(docs, '', env_extra={'GITHUB_ACTIONS': 'true'}.items())[0].returncode)

    def test_broken_rules_hold_the_repair_pr_to_high_but_let_it_pass_with_a_plan(self):
        diff = 'diff --git a/automation/risk/rules.json b/automation/risk/rules.json\n@@ -1 +1 @@\n-{\n+{"version": 1}\n'
        for broken in ('{not json', json.dumps({'version': 1, 'rules': [{'id': 'x'}]})):
            run, summary, output = self.run_cli(diff, '', rules=broken)
            self.assertEqual(classify.GATE_FAILED, run.returncode, run.stderr)
            self.assertEqual('tier=high\n', output)
            self.assertIn('`rules-unreadable` (high)', summary)
            run, _, _ = self.run_cli(diff, f'{CONSEQUENTIAL}## Rollback plan\n{GOOD_ROLLBACK}', rules=broken)
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)

    def test_strict_mode_and_crashes_use_distinct_exit_codes(self):
        docs = 'diff --git a/docs/a.md b/docs/a.md\n@@ -1 +1 @@\n-a\n+b\n'
        run, summary, output = self.run_cli(docs, '', '--strict')
        self.assertEqual((classify.GATE_FAILED, 'tier=high\n'), (run.returncode, output))
        self.assertIn('`classifier-fallback` (high)', summary)
        self.assertEqual(classify.GATE_FAILED, self.run_cli(docs, f'## Rollback plan\n{GOOD_ROLLBACK}', '--strict')[0].returncode)
        both = f'{CONSEQUENTIAL}## Rollback plan\n{GOOD_ROLLBACK}\n## Migration plan\n{GOOD_MIGRATION}'
        self.assertEqual(0, self.run_cli('not a diff at all', both, '--strict')[0].returncode)  # never reads the diff
        crash = self.run_cli('diff --git broken header\n', '')[0]
        self.assertNotIn(crash.returncode, (0, classify.GATE_FAILED))
        self.assertEqual(2, self.run_cli(docs, '', '--no-such-flag')[0].returncode)

    def test_low_tier_passes_and_records_tier(self):
        run, summary, output = self.run_cli('diff --git a/docs/a.md b/docs/a.md\n@@ -1 +1 @@\n-a\n+b\n', '')
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual('tier=low\n', output)
        self.assertIn('Risk tier: low', summary)


def classify_step_script():
    """The `run:` script of the CI risk job's classify step, exactly as GitHub Actions runs it."""
    lines = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8').split('\n')
    start = lines.index('        id: classify')
    start = next(i for i in range(start, len(lines)) if lines[i] == '        run: |') + 1
    body = []
    for line in lines[start:]:
        if line and not line.startswith(' ' * 10):
            break
        body.append(line[10:])
    return '\n'.join(body)


class WorkflowStepTests(unittest.TestCase):
    """Run the real CI step against a scratch repository with a chosen base and head."""

    def test_deploy_uses_explicit_status_after_skipped_high_stakes_ancestor(self):
        workflow = (ROOT / '.github/workflows/ci.yml').read_text()
        job = workflow.split('\n  deploy:\n', 1)[1].split('    runs-on:', 1)[0]
        self.assertIn('    needs: verify\n', job)
        condition = ' '.join(job.split('    if: >-\n', 1)[1].split())
        self.assertEqual(
            "!cancelled() && needs.verify.result == 'success' && "
            "github.repository == 'its-nix/os' && github.ref == 'refs/heads/main' && "
            """contains(fromJSON('["push","workflow_dispatch","schedule"]'), github.event_name)""",
            condition)

    def run_step(self, base_files, head_files, body):
        with tempfile.TemporaryDirectory() as directory:
            repo, temp = Path(directory, 'repo'), Path(directory, 'runner')
            repo.mkdir()
            temp.mkdir()
            git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                   '-c', 'commit.gpgsign=false']
            subprocess.run([*git, 'init', '-q'], check=True)
            shas = []
            for files in (base_files, head_files):
                for name, text in files.items():
                    Path(repo, name).parent.mkdir(parents=True, exist_ok=True)
                    Path(repo, name).write_text(text)
                subprocess.run([*git, 'add', '-A'], check=True)
                subprocess.run([*git, 'commit', '-qm', 'step'], check=True)
                shas.append(subprocess.run([*git, 'rev-parse', 'HEAD'], capture_output=True, text=True,
                                           check=True).stdout.strip())
            summary, output = temp / 'summary', temp / 'output'
            env = {**os.environ, 'EVENT_NAME': 'pull_request', 'BASE_SHA': shas[0], 'HEAD_SHA': shas[1],
                   'PR_BODY': body.replace(HEAD, shas[1]), 'RUNNER_TEMP': str(temp), 'GITHUB_STEP_SUMMARY': str(summary),
                   'GITHUB_OUTPUT': str(output), 'PATH': f'{Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}'}
            run = subprocess.run(['bash', '-c', classify_step_script()], cwd=repo, env=env, capture_output=True, text=True)
            read = lambda path: path.read_text() if path.exists() else ''
            return run, read(summary), read(output)

    def trusted_base(self, classifier=None):
        return {'automation/risk/classify.py': classifier or (RISK / 'classify.py').read_text(),
                'automation/risk/rules.json': (RISK / 'rules.json').read_text(), 'docs/x.md': 'a\n'}

    def test_a_crashing_base_classifier_still_runs_trusted_code_and_needs_both_plans(self):
        broken = (RISK / 'classify.py').read_text().replace(
            "\nif __name__ == '__main__':", "\ndef parse_diff(text):\n    raise RuntimeError('broken')\n\n\nif __name__ == '__main__':")
        # The PR swaps in a classifier that always passes; the step must never run it.
        head = {'automation/risk/classify.py': "import sys\nprint('tier=low')\nsys.exit(0)\n", 'docs/x.md': 'b\n'}
        run, summary, output = self.run_step(self.trusted_base(broken), head, f'## Rollback plan\n{GOOD_ROLLBACK}')
        self.assertEqual(classify.GATE_FAILED, run.returncode, run.stdout + run.stderr)
        self.assertEqual('tier=high\n', output)
        self.assertIn('`classifier-fallback` (high)', summary)
        self.assertIn('missing a `## Migration plan` section', summary)
        both = f'{CONSEQUENTIAL}## Rollback plan\n{GOOD_ROLLBACK}\n## Migration plan\n{GOOD_MIGRATION}'
        run, _, output = self.run_step(self.trusted_base(broken), head, both)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertEqual('tier=high\n', output)

    def test_gitattributes_cannot_hide_a_schema_change(self):
        head = {'.gitattributes': '*.py -diff\n', 'skills/x/scripts/db.py': "SQL = 'create table t (id int)'\n"}
        run, summary, output = self.run_step(self.trusted_base(), head, f'## Rollback plan\n{GOOD_ROLLBACK}')
        self.assertEqual(classify.GATE_FAILED, run.returncode, run.stdout + run.stderr)
        self.assertEqual('tier=high\n', output)
        self.assertIn('`state-format` (high)', summary)
        self.assertIn('missing a `## Migration plan` section', summary)

    def test_head_rules_cannot_lower_the_tier(self):
        lowered = json.dumps({'version': 1, 'rules': [{'id': 'nothing', 'tier': 'medium', 'reason': 'r', 'paths': ['none/**']}]})
        head = {'automation/risk/rules.json': lowered, 'deploy/compose.yaml': 'services: {}\n'}
        run, summary, output = self.run_step(self.trusted_base(), head, '')
        self.assertEqual(classify.GATE_FAILED, run.returncode, run.stdout + run.stderr)
        self.assertIn('`deploy-recovery` (high)', summary)
        self.assertEqual('tier=high\n', output)


class SamplingTests(unittest.TestCase):
    NOW = datetime(2026, 11, 30, 8, tzinfo=UTC)

    @classmethod
    def setUpClass(cls):
        health = load('health', SCRIPTS / 'health.py')
        with patch.dict(sys.modules, {'health': health}):
            cls.digest = load('digest', SCRIPTS / 'digest.py')

    def row(self, number, hours, high=None, **extra):
        rollup = [{'__typename': 'CheckRun', 'name': 'verify', 'conclusion': 'SUCCESS'},
                  {'__typename': 'StatusContext', 'context': 'other', 'state': 'SUCCESS'}]
        if high is not None:
            rollup.append({'__typename': 'CheckRun', 'name': 'high-stakes', 'conclusion': 'SUCCESS' if high else 'SKIPPED'})
        return {'number': number, 'mergedAt': (self.NOW - timedelta(hours=hours)).isoformat(),
                'statusCheckRollup': rollup, **extra}

    def test_lists_high_tier_merges_in_window_oldest_first(self):
        since = self.NOW - timedelta(days=1)
        rows = [self.row(9, 1, high=True), self.row(7, 20, high=True), self.row(8, 2, high=False),
                self.row(6, 30, high=True), self.row(5, 3), self.row(4, 4, risk_tier='high', statusCheckRollup=None)]
        self.assertEqual([7, 4, 9], self.digest.high_stakes_merges(rows, since, self.NOW))
        self.assertEqual('High-stakes merges to sample · #7, #4, #9',
                         self.digest.high_stakes_line(self.digest.high_stakes_merges(rows, since, self.NOW)))

    def test_unavailable_or_empty_data_adds_no_line(self):
        since = self.NOW - timedelta(days=1)
        for rows in (None, {}, [{'number': 'x', 'mergedAt': self.NOW.isoformat()}], [{'number': 1}]):
            self.assertIsNone(self.digest.high_stakes_merges(rows, since, self.NOW))
        self.assertEqual([], self.digest.high_stakes_merges([self.row(1, 1, high=False)], since, self.NOW))
        self.assertIsNone(self.digest.high_stakes_line(None))
        self.assertIsNone(self.digest.high_stakes_line([]))
        with patch.object(self.digest, 'command_json', return_value=[self.row(n, 1, high=True) for n in range(100)]):
            self.assertIsNone(self.digest.high_stakes_prs('its-nix/os', since, self.NOW))  # truncated: unknown
        self.assertIsNone(self.digest.high_stakes_prs('not a repo', since, self.NOW))


class DigestWiringTests(unittest.TestCase):
    NOW = datetime(2026, 11, 24, 8, tzinfo=UTC)

    def run_digest(self, gh_rows):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            manifest = home / 'ventures/demo/manifest.json'
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({'id': 'demo', 'board': 'demo', 'lifecycle': 'operating',
                                            'integrations': {'crm': {'enabled': False}, 'github_repo': 'fixture/sample'}}))
            gh = home / 'gh'
            gh.write_text(f"#!/bin/sh\nprintf '%s\\n' '{json.dumps(gh_rows)}'\n")
            gh.chmod(0o755)
            env = {**os.environ, 'HERMES_HOME': str(home), 'HERMES_BIN': '/missing-hermes',
                   'PATH': f'{home}{os.pathsep}{os.environ["PATH"]}'}
            run = subprocess.run([sys.executable, str(SCRIPTS / 'digest.py'), '--at', self.NOW.isoformat(), '--preview'],
                                 env=env, capture_output=True, text=True)
            self.assertEqual(0, run.returncode, run.stderr)
            return run.stdout

    def test_digest_names_high_stakes_merges_only_when_known(self):
        merged = (self.NOW - timedelta(hours=1)).isoformat()
        marker = [{'name': 'high-stakes', 'conclusion': 'SUCCESS'}]
        text = self.run_digest([{'number': 12, 'mergedAt': merged, 'statusCheckRollup': marker},
                                {'number': 13, 'mergedAt': merged, 'statusCheckRollup': []}])
        self.assertIn('High-stakes merges to sample · #12\n', text)
        plain = self.run_digest([{'number': 12, 'mergedAt': merged}])
        self.assertNotIn('High-stakes', plain)
        self.assertIn('| Merged PRs | 1 |', plain)


if __name__ == '__main__':
    unittest.main()
