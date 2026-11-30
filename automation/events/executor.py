#!/usr/bin/env python3
"""Thin I/O executor for event_router plans. Dry-run by default.

  executor.py --source health|deploy|watchdog|github [--github-event NAME] [--apply] < event.json

Dry-run records dedupe and rate-limit state in <state>/dry-run and performs no Kanban write and
no outbox write, so a replay shows the same dedupe a live run would. --apply additionally requires
`event_router.activation == "enabled"` in the routes file; otherwise it is refused.

Apply order (crash-safe): Kanban create with a stable --idempotency-key (a replay returns the same
card), then the T3 fix-launch request written exclusively as t3-launch-requests/<venture>/<card>.json,
then the ledger. A failed create records nothing, so a later replay retries it. A launch counts
against the daily cap only when its request file is new, so a replay onto an existing card (for
example after the dedupe window) neither re-launches nor consumes the cap.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from automation.events import router  # noqa: E402

MAX_INPUT = 1_000_000
DEFAULT_STATE = Path(os.environ.get("NIX_EVENTS_STATE_DIR", "/opt/data/events"))
KANBAN_TIMEOUT = 60


class StateStore:
    """Ledger of seen event keys and per-repository daily launch counts, under an exclusive lock."""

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
            return {"seen": {}, "launches": {}}
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise router.Refusal("event ledger is unreadable; inspect it, never delete it blindly") from exc
        if not isinstance(state, dict) or not isinstance(state.get("seen"), dict) \
                or not isinstance(state.get("launches"), dict):
            raise router.Refusal("event ledger has an unexpected shape")
        return state

    def save(self, state: dict, now: datetime, window_hours: int) -> None:
        horizon = now - timedelta(hours=window_hours)
        state["seen"] = {k: v for k, v in state["seen"].items()
                         if (router._parse(v) or now) >= horizon}
        week = (now - timedelta(days=7)).date().isoformat()
        state["launches"] = {repo: {d: n for d, n in days.items() if d >= week}
                             for repo, days in state["launches"].items()}
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".ledger-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(state, handle, indent=1, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.directory / "ledger.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _record(state: dict, receipt: dict, now: datetime) -> None:
    state["seen"][receipt["event_key"]] = now.isoformat()
    for action in receipt["actions"]:
        if action["kind"] == "t3_fix_launch" and action.get("launch_request") != "existing":
            days = state["launches"].setdefault(action["repository"], {})
            days[action["day"]] = days.get(action["day"], 0) + 1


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


def write_launch_request(outbox: Path, action: dict, card: str) -> tuple[Path, bool]:
    """Write the card's fix-launch request once (O_EXCL); return (path, created).

    The Lead launches it through t3-delegate from the card, which carries the same brief."""
    directory = outbox / action["venture"]
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / f"{card}.json"
    request = {
        "schema": "nix.t3-fix-launch-request/v1", "request_key": action["request_key"],
        "venture": action["venture"], "board": action["board"], "card": card,
        "repository": action["repository"], "suggested_branch": action["branch"],
        "title": f"{card}: {action['title_suffix']}", "draft_pr_required": True,
        "launch_guard_begin": ["python3", "scripts/launch_guard.py", "begin", "--venture", action["venture"],
                               "--card", card, "--project", "<T3 projectId for the repository>",
                               "--branch", action["branch"]],
        "brief": action["brief"],
    }
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path, False
    with os.fdopen(fd, "w") as handle:
        json.dump(request, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return path, True


def execute(event: router.Event, config: dict, *, state_dir: Path = DEFAULT_STATE, apply: bool = False,
            now: datetime | None = None, runner=subprocess.run) -> dict:
    """Plan one event against persisted state and, with apply, perform it. Returns a receipt."""
    now = now or datetime.now(timezone.utc)
    if apply and config.get("activation") != "enabled":
        raise router.Refusal("event_router activation is disabled; refusing --apply")
    store = StateStore(Path(state_dir) / ("apply" if apply else "dry-run"))
    with store.locked():
        state = store.load()
        receipt = router.plan(event, config, state, now)
        receipt["mode"] = "apply" if apply else "dry-run"
        if receipt["result"] != "planned":
            return receipt
        if apply:
            card = create_card(receipt["actions"][0], runner)
            receipt["card"] = card
            for action in receipt["actions"][1:]:
                path, created = write_launch_request(Path(state_dir) / "t3-launch-requests", action, card)
                action["request_file"] = f"{action['venture']}/{path.name}"
                action["launch_request"] = "new" if created else "existing"
        _record(state, receipt, now)
        store.save(state, now, config["dedupe_window_hours"])
    return receipt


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
    return {k: v for k, v in receipt.items() if k != "actions"} | {
        "actions": [{k: v for k, v in a.items() if k in {"kind", "board", "repository", "request_file", "launch_request",
                                                         "idempotency_key", "request_key"}}
                    for a in receipt.get("actions", [])]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", choices=("github", "health", "deploy", "watchdog"), required=True)
    parser.add_argument("--github-event", help="X-GitHub-Event name when --source github")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--apply", action="store_true", help="perform the plan (needs activation enabled)")
    parser.add_argument("--show-plan", action="store_true", help="print card bodies and briefs too")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read(MAX_INPUT + 1)
        if len(raw.encode("utf-8")) > MAX_INPUT:
            raise router.Refusal("input exceeded safety bound")
        config = router.load_config()
        events = normalize(args.source, json.loads(raw), config, args.github_event)
        receipts = [execute(e, config, state_dir=args.state_dir, apply=args.apply) for e in events]
        print(json.dumps(receipts if args.show_plan else [summary(r) for r in receipts], indent=2))
        return 0
    except (router.Refusal, ValueError, TypeError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"result": "refused", "reason": str(exc)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
