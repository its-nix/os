---
name: install-nixos
description: "Use when a teammate wants to install their own Nix OS agent server on their own VPS, or to update or remove it."
license: MIT
---

# Install your own Nix OS server

You guide one teammate through setting up an agent server on **their** VPS. It runs T3 Code as the Linux user `<name>-nixos`, without Docker, and turns issues labeled `agent:<name>` in the shared repositories into pull requests.

## How to guide

- One step at a time: say what it does, run it or hand it over, check the result, then go on.
- Run commands over SSH yourself where you can. The person runs every sign-in themselves. Never ask them to paste a password, token or key into the chat.
- Stop at the first failure and fix it. Never work around a failed checksum or a refused permission.
- Never touch the company server or another person's user.

## 1. Ask

- Their short name, lowercase (`<name>`).
- How to reach their VPS over SSH, as root or with `sudo`. It must be Ubuntu or Debian on x86_64. Plan on 4 GB of memory or more.
- Which agent subscriptions they have: Claude, Codex, Grok, Google, OpenCode. The workflow uses Claude.

They also need to be a member of `its-nix` with write access to the repositories they will work on.

## 2. Install

On the VPS, as root:

```bash
git clone https://github.com/its-nix/os.git /opt/nixos-agent
/opt/nixos-agent/deploy/personal/install.sh <name>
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
gh repo clone its-nix/os ~/work/its-nix-os
t3 project add ~/work/its-nix-os
git clone https://github.com/its-nix/kit.git ~/.nix/kit
cd ~/.nix/kit
./install.sh --wizard                          # the company brain
./install.sh --apply --skills --auto-update
./install.sh --apply --plugins
claude plugin install nixkit@nixkit --scope user
```

The repositories that start work are listed in `/etc/nixos-agent/<name>-nixos/repos.json`. To add one: clone it, `t3 project add` it, and add an entry there as root.

## 5. Open the app

On their computer: `ssh -N -L 3773:127.0.0.1:3773 <vps>`, then on the VPS as the user run `t3 pair` and open the link. For access without SSH and for webhooks, they sign in to T3 Connect with their own account: `t3 connect --headless`.

Optional phone notice for questions: save a Discord webhook address of their own in `/etc/nixos-agent/<name>-nixos/discord-webhook`, owned by `root:<name>-nixos`, mode 0440, and add `Environment=NIX_DISCORD_WEBHOOK_FILE=<that path>` with `systemctl edit <name>-nixos`.

## 6. Connect GitHub

Each shared repository needs one webhook per server, and the label. Adding a webhook needs admin rights on the repository. If they have none, they send the address and the key privately to someone who does.

1. `t3 workflow hooks` (as the user) prints the secret path. The webhook URL is their T3 Connect public address followed by that path.
2. The secret is the content of `/etc/nixos-agent/<name>-nixos/github-key` (root reads it).
3. In the repository: Settings, Webhooks, content type `application/json`, only **Issues** events.
4. `gh label create agent:<name> -R its-nix/os`

## 7. Prove it works

Open a harmless test issue (for example, a typo fix) and add `agent:<name>`. Within a few minutes it gets a "Started" comment, and then a pull request. Check that GitHub's webhook page shows a successful delivery if nothing happens. Do not call the installation done until this run has worked.

## Tell them

- One issue, one agent label. `agent` belongs to the company server, and two labels mean two servers doing the same work.
- A green pull request in `its-nix/os` merges by itself and deploys to company production. High-risk changes wait for the founder's approval.
- Agents run with everything their Linux user can read and every login given to it. Keep nothing else on that user.

## Update and remove

```bash
git -C /opt/nixos-agent pull && /opt/nixos-agent/deploy/personal/install.sh <name>   # as root; restarts T3
systemctl disable --now <name>-nixos                                                # stop it
```

Deleting the user and its files is their decision. Remove their webhook from the repositories too.
