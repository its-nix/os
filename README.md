# Nix OS

An agent server you run yourself. Each person installs T3 Code and the coding agent CLIs on their own VPS, gives work in threads, and ships through pull requests to the shared repositories.

## Install

In a clone of this repository, ask your coding agent to "use the install-nixos skill" ([the skill](.agents/skills/install-nixos/SKILL.md)). It needs Ubuntu or Debian on x86_64.

## What is here

| Path | What |
| --- | --- |
| `install/` | The installer and the tool versions it pins |
| `.agents/skills/` | `install-nixos`, and `nix-master` for finishing GitHub issues |
| `automation/risk/`, `scripts/`, `quality/`, `.github/` | The merge checks |
| `docs/AUTHORITY.md` | What agents may do, and what needs the founder |

Shared skills come from [NixKit](https://github.com/its-nix/kit) and shared knowledge from the company brain. Neither is stored here. Logins, threads and repositories live on each person's server, never in Git.

The earlier Docker deployment, backups and plans are in Git history, up to commit `42f3ac1`.
