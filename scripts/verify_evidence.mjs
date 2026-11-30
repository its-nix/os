#!/usr/bin/env node
import { readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

import { captureFailed } from './verify_ui.mjs';

export function renderSummary(report, artifact) {
  if (artifact !== undefined && !/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$/.test(artifact)) {
    throw new Error('Artifact names must be 1–80 letters, digits, dots, underscores or hyphens.');
  }
  if (report?.version !== 1 || !Array.isArray(report.results) || report.results.length < 1 || report.results.length > 10) {
    throw new Error('Expected a UI evidence report with 1–10 results.');
  }
  let failed = 0;
  const rows = report.results.map((result, index) => {
    if (!result || (result.status !== null && (!Number.isInteger(result.status) || result.status < 100 || result.status > 599)) ||
        !Array.isArray(result.errors) || !Number.isSafeInteger(result.errorsOmitted) || result.errorsOmitted < 0 ||
        !Array.isArray(result.failures) || typeof result.screenshot !== 'boolean' || typeof result.trace !== 'boolean') {
      throw new Error(`Invalid evidence result ${index + 1}.`);
    }
    const failure = captureFailed(result);
    if (failure) failed++;
    const number = String(index + 1).padStart(2, '0');
    const files = [];
    if (result.screenshot) files.push('`' + number + '.png`');
    if (result.trace) files.push('`' + number + '-trace.zip`');
    return `| ${index + 1} | ${result.status ?? 'Unavailable'} | ${failure ? 'Failed' : 'Passed'} | ${result.errors.length + result.errorsOmitted} | ${files.join(', ') || '—'} |`;
  });
  const location = artifact ? `Workflow artifact \`${artifact}\`.` : 'Attach reviewed capture files as a workflow artifact.';
  return [
    '## UI verification evidence', '', `${failed} of ${rows.length} targets failed.`, '',
    '| Target | HTTP | Capture | Browser errors | Files |',
    '| ---: | ---: | --- | ---: | --- |',
    ...rows, '', location, '',
  ].join('\n');
}

function main() {
  const { positionals: [directory, ...extra], values } = parseArgs({
    options: { artifact: { type: 'string' }, help: { type: 'boolean' } },
    allowPositionals: true,
  });
  if (values.help) {
    console.log('Usage: node scripts/verify_evidence.mjs EVIDENCE_DIRECTORY [--artifact UPLOADED_ARTIFACT_NAME]');
    return;
  }
  if (!directory || extra.length) throw new Error('Supply one evidence directory. Use --help for usage.');
  const report = JSON.parse(readFileSync(join(directory, 'report.json'), 'utf8'));
  const summary = renderSummary(report, values.artifact);
  for (const [index, result] of report.results.entries()) {
    const number = String(index + 1).padStart(2, '0');
    for (const [present, filename] of [[result.screenshot, `${number}.png`], [result.trace, `${number}-trace.zip`]]) {
      if (present && !statSync(join(directory, filename), { throwIfNoEntry: false })?.isFile()) {
        throw new Error(`Evidence file ${filename} is missing.`);
      }
    }
  }
  process.stdout.write(summary);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    main();
  } catch {
    console.error('Could not summarize evidence. Check the evidence directory and report, or use --help for usage.');
    process.exitCode = 1;
  }
}
