// One capped full review per change, then follow-ups that only check the findings left open.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { REREVIEW, decide, parseProtectedPaths, reviewOne } from './reviewer.mjs';
import { readOpenState, writeOpenState } from './followup.mjs';
import { orchestrateGroupReviews } from './coverage.mjs';

const PR = { number: 5, title: 't', body: 'Builder: codex', draft: false, base: { ref: 'main', sha: 'c'.repeat(40) },
  head: { sha: 'd'.repeat(40), repo: { full_name: 'its-nix/os' } } };
const CFG = { repo: 'its-nix/os', defaultBranch: 'main', appId: '1', pool: ['grok'], timeoutMs: 1000, maxBlocking: 2,
  policy: parseProtectedPaths('/.github/ @o\n') };
const BINDING = `${CFG.policy.version}:ordinary:${PR.base.sha}:repo:${CFG.repo}:ref:main:pr:5`;
const EARLIER = 'a'.repeat(40);
const id = (n) => `F-${String(n).padStart(16, '0')}`;
const open = (n) => ({ id: id(n), severity: 'blocking', level: 'high', category: 'bug', file: `f${n}.mjs`, issue: `broken ${n}` });
const found = (level, issue) => ({ level, category: 'bug', file: 'a.mjs', issue });
const reply = (verdict, findings = [], extra = {}) => JSON.stringify({ verdict, summary: 'because', findings, ...extra });
const resolved = (...ids) => reply('APPROVE', [], { resolutions: ids.map((n) => ({ id: id(n), state: 'resolved', evidence: 'fixed' })) });
const rejection = (summary) => ({ id: 3, status: 'completed', conclusion: 'failure', external_id: BINDING,
  output: { title: 'REQUEST_CHANGES by codex', summary } });
const print = (text) => createHash('sha256').update(text).digest('hex').slice(0, 24);
const capped = (findings, size = 10, policy = print(CFG.policy.version)) => rejection(`Report\n\n${writeOpenState({ open: findings, size, policy })}`);
const approval = { id: 4, status: 'completed', conclusion: 'success', external_id: BINDING, output: { title: 'APPROVE by codex', summary: 'ok' } };

async function review(answer, { earlier = [], existing = [], data = {}, cfg = {} } = {}) {
  const calls = [];
  const prompts = [];
  const api = async (path, { method = 'GET', body } = {}) => {
    calls.push([method, path, body]);
    if (path === '/graphql') return { data: { repository: { pullRequest: { timelineItems: { nodes: earlier.length ? [{ commit: { oid: EARLIER } }] : [], pageInfo: {} } } } } };
    if (path.includes('/check-runs?')) {
      const runs = path.includes(EARLIER) ? earlier : existing;
      return { check_runs: runs.map((run) => ({ app: { id: 1 }, ...run })) };
    }
    if (method === 'POST') return { id: 7 };
    if (path.includes('/pulls/')) return { head: { sha: PR.head.sha }, base: { ref: 'main', sha: PR.base.sha } };
    return {};
  };
  await reviewOne({ ...CFG, ...cfg }, 't', PR, { gh: api, collect: async () => ({ diff: '+x', commits: [], size: 10, ...data }),
    run: async (_cmd, _args, _t, _env, opts) => { prompts.push(opts.input); return { ok: true, out: answer }; } });
  const check = calls.filter(([method]) => method === 'PATCH').at(-1)[2];
  const state = readOpenState({ conclusion: check.conclusion, output: check.output });
  return { check, prompts, state, summary: check.output.summary, blocking: (check.output.summary.match(/^- \*\*blocking\*\*/gm) || []).length };
}

const FOLLOWUP = /Check only whether each finding listed below is fixed/;

