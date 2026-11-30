import test from 'node:test';
import assert from 'node:assert/strict';
import { reviewEligibility, mergeEligibility, resolvePolicySource, planFileGroups, orchestrateGroupReviews } from './coverage.mjs';
const cfg = { repo: 'a/b', defaultBranch: 'main' };
const pr = { state: 'open', draft: false, head: { repo: { full_name: 'a/b' } }, base: { ref: 'feature', sha: 'a'.repeat(40), repo: { full_name: 'a/b', default_branch: 'main' } } };
const approve = () => ({ verdict: 'APPROVE', summary: 'Reviewed', findings: [] });
const file = (filename, patch = '+ok') => ({ filename, patch, status: 'modified' });
test('same-repo stacks can review but cannot merge; drafts, closed and forks excluded', () => {
  assert.equal(reviewEligibility(cfg, pr), true);
  assert.equal(mergeEligibility(cfg, pr), false);
  assert.equal(mergeEligibility(cfg, { ...pr, base: { ...pr.base, ref: 'main' } }), true);
  for (const changed of [{ ...pr, draft: true }, { ...pr, state: 'closed' }, { ...pr, head: { repo: { full_name: 'fork/b' } } }]) assert.equal(reviewEligibility(cfg, changed), false);
});
test('feature base policy resolves trusted default SHA while retaining selected base', async () => {
  let path;
  const source = await resolvePolicySource({ ...cfg, pr, api: async (p) => { path = p; return { sha: 'b'.repeat(40) }; } });
  assert.equal(path, '/repos/a/b/commits/main');
  assert.deepEqual(source, { ref: 'b'.repeat(40), selectedBaseSha: pr.base.sha });
  await assert.rejects(resolvePolicySource({ ...cfg, pr, api: async () => ({}) }));
});
test('planning retains rename and protection metadata and covers all files', () => {
  const files = [{ ...file('new.js'), previous_filename: 'protected/old.js', status: 'renamed' }, file('b.js')];
  const plan = planFileGroups(files, { maxGroupBytes: 150, isProtected: (f) => !!f.previous_filename });
  assert.equal(plan.ok, true);
  assert.equal(plan.groups.length, 2);
  assert.equal(plan.files[0].previous_filename, 'protected/old.js');
  assert.equal(plan.files[0].protected, true);
  assert.deepEqual(plan.groups.flatMap((g) => g.files.map((f) => f.filename)), ['new.js', 'b.js']);
});
test('missing patches and all work bounds refuse without partial approval', () => {
  for (const plan of [planFileGroups([file('a', undefined), { filename: 'b' }]), planFileGroups([file('a', 'x'.repeat(1000))], { maxGroupBytes: 100 }), planFileGroups([file('a'), file('b')], { maxTotalBytes: 100 }), planFileGroups([file('a'), file('b')], { maxFiles: 1 }), planFileGroups([file('a'), file('b')], { maxGroupBytes: 80, maxGroups: 1 })]) assert.equal(plan.ok, false);
});
test('all groups run even after invalid result and synthesis is withheld', async () => {
  const plan = planFileGroups([file('a'), file('b')], { maxGroupBytes: 80 });
  const visited = [];
  const result = await orchestrateGroupReviews({ plan, reviewGroup: async (g) => { visited.push(g.id); return visited.length === 1 ? null : approve(); }, synthesize: () => { throw new Error('must not run'); } });
  assert.equal(visited.length, 2); assert.equal(result.verdict, 'REQUEST_CHANGES');
});
test('incomplete synthesis fails and group blockers survive approving synthesis', async () => {
  const plan = planFileGroups([file('a'), file('b')], { maxGroupBytes: 80 });
  const finding = { severity: 'blocking', file: 'a', issue: 'Bug' };
  const reviewGroup = async () => ({ ...approve(), findings: [finding] });
  for (const coveredGroupIds of [undefined, ['group-1'], ['group-1', 'group-1']]) {
    const result = await orchestrateGroupReviews({ plan, reviewGroup, synthesize: async () => ({ ...approve(), coveredGroupIds }) });
    assert.equal(result.verdict, 'REQUEST_CHANGES'); assert.deepEqual(result.findings, [finding, finding]);
  }
  const result = await orchestrateGroupReviews({ plan, reviewGroup, synthesize: async ({ groups }) => ({ ...approve(), coveredGroupIds: groups.map((g) => g.id) }) });
  assert.equal(result.verdict, 'REQUEST_CHANGES'); assert.deepEqual(result.findings, [finding]);
});
test('complete clean synthesis can approve; omitted file plan cannot', async () => {
  const plan = planFileGroups([file('a')]);
  const options = { plan, reviewGroup: approve, synthesize: async ({ groups }) => ({ ...approve(), coveredGroupIds: groups.map((g) => g.id) }) };
  assert.equal((await orchestrateGroupReviews(options)).verdict, 'APPROVE');
  plan.groups[0].files = [];
  assert.equal((await orchestrateGroupReviews(options)).verdict, 'REQUEST_CHANGES');
});
