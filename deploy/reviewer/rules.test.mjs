import test from 'node:test';
import assert from 'node:assert/strict';
import { MAX_RULES_BYTES, applyRules, createRulesSource, parseRulesMode, prepareGuidance, renderRulesBlock, validateRules } from './rules.mjs';

const rule = (id, text = id) => `### ${id} ${text}\nBody.\nViolation: v.\nInstead: i.\n`;
const MANIFEST = { files: ['core.md'], blocking: ['R-1'] };
const CORE = `# Rules\n\n${rule('R-1')}\n${rule('A-1', 'Keep <it> small & clear')}`;
const SHA = 'e'.repeat(40);
const encoded = (text) => ({ type: 'file', encoding: 'base64', size: Buffer.byteLength(text), content: Buffer.from(text).toString('base64') });
function kit({ manifest = MANIFEST, core = CORE, head = SHA } = {}) {
  const calls = [];
  const api = async (path) => {
    calls.push(path);
    if (path.endsWith('/commits/HEAD')) return { sha: head };
    return encoded(path.includes('manifest.json') ? JSON.stringify(manifest) : core);
  };
  return { api, calls };
}

test('a valid rulebook lists its blocking and advisory rules', () => {
  const rules = validateRules(MANIFEST, { 'core.md': CORE });
  assert.deepEqual([rules.blockingIds, rules.advisoryIds], [['R-1'], ['A-1']]);
});

test('an invalid rulebook is rejected', () => {
  for (const [manifest, core] of [[null, CORE], [{ files: [], blocking: [] }, CORE], [{ files: ['../x.md'], blocking: ['R-1'] }, CORE],
    [MANIFEST, rule('A-1')], [MANIFEST, rule('R-1') + rule('R-1')], [MANIFEST, '### R-1 no violation line\nBody.'],
    [{ ...MANIFEST, blocking: ['R-2'] }, CORE], [MANIFEST, CORE + 'x'.repeat(MAX_RULES_BYTES)]]) {
    assert.throws(() => validateRules(manifest, { 'core.md': core }), undefined, JSON.stringify(manifest));
  }
});

test('rules are read at kit head, which is cached briefly, and each commit once', async () => {
  let time = 0;
  const source = createRulesSource(() => time);
  const first = kit();
  assert.equal((await source.load(first.api, 't')).sha, SHA);
  assert.equal(first.calls.length, 3);
  await source.load(first.api, 't');
  assert.equal(first.calls.length, 3);
  time = 6 * 60_000;
  await source.load(first.api, 't');
  assert.equal(first.calls.length, 4);  // head only: the commit is already held
  await assert.rejects(createRulesSource().load(kit({ head: 'main' }).api, 't'));
});

const RULES = { sha: SHA, ...validateRules(MANIFEST, { 'core.md': CORE }) };
const graded = (rules, mode, level, category, id) => applyRules({ verdict: 'APPROVE', findings: [{ level, category, severity: ['critical', 'high'].includes(level) ? 'blocking' : 'non-blocking', file: 'a', issue: 'i', rule: id }] }, rules, mode).findings[0];

test('in advisory mode a rule alone cannot make a design finding block', () => {
  for (const category of ['maintainability', 'performance', 'other']) {
    for (const level of ['critical', 'high']) {
      const finding = graded(RULES, 'advisory', level, category, 'R-1');
      assert.deepEqual([finding.level, finding.severity, finding.rule], ['medium', 'non-blocking', 'R-1']);
    }
  }
  assert.equal(graded(RULES, 'advisory', 'low', 'other', 'R-1').level, 'low');
});

test('when rules are on, R- rules reach at most high and A- rules stay low', () => {
  assert.equal(graded(RULES, 'on', 'critical', 'maintainability', 'R-1').level, 'high');
  assert.equal(graded(RULES, 'on', 'critical', 'maintainability', 'A-1').level, 'low');
});

