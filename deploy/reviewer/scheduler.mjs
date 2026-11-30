// Metadata-only, single-process durable queue. Never pass credentials or prompts as identities.
import { readFileSync, writeFileSync, renameSync, rmSync, mkdirSync, openSync, fsyncSync, closeSync } from 'node:fs';
import { dirname } from 'node:path';
import { randomUUID } from 'node:crypto';

const keyOf = (job) => `${job.repo}#${job.number}`;
export function jobIdentity(input) {
  const { repo, number, head = '', base = '', revision = '' } = input;
  if (typeof repo !== 'string' || !/^[\w.-]+\/[\w.-]+$/.test(repo) || !Number.isSafeInteger(number) || number < 1 ||
      [head, base, revision].some((v) => typeof v !== 'string' || v.length > 256)) throw new Error('Invalid scheduler identity');
  return { repo: repo.toLowerCase(), number, head, base, revision };
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function validateConfiguration(execute, concurrency, capacity) {
  if (typeof execute !== 'function' || !Number.isSafeInteger(concurrency) || concurrency < 1 ||
      !Number.isSafeInteger(capacity) || capacity < concurrency) throw new Error('Invalid scheduler configuration');
}

function recoverPending(stateFile, capacity) {
  const pending = new Map();
  if (!stateFile) return pending;
  try {
    const state = JSON.parse(readFileSync(stateFile, 'utf8'));
    if (state.version !== 1 || !Array.isArray(state.jobs) || state.jobs.length > capacity) throw new Error('Invalid scheduler state');
    for (const input of state.jobs) { const job = jobIdentity(input); pending.set(keyOf(job), job); }
  } catch (error) { if (error.code !== 'ENOENT') throw error; }
  return pending;
}

export function createScheduler({ execute, concurrency = 3, capacity = 1024, stateFile,
  now = Date.now, later = setTimeout, cancel = clearTimeout, onEvent = () => {} } = {}) {
  validateConfiguration(execute, concurrency, capacity);
  let pending = recoverPending(stateFile, capacity), active = new Map(), enabled = false, timer, lastRepo;
  const waiters = [];
  const emit = (type, job, extra = {}) => {
    try { onEvent({ type, ...(job ? { job: { ...job } } : {}), at: now(), queued: pending.size, active: active.size, ...extra }); }
    catch { /* Telemetry must not interrupt queue state transitions. */ }
  };
  function persist(nextPending = pending, nextActive = active) {
    if (!stateFile) return;
    // Pending supersedes an active identity for the same PR on recovery.
    const jobs = new Map([...nextActive, ...nextPending]);
    mkdirSync(dirname(stateFile), { recursive: true, mode: 0o700 });
    const temp = `${stateFile}.${randomUUID()}.tmp`;
    try {
      writeFileSync(temp, JSON.stringify({ version: 1, jobs: [...jobs.values()] }), { mode: 0o600, flag: 'wx' });
      const file = openSync(temp, 'r');
      try { fsyncSync(file); } finally { closeSync(file); }
      renameSync(temp, stateFile);
      const directory = openSync(dirname(stateFile), 'r');
      try { fsyncSync(directory); } finally { closeSync(directory); }
    } finally { rmSync(temp, { force: true }); }
  }
  function wake() {
    if (enabled && timer === undefined) timer = later(() => { timer = undefined; pump(); }, 0);
  }
  function enqueue(input, { force = false } = {}) {
    const job = jobIdentity(input), key = keyOf(job);
    if (same(pending.get(key), job) || (!force && !pending.has(key) && same(active.get(key), job))) return true;
    const keys = new Set([...pending.keys(), ...active.keys()]);
    if (!keys.has(key) && keys.size >= capacity) { emit('backlog', job, { rejected: true }); return false; }
    const next = new Map(pending); next.set(key, job);
    persist(next); pending = next;
    emit(active.has(key) ? 'deferred' : 'queued', job); wake(); return true;
  }
  function choose() {
    const repos = [...new Set([...pending.values()].filter((j) => !active.has(keyOf(j))).map((j) => j.repo))];
    if (!repos.length) return;
    // Rotate among eligible repositories, retaining FIFO within each repository.
    const sorted = repos.sort();
    const selected = sorted.find((r) => r > (lastRepo || '')) || sorted[0];
    return [...pending.values()].find((j) => j.repo === selected && !active.has(keyOf(j)));
  }
  function settle() { if (!pending.size && !active.size) waiters.splice(0).forEach((resolve) => resolve()); }
  function pump() {
    if (!enabled) return;
    while (active.size < concurrency) {
      const job = choose(); if (!job) break;
      const key = keyOf(job); pending.delete(key); active.set(key, job); lastRepo = job.repo;
      emit('start', job);
      Promise.resolve().then(() => execute({ ...job })).then(
        () => finish(key, job, true), () => finish(key, job, false));
    }
    settle();
  }
  function finish(key, job, ok) {
    const next = new Map(active); next.delete(key);
    try { persist(pending, next); } catch {
      // Keep the identity recoverable and stop accepting execution until restart.
      enabled = false; emit('finish', job, { ok: false, persistenceFailed: true }); return;
    }
    active = next; emit('finish', job, { ok }); wake(); settle();
  }
  return {
    enqueue,
    run() { enabled = true; wake(); },
    stop() { enabled = false; if (timer !== undefined) cancel(timer); timer = undefined; },
    idle() { return pending.size || active.size ? new Promise((resolve) => waiters.push(resolve)) : Promise.resolve(); },
    snapshot() { return { queued: [...pending.values()].map((j) => ({ ...j })), active: [...active.values()].map((j) => ({ ...j })) }; },
  };
}

// Wrap only the provider CLI invocation, so API preparation and other providers can proceed.
export function createProviderLimiter() {
  const tails = new Map();
  return async (provider, execute) => {
    const previous = tails.get(provider) || Promise.resolve();
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    const tail = previous.then(() => gate);
    tails.set(provider, tail);
    await previous;
    try { return await execute(); }
    finally { release(); if (tails.get(provider) === tail) tails.delete(provider); }
  };
}
