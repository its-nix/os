#!/usr/bin/env python3
"""Small GitHub webhook receiver for the event router. Ships disabled.

Environment:
  NIX_EVENTS_WEBHOOK_SECRET_FILE  file holding the webhook secret (required; one trailing newline is
                                  stripped; the value is never logged or echoed)
  NIX_EVENTS_MODE                 dry-run (default): plan against the receiver's own dry-run ledger.
                                  apply: spool verified events for the network-less applier
                                  (`executor.py drain --apply`); needs event_router.activation ==
                                  "enabled" in the routes file.
  NIX_EVENTS_STATE_DIR            the receiver's own state (default /var/lib/nix-events)
  NIX_EVENTS_SPOOL_DIR            spool shared with the applier (default <state>/spool)

The receiver never holds Hermes state or credentials; it cannot write Kanban itself.
  NIX_EVENTS_BIND / NIX_EVENTS_PORT   listen address (default 127.0.0.1 and the routes file port)

Only POSTs to the configured path with a valid X-Hub-Signature-256 over the raw body are routed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from automation.events import executor, router  # noqa: E402

DEFAULT_MAX_BODY = 1_000_000


def read_secret(path: str | None) -> bytes:
    if not path:
        raise SystemExit("NIX_EVENTS_WEBHOOK_SECRET_FILE is not set; refusing to start")
    try:
        secret = Path(path).read_bytes()
    except OSError:
        raise SystemExit("webhook secret file is unreadable; refusing to start") from None
    if secret.endswith(b"\n"):
        secret = secret[:-1]
    if len(secret) < 16:
        raise SystemExit("webhook secret is missing or shorter than 16 bytes; refusing to start")
    return secret


def valid_signature(secret: bytes, body: bytes, header: str | None) -> bool:
    if not isinstance(header, str) or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode("ascii"), header.strip().encode("ascii", "replace"))


def precheck(headers, length_header: str | None, max_body: int) -> tuple[int, str] | None:
    """Reject before reading the body: length, size and content type."""
    try:
        length = int(length_header or "")
    except ValueError:
        return 411, "length required"
    if length < 0 or length > max_body:
        return 413, "payload too large"
    if (headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
        return 415, "application/json required"
    return None


def dispatch(name: str, body: bytes, config: dict, *, state_dir: Path, apply: bool, spool: Path) -> tuple[int, dict]:
    """Route one signature-verified delivery: dry-run plan, or spool for the applier in apply mode."""
    if name == "ping":
        return 200, {"result": "pong"}
    try:
        event = router.from_github(name, json.loads(body), config)
        if event is None:
            return 202, {"result": "ignored"}
        if apply:
            fresh = executor.enqueue(event, spool)
            return 202, {"result": "queued" if fresh else "already queued", "event_key": event.event_key}
        return 202, executor.summary(executor.execute(event, config, state_dir=state_dir, apply=False))
    except (router.Refusal, ValueError, TypeError) as exc:
        return 422, {"error": str(exc)[:200]}
    except (OSError, RuntimeError) as exc:  # nothing was recorded; redeliver by hand from the webhook settings
        sys.stderr.write(f"event-router execution failed: {type(exc).__name__}\n")
        return 500, {"error": "execution failed"}


def make_handler(secret: bytes, config: dict, *, state_dir: Path, apply: bool, path: str, max_body: int,
                 spool: Path | None = None):
    spool = spool or Path(state_dir) / "spool"

    class Handler(BaseHTTPRequestHandler):
        server_version = "nix-event-router"
        sys_version = ""
        timeout = 10  # a slow client cannot hold the single-threaded server

        def _reply(self, code: int, payload: dict) -> None:
            data = json.dumps(payload, separators=(",", ":")).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):  # request line and status only; never headers or bodies
            sys.stderr.write("event-router " + (fmt % args) + "\n")

        def do_GET(self):
            self._reply(200 if self.path == "/healthz" else 404, {"ok": self.path == "/healthz"})

        def do_POST(self):
            if self.path != path:
                return self._reply(404, {"error": "not found"})
            rejected = precheck(self.headers, self.headers.get("Content-Length"), max_body)
            if rejected:
                return self._reply(rejected[0], {"error": rejected[1]})
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if not valid_signature(secret, body, self.headers.get("X-Hub-Signature-256")):
                return self._reply(401, {"error": "invalid signature"})
            code, reply = dispatch(self.headers.get("X-GitHub-Event", ""), body, config, state_dir=state_dir,
                                   apply=apply, spool=spool)
            return self._reply(code, reply)

    return Handler


def main() -> int:
    config = router.load_config()
    secret = read_secret(os.environ.get("NIX_EVENTS_WEBHOOK_SECRET_FILE"))
    mode = os.environ.get("NIX_EVENTS_MODE", "dry-run")
    if mode not in {"dry-run", "apply"}:
        raise SystemExit("NIX_EVENTS_MODE must be dry-run or apply")
    if mode == "apply" and config["activation"] != "enabled":
        raise SystemExit("NIX_EVENTS_MODE=apply but event_router.activation is disabled; refusing to start")
    receiver = config["receiver"]
    path = receiver.get("path", "/events/github")
    port = int(os.environ.get("NIX_EVENTS_PORT") or receiver.get("port", 18650))
    bind = os.environ.get("NIX_EVENTS_BIND", "127.0.0.1")
    spool = Path(os.environ.get("NIX_EVENTS_SPOOL_DIR") or executor.DEFAULT_STATE / "spool")
    handler = make_handler(secret, config, state_dir=executor.DEFAULT_STATE, apply=mode == "apply", path=path,
                           max_body=int(receiver.get("max_body_bytes", DEFAULT_MAX_BODY)), spool=spool)
    server = HTTPServer((bind, port), handler)
    sys.stderr.write(f"event-router listening on {bind}:{port}{path} mode={mode}\n")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
