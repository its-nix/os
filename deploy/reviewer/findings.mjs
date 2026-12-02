// Ranked findings and the blocking cap: the model lists and grades problems, code decides which ones block.
export const LEVELS = ['critical', 'high', 'medium', 'low'];
export const CATEGORIES = ['security', 'data-loss', 'safety', 'bug', 'claim', 'test', 'performance', 'maintainability', 'other'];
export const DEFAULT_MAX_BLOCKING = 3;
export const MAX_ISSUE_CHARS = 700;
export const MAX_NOTES = 5;
const BLOCKING_LEVELS = new Set(['critical', 'high']);
const LEGACY_LEVELS = { blocking: 'high', 'non-blocking': 'low' };
const FINDING_ID = /^F-[a-f0-9]{16}$/;
const RULE_ID = /^[RA]-\d{1,3}$/;

function levelOf(raw) {
  if (raw.level !== undefined) return String(raw.level).toLowerCase();
  return LEGACY_LEVELS[String(raw.severity).toLowerCase()];
}

const optional = (raw) => ({
  ...(Number.isSafeInteger(raw.line) && raw.line > 0 ? { line: raw.line } : {}),
  ...(FINDING_ID.test(raw.id || '') ? { id: raw.id } : {}),
  ...(RULE_ID.test(raw.rule || '') ? { rule: raw.rule } : {}),
});

// A model's finding in the reviewer's shape, or null when it is not one.
export function toFinding(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const level = levelOf(raw);
  if (!LEVELS.includes(level)) return null;
  return { severity: BLOCKING_LEVELS.has(level) ? 'blocking' : 'non-blocking', level,
    category: CATEGORIES.includes(raw.category) ? raw.category : 'other',
    file: String(raw.file ?? ''), issue: String(raw.issue ?? '').slice(0, MAX_ISSUE_CHARS), ...optional(raw) };
}

// "N" is a whole number of non-critical findings that may block; anything else means the default.
export function parseMaxBlocking(value) {
  return /^\d+$/.test(String(value ?? '').trim()) ? Number(value) : DEFAULT_MAX_BLOCKING;
}

const rank = (finding) => LEVELS.indexOf(finding.level);

// Every critical finding blocks, plus the first `max` other blocking ones; the rest are notes. The sort is stable,
// so within a level the model's own order decides.
export function capFindings(verdict, max = DEFAULT_MAX_BLOCKING) {
  if (verdict.failed) return verdict;
  let slots = max;
  const ranked = [...verdict.findings].sort((a, b) => rank(a) - rank(b)).map((finding) => {
    if (finding.severity !== 'blocking' || finding.level === 'critical') return finding;
    if (slots-- > 0) return finding;
    return { ...finding, severity: 'non-blocking' };
  });
  const blocking = ranked.filter((f) => f.severity === 'blocking');
  const notes = ranked.filter((f) => f.severity !== 'blocking');
  return { ...verdict, findings: [...blocking, ...notes.slice(0, MAX_NOTES)], omitted: Math.max(0, notes.length - MAX_NOTES) };
}
