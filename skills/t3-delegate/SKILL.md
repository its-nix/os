---
name: t3-delegate
description: "Use when a venture lead or LNX needs code written, fixed or reviewed in a repository: delegate it to a T3 coding thread and track it to PR evidence."
license: MIT
---

# Delegate coding to T3

T3 Code runs the coding harnesses (Claude Code, Codex, OpenCode, Grok, Antigravity) in its own isolated container. You reach it through the `t3` MCP server (tools named `t3_*` and `pull_request_*`). You never run code changes in the Hermes runtime yourself.

## Launch (idempotent)
1. **Preflight.** Run `hermes -p <your-profile> mcp test t3`. It must report `Connected`. If the command fails or does not report `Connected`, block the card with the error and do not launch.
2. **Project.** Use `t3_project_list`. If the repository isn't there, `t3_project_clone` it (GitHub URL), then `t3_project_create` on the cloned checkout. Keep its `projectId`.
3. **Launch guard.** Run `python3 scripts/launch_guard.py begin --venture <venture id> --card <card id> --project <projectId>` (LNX uses its own profile name as the venture id). Exit 0 with `"action": "launch"` records the intent and is the only go-ahead; it returns the `project`, `branch`, `attempt` and `clientRequestId` that steps 4 and 5 must use verbatim. Exit 3 means a launch already exists: do what its `next` says and never call `t3_thread_launch` with a new request id for this card. This holds after a restart, a retry and a lost reply.
   - **Lost reply or crash after `begin`** (exit 3, `"action": "replay_launch"`): only if you are still in the same T3 MCP session that made the original call, replay the same `t3_thread_launch` with the same `projectId`, branch and `clientRequestId`; T3 derives the thread id from that key within that session and returns the existing thread. Then run `launched` with the result. If the session changed (credential renewal, restart) or you cannot tell, do not replay: search for the card id, read any match and record it with `launched`.
   - **Expired order** (`"action": "reconcile"`): the hold window passed, so never replay. Search, read and record any match; recover only if nothing is found.
   - **Thread already recorded** (`"action": "read_thread"`): read it with `t3_thread_read` and continue with `t3_thread_send`.
   - **Replacing a dead launch.** Read it first, then `begin --recover --attempt <attempt you read> --reason "<what you read>"`. It archives the old attempt (thread, provider, link, branch) in the record, starts a new branch `-r<n>` with its own `clientRequestId`, and refuses a stale `--attempt`, so two recoveries from the same old thread cannot both launch. Only when an attempt has no recorded thread and its replay cannot succeed, run `t3_thread_search` for the card id and add `--confirm-no-thread` if nothing is found. The guard rejects the flag if a thread was recorded since, and until the attempt is 30 minutes old (replays are offered only in its first 15 minutes), because a timed-out launch may still be accepted.
   - The record is shared across the root and every venture profile, so run the guard from wherever you are.
4. **Launch** with `t3_thread_launch`:
   - `projectId`: the one passed to `begin`
   - `clientRequestId`: the one `begin` returned, verbatim (it makes a replay after a lost reply idempotent)
   - `title`: `"<card id>: <short goal>"` (it lets a human find the thread; the guard does not depend on it)
   - `runtimeMode: "full-access"`; the container is the boundary
   - `workspaceStrategy`: `{type: "worktree", branch: <the "branch" the guard returned, verbatim, including any -r<n>>, baseRef: "origin/main", startFromOrigin: true}`, so every task gets its own worktree
   - `modelSelection`: from `orchestrator_capabilities`. Codex or Claude for ordinary work, a second, different provider for review.
   - `message`: the brief below, and *"open a PR with these acceptance checks in its description; do not merge"*. Require a line `Builder: <provider instance id>` (e.g. `Builder: codex`) in the PR description so the independent reviewer can exclude the authoring provider.
5. In the same step run `python3 scripts/launch_guard.py launched --venture <venture id> --card <card id> --attempt <attempt> --thread-id <threadId> --project <projectId> --branch <branch> --provider <provider> --link <thread link>` and put the thread id and link on the Kanban card. `launched` is refused if the project or branch differs from what `begin` issued for this attempt, or if the thread id belongs to an earlier attempt. If the launch call failed or its reply was lost, run `begin` again and follow its `next` (step 3); never relaunch on your own.

