# Session & outcome ledger

One local SQLite database links what the software factory does to what came of it:
Kanban cards → T3 sessions → PRs and their heads → `independent-review` rounds and CI check runs →
deploys → outcomes (reverts, incidents, follow-up fixes). Implements Dex Horthy's "learn from past
sessions" and "unify your forge" (talk [12:24–13:10]); see [docs/FACTORY-INFRA.md](../../docs/FACTORY-INFRA.md).

Stdlib only (`sqlite3`, `urllib`). Every source is a pure parser tested on fixtures
(`tests/test_ledger.py`, `tests/fixtures/ledger/`) with a thin I/O layer on top.

**Shipped disabled.** Nothing runs on the VPS until an operator installs the timer (below). The
deployment never installs, enables or refreshes `nixos-ledger.*`.

## Commands

```bash
export NIX_LEDGER_DB=/var/lib/nix-ledger/ledger.sqlite3     # required; refused inside the repository
python3 -m automation.ledger migrate
python3 -m automation.ledger ingest github --repo its-nix/os [--token-file FILE] [--lookback-days 14]
python3 -m automation.ledger outcome add --kind incident --pr 123 --ref INC-7 [--at ISO] [--note TEXT]
python3 -m automation.ledger collect                         # every source configured in the environment
python3 -m automation.ledger report --since 7d --json        # the contract below
```

`--since` accepts `12h`, `7d`, `2w` or an ISO date. `--until` defaults to now.

## Sources

| Source | Reads | Never stores |
| --- | --- | --- |
| GitHub (`github.py`) | PRs updated since the cursor (search API, oldest first), each PR's commits and their check runs (`filter=all`), `main` commits, deployments for environment `vps` with their latest status. GET only. | PR bodies (parsed in memory for the `Builder:`, `Card:`, `Reverts`, `Fixes-PR:` lines), check-run summaries |
| T3 sessions (follow-up PR) | Session metadata only: provider, model, times, token counts, linked PRs | Titles, messages, prompts, payloads, errors, worktree paths |
| Hermes Kanban (follow-up PR) | Card status and timing through the native `hermes kanban … --json` CLI | Card titles and bodies |

The `sessions`, `session_prs` and `cards` tables and every session-based metric ship here; the T3
and Kanban adapters that fill them land in a follow-up PR (kept separate to stay under the reviewer's
diff limit). Until then those metrics report `null`.

Conventions the parsers rely on:

- **Builder**: the `Builder: <provider>` line in the PR body, matched with the reviewer's provider
  aliases (`claude`, `codex`, `opencode`, `grok`, `antigravity`). Several builders join as `a+b`.
  Undeclared builders report as `unknown`.
- **Review round**: a completed `independent-review` check run titled `APPROVE by <p>` or
  `REQUEST_CHANGES by <p>`. Retries (`No reviewer available`, `Base moved`, `Head moved`,
  `Re-review requested`, `Not reviewable`, `Founder approval required`) are CI runs, not rounds.
  Runs are attributed by the reviewer's `:pr:<N>` external-id binding, so one head shared by two PRs
  is not double-counted. Verdict and conclusion are stored separately (a failed APPROVE exists).
