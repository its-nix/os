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

The founder executes the action, or approves a narrowly bounded method, and the receipt is recorded on the originating Kanban card. A completed Todoist task is **not** an authenticated approval and never triggers an effect by itself. A missing reply is not approval; an expired request is closed. Agents check for an existing receipt (by action id) before queueing or executing anything, and never blindly retry an ambiguous irreversible action.

The founder's own Todoist account holds the queue. Hermes submits a bounded request to a local spool and reads a status file for that request. The VPS host worker holds the account token outside container mounts and confines Todoist reads and writes to the configured private `Nix approvals` project. Expiry is the end of the stated UTC date. Preview and effect are rendered as literal text in the description. See the [setup, recovery and acceptance H runbook](FOUNDER-APPROVAL-QUEUE.md).

Credentials that could perform these effects are not given to Hermes or T3 runtimes. A prompt rule does not enforce anything that the runtime credential allows.

**Founder exception D17 (2026-11-26), Google Drive.** The founder explicitly chose direct Drive access from Hermes with their own Google account over a separate account or a host-side sync, accepting the risk. The pinned `gws` CLI in the Hermes image holds an OAuth grant with the `drive` scope. That grant is account-wide and readable by every Hermes profile (one container, one uid): a prompt-injected or misbehaving Hermes session could read, change or delete files outside My Drive/Nix, change sharing, or copy the credential. The `google-drive` skill's rules (stay inside Nix, never share or change permissions, never delete outside Nix) are conduct, not enforcement. Sharing and permission changes remain founder-gated actions that agents must not perform. Limits that are enforced: Drive is the only Workspace data scope requested (no Gmail, Calendar or Admin), T3 has no Drive credential and does not mount Hermes state (tested), and the founder can revoke the grant at any time from their Google account's third-party access page. [Drive access and recovery](KNOWLEDGE-VAULT.md#access-and-recovery)
