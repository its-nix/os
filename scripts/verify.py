#!/usr/bin/env python3
"""Validate the safety rules of the Nix OS repository using stdlib only."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

REQUIRED_FILES = {
    "AGENTS.md",
    "README.md",
    ".gitignore",
    "scripts/verify.py",
    "tests/test_repository.py",
    ".github/workflows/ci.yml",
}
UNSAFE_BASENAMES = {
    ".env", "auth.json", "credentials.json", "token.json", "google_token.json",
    "cookies.txt", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
    ".dockerconfigjson", "state.db", "kanban.db", "profile.yaml",
}
UNSAFE_SUFFIXES = {
    ".sqlite", ".sqlite3", ".db", ".log", ".jsonl", ".key", ".pem",
    ".p12", ".pfx", ".crt", ".cer",
}
UNSAFE_PARTS = {
    "sessions", "memories", "logs", "cache", "caches", "transcripts",
    "checkpoints", "backups", "runtime", "state-snapshots", "cron",
}
MAX_REPOSITORY_FILE_BYTES = 1_000_000
ABSOLUTE_HOME = re.compile(r"(?<![A-Za-z0-9_])/(?:home|Users)/[^\s`'\"/]+")
LEGACY_TERMS = ("n" + "8n", "s" + "lack")
SECRET_PATTERNS = {
    "private key": re.compile(r"-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    "OpenAI-style key": re.compile(r"\bsk-[A-Za-z0-9_-]{32,}\b"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "Discord bot token": re.compile(
        r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{20,30}\.[A-Za-z0-9_-]{6,8}\."
        r"[A-Za-z0-9_-]{25,45}(?![A-Za-z0-9_-])"
    ),
    "Discord webhook token": re.compile(r"(?i)\bdiscord[_ -]?webhook(?:[_ -]?token)?\s*[:=]\s*[A-Za-z0-9._-]{30,}"),
    "xox workspace token": re.compile(r"\bxox[bp]-[A-Za-z0-9-]{20,}\b"),
}
SQLITE_SIDECAR = re.compile(r"^.+\.(?:db|sqlite|sqlite3)-(?:wal|shm|journal)$")
HTTP_URL = re.compile(r"(?i)https?://[^\s<>\"']+")
DISCORD_WEBHOOK_HOSTS = {
    "discord.com", "canary.discord.com", "ptb.discord.com",
    "discordapp.com", "canary.discordapp.com", "ptb.discordapp.com",
}
DISCORD_WEBHOOK_PATH = re.compile(r"/api/webhooks/[0-9]{17,20}/[A-Za-z0-9._-]{30,}")


def _contains_discord_webhook_url(text: str) -> bool:
    for match in HTTP_URL.finditer(text):
        candidate = match.group(0).rstrip(".,;:!?)]}")
        try:
            parsed = urlsplit(candidate)
            hostname = (parsed.hostname or "").lower()
            port = parsed.port
        except ValueError:
            continue
        if (
            parsed.scheme.lower() in {"http", "https"}
            and hostname in DISCORD_WEBHOOK_HOSTS
            and (port is None or port == 443)
            and DISCORD_WEBHOOK_PATH.fullmatch(parsed.path)
        ):
            return True
    return False


def _repository_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if any(part in {".git", "__pycache__"} for part in relative.parts):
            continue
        if path.is_file():
            files.append(path)
    return sorted(files)


def _unsafe_name(relative: Path) -> bool:
    lowered = tuple(part.lower() for part in relative.parts)
    basename = lowered[-1]
    if (
        basename in UNSAFE_BASENAMES
        or basename.startswith(".env.")
        or basename.startswith("state.db-")
        or basename.startswith("kanban.db-")
        or SQLITE_SIDECAR.fullmatch(basename)
    ):
        return True
    if any(part in UNSAFE_PARTS for part in lowered[:-1]):
        return True
    return any(basename.endswith(suffix) for suffix in UNSAFE_SUFFIXES)


def _in_readme_migration_note(text: str, match_start: int) -> bool:
    before = text[:match_start].lower()
    last_h2 = before.rfind("\n## ")
    heading_end = before.find("\n", last_h2 + 1) if last_h2 >= 0 else -1
    heading = before[last_h2:heading_end] if last_h2 >= 0 and heading_end >= 0 else ""
    return "migration note" in heading


def _validate_files(root: Path, errors: list[str]) -> None:
    for path in _repository_files(root):
        relative = path.relative_to(root)
        rel = relative.as_posix()
        if _unsafe_name(relative):
            errors.append(f"unsafe secret/runtime filename present: {rel}")
        try:
            size = path.stat().st_size
        except OSError as exc:
            errors.append(f"cannot stat repository file {rel}: {exc}")
            continue
        if size > MAX_REPOSITORY_FILE_BYTES:
            errors.append(f"repository file is too large for safety inspection: {rel}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeError:
            errors.append(f"non-UTF-8 or binary repository file is not allowed: {rel}")
            continue
        except OSError as exc:
            errors.append(f"cannot read repository file {rel}: {exc}")
            continue
        if "\x00" in text:
            errors.append(f"binary repository file is not allowed: {rel}")
            continue
        if ABSOLUTE_HOME.search(text):
            errors.append(f"absolute /home or /Users path found in {rel}; use ${{HOME}}")
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                errors.append(f"possible {label} found in {rel}")
        if _contains_discord_webhook_url(text):
            errors.append(f"possible Discord webhook credential found in {rel}")
        position = 0
        for line in text.splitlines(keepends=True):
            lowered = line.lower()
            for term in LEGACY_TERMS:
                local_start = lowered.find(term)
                if local_start < 0:
                    continue
                if rel == "README.md" and _in_readme_migration_note(text, position + local_start):
                    continue
                errors.append(f"legacy architecture term '{term}' found outside migration note: {rel}")
            position += len(line)


def validate_repository(root: Path) -> list[str]:
    root = root.resolve()
    errors: list[str] = []
    for required in sorted(REQUIRED_FILES):
        if not (root / required).is_file():
            errors.append(f"missing required file: {required}")
    _validate_files(root, errors)
    return sorted(set(errors))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    errors = validate_repository(args.root)
    if errors:
        print(f"Repository verification failed ({len(errors)} error(s)):", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print("Repository verification passed: required files and safety rules are consistent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
