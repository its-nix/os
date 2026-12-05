#!/usr/bin/env python3
"""Idempotent launch guard and outcome receipt for T3 coding threads (one Kanban card, one thread).

  launch_guard.py begin    --venture V --card C --project P --instruction-file F --acceptance CHECK [--acceptance CHECK ...]
                           [--pattern NAMES] [--branch B] [--recover --attempt N --reason TEXT [--confirm-no-thread]]
  launch_guard.py launched --venture V --card C --attempt N --project P --branch B --thread-id T --message-file F
                           [--provider P] [--model M] [--link URL]
  launch_guard.py complete --venture V --card C --attempt N --pr URL [--ci S] [--review S] [--merge S] [--deploy S]
                           [--review-attestation LINE] [--head SHA] [--risk-tier T] [--tokens N] [--cost-usd X]
                           [--evidence TEXT]
  launch_guard.py show     --venture V --card C
  launch_guard.py receipt  --venture V --card C

State is one record per card at <root>/ventures/<V>/t3/<C>.json (status intent -> launched ->
completed), written atomically under a per-card lock. <root> is the shared Hermes registry root: a
HERMES_HOME of <root>/profiles/<id> (a venture profile) resolves to <root>, so the shared root and
every profile see the same record and lock. `begin` runs BEFORE t3_thread_launch and succeeds once:
a second call (retry, lost reply, restart) is refused and says what to do next. It returns the T3 project,
the branch and a deterministic `clientRequestId` (nix:<venture>:<card>:a<attempt>) for the attempt. The lead
passes all three to t3_thread_launch; T3 (v0.1.11) derives the thread id from the caller and that id, so
replaying the same launch after a lost reply returns the same thread instead of creating another.

Every attempt has a number. `launched` and `complete` must name the attempt they belong to; a stale
number (an older attempt's late receipt) is refused. A relaunch needs `--recover --attempt N --reason`,
where N is the attempt the operator reconciled, so two recoveries based on the same old thread cannot
both win. An attempt that never recorded a thread (the launch outcome is ambiguous) stays pending:
the lead replays t3_thread_launch with the same clientRequestId and records the result. Abandoning it
instead needs `--confirm-no-thread`, stating that a title search found none; the guard rejects that
confirmation once a thread has been recorded. `launched` must name the project and branch it bound and
is refused on a mismatch or on a thread id that belongs to an older attempt.

Orchestration invariants (NixKit `orchestration` skill). `begin` stores the original instruction verbatim,
at least one objective acceptance check and the orchestration pattern, and refuses a branch another active
card already uses, so parallel implementations get separate worktrees. `launched` refuses a launch message
that does not contain the instruction and every acceptance check verbatim. `complete` accepts `--review
approved` only with a fresh NixKit pre-push-review `Independent-review:` line for that round whose reviewer
is neither a listed builder nor the model recorded at `launched`, and `--merge merged` only with green CI and an
approved review, or `n/a` for either when the CI risk job rated the change `--risk-tier low`. Records made before these invariants
existed (no stored instruction) keep the earlier behavior. The record also carries telemetry for the
improvement loop: pattern, models, attempts, verification failures, tokens, cost and timestamps.

Exit codes: 0 ok, 2 invalid input or unreadable record, 3 refused (a launch already exists),
4 invalid state transition or a branch held by another card of this venture (`choose_branch`), 5 lock busy.
"""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from datetime import datetime, timezone

OK, INVALID, REFUSED, CONFLICT, BUSY = 0, 2, 3, 4, 5
ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
PR = re.compile(r'^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+$')
STATES = {
    'ci': ('pending', 'green', 'red', 'n/a'),
    'review': ('pending', 'approved', 'changes-requested', 'n/a'),
    'merge': ('open', 'auto-merge-armed', 'merged', 'closed', 'n/a'),
    'deploy': ('pending', 'deployed', 'failed', 'not-applicable'),
}
# The record vocabulary of NixKit's orchestration skill (references/patterns.md#record-names).
PATTERNS = ('direct', 'builder-verifier', 'parallel', 'best-of-n', 'council', 'specialist-review')
ATTESTATION = re.compile(r'^Independent-review: APPROVE by ([\w.-]+) at ([0-9a-f]{40}) builders=([\w.-]+(?:,[\w.-]+)*)$')
MAX_INSTRUCTION, MAX_MESSAGE = 100_000, 400_000
# Verification failures are counted when a state first becomes failing, not on every repeated receipt.
FAILURES = {'ci': ('red', 'ciFailures'), 'review': ('changes-requested', 'reviewFailures')}


