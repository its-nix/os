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

## 4. Risk-tiered change gate

**Talk rule.** At [09:33–10:57], the talk says that expected cost = probability × cost. Changes that are hard to undo, such as schemas and persisted formats, deserve more rigor up front. At [18:19–18:45], it adds that agent reviewers alone are not enough, and that human attention should grow with the stakes. In this repository:

- Every PR gets a tier.
- A high-tier PR must explain how to undo it.
- The independent reviewer applies a stricter bar to high-tier PRs.
- The founder samples high-tier merges after the fact. This sampling is non-blocking. Decision D18 removed per-PR founder approval, and this gate does not bring it back.

### Parts

| Part | File | What it does |
| --- | --- | --- |
| Rules | `automation/risk/rules.json` | Versioned rules, each with path globs and/or a patch regex, a tier, and a reason. |
| Classifier | `automation/risk/classify.py` | Pure stdlib functions: `parse_diff`, `classify`, `section` and `body_problems`. It also has a small CLI for CI. |
| CI job | `risk` in `.github/workflows/ci.yml` | Listed in `verify`'s `needs`. It fails a high-tier PR whose description lacks the required plans. |
| Sampling marker | `high-stakes` in `ci.yml` | Runs only for high-tier PRs. `verify` waits for it and accepts it as skipped, so a high-tier PR cannot merge before the marker is recorded. |
| Reviewer | `deploy/reviewer/reviewer.mjs` | A JavaScript copy of the matcher. It adds a stricter prompt block for `high` and shows the tier on the check's `Reviewer:` line. |
| Digest | `skills/company-ops/scripts/digest.py` | Adds `High-stakes merges to sample · #a, #b` for merged PRs where `high-stakes` succeeded. |

### Tiers

A file matches a rule when no `exclude` glob matches it and either its path matches one of the rule's `paths` globs or one of its added or removed lines matches the rule's `patch` regex. A PR's tier is the highest tier among the rules it matches. A PR that matches no rule is `low`.

- **high**: The `schema-files` and `state-format` rules cover schemas, migrations, SQL, and persisted format or version markers. Matching either one also requires a migration plan.
  - `credentials`: authentication and credential handling.
  - `deploy-recovery`: deployment entry points, compose files, Dockerfiles, image pins, service units, backup and recovery.
  - `public-contract`: webhooks and network servers.
  - `ci-ruleset`: CI, the repository verifier and this gate.
  - `reviewer`: the reviewer itself.
- **medium**: Runtime code, configuration, skills, profiles and other files under `deploy/`.
- **low**: Documentation and tests only.

### What a high-tier PR needs

The PR description must contain a `## Rollback plan` section. If a `schema-files` or `state-format` rule matched, it must also contain a `## Migration plan` section. Each section needs at least eight real words: how to undo the change, what happens to data already written, and how to confirm the rollback worked. A placeholder such as `N/A`, `TBD` or a bare "revert" fails. When the job fails, its message lists the rules that triggered it.

The job exits with 3 when a plan is missing. CI reads the description from the `pull_request` event payload through an environment variable, never through shell interpolation. The workflow now also runs on `edited`, so adding the section re-runs the check. A plain job re-run replays the old payload.

### Trust boundaries

- **Rules and classifier come from the base commit.** CI reads `rules.json` and `classify.py` from the PR's base commit when they exist there. The reviewer reads `rules.json` from the exact default-branch commit through the API. A PR therefore cannot lower its own tier by editing either file. A change to the classifier's command line must land in two steps: first a version that accepts both forms, then the workflow change.
- **Broken rules or a broken classifier fail toward strict, not closed.** An unreadable or invalid `rules.json` makes the CI job and the reviewer treat the PR as `high`. The PR then passes with a rollback plan, so a broken rules file cannot block the PR that fixes it. If the trusted classifier itself fails (any exit other than 0 or 3), CI reruns the same classifier with `--strict`. That mode skips the diff, rates the change `high`, and requires both plans. It never runs the PR's copy of the classifier. If `--strict` also fails, the job fails.
- **PR attributes cannot hide lines.** The diff is generated with `--text --no-textconv`, so a `.gitattributes` entry such as `-diff` added by the PR cannot turn changed lines into a binary stub.
- **Unusual file names are decoded.** Git's C-style quoted paths (tabs, newlines, quotes, backslashes, octal bytes) are decoded, not rejected. `**` also matches across newlines in a name.
- **The plan is written by the builder.** The high-tier prompt tells the reviewer to check that the rollback plan is correct for this diff. The founder's post-merge sample is the human check.

### Calibration

On 2026-11-30, the rules were run over the last 60 first-parent commits on `main`:

| Tier | Commits | Share |
| --- | --- | --- |
| high | 37 | 62% |
| medium | 9 | 15% |
| low | 14 | 23% |

Six of the high commits would also have needed a migration plan.

That history was mostly the reviewer and recovery build-out. Those commits are high stakes by this definition, so a high share is expected for now. The first draft also rated all of `deploy/**` as high, which covered packs, Hindsight files and reviewer tests. Those now sit in `medium` under `deploy-config`, and test files are excluded from the high rules.

