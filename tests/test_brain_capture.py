from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL = (ROOT / ".agents/skills/nix-master/SKILL.md").read_text()


def step(number):
    return re.search(rf"(?m)^{number}\. (.+)$", SKILL).group(1)


class BrainCaptureTests(unittest.TestCase):
    def test_final_step_asks_the_capture_question(self):
        text = step(9)
        self.assertIn("Did this produce anything another venture could use", text)
        self.assertIn("brain add", text)

    def test_venture_memory_stays_and_company_memory_goes(self):
        self.assertIn("venture-memory", step(9))
        self.assertNotIn("company-memory", SKILL)

    def test_setup_docs_no_longer_create_the_company_memory_setting(self):
        # Removed from production on 2026-12-23. The T3 setup doc may name it only in the restore bullet (the removal note lives
        # in the Hindsight README), and the inventory may name it only to say it must be absent after a restore.
        setup = (ROOT / "deploy/t3/README.md").read_text()
        # The only mention is the restore bullet's instruction to delete a stale entry.
        self.assertEqual(setup.count("company-memory"), 1)
        self.assertRegex(setup, r"Also before `compose up`, delete any `company-memory` entry from the restored")
        self.assertNotIn("/mcp/company/", setup)
        inventory = (ROOT / "deploy/hetzner/inventory.json").read_text()
        self.assertNotIn("/mcp/company/", inventory)
        self.assertIn("has no `company-memory` key", inventory)
        # Exactly two mentions: the delete-before-start instruction and the absence check. A third could tell an operator to enable it.
        self.assertEqual(inventory.count("company-memory"), 2)
        self.assertIn("before T3 first starts, delete that one key from the restored file and keep the rest", inventory)
        for name in ("docs/DOCKERHUB-RECOVERY.md", "docs/runbooks/HETZNER-CUTOVER.md"):
            doc = (ROOT / name).read_text()
            self.assertRegex(doc, r"(?s)delete that one entry.{0,40}keep every other setting|delete the `company-memory` entry under `mcpServers`", name)
            self.assertIn("company-memory", doc, name)
        self.assertNotIn("recall from the company bank", inventory.lower())

    def test_recall_looks_in_the_brain(self):
        self.assertIn("brain search", step(2))
        self.assertIn("venture-memory", step(2))

    def test_secrets_are_never_kept(self):
        self.assertIn("Never retain secrets, personal data or customer details", step(9))


if __name__ == "__main__":
    unittest.main()
