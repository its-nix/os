#!/usr/bin/env python3
"""Classify a pull request's risk tier and check that a high-tier PR carries a rollback plan.

Talk rule (Dex Horthy, "12 Rules for a Software Factory That Doesn't Ship Slop", 09:33-10:57): expected
cost = probability x cost, so hard-to-undo changes (schemas, persisted formats, deploy, credentials,
CI and the reviewer itself) get more upfront rigor. Rules live in rules.json beside this file.

Everything above `main` is pure: no I/O, no clock. tests/fixtures/risk/cases.json pins the matcher's
answers against automation/risk/rules.json.

CLI (used by the `risk` CI job):
  classify.py --rules rules.json --diff pr.diff [--check-body]
The PR body is read from the PR_BODY environment variable, never from argv or the shell.
Exit codes: 0 pass, 3 a required plan is missing, anything else a broken classifier or input. CI then
reruns the same trusted copy with --strict, which skips the diff, treats the change as high and requires
both plans.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

TIERS = ('low', 'medium', 'high')
RULE_TIERS = ('medium', 'high')
RULE_KEYS = {'id', 'tier', 'reason', 'paths', 'patch', 'exclude', 'migration_plan', 'ignore_case'}
RULE_ID = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
ESCAPED = set('.^$+{}()|[]\\')
MIN_PLAN_WORDS = 8
PLACEHOLDERS = {'n/a', 'na', 'none', 'tbd', 'todo', 'tba', 'xxx', '...', 'nothing', 'same', 'revert', 'n.a.'}
MAX_LISTED_FILES = 5
# The line NixKit pre-push-review `attest` prints for a passing cross-model review of one head.
ATTESTATION = re.compile(r'^Independent-review: APPROVE by ([\w.-]+) at ([0-9a-f]{40}) builders=([\w.-]+(?:,[\w.-]+)*)$')
GATE_FAILED = 3  # distinct from 1 (crash) and 2 (usage) so CI can tell a missing plan from a broken classifier


class RulesError(ValueError):
    """rules.json is missing a field or uses an unsupported construct."""


def glob_regex(pattern: str) -> str:
    """Translate a path glob to an anchored regex: `**/` and `**` cross directories, `*` and `?` do not."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith('**/', i):
            out.append('(?:[^/]+/)*')
            i += 3
            continue
        if pattern.startswith('**', i):
            out.append('[\\s\\S]*')  # spans directories and the newlines Git allows in names
            i += 2
            continue
        char = pattern[i]
        out.append('[^/]*' if char == '*' else '[^/]' if char == '?' else '\\' + char if char in ESCAPED else char)
        i += 1
    return '^' + ''.join(out) + '$'


def _strings(rule: dict, key: str) -> list[str]:
    value = rule.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise RulesError(f'rule {rule.get("id")!r}: {key} must be a list of non-empty strings')
    return value


def compile_rules(data: object) -> list[dict]:
    """Validate parsed rules.json and return rules with compiled matchers, in file order."""
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('rules'), list) or not data['rules']:
        raise RulesError('rules.json must be {"version": 1, "rules": [...]} with at least one rule')
    compiled, seen = [], set()
    for rule in data['rules']:
        if not isinstance(rule, dict) or set(rule) - RULE_KEYS:
            raise RulesError(f'unsupported rule or rule keys: {rule!r}'[:200])
        rule_id = rule.get('id')
        if not isinstance(rule_id, str) or not RULE_ID.fullmatch(rule_id) or rule_id in seen:
            raise RulesError(f'rule id must be a unique lowercase slug: {rule_id!r}')
        seen.add(rule_id)
        if rule.get('tier') not in RULE_TIERS:
            raise RulesError(f'rule {rule_id!r}: tier must be one of {RULE_TIERS}')
        if not isinstance(rule.get('reason'), str) or not rule['reason'].strip():
            raise RulesError(f'rule {rule_id!r}: reason is required')
        for flag in ('migration_plan', 'ignore_case'):
            if not isinstance(rule.get(flag, False), bool):
                raise RulesError(f'rule {rule_id!r}: {flag} must be true or false')
        patch = rule.get('patch')
        if patch is not None and (not isinstance(patch, str) or not patch or '(?' in patch.replace('(?:', '')):
            raise RulesError(f'rule {rule_id!r}: patch must be a regex without inline flags or lookarounds')
        paths = _strings(rule, 'paths')
        if not paths and patch is None:
            raise RulesError(f'rule {rule_id!r}: needs paths or patch')
        flags = re.ASCII | (re.IGNORECASE if rule.get('ignore_case') else 0)
        try:
            compiled.append({
                'id': rule_id, 'tier': rule['tier'], 'reason': rule['reason'].strip(),
                'migration_plan': rule.get('migration_plan', False),
                'paths': [re.compile(glob_regex(glob)) for glob in paths],
                'exclude': [re.compile(glob_regex(glob)) for glob in _strings(rule, 'exclude')],
                'patch': re.compile(patch, flags) if patch is not None else None,
            })
        except re.error as error:
            raise RulesError(f'rule {rule_id!r}: invalid regex: {error}') from error
    return compiled


