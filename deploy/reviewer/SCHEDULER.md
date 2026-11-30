# Per-PR reviewer scheduler

`createScheduler` in `scheduler.mjs` accepts `execute(job)`, `concurrency` (3),
`capacity` (1024 distinct PRs including active PRs), `stateFile`, `onEvent`, and
injectable `now`, `later`, `cancel`. Call `run()` after constructing it. Call
`enqueue({repo, number, head, base, revision})` for each discovered PR. Head and
base should identify the observed commits; revision is an optional bounded
current-state fingerprint for other relevant state. Identity fields default to
empty strings for webhook hints; prefer fetching live state before enqueueing.
The return value is false only when a new PR exceeds capacity. Preserve webhook
503 on rejection, and allow later reconciliation to rediscover rejected work.

Identical pending and active identities coalesce. A new identity replaces pending
work for that PR; it never executes beside its active predecessor. Use
`enqueue(identity, {force:true})` for a relevant same-head event which arrived
during execution and must cause one trailing evaluation. Capacity counts distinct
PRs, with at most one active plus one pending identity per PR. Repository dispatch
rotates in lexical round robin order, FIFO within each repository. A blocked PR
uses one worker; others continue up to the configured bound.

`execute` must resolve the installation repository from the refreshed installed
repository map and fetch the PR again before calling the existing review pipeline.
Startup must finish installation discovery before `run()` so recovered jobs are
checked against current installation access. Missing repositories should be safely
dropped. Sweeps should discover open PRs and enqueue each separately, rather than
putting a whole repository review or sweep inside one worker. Keep discovery
serialized/coalesced independently. Due retry timers should enqueue the current
PR identity with force enabled; the scheduler has no retry or cooldown policy.

Construct `const limitProvider = createProviderLimiter()` once per process and
wrap only provider CLI calls as `limitProvider(provider, () => runCLI(...))`.
Provider selection, author exclusions, cooldown logic, policy loading, checks,
merge binding, and live safety rechecks remain in the existing review code.
Provider waiters count toward the worker bound; provider calls may serialize,
while other providers remain independent.

Events contain `{type, job, at, queued, active}`. Types are `queued`, `deferred`
(queued behind an active same-PR job), `start`, `finish`, and `backlog` (rejection).
Finish includes `ok`; persistence failure adds `persistenceFailed:true` and stops
new execution. Event callback failures are isolated. Counters are instantaneous;
job data is metadata only. Never pass credentials, prompts, or model output in
identity fields or event handlers.

State stores only whitelisted PR identity fields, with mode 0600, fsync, atomic
rename, and directory fsync. Active jobs remain on disk until completion; a newer
pending identity supersedes the old active one on recovery. Interrupted jobs are
re-evaluated at least once after restart; existing check idempotency and live
rechecks remain required. Only one scheduler process may own a state file. Invalid
state fails startup rather than silently losing work. Persistence write errors
reject enqueue before in-memory acceptance. A finish write error stops dispatch
and preserves the recoverable identity. `stop()` pauses new dispatch and cancels
the pending timer; active jobs finish normally. `idle()` waits until all work is
finished (it does not bypass a stopped scheduler). `snapshot()` returns current
metadata arrays.

Run `node --test deploy/reviewer/scheduler.test.mjs` for deterministic timer tests
covering repository fairness, blocked work, same-PR exclusion/coalescing, capacity,
restart recovery, metadata-only persistence, and provider lock release on error.

An execute rejection emits `finish` with `ok:false` and completes that queue
identity. The caller must schedule retry or rely on reconciliation; execution
errors are not automatically retried in a hot loop.
