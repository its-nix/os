# Refactor capabilities register

Every capability the refactor plan relies on is listed here with a verdict. The plan may call something "native" only if it has a **verified** row. Custom code is allowed only for a gap recorded here as **not supported**.

- **Checked:** 2026-12-14, Phase 0. Re-checked 2026-12-15: rebuilt fixtures and Codex HD4a (see the evidence page), then T3 webhooks, Workflows and Connect at v0.1.16, GitHub token permissions and environments, and the approval worker's status values. Read-only: upstream source at pinned tags, official docs, local discovery tests and read-only live probes.
- **Public scope:** this register records what upstream products do. What a finding means for this deployment's security is in the private company brain (`company/os-refactor-risk-register.md`).
- **Verdicts:** **verified** (source, docs or a test confirms it), **not supported** (a primary source says no), **unclear** (not yet settled; the plan must not depend on it until a later phase re-checks it). These are the only three verdicts. A short note in brackets after a verdict names its basis or its scope; it never changes the verdict. Basis legend: **docs** (official documentation), **code** (upstream source at the pinned tag), **test** (a local run with recorded output), **live** (a read-only probe of the running system). A bare "verified" means docs or code. No row has yet been exercised inside the VPS T3 image; Phases 1 and 2 do that for the rows the plan depends on. A row that is true for one harness and not settled for another is split into two rows.
- **Re-check rule:** a row is valid only for the version it names. When a pin changes, re-check every row that cites it.
- **Phase names:** rows written on 2026-12-14 use the first draft's phases. In the revised plan, Phase 1 is M2 (context), Phases 2 to 5 are M1 (the slice), Phases 6 to 8 are deferred, and Phase 9 is M3 (Hermes removal).

## Map

