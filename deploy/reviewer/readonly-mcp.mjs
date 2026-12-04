#!/usr/bin/env node
// Checkout-jailed read-only MCP stdio server for reviewer CLIs without native sandboxless file readers.
// Zero network or subprocess imports; every path is canonicalized with realpathSync inside rootDir,
// blocking access to .git metadata, external symlinks, and uid 10010 provider login files (/var/lib/t3).

import { lstatSync, readdirSync, readFileSync, realpathSync } from 'node:fs';
import { relative, resolve, sep } from 'node:path';
import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';

const MAX_READ_BYTES = 128 * 1024;
const MAX_READ_LINES = 400;
const MAX_LIST_FILES = 500;
const MAX_SEARCH_HITS = 100;
const ANNOTATIONS = { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false };

const TOOL_SPECS = [
  {
    name: 'read_file',
    description: 'Read UTF-8 text from a file inside the repository checkout.',
    annotations: ANNOTATIONS,
    inputSchema: {
      type: 'object',
      properties: {
        path: { type: 'string' },
        offset: { type: 'integer', minimum: 1 },
        limit: { type: 'integer', minimum: 1, maximum: MAX_READ_LINES },
      },
      required: ['path'],
      additionalProperties: false,
    },
  },
  {
    name: 'list_files',
    description: 'List repository-relative files under a directory inside the checkout.',
    annotations: ANNOTATIONS,
    inputSchema: { type: 'object', properties: { path: { type: 'string' } }, additionalProperties: false },
  },
  {
    name: 'search_files',
    description: 'Search UTF-8 repository files for a literal substring.',
    annotations: ANNOTATIONS,
    inputSchema: {
      type: 'object',
      properties: { query: { type: 'string', minLength: 1 }, path: { type: 'string' } },
      required: ['query'],
      additionalProperties: false,
    },
  },
];

function hasGitSegment(relPath) {
  return relPath.split(/[\\/]+/).includes('.git');
}

function resolveContained(realRoot, rawPath = '.') {
  const candidate = resolve(realRoot, String(rawPath || '.'));
  const relCandidate = relative(realRoot, candidate);
  if (relCandidate.startsWith('..') || hasGitSegment(relCandidate)) {
    throw new Error('Path escapes repository checkout');
  }
  const real = realpathSync(candidate);
  if (real !== realRoot && !real.startsWith(realRoot + sep)) {
    throw new Error('Path escapes repository checkout');
  }
  if (hasGitSegment(relative(realRoot, real))) {
    throw new Error('Path escapes repository checkout');
  }
  return real;
}

function walkFiles(realRoot, startReal, out = []) {
  const stat = lstatSync(startReal);
  if (stat.isFile()) {
    out.push(startReal);
    return out;
  }
  if (!stat.isDirectory()) return out;
  const stack = [startReal];
  while (stack.length && out.length < MAX_LIST_FILES) {
    const dir = stack.pop();
    for (const entry of readdirSync(dir, { withFileTypes: true }).sort((a, b) => (a.name < b.name ? 1 : -1))) {
      if (entry.name === '.git' || entry.isSymbolicLink()) continue;
      const full = resolve(dir, entry.name);
      if (entry.isDirectory()) stack.push(full);
      else if (entry.isFile() && out.length < MAX_LIST_FILES) out.push(full);
    }
  }
  return out;
}

function readUtf8Slice(filePath) {
  const buf = readFileSync(filePath);
  const view = buf.subarray(0, MAX_READ_BYTES);
  if (view.includes(0)) throw new Error('Binary file cannot be read as UTF-8 text');
  return { text: view.toString('utf8'), truncatedBytes: buf.length > MAX_READ_BYTES };
}

export function createReadonlyRepoTools(rootDir) {
  const realRoot = realpathSync(rootDir);

  function readFile(args = {}) {
    const target = resolveContained(realRoot, args.path);
    if (!lstatSync(target).isFile()) throw new Error('Target is not a regular file');
    const { text, truncatedBytes } = readUtf8Slice(target);
    const lines = text.split('\n');
    const start = Math.max(1, Number.isInteger(args.offset) ? args.offset : 1);
    const count = Math.min(MAX_READ_LINES, Math.max(1, Number.isInteger(args.limit) ? args.limit : MAX_READ_LINES));
    const slice = lines.slice(start - 1, start - 1 + count)
      .map((line, idx) => `${start + idx}: ${line}`)
      .join('\n');
    const suffix = truncatedBytes || start - 1 + count < lines.length ? `\n... (total lines: ${lines.length})` : '';
    return slice + suffix;
  }

  function listFiles(args = {}) {
    const target = resolveContained(realRoot, args.path || '.');
    return walkFiles(realRoot, target).map((f) => relative(realRoot, f)).join('\n');
  }

  function searchFiles(args = {}) {
    const query = String(args.query || '');
    if (!query) throw new Error('Search query must be non-empty');
    const target = resolveContained(realRoot, args.path || '.');
    const hits = [];
    for (const file of walkFiles(realRoot, target)) {
      let content;
      try { content = readUtf8Slice(file).text; } catch { continue; }
      const rel = relative(realRoot, file);
      const lines = content.split('\n');
      for (let i = 0; i < lines.length && hits.length < MAX_SEARCH_HITS; i++) {
        if (lines[i].includes(query)) hits.push(`${rel}:${i + 1}: ${lines[i].slice(0, 240)}`);
      }
      if (hits.length >= MAX_SEARCH_HITS) break;
    }
    return hits.length ? hits.join('\n') : '(no matches)';
  }

  return {
    tools: TOOL_SPECS,
    call(name, args) {
      if (name === 'read_file') return readFile(args);
      if (name === 'list_files') return listFiles(args);
      if (name === 'search_files') return searchFiles(args);
      throw new Error(`Unknown tool: ${name}`);
    },
  };
}

function handleRpcMessage(repo, req, send) {
  if (req.method === 'initialize') {
    const protocolVersion = typeof req.params?.protocolVersion === 'string' ? req.params.protocolVersion : '2024-11-05';
    send({ jsonrpc: '2.0', id: req.id, result: { protocolVersion, capabilities: { tools: {} }, serverInfo: { name: 'reviewer-repo', version: '1.0.0' } } });
    return;
  }
  if (req.method === 'tools/list') {
    send({ jsonrpc: '2.0', id: req.id, result: { tools: repo.tools } });
    return;
  }
  if (req.method === 'tools/call') {
    try {
      const text = repo.call(req.params?.name, req.params?.arguments);
      send({ jsonrpc: '2.0', id: req.id, result: { content: [{ type: 'text', text }] } });
    } catch (err) {
      send({ jsonrpc: '2.0', id: req.id, result: { isError: true, content: [{ type: 'text', text: err.message }] } });
    }
    return;
  }
  if (req.id !== undefined) {
    send({ jsonrpc: '2.0', id: req.id, error: { code: -32601, message: 'Method not found' } });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const repo = createReadonlyRepoTools(process.argv[2] || process.cwd());
  const send = (msg) => process.stdout.write(`${JSON.stringify(msg)}\n`);
  const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on('line', (line) => {
    if (!line.trim()) return;
    try { handleRpcMessage(repo, JSON.parse(line), send); } catch { /* ignore malformed line */ }
  });
}