## Brief template
Put these in the launch `message`. Keep it short; a delegate that cannot fill a line asks on the thread.
- **Requirement** verbatim, and the **acceptance checks**.
- **Verification oracle.** Name the check that existed before this change (existing test suite, CI job, fixture or command). Do not edit, delete or loosen an existing test or assertion in the same PR; changing one needs the PR title to carry `test-change` and say why. New tests are fine.
- **Before/after evidence** for any user-visible change: one observation before, one after, and the command or steps to repeat it. Use synthetic data and redact captures.
- **Expensive to reverse?** Ask "what would be expensive to reverse?" Only when the answer is persisted state or an external contract (schema, migration, public API, outbound message), the PR body must include a migration and rollback sketch. Cosmetic or internal changes need none.
- **No planning documents.** Do not commit plans, design notes or progress files. The plan, decisions and rollback live in the PR body.
- **Expected diff size.** State it in lines and files. If the real diff is far larger, say so in the PR body and split or justify it; size alone is a review flag.
- **Review payload.** Before asking for review, check the diff the reviewer App will receive. Use the PR's own SHAs, never local ref names: `gh api repos/<owner/name>/compare/<base sha>...<head sha> --jq '{files: (.files|length), no_patch: [.files[]|select((.patch // "") == "")|.filename], chars: ([.files[].patch // ""|explode|length + (map(select(. > 65535))|length)]|add)}'` (`chars` counts UTF-16 units, as the App does). The reviewer refuses an empty diff, 250+ files, any file in `no_patch`, or more than 100,000 `chars` (`python3 scripts/review_readiness.py payload < compare.json` applies the same rules). Split by independently testable behavior, never by layer. When a PR depends on an already-merged one, name the merged path and symbol in the PR body and include a test that calls across the boundary; the reviewer sees only this diff.
- **Risky transitions first.** When the change touches persisted state, recovery, queues or ordering, put the riskiest transitions in the acceptance checks up front (e.g. a restore of an older format, a record that changes between check and use, a request whose execution record is missing). Reuse existing regression tests as the model.
- **Task packs.** List the task packs selected for this worktree (core packs are always present). Skills outside them are not available; do not tell the delegate to use one.

## Follow and verify
- `t3_thread_wait` (bounded) or a later `t3_thread_read`. If T3 restarted, read the thread before resending anything.
- Completion evidence is `pull_request_read` showing the PR, its head SHA and **green required checks**, plus the independent review result. The thread saying "done" is not evidence.
- **Classify `independent-review` first.** Before forwarding any red check, read the newest `independent-review` run with `pull_request_read`, then run `python3 scripts/review_readiness.py route --pr-head <PR head sha> --run-head <run head sha> --status <status> --conclusion <conclusion> --title "<title>"`. Its routes take precedence over forwarding CI failures:
  - `stale`: the run belongs to a superseded head; ignore it.
  - `founder`: protected paths need a founder approval for this exact head. Tell the founder once per head; never send it to the builder.
  - `builder-split`: the reviewer refused the diff (usually size). Send the reason to the builder to split or shrink.
  - `builder-fix`: send the findings to the builder and ask for a test or rebuttal per finding.
  - `wait`: a review is in progress or not started (about a minute), or the App will re-run it itself (no reviewer available, base or head moved). A "checks failed" notice is not a verdict.
  - `read`: an unrecognized result; read its summary before acting.
- Other failed checks (CI): send the failure to the same thread with `t3_thread_send`, so one task maps to one thread and one PR.
- Merging follows the repository's ruleset (independent review plus required checks, then auto-merge). Never merge by hand to bypass a red check, and never edit the files that define the checks or reviewer.

## Outcome receipt
When the PR is open and again when its state changes, record the evidence and paste the output of `python3 scripts/launch_guard.py receipt --venture <venture id> --card <card id>` as a comment on the Kanban card:

    python3 scripts/launch_guard.py complete --venture <venture id> --card <card id> --attempt <attempt> --pr <PR URL> \
      --ci pending|green|red|n/a --review pending|approved|changes-requested|n/a \
      --merge open|auto-merge-armed|merged|closed|n/a --deploy pending|deployed|failed|not-applicable \
      --evidence "<what you observed, e.g. the before/after command and its result>"

The receipt carries thread, provider, branch, PR, CI and review state, merge and deploy state, and verification evidence. Take CI, review and merge from `pull_request_read`, never from the thread's own claim. `complete` can be rerun as states advance (for example `--merge merged`). A different PR for the same card is a recovery.
