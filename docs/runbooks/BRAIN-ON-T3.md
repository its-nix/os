# The Nix brain in the T3 container

Operator runbook. The company brain (`its-nix/brain`) is installed once, by hand, into the harnesses inside `nixos-t3`. After that, every deploy runs `brain refresh` so they stay current. Every command below runs on the operator machine through the `nixos` SSH alias, like the other guides.

What agents see:

- Claude Code gets the brain index at session start.
- Codex needs a person to approve the brain hook once (in Codex, `/hooks`). Until then, unattended Codex runs use the brain skill and run `brain index` themselves.
- Grok and Antigravity (`agy`) learn about the brain from its skill, which tells them to run `brain index`.
- OpenCode does not get the brain here (see the warning below).

## Before you start

The GitHub token in `nixos-t3` must read `its-nix/kit` and `its-nix/brain`, and write `its-nix/brain` (so agents can add notes). Changing that token is a founder action; do not widen it yourself. Check what the container has:

```bash
ssh -l nixos vps 'docker exec nixos-t3 gh auth status'
ssh -l nixos vps 'docker exec nixos-t3 gh api repos/its-nix/brain --jq .permissions'
```

`pull` and `push` must both be `true`. If the container has no GitHub login, the founder signs it in with their token on stdin, never on the command line: `ssh -l nixos vps 'docker exec -i nixos-t3 gh auth login --with-token' < token-file`.

## Install (once)

**Never let the wizard set up OpenCode or Pi on this server.** The wizard does it with a symlink in `/var/lib/t3/.agents/skills`, and the deploy's pack inventory (`deploy/packs/mounts.py`) refuses to run when any T3 skills folder holds a symlink: every deploy and the daily reconcile would then fail before Compose starts. `NIX_BRAIN_SKIP_AGENTS` keeps the wizard away from them. It needs kit #53 or later.

```bash
ssh -l nixos vps 'docker exec nixos-t3 sh -c "cd /var/lib/t3 && { [ -d kit ] || git clone https://github.com/its-nix/kit.git kit; } && cd kit && git pull --ff-only && NIX_BRAIN_SKIP_AGENTS=opencode,pi ./install.sh --wizard --yes"'
```

The wizard lists each step before it runs it. A token limited to chosen repos cannot answer GitHub's membership question; the wizard handles that by checking that the token can read `its-nix/brain` (kit #51). The brain write copy lands in `/var/lib/t3/.nix/brain`. The `kit` checkout is only a clone to run the wizard from.

## Check

First, that the deploy will accept the home. This must print nothing:

```bash
ssh -l nixos vps 'docker exec nixos-t3 find /var/lib/t3/.agents/skills /var/lib/t3/.codex/skills /var/lib/t3/.claude/skills /var/lib/t3/.config/opencode/skills /var/lib/t3/.config/opencode/skill /var/lib/t3/.gemini/antigravity-cli/skills -type l 2>/dev/null'
```

If it lists a link, delete that link (`rm <path>`, a symlink only) before the next deploy. Then:

```bash
ssh -l nixos vps 'docker exec nixos-t3 node /var/lib/t3/.nix/brain/bin/brain index | head -3'
ssh -l nixos vps 'docker exec nixos-t3 claude plugin list | head -4'
```

The first line must read `# Nix brain: <N> notes, ...`. Then ask an agent in the T3 cockpit: "What is the first line of the Nix brain index?"

## Refresh

The deploy runs `brain refresh` in the container after the health check and the receipt, with a two-minute limit. It is best effort: if it fails, the deploy stays healthy and the deploy job output shows `brain refresh skipped`. `brain refresh` runs at most once every 6 hours, so the daily 05:17 UTC reconcile is the real cadence. To run it now:

```bash
ssh -l nixos vps 'docker exec nixos-t3 node /var/lib/t3/.nix/brain/bin/brain refresh'
```

## Undo

Remove the plugin with each harness's own command, then only the brain's own files. Do not delete `/var/lib/t3/kit` or the rest of `/var/lib/t3/.nix`: other things may live there, and the brain copy may hold a note that has not been pushed yet (check with `git -C /var/lib/t3/.nix/brain status` first).

```bash
ssh -l nixos vps 'docker exec nixos-t3 claude plugin uninstall brain@nixkit --scope user'
ssh -l nixos vps 'docker exec nixos-t3 codex plugin remove brain@nixkit'
ssh -l nixos vps 'docker exec nixos-t3 agy plugin uninstall brain'
ssh -l nixos vps 'docker exec nixos-t3 grok plugin list'    # note the brain entry's name, like brain-1a2b3c4d
ssh -l nixos vps 'docker exec nixos-t3 grok plugin uninstall brain-1a2b3c4d'    # use the name from the list
ssh -l nixos vps 'docker exec nixos-t3 mv /var/lib/t3/.nix/brain /var/lib/t3/.nix/brain.removed'
```

With the write copy moved aside, the deploy's `brain refresh` fails and is skipped, so nothing else needs changing. Delete `brain.removed` once you have checked it holds nothing unpushed.
