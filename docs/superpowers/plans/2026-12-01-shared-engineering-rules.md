# Shared Engineering Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implementers and the Nix reviewer share one engineering rulebook that lives only in `its-nix/kit`, so rejections come from rules the implementer could already see.

**Architecture:** Kit holds `rules/` (manifest + markdown, two tiers). The reviewer (`deploy/reviewer/rules.mjs`) fetches kit's latest rules by commit SHA through the GitHub contents API, keeps the SHA sticky per PR, caches by SHA with last-good fallback, and injects them into the trusted prompt section. Code, not the model, enforces the tiers. Rules never enter `policy.version`.

**Tech Stack:** Node 24 (`node --test`), GitHub REST API via the reviewer's existing `gh`/`api` seam, Markdown/JSON.

**Spec:** `docs/superpowers/specs/2026-12-01-shared-engineering-rules-design.md`

Two repos, two PRs, in this order: **Part A** in `its-nix/kit`, **Part B** in `its-nix/os`. Part A merges first. Part B runs `REVIEW_RULES=advisory` until the owner flips it to `on`.

## Global Constraints

- Rules text is capped at **12288 bytes** total; the blocking tier at **6144 bytes** (spec section 3).
- Blocking rule IDs are `R-<n>`, advisory IDs are `A-<n>` (plan decision, spec says "IDs").
- Rules apply to every repo the reviewer covers, including `os` and `kit`.
- Kit head SHA lookups are cached **5 minutes**.
- The rules SHA is excluded from `policy.version` and every verdict binding.
- `REVIEW_RULES` is `off`, `advisory` or `on`; default `advisory`.
- Existing prompt rules ("defects, not style", untrusted-input, founder-accepted-risk) are unchanged and win over rules.
- Third-party skill text is never passed to the reviewer; only committed `rules/*.md` files are.
- No re-review is ever triggered by a rules change.

## Review Focus

- Kit returns 404/500/rate-limit on the first review ever (no cache): review proceeds with no rules block and says so in the summary.
- `rules/manifest.json` lists a file that is missing or over the cap: that SHA is rejected, last good rules used.
- A model finding cites `R-9` that is not a blocking ID, or `A-2`: demoted to non-blocking in code.
- Reviewer restarts mid-PR and the state directory is lost: PR falls back to latest valid rules, no crash.
- A PR with an existing verdict sees a new kit commit: verdict stays valid, no new check run.
- A model-supplied `rule` value is junk or very long: dropped, not rendered.

---

## Part A: `its-nix/kit` (own PR)

### Task 1: Rulebook, validator test, and AGENTS.md link

**Files:**
- Create: `rules/manifest.json`, `rules/core.md`, `tests/rules.test.mjs`
- Modify: `AGENTS.md`, `README.md` (one short "Engineering rules" paragraph)

**Interfaces:**
- Produces: manifest shape `{"files": ["core.md"], "blocking": ["R-1","R-2","R-3","R-4"]}`. Each rule in a file starts with a line `### R-<n> <title>` or `### A-<n> <title>`, followed by: statement, what a violation looks like in a diff, what to do instead. Part B parses exactly this shape.

- [ ] **Step 1: Write the failing test** `tests/rules.test.mjs` with tests `manifest lists existing files only`, `blocking IDs equal the R- headings across files`, `IDs are unique`, `every rule has statement, violation and instead sections` (text contains `Violation:` and `Instead:`), `total size is at most 12288 bytes and blocking rules at most 6144 bytes`, `AGENTS.md links rules/`.
- [ ] **Step 2: Run** `node --test tests/rules.test.mjs`. Expected: FAIL (files missing).
- [ ] **Step 3: Create `rules/core.md` and `rules/manifest.json`.** Blocking: `R-1` changed behaviour has a test; `R-2` no speculative generality (interface, option, parameter, config key or layer without a caller in the diff); `R-3` no dead code (commented-out code, unused functions/exports/parameters added by the diff); `R-4` no visible duplication (block copied from code the diff also shows). Advisory: `A-1` Single Responsibility, `A-2` Open/Closed, `A-3` Liskov, `A-4` Interface Segregation, `A-5` Dependency Inversion, `A-6` KISS, `A-7` clean-code naming and function size, `A-8` cohesion and coupling. Every rule must be judgeable from a diff alone; the file states this at the top.
- [ ] **Step 4: Add an "Engineering rules" section to `AGENTS.md`** (read `rules/` before writing code; self-review against blocking rules before opening a PR; use the `self-review` skill) and one paragraph to `README.md`.
- [ ] **Step 5: Run** `node --test tests/*.test.mjs`. Expected: all PASS.
- [ ] **Step 6: Commit** `git add rules tests/rules.test.mjs AGENTS.md README.md && git commit -m "Add shared engineering rules"`

