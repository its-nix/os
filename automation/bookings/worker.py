"""Poll complete local booking snapshots and inspect a rehearsal operator inbox."""

import argparse
import fcntl
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .reconcile import initialize, reconcile, timestamp


def poll(directory, database, clock):
    errors = []
    processed = 0
    # Serialize the source read as well as the write so overlapping polls cannot
    # apply an older file after a newer file has already been reconciled.
    with Path(str(database) + ".poll.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        paths = sorted(directory.iterdir())
        with closing(sqlite3.connect(database)) as db, db:
            initialize(db)
        for path in paths:
            if path.suffix != ".json":
                continue
            try:
                booking = json.loads(path.read_text())
                reconcile(booking, clock(), database)
                processed += 1
            except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
                errors.append({"file": path.name, "error": str(error)})
    return {"processed": processed, "errors": errors}


def operator(args):
    # An absent or inaccessible inbox is a source error, not zero overdue cases.
    with closing(sqlite3.connect(args.inbox.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        if args.command == "list":
            rows = db.execute("""SELECT id, venture, booking, step, due, detected_at, acknowledged_at
                FROM delivery WHERE owner = ? AND closed_at IS NULL ORDER BY id""", (args.owner,))
            return [dict(row) for row in rows]
        now = datetime.now(UTC).isoformat()
        result = db.execute("""UPDATE delivery SET acknowledged_at = COALESCE(acknowledged_at, ?)
            WHERE id = ? AND owner = ? AND closed_at IS NULL""", (now, args.id, args.owner))
        if result.rowcount != 1:
            raise ValueError("no matching open case for this owner")
        return {"id": args.id, "acknowledged": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("poll")
    scan.add_argument("directory", type=Path)
    scan.add_argument("--at", type=timestamp, help="override the clock for a rehearsal")
    for name in ("list", "ack"):
        command = commands.add_parser(name)
        command.add_argument("--owner", required=True)
        if name == "ack":
            command.add_argument("id", type=int)
    args = parser.parse_args()
    try:
        if args.command == "poll":
            result = poll(args.directory, args.inbox, lambda: args.at or datetime.now(UTC))
            print(json.dumps(result))
            return int(bool(result["errors"]))
        print(json.dumps(operator(args)))
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"booking worker failed: {error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
