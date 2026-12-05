#!/usr/bin/env python3
"""Thin I/O executor for event_router plans. Dry-run by default.

  executor.py plan  --source health|deploy|watchdog|github [--github-event NAME] [--apply] < event.json
  executor.py drain --spool DIR [--apply] [--watch SECONDS]

Dry-run records dedupe and rate-limit state in <state>/dry-run and performs no Kanban write and
no request write, so a replay shows the same dedupe a live run would. --apply additionally requires
`event_router.activation == "enabled"` in the routes file; otherwise it is refused.

The webhook receiver never holds Hermes state. In apply mode it only spools verified, normalized
events; `drain` (the network-less applier, which holds Hermes state) applies them.

Apply order (crash-safe): Kanban create with a stable --idempotency-key (a replay returns the same
card); then the T3 fix-launch request published atomically (temp file, fsync, hard link) as
t3-launch-requests/<venture>/<card>.json; then the ledger. A failed create records nothing, so a
replay retries it. The daily cap is charged once per request record: a retry after a crash charges
a record that is not yet charged, and a recurrence onto the same open card charges nothing.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from automation.events import router  # noqa: E402

MAX_INPUT = 1_000_000
DEFAULT_STATE = Path(os.environ.get("NIX_EVENTS_STATE_DIR", "/var/lib/nix-events"))
KANBAN_TIMEOUT = 60
CHARGE_RETENTION_DAYS = 30


def _atomic_json(directory: Path, name: str, data: dict, *, exclusive: bool) -> bool:
    """Write complete JSON under `name`. exclusive=True publishes only if absent (False if it existed)."""
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, indent=1, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if not exclusive:
            os.replace(tmp, directory / name)
            return True
        try:
            os.link(tmp, directory / name)  # atomic, fails if the name exists; never a partial file
        except FileExistsError:
            return False
        return True
    finally:
        Path(tmp).unlink(missing_ok=True)


class StateStore:
    """Ledger of seen event keys and charged launch requests, under an exclusive lock."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    @contextmanager
    def locked(self):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.directory / ".lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def load(self) -> dict:
        path = self.directory / "ledger.json"
        if not path.exists():
            return {"seen": {}, "charged": {}, "launches": {}}
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise router.Refusal("event ledger is unreadable; inspect it, never delete it blindly") from exc
        if not isinstance(state, dict) or not all(isinstance(state.get(k), dict) for k in ("seen", "charged")):
            raise router.Refusal("event ledger has an unexpected shape")
        state["launches"] = launch_counts(state["charged"])
        return state

    def save(self, state: dict, now: datetime, window_hours: int) -> None:
        horizon = now - timedelta(hours=window_hours)
        keep = (now - timedelta(days=CHARGE_RETENTION_DAYS)).date().isoformat()
        state["seen"] = {k: v for k, v in state["seen"].items() if (router._parse(v) or now) >= horizon}
        state["charged"] = {k: v for k, v in state["charged"].items() if v.get("day", "") >= keep}
        state["launches"] = launch_counts(state["charged"])
        _atomic_json(self.directory, "ledger.json", state, exclusive=False)


def launch_counts(charged: dict) -> dict:
    """Per-repository per-day launch counts, derived from charged request records."""
    counts: dict = {}
    for record in charged.values():
        if isinstance(record, dict) and isinstance(record.get("repository"), str):
            days = counts.setdefault(record["repository"], {})
            days[record.get("day", "")] = days.get(record.get("day", ""), 0) + 1
    return counts


def create_card(action: dict, runner=subprocess.run) -> str:
    """Run `hermes kanban create` with the body on stdin; return the card id."""
    proc = runner(action["argv"], input=action["body"], text=True, capture_output=True,
                  timeout=KANBAN_TIMEOUT, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"kanban create exited {proc.returncode}")
    try:
        card = json.loads(proc.stdout).get("id")
    except (ValueError, AttributeError) as exc:
        raise RuntimeError("kanban create returned no JSON task") from exc
    if not isinstance(card, str) or not router.IDENT.fullmatch(card):
        raise RuntimeError("kanban create returned an invalid task id")
    return card


def write_launch_request(outbox: Path, action: dict, card: str) -> tuple[str, bool]:
    """Publish the card's fix-launch request once; return (relative name, newly published)."""
    directory = outbox / action["venture"]
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    request = {
        "schema": "nix.t3-fix-launch-request/v1", "request_key": action["request_key"],
        "venture": action["venture"], "board": action["board"], "card": card,
        "repository": action["repository"], "suggested_branch": action["branch"],
        "title": f"{card}: {action['title_suffix']}", "draft_pr_required": True,
        "launch_guard_begin": ["python3", "scripts/launch_guard.py", "begin", "--venture", action["venture"],
                               "--card", card, "--project", "<T3 projectId for the repository>",
                               "--branch", action["branch"],
                               "--instruction-file", "<a file holding the brief below, verbatim>",
                               "--acceptance", "<each acceptance check in the brief, verbatim>", "--pattern", "direct"],
        "brief": action["brief"],
    }
    created = _atomic_json(directory, f"{card}.json", request, exclusive=True)
    return f"{action['venture']}/{card}.json", created


def recover_charge(store, outbox, state, now, window):
    """Account for a published request before planning any other event after a crash."""
    pending = store.directory / "pending-charge.json"
    if pending.exists():
        charge = json.loads(pending.read_text())
        if (outbox / charge["name"]).is_file():
            state["charged"][charge["name"]] = charge["record"]
            store.save(state, now, window)
        pending.unlink()