def changed_lines(patch: str) -> list[str]:
    """Added or removed lines of one file's unified diff, without the +/- marker or file headers."""
    lines, in_hunk = [], False
    for line in patch.split('\n'):
        if line.startswith('@@'):
            in_hunk = True
        elif in_hunk and line[:1] in ('+', '-'):
            lines.append(line[1:])
    return lines


C_ESCAPES = {'a': 7, 'b': 8, 't': 9, 'n': 10, 'v': 11, 'f': 12, 'r': 13, '"': 34, '\\': 92}


def _quoted(text: str, start: int) -> tuple[str, int] | None:
    """Decode Git's C-style quoted path starting at text[start] == '"'; return (path, index after it)."""
    out, i = bytearray(), start + 1
    while i < len(text):
        char = text[i]
        if char == '"':
            return out.decode('utf-8', errors='replace'), i + 1
        if char != '\\':
            out += char.encode('utf-8')
            i += 1
        elif text[i + 1:i + 2] in C_ESCAPES:
            out.append(C_ESCAPES[text[i + 1]])
            i += 2
        elif len(text[i + 1:i + 4]) == 3 and all(c in '01234567' for c in text[i + 1:i + 4]):
            out.append(int(text[i + 1:i + 4], 8) & 0xFF)
            i += 4
        else:
            return None
    return None


def _strip_side(path: str, side: str) -> str | None:
    return path[2:] if path.startswith(side + '/') else None


def _header_path(rest: str) -> str | None:
    """Path from `diff --git a/<p> b/<p>`. Without renames both sides are equal; Git quotes unusual names."""
    if rest.startswith('"'):
        first = _quoted(rest, 0)
        if first is None or rest[first[1]:first[1] + 2] != ' "':
            return None
        second = _quoted(rest, first[1] + 1)
        if second is None or second[1] != len(rest):
            return None
        left, right = _strip_side(first[0], 'a'), _strip_side(second[0], 'b')
        return left if left is not None and left == right else None
    if len(rest) % 2 == 0 or not rest.startswith('a/'):
        return None
    half = (len(rest) - 1) // 2
    left, right = rest[:half], rest[half + 1:]
    return left[2:] if right.startswith('b/') and left[2:] == right[2:] else None


def _file_header_path(value: str, side: str) -> str | None:
    """Path from a `--- a/<p>` or `+++ b/<p>` line body (quoted or not); None for /dev/null."""
    if value.startswith('"'):
        decoded = _quoted(value, 0)
        return _strip_side(decoded[0], side) if decoded else None
    return _strip_side(value.rstrip('\t'), side)


def parse_diff(text: str) -> list[dict]:
    """Split `git diff --no-renames` output into [{'path', 'patch'}]; binary files get an empty patch."""
    files, current = [], None
    for line in text.replace('\r\n', '\n').split('\n'):
        if line.startswith('diff --git '):
            current = {'path': _header_path(line[len('diff --git '):]), 'patch': []}
            files.append(current)
        elif current is None:
            continue
        elif not current['patch'] and line.startswith(('--- ', '+++ ')):
            if current['path'] is None:
                current['path'] = _file_header_path(line[4:], 'a' if line[0] == '-' else 'b')
        elif line.startswith('@@') or current['patch']:
            current['patch'].append(line)
    for item in files:
        if item['path'] is None:
            raise ValueError('could not read a file path from the diff; run git diff with --no-renames')
        item['patch'] = '\n'.join(item['patch'])
    return files


