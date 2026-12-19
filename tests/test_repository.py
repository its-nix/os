from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {
    "AGENTS.md",
    "README.md",
    ".gitignore",
    "scripts/verify.py",
    "tests/test_repository.py",
    ".github/workflows/ci.yml",
}


def load_verifier():
    path = ROOT / "scripts/verify.py"
    spec = importlib.util.spec_from_file_location("repository_verifier", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load verifier")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RepositoryContractTests(unittest.TestCase):
    def test_required_files_exist(self):
        missing = sorted(path for path in REQUIRED if not (ROOT / path).is_file())
        self.assertEqual([], missing)

    def test_repository_verifier_passes(self):
        verifier = load_verifier()
        self.assertEqual([], verifier.validate_repository(ROOT))

    def test_verifier_rejects_secret_runtime_name_and_absolute_home(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "repo"
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            (copy / "auth.json").write_text("{}", encoding="utf-8")
            (copy / "leaked.key").write_text("not-even-a-real-key", encoding="utf-8")
            (copy / ".netrc").write_text("machine example.invalid\n", encoding="utf-8")
            (copy / ".npmrc").write_text("//example.invalid/:_authToken=fake\n", encoding="utf-8")
            (copy / "state.db-wal").write_text("runtime", encoding="utf-8")
            sidecars = (
                "other.db-wal", "other.db-journal", "other.db-shm",
                "other.sqlite-wal", "other.sqlite-journal", "other.sqlite-shm",
                "other.sqlite3-wal", "other.sqlite3-journal", "other.sqlite3-shm",
            )
            for sidecar in sidecars:
                (copy / sidecar).write_text("runtime", encoding="utf-8")
            (copy / "binary-fixture").write_bytes(b"plain\x00text")
            (copy / "cron").mkdir()
            (copy / "cron/jobs.json").write_text("{}", encoding="utf-8")
            leaked_token = "sk-" + "A" * 40
            (copy / "notes").write_text(leaked_token, encoding="utf-8")
            fine_grained = "github" + "_pat_" + "B" * 60
            webhook = "https://discord.com/api/webhooks/" + "1" * 18 + "/" + "W" * 60
            workspace_token = "xox" + "b-" + "1" * 12 + "-" + "C" * 30
            (copy / "more-notes").write_text("\n".join((fine_grained, webhook, workspace_token)), encoding="utf-8")
            absolute_home = "/" + "home/example/private"
            (copy / "docs/unsafe.md").write_text(
                f"path: {absolute_home}\ncredential: {leaked_token}\n",
                encoding="utf-8",
            )
            errors = verifier.validate_repository(copy)
            self.assertTrue(any("auth.json" in error for error in errors), errors)
            self.assertTrue(any("leaked.key" in error for error in errors), errors)
            self.assertTrue(any(".netrc" in error for error in errors), errors)
            self.assertTrue(any(".npmrc" in error for error in errors), errors)
            self.assertTrue(any("state.db-wal" in error for error in errors), errors)
            for sidecar in sidecars:
                self.assertTrue(any(sidecar in error for error in errors), errors)
            self.assertTrue(any("binary repository file" in error and "binary-fixture" in error for error in errors), errors)
            self.assertTrue(any("cron/jobs.json" in error for error in errors), errors)
            self.assertTrue(any("OpenAI-style key" in error and "notes" in error for error in errors), errors)
            self.assertTrue(any("GitHub token" in error and "more-notes" in error for error in errors), errors)
            self.assertTrue(any("Discord webhook" in error and "more-notes" in error for error in errors), errors)
            self.assertTrue(any("xox workspace" in error and "more-notes" in error for error in errors), errors)
            self.assertTrue(any("absolute /home" in error for error in errors), errors)

    def test_verifier_rejects_case_insensitive_discordapp_webhook_with_443(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "repo"
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            credential = "HTTPS://PTB.DiscordApp.Com:443/api/webhooks/" + "2" * 18 + "/" + "X" * 60
            (copy / "mixed-case-webhook.txt").write_text(credential, encoding="utf-8")
            errors = verifier.validate_repository(copy)
            self.assertTrue(
                any("Discord webhook credential" in error and "mixed-case-webhook.txt" in error for error in errors),
                errors,
            )

    def test_approved_clean_controller_design_is_not_rejected_as_legacy(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "repo"
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            (copy / "docs/clean-controller.md").write_text(
                "Paperclip owns internal execution in the approved clean redesign.\n", encoding="utf-8")
            errors = verifier.validate_repository(copy)
            self.assertFalse(any("legacy architecture term 'paperclip'" in e for e in errors), errors)

    def test_verifier_rejects_legacy_architecture_outside_migration_note(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "repo"
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            legacy_term = "n" + "8n"
            (copy / "docs/legacy.md").write_text(f"Use {legacy_term} as the workflow runtime.", encoding="utf-8")
            errors = verifier.validate_repository(copy)
            self.assertTrue(any("legacy architecture" in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()
