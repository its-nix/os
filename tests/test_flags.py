import json
import socket
import tempfile
import threading
import unittest
from datetime import datetime, UTC
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from scripts import flags

FEATURES = "/api/admin/projects/default/features"
FLAG = FEATURES + "/checkout"
LOOKUP = FEATURES + "?namePrefix=checkout"
PROD = FLAG + "/environments/production"
EVENTS = "/api/admin/search/events?feature=IS%3Acheckout&project=IS%3Adefault&limit=1"
METRICS = "/api/admin/client-metrics/features/checkout/raw"
NOW = datetime(2026, 11, 30, tzinfo=UTC)


def feature(expiry="2026-12-20", enabled=False):
    return {
        "name": "checkout", "createdAt": "2026-11-29T00:00:00Z",
        "tags": [
            {"type": "owner", "value": "engineering"},
            {"type": "venture", "value": "demo"},
            {"type": "expiry", "value": expiry},
        ],
        "environments": [{"name": "production", "enabled": enabled}],
    }


class FlagsTest(unittest.TestCase):
    def setUp(self):
        self.responses = []
        self.calls = []
        test = self

        class FakeUnleash(BaseHTTPRequestHandler):
            def respond(self):
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else None
                test.calls.append((self.command, self.path, body, self.headers.get("Authorization")))
                if not test.responses:
                    self.send_error(500)
                    return
                status, payload = test.responses.pop(0)
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/unexpected")
                self.end_headers()
                if payload is not None:
                    self.wfile.write(json.dumps(payload).encode())

            do_GET = do_POST = do_DELETE = respond

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), FakeUnleash)
        worker = threading.Thread(target=self.http.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.http.shutdown)
        self.policy = flags.Policy(
            flags.Unleash(f"http://127.0.0.1:{self.http.server_port}", "test-only"),
            lambda: {"staff-1", "staff-2"}, lambda: NOW,
        )

    def paths(self):
        return [(method, path) for method, path, _, _ in self.calls]

    def test_create_uses_oss_create_endpoint_without_enablement(self):
        self.responses = [(200, {"tagTypes": [{"name": "owner"}, {"name": "venture"}, {"name": "expiry"}]}),
                          (201, {}), (409, {}), (201, {}), (201, {"name": "checkout"}),
                          (200, {"features": [feature()]})]
        self.assertEqual(self.policy.create("checkout", "engineering", "demo", "2026-12-20", "experiment"),
                         feature())
        self.assertEqual(self.paths(), [
            ("GET", "/api/admin/tag-types"),
            *[("POST", "/api/admin/tags")] * 3,
            ("POST", FEATURES), ("GET", LOOKUP),
        ])
        self.assertEqual(self.calls[4][2], {
            "name": "checkout", "type": "experiment", "tags": feature()["tags"],
        })
        self.assertTrue(all(call[3] == "test-only" for call in self.calls))

    def test_enable_installs_one_internal_strategy_then_turns_on(self):
        strategy = {
            "name": "default", "title": "Nix internal users",
            "constraints": [{"contextName": "userId", "operator": "IN", "values": ["staff-1"],
                             "caseInsensitive": False, "inverted": False}],
        }
        self.responses = [(200, {"features": [feature()]}), (200, []), (201, {"id": "1"}),
                          (200, [dict(strategy, disabled=False)]), (200, None)]
        self.policy.enable("checkout", ["staff-1"])
        self.assertEqual(self.paths(), [
            ("GET", LOOKUP), ("GET", PROD + "/strategies"),
            ("POST", PROD + "/strategies"), ("GET", PROD + "/strategies"),
            ("POST", PROD + "/on"),
        ])
        self.assertEqual(self.calls[2][2], strategy)

    def test_retry_after_strategy_add_uses_existing_exact_strategy(self):
        strategy = {
            "name": "default", "title": "Nix internal users", "disabled": False,
            "constraints": [{"contextName": "userId", "operator": "IN", "values": ["staff-1"]}],
            "parameters": {}, "segments": [], "variants": [],
        }
        self.responses = [(200, {"features": [feature()]}), (200, [strategy]), (200, None),
                          (200, {"features": [feature(enabled=True)]}), (200, [strategy])]
        self.policy.enable("checkout", ["staff-1"])
        self.policy.enable("checkout", ["staff-1"])
        self.assertEqual([call for call in self.paths() if call[0] != "GET"], [("POST", PROD + "/on")])

    def test_existing_unrestricted_or_disabled_strategy_blocks_activation(self):
        for strategy in ({"name": "default", "disabled": False},
                         {"name": "default", "title": "Nix internal users", "disabled": True,
                          "constraints": [{"contextName": "userId", "operator": "IN", "values": ["staff-1"]}]}):
            with self.subTest(strategy=strategy):
                self.responses = [(200, {"features": [feature()]}), (200, [strategy])]
                with self.assertRaises(flags.Refused):
                    self.policy.enable("checkout", ["staff-1"])
        self.assertTrue(all(method == "GET" for method, _ in self.paths()))

    def test_failed_strategy_readback_prevents_activation(self):
        self.responses = [(200, {"features": [feature()]}), (200, []), (201, {"id": "1"}), (200, [])]
        with self.assertRaises(flags.Refused):
            self.policy.enable("checkout", ["staff-1"])
        self.assertNotIn(("POST", PROD + "/on"), self.paths())

    def test_external_rollouts_only_produce_founder_request(self):
        ids = []
        for options in ({"all_users": True}, {"rollout": 25}, {"users": ["customer-1"]}):
            self.responses = [(200, {"features": [feature()]})]
            with self.assertRaisesRegex(flags.Refused, "founder-approval") as error:
                self.policy.enable("checkout", **options)
            request = error.exception.request
            self.assertEqual(set(request), {
                "action_id", "venture", "target", "effect", "preview", "cost", "expires", "executor",
            })
            self.assertEqual(request["venture"], "demo")
            self.assertEqual(request["executor"], "founder")
            self.assertIn("production", request["preview"])
            ids.append(request["action_id"])
        self.responses = [(200, {"features": [feature()]})]
        with self.assertRaises(flags.Refused) as error:
            self.policy.enable("checkout", rollout=25)
        self.assertEqual(error.exception.request["action_id"], ids[1])
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(self.paths(), [("GET", LOOKUP)] * 4)

    def test_metrics_reads_actual_hourly_evaluations(self):
        counts = {"version": 1, "maturity": "stable", "data": [
            {"environment": "production", "timestamp": "2026-11-29T20:00:00Z", "yes": 3, "no": 8}
        ]}
        self.responses = [(200, {"features": [feature()]}), (200, counts)]
        self.assertEqual(self.policy.metrics("checkout"), counts)
        self.assertEqual(self.paths(), [("GET", LOOKUP), ("GET", METRICS)])

    def test_stale_proposals_use_latest_change_and_can_archive_disabled_flag(self):
        overdue = feature("2026-11-28")
        events = {"events": [{"createdAt": "2026-11-29T12:00:00Z"}], "total": 1}
        self.responses = [(200, {"features": [overdue]}), (200, events),
                          (200, {"features": [overdue]}), (200, events), (202, None)]
        proposal, = self.policy.stale(30)
        self.assertEqual(proposal["board"], "demo")
        self.assertIn("expiry", proposal["body"])
        self.assertIn("checkout", proposal["title"])
        self.policy.archive("checkout", 30)
        self.assertEqual(self.paths(), [
            ("GET", FEATURES), ("GET", EVENTS), ("GET", LOOKUP), ("GET", EVENTS), ("DELETE", FLAG),
        ])

    def test_archive_refuses_fresh_or_externally_enabled_flags(self):
        cases = [(feature(), {"events": []}),
                 (feature("2026-11-28", enabled=True), {"events": []}, []),
                 (feature("2026-11-28", enabled=True), {"events": []},
                  [flags.internal_strategy({"internal-1"})])]
        for item, events, *strategies in cases:
            self.responses = [(200, {"features": [item]}), (200, events)] + [(200, s) for s in strategies]
            with self.assertRaises(flags.Refused):
                self.policy.archive("checkout", 30)
        self.assertTrue(all(method == "GET" for method, _ in self.paths()))

    def test_stale_detector_has_no_io_and_respects_cutoff_and_archived(self):
        snapshot = {**feature(), "lastChangedAt": "2026-10-31T00:00:00Z"}
        old, = flags.stale_proposals([snapshot], NOW, 30)
        self.assertIn("unchanged", old["body"])
        newer = {**snapshot, "lastChangedAt": "2026-10-31T00:00:01Z"}
        self.assertEqual(flags.stale_proposals([newer, {**snapshot, "archived": True}], NOW, 30), [])

    def test_unleash_redirects_are_refused(self):
        self.responses = [(302, None)]
        with self.assertRaises(flags.Refused):
            self.policy.list()
        self.assertEqual(self.paths(), [("GET", FEATURES)])

    def test_socket_dispatch_has_no_raw_admin_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "flags.sock"
            with flags.policy_server(path, self.policy) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    with socket.socket(socket.AF_UNIX) as client:
                        client.connect(str(path))
                        client.sendall(b'{"command":"request","method":"DELETE"}\n')
                        response = json.loads(client.makefile("rb").readline())
                    self.assertIn("error", response)
                    self.assertEqual(self.calls, [])
                    self.responses = [(200, {"features": [feature()]})]
                    self.assertEqual(flags.call_policy(path, {"command": "list"}), {"result": [feature()]})
                finally:
                    server.shutdown()
                    worker.join()