- [T3 Code](#t3-code-t)
- [Harness instruction and skill discovery](#harness-discovery-hd)
- [Hindsight](#hindsight-m)
- [GitHub](#github-g)
- [Todoist](#todoist-td)
- [Google Drive](#google-drive-d)
- [Other sources](#other-sources-x)
- [This repo and host](#this-repo-and-host-r)
- [Gaps that justify custom code](#gaps-that-justify-custom-code)

## T3 Code (T*)

Upstream is `github.com/pingdotgg/t3code`, the stock project, not a fork. The latest stable release is v0.1.16 (2026-12-12, https://github.com/pingdotgg/t3code/releases). The VPS pins **v0.1.11** (`deploy/versions.json`). The founder's Mac desktop and CLI run **v0.1.9**. Source links use `https://github.com/pingdotgg/t3code/blob/v0.1.11/` unless noted: a bare path in this section is that URL plus the path, a permalink at the pinned tag. Code-based rows are **verified but not exercised**; the plan's table "Unclear or not yet exercised" lists the ones it depends on before they are run.

The plan upgrades to v0.1.16 (plan E1), because Workflows need v0.1.12 or later. The "On v0.1.11" column records the deployed version. Rows added on 2026-12-15 (T2c, T2d, T18–T20, W1–W3) were read at v0.1.16, and their evidence links use `blob/v0.1.16/`. Before go-live (plan gate A2), every T row the slice uses is re-checked on a scratch T3 at v0.1.16: T1, T2, T2a, T2c, T2d, T4, T5, T10, T11, T14, T15 and T17–T21.

| ID | Capability | Verdict | Min version | On v0.1.11 | Evidence |
| --- | --- | --- | --- | --- | --- |
| T1 | Scheduled tasks: interval, fixed time with weekdays, once | verified | v0.1.0 | yes | `apps/server/src/scheduledTasks/ScheduledTaskService.ts`, `Schedule.ts`. Local `list_scheduled_tasks` returned 3 finished one-time tasks |
| T1a | The scheduler runs inside the server, with no desktop app | verified | v0.1.0 | yes | `scheduler.register("scheduled-tasks", runDueTasks())` in `ScheduledTaskService.ts`. The VPS runs `t3 serve` headless |
| T1b | Schedules survive restarts | verified | v0.1.0 | yes | SQLite table `scheduled_tasks` in `statev2.sqlite` |
| T1c | Timezone is the server process zone and cannot be set per task | verified | v0.1.0 | yes | `DateTime.withCurrentZoneLocal` in `ScheduledTaskService.ts`. The VPS image sets no `TZ`, so it most likely runs in UTC; Phase 2 reads the zone inside the container before converting any schedule |
| T1d | Missed runs: a fixed-time run more than 10 min late is skipped and recorded. Interval and once runs fire late, once. A run cut by a crash is marked failed and rescheduled | verified | v0.1.0 | yes | `Schedule.ts` `MISSED_FIXED_TIME_GRACE_MS`; service restart handling |
| T1e | Minimum interval 60 s. Due tasks run one at a time | verified | v0.1.0 | yes | `packages/contracts/src/scheduledTask.ts` `MIN_SCHEDULED_TASK_INTERVAL_MS` |
| T1f | A no-cost pre-check gate that skips the agent turn, like Hermes `wakeAgent:false` | unclear | – | – | Not found in the scheduled-task contract. No longer needed: workflow code steps run with no agent turn (T18) |
| T2 | Inbound webhook trigger `/api/hooks/:hookId/:token` that runs a prompt in a thread | verified | v0.1.0 | yes | `scheduledTasks/webhookRoute.ts`. Optional HMAC check (`webhookVerification.ts`, `x-hub-signature-256`). 60 runs/min limit |
| T2a | Webhook dedupe with a replay key template (for example `{{headers.x-github-delivery}}`), stored 7 days; coalesce window | verified (opt-in) | v0.1.1 | yes | `webhookDedupe.ts`. Without `dedupe` configured, every delivery runs |
| T2b | A public webhook URL without T3 Connect | not supported | – | – | `webhookEndpoint()` in `apps/server/src/scheduledTasks/ScheduledTaskService.ts` (v0.1.11) returns a URL only through a T3 Connect relay; otherwise only a path. T3 Connect is off in the deployment today |
| T2c | Webhook automations for scheduled tasks: HMAC check in GitHub's format (`x-hub-signature-256`, `sha256=` hex), filters on headers and body, a duplicate-request key kept 7 days, a coalesce window, untrusted-input wrapping of placeholder values, and a deliveries log | verified (docs) | v0.1.16 | partly (T2, T2a) | https://github.com/pingdotgg/t3code/blob/v0.1.16/docs/user/project-settings.md#webhook-automations |
| T2d | T3 Connect gives the public hook URL, and can hold webhooks for up to 24 h while the host is offline. A headless host joins with `t3 up --connect` | verified (docs, for scheduled-task hooks) | v0.1.16 | – | https://github.com/pingdotgg/t3code/blob/v0.1.16/docs/user/project-settings.md#webhook-automations ; https://github.com/pingdotgg/t3code/blob/v0.1.16/docs/user/remote-access.md . The offline-holding doc describes scheduled-task hooks; holding for workflow hooks, and the headless join, are tested on the scratch T3 in M1 |
| T17 | Durable workflows (Labs, off by default): TypeScript files in the workflows folder, hot-reloaded. Each completed step is journaled, so a restart replays to where the run stopped. Failed code steps retry after 5, 20 and 80 min; failed agent steps pause for resume. `ask` and `signal` wait for people. Concurrency caps and step pools. Runs advance only while the server is online | verified (docs) | **v0.1.12** | **no** | https://github.com/pingdotgg/t3code/blob/v0.1.16/docs/user/workflows.md ; https://github.com/pingdotgg/t3code/blob/v0.1.16/skills/t3-workflows/SKILL.md . `WorkflowEngine.ts` first appears at v0.1.12 |
| T18 | Workflow triggers `every`, `daily`, `webhook`, `issues.opened` and `pullRequests.opened` (both polled about once a minute). Code steps run in the server with no agent turn | verified (docs) | v0.1.12 | no | https://github.com/pingdotgg/t3code/blob/v0.1.16/skills/t3-workflows/SKILL.md (triggers table); https://github.com/pingdotgg/t3code/blob/v0.1.16/apps/server/src/workflows/triggers.ts . This gives the plan an agent-free health check and idle gate, so T1f is no longer needed |
| T19 | A workflow can wait on a pull request (`pullRequests.wait`) and link issues and PRs as run subjects | verified (test) | v0.1.12 | no | `skills/t3-workflows/SKILL.md` at v0.1.16; `docs/user/workflows.md` ("Subjects"). Scratch T3, 2026-12-15: `until: "checks"` returned on success, failure, merge and close. A job held by an environment does not count as settled, so the workflow uses a 3-minute timeout and reads the job status (`WAITING`) itself |
| T20 | Workflow webhooks: a secret hook path compared in constant time; a repeated `X-GitHub-Delivery` starts no second run; bodies over 1 MiB refused; 60 runs/min; blocked if managed policy disables webhook tasks | verified (code and docs) | v0.1.12 | no | https://github.com/pingdotgg/t3code/blob/v0.1.16/apps/server/src/workflows/WorkflowEngine.ts (`DELIVERY_HEADERS`, `constantTimeEquals`); https://github.com/pingdotgg/t3code/blob/v0.1.16/apps/server/src/scheduledTasks/webhookRoute.ts |
| T21 | `ask` puts a multiple-choice question to a person and waits durably, with an optional timeout. It records who answered | verified (docs; restart tested) | v0.1.12 | no | https://github.com/pingdotgg/t3code/blob/v0.1.16/skills/t3-workflows/SKILL.md ("Body primitives"); `docs/user/workflows.md` at v0.1.16. On the scratch T3 (2026-12-15) an open question survived a server restart and its answer completed the run. The answer can also be given with `t3 workflow signal`, so it steers a run and authorizes nothing. It sends no push: see T21b |
| T21b | A workflow `ask` sends no mobile push. Pushes come only from agent threads: waiting for approval or input, finished or failed | not supported (code; live) | v0.1.16 | no | `WorkflowStore` in the v0.1.16 server bundle: `resolveThreadAwarenessPhaseV2` and `projectThreadAwarenessV2` build the pushed state from a thread only. The v0.1.17 release notes add no workflow push. Live, 2026-12-18: the #209 question reached the founder's app but not the phone |
| W1 | A workflow code step can verify a GitHub HMAC signature (crypto and the secret available to step code) | verified (test) | v0.1.16 | no | Scratch T3, 2026-12-15: a step using `node:crypto` and a mounted key file accepted a signed delivery and skipped one with a bad signature and one with none. The same `X-GitHub-Delivery` sent twice started one run |
| W2 | Workflows load and hot-reload from a read-only folder mounted from Git (`T3CODE_WORKFLOWS`) | verified (test) | v0.1.16 | no | Scratch T3, 2026-12-15: a file added, then removed, on the host side of a read-only mount was picked up within 8 seconds. After a broken edit the last good version stayed active and the server logged a warning |
| W3 | A workflow agent step can call `delegate_task` | verified (test) | v0.1.16 | no | Scratch T3, 2026-12-15: an agent step in Auto mode started one worker with `delegate_task` in `wait` mode and returned its reply |
| T4 | Restart recovery: interrupted turns get a "continue where you left off" prompt; unstarted scheduled, delegated and MCP prompts are re-sent | verified (re-prompt, not replay) | v0.1.0 | yes | `orchestration-v2/ProviderRuntimeRecoveryService.ts`, `RestartContinuation.ts`; setting `continueThreadsAfterServerUpdate` defaults to true |
| T5 | Delegation: `delegate_task` to any provider or model, `isolation: worktree`, async with the parent woken on completion, parallel children, `task_status`, `task_cancel` | verified | v0.1.0 | yes | `apps/server/src/mcp/toolkits/orchestrator/tools.ts`. Local `orchestrator_capabilities` |
| T5a | Delegation tools are hidden from outside MCP clients; an outside client uses `t3_thread_launch` and `t3_thread_wait` | verified (code) | v0.1.0 | yes | `hiddenFromOutsideClients` on `delegate_task`, `task_status` and `task_cancel`: https://github.com/pingdotgg/t3code/blob/v0.1.11/apps/server/src/mcp/toolkits/orchestrator/tools.ts#L89-L129 . Phase 2 confirms it with one call from an outside client before relying on it |
| T6 | T3 as an MCP server for outside agents: OAuth with PKCE, pairing code, access levels, 30-day sign-in; CLI-issued sessions capped at supervised | verified | v0.1.0 | yes | `McpOAuth.ts`, `docs/user/outside-agents.md`, `EnvironmentAuth.ts`; matches `deploy/t3/hermes_token.py`. The supervised cap applies to sessions issued from the CLI |
| T7 | Headless server (`t3 serve`) and thread CLI (`t3 thread start/send/show/list`) | verified | v0.1.2 | yes | Local `t3 serve --help`, `t3 thread --help`; VPS command line in `deploy/compose.yaml` |
| T8 | PR watch and link: wake on failed checks, passed checks, comments, reviews and conflicts; settle on merge | verified (polling every ~2 min) | v0.1.0 | yes | `PullRequestWatchReactor.ts` `SWEEP_MINUTES = 2` |
| T8a | Issue link tools (`link_issue`, `list_thread_issues`) for GitHub and others | verified (code) | v0.1.11 | yes | https://github.com/pingdotgg/t3code/blob/v0.1.11/apps/server/src/mcp/toolkits/issues/tools.ts#L336-L363 (`link_issue`, `list_thread_issues`); the same file defines `list_issues`, `read_issue`, `create_issue`, `comment_on_issue`, `set_issue_state`, `link_issue`, `unlink_issue` and `list_thread_issues`. Not in the local v0.1.9 |
| T9 | T3 injects AGENTS.md or skills into prompts | not supported (by design) | – | – | The harness loads its own. T3 only adds `<runtime_info>` and PR-linking text (`packages/provider-core/src/server/runtimeInstructions.ts`). T3 discovers harness skills only for its UI (`provider/Drivers/ClaudeSkills.ts`) |
| T10 | Per-thread runtime modes (Supervised, Auto-accept edits, Auto, Full access); children and MCP sends cannot exceed the caller | verified | v0.1.0 | yes | `docs/user/permission-modes.md`; managed `limits.maxRuntimeMode` |
| T11 | Mobile push notifications when agents finish, fail or need approval or input, through T3 Connect. No chat or email channel | verified (docs) | – | – | https://github.com/pingdotgg/t3code/blob/v0.1.16/docs/user/mobile-notifications.md (needs T3 Connect on phone and host, and "Publish agent activity" on the host). A file-path search of v0.1.11 on 2026-12-14 found no chat or email integration other than the project's own release script |
| T12 | Linking a desktop T3 to a remote T3 environment (Mac app driving the VPS server) | unclear | – | – | Tools exist in the founder's session (`t3_environment_*`). Not tested between the v0.1.9 Mac and the v0.1.11 VPS. Re-check in Phase 2 |
| T13 | T3 Connect relay: what it stores and who operates it | verified (docs) | – | – | https://github.com/pingdotgg/t3code/blob/v0.1.16/docs/internals/06_t3-connect.md : the T3 project runs the relay, which uses Clerk accounts and acts as a trusted broker. Ordinary traffic goes through a managed tunnel straight to the host. Webhooks are the one forwarded exception, and the relay stores their raw requests only when offline holding is on. "Require approval for new devices" limits which signed-in devices can connect (`docs/user/remote-access.md`) |
| T14 | Each scheduled task binds a project, a model selection, a runtime mode and a workspace strategy (`worktree` for git projects); thread mode `new_thread`, `continue` or `fresh_session` | verified | v0.1.0 | yes | `packages/contracts/src/scheduledTask.ts` |
| T15 | What each runtime mode does in an unattended run: whether Supervised waits forever for an approval, and what Auto blocks | partly verified (test) | v0.1.16 | no | Scratch T3, 2026-12-15: an Auto agent step ran unattended to the end and never waited. It wrote files, committed, used npm and deleted a temporary folder. No action was refused. The push and network steps failed for lack of a login or DNS, so they say nothing about Auto. The plan therefore does not count Auto as a boundary: the token, the ruleset and the environment are. Supervised was not tested, because the plan does not use it |
| T16 | Agents and scripts can create, update, pause (`enabled=false`) and delete scheduled tasks through T3 MCP tools `schedule_task`, `list_scheduled_tasks` and `delete_scheduled_task` | verified (code) | v0.1.11 | yes | https://github.com/pingdotgg/t3code/blob/v0.1.11/apps/server/src/mcp/toolkits/orchestrator/tools.ts#L170-L207 (`ScheduleTaskTool`: "`scheduledTaskId` updates only given fields; `enabled=false` pauses"); `packages/contracts/src/scheduledTask.ts` (`ScheduledTaskSetEnabledInput`, `ScheduledTaskDeleteInput`). The calling session's runtime mode caps what it may schedule (T10). Not relied on: workflow files in Git replace schedule declarations (T17, T18) |
| T21a | T3 holds MCP servers itself, for the environment or for one project, and passes them to the agents. A header can name an environment variable as `${NAME}` | verified (test, Claude Code only) | v0.1.16 | no | Scratch T3, 2026-12-17: a server set with `t3_mcp_server_update` reached a Claude thread as `mcp__memory__*`, and `${HOSTNAME}` arrived expanded. Against Hindsight 1.2.0 the agent saw `recall` and `retain` only, and a fake token was stored as `[REDACTED:github_token]`. Codex is checked at go-live |
| T22 | Upgrade from v0.1.11 to v0.1.16 in place, and back | verified (test) | v0.1.16 | – | Trial with the production image and Compose file, 2026-12-17: the project and the Hermes credential survived the upgrade and the rollback. v0.1.16 removes none of the 59 tools an outside agent had |

## Harness discovery (HD*)

Tested locally on 2026-12-14 with canary fixtures, deterministic listings where they exist, and the official docs. Versions: Claude Code 2.1.339, Codex 0.174.0, OpenCode 2.4.5, Antigravity CLI (`agy`) 1.5.24, Grok 1.0.112. The VPS T3 image pins different harness versions (`deploy/versions.json`); Phase 1 re-runs these tests inside that image. Commands and output excerpts are in [evidence/harness-discovery.md](https://github.com/its-nix/os/blob/05defa9/docs/refactor/evidence/harness-discovery.md).

| ID | Capability | Verdict | Evidence |
| --- | --- | --- | --- |
| HD1 | Claude Code reads `AGENTS.md` only when no `CLAUDE.md` exists in the working directory or a parent folder (v2.1.277+) | verified (test and docs) | Transcript attachments: only `CLAUDE.md` loaded when it sat in the working directory (b; c2, run from `child/` with `AGENTS.md` in the parent) or in the parent (c). Debug: `no CLAUDE.md found; AGENTS.md loaded`. Docs: https://code.claude.com/docs/en/memory#agents-md (needs v2.1.277+). The setting `claude-md-and-agents-md` loads both |
| HD1a | A `CLAUDE.md` anywhere from the working directory up silently disables every `AGENTS.md` for Claude Code, including one in a different folder | verified (test) | Case c (`CLAUDE.md` in the parent drops the working directory's `AGENTS.md`); case c2 (`CLAUDE.md` in the working directory drops the parent's `AGENTS.md`) |
| HD1b | `.claude/CLAUDE.md` and `CLAUDE.local.md` have the same effect as `CLAUDE.md` | verified (docs only) | https://code.claude.com/docs/en/memory#agents-md and the debug search list. Phase 1 adds fixtures |
| HD1c | `~/.claude/CLAUDE.md` does not disable a repo `AGENTS.md`. This matters: the kit installer creates that file in the T3 home | verified (test) | Scratch T3 image with Claude Code 2.1.330, 2026-12-15: with both files present, the debug log says `no CLAUDE.md found; AGENTS.md loaded`, and the session transcript holds the text of both. A repo `CLAUDE.md` can now be removed |
| HD2 | Claude Code reads nothing under `.agents/`; skills only in `.agents/skills/` are not discovered | verified | `init.skills` had no canary skill; debug `project: 0`. Docs list `.agents/` under "Not read" |
| HD3 | A per-skill symlink `.claude/skills/<name> -> ../../.agents/skills/<name>` makes Claude Code discover the skill | verified | Case e2, `project: 1`. Documented in https://code.claude.com/docs/en/skills |
| HD3a | A whole-directory symlink `.claude/skills -> ../.agents/skills` | verified (test, 2.1.339; undocumented) | Case e. Not relied on |
| HD4 | Codex loads `AGENTS.md` from the repo root down to the working directory; `AGENTS.override.md` replaces it per folder; `CLAUDE.md` is ignored | verified (test and docs) | `codex debug prompt-input` output; https://learn.chatgpt.com/docs/agent-configuration/agents-md |
| HD4a | Codex discovers skills in `.agents/skills` (working directory up to repo root), `~/.agents/skills`, and through symlinks; it also scans `.codex/skills`; not `.claude/skills` | verified | `codex debug prompt-input` skill catalog |
| HD5 | Claude Code loads a nested `AGENTS.md` when a file in that folder is read, only if that folder has no `CLAUDE.md` | verified (test) | Cases f, f2 |
| HD5a | OpenCode loads a nested `AGENTS.md` after a file read | unclear | Fixtures f, f2: one summarized run, which did load it. Not reproducible until Phase 1 commits output |
| HD5b | Codex does not load a nested `AGENTS.md` after a file read; it loads only root-to-working-directory files | unclear | Fixtures f, f2: one run of Codex 0.174.0; the sub-folder canary appeared 0 times in the JSON stream. Consistent with HD4. Not reproducible until Phase 1 commits output |
| HD5c | `agy` does not load a nested `AGENTS.md` after a file read | unclear | Fixtures f, f2: one summarized run of `agy` 1.5.24. Not reproducible until Phase 1 commits output |

**Design rule until HD5a–HD5c are settled:** every rule that matters lives in the root `AGENTS.md`; nested files hold only local detail. Phase 1 re-tests in the T3 image.

| ID | Capability | Verdict | Evidence |
| --- | --- | --- | --- |
| HD6 | OpenCode reads `AGENTS.md` (falls back to `CLAUDE.md`) and skills from `.agents/skills` and `.claude/skills`, de-duplicated | unclear | One LLM run with tool-call events; output summarized, not committed. Phase 1 commits the output |
| HD7 | `agy` reads `AGENTS.md` and `GEMINI.md`; skills from `.agents/skills` only | unclear | One LLM run with tool-call events; output summarized, not committed. Phase 1 commits the output |
| HD8 | Grok's `inspect` listing shows every `AGENTS.md` and `CLAUDE.md`, and `.agents`/`.claude` skills | verified (listing only, test) | `GROK_FOLDER_TRUST=0 grok inspect` (the variable skips the trust prompt for the test). Real runs failed with HTTP 402 (usage balance exhausted) |
| HD8a | Grok uses what it lists in a real run, and only in a trusted folder | unclear | No real run succeeded (HTTP 402). Phase 1 re-tests |
| HD9 | Claude Code refuses project instruction files under a session scratchpad path | verified | Debug log message during testing. Discovery tests must run from a normal path |
| HD10 | Agent Skills spec: `SKILL.md` front matter `name` must match its folder, use `[a-z0-9-]` and be at most 64 characters; `description` at most 1024. The spec sets no discovery paths | verified (docs) | https://agentskills.io/specification ; https://agentskills.io/client-implementation/adding-skills-support |

**Consequence:** canonical `AGENTS.md` plus `.agents/skills/` works natively in Codex (verified). Grok lists them (HD8) but has no successful real run yet (HD8a). OpenCode and `agy` showed the same behaviour in one run each, which is not yet enough (HD6, HD7). Claude Code needs exactly one pointer per skill: a per-skill symlink under `.claude/skills/`. No harness needs a copy of the content. M2 settles HD1c inside the T3 image before any `CLAUDE.md` is removed. HD5a–HD5c, HD6, HD7 and HD8a are deferred, because the slice uses Claude Code and Codex only.

## Hindsight (M*)

Upstream is `vectorize-io/hindsight`. The deployment pins `hindsight-api` **1.2.0**. Latest upstream is 1.3.2 (2026-12-10). Source links use `https://github.com/vectorize-io/hindsight/blob/v1.2.0/`: a bare path in this section is that URL plus the path, a permalink at the pinned tag.

| ID | Capability | Verdict | Evidence |
| --- | --- | --- | --- |
| M1 | Built-in MCP server at `/mcp`, Streamable HTTP, on by default (the deployment sets `HINDSIGHT_API_MCP_ENABLED=false`) | verified | `hindsight-api-slim/hindsight_api/api/mcp.py`; `hindsight-docs/versioned_docs/version-1.2/developer/mcp-server.md`; present since v0.0.8 |
| M2 | MCP auth with `Authorization: Bearer <key>` under `ApiKeyTenantExtension` | verified | `extensions/builtin/tenant.py`. Never set `HINDSIGHT_API_TENANT_MCP_AUTH_DISABLED` |
| M3 | Claude Code connects over HTTP with a header (`.mcp.json` expands `${VAR}`) | verified (docs) | Hindsight MCP doc; https://code.claude.com/docs/en/mcp |
| M4 | Codex connects with `[mcp_servers.<name>] url` and `bearer_token_env_var` | verified (docs) | https://learn.chatgpt.com/docs/extend/mcp?surface=cli |
| M4a | Codex project-scoped MCP config, so each venture repo can point at its own bank | unclear | Not checked. Re-check in Phase 5 |
| M5 | Single-bank endpoint `/mcp/<bank>/`: tools carry no `bank_id` | verified | `mcp-server.md` §Bank selection |
| M6 | Per-bank access control with one shared key | not supported (code) | The built-in tenant extension authorizes by key, not by bank (`tenant.py`) |
| M6a | Hard isolation: `static-keys-tenant` extension (one Postgres schema per key; needs a custom image) or an `OperationValidatorExtension` | verified (docs and code; not run here) | `hindsight-extensions/static-keys-tenant`; `developer/extensions.md` |
| M7 | Tool allowlist `HINDSIGHT_API_MCP_ENABLED_TOOLS` and per-bank `mcp_enabled_tools` (hide `delete_bank`, `clear_memories`) | verified | `developer/configuration.mdx` §MCP Server |
| M8 | Tools `retain`, `sync_retain`, `recall`, `reflect`, plus bank, document and mental-model tools | verified | `mcp-server.md` §Available tools |
| M9 | Banks are created on first write; REST list, update and delete | verified | `hindsight-docs/static/openapi.json` |
| M10 | **Memory Defense:** server-side, per-bank redaction or blocking of secrets and PII (45 patterns) before storage; opt-in per bank; not retroactive | verified | `hindsight-docs/versioned_docs/version-1.2/developer/memory-defense/index.md` at v1.2.0 |
| M10a | Setting a bank's Memory Defense policy while the deployment has `HINDSIGHT_API_ENABLE_BANK_CONFIG_API=false` | verified (test) | Scratch Hindsight 1.2.0, 2026-12-15: with the API off, `PATCH …/config` returns 404. `HINDSIGHT_API_DEFAULT_BANK_TEMPLATE` sets the policy on each new bank instead. A fake GitHub token sent to `retain` over MCP was stored as `[REDACTED:github_token]`. The API stays off, so agents cannot edit the policy. The template covers new banks only: existing banks need one `PATCH` with the API on for that moment |
| M11 | Every MCP call and every destructive op is logged; audit log table | verified | `developer/configuration.mdx` |

## GitHub (G*)

The org is on the Free plan. Most repos are public. The `gh` token in use today has no Projects scope (local `gh auth status`, 2026-12-14).

| ID | Capability | Verdict | Evidence |
| --- | --- | --- | --- |
| G1 | Labels and issue forms (`.github/ISSUE_TEMPLATE/*.yml`) | verified | https://docs.github.com/en/communities/using-templates-to-encourage-useful-issues-and-pull-requests/syntax-for-issue-forms |
| G1a | Issues created by API or CLI skip form validation | unclear | Docs are silent. Agents validate bodies themselves |
| G2 | Projects v2 needs the classic `project` scope or a GitHub App; `GITHUB_TOKEN` cannot reach projects | verified | https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/using-the-api-to-manage-projects ; `.../automating-projects-using-actions` |
| G2a | The current token can read the org's projects | **not supported** | Live: GraphQL `projectsV2` returned `INSUFFICIENT_SCOPES` |
| G2b | Free plan allows 1 auto-add workflow per project, not retroactive | verified | https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/adding-items-automatically |
| G3 | Issue fields (org-level typed fields) are GA on Free and need push access | verified (docs) | https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/adding-and-managing-issue-fields . The exact token scope is not documented there; not used by the plan |
| G4 | Issue statuses and repository boards on the Free plan (public preview 2026-11-23) | unclear | GitHub changelog 2026-11-23 |
| G5 | Actions `schedule`: at least 5 min, best-effort (delays, drops), disabled after 60 days without activity in public repos | verified | https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows |
| G6 | `issues` events (labeled, unlabeled, closed, …) and `issue_comment` trigger workflows | verified | same page |
| G6a | Events caused by `GITHUB_TOKEN` do not start new workflow runs, except dispatch events | verified | same page |
| G7 | Concurrency groups serialize runs but do not dedupe; the default can drop a middle pending run | verified | https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency |
| G8 | `X-GitHub-Delivery` is the same on redelivery, so it works as an idempotency key | verified | https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks |
| G8a | GitHub never redelivers automatically; manual redelivery reaches back 3 days | verified | https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/redelivering-webhooks |
| G9 | Issue label events and comments record the actor login | verified (docs and live read) | https://docs.github.com/en/rest/issues/events . Read-only check 2026-12-14: `gh api repos/its-nix/algua/issues/events` returned a `labeled` event with `actor.login` set. Comments carry `user.login` |
| G9a | An actor check on labels and comments works as a guard between the founder and agents | unclear (not relied on) | Agents use the founder's account (founder decision, 2026-12-15), so the actor cannot tell them apart. The plan uses no actor check |
| G10 | Free plan: unlimited hosted runners in public repos; rulesets work in public repos | verified | https://docs.github.com/en/billing/concepts/product-billing/github-actions |
| G11 | A fine-grained personal access token can write org Projects v2 items through the organization "Projects" permission, with no minting code | verified (docs) | https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens ("Organization permissions for Projects": `POST /orgs/{org}/projectsV2/{project_number}/items`). Exercised when the token is created at gate A2 |
| G12 | A GitHub App installation token (1-hour lifetime) for agents | verified (docs) | https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app . Needs a minting step, which is custom code. Not used: the plan keeps the founder's account with a fine-grained token |
| G13 | Environments with required reviewers pause a job until a listed reviewer approves. On the Free, Pro and Team plans this works in public repos only. "Prevent self-review" is optional, so the founder can approve a run their own account started | verified (docs) | https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments#required-reviewers |
| G14 | Approving a pending deployment through the API (`POST /repos/{owner}/{repo}/actions/runs/{run_id}/pending_deployments`) needs the fine-grained "Deployments: write" permission | verified (docs) | Fine-grained permissions page above, section "Repository permissions for Deployments". Tested on 2026-12-15: the API reports that the token's user can approve, but the approval call from the narrow token returns 403 and asks for `deployments=write` |
| G15 | Changing files under `.github/workflows/` through the contents and Git refs APIs needs the fine-grained "Workflows" permission as well | verified (docs) | Fine-grained permissions page above, section "Repository permissions for Workflows" |
| G16 | This repo's default branch has an active ruleset with no bypass actors that blocks deletion and force pushes and requires a pull request and status checks | verified (live) | Read-only `gh api repos/its-nix/os/rulesets/<id>` on 2026-12-15: `enforcement: active`, `bypass_actors: []`, rules `deletion`, `non_fast_forward`, `pull_request`, `required_status_checks` |
| G17 | Self-hosted runners use no billed minutes. Private repositories on the Free plan get $12 of included compute a month, about 2,000 Linux minutes | verified (docs) | https://docs.github.com/en/billing/concepts/product-billing/github-actions |
| G18 | Rulesets and auto-merge in a private repository need a paid plan (Team for an organization) | verified (docs and live) | https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository and https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/incorporating-changes-from-a-pull-request/automatically-merging-a-pull-request ("Who can use this feature?"). On 2026-12-15 the rulesets API of a private repository in this organization answered 403, "Upgrade to GitHub Pro or make this repository public" |

## Todoist (TD*)

| ID | Capability | Verdict | Evidence |
| --- | --- | --- | --- |
| TD1 | Current API is unified v1 at `api.todoist.com/api/v1`; REST v2 and Sync v9 return 410 | verified | Live unauthenticated probe 2026-12-14; https://developer.todoist.com/api/v1/migrating-from-v9.md |
| TD2 | Create a task with description, labels, project, links in Markdown | verified | https://developer.todoist.com/api/v1/tasks.md |
| TD3 | `X-Request-Id` is ignored; `POST /tasks` is not idempotent | verified | https://developer.todoist.com/api/v1/ (Request IDs) |
| TD4 | Sync `item_add` with a command `uuid` is idempotent for at least 14 days | verified | https://developer.todoist.com/api/v1/sync/overview.md |
| TD5 | Webhooks need a registered app and a manual OAuth by the founder; HMAC-signed; may be late or lost | verified | https://developer.todoist.com/api/v1/webhooks.md |
| TD6 | `td` is Doist's official CLI; local 5.2.0, latest 7.10.1; `td task add` is not idempotent | verified | Local `package.json`, `td --help`; `gh api repos/Doist/todoist-cli` |
| TD7 | The existing host worker gives one previewed, deduplicated task per request, and completion authorizes nothing | verified (live acceptance H, 2026-11-26) | `docs/FOUNDER-APPROVAL-QUEUE.md`, `scripts/approval/worker.py` |
| TD8 | Repeated requests with the same action ID give one Todoist task, so a health alert keyed "health, failing check name, UTC date" cannot storm | verified (code and offline test) | `scripts/approval/worker.py` keeps a global action ID; `tests/test_founder_approval.py` `test_idempotent_by_action_id_and_safe_preview` and `test_unreachable_and_lost_create_reply_reconcile_without_duplicates` use a fake Todoist, so no token or project is touched. Run on 2026-12-15: `python3 -m unittest tests.test_founder_approval.FounderApprovalTests.test_idempotent_by_action_id_and_safe_preview tests.test_founder_approval.FounderApprovalTests.test_unreachable_and_lost_create_reply_reconcile_without_duplicates` printed `Ran 2 tests … OK` |
| TD9 | The worker publishes one status per request: `pending`, `completed-by-founder` (the founder completed the task), `expired`, or `closed` with a reason such as `task-unavailable` (deleted) or `task-changed` (edited). A reader that knows the request key can read it | verified (code) | `scripts/approval/worker.py` `reconcile()` and `publish()`. The workflow's human step reads this status |

## Google Drive (D*)

| ID | Capability | Verdict | Evidence |
| --- | --- | --- | --- |
| D1 | Direct Drive API work with no sync engine (decision D17), with never-overwrite, never-delete and index notes for native Docs | verified (live 2026-11-27) | `docs/KNOWLEDGE-VAULT.md`, `skills/google-drive/scripts/vault.py` |
| D2 | `rclone bisync` guards: `--max-delete`, `--check-access`, `--backup-dir`, conflict rules, lock files | verified | https://rclone.org/bisync/ |
| D2a | Without `--drive-skip-gdocs`, deleting or renaming an exported Doc locally deletes the Google Doc | verified | https://rclone.org/bisync/ (Google Docs) |
| D3 | Drive for desktop: macOS and Windows only, no mass-delete guard | verified | https://support.google.com/drive/answer/13401938 , https://support.google.com/drive/answer/2375102 |
| D4 | `gws` (pinned 0.22.5) is a community project; Google's official `gwscli` replaces it and has no sync | verified | https://github.com/googleworkspace/cli ; https://developers.google.com/workspace/guides/workspace-cli |
| D5 | `gws` runs inside the T3 image with the grant moved there | unclear (deferred) | The T3 image does not include `gws` today (`deploy/t3/`); D1 was proven in the Hermes home. The deferred Drive increment adds the pinned CLI to the T3 image and repeats the D1 round trip there |

## Other sources (X*)

| ID | Capability | Verdict | Evidence |
| --- | --- | --- | --- |
| X1 | AI Engineer MCP at `https://ai.engineer/mcp` answers `initialize` and `search` without a session | verified | Live probe 2026-12-14: HTTP 200, server `ai-engineer` 1.0.0. Only `search` was called, with these queries and no personal data: software factory, harness engineering, context engineering, agent evals, AGENTS.md, agent skills, long-running agents, GitHub issues task queue for agents, agent memory retain recall. On 2026-12-15, `search` and `fetch` were called for: webhook triggered agents, human in the loop approval, minimal software factory, code review agents severity, agent permissions sandbox, background agents GitHub issues |
| X2 | "Skillify" exists as a pattern (GBrain's 15-item skill checklist, no-regression gate, "script, not a skill" test); not worth installing | verified | https://github.com/garrytan/gbrain/blob/HEAD/skills/skillify/SKILL.md |
| X4 | A Discord channel webhook takes a JSON `POST` with `content` and `allowed_mentions`, needs no bot or login, and the Discord app notifies channel members | verified (docs) | https://discord.com/developers/docs/resources/webhook#execute-webhook , https://discord.com/developers/docs/resources/message#allowed-mentions-object . The address is the only secret |
| X5 | Todoist reminders, which make the phone buzz, need a paid plan | verified (live) | 2026-12-19: adding a reminder to a test task returned "Premium only feature". The founder's account has no automatic reminder. The test task was deleted |
| X3 | Tailscale Funnel can expose only the T3 hooks path publicly | unclear | Not checked. Needed only if plan decision O1 picks Funnel over T3 Connect |

## This repo and host (R*)

| ID | Capability | Verdict | Evidence |
| --- | --- | --- | --- |
| R1 | `deploy/packs` mounts the pinned skill release read-only into the T3 home skill directories (`.agents/skills`, `.codex/skills`, `.claude/skills`, OpenCode and others), so a skill added to a pack reaches every T3 thread | verified (code) | `deploy/packs/mounts.py` (`t3` targets), `docs/SKILL-PACKS.md` |
| R2 | A host file can be bind-mounted read-only into a container | verified (docs) | https://docs.docker.com/engine/storage/bind-mounts/ . Used for the health file (plan H19) |
| R3 | A repo `AGENTS.md` reaches a T3 thread whose working directory is that repo | verified (test) | Scratch T3 v0.1.16 with Claude Code, 2026-12-15: a workflow agent step in a worktree followed two rules that exist only in the test repo's `AGENTS.md`, with a `~/.claude/CLAUDE.md` present. The master's rules do not depend on it: they are in the `nix-master` skill, mounted through R1 |
| R4 | Nightly recovery capture without the Hermes container | verified (code and test) | Until 2026-12-19 the holder image was built from the Hermes image, and the capture refused to run when Hermes was absent (audit H25). Since then the holder is the official Python image pinned by digest (`HOLDER_IMAGE` in `automation/recovery/full_create.py`), and the capture needs only T3 and Hindsight; Hermes and Twenty state is kept as plain files. Local Docker run, 2026-12-19: a synthetic payload made by the capture code, committed onto that image, passed `verify` with the capture's own flags. A production capture and restore of the rebased image is still to do (plan N3) |
| R5 | A non-root container user can file approval requests and read their status | verified (code and test) | `scripts/deploy-os.py` `ensure_approval_state` and `deploy/compose.yaml`; detail in the private register. Scratch T3, 2026-12-15: a workflow step wrote requests that the real worker's `validate` accepts. The production mount is checked at gate A2 |
| R6 | CI tiers every PR as low, medium or high from rules read at the base commit. A high-tier PR runs the `high-stakes` job, and the required `verify` job fails unless it succeeded | verified (code) | `automation/risk/rules.json`, `automation/risk/classify.py`, `.github/workflows/ci.yml` jobs `high-stakes` and `verify` |

## Gaps that justify custom code

These are the only places the plan adds or changes code. A repo test counts as code. Everything else in the plan is configuration of a verified row.

### Confirmed gaps

| Gap | Rows | Smallest answer |
| --- | --- | --- |
| The recovery holder image was built from the Hermes image, and capture refused to run without Hermes | R4 | Rebase the existing recovery code onto a plain Python image, then verify one restore (plan N3). The rebase is done (2026-12-19); the production restore is not |
| No master agent definition exists outside Hermes | audit H3, H10 | One `nix-master` skill: instructions, not code (plan N2) |
| A workflow question reaches the founder's app but not the phone | T21b, X5 | Before each question, one code step posts a fixed message to a Discord channel webhook (X4). About 25 lines in `issue-to-outcome` |
| A stray `CLAUDE*.md` silently disables `AGENTS.md` for Claude Code | HD1, HD1a, HD1b | One rule in the existing `scripts/verify.py` (plan N4) |

### Composition: workflow definitions, not services

| Need | Verified pieces | How |
| --- | --- | --- |
| Issue to outcome | T5, T17–T20, T2d, G6, G8, R6, TD7, TD9 | Workflow `issue-to-outcome` (plan, Milestone 1). About 150 lines, kept in Git |
| Agent-free health check | T18, TD8 | Workflow `health`: code steps every 6 h, one Todoist request per failing check per UTC day |
| Human decision and continuation | T21, T17, X4 | Native `ask`, plus a Discord message so the phone is told (T21b) |
| Founder-only task | TD7, TD8, TD9, R5 | A code step writes the request file. No worker change |
| Founder approval of high-risk changes | R6, G13, G14, G16 | Environment `founder-approval` on the existing `high-stakes` job. One line in `ci.yml` |
| Idempotent Todoist task creation | TD3, TD4, TD7, TD8 | Only the host worker creates tasks. Agents never call `td` |
| Schedules in Git | T17, T18, W2 | Workflow files are the schedule definitions, so no applier is needed |

### Provisional (no code until the test says so)

| Gap | Rows | Test | Smallest answer if the test fails |
| --- | --- | --- | --- |
| Signature check inside a workflow | W1 | M1 test on the scratch T3 | Rely on the secret hook path (T20) |
| Loading workflows from Git | W2 | M1 test | A deploy step copies the files into the T3 workflows folder |

### Dropped from the previous plan

- The reconciler, the `status:ready` actor filter, the host health script and the schedule declaration applier are all replaced by workflows (T17–T20).
- One approval-worker hardening item from the private register is deferred to a follow-up issue.
- The ledger adapter for T3 is deferred.
