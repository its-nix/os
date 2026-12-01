import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, existsSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { RULES_REPO, MAX_RULES_BYTES, MAX_BLOCKING_BYTES, validateRules, loadRules, createRulesStore, renderRulesBlock, enforceRules, parseRulesMode } from './rules.mjs';

const sha = (c) => c.repeat(40);
const rule = (id, extra = '') => `### ${id} Title ${id}\nStatement ${id}.\nViolation: v\nInstead: i${extra}\n`;
const core = (...ids) => `# Header\n\n${ids.map((id) => rule(id)).join('\n')}`;
const MANIFEST = { files: ['core.md'], blocking: ['R-1'] };
const FILES = { 'core.md': core('A-1', 'R-1') };
const stateDir = (t) => { const dir = mkdtempSync(join(tmpdir(), 'rules-')); t.after(() => rmSync(dir, { recursive: true, force: true })); return dir; };

function kit({ head = sha('a'), manifest = MANIFEST, files = FILES } = {}) {
  const state = { head, manifest, files, calls: [], down: null };
  const b64 = (text) => Buffer.from(text).toString('base64');
  state.api = async (path) => {
    state.calls.push(path);
    if (state.down) throw Object.assign(new Error('kit down'), { status: state.down });
    if (path === `/repos/${RULES_REPO}/commits/HEAD`) return { sha: state.head };
    const match = path.match(new RegExp(`^/repos/${RULES_REPO}/contents/rules/([^?]+)\\?ref=([0-9a-f]{40})$`));
    if (!match) throw Object.assign(new Error(`unexpected ${path}`), { status: 404 });
    const text = match[1] === 'manifest.json' ? JSON.stringify(state.manifest) : state.files[match[1]];
    if (text === undefined) throw Object.assign(new Error('missing'), { status: 404 });
    return { type: 'file', encoding: 'base64', size: Buffer.byteLength(text), content: b64(text) };
  };
  return state;
}
const headCalls = (k) => k.calls.filter((p) => p.endsWith('/commits/HEAD')).length;

test('validateRules orders blocking before advisory', () => {
  const { text, blockingIds } = validateRules(MANIFEST, FILES);
  assert.deepEqual(blockingIds, ['R-1']);
  assert.deepEqual(validateRules(MANIFEST, FILES).advisoryIds, ['A-1']);
  assert.ok(text.indexOf('### R-1') >= 0 && text.indexOf('### R-1') < text.indexOf('### A-1'));
  assert.doesNotMatch(text, /# Header/);
});

test('validateRules rejects a missing file', () => {
  assert.throws(() => validateRules({ files: ['core.md', 'gone.md'], blocking: ['R-1'] }, FILES), /gone\.md/);
});
test('validateRules rejects duplicate ids', () => {
  assert.throws(() => validateRules(MANIFEST, { 'core.md': core('R-1', 'R-1') }), /duplicate/i);
});
test('validateRules rejects a blocking list that differs from the R- headings', () => {
  assert.throws(() => validateRules({ files: ['core.md'], blocking: ['R-1', 'R-9'] }, FILES), /blocking/i);
  assert.throws(() => validateRules({ files: ['core.md'], blocking: [] }, FILES), /blocking/i);
});
test('validateRules rejects more than 12288 bytes total', () => {
  const big = { 'core.md': core('R-1', 'A-1') + 'x'.repeat(MAX_RULES_BYTES) };
  assert.throws(() => validateRules(MANIFEST, big), /12288|bytes/);
});
test('validateRules rejects blocking rules over 6144 bytes', () => {
  const body = `### R-1 Big\nStatement.\nViolation: ${'x'.repeat(MAX_BLOCKING_BYTES)}\nInstead: i\n`;
  assert.throws(() => validateRules(MANIFEST, { 'core.md': body }), /6144|blocking/);
});
test('validateRules rejects a rule without Violation or Instead', () => {
  assert.throws(() => validateRules(MANIFEST, { 'core.md': '### R-1 Bare\nStatement only.\n' }), /Violation|Instead/);
});

test('loadRules fetches head then files and caches by sha', async (t) => {
  const dir = stateDir(t), k = kit();
  const rules = await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 0 });
  assert.equal(rules.sha, sha('a'));
  assert.deepEqual(rules.blockingIds, ['R-1']);
  assert.match(rules.text, /### R-1/);
  assert.ok(k.calls.includes(`/repos/${RULES_REPO}/contents/rules/manifest.json?ref=${sha('a')}`));
  assert.ok(existsSync(join(dir, 'rules', `${sha('a')}.json`)));
});

