"""The company brain was renamed from its-nix/knowledgebase to its-nix/brain on 2026-12-19."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
OLD = "its-nix/knowledgebase"
# Exactly these occurrences are allowed. deploy/versions.json is hashed by native_inputs(), so changing its
# pin makes every deploy refuse until an operator records the new hashes on the host; GitHub redirects the
# old name, so the pin keeps working. plan.md records the rename itself.
ALLOWED = {"deploy/versions.json": 1, "docs/refactor/plan.md": 1}
THIS = "tests/test_brain_references.py"
VENTURE_DOCS = ("docs/refactor/venture-kb.md", "templates/venture-kb/README.md")


def texts():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    for raw in out.split(b"\0"):
        if not raw:
            continue
        name = raw.decode()
        path = ROOT / name
        if name == THIS or not path.is_file():
            continue
        try:
            yield name, path.read_text()
        except UnicodeDecodeError:
            continue


class BrainReferenceTests(unittest.TestCase):
    def test_old_repository_name_only_where_it_is_allowed(self):
        found = {name: text.lower().count(OLD) for name, text in texts() if OLD in text.lower()}
        self.assertEqual(found, ALLOWED)

    def test_the_old_skills_are_retired(self):
        for name in ("nix-knowledge", "nix-document-design"):
            self.assertFalse((ROOT / "skills" / name).exists(), name)

    def test_venture_documents_route_sensitive_notes_to_brain_add(self):
        for name in VENTURE_DOCS:
            text = (ROOT / name).read_text()
            self.assertNotIn("knowledgebase", text.lower(), name)
            self.assertIn("its-nix/brain", text, name)
            self.assertIn("brain add", text, name)
            self.assertNotIn("ventures/", text, name)
            self.assertIn("everyone in the organization can read the brain", text.lower(), name)
            # The routing sentence itself: no wildcard that could swallow a "do not".
            self.assertRegex(text, r"(?i)sensitive notes(?: \([^).]*\))? go in the private company brain \(`its-nix/brain`\), added with `brain add`\.", name)
            # nix-master never retains customer details, so no venture document may list them as brain notes.
            self.assertNotIn("business client names", text.lower(), name)
            self.assertRegex(text, r"(?i)secrets, client names and customer records (?:stay )?out of it too", name)

    def test_no_instruction_points_at_the_retired_boundary_note(self):
        for name, text in texts():
            self.assertNotIn("project-kb-boundary", text, name)

    def test_the_rename_note_is_the_only_old_name_in_plan(self):
        lines = [line for line in (ROOT / "docs/refactor/plan.md").read_text().splitlines() if OLD in line.lower()]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("The company brain was renamed from `its-nix/knowledgebase`"), lines[0])

    def test_live_source_of_truth_rows_do_not_use_the_retired_route(self):
        plan = (ROOT / "docs/refactor/plan.md").read_text()
        self.assertNotIn("ventures/<name>/", plan)
        self.assertEqual(plan.count("added with `brain add`"), 2)


if __name__ == "__main__":
    unittest.main()
