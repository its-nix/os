"""Shared normalization: UTC timestamps, provider names, repository names."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

ISO = '%Y-%m-%dT%H:%M:%SZ'
REPO = re.compile(r'^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$')
SHA = re.compile(r'^[0-9a-f]{40}$')
REVERT_TITLE = re.compile(r'^Revert\s+"(.*)"\s*(?:\(#\d+\))?\s*$', re.S)

# Mirrors AUTHOR_ALIASES in deploy/reviewer/reviewer.mjs so builders, reviewers and T3 providers join.
PROVIDER_ALIASES = {
    'claude': ('claude', 'anthropic', 'claudeagent'),
    'codex': ('codex', 'openai', 'chatgpt'),
    'opencode': ('opencode',),
    'grok': ('grok', 'xai'),
    'antigravity': ('antigravity', 'agy', 'gemini', 'google'),
}
_WORD = {alias: name for name, aliases in PROVIDER_ALIASES.items() for alias in aliases}


def provider(value):
    """Canonical provider for a single provider word (T3 instance ids, reviewer names), else None."""
    if not isinstance(value, str):
        return None
    word = re.sub(r'[^a-z0-9]', '', value.lower())
    return _WORD.get(word)


def providers_in(line):
    """Every canonical provider named as a whole word in a line, as the reviewer matches them."""
    lowered = line.lower()
    return sorted({name for name, aliases in PROVIDER_ALIASES.items()
                   if any(re.search(rf'(^|[^a-z0-9]){re.escape(a)}([^a-z0-9]|$)', lowered) for a in aliases)})


def to_dt(value):
    """Parse an ISO-8601 string or epoch number to an aware UTC datetime; None when absent or invalid."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso(value):
    """Normalized UTC ISO string (second precision, Z suffix) so text comparison orders correctly."""
    parsed = value if isinstance(value, datetime) else to_dt(value)
    return parsed.astimezone(timezone.utc).strftime(ISO) if parsed else None


def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def parse_since(text, now):
    """`7d`, `12h`, `2w` relative to now, or an ISO date/time."""
    match = re.fullmatch(r'(\d{1,4})([hdw])', text.strip())
    if match:
        amount, unit = int(match.group(1)), match.group(2)
        return now - timedelta(**{{'h': 'hours', 'd': 'days', 'w': 'weeks'}[unit]: amount})
    parsed = to_dt(text)
    if parsed is None:
        raise ValueError('since must look like 7d, 12h, 2w or an ISO date')
    return parsed


def repo_name(value):
    return value if isinstance(value, str) and REPO.fullmatch(value) else None


def positive_int(value):
    return value if type(value) is int and value > 0 else None


def is_revert_title(title):
    return isinstance(title, str) and title.strip().startswith('Revert "')