test('only the first N most serious findings block, and they are recorded as open', async () => {
  const answer = reply('REQUEST_CHANGES', [found('low', 'nit'), found('high', 'h1'), found('high', 'h2'), found('high', 'h3')]);
  const { check, blocking, state, summary } = await review(answer);
  assert.equal(check.conclusion, 'failure');
  assert.equal(check.output.title, 'REQUEST_CHANGES by grok');
  assert.equal(blocking, 2);
  assert.deepEqual(state.open.map((f) => f.issue), ['h1', 'h2']);
  assert.equal(state.size, 10);
  assert.match(summary, /- \*\*non-blocking\*\*[^\n]*h3/);
});

test('code decides the result from the capped findings, not from the model verdict word', async () => {
  const lenient = await review(reply('REQUEST_CHANGES', [found('medium', 'm')]));
  assert.deepEqual([lenient.check.conclusion, lenient.check.output.title], ['success', 'APPROVE by grok']);
  const strict = await review(reply('APPROVE', [found('high', 'h')]));
  assert.deepEqual([strict.check.conclusion, strict.check.output.title], ['failure', 'REQUEST_CHANGES by grok']);
  const dialled = await review(reply('REQUEST_CHANGES', [found('high', 'h')]), { cfg: { maxBlocking: 0 } });
  assert.equal(dialled.check.conclusion, 'success');
});

test('a rejection with nothing to point at fails and leaves no open list', async () => {
  const { check, state } = await review(reply('REQUEST_CHANGES'));
  assert.equal(check.conclusion, 'failure');
  assert.equal(state, null);
});

test('the full review asks for graded, ordered findings and lists what not to report', async () => {
  const { prompts } = await review(reply('APPROVE'));
  for (const text of [/"level":"critical"\|"high"\|"medium"\|"low"/, /Order findings from most to least serious/,
    /already present before this pull request/, /a linter or compiler would catch/]) assert.match(prompts[0], text);
});

test('a push after a rejection is only checked against the open findings', async () => {
  const { check, prompts } = await review(resolved(1, 2), { earlier: [capped([open(1), open(2)])] });
  assert.equal(prompts.length, 1);
  assert.match(prompts[0], FOLLOWUP);
  assert.deepEqual([check.conclusion, check.output.title], ['success', 'APPROVE by grok']);
});

test('a follow-up keeps what is not shown fixed and ignores anything new', async () => {
  const answer = reply('REQUEST_CHANGES', [found('critical', 'something new')], { resolutions: [{ id: id(1), state: 'resolved', evidence: 'fixed' }] });
  const { check, state, summary, blocking } = await review(answer, { earlier: [capped([open(1), open(2)], 33)] });
  assert.equal(check.conclusion, 'failure');
  assert.equal(blocking, 1);
  assert.deepEqual(state.open.map((f) => f.id), [id(2)]);
  assert.equal(state.size, 33);  // still measured from the full review
  assert.doesNotMatch(summary, /something new/);
});

test('a new head after an approval gets a full review', async () => {
  const { prompts } = await review(reply('APPROVE'), { earlier: [approval, capped([open(1)])] });
  assert.doesNotMatch(prompts[0], FOLLOWUP);
  assert.doesNotMatch(prompts[0], /broken 1/);
});

test('an explicit re-review is a full review that still sees the open findings', async () => {
  const requested = { id: 9, status: 'queued', external_id: BINDING, output: { title: REREVIEW } };
  const { prompts } = await review(reply('APPROVE'), { earlier: [capped([open(1)])], existing: [requested] });
  assert.doesNotMatch(prompts[0], FOLLOWUP);
  assert.match(prompts[0], /<prior_blocking_findings>[\s\S]*broken 1/);
});

test('a rejection from before this format gets a full review that carries its findings', async () => {
  const { prompts } = await review(reply('APPROVE'), { earlier: [rejection('Why\n\n- **blocking** a.mjs: old style defect')] });
  assert.doesNotMatch(prompts[0], FOLLOWUP);
  assert.match(prompts[0], /old style defect/);
});

test('a push that grows the change far beyond a fix gets a full review', async () => {
  const grown = await review(reply('APPROVE'), { earlier: [capped([open(1)], 10)], data: { size: 411 } });
  assert.doesNotMatch(grown.prompts[0], FOLLOWUP);
  const fix = await review(resolved(1), { earlier: [capped([open(1)], 10)], data: { size: 410 } });
  assert.match(fix.prompts[0], FOLLOWUP);
});

