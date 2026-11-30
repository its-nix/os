#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

const endpoint = 'ws://verify-browser:3000/';
const manifest = new URL('../deploy/verify/package.json', import.meta.url);
const lockfile = new URL('package-lock.json', manifest);
const actions = ['click', 'fill', 'waitFor'];
const timeout = 8_000;

export function validateJob(urls, steps) {
  if (!Array.isArray(urls) || urls.length < 1 || urls.length > 10) {
    throw new Error('Supply between 1 and 10 URLs.');
  }
  const targets = urls.map((value, index) => {
    if (typeof value !== 'string' || value.length > 2048 || !/^https?:\/\/[^/?#@]+(?:[/?#]|$)/i.test(value) ||
        /[\s\x00-\x1f\x7f\\]/.test(value)) {
      throw new Error(`Target ${index + 1} must be an HTTP(S) URL without credentials.`);
    }
    let url;
    try {
      url = new URL(value);
    } catch {
      throw new Error(`Target ${index + 1} is not a valid URL.`);
    }
    return url.href;
  });
  if (!Array.isArray(steps) || steps.length > 12) {
    throw new Error('The steps file must be a JSON array of at most 12 steps.');
  }
  for (const [index, step] of steps.entries()) {
    if (!step || !actions.includes(step.action) || typeof step.selector !== 'string' ||
        !step.selector.trim() || step.selector.length > 512 ||
        Object.keys(step).some(key => !['action', 'selector', ...(step.action === 'fill' ? ['value'] : [])].includes(key)) ||
        (step.action === 'fill' && (typeof step.value !== 'string' || step.value.length > 2048))) {
      throw new Error(`Step ${index + 1} must be click, waitFor or fill with a selector and a value for fill.`);
    }
  }
  return { urls: targets, steps };
}

export function localNetwork(urls) {
  const ports = new Set();
  for (const url of urls.map(value => new URL(value))) {
    if (['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) || url.hostname.endsWith('.localhost')) {
      ports.add(url.port || (url.protocol === 'https:' ? '443' : '80'));
    }
  }
  return [...ports].map(port => `<loopback>:${port}`).join(',') || undefined;
}

function chromiumClient() {
  const key = createHash('sha256').update(readFileSync(lockfile)).digest('hex');
  const cache = resolve(process.env.XDG_CACHE_HOME || join(homedir(), '.cache'), 'nix-ui-verify');
  const destination = join(cache, key);
  if (!existsSync(destination)) {
    mkdirSync(cache, { recursive: true, mode: 0o700 });
    const staging = mkdtempSync(join(cache, 'install-'));
    try {
      copyFileSync(manifest, join(staging, 'package.json'));
      copyFileSync(lockfile, join(staging, 'package-lock.json'));
      execFileSync('npm', ['ci', '--ignore-scripts', '--no-audit', '--no-fund'], {
        cwd: staging, timeout: 120_000, stdio: ['ignore', 'ignore', 'ignore'],
      });
      try {
        renameSync(staging, destination);
      } catch (error) {
        if (!['EEXIST', 'ENOTEMPTY'].includes(error.code)) throw error;
      }
    } finally {
      rmSync(staging, { recursive: true, force: true });
    }
  }
  return createRequire(join(destination, 'package.json'))('playwright-core').chromium;
}

async function capture(browser, url, steps, out, name) {
  const result = { url, status: null, errors: [], errorsOmitted: 0, failures: [], screenshot: false, trace: false };
  const recordError = value => {
    if (result.errors.length < 50) result.errors.push(String(value).slice(0, 1000));
    else result.errorsOmitted++;
  };
  let context;
  let page;
  let tracing = false;
  try {
    context = await browser.newContext({ acceptDownloads: false });
    context.setDefaultTimeout(timeout);
    await context.tracing.start({ screenshots: true, snapshots: true });
    tracing = true;
    page = await context.newPage();
    context.on('console', message => {
      if (message.type() === 'error') recordError(message.text());
    });
    context.on('weberror', event => recordError(event.error().message));
    const response = await page.goto(url, { waitUntil: 'load', timeout });
    result.status = response?.status() ?? null;
    for (const step of steps) {
      const locator = page.locator(step.selector);
      if (step.action === 'fill') await locator.fill(step.value);
      else await locator[step.action]();
    }
  } catch (error) {
    result.failures.push(String(error.message).slice(0, 2000));
  }
  if (page) {
    try {
      await page.screenshot({ path: join(out, `${name}.png`), timeout });
      result.screenshot = true;
    } catch (error) {
      result.failures.push(`Screenshot failed: ${String(error.message).slice(0, 2000)}`);
    }
  }
  if (tracing) {
    try {
      await context.tracing.stop({ path: join(out, `${name}-trace.zip`) });
      result.trace = true;
    } catch (error) {
      result.failures.push(`Trace failed: ${String(error.message).slice(0, 2000)}`);
    }
  }
  try {
    await context?.close();
  } catch (error) {
    result.failures.push(`Context close failed: ${String(error.message).slice(0, 2000)}`);
  }
  return result;
}

export function captureFailed(result) {
  return result.status === null || result.status >= 400 || result.failures.length > 0 ||
    !result.screenshot || !result.trace;
}

async function main() {
  const { values, positionals } = parseArgs({
    options: { out: { type: 'string' }, steps: { type: 'string' }, local: { type: 'boolean' }, help: { type: 'boolean' } },
    allowPositionals: true,
  });
  if (values.help) {
    console.log('Usage: node scripts/verify_ui.mjs --out NEW_DIRECTORY [--steps STEPS.json] [--local] URL [URL ...]');
    return;
  }
  if (!values.out) throw new Error('Supply a new evidence directory using --out.');
  const { urls, steps } = validateJob(positionals, values.steps ? JSON.parse(readFileSync(values.steps, 'utf8')) : []);
  const out = resolve(values.out);
  const browser = await chromiumClient().connect(process.env.VERIFY_BROWSER_WS || endpoint, {
    timeout: 20_000,
    exposeNetwork: values.local ? localNetwork(urls) : undefined,
  });
  const report = { version: 1, results: [] };
  try {
    mkdirSync(out, { mode: 0o700 });
    for (const [index, url] of urls.entries()) {
      const name = String(index + 1).padStart(2, '0');
      report.results.push(await capture(browser, url, steps, out, name));
      writeFileSync(join(out, 'report.json'), JSON.stringify(report, null, 2) + '\n', { mode: 0o600 });
    }
  } finally {
    await browser.close();
  }
  console.log(`Wrote evidence for ${report.results.length} target(s) to ${out}.`);
  if (report.results.some(captureFailed)) process.exitCode = 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    console.error('UI verification could not complete. Check the URL and steps syntax, the new output path, and the browser connection. Use --help for usage.');
    process.exitCode = 1;
  });
}