class Refusal(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code, self.extra = code, extra


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# An empty title search cannot prove that a timed-out launch is not still being accepted by T3,
# and a clientRequestId replay only works inside the original MCP session. So a threadless attempt
# may be abandoned only after it is older than T3's launch window; until then it stays pending.
SETTLE_SECONDS = 1800  # fixed minimum; tests patch the constant, operators cannot shorten it
# Replays are permitted only in the first half of the window, so the last permitted dispatch is
# always at least SETTLE_SECONDS - REPLAY_SECONDS before a threadless recovery can be authorized.
REPLAY_SECONDS = SETTLE_SECONDS // 2


def last_dispatch(record):
    """Start of the current attempt (refusals never write, so this is stable)."""
    return record.get('attemptStartedAt') or record.get('createdAt')


def order_live(record):
    stamp = last_dispatch(record)
    return stamp is not None and age_seconds(stamp) < REPLAY_SECONDS


def age_seconds(stamp):
    return (datetime.now(timezone.utc) - datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ')
            .replace(tzinfo=timezone.utc)).total_seconds()


def registry_root():
    """The shared Hermes root. A profile home (<root>/profiles/<id>) maps to <root>, so one card has one record."""
    home = Path(os.path.realpath(os.environ.get('HERMES_HOME', '/opt/data')))
    return home.parent.parent if home.parent.name == 'profiles' else home


def paths(args):
    for label in ('venture', 'card'):
        if not ID.match(getattr(args, label)):
            raise Refusal(INVALID, f'invalid {label} id (letters, digits, _ . - only)')
    base = registry_root() / 'ventures' / args.venture / 't3'
    return base / f'{args.card}.json', base / f'{args.card}.lock'


@contextmanager
def locked(lock_path, timeout):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, 'a') as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Refusal(BUSY, 'another launch_guard call holds this card lock; retry shortly')
                time.sleep(0.05)
        yield


def load(path):
    try:
        if not path.exists():
            return None
        record = json.loads(path.read_text())
        if not isinstance(record, dict) or record.get('status') not in ('intent', 'launched', 'completed'):
            raise ValueError('unexpected shape')
        return record
    except (ValueError, OSError) as exc:
        raise Refusal(INVALID, f'record {path.name} is unreadable ({type(exc).__name__}); inspect it, '
                      'do not relaunch blindly')


def store(path, record):
    record['updatedAt'] = now()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.t3-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(record, handle, indent=2, sort_keys=True)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def guidance(record):
    """What the lead does next with an existing record. Never relaunch from this."""
    thread, attempt = record.get('threadId'), record.get('attempt', 1)
    if record['status'] == 'intent' and order_live(record):
        return {'action': 'replay_launch', 'attempt': attempt, 'project': record.get('project'),
                'branch': record.get('branch'), 'clientRequestId': record.get('clientRequestId'),
                'next': f'No thread id is recorded for attempt {attempt}; the launch may still exist. Only if you '
                        'are still in the SAME T3 MCP session that made the original call: Replay t3_thread_launch '
                        'with this project, branch and clientRequestId (T3 then returns the existing thread), and '
                        f'run `launched --attempt {attempt} --project --branch --thread-id` with the result. If the '
                        f'session changed or is unknown, do not replay: t3_thread_search for "{record["card"]}:", '
                        'read any match and record it with `launched`. Recover with `--confirm-no-thread` only after '
                        'the attempt is 30 minutes old; replays stop after 15 minutes.'}
    if record['status'] == 'intent':
        return {'action': 'reconcile', 'attempt': attempt, 'project': record.get('project'),
                'branch': record.get('branch'),
                'next': f'The launch order for attempt {attempt} has expired; never replay it. t3_thread_search '
                        f'for "{record["card"]}:" and read any match, then record it with `launched`. If nothing '
                        f'is found, recover with `begin --recover --attempt {attempt} --confirm-no-thread --reason`.'}
    return {'action': 'read_thread', 'threadId': thread, 'attempt': attempt,
            'next': f'Read thread {thread} (t3_thread_read) and continue with t3_thread_send. '
                    'Do not call t3_thread_launch for this card.'}


def fence(record, attempt):
    """Refuse a write that belongs to any attempt but the current one."""
    current = record.get('attempt', 1)
    if attempt != current:
        raise Refusal(CONFLICT, f'stale attempt {attempt}: the card is on attempt {current}; re-read the record '
                      'with `show` and reconcile before writing', currentAttempt=current)