To repeat the measurement, run `classify.py` over `git diff --no-renames <sha>~1 <sha>`. If high-tier PRs start getting boilerplate plans, narrow the noisiest rule in `rules.json`. Changing `rules.json` is itself a high-tier change.

### Enable and operate

- **CI (`risk`, `high-stakes`)**: live as soon as this merges. `verify` requires `risk`, which always succeeds on push, schedule and dispatch, so main deploys are unaffected. Because PR CI runs on the merge ref, open PRs pick up the gate on their next run, and a high-tier one fails until its description gains the plans. Adding `edited` to the `pull_request` types means every title or description edit re-runs the full CI.
- **Reviewer**: takes effect after the reviewer container is recreated (`docker compose … up -d reviewer`, see `deploy/reviewer/README.md`). Recreation re-reviews open `its-nix/os` PRs once, because the policy version now includes a hash of the rules.
- **Digest**: no setup. The digest calls `gh` for the sampling line only when the venture's `merged_prs` count is above zero. It adds the line only when at least one high-tier merge is known. If `gh` is missing, fails, or returns 100 or more rows, the digest output is unchanged.

**Rollback.** Revert the squash commit.

- `verify` goes back to requiring only `evaluate`, the `risk` and `high-stakes` jobs disappear, and edits stop re-running CI.
- The reviewer drops the tier after its container is recreated.
- The digest loses the sampling line.
- No state is written anywhere, so there is nothing to migrate or restore.

## 6. Agent self-verification sandbox

Dex Horthy’s [12 Rules for a Software Factory That Doesn't Ship Slop, 11:21–11:39](https://youtu.be/-NFMsM2y0Vk?t=681) calls for agents to run and see what they build. T3 builders can verify a running UI and leave browser evidence for review.

### Enable the browser

An operator can start the separate Compose project from an OS checkout on the Docker host while T3 is running.

```sh
docker compose -f deploy/verify/compose.yaml --profile verify up -d --build
```

The profile is off by default and the normal OS deploy never invokes this file. The sidecar uses the pinned Playwright image and listens on T3’s existing coding bridge at `ws://verify-browser:3000/`. It publishes no host port and runs without host mounts or credentials. The sidecar is shared by trusted T3 builders. Use trusted test fixtures and disposable data because Chromium runs inside the container without its own sandbox. Stop the browser independently with `docker compose -f deploy/verify/compose.yaml --profile verify stop browser`.

### Capture and report UI evidence

Start the app normally, then run the capture client from an OS checkout inside T3.

```sh
evidence_root=$(mktemp -d)
node scripts/verify_ui.mjs --local --out "$evidence_root/evidence" http://localhost:8000/
node scripts/verify_evidence.mjs "$evidence_root/evidence"
```

The first capture installs the lockfile-pinned client into the user’s cache. Node and npm are already present in T3. `--local` forwards only the requested loopback ports from the client to the remote browser. Omit it for URLs the sidecar can resolve directly, including previews. Pass up to ten URLs in one run. An optional `--steps steps.json` applies the same list of up to 12 steps to each URL, in order. Each step uses a Playwright selector.

```json
[
  {"action": "fill", "selector": "#search", "value": "sample"},
  {"action": "click", "selector": "button[type=submit]"},
  {"action": "waitFor", "selector": "#results"}
]
```

Each target gets a numbered PNG, a Playwright trace ZIP, and a row in `report.json` containing the main navigation’s final HTTP status, browser errors, and capture failures. The CLI exits nonzero for an unavailable or 4xx/5xx navigation status or failed steps or capture. Browser errors are counted separately. Successful files are retained on partial failures.

Review captures before sharing. Screenshots, traces, and the raw report can contain URLs, rendered data and network payloads. Keep the evidence directory outside Git. Paste the rendered Markdown into the PR body or comment through `gh`. The summary omits raw browser data and uses the input order to identify targets. If a workflow uploaded the reviewed files, pass `--artifact ARTIFACT_NAME` and include the run link in the PR.

### Start and reap per-PR previews

The preview contract runs one stateless service in a separate Compose project. The operator supplies an existing venture image built from the PR’s full commit SHA, pinned by exact tag and digest and labeled with `org.opencontainers.image.revision` matching that commit. The image must serve on a nonprivileged container port and support a read-only root with temporary writes under `/tmp`.

```sh
python3 deploy/verify/preview.py up --pr "$PR_NUMBER" --ref "$HEAD_SHA" \
  --image "$IMAGE_WITH_TAG_AND_DIGEST" --port 8000 --ttl-minutes 60
```

Run this on the Docker host after enabling the browser. The command returns the run’s unique internal URL for the capture client. The preview has no published ports, volumes or runtime credentials. Previews share an internal bridge and can reach one another. The browser listens for Playwright clients on the coding bridge only. Supply operator-reviewed images and synthetic data to this shared environment.

An expired preview stays up until reaped. Run cleanup from the Docker host.

```sh
python3 deploy/verify/preview.py reap
```

The reaper removes only expired containers bearing the preview owner, Compose service and matching project identity labels. It keeps images, networks and volumes. Preview creation and reaping are manual by default. An operator can schedule `reap` after enabling previews if unattended expiry is needed.
