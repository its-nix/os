// Cached local repository checkouts for independent PR reviews.
//
// The orchestrator (root) fetches the PR base and head commits using a short-lived installation
// token passed via Git environment config (never stored in `.git/config` or process argv), checks
// out the head commit detached, ensures world-readable permissions for the unprivileged CLI user,
// and resets + cleans (`git reset --hard && git clean -fdx`) before and after every review.

import { execFile } from 'node:child_process';
import { chmodSync, lstatSync, mkdirSync, readdirSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, relative, sep } from 'node:path';

const SHA = /^[0-9a-f]{40}$/;
const SEGMENT = /^[A-Za-z0-9._-]+$/;
const DEFAULT_FETCH_TIMEOUT_MS = 120_000;
const DEFAULT_DEPTH = 50;

function parseRepo(repo) {
  if (typeof repo !== 'string') return null;
  const parts = repo.split('/');
  if (parts.length !== 2) return null;
  const [owner, name] = parts;
  if (!SEGMENT.test(owner) || !SEGMENT.test(name)) return null;
  if (owner === '.' || owner === '..' || name === '.' || name === '..') return null;
  return [owner.toLowerCase(), name.toLowerCase()];
}

function ensureDir(dir) {
  mkdirSync(dir, { recursive: true, mode: 0o755 });
  chmodSync(dir, 0o755);
}

function isContainedTarget(realRoot, full) {
  try {
    const target = realpathSync(full);
    if (target !== realRoot && !target.startsWith(realRoot + sep)) return false;
    return !relative(realRoot, target).split(sep).includes('.git');
  } catch {
    return false;
  }
}

export function pruneExternalSymlinks(root) {
  const realRoot = realpathSync(root);
  const stack = [realRoot];
  while (stack.length) {
    const dir = stack.pop();
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      if (entry.name === '.git') continue;
      const full = join(dir, entry.name);
      if (entry.isSymbolicLink()) {
        if (!isContainedTarget(realRoot, full)) rmSync(full, { force: true });
      } else if (entry.isDirectory()) {
        stack.push(full);
      }
    }
  }
}

// Ensures unprivileged reviewer CLIs can traverse and read the checkout even when root's umask is
// restrictive, while stripping any group/world write bits and never following symlinks.
export function makeWorldReadable(root) {
  const stack = [root];
  while (stack.length) {
    const current = stack.pop();
    const stat = lstatSync(current, { throwIfNoEntry: false });
    if (!stat || stat.isSymbolicLink()) continue;
    if (stat.isDirectory()) {
      if ((stat.mode & 0o777) !== 0o755) chmodSync(current, 0o755);
      for (const entry of readdirSync(current)) stack.push(join(current, entry));
      continue;
    }
    if (!stat.isFile()) continue;
    const execBits = (stat.mode & 0o100) ? 0o111 : 0;
    const target = ((stat.mode & 0o700) | 0o444 | execBits) & 0o755;
    if ((stat.mode & 0o777) !== target) chmodSync(current, target);
  }
}

export function buildGitEnv(url, token) {
  const pairs = [
    ['core.hooksPath', '/dev/null'],
    ['core.fsmonitor', 'false'],
  ];
  if (token && url.startsWith('https://github.com/')) {
    const basic = Buffer.from(`x-access-token:${token}`).toString('base64');
    pairs.push(['http.https://github.com/.extraheader', `Authorization: Basic ${basic}`]);
  }
  const configEnv = { GIT_CONFIG_COUNT: String(pairs.length) };
  for (const [index, [key, value]] of pairs.entries()) {
    configEnv[`GIT_CONFIG_KEY_${index}`] = key;
    configEnv[`GIT_CONFIG_VALUE_${index}`] = value;
  }
  return {
    PATH: process.env.PATH, HOME: '/tmp', LANG: 'C.UTF-8', TZ: 'UTC',
    GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: '/dev/null', GIT_TERMINAL_PROMPT: '0', GIT_ASKPASS: '/bin/false',
    ...configEnv,
  };
}

function defaultExecGit(args, { cwd, env, timeoutMs = DEFAULT_FETCH_TIMEOUT_MS }) {
  return new Promise((resolve, reject) => {
    execFile('git', args, { cwd, env, timeout: timeoutMs, maxBuffer: 4 * 1024 * 1024 }, (err, stdout) => {
      if (err) reject(new Error(`git ${args[0]} failed`));
      else resolve(stdout || '');
    });
  });
}

