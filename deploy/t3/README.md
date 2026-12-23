# T3 Code container

Pinned T3 Code v0.1.16 (upstream linux-x64 tarball, SHA-256 checked) plus the native harness CLIs: Claude Code, Codex, OpenCode, Antigravity CLI (`agy`, Google AI subscriptions) and Grok, and `gh`. Versions are ARGs in `Dockerfile`, mirrored in `deploy/versions.json` (a test keeps them equal). The deployment builds it locally (`docker build`, tag = Dockerfile hash) only when that tag is missing, so unrelated deploys never recreate T3 and no registry is involved.

## Boundary

Full-access coding agents run here, so the container is the boundary:

- runs as non-root `t3` (uid 10010)
- has no capabilities and `no-new-privileges`
- has no Docker socket and no state of retired services
- sits on the bridge networks `nixos-coding` and `nixos-memory` (not host networking), so services on host loopback are unreachable. The only service it shares a network with is Hindsight
- is published on host `127.0.0.1:3773` only

State:
- `/srv/nix-clean/t3/home` holds T3's database and the harnesses' native logins. It is backed up.
- `/srv/nix-clean/t3/work` holds clones and worktrees. It is rebuildable from GitHub and excluded from backups.

Mounted by the deployment, all read-only except the outbox:

| Path in the container | What |
| --- | --- |
| `/workflows` | The reviewed workflows from [`workflows/`](workflows/). T3 reloads a changed file without a restart; a change under `lib/` needs one |
| `/run/nix-hook/github-key` | The webhook key, generated once by the deployment and readable by T3 only |
| `/run/nix-hook/discord-webhook` | Optional. The address of the founder's Discord channel webhook, placed by hand on the host as `t3-hook/discord-webhook`, owned by the T3 user, mode 0400. The deployment leaves it alone. Only the form `https://discord.com/api/webhooks/<id>/<token>` is used; any other text is skipped. A failed post is not retried, and the step result records it. Without the file, workflow questions still appear in the app, with no phone notice. The `health` workflow does not use it. Copy it when moving hosts |
| `/run/nix-health/health.json` | The health snapshot the `health` workflow reads |
| `/run/nix-approvals-outbox` | Write-only requests for founder tasks. The host worker checks them and creates the Todoist task |
| `/run/nix-approvals-status` | The worker's answers |

## Workflows, memory and Connect: one-time setup

Turn on workflows. There is no company-wide memory setting: cross-venture knowledge goes to the company brain (`brain add`, see the nix-master skill), and a venture's own lessons go in its `venture-memory`, added per venture below. The change takes effect without a restart:

```bash
docker exec -i nixos-t3 node - <<'JS'
const fs = require('fs'), path = '/var/lib/t3/.t3/userdata/settings.json';
const settings = JSON.parse(fs.readFileSync(path));
settings.workflowsEnabled = true;
fs.writeFileSync(path, JSON.stringify(settings, null, 2) + '\n');
JS
docker exec nixos-t3 t3 workflow hooks   # prints the secret webhook path: do not share it
```

When a venture's repository joins `workflows/config/repos.json`, add `venture-memory` (`http://hindsight:8888/mcp/venture-<id>/`) to that T3 project only, in its MCP settings. The key stays in the container's environment; the setting holds only its name (`Authorization: Bearer ${HINDSIGHT_API_TENANT_API_KEY}`).

T3 Connect gives the webhook a public address and sends push notifications. The founder signs in once:

```bash
docker exec -it nixos-t3 t3 connect --headless
```

**Stop everything the workflows do:** turn Workflows off in the T3 settings. Runs pause where they are and continue when it is turned on again.

## Operator cockpit and provider logins

```bash
ssh -N -l nixos -L 3773:127.0.0.1:3773 vps            # then open http://127.0.0.1:3773
docker exec -it nixos-t3 t3 pair                        # one-time pairing link for a browser/app
docker exec -it nixos-t3 claude                         # /login, interactive, once
docker exec -it nixos-t3 codex login --device-auth      # once
```

Logins persist in `t3/home`. Unattended use must follow each provider's terms; API keys can be set in T3 provider settings. T3 Connect is the third way in, next to the SSH tunnel and Tailscale; it sits behind T3's own sign-in.

The Antigravity ACP runtime is installed from T3's provider settings into the persistent home. Grok is supported through the pinned `grok` CLI.

## Skills

Agents get their skills from [NixKit](https://github.com/its-nix/kit), not from this repository. It is installed by hand, once, and then updates itself when a session starts, so a change to NixKit needs no deploy here. Setup and checks: [docs/runbooks/NIXKIT-ON-T3.md](../../docs/runbooks/NIXKIT-ON-T3.md).

## The Nix brain

The company brain (`its-nix/brain`) is installed by hand, once, with the NixKit wizard, into Claude Code, Codex, Grok and Antigravity in this container, so agents can search it and add to it. OpenCode and Pi do not get the brain. Every healthy deploy tries to refresh the brain (best effort; a failure never blocks the deploy). Install, check and undo: [docs/runbooks/BRAIN-ON-T3.md](../../docs/runbooks/BRAIN-ON-T3.md).

## Restore and known limits

- **Restore on a new host.** The recovery bundle's `compose.json` names the exact `nixos-t3:<tag>` image without a build context. Before `compose up`, build it from the OS repository at the manifest's `os_revision`: `docker build -t nixos-t3:<tag> deploy/t3`. Also before `compose up`, delete any `company-memory` entry from the restored `state/t3/home/.t3/userdata/settings.json` (keep the other settings), as in [Restore on a replacement VPS](../../docs/DOCKERHUB-RECOVERY.md#restore-on-a-replacement-vps).
- **Worktrees are not backed up.** `t3/work` is rebuildable from GitHub. Unpushed local commits there are lost on a host loss, so agents push branches early.
- **Deploys don't roll back automatically.** A failed health check can leave newer containers running with the previous receipt. Deploy a reviewed fix or revert.
- **Pinning is partial.** Archives and the base image are pinned by checksum or digest; harness CLIs are pinned by exact version. APT packages and npm transitive dependencies are not lockfile-pinned.
- **Host listeners on the bridge gateway are reachable from T3.** Today that is only SSH (verified). Never publish an unauthenticated admin service on the Docker bridge gateway address.
