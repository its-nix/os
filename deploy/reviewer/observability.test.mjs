import test from 'node:test';
import assert from 'node:assert/strict';
import { createLifecycleLogger, errorCategory, eligibilityReason, heldForMerge, visibilityBinding, publishVisibility, logBacklogHealth } from './observability.mjs';
import { reviewEligibility } from './coverage.mjs';
const cfg = { repo: 'owner/repo', appId: 42, defaultBranch: 'main' };
const pr = { number: 7, state: 'open', head: { sha: 'a'.repeat(40), repo: { full_name: cfg.repo } }, base: { sha: 'b'.repeat(40), ref: 'main', repo: { full_name: cfg.repo, default_branch: 'main' } } };
test('structured logs allow metadata but reject free text and unknown events', () => {
  const lines = [];
  const log = createLifecycleLogger((line) => lines.push(line), () => 0);
  assert.equal(log('error', { repo: cfg.repo, number: 7, prompt: 'SECRET', token: 'SECRET', error: new Error('SECRET'), reason: 'SECRET', errorCategory: 'network', provider: 'SECRET', durationMs: -1 }), true);
  assert.deepEqual(JSON.parse(lines[0]), { event: 'error', at: '1970-01-01T00:00:00.000Z', repo: cfg.repo, errorCategory: 'network', number: 7 });
  assert.equal(log('SECRET'), false);
  assert.equal(lines.length, 1);
  assert.equal(createLifecycleLogger(() => { throw new Error(); })('queued'), false);
});
test('errors have bounded categories independent of message content', () => {
  assert.equal(errorCategory({ status: 429, message: 'SECRET' }), 'rate-limit');
  assert.equal(errorCategory({ status: 403 }), 'authorization');
  assert.equal(errorCategory({ status: 503 }), 'upstream');
  assert.equal(errorCategory({ code: 'ETIMEDOUT' }), 'timeout');
  assert.equal(errorCategory({ code: 'ECONNRESET' }), 'network');
  assert.equal(errorCategory(new Error('SECRET')), 'operation-failed');
});
test('stacked PRs on feature-branch bases are eligible, matching review eligibility', () => {
  for (const ref of ['feature', 'stack/first-change', 'other']) {
    const stacked = { ...pr, base: { ...pr.base, ref } };
    assert.equal(reviewEligibility(cfg, stacked), true);
    assert.equal(eligibilityReason(cfg, stacked), 'eligible');
  }
});
test('eligibility explains existing policy and keeps holds separate', () => {
  assert.equal(eligibilityReason(cfg, pr), 'eligible');
  assert.equal(eligibilityReason(cfg, { ...pr, draft: true }), 'draft');
  assert.equal(eligibilityReason(cfg, { ...pr, state: 'closed' }), 'closed');
  assert.equal(eligibilityReason(cfg, { ...pr, head: { repo: { full_name: 'fork/repo' } } }), 'fork');
  assert.equal(eligibilityReason(cfg, { ...pr, base: { ...pr.base, repo: { full_name: 'fork/repo' } } }), 'fork');
  assert.equal(eligibilityReason(cfg, { ...pr, base: { ...pr.base, ref: '' } }), 'invalid-binding');
  const held = { ...pr, labels: [{ name: 'HOLD' }] };
  assert.equal(eligibilityReason(cfg, held), 'eligible');
  assert.equal(heldForMerge(held), true);
});
test('queued, waiting and excluded never approve and bind exact PR/base/head', async () => {
  for (const state of ['queued', 'waiting', 'excluded']) {
    let call;
    await publishVisibility(cfg, 'token', pr, state, { gh: async (...args) => { call = args; }, now: () => 0 });
    const body = call[1].body;
    assert.equal(body.head_sha, pr.head.sha);
    assert.match(body.external_id, /^visibility:b{40}:repo:owner\/repo:ref:main:pr:7$/);
    assert.notEqual(body.conclusion, 'success');
    assert.notEqual(body.conclusion, 'skipped');
    assert.notEqual(body.conclusion, 'neutral');
    if (state === 'excluded') assert.equal(body.conclusion, 'failure');
  }
  assert.throws(() => visibilityBinding(cfg, { ...pr, number: 0 }));
  assert.throws(() => visibilityBinding(cfg, { ...pr, head: { sha: 'bad' } }));
  assert.notEqual(visibilityBinding(cfg, pr), visibilityBinding(cfg, { ...pr, base: { ...pr.base, ref: 'release/a' } }));
});
test('only this App and exact binding deduplicate and active verdicts remain intact', async () => {
  const binding = visibilityBinding(cfg, pr);
  const existing = { id: 11, app: { id: 42 }, head_sha: pr.head.sha, external_id: binding, status: 'queued', output: { title: 'Queued for independent review' } };
  let calls = [];
  const gh = async (...args) => { calls.push(args); return args[1].body; };
  assert.equal(await publishVisibility(cfg, null, pr, 'queued', { gh, runs: [existing] }), existing);
  assert.equal(calls.length, 0);
  await publishVisibility(cfg, null, pr, 'waiting', { gh, runs: [existing] });
  assert.equal(calls[0][1].method, 'PATCH');
  calls = [];
  await publishVisibility(cfg, null, pr, 'queued', { gh, runs: [{ ...existing, status: 'completed' }] });
  assert.equal(calls[0][1].method, 'POST');
  calls = [];
  const verdict = { ...existing, external_id: 'policy:ordinary:' + pr.base.sha + binding.slice(binding.indexOf(':repo:')) };
  assert.equal(await publishVisibility(cfg, null, pr, 'queued', { gh, runs: [verdict] }), null);
  assert.equal(calls.length, 0);
  await publishVisibility(cfg, null, pr, 'queued', { gh, runs: [{ ...existing, app: { id: 9 } }] });
  assert.equal(calls.length, 1);
  calls = [];
  await publishVisibility(cfg, null, { ...pr, number: 8 }, 'queued', { gh, runs: [existing] });
  assert.equal(calls.length, 1);
});
test('backlog ages clamp future times and preserve the oldest queued timestamp', () => {
  let event;
  assert.deepEqual(logBacklogHealth((...args) => { event = args; }, [{ enqueuedAt: 20 }, { enqueuedAt: 50 }, { enqueuedAt: 500 }], 2, 100), { queued: 3, running: 2, oldestAgeMs: 80 });
  assert.equal(event[0], 'backlog_health');
  assert.equal(logBacklogHealth(() => {}, [], 0, 100).oldestAgeMs, 0);
});
test('old-base verdict does not suppress visibility for a newly moved base', async () => {
  const binding = visibilityBinding(cfg, pr);
  const suffix = binding.slice(binding.indexOf(':repo:'));
  const verdict = { id: 12, app: { id: 42 }, head_sha: pr.head.sha, external_id: 'policy:ordinary:' + 'c'.repeat(40) + suffix, status: 'completed', conclusion: 'success' };
  let writes = 0;
  const gh = async () => { writes++; };
  await publishVisibility(cfg, null, pr, 'queued', { gh, runs: [verdict] });
  assert.equal(writes, 1);
  const current = { ...verdict, external_id: 'policy:ordinary:' + pr.base.sha + ':retry-at:1000' + suffix };
  await publishVisibility(cfg, null, pr, 'queued', { gh, runs: [current] });
  assert.equal(writes, 1);
});
