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

// manifest: { files: string[], blocking: string[] }; files: file name -> text. Throws on anything invalid.
export function validateRules(manifest, files) {
  if (!manifest || !Array.isArray(manifest.files) || !Array.isArray(manifest.blocking) ||
      manifest.files.length === 0 || manifest.files.length > MAX_FILES ||
      !manifest.files.every((name) => typeof name === 'string' && FILE_NAME.test(name)) ||
      !manifest.blocking.every((id) => typeof id === 'string' && /^R-\d+$/.test(id))) throw new Error('Invalid rules manifest');
  let total = 0;
  const rules = [];
  for (const name of manifest.files) {
    if (typeof files[name] !== 'string') throw new Error(`Missing rules file ${name}`);
    total += bytes(files[name]);
    rules.push(...parseRules(files[name]));
  }
  if (total > MAX_RULES_BYTES) throw new Error(`Rules exceed ${MAX_RULES_BYTES} bytes`);
  const ids = rules.map((rule) => rule.id);
  if (new Set(ids).size !== ids.length) throw new Error('Duplicate rule id');
  for (const rule of rules) {
    if (!/\nViolation:/.test(rule.body) || !/\nInstead:/.test(rule.body)) throw new Error(`Rule ${rule.id} needs Violation and Instead`);
  }
  const blocking = rules.filter((rule) => rule.id.startsWith('R-'));
  if (JSON.stringify(blocking.map((rule) => rule.id).sort()) !== JSON.stringify([...manifest.blocking].sort())) {
    throw new Error('Manifest blocking list does not match the R- rules');
  }
  if (blocking.reduce((sum, rule) => sum + bytes(rule.body), 0) > MAX_BLOCKING_BYTES) throw new Error(`Blocking rules exceed ${MAX_BLOCKING_BYTES} bytes`);
  const advisory = rules.filter((rule) => rule.id.startsWith('A-'));
  return { text: [...blocking, ...advisory].map((rule) => rule.body).join('\n\n'), blockingIds: blocking.map((rule) => rule.id) };
}

function atomicWrite(path, content) {
  const temp = `${path}.${randomUUID()}.tmp`;
  writeFileSync(temp, content, { mode: 0o600, flag: 'wx' });
  renameSync(temp, path);
}

const cacheDir = (stateDir) => join(stateDir, 'rules');
function validEntry(entry, sha) {
  return entry && typeof entry === 'object' && SHA.test(entry.sha) && (!sha || entry.sha === sha) &&
    typeof entry.text === 'string' && Array.isArray(entry.blockingIds) && Number.isFinite(entry.savedAt);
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
const result = ({ sha, text, blockingIds }) => ({ sha, text, blockingIds });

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

// Returns the rules for `sha` (or kit's current head), the newest valid cached rules if kit cannot be used,
// or null when nothing valid exists. Never throws: a kit problem must not fail a review.
export async function loadRules({ api, token, stateDir, now = Date.now, log = console.error, sha }) {
  try {
    if (sha !== undefined && !SHA.test(sha)) throw new Error('Invalid rules sha');
    const target = sha ?? await headSha({ api, token, stateDir, now });
    const cached = readCached(stateDir, target);
    if (cached) return result(cached);
    const rules = await fetchRules(api, token, target);
    try {
      mkdirSync(cacheDir(stateDir), { recursive: true, mode: 0o700 });
      atomicWrite(join(cacheDir(stateDir), `${target}.json`), JSON.stringify({ sha: target, savedAt: now(), ...rules }));
    } catch { /* an unwritable cache only costs a refetch */ }
    return { sha: target, ...rules };
  } catch (error) {
    log(`rules: using last good rules: ${String(error?.message ?? error).slice(0, 200)}`);
    const fallback = newestCached(stateDir);
    return fallback ? result(fallback) : null;
  }
}

// PR key ("owner/repo#number") -> kit sha the PR was first reviewed with. Losing it only changes
// which rules a PR sees, so a broken file is treated as empty and a failed write is not fatal.
export function createRulesStore(stateDir) {
  const path = join(stateDir, 'pr-rules.json');
  let map = new Map();
  try {
    for (const [key, value] of Object.entries(JSON.parse(readFileSync(path, 'utf8')))) if (SHA.test(value)) map.set(key, value);
  } catch { map = new Map(); }
  const save = () => { try { atomicWrite(path, JSON.stringify(Object.fromEntries(map))); } catch { /* memory still holds it */ } };
  return {
    get: (key) => map.get(key),
    set(key, sha) { map.set(key, sha); save(); },
    prune(openKeys) {
      let changed = false;
      for (const key of [...map.keys()]) if (!openKeys.has(key)) { map.delete(key); changed = true; }
      if (changed) save();
    },
  };
}
