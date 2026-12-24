# Move the Docker server to the plain install

One-time steps for the server that still runs `nixos-t3` in Docker. Run as root. Delete this file after the move. It keeps threads and logins. Hindsight memory, nightly backups and automatic deploys stop.

Nothing here deletes data: `/srv/nix-clean` stays as it is.

1. Take a last backup and check that it succeeded:

   ```bash
   systemctl start nixos-recovery.service && systemctl status nixos-recovery.service --no-pager
   ```

2. Stop the old containers and timers:

   ```bash
   systemctl disable --now nixos-recovery.timer nixos-approval.timer
   docker update --restart=no nixos-t3 nixos-hindsight
   docker stop nixos-t3 nixos-hindsight
   ```

3. Install, then stop the new service:

   ```bash
   git clone https://github.com/its-nix/os.git /opt/nixos-agent
   /opt/nixos-agent/install/install.sh <name>
   systemctl stop <name>-nixos
   ```

4. Copy the old home and repositories in. The two links keep the paths that T3's history and the harness settings use:

   ```bash
   home=$(getent passwd <name>-nixos | cut -d: -f6)
   mv "$home/.t3" "$home/.t3.empty"
   cp -a /srv/nix-clean/t3/home/. "$home/"
   cp -a /srv/nix-clean/t3/work/. "$home/work/"
   ln -s "$home" /var/lib/t3
   ln -s "$home/work" /work
   chown -R <name>-nixos: "$home"
   systemctl start <name>-nixos
   ```

5. In T3's settings, turn Workflows off and remove any `venture-memory` MCP server.

6. Check: old threads open, and a new thread in each harness you use answers.

To go back: `systemctl disable --now <name>-nixos`, then `docker update --restart=unless-stopped nixos-t3 nixos-hindsight`, `docker start nixos-hindsight nixos-t3` and enable the two timers.