test('loadRules reuses the head within 5 minutes and refetches after', async (t) => {
  const dir = stateDir(t), k = kit();
  await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 0 });
  k.head = sha('b');
  const within = await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 4 * 60_000 });
  assert.equal(within.sha, sha('a'));
  assert.equal(headCalls(k), 1);
  const after = await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 5 * 60_000 + 1 });
  assert.equal(after.sha, sha('b'));
  assert.equal(headCalls(k), 2);
});

test('loadRules with a sha fetches that sha and never asks for head', async (t) => {
  const k = kit();
  const rules = await loadRules({ api: k.api, token: 't', stateDir: stateDir(t), now: () => 0, sha: sha('c') });
  assert.equal(rules.sha, sha('c'));
  assert.equal(headCalls(k), 0);
  assert.ok(k.calls.every((p) => !p.includes('/commits/') || p.includes(sha('c'))));
});

test('a cached sha is served without any API call', async (t) => {
  const dir = stateDir(t), k = kit();
  await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 0 });
  const before = k.calls.length;
  const again = await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 1, sha: sha('a') });
  assert.equal(again.sha, sha('a'));
  assert.equal(k.calls.length, before);
});

test('kit 500 returns the last good rules and logs', async (t) => {
  const dir = stateDir(t), k = kit(), logs = [];
  await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 0 });
  k.down = 500;
  const rules = await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 10 * 60_000, log: (m) => logs.push(m) });
  assert.equal(rules.sha, sha('a'));
  assert.equal(logs.length, 1);
});

test('kit 404 with an empty cache returns null', async (t) => {
  const k = kit(); k.down = 404;
  assert.equal(await loadRules({ api: k.api, token: 't', stateDir: stateDir(t), now: () => 0, log: () => {} }), null);
});

test('an invalid new sha falls back to the last good rules', async (t) => {
  const dir = stateDir(t), k = kit();
  await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 0 });
  k.head = sha('b'); k.manifest = { files: ['core.md', 'gone.md'], blocking: ['R-1'] };
  const rules = await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 10 * 60_000, log: () => {} });
  assert.equal(rules.sha, sha('a'));
});

test('a requested sha that cannot be fetched returns null and never substitutes another sha', async (t) => {
  const dir = stateDir(t), k = kit(), logs = [];
  await loadRules({ api: k.api, token: 't', stateDir: dir, now: () => 0 });
  const down = async () => { throw Object.assign(new Error('x'), { status: 404 }); };
  assert.equal(await loadRules({ api: down, token: 't', stateDir: dir, now: () => 1, sha: sha('d'), log: (m) => logs.push(m) }), null);
  assert.equal(logs.length, 1);
});

test('the store persists across instances and prune drops that repository\'s closed PRs only', (t) => {
  const dir = stateDir(t);
  const first = createRulesStore(dir);
  first.set('o/r#1', sha('a')); first.set('o/r#2', sha('b')); first.set('x/y#1', sha('c'));
  const second = createRulesStore(dir);
  assert.equal(second.get('o/r#1'), sha('a'));
  second.prune(new Set(['o/r#2']), 'o/r');
  assert.equal(createRulesStore(dir).get('o/r#1'), undefined);
  assert.equal(createRulesStore(dir).get('o/r#2'), sha('b'));
  assert.equal(createRulesStore(dir).get('x/y#1'), sha('c'), 'other repositories are untouched');
});

test('a corrupt store file is reported unhealthy and holds no pins', (t) => {
  const dir = stateDir(t);
  createRulesStore(dir).set('o/r#1', sha('a'));
  writeFileSync(join(dir, 'pr-rules.json'), '{not json');
  const store = createRulesStore(dir);
  assert.equal(store.healthy, false);
  assert.equal(store.get('o/r#1'), undefined);
  assert.equal(createRulesStore(stateDir(t)).healthy, true, 'a missing file is a healthy empty store');
});
test('a failed pin write returns false and leaves no pin behind', (t) => {
  const store = createRulesStore(join(stateDir(t), 'missing-directory'));
  assert.equal(store.healthy, true);
  assert.equal(store.set('o/r#1', sha('a')), false);
  assert.equal(store.get('o/r#1'), undefined);
});
test('a successful pin write returns true', (t) => {
  assert.equal(createRulesStore(stateDir(t)).set('o/r#1', sha('a')), true);
});

