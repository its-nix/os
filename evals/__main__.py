"""Command line: `python3 -m evals validate|prove|run`."""
import argparse
import json
import os
import signal
import sys
import tempfile
from pathlib import Path

from evals import runner, task


def _parser():
    parser = argparse.ArgumentParser(prog='python3 -m evals', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    validate = commands.add_parser('validate', help='check task files without running anything')
    validate.add_argument('roots', nargs='+', type=Path)
    prove = commands.add_parser('prove', help='check that each task fails untouched and passes with its solution.patch')
    prove.add_argument('roots', nargs='+', type=Path)
    prove.add_argument('--logs', type=Path, help='keep the output of both runs of each task here')
    prove.set_defaults(agent='true', split='all', out=None, expect=None)
    run = commands.add_parser('run', help='run tasks with an agent command')
    run.add_argument('roots', nargs='+', type=Path)
    run.add_argument('--agent', required=True,
                     help='agent command; placeholders: ' + ', '.join('{' + p + '}' for p in runner.PLACEHOLDERS))
    run.add_argument('--split', choices=('all', *task.SPLITS), default='all')
    run.add_argument('--out', type=Path, help='write the full report as JSON to this file')
    run.add_argument('--logs', type=Path, help='copy each task\'s prepare, agent and check output here')
    run.add_argument('--expect', type=Path,
                     help='JSON map of task id to expected pass (true/false) for the selected tasks; '
                          'exit 1 on any mismatch')
    return parser


def _load_expect(path):
    try:
        expected = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f'unreadable --expect file: {error}') from error
    if not isinstance(expected, dict) or not all(isinstance(v, bool) for v in expected.values()):
        raise ValueError('--expect must map task ids to true or false')
    return expected


def _probe_writable(directory, flag):
    """Create and remove one file in `directory`, so an unusable target fails before the run."""
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.nix-eval-probe-'):
            pass
    except OSError as error:
        raise ValueError(f'{flag} is not writable: {error}') from error


def _preflight(args, tasks):
    """Check everything that can fail cheaply before an expensive run.

    Return the expectations for the selected tasks only. An expected ID that is no known
    task is an error; a known task outside the selected split is ignored.
    """
    runner.check_agent(args.agent)
    selected = runner.select(tasks, args.split)
    if not selected:
        raise ValueError(f'no task is in split {args.split!r}')
    task_dirs = [t.directory.resolve() for t in tasks]
    if args.logs:
        logs = args.logs.resolve()
        if any(logs == d or logs in d.parents or d in logs.parents for d in task_dirs):
            raise ValueError(f'--logs must not be inside, or contain, a task directory: {args.logs}')
        try:
            args.logs.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ValueError(f'--logs cannot be used: {error}') from error
        _probe_writable(args.logs, '--logs')
        blocked = [t.id for t in selected if not runner.reusable_log_target(args.logs / t.id)]
        if blocked:
            raise ValueError(f'--logs holds entries this runner did not write, where task logs go: {blocked}')
    if args.out:
        if args.out.is_dir() or not args.out.parent.is_dir():
            raise ValueError(f'--out must be a file in an existing directory: {args.out}')
        out = args.out.resolve()
        inputs = {args.expect.resolve()} if args.expect else set()
        if out in inputs or any(d in out.parents for d in task_dirs):
            raise ValueError(f'--out must not overwrite an input or sit inside a task directory: {args.out}')
        if args.out.exists() and not os.access(args.out, os.W_OK):
            raise ValueError(f'--out is not writable: {args.out}')
        _probe_writable(args.out.parent, '--out')
    if not args.expect:
        return None
    expected = _load_expect(args.expect)
    unknown = sorted(set(expected) - {t.id for t in tasks})
    if unknown:
        raise ValueError(f'--expect names unknown tasks: {unknown}')
    ids = {t.id for t in selected}
    return {key: value for key, value in expected.items() if key in ids}


def _terminate(signum, frame):
    raise SystemExit(128 + signum)


def _unwind_on_signals():
    """Make SIGTERM and SIGHUP unwind like Ctrl-C, so the running command's process group is
    still killed. An ignored SIGHUP (as under `nohup`) stays ignored. Return the old handlers."""
    previous = {}
    for signum in (signal.SIGTERM, signal.SIGHUP):
        old = signal.getsignal(signum)
        if signum == signal.SIGHUP and old == signal.SIG_IGN:
            continue
        previous[signum] = old
        signal.signal(signum, _terminate)
    return previous


def _prove(args, tasks):
    results = []
    for item in tasks:
        results.append(runner.prove(item, runner.environment(), args.logs))
        print(json.dumps(results[-1], sort_keys=True), flush=True)
    proven = sum(r['proven'] for r in results)
    print(f'{proven} of {len(results)} tasks proven')
    return 0 if proven == len(results) else 1


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        tasks = task.discover(args.roots)
    except task.TaskError as error:
        print(f'invalid tasks: {error}', file=sys.stderr)
        return 2
    if args.command == 'validate':
        print(f'{len(tasks)} valid tasks')
        return 0
    try:
        expected = _preflight(args, tasks)
    except ValueError as error:
        print(f'invalid arguments: {error}', file=sys.stderr)
        return 2
    previous = _unwind_on_signals()
    try:
        if args.command == 'prove':
            return _prove(args, tasks)
        results, seconds = runner.run(tasks, args.agent, runner.environment(), args.split, args.logs,
                                      on_result=lambda r: print(json.dumps(r, sort_keys=True), flush=True))
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    report = {'summary': runner.summary(results), 'results': results, 'seconds': seconds}
    print(json.dumps(report['summary'], sort_keys=True))
    if args.out:
        try:
            args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        except OSError as error:
            print(f'report not written: {error}', file=sys.stderr)
            return 2
    broken = [r['task'] for r in results if 'error' in r]
    if broken:
        print(f'infrastructure errors, so results cannot be judged: {broken}', file=sys.stderr)
        return 1
    if expected is not None:
        actual = {r['task']: r['passed'] for r in results}
        if actual != expected:
            print(f'unexpected results: expected {expected}, got {actual}', file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
