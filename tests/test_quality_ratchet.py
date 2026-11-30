import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import quality_ratchet


class QualityRatchetTests(unittest.TestCase):
    def setUp(self):
        worktree = tempfile.TemporaryDirectory()
        self.addCleanup(worktree.cleanup)
        self.root = Path(worktree.name)
        self.baseline = self.root / "quality/baseline.json"
        self.baseline.parent.mkdir()
        self.baseline.write_text('{"old.py": {"F401": 2, "SIM105": 1}}\n', encoding="utf-8")

    def run_gate(self, counts, *args):
        output = io.StringIO()
        with patch.object(quality_ratchet, "collect_counts", return_value=counts), redirect_stdout(output):
            result = quality_ratchet.main(args, root=self.root)
        return result, output.getvalue()

    def test_increasing_one_rule_fails_even_if_total_drops(self):
        result, output = self.run_gate({"old.py": {"SIM105": 2}})
        self.assertEqual(result, 1)
        self.assertIn("old.py SIM105: 1 -> 2", output)

    def test_decrease_passes_and_prints_tighter_baseline(self):
        counts = {"old.py": {"F401": 1}}
        original = self.baseline.read_text(encoding="utf-8")
        result, output = self.run_gate(counts)
        self.assertEqual(result, 0)
        self.assertIn("--update", output)
        self.assertIn(json.dumps(counts, indent=2), output)
        self.assertEqual(self.baseline.read_text(encoding="utf-8"), original)

    def test_new_file_with_violations_fails(self):
        result, output = self.run_gate({"new.py": {"F401": 1}})
        self.assertEqual(result, 1)
        self.assertIn("new.py F401: 0 -> 1", output)

    def test_update_persists_reductions(self):
        result, _ = self.run_gate({}, "--update")
        self.assertEqual(result, 0)
        self.assertEqual(self.baseline.read_text(encoding="utf-8"), "{}\n")

    def test_update_cannot_bank_regressions(self):
        original = self.baseline.read_text(encoding="utf-8")
        result, _ = self.run_gate({"new.py": {"F401": 1}}, "--update")
        self.assertEqual(result, 1)
        self.assertEqual(self.baseline.read_text(encoding="utf-8"), original)

    def test_inflated_committed_baseline_fails_against_pr_base(self):
        with patch.object(quality_ratchet, "read_base_baseline", return_value={"old.py": {"F401": 1, "SIM105": 1}}):
            result, output = self.run_gate({"old.py": {"F401": 2, "SIM105": 1}}, "--base-sha", "a" * 40)
        self.assertEqual(result, 1)
        self.assertIn("old.py F401: 1 -> 2", output)

    def test_update_creates_initial_baseline(self):
        self.baseline.unlink()
        result, _ = self.run_gate({"old.py": {"F401": 1}}, "--update")
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(self.baseline.read_text(encoding="utf-8")), {"old.py": {"F401": 1}})
