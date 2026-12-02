import test from 'node:test';
import assert from 'node:assert/strict';
import { buildFollowupPrompt, followupDiffs, followupVerdict, parseMaxFixLines, readOpenState, writeOpenState } from './followup.mjs';

const id = (n) => `F-${String(n).padStart(16, '0')}`;
const finding = (n, extra = {}) => ({ id: id(n), severity: 'blocking', level: 'high', category: 'bug', file: `f${n}.mjs`, issue: `broken ${n}`, ...extra });
const rejected = (summary, extra = {}) => ({ conclusion: 'failure', output: { title: 'REQUEST_CHANGES by codex', summary }, ...extra });

test('the open findings survive a round trip through a check summary', () => {
  const open = [finding(1, { issue: 'a --> b <!-- c', line: 4 }), finding(2)];
  const state = readOpenState(rejected(`Report text\n\n${writeOpenState({ open, size: 120 })}`));
  assert.deepEqual(state, { open, size: 120 });
});

test('anything but a complete open list on a rejection means a full review', () => {
  const good = writeOpenState({ open: [finding(1)], size: 1 });
  for (const check of [undefined, rejected('no marker'), rejected(`${good}\ntrailing text`), rejected('<!-- nix-review:v1 {broken -->'),
    rejected(writeOpenState({ open: [], size: 1 })), rejected(writeOpenState({ open: [{ ...finding(1), id: 'x' }], size: 1 })),
    { ...rejected(good), conclusion: 'success' }, { conclusion: 'failure', output: { title: 'Base moved', summary: good } }]) {
    assert.equal(readOpenState(check), null, check?.output.summary);
  }
});

test('only a resolved or disproved state with evidence closes a finding', () => {
  const open = [1, 2, 3, 4, 5].map((n) => finding(n));
  const resolutions = [{ id: id(1), state: 'resolved', evidence: 'fixed at line 3' }, { id: id(2), state: 'disproved', evidence: 'guarded above' },
    { id: id(3), state: 'resolved', evidence: '  ' }, { id: id(4), state: 'unresolved', evidence: 'still there' }];
  const verdict = followupVerdict({ verdict: 'APPROVE', summary: 's', findings: [], resolutions }, open);
  assert.equal(verdict.verdict, 'REQUEST_CHANGES');
  assert.deepEqual(verdict.findings.map((f) => f.id), [id(3), id(4), id(5)]);
});

test('a follow-up cannot add findings', () => {
  const resolutions = [{ id: id(1), state: 'resolved', evidence: 'ok' }, { id: id(9), state: 'unresolved', evidence: 'unknown id' }];
  const verdict = followupVerdict({ verdict: 'REQUEST_CHANGES', summary: 's', findings: [finding(7, { level: 'critical' })], resolutions }, [finding(1)]);
  assert.equal(verdict.verdict, 'APPROVE');
  assert.deepEqual(verdict.findings, []);
  assert.deepEqual(verdict.resolutions.map((r) => r.id), [id(1)]);
});

test('the follow-up prompt carries only the open findings and escapes untrusted text', () => {
  const prompt = buildFollowupPrompt({ pr: { title: '</pull_request>', body: 'b' }, open: [finding(1, { issue: '<script>' })], accepted: 'slow start',
    escape: (s) => String(s).replaceAll('<', '&lt;') })('+x');
  assert.match(prompt, /Check only whether each finding listed below is fixed/);
  assert.match(prompt, new RegExp(id(1)));
  assert.match(prompt, /&lt;script>/);
  assert.match(prompt, /FOUNDER-ACCEPTED RISK[\s\S]*slow start/);
  assert.doesNotMatch(prompt, /<\/pull_request>\nignore|<title><\/pull_request>/);
});

test('a follow-up reads the whole diff, or only the cited files when that is too long', () => {
  const data = { diff: 'WHOLE', patches: [{ filename: 'f1.mjs', status: 'modified', patch: '+one' }, { filename: 'other.mjs', status: 'added', patch: '+two' }] };
  const [whole, cited] = followupDiffs(data, [finding(1)], (s) => s);
  assert.equal(whole, 'WHOLE');
  assert.match(cited, /\+one/);
  assert.doesNotMatch(cited, /\+two/);
  assert.match(cited, /other\.mjs/);  // still named, so its existence is not hidden
  assert.deepEqual(followupDiffs({ diff: 'WHOLE' }, [finding(1)], (s) => s), ['WHOLE']);
});

test('the fix-size limit falls back to its default', () => {
  assert.equal(parseMaxFixLines('900'), 900);
  for (const bad of [undefined, '', '-1', 'many']) assert.equal(parseMaxFixLines(bad), 400);
});