async function ensureOrigin(slotDir, url, env, exec, timeoutMs) {
  const gitDir = lstatSync(join(slotDir, '.git'), { throwIfNoEntry: false });
  if (!gitDir?.isDirectory()) {
    await exec(['init', '--quiet'], { cwd: slotDir, env, timeoutMs });
    await exec(['config', 'core.sharedRepository', '0644'], { cwd: slotDir, env, timeoutMs });
    await exec(['remote', 'add', 'origin', url], { cwd: slotDir, env, timeoutMs });
    return;
  }
  await exec(['remote', 'set-url', 'origin', url], { cwd: slotDir, env, timeoutMs });
}

async function resetAndClean(slotDir, headSha, env, exec, timeoutMs) {
  await exec(['reset', '--hard', '--quiet', headSha], { cwd: slotDir, env, timeoutMs });
  await exec(['clean', '-fdx', '--quiet'], { cwd: slotDir, env, timeoutMs });
}

async function syncSlot({ slotDir, url, commits, headSha, env, exec, depth, timeoutMs }) {
  ensureDir(slotDir);
  await ensureOrigin(slotDir, url, env, exec, timeoutMs);
  await exec(['fetch', '--quiet', '--no-tags', '--no-recurse-submodules', `--depth=${depth}`, 'origin', ...commits],
    { cwd: slotDir, env, timeoutMs });
  await exec(['checkout', '--force', '--quiet', '--detach', headSha], { cwd: slotDir, env, timeoutMs });
  await resetAndClean(slotDir, headSha, env, exec, timeoutMs);
  pruneExternalSymlinks(slotDir);
  makeWorldReadable(slotDir);
}

function claimSlot(busyByRepo, key) {
  let busy = busyByRepo.get(key);
  if (!busy) {
    busy = new Set();
    busyByRepo.set(key, busy);
  }
  let slot = 0;
  while (busy.has(slot)) slot++;
  busy.add(slot);
  return { slot, free: () => busy.delete(slot) };
}

export function createCheckoutPool({
  rootDir = process.env.REVIEW_REPOS_DIR || join(tmpdir(), 'reviewer-repos'),
  remoteUrl = (repo) => `https://github.com/${repo}.git`,
  exec = defaultExecGit,
  depth = DEFAULT_DEPTH,
  timeoutMs = DEFAULT_FETCH_TIMEOUT_MS,
} = {}) {
  const busyByRepo = new Map();

  async function acquire({ repo, baseSha, headSha, token }) {
    const parsed = parseRepo(repo);
    if (!parsed || !SHA.test(headSha) || (baseSha && !SHA.test(baseSha))) {
      throw new Error('Invalid repository or commit SHA for checkout');
    }
    const [owner, name] = parsed;
    const key = `${owner}/${name}`;
    const { slot, free } = claimSlot(busyByRepo, key);
    const ownerDir = join(rootDir, owner);
    const repoDir = join(ownerDir, name);
    const slotDir = join(repoDir, `slot-${slot}`);
    const url = remoteUrl(repo);
    const commits = baseSha && baseSha !== headSha ? [headSha, baseSha] : [headSha];
    const fetchEnv = buildGitEnv(url, token);
    const cleanEnv = buildGitEnv(url, '');
    try {
      ensureDir(rootDir);
      ensureDir(ownerDir);
      ensureDir(repoDir);
      const hadGit = Boolean(lstatSync(join(slotDir, '.git'), { throwIfNoEntry: false })?.isDirectory());
      try {
        await syncSlot({ slotDir, url, commits, headSha, env: fetchEnv, exec, depth, timeoutMs });
      } catch (firstErr) {
        if (!hadGit) throw firstErr;
        rmSync(slotDir, { recursive: true, force: true });
        await syncSlot({ slotDir, url, commits, headSha, env: fetchEnv, exec, depth, timeoutMs });
      }
    } catch (err) {
      free();
      throw err;
    }
    let released = false;
    const clean = async () => {
      await resetAndClean(slotDir, headSha, cleanEnv, exec, timeoutMs);
      pruneExternalSymlinks(slotDir);
      makeWorldReadable(slotDir);
    };
    return {
      dir: slotDir,
      reset: clean,
      async release() {
        if (released) return;
        released = true;
        try {
          await clean();
        } catch {
          try { rmSync(slotDir, { recursive: true, force: true }); } catch { /* ignore cleanup failure */ }
        } finally {
          free();
        }
      },
    };
  }

  return { acquire };
}
