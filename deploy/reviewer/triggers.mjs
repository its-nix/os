// Trusted control-plane requests only. Call after webhook signature verification.
import { readFileSync, writeFileSync, renameSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';

const SHA = /^[0-9a-f]{40}$/;
const REPO = /^[\w.-]+\/[\w.-]+$/;
const PERMISSIONS = new Set(['write', 'maintain', 'admin']);
export function parseReviewCommand(body) {
  if (typeof body !== 'string') return null;
  const match = body.trim().match(/^\/review(?:\s+(status))?$/i);
  return match ? (match[1] ? 'status' : 'review') : null;
}

// Atomic writes must succeed before a request is enqueued. A broken ledger fails closed.
function ledger(stateDir, name) {
  const path = join(stateDir, name);
  let state;
  try { state = JSON.parse(readFileSync(path, 'utf8')); }
  catch (error) { if (error.code !== 'ENOENT') throw new Error('Reviewer control state unavailable'); state = {}; }
  if (!state || typeof state !== 'object' || Array.isArray(state)) throw new Error('Reviewer control state unavailable');
  return { get: () => state, save(next) {
    const temp = `${path}.${randomUUID()}.tmp`;
    try { writeFileSync(temp, JSON.stringify(next), { mode: 0o600, flag: 'wx' }); renameSync(temp, path); state = next; }
    catch { try { rmSync(temp, { force: true }); } catch { /* Best-effort removal of incomplete state. */ } throw new Error('Reviewer control state unavailable'); }
  } };
}
function retryableStatus(previous, entry) {
  return previous.state === 'pending' && previous.command === 'status' && entry.command === 'status';
}
export function loadTriggerState(stateDir) {
  const disk = ledger(stateDir, 'review-requests.json');
  if (Object.values(disk.get()).some((e) => !e || !['pending', 'completed'].includes(e.state) ||
      !REPO.test(e.repo || '') || !Number.isSafeInteger(e.number) || e.number < 1 ||
      !SHA.test(e.head || '') || !SHA.test(e.base || '') || !['review', 'status'].includes(e.command))) {
    throw new Error('Reviewer control state unavailable');
  }
  return {
    claim(id, entry) {
      const previous = disk.get()[id];
      // Status delivery is at least once: callers must make their callback idempotent by id.
      // A pending status can retry after callback/write failure or process restart.
      if (previous && !retryableStatus(previous, entry)) return false;
      disk.save({ ...disk.get(), [id]: { ...entry, id, state: 'pending' } }); return true;
    },
    pending(repo, number) { return Object.values(disk.get()).filter((e) => e.state === 'pending' && e.command === 'review' && e.repo === repo.toLowerCase() && e.number === number); },
    finish(id) { const entry = disk.get()[id]; if (entry) disk.save({ ...disk.get(), [id]: { ...entry, state: 'completed' } }); },
  };
}

function configuredRepoMatches(cfg, repo) {
  return !cfg.repo || cfg.repo.toLowerCase() === repo.toLowerCase();
}
function validPayload(cfg, payload) {
  const repo = payload?.repository?.full_name;
  return payload?.action === 'created' && REPO.test(repo || '') &&
    configuredRepoMatches(cfg, repo) && Boolean(payload.issue?.pull_request) &&
    [payload.issue?.number, payload.comment?.id].every((id) => Number.isSafeInteger(id) && id > 0);
}
function immutableComment(comment, payload, repo, number) {
  return comment.id === payload.comment.id && comment.user?.type === 'User' &&
    Number.isSafeInteger(comment.user?.id) && comment.user.id === payload.comment?.user?.id &&
    comment.issue_url === `https://api.github.com/repos/${repo}/issues/${number}` &&
    comment.created_at === payload.comment.created_at && comment.updated_at === comment.created_at;
}
function validRequestPR(pr, repo, number) {
  const sameRepo = (part) => part?.repo?.full_name?.toLowerCase() === repo.toLowerCase();
  return pr.state === 'open' && pr.number === number && sameRepo(pr.head) && sameRepo(pr.base) &&
    [pr.head?.sha, pr.base?.sha].every((sha) => SHA.test(sha || ''));
}
async function authorizedUser(api, token, repo, comment) {
  const login = comment.user.login;
  if (typeof login !== 'string' || !/^[\w-]+$/.test(login)) return false;
  const permission = await api(`/repos/${repo}/collaborators/${encodeURIComponent(login)}/permission`, { token });
  return PERMISSIONS.has(permission?.permission) && permission.user?.id === comment.user.id;
}
export async function handleReviewComment(cfg, token, payload, { api, state, enqueue, status, now = Date.now } = {}) {
  const rejected = { result: 'rejected' };
  if (!validPayload(cfg, payload)) return rejected;
  const repo = payload.repository.full_name, number = payload.issue.number, commentId = payload.comment.id;
  try {
    const comment = await api(`/repos/${repo}/issues/comments/${commentId}`, { token });
    const command = parseReviewCommand(comment.body);
    if (!command || !immutableComment(comment, payload, repo, number)) return rejected;
    if (!await authorizedUser(api, token, repo, comment)) return rejected;
    const pr = await api(`/repos/${repo}/pulls/${number}`, { token });
    if (!validRequestPR(pr, repo, number)) return rejected;
    const entry = { repo: repo.toLowerCase(), number, head: pr.head.sha, base: pr.base.sha, command, requestedAt: now() };
    const id = `${repo.toLowerCase()}:comment:${commentId}`;
    if (!state.claim(id, entry)) return { result: 'duplicate' };
    if (command === 'status') {
      await status?.({ ...entry, id }, pr);
      state.finish(id);
      return { result: 'status', id, ...entry };
    }
    await enqueue({ repo: entry.repo, number, head: entry.head, base: entry.base, requestId: id });
    return { result: 'accepted', id, ...entry };
  } catch { return rejected; } // Do not disclose authorization diagnostics or upstream content.
}

export function categorizeProviderOutcome({ error, output = '', verdict } = {}) {
  if (error?.killed || error?.code === 'ETIMEDOUT' || error?.code === 'ABORT_ERR') return 'timeout';
  if (/\b(?:unauthorized|unauthenticated|authentication (?:failed|required)|invalid api key|login required|not logged in)\b/i.test(String(output))) return 'auth';
  if (error) return 'exit';
  return verdict ? 'success' : 'invalid-output';
}
const BASE_DELAY = 60_000;
const MAX_DELAY = 30 * BASE_DELAY;
export function loadUnavailableProviders(stateDir) {
  const disk = ledger(stateDir, 'unavailable-providers.json');
  for (const [provider, entry] of Object.entries(disk.get())) {
    if (!/^[a-z][a-z0-9-]*$/.test(provider) || !Number.isSafeInteger(entry?.failures) || entry.failures < 1 || entry.failures > 6 ||
        !Number.isSafeInteger(entry.untilEpochMs) || !['timeout', 'auth', 'exit', 'invalid-output'].includes(entry.reason)) throw new Error('Reviewer control state unavailable');
  }
  return {
    until(provider, now = Date.now()) { const due = disk.get()[provider]?.untilEpochMs; return due > now ? due : null; },
    record(provider, reason, now = Date.now()) {
      if (!/^[a-z][a-z0-9-]*$/.test(provider) || !['timeout', 'auth', 'exit', 'invalid-output'].includes(reason)) throw new Error('Invalid provider outcome');
      const failures = Math.min(6, (disk.get()[provider]?.failures || 0) + 1);
      const entry = { failures, reason, untilEpochMs: now + Math.min(MAX_DELAY, BASE_DELAY * 2 ** (failures - 1)) };
      disk.save({ ...disk.get(), [provider]: entry }); return entry;
    },
    success(provider) { const next = { ...disk.get() }; delete next[provider]; disk.save(next); },
  };
}
export function movementRetry(title, scheduleRetry, now = Date.now()) {
  if (!['Head moved', 'Base moved'].includes(title)) return false;
  scheduleRetry?.(now); return true;
}