def request_id(venture, card, attempt):
    return f'nix:{venture}:{card}:a{attempt}'


def launch_order(record):
    return {'action': 'launch', 'status': 'intent', 'attempt': record['attempt'], 'project': record['project'],
            'branch': record['branch'], 'clientRequestId': record['clientRequestId'],
            'next': 'Call t3_thread_launch with `project` as projectId, `branch` in workspaceStrategy and '
                    '`clientRequestId`, then run `launched --attempt '
                    f'{record["attempt"]} --project <project> --branch <branch> --thread-id <id>`. If the reply '
                    'is lost, run `begin` again for instructions; never relaunch on your own.'}


def read_text(path, limit, label):
    try:
        text = Path(path).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as exc:
        raise Refusal(INVALID, f'{label} is unreadable ({type(exc).__name__})') from exc
    if not text.strip() or len(text) > limit:
        raise Refusal(INVALID, f'{label} must be non-empty and at most {limit} characters')
    return text


def pattern(value):
    names = value.split('+')
    if len(set(names)) != len(names) or any(name not in PATTERNS for name in names) or (
            'direct' in names and len(names) > 1):
        raise Refusal(INVALID, f'--pattern must be one of {", ".join(PATTERNS)}, or several joined by "+" '
                      '(never "direct" with another)')
    return value


def orchestration(args):
    """The verbatim instruction, acceptance checks and pattern a new launch must carry."""
    if not args.instruction_file:
        raise Refusal(INVALID, '--instruction-file must hold the original instruction, verbatim')
    acceptance = [check.strip() for check in args.acceptance or [] if check.strip()]
    if not acceptance:
        raise Refusal(INVALID, 'give at least one objective --acceptance check (a command, test or measurable observation)')
    instruction = read_text(args.instruction_file, MAX_INSTRUCTION, '--instruction-file').strip('\r\n')
    return {'instruction': instruction, 'instructionSha256': hashlib.sha256(instruction.encode()).hexdigest(),
            'acceptance': acceptance, 'pattern': pattern(args.pattern or 'direct'), 'metrics': {'ciFailures': 0, 'reviewFailures': 0}}


def branch_in_use(path, project, branch):
    """Another active card of this venture already owns this worktree branch. Other ventures are not scanned;
    default branches embed the venture and card, so only an explicit shared --branch can collide across them."""
    for other in path.parent.glob('*.json'):
        if other == path:
            continue
        try:
            data = json.loads(other.read_text())
        except (OSError, ValueError):
            continue  # its own guard call reports an unreadable record
        receipt = data.get('receipt') if isinstance(data, dict) and isinstance(data.get('receipt'), dict) else {}
        active = isinstance(data, dict) and (data.get('status') in ('intent', 'launched') or (
            data.get('status') == 'completed' and receipt.get('merge') not in ('merged', 'closed', 'n/a')))
        if active and (data.get('project'), data.get('branch')) == (project, branch):
            return data.get('card')
    return None


def claim_branch(path, project, branch, next_step):
    """Refuse a branch another active card of this venture holds, so parallel work keeps separate worktrees."""
    owner = branch and branch_in_use(path, project, branch)
    if owner:
        raise Refusal(CONFLICT, f'branch {branch!r} belongs to active card {owner}', action='choose_branch',
                      next=next_step)


def first_launch(args, path):
    """The card's first launch order, with its verbatim instruction, checks, pattern and own branch."""
    if not args.recover and not (args.project or '').strip():
        raise Refusal(INVALID, '--project needs the T3 projectId the launch will use')
    if args.recover:
        raise Refusal(CONFLICT, 'nothing to recover: this card has no launch record')
    branch = args.branch or f'{args.venture}/{args.card}'
    plan = orchestration(args)
    claim_branch(path, args.project, branch, 'Nothing was launched. Parallel work needs its own branch and '
                 'worktree: omit --branch to use this card\'s default, then run begin again.')
    record = {'venture': args.venture, 'card': args.card, 'status': 'intent', 'attempt': 1,
              'project': args.project, 'branch': branch, 'threadId': None, 'prUrl': None,
              'clientRequestId': request_id(args.venture, args.card, 1), 'createdAt': now(),
              'attemptStartedAt': now(), 'history': [], **plan}
    store(path, record)
    return launch_order(record)


