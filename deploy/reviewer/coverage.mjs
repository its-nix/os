// Pure coverage planning and injected, tool-free review orchestration.
const SHA = /^[0-9a-f]{40}$/;
export function reviewEligibility(cfg, pr) {
  return pr.state === 'open' && !pr.draft && pr.head?.repo?.full_name === cfg.repo &&
    pr.base?.repo?.full_name === cfg.repo && Boolean(pr.base?.ref);
}
export function mergeEligibility(cfg, pr) {
  return reviewEligibility(cfg, pr) && pr.base.ref === cfg.defaultBranch &&
    (pr.base.repo.default_branch ?? cfg.defaultBranch) === cfg.defaultBranch;
}
// Policy is always read from the trusted default branch. Review binding still uses
// the selected base SHA, including when the selected base is a feature branch.
export async function resolvePolicySource({ repo, defaultBranch, pr, api, token }) {
  if (!SHA.test(pr.base?.sha ?? '')) throw new Error('Invalid selected base SHA');
  const selectedBaseSha = pr.base.sha;
  if (pr.base.ref === defaultBranch) return { ref: selectedBaseSha, selectedBaseSha };
  const result = await api(`/repos/${repo}/commits/${encodeURIComponent(defaultBranch)}`, { token });
  if (!SHA.test(result?.sha ?? '')) throw new Error('Trusted default branch SHA unavailable');
  return { ref: result.sha, selectedBaseSha };
}
const bytes = (value) => Buffer.byteLength(value, 'utf8');
function coverageOptions(options) {
  const { maxGroupBytes = 80000, maxTotalBytes = 800000, maxGroups = 16, maxFiles = 1000,
    isProtected = () => false, sizeOf = bytes } = options;
  return { maxGroupBytes, maxTotalBytes, maxGroups, maxFiles, isProtected, sizeOf };
}
export function planFileGroups(files, options = {}) {
  const { maxGroupBytes, maxTotalBytes, maxGroups, maxFiles, isProtected, sizeOf } = coverageOptions(options);
  const refuse = (reason) => ({ ok: false, reason, groups: [], files: [], totalBytes: 0 });
  if (![maxGroupBytes, maxTotalBytes, maxGroups, maxFiles].every((x) => Number.isSafeInteger(x) && x > 0)) return refuse('Invalid coverage limits');
  if (!Array.isArray(files) || !files.length || files.length > maxFiles) return refuse('File coverage limit exceeded or no files');
  const normalized = normalizeFiles(files, { maxGroupBytes, maxTotalBytes, isProtected, sizeOf });
  if (normalized.error) return refuse(normalized.error);
  const grouped = groupFiles(normalized.entries, { maxGroupBytes, maxGroups });
  if (grouped.error) return refuse(grouped.error);
  return { ok: true, groups: grouped.groups, files: normalized.entries.map(({ entry }) => entry), totalBytes: normalized.totalBytes };
}
function fileError(file, seen) {
  if (!file || typeof file.filename !== 'string' || !file.filename || seen.has(file.filename)) return 'Invalid or duplicate file metadata';
  if (typeof file.patch !== 'string' || !file.patch.length) return `Missing patch: ${file.filename}`;
  return null;
}
function normalizeFiles(files, { maxGroupBytes, maxTotalBytes, isProtected, sizeOf }) {
  const entries = [], seen = new Set();
  let totalBytes = 0;
  for (const file of files) {
    const error = fileError(file, seen);
    if (error) return { error };
    seen.add(file.filename);
    const entry = { ...file, protected: Boolean(isProtected(file)) };
    const serialized = JSON.stringify(entry);
    const size = sizeOf(serialized);
    if (size > maxGroupBytes) return { error: `Single file exceeds group budget: ${file.filename}` };
    totalBytes += bytes(serialized);
    if (totalBytes > maxTotalBytes) return { error: 'Total coverage byte limit exceeded' };
    entries.push({ entry, size });
  }
  return { entries, totalBytes };
}
function groupFiles(normalized, { maxGroupBytes, maxGroups }) {
  const groups = [];
  for (const { entry, size } of normalized) {
    let group = groups.at(-1);
    if (!group || group.bytes + size > maxGroupBytes) {
      if (groups.length >= maxGroups) return { error: 'Coverage group limit exceeded' };
      group = { id: `group-${groups.length + 1}`, files: [], bytes: 0 };
      groups.push(group);
    }
    group.files.push(entry); group.bytes += size;
  }
  return { groups };
}
function validVerdict(v) {
  return v && ['APPROVE', 'REQUEST_CHANGES'].includes(v.verdict) && typeof v.summary === 'string' &&
    Array.isArray(v.findings) && v.findings.every((f) => f && ['blocking', 'non-blocking'].includes(f.severity) &&
      typeof f.file === 'string' && typeof f.issue === 'string');
}
const failure = (summary, findings = []) => ({ verdict: 'REQUEST_CHANGES', summary, findings, failed: true });
function validPlan(plan) {
  return plan?.ok && Array.isArray(plan.groups) && plan.groups.length;
}
function coverageError(plan) {
  if (!validPlan(plan)) return plan?.reason || 'Incomplete coverage plan';
  const expected = plan.files?.map((f) => f.filename);
  const actual = plan.groups.flatMap((g) => g.files.map((f) => f.filename));
  if (!expected?.length || new Set(actual).size !== actual.length || expected.length !== actual.length ||
      expected.some((name) => !actual.includes(name)) || new Set(plan.groups.map((g) => g.id)).size !== plan.groups.length) return 'Incomplete file coverage';
  return null;
}
async function runGroups(groups, reviewGroup) {
  const results = [];
  for (const group of groups) {
    try { results.push({ id: group.id, verdict: await reviewGroup(group) }); }
    catch { results.push({ id: group.id, verdict: null }); }
  }
  return results;
}
function completeSynthesis(final, results) {
  if (!validVerdict(final) || !Array.isArray(final.coveredGroupIds)) return false;
  return final.coveredGroupIds.length === results.length && new Set(final.coveredGroupIds).size === results.length &&
    results.every(({ id }) => final.coveredGroupIds.includes(id));
}
// Every group finding reaches the final verdict, where it is graded against the others.
function retainFindings(final, results) {
  const findings = [...final.findings];
  for (const finding of results.flatMap(({ verdict }) => verdict.findings)) {
    if (!findings.some((f) => f.severity === finding.severity && f.file === finding.file && f.issue === finding.issue)) findings.push(finding);
  }
  // A group or synthesis that rejected without naming anything cannot be capped or fixed, so the review does not pass.
  const unexplained = [final, ...results.map(({ verdict }) => verdict)]
    .some((verdict) => verdict.verdict === 'REQUEST_CHANGES' && !verdict.findings.length);
  const rejected = unexplained || findings.some((f) => f.severity === 'blocking');
  return { ...final, findings, verdict: rejected ? 'REQUEST_CHANGES' : final.verdict, ...(unexplained ? { failed: true } : {}) };
}
export async function orchestrateGroupReviews({ plan, reviewGroup, synthesize }) {
  const error = coverageError(plan);
  if (error) return failure(error);
  const results = await runGroups(plan.groups, reviewGroup);
  const blocking = results.flatMap(({ verdict }) => validVerdict(verdict) ? verdict.findings.filter((f) => f.severity === 'blocking') : []);
  if (results.some(({ verdict }) => !validVerdict(verdict))) return failure('Missing or invalid group verdict; coverage incomplete', blocking);
  let final;
  try { final = await synthesize({ groups: results, files: plan.files }); } catch { /* fail closed */ }
  if (!completeSynthesis(final, results)) return failure('Missing or incomplete cross-file synthesis', blocking);
  return retainFindings(final, results);
}
