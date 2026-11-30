# Reviewer lifecycle visibility

`observability.mjs` has no dependencies and never imports the reviewer entry point.
Run its checks with `node --test deploy/reviewer/observability.test.mjs`.

Integration points:

1. Import `createLifecycleLogger`, `errorCategory`, `eligibilityReason`,
   `heldForMerge`, `publishVisibility`, and `logBacklogHealth` in reviewer.mjs.
   Construct `const lifecycle = createLifecycleLogger(log, now)` in the work
   scheduler. Keep operational plain-text logging separate from lifecycle events.
2. Record queue timestamps only on first insertion, retaining the original time
   when a duplicate coalesces. Emit `queued` on insertion, `review_started` when
   work begins, and `review_finished` with a numeric duration. Call
   `logBacklogHealth(lifecycle, [...pending.values()], runningCount, now())`
   on enqueue/dequeue and each reconciliation. Each queued value needs an
   `enqueuedAt` epoch millisecond timestamp. This helper reports age; it does not
   implement an HTTP health endpoint.
3. In reviewRepository, compute `eligibilityReason(repoCfg, pr)` before its
   eligibility early return. Emit `excluded` with that reason. Holds stay
   review-eligible and are reported separately through `heldForMerge`; they
   continue blocking merge through existing gates. Do not use the visibility
   module to change any merge decision.
4. Publish queued/waiting/excluded states with
   `await publishVisibility(repoCfg, token, pr, state, { gh: api, runs, now })`.
   `runs` MUST contain all current App-owned runs for this head from the existing
   paginated `listReviewRuns`; an empty default is for a new head only. Publication
   has a static safe summary and exact head/base/ref/repository/PR binding.
   Exclusions complete with **failure**, never skipped/neutral/success. Pending
   visibility never overwrites a real review. Excluded publication can create a
   newer failing run after a completed verdict without modifying its evidence.
   Serialize publication with the scheduler's existing per-PR work.
5. In reviewOne's `active` predicate explicitly ignore runs whose external_id
   starts with `visibility:`. Otherwise a waiting check falsely looks like a
   provider already running. Its existing stale-run selection may reuse a pending
   visibility run and replace the external_id with the existing `pending` binding
   when genuine review starts. A completed excluded run has no policy verdict
   binding, so reviewOne correctly re-reviews when eligibility returns. Never
   use visibility checks as review evidence or as approval inputs.
6. Emit provider_started/provider_finished with the allowlisted provider,
   head/base and duration; review_finished with final conclusion; retry_scheduled
   with numeric retryAt; merge_finished after the existing merge gates succeed.
   Emit error with `errorCategory(error)`. Do not log exception messages, API
   bodies, model output, prompts, secrets, credentials, or tokens.

Allowed events and fields are hardcoded; unknown fields and enum values are
omitted. Error categories are bounded: rate-limit, authorization, upstream,
timeout, network, operation-failed. The logger catches sink failures so an
unavailable log destination cannot approve a review or abort work.

Publication is informational, never a policy verdict. Callers must retain
existing fresh-head/base validation, provider isolation, protected-path approval,
CI and merge gates. No log event is sufficient evidence for merging.
