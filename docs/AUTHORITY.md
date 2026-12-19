# Authority and change governance

The founder owns this policy. Founder approval for external effects (spend, outbound, public posts, payments, DNS and credentials) is unchanged.

## Durable changes

Developers use Superpowers for planning, implementation, independent review, remediation and verification. The NixKit pre-push hook reviews the outgoing changes on the development host using a fresh restricted reviewer. It excludes implementation models and blocks pushes with missing or stale evidence. Install the trusted hook and register the session before making changes in a managed clone.

The OS default branch requires a pull request and the GitHub Actions `verify` check on an up-to-date branch. Force pushes and deletion are blocked. The PR owner checks the reviewed base and head and enables native squash auto-merge behind required CI. To hold a PR, convert it to a draft and disable auto-merge before applying the hold label. Revalidate the local review and CI before rearming.

The local hook assumes a cooperating developer account. The independent reviewer checks whether changes to tests, workflows or deployment controls have a stated reason and preserve the intended safeguards.

Ordinary business events (CRM updates, analytics reads, approved procedure runs) are not PRs.

## Founder-gated external actions

Agents prepare these and never perform them:
- spending, paid campaigns, payments, pricing or contract commitments
- public posts and campaigns, bulk or unsolicited outbound
- DNS, credentials, consequential account or permission changes
- changes to these rules, GitHub rulesets or reviewer/check enforcement

**Queue protocol (Todoist, the founder's private personal project `Nix approvals`, label `nix-approval`).** The shared `Nix` workspace project is not used: it is visible to other workspace members and requests carry exact previews. One task per action. The title is `[approval] <venture>: <action>`. The description carries:
- action id (unique; reused on retries)
- venture
- target system
- the exact effect and preview
- estimated cost
- expiry
- executor

The founder executes the action, or approves a narrowly bounded method, and the receipt is recorded on the originating GitHub issue. A completed Todoist task is **not** an authenticated approval and never triggers an effect by itself. A missing reply is not approval; an expired request is closed. Agents check for an existing receipt (by action id) before queueing or executing anything, and never blindly retry an ambiguous irreversible action.

The founder's own Todoist account holds the queue. A T3 workflow submits a bounded request to a local spool and reads a status file for that request. The VPS host worker holds the account token outside container mounts and confines Todoist reads and writes to the configured private `Nix approvals` project. Expiry is the end of the stated UTC date. Preview and effect are rendered as literal text in the description. See the [setup, recovery and acceptance H runbook](FOUNDER-APPROVAL-QUEUE.md).

Credentials that could perform these effects are not given to the T3 runtime. A prompt rule does not enforce anything that the runtime credential allows.

**Founder exception D17 (2026-11-26), Google Drive, ended on 2026-12-19.** Direct Drive access lived in Hermes and was removed with it. T3 has no Drive credential. The founder deletes the Google app grant by hand.