### Task 2: `self-review` skill

**Files:**
- Create: `skills/self-review/SKILL.md`
- Modify: `sources.json` (add `self-review` to the local `skills` source), `.codex-plugin/plugin.json` if it lists skills, `docs/skills-only-plugin.md`, `README.md` and `tests/sources.test.mjs` count assertions (78→79 selected, eight→nine bundled; the exact lines are found by running the tests)
- Modify: `tests/fixtures/sources-origin-main.json` only if `tests/sources.test.mjs` requires it for an added local skill

**Interfaces:**
- Consumes: `rules/manifest.json` and `rules/core.md` from Task 1.
- Produces: skill `self-review`: reads `rules/`, runs `git diff <base>...HEAD`, outputs a violations list as `R-<n> file:line reason`, or "no blocking violations".

- [ ] **Step 1: Run** `node --test tests/*.test.mjs` after adding the skill dir only; record the failing count assertions (they are the failing tests).
- [ ] **Step 2: Write `skills/self-review/SKILL.md`** with frontmatter `name: self-review`, `description: Use before opening a PR to check your own diff against the shared blocking engineering rules.` Body: steps above; blocking tier only; advisory tier optional; never edits code unasked.
- [ ] **Step 3: Update `sources.json`, the plugin docs and the count assertions** until `node --test tests/*.test.mjs` passes.
- [ ] **Step 4: Run** `node --test tests/*.test.mjs` and `python3 -m unittest discover -s skills/watch/tests -v`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "Add self-review skill"` (include the new files).
- [ ] **Step 6: Hermes gap.** Check `install.mjs` around lines 996-1100: Hermes gets no instructions link. Document it in `README.md` under the rules paragraph ("Hermes: read `rules/` manually"); do not extend the installer in this plan. Commit.

---

## Part B: `its-nix/os`, `deploy/reviewer/` (own PR, branch from `main`)

### Task 3: `rules.mjs` — validate, fetch, cache, sticky store

**Files:**
- Create: `deploy/reviewer/rules.mjs`, `deploy/reviewer/rules.test.mjs`

**Interfaces:**
- Produces (all exported from `rules.mjs`):
  - `RULES_REPO = 'its-nix/kit'`, `MAX_RULES_BYTES = 12288`, `MAX_BLOCKING_BYTES = 6144`
  - `validateRules(manifest: object, files: Record<string,string>): { text: string, blockingIds: string[] }` — throws `Error` if a listed file is missing, IDs duplicate, blocking list ≠ `R-` headings, or caps exceeded. `text` is blocking-tier rules first, then advisory.
  - `loadRules(opts: { api, token, stateDir, now: () => number, log?, sha?: string }): Promise<{ sha: string, text: string, blockingIds: string[] } | null>` — with no `sha`: resolve head via `GET /repos/its-nix/kit/commits/HEAD` (cached 5 min); with `sha`: use that. Reads `rules/manifest.json` then each file via `GET /repos/its-nix/kit/contents/rules/<file>?ref=<sha>`. On success writes `<stateDir>/rules/<sha>.json`. On any error or validation failure returns newest valid cached entry, else `null`, and logs.
  - `createRulesStore(stateDir: string): { get(key: string): string | undefined, set(key: string, sha: string): void, prune(openKeys: Set<string>): void }` persisted in `<stateDir>/pr-rules.json`, written atomically (write temp file, rename).

- [ ] **Step 1: Write failing tests** in `rules.test.mjs`: `validateRules orders blocking before advisory`, `validateRules rejects missing file, duplicate id, blocking mismatch, over 12288 bytes, blocking over 6144 bytes`, `loadRules fetches head then files and caches by sha`, `loadRules uses cached head within 5 minutes and refetches after`, `loadRules with a sha fetches that sha, not head`, `kit 500 returns last good rules`, `kit 404 with empty cache returns null`, `invalid new sha falls back to last good`, `store persists across instances and prune drops closed PRs`.
- [ ] **Step 2: Run** `node --test deploy/reviewer/rules.test.mjs`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement the four exports.** Use `Buffer.from(content, 'base64')` for file bodies; reuse no reviewer internals (tests inject `api`).
- [ ] **Step 4: Run** the test file. Expected: PASS.
- [ ] **Step 5: Commit** `git add deploy/reviewer/rules.mjs deploy/reviewer/rules.test.mjs && git commit -m "Add shared rules loader for the reviewer"`

### Task 4: Prompt block, verdict `rule` field, tier enforcement

**Files:**
- Modify: `deploy/reviewer/rules.mjs`, `deploy/reviewer/reviewer.mjs` (`buildPrompt` at ~467, `parseVerdict` at ~303, finding rendering)
- Test: `deploy/reviewer/rules.test.mjs`, `deploy/reviewer/reviewer.test.mjs`

**Interfaces:**
- Consumes: `{ sha, text, blockingIds }` from Task 3.
- Produces:
  - `renderRulesBlock(rules: { sha: string, text: string, blockingIds: string[] }, mode: 'advisory' | 'on'): string` — the `<engineering_rules>` block: escapes like the addendum, says blocking findings need a blocking ID plus changed lines, requires listing **every** blocking finding in this pass, advisory principles only as `non-blocking`, and that existing criteria win.
  - `enforceRules(verdict, rules, mode): verdict` — in `advisory` mode every finding with a `rule` becomes `non-blocking`; in `on` mode a finding whose `rule` is not in `blockingIds` becomes `non-blocking`. If the verdict was `REQUEST_CHANGES` and every blocking finding was demoted, the verdict becomes `APPROVE` and the summary gains one sentence naming the rules SHA. Findings without `rule` are untouched.
  - `buildPrompt(pr, diff, accepted, priorFindings, addendum, risk, rulesBlock = '')`: inserts `rulesBlock` immediately after the addendum block.
  - `parseVerdict` keeps `rule` on a finding only if it matches `/^[RA]-\d{1,3}$/`.
  - Finding text rendered into check summaries includes `[R-n]` after the severity; the summary adds `rules: <sha7>` when rules were used.

- [ ] **Step 1: Write failing tests.** In `rules.test.mjs`: `renderRulesBlock escapes markup and names the sha`, `advisory mode demotes cited rules`, `on mode demotes A- rules and unknown R- ids but keeps blocking ones`, `flip to APPROVE only when all blocking findings were demoted`, `findings without rule are untouched`. In `reviewer.test.mjs`: `parseVerdict keeps a valid rule and drops junk or long rule values`, `buildPrompt places the rules block after the addendum and omits it when empty`.
- [ ] **Step 2: Run** `node --test deploy/reviewer/rules.test.mjs deploy/reviewer/reviewer.test.mjs`. Expected: FAIL.
- [ ] **Step 3: Implement** `renderRulesBlock`, `enforceRules`, the `buildPrompt` parameter, the `parseVerdict` field and the summary rendering.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "Render shared rules into the prompt and enforce rule tiers"`

