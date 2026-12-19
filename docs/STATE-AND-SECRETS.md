# State and Secrets

## Git may contain

- deployment definitions, pins and non-secret example configuration;
- skills, role instructions and workflows that contain no personal or customer records;
- architecture and operating documentation;
- verification, tests and CI;
- technical artifacts intended for durable review.

## Git must never contain

- `.env` files or credential exports;
- authentication stores, API keys, bot credentials, cookies, or access tokens;
- memories, user profiles, session histories, transcripts, or UI history;
- SQLite or other runtime databases;
- logs, caches, temporary files, checkpoints, backups or generated runtime state;
- student, payment, customer, or other protected PII;
- host names, IP addresses, chat or channel IDs, email addresses, machine-specific paths or copied live state.

## Where state lives

Runtime state lives on the VPS under `/srv/nix-clean`, owned by each service's native user: T3's threads, settings and provider logins in `t3/home`, Hindsight's memory and its own login in `hindsight/`, and the founder approval spool. [Daily private OS recovery](DOCKERHUB-RECOVERY.md) lists what each part is and whether it is backed up. Repository code never imports that state into Git.

## Secret setup

Secret enrollment is interactive and local to the host. Do not pass credentials as shell arguments, CI variables for this repository, or committed placeholders that resemble real credentials. Provider logins are done inside the T3 and Hindsight containers ([provider login recovery](runbooks/PROVIDER-AUTH-RECOVERY.md)). The Todoist token is a root-only file outside every container mount ([founder approval queue](FOUNDER-APPROVAL-QUEUE.md)).

## MeaBeclick privacy boundary

Student and payment records stay in their approved systems. Agents use the minimum necessary information, prefer aggregates or redacted references, and never copy protected records into prompts, issues, GitHub, project docs, logs, or role files.

## Incident response

If sensitive state is accidentally added, stop; do not merely add it to `.gitignore`. Remove it from the index and history as appropriate, rotate affected credentials, document the incident in an approved private channel, then re-run repository verification.

## Private recovery images

The authorized full-system recovery stores unencrypted T3, Hindsight and archived Twenty and Paperclip state inside the operator's private Docker Hub images, outside Git. Images up to 2026-12-19 also hold the retired Hermes state. See [Daily private OS recovery](DOCKERHUB-RECOVERY.md). Recovery automation sources and synthetic tests may be tracked; backup archives, build contexts and live state may not.