def cmd_begin(args, record, path):
    if record is None:
        return first_launch(args, path)
    if not args.recover:
        raise Refusal(REFUSED, f'a launch already exists for this card (status {record["status"]})',
                      status=record['status'], prUrl=record.get('prUrl'), branch=record.get('branch'),
                      **{k: v for k, v in guidance(record).items() if k != 'branch'})
    if not (args.reason or '').strip():
        raise Refusal(INVALID, '--recover needs --reason naming what you read in the old thread')
    if args.attempt is None:
        raise Refusal(INVALID, '--recover needs --attempt N, the attempt you reconciled')
    fence(record, args.attempt)
    if args.confirm_no_thread and record['status'] != 'intent':
        # Decided under the lock: a thread was recorded after the title search that justified the flag.
        raise Refusal(REFUSED, f'--confirm-no-thread is stale: thread {record.get("threadId")} is now recorded '
                      f'for attempt {record["attempt"]}; read it and recover without the flag',
                      status=record['status'], **guidance(record))
    if record['status'] == 'intent' and args.confirm_no_thread:
        started = last_dispatch(record)
        if started and age_seconds(started) < SETTLE_SECONDS:
            raise Refusal(REFUSED, f'attempt {record["attempt"]} was last dispatched at {started} and may still be accepted by '
                          f'T3; wait until it is {SETTLE_SECONDS // 60} minutes old, search again, then confirm',
                          status='intent', **guidance(record))
    if record['status'] == 'intent' and not args.confirm_no_thread:
        raise Refusal(REFUSED, f'attempt {record["attempt"]} has no recorded thread and its launch outcome is '
                      'unconfirmed; replay the launch with its clientRequestId, or search by title and pass '
                      '--confirm-no-thread if none exists', status='intent', **guidance(record))
    claim_branch(path, args.project or record['project'], args.branch,
                 'Nothing was recovered. Omit --branch to use the next -r<n> branch for this card.')
    record['history'].append({k: record.get(k) for k in ('attempt', 'status', 'threadId', 'project', 'branch',
                                                         'clientRequestId', 'provider', 'model', 'link', 'prUrl',
                                                         'pattern', 'messageSha256', 'attemptStartedAt', 'launchedAt',
                                                         'completedAt', 'mergedAt', 'receipt')
                              if k in record}
                             | {'recoveredAt': now(), 'reason': args.reason.strip()})
    record['attempt'] += 1
    record.update(status='intent', threadId=None, prUrl=None, project=args.project or record['project'],
                  branch=args.branch or f'{args.venture}/{args.card}-r{record["attempt"]}',
                  clientRequestId=request_id(args.venture, args.card, record['attempt']), attemptStartedAt=now())
    if args.pattern:
        record['pattern'] = pattern(args.pattern)
    for key in ('launchedAt', 'completedAt', 'mergedAt', 'receipt', 'link', 'provider', 'model', 'messageSha256'):
        record.pop(key, None)
    store(path, record)
    return launch_order(record) | {'recovered': True}


def cmd_launched(args, record, path):
    if record is None:
        raise Refusal(CONFLICT, 'run `begin` before launching')
    fence(record, args.attempt)
    for label, given in (('project', args.project), ('branch', args.branch)):
        if given != record.get(label):
            raise Refusal(CONFLICT, f'{label} mismatch: attempt {record["attempt"]} was issued {label} '
                          f'{record.get(label)!r}, not {given!r}; the thread belongs to another launch',
                          expectedProject=record.get('project'), expectedBranch=record.get('branch'))
    if any(old.get('threadId') == args.thread_id for old in record.get('history', [])):
        raise Refusal(CONFLICT, f'thread {args.thread_id} belongs to an earlier attempt; attempt '
                      f'{record["attempt"]} needs the thread its own launch created', **guidance(record))
    if record['status'] != 'intent':
        if record.get('threadId') == args.thread_id:
            return {'action': 'noop', 'status': record['status'], 'threadId': args.thread_id}
        raise Refusal(CONFLICT, f'card already has thread {record.get("threadId")}; refusing {args.thread_id}',
                      **guidance(record))
    if 'instructionSha256' in record:
        if not args.message_file:
            raise Refusal(INVALID, '--message-file must hold the exact message sent with t3_thread_launch')
        message = read_text(args.message_file, MAX_MESSAGE, '--message-file')
        missing = [label for label, text in [('the original instruction', record['instruction'])] +
                   [(f'acceptance check {n}', check) for n, check in enumerate(record['acceptance'], 1)]
                   if text not in message]
        if missing:
            raise Refusal(INVALID, 'the launch message must contain, verbatim: ' + ', '.join(missing) +
                          '; send the brief with them unchanged (verbatim forwarding)', missing=missing)
        record['messageSha256'] = hashlib.sha256(message.encode()).hexdigest()
    record.update(status='launched', threadId=args.thread_id, launchedAt=now())
    for key, value in (('provider', args.provider), ('model', args.model), ('link', args.link)):
        if value:
            record[key] = value
    store(path, record)
    return {'action': 'noop', 'status': 'launched', 'threadId': args.thread_id}


