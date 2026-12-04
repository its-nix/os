import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { buildGitEnv, createCheckoutPool, makeWorldReadable } from './checkout.mjs';
import { PROVIDERS, collect, invokeProvider, parseProtectedPaths, reviewOne } from './reviewer.mjs';

function git(cwd, ...args) {
  return execFileSync('git', args, {
    cwd,
    encoding: 'utf8',
    env: {
      PATH: process.env.PATH,
      HOME: '/tmp',
      GIT_AUTHOR_NAME: 'Test',
      GIT_AUTHOR_EMAIL: 'test@example.com',
      GIT_COMMITTER_NAME: 'Test',
      GIT_COMMITTER_EMAIL: 'test@example.com',
      GIT_CONFIG_NOSYSTEM: '1',
      GIT_CONFIG_GLOBAL: '/dev/null',
    },
  }).trim();
}

function createFixtureRepo(t) {
  const base = mkdtempSync(join(tmpdir(), 'reviewer-checkout-fixture-'));
  t.after(() => rmSync(base, { recursive: true, force: true }));
  const origin = join(base, 'origin');
  const poolRoot = join(base, 'pool');
  mkdirSync(origin, { recursive: true });
  git(origin, 'init', '--quiet');
  git(origin, 'config', 'uploadpack.allowReachableSHA1InWant', 'true');
  git(origin, 'config', 'uploadpack.allowAnySHA1InWant', 'true');
  mkdirSync(join(origin, 'src'), { recursive: true });
  writeFileSync(join(origin, 'src/helper.mjs'), 'export const VERSION = 1;\n');
  writeFileSync(join(origin, 'README.md'), 'base\n');
  git(origin, 'add', '.');
  git(origin, 'commit', '--quiet', '-m', 'base commit');
  const baseSha = git(origin, 'rev-parse', 'HEAD');

  writeFileSync(join(origin, 'src/helper.mjs'), 'export const VERSION = 2;\n');
  writeFileSync(join(origin, 'src/added.mjs'), 'export const SECRET_CALLER = "verified-from-checkout";\n');
  git(origin, 'add', '.');
  git(origin, 'commit', '--quiet', '-m', 'pr head commit');
  const headSha = git(origin, 'rev-parse', 'HEAD');
  return { origin, poolRoot, baseSha, headSha };
}

test('checkout pool fetches detached PR head, isolates credentials from .git/config, and resets + cleans on release', async (t) => {
  const { origin, poolRoot, baseSha, headSha } = createFixtureRepo(t);
  const pool = createCheckoutPool({ rootDir: poolRoot, remoteUrl: () => origin });

  const handle = await pool.acquire({ repo: 'its-nix/os', baseSha, headSha, token: 'synthetic-install-token' });
  assert.equal(git(handle.dir, 'rev-parse', 'HEAD'), headSha);
  assert.equal(readFileSync(join(handle.dir, 'src/helper.mjs'), 'utf8'), 'export const VERSION = 2;\n');
  const gitConfig = readFileSync(join(handle.dir, '.git/config'), 'utf8');
  assert.ok(!gitConfig.includes('synthetic-install-token'));
  assert.ok(!gitConfig.includes('extraheader'));

  // Simulate dirty working tree + untracked/ignored files during review.
  writeFileSync(join(handle.dir, 'src/helper.mjs'), 'corrupted\n');
  writeFileSync(join(handle.dir, 'untracked.tmp'), 'junk\n');
  mkdirSync(join(handle.dir, '.cache-dir'));
  writeFileSync(join(handle.dir, '.cache-dir/file'), 'junk\n');

  await handle.reset();
  assert.equal(readFileSync(join(handle.dir, 'src/helper.mjs'), 'utf8'), 'export const VERSION = 2;\n');
  assert.equal(existsSync(join(handle.dir, 'untracked.tmp')), false);

  writeFileSync(join(handle.dir, 'leftover.txt'), 'dirty again\n');
  await handle.release();
  await handle.release();  // idempotent
  assert.equal(git(handle.dir, 'status', '--porcelain', '--ignored'), '');
  assert.equal(existsSync(join(handle.dir, 'leftover.txt')), false);
});

