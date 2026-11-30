# Show Me reports

Self-contained static HTML (stdlib only, inline CSS, no scripts, no external loads, light/dark via
`prefers-color-scheme`, readable at phone width) so a human can review in seconds instead of reading
walls of agent text. Output is deterministic: same input, same bytes. Nothing here publishes anything.

| Report | Entry point | Input |
| --- | --- | --- |
| Daily digest page | `python3 -m automation.reports digest --report R.json --out D.html`, or `digest.py --html` | `nix.show-me.digest/v1` JSON |

`--out -` prints to stdout. Library use: `render_digest(report)` is a pure function returning one HTML string.
The per-PR change map is added by a stacked follow-up.

## Safety model

* Every string from an input (venture ids, labels, flags, task ids) is HTML-escaped, stripped of control and
  bidi-override characters, and length-clipped.
* A `Content-Security-Policy` meta (`default-src 'none'; style-src 'unsafe-inline'; img-src data:`) and
  `noindex` ship in every page, so even a missed escape could not run script or load a resource.
* Report files are written atomically with private (0600) permissions; `digest.py --html` refuses stdout, its own
  snapshot and lock, and any existing file that is not a Show Me page.
* Reports contain only facts the digest already prints (counts, venture ids, task ids). No tokens, no hosts.

## Digest contract: `nix.show-me.digest/v1`

Every field except `schema` is optional; missing or malformed values render as "unavailable", never as 0.
Fixture: `tests/fixtures/reports/digest-report.json`.

```jsonc
{
  "schema": "nix.show-me.digest/v1",
  "generated_at": "2026-11-24T08:00:00+00:00", "window_start": "...", "previous_at": "..." ,
  "ventures": [{
    "id": "demo", "lifecycle": "operating",
    "metrics": [{"key": "blocked", "label": "Blocked cards", "group": "outcomes|operations",
                 "value": 2, "previous": 0, "history": [1, 0, 2]}],      // history optional, >= 3 points draws a sparkline
    "crm": {"status": "ok|disabled|unavailable", "stages": {"NEW": 2},
            "timings": [{"stage": "SCREENING", "median_minutes": 42, "samples": 3}]}
  }],
  "decisions": [{"venture": "demo", "age_hours": 30, "revenue_blocking": true, "step": "founder to decide", "task": "id"}],
  "health": {"incidents": 1, "previous": 0, "flags": ["..."], "notes": ["info line"], "revision": "0123456789ab"},
  "factory": {                                   // optional; adapter target for the session/outcome ledger
    "title": "Factory activity", "window": "7d",
    "series": [{"label": "Sessions per day", "values": [4, 6, 5], "unit": ""}],   // sparklines
    "bars":   [{"label": "merged", "value": 15, "unit": "PRs"}]                  // bar chart
  }
}
```

`digest.py` fills everything except `factory`. Attention rules: any positive `blocked`, `stalled`, `declined`
is a warning, `incidents` > 0 is action-needed, `oldest_hours` > 24 is a warning, a revenue-blocking decision
or a health flag is action-needed. Chips always carry a glyph and a word, never colour alone.

### Adapting the session/outcome ledger

The ledger CLI (`python3 -m automation.ledger report --since 7d --json`) was not merged when this was written,
so the renderer asks for the generic `factory.series` / `factory.bars` shapes instead of guessing its schema.
The adapter is a few lines: map each per-day count to a `series` entry and each outcome total to a `bar`, add
the result as `report["factory"]` before calling `render_digest`.

## Tests

`tests/test_reports.py` holds a snapshot test (`tests/fixtures/reports/digest.body.html`; the shared head/CSS is
asserted once), an escaping test with malicious input, a tag/attribute allowlist audit of every rendered page,
and the `digest.py --html` wiring. After an intended
visual change run `UPDATE_SNAPSHOTS=1 python3 -m unittest tests.test_reports` and review the fixture diff.
