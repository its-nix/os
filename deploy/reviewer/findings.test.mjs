import test from 'node:test';
import assert from 'node:assert/strict';
import { MAX_ISSUE_CHARS, MAX_NOTES, capFindings, toFinding } from './findings.mjs';

const raw = (level, issue = level, extra = {}) => toFinding({ level, category: 'bug', file: 'a.mjs', issue, ...extra });
const capped = (findings, max, extra = {}) => capFindings({ verdict: 'REQUEST_CHANGES', summary: 's', findings, ...extra }, max);
const blocking = (verdict) => verdict.findings.filter((f) => f.severity === 'blocking').map((f) => f.issue);

test('critical and high findings can block, medium and low never do', () => {
  for (const [level, severity] of [['critical', 'blocking'], ['high', 'blocking'], ['medium', 'non-blocking'], ['LOW', 'non-blocking']]) {
    assert.equal(raw(level).severity, severity, level);
  }
});

test('an unknown level or a non-object is not a finding', () => {
  for (const bad of [null, 'x', { level: 'urgent' }, { severity: 'critical' }, {}]) assert.equal(toFinding(bad), null, JSON.stringify(bad));
});

test('older severity words still parse', () => {
  assert.equal(toFinding({ severity: 'blocking', file: 'a', issue: 'b' }).level, 'high');
  assert.equal(toFinding({ severity: 'non-blocking', file: 'a', issue: 'b' }).level, 'low');
});

test('category, line, id and long text are sanitized', () => {
  const f = toFinding({ level: 'high', category: 'vibes', line: -3, id: 'nope', file: 'a', issue: 'x'.repeat(5_000) });
  assert.equal(f.category, 'other');
  assert.equal('line' in f || 'id' in f, false);
  assert.equal(f.issue.length, MAX_ISSUE_CHARS);
  assert.equal(toFinding({ level: 'high', line: 12, file: 'a', issue: 'b' }).line, 12);
});

test('the cap keeps the first N most serious findings, whatever order the model used', () => {
  const findings = [raw('low'), raw('high', 'h1'), raw('medium'), raw('high', 'h2'), raw('high', 'h3')];
  assert.deepEqual(blocking(capped(findings, 2)), ['h1', 'h2']);
  assert.deepEqual(blocking(capped(findings, 10)), ['h1', 'h2', 'h3']);
  assert.deepEqual(blocking(capped(findings, 0)), []);
});

test('critical findings are never cut by the cap and rank first', () => {
  const findings = [raw('high', 'h1'), raw('critical', 'c1'), raw('critical', 'c2')];
  assert.deepEqual(blocking(capped(findings, 0)), ['c1', 'c2']);
  assert.deepEqual(blocking(capped(findings, 1)), ['c1', 'c2', 'h1']);
});

test('findings beyond the cap become a short list of notes', () => {
  const result = capped(Array.from({ length: 12 }, (_, i) => raw('high', `h${i}`)), 2);
  assert.equal(result.findings.length, 2 + MAX_NOTES);
  assert.equal(result.omitted, 10 - MAX_NOTES);
});

test('an incomplete review is passed through uncapped', () => {
  const broken = { verdict: 'REQUEST_CHANGES', summary: 'incomplete', findings: [], failed: true };
  assert.equal(capFindings(broken, 3), broken);
});
