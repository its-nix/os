# Venture knowledge base

Every venture keeps its knowledge in a `kb/` folder in its own repository, with one layout. The founder approved this on 2026-12-15 (decision O6). GitHub repository access is the isolation boundary.

The template is [`templates/venture-kb/`](../../templates/venture-kb/README.md). Its README holds the layout and the writing rules, so they are not repeated here.

## Add it to a venture

1. Copy `templates/venture-kb/` to `kb/` in the venture repository.
2. Fill in `kb/charter.md`.
3. Add one line to the repository's root `AGENTS.md`: "Read `kb/README.md` before product work."

## Ventures that already have one

Algua (`algua-kb/`), MeaBeclick (`mea-beclick-kb/`) and Pulse (`pulse-kb/`) already have a knowledge base. Their milestone M2 PR, made by the venture's own subagent, moves it to `kb/` with `git mv`, updates references, and adds the missing README, charter and front matter. No venture ends up with two knowledge bases, but a file that running code reads by its old path stays there until that code changes. Pulse has more than 40 notes with their own schema, so it moves when the venture is next active.

## Check it

The notes use the front matter of the company brain, so its validator works unchanged. From a checkout of `its-nix/brain`:

```sh
python scripts/validate.py --root /path/to/venture/kb
```

- It needs no Actions minutes. The agent runs it before it opens a PR that touches `kb/`.
- Do not use `--base` here. That option expects the knowledge base at the root of the repository.
- Links that leave `kb/` fail the check. Use full GitHub URLs.

## Sensitive notes

Until a venture repository is private, `kb/` holds only public-safe text. Its sensitive notes go in the private company brain (`its-nix/brain`), added with `brain add`. People with access to that repository can read every venture's notes there, so this is a temporary place, and secrets, client names and customer records stay out of it too. Everyone in the organization can read the brain. The notes move into `kb/` when the venture goes private.