### Task 5: Wire into `reviewOne`, sticky per PR, kill switch

**Files:**
- Modify: `deploy/reviewer/reviewer.mjs` (`reviewOne` near the `makePrompt` at ~888 and `decide(verdict)` at ~953; config near ~1528; `reviewRepository` near ~1200 for pruning)
- Test: `deploy/reviewer/roadmap.test.mjs`

**Interfaces:**
- Consumes: `loadRules`, `createRulesStore`, `renderRulesBlock`, `enforceRules` (Tasks 3-4).
- Produces: config `cfg.rulesMode` from `process.env.REVIEW_RULES` (`off|advisory|on`, anything else → `advisory`); `cfg.rulesStore` created from `cfg.stateDir`.

- [ ] **Step 1: Write failing tests** in `roadmap.test.mjs` using its `fixture`: `first review stores the rules sha and later pushes reuse it even if kit head moves`, `a kit change does not create a new check run or invalidate an existing verdict`, `kit down with no cache reviews without rules and says so in the summary`, `REVIEW_RULES=off sends no rules block`, `advisory mode never produces a rules-based failure`, `on mode fails the check on an R-2 finding citing changed lines`, `closed PRs are pruned from the store`.
- [ ] **Step 2: Run** `node --test deploy/reviewer/roadmap.test.mjs`. Expected: new tests FAIL.
- [ ] **Step 3: Implement.** In `reviewOne`, when `cfg.rulesMode !== 'off'`: `sha = cfg.rulesStore.get(key)`; `rules = await loadRules({..., sha})`; if no stored sha and `rules`, `set(key, rules.sha)`; build `rulesBlock`; after the verdict is parsed and before `decide`, call `enforceRules`. Do not touch `loadRepoPolicy`, `policy.version` or `verdictId`. Prune the store in `reviewRepository` with the set of open PR keys. Emit an `error` lifecycle event with category `upstream` when `loadRules` falls back or returns null.
- [ ] **Step 4: Run** `node --test deploy/reviewer/*.test.mjs` and `python3 -I scripts/quality_ratchet.py --base-sha $(git rev-parse origin/main)`. Expected: all PASS.
- [ ] **Step 5: Commit** `git commit -am "Apply shared engineering rules in reviews"`

