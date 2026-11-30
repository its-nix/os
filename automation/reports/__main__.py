"""Command line: render the digest or a PR change map from JSON input files.

    python3 -m automation.reports digest --report digest.json --out digest.html
    python3 -m automation.reports pr --compare compare.json --checks check-runs.json \\
        [--pr pull.json] [--risk TIER] --out change-map.html

`--out -` writes to stdout. Nothing is published or sent anywhere.
"""

import argparse
from pathlib import Path
import sys

from .change_map import REQUIRED_CHECKS, build_change_map
from .common import read_json_file, write_atomic
from .digest_report import render_digest


def protect_inputs(output, **sources):
    if output != '-':
        target = Path(output).resolve()
        for name, source in sources.items():
            if source and target == Path(source).resolve():
                raise ValueError(f'--out must not be the --{name} input file')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python3 -m automation.reports', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    digest = sub.add_parser('digest', help='render a nix.show-me.digest/v1 JSON report')
    digest.add_argument('--report', required=True)
    digest.add_argument('--out', required=True)
    change = sub.add_parser('pr', help='render a PR change map from gh api JSON')
    change.add_argument('--compare', required=True, help='gh api repos/O/R/compare/BASE...HEAD output')
    change.add_argument('--checks', required=True, help='gh api repos/O/R/commits/HEAD/check-runs output')
    change.add_argument('--pr', help='optional gh api repos/O/R/pulls/N output (title, labels, body)')
    change.add_argument('--risk', help='risk tier to show, overriding labels and the PR body')
    change.add_argument('--required', default=','.join(REQUIRED_CHECKS), help='comma separated required check names')
    change.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'digest':
            protect_inputs(args.out, report=args.report)
            html = render_digest(read_json_file(args.report))
        else:
            protect_inputs(args.out, compare=args.compare, checks=args.checks, pr=args.pr)
            required = tuple(name for name in args.required.split(',') if name)
            html = build_change_map(read_json_file(args.compare), read_json_file(args.checks),
                                    read_json_file(args.pr) if args.pr else None, risk=args.risk, required=required)
        write_atomic(args.out, html)
    except (OSError, ValueError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
