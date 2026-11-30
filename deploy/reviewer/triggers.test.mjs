import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { parseReviewCommand, handleReviewComment, loadTriggerState, loadUnavailableProviders, categorizeProviderOutcome, movementRetry } from './triggers.mjs';
const head = 'a'.repeat(40), base = 'b'.repeat(40);
function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), 'review-triggers-')); t.after(() => rmSync(dir, { recursive: true, force: true }));
  const payload = { action: 'created', repository: { full_name: 'owner/repo' }, issue: { number: 7, pull_request: {} }, comment: { id: 42, user: { id: 9 }, created_at: '2026-01-01T00:00:00Z' } };
  const comment = { id: 42, body: '/review', user: { id: 9, login: 'writer', type: 'User' }, issue_url: 'https://api.github.com/repos/owner/repo/issues/7', created_at: payload.comment.created_at, updated_at: payload.comment.created_at };
  const permission = { permission: 'write', user: { id: 9 } };
  const pr = { number: 7, state: 'open', head: { sha: head, repo: { full_name: 'owner/repo' } }, base: { sha: base, ref: 'main', repo: { full_name: 'owner/repo' } } };
  const calls = [], queue = [];
  const api = async (path) => { calls.push(path); return path.includes('/issues/comments/') ? comment : path.includes('/collaborators/') ? permission : pr; };
  const state = loadTriggerState(dir);
  const deps = { api, state, enqueue: async (entry) => queue.push(entry), now: () => 123 };
  return { dir, payload, comment, permission, pr, calls, queue, deps, state, run: () => handleReviewComment({ repo: 'owner/repo', defaultBranch: 'main' }, null, payload, deps) };
}
test('strict standalone command parsing', () => {
  assert.equal(parseReviewCommand(' /review\n'), 'review'); assert.equal(parseReviewCommand('/review status'), 'status');
  for (const body of ['/review please', 'text /review', '```\n/review\n```', '/review\n/review']) assert.equal(parseReviewCommand(body), null);
});
test('authorizes live comment and persists exact rerun binding across restarts', async (t) => {
  const f = fixture(t); assert.equal((await f.run()).result, 'accepted');
  assert.equal(f.calls.length, 3); assert.deepEqual(f.queue[0], { repo: 'owner/repo', number: 7, head, base, requestId: 'owner/repo:comment:42' });
  const restored = loadTriggerState(f.dir); assert.equal(restored.pending('owner/repo', 7).length, 1);
  f.deps.state = restored; assert.equal((await f.run()).result, 'duplicate'); assert.equal(f.queue.length, 1);
  restored.finish('owner/repo:comment:42'); assert.equal(restored.pending('owner/repo', 7).length, 0);
  assert.equal((await f.run()).result, 'duplicate');
  f.payload.comment.id = f.comment.id = 43;
  assert.equal((await f.run()).result, 'accepted'); // New authorized comment permits same-head rerun.
});
test('rejects edited events, live edits, identity mismatch, insufficient permissions, forks and closed PRs', async (t) => {
  const cases = [f => f.payload.action = 'edited', f => f.comment.updated_at = 'later', f => f.comment.user.id = 10,
    f => f.permission.permission = 'read', f => f.permission.user.id = 11,
    f => f.pr.head.repo.full_name = 'fork/repo', f => f.pr.state = 'closed', f => f.pr.head.sha = 'bad',
    f => f.comment.body = 'ordinary comment', f => f.comment.issue_url += '1'];
  for (const mutate of cases) { const f = fixture(t); mutate(f); assert.equal((await f.run()).result, 'rejected'); assert.equal(f.queue.length, 0); }
});
test('status is authorized and deduplicated without triggering review', async (t) => {
  const f = fixture(t); let count = 0; f.comment.body = '/review status'; f.deps.status = async () => count++;
  assert.equal((await f.run()).result, 'status'); assert.equal((await f.run()).result, 'duplicate'); assert.equal(count, 1); assert.equal(f.queue.length, 0);
});
test('API failures fail closed without diagnostics', async (t) => {
  const f = fixture(t); f.deps.api = async () => { throw new Error('secret'); };
  assert.deepEqual(await f.run(), { result: 'rejected' });
});
test('persistent bounded provider backoff remains separate from quota', (t) => {
  const f = fixture(t); let state = loadUnavailableProviders(f.dir);
  assert.equal(state.record('codex', 'timeout', 0).untilEpochMs, 60000);
  state = loadUnavailableProviders(f.dir); assert.equal(state.until('codex', 1), 60000);
  for (let i = 0; i < 20; i++) state.record('codex', 'exit', 0);
  assert.equal(state.until('codex', 0), 1800000); assert.equal(state.until('codex', 1800000), null);
  assert.throws(() => state.record('codex', 'usage-limit', 0)); state.success('codex'); assert.equal(state.until('codex', 0), null);
});
test('provider outcome and immediate movement retries expose fixed categories only', () => {
  assert.equal(categorizeProviderOutcome({ error: { killed: true }, output: 'secret' }), 'timeout');
  assert.equal(categorizeProviderOutcome({ error: {}, output: 'Authentication failed: secret' }), 'auth');
  assert.equal(categorizeProviderOutcome({ error: {} }), 'exit'); assert.equal(categorizeProviderOutcome({ output: 'secret' }), 'invalid-output');
  assert.equal(categorizeProviderOutcome({ verdict: {} }), 'success');
  const due = []; assert.equal(movementRetry('Head moved', x => due.push(x), 123), true); movementRetry('Base moved', x => due.push(x), 124);
  assert.equal(movementRetry('other', x => due.push(x), 125), false); assert.deepEqual(due, [123, 124]);
});
test('same-repository stacked review command accepts a nondefault base', async (t) => {
  const f = fixture(t); f.pr.base.ref = 'stack/first-change';
  assert.equal((await f.run()).result, 'accepted');
  assert.equal(f.queue[0].base, base);
});
test('pending status retries callback after failure and restart, completed status stays deduplicated', async (t) => {
  const f = fixture(t); f.comment.body = '/review status'; let attempts = 0;
  f.deps.status = async () => { attempts++; throw new Error('temporary callback failure'); };
  assert.equal((await f.run()).result, 'rejected');
  f.deps.state = loadTriggerState(f.dir);
  f.deps.status = async () => { attempts++; };
  assert.equal((await f.run()).result, 'status');
  f.deps.state = loadTriggerState(f.dir);
  assert.equal((await f.run()).result, 'duplicate');
  assert.equal(attempts, 2); assert.equal(f.queue.length, 0);
});
test('pending status retries after crash between callback and completion write', async (t) => {
  const f = fixture(t); f.comment.body = '/review status'; let callbacks = 0;
  f.deps.status = async () => { callbacks++; };
  f.deps.state = { claim: f.state.claim, finish: () => { throw new Error('simulated crash'); } };
  assert.equal((await f.run()).result, 'rejected');
  f.deps.state = loadTriggerState(f.dir);
  assert.equal((await f.run()).result, 'status');
  assert.equal(callbacks, 2); // At least once; callback must be idempotent by request ID.
});
test('pending status retries recheck author permission', async (t) => {
  const f = fixture(t); f.comment.body = '/review status'; let callbacks = 0;
  f.deps.status = async () => { callbacks++; throw new Error('retry later'); };
  await f.run(); f.deps.state = loadTriggerState(f.dir); f.permission.permission = 'read';
  assert.equal((await f.run()).result, 'rejected'); assert.equal(callbacks, 1);
});
