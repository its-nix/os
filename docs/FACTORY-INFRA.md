## 3. Codebase drift tracker

Rule 2, **Know your enemy** (06:27–08:49), uses SlopCodeBench to show why code quality needs to be measured across successive changes. The drift job puts the change in each PR's Actions step summary and uploads a SHA-keyed JSON snapshot on pushes to main and on the nightly run. It runs independently of the required checks. [Dex Horthy's talk](https://ai.engineer/talks/-NFMsM2y0Vk-12-rules-software-factory-that-doesnt-ship)

From a Git checkout, run:

```sh
python3 -I automation/quality/metrics.py snapshot --repo its-nix/os --revision HEAD
python3 -I automation/quality/metrics.py diff --repo its-nix/os --base origin/main --head HEAD
```

Snapshots use regular Git blobs at the chosen revision. A symbol is a function or method. Lines per symbol divides all tracked source lines in the supported languages by that count. Largest functions are ranked by inclusive span. P90 uses nearest rank and the complex-function percentage counts scores strictly above 10. Python uses the AST and tracks named functions. JavaScript and TypeScript use a token-based estimate for declarations, methods and arrows. Complex TypeScript signatures, regex literals and code inside template strings can affect the estimates. Python parse and source decoding failures appear in the unparsed-files count.

### Enable host collection

Host collection is off by default. Deployment installs the digest reader. To collect a sample, run the following on the host against a trusted Git checkout with the desired main revision. Use an account that can append to the history and leaves the file readable by the Hermes service user. Supply the destination board and assignee used for internal maintenance.

```sh
NIX_DRIFT_ENABLED=1 python3 -I automation/quality/metrics.py collect \
  --repo its-nix/os --revision origin/main --board '<board>' --assignee '<lead>'
```

Repeat that command manually or schedule it locally after the checkout fetches main. The schedule and checkout refresh are operator-managed. Remove the local schedule or unset `NIX_DRIFT_ENABLED` to disable collection while retaining history.

The default JSON Lines file is `${NIX_CLEAN_ROOT:-/srv/nix-clean}/hermes/nix/code-drift.jsonl` on the host and `$HERMES_HOME/nix/code-drift.jsonl` in the digest. `NIX_DRIFT_HISTORY` overrides the path. For a custom location, configure the corresponding host and container paths so the digest can read the same file. Keep the file in host state outside the checkout. Each repo and commit pair is recorded once. The existing digest includes a one-line comparison once it can read two samples for `its-nix/os`.

The collector compares the latest sample against the oldest of the last five samples for the repo. A strictly greater than 20% relative rise in P90 or the complex-function share emits a local JSON refactor-card proposal. Any rise from zero triggers the proposal once the window is full. Use `--window` and `--percent` to tune the comparison. The proposal uses the monitoring card fields, including a stable idempotency key, and is printed to stdout for an internal consumer to route. Collection itself performs no Kanban writes.

## 8. Visual "Show Me" reports

**Talk rule:** humans review faster from visual summaries than from walls of agent text (talk segment
[10:57–11:21]).

**What exists.** `automation/reports/` renders two static, self-contained HTML pages (stdlib only, inline CSS,
no scripts or external loads, light/dark, phone width, deterministic output):

* the daily founder digest: the same facts `skills/company-ops/scripts/digest.py` already computes, as sections
  with status chips and inline-SVG bars/sparklines, plus an optional "factory activity" block for the future
  session/outcome ledger;
* a per-PR change map from `gh api` compare and check-runs JSON: files grouped by area with +/- bars, risk tier
  when present, tests-versus-code, and CI/review status.

All input text (PR titles, file names, check output) is escaped and every page carries a restrictive CSP. Input
contracts, safety model and adapter notes: [automation/reports/README.md](../automation/reports/README.md).

**State: shipped disabled.** Nothing runs on a schedule. The Discord digest text and the `nix-founder-digest`
cron are unchanged; `digest.py` gains an opt-in `--html PATH` that writes the page after the text is printed.

**Enable (host side, not part of this change).** The installed cron copy under `scripts/nix-os/` has no renderer,
so a host job runs the deployed release checkout and publishes with host-held credentials:

```bash
HERMES_HOME="$NIX_CLEAN_ROOT/hermes" python3 "$RELEASE/skills/company-ops/scripts/digest.py" \
  --preview --html "$OUT/digest.html" > /dev/null
```

Always pass `--preview`: without it the run would advance the digest snapshot the cron relies on. The host job
then copies `$OUT/digest.html` wherever the founder reads it (private Drive link, private Pages, a Discord
attachment). Publishing is an external effect and needs the founder's go-ahead; the repo holds no destination or
credential. Counts the host cannot read (Kanban boards need the `hermes` CLI, merged PRs need `gh`) render as
"unavailable", never as zero. For a PR, a CI step or the reviewer host can run
`python3 -m automation.reports pr --compare ... --checks ... --out change-map.html` and attach the file.

**Verification.** `tests/test_reports.py`: snapshot fixtures for both pages, a malicious-title escaping test, a
tag/attribute allowlist audit, determinism, malformed-input tolerance, CLI behaviour and the `digest.py --html`
wiring (stdout identical with and without the flag, snapshot not advanced, failure leaves the text intact).

**Follow-ups.** Adapt the ledger report to `factory.series`/`factory.bars` once it merges; publish the page from a
host job; attach the change map to PRs.
