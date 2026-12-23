# NixKit skills in the T3 container

Operator runbook. Agents in `nixos-t3` get their skills from [NixKit](https://github.com/its-nix/kit). Set it up once. After that, starting a session in a harness pulls NixKit and refreshes the skills in the background, at most once every 30 minutes, and later sessions see them. One harness's hook refreshes all of them. Every command runs on the operator machine through the `nixos` SSH alias.

Anything merged into NixKit, or changed by the authors it links to, reaches these agents without a review here.

## Set up (once)

Do this right after the deploy that removed the pinned skill packs: until then T3 has no NixKit skills.

1. The removed skill mounts leave empty, root-owned folders behind. Remove them and give the folder back to the T3 user. This changes file ownership in the container, so it is a founder action:

   ```bash
   ssh -l nixos vps 'docker exec -u 0 nixos-t3 sh -c "find /var/lib/t3/.agents -mindepth 1 -type d -empty -delete; mkdir -p /var/lib/t3/.agents/skills && chown -R t3:t3 /var/lib/t3/.agents"'
   ```

2. Clone NixKit and install the skills and hooks. The first run takes about 15 minutes. Then install the plugins. OpenCode's plugin is added with its own command, because NixKit's installer uses one that the pinned OpenCode lacks.

   ```bash
   ssh -l nixos vps 'docker exec nixos-t3 sh -c "git clone -q https://github.com/its-nix/kit.git /var/lib/t3/.nix/kit && cd /var/lib/t3/.nix/kit && ./install.sh --apply --skills --auto-update --agent claude-code --agent codex --agent grok --agent agy --agent opencode"'
   ssh -l nixos vps 'docker exec -w /var/lib/t3/.nix/kit nixos-t3 ./install.sh --apply --plugins --agent claude-code --agent codex --agent grok --agent agy'
   ssh -l nixos vps 'docker exec nixos-t3 opencode plugin "superpowers@git+https://github.com/obra/superpowers.git" --global'
   ```

3. In Codex, run `/hooks` and trust the NixKit hook. Without this, Codex sessions do not start a refresh; they still get what another harness refreshed.

Keep the checkout on `main` with no local changes: otherwise it is not pulled.

## Check

```bash
ssh -l nixos vps 'docker exec nixos-t3 ls /var/lib/t3/.agents/skills'
ssh -l nixos vps 'docker exec nixos-t3 cat /var/lib/t3/.nix/refresh.log'    # written by the first hook-started refresh
```

Then start a new thread in T3 and look at the log again: it should have a new time. To refresh now:

```bash
ssh -l nixos vps 'docker exec -w /var/lib/t3/.nix/kit nixos-t3 ./install.sh --refresh'
```

A refresh updates skills. It does not install a plugin that is new to NixKit, and does not update OpenCode's plugins: run step 2's plugin commands again for those.

## Undo

Remove the NixKit `session-start.mjs` entry from each harness's hook file (see NixKit's README, "Auto-update"). Installed skills stay where they are.
