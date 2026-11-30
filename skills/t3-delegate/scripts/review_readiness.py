#!/usr/bin/env python3
"""Judge a PR the way the reviewer App does, without network access.

  review_readiness.py payload < compare.json
      Input: the output of `gh api repos/OWNER/NAME/compare/BASE_SHA...HEAD_SHA`, using the PR's own
      base and head SHAs. Mirrors collect() in deploy/reviewer/reviewer.mjs: refuses an empty diff,
      250 or more files, any file without a text patch, or more than 100,000 patch characters.
      Exits 1 when the reviewer would refuse it.

  review_readiness.py route --pr-head SHA --run-head SHA --status S [--conclusion C] [--title T]
      Input: the newest independent-review check run, as read with pull_request_read or the GitHub UI.
      Prints who acts: founder, builder-split, builder-fix, wait, stale, read or none.
"""

import argparse
import json
import sys

MAX_FILES = 250
MAX_PATCH_CHARS = 100_000
APPROVAL = 'Founder approval required'
# Titles the App re-runs on its own (provider cooldown, moved base or head, requested re-review).
AUTOMATIC = ('No reviewer available', 'Base moved', 'Head moved', 'Re-review requested')


def units(text):
    """JavaScript string length (UTF-16 code units), which is what the App's limit counts."""
    return len(text.encode('utf-16-le', 'surrogatepass')) // 2


def payload(compare):
    files = compare.get('files') or []
    result = {'files': len(files), 'patch_chars': 0, 'limit': MAX_PATCH_CHARS}
    if not files or len(files) >= MAX_FILES:
        return {**result, 'reviewable': False, 'reason': f'empty or {MAX_FILES}+ files; split the PR'}
    for f in files:  # same order as collect(): metadata, then patch, file by file
        if not f.get('filename') or (f.get('status') == 'renamed' and not f.get('previous_filename')):
            return {**result, 'reviewable': False, 'reason': 'incomplete file metadata'}
        if not f.get('patch'):
            return {**result, 'reviewable': False, 'reason': f"no text patch for {f['filename']}"}
        result['patch_chars'] += units(f['patch'])
    if result['patch_chars'] > MAX_PATCH_CHARS:
        return {**result, 'reviewable': False, 'reason': 'over the patch limit; split by testable behavior'}
    return {**result, 'reviewable': True, 'reason': 'ok'}


def route(pr_head, run_head, status, conclusion='', title=''):
    if run_head != pr_head:
        return {'action': 'stale', 'reason': 'result belongs to a superseded head; ignore it'}
    if status != 'completed':
        return {'action': 'wait', 'reason': 'review in progress; it takes about a minute'}
    if conclusion == 'success':
        return {'action': 'none', 'reason': 'approved'}
    if title == APPROVAL:
        return {'action': 'founder', 'reason': 'protected paths need a founder approval for this exact head; '
                'tell the founder once, never the builder'}
    if title in AUTOMATIC:
        return {'action': 'wait', 'reason': f'{title}: the App re-runs this review itself'}
    if title.startswith('Not reviewable'):
        return {'action': 'builder-split', 'reason': 'the reviewer refused the diff; send its reason to the builder'}
    if title.startswith(('REQUEST_CHANGES by ', 'APPROVE by ')):  # a failed APPROVE carries a blocking finding
        return {'action': 'builder-fix', 'reason': 'send the findings to the builder; ask for a test or rebuttal per finding'}
    return {'action': 'read', 'reason': 'unrecognized result; read its summary before acting'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('payload')
    r = sub.add_parser('route')
    r.add_argument('--pr-head', required=True)
    r.add_argument('--run-head', required=True)
    r.add_argument('--status', required=True)
    r.add_argument('--conclusion', default='')
    r.add_argument('--title', default='')
    args = parser.parse_args(argv)
    if args.command == 'payload':
        result = payload(json.load(sys.stdin))
        print(json.dumps(result))
        return 0 if result['reviewable'] else 1
    print(json.dumps(route(args.pr_head, args.run_head, args.status, args.conclusion, args.title)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