test('a malformed cached entry for the requested sha is ignored and never served', async (t) => {
  const dir = stateDir(t);
  mkdirSync(join(dir, 'rules'));
  for (const bad of [{ text: '', blockingIds: [], advisoryIds: [] }, { text: 'no headings', blockingIds: ['R-1'], advisoryIds: [] },
    { text: 'x'.repeat(MAX_RULES_BYTES + 1), blockingIds: ['R-1'], advisoryIds: [] }, { text: '### R-1 T\n', blockingIds: [], advisoryIds: [] }]) {
    writeFileSync(join(dir, 'rules', `${sha('d')}.json`), JSON.stringify({ sha: sha('d'), savedAt: 1, ...bad }));
    const down = async () => { throw Object.assign(new Error('x'), { status: 500 }); };
    assert.equal(await loadRules({ api: down, token: 't', stateDir: dir, now: () => 2, sha: sha('d'), log: () => {} }), null);
    const rules = await loadRules({ api: kit().api, token: 't', stateDir: dir, now: () => 3, sha: sha('d') });
    assert.deepEqual(rules.blockingIds, ['R-1']);
  }
});
test('validateRules rejects a rulebook with no blocking rules', () => {
  assert.throws(() => validateRules({ files: ['core.md'], blocking: [] }, { 'core.md': core('A-1') }), /blocking/i);
});

const RULES = { sha: sha('a'), text: '### R-1 <b>Tests</b>\nStatement.', blockingIds: ['R-1', 'R-2'], advisoryIds: ['A-1', 'A-2'] };
const finding = (severity, rule, file = 'a.js') => ({ severity, file, issue: `issue ${rule ?? 'plain'}`, ...(rule ? { rule } : {}) });
const verdictOf = (verdict, ...findings) => ({ verdict, summary: 'Because.', findings });

test('renderRulesBlock escapes markup and names the sha', () => {
  const block = renderRulesBlock(RULES, 'on');
  assert.match(block, /^<engineering_rules>/);
  assert.match(block, /<\/engineering_rules>\n*$/);
  assert.ok(block.includes('&lt;b&gt;Tests&lt;/b&gt;'));
  assert.ok(block.includes(sha('a').slice(0, 7)));
  assert.match(block, /every blocking finding/i);
  assert.match(block, /R-1, R-2/);
  assert.match(block, /never request changes[^\n]*A-/i);
  assert.match(block, /never advisory/i);
});
test('renderRulesBlock in advisory mode says the rules add no blocking grounds', () => {
  const block = renderRulesBlock(RULES, 'advisory');
  assert.match(block, /advisory mode[^\n]*no blocking grounds/i);
  assert.match(block, /already block/i);
});

test('rule tags that are not in the loaded rules are removed and the finding keeps its severity', () => {
  const out = enforceRules(verdictOf('REQUEST_CHANGES', finding('blocking', 'R-9'), finding('blocking', 'R-01'), finding('blocking', 'A-7')), RULES);
  assert.deepEqual(out.findings.map((f) => f.severity), ['blocking', 'blocking', 'blocking']);
  assert.ok(out.findings.every((f) => !Object.hasOwn(f, 'rule')));
  assert.equal(out.verdict, 'REQUEST_CHANGES');
});
test('code never lowers a finding severity, even inside a model APPROVE', () => {
  const out = enforceRules(verdictOf('APPROVE', finding('blocking', 'A-1'), finding('blocking', 'R-1')), RULES);
  assert.deepEqual(out.findings.map((f) => [f.severity, f.rule]), [['blocking', 'A-1'], ['blocking', 'R-1']]);
  assert.equal(out.verdict, 'APPROVE');
});
test('code never turns a REQUEST_CHANGES verdict into APPROVE', () => {
  const out = enforceRules(verdictOf('REQUEST_CHANGES', finding('blocking', 'A-1')), RULES);
  assert.equal(out.verdict, 'REQUEST_CHANGES');
  assert.equal(out.findings[0].severity, 'blocking');
  assert.equal(out.findings[0].rule, 'A-1');
});
test('listed blocking rules keep their severity and tag', () => {
  const out = enforceRules(verdictOf('REQUEST_CHANGES', finding('blocking', 'R-2')), RULES);
  assert.deepEqual(out.findings.map((f) => [f.severity, f.rule]), [['blocking', 'R-2']]);
});
test('with no rules loaded every rule tag is removed and nothing else changes', () => {
  const v = verdictOf('REQUEST_CHANGES', finding('blocking', 'R-2'), finding('blocking', null));
  const out = enforceRules(v, null);
  assert.ok(out.findings.every((f) => !Object.hasOwn(f, 'rule')));
  assert.deepEqual(out.findings.map((f) => f.severity), ['blocking', 'blocking']);
});
test('a null verdict and findings without a rule are untouched', () => {
  assert.equal(enforceRules(null, RULES), null);
  const v = verdictOf('REQUEST_CHANGES', finding('blocking', null));
  assert.deepEqual(enforceRules(v, RULES), v);
});

test('parseRulesMode accepts off, advisory and on and defaults everything else to advisory', () => {
  assert.deepEqual(['off', 'advisory', 'on', 'ON', ' on '].map(parseRulesMode), ['off', 'advisory', 'on', 'on', 'on']);
  assert.deepEqual([undefined, '', 'enforce', 'true'].map(parseRulesMode), ['advisory', 'advisory', 'advisory', 'advisory']);
});
