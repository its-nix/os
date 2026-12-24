# Authority and change governance

The founder owns this policy. Founder approval for external effects (spend, outbound, public posts, payments, DNS and credentials) is unchanged.

## Durable changes

Developers use Superpowers for planning, implementation, remediation and verification. The NixKit pre-push review gate is removed, and no independent review is required while it is redesigned.

The OS default branch requires a pull request and the GitHub Actions `verify` check on an up-to-date branch. Force pushes and deletion are blocked. The PR owner checks the reviewed base and head and enables native squash auto-merge behind required CI. To hold a PR, convert it to a draft and disable auto-merge before applying the hold label. Revalidate CI before rearming.

Ordinary business events (CRM updates, analytics reads, approved procedure runs) are not PRs.

## Founder-gated external actions

Agents prepare these and never perform them:
- spending, paid campaigns, payments, pricing or contract commitments
- public posts and campaigns, bulk or unsolicited outbound
- DNS, credentials, consequential account or permission changes
- changes to these rules, GitHub rulesets or reviewer/check enforcement

An agent asks in its thread or on the GitHub issue, with the exact effect, cost and target. A missing reply is not approval. Credentials that could perform these effects are not given to agents: a prompt rule does not enforce anything that a credential allows.
