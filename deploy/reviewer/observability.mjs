import { createHash } from 'node:crypto';
// Metadata only: never pass model output, prompt text, API responses or error messages here.
const SHA = /^[0-9a-f]{40}$/;
const REPO = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const PROVIDERS = new Set(['claude', 'codex', 'opencode', 'grok', 'antigravity']);
const EVENTS = new Set(['eligible', 'excluded', 'queued', 'waiting', 'review_started', 'provider_started', 'provider_finished', 'review_finished', 'retry_scheduled', 'merge_finished', 'error', 'backlog_health']);
const REASONS = new Set(['eligible', 'closed', 'fork', 'non-default-base', 'draft', 'held', 'invalid-binding', 'waiting-ci', 'waiting-provider', 'queued', 'retry', 'completed']);
export function errorCategory(error) {
  const status = error?.status;
  const code = error?.code;
  if (status === 429) return 'rate-limit';
  if (status === 401 || status === 403) return 'authorization';
  if (status >= 500 && status <= 599) return 'upstream';
  if (['ETIMEDOUT', 'ABORT_ERR'].includes(code)) return 'timeout';
  if (['ECONNRESET', 'ECONNREFUSED', 'ENOTFOUND'].includes(code)) return 'network';
  return 'operation-failed';
}
const CATEGORIES = new Set(['rate-limit', 'authorization', 'upstream', 'timeout', 'network', 'operation-failed']);
const validRepo = (value) => typeof value === 'string' && value.length <= 200 && REPO.test(value);
const validSha = (value) => typeof value === 'string' && SHA.test(value);
const validCount = (value) => Number.isSafeInteger(value) && value >= 0;
const validRef = (value) => typeof value === 'string' && value.length > 0 && value.length <= 255;
const TEXT_FIELDS = {
  repo: validRepo, head: validSha, base: validSha,
  provider: (value) => PROVIDERS.has(value), reason: (value) => REASONS.has(value),
  errorCategory: (value) => CATEGORIES.has(value),
  conclusion: (value) => ['success', 'failure', 'cancelled'].includes(value),
};
const COUNT_FIELDS = ['number', 'durationMs', 'retryAt', 'queued', 'running', 'oldestAgeMs'];
function safeMetadata(metadata) {
  const result = {};
  for (const [key, valid] of Object.entries(TEXT_FIELDS)) {
    if (valid(metadata[key])) result[key] = metadata[key];
  }
  for (const key of COUNT_FIELDS) {
    if (validCount(metadata[key])) result[key] = metadata[key];
  }
  return result;
}
export function createLifecycleLogger(write = console.error, now = Date.now) {
  return (event, metadata = {}) => {
    if (!EVENTS.has(event)) return false;
    const record = { event, at: new Date(now()).toISOString(), ...safeMetadata(metadata) };
    try { write(JSON.stringify(record)); } catch { return false; }
    return true;
  };
}

const matchesDefaultBase = (cfg, pr) => pr.base?.ref === cfg.defaultBranch &&
  (pr.base?.repo?.default_branch ?? cfg.defaultBranch) === cfg.defaultBranch;

// Matches review eligibility. A hold blocks merging, not review; report it separately.
export function eligibilityReason(cfg, pr) {
  if (pr.state && pr.state !== 'open') return 'closed';
  if (pr.head?.repo?.full_name !== cfg.repo) return 'fork';
  if (!matchesDefaultBase(cfg, pr)) return 'non-default-base';
  if (pr.draft) return 'draft';
  return 'eligible';
}
export const heldForMerge = (pr) => (pr.labels || []).some((label) => String(label.name || '').toLowerCase() === 'hold');

function validBinding(cfg, pr) {
  return validRepo(cfg.repo) && Number.isSafeInteger(pr.number) && pr.number > 0 &&
    validSha(pr.head?.sha) && validSha(pr.base?.sha) && validRef(pr.base?.ref);
}
export function compactBindingPart(value, limit = 48) {
  return value.length <= limit ? value : 'h-' + createHash('sha256').update(value).digest('hex').slice(0, 32);
}
export function visibilityBinding(cfg, pr) {
  if (!validBinding(cfg, pr)) throw new Error('Invalid visibility binding');
  return `visibility:${pr.base.sha}:repo:${compactBindingPart(cfg.repo, 60)}:ref:${compactBindingPart(encodeURIComponent(pr.base.ref))}:pr:${pr.number}`;
}
const STATES = {
  queued: ['queued', 'Queued for independent review', 'Independent review is queued. This is not an approval.'],
  waiting: ['in_progress', 'Waiting for independent review', 'Independent review is waiting for capacity or prerequisites. This is not an approval.'],
  excluded: ['completed', 'Excluded from independent review', 'This pull request is excluded by reviewer eligibility policy. No review approval was issued.'],
};
function currentReview(run, suffix, baseSha) {
  const id = run.external_id;
  if (typeof id !== 'string' || !id.endsWith(suffix) || id.startsWith('visibility:')) return false;
  if (id === 'pending' + suffix) return true;
  const verdict = id.slice(0, -suffix.length).replace(/:retry-at:\d+$/, '');
  return verdict.endsWith(`:ordinary:${baseSha}`) || verdict.endsWith(`:protected:${baseSha}`);
}
function visibilityBody(pr, binding, state, now) {
  const [status, title, summary] = STATES[state];
  const body = { name: 'independent-review', head_sha: pr.head.sha, external_id: binding, status, output: { title, summary } };
  if (state === 'excluded') Object.assign(body, { conclusion: 'failure', completed_at: new Date(now()).toISOString() });
  return body;
}
function sameVisibility(existing, state) {
  return existing?.status === STATES[state][0] && existing.output?.title === STATES[state][1];
}
async function writeVisibility(cfg, token, existing, body, gh) {
  // Completed runs cannot be reopened; create a new pending run when eligibility changes.
  const update = existing && existing.status !== 'completed';
  if (update) delete body.head_sha;
  const path = `/repos/${cfg.repo}/check-runs` + (update ? `/${existing.id}` : '');
  return gh(path, { method: update ? 'PATCH' : 'POST', token, body });
}
// Supply all current App-owned runs for the head. Never mutate or erase a verdict.
export async function publishVisibility(cfg, token, pr, state, { gh, runs = [], now = Date.now } = {}) {
  if (!STATES[state] || typeof gh !== 'function') throw new Error('Invalid visibility publication');
  const binding = visibilityBinding(cfg, pr);
  const own = runs.filter((run) => String(run.app?.id) === String(cfg.appId) && run.head_sha === pr.head.sha);
  const suffix = binding.slice(binding.indexOf(':repo:'));
  if (state !== 'excluded' && own.some((run) => currentReview(run, suffix, pr.base.sha))) return null;
  const existing = own.find((run) => run.external_id === binding);
  if (sameVisibility(existing, state)) return existing;
  return writeVisibility(cfg, token, existing, visibilityBody(pr, binding, state, now), gh);
}

export function logBacklogHealth(log, entries, running = 0, now = Date.now()) {
  let oldestAgeMs = 0;
  for (const entry of entries) {
    const at = typeof entry === 'number' ? entry : entry.enqueuedAt;
    if (Number.isSafeInteger(at) && at >= 0) oldestAgeMs = Math.max(oldestAgeMs, Math.max(0, now - at));
  }
  const health = { queued: entries.length, running, oldestAgeMs };
  log('backlog_health', health);
  return health;
}
