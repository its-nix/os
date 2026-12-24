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

    def test_recall_looks_in_the_brain(self):
        self.assertIn("brain search", step(2))
        self.assertIn("venture-memory", step(2))

    def test_secrets_are_never_kept(self):
        self.assertIn("Never retain secrets, personal data or customer details", step(9))


if __name__ == "__main__":
    unittest.main()