- **Revert**: a merged PR whose body says `Reverts owner/repo#N` (GitHub's revert button), or whose
  title is `Revert "… (#N)"`, or whose title is `Revert "<exact title of a merged PR>"`; and any `main`
  commit saying `This reverts commit <sha>` where `<sha>` is a known PR's merge commit.
- **Follow-up fix**: a PR body line `Fixes-PR: #N`, meaning this PR fixes a defect that merged PR #N
  shipped. Ordinary "follow-up to #N" wording for stacked or planned work is deliberately not matched.
- **Incident**: recorded by hand with `outcome add --kind incident` (short reference only, no details).
- **Card ↔ PR**: a PR body line `Card: t_xxxxxxxx`. **Card ↔ session**: a `t_xxxxxxxx` segment in the
  T3 branch name, or the session's `card_id`. **Session ↔ PR**: the PRs T3 linked to the thread.
- **Deploy ↔ PR**: a deploy whose SHA is a PR's merge commit. On a squash-only `main` that deploy also
  ships every PR merged before it, so `deployed_at` is the first successful deploy linked to a PR
  merged at or after this one. Deploys of SHAs that are no PR's merge commit mark nothing.
- **Sync and rate limits**: the search API lists PRs updated since the cursor, filtered on the server
  and oldest first, so a backlog never hides older PRs. Each PR is committed on its own and the cursor
  advances with it (never past the last 10 minutes, allowing for search indexing lag). The `main`
  commit cursor advances only after every page was read. A rate limit (HTTP 403/429) or the per-run request
  budget stops the run cleanly with source status `partial`; the next run resumes. Unauthenticated
  access (60 requests/hour) therefore backfills over several hourly runs. Open PRs are refetched every
  run so late verdicts are counted.
- **Known undercount**: rounds are found on every head the ledger has seen for a PR (current commits,
  plus heads remembered from earlier runs). A head that was reviewed and force-pushed away between two
  runs, or before the ledger first saw the PR, is missed. The reviewer finds such heads through the
  GraphQL PR timeline, which needs a token; that is a possible follow-up.

## Report JSON contract (`report --json`, `schema_version` 1)

Consumers (HTML reports, control plane) may rely on these keys. Additive changes keep
`schema_version`; renames or removals bump it.

- Timestamps are UTC ISO-8601 strings with second precision and a `Z` suffix. Durations are integer
  seconds. Rates are fractions in `[0, 1]` rounded to 4 places.
- `null` means "not measurable from the data" (no merged PRs, no session data, no cost). `0` is a
  measured zero.
- Window: `[since, until)`. A PR is in the window when it was opened or merged in it. Merge metrics use
  PRs merged in the window. Review-round and reviewer totals use rounds completed in the window.
  Outcomes count whenever they occurred, so recent merges are right-censored: a PR merged yesterday
  has had little time to be reverted.

```json
{
  "schema_version": 1,
  "generated_at": "2026-11-30T12:00:00Z",
  "window": {"since": "2026-11-23T12:00:00Z", "until": "2026-11-30T12:00:00Z"},
  "totals": {"prs_opened": 5, "prs_merged": 4, "review_rounds": 4, "ci_runs": 6, "deploys": 4,
             "deploys_failed": 1, "sessions": 2, "cards_completed": 1},
  "merged_prs": {
    "count": 4,
    "time_to_merge_seconds": {"median": 3600.0, "p90": 14400, "mean": 5850.0},
    "review_rounds_per_pr": {"median": 1.0, "mean": 1.0, "max": 2},
    "first_round_approval_rate": 0.6667,
    "reverted": 2, "revert_rate": 0.5,
    "escaped_defects": 2, "escaped_defect_rate": 0.5,
    "with_session_data": 2,
    "tokens_per_merged_pr": {"input": 750.0, "output": 150.0},
    "cost_usd_per_merged_pr": 0.5
  },
  "by_builder": [{"builder": "claude", "prs_opened": 3, "prs_merged": 2,
                  "median_time_to_merge_seconds": 8100.0, "mean_review_rounds": 1.5,
                  "first_round_approval_rate": 0.5, "reverted": 1, "escaped_defects": 1,
                  "escaped_defect_rate": 0.5, "sessions": 1, "input_tokens": 1000, "output_tokens": 200,
                  "cost_usd": null}],
  "by_reviewer": [{"reviewer": "codex", "rounds": 2, "approve": 1, "request_changes": 1, "prs_reviewed": 1,
                   "approved_prs_with_escaped_defects": 1}],
  "prs": [{"repo": "its-nix/os", "number": 201, "builder": "claude", "state": "merged",
           "created_at": "…", "merged_at": "…", "time_to_merge_seconds": 14400, "review_rounds": 2,
           "verdicts": [{"head_sha": "…", "reviewer": "codex", "verdict": "REQUEST_CHANGES", "completed_at": "…"}],
           "outcomes": [{"kind": "revert", "source": "github-revert-pr", "source_ref": "#203", "occurred_at": "…"}],
           "card_id": "t_1234abcd", "sessions": 1, "input_tokens": 1000, "output_tokens": 200, "cost_usd": null,
           "deployed_at": "…"}],
  "sources": {"github:its-nix/os": {"status": "ok", "at": "…", "counts": {}},
              "github:other/repo": {"status": "error", "at": "…", "error": "…"}}
}
```

Definitions: **escaped defect** = a merged PR with at least one outcome (revert, incident or
follow-up fix). **Revert rate** = merged PRs with a revert outcome / merged PRs. **First-round
approval** = the PR's earliest review round was `APPROVE`. **Cost per merged PR** = mean of the summed
`cost_usd` of linked sessions, over merged PRs that have cost data. `prs[].state` is `open`, `closed`
or `merged`. `builder` and `reviewer` are canonical provider names or `unknown`.

## Enable on the VPS (operator, once)

The ledger is rebuildable from its sources, except outcomes entered by hand. It lives in
`/var/lib/nix-ledger` (systemd `StateDirectory`), outside `/srv/nix-clean`, so recovery capture and
restore are unchanged.

1. Optional, founder step: a read-only GitHub token raises the rate limit from 60 to 5,000 requests
   per hour. Creating credentials is founder-gated (docs/AUTHORITY.md), so the default is
   unauthenticated, which works and backfills over a few runs. If the founder provides one, keep it in a
   root-only `0600` file such as `/etc/nixos/ledger-github-token`. It is never printed.
2. Create `/etc/nixos/ledger.env` (root, `0600`) with only what should run:
   ```bash
   NIX_LEDGER_REPOS=its-nix/os
   # NIX_LEDGER_GITHUB_TOKEN_FILE=/etc/nixos/ledger-github-token
   ```
3. Dry run, then install the timer:
   ```bash
   sudo systemd-run --wait --pipe -p WorkingDirectory=/opt/nix-clean-source \
     -p EnvironmentFile=/etc/nixos/ledger.env -p Environment=NIX_LEDGER_DB=/var/lib/nix-ledger/ledger.sqlite3 \
     -p StateDirectory=nix-ledger /usr/bin/python3 -B -m automation.ledger collect
   sudo install -m 0644 /opt/nix-clean-source/automation/ledger/nixos-ledger.{service,timer} /etc/systemd/system/
   sudo systemctl daemon-reload && sudo systemctl enable --now nixos-ledger.timer
   ```
4. Read: `sudo env NIX_LEDGER_DB=/var/lib/nix-ledger/ledger.sqlite3 python3 -B -m automation.ledger report --since 7d --json`
   from `/opt/nix-clean-source`.

**Disable**: `sudo systemctl disable --now nixos-ledger.timer`. Removing the units and
`/var/lib/nix-ledger` loses only hand-entered outcomes. The unit cannot write `/srv/nix-clean`
(`ReadOnlyPaths`), so it never creates SQLite side files in T3 or Hermes state.