test('a rule tag never lowers a defect, security, data, safety, claim or test finding', () => {
  for (const category of ['security', 'data-loss', 'safety', 'bug', 'claim', 'test']) {
    for (const mode of ['advisory', 'on']) assert.equal(graded(RULES, mode, 'critical', category, 'A-1').level, 'critical', `${mode} ${category}`);
  }
});

test('an unknown rule ID is removed and changes nothing else', () => {
  const finding = graded(RULES, 'advisory', 'high', 'maintainability', 'R-9');
  assert.deepEqual([finding.level, 'rule' in finding], ['high', false]);
  assert.equal('rule' in graded(null, 'advisory', 'high', 'maintainability', 'R-1'), false);
});

test('the rules block is escaped and states the mode in level terms', () => {
  assert.match(renderRulesBlock(RULES, 'advisory'), /Keep &lt;it&gt; small &amp; clear/);
  assert.match(renderRulesBlock(RULES, 'advisory'), /graded medium or low/);
  assert.match(renderRulesBlock(RULES, 'on'), /R-1 that the diff shows may be graded high/);
  assert.doesNotMatch(renderRulesBlock(RULES, 'on') + renderRulesBlock(RULES, 'advisory'), /non-blocking/);
});

test('the mode defaults to advisory', () => {
  for (const [value, mode] of [[undefined, 'advisory'], ['ON', 'on'], [' off ', 'off'], ['maybe', 'advisory']]) assert.equal(parseRulesMode(value), mode);
});

test('guidance is empty when off or inactive, and says so when kit cannot be read', async () => {
  const source = createRulesSource();
  const cfg = { rulesMode: 'advisory', rulesSource: source, repo: 'its-nix/os' };
  const pr = { number: 1, head: { sha: SHA } };
  for (const options of [{ cfg: { ...cfg, rulesMode: 'off' }, active: true }, { cfg, active: false }, { cfg: { repo: 'x' }, active: true }]) {
    const off = await prepareGuidance({ ...options, api: async () => assert.fail('fetched'), token: 't', pr, limit: 10 });
    assert.deepEqual([off.fit((block) => `p${block}`), off.note()], ['p', '']);
  }
  const broken = await prepareGuidance({ cfg: { ...cfg, rulesSource: createRulesSource() }, active: true, api: async () => { throw new Error('down'); }, token: 't', pr, limit: 10 });
  assert.equal(broken.note(), ' · rules: unavailable');
});

test('rules are left out of any prompt they would push past the limit', async () => {
  const guidance = await prepareGuidance({ cfg: { rulesMode: 'on', rulesSource: createRulesSource(), repo: 'x' }, active: true,
    api: kit().api, token: 't', pr: { number: 1, head: { sha: SHA } }, limit: 5_000 });
  assert.match(guidance.fit((block) => `p${block}`), /<engineering_rules>/);
  assert.equal(guidance.note(), ` · rules: ${SHA.slice(0, 7)}`);
  assert.equal(guidance.fit((block) => `${'p'.repeat(4_990)}${block}`), 'p'.repeat(4_990));
  assert.equal(guidance.note(), ' · rules: skipped (size)');
});

test('a rulebook that was left out of a prompt lowers no finding', async () => {
  const options = { cfg: { rulesMode: 'advisory', rulesSource: createRulesSource(), repo: 'x' }, active: true, token: 't', pr: { number: 1, head: { sha: SHA } }, limit: 5_000 };
  const verdict = { verdict: 'REQUEST_CHANGES', findings: [{ level: 'high', severity: 'blocking', category: 'performance', file: 'a', issue: 'i', rule: 'R-1' }] };
  const sent = await prepareGuidance({ ...options, api: kit().api });
  sent.fit((block) => block);
  assert.equal(sent.apply(verdict).findings[0].level, 'medium');
  const left = await prepareGuidance({ ...options, api: kit().api });
  left.fit((block) => block);
  left.fit((block) => `${'p'.repeat(4_990)}${block}`);  // one prompt of several went without the rules
  const [finding] = left.apply(verdict).findings;
  assert.deepEqual([finding.level, finding.severity, 'rule' in finding], ['high', 'blocking', false]);
});
