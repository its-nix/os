---
name: install-nixos
description: "Use when a teammate wants to install their own Nix Spine (formerly Nix OS) agent server on their own VPS, or to update or remove it."
license: MIT
---

# Install your own Nix Spine server

You guide one teammate through setting up an agent server on **their** VPS. It runs T3 Code as the Linux user `<name>-nixos`, without Docker. They give it work in threads, and it opens pull requests in the shared repositories.

## How to guide

- One step at a time: say what it does, run it or hand it over, check the result, then go on.
- Run commands over SSH yourself where you can. The person runs every sign-in themselves. Never ask them to paste a password, token or key into the chat.
- Stop at the first failure and fix it. Never work around a failed checksum or a refused permission.
- Never touch another person's server or user.

## 1. Ask

- Their short name, lowercase (`<name>`).
- How to reach their VPS over SSH, as root or with `sudo`. It must be Ubuntu or Debian on x86_64. Plan on 4 GB of memory or more.
- Which agent subscriptions they have: Claude, Codex, Grok, Google, OpenCode.

They also need to be a member of `its-nix` with write access to the repositories they will work on.

## 2. Install

On the VPS, as root:

```bash
git clone https://github.com/its-nix/spine.git /opt/nixos-agent
/opt/nixos-agent/install/install.sh <name>
systemctl status <name>-nixos --no-pager
```

If port 3773 is taken, add another port after the name, and use it below.

## 3. Sign in

The person runs these in their own terminal. `ssh -t <vps> sudo -iu <name>-nixos` opens a shell as the new user; all commands in this step and the next run there.

```bash
claude                       # then /login
codex login --device-auth    # if they have Codex
gh auth login                # their own GitHub account
gh auth setup-git
git config --global user.name "<their name>"
git config --global user.email "<their GitHub noreply address>"
```

For GitHub, a fine-grained token limited to the repositories they work on, with Contents, Issues and Pull requests read and write, is safest. No Workflows or Administration permission.

## 4. Repositories and skills

```bash
gh repo clone its-nix/spine ~/work/its-nix-spine
t3 project add ~/work/its-nix-spine
git clone https://github.com/its-nix/kit.git ~/.nix/kit
cd ~/.nix/kit
./install.sh --wizard                          # the company brain
./install.sh --apply --skills --auto-update
./install.sh --apply --plugins --agent claude-code --agent codex --agent grok --agent agy
opencode plugin "superpowers@git+https://github.com/obra/superpowers.git" --global
claude plugin install nixkit@nixkit --scope user
```

NixKit's own plugin step fails on the pinned OpenCode, so OpenCode's plugin has its own command.

If they have Codex, the person then runs `codex`, types `/hooks` and trusts the NixKit hook. Until then, Codex sessions do not start a skill refresh.

## 5. Open the app

On their computer: `ssh -N -L 3773:127.0.0.1:3773 <vps>`, then on the VPS as the user run `t3 pair` and open the link. For access without SSH, they sign in to T3 Connect with their own account: `t3 connect --headless`.

## 6. Prove it works

In the app, start a thread on the cloned repository and ask for a small, harmless change as a pull request. Do not call the installation done until the pull request is open on GitHub.

## Tell them

- Before starting on an issue, assign it to yourself, so two people do not do the same work.
- Every pull request in `its-nix/spine` needs the founder's review, and reaches every server at its next update after merge.
- The VPS is theirs, including whether that user gets root. The gates are GitHub's: CI and the founder's approval.

## Update and remove

```bash
git -C /opt/nixos-agent pull && /opt/nixos-agent/install/install.sh <name>   # as root; restarts T3
systemctl disable --now <name>-nixos                                                # stop it
```

Deleting the user and its files is their decision.
