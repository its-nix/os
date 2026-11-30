# Stacks and bounded coverage

`reviewEligibility(cfg, pr)` permits open, non-draft, same-repository PRs against any selected base branch. `mergeEligibility` additionally requires the configured default branch. Use the latter for every automatic merge, auto-merge arming, or branch-update path.

`resolvePolicySource({repo, defaultBranch, pr, api, token})` returns `{ref, selectedBaseSha}`. For feature-base reviews it resolves the default branch through the commits API, then pins policy reads to that SHA. Selected-base policy must never supply approval or ownership rules. Diff, check identity and stale-result guards remain bound to the exact selected base SHA and head SHA. API or SHA failures must fail the review closed.

`planFileGroups(files, options)` consumes the complete compare file list. Upstream must verify the API did not truncate that list. It retains every file field, including renamed paths, and adds a `protected` flag through the injected `isProtected(file)` callback. Missing/empty patches, duplicate names, oversized single files and exceeded limits return `{ok:false,reason}`. No file is silently omitted. Defaults: 80,000 serialized UTF-8 bytes per group, 800,000 overall, 16 groups and 1,000 files. Set `maxGroupBytes` below the provider prompt limit with room for instructions, policy, prior findings, JSON punctuation and escaping; measure the final rendered prompt again before calling a provider.

`orchestrateGroupReviews({plan,reviewGroup,synthesize})` calls every planned group even if one fails. Callbacks return parsed verdict objects with `verdict`, string `summary`, and structured `findings`. Missing/invalid group results prevent synthesis and approval. The synthesis callback receives `{groups:[{id,verdict}],files}` and must perform cross-file review, then explicitly return `coveredGroupIds` containing every group ID exactly once. Missing/invalid/incomplete synthesis fails closed. Group blocking findings are retained even when synthesis omits them. Any group requesting changes prevents overall approval. These helpers never execute PR code or provide tools to a model.

Verification: `node --test deploy/reviewer/coverage.test.mjs`.
