"""Webhook receiver: X-Hub-Signature-256 over the raw body, bounds, and the disabled compose service."""
import hashlib
import hmac
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path

from automation.events import receiver, router

ROOT = Path(__file__).resolve().parents[1]
SECRET = b"s" * 32
PAYLOAD = {"action": "completed", "repository": {"full_name": "its-nix/pulse", "default_branch": "main"},
           "check_run": {"name": "verify", "head_sha": "c" * 40, "conclusion": "failure", "pull_requests": [],
                         "check_suite": {"head_branch": "main"}}}


def sign(body, secret=SECRET):
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        handler = receiver.make_handler(SECRET, router.load_config(), state_dir=Path(self.tmp.name), apply=False,
                                        path="/events/github", max_body=10_000)
        handler.log_message = lambda *args: None
        self.server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def post(self, body, event="check_run", signature=None, path="/events/github", ctype="application/json"):
        headers = {"Content-Type": ctype, "X-GitHub-Event": event}
        if signature is not False:
            headers["X-Hub-Signature-256"] = signature or sign(body)
        request = urllib.request.Request(self.url + path, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_signed_failure_on_main_is_planned_once(self):
        body = json.dumps(PAYLOAD).encode()
        status, reply = self.post(body)
        self.assertEqual((status, reply["result"], reply["mode"]), (202, "planned", "dry-run"))
        self.assertEqual([a["kind"] for a in reply["actions"]], ["kanban_card", "t3_fix_launch"])
        self.assertEqual(self.post(body)[1]["result"], "duplicate")

    def test_rejects_bad_signature_type_size_and_path(self):
        body = json.dumps(PAYLOAD).encode()
        self.assertEqual(self.post(body, signature=False)[0], 401)
        self.assertEqual(self.post(body, signature=sign(body, b"x" * 32))[0], 401)
        self.assertEqual(self.post(body, signature=sign(body + b" "))[0], 401)
        self.assertEqual(self.post(body, ctype="application/x-www-form-urlencoded")[0], 415)
        self.assertEqual(self.post(b"{" + b" " * 20_000 + b"}")[0], 413)
        self.assertEqual(self.post(body, path="/github")[0], 404)
        _status, reply = self.post(body, signature=False)
        self.assertNotIn(SECRET.decode(), json.dumps(reply))

    def test_ping_and_irrelevant_events(self):
        self.assertEqual(self.post(b"{}", event="ping"), (200, {"result": "pong"}))
        self.assertEqual(self.post(json.dumps({"repository": {"full_name": "x/y"}}).encode(), event="star")[1],
                         {"result": "ignored"})
        self.assertEqual(self.post(b"not json")[0], 422)

    def test_secret_file_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secret"
            path.write_bytes(SECRET + b"\n")
            self.assertEqual(receiver.read_secret(str(path)), SECRET)
            path.write_bytes(b"short\n")
            with self.assertRaises(SystemExit):
                receiver.read_secret(str(path))
            with self.assertRaises(SystemExit):
                receiver.read_secret(str(Path(tmp) / "missing"))
            with self.assertRaises(SystemExit):
                receiver.read_secret(None)

    def test_apply_mode_only_spools_and_never_runs_hermes(self):
        handler = receiver.make_handler(SECRET, router.load_config(), state_dir=Path(self.tmp.name), apply=True,
                                        path="/events/github", max_body=10_000, spool=Path(self.tmp.name) / "q")
        handler.log_message = lambda *args: None
        self.server.RequestHandlerClass = handler
        body = json.dumps(PAYLOAD).encode()
        self.assertEqual(self.post(body)[1]["result"], "queued")
        self.assertEqual(self.post(body)[1]["result"], "already queued")
        self.assertEqual(len(list((Path(self.tmp.name) / "q").glob("*.json"))), 1)

    def test_compose_splits_tunnel_facing_receiver_from_networkless_applier(self):
        compose = (ROOT / "deploy/events/compose.yaml").read_text()
        receiver_part, _, applier_part = compose.partition("  event-applier:")
        self.assertIn("profiles: [events]", receiver_part)
        self.assertIn("- 127.0.0.1:18650:18650", receiver_part)
        self.assertIn("NIX_EVENTS_MODE: ${NIX_EVENTS_MODE:-dry-run}", receiver_part)
        self.assertNotIn("first}/hermes", receiver_part)  # no Hermes state or credentials
        self.assertNotIn("/opt/data", receiver_part)
        self.assertIn("first}/hermes", applier_part)
        self.assertNotIn("network_mode: host", compose)
        self.assertIn("profiles: [events-apply]", applier_part)
        self.assertIn("network_mode: none", applier_part)
        self.assertIn("image: ${HERMES_IMAGE:?", compose)
        self.assertNotIn("deploy/events", (ROOT / "scripts/deploy-os.py").read_text())
        self.assertNotIn("event-router", (ROOT / "deploy/compose.yaml").read_text())


if __name__ == "__main__":
    unittest.main()
