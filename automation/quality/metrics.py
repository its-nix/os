#!/usr/bin/env python3
"""Measure code drift in committed source."""

import argparse
import ast
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess


METRICS = {
    'total_symbols': 'Function symbols',
    'mean_complexity': 'Mean cyclomatic complexity',
    'p90_complexity': 'P90 cyclomatic complexity',
    'lines_per_symbol': 'Source lines per symbol',
    'complex_functions_pct': 'Functions over complexity 10 (%)',
    'unparsed_files': 'Unparsed source files',
}
EXTENSIONS = {'.py', '.js', '.mjs', '.ts'}
REPO = re.compile(r'[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+')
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    for mode in ('snapshot', 'diff'):
        command = modes.add_parser(mode)
        command.add_argument('--repo', required=True, help='Repository label in owner/repo form')
        command.add_argument('--root', type=Path, default=Path.cwd(), help='Git checkout')
        if mode == 'diff':
            command.add_argument('--base', required=True)
            command.add_argument('--head', default='HEAD')
        else:
            command.add_argument('--revision', default='HEAD')
    args = parser.parse_args(argv)
    try:
        if args.mode == 'diff':
            print(delta_table(snapshot(args.root, args.base, args.repo),
                              snapshot(args.root, args.head, args.repo)))
        else:
            print(json_text(snapshot(args.root, args.revision, args.repo)))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'code drift: {exc}\n')

if __name__ == '__main__':
    main()