### Task 6: Docs, deploy, and rollout

**Files:**
- Create: `deploy/reviewer/RULES.md`
- Modify: `deploy/reviewer/README.md` (link)

- [ ] **Step 1: Write `RULES.md`** (source in kit, sticky SHA, caps, tiers, `REVIEW_RULES`, fallback behaviour, kill switch, how to add a skill's rules file).
- [ ] **Step 2: Check** `scripts/deploy-os.py:140` globs `deploy/reviewer/*.mjs`, so `rules.mjs` deploys with no list edit; confirm with `python3 -m unittest tests.test_deployment`. Expected: OK.
- [ ] **Step 3: Commit, push, open the PR.** Expected: CI green and independent review approved. Do not merge Part B before Part A is merged.
- [ ] **Step 4 (owner action, not code):** confirm the Nix reviewer App is installed on `its-nix/kit` with contents read. Until then the loader returns `null` and reviews proceed without rules.
- [ ] **Step 5: Rollout.** Deploy with `REVIEW_RULES=advisory`. After a day of real PRs, read the logs and check summaries for `rules: <sha7>` and sensible rule IDs, then set `REVIEW_RULES=on` and restart the container. Record rounds per PR and tokens per PR before and after from the lifecycle log.

---

## Self-review (run)

- **Spec coverage:** rulebook and tiers (T1), kit AGENTS.md link and `self-review` (T1, T2), Hermes gap (T2 step 6), fetch/cache/last-good/sticky/no-invalidation (T3, T5), prompt block with first-pass completeness and rule IDs (T4), kill switch (T5), rollout and measurement (T6), founder action on App access (T6). No gaps.
- **Type consistency:** `{ sha, text, blockingIds }`, `loadRules`, `createRulesStore`, `renderRulesBlock`, `enforceRules`, `cfg.rulesMode` and `cfg.rulesStore` have the same names throughout.
- **Proportion:** about 1.2x the spec; code appears only as signatures and test names.
