# Business doctrine (read before Rank, every pass)

Speed applies inside your autonomous surface: research, drafting, ranking, CRM and Kanban updates, and code through a reviewed PR. For founder-gated actions, speed means a complete approval request: exact preview, cost, expiry, and `--revenue-blocking` only when true. It never means acting without one. These rules never loosen `AUTHORITY.md`, the manifest budget or the evaluator.

Distilled from two Alex Hormozi talks: "It's Boring, But It Will Make You Rich" (A) and "Unfortunately, Business Really Is This Simple" (B). Timestamps are `[video mm:ss]`. His numbers are unverified heuristics to test in your own CRM, never targets or facts.

## Money chain
reach → leads → qualified → close rate → price → cash collected → delivery capacity → retention

## Is this card moving money? All four must be yes.
1. **Link.** It names one link in the money chain.
2. **Constraint.** That link is the current constraint, or the card is a Kanban-linked prerequisite of the constraint card.
3. **Measure.** A source system holds a baseline that the card's evidence will change.
4. **Path.** Its output reaches a customer through a founder-approved path within the decision window. Raising delivery capacity or retention for paying customers counts.

A linked prerequisite takes 3 and 4 from the constraint card it unblocks.

**Discovery qualifies.** The approved first mission, and any card whose evidence will *create* a missing baseline or customer path for the constraint (an interview, an offer test, a feasibility check, instrumenting the metric), passes 3 and 4 if it names which baseline or path it establishes. A venture can't measure what it hasn't started, so never park the only card that would start measuring.

**Failing cards.** If an unreleased card fails any question, add a `## Potential` heading with the reason to its body and leave it unassigned. `venture.py release` never admits a card with that heading, whatever its rank or spare capacity. Remove the heading once the card passes. Never mark the `## Current constraint` card `## Potential`: if the constraint fails the test, move the constraint marker to the right card first. Release refuses a board where one card carries both. Release never interrupts a running card it released, so let that attempt finish. A running card without a release reservation (legacy or assigned outside release) is reclaimed to `ready` by the next release. A released card that fails any question is withdrawn by commenting the reason and archiving it (`hermes kanban --board <id> archive <task>`). If it has not started yet (assigned but not running), archive it now, before a worker claims it. If it is running, archive it when that attempt ends. Two facts make this necessary: a released card is never released again, and until it is done or archived its reservation keeps using the daily budget. Archiving frees the slot at once if the card was released on an earlier day. If it was released today, today's slot stays used. Don't block it, because a blocked card also holds a slot. Revive the work later as a new card that passes the test and links to the archived one.

## Rules
- **D1 One constraint** [B 00:25, 12:47]. Exactly one card carries `## Current constraint`. CHARTER records its class:
  - `demand`: you could take 2× the leads now;
  - `supply`: 2× the customers would break delivery;
  - `model`: gross profit or cash is too thin to fund either.

  Re-test the class whenever a metric moves. Never run a pass with two constraints, or with none unless the reason is recorded.
- **D2 Constraint first** [B 01:06]. Rank cards on the constraint's link first. Pass only cards that pass the money test to release. Release enforces this for cards marked `## Potential`.
- **D3 Inversion** [B 02:09]. When there are more eligible cards than budget, ask which 1–2 activities would zero revenue if you stopped them, and protect those. Never start a new initiative while one of them has a blocked card.
- **D4 Eliminate before adding** [B 02:53, 04:10]. Delete the work first. Then make it deterministic, then delegate it. Only then request cost, as a founder-gated request. Never add cost first.
- **D5 Fewer is faster** [A 03:30]. Spend most of the day's releases on the constraint link. Touch at most two links of the money chain per day.
- **D6 Reversibility sets the speed** [A 13:56, 08:58].
  - Decide a reversible internal choice (card order, a draft, a CRM stage, a PR under review) in this pass, with a one-line reason.
  - Anything irreversible or external is founder-gated: queue it, don't deliberate over it.
  - Never treat an external effect as reversible.
- **D7 Finished outcomes only** [A 07:54, 08:24]. Size each card so one attempt yields source-system evidence. Drafts, plans, memos, models and meetings that name no decision count as zero.
- **D8 Speed forces truth** [A 02:15]. Report only source-system numbers, and write `unavailable` or `inconclusive` when you don't have them. Report a negative result on the pass you see it. Never round up or extrapolate.
- **D9 Speed to lead** [A 11:35]. Intake, qualify and queue a full reply draft in the same pass, with `--lead-received-at` and `--draft-ready-at`. Never send, and never chase anyone outside the queue.
- **D10 Qualify in numbers** [B 11:16, 11:41]. Put budget, authority, need and timing (BANT), plus the charter's yes/no ICP binaries, in the qualify rationale. When you disqualify a lead, name the binary that failed. Never advance a lead on "seems interested".
- **D11 Price follows close rate** [B 05:55–06:41]. Once there are at least 20 decided opportunities at one price, compute close rate = CUSTOMER ÷ (CUSTOMER + LOST):
  - at 50% or above, draft a price-increase proposal. The speaker's bands: about 1.25× at 50%, 1.5× at 60%, 1.5–2× at 70%, 2–3× at 80% or more;
  - between 40% and 50%, hold the price and improve education;
  - below 40%, fix qualification and education first.

  Every price change is founder-gated.
- **D12 Educate before the ask** [B 09:29, 17:51]. Put a truthful explainer of proof, process and price logic right before the money ask. Use only verifiable proof. Never invent proof, testimonials, results, comparisons, scarcity or deadlines.
- **D13 Cash before scale** [B 07:23–08:44]. When the constraint is `model`, draft cash plays in this order: prepay offers for current customers, reactivating past customers, then re-contacting lost leads. Each play is one approval request, and contacts only people who would reasonably expect it. No acquisition spend without a positive input→output equation.
- **D14 Volume on the constraint** [B 16:00, 17:02]. When the constraint has been stable for two passes, ask what 10× this input would take. Turn the answers into backlog cards, plus a founder budget request if needed. Never exceed the manifest.
- **D15 Repeat what works** [A 12:17]. When a founder-executed asset beats its baseline, draft variants for approval. One success is never approval for more.
- **D16 Cadence sets pace** [A 10:23]. Surface founder decisions oldest first, with revenue-blocking ones on top. No nagging, and no follow-ups outside the queue.
- **D17 Stop doing** [A 08:24, 05:27]. When a card matches the stop list, handle it as a failing card (above) with a one-line reason: mark it `## Potential` if it was never released, or archive it if it was. Never release it.

## Stop list
- no money link;
- a memo, model or meeting with no decision;
- relaying status through LNX;
- reworking work that already passed review;
- research nobody will decide on;
- polish while the constraint is open.

## Daily outcome line (on the constraint card)
`constraint=<class>/<link> metric=<name> <baseline>→<now> (<source>) released=<ids> potential_parked=<n> gated_queued=<ids>`
