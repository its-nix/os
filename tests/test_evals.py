"""Eval runner: task validation, deterministic results, isolation, failure modes and the CLI."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from evals import __main__ as cli, runner, task

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / 'evals' / 'smoke'
PY = f'"{sys.executable}"'
AGENT = f'{PY} -I "{SMOKE / "scripted_agent.py"}"'
SOLVED = SMOKE / 'smoke-solved' / 'task.json'


def env():
    return runner.environment()


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def make_task(self, files=None, checks=None, name='t', **fields):
        """Write a fixture task under self.dir/name and return its task.json path."""
        directory = self.dir / name
        (directory / 'fixture').mkdir(parents=True)
        for relative, text in (files or {'README': 'x\n'}).items():
            target = directory / 'fixture' / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8')
        raw = {'version': 1, 'id': name, 'venture': 'algua', 'split': 'train', 'brief': 'Do it.',
               'base': {'fixture': 'fixture'}, 'checks': checks or [{'name': 'ok', 'run': ['true']}],
               **fields}
        path = directory / 'task.json'
        path.write_text(json.dumps(raw), encoding='utf-8')
        return path


class TaskFormatTests(TempDirTest):
    def test_valid_task_loads_with_defaults(self):
        loaded = task.load(self.make_task())
        self.assertEqual((loaded.id, loaded.timeout_s, loaded.checks[0].timeout_s), ('t', 900, 300))

    def test_rejects_malformed_tasks(self):
        cases = {
            'version': {'version': 2},
            'boolean version': {'version': True},
            'float version': {'version': 1.0},
            'split': {'split': 'test'},
            'empty brief': {'brief': '  '},
            'lone surrogate in brief': {'brief': 'fix \ud800 this'},
            'trailing newline id': {'id': 'one\n'},
            'shell string': {'checks': [{'name': 'tests', 'run': 'make test'}]},
            'duplicate check': {'checks': [{'name': 'a', 'run': ['true']}, {'name': 'a', 'run': ['true']}]},
            'escaping fixture': {'base': {'fixture': '../elsewhere'}},
            'task directory as fixture': {'base': {'fixture': '.'}},
            'empty fixture': {'base': {'fixture': ''}},
            'short rev': {'base': {'repo': 'https://github.com/its-nix/algua', 'rev': 'abc123'}},
            'rev with newline': {'base': {'repo': 'https://github.com/its-nix/algua', 'rev': 'a' * 40 + '\n'}},
            'other host': {'base': {'repo': 'https://example.com/x.git', 'rev': 'a' * 40}},
            'repo with a space': {'base': {'repo': 'https://github.com/its-nix/algua --upload-pack=x', 'rev': 'a' * 40}},
            'unknown field': {'secret': 'x'},
            'huge timeout': {'timeout_s': 10**6},
            'missing verifier': {'verifier': 'nowhere'},
            'escaping verifier': {'verifier': '..'},
            'setup as one command': {'setup': ['npm', 'ci']},
            'setup as a string': {'setup': 'npm ci'},
        }
        for label, change in cases.items():
            with self.subTest(label), self.assertRaises(task.TaskError):
                task.load(self.make_task(name=f'case-{len(list(self.dir.iterdir()))}', **change))

    def test_rejects_a_non_object_task(self):
        path = self.dir / 'task.json'
        path.write_text('[]', encoding='utf-8')
        with self.assertRaisesRegex(task.TaskError, 'JSON object'):
            task.load(path)

    def test_rejects_symlinks_in_or_as_the_fixture(self):
        outside = self.dir / 'outside'
        outside.mkdir()
        inner = self.make_task(name='inner')
        (inner.parent / 'fixture' / 'secret').symlink_to(outside)
        with self.assertRaisesRegex(task.TaskError, 'symlink'):
            task.load(inner)
        linked = self.make_task(name='linked')
        shutil.rmtree(linked.parent / 'fixture')
        (linked.parent / 'fixture').symlink_to(outside)
        with self.assertRaises(task.TaskError):
            task.load(linked)

    def test_rejects_git_metadata_and_nul_characters(self):
        with_git = self.make_task(name='with-git', files={'.git/config': '[core]\n'})
        with self.assertRaisesRegex(task.TaskError, 'git metadata'):
            task.load(with_git)
        with self.assertRaises(task.TaskError):
            task.load(self.make_task(name='nul-run', checks=[{'name': 'x', 'run': ['echo', 'a\0b']}]))
        with self.assertRaises(task.TaskError):
            task.load(self.make_task(name='nul-fixture', base={'fixture': 'fix\0ture'}))

    def test_task_json_inside_a_task_is_not_a_task(self):
        self.make_task(name='outer', files={'nested/task.json': '{"not": "a task"}'})
        self.assertEqual([t.id for t in task.discover([self.dir])], ['outer'])

    def test_discover_refuses_symlinked_task_directories(self):
        real = self.make_task(name='real').parent
        (self.dir / 'linked').symlink_to(real)
        with self.assertRaisesRegex(task.TaskError, 'symlinked'):
            task.discover([self.dir])

    def test_discover_refuses_duplicate_ids(self):
        self.make_task(name='a', id='same')
        self.make_task(name='b', id='same')
        with self.assertRaisesRegex(task.TaskError, 'duplicate'):
            task.discover([self.dir])

    def test_discover_refuses_any_root_without_tasks(self):
        with self.assertRaisesRegex(task.TaskError, 'no task.json'):
            task.discover([SMOKE, self.dir / 'typo'])


class RunnerTests(TempDirTest):
    def test_smoke_results_match_expectations_and_repeat_exactly(self):
        tasks = task.discover([SMOKE])
        first, _ = runner.run(tasks, AGENT, env())
        second, _ = runner.run(tasks, AGENT, env())
        self.assertEqual(first, second)
        expected = json.loads((SMOKE / 'expected.json').read_text(encoding='utf-8'))
        self.assertEqual({r['task']: r['passed'] for r in first}, expected)
        self.assertEqual(runner.summary(first)['pass_rate'], 0.5)

    def test_split_selects_only_that_split(self):
        results, _ = runner.run(task.discover([SMOKE]), AGENT, env(), split='heldout')
        self.assertEqual([r['task'] for r in results], ['smoke-unsolved'])

    def test_agent_failure_fails_the_task_even_when_checks_pass(self):
        failing = f"sh -c 'git apply \"{SOLVED.parent / 'solution.patch'}\"; exit 3'"
        result, _ = runner.run_task(task.load(SOLVED), failing, env())
        self.assertEqual((result['agent'], result['checks'][0]['passed'], result['passed']), (3, True, False))

    def test_missing_agent_and_timeouts_are_reported(self):
        solved = task.load(SOLVED)
        result, _ = runner.run_task(solved, '/nonexistent/agent', env())
        self.assertEqual((result['agent'], result['passed'], result['error']),
                         ('not-runnable', False, 'agent-not-runnable'))
        slow = task.Task(**{**solved.__dict__, 'timeout_s': 1})
        result, _ = runner.run_task(slow, f'{PY} -c "import time; time.sleep(5)"', env())
        self.assertEqual(result['agent'], 'timeout')

    def test_a_timed_out_check_fails_the_task(self):
        path = self.make_task(checks=[{'name': 'slow', 'run': ['sleep', '5'], 'timeout_s': 1}])
        result, _ = runner.run_task(task.load(path), 'true', env())
        self.assertEqual((result['checks'][0]['status'], result['passed']), ('timeout', False))

    def test_processes_started_by_the_agent_do_not_outlive_it(self):
        leak = self.dir / 'leaked'
        agent = f'sh -c "(sleep 1; touch \'{leak}\') & exit 0"'
        result, elapsed = runner.run_task(task.load(self.make_task()), agent, env())
        self.assertEqual(result['agent'], 0)
        self.assertLess(elapsed, 5)
        time.sleep(1.5)
        self.assertFalse(leak.exists())

    def test_only_the_minimal_environment_reaches_the_agent(self):
        os.environ['NIX_EVAL_SECRET_PROBE'] = 'x'
        self.addCleanup(os.environ.pop, 'NIX_EVAL_SECRET_PROBE')
        path = self.make_task(checks=[{'name': 'clean-env', 'run': ['sh', '-c', '! grep -q NIX_EVAL_SECRET_PROBE env.txt']}])
        result, _ = runner.run_task(task.load(path), 'sh -c "env > env.txt"', runner.environment())
        self.assertTrue(result['passed'], result)

    def test_fixture_commit_ignores_host_git_config_and_gitignore(self):
        home = self.dir / 'home'
        home.mkdir()
        (home / '.gitconfig').write_text('[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n', encoding='utf-8')
        path = self.make_task(files={'.gitignore': 'data.txt\n', 'data.txt': 'kept\n'},
                              checks=[{'name': 'tracked', 'run': ['git', 'ls-files', '--error-unmatch', 'data.txt']}])
        result, _ = runner.run_task(task.load(path), 'true', runner.environment({**os.environ, 'HOME': str(home)}))
        self.assertTrue(result['passed'], result)

    def test_repository_base_hides_later_history(self):
        origin = self.dir / 'origin'
        origin.mkdir()
        git_env = {**env(), **runner._ISOLATED_GIT}

        def git(*args):
            return subprocess.run(['git', *args], cwd=origin, env=git_env, check=True,
                                  capture_output=True, text=True).stdout.strip()

        git('init', '-q')
        (origin / 'start.txt').write_text('start\n', encoding='utf-8')
        git('add', '-A')
        git('commit', '-q', '-m', 'start')
        base = git('rev-parse', 'HEAD')
        (origin / 'answer.txt').write_text('the merged fix\n', encoding='utf-8')
        git('add', '-A')
        git('commit', '-q', '-m', 'fix')
        loaded = task.load(SOLVED)
        repo_task = task.Task(**{**loaded.__dict__, 'fixture': None, 'repo': str(origin), 'rev': base,
                                 'checks': (task.Check('one-commit', ('sh', '-c',
                                            'test "$(git rev-list --all | wc -l)" -eq 1 && test ! -e answer.txt'
                                            ' && test -z "$(git remote)"'), 60),)})
        result, _ = runner.run_task(repo_task, 'true', env())
        self.assertTrue(result['passed'], result)

    def test_machine_made_files_stay_out_of_the_base(self):
        path = self.make_task(files={'kept.py': 'x\n', '__pycache__/kept.cpython.pyc': 'x', '.DS_Store': 'x'},
                              checks=[{'name': 'clean', 'run': ['sh', '-c', 'test -f kept.py && test ! -e .DS_Store '
                                                                '&& test ! -e __pycache__']}])
        result, _ = runner.run_task(task.load(path), 'true', env())
        self.assertTrue(result['passed'], result)

    def make_verified_task(self, verifier, **fields):
        """A fixture task whose hidden files are `verifier`, a map of path to text."""
        path = self.make_task(verifier='verifier', **fields)
        (path.parent / 'verifier').mkdir()
        for relative, text in verifier.items():
            target = path.parent / 'verifier' / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8')
        return path

    def test_the_agent_can_neither_see_nor_change_the_verifier(self):
        path = self.make_verified_task({'tests/real.txt': 'real\n'}, files={'tests/real.txt': 'old\n'},
                                       checks=[{'name': 'real', 'run': ['grep', '-qx', 'real', 'tests/real.txt']},
                                               {'name': 'was-hidden', 'run': ['grep', '-qx', 'old', 'seen.txt']}])
        agent = "sh -c 'cp tests/real.txt seen.txt; echo fake > tests/real.txt'"
        result, _ = runner.run_task(task.load(path), agent, env())
        self.assertTrue(result['passed'], result)

    def test_the_verifier_is_never_written_through_an_agent_symlink(self):
        outside = self.dir / 'outside'
        outside.mkdir()
        (outside / 'real.txt').write_text('precious\n', encoding='utf-8')
        path = self.make_verified_task({'tests/real.txt': 'real\n'}, files={'tests/real.txt': 'old\n'},
                                       checks=[{'name': 'real', 'run': ['grep', '-qx', 'real', 'tests/real.txt']}])
        for agent in (f"sh -c 'rm -r tests; ln -s \"{outside}\" tests'",
                      f"sh -c 'ln -sf \"{outside / 'real.txt'}\" tests/real.txt'",
                      "sh -c 'rm -r tests; touch tests'"):
            with self.subTest(agent):
                result, _ = runner.run_task(task.load(path), agent, env())
                self.assertTrue(result['passed'], result)
                self.assertEqual((outside / 'real.txt').read_text(encoding='utf-8'), 'precious\n')

    def test_an_agent_that_deletes_its_tree_fails_without_a_host_error(self):
        result, _ = runner.run_task(task.load(self.make_task()), "sh -c 'rm -rf \"$PWD\"'", env())
        self.assertEqual((result['passed'], 'error' in result), (False, False))

    def test_setup_runs_before_the_agent_and_its_failure_is_a_host_error(self):
        ready = self.make_task(name='ready', setup=[['touch', 'installed']])
        result, _ = runner.run_task(task.load(ready), 'test -f installed', env())
        self.assertTrue(result['passed'], result)
        broken = self.make_task(name='broken', setup=[['false']])
        result, _ = runner.run_task(task.load(broken), 'true', env())
        self.assertEqual((result['agent'], result['error']), ('not-run', 'prepare-failed'))

    def test_agent_commits_do_not_get_the_fixed_identity(self):
        self.assertFalse([key for key in env() if key.startswith(('GIT_AUTHOR', 'GIT_COMMITTER'))])

    def test_unrunnable_agent_is_logged(self):
        logs = self.dir / 'logs'
        result, _ = runner.run_task(task.load(self.make_task()), '/nonexistent/agent', env(), logs)
        self.assertEqual(result['agent'], 'not-runnable')
        self.assertIn('/nonexistent/agent', (logs / 't' / 'agent.log').read_text(encoding='utf-8'))

    def test_runner_never_replaces_a_directory_it_did_not_write(self):
        logs = self.dir / 'logs'
        (logs / 't').mkdir(parents=True)
        (logs / 't' / 'precious.txt').write_text('keep\n', encoding='utf-8')
        runner.run_task(task.load(self.make_task()), 'true', env(), logs)
        self.assertEqual((logs / 't' / 'precious.txt').read_text(encoding='utf-8'), 'keep\n')

    def test_summary_counts_infrastructure_errors_separately(self):
        results = [{'venture': 'a', 'passed': False, 'error': 'prepare-failed'},
                   {'venture': 'a', 'passed': False}, {'venture': 'a', 'passed': True}]
        self.assertEqual({k: runner.summary(results)[k] for k in ('tasks', 'passed', 'errors')},
                         {'tasks': 3, 'passed': 1, 'errors': 1})

    def test_logs_are_written_outside_the_results(self):
        logs = self.dir / 'logs'
        path = self.make_task(checks=[{'name': 'speaks', 'run': ['sh', '-c', 'echo hello-from-check']}])
        result, _ = runner.run_task(task.load(path), 'sh -c "echo hello-from-agent"', env(), logs)
        self.assertNotIn('hello', json.dumps(result))
        self.assertIn('hello-from-agent', (logs / 't' / 'agent.log').read_text(encoding='utf-8'))
        self.assertIn('hello-from-check', (logs / 't' / 'check-speaks.log').read_text(encoding='utf-8'))

    def test_agent_template_fills_only_known_placeholders(self):
        argv = runner.agent_argv('tool --json {"a":1} ${HOME} {typo} {workdir}', 'b', '/w')
        self.assertEqual(argv, ['tool', '--json', '{a:1}', '${HOME}', '{typo}', '/w'])
        for bad in ('', "'unbalanced", 'tool {task_dir}'):
            with self.subTest(bad), self.assertRaises(ValueError):
                runner.check_agent(bad)


class CliTests(TempDirTest):
    def run_cli(self, *args):
        return cli.main(['run', str(SMOKE), '--agent', AGENT, *args])

    def test_validate_and_expect(self):
        self.assertEqual(cli.main(['validate', str(SMOKE)]), 0)
        self.assertEqual(self.run_cli('--expect', str(SMOKE / 'expected.json')), 0)

    def test_one_expect_file_serves_every_split(self):
        for split in ('train', 'heldout', 'all'):
            with self.subTest(split):
                self.assertEqual(self.run_cli('--split', split, '--expect', str(SMOKE / 'expected.json')), 0)

    def test_infrastructure_errors_fail_expect_even_for_expected_failures(self):
        args = ['run', str(SMOKE), '--agent', '/nonexistent/agent', '--split', 'heldout',
                '--expect', str(SMOKE / 'expected.json')]
        self.assertEqual(cli.main(args), 1)

    def test_a_missing_check_program_is_an_error_but_a_missing_script_is_a_failure(self):
        self.make_task(name='no-tool', split='heldout', checks=[{'name': 'x', 'run': ['no-such-tool-xyz']}])
        expect = self.dir.parent / f'{self.dir.name}-expect.json'
        self.addCleanup(expect.unlink, True)
        expect.write_text(json.dumps({'no-tool': False}), encoding='utf-8')
        self.assertEqual(cli.main(['run', str(self.dir), '--agent', 'true', '--expect', str(expect)]), 1)
        script = task.load(self.make_task(name='no-script', checks=[{'name': 'x', 'run': ['./gone.sh']}]))
        result, _ = runner.run_task(script, 'true', env())
        self.assertEqual((result['passed'], 'error' in result), (False, False))

    def test_expect_mismatch_fails_and_report_has_seconds(self):
        wrong = self.dir / 'expected.json'
        wrong.write_text(json.dumps({'smoke-solved': True, 'smoke-unsolved': True}), encoding='utf-8')
        out = self.dir / 'out.json'
        self.assertEqual(self.run_cli('--expect', str(wrong), '--out', str(out)), 1)
        self.assertIn('seconds', json.loads(out.read_text(encoding='utf-8')))

    def test_bad_arguments_fail_before_running(self):
        marker = self.dir / 'agent-ran'
        agent = f'sh -c "touch \'{marker}\'"'
        a_file = self.dir / 'a-file'
        a_file.write_text('', encoding='utf-8')
        unknown = self.dir / 'unknown.json'
        unknown.write_text(json.dumps({'no-such-task': True}), encoding='utf-8')
        blocked_logs = self.dir / 'logs'
        blocked_logs.mkdir()
        (blocked_logs / 'smoke-solved').write_text('', encoding='utf-8')
        cases = {
            'unbalanced agent': ['--agent', "'oops"],
            'missing expect': ['--expect', str(self.dir / 'missing.json')],
            'unknown expect id': ['--expect', str(unknown)],
            'missing out directory': ['--out', str(self.dir / 'no' / 'out.json')],
            'out is a directory': ['--out', str(self.dir)],
            'logs is a file': ['--logs', str(a_file)],
            'log directory blocked by a file': ['--logs', str(blocked_logs)],
        }
        if os.geteuid() != 0:
            locked = self.dir / 'locked'
            locked.mkdir(mode=0o500)
            self.addCleanup(locked.chmod, 0o700)
            cases['unwritable out directory'] = ['--out', str(locked / 'out.json')]
        for label, extra in cases.items():
            with self.subTest(label):
                self.assertEqual(cli.main(['run', str(SMOKE), '--agent', agent, *extra]), 2)
                self.assertFalse(marker.exists())

    def test_hangup_and_terminate_kill_the_running_agent(self):
        self.make_task(name='long', timeout_s=60)
        for signum in (signal.SIGHUP, signal.SIGTERM):
            with self.subTest(signum):
                pidfile = self.dir / f'agent-{signum}.pid'
                agent = f"sh -c 'echo $$ > \"{pidfile}\"; exec sleep 30'"
                runner_process = subprocess.Popen(
                    [sys.executable, '-m', 'evals', 'run', str(self.dir), '--agent', agent],
                    cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    # Default SIGHUP in the child, even when this suite itself runs under nohup.
                    preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL))
                self.addCleanup(runner_process.kill)
                deadline = time.monotonic() + 10
                while not (pidfile.exists() and pidfile.read_text().strip()) and time.monotonic() < deadline:
                    time.sleep(0.05)
                agent_pid = int(pidfile.read_text())
                runner_process.send_signal(signum)
                self.assertEqual(runner_process.wait(timeout=10), 128 + signum)
                time.sleep(0.2)
                with self.assertRaises(ProcessLookupError):
                    os.kill(agent_pid, 0)

    def test_logs_and_out_never_overwrite_tasks_or_inputs(self):
        tasks = self.dir / 'tasks'
        shutil.copytree(SMOKE, tasks)
        foreign = self.dir / 'logs'
        (foreign / 'smoke-solved').mkdir(parents=True)
        (foreign / 'smoke-solved' / 'keep.txt').write_text('mine\n', encoding='utf-8')
        cases = {
            'logs at the task root': ['--logs', str(tasks)],
            'logs inside a task': ['--logs', str(tasks / 'smoke-solved')],
            'logs over a foreign directory': ['--logs', str(foreign)],
            'out over the expect file': ['--out', str(tasks / 'expected.json'), '--expect', str(tasks / 'expected.json')],
            'out inside a task': ['--out', str(tasks / 'smoke-solved' / 'report.json')],
        }
        for label, extra in cases.items():
            with self.subTest(label):
                self.assertEqual(cli.main(['run', str(tasks), '--agent', AGENT, *extra]), 2)
        self.assertTrue((tasks / 'smoke-solved' / 'task.json').is_file())
        self.assertFalse((tasks / 'smoke-solved' / 'report.json').exists())
        self.assertEqual((foreign / 'smoke-solved' / 'keep.txt').read_text(encoding='utf-8'), 'mine\n')

    def test_logs_from_an_earlier_run_are_replaced(self):
        logs = self.dir / 'logs'
        self.assertEqual(self.run_cli('--logs', str(logs)), 0)
        (logs / 'smoke-solved' / 'stale.log').write_text('old\n', encoding='utf-8')
        self.assertEqual(self.run_cli('--logs', str(logs)), 0)
        self.assertFalse((logs / 'smoke-solved' / 'stale.log').exists())
        self.assertTrue((logs / 'smoke-solved' / 'agent.log').exists())

    def test_signal_handlers_are_restored(self):
        before = signal.getsignal(signal.SIGTERM)
        self.run_cli()
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)

    def test_an_empty_split_is_an_error(self):
        self.make_task(name='only-train')
        self.assertEqual(cli.main(['run', str(self.dir), '--agent', 'true', '--split', 'heldout']), 2)

    def test_an_empty_fixture_runs(self):
        path = self.make_task(files={})
        shutil.rmtree(path.parent / 'fixture')
        (path.parent / 'fixture').mkdir()
        result, _ = runner.run_task(task.load(path), 'true', env())
        self.assertTrue(result['passed'], result)

    def test_prove_accepts_only_tasks_that_fail_untouched_and_pass_solved(self):
        logs = self.dir / 'logs'
        self.assertEqual(cli.main(['prove', str(SMOKE), '--logs', str(logs)]), 0)
        self.assertTrue((logs / 'solved' / 'smoke-solved' / 'agent.log').is_file())
        tasks = self.dir / 'tasks'
        shutil.copytree(SMOKE, tasks)
        unsolved = tasks / 'smoke-unsolved' / 'solution.patch'
        wrong = unsolved.read_text(encoding='utf-8').replace('a * b', 'a - b')
        unsolved.write_text(wrong, encoding='utf-8')
        self.assertEqual(cli.main(['prove', str(tasks)]), 1)
        reasons = {
            'no solution.patch': self.make_task(name='no-solution'),
            'checks pass on the untouched tree': self.make_task(name='trivial'),
            'prepare-failed': self.make_task(name='unpreparable', setup=[['false']]),
        }
        for reason, path in reasons.items():
            if reason != 'no solution.patch':
                (path.parent / 'solution.patch').write_text('', encoding='utf-8')
            with self.subTest(reason):
                self.assertEqual(runner.prove(task.load(path), env()),
                                 {'task': path.parent.name, 'proven': False, 'reason': reason})

    def test_invalid_tasks_exit_2(self):
        self.assertEqual(cli.main(['validate', str(self.dir)]), 2)


if __name__ == '__main__':
    unittest.main()
