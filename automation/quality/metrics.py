#!/usr/bin/env python3
"""Measure code drift in committed source and optionally record it in local state."""

import argparse
import ast
from decimal import Decimal
import fcntl
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


METRICS = {
    'total_symbols': 'Function symbols',
    'mean_complexity': 'Mean cyclomatic complexity',
    'p90_complexity': 'P90 cyclomatic complexity',
    'lines_per_symbol': 'Source lines per symbol',
    'complex_functions_pct': 'Functions over complexity 10 (%)',
    'unparsed_files': 'Unparsed source files',
}
TREND_METRICS = ('p90_complexity', 'complex_functions_pct')
EXTENSIONS = {'.py', '.js', '.mjs', '.ts'}
REPO = re.compile(r'[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+')
SHA = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
IDENTIFIER = re.compile(r'[$\w]+')
PY_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
PY_DECISIONS = (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler)
JS_DECISIONS = {'if', 'for', 'while', 'catch', 'case', '&&', '||', '??', '?', '&&=', '||=', '??='}
JS_CONTROL = {'if', 'for', 'while', 'switch', 'catch', 'with', 'await'}
JS_TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|"(?:(?:\\[\s\S])|[^"\\])*"|'
    r"'(?:(?:\\[\s\S])|[^'\\])*'|`(?:(?:\\[\s\S])|[^`\\])*`|"
    r'=>|\?\.|\?\?=?|&&=?|\|\|=?|[$\w]+|[^\s]'
)


def python_complexity(body):
    complexity = 1
    pending = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (*PY_FUNCTIONS, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, PY_DECISIONS):
            complexity += 1
        elif isinstance(node, ast.BoolOp):
            complexity += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            complexity += 1 + len(node.ifs)
        elif isinstance(node, ast.match_case):
            pattern = node.pattern
            is_default = isinstance(pattern, ast.MatchAs) and pattern.pattern is None
            complexity += int(not is_default) + int(node.guard is not None)
        pending.extend(ast.iter_child_nodes(node))
    return complexity


def python_symbols(source):
    symbols = []

    def visit(node, scope):
        if isinstance(node, (*PY_FUNCTIONS, ast.ClassDef)):
            scope = scope + (node.name,)
        if isinstance(node, PY_FUNCTIONS):
            symbols.append(('.'.join(scope), node.lineno, node.end_lineno, python_complexity(node.body)))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(ast.parse(source), ())
    return symbols


def javascript_symbols(source):
    # This tokenizer estimates JS and TS and treats template strings as opaque.
    tokens, lines = [], []
    line, offset = 1, 0
    for match in JS_TOKEN.finditer(source):
        line += source.count('\n', offset, match.start())
        token = match.group()
        if not token.startswith(('//', '/*')):
            tokens.append(token if token[0] not in "\"'`" else '<string>')
            lines.append(line)
        offset = match.start()

    ends, starts, stack = {}, {}, []
    closing = {')': '(', ']': '[', '}': '{'}
    for index, token in enumerate(tokens):
        if token in closing.values():
            stack.append(index)
        elif token in closing and stack and tokens[stack[-1]] == closing[token]:
            start = stack.pop()
            ends[start] = index
            starts[index] = start

    def at(index):
        return tokens[index] if 0 <= index < len(tokens) else ''

    functions = {}
    for index, token in enumerate(tokens):
        if token == '=>':
            start = starts.get(index - 1, index - 1)
            if at(start - 1) == 'async':
                start -= 1
            name = at(start - 2) if at(start - 1) == '=' else '<arrow>'
            body = index + 1
            if at(body) == '{':
                end = ends.get(body, body - 1)
            else:
                end = body
                while end < len(tokens) and at(end) not in {')', ']', '}', ';', ','}:
                    next_token = ends.get(end, end) + 1
                    if next_token < len(tokens) and lines[next_token] > lines[end] and at(next_token) in {
                        'const', 'let', 'var', 'function', 'return', 'if', 'export',
                    }:
                        end = next_token
                        break
                    end = next_token
                end -= 1
        elif token == '(' and index in ends:
            body = ends[index] + 1
            if at(body) == ':' and IDENTIFIER.fullmatch(at(body + 1)):
                body += 2  # Common TypeScript return annotation.
            if at(body) != '{':
                continue
            start = index - 1
            name = at(start)
            if name in {'function', '*'}:
                if name == '*' and at(start - 1) != 'function':
                    continue
                name = '<function>'
                start = index - 2 if at(index - 1) == '*' else start
            elif not IDENTIFIER.fullmatch(name) or name in JS_CONTROL:
                continue
            elif at(start - 1) in {'function', '*'}:
                start -= 1
                if at(start) == '*' and at(start - 1) == 'function':
                    start -= 1
            end = ends.get(body, body - 1)
        else:
            continue
        if 0 <= start < body <= end:
            functions[start] = (name, body, end)

    symbols = []
    for start, (name, body, end) in sorted(functions.items()):
        complexity = 1
        index = body
        while index <= end:
            nested = functions.get(index)
            if nested and nested[2] <= end:
                index = nested[2] + 1
                continue
            token = at(index)
            if token in JS_DECISIONS and at(index - 1) not in {'.', '?.'}:
                complexity += at(index + 1) != ':' or token == '?'
            index += 1
        symbols.append((name, lines[start], lines[end], complexity))
    return symbols


