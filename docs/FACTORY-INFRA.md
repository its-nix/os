# Factory infrastructure

Infrastructure that turns Dex Horthy's talk [12 Rules for a Software Factory That Doesn't Ship Slop](https://youtu.be/-NFMsM2y0Vk) into running code. Each section is one builder's item. Anything that runs on the VPS ships disabled until an operator enables it.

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

- `verify` goes back to requiring `evaluate` and `quality`, the `risk` and `high-stakes` jobs disappear, and edits stop re-running CI.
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

## 2. Anti-slop quality gate with a ratchet

Dex Horthy's *12 Rules for a Software Factory That Doesn't Ship Slop*,
“Fight slop with lint rules” ([11:39–12:09](https://www.youtube.com/watch?v=-NFMsM2y0Vk&t=699s)),
calls for lint rules that give agents mechanical feedback on
recurring bad patterns. Ruff checks Python for complexity above 12, unused code,
bug-prone constructs, redundant branches, broad catches, exception-driven control
flow and outdated idioms such as `%` formatting. For `.mjs` modules, the gate runs
`node --check` and seven ESLint rules covering complexity, unused variables,
unreachable code, empty blocks and related patterns. ESLint runs at a pinned
version through `npx`, with no repository package or lockfile.

`quality/baseline.json` records violation counts per file and rule. A new file
starts at zero, including when a file is renamed. A decrease passes and prints
the tighter baseline. Commit the decrease with the code so future changes use the
lower allowance. PR CI also compares the committed baseline with the PR base to
prevent upward edits to the allowances. The first adoption starts from the
generated baseline. Inline suppression directives do not change the counts.

The `ci.yml` workflow calls `quality.yml` and includes its result in the required
`verify` check. The gate takes effect on merge and runs on GitHub-hosted runners.

### Run locally

With Python 3.11, Node 24 and npm available, install Ruff in an activated virtual
environment and run the same check as CI.

```bash
python3 -m pip install ruff==0.15.12
python3 -I scripts/quality_ratchet.py
python3 -I scripts/quality_ratchet.py --update
```

Use `--update` to create the initial baseline or record a decrease. It rejects
increases against an existing baseline. To locate the violations for a reported
file and rule, run `ruff check --ignore-noqa PATH`, `node --check PATH`, or
`npx --yes eslint@9.39.2 --config quality/eslint.config.mjs PATH` from the root.

### Enable in a venture repository

Copy `ruff.toml`, `quality/eslint.config.mjs` and `scripts/quality_ratchet.py` from
the revision you plan to call. Generate and commit your repository's own baseline
with `--update`. Add the job below to a caller workflow and include `quality` in
the `needs` of your required status job. Replace the placeholder with the full
commit SHA containing this workflow in `its-nix/os`.

```yaml
jobs:
  quality:
    permissions:
      contents: read
    uses: its-nix/os/.github/workflows/quality.yml@<full-os-commit-sha>
```

## 5. Session & outcome ledger

From [Dex Horthy's talk](https://ai.engineer/talks/-NFMsM2y0Vk-12-rules-software-factory-that-doesnt-ship), [12:24–13:10]: "learn from past sessions" and "unify your forge". The factory cannot improve what it does not measure. Before this change, T3 sessions, Hermes Kanban cards, GitHub PRs and reviews, deploys and reverts sat in separate stores with nothing linking them.

[`automation/ledger/`](../automation/ledger/README.md) is a stdlib SQLite ledger with versioned migrations. It holds tables for cards, sessions, PRs and their heads, `independent-review` rounds, CI check runs, deploys and outcomes (reverts, incidents, follow-up fixes), with each outcome traced back to the PR that caused it. Three ingest adapters feed it, each a pure parser tested on fixtures. This PR ships the GitHub one, and the other two follow:

- **GitHub:** PRs, check runs, verdict titles such as `APPROVE by codex`, `Revert` PRs and commits, and `vps` deployments.
- **T3** (follow-up PR): session metadata only, through a documented contract or a read-only, allowlisted read of T3's state DB.
- **Hermes Kanban** (follow-up PR): card status and timing only, through the native CLI.

`python3 -m automation.ledger report --since 7d --json` reports review rounds per PR, time to merge, revert rate, escaped defects, per-builder and per-reviewer stats, and tokens and cost per merged PR where available. Its JSON shape is a stable contract (`schema_version` 1) for the HTML reports and the control plane.

Shipped **disabled**: the `nixos-ledger` timer is source-only, deployment never installs it, and the database lives in `/var/lib/nix-ledger` outside the repository and recovery state. Enable and disable steps are in the [ledger README](../automation/ledger/README.md#enable-on-the-vps-operator-once).

## 7. Feature flags & experiments

Dex Horthy, *12 Rules for a Software Factory That Doesn't Ship Slop* [12:09–12:24]. Ship behind a flag, test with internal users, and read evidence before widening exposure. The venture lead's [D11 and D15](../skills/venture-lead/DOCTRINE.md#rules) govern pricing and follow-up experiments. [Founder authority](AUTHORITY.md#founder-gated-external-actions) governs exposure to real users.

### Enable the stack

The [separate Compose project](../deploy/flags/compose.yaml) runs Unleash Open Source, its Postgres instance, and a policy process on private Docker networks without published ports. The normal OS deploy leaves this project stopped. A trusted operator can enable it from a reviewed checkout on the Docker host. Use the same absolute `NIX_CLEAN_ROOT` as the clean OS deployment. The checkout and the state paths below must be controlled by the operator.

On first install, run the following as the authorized host operator with root privileges. The bootstrap creates private local files readable by the service group (GID 1000). Put one opaque ID from the application's authenticated internal-user roster on each line of `flags/internal-users`. An empty file permits list, create and metrics while denying internal activation.

```sh
: "${NIX_CLEAN_ROOT:?Set the absolute host state root first}"
(
  set -eu
  umask 077
  set -C
  root="$NIX_CLEAN_ROOT/flags"
  if [ -e "$root" ] || [ -L "$root" ]; then
    printf '%s\n' 'Flag state already exists. Use the existing deployment inputs.' >&2
    exit 1
  fi
  install -d -m 0711 -o root -g root "$root"
  install -d -m 0750 -o root -g 1000 "$root/secrets"
  install -d -m 0700 "$root/postgres"
  install -d -m 0750 -o 10015 -g 10015 "$root/run"
  openssl rand -hex 32 > "$root/secrets/db-password"
  openssl rand -hex 32 > "$root/secrets/admin-password"
  token_hex=$(openssl rand -hex 32)
  printf '*:*.%s\n' "$token_hex" > "$root/secrets/admin-token"
  : > "$root/internal-users"
  chgrp 1000 "$root"/secrets/* "$root/internal-users"
  chmod 0640 "$root"/secrets/* "$root/internal-users"
)
export NIX_CLEAN_ROOT
docker compose -f deploy/flags/compose.yaml up -d --wait
```

The state root holds the database, credentials and socket directory. Include the database and bootstrapping inputs in the operator's private backup plan for this optional project. Stop it with `docker compose -f deploy/flags/compose.yaml stop`.

### Run an internal experiment

Run [`scripts/flags.py`](../scripts/flags.py) with Python 3.11 or newer. The agent process needs access to the policy socket only. For a containerized agent, add a read-only bind of the host's `flags/run` directory at `/run/nix-flags` plus supplemental group 10015 in its opt-in deployment configuration. For a host agent, grant directory traversal and supplemental group 10015, then set `NIX_FLAGS_SOCKET="$NIX_CLEAN_ROOT/flags/run/flags.sock"`. Use a host agent account with a distinct UID from the stack services and without membership in the credential group (GID 1000). Keep the directory unwritable to clients. The trusted policy process is the sole routine writer of Unleash flag configuration. For direct operator maintenance, take the policy process offline first and restart it afterward. Keep admin credentials and Docker control with the operator.

```sh
python3 scripts/flags.py list
python3 scripts/flags.py create checkout-layout --owner engineering --venture demo --expiry YYYY-MM-DD --kind experiment
python3 scripts/flags.py enable checkout-layout --users staff-1
python3 scripts/flags.py metrics checkout-layout
python3 scripts/flags.py stale --days 30
python3 scripts/flags.py archive checkout-layout --days 30
```

New flags start disabled in every Unleash environment. Internal activation in the `default` project installs a single production strategy constrained to the requested subset of the operator's internal roster. The application must derive `userId` from authenticated identity server-side and fall back to disabled when the flag or identity is unavailable. Keep the IDs stable and retire relevant strategies before transferring an ID or removing it from the roster. Recreate the policy service after replacing the roster file to refresh its bind mount.

For evaluation counts, connect the authorized server-side application to the private `nixos-flags_backend` network and configure its Unleash SDK for the internal `unleash` service on port 4242 and a backend token scoped to the `default` project and `production` environment. The authorized operator issues the token and keeps it server-side. The CLI returns the hourly SDK evaluations Unleash received, including enabled, disabled and variant counts where reported. Compare the flag's effect with the venture's baseline outcome metric before proposing a rollout. Empty metric data means no SDK evaluations were received for the returned window. [Unleash metrics API](https://docs.getunleash.io/api/get-raw-feature-metrics)

`enable --all`, `enable --rollout PERCENT` and user IDs outside the roster exit with status 2 and print the founder-approval draft as JSON. The fields match the [approval queue](FOUNDER-APPROVAL-QUEUE.md). Save the exact `preview` as a venture draft and use the remaining fields with the existing `approval.py request` workflow. A draft carries zero authorization.

`stale` prints one Kanban card proposal per managed flag whose UTC expiry has passed or whose most recent Unleash audit event is at least the requested number of days old. The card targets the venture board and includes a stable deduplication key. Review SDK callers and metrics before running `archive`. The archive command rechecks staleness and refuses flags with enablement outside the policy's verified internal audience.

## 1. Event to work router

**Rule: forward pressure** (talk [04:03–04:24]). Incidents and requests should arrive as proposed fixes, not stack traces.

**What it does.** `automation/events/` turns events into planned work:

| Source | Normalized kind | Card | T3 fix launch |
| --- | --- | --- | --- |
| GitHub `check_run` / `workflow_run` failure on the default branch (`push`, `schedule`, `workflow_dispatch`, same-repo head only) | `ci_failure_main` | yes | yes |
| GitHub `deployment_status` `failure`/`error`, or a deploy record on stdin | `deploy_failure` | yes | yes |
| Health incident on stdin (generic contract below) or `watchdog.py` issue strings | `health_incident` | yes | only when it names a repository |
| GitHub `issues` `labeled`/`opened` with a configured label (`bug`, `feature`), from an owner, member or collaborator, or labeled by someone other than the author | `issue_bug` / `issue_feature` | yes | no (card only) |

- `router.py` is pure. It holds the `Event` model, the normalizers and `plan()`. The event key is a SHA-256 over kind, repository, project and timestamp-free identity fields. CI and deploy failures are keyed by repository and commit. The `check_run`, `workflow_run` and `deployment_status` that one failed VPS deploy emits therefore share one card and one launch. A health incident is keyed by check and optional `incident_id`. Action keys reuse `recovery.stable_key(event_key, action)`.
- Routing extends `automation/monitoring/github-webhook-routes.json` with an `event_router` section. The existing `routes[]` and `events` stay unchanged, so the native Hermes subscriptions they describe are unaffected. A repository maps to its project's board (`nix-os.yaml`) and its Lead's `hermes_profile`. `extra_routes` sends `its-nix/os`, which owns watchdog and VPS deploy incidents, to LNX's board `default`.
- **Card plan.** `hermes -p <profile> kanban --board <board> create "[event] <title>" --body-file - --assignee <profile> --idempotency-key <key> --json`. The body travels on stdin. Only validated fields (kind, repository, commit, event key) appear as plain text. Every event-controlled string goes into one JSON-encoded `BEGIN EVENT DATA` / `END EVENT DATA` block: title, evidence excerpt, links and labels. JSON encoding means no value can contain a raw newline or the end marker. The excerpt is bounded to 2,000 characters, and tokens, bearer values and `password=`-style values are redacted. Links must be GitHub run, job, issue, pull request or commit URLs without userinfo, query or fragment, and must not match a secret pattern. Issue bodies are never copied.
- **T3 fix-launch plan.** A non-LLM process cannot call `t3_thread_launch`, and `launch_guard.py begin` must remain the Lead's single go-ahead. So the existing t3-delegate mechanism is used unchanged. The card body carries a `## T3 fix launch` section with the full brief and tells the assigned Lead to delegate it with the t3-delegate skill. The executor also records the request once as `t3-launch-requests/<venture>/<card id>.json` in its state directory. The record is written to a temp file, fsynced and hard-linked into place, so it is never partial. The record holds the card id, repository, suggested branch, a `launch_guard.py begin` template and the brief. The brief follows the t3-delegate template: requirement, acceptance checks, verification oracle and expected size. It requires a **draft** PR with a `Builder:` line and says never to merge, because a non-draft PR to `main` auto-merges and auto-deploys. Its instructions contain no event text; the event data block comes last.
- **Dedupe and rate limit.** The ledger (`<state>/apply/ledger.json`, or `<state>/dry-run/` in dry-run) records seen keys for `dedupe_window_hours` (72) and the request records charged against the cap. Per-repository daily counts are derived from those records. Over `max_fix_launches_per_repo_per_day` (3), the card is still planned, and its body says the automatic launch was skipped. Kanban's `--idempotency-key` is the authoritative card dedupe. A recurrence after the window gets the open card back, if there is one. Each request record is charged once. A pending charge records the original quota day before publication. After a crash, the next event reconciles it against the published request before planning, and a recurrence onto the same open card charges nothing. If the old card was archived, a new card and launch are created.
- **Executor** (`executor.py`, dry-run by default). `plan` reads one event from stdin. `drain` applies events the receiver spooled. Apply order: card, then launch request, then ledger, all under one `flock`. A failed create records nothing, so a retry works. A crash after create replays to the same card and request file. Spooled events are re-validated and re-sanitized. A malformed one is renamed `.rejected`, and a failed one stays for the next cycle.
- **Receiver** (`receiver.py`). Accepts `POST /events/github` only. In dry-run it plans against its own ledger. In apply mode it only spools the normalized event (`<event key>.json`, atomic, exclusive). It verifies `X-Hub-Signature-256` (HMAC-SHA256 over the raw body, constant-time compare) and requires `application/json`, a Content-Length of at most 1 MB and a 10 s socket timeout. It answers `ping`, logs only the request line and status, and never logs headers, bodies or the secret. `GET /healthz` is the container health check.

**Health incident contract** (stdin, `--source health`): `{"check": "<id>", "summary": "...", "repository": "<owner/name>" | "project": "<id>", "incident_id": "<optional episode id>", "links": ["https://..."], "log_excerpt": "..."}`. Watchdog output is accepted as a JSON list of issue strings with `--source watchdog`. A deploy record (`--source deploy`) is `{"repository", "environment", "sha", "summary", "links", "log_excerpt"}`.

**Trust boundary.** Two containers in `deploy/events/compose.yaml`:
- `event-router` faces the tunnel. It has a read-only root filesystem, its own bridge network published on host loopback only, its own state directory, the spool and the secret. It has no Hermes state and no credentials, so it cannot write Kanban.
- `event-applier` holds Hermes state because `hermes kanban create` needs it. That state includes credentials such as the D17 Drive grant. The applier has `network_mode: none` and reads only re-validated spooled events.

The signature is checked before the JSON is parsed, and evidence reaches agents only inside the JSON data block.

**Ships disabled.** `event_router.activation` is `"disabled"`. `--apply` and `NIX_EVENTS_MODE=apply` are refused while it is. `deploy/events/compose.yaml` is a separate compose project. The receiver sits behind the `events` profile and the applier behind `events-apply`. `deploy-os.py` only uses `deploy/compose.yaml`, so no deploy starts it.

**Try it (no effects):**

```bash
echo '{"check":"api-health","summary":"503 for 15 min","repository":"its-nix/pulse"}' \
  | python3 -I automation/events/executor.py plan --source health --state-dir "$(mktemp -d)" --show-plan
```

**Enable procedure (orchestrator, after merge):**

1. Check that every routed board and Lead profile exists in the running stack (`hermes kanban boards list --json --all`, `hermes profile list`). The routes come from `nix-os.yaml`, the previous-deployment manifest, so fix `routes[]` / `extra_routes` by PR first if any are missing.
2. Create the secret file on the host as root, mode 0400, owned by the receiver uid: `$NIX_CLEAN_ROOT/events/webhook-secret` (random, at least 16 bytes, one trailing newline allowed). Create `$NIX_CLEAN_ROOT/events/{receiver,applier,spool}/` owned by the Hermes uid.
3. Start the receiver in dry-run: `docker compose --env-file <pinned deployment env> -f deploy/events/compose.yaml --profile events up -d`. Set `NIX_EVENTS_USER` to the uid:gid that owns `$NIX_CLEAN_ROOT/hermes` and `NIX_EVENTS_RELEASE` to the deployed release checkout. It is published on `127.0.0.1:18650`.
4. Expose only the path `/events/github` through the existing tunnel to `127.0.0.1:18650`. Keep it separate from the reviewer's `/github` route, and leave the reviewer's ports untouched. Then add a repository webhook on each routed repository: content type `application/json`, the same secret, and events Check runs, Workflow runs, Deployment statuses and Issues.
5. Watch dry-run receipts (`docker logs nixos-event-router`, `$NIX_CLEAN_ROOT/events/receiver/dry-run/ledger.json`) for a day. GitHub does not retry failed deliveries on its own. After a 5xx, redeliver by hand from the webhook's Recent Deliveries page.
6. To act: merge a PR that sets `event_router.activation` to `"enabled"`, then restart with `NIX_EVENTS_MODE=apply` and `--profile events --profile events-apply`. Confirm that `/opt/hermes/.venv/bin/hermes` exists in the image (the applier's `PATH` points there). Disable by stopping the applier or setting the mode back to `dry-run`. The ledger and request files are state; never delete them to force a replay.

**Follow-ups.** Collector-snapshot adapter (blocked or stale tasks are already covered by `recovery.py`'s approval-gated planner). A scheduled job that pipes `watchdog.py` issues into `--source watchdog`. Lead-side automation that consumes `t3-launch-requests/` without a dispatcher run.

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

Always pass `--preview`: without it the run would advance the digest snapshot the cron relies on. The page is written with private (0600) permissions because it holds founder decisions and revenue figures; the host job reads it as the same user. `--html` refuses `-`, the digest snapshot, its lock, directories and any existing file that is not a Show Me page, before anything runs. The host job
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

## 9. Factory control plane

Talk [13:33–13:52]: one place to see incoming events, running sessions, plans, PRs in review, blocked work and the schedule.

- **Built:** a read-only aggregator plus a static page renderer in [`automation/control/`](../automation/control/README.md). It reads founder approval receipts, GitHub open PRs with their latest check runs, Kanban cards by status, Hermes cron jobs and the host health snapshot. It produces one normalized `snapshot.json` (documented schema) and a self-contained `index.html`: needs-founder (revenue-blocking first), blocked cards, PRs by review state, running sessions, incoming events, recent incidents and the schedule.
- **Placeholders:** the event-router queue and session-ledger report are consumed through JSON contracts in `automation/control/contracts.py`, with fixtures. Until those modules land, their sections show as unavailable.
- **Safety:** every source is optional and fails to `unavailable`. There are no Hermes CLI calls, Kanban SQLite is opened immutable, and private fields (approval previews and effects, card bodies, cron errors) are never copied. All HTML is escaped, with no scripts and a CSP that forbids external loads.
- **Enable:** a host systemd timer (`automation/control/systemd/`), not installed by deploy and a no-op without `/etc/nixos/control-plane.json`. It writes `/srv/nix-clean/control`. No server is included. The README lists the private viewing options for a later approved step.
- **Tests:** `tests/test_control_plane.py`.
