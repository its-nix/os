import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createScheduler, createProviderLimiter } from './scheduler.mjs';
const job = (repo, number, head = 'a') => ({ repo, number, head });
const deferred = () => { let resolve; const promise = new Promise((r) => resolve = r); return { promise, resolve }; };
const tick = () => new Promise(setImmediate);
function harness(options = {}) {
  const timers = [];
  const scheduler = createScheduler({ later: (fn) => { timers.push(fn); return fn; }, cancel: (fn) => { const i = timers.indexOf(fn); if (i >= 0) timers.splice(i, 1); }, ...options });
  return { scheduler, async flush() { for (let i = 0; i < 10; i++) { timers.splice(0).forEach((fn) => fn()); await tick(); } } };
}
test('round robin repository fairness and bounded concurrency with a blocked PR', async () => {
  const blocked = deferred(), starts = [];
  const { scheduler: s, flush } = harness({ concurrency: 2, execute: async (j) => { starts.push(`${j.repo}#${j.number}`); if (j.number === 1) await blocked.promise; } });
  [job('a/r', 1), job('a/r', 2), job('a/r', 3), job('b/r', 4)].forEach(s.enqueue);
  s.run(); await flush();
  assert.deepEqual(starts, ['a/r#1', 'b/r#4', 'a/r#2', 'a/r#3']);
  assert.equal(s.snapshot().active.length, 1);
  blocked.resolve(); await flush(); await s.idle();
});
test('deduplication, newest pending identity, explicit same-head trailing evaluation', async () => {
  const blocked = deferred(), starts = [];
  const { scheduler: s, flush } = harness({ concurrency: 3, execute: async (j) => { starts.push(j.head); if (starts.length === 1) await blocked.promise; } });
  s.enqueue(job('a/r', 1)); s.run(); await flush();
  s.enqueue(job('a/r', 1)); assert.equal(s.snapshot().queued.length, 0);
  s.enqueue(job('a/r', 1, 'b')); s.enqueue(job('a/r', 1, 'c')); await flush();
  assert.deepEqual(starts, ['a']); blocked.resolve(); await flush(); assert.deepEqual(starts, ['a', 'c']);
  s.enqueue(job('a/r', 1, 'c')); await flush(); assert.deepEqual(starts, ['a', 'c', 'c']);
});
test('capacity counts active PRs and admits replacements but rejects new PRs', async () => {
  const blocked = deferred();
  const { scheduler: s, flush } = harness({ concurrency: 1, capacity: 2, execute: () => blocked.promise });
  s.enqueue(job('a/r', 1)); s.run(); await flush(); s.enqueue(job('a/r', 2));
  assert.equal(s.enqueue(job('b/r', 3)), false);
  assert.equal(s.enqueue(job('a/r', 1, 'b')), true);
  assert.equal(s.snapshot().queued.length, 2);
  s.stop(); blocked.resolve(); await flush();
});
test('atomic metadata state recovers active and coalesced pending work', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'scheduler-')), stateFile = join(dir, 'pending.json');
  try {
    const blocked = deferred();
    const first = harness({ concurrency: 1, stateFile, execute: () => blocked.promise });
    first.scheduler.enqueue(job('a/r', 1)); first.scheduler.run(); await first.flush();
    first.scheduler.enqueue({ ...job('a/r', 1, 'b'), token: 'DO NOT STORE', prompt: 'DO NOT STORE' });
    first.scheduler.enqueue(job('b/r', 2)); first.scheduler.stop();
    assert.ok(!readFileSync(stateFile, 'utf8').includes('DO NOT STORE'));
    const starts = [], second = harness({ stateFile, execute: async (j) => starts.push(j.head) });
    second.scheduler.run(); await second.flush(); await second.scheduler.idle();
    assert.deepEqual(starts, ['b', 'a']); assert.deepEqual(JSON.parse(readFileSync(stateFile, 'utf8')).jobs, []);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
test('provider login is serialized; other providers proceed; failure releases lock', async () => {
  const limit = createProviderLimiter(), blocked = deferred(), starts = [];
  const a = limit('a', async () => { starts.push('a1'); await blocked.promise; throw new Error(); });
  const handled = a.catch(() => {});
  const b = limit('a', async () => starts.push('a2'));
  await limit('b', async () => starts.push('b')); assert.deepEqual(starts, ['a1', 'b']);
  blocked.resolve(); await Promise.all([handled, b]); assert.deepEqual(starts, ['a1', 'b', 'a2']);
});

test('duplicate active identity cannot replace a newer pending identity in memory or on disk', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'scheduler-stale-'));
  const stateFile = join(dir, 'pending.json');
  const blocked = deferred(), starts = [];
  const { scheduler: s, flush } = harness({ concurrency: 1, stateFile, execute: async (j) => {
    starts.push(j.head);
    if (j.head === 'a') await blocked.promise;
  } });
  try {
    s.enqueue(job('a/r', 1, 'a')); s.run(); await flush();
    s.enqueue(job('a/r', 1, 'b'));
    assert.equal(s.enqueue(job('a/r', 1, 'a')), true);
    assert.deepEqual(s.snapshot().queued.map((j) => j.head), ['b']);
    assert.deepEqual(JSON.parse(readFileSync(stateFile, 'utf8')).jobs.map((j) => j.head), ['b']);
    blocked.resolve(); await flush(); await s.idle();
    assert.deepEqual(starts, ['a', 'b']);
  } finally {
    s.stop(); blocked.resolve(); await flush();
    rmSync(dir, { recursive: true, force: true });
  }
});
