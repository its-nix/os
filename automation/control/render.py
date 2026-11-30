"""Render a control-plane snapshot as one static, self-contained HTML page.

No JavaScript, no external requests (a CSP meta tag forbids them), every value escaped,
links only to https://github.com/. Works at phone width and in light or dark mode.
"""
from __future__ import annotations

import html
import re

GITHUB_URL = re.compile(r'^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[0-9]+$')
PR_GROUPS = (
    ('founder_approval', 'Founder approval required'),
    ('changes_requested', 'Changes requested'),
    ('failing', 'Failing checks'),
    ('waiting', 'Waiting for checks or review'),
    ('green_awaiting_merge', 'Green, awaiting merge'),
    ('draft', 'Draft'),
)

CSS = """
:root{--bg:#f7f7f5;--card:#fff;--fg:#1d1d1b;--muted:#6b6b66;--line:#e3e2dd;--high:#b3261e;--warn:#9a6700;
--ok:#1a7f37;--chip:#efeee9;--link:#0b57d0}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--card:#1e1e1c;--fg:#ececea;--muted:#a3a29c;
--line:#33322f;--high:#f2867f;--warn:#e3b341;--ok:#56d364;--chip:#2a2a27;--link:#8ab4f8}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:960px;margin:0 auto;padding:16px}
h1{font-size:1.35rem;margin:0 0 4px}h2{font-size:1.05rem;margin:0 0 8px}h3{font-size:.9rem;margin:12px 0 4px;color:var(--muted)}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:12px 0}
ul{list-style:none;margin:0;padding:0}li{padding:6px 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
li:first-child{border-top:0}.meta{color:var(--muted);font-size:.85rem}.empty{color:var(--muted)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.chip{background:var(--chip);border-radius:999px;padding:2px 10px;font-size:.8rem}
.high,.unavailable{color:var(--high)}.warning,.partial{color:var(--warn)}.available,.ok{color:var(--ok)}
.tag{font-size:.75rem;font-weight:600;text-transform:uppercase;letter-spacing:.03em;margin-right:6px}
a{color:var(--link)}
"""


def esc(value):
    return html.escape('' if value is None else str(value), quote=True)


def link(url, text):
    if isinstance(url, str) and GITHUB_URL.fullmatch(url):
        return f'<a href="{esc(url)}" rel="noreferrer">{esc(text)}</a>'
    return esc(text)


def _items(rows, fmt, empty, sources=()):
    """List rows; say which of the feeding sources are unavailable instead of implying "none"."""
    down = [(name, sec.get('reason')) for name, sec in sources if (sec or {}).get('status') == 'unavailable']
    note = ''.join(f'<p class="empty unavailable">{esc(name)} unavailable: {esc(reason)}</p>' for name, reason in down)
    if not rows:
        return note or f'<p class="empty">{esc(empty)}</p>'
    return note + '<ul>' + ''.join(f'<li>{fmt(row)}</li>' for row in rows) + '</ul>'


def _meta(*parts):
    kept = [esc(p) for p in parts if p not in (None, '')]
    return f' <span class="meta">{" · ".join(kept)}</span>' if kept else ''


def _need(row):
    tag = '<span class="tag high">revenue</span>' if row.get('revenue_blocking') else ''
    if row['kind'] == 'approval':
        age = f'{row["age_hours"]}h old' if row.get('age_hours') is not None else None
        step = 'founder to decide' if row.get('delivered') else 'waiting for queue delivery'
        return (f'{tag}Approval <strong>{esc(row["action_id"])}</strong>'
                + _meta(row.get('venture'), step, age, row.get('expires') and f'expires {row["expires"]}'))
    ref = f'{row["repo"]}#{row["number"]}'
    return f'{tag}PR {link(row["url"], ref)} {esc(row["title"])}' + _meta('Founder approval required')


def _card(row):
    return f'{esc(row["title"])}' + _meta(row['board'], row['id'], row.get('assignee'), row.get('updated_at'))


def _pr(row):
    checks = ', '.join(f'{c["name"]}: {c.get("title") or c.get("conclusion") or c["status"]}'
                       for c in row.get('checks', []))
    return (link(row['url'], f'{row["repo"]}#{row["number"]}') + f' {esc(row["title"])}'
            + _meta(row.get('author'), checks))


def _session(row):
    where = row.get('board') or row.get('builder')
    return f'{esc(row.get("title") or row["id"])}' + _meta(row['source'], where, row.get('started_at'))


def _incident(row):
    return f'<span class="tag {esc(row["severity"])}">{esc(row["severity"])}</span>{esc(row["summary"])}' \
        + _meta(row['source'])


def _event(row):
    return f'{esc(row.get("title") or row["kind"])}' + _meta(row['source'], row['id'], row.get('received_at'))


def _job(row):
    state = 'enabled' if row['enabled'] else 'paused'
    last = row.get('last_status') or 'unknown'
    return (f'{esc(row["profile"])}/{esc(row["name"])} <code>{esc(row.get("schedule") or "?")}</code>'
            + _meta(state, f'last: {last}', row.get('last_run_at'),
                    f'next: {row["next_run_at"]}' if row.get('next_run_at') else 'next: unknown'))


def render(snapshot):
    sections, views = snapshot['sections'], snapshot['views']
    chips = ''.join(f'<span class="chip"><span class="{esc(s["status"])}">●</span> {esc(name)}: {esc(s["status"])}'
                    + (f' ({esc(s["reason"])})' if s.get('reason') else '') + '</span>'
                    for name, s in sections.items())
    health = (sections.get('monitoring') or {}).get('health', 'unknown')

    def src(*names):
        return [(name, sections.get(name)) for name in names]

    github = sections.get('github') or {}
    prs = ''.join(f'<p class="empty unavailable">{esc(r["repo"])} unavailable: {esc(r["reason"])}</p>'
                  for r in github.get('repos', []) if r['status'] == 'unavailable')
    prs += (''.join(f'<h3>{esc(label)} ({len(views["prs_by_state"][key])})</h3>'
                   + _items(views['prs_by_state'][key], _pr, 'None.') for key, label in PR_GROUPS)
           if github.get('status') != 'unavailable' else _items([], _pr, '', src('github')))
    blocks = [
        ('Needs founder', _items(views['needs_founder'], _need, 'Nothing waiting on the founder.',
                                 src('approvals', 'github'))),
        ('Recent incidents', _items(views['incidents'], _incident, 'No incidents.',
                                    src('monitoring', 'cron', 'events', 'ledger'))),
        ('Blocked cards', _items(views['blocked_cards'], _card, 'No blocked cards.', src('kanban'))),
        ('Pull requests', prs),
        ('Running sessions', _items(views['running_sessions'], _session, 'Nothing running.', src('ledger', 'kanban'))),
        ('Incoming events', _items(views['incoming_events'], _event, 'Queue empty.', src('events'))),
        ('Ready cards', _items(views['ready_cards'], _card, 'No ready cards.', src('kanban'))),
        ('Schedule', _items(views['schedule'], _job, 'No scheduled jobs.', src('cron'))),
    ]
    body = ''.join(f'<section><h2>{esc(title)}</h2>{content}</section>' for title, content in blocks)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            '<meta name="color-scheme" content="light dark"><meta name="robots" content="noindex">'
            f'<title>Factory control plane</title><style>{CSS}</style></head><body><main>'
            f'<h1>Factory control plane</h1><p class="meta">Generated {esc(snapshot["generated_at"])} · '
            f'health <span class="{esc(health)}">{esc(health)}</span> · read-only snapshot</p>'
            f'<div class="chips">{chips}</div>{body}</main></body></html>\n')
