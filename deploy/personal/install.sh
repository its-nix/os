#!/usr/bin/env bash
# A personal Nix OS agent server: T3 Code and the agent CLIs for one person, without Docker, run by
# an unprivileged Linux user <name>-nixos. Run as root from a clone of this repository:
#   ./deploy/personal/install.sh <name> [port]
# Safe to run again, and that is how you update: git pull, then run it again.
set -euo pipefail

die() { echo "error: $*" >&2; exit 1; }

name=${1:-}
port=${2:-3773}
[[ $name =~ ^[a-z][a-z0-9-]{0,23}$ ]] || die "usage: install.sh <name> [port]; the name is lowercase letters, digits and hyphens"
[[ $port =~ ^[0-9]{4,5}$ ]] || die "the port must be a number"
[[ $(id -u) -eq 0 ]] || die "run as root (sudo)"
[[ $(uname -m) == x86_64 ]] || die "only x86_64 servers are supported"
command -v apt-get >/dev/null || die "only Debian and Ubuntu are supported"
command -v systemctl >/dev/null || die "systemd is required"

repo=$(cd "$(dirname "$0")/../.." && pwd)
user=$name-nixos
etc=/etc/nixos-agent/$user

# The same versions as the company server: its Dockerfile is the only place they are pinned.
pin() {
  local value
  value=$(sed -n "s/^ARG $1=//p" "$repo/deploy/t3/Dockerfile")
  [[ -n $value ]] || die "no pin $1 in deploy/t3/Dockerfile"
  printf '%s' "$value"
}
NODE_VERSION=24.22.3
NODE_SHA256=4f2b175a6d53a5c617a80dba2676238a0688cef28c6da4eba35c7d844e66fcfb

apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates curl git openssh-client python3 ripgrep jq xz-utils >/dev/null

id "$user" >/dev/null 2>&1 || useradd --create-home --shell /bin/bash "$user"
# Agents run with this user's full rights, so it must not be able to become root.
for group in sudo wheel admin docker lxd; do
  ! id -nG "$user" | tr ' ' '\n' | grep -qx "$group" || die "$user is in the $group group; remove it first"
done
home=$(getent passwd "$user" | cut -d: -f6)
chmod 750 "$home"

as_user() { runuser -u "$user" -- env HOME="$home" PATH="$home/.local/bin:/usr/local/bin:/usr/bin:/bin" "$@"; }

as_user mkdir -p "$home/.local/bin" "$home/.local/node" "$home/.local/t3" "$home/.t3/userdata" "$home/work"
tmp=$(as_user mktemp -d)
trap 'rm -rf "$tmp"' EXIT

fetch() { # url sha256 file
  as_user curl -fsSL --retry 3 -o "$tmp/$3" "$1"
  echo "$2  $tmp/$3" | sha256sum -c --quiet - || die "checksum mismatch for $1"
}

echo "Installing Node, T3 Code, gh and the agent CLIs for $user"
fetch "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-x64.tar.xz" "$NODE_SHA256" node.txz
as_user tar xJf "$tmp/node.txz" -C "$home/.local/node" --strip-components=1
for bin in node npm npx; do as_user ln -sfn "$home/.local/node/bin/$bin" "$home/.local/bin/$bin"; done

t3=$(pin T3_VERSION)
fetch "https://github.com/pingdotgg/t3code/releases/download/v$t3/t3-$t3-linux-x64.tar.gz" "$(pin T3_SHA256)" t3.tgz
as_user tar xzf "$tmp/t3.tgz" -C "$home/.local/t3" --strip-components=1
as_user ln -sfn "$home/.local/t3/t3" "$home/.local/bin/t3"

gh=$(pin GH_VERSION)
fetch "https://github.com/cli/cli/releases/download/v$gh/gh_${gh}_linux_amd64.tar.gz" "$(pin GH_SHA256)" gh.tgz
as_user tar xzf "$tmp/gh.tgz" -C "$tmp"
as_user install -m 755 "$tmp/gh_${gh}_linux_amd64/bin/gh" "$home/.local/bin/gh"

agy=$(pin AGY_VERSION)
fetch "https://storage.googleapis.com/antigravity-public/antigravity-cli/$agy-$(pin AGY_BUILD)/linux-x64/cli_linux_x64.tar.gz" "$(pin AGY_SHA256)" agy.tgz
as_user tar xzf "$tmp/agy.tgz" -C "$tmp" antigravity
as_user install -m 755 "$tmp/antigravity" "$home/.local/bin/agy"

as_user npm install -g --prefix "$home/.local" --no-fund --no-audit --loglevel=error \
  "@anthropic-ai/claude-code@$(pin CLAUDE_CODE_VERSION)" \
  "@openai/codex@$(pin CODEX_VERSION)" \
  "opencode-ai@$(pin OPENCODE_VERSION)" \
  "@xai-official/grok@$(pin GROK_VERSION)"

# The workflow and its settings belong to root, so an agent cannot change what starts or merges.
install -d -m 755 /etc/nixos-agent "$etc" "$etc/workflows" "$etc/workflows/lib"
install -m 644 "$repo/deploy/t3/workflows/issue-to-outcome.ts" "$etc/workflows/issue-to-outcome.ts"
install -m 644 "$repo/deploy/t3/workflows/lib/spool.ts" "$etc/workflows/lib/spool.ts"
if [[ ! -f $etc/repos.json ]]; then # yours to edit: add a repository here
  python3 - "$repo/deploy/t3/workflows/config/repos.json" "$home" >"$etc/repos.json" <<'PY'
import json, sys
repos = json.load(open(sys.argv[1]))
for entry in repos.values():
    entry["project"] = sys.argv[2] + entry["project"]
print(json.dumps(repos, indent=2))
PY
fi
chmod 644 "$etc/repos.json"
[[ -s $etc/github-key ]] || (umask 077 && python3 -c 'import secrets; print(secrets.token_hex(32))' >"$etc/github-key")
chown "root:$(id -gn "$user")" "$etc/github-key"
chmod 440 "$etc/github-key"

as_user python3 - "$home/.t3/userdata/settings.json" <<'PY'
import json, os, sys
path = sys.argv[1]
settings = json.load(open(path)) if os.path.exists(path) else {}
settings["workflowsEnabled"] = True
with open(path, "w") as out:
    json.dump(settings, out, indent=2)
PY

cat >"/etc/systemd/system/$user.service" <<EOF2
[Unit]
Description=T3 Code agent server of $user
After=network-online.target
Wants=network-online.target

[Service]
User=$user
WorkingDirectory=$home/work
Environment=HOME=$home
Environment=T3CODE_HOME=$home/.t3
Environment=PATH=$home/.local/bin:/usr/local/bin:/usr/bin:/bin
Environment=T3CODE_WORKFLOWS=$etc/workflows
Environment=NIX_WORKFLOW_REPOS=$etc/repos.json
Environment=NIX_GITHUB_HOOK_KEY_FILE=$etc/github-key
Environment=NIX_AGENT_LABEL=agent:$name
Environment=NIX_FOUNDER_TASKS=ask
ExecStart=$home/.local/bin/t3 serve --host 127.0.0.1 --port $port --no-browser
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
EOF2
systemctl daemon-reload
systemctl enable --quiet "$user.service"
systemctl restart "$user.service"

echo "Done. $user.service listens on 127.0.0.1:$port and starts work on the label agent:$name."
echo "Next: sign in and connect GitHub. See .agents/skills/install-nixos/SKILL.md."
