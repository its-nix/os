"""Reconcile one synthetic booking snapshot into a durable local operator inbox."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamps must include a UTC offset")
    return parsed


def required(record, key):
    value = record[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a nonempty string")
    return value


def money(value):
    if type(value) is not int or value <= 0:
        raise ValueError("amounts must be positive integers in minor units")
    return value


def net_collected(booking):
    amounts = {}
    if not isinstance(booking["receipts"], list):
        raise TypeError("receipts must be a complete list of booking transactions")
    for receipt in booking["receipts"]:
        key = required(receipt, "transaction")
        kind = receipt["kind"]
        if kind not in ("charge", "refund") or receipt["currency"] != booking["currency"]:
            raise ValueError("invalid receipt type or mixed currencies")
        amount = money(receipt["amount_minor"]) * (1 if kind == "charge" else -1)
        if amounts.setdefault(key, amount) != amount:
            raise ValueError("conflicting copies of a provider transaction")
    return sum(amounts.values())


def assess(booking, now):
    for key in ("venture", "booking", "operator", "currency"):
        required(booking, key)
    price = money(booking["price_minor"])
    state = booking["state"]
    if state not in ("booked", "assigned", "delivered", "cancelled"):
        raise ValueError("unknown booking state")
    if state in ("assigned", "delivered"):
        required(booking, "assignee")
    if state == "delivered":
        required(booking, "delivery_evidence")
    net = net_collected(booking)
    obligations = {}

    def add(step, owner):
        due = required(booking["deadlines"], step)
        obligations[step] = {"owner": owner, "due": due, "overdue": now >= timestamp(due)}

    if state == "cancelled":
        if net != 0:
            add("refund" if net > 0 else "reconcile_cash", booking["operator"])
    else:
        if net != price:
            add("collect" if net < price else "reconcile_cash", booking["operator"])
        if state == "booked":
            add("assign", booking["operator"])
        if state == "assigned":
            add("deliver", booking["assignee"])
    return {"venture": booking["venture"], "booking": booking["booking"],
            "state": state, "currency": booking["currency"], "net_minor": net,
            "delivery_evidence": booking.get("delivery_evidence") if state == "delivered" else None,
            "obligations": obligations}


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS inbox (
        venture TEXT, booking TEXT, step TEXT, owner TEXT, due TEXT, active INTEGER,
        PRIMARY KEY (venture, booking, step))""")
    db.execute("""CREATE TABLE IF NOT EXISTS delivery (
        id INTEGER PRIMARY KEY AUTOINCREMENT, venture TEXT, booking TEXT, step TEXT,
        owner TEXT, due TEXT, detected_at TEXT, acknowledged_at TEXT, closed_at TEXT)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS open_delivery
        ON delivery(venture, booking, step) WHERE closed_at IS NULL""")


def reconcile(booking, now, database):
    report = assess(booking, now)
    scope = (report["venture"], report["booking"])
    with closing(sqlite3.connect(database)) as db, db:
        initialize(db)
        # Acquire the writer lock before comparing the previous set with this snapshot.
        db.execute("UPDATE inbox SET active = 0 WHERE venture = ? AND booking = ?", scope)
        observed_at = now.isoformat()
        for step, item in report["obligations"].items():
            if item["overdue"]:
                values = (*scope, step, item["owner"], item["due"])
                db.execute("""INSERT INTO inbox VALUES (?, ?, ?, ?, ?, 1)
                    ON CONFLICT (venture, booking, step) DO UPDATE SET
                    owner = excluded.owner, due = excluded.due, active = 1""", values)
        db.execute("""UPDATE delivery SET closed_at = ? WHERE venture = ? AND booking = ?
            AND closed_at IS NULL AND NOT EXISTS (
                SELECT 1 FROM inbox i WHERE i.venture = delivery.venture AND i.booking = delivery.booking
                AND i.step = delivery.step AND i.owner = delivery.owner AND i.due = delivery.due
                AND i.active = 1)""", (observed_at, *scope))
        db.execute("""INSERT INTO delivery(venture, booking, step, owner, due, detected_at)
            SELECT venture, booking, step, owner, due, ? FROM inbox
            WHERE venture = ? AND booking = ? AND active = 1
            ON CONFLICT(venture, booking, step) WHERE closed_at IS NULL DO NOTHING""",
                   (observed_at, *scope))
        db.row_factory = sqlite3.Row
        report["open_cases"] = [dict(row) for row in db.execute(
            "SELECT step, owner, due FROM inbox WHERE venture = ? AND booking = ? "
            "AND active = 1 ORDER BY step", scope)]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--at", required=True, help="rehearsal clock with UTC offset")
    parser.add_argument("--inbox", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = reconcile(json.loads(args.snapshot.read_text()), timestamp(args.at), args.inbox)
    except (AttributeError, KeyError, TypeError, ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"reconciliation failed: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