test('a follow-up of a large change reads the cited files, or falls back to a full review', async () => {
  const patches = [{ filename: 'f1.mjs', status: 'modified', patch: '+cited' }, { filename: 'big.mjs', status: 'modified', patch: '+y' }];
  const narrow = await review(resolved(1), { earlier: [capped([open(1)])], data: { diff: 'z'.repeat(320_000), patches } });
  assert.match(narrow.prompts[0], FOLLOWUP);
  assert.match(narrow.prompts[0], /\+cited/);
  const huge = await review(reply('APPROVE'), { earlier: [capped([open(1)])], data: { diff: 'z'.repeat(320_000) } });
  assert.equal(huge.prompts.length, 0);  // the full review cannot fit either, and says so
  assert.equal(huge.check.output.title, 'Not reviewable');
});

test('long file paths do not break the recorded open list', async () => {
  const long = `src/routes/${'nested/'.repeat(12)}page.server.ts`;
  const { state } = await review(reply('REQUEST_CHANGES', [{ ...found('high', 'h'), file: long }]));
  assert.equal(state.open.length, 1);
});

test('incomplete group coverage fails even when every finding is minor', async () => {
  const plan = { ok: true, groups: [{ id: 'group-1', files: [{ filename: 'a' }] }], files: [{ filename: 'a' }] };
  const minor = { verdict: 'APPROVE', summary: 's', findings: [], contracts: [] };
  const cases = [
    { reviewGroup: async () => null, synthesize: async () => minor },
    { reviewGroup: async () => minor, synthesize: async () => ({ ...minor, coveredGroupIds: [] }) },
    { reviewGroup: async () => ({ ...minor, verdict: 'REQUEST_CHANGES' }), synthesize: async () => ({ ...minor, coveredGroupIds: ['group-1'] }) },
  ];
  for (const callbacks of cases) assert.equal((await orchestrateGroupReviews({ plan, ...callbacks })).failed, true);
  const fine = await orchestrateGroupReviews({ plan, reviewGroup: async () => minor, synthesize: async () => ({ ...minor, coveredGroupIds: ['group-1'] }) });
  assert.equal(fine.failed, undefined);
});

test('a large change whose groups raise only minor findings passes and lists them', async () => {
  const group = (verdict, findings) => ({ verdict, summary: 's', findings, contracts: [] });
  const plan = { ok: true, groups: [{ id: 'group-1', files: [{ filename: 'a' }] }], files: [{ filename: 'a' }] };
  const minor = { severity: 'non-blocking', level: 'medium', file: 'a', issue: 'narrow case' };
  const merged = await orchestrateGroupReviews({ plan, reviewGroup: async () => group('REQUEST_CHANGES', [minor]),
    synthesize: async () => ({ ...group('APPROVE', []), coveredGroupIds: ['group-1'] }) });
  assert.equal(merged.verdict, 'APPROVE');
  assert.equal(merged.failed, undefined);
  assert.deepEqual(merged.findings, [minor]);
  assert.equal(decide(merged).conclusion, 'success');
});