def updated_receipt(args, previous):
    """The previous receipt with this call's states, usage and risk tier applied."""
    receipt = dict(previous)
    for key in (*STATES, 'evidence', 'tokens'):
        if getattr(args, key) is not None:
            receipt[key] = getattr(args, key)
    for key in ('tokens', 'cost_usd'):
        value = getattr(args, key)
        if value is not None and not (math.isfinite(value) and value >= 0):
            raise Refusal(INVALID, f'--{key.replace("_", "-")} must be a finite number, zero or more')
    if args.cost_usd is not None:
        receipt['costUsd'] = args.cost_usd
    if args.head is not None and args.review_attestation is None:
        raise Refusal(INVALID, '--head checks an attestation; pass it with --review-attestation')
    if args.risk_tier is not None:  # self-declared from the CI risk job; CI itself stays the real gate
        receipt['riskTier'] = args.risk_tier
    if args.review is not None and args.review != 'approved':
        for key in ('reviewer', 'reviewedHead', 'builders'):  # a new round needs a new attestation
            receipt.pop(key, None)
    return receipt


def attestation(args, record):
    """The reviewer, head and builders of a NixKit attestation by a model that did not build the change."""
    match = ATTESTATION.match(args.review_attestation.strip())
    if not match:
        raise Refusal(INVALID, '--review-attestation must be the line NixKit pre-push-review `attest` prints')
    reviewer, head, builders = match.group(1), match.group(2), match.group(3).split(',')
    if reviewer in builders or reviewer == record.get('model'):
        raise Refusal(INVALID, f'reviewer {reviewer} also built the change; verification needs a different model')
    if args.head is not None and args.head != head:
        raise Refusal(INVALID, f'the attestation reviewed {head}, not the PR head {args.head}; re-run `attest`')
    return {'reviewer': reviewer, 'reviewedHead': head, 'builders': builders}


def completion_gate(args, previous, receipt):
    """Approval needs this round's attestation; a merge needs green CI and an approved review (n/a only when low)."""
    low = receipt.get('riskTier') == 'low'
    if receipt.get('review') == 'approved' and (not receipt.get('reviewer') or (
            (args.review == 'approved' or previous.get('review') != 'approved') and args.review_attestation is None)):
        raise Refusal(INVALID, '--review approved needs --review-attestation for this round: a fresh-context '
                      'review by a different model, from NixKit pre-push-review `attest`')
    if receipt.get('merge') == 'merged' and not (
            (receipt.get('ci') == 'green' or (low and receipt.get('ci') == 'n/a')) and
            (receipt.get('review') == 'approved' or (low and receipt.get('review') == 'n/a'))):
        raise Refusal(INVALID, '--merge merged needs --ci green and an approved, attested review; only '
                      '--risk-tier low (from the CI risk job) may record n/a (completion gate)')


def cmd_complete(args, record, path):
    if record is None or record['status'] == 'intent':
        raise Refusal(CONFLICT, 'complete needs a launched thread (run `launched` first)')
    fence(record, args.attempt)
    if not PR.match(args.pr):
        raise Refusal(INVALID, '--pr must be a https://github.com/<owner>/<repo>/pull/<n> URL')
    if record.get('prUrl') not in (None, args.pr):
        raise Refusal(CONFLICT, f'card already records {record["prUrl"]}; a different PR needs --recover')
    previous = dict(record.get('receipt', {}))
    receipt = updated_receipt(args, previous)
    if args.review_attestation is not None:
        receipt.update(attestation(args, record))
    if 'instructionSha256' in record:
        completion_gate(args, previous, receipt)
    metrics = record.setdefault('metrics', {'ciFailures': 0, 'reviewFailures': 0})
    for key, (failing, counter) in FAILURES.items():
        if receipt.get(key) == failing and previous.get(key) != failing:
            metrics[counter] = metrics.get(counter, 0) + 1
    if receipt.get('merge') == 'merged' and 'mergedAt' not in record:
        record['mergedAt'] = now()
    record['receipt'] = receipt
    if record['status'] != 'completed':
        record.update(status='completed', completedAt=now())
    record['prUrl'] = args.pr
    store(path, record)
    return {'action': 'noop', 'status': 'completed', 'prUrl': args.pr, 'receipt': receipt}


