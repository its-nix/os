# The Nix brain in the T3 container

Operator runbook. The company brain (`its-nix/brain`) is installed once, by hand, into the harnesses inside `nixos-t3`. After that, every deploy runs `brain refresh` so they stay current. Every command below runs on the operator machine through the `nixos` SSH alias, like the other guides.

What agents see:

- Claude Code gets the brain index at session start.
- Codex needs a person to approve the brain hook once (in Codex, `/hooks`). Until then, unattended Codex runs use the brain skill and run `brain index` themselves.
- Grok and Antigravity (`agy`) learn about the brain from its skill, which tells them to run `brain index`.
- OpenCode does not get the brain here (see the warning below).

## Before you start

The GitHub token in `nixos-t3` must read and write `its-nix/brain` (so agents can add notes). `its-nix/kit` is public, so the token needs nothing there. A fine-grained token has one Contents permission for all the repositories it lists, so list only `its-nix/brain` and the repositories agents already work in; do not add `its-nix/kit`. Changing that token is a founder action; do not widen it yourself. Check what the container has:

```bash
ssh -l nixos vps 'docker exec nixos-t3 gh auth status'
ssh -l nixos vps 'docker exec nixos-t3 gh api repos/its-nix/brain --jq .permissions'
```

`pull` and `push` must both be `true`. That shows the founder's account rights, not the token's: the founder also confirms in GitHub that the token itself has **Contents: Read and write** and lists `its-nix/brain`. If the container has no GitHub login, the founder signs it in with their token on stdin, never on the command line: `ssh -l nixos vps 'docker exec -i nixos-t3 gh auth login --with-token' < token-file`.

## Install (once)

**Never let the wizard set up OpenCode or Pi on this server.** The wizard does it with a symlink in `/var/lib/t3/.agents/skills`, and the deploy's pack inventory (`deploy/packs/mounts.py`) refuses to run when any T3 skills folder holds a symlink: every deploy and the daily reconcile would then fail before Compose starts. `NIX_BRAIN_SKIP_AGENTS` keeps the wizard away from them. It needs kit #53 or later.

```bash
ssh -l nixos vps 'docker exec nixos-t3 sh -c "d=/var/lib/t3/kit-\$(date +%Y%m%d%H%M%S) && git clone -q https://github.com/its-nix/kit.git \$d && cd \$d && git checkout -q --detach 50af53b3406a1aca2182fab83fbb301ff6280b2c && NIX_BRAIN_SKIP_AGENTS=opencode,pi ./install.sh --wizard --yes"'
```

