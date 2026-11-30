"""Build the control-plane snapshot and page.

  python3 -IB automation/control/__main__.py --config control.json --out DIR
  python3 -m automation.control --fixtures tests/fixtures/control/raw --print

--config reads live sources (read-only); --fixtures normalizes raw payload files
(<section>.json) offline. --out writes snapshot.json and index.html atomically.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

if not __package__:  # run by path under `python3 -I`: import the package from this checkout
    sys.path.append(str(Path(__file__).resolve().parents[2]))
    __package__ = 'automation.control'

from automation.control import normalize, render, sources  # noqa: E402

FIXTURE_NORMALIZERS = {
    'approvals': lambda raw, now: normalize.approvals(raw, now),
    'github': lambda raw, now: normalize.github(raw),
    'kanban': lambda raw, now: normalize.kanban(raw),
    'cron': lambda raw, now: normalize.cron(raw),
    'monitoring': lambda raw, now: normalize.monitoring(raw, now),
    'events': lambda raw, now: normalize.events(raw),
    'ledger': lambda raw, now: normalize.ledger(raw),
}


def from_fixtures(directory, now):
    sections = {}
    for name, normalizer in FIXTURE_NORMALIZERS.items():
        path = Path(directory) / f'{name}.json'
        if path.is_file():
            sections[name] = normalizer(json.loads(path.read_text()), now)
    return sections


def atomic_write(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--config', type=Path, help='JSON source configuration (see README.md)')
    source.add_argument('--fixtures', type=Path, help='directory of raw <section>.json payloads')
    parser.add_argument('--out', type=Path, help='directory for snapshot.json and index.html')
    parser.add_argument('--print', action='store_true', help='print the snapshot JSON to stdout')
    parser.add_argument('--now', help='ISO 8601 time to evaluate against (tests)')
    args = parser.parse_args(argv)
    now = normalize.parse_time(args.now) if args.now else datetime.now(timezone.utc)
    if now is None:
        parser.error('--now must be ISO 8601')
    if args.config:
        config = json.loads(args.config.read_text())
        if not isinstance(config, dict):
            parser.error('config must be a JSON object')
        sections = sources.collect(config, now)
    else:
        sections = from_fixtures(args.fixtures, now)
    snapshot = normalize.build_snapshot(sections, now)
    payload = json.dumps(snapshot, indent=1, sort_keys=True) + '\n'
    if args.out:
        if not args.out.is_dir() or args.out.is_symlink():
            parser.error('--out must be an existing, non-symlinked directory')
        atomic_write(args.out / 'snapshot.json', payload)
        atomic_write(args.out / 'index.html', render.render(snapshot))
    if args.print or not args.out:
        sys.stdout.write(payload)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