def classify(files: list[dict], rules: list[dict]) -> dict:
    """Return {'tier', 'migration_plan', 'hits'} for files [{'path', 'previous_path'?, 'patch'?}]."""
    hits = []
    for rule in rules:
        matched = []
        for item in files:
            names = [name for name in (item.get('path'), item.get('previous_path')) if name]
            names = [name for name in names if not any(glob.fullmatch(name) for glob in rule['exclude'])]
            if not names:
                continue
            by_path = any(glob.fullmatch(name) for glob in rule['paths'] for name in names)
            by_patch = rule['patch'] is not None and any(
                rule['patch'].search(line) for line in changed_lines(item.get('patch') or ''))
            if by_path or by_patch:
                matched.append(item['path'])
        if matched:
            hits.append({'id': rule['id'], 'tier': rule['tier'], 'reason': rule['reason'],
                         'migration_plan': rule['migration_plan'], 'files': sorted(set(matched))})
    tier = max((hit['tier'] for hit in hits), key=TIERS.index, default='low')
    return {'tier': tier, 'hits': [hit for hit in hits if hit['tier'] == tier] if hits else [],
            'migration_plan': tier == 'high' and any(hit['migration_plan'] for hit in hits if hit['tier'] == 'high')}


def strict_result(rule_id: str, reason: str, migration_plan: bool = False) -> dict:
    return {'tier': 'high', 'migration_plan': migration_plan,
            'hits': [{'id': rule_id, 'tier': 'high', 'reason': reason, 'migration_plan': migration_plan, 'files': []}]}


def visible(body: str | None) -> str:
    """The rendered text of a PR description: newlines normalized, HTML comments removed."""
    return re.sub(r'<!--.*?-->', '', (body or '').replace('\r\n', '\n').replace('\r', '\n'), flags=re.S)


def section(body: str | None, title: str) -> str | None:
    """Text under a `## <title>` heading up to the next level-1 or level-2 heading; None when absent."""
    text = visible(body)
    heading = re.compile(r'^ {0,3}##[ \t]+' + re.escape(title) + r'[ \t]*:?[ \t]*#*[ \t]*$', re.I)
    collected = None
    for line in text.split('\n'):
        if collected is None:
            if heading.match(line):
                collected = []
        elif re.match(r'^ {0,3}#{1,2}(?:[ \t]|$)', line):
            break
        else:
            collected.append(line)
    return None if collected is None else '\n'.join(collected).strip()


