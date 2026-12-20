# The Nix brain in the T3 container

Operator runbook. The company brain (`its-nix/brain`) is installed once, by hand, into the harnesses inside `nixos-t3`. After that, every deploy runs `brain refresh` so they stay current. All commands run from the operator machine over the `nixos` SSH alias, like the other guides.

What agents see:

- Claude Code gets the brain index at session start.
- Codex needs a person to approve the brain hook once (in Codex, `/hooks`). Until then, unattended Codex runs use the brain skill and run `brain index` themselves.
- Grok, Antigravity (`agy`) and OpenCode learn about the brain from its skill, which tells them to run `brain index`.

## Before you start

The GitHub token in `nixos-t3` must read `its-nix/kit` and `its-nix/brain`, and write `its-nix/brain` (so agents can add notes). Changing that token is a founder action; do not widen it yourself. Check what the container has:

```bash
ssh -l nixos vps 'docker exec nixos-t3 gh auth status'
ssh -l nixos vps 'docker exec nixos-t3 gh api repos/its-nix/brain --jq .permissions'
```

`pull` and `push` must both be `true`. If the container has no GitHub login, sign it in with the founder's token on stdin, never on the command line: `docker exec -i nixos-t3 gh auth login --with-token < token-file`.

## Install (once)

```bash
ssh -t -l nixos vps 'docker exec -it nixos-t3 sh -c "cd /var/lib/t3 && { [ -d kit ] || git clone https://github.com/its-nix/kit.git kit; } && cd kit && git pull --ff-only && ./install.sh --wizard --yes"'
```

The wizard lists each step before it runs it. A token limited to chosen repos cannot answer GitHub's membership question; the wizard handles that by checking that the token can read `its-nix/brain` (kit #51). The brain write copy lands in `/var/lib/t3/.nix/brain`.

## Check

```bash
ssh -l nixos vps 'docker exec nixos-t3 node /var/lib/t3/.nix/brain/bin/brain index | head -3'
ssh -l nixos vps 'docker exec nixos-t3 claude plugin list | head -4'
```

The first line must read `# Nix brain: <N> notes, ...`. Then ask an agent in the T3 cockpit: "What is the first line of the Nix brain index?"

## Refresh

The deploy runs `brain refresh` in the container after the health check, with a two-minute limit. It is best effort: if it fails, the deploy still succeeds and prints `brain refresh skipped` to the host log. `brain refresh` runs at most once every 6 hours, so the daily 05:17 UTC reconcile is the real cadence. To run it now: `docker exec nixos-t3 node /var/lib/t3/.nix/brain/bin/brain refresh`.

## Undo

Remove the plugin with each harness's own command, then the copies:

```bash
docker exec nixos-t3 claude plugin uninstall brain@nixkit --scope user
docker exec nixos-t3 codex plugin remove brain@nixkit
docker exec nixos-t3 grok plugin list                  # note the brain entry's name, like brain-1a2b3c4d
docker exec nixos-t3 grok plugin uninstall <that name>
docker exec nixos-t3 agy plugin uninstall brain
docker exec nixos-t3 rm -rf /var/lib/t3/.agents/skills/brain /var/lib/t3/.nix /var/lib/t3/kit
```

With the write copy gone, the deploy's `brain refresh` fails and is skipped, so nothing else needs changing.
