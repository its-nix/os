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
