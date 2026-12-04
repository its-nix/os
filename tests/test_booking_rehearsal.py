import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from automation.bookings.reconcile import reconcile, timestamp


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/bookings/paid.json"


class BookingRehearsal(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.inbox = Path(temp.name) / "inbox.sqlite"
        self.booking = json.loads(FIXTURE.read_text())

    def check(self, at="2026-12-04T10:00:00Z"):
        return reconcile(self.booking, timestamp(at), self.inbox)

    def test_paid_assignment_delivery_and_repeat_booking(self):
        self.booking["receipts"].append(dict(self.booking["receipts"][0]))
        report = self.check("2026-12-04T09:59:59Z")
        self.assertEqual(report["net_minor"], 12000)
        self.assertEqual(report["open_cases"], [])
        self.assertEqual(list(report["obligations"]), ["assign"])
        self.booking.update(state="assigned", assignee="tutor-2")
        self.assertEqual(self.check()["obligations"]["deliver"]["owner"], "tutor-2")
        self.booking.update(state="delivered", delivery_evidence="attendance/001")
        report = self.check()
        self.assertEqual(report["obligations"], {})
        self.assertEqual(report["delivery_evidence"], "attendance/001")
        self.booking.update(booking="lesson-002", state="booked", receipts=[])
        self.assertEqual(set(self.check()["obligations"]), {"collect", "assign"})

    def test_missed_event_offline_founder_and_process_restart(self):
        cmd = [sys.executable, str(ROOT / "automation/bookings/reconcile.py"), str(FIXTURE),
               "--inbox", str(self.inbox), "--at", "2026-12-04T10:00:00Z"]
        for _ in range(2):
            cases = json.loads(subprocess.check_output(cmd))["open_cases"]
            self.assertEqual([(c["step"], c["owner"]) for c in cases], [("assign", "duty-coordinator")])
        self.booking["venture"] = "second-venture"
        self.check()
        self.booking.update(state="assigned", assignee="tutor")
        self.check()
        with sqlite3.connect(self.inbox) as db:
            rows = db.execute("SELECT venture, active FROM inbox ORDER BY venture").fetchall()
        self.assertEqual(rows, [("demo-tutoring", 1), ("second-venture", 0)])

    def test_cancellation_and_partial_then_full_refund(self):
        self.booking["state"] = "cancelled"
        receipt = dict(transaction="refund-1", currency="ILS", kind="refund", amount_minor=4000)
        self.booking["receipts"].extend([receipt, receipt])
        report = self.check("2026-12-05T12:00:00Z")
        self.assertEqual(report["net_minor"], 8000)
        self.assertEqual([c["step"] for c in report["open_cases"]], ["refund"])
        self.booking["receipts"].append(dict(receipt, transaction="refund-2", amount_minor=8000))
        report = self.check("2026-12-05T12:01:00Z")
        self.assertEqual((report["net_minor"], report["obligations"], report["open_cases"]), (0, {}, []))

    def test_invalid_evidence_cannot_clear_open_case(self):
        self.check()
        self.booking["receipts"].append(dict(self.booking["receipts"][0], amount_minor=1))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.check()
        with sqlite3.connect(self.inbox) as db:
            self.assertEqual(db.execute("SELECT active FROM inbox").fetchall(), [(1,)])
