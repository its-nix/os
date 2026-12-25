#!/usr/bin/env bash
# A Nix Spine agent server: T3 Code and the agent CLIs for one person, without Docker, run by
# the Linux user <name>-nixos. Run as root from a clone of this repository:
#   ./install/install.sh <name> [port]
# It installs the latest release of everything, so running it again is how you update.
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

user=$name-nixos

apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates curl git openssh-client python3 ripgrep jq xz-utils >/dev/null

id "$user" >/dev/null 2>&1 || useradd --create-home --shell /bin/bash "$user"
home=$(getent passwd "$user" | cut -d: -f6)
chmod 750 "$home"

as_user() { runuser -u "$user" -- env HOME="$home" PATH="$home/.local/bin:/usr/local/bin:/usr/bin:/bin" "$@"; }

as_user mkdir -p "$home/.local/bin" "$home/.local/node" "$home/.local/t3" "$home/.t3" "$home/work"
tmp=$(as_user mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Every download is checked against the checksum its publisher lists for that release.
fetch() { # url checksum file
  [[ -n $2 ]] || die "no published checksum for $1"
  as_user curl -fsSL --retry 3 -o "$tmp/$3" "$1"
  echo "$2  $tmp/$3" | "sha$((${#2} * 4))sum" -c --quiet - || die "checksum mismatch for $1"
}
checksum() { awk -v file="$2" '$2 == file { print $1 }' <<<"$1"; } # list file
latest_tag() { basename "$(curl -fsSL --retry 3 -o /dev/null -w '%{url_effective}' "https://github.com/$1/releases/latest")"; }

echo "Installing the latest Node 24, T3 Code, gh and agent CLIs for $user"
# Node stays on 24: a new major version can break the tools that run on it.
url=https://nodejs.org/dist/latest-v24.x
sums=$(curl -fsSL --retry 3 "$url/SHASUMS256.txt")
file=$(awk '$2 ~ /linux-x64\.tar\.xz$/ { print $2 }' <<<"$sums")
fetch "$url/$file" "$(checksum "$sums" "$file")" node.txz
as_user tar xJf "$tmp/node.txz" -C "$home/.local/node" --strip-components=1
for bin in node npm npx; do as_user ln -sfn "$home/.local/node/bin/$bin" "$home/.local/bin/$bin"; done

tag=$(latest_tag pingdotgg/t3code)
url=https://github.com/pingdotgg/t3code/releases/download/$tag
file=t3-${tag#v}-linux-x64.tar.gz
sums=$(curl -fsSL --retry 3 "$url/SHA256SUMS")
fetch "$url/$file" "$(checksum "$sums" "$file")" t3.tgz
as_user tar xzf "$tmp/t3.tgz" -C "$home/.local/t3" --strip-components=1
as_user ln -sfn "$home/.local/t3/t3" "$home/.local/bin/t3"

tag=$(latest_tag cli/cli)
url=https://github.com/cli/cli/releases/download/$tag
file=gh_${tag#v}_linux_amd64.tar.gz
sums=$(curl -fsSL --retry 3 "$url/gh_${tag#v}_checksums.txt")
fetch "$url/$file" "$(checksum "$sums" "$file")" gh.tgz
as_user tar xzf "$tmp/gh.tgz" -C "$tmp"
as_user install -m 755 "$tmp/gh_${tag#v}_linux_amd64/bin/gh" "$home/.local/bin/gh"

# The same manifest Google's own installer reads.
agy=$(curl -fsSL --retry 3 https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json)
fetch "$(jq -r .url <<<"$agy")" "$(jq -r '.sha512 // empty' <<<"$agy")" agy.tgz
as_user tar xzf "$tmp/agy.tgz" -C "$tmp" antigravity
as_user install -m 755 "$tmp/antigravity" "$home/.local/bin/agy"

as_user npm install -g --prefix "$home/.local" --no-fund --no-audit --loglevel=error \
  @anthropic-ai/claude-code@latest @openai/codex@latest opencode-ai@latest @xai-official/grok@latest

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
ExecStart=$home/.local/bin/t3 serve --host 127.0.0.1 --port $port --no-browser
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF2
systemctl daemon-reload
systemctl enable --quiet "$user.service"
systemctl restart "$user.service"

echo "Done. $user.service listens on 127.0.0.1:$port."
echo "Next: sign in. See install/GUIDE.md, step 3."