def substantive(text: str) -> bool:
    """A plan must say something: at least MIN_PLAN_WORDS real words once placeholders are dropped."""
    words = [word.lower() for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9'_./-]*", text)]
    return len([word for word in words if word.strip('.') not in PLACEHOLDERS]) >= MIN_PLAN_WORDS


def required_sections(result: dict) -> list[str]:
    if result['tier'] == 'low':
        return []
    plans = ['Rollback plan', *(['Migration plan'] if result['migration_plan'] else [])] if result['tier'] == 'high' else []
    return ['Acceptance criteria', *plans]


def review_problem(body: str | None, head: str | None) -> str | None:
    """A consequential change needs NixKit pre-push-review's attestation for this head by a model that did not build it.
    Lines in HTML comments or code fences (a PR template's example) do not count."""
    found, fenced = [], False
    for line in visible(body).split('\n'):
        if re.match(r'^ {0,3}(```|~~~)', line):
            fenced = not fenced
        elif not fenced and ATTESTATION.match(line.strip()):
            found.append(ATTESTATION.match(line.strip()))
    if not found:
        return ('missing an `Independent-review:` line: run NixKit pre-push-review `attest` after the reviewed push '
                'and paste its line')
    current = [match for match in found if head is None or match.group(2) == head]
    if not current:
        return f'the `Independent-review:` line is for another commit, not the PR head {head}; re-run `attest`'
    if all(match.group(1) in match.group(3).split(',') for match in current):
        return 'the `Independent-review:` reviewer also built the change; verification needs a different model'
    return None


def body_problems(body: str | None, result: dict, head: str | None = None) -> list[str]:
    problems = []
    for title in required_sections(result):
        text = section(body, title)
        if text is not None:  # the review line is evidence, not a plan or a criterion
            text = '\n'.join(line for line in text.split('\n') if not ATTESTATION.match(line.strip()))
        if text is None:
            problems.append(f'missing a `## {title}` section')
        elif not substantive(text):
            problems.append(f'`## {title}` is too thin: ' + (
                f'list objective checks (commands, tests or measurable observations), at least {MIN_PLAN_WORDS} words'
                if title == 'Acceptance criteria' else
                f'write at least {MIN_PLAN_WORDS} words on how to undo it, what happens to data already written, '
                'and how to confirm the rollback worked'))
    if result['tier'] != 'low':
        problem = review_problem(body, head)
        if problem:
            problems.append(problem)
    return problems


def report(result: dict, problems: list[str]) -> str:
    lines = [f'### Risk tier: {result["tier"]}', '']
    if result['hits']:
        lines.append('Triggering rules:')
        for hit in result['hits']:
            shown = ', '.join(f'`{path}`' for path in hit['files'][:MAX_LISTED_FILES])
            more = len(hit['files']) - MAX_LISTED_FILES
            lines.append(f'- `{hit["id"]}` ({hit["tier"]}): {hit["reason"]}' + (f' Files: {shown}' if shown else '')
                         + (f' and {more} more' if more > 0 else ''))
    else:
        lines.append('No risk rule matched (documentation or tests only).')
    needed = required_sections(result)
    if needed:
        lines += ['', 'Required in the PR description: ' + ', '.join(f'`## {title}`' for title in needed) +
                  ' and the `Independent-review:` line for the PR head.']
    if problems:
        lines += ['', 'FAILED: the PR description is ' + '; '.join(problems) + '.',
                  'Edit the PR description to add it. Editing re-runs this check; a job re-run does not, '
                  'because it replays the original event.']
    elif result['tier'] == 'high':
        lines += ['', 'The required sections are present. The founder samples high-tier merges after the fact.']
    elif needed:
        lines += ['', 'Acceptance criteria and a cross-model review of this head are present.']
    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--rules', type=Path, default=Path(__file__).resolve().with_name('rules.json'))
    parser.add_argument('--diff', type=Path, required=True, help='output of git diff --no-renames base...head')
    parser.add_argument('--check-body', action='store_true', help='require plans in PR_BODY for high tier')
    parser.add_argument('--strict', action='store_true', help='skip classification and treat the change as high')
    parser.add_argument('--head', default=os.environ.get('HEAD_SHA') or None,
                        help='PR head SHA the Independent-review line must name (default: HEAD_SHA, set by CI)')
    args = parser.parse_args(argv)
    if args.strict:
        # Fallback after this classifier failed on the PR: read neither the diff nor the rules, and require
        # every plan, because nothing about the change is known.
        result = strict_result('classifier-fallback', 'The risk classifier failed on this PR, so it is held to the '
                               'high tier and needs both a rollback and a migration plan.', migration_plan=True)
    else:
        files = parse_diff(args.diff.read_text(encoding='utf-8', errors='replace'))
        try:
            result = classify(files, compile_rules(json.loads(args.rules.read_text(encoding='utf-8'))))
        except (OSError, ValueError, RecursionError) as error:
            # Broken rules must not block the PR that repairs them: review that PR at the strictest tier instead.
            print(f'Risk rules unreadable ({type(error).__name__}); classifying as high.', file=sys.stderr)
            result = strict_result('rules-unreadable', f'{args.rules.name} could not be read, so this PR is held '
                                   'to the strictest tier.')
    problems = body_problems(os.environ.get('PR_BODY', ''), result, args.head) if args.check_body else []
    if args.check_body and result['tier'] != 'low' and args.head is None and os.environ.get('GITHUB_ACTIONS'):
        # Fail closed: in CI an unknown head would let an attestation for any commit pass.
        problems.append('the PR head is unknown (HEAD_SHA is unset), so the `Independent-review:` line cannot be bound')
    text = report(result, problems)
    print(text, end='')
    for variable, content in (('GITHUB_STEP_SUMMARY', text), ('GITHUB_OUTPUT', f'tier={result["tier"]}\n')):
        if os.environ.get(variable):
            with open(os.environ[variable], 'a', encoding='utf-8') as handle:
                handle.write(content)
    return GATE_FAILED if problems else 0


if __name__ == '__main__':
    sys.exit(main())
