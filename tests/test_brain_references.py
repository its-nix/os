"""The company brain was renamed from its-nix/knowledgebase to its-nix/brain on 2026-12-19."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
OLD = "its-nix/knowledgebase"
# deploy/versions.json is hashed by native_inputs(), so changing its pin makes every deploy refuse until an
# operator records the new hashes on the host. GitHub redirects the old name, so the pin keeps working.
# plan.md records the rename itself.
ALLOWED = {"deploy/versions.json", "docs/refactor/plan.md"}


def tracked():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [name for name in out.splitlines() if (ROOT / name).is_file()]


class BrainReferenceTests(unittest.TestCase):
    def test_old_repository_name_only_where_it_is_allowed(self):
        found = set()
        for name in tracked():
            try:
                text = (ROOT / name).read_text()
            except UnicodeDecodeError:
                continue
            if OLD in text:
                found.add(name)
        self.assertEqual(found - {"tests/test_brain_references.py"}, ALLOWED)

    def test_the_old_skills_are_retired(self):
        for name in ("nix-knowledge", "nix-document-design"):
            self.assertFalse((ROOT / "skills" / name).exists(), name)

    def test_venture_documents_name_the_brain(self):
        for name in ("docs/refactor/venture-kb.md", "templates/venture-kb/README.md"):
            text = (ROOT / name).read_text().lower()
            self.assertNotIn("knowledgebase", text, name)
            self.assertIn("its-nix/brain", text, name)


if __name__ == "__main__":
    unittest.main()