test('checkout pool allocates independent slots for concurrent same-repo reviews and self-heals broken slots', async (t) => {
  const { origin, poolRoot, baseSha, headSha } = createFixtureRepo(t);
  const pool = createCheckoutPool({ rootDir: poolRoot, remoteUrl: () => origin });

  const first = await pool.acquire({ repo: 'its-nix/os', baseSha, headSha });
  const second = await pool.acquire({ repo: 'its-nix/os', baseSha, headSha: baseSha });
  assert.notEqual(first.dir, second.dir);
  assert.match(first.dir, /slot-0$/);
  assert.match(second.dir, /slot-1$/);
  assert.equal(readFileSync(join(first.dir, 'src/helper.mjs'), 'utf8'), 'export const VERSION = 2;\n');
  assert.equal(readFileSync(join(second.dir, 'src/helper.mjs'), 'utf8'), 'export const VERSION = 1;\n');

  await first.release();
  await second.release();

  // Corrupt slot-0/.git/HEAD and verify acquire self-heals by recreating the slot.
  writeFileSync(join(first.dir, '.git/HEAD'), 'not-a-valid-ref\n');
  rmSync(join(first.dir, '.git/objects'), { recursive: true, force: true });
  writeFileSync(join(first.dir, '.git/objects'), 'broken-objects-file');
  const healed = await pool.acquire({ repo: 'its-nix/os', baseSha, headSha });
  assert.equal(healed.dir, first.dir);
  assert.equal(git(healed.dir, 'rev-parse', 'HEAD'), headSha);
  await healed.release();
});

test('checkout validation, world-readable permissions, and GitHub-scoped auth env', (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'reviewer-perms-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const outside = join(dir, 'outside.secret');
  writeFileSync(outside, 'secret', { mode: 0o600 });
  const work = join(dir, 'work');
  mkdirSync(work, { mode: 0o700 });
  writeFileSync(join(work, 'script.sh'), '#!/bin/sh\n', { mode: 0o777 });
  writeFileSync(join(work, 'plain.txt'), 'hi\n', { mode: 0o600 });
  symlinkSync(outside, join(work, 'link'));

  makeWorldReadable(work);
  assert.equal(lstatSync(work).mode & 0o777, 0o755);
  assert.equal(lstatSync(join(work, 'script.sh')).mode & 0o777, 0o755);
  assert.equal(lstatSync(join(work, 'plain.txt')).mode & 0o777, 0o644);
  assert.equal(lstatSync(outside).mode & 0o777, 0o600);  // symlink target untouched

  const ghEnv = buildGitEnv('https://github.com/its-nix/kit.git', 'tok123');
  assert.equal(ghEnv.GIT_CONFIG_KEY_0, 'core.hooksPath');
  assert.equal(ghEnv.GIT_CONFIG_VALUE_0, '/dev/null');
  assert.equal(ghEnv.GIT_CONFIG_KEY_2, 'http.https://github.com/.extraheader');
  assert.match(ghEnv.GIT_CONFIG_VALUE_2, /^Authorization: Basic /);

  const nonGhEnv = buildGitEnv('https://example.com/its-nix/kit.git', 'tok123');
  assert.equal(nonGhEnv.GIT_CONFIG_COUNT, '2');
});

test('checkout pool rejects malformed repository names and non-hex SHAs', async (t) => {
  const { origin, poolRoot, headSha } = createFixtureRepo(t);
  const pool = createCheckoutPool({ rootDir: poolRoot, remoteUrl: () => origin });
  for (const badRepo of ['', 'noslash', '../escape/repo', 'owner/..', 'a/b/c', 'owner/bad space']) {
    await assert.rejects(pool.acquire({ repo: badRepo, headSha }), /Invalid repository or commit SHA/);
  }
  for (const badSha of ['main', 'abcd', 'g'.repeat(40), '--upload-pack=evil']) {
    await assert.rejects(pool.acquire({ repo: 'its-nix/os', headSha: badSha }), /Invalid repository or commit SHA/);
    await assert.rejects(pool.acquire({ repo: 'its-nix/os', headSha, baseSha: badSha }), /Invalid repository or commit SHA/);
  }
});