def git(root, *args, input_=None):
    return subprocess.run(['git', '--no-replace-objects', '-C', str(root), *args], input=input_,
                          stdout=subprocess.PIPE, check=True).stdout


def source_blobs(root, commit):
    entries = []
    for entry in git(root, 'ls-tree', '-rz', commit).split(b'\0'):
        if not entry:
            continue
        metadata, raw_path = entry.split(b'\t', 1)
        mode, kind, oid = metadata.split()
        path = os.fsdecode(raw_path)
        if kind == b'blob' and mode.startswith(b'100') and Path(path).suffix in EXTENSIONS:
            entries.append((path, oid))
    if not entries:
        return
    blobs = io.BytesIO(git(root, 'cat-file', '--batch', input_=b''.join(oid + b'\n' for _, oid in entries)))
    for path, oid in entries:
        actual, kind, size = blobs.readline().split()
        if (actual, kind) != (oid, b'blob'):
            raise ValueError('unexpected Git object')
        source = blobs.read(int(size))
        if blobs.read(1) != b'\n':
            raise ValueError('incomplete Git object')
        yield path, source


def summarize(files, unparsed):
    source_lines = 0
    symbols = []
    for path, lines, functions in files:
        source_lines += lines
        symbols.extend({'path': path, 'name': name, 'line': start, 'lines': end - start + 1, 'complexity': cx}
                       for name, start, end, cx in functions)
    complexities = sorted(symbol['complexity'] for symbol in symbols)
    count = len(symbols)
    return {
        'total_symbols': count,
        'mean_complexity': round(sum(complexities) / count, 4) if count else 0,
        'p90_complexity': complexities[math.ceil(count * 0.9) - 1] if count else 0,
        'lines_per_symbol': round(source_lines / count, 4) if count else 0,
        'complex_functions_pct': round(100 * sum(cx > 10 for cx in complexities) / count, 4) if count else 0,
        'unparsed_files': unparsed,
        'largest_functions': sorted(symbols, key=lambda s: (-s['lines'], s['path'], s['line'], s['name']))[:10],
    }


def snapshot(root, revision, repo):
    if not REPO.fullmatch(repo):
        raise ValueError('expected owner/repo')
    commit = git(root, 'rev-parse', '--verify', '--end-of-options', revision + '^{commit}').decode().strip()
    files, unparsed = [], 0
    for path, blob in source_blobs(root, commit):
        try:
            if path.endswith('.py'):
                functions = python_symbols(blob)
            else:
                functions = javascript_symbols(blob.decode('utf-8-sig'))
        except (SyntaxError, UnicodeError, RecursionError):
            functions = []
            unparsed += 1
        files.append((path, len(blob.splitlines()), functions))
    return {commit: {'repo': repo, **summarize(files, unparsed)}}


def delta_table(base, head):
    (base_sha, before), = base.items()
    (head_sha, after), = head.items()
    rows = [f'### Code drift · `{base_sha[:12]}` → `{head_sha[:12]}`', '',
            '| Metric | Base | Head | Delta |', '| --- | ---: | ---: | ---: |']
    for key, label in METRICS.items():
        change = round(after[key] - before[key], 4)
        rows.append(f'| {label} | {before[key]:g} | {after[key]:g} | {change:+g} |')
    return '\n'.join(rows)


def json_text(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':'))


def history_entries(history):
    for line in history.splitlines(keepends=True):
        if not line.endswith('\n'):
            break
        try:
            (commit, row), = json.loads(line).items()
        except (ValueError, AttributeError, RecursionError):
            continue
        if SHA.fullmatch(commit) and isinstance(row, dict) and REPO.fullmatch(str(row.get('repo', ''))):
            yield commit, row


def append_snapshot(history, new_snapshot):
    """Return new JSON Lines content without touching the filesystem."""
    (commit, row), = new_snapshot.items()
    if history and not history.endswith('\n'):
        raise ValueError('history has an incomplete final record')
    if any((old, data['repo']) == (commit, row['repo']) for old, data in history_entries(history)):
        return history
    return history + json_text(new_snapshot) + '\n'