// Real collection, so the fingerprint is the one production computes.
const patch = (body, header = '@@ -1,3 +1,4 @@') => ({ filename: 'src/a.mjs', status: 'modified', patch: `${header}\n${body}` });
const BODY = ' use();\n+check();\n done();';
async function collected(files, { earlier = [], existing = [], policy = CFG.policy, accepted = '' } = {}) {
  const calls = [];
  const prompts = [];
  const api = async (path, { method = 'GET', body } = {}) => {
    calls.push([method, path, body]);
    if (path === '/graphql') return { data: { repository: { pullRequest: { timelineItems: { nodes: earlier.length ? [{ commit: { oid: EARLIER } }] : [], pageInfo: {} } } } } };
    if (path.includes('/check-runs?')) return { check_runs: (path.includes(EARLIER) ? earlier : existing).map((run) => ({ app: { id: 1 }, ...run })) };
    if (method === 'POST') return { id: 7 };
    if (path.includes('/compare/')) return { files, commits: [] };
    if (path.includes('/pulls/')) return { head: { sha: PR.head.sha }, base: { ref: 'main', sha: PR.base.sha } };
    return {};
  };
  await reviewOne({ ...CFG, policy }, 't', PR, { gh: api, accepted: () => accepted, run: async (_cmd, _args, _t, _env, opts) => { prompts.push(opts.input); return { ok: true, out: reply('APPROVE') }; } });
  const check = calls.filter(([method]) => method === 'PATCH').at(-1)[2];
  return { check, prompts, asEarlier: { id: 3, status: 'completed', conclusion: check.conclusion, external_id: BINDING, output: check.output } };
}

test('an approval is kept, without a model call, when the change itself is unchanged', async () => {
  const first = await collected([patch(BODY)]);
  const merged = await collected([patch(BODY, '@@ -40,3 +52,4 @@')], { earlier: [first.asEarlier] });
  assert.equal(merged.prompts.length, 0);
  assert.deepEqual([merged.check.conclusion, merged.check.output.title], ['success', 'APPROVE by grok']);
  assert.match(merged.check.output.summary, new RegExp(`no new changes since ${EARLIER.slice(0, 7)}`));
  const again = await collected([patch(BODY)], { earlier: [merged.asEarlier] });
  assert.equal(again.prompts.length, 0);
});

test('anything that changes the diff or the policy is reviewed again in full', async () => {
  const first = await collected([patch(BODY)]);
  for (const files of [[patch(' use();\n+checked();\n done();')], [patch('+check();\n use();\n done();')],
    [patch(BODY), { ...patch(BODY), filename: 'src/b.mjs' }]]) {
    assert.equal((await collected(files, { earlier: [first.asEarlier] })).prompts.length, 1, files[0].patch);
  }
  const policy = { ...CFG.policy, version: `${CFG.policy.version}:tighter` };
  const other = { ...first.asEarlier, external_id: first.asEarlier.external_id };
  assert.equal((await collected([patch(BODY)], { earlier: [other], policy })).prompts.length, 1);
  const legacy = { ...first.asEarlier, output: { title: 'APPROVE by grok', summary: 'ok' } };
  assert.equal((await collected([patch(BODY)], { earlier: [legacy] })).prompts.length, 1);
});

test('an explicit re-review is never answered from a kept approval', async () => {
  const first = await collected([patch(BODY)]);
  const requested = { id: 9, status: 'queued', external_id: first.asEarlier.external_id, output: { title: REREVIEW } };
  assert.equal((await collected([patch(BODY)], { earlier: [first.asEarlier], existing: [requested] })).prompts.length, 1);
});

test('an approval is not kept past a later record on the same head', async () => {
  const first = await collected([patch(BODY)]);
  const moved = { id: 9, status: 'completed', conclusion: 'failure', external_id: BINDING.replace(PR.base.sha, '9'.repeat(40)),
    output: { title: 'Base moved', summary: 'x' } };
  assert.equal((await collected([patch(BODY)], { earlier: [first.asEarlier], existing: [moved] })).prompts.length, 1);
  const older = { ...moved, id: 1 };
  assert.equal((await collected([patch(BODY)], { earlier: [first.asEarlier], existing: [older] })).prompts.length, 0);
});

test('the same lines under another function or with other counts are reviewed again', async () => {
  const first = await collected([patch(BODY, '@@ -1,3 +1,4 @@ function testHelper() {')]);
  for (const header of ['@@ -1,3 +1,4 @@ function production() {', '@@ -1,9 +1,4 @@ function testHelper() {']) {
    assert.equal((await collected([patch(BODY, header)], { earlier: [first.asEarlier] })).prompts.length, 1, header);
  }
  const shifted = await collected([patch(BODY, '@@ -90,3 +91,4 @@ function testHelper() {')], { earlier: [first.asEarlier] });
  assert.equal(shifted.prompts.length, 0);
});