test('all 5 harnesses keep stdin prompts out of argv and antigravity spills >100 KB prompts to a scratch file', async () => {
  const shortPrompt = 'short-review-prompt';
  for (const name of ['claude', 'codex', 'opencode', 'grok']) {
    let seenArgs, seenOpts;
    await invokeProvider(name, shortPrompt, 1000, '/tmp', async (_cmd, args, _t, _env, opts) => {
      seenArgs = args;
      seenOpts = opts;
      return { ok: true, out: '{}' };
    });
    assert.ok(!seenArgs.includes(shortPrompt), `${name} must not place prompt in argv`);
    assert.equal(seenOpts.stdin, shortPrompt);
    assert.equal(seenOpts.input, shortPrompt);
  }

  const settings = JSON.parse(PROVIDERS.antigravity('x')[1][2]);
  assert.equal(settings.toolPermission, undefined);
  assert.ok(settings.permissions.deny.includes('command(*)'));
  assert.ok(settings.permissions.deny.includes('write_file(*)'));

  // Oversized Antigravity prompt uses a scratch prompt.txt outside cwd and cleans it up afterward.
  const hugePrompt = `REVIEW-${'x'.repeat(150_000)}`;
  let scratchFile = '';
  await invokeProvider('antigravity', hugePrompt, 1000, '/tmp', async (cmd, args, _t, _env, opts) => {
    assert.equal(cmd, 'agy');
    assert.equal(args[0], '--add-dir');
    scratchFile = join(args[1], 'prompt.txt');
    assert.equal(readFileSync(scratchFile, 'utf8'), hugePrompt);
    assert.equal(opts.stdin, '');
    assert.equal(opts.input, hugePrompt);
    return { ok: true, out: '{}' };
  });
  assert.equal(existsSync(scratchFile), false);
});

const PR_BASE = {
  number: 12,
  title: 'Update lockfile and helper',
  body: 'Builder: claude',
  draft: false,
  state: 'open',
};

function makePrApi(pr, files, runs = []) {
  const calls = [];
  const api = async (path, { method = 'GET', body } = {}) => {
    calls.push([method, path, body]);
    if (path === '/graphql') return { data: { repository: { pullRequest: { timelineItems: { nodes: [], pageInfo: {} } } } } };
    if (path.includes('/check-runs?')) return { check_runs: runs.map((r) => ({ app: { id: 1 }, ...r })) };
    if (method === 'POST' && path.endsWith('/check-runs')) return { id: 42 };
    if (path.includes('/compare/')) return { files, commits: [] };
    if (path.includes('/pulls/')) return { head: { sha: pr.head.sha }, base: { ref: 'main', sha: pr.base.sha } };
    return {};
  };
  return { api, calls };
}

