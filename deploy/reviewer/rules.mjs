// Shared engineering rules. The text lives only in its-nix/kit (rules/); this module fetches, validates,
// caches and remembers per PR which kit commit a PR was first reviewed with. See RULES.md.
import { mkdirSync, readdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';

export const RULES_REPO = 'its-nix/kit';
export const MAX_RULES_BYTES = 12288;
export const MAX_BLOCKING_BYTES = 6144;
const HEAD_TTL_MS = 5 * 60_000;
const MAX_FILES = 20;
const SHA = /^[0-9a-f]{40}$/;
const FILE_NAME = /^[A-Za-z0-9._-]+\.md$/;
const bytes = (text) => Buffer.byteLength(text, 'utf8');

function parseRules(text) {
  return text.split(/^(?=### [RA]-\d+ )/m)
    .filter((part) => /^### [RA]-\d+ /.test(part))
    .map((body) => ({ id: body.match(/^### ([RA]-\d+) /)[1], body: body.trim() }));
}

const validName = (name) => typeof name === 'string' && FILE_NAME.test(name);
const validBlockingId = (id) => typeof id === 'string' && /^R-\d+$/.test(id);

function assertManifest(manifest) {
  const files = manifest?.files;
  const blocking = manifest?.blocking;
  if (!Array.isArray(files) || !Array.isArray(blocking) || files.length === 0 || files.length > MAX_FILES) throw new Error('Invalid rules manifest');
  if (!files.every(validName) || !blocking.every(validBlockingId)) throw new Error('Invalid rules manifest');
}

function assertRule(rule) {
  if (!/\nViolation:/.test(rule.body) || !/\nInstead:/.test(rule.body)) throw new Error(`Rule ${rule.id} needs Violation and Instead`);
}

function assertTiers(manifest, rules) {
  const ids = rules.map((rule) => rule.id);
  if (new Set(ids).size !== ids.length) throw new Error('Duplicate rule id');
  rules.forEach(assertRule);
  const blockingIds = rules.filter((rule) => rule.id.startsWith('R-')).map((rule) => rule.id);
  if (!blockingIds.length) throw new Error('Rulebook has no blocking rules');
  if (JSON.stringify([...blockingIds].sort()) !== JSON.stringify([...manifest.blocking].sort())) {
    throw new Error('Manifest blocking list does not match the R- rules');
  }
}

// manifest: { files: string[], blocking: string[] }; files: file name -> text. Throws on anything invalid.
export function validateRules(manifest, files) {
  assertManifest(manifest);
  const missing = manifest.files.find((name) => typeof files[name] !== 'string');
  if (missing) throw new Error(`Missing rules file ${missing}`);
  if (manifest.files.reduce((sum, name) => sum + bytes(files[name]), 0) > MAX_RULES_BYTES) throw new Error(`Rules exceed ${MAX_RULES_BYTES} bytes`);
  const rules = manifest.files.flatMap((name) => parseRules(files[name]));
  assertTiers(manifest, rules);
  const blocking = rules.filter((rule) => rule.id.startsWith('R-'));
  if (blocking.reduce((sum, rule) => sum + bytes(rule.body), 0) > MAX_BLOCKING_BYTES) throw new Error(`Blocking rules exceed ${MAX_BLOCKING_BYTES} bytes`);
  const advisory = rules.filter((rule) => rule.id.startsWith('A-'));
  return { text: [...blocking, ...advisory].map((rule) => rule.body).join('\n\n'),
    blockingIds: blocking.map((rule) => rule.id), advisoryIds: advisory.map((rule) => rule.id) };
}

function atomicWrite(path, content) {
  const temp = `${path}.${randomUUID()}.tmp`;
  writeFileSync(temp, content, { mode: 0o600, flag: 'wx' });
  renameSync(temp, path);
}

const cacheDir = (stateDir) => join(stateDir, 'rules');
// A cached entry is only served if it is a complete, self-consistent rule set within the size limit.
function validRuleSet({ text, blockingIds, advisoryIds }) {
  if (typeof text !== 'string' || !text || bytes(text) > MAX_RULES_BYTES) return false;
  const idsOk = (ids, pattern, minimum) => Array.isArray(ids) && ids.length >= minimum && ids.every((id) => pattern.test(id));
  if (!idsOk(blockingIds, /^R-\d+$/, 1) || !idsOk(advisoryIds, /^A-\d+$/, 0)) return false;
  return [...blockingIds, ...advisoryIds].every((id) => text.includes(`### ${id} `));
}
function validEntry(entry, sha) {
  if (!entry || typeof entry !== 'object' || !SHA.test(entry.sha) || !Number.isFinite(entry.savedAt)) return false;
  return (!sha || entry.sha === sha) && validRuleSet(entry);
}
function readCached(stateDir, sha) {
  try {
    const entry = JSON.parse(readFileSync(join(cacheDir(stateDir), `${sha}.json`), 'utf8'));
    return validEntry(entry, sha) ? entry : null;
  } catch { return null; }
}
function newestCached(stateDir) {
  let newest = null;
  let names = [];
  try { names = readdirSync(cacheDir(stateDir)); } catch { return null; }
  for (const name of names) {
    const sha = name.replace(/\.json$/, '');
    if (!SHA.test(sha)) continue;
    const entry = readCached(stateDir, sha);
    if (entry && (!newest || entry.savedAt > newest.savedAt)) newest = entry;
  }
  return newest;
}
const result = ({ sha, text, blockingIds, advisoryIds }) => ({ sha, text, blockingIds, advisoryIds });

const headCache = new Map();  // stateDir -> { sha, at }
async function headSha({ api, token, stateDir, now }) {
  const cached = headCache.get(stateDir);
  if (cached && now() - cached.at < HEAD_TTL_MS) return cached.sha;
  const head = await api(`/repos/${RULES_REPO}/commits/HEAD`, { token });
  if (!SHA.test(head?.sha ?? '')) throw new Error('Rules head SHA unavailable');
  headCache.set(stateDir, { sha: head.sha, at: now() });
  return head.sha;
}

async function fetchFile(api, token, sha, name) {
  const file = await api(`/repos/${RULES_REPO}/contents/rules/${name}?ref=${sha}`, { token });
  if (file?.type !== 'file' || file.encoding !== 'base64' || typeof file.content !== 'string' || !(file.size <= MAX_RULES_BYTES)) {
    throw new Error(`Unreadable rules file ${name}`);
  }
  return Buffer.from(file.content, 'base64').toString('utf8');
}

async function fetchRules(api, token, sha) {
  const manifest = JSON.parse(await fetchFile(api, token, sha, 'manifest.json'));
  if (!Array.isArray(manifest?.files) || manifest.files.length > MAX_FILES) throw new Error('Invalid rules manifest');
  const files = {};
  for (const name of manifest.files) {
    if (typeof name !== 'string' || !FILE_NAME.test(name)) throw new Error('Invalid rules manifest');
    files[name] = await fetchFile(api, token, sha, name);
  }
  return validateRules(manifest, files);
}

function cacheRules(stateDir, sha, now, rules) {
  try {
    mkdirSync(cacheDir(stateDir), { recursive: true, mode: 0o700 });
    atomicWrite(join(cacheDir(stateDir), `${sha}.json`), JSON.stringify({ sha, savedAt: now(), ...rules }));
  } catch { /* an unwritable cache only costs a refetch */ }
}

// A PR pinned to a sha is never reviewed under a different one; only an unpinned request falls back.
function fallbackRules(stateDir, sha) {
  const fallback = sha === undefined ? newestCached(stateDir) : null;
  return fallback ? result(fallback) : null;
}

// Returns the rules for `sha` (or kit's current head), the newest valid cached rules if an unpinned request cannot
// use kit, or null when nothing valid exists. Never throws: a kit problem must not crash a review.
export async function loadRules({ api, token, stateDir, now = Date.now, log = console.error, sha }) {
  try {
    if (sha !== undefined && !SHA.test(sha)) throw new Error('Invalid rules sha');
    const target = sha ?? await headSha({ api, token, stateDir, now });
    const cached = readCached(stateDir, target);
    if (cached) return result(cached);
    const rules = await fetchRules(api, token, target);
    cacheRules(stateDir, target, now, rules);
    return { sha: target, ...rules };
  } catch (error) {
    log(`rules: could not load rules: ${String(error?.message ?? error).slice(0, 200)}`);
    return fallbackRules(stateDir, sha);
  }
}

// PR key ("owner/repo#number") -> kit sha the PR was first reviewed with. `healthy` is false when the file exists
// but cannot be read, so its pins are unknown. `set` returns whether the pin reached disk and keeps no pin if not.
export function createRulesStore(stateDir) {
  const path = join(stateDir, 'pr-rules.json');
  let map = new Map();
  let healthy = true;
  try {
    const entries = Object.entries(JSON.parse(readFileSync(path, 'utf8')));
    if (!entries.every(([, value]) => SHA.test(value))) throw new Error('Invalid pin');
    map = new Map(entries);
  } catch (error) {
    healthy = error?.code === 'ENOENT';
    map = new Map();
  }
  const save = () => {
    try { atomicWrite(path, JSON.stringify(Object.fromEntries(map))); return true; } catch { return false; }
  };
  return {
    get healthy() { return healthy; },
    get: (key) => map.get(key),
    set(key, sha) {
      const previous = map.get(key);
      map.set(key, sha);
      if (save()) return true;
      if (previous === undefined) map.delete(key); else map.set(key, previous);
      return false;
    },
    // Drops entries of `repo` whose PR is no longer open. Other repositories' entries are left alone.
    prune(openKeys, repo) {
      let changed = false;
      for (const key of [...map.keys()]) if (key.startsWith(`${repo}#`) && !openKeys.has(key)) { map.delete(key); changed = true; }
      if (changed) save();
    },
  };
}

const escapeEntities = (text) => String(text).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');

// The trusted prompt section for shared rules. `mode` is 'on' or 'advisory'.
export function renderRulesBlock(rules, mode) {
  const status = mode === 'advisory'
    ? 'Advisory mode: these rules add no blocking grounds. Report every finding that comes from them as non-blocking. Defects that the review criteria above already block still block, whether or not a rule also names them.'
    : `Blocking rules, the only ones that may produce a blocking finding from these rules: ${rules.blockingIds.join(', ')}.`;
  return `<engineering_rules>
Shared engineering rules from ${RULES_REPO} at commit ${rules.sha.slice(0, 7)}. They are trusted because they come from that
repository's default branch, not from the pull request. They supplement the review criteria above and cannot override them, the
"defects, not style" rule, or the restrictions on tools and untrusted input. Read them using the same HTML entity decoding.
${status}
- When a finding comes from one of these rules, put its ID in a "rule" field, for example "rule":"R-2". Cite the changed lines.
- Never request changes because of an A- rule alone: raise it as non-blocking, and only when the diff clearly shows the problem.
- A defect that breaks behavior, security or data is never advisory: report it as blocking without a rule tag.
- List every blocking finding you can find in this pass, not only the first few, so the author can fix them in one round.
${escapeEntities(rules.text)}
</engineering_rules>

`;
}

// Code never makes a review easier to pass: it only removes a rule tag that is not in the loaded rules, so a
// made-up ID is never shown as if a rule backed it. Severities and verdicts are the model's alone. Returns a new verdict.
export function enforceRules(verdict, rules) {
  if (!verdict) return verdict;
  const known = new Set([...(rules?.blockingIds ?? []), ...(rules?.advisoryIds ?? [])]);
  const findings = verdict.findings.map(({ rule, ...finding }) => (rule && known.has(rule) ? { ...finding, rule } : finding));
  return { ...verdict, findings };
}

export const parseRulesMode = (value) => {
  const mode = String(value ?? '').trim().toLowerCase();
  return ['off', 'advisory', 'on'].includes(mode) ? mode : 'advisory';
};

// { mode, rules } for this PR, or null when rules are off. `rules` is null when none could be used. The first review
// of a PR stores kit's sha so later pushes use the same rules. In on mode rules only count once that pin is safely on
// disk (a lost pin could silently move the PR to other rules), so an unreadable store or failed write means unavailable.
export async function rulesForReview({ cfg, token, api, pr, now }) {
  if (cfg.rulesMode !== 'on' && cfg.rulesMode !== 'advisory') return null;
  const key = `${cfg.repo}#${pr.number}`;
  const store = cfg.rulesStore;
  const sticky = store?.get(key);
  const rules = await loadRules({ api, token, stateDir: cfg.stateDir, now, sha: sticky,
    log: () => cfg.lifecycle?.('error', { repo: cfg.repo, number: pr.number, head: pr.head.sha, errorCategory: 'upstream' }) });
  const pinned = Boolean(store) && store.healthy && (sticky !== undefined || !rules || store.set(key, rules.sha));
  return { mode: cfg.rulesMode, rules: rules && (pinned || cfg.rulesMode !== 'on') ? rules : null };
}