def publish_launch(store, outbox, action, card):
    name = f"{action['venture']}/{card}.json"
    if not (outbox / name).exists():
        record = {"repository": action["repository"], "day": action["day"]}
        _atomic_json(store.directory, "pending-charge.json", {"name": name, "record": record}, exclusive=False)
    return write_launch_request(outbox, action, card)


def execute(event: router.Event, config: dict, *, state_dir: Path = DEFAULT_STATE, apply: bool = False,
            now: datetime | None = None, runner=subprocess.run) -> dict:
    """Plan one event against persisted state and, with apply, perform it. Returns a receipt."""
    now = now or datetime.now(UTC)
    if apply and config.get("activation") != "enabled":
        raise router.Refusal("event_router activation is disabled; refusing --apply")
    store = StateStore(Path(state_dir) / ("apply" if apply else "dry-run"))
    with store.locked():
        state = store.load()
        outbox = Path(state_dir) / "t3-launch-requests"
        if apply:
            recover_charge(store, outbox, state, now, config["dedupe_window_hours"])
        receipt = router.plan(event, config, state, now)
        receipt["mode"] = "apply" if apply else "dry-run"
        if receipt["result"] != "planned":
            return receipt
        state["seen"][receipt["event_key"]] = now.isoformat()
        if apply:
            receipt["card"] = create_card(receipt["actions"][0], runner)
        for action in receipt["actions"][1:]:
            if apply:
                name, created = publish_launch(store, outbox, action, receipt["card"])
                action["request_file"] = name
                action["launch_request"] = "new" if created else "existing"
            else:
                name = f"dry-run/{action['request_key']}"
            if name not in state["charged"] and (not apply or created):
                state["charged"][name] = {"repository": action["repository"], "day": action["day"]}
                action["charged"] = True
        store.save(state, now, config["dedupe_window_hours"])
        (store.directory / "pending-charge.json").unlink(missing_ok=True)
    return receipt


def enqueue(event: router.Event, spool: Path) -> bool:
    """Spool a verified, normalized event for the applier. False if it is already spooled."""
    spool.mkdir(parents=True, exist_ok=True, mode=0o700)
    return _atomic_json(spool, f"{event.event_key}.json", router.event_to_dict(event), exclusive=True)


def drain(spool: Path, config: dict, *, state_dir: Path = DEFAULT_STATE, apply: bool = False,
          runner=subprocess.run) -> list[dict]:
    """Apply every spooled event; a file is removed only after its event executed."""
    receipts = []
    for path in sorted(Path(spool).glob("*.json")) if Path(spool).is_dir() else []:
        try:
            event = router.event_from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError) as exc:
            path.rename(path.with_suffix(".rejected"))
            receipts.append({"result": "rejected", "file": path.name, "reason": str(exc)[:200]})
            continue
        try:
            receipts.append(summary(execute(event, config, state_dir=state_dir, apply=apply, runner=runner)))
        except (router.Refusal, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            receipts.append({"result": "error", "file": path.name, "reason": str(exc)[:200]})
            continue
        path.unlink()
    return receipts


def normalize(source: str, data: object, config: dict, github_event: str | None = None) -> list[router.Event]:
    if source == "github":
        event = router.from_github(github_event or "", data, config)
        return [event] if event else []
    if source == "health":
        return [router.from_health(data, config)]
    if source == "deploy":
        return [router.from_deploy(data, config)]
    if source == "watchdog":
        return router.from_watchdog_issues(data, config)
    raise router.Refusal("unknown source")


def summary(receipt: dict) -> dict:
    """Receipt without bodies/briefs, safe for stdout and service logs."""
    keep = {"kind", "board", "repository", "request_file", "launch_request", "charged", "idempotency_key",
            "request_key"}
    return {k: v for k, v in receipt.items() if k != "actions"} | {
        "actions": [{k: v for k, v in a.items() if k in keep} for a in receipt.get("actions", [])]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    plan_cmd = sub.add_parser("plan", help="plan (and with --apply, perform) events read from stdin")
    plan_cmd.add_argument("--source", choices=("github", "health", "deploy", "watchdog"), required=True)
    plan_cmd.add_argument("--github-event", help="X-GitHub-Event name when --source github")
    plan_cmd.add_argument("--show-plan", action="store_true", help="print card bodies and briefs too")
    drain_cmd = sub.add_parser("drain", help="apply events spooled by the receiver")
    drain_cmd.add_argument("--spool", type=Path, required=True)
    drain_cmd.add_argument("--watch", type=int, default=0, help="repeat every N seconds (0: once)")
    for cmd in (plan_cmd, drain_cmd):
        cmd.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
        cmd.add_argument("--apply", action="store_true", help="perform the plan (needs activation enabled)")
    args = parser.parse_args(argv)
    try:
        code = _run(args)
    except (router.Refusal, ValueError, TypeError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"result": "refused", "reason": str(exc)}))
        return 2
    return code


def _run(args) -> int:
    config = router.load_config()
    if args.command == "drain":
        if args.apply and config["activation"] != "enabled":
            raise router.Refusal("event_router activation is disabled; refusing --apply")
        while True:
            for receipt in drain(args.spool, config, state_dir=args.state_dir, apply=args.apply):
                print(json.dumps(receipt), flush=True)
            if args.watch <= 0:
                return 0
            time.sleep(args.watch)
    raw = sys.stdin.read(MAX_INPUT + 1)
    if len(raw.encode("utf-8")) > MAX_INPUT:
        raise router.Refusal("input exceeded safety bound")
    events = normalize(args.source, json.loads(raw), config, args.github_event)
    receipts = [execute(e, config, state_dir=args.state_dir, apply=args.apply) for e in events]
    print(json.dumps(receipts if args.show_plan else [summary(r) for r in receipts], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