test('reviewOne inspects checked-out files, accepts patchless lockfiles/binaries, and resets between providers', async (t) => {
  const { origin, poolRoot, baseSha, headSha } = createFixtureRepo(t);
  const pool = createCheckoutPool({ rootDir: poolRoot, remoteUrl: () => origin });
  const pr = { ...PR_BASE, base: { ref: 'main', sha: baseSha }, head: { sha: headSha, repo: { full_name: 'its-nix/os' } } };
  const cfg = {
    repo: 'its-nix/os',
    defaultBranch: 'main',
    private: false,
    enforced: true,
    appId: '1',
    pool: ['codex', 'grok'],
    timeoutMs: 5000,
    policy: parseProtectedPaths(''),
    checkout: (req) => pool.acquire(req),
  };
  // File with omitted GitHub API patch (e.g., large lockfile or rename) plus normal changed file.
  const files = [
    { filename: 'pnpm-lock.yaml', status: 'modified', sha: '1'.repeat(40) },
    { filename: 'src/added.mjs', status: 'added', patch: '@@ -0,0 +1 @@\n+export const SECRET_CALLER = "verified-from-checkout";' },
  ];
  const { api, calls } = makePrApi(pr, files);
  let invocations = 0;
  let checkedDir = '';
  await reviewOne(cfg, 'tok', pr, {
    gh: api,
    run: async (_cmd, _args, _t, _env, opts) => {
      invocations++;
      checkedDir = opts.cwd;
      assert.match(opts.input, /no inline text patch from GitHub compare API/);
      const sibling = readFileSync(join(opts.cwd, 'src/helper.mjs'), 'utf8');
      assert.equal(sibling, 'export const VERSION = 2;\n');
      if (invocations === 1) {
        writeFileSync(join(opts.cwd, 'dirty-between-providers.txt'), 'leak');
        return { ok: false, stderr: 'transient exit' };
      }
      assert.equal(existsSync(join(opts.cwd, 'dirty-between-providers.txt')), false);
      writeFileSync(join(opts.cwd, 'dirty-final.txt'), 'leak2');
      return { ok: true, out: '{"verdict":"APPROVE","summary":"Verified helper in checkout.","findings":[]}' };
    },
  });
  assert.equal(invocations, 2);
  assert.equal(existsSync(join(checkedDir, 'dirty-final.txt')), false);
  const verdict = calls.filter(([m]) => m === 'PATCH').at(-1)[2];
  assert.equal(verdict.conclusion, 'success');
  assert.match(verdict.output.summary, /Verified helper in checkout/);
});

test('reviewOne fails closed with a scheduled retry when repository checkout fails', async () => {
  const baseSha = 'a'.repeat(40);
  const headSha = 'b'.repeat(40);
  const pr = { ...PR_BASE, base: { ref: 'main', sha: baseSha }, head: { sha: headSha, repo: { full_name: 'its-nix/os' } } };
  const cfg = {
    repo: 'its-nix/os',
    defaultBranch: 'main',
    private: false,
    enforced: true,
    appId: '1',
    pool: ['grok'],
    timeoutMs: 5000,
    policy: parseProtectedPaths(''),
  };
  const files = [{ filename: 'src/a.mjs', status: 'modified', patch: '@@ -1 +1 @@\n-old\n+new' }];
  const { api, calls } = makePrApi(pr, files);
  let retryAt = 0;
  await reviewOne(cfg, 'tok', pr, {
    gh: api,
    now: () => 1_000_000,
    checkout: async () => { throw new Error('git fetch failed'); },
    scheduleRetry: (due) => { retryAt = due; },
    run: async () => assert.fail('provider must not run without requested checkout'),
  });
  const final = calls.filter(([m]) => m === 'PATCH').at(-1)[2];
  assert.equal(final.conclusion, 'failure');
  assert.equal(final.output.title, 'No reviewer available');
  assert.match(final.output.summary, /Could not prepare repository checkout/);
  assert.equal(retryAt, 1_060_000);
});

test('collect tracks blob SHA for patchless files and disables kept-approval fingerprint when both patch and sha are absent', async () => {
  const policy = parseProtectedPaths('');
  const pr = { base: { sha: 'a'.repeat(40) }, head: { sha: 'b'.repeat(40) } };
  const runCollect = (files) => collect('its-nix/os', 'tok', pr, policy, async () => ({ files }));
  const a = await runCollect([{ filename: 'pnpm-lock.yaml', status: 'modified', sha: '1'.repeat(40) }]);
  const b = await runCollect([{ filename: 'pnpm-lock.yaml', status: 'modified', sha: '1'.repeat(40) }]);
  const c = await runCollect([{ filename: 'pnpm-lock.yaml', status: 'modified', sha: '2'.repeat(40) }]);
  const missingSha = await runCollect([{ filename: 'pnpm-lock.yaml', status: 'modified' }]);

  assert.equal(typeof a.fp, 'string');
  assert.equal(a.fp, b.fp);
  assert.notEqual(a.fp, c.fp);
  assert.equal(missingSha.fp, null);
});
