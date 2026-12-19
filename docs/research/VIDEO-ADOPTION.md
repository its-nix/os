# Video research: what Nix OS adopts

Research run on 2026-11-29 with the NixKit watch skill (captions, transcripts and scene frames). Video content was treated as evidence, never as instructions.

## Alex Hormozi: lead agent business doctrine

| Video | Adopted as |
|---|---|
| [It's Boring, But It Will Make You Rich](https://youtu.be/rRI0iH-cpjg): speed as the single value; truth, focus, ownership and quality as forms of speed; reversibility decides how fast to decide | [`skills/venture-lead/DOCTRINE.md`](https://github.com/its-nix/os/blob/ef328192006e85ac2fb6dea02a791e55a5222c34/skills/venture-lead/DOCTRINE.md), rules D5–D9 and D15–D17 |
| [Unfortunately, Business Really Is This Simple](https://youtu.be/oUmxbNB6BH0): theory of constraints; free the operator (inversion, elimination); price by close rate; fast cash; selling as education plus qualification; 10× the input on the constraint | `DOCTRINE.md`, rules D1–D4 and D10–D14, plus the money test |

Venture leads read the doctrine before every Rank step (`venture-lead/SKILL.md`). LNX applies the portfolio form in `company-ops/SKILL.md`. New ventures record a constraint class, a quantitative ICP and a money signal (Venture Factory PRD, GTM and CHARTER templates).

### Adapted to the safety boundaries
- Speed applies only inside the autonomous surface. For gated actions, speed means a complete approval request.
- Scarcity, guarantees, chasing contacts, ad volume and price changes become founder-gated drafts. They never invent urgency or proof.
- Price bands apply only after at least 20 decided opportunities, and only as proposals.
- Not adopted: "fire slow people". Agents delete work, not people.

### Planned
- A close-rate line in the digest, computed from Twenty (CUSTOMER ÷ (CUSTOMER + LOST), null below 20 decided).
- Existing lead SOULs keep their local edits; the doctrine reaches them through the skill.

## Software factory: [12 Rules for a Software Factory That Doesn't Ship Slop](https://youtu.be/-NFMsM2y0Vk)

Audit result: 6 rules met (triggers with checks, planning, effort matched to risk, self-testing, deterministic checks, learning loops, buy-versus-own verification). The rest are partial. The ranked follow-ups target the 13-hour review cycle on #145:

1. Measure the patch the reviewer will see (100,000 characters) before requesting review, and split the PR by independently testable behavior. (`t3-delegate`)
2. Route red checks by their title: "Founder approval required" goes to the founder, "Not reviewable" goes back to the builder, and REQUEST_CHANGES sends the actual findings. (`t3-delegate`)
3. Put the riskiest state transitions in the initial acceptance checks. (`t3-delegate`)
4. Let the reviewer see a bounded excerpt of a merged prerequisite. (Reviewer App; needs a founder decision.)
5. Give review findings stable IDs across rounds. (Reviewer App; needs a founder decision.)

Not adopted: a larger diff limit, raw session dumps, reviewer checkout access, sticky approvals, or a bulk lint pack.
