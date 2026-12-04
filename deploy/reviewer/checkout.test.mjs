import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { buildGitEnv, createCheckoutPool, makeWorldReadable, pruneExternalSymlinks } from './checkout.mjs';
import { createReadonlyRepoTools } from './readonly-mcp.mjs';
import { writeOpenState } from './followup.mjs';
import { PROVIDERS, collect, invokeProvider, parseProtectedPaths, reviewOne } from './reviewer.mjs';

const GIT_TEST_ENV = {
  PATH: process.env.PATH, HOME: '/tmp', GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: '/dev/null',
  GIT_AUTHOR_NAME: 'Test', GIT_AUTHOR_EMAIL: 'test@example.com',
  GIT_COMMITTER_NAME: 'Test', GIT_COMMITTER_EMAIL: 'test@example.com',
};
const git = (cwd, ...args) => execFileSync('git', args, { cwd, encoding: 'utf8', env: GIT_TEST_ENV }).trim();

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

test('all 5 harnesses isolate prompts, deny /var/lib/t3 reads, and confine Codex via readonly-mcp', async (t) => {
  const shortPrompt = 'short-review-prompt';
  for (const name of ['claude', 'codex', 'opencode', 'grok']) {
    let seenArgs, seenOpts;
    await invokeProvider(name, shortPrompt, 1000, '/tmp/repo', async (_cmd, args, _t, _env, opts) => {
      seenArgs = args;
      seenOpts = opts;
      return { ok: true, out: '{}' };
    });
    assert.ok(!seenArgs.includes(shortPrompt), `${name} must not place prompt in argv`);
    assert.equal(seenOpts.stdin, shortPrompt);
    assert.equal(seenOpts.cwd, name === 'codex' ? undefined : '/tmp/repo');
    assert.equal(seenOpts.repoCwd, '/tmp/repo');
  }

  const [, codexArgs] = PROVIDERS.codex('x', { cwd: '/tmp/repo' });
  assert.ok(!codexArgs.includes('--dangerously-bypass-approvals-and-sandbox'));
  assert.ok(codexArgs.includes('read-only'));
  for (const disabled of ['shell_tool', 'unified_exec', 'apps', 'web_search_request', 'web_search_cached']) {
    assert.ok(codexArgs.includes(disabled), `codex must disable ${disabled}`);
  }
  assert.ok(codexArgs.some((a) => a.startsWith('mcp_servers.repo=') && a.includes('/tmp/repo')));

  const opencodeCfg = JSON.parse(PROVIDERS.opencode('x')[2].OPENCODE_CONFIG_CONTENT);
  assert.equal(opencodeCfg.permission.external_directory, 'deny');
  const claudeCfg = JSON.parse(PROVIDERS.claude('x')[1][7]);
  assert.ok(claudeCfg.permissions.deny.includes('Read(/var/lib/t3/**)'));
  const settings = JSON.parse(PROVIDERS.antigravity('x')[1][2]);
  assert.equal(settings.toolPermission, undefined);
  assert.ok(settings.permissions.deny.includes('command(*)'));
  assert.ok(settings.permissions.deny.includes('view_file(/var/lib/t3/**)'));

  const dir = mkdtempSync(join(tmpdir(), 'readonly-mcp-test-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const outside = join(dir, 'auth.json');
  writeFileSync(outside, '{"secret":"tok"}');
  const repoDir = join(dir, 'repo');
  mkdirSync(join(repoDir, '.git'), { recursive: true });
  mkdirSync(join(repoDir, 'src'), { recursive: true });
  writeFileSync(join(repoDir, '.git/config'), 'git-internal');
  writeFileSync(join(repoDir, 'src/ok.mjs'), 'export const MAGIC = 42;\n');
  symlinkSync(outside, join(repoDir, 'src/leak.json'));
  symlinkSync(join(repoDir, 'src/ok.mjs'), join(repoDir, 'src/intra.mjs'));

  const tools = createReadonlyRepoTools(repoDir);
  assert.match(tools.call('read_file', { path: 'src/ok.mjs' }), /MAGIC = 42/);
  assert.equal(tools.call('list_files', {}), 'src/ok.mjs');
  assert.match(tools.call('search_files', { query: 'MAGIC' }), /src\/ok\.mjs:1:/);
  assert.throws(() => tools.call('read_file', { path: '../auth.json' }), /escapes repository checkout/);
  assert.throws(() => tools.call('read_file', { path: 'src/leak.json' }), /escapes repository checkout/);
  assert.throws(() => tools.call('read_file', { path: '.git/config' }), /escapes repository checkout/);

  pruneExternalSymlinks(repoDir);
  assert.equal(lstatSync(join(repoDir, 'src/leak.json'), { throwIfNoEntry: false }), undefined);
  assert.equal(lstatSync(join(repoDir, 'src/intra.mjs')).isSymbolicLink(), true);

  const hugePrompt = `REVIEW-${'x'.repeat(150_000)}`;
  let scratchFile = '';
  await invokeProvider('antigravity', hugePrompt, 1000, '/tmp', async (cmd, args, _t, _env, opts) => {
    assert.equal(cmd, 'agy');
    scratchFile = join(args[1], 'prompt.txt');
    assert.equal(readFileSync(scratchFile, 'utf8'), hugePrompt);
    assert.equal(opts.stdin, '');
    return { ok: true, out: '{}' };
  });
  assert.equal(existsSync(scratchFile), false);
});

const PR_BASE = { number: 12, title: 'Update lockfile and helper', body: 'Builder: claude', draft: false, state: 'open' };
const BASE_CFG = {
  repo: 'its-nix/os', defaultBranch: 'main', private: false, enforced: true,
  appId: '1', pool: ['grok'], timeoutMs: 5000, policy: parseProtectedPaths(''),
};
const makePr = (baseSha, headSha) => ({ ...PR_BASE, base: { ref: 'main', sha: baseSha }, head: { sha: headSha, repo: { full_name: 'its-nix/os' } } });

function makePrApi(pr, files, runs = [], timelineCommits = []) {
  const calls = [];
  const nodes = timelineCommits.map((oid) => ({ commit: { oid } }));
  const api = async (path, { method = 'GET', body } = {}) => {
    calls.push([method, path, body]);
    if (path === '/graphql') return { data: { repository: { pullRequest: { timelineItems: { nodes, pageInfo: {} } } } } };
    if (path.includes('/check-runs?')) {
      const match = runs.filter((r) => !r.sha || path.includes(`/commits/${r.sha}/`));
      return { check_runs: match.map((r) => ({ app: { id: 1 }, ...r })) };
    }
    if (method === 'POST' && path.endsWith('/check-runs')) return { id: 42 };
    if (path.includes('/compare/')) return { files, commits: [] };
    if (path.includes('/pulls/')) return { head: { sha: pr.head.sha }, base: { ref: 'main', sha: pr.base.sha } };
    return {};
  };
  return { api, calls };
}

test('reviewOne inspects checked-out files, accepts non-deleted patchless files, and resets between providers', async (t) => {
  const { origin, poolRoot, baseSha, headSha } = createFixtureRepo(t);
  const pool = createCheckoutPool({ rootDir: poolRoot, remoteUrl: () => origin });
  const pr = makePr(baseSha, headSha);
  const cfg = { ...BASE_CFG, pool: ['codex', 'grok'], checkout: (req) => pool.acquire(req) };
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
      checkedDir = opts.repoCwd;
      assert.match(opts.input, /no inline text patch from GitHub compare API/);
      assert.equal(readFileSync(join(checkedDir, 'src/helper.mjs'), 'utf8'), 'export const VERSION = 2;\n');
      if (invocations === 1) {
        writeFileSync(join(checkedDir, 'dirty-between-providers.txt'), 'leak');
        return { ok: false, stderr: 'transient exit' };
      }
      assert.equal(existsSync(join(checkedDir, 'dirty-between-providers.txt')), false);
      writeFileSync(join(checkedDir, 'dirty-final.txt'), 'leak2');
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
  const pr = makePr('a'.repeat(40), 'b'.repeat(40));
  const { api, calls } = makePrApi(pr, [{ filename: 'src/a.mjs', status: 'modified', patch: '@@ -1 +1 @@\n-old\n+new' }]);
  let retryAt = 0;
  await reviewOne(BASE_CFG, 'tok', pr, {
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

test('collect enforces <250 file ceiling, refuses patchless deletions, and disables fp/size on patchless files', async () => {
  const basePr = { base: { sha: 'a'.repeat(40) }, head: { sha: 'b'.repeat(40) } };
  const runCollect = (files, prExtra = {}) => collect('its-nix/os', 'tok', { ...basePr, ...prExtra }, BASE_CFG.policy, async () => ({ files }));

  const patched = await runCollect([{ filename: 'a.mjs', status: 'modified', patch: '@@ -1 +1 @@\n-a\n+b' }]);
  assert.equal(typeof patched.fp, 'string');
  assert.equal(patched.size, 2);

  const patchlessMod = await runCollect([{ filename: 'pnpm-lock.yaml', status: 'modified', sha: '1'.repeat(40) }]);
  assert.equal(patchlessMod.fp, null);
  assert.equal(patchlessMod.size, null);

  const patchlessDel = await runCollect([{ filename: 'removed.mjs', status: 'removed', sha: '0'.repeat(40) }]);
  assert.match(patchlessDel.refuse, /omits patch for a removed file/);

  const manyFiles = Array.from({ length: 250 }, (_, i) => ({ filename: `f-${i}.mjs`, status: 'added', patch: '@@ -0,0 +1 @@\n+1' }));
  assert.match((await runCollect(manyFiles)).refuse, /too large to review completely/);
  assert.match((await runCollect([{ filename: 'a.mjs', status: 'modified', patch: '@@ -1 +1 @@\n-a\n+b' }], { changed_files: 301 })).refuse, /too large/);
});

test('reviewOne forces a full review instead of narrow follow-up when a push adds a patchless file', async () => {
  const baseSha = 'a'.repeat(40);
  const oldHead = 'c'.repeat(40);
  const pr = makePr(baseSha, 'd'.repeat(40));
  const open = [{ id: 'F-0123456789abcdef', severity: 'blocking', level: 'high', category: 'bug', file: 'src/a.mjs', line: 1, issue: 'Broken check' }];
  const stateComment = writeOpenState({ open, size: 2, fp: '1'.repeat(32), policy: '0'.repeat(24), risk: '0'.repeat(24) });
  const priorRun = {
    id: 10, sha: oldHead, status: 'completed', conclusion: 'failure',
    external_id: `${BASE_CFG.policy.version}:ordinary:${baseSha}:repo:its-nix/os:ref:main:pr:12`,
    output: { title: 'REQUEST_CHANGES by grok', summary: `Reviewer: **grok**\n\n- **blocking** src/a.mjs:1: Broken check [F-0123456789abcdef]\n\n${stateComment}` },
  };
  const files = [
    { filename: 'src/a.mjs', status: 'modified', patch: '@@ -1 +1 @@\n-old\n+fixed' },
    { filename: 'large-generated.mjs', status: 'added', sha: '9'.repeat(40) },
  ];
  const { api, calls } = makePrApi(pr, files, [priorRun], [oldHead]);
  let seenPrompt = '';
  await reviewOne(BASE_CFG, 'tok', pr, {
    gh: api,
    run: async (_cmd, _args, _t, _env, opts) => {
      seenPrompt = opts.input;
      return { ok: true, out: '{"verdict":"APPROVE","summary":"Full review verified patchless file.","findings":[],"resolutions":[{"id":"F-0123456789abcdef","state":"resolved","evidence":"src/a.mjs fixed"}]}' };
    },
  });
  assert.doesNotMatch(seenPrompt, /Check only whether each finding listed below is fixed/);
  const final = calls.filter(([m]) => m === 'PATCH').at(-1)[2];
  assert.match(final.output.summary, /full review/);
});
