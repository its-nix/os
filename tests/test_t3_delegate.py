import fcntl
import importlib.util
import io
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'skills/t3-delegate/scripts/launch_guard.py'
SKILL = ROOT / 'skills/t3-delegate/SKILL.md'
PR = 'https://github.com/example/repo/pull/7'
INSTRUCTION = 'Make the booking export include refunds.\n\nKeep the CSV columns unchanged.'
CHECK = 'python3 -m unittest tests.test_export passes'
HEAD = 'a' * 40
ATTESTED = f'Independent-review: APPROVE by claude-sonnet-5-5 at {HEAD} builders=gpt-6.2-sol'

spec = importlib.util.spec_from_file_location('launch_guard', TOOL)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class GuardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        patch = mock.patch.dict(os.environ, {'HERMES_HOME': str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)
        self.record_path = self.home / 'ventures/acme/t3/t_card1.json'
        self.instruction = self.home / 'instruction.md'
        self.instruction.write_text(INSTRUCTION + '\n')
        self.message = self.home / 'message.md'
        self.message.write_text(f'Original instruction:\n\n{INSTRUCTION}\n\nAcceptance checks:\n- {CHECK}\n')

    def brief(self):
        """The orchestration flags every new launch carries."""
        return ('--instruction-file', str(self.instruction), '--acceptance', CHECK)

    def expire_order(self):
        """Age the current attempt past the settle window, as if 30 minutes had passed."""
        record = json.loads(self.record_path.read_text())
        for key in ('attemptStartedAt', 'createdAt', 'lastDispatchAt'):
            if key in record:
                record[key] = '2000-01-01T00:00:00Z'
        self.record_path.write_text(json.dumps(record))

    def run_guard(self, *argv, timeout=None):
        """In-process call; returns (exit code, stdout JSON or text, stderr JSON or text)."""
        argv = list(argv)
        if timeout is not None:
            argv = ['--lock-timeout', str(timeout)] + argv
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = guard.main(argv)
            except SystemExit as exit_:
                code = exit_.code
        return code, self.parse(out.getvalue()), self.parse(err.getvalue())

    @staticmethod
    def parse(text):
        try:
            return json.loads(text)
        except ValueError:
            return text

    def ids(self, command, *extra):
        return (command, '--venture', 'acme', '--card', 't_card1', *extra)

    def begin(self, *extra, **kw):
        if '--recover' not in extra:
            extra = ('--project', 'proj-1', *self.brief(), *extra)
        return self.run_guard(*self.ids('begin', *extra), **kw)

    @staticmethod
    def branch_of(attempt):
        return 'acme/t_card1' if attempt == 1 else f'acme/t_card1-r{attempt}'

    def launch(self, thread='thr-1', *extra, attempt=1, project='proj-1', branch=None):
        return self.run_guard(*self.ids('launched', '--attempt', str(attempt), '--thread-id', thread,
                                        '--project', project, '--branch', branch or self.branch_of(attempt),
                                        '--provider', 'codex', '--message-file', str(self.message), *extra))

    def complete(self, *extra, attempt=1):
        return self.run_guard(*self.ids('complete', '--attempt', str(attempt), *extra))

    def stored(self):
        return json.loads(self.record_path.read_text())


class DoubleLaunchTests(GuardCase):
    def test_first_begin_launches_and_second_is_refused_in_every_state(self):
        code, out, _ = self.begin()
        self.assertEqual(0, code)
        self.assertEqual('launch', out['action'])
        self.assertEqual('acme/t_card1', out['branch'])
        before = self.record_path.read_text()

        code, _, err = self.begin()  # intent, no thread yet: retry after a crash before the launch reply
        self.assertEqual(3, code)
        self.assertEqual('replay_launch', err['action'])
        self.assertEqual(before, self.record_path.read_text())

        self.launch()
        code, _, err = self.begin()
        self.assertEqual(3, code)
        self.assertEqual(('read_thread', 'thr-1'), (err['action'], err['threadId']))
        self.assertIn('Do not call t3_thread_launch', err['next'])

        self.complete('--pr', PR)
        code, _, err = self.begin()
        self.assertEqual((3, 'completed', PR), (code, err['status'], err['prUrl']))

    def test_other_cards_and_ventures_are_independent(self):
        self.begin()
        self.assertEqual(0, self.run_guard('begin', '--venture', 'acme', '--card', 't_other', '--project', 'p', *self.brief())[0])
        self.assertEqual(0, self.run_guard('begin', '--venture', 'beta', '--card', 't_card1', '--project', 'p', *self.brief())[0])

    def test_invalid_ids_are_rejected_without_touching_disk(self):
        for venture, card in (('..', 'c'), ('acme', '../x'), ('acme', 'a/b'), ('', 'c'), ('acme', '.hidden')):
            code, _, err = self.run_guard('begin', '--venture', venture, '--card', card, '--project', 'p')
            self.assertEqual(2, code, (venture, card))
        self.assertFalse((self.home / 'ventures').exists())


class RecoveryTests(GuardCase):
    def test_recover_needs_reason_and_an_existing_record(self):
        code, _, _ = self.begin('--recover', '--attempt', '1', '--reason', 'x')
        self.assertEqual(4, code)  # nothing to recover
        self.begin()
        self.launch()
        code, _, err = self.begin('--recover', '--attempt', '1')
        self.assertEqual(2, code)
        self.assertIn('--reason', err['error'])
        self.assertEqual('launched', self.stored()['status'])

    def test_recover_archives_old_attempt_and_allows_one_new_launch(self):
        self.begin()
        self.launch()
        code, out, _ = self.begin('--recover', '--attempt', '1', '--reason', 'thread read: harness crashed, no commits')
        self.assertEqual(0, code)
        self.assertEqual((2, 'acme/t_card1-r2'), (out['attempt'], out['branch']))
        data = self.stored()
        self.assertEqual(('intent', None), (data['status'], data['threadId']))
        self.assertEqual('thr-1', data['history'][0]['threadId'])
        self.assertIn('harness crashed', data['history'][0]['reason'])
        self.assertEqual(3, self.begin()[0])  # the recovery launch is guarded too
        self.assertEqual(0, self.launch('thr-2', attempt=2)[0])
        self.assertEqual('thr-2', self.stored()['threadId'])


class SharedRootTests(GuardCase):
    def test_profile_home_and_shared_root_use_one_record_and_one_lock(self):
        profile = self.home / 'profiles/acme'
        profile.mkdir(parents=True)
        self.assertEqual(0, self.begin()[0])  # from the shared Hermes root
        with mock.patch.dict(os.environ, {'HERMES_HOME': str(profile)}):
            code, _, err = self.begin()  # same card from the venture profile
            self.assertEqual(3, code)
            self.assertEqual('replay_launch', err['action'])
            self.assertEqual(0, self.launch('thr-1')[0])
            self.assertEqual('thr-1', self.stored()['threadId'])
        self.assertFalse((profile / 'ventures').exists())
        self.assertEqual(1, len(list(self.home.rglob('t_card1.json'))))

    def test_first_begin_from_a_profile_lands_in_the_shared_root(self):
        profile = self.home / 'profiles/acme'
        profile.mkdir(parents=True)
        with mock.patch.dict(os.environ, {'HERMES_HOME': str(profile)}):
            self.assertEqual(0, self.begin()[0])
        self.assertTrue(self.record_path.exists())
        self.assertEqual(3, self.begin()[0])  # root sees it

    def test_lock_is_shared_between_root_and_profile(self):
        profile = self.home / 'profiles/acme'
        profile.mkdir(parents=True)
        lock = self.home / 'ventures/acme/t3/t_card1.lock'
        lock.parent.mkdir(parents=True)
        with open(lock, 'a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            with mock.patch.dict(os.environ, {'HERMES_HOME': str(profile)}):
                self.assertEqual(5, self.begin(timeout=0.2)[0])


class AttemptFenceTests(GuardCase):
    def recover(self, attempt, *extra):
        return self.begin('--recover', '--attempt', str(attempt), '--reason', 'read old thread: dead', *extra)

    def test_two_recoveries_from_the_same_old_thread_authorize_one_launch(self):
        self.begin()
        self.launch('thr-old')
        self.assertEqual(0, self.recover(1)[0])
        code, _, err = self.recover(1)  # second recovery based on the same old thread
        self.assertEqual(4, code)
        self.assertIn('stale attempt 1', err['error'])
        data = self.stored()
        self.assertEqual((2, 1), (data['attempt'], len(data['history'])))
        self.assertEqual('acme/t_card1-r2', data['branch'])

    def test_recover_requires_the_attempt_it_reconciled(self):
        self.begin()
        self.launch()
        code, _, err = self.begin('--recover', '--reason', 'read it')
        self.assertEqual(2, code)
        self.assertIn('--attempt', err['error'])
        self.assertEqual(4, self.recover(2)[0])  # a future attempt is not the current one either
        self.assertEqual(1, self.stored()['attempt'])

    def test_late_launched_for_old_attempt_cannot_bind_the_new_attempt(self):
        self.begin()
        self.launch('thr-old')
        self.recover(1)
        code, _, err = self.launch('thr-late', attempt=1)
        self.assertEqual(4, code)
        self.assertEqual(2, err['currentAttempt'])
        data = self.stored()
        self.assertEqual(('intent', None), (data['status'], data['threadId']))
        self.assertEqual(0, self.launch('thr-new', attempt=2)[0])
        self.assertEqual('thr-new', self.stored()['threadId'])

    def test_stale_complete_is_rejected(self):
        self.begin()
        self.launch('thr-old')
        self.recover(1)
        self.launch('thr-new', attempt=2)
        code, _, err = self.complete('--pr', PR, '--ci', 'green', attempt=1)
        self.assertEqual(4, code)
        self.assertIn('stale attempt 1', err['error'])
        self.assertIsNone(self.stored()['prUrl'])
        self.assertEqual(0, self.complete('--pr', PR, attempt=2)[0])

    def test_launched_and_complete_require_an_attempt(self):
        self.begin()
        for command in (('launched', '--thread-id', 'thr-1', '--project', 'proj-1', '--branch', 'acme/t_card1'), ('complete', '--pr', PR)):
            code, _, _ = self.run_guard(*self.ids(*command))
            self.assertEqual(2, code)
        self.assertEqual('intent', self.stored()['status'])

    def test_ambiguous_launch_stays_pending_until_confirmed(self):
        self.begin()  # intent recorded, reply lost: a thread may exist unrecorded
        code, _, err = self.recover(1)
        self.assertEqual(3, code)
        self.assertEqual('replay_launch', err['action'])
        self.assertIn('--confirm-no-thread', err['next'])
        data = self.stored()
        self.assertEqual((1, 'intent', []), (data['attempt'], data['status'], data['history']))
        self.assertEqual(3, self.begin()[0])
        self.assertEqual(3, self.recover(1, '--confirm-no-thread')[0])  # order still live: hold
        self.expire_order()
        self.assertEqual(0, self.recover(1, '--confirm-no-thread')[0])
        self.assertEqual(2, self.stored()['attempt'])
        code, _, err = self.launch('thr-found-late', attempt=1)  # the ambiguous launch surfaces after recovery
        self.assertEqual(4, code)
        self.assertEqual('intent', self.stored()['status'])


class BindingTests(GuardCase):
    """Finding 1: a thread from another attempt, project or branch cannot be attached to this attempt."""

    def test_old_attempts_thread_cannot_be_attached_to_a_new_attempt(self):
        self.begin()
        self.launch('thr-old')
        self.assertEqual(0, self.begin('--recover', '--attempt', '1', '--reason', 'dead')[0])
        code, _, err = self.launch('thr-old', attempt=2)  # the title search found attempt 1's thread
        self.assertEqual(4, code)
        self.assertIn('earlier attempt', err['error'])
        data = self.stored()
        self.assertEqual(('intent', None), (data['status'], data['threadId']))
        self.assertEqual(0, self.launch('thr-new', attempt=2)[0])

    def test_begin_issues_project_branch_and_client_request_id(self):
        code, out, _ = self.begin()
        self.assertEqual((0, 'proj-1', 'acme/t_card1', 'nix:acme:t_card1:a1'),
                         (code, out['project'], out['branch'], out['clientRequestId']))
        self.launch()
        code, out, _ = self.begin('--recover', '--attempt', '1', '--reason', 'dead')
        self.assertEqual((0, 'proj-1', 'acme/t_card1-r2', 'nix:acme:t_card1:a2'),
                         (code, out['project'], out['branch'], out['clientRequestId']))

    def test_launched_must_name_the_branch_and_project_it_bound(self):
        self.begin()
        for kwargs, label in (({'branch': 'acme/t_card1-r2'}, 'branch'), ({'project': 'proj-other'}, 'project')):
            code, _, err = self.launch('thr-x', **kwargs)
            self.assertEqual(4, code)
            self.assertIn(f'{label} mismatch', err['error'])
            self.assertEqual(('proj-1', 'acme/t_card1'), (err['expectedProject'], err['expectedBranch']))
        self.assertEqual('intent', self.stored()['status'])
        for omitted in ('--project', '--branch'):
            argv = list(self.ids('launched', '--attempt', '1', '--thread-id', 'thr-x', '--project', 'proj-1',
                                 '--branch', 'acme/t_card1'))
            at = argv.index(omitted)
            del argv[at:at + 2]
            self.assertEqual(2, self.run_guard(*argv)[0], omitted)

    def test_begin_requires_a_project(self):
        self.assertEqual(2, self.run_guard(*self.ids('begin'))[0])
        self.assertFalse(self.record_path.exists())


class LostReplyTests(GuardCase):
    """Finding 2: a lost reply is replayed with the same clientRequestId; a stale confirmation is refused."""

    def test_unresolved_launch_stays_pending_and_replays_with_the_same_request_id(self):
        _, first, _ = self.begin()
        code, _, err = self.begin()  # reply lost, restart: replay, do not start another attempt
        self.assertEqual((3, 'replay_launch'), (code, err['action']))
        self.assertEqual((first['clientRequestId'], first['project'], first['branch']),
                         (err['clientRequestId'], err['project'], err['branch']))
        self.assertIn('Replay t3_thread_launch', err['next'])
        self.assertEqual(1, self.stored()['attempt'])
        self.assertEqual(0, self.launch('thr-1')[0])  # the replay returned the one thread

    def test_confirm_no_thread_is_rejected_once_a_thread_is_recorded(self):
        self.begin()  # title search finds nothing ...
        self.launch('thr-late')  # ... then the thread is recorded before the operator acts on that search
        code, _, err = self.begin('--recover', '--attempt', '1', '--reason', 'search found none', '--confirm-no-thread')
        self.assertEqual(3, code)
        self.assertIn('stale', err['error'])
        data = self.stored()
        self.assertEqual((1, 'launched', 'thr-late', []), (data['attempt'], data['status'], data['threadId'], data['history']))

    def test_confirm_no_thread_is_rejected_on_a_completed_attempt_too(self):
        self.begin()
        self.launch()
        self.complete('--pr', PR)
        code, _, _ = self.begin('--recover', '--attempt', '1', '--reason', 'x', '--confirm-no-thread')
        self.assertEqual(3, code)
        self.assertEqual(1, self.stored()['attempt'])


class SettleWindowTests(GuardCase):
    def test_threadless_recovery_waits_for_the_launch_window(self):
        self.assertEqual(0, self.begin()[0])
        with mock.patch.object(guard, 'SETTLE_SECONDS', 1800):
            code, _, err = self.begin('--recover', '--attempt', '1', '--reason', 'search found none',
                                      '--confirm-no-thread')
        self.assertEqual(3, code)
        self.assertIn('may still be accepted', err['error'])
        record = json.loads(self.record_path.read_text())
        self.assertEqual((1, 'intent', []), (record['attempt'], record['status'], record['history']))

    def test_threadless_recovery_proceeds_after_the_window(self):
        self.assertEqual(0, self.begin()[0])
        self.expire_order()
        with mock.patch.object(guard, 'SETTLE_SECONDS', 1800):
            code, out, _ = self.begin('--recover', '--attempt', '1', '--reason', 'search found none',
                                      '--confirm-no-thread')
        self.assertEqual(0, code)
        self.assertEqual(2, out['attempt'])


class ReplayWindowTests(GuardCase):
    def age(self, seconds):
        record = self.stored()
        stamp = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime('%Y-%m-%dT%H:%M:%SZ')
        record['attemptStartedAt'] = record['createdAt'] = stamp
        self.record_path.write_text(json.dumps(record))

    def test_replay_is_offered_only_in_the_first_half_of_the_window(self):
        self.assertEqual(0, self.begin()[0])
        self.age(guard.REPLAY_SECONDS - 60)
        self.assertEqual('replay_launch', self.begin()[2]['action'])
        self.age(guard.REPLAY_SECONDS + 60)
        code, _, err = self.begin()
        self.assertEqual((3, 'reconcile'), (code, err['action']))  # expired order is never replayed

    def test_recovery_waits_a_full_window_after_the_last_possible_replay(self):
        self.assertEqual(0, self.begin()[0])
        self.age(guard.SETTLE_SECONDS - 60)  # last replay was offered at most 15 minutes in
        code, _, _ = self.begin('--recover', '--attempt', '1', '--reason', 'none', '--confirm-no-thread')
        self.assertEqual(3, code)
        self.assertGreaterEqual(guard.SETTLE_SECONDS - guard.REPLAY_SECONDS, 900)

    def test_settle_window_cannot_be_shortened_by_environment(self):
        self.assertNotIn('environ', TOOL.read_text().split('SETTLE_SECONDS = ', 1)[1].split('\n', 1)[0])
        self.assertEqual(1800, guard.SETTLE_SECONDS)


class RecoveryArchiveTests(GuardCase):
    """Finding 3: link and provider belong to the attempt that produced them."""

    def test_recovery_archives_link_and_provider_and_clears_the_active_record(self):
        self.begin()
        self.launch('thr-old', '--link', 'http://t3.invalid/old')
        self.assertEqual(('codex', 'http://t3.invalid/old'), tuple(self.stored()[k] for k in ('provider', 'link')))
        self.assertEqual(0, self.begin('--recover', '--attempt', '1', '--reason', 'dead')[0])
        data = self.stored()
        self.assertNotIn('link', data)
        self.assertNotIn('provider', data)
        self.assertEqual(('codex', 'http://t3.invalid/old', 'thr-old', 'nix:acme:t_card1:a1'),
                         tuple(data['history'][0][k] for k in ('provider', 'link', 'threadId', 'clientRequestId')))
        code, text, _ = self.run_guard(*self.ids('receipt'))
        self.assertNotIn('t3.invalid/old', text)
        self.assertIn('Provider: -', text)
        self.launch('thr-new', '--link', 'http://t3.invalid/new', attempt=2)
        self.assertEqual('http://t3.invalid/new', self.stored()['link'])


    def test_recovery_after_complete_archives_outcome_evidence(self):
        self.begin()
        self.launch('thr-old')
        self.assertEqual(0, self.complete('--pr', PR, '--evidence', 'before/after screenshots')[0])
        before = self.stored()
        self.assertEqual(0, self.begin('--recover', '--attempt', '1', '--reason', 'needs a different PR')[0])
        archived = self.stored()['history'][0]
        for key in ('receipt', 'launchedAt', 'completedAt', 'prUrl'):
            self.assertEqual(before[key], archived[key], key)
        self.assertIn('before/after screenshots', json.dumps(archived['receipt']))


class UnreadableRecordTests(GuardCase):
    def test_os_error_reading_the_record_is_exit_2_and_leaves_it_untouched(self):
        self.begin()
        original = self.record_path.read_bytes()
        with mock.patch.object(guard.Path, 'read_text', side_effect=PermissionError('denied')):
            code, _, err = self.begin()
        self.assertEqual(2, code)
        self.assertIn('unreadable', err['error'] if isinstance(err, dict) else err)
        self.assertEqual(original, self.record_path.read_bytes())


    def test_metadata_failure_on_the_record_is_exit_2(self):
        self.begin()
        original = self.record_path.read_bytes()
        with mock.patch.object(guard.Path, 'exists', side_effect=OSError(5, 'EIO')):
            code, _, _ = self.begin()
        self.assertEqual(2, code)
        self.assertEqual(original, self.record_path.read_bytes())


class RestartTests(GuardCase):
    def test_new_process_reads_existing_record_instead_of_relaunching(self):
        def cli(*argv):
            return subprocess.run([sys.executable, '-I', str(TOOL), *argv], capture_output=True, text=True,
                                  env={**os.environ, 'HERMES_HOME': str(self.home)})
        first = cli(*self.ids('begin', '--project', 'proj-1', *self.brief()))
        self.assertEqual(0, first.returncode, first.stderr)
        cli(*self.ids('launched', '--attempt', '1', '--project', 'proj-1', '--branch', 'acme/t_card1', '--thread-id', 'thr-9',
                      '--link', 'http://t3.invalid/thr-9', '--message-file', str(self.message)))
        again = cli(*self.ids('begin'))  # lead restarted and replays the launch step
        self.assertEqual(3, again.returncode)
        self.assertEqual('thr-9', json.loads(again.stderr)['threadId'])
        shown = cli(*self.ids('show'))
        self.assertEqual(0, shown.returncode)
        self.assertEqual(('launched', 'thr-9'), (json.loads(shown.stdout)['status'], json.loads(shown.stdout)['threadId']))

    def test_corrupt_record_is_never_overwritten(self):
        self.record_path.parent.mkdir(parents=True)
        self.record_path.write_text('{not json')
        self.assertEqual(2, self.begin()[0])
        self.assertEqual('{not json', self.record_path.read_text())
        self.assertEqual(2, self.run_guard(*self.ids('show'))[0])

    def test_show_and_receipt_without_record_fail_cleanly(self):
        self.assertEqual(4, self.run_guard(*self.ids('show'))[0])
        self.assertEqual(4, self.run_guard(*self.ids('receipt'))[0])


class ReceiptTests(GuardCase):
    def test_transitions_intent_launched_completed(self):
        self.begin()
        self.assertEqual('intent', self.stored()['status'])
        self.assertEqual(4, self.complete('--pr', PR)[0])  # no thread yet

        self.assertEqual(0, self.launch('thr-1', '--link', 'http://t3.invalid/1')[0])
        data = self.stored()
        self.assertEqual(('launched', 'thr-1', 'codex'), (data['status'], data['threadId'], data['provider']))
        self.assertIn('launchedAt', data)
        self.assertEqual(0, self.launch('thr-1')[0])  # idempotent
        code, _, err = self.launch('thr-2')  # a second thread for the card is a conflict
        self.assertEqual(4, code)
        self.assertEqual('thr-1', err['threadId'])

        code, out, _ = self.complete('--pr', PR, '--ci', 'pending', '--review', 'pending',
                                     '--evidence', 'repro: make check -> exit 0')
        self.assertEqual((0, 'completed'), (code, out['status']))
        self.assertIn('completedAt', self.stored())

        code, _, _ = self.complete('--pr', PR, '--ci', 'green', '--review', 'approved', '--review-attestation', ATTESTED,
                                   '--merge', 'merged', '--deploy', 'not-applicable')
        self.assertEqual(0, code)
        receipt = self.stored()['receipt']
        self.assertEqual(('green', 'approved', 'merged', 'not-applicable', 'repro: make check -> exit 0'),
                         tuple(receipt[k] for k in ('ci', 'review', 'merge', 'deploy', 'evidence')))

    def test_receipt_block_lists_every_required_field(self):
        self.begin()
        self.launch('thr-1', '--link', 'http://t3.invalid/1')
        self.complete('--pr', PR, '--ci', 'green', '--evidence', 'before 3 -> after 4')
        code, text, _ = self.run_guard(*self.ids('receipt'))
        self.assertEqual(0, code)
        for needle in ('card t_card1', 'status completed', 'Thread: thr-1 (http://t3.invalid/1)', 'Provider: codex',
                       'Branch: acme/t_card1', f'PR: {PR}', 'CI: green', 'Review: pending', 'Merge: open',
                       'Deploy: pending', 'Verification evidence: before 3 -> after 4'):
            self.assertIn(needle, text)

    def test_bad_inputs_are_rejected(self):
        self.begin()
        self.launch()
        self.assertEqual(2, self.complete('--pr', 'not-a-url')[0])
        self.assertEqual(2, self.complete('--pr', PR, '--ci', 'maybe')[0])
        self.complete('--pr', PR)
        code, _, err = self.complete('--pr', 'https://github.com/example/repo/pull/8')
        self.assertEqual(4, code)
        self.assertIn('--recover', err['error'])


class LockTests(GuardCase):
    def test_held_lock_times_out_without_writing(self):
        lock = self.home / 'ventures/acme/t3/t_card1.lock'
        lock.parent.mkdir(parents=True)
        with open(lock, 'a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            code, _, err = self.begin(timeout=0.2)
        self.assertEqual(5, code)
        self.assertIn('lock', err['error'])
        self.assertFalse(self.record_path.exists())
        self.assertEqual(0, self.begin(timeout=0.2)[0])  # released: works

    def test_concurrent_begins_yield_exactly_one_launch(self):
        procs = [subprocess.Popen([sys.executable, '-I', str(TOOL), *self.ids('begin', '--project', 'proj-1', *self.brief())], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env={**os.environ, 'HERMES_HOME': str(self.home)})
                 for _ in range(8)]
        codes = sorted(p.wait(timeout=60) for p in procs)
        for p in procs:
            p.stdout.close(), p.stderr.close()
        self.assertEqual([0] + [3] * 7, codes)
        self.assertEqual('intent', self.stored()['status'])
        self.assertEqual([], [p.name for p in self.record_path.parent.glob('.t3-*.tmp')])


class OrchestrationInvariantTests(GuardCase):
    def test_begin_requires_the_verbatim_instruction_an_acceptance_check_and_a_known_pattern(self):
        base = ('--project', 'proj-1')
        self.assertEqual(2, self.run_guard(*self.ids('begin', *base, '--acceptance', CHECK))[0])
        self.assertEqual(2, self.run_guard(*self.ids('begin', *base, '--instruction-file', str(self.instruction)))[0])
        self.assertEqual(2, self.run_guard(*self.ids('begin', *base, '--instruction-file', str(self.instruction),
                                                     '--acceptance', '  '))[0])
        for bad in ('swarm', 'direct+parallel', 'parallel+parallel', 'parallel builder-verifier'):
            self.assertEqual(2, self.begin('--pattern', bad)[0], bad)
        empty = self.home / 'empty.md'
        empty.write_text('\n')
        self.assertEqual(2, self.run_guard(*self.ids('begin', *base, '--instruction-file', str(empty), '--acceptance', CHECK))[0])
        self.assertFalse(self.record_path.exists())
        self.assertEqual(0, self.begin('--acceptance', 'CSV header unchanged', '--pattern', 'parallel+builder-verifier')[0])
        record = self.stored()
        self.assertEqual(INSTRUCTION, record['instruction'])
        self.assertEqual([CHECK, 'CSV header unchanged'], record['acceptance'])
        self.assertEqual('parallel+builder-verifier', record['pattern'])
        self.assertEqual({'ciFailures': 0, 'reviewFailures': 0}, record['metrics'])

    def test_default_pattern_is_direct(self):
        self.begin()
        self.assertEqual('direct', self.stored()['pattern'])

    def test_launch_message_must_forward_instruction_and_checks_verbatim(self):
        self.begin()
        paraphrase = self.home / 'paraphrase.md'
        paraphrase.write_text(f'Add refunds to the booking export.\n\n{CHECK}\n')
        code, _, err = self.launch('thr-1', '--message-file', str(paraphrase))
        self.assertEqual(2, code)
        self.assertEqual(['the original instruction'], err['missing'])
        no_check = self.home / 'no-check.md'
        no_check.write_text(INSTRUCTION)
        self.assertEqual(['acceptance check 1'], self.launch('thr-1', '--message-file', str(no_check))[2]['missing'])
        self.assertEqual('intent', self.stored()['status'])
        self.assertEqual(2, self.run_guard(*self.ids('launched', '--attempt', '1', '--thread-id', 'thr-1', '--project',
                                                     'proj-1', '--branch', 'acme/t_card1'))[0])  # no message at all
        self.assertEqual(0, self.launch('thr-1', '--model', 'gpt-6.2-sol')[0])
        record = self.stored()
        self.assertEqual(64, len(record['messageSha256']))
        self.assertEqual('gpt-6.2-sol', record['model'])

    def test_approval_needs_a_cross_model_attestation_and_merge_needs_green_ci(self):
        self.begin('--pattern', 'builder-verifier')
        self.launch()
        self.assertEqual(2, self.complete('--pr', PR, '--review', 'approved')[0])
        self.assertEqual(2, self.complete('--pr', PR, '--review-attestation', 'looks good to me')[0])
        same = f'Independent-review: APPROVE by gpt-6.2-sol at {HEAD} builders=claude-opus-5-5,gpt-6.2-sol'
        code, _, err = self.complete('--pr', PR, '--review', 'approved', '--review-attestation', same)
        self.assertEqual(2, code)
        self.assertIn('different model', err['error'])
        self.assertEqual('launched', self.stored()['status'])  # refusals write nothing
        self.assertEqual(2, self.complete('--pr', PR, '--merge', 'merged', '--ci', 'green')[0])
        self.assertEqual(0, self.complete('--pr', PR, '--ci', 'red', '--review', 'changes-requested')[0])
        self.assertEqual(0, self.complete('--pr', PR, '--ci', 'red')[0])  # a repeated receipt is not a new failure
        self.assertEqual(2, self.complete('--pr', PR, '--review', 'approved', '--review-attestation', ATTESTED,
                                          '--merge', 'merged')[0])  # CI is still red
        self.assertEqual(0, self.complete('--pr', PR, '--ci', 'green', '--review', 'approved', '--review-attestation', ATTESTED,
                                          '--merge', 'merged', '--tokens', '120000', '--cost-usd', '1.25')[0])
        record = self.stored()
        self.assertEqual({'ciFailures': 1, 'reviewFailures': 1}, record['metrics'])
        self.assertEqual(('claude-sonnet-5-5', HEAD, ['gpt-6.2-sol'], 120000, 1.25),
                         tuple(record['receipt'][k] for k in ('reviewer', 'reviewedHead', 'builders', 'tokens', 'costUsd')))
        self.assertIn('mergedAt', record)
        text = self.run_guard(*self.ids('receipt'))[1]
        for needle in ('Pattern: builder-verifier', f'Independent review: claude-sonnet-5-5 at {HEAD[:12]}',
                       'Verification failures: 1 CI, 1 review'):
            self.assertIn(needle, text)

    def test_parallel_cards_cannot_share_a_worktree_branch(self):
        self.assertEqual(0, self.begin('--branch', 'acme/shared')[0])
        other = ('begin', '--venture', 'acme', '--card', 't_other', '--project', 'proj-1', *self.brief())
        code, _, err = self.run_guard(*other, '--branch', 'acme/shared')
        self.assertEqual((4, 'choose_branch'), (code, err['action']))  # not "a launch already exists"
        self.assertIn('t_card1', err['error'])
        self.assertEqual(0, self.run_guard(*other)[0])  # its own default branch
        third = ('begin', '--venture', 'acme', '--card', 't_third', '--project', 'proj-2', *self.brief(), '--branch', 'acme/shared')
        self.assertEqual(0, self.run_guard(*third)[0])  # another project has its own worktrees
        # An open PR still owns its branch; a merged one frees it.
        self.launch('thr-1', branch='acme/shared')
        self.complete('--pr', PR, '--ci', 'pending')
        fourth = ('begin', '--venture', 'acme', '--card', 't_fourth', '--project', 'proj-1', *self.brief(), '--branch', 'acme/shared')
        self.assertEqual(4, self.run_guard(*fourth)[0])
        self.complete('--pr', PR, '--ci', 'green', '--review', 'approved', '--review-attestation', ATTESTED, '--merge', 'merged')
        self.assertEqual(0, self.run_guard(*fourth)[0])
        # A recovery that names a branch is held to the same rule.
        other_card = ('--venture', 'acme', '--card', 't_other')
        self.run_guard('launched', *other_card, '--attempt', '1', '--thread-id', 'thr-o', '--project', 'proj-1',
                       '--branch', 'acme/t_other', '--message-file', str(self.message))
        self.run_guard('complete', *other_card, '--attempt', '1', '--pr', PR, '--ci', 'red')
        code, _, err = self.run_guard('begin', *other_card, '--recover', '--attempt', '1', '--reason', 'red CI',
                                      '--branch', 'acme/shared')
        self.assertEqual((4, 'choose_branch'), (code, err['action']))

    def test_every_approval_needs_its_own_attestation_for_the_head_and_builder(self):
        self.begin()
        self.launch('thr-1', '--model', 'gpt-6.2-sol')
        self.assertEqual(0, self.complete('--pr', PR, '--review', 'approved', '--review-attestation', ATTESTED)[0])
        self.assertEqual(0, self.complete('--pr', PR, '--review', 'changes-requested')[0])
        self.assertNotIn('reviewer', self.stored()['receipt'])
        self.assertEqual(2, self.complete('--pr', PR, '--review', 'approved')[0])  # the old line is not reused
        selfie = f'Independent-review: APPROVE by gpt-6.2-sol at {HEAD} builders=claude-opus-5-5'
        code, _, err = self.complete('--pr', PR, '--review', 'approved', '--review-attestation', selfie)
        self.assertEqual(2, code)  # the recorded builder cannot review itself even if the line omits it
        self.assertIn('different model', err['error'])
        code, _, err = self.complete('--pr', PR, '--review', 'approved', '--review-attestation', ATTESTED, '--head', 'b' * 40)
        self.assertEqual(2, code)
        self.assertIn('not the PR head', err['error'])
        self.assertEqual(0, self.complete('--pr', PR, '--review', 'approved', '--review-attestation', ATTESTED, '--head', HEAD)[0])
        self.assertEqual(2, self.complete('--pr', PR, '--review', 'approved')[0])  # restating approval needs a line
        self.assertEqual(0, self.complete('--pr', PR, '--ci', 'green', '--merge', 'merged')[0])  # same round, still attested
        for bad in (('--tokens', '-1'), ('--cost-usd', 'nan'), ('--cost-usd', 'inf'), ('--cost-usd', '-0.5')):
            self.assertEqual(2, self.complete('--pr', PR, *bad)[0], bad)

    def test_real_attest_output_passes_the_guard_and_the_ci_gate(self):
        # Printed by NixKit pre-push-review `attest` for its-nix/kit#19 after a real cross-model review.
        real = ('Independent-review: APPROVE by claude-sonnet-5-5 at e1a674f47b9c59cd27b9e64c417f663b60951246 '
                'builders=claude-opus-5-5')
        self.begin()
        self.assertEqual(2, self.launch('thr-1', '--model', 'codex')[0])  # a provider is not a model ID
        self.assertEqual(2, self.launch('thr-1', '--model', 'openai/gpt-6.2-sol')[0])
        self.launch('thr-1', '--model', 'claude-opus-5-5')
        self.assertEqual(2, self.complete('--pr', PR, '--head', 'e1a674f47b9c59cd27b9e64c417f663b60951246')[0])
        self.assertEqual(0, self.complete('--pr', PR, '--ci', 'green', '--review', 'approved', '--review-attestation', real,
                                          '--head', 'e1a674f47b9c59cd27b9e64c417f663b60951246', '--merge', 'merged')[0])
        risk = importlib.util.spec_from_file_location('risk_classify', ROOT / 'automation/risk/classify.py')
        classify = importlib.util.module_from_spec(risk)
        risk.loader.exec_module(classify)
        body = f'## Acceptance criteria\n`node --test tests/*.test.mjs` passes with 119 of 119 tests.\n\n{real}\n'
        self.assertEqual([], classify.body_problems(body, {'tier': 'medium', 'migration_plan': False, 'hits': []},
                                                    'e1a674f47b9c59cd27b9e64c417f663b60951246'))

    def test_guard_and_ci_parse_the_same_attestation_line(self):
        risk = importlib.util.spec_from_file_location('risk_classify_pattern', ROOT / 'automation/risk/classify.py')
        classify = importlib.util.module_from_spec(risk)
        risk.loader.exec_module(classify)
        self.assertEqual(guard.ATTESTATION.pattern, classify.ATTESTATION.pattern)

    def test_low_risk_changes_merge_without_review_only_when_ci_says_low(self):
        self.begin()
        self.launch()
        self.assertEqual(2, self.complete('--pr', PR, '--ci', 'green', '--review', 'n/a', '--merge', 'merged')[0])
        self.assertEqual(2, self.complete('--pr', PR, '--ci', 'green', '--review', 'n/a', '--merge', 'merged',
                                          '--risk-tier', 'medium')[0])
        self.assertEqual(0, self.complete('--pr', PR, '--ci', 'green', '--review', 'n/a', '--merge', 'merged',
                                          '--risk-tier', 'low')[0])
        self.assertEqual('low', self.stored()['receipt']['riskTier'])

    def test_records_made_before_the_invariants_keep_working(self):
        self.record_path.parent.mkdir(parents=True)
        self.record_path.write_text(json.dumps({
            'venture': 'acme', 'card': 't_card1', 'status': 'launched', 'attempt': 1, 'project': 'proj-1',
            'branch': 'acme/t_card1', 'threadId': 'thr-1', 'prUrl': None, 'history': []}))
        self.assertEqual(0, self.complete('--pr', PR, '--ci', 'green', '--review', 'approved', '--merge', 'merged')[0])
        self.assertIn('Verification failures: 0 CI, 0 review', self.run_guard(*self.ids('receipt'))[1])

    def test_recovery_keeps_the_instruction_and_card_metrics(self):
        self.begin('--pattern', 'best-of-n')
        self.launch('thr-1', '--model', 'gpt-6.2-sol')
        self.complete('--pr', PR, '--ci', 'red')
        self.assertEqual(0, self.begin('--recover', '--attempt', '1', '--reason', 'red CI, restarting', '--pattern', 'direct')[0])
        record = self.stored()
        self.assertEqual((INSTRUCTION, 'direct', {'ciFailures': 1, 'reviewFailures': 0}),
                         (record['instruction'], record['pattern'], record['metrics']))
        self.assertNotIn('model', record)
        self.assertEqual(('best-of-n', 'gpt-6.2-sol'), (record['history'][0]['pattern'], record['history'][0]['model']))
        self.assertEqual(0, self.launch('thr-2', attempt=2)[0])  # the new attempt forwards the same instruction


class SkillContractTests(unittest.TestCase):
    def test_skill_wires_the_guard_receipt_and_brief_rules(self):
        text = SKILL.read_text()
        for needle in ('scripts/launch_guard.py begin', 'launch_guard.py launched', 'launch_guard.py complete',
                       'launch_guard.py receipt', '--recover --attempt', '--confirm-no-thread', 'never call `t3_thread_launch`',
                       'Verification oracle', '`test-change`', 'Before/after evidence', 'Expensive to reverse',
                       'migration and rollback sketch', 'No planning documents', 'Expected diff size', 'Task packs',
                       'verification evidence', 'clientRequestId', '--project', '--confirm-no-thread'):
            self.assertIn(needle, text)
        self.assertLess(text.index('Launch guard'), text.index('4. **Launch**'))

    def test_launch_uses_the_guard_branch_not_a_hardcoded_one(self):
        launch = SKILL.read_text().split('4. **Launch**')[1].split('modelSelection')[0]
        self.assertIn('the guard returned', launch)
        self.assertNotIn('<venture>/<card id>', launch)
        self.assertIn('--attempt <attempt> --thread-id', SKILL.read_text())


if __name__ == '__main__':
    unittest.main()


class LocalReviewContract(unittest.TestCase):
    def test_skill_requires_local_review_before_ci_merge(self):
        text = SKILL.read_text()
        self.assertIn('clean worktree before editing', text)
        launch_message = next(line for line in text.splitlines() if line.lstrip().startswith('- `message`:'))
        self.assertIn('Builder: codex', launch_message)
        self.assertIn('Merge conditions verbatim', launch_message)
        conditions = text.split('### Merge conditions', 1)[1].split('## Follow and verify', 1)[0]
        for rule in ('pinned to the head', 'Missing checks', 'Disarm auto-merge', 'labeled `hold`'):
            self.assertIn(rule, conditions)
        self.assertIn('Register every contributing session', text)
        self.assertIn('deterministic CI', text)
        self.assertIn('Disarm auto-merge', text)
