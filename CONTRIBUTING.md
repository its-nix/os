# Contributing to Nix OS

[`AGENTS.md`](AGENTS.md) holds the rules, the layout and the verification commands, for people and agents alike. Read it before any change.

## Safety

Never add credentials, tokens, `.env` files, authentication stores, memories, sessions, transcripts, databases, logs, caches, backups, UI metadata, customer, student or payment data, or copied live state. Use `${HOME}` placeholders instead of machine-specific paths. [State and secrets](docs/STATE-AND-SECRETS.md) lists what Git may and may not hold.

## Change discipline

1. Read [`docs/refactor/PROGRESS.md`](docs/refactor/PROGRESS.md) before changing the architecture.
2. Keep deployment code, tests and documentation consistent in the same pull request.
3. Use a branch from `origin/main` and a pull request. Never push to `main`.
4. Commit, then run:

```bash
python3 -m unittest discover -s tests
python3 scripts/verify.py
```
