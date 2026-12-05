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
3. **Launch guard.** Choose the orchestration pattern with the NixKit `orchestration` skill (default `direct`; you own the outcome whichever you choose). Save the original instruction (the founder's or card's words, unchanged) to a file outside any checkout. Run `python3 scripts/launch_guard.py begin --venture <venture id> --card <card id> --project <projectId> --instruction-file <file> --acceptance "<objective check>" [--acceptance ...] --pattern <names>` (LNX uses its own profile name as the venture id). Each acceptance check is a command, test or measurable observation. Parallel implementations are separate cards: the guard gives each its own branch, so each gets its own worktree, and refuses with exit 4 (`"action": "choose_branch"`, nothing launched) a `--branch` that another card holds until its PR is merged or closed. Exit 0 with `"action": "launch"` records the intent and is the only go-ahead; it returns the `project`, `branch`, `attempt` and `clientRequestId` that steps 4 and 5 must use verbatim. Exit 3 means a launch already exists: do what its `next` says and never call `t3_thread_launch` with a new request id for this card. This holds after a restart, a retry and a lost reply.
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
   - `modelSelection`: select a Codex instance from `orchestrator_capabilities` and use native patch edits on T3. The trusted pack is mounted at `/opt/nixkit`. Register the implementation session before editing.
   - `message`: start with the original instruction exactly as in the instruction file, then the brief below and its Merge conditions verbatim, the intended PR base and the acceptance checks exactly as given to `begin`. Write the message to a file first and send that file's text unchanged. Have the implementation thread install the clone's pre-push hook and run NixKit pre-push-review's `begin` command in the clean worktree before editing. Keep the requirements file outside the checkout. Use upstream Superpowers for development, independent review, remediation and verification. Use that instruction file as the pre-push-review requirements file, so the reviewer judges against the original words. Open the PR after the reviewed push. Include a separate `Builder: codex` line, an `Orchestration: <names>` line, a `## Acceptance criteria` section with the checks and their results, and the line printed by pre-push-review `attest` (replace it after every reviewed push) in its description. CI requires the last two for medium- and high-risk changes; a PR opened from any other checkout gets them the same way, by running pre-push-review `review` and then `attest`. The guard checks the message file you supply and the attestation you paste; like the hook, it trusts the cooperating host. Own the PR through CI and merge unless the brief requires a draft or hold.
5. In the same step run `python3 scripts/launch_guard.py launched --venture <venture id> --card <card id> --attempt <attempt> --thread-id <threadId> --project <projectId> --branch <branch> --message-file <the message file> --provider <provider> --model <bare model ID, exactly as pre-push-review attest prints it in builders=, e.g. gpt-6.2-sol> --link <thread link>` and put the thread id and link on the Kanban card. `launched` is refused if the project or branch differs from what `begin` issued for this attempt, if the thread id belongs to an earlier attempt, or if the message does not contain the original instruction and every acceptance check verbatim. A refused message means the delegate got a paraphrase: send the exact text on the thread with `t3_thread_send`, then record `launched` with that text. If the launch call failed or its reply was lost, run `begin` again and follow its `next` (step 3); never relaunch on your own.

## Brief template
Put these in the launch `message`. Keep it short; a delegate that cannot fill a line asks on the thread.
- **Requirement** verbatim (the original instruction, never a paraphrase), and the objective **acceptance checks**.
- **Orchestration.** The pattern you chose. Inside the thread, the delegate may use further patterns from the NixKit `orchestration` skill when they remove a named risk, and must forward the same original instruction to any sub-agent.
- **Verification oracle.** Name the check that existed before this change (existing test suite, CI job, fixture or command). Do not edit, delete or loosen an existing test or assertion in the same PR; changing one needs the PR title to carry `test-change` and say why. New tests are fine.
- **Before/after evidence** for any user-visible change: one observation before, one after, and the command or steps to repeat it. Use synthetic data and redact captures.
- **Expensive to reverse?** Ask "what would be expensive to reverse?" Only when the answer is persisted state or an external contract (schema, migration, public API, outbound message), the PR body must include a migration and rollback sketch. Cosmetic or internal changes need none.
- **No planning documents.** Do not commit plans, design notes or progress files. The plan, decisions and rollback live in the PR body.
- **Expected diff size.** State it in lines and files. If the real diff is far larger, say so in the PR body and split or justify it; size alone is a review flag.
- **Independent review.** At the upstream review step, run the installed pre-push-review skill's `review` command for the intended remote and branch. Register every contributing session. The Git hook reuses the local result for the same reviewed changes. Keep the full review on the development host.
- **Risky transitions first.** When the change touches persisted state, recovery, queues or ordering, put the riskiest transitions in the acceptance checks up front (e.g. a restore of an older format, a record that changes between check and use, a request whose execution record is missing). Reuse existing regression tests as the model.
- **Task packs.** List the task packs selected for this worktree (core packs are always present). Skills outside them are not available; do not tell the delegate to use one.

### Merge conditions

- Preserve the checks that judge the change. Never weaken CI or bypass a failed check to merge. Send CI failures to the owning thread. Use upstream receiving-code-review for review findings. Changes to the reviewed range require another local pass.
- Before arming automatic merge, confirm the live PR head and target match the local review and the ruleset requires the repository's expected deterministic CI. Use native squash auto-merge pinned to the head. Leave drafts and PRs labeled `hold` open. Disarm auto-merge before applying a hold or retargeting a PR, and revalidate review and checks before rearming.
- Where native auto-merge is unavailable, the existing owning thread waits for all expected CI checks to succeed for the reviewed head, re-reads draft, hold, head and base, and squash-merges with a matching head constraint. Missing checks or unverifiable review evidence keep the PR open.

## Follow and verify
- `t3_thread_wait` (bounded) or a later `t3_thread_read`. If T3 restarted, read the thread before resending anything.
- Completion evidence is `pull_request_read` showing the PR, its head SHA and **green required checks**, plus the independent review result. The thread saying "done" is not evidence.


## Outcome receipt
When the PR is open and again when its state changes, record the evidence and paste the output of `python3 scripts/launch_guard.py receipt --venture <venture id> --card <card id>` as a comment on the Kanban card:

    python3 scripts/launch_guard.py complete --venture <venture id> --card <card id> --attempt <attempt> --pr <PR URL> \
      --ci pending|green|red|n/a --review pending|approved|changes-requested|n/a \
      --merge open|auto-merge-armed|merged|closed|n/a --deploy pending|deployed|failed|not-applicable \
      [--review-attestation "<the Independent-review line from the PR>" --head <PR head SHA>] \
      [--risk-tier low|medium|high] [--tokens N] [--cost-usd X] \
      --evidence "<what you observed, e.g. the before/after command and its result>"

Each transition to `--review approved` needs a fresh `--review-attestation` for the PR head (pass `--head`), naming a reviewer that is neither a builder nor the model recorded at `launched`; recording another review state clears the old attestation. `--merge merged` needs `--ci green` and an approved review. Only when the CI `risk` job rated the PR low (docs or tests only) may you record `--risk-tier low` with `--review n/a`, or `--ci n/a` where the repository has no CI. Record `--ci red` and `--review changes-requested` when they happen: they count as verification failures for the improvement loop. Add tokens and cost when the thread reports them. The receipt carries thread, provider, model, pattern, branch, PR, CI and review state, merge and deploy state, independent reviewer, verification failures and verification evidence. Read CI and merge state from GitHub. Verify the local review command's successful output for the same head and target in the implementation thread. `complete` can be rerun as states advance (for example `--merge merged`). A different PR for the same card is a recovery.
