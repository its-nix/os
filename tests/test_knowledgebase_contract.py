"""Static contract gates for inert candidates; not runtime/access acceptance."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENTRY = "https://github.com/its-nix/knowledgebase/blob/main/START-HERE.md"


class KnowledgebaseContractTests(unittest.TestCase):
    def text(self, path):
        return (ROOT / path).read_text()

    def test_canonical_discovery_and_on_demand_metadata(self):
        for name in ("nix-knowledge", "nix-document-design"):
            text = self.text(f"skills/{name}/SKILL.md")
            self.assertTrue(text.startswith(f"---\nname: {name}\n"))
            self.assertRegex(text, r'(?m)^description: "Use when .+"$')
            self.assertIn("license: MIT\n", text)
            for target in re.findall(r'\]\((references/[^)#]+)\)', text):
                self.assertTrue((ROOT / "skills" / name / target).is_file())
        self.assertIn(ENTRY, self.text("skills/nix-knowledge/SKILL.md"))

    def test_source_is_lifecycle_neutral_not_self_authorizing(self):
        for name in ("nix-knowledge", "nix-document-design"):
            text = self.text(f"skills/{name}/SKILL.md")
            for assertion in ("Inert first-party candidate", "not installed", "not deployed"):
                self.assertNotIn(assertion.lower(), text.lower())
            for term in ("Source availability grants no approval", "governed manifest", "authenticated approval receipt", "live inventory", "does not self-authorize"):
                self.assertIn(term, text)

    def test_original_packages_have_exact_scoped_mit_grants(self):
        grant = """MIT License

Copyright (c) 2026 Nix

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
        for name in ("nix-knowledge", "nix-document-design"):
            scope = (
                f"\nScope: This license applies only to the original Nix-authored documentation\n"
                f"in skills/{name}/. It does not license the rest of this\n"
                "repository or any referenced third-party content.\n"
            )
            self.assertEqual(grant + scope, self.text(f"skills/{name}/LICENSE"))

    def test_retrieval_and_contribution_boundaries(self):
        text = self.text("skills/nix-knowledge/references/contribution-contract.md")
        for term in ("AGENTS.md", "inbox/", "provisional", "disputed", "superseded", "archived", "review-by", "evidence", "Lead", "Kanban", "contradiction", "force-push"):
            self.assertIn(term, text)
        self.assertIn("not approval", text)

    def test_document_design_portable_and_attributed(self):
        text = self.text("skills/nix-document-design/references/portable-markdown.md")
        for term in ("3ccff5338ea700537839b21900aa5358a0402c98", "MIT", "original", "Bases", "alt text", "Mermaid", "GitHub", "Obsidian", "provisional", "frontmatter", "fences"):
            self.assertIn(term, text)
        self.assertIn("not", text)

    def test_candidate_payload_is_docs_only_and_portable_paths(self):
        for name in ("nix-knowledge", "nix-document-design"):
            files = list((ROOT / "skills" / name).rglob("*"))
            self.assertTrue(files)
            for path in files:
                self.assertFalse(path.is_symlink())
                if path.is_file():
                    self.assertTrue(path.suffix == ".md" or path == ROOT / "skills" / name / "LICENSE")
                    text = path.read_text()
                    self.assertNotRegex(text, r"/" + r"home/[^\s/]+")
                    self.assertNotIn("skills.external_dirs:", text)


if __name__ == "__main__":
    unittest.main()
