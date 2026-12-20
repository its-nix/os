# Venture knowledge base

Start here. This folder holds what the venture knows: its charter, decisions, evidence and lessons. Read the [charter](charter.md) first, then only the notes your task needs.

## Where a note goes

| Folder | Holds | Template | `type` |
| --- | --- | --- | --- |
| `charter.md` | Objective, customer, offer, metrics, constraints, stop rule | – | `venture` |
| `decisions/` | One decision per file: context, choice, consequences | [decision](_templates/decision.md) | `decision` |
| `experiments/` | One experiment per file: hypothesis, method, result, verdict | [experiment](_templates/observation.md) | `observation` |
| `customers/` | Segments, patterns and anonymized interview notes | [experiment](_templates/observation.md), adapted | `observation` or `reference` |
| `lessons/` | Lessons promoted from Hindsight by PR | [lesson](_templates/learning.md) | `learning` |
| `reference/` | Stack, runbooks, names of accounts | – | `reference` or `playbook` |

Create a folder with its first note. Name dated notes `YYYY-MM-DD-slug.md`.

## Rules

- Search before you write. Extend the existing note instead of adding a second one. An experiment note is finished at its verdict: a later test gets a new note.
- A note is `provisional` until a reviewed PR makes it `current`. A `current` note needs at least one entry in `sources`, and `authority` links to that PR.
- Replace a decision with a new note, and mark the old one `superseded` with `superseded-by` pointing to the new file. Never delete history.
- Link to files outside this folder with a full GitHub URL.
- Never store secrets, customer records, personal data, databases or large datasets here.
- If this repository is public, keep only public-safe text here, in the charter too. Sensitive notes (business client names, interview patterns, internal pricing and targets, contracts, strategy) go in the private company brain (`its-nix/brain`), added with `brain add`. Everyone in the organization can read the brain, so keep secrets and customer records out of it too. Anything that identifies a private person goes in neither place.

## Index

- [Charter](charter.md)
