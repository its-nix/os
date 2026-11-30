"""Command line: render the digest page from a JSON report.

    python3 -m automation.reports digest --report digest.json --out digest.html

`--out -` writes to stdout. Nothing is published or sent anywhere.
"""

import argparse
from pathlib import Path
import sys

from .common import read_json_file, write_atomic
from .digest_report import render_digest


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python3 -m automation.reports', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    digest = sub.add_parser('digest', help='render a nix.show-me.digest/v1 JSON report')
    digest.add_argument('--report', required=True)
    digest.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    try:
        if args.out != '-' and Path(args.out).resolve() == Path(args.report).resolve():
            raise ValueError('--out must not be the --report input file')
        html = render_digest(read_json_file(args.report))
        write_atomic(args.out, html)
    except (OSError, ValueError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
