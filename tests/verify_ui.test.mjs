import assert from 'node:assert/strict';
import test from 'node:test';

import { localNetwork, validateJob } from '../scripts/verify_ui.mjs';
import { renderSummary } from '../scripts/verify_evidence.mjs';

test('a job accepts HTTP(S) targets and declarative steps', () => {
  const steps = [{ action: 'fill', selector: '#search', value: '' }, { action: 'click', selector: 'button' }];
  assert.deepEqual(validateJob(['http://localhost:3000', 'https://app.example/test'], steps), {
    urls: ['http://localhost:3000/', 'https://app.example/test'], steps,
  });
});

test('jobs reject unsupported URLs, embedded credentials, excess targets and steps', () => {
  for (const urls of [[], ['file:///tmp/demo'], ['http:demo.example'], ['http://user:pass@demo.example'],
    ['http://@demo.example'], ['http:///user:pass@demo.example'], ['http://app.example/\nresource'],
    Array(11).fill('http://app.example')]) {
    assert.throws(() => validateJob(urls, []));
  }
  assert.throws(() => validateJob(['http://app.example'], Array(13).fill({ action: 'click', selector: 'button' })));
});

test('local capture only exposes requested loopback ports to the browser', () => {
  assert.equal(localNetwork(['http://localhost:8000', 'http://127.0.0.1:8000/api', 'https://[::1]/', 'http://app.example']),
    '<loopback>:8000,<loopback>:443');
  assert.equal(localNetwork(['http://app.example']), undefined);
});

test('steps reject scripts, extra fields and missing or invalid values', () => {
  for (const step of [null, { action: 'eval', value: '1' }, { action: 'click', selector: '' },
    { action: 'waitFor', selector: 'main', timeout: 0 }, { action: 'fill', selector: '#name' },
    { action: 'fill', selector: '#name', value: false }]) {
    assert.throws(() => validateJob(['http://app.example'], [step]));
  }
});

test('PR Markdown includes outcomes and available artifact names without raw page data', () => {
  const results = [
    { url: 'http://app.example/private?key=synthetic', status: 200, errors: ['@mention'], errorsOmitted: 2, failures: [], screenshot: true, trace: true },
    { url: 'http://missing.example', status: null, errors: [], errorsOmitted: 0, failures: ['unexpected <details>'], screenshot: false, trace: false },
    { status: 503, errors: [], errorsOmitted: 0, failures: [], screenshot: true, trace: true },
  ];
  const summary = renderSummary({ version: 1, results }, 'ui-evidence');
  assert.match(summary, /2 of 3 targets failed/);
  assert.match(summary, /\| 1 \| 200 \| Passed \| 3 \| `01\.png`, `01-trace\.zip` \|/);
  assert.match(summary, /\| 2 \| Unavailable \| Failed \| 0 \| — \|/);
  assert.match(summary, /\| 3 \| 503 \| Failed \| 0 \|/);
  assert.match(summary, /ui-evidence/);
  assert.doesNotMatch(summary, /synthetic|app\.example|@mention|<details>/);
  assert.throws(() => renderSummary({ version: 1, results }, 'a](https://example.test)'));
  assert.throws(() => renderSummary({ version: 1, results: [{ ...results[0], status: '@mention' }] }));
});