Every install runs from a fresh clone, checked out at exactly kit commit `50af53b34` (the merge of kit #53, which adds `NIX_BRAIN_SKIP_AGENTS`), so a local edit, an old checkout or a later change to kit's default branch can never decide what runs. To move to a newer kit, review it, then change the commit in this command.

The wizard lists each step before it runs it. A token limited to chosen repos cannot answer GitHub's membership question; the wizard handles that by checking that the token can read `its-nix/brain` (kit #51). The brain write copy lands in `/var/lib/t3/.nix/brain`. The `kit-<timestamp>` clone is only there to run the wizard from; leave it.

**Give the container a git identity.** `brain add` commits inside the container, and git refuses to commit without a name and email. The wizard does not set one. Check, and set one only if both lines come back empty:

```bash
ssh -l nixos vps 'docker exec nixos-t3 git config --global user.name; docker exec nixos-t3 git config --global user.email'
ssh -l nixos vps 'docker exec nixos-t3 sh -c "git config --global user.name \"Nix OS\" && git config --global user.email nix-os@users.noreply.github.com"'
```

Notes still show on GitHub under the account the container's `gh` is signed in as; this identity only fills the commit's author line.

## Check

First, that no symlink will stop the deploy. All three commands must print nothing. (The deploy's pack inventory also rejects other odd layouts, such as a regular file where a skills folder should be; these commands only check for links, and the first deploy after the install is the full test.) The first looks for a link in a skills folder or in any folder above it (the inventory refuses either); the second looks for a link inside the skills folders; the third shows any error other than "folder does not exist" (for example a folder the T3 user cannot read, which the inventory also refuses):

```bash
ssh -l nixos vps 'docker exec -w /var/lib/t3 nixos-t3 find .agents .agents/skills .codex .codex/skills .claude .claude/skills .config .config/opencode .config/opencode/skills .config/opencode/skill .gemini .gemini/antigravity-cli .gemini/antigravity-cli/skills -maxdepth 0 -type l 2>/dev/null'
ssh -l nixos vps 'docker exec nixos-t3 find /var/lib/t3/.agents/skills /var/lib/t3/.codex/skills /var/lib/t3/.claude/skills /var/lib/t3/.config/opencode/skills /var/lib/t3/.config/opencode/skill /var/lib/t3/.gemini/antigravity-cli/skills -type l 2>/dev/null'
ssh -l nixos vps 'docker exec -w /var/lib/t3 nixos-t3 sh -c "find .agents/skills .codex/skills .claude/skills .config/opencode/skills .config/opencode/skill .gemini/antigravity-cli/skills -type l 2>&1 >/dev/null | grep -v \"No such file or directory\""'
```

Folders that do not exist are normal, so the first two hide those errors. If either lists a link, find out what made it. A link to the brain (`readlink` shows exactly `/var/lib/t3/.nix/brain/skills/brain`) came from a wizard run without `NIX_BRAIN_SKIP_AGENTS`: delete that one link (`rm <path>`, a symlink only). Anything else is not ours: ask before touching it, and do not deploy until it is sorted out.

Then:

```bash
ssh -l nixos vps 'docker exec nixos-t3 node /var/lib/t3/.nix/brain/bin/brain index | head -3'
ssh -l nixos vps 'docker exec nixos-t3 claude plugin list | grep brain@nixkit'
```

The first line must read `# Nix brain: <N> notes, ...`. Then ask an agent in the T3 cockpit: "What is the first line of the Nix brain index?"

To prove that agents can write, add a throwaway note from the container, then remove it with a pull request in `its-nix/brain` (there is no `brain delete`). The first run after the install did this: `brain add` opened a pull request and squash-merged it on its own.

```bash
printf '%s\n' 'Write test. Safe to delete.' | ssh -l nixos vps 'docker exec -i -w /work nixos-t3 node /var/lib/t3/.nix/brain/bin/brain add --type research --venture nix-os --title "Brain write test" --slug brain-write-test'
```

## Refresh

The deploy runs `brain refresh` in the container after the health check and the receipt, with a two-minute limit on the host's `docker exec` call (the client stops waiting; a process already running in the container is not killed). It is best effort: if it fails, the deploy stays healthy and the deploy job output shows `brain refresh skipped`. `brain refresh` runs at most once every 6 hours, so the daily 05:17 UTC reconcile is the real cadence. To run it now:

```bash
ssh -l nixos vps 'docker exec nixos-t3 node /var/lib/t3/.nix/brain/bin/brain refresh'
```

## Undo

Remove the plugin with each harness's own command, then only the brain's own files. **Run the commands one at a time, and run the last one (the move) only after every earlier one succeeded or said the plugin is not installed. If one fails for another reason, stop and fix it first: do not move the checkout while a harness still points at it.** Do not delete the `kit-*` clones or the rest of `/var/lib/t3/.nix`: other things may live there, and the brain copy may hold a note that has not been pushed yet. The brain copy is moved aside, not deleted.

```bash
ssh -l nixos vps 'docker exec nixos-t3 claude plugin uninstall brain@nixkit --scope user'
ssh -l nixos vps 'docker exec nixos-t3 codex plugin remove brain@nixkit'
ssh -l nixos vps 'docker exec nixos-t3 agy plugin uninstall brain'
ssh -l nixos vps 'docker exec nixos-t3 grok plugin list'    # note the brain entry's name, like brain-1a2b3c4d
ssh -l nixos vps 'docker exec nixos-t3 grok plugin uninstall brain-1a2b3c4d'    # use the name from the list
ssh -l nixos vps 'docker exec nixos-t3 sh -c "l=/var/lib/t3/.agents/skills/brain; if [ -L \$l ]; then case \$(readlink \$l) in /var/lib/t3/.nix/brain/skills/brain) rm \$l || exit 1;; *) echo not-a-brain-link; exit 1;; esac; fi; mv /var/lib/t3/.nix/brain /var/lib/t3/.nix/brain.removed-\$(date +%Y%m%d%H%M%S)"'
```

With the write copy moved aside, the deploy's `brain refresh` fails and is skipped, so nothing else needs changing. The checkout is now at `/var/lib/t3/.nix/brain.removed-<timestamp>`, a new name each time. **Leave it there.** It may hold a note that exists nowhere else, and no quick command proves it does not, so this runbook never deletes it. Removing it is a separate decision for a person who has looked through it. The `sh -c` above also removes a leftover OpenCode link to the brain, if an earlier wizard run made one, and stops without moving anything if that link points anywhere but exactly there, or cannot be removed.
