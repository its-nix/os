# Rotating independent reviewer

`reviewer.mjs` refreshes the GitHub App installation's repository list on each reconciliation sweep. It publishes the
`independent-review` check for open, non-draft PRs whose head is in the same repository and whose base
is that repository's default branch. New check runs are bound to the repository, PR and base.
Existing decisions in `its-nix/os` with a matching policy and base remain valid.

- **Selection.** One reviewer per head SHA, chosen pseudo-randomly from the eligible subscription pool, keyed by the head SHA and a secret seed, so reruns keep the same reviewer and a builder cannot predict it. The PR's builders are excluded: `Builder: <provider>` lines, which `skills/t3-delegate` requires, or co-author trailers. Several builders are all excluded while at least two reviewers remain; if naming them would leave fewer, nobody is excluded, so a builder cannot pick its reviewer. An unavailable provider falls through to the next. If none answers, the check fails.
- **One full review, then follow-ups.** A change gets one full review. The model returns findings as JSON, each graded `critical`, `high`, `medium` or `low`. Code sorts them and decides: every `critical` finding blocks (security hole, exposed secret, lost user data, weakened safety property), plus the first `REVIEW_MAX_BLOCKING` `high` ones (default 3; 0 lets only criticals block; set it in `reviewer.env` and recreate the container). Everything else is a note, at most five listed. The model's own verdict word does not decide; an incomplete review, or a rejection that names nothing, still fails.
- **Kept approvals.** When a new head or a moved base leaves the PR diff's inline patches exactly as approved (same files and patches, ignoring only hunk start lines; PRs with patchless files are never kept across base movements) under the same policy and the same founder-accepted risk, the approval is kept without a model call. Any other change after an approval gets a full review.
- **Follow-up.** After a rejection, the open findings are recorded in a comment at the end of the check summary. A later push is only checked against them: the model may mark each one resolved or disproved, with evidence, and nothing new can be added. A new bug in a fix commit is therefore not looked for. A follow-up relies on the grading of its full review, including any risk accepted then. A full review happens again when the previous verdict was an approval, when the policy or base branch differs, on `/review`, when any file lacks an inline patch, when the change grew by more than `REVIEW_MAX_FIX_LINES` changed lines (default 400) since its full review, when the open list cannot be read, or when the follow-up cannot fit the prompt. A large change's follow-up narrows the inline diff to the cited files while keeping read-only access to the repository checkout; if a full re-evaluation is needed, ask for `/review`.
- **Carried findings.** A full review after a rejection is told the open findings (or, for a rejection recorded before this format, its text, failing closed if the newest one exceeds 32,000 characters). A failed review also pauses automatic branch updates.
- **Shared rules.** A full review also reads the engineering rulebook from `its-nix/kit` as guidance. See [RULES.md](RULES.md).
- **Isolation.** It runs in `nixos-reviewer`: the pinned T3 image, but its own container, network (`nixos-review`) and login home (`/srv/nix-clean/reviewer/home`). Builders in `nixos-t3` can't read its logins or its App key. No ports.
- **Untrusted input.** It prepares a cached, detached, hookless shallow checkout of the PR head (`core.hooksPath=/dev/null`, `core.fsmonitor=false`, credentials passed only via transient environment headers) under `REVIEW_REPOS_DIR` (default `/tmp/reviewer-repos`), resets it with `git reset --hard && git clean -fdx` before and after each provider run, and invokes each CLI as uid 10010 with read/search-only tools (Codex uses `--sandbox read-only` with shell/exec/apps/web tools disabled and the checkout-jailed `readonly-mcp.mjs` reader; peer CLIs deny `/var/lib/t3` external reads, shell execution, file writes and PR hooks).
- **Key isolation.** The orchestrator (root in the container, only SETUID/SETGID/CHOWN/KILL) reads the App key, selection seed and webhook secret (root-owned files with mode 0400 in the read-only secrets mount). Reviewer CLIs run as uid 10010. Published summaries are redacted for anything token-shaped.
- **Protected paths.** `its-nix/os` uses its deployed [CODEOWNERS](../../.github/CODEOWNERS), which has listed no paths since 2026-11-30 (founder decision for speed). In other repos, the reviewer reads the first available `.github/CODEOWNERS`, `CODEOWNERS` or `docs/CODEOWNERS` from the default-branch commit being reviewed. If no file exists, there are no protected paths. Matching paths (including both names of a rename) require a founder approval file at `/run/reviewer-approvals/<sha>` in the container. The exact commit SHA is the shared key across repositories. The reviewer waits for the file before invoking a model. See the [approval command](../../docs/AUTHORITY.md#durable-changes-code-skills-workflows-deployment-config).
- **Repository review policy.** An optional `.github/nix-review.md` adds repository-specific criteria to the prompt. The reviewer reads and escapes this trusted text from the exact default-branch commit. The core review and tool restrictions still apply. Files over 8 KiB are ignored.
- **Risk tier.** In `its-nix/os` the reviewer reads `automation/risk/rules.json` from the exact default-branch commit and classifies the compare diff as `low`, `medium` or `high` (same rules as the CI `risk` job; see [Factory infrastructure](../../docs/FACTORY-INFRA.md#4-risk-tiered-change-gate)). A `high` PR gets an extra prompt block that focuses on data loss, irreversibility, rollback correctness and backward compatibility. Every verdict's `Reviewer:` line shows the tier. If the file is missing, no tier is shown. If it is unreadable or invalid, the PR is reviewed as `high`. Other repositories have no tier.
- **Known limits.** Reviewer CLIs run as uid 10010; the App key, webhook secret and seed stay `0400 root:root`, forks are excluded, and published text is redacted. Don't place secrets in world-readable container files or configure MCP servers in the reviewer home. Prompts are passed via `stdin` (or a temporary outside-checkout scratch file for oversized Antigravity prompts), supporting single-pass prompts up to 300 KB and multi-group diffs up to 2 MB across fewer than 250 files (staying strictly below GitHub's 300-file compare truncation limit). The builder is self-declared: a PR declaring several builders excludes none, and a false declaration lets the builder's own provider review in a fresh, separate session. Model rejections need a new commit.
- **Check identity.** It publishes as a dedicated GitHub App. Public repository rulesets can require the check from that App's id, which builder tokens cannot impersonate.

## One-time setup (founder)

1. Create the `nix-reviewer` GitHub App under `its-nix` and disable its webhook. Grant **Checks**, **Pull requests** and **Contents** read and write access, plus **Metadata** and **Commit statuses** read access. Generate a private key. For an existing installation, approve any new permissions.
2. **Key and id** on the VPS as root:
   ```bash
   install -m 0400 -o root -g root ~/nix-reviewer.private-key.pem /srv/nix-clean/reviewer/secrets/app.pem
   sed -i 's/^# REVIEW_APP_ID=.*/REVIEW_APP_ID=<app id>/' /srv/nix-clean/reviewer/reviewer.env
   # recreate (not restart) so the edited env file is read:
   docker compose -p nixos --env-file /srv/nix-clean/deployment.env -f /opt/nix-clean-source/deploy/compose.yaml up -d reviewer
   ```
3. **Subscription logins inside the reviewer**. These are separate from T3's, so a builder can never reuse a reviewer session.
   ```bash
   docker exec -it -u t3 nixos-reviewer claude                      # /login (Claude Pro)
   docker exec -it -u t3 nixos-reviewer codex login --device-auth   # ChatGPT Plus
   docker exec -it -u t3 nixos-reviewer opencode auth login         # provider "OpenCode", paste the OpenCode Go key
   docker exec -it -u t3 nixos-reviewer grok                        # SuperGrok sign-in
   docker exec -it -u t3 nixos-reviewer agy                         # Google AI Pro: open the printed URL, paste the code back
   ```
   A provider without a working login simply drops out of rotation. OpenCode reviews always go to the OpenCode Go endpoint (`https://opencode.ai/zen/go/v1`), never pay-as-you-go; the default model is `opencode/kimi-k3.1-pro`. To change it, set `OPENCODE_REVIEW_MODEL` in `reviewer.env` to another id from the Go model list.
4. Configure a ruleset on each public repository's default branch with an empty bypass list.
   - require a PR
   - block force pushes and deletion
   - require status checks `verify` (GitHub Actions) and `independent-review` (the App), up to date
   - leave CODEOWNERS approval and required approving reviews disabled

   Then enable repository auto-merge.
5. For organization-wide review, install the App on all `its-nix` repos. In GitHub, go to **Settings → GitHub Apps → nix-reviewer → Configure** and set **Repository access** to **All repositories**.

## Operate

`docker logs nixos-reviewer` shows one line per failure (never PR contents). Each check run's summary names the reviewer, the excluded builder and any providers skipped. To take a provider out of rotation, edit `REVIEW_POOL` in `reviewer.env` and recreate the container with the same `docker compose … up -d reviewer` command as in step 2 (a plain restart keeps the old environment).

### GitHub App webhooks

GitHub sends HTTPS POST requests to Tailscale Funnel on port 10000. Host `tailscaled` proxies
`/github` to the reviewer's Unix socket. The container publishes no host ports and keeps its
separate network. Deploy creates a root-owned `reviewer/run` directory (0750) under
`NIX_CLEAN_ROOT` and bind-mounts it at `/run/nix-reviewer`. The reviewer creates the socket with
mode 0600. Set `REVIEW_WEBHOOK_SOCKET` in `reviewer.env` to change the in-container absolute
socket path and adjust the host Funnel target to match. Tailscale 1.104 strips the mounted prefix
when proxying, so the reviewer accepts `POST /github` and the forwarded `POST /`.
[Tailscale 1.104.5 proxy implementation](https://github.com/tailscale/tailscale/blob/v1.104.5/ipn/ipnlocal/serve.go#L1279-L1284)

The receiver limits the raw body to 1 MiB and verifies `X-Hub-Signature-256` with HMAC-SHA256 and a
constant-time comparison before parsing JSON. Bodies, signatures and the secret stay out of logs.
Verified deliveries queue a re-check only. The reviewer ignores uninstalled repositories and
reads the current PR, review and merge state from the GitHub API. Completed check events without
PR numbers trigger an exact head SHA lookup among the repository's open PRs. The queue coalesces
duplicate hints, runs evaluations serially and returns 503 if the pending hint limit is reached.
Replaying a signed delivery can only request another API re-check.

An initial sweep and a sweep every 30 minutes (`REVIEW_RECONCILE_INTERVAL_MS`, default
`1800000`) pick up missed deliveries and refresh the installation's repository list. GitHub
does not automatically redeliver failed deliveries. When the secret is absent, invalid or the
socket cannot start, the reviewer polls every 60 seconds (`REVIEW_INTERVAL_MS`, default
`60000`). [GitHub failed delivery behavior](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)

**Enable after founder confirmation**

1. Deploy this version so the socket directory and mount exist. On the VPS, create the secret as
   root, then restart the reviewer to load it. The command uses the standard `NIX_CLEAN_ROOT`.
   ```bash
   sudo sh -c 'umask 377; set -C; openssl rand -hex 32 > /srv/nix-clean/reviewer/secrets/webhook-secret'
   sudo docker restart nixos-reviewer
   ```
2. On the VPS, enable Funnel for port 10000 and verify the mapping. This uses a different port
   from the existing tailnet-only Serve on 8443. [Tailscale Funnel CLI](https://tailscale.com/docs/reference/tailscale-cli/funnel)
   ```bash
   sudo tailscale funnel --bg --https=10000 --set-path=/github unix:/srv/nix-clean/reviewer/run/webhook.sock
   sudo tailscale funnel status
   ```
3. In GitHub, open **Settings → Developer settings → GitHub Apps → nix-reviewer → General**.
   Under **Webhook**, select **Active**, enter
   `https://nix-os.tailee691f.ts.net:10000/github` and set **Secret** to the hex string from
   `reviewer/secrets/webhook-secret`. Keep that value in GitHub and the root-only file. Under
   **Permissions & events**, subscribe to **Pull request**, **Pull request review**, **Check run**
   and **Check suite**.
4. Trigger a subscribed event. In the App settings, open **Advanced → Recent Deliveries**, select
   the delivery and click **Redeliver**. Check for a 204 response.
   [GitHub App redelivery steps](https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/redelivering-webhooks#redelivering-github-app-webhooks)

**Disable** the webhook under **General** in the GitHub App settings. Remove only its Funnel
mapping, then remove the secret and restart the reviewer to resume short-interval polling.

```bash
sudo tailscale funnel --bg --https=10000 --set-path=/github off
sudo tailscale funnel status
sudo rm /srv/nix-clean/reviewer/secrets/webhook-secret
sudo docker restart nixos-reviewer
```

### Usage-limit cooldowns

When a provider CLI reports a usage limit, the reviewer skips that provider across PRs until its reported reset. A missing or unreadable reset time defaults to one hour. Cooldowns range from one minute to seven days. The reviewer keeps the existing seeded order and builder exclusions, and check summaries list limit skips with their UTC reset times.

The deploy creates a private `reviewer/state` directory and mounts it at `/var/lib/reviewer`. The reviewer writes `cooldowns.json` there atomically, so cooldowns survive restarts and container recreation. `REVIEW_STATE_DIR` can point to another private, writable directory.

If every eligible provider is cooling, the reviewer schedules a PR re-check at the earliest
reset, with at least one minute between attempts. Other `No reviewer available` checks keep
the 30-minute retry interval. These timers enqueue work even when no webhook arrives. After a
restart the initial sweep reconstructs timers from the App's current check runs in GitHub.

## Merge behavior

- **Public repositories** (`os`, `algua`, `meabeclick`, `dsio`). Auto-merge is armed only where the default branch's rules require `independent-review` from this App (`integration_id` = the App id) with strict up-to-date checks (read each poll from the branch rules API); a rule accepting any source would let a PR's own Actions job satisfy it. A public repo without that rule, or whose rules cannot be read, is handled like a private one (self-merge after this review and green CI): otherwise an armed PR could merge on the repo's other required checks alone. Where the rule exists, the App arms GitHub squash auto-merge on eligible PRs without a `hold` label. The ruleset requires `verify` and the App's `independent-review` on an up-to-date head. The App updates an armed branch that falls behind if its review passed or is still pending. A draft stays open. A `hold` label disarms auto-merge on the next poll, so a PR whose checks finish before that poll can still merge.
- **Private repositories** (`kit`, `nixvert`, `knowledgebase`, `gaitid`, `pulse`, `token-optimizer`, `stt`). GitHub Free does not enforce the reviewer check on private repos. This is a soft gate for the App's own merges. The founder or a token with sufficient permissions can still merge manually. The App disarms GitHub auto-merge it previously enabled and squash-merges directly only after its own check passes for the exact PR head and current base, any required founder approval is present, and CI is green. At least one non-reviewer app check run or bot commit status must exist on the head. Every app check run must be completed with `success`, `neutral` or `skipped`, and the latest commit status from each non-reviewer bot and context must be `success`. If a rerun leaves a failed check run on the head, the PR needs a new head. The App re-reads the live PR immediately before merging and requires unchanged head and base, an open and mergeable PR, no draft and no `hold` label. GitHub's merge endpoint pins the head SHA. A base change after that final read can still race the request.
- **No CI.** Private PRs without CI (currently typical in `gaitid` and `stt`) are review-only by default. After a passing review, the App comments once on the PR that CI is required for automatic merging. Set `REVIEW_ONLY_REPOS` in `reviewer.env` to a comma-separated list of full repository names to keep those repos review-only even when CI is present. Recreate the container after an env change.

## Reliability and review requests

The service now discovers open PRs into a durable fair queue, with three workers by default
(`REVIEW_CONCURRENCY`, clamped to 1–4). Jobs for one PR never overlap; calls sharing one
provider login are serialized. Metadata-only pending jobs survive restart in `pending-reviews.json`.
Logs contain allowlisted lifecycle metadata, provider durations, categorized failures, and a
minute-by-minute backlog age report. PR content, prompts and credentials are excluded from logs.
Queued and excluded checks explain progress without granting approval.

Repository writers, maintainers and admins can post `/review` to request a fresh review of the
current head/base, or `/review status` for the current App check state. Commands are refetched
and permissions verified through GitHub; edited commands and duplicate deliveries are ignored.
A fresh request posts a pending check before acceptance and suppresses the App's own merge path
until its fresh verdict is complete. Requests survive restarts. Subscribe to `issue_comment`
for immediate delivery; a one-minute comment polling fallback also discovers commands posted
after this feature's first deployment. The fallback uses existing PR comment access and does
not require changing the App webhook settings. Comment discovery API failures are logged; rejected commands do not disclose authorization diagnostics.

Provider timeout, authentication, process and invalid-output failures have separate persisted
exponential backoff (1–30 minutes), alongside the existing quota cooldowns. Head/base movement
schedules an immediate live-state recheck. An old verdict is never reused for the changed base.

Same-repository stacked PRs are reviewed against their selected base. Policy is still pinned to
the default branch; every automatic merge, branch update and auto-merge arming path remains
restricted to default-branch PRs. Drafts and forks remain excluded. Large text diffs, and smaller
ones whose encoded prompt does not fit, are reviewed in bounded file groups followed by
cross-file synthesis; all groups and the final coverage attestation must be valid. Each group supplies structured cross-file contract evidence
for synthesis. A review has a 20-minute overall budget in addition to per-call timeouts. Non-deleted files without inline GitHub compare patches (such as large lockfiles or renames) include a placeholder note in the prompt and remain inspectable in the repository checkout; patchless deletions, incomplete or potentially truncated file lists (250 or more files), oversized individual patches, or exceeded total/group budgets are refused explicitly. No PR code is executed.

Review prompts include bounded, escaped current-head CI metadata and discussion evidence.
All check text and discussion claims remain untrusted; unavailable evidence never means CI
passed. Findings carry stable IDs, with optional per-finding resolution evidence. The existing
mandatory prior-blocker carry-forward and merge gates remain in force.

Run all service tests with `node --test deploy/reviewer/*.test.mjs`. Deployment copies every
non-test runtime module and recreates the reviewer whenever one changes. Detailed module
contracts are in OBSERVABILITY.md, SCHEDULER.md, TRIGGERS.md, EVIDENCE.md and COVERAGE.md.
