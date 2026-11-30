"""JSON contracts between the control plane and sources that are still being built.

The event router (automation/events) and the session/outcome ledger (automation/ledger)
are sibling work that had not merged when this was written. Their adapters accept only
the shapes below; anything else makes that section "unavailable" with a contract reason,
never a crash. The fixtures in tests/fixtures/control/ are the reference examples.

Event-router queue (`python3 -m automation.events queue --json` or a JSON file):
    {"schema_version": 1,
     "generated_at": "<ISO 8601>",
     "queue": [{"id": "<str>", "source": "<str>", "kind": "<str>",
                "status": "pending" | "routed" | "failed" | "dead_letter",
                "received_at": "<ISO 8601>",
                "title": "<str, optional>", "target": "<str, optional>"}]}

Ledger report (`python3 -m automation.ledger report --json` or a JSON file):
    {"schema_version": 1,
     "generated_at": "<ISO 8601>",
     "sessions": [{"id": "<str>", "state": "running" | "succeeded" | "failed" | "abandoned",
                   "started_at": "<ISO 8601>", "title": "<str, optional>",
                   "builder": "<str, optional>", "ended_at": "<ISO 8601, optional>",
                   "pr": {"repo": "<owner/name>", "number": <int>} (optional),
                   "outcome": "<str, optional>"}]}
"""
from __future__ import annotations

EVENT_QUEUE_VERSION = 1
EVENT_STATUSES = ('pending', 'routed', 'failed', 'dead_letter')
LEDGER_VERSION = 1
SESSION_STATES = ('running', 'succeeded', 'failed', 'abandoned')


class ContractError(ValueError):
    """The payload does not match the agreed contract."""


def _rows(raw, version, key):
    if not isinstance(raw, dict):
        raise ContractError('not an object')
    if raw.get('schema_version') != version:
        raise ContractError('unsupported schema_version')
    rows = raw.get(key)
    if not isinstance(rows, list):
        raise ContractError(f'missing {key} list')
    return rows


def _require(row, fields):
    if not isinstance(row, dict) or any(not isinstance(row.get(f), str) or not row[f] for f in fields):
        raise ContractError('row is missing a required string field')


def validate_event_queue(raw):
    """Return the queue rows, or raise ContractError."""
    rows = _rows(raw, EVENT_QUEUE_VERSION, 'queue')
    for row in rows:
        _require(row, ('id', 'source', 'kind', 'status', 'received_at'))
        if row['status'] not in EVENT_STATUSES:
            raise ContractError('unknown event status')
    return rows


def validate_ledger_report(raw):
    """Return the session rows, or raise ContractError."""
    rows = _rows(raw, LEDGER_VERSION, 'sessions')
    for row in rows:
        _require(row, ('id', 'state', 'started_at'))
        if row['state'] not in SESSION_STATES:
            raise ContractError('unknown session state')
        pr = row.get('pr')
        if pr is not None and (not isinstance(pr, dict) or not isinstance(pr.get('repo'), str)
                               or type(pr.get('number')) is not int):
            raise ContractError('invalid pr reference')
    return rows