def render_receipt(record):
    receipt = record.get('receipt', {})
    rows = [('Thread', f'{record.get("threadId") or "-"}' + (f' ({record["link"]})' if record.get('link') else '')),
            ('Provider', record.get('provider') or '-'), ('Branch', record.get('branch') or '-'),
            ('PR', record.get('prUrl') or '-'), ('CI', receipt.get('ci', 'pending')),
            ('Review', receipt.get('review', 'pending')), ('Merge', receipt.get('merge', 'open')),
            ('Deploy', receipt.get('deploy', 'pending')),
            ('Pattern', record.get('pattern') or '-'), ('Builder model', record.get('model') or '-'),
            ('Independent review', f'{receipt["reviewer"]} at {receipt["reviewedHead"][:12]}' if receipt.get('reviewer') else '-'),
            ('Verification failures', '{ciFailures} CI, {reviewFailures} review'.format(
                **{'ciFailures': 0, 'reviewFailures': 0, **record.get('metrics', {})})),
            ('Verification evidence', receipt.get('evidence') or '-')]
    return '\n'.join([f'**T3 outcome receipt** · card {record["card"]} · status {record["status"]} '
                      f'· attempt {record.get("attempt", 1)}'] + [f'- {name}: {value}' for name, value in rows])


def cmd_show(args, record, path):
    if record is None:
        raise Refusal(CONFLICT, 'no launch record for this card')
    return record


def cmd_receipt(args, record, path):
    if record is None:
        raise Refusal(CONFLICT, 'no launch record for this card')
    print(render_receipt(record))
    return None


def model_id(value):
    """The bare model ID NixKit `attest` prints in builders= (for example gpt-6.2-sol), never a provider name."""
    if not re.fullmatch(r'[\w.-]{1,100}', value) or not re.search(r'\d', value):  # model IDs carry a version
        raise argparse.ArgumentTypeError('give the bare model ID, as NixKit attest prints it (e.g. gpt-6.2-sol)')
    return value


def parser():
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    top.add_argument('--lock-timeout', type=float, default=10.0, help=argparse.SUPPRESS)
    sub = top.add_subparsers(dest='command', required=True)
    for name in ('begin', 'launched', 'complete', 'show', 'receipt'):
        p = sub.add_parser(name)
        p.add_argument('--venture', required=True)
        p.add_argument('--card', required=True)
        if name == 'begin':
            p.add_argument('--project')
            p.add_argument('--branch')
            p.add_argument('--recover', action='store_true')
            p.add_argument('--reason')
            p.add_argument('--attempt', type=int)
            p.add_argument('--confirm-no-thread', action='store_true')
            p.add_argument('--instruction-file')
            p.add_argument('--acceptance', action='append')
            p.add_argument('--pattern')
        if name == 'launched':
            p.add_argument('--attempt', type=int, required=True)
            p.add_argument('--thread-id', required=True)
            p.add_argument('--project', required=True)
            p.add_argument('--branch', required=True)
            p.add_argument('--message-file')
            p.add_argument('--provider')
            p.add_argument('--model', type=model_id)
            p.add_argument('--link')
        if name == 'complete':
            p.add_argument('--attempt', type=int, required=True)
            p.add_argument('--pr', required=True)
            for key, choices in STATES.items():
                p.add_argument(f'--{key}', choices=choices)
            p.add_argument('--review-attestation')
            p.add_argument('--head', type=lambda v: v.strip().lower())
            p.add_argument('--risk-tier', choices=('low', 'medium', 'high'))
            p.add_argument('--tokens', type=int)
            p.add_argument('--cost-usd', type=float)
            p.add_argument('--evidence', type=lambda v: v[:2000])
    return top


COMMANDS = {'begin': cmd_begin, 'launched': cmd_launched, 'complete': cmd_complete,
            'show': cmd_show, 'receipt': cmd_receipt}


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        path, lock = paths(args)
        with locked(lock, args.lock_timeout):
            result = COMMANDS[args.command](args, load(path), path)
    except Refusal as refusal:
        print(json.dumps({'error': str(refusal), **refusal.extra}, indent=2, sort_keys=True), file=sys.stderr)
        return refusal.code
    if result is not None:
        print(json.dumps(result, indent=2, sort_keys=True))
    return OK


if __name__ == '__main__':
    sys.exit(main())