test('an approval made under an accepted risk is kept only where that risk is accepted', async () => {
  const first = await collected([patch(BODY)], { accepted: 'slow start' });
  assert.equal((await collected([patch(BODY)], { earlier: [first.asEarlier] })).prompts.length, 1);
  assert.equal((await collected([patch(BODY)], { earlier: [first.asEarlier], accepted: 'something else' })).prompts.length, 1);
  assert.equal((await collected([patch(BODY)], { earlier: [first.asEarlier], accepted: 'slow start' })).prompts.length, 0);
});

test('a follow-up runs only under the policy and base branch of its full review', async () => {
  const stale = await review(reply('APPROVE'), { earlier: [capped([open(1)], 10, print('older policy'))] });
  assert.doesNotMatch(stale.prompts[0], FOLLOWUP);
  assert.match(stale.prompts[0], /broken 1/);  // still told what was open
  const retargeted = { ...capped([open(1)]), external_id: BINDING.replace(':ref:main', ':ref:feature') };
  assert.doesNotMatch((await review(reply('APPROVE'), { earlier: [retargeted] })).prompts[0], FOLLOWUP);
});

test('a synthesis that rejects without naming anything is not rescued by group notes', async () => {
  const group = (verdict, findings) => ({ verdict, summary: 's', findings, contracts: [] });
  const plan = { ok: true, groups: [{ id: 'group-1', files: [{ filename: 'a' }] }], files: [{ filename: 'a' }] };
  const minor = { severity: 'non-blocking', level: 'medium', file: 'a', issue: 'narrow case' };
  const merged = await orchestrateGroupReviews({ plan, reviewGroup: async () => group('APPROVE', [minor]),
    synthesize: async () => ({ ...group('REQUEST_CHANGES', []), coveredGroupIds: ['group-1'] }) });
  assert.equal(merged.failed, true);
  assert.equal(decide(merged).conclusion, 'failure');
});

const RULEBOOK = { sha: 'f'.repeat(40), text: '### R-4 No visible duplication\nViolation: v\nInstead: i', blockingIds: ['R-4'], advisoryIds: [] };
const withRules = { cfg: { rulesMode: 'advisory', rulesSource: { load: async () => RULEBOOK } } };
const tagged = (category) => ({ level: 'high', category, rule: 'R-4', file: 'a.mjs', issue: 'copied block' });

test('a full review carries the shared rules, names them, and tags findings', async () => {
  const { check, prompts, summary } = await review(reply('REQUEST_CHANGES', [tagged('maintainability'), found('low', 'nit')]), withRules);
  assert.match(prompts[0], /<engineering_rules>[\s\S]*R-4 No visible duplication/);
  assert.match(summary, /· rules: fffffff/);
  assert.match(summary, /- \*\*non-blocking\*\* a\.mjs: \(medium, maintainability\) \[R-4\] copied block/);
  assert.equal(check.conclusion, 'success');
});

test('a rule tag does not excuse a missing test', async () => {
  const { check, state } = await review(reply('REQUEST_CHANGES', [tagged('test')]), withRules);
  assert.equal(check.conclusion, 'failure');
  assert.equal(state.open[0].rule, 'R-4');
});

test('follow-ups neither fetch nor send the rules', async () => {
  const never = { cfg: { rulesMode: 'on', rulesSource: { load: async () => assert.fail('fetched') } } };
  const { prompts, summary } = await review(resolved(1), { earlier: [capped([open(1)])], ...never });
  assert.doesNotMatch(prompts[0], /engineering_rules/);
  assert.doesNotMatch(summary, /rules:/);
});

test('an unreadable rulebook leaves the base review as it is', async () => {
  const down = { cfg: { rulesMode: 'on', rulesSource: { load: async () => { throw new Error('down'); } } } };
  const { check, summary } = await review(reply('APPROVE'), down);
  assert.equal(check.conclusion, 'success');
  assert.match(summary, /· rules: unavailable/);
});