def recent(history, repo, window):
    return [(commit, row) for commit, row in history_entries(history)
            if row['repo'] == repo and all(type(row.get(key)) in (int, float) and 0 <= row[key] < math.inf
                                         for key in TREND_METRICS)][-window:]


def digest_line(history, repo):
    rows = recent(history, repo, 2)
    if len(rows) < 2:
        return None
    (_, before), (_, after) = rows
    p90, complex_pct = TREND_METRICS
    return (f"code drift: {repo} p90 cx {before[p90]:g}→{after[p90]:g}, "
            f"complex% {before[complex_pct]:g}→{after[complex_pct]:g}")


def regression_request(history, repo, board, assignee, *, window=5, percent=20):
    if window < 2 or not math.isfinite(percent) or percent < 0:
        raise ValueError('expected a window >= 2 and finite nonnegative percent')
    rows = recent(history, repo, window)
    if len(rows) < window:
        return None
    base, before = rows[0]
    head, after = rows[-1]
    changes = []
    for key in TREND_METRICS:
        old, new = Decimal(str(before[key])), Decimal(str(after[key]))
        if (new - old) * 100 > old * Decimal(str(percent)):
            changes.append(f"{METRICS[key]} {before[key]:g} → {after[key]:g}")
    if not changes:
        return None
    event = f'code-drift:{repo}:{base}:{head}'
    marker = f'code_drift event={event} action=refactor'
    return {
        'result': 'proposed',
        'requires_human_approval': False,
        'creation_channel': 'native_kanban',
        'board': board,
        'assignee': assignee,
        'initial_status': 'todo',
        'idempotency_key': hashlib.sha256((event + '\0refactor').encode()).hexdigest(),
        'title': f'Refactor high-complexity functions in {repo}',
        'body': ('\n'.join([f"Over {window} snapshots ({base[:12]} → {head[:12]}): " + ', '.join(changes),
                           'Use the head snapshot to identify candidates. Reduce the flagged metric and run tests.',
                           marker])),
        'marker': marker,
    }


def history_path():
    host_state = Path(os.environ.get('NIX_CLEAN_ROOT') or '/srv/nix-clean') / 'hermes'
    home = Path(os.environ.get('HERMES_HOME') or host_state)
    return Path(os.environ.get('NIX_DRIFT_HISTORY') or home / 'nix/code-drift.jsonl')


def collect(path, current, repo, board, assignee, window, percent):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o640)
    with os.fdopen(fd, 'a+', encoding='utf-8', newline='') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('history must be a regular file')
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        history = stream.read()
        updated = append_snapshot(history, current)
        if updated == history:
            return {'result': 'already_recorded'}
        request = regression_request(updated, repo, board, assignee, window=window, percent=percent)
        stream.write(updated[len(history):])
        stream.flush()
        os.fsync(stream.fileno())
        return {'result': 'recorded', 'refactor_card': request}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    for mode in ('snapshot', 'diff', 'collect', 'digest'):
        command = modes.add_parser(mode)
        command.add_argument('--repo', required=True, help='Repository label in owner/repo form')
        if mode != 'digest':
            command.add_argument('--root', type=Path, default=Path.cwd(), help='Git checkout')
        if mode == 'diff':
            command.add_argument('--base', required=True)
            command.add_argument('--head', default='HEAD')
        if mode in ('snapshot', 'collect'):
            command.add_argument('--revision', default='HEAD')
        if mode in ('collect', 'digest'):
            command.add_argument('--history', type=Path, default=history_path())
        if mode == 'collect':
            command.add_argument('--board', required=True)
            command.add_argument('--assignee', required=True)
            command.add_argument('--window', type=int, default=5)
            command.add_argument('--percent', type=float, default=20)
    args = parser.parse_args(argv)
    try:
        if args.mode == 'diff':
            print(delta_table(snapshot(args.root, args.base, args.repo),
                              snapshot(args.root, args.head, args.repo)))
        elif args.mode == 'digest':
            history = args.history.read_text(encoding='utf-8') if args.history.is_file() else ''
            print(json_text(digest_line(history, args.repo)))
        elif args.mode == 'collect' and os.environ.get('NIX_DRIFT_ENABLED') != '1':
            print(json_text({'result': 'disabled'}))
        else:
            current = snapshot(args.root, args.revision, args.repo)
            if args.mode == 'collect':
                current = collect(args.history, current, args.repo, args.board, args.assignee, args.window, args.percent)
            print(json_text(current))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'code drift: {exc}\n')


if __name__ == '__main__':
    main()
