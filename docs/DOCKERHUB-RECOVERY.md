# Daily private OS recovery

Check the installed recovery unit before using these instructions. Run `systemctl show nixos-recovery.service -p ExecStopPost` on the VPS. If it lists a container restart command, the host still uses cold capture. Follow the [cold-capture runbook](https://github.com/its-nix/os/blob/a1052a850b0adb595a4832238fbe6a0a5d028893/docs/DOCKERHUB-RECOVERY.md) for that installation. The hot-capture procedure below applies after the new capture code and unit have deployed together.

The deployed container-native backup uses [liornis/nixos-recovery](https://hub.docker.com/r/liornis/nixos-recovery), a private Docker Hub repository under the operator’s personal account. The nightly hot capture covers durable state under `/srv/nix-clean` while the applications keep running. The table lists the state and the exclusions:

| State under `/srv/nix-clean` | Service | Captured |
| --- | --- | --- |
| `hermes/` | Hermes: profiles, memories, sessions, learned skills, credentials, Bot Groups, workspaces, Kanban | yes |
| `t3/home/` | T3 database, settings and provider logins | yes |
| `t3/work/`, `t3/home/.t3/worktrees/`, caches | T3 clones and worktrees | **no**: rebuildable from GitHub (the directories are kept, empty). Unpushed work in a worktree is not backed up |
| `reviewer/` | Retired App, keys and isolated provider logins | excluded from new captures |
| `hindsight/` | Hindsight memory server: banks, its API key and its separate Codex extraction login | yes, except `codex/tmp/` and `codex/.tmp/` (runtime helper links into the image) |
| `twenty/` (when `ENABLED` exists) | Twenty CRM: PostgreSQL `db/`, Redis `redis/dump.rdb`, file `storage/`, `db.env`, `server.env`, the flag | yes, with Redis as of its most recent completed RDB save |
| `paperclip/` | Retired Paperclip (archived, not running): PostgreSQL, files, encryption keys | yes; stays restorable |
| `packs.compose.json`, `pack-releases/` | Generated Compose override and release store for the pinned NixKit skill mounts of Hermes and T3 (root-owned, tens of MB) | yes; the capture's deployment model layers the override exactly as the deploy does, so a restored `compose.json` keeps the skill mounts |
| `knowledge/`, `inputs/`, `versions.json`, `deployment.*`, `source-revision` | Company KB/Kit snapshots and deployment metadata | yes |

Nothing is imported from the retired VPS setup.

Snapshots are unencrypted by request. They contain working credentials and private company context. Keep the repository private and use the native Docker credential store; never copy payloads into Git, Actions artifacts or logs. The builder refuses publication unless the Hub API explicitly reports `is_private: true`, before and after pushing. Dated UTC tags are retained; no moving `latest` tag or registry deletion is used.

## Protection of the backup history

Since 2026-12-13, every tag in the repository is immutable (Docker Hub rule `.*`). The CEO approved the change, and it was read back from the Hub API. While the setting is on, an existing tag cannot be overwritten or deleted, so a faulty capture run cannot destroy old backups. The protection is only as strong as the right to turn the setting off or to delete the whole repository. The account owner has that right. The host's token can no longer change the setting (403, 2026-12-14). Repository deletion with it was not tried. Docker's [token reference](https://docs.docker.com/security/access-tokens/reference/) suggests that deletion needs the Read, Write, Delete level, but that is not tested here. Each run pushes a new dated tag, so the daily capture is unaffected. Old backups therefore accumulate. To delete any, the account owner must first turn the setting off in Docker Hub, and turn it on again afterwards.

- **Host token:** on 2026-12-13 the host's token carried `repo:admin` (Read, Write, Delete) and was accepted when it re-saved the setting. The CEO then reduced it to Read & Write. Its Hub tokens now carry `repo:write`, and the same request is refused with HTTP 403. The 2026-12-14 capture still published and verified with it.
- **History:** on 2026-12-14 the repository held 32 dated captures, from `20261110T174037864615Z` (the first) to `20261214T031704047867Z`. The restore tool accepts manifest versions 1 and 2, so all of them are restorable in principle; only the newest are drilled.
- **Second copy:** on 2026-12-13 the CEO decided on a monthly copy on their own drive instead of a second cloud store. The CEO has not yet taken a copy to their drive. On 2026-12-14 the procedure below was run end to end to a local Mac folder and loaded back (details under it). See [Monthly copy to your own drive](#monthly-copy-to-your-own-drive).

## Monthly copy to your own drive

Run on the operator's Mac with the drive plugged in. It exports the latest verified capture through the host's own login, so the Mac needs no Docker Hub token. A copy is about 1.8 GB, which `ls -lh` shows as 1.7G (2026-12-14). Open Terminal, type `bash` and press Enter, then paste the block. This is the tested path.

The block runs in a subshell, so a failure does not close your terminal. If the run fails, the trap deletes the unfinished `.partial` file. The block refuses an export under 1 GB, and `tar -tf` reads the whole archive, so an empty or cut-off export usually fails before the file gets its final name.

```bash
( set -eo pipefail; umask 077
drive=/Volumes/YOUR_DRIVE
out="$drive/nixos-recovery-$(date +%Y%m%d).tar"
[ ! -e "$out" ] || { echo "$out already exists; delete it first to replace it" >&2; exit 1; }
trap 'rm -f "$out.partial"' EXIT
ssh vps 'set -e; . /etc/nixos/recovery.env; export DOCKER_CONFIG
  ref=docker.io/$(python3 -c "import json;print(json.load(open(\"/var/lib/nixos-recovery/last-success.json\"))[\"manifest_digest\"])")
  trap "docker image rm \"$ref\" >/dev/null 2>&1 || true" EXIT
  docker pull -q "$ref" >/dev/null; docker save "$ref"' > "$out.partial"
[ "$(stat -f%z "$out.partial")" -gt 1000000000 ] || { echo "export under 1 GB; check it" >&2; exit 1; }
tar -tf "$out.partial" >/dev/null
mv "$out.partial" "$out" && ls -lh "$drive"/nixos-recovery-*.tar )
```

Before you run it:

- Replace `/Volumes/YOUR_DRIVE` with the drive's path. A wrong path fails and leaves nothing behind.
- `vps` is the operator's ssh alias. It logs in as `root` on the host.
- The block needs macOS, because `stat -f%z` is the macOS form.
- If today's file already exists, the run stops. Delete that file first to replace it.

Keeping copies: keep the last three files, and delete an older file only after a newer one has loaded. Each file holds working credentials, like the image itself. The block writes it readable by you only (`umask 077`). Also keep the drive private and encrypted: in Finder, right-click the drive and choose Encrypt. Finder can encrypt APFS and Mac OS Extended drives, but not exFAT.

To restore: run `docker load -i <file>` on any Docker host. It prints `Loaded image ID: sha256:…`. Use that value in place of `$image` in [Restore on a replacement VPS](#restore-on-a-replacement-vps), and skip that section's `docker pull`, because the image is already local. On the containerd image store (tested) the ID equals the capture's manifest digest. The classic store prints a different ID, the config digest. That ID still names the loaded image locally, but it is untested here. If the output shows no ID, take it from `docker image ls --no-trunc`.

**Tested 2026-12-14:** the block ran with `bash` to a local Mac folder in 4.5 minutes. The final text above was run again at 23:41 local time with the same result. It wrote a file that `ls -lh` shows as 1.7G, with mode 600 (the loaded image reports 1,778,241,188 bytes), and the pulled image was removed from the host afterwards. Then `docker load` on Docker 29.0.1 (containerd image store) printed `Loaded image ID: sha256:9c6d15d0…`. That exactly matches the capture's `manifest_digest`, and the loaded image's filesystem opened. The test file and the image were then deleted. A full isolated restore from a drive copy has not been run; the [restore proof](#prove-a-restore-without-touching-live-state) covers that path from Docker Hub.

## Observed status — 2026-12-13

With CEO approval, the [restore proof](#prove-a-restore-without-touching-live-state) ran on Hostinger at about 06:35 UTC against the capture `20261213T031711267028Z`, published at 03:29 UTC (`liornis/nixos-recovery@sha256:3b98a3d3eb455a0ca8ff5c20f63c6ab5b3abda4e2192bdd90bb1478e160d8f59`). It ran as a low-priority one-off systemd job. Image verification and the isolated restore both passed with 66,609 entries. The readback counted 40 databases on each side: 54,166 files restored and 54,167 live, within the 10% drift limit. The key counts matched exactly: 3 T3 threads, 1,739 Hermes rows, 2 Hindsight banks and 1 Twenty workspace. Nothing was started. Live services stayed healthy, and the temporary restore was removed.

## Observed status — 2026-11-10

Daily backups are active. The personal repository is explicitly private, and anonymous metadata access returns 404. The first snapshot, `20261110T174037864615Z`, completed at 17:45 UTC with 5,771 preserved entries. Its remote manifest digest was pulled back and passed file/SQLite restoration, isolated native Paperclip PostgreSQL checks and recovery-image verification. Both production services returned healthy.

The verified manifest is `liornis/nixos-recovery@sha256:d15ce5a2ac023b6019683955754fe3dd0e6c17420ddfc59b84a1112c5f038338`. The root-owned service exited successfully, and the enabled persistent timer is active and waiting for **2026-11-11 03:17 UTC**. Success and attempt receipts are stored privately on the VPS under `/var/lib/nixos-recovery`. Later scheduled runs must continue to advance the success receipt; timer activation alone is not proof that a future backup completed.

## Capture and verification

Capture holds the CI/CD deployment lock while it validates the deployed Compose image pins and bind mounts and reads live state. It refuses when a required container is down, when CRM containers run without their enable flag, or when Paperclip is running. The disk check leaves headroom below 85% use and budgets for both the streamed PostgreSQL tar and its unpacked copy, SQLite scratch, the archive, and restore/image work. Failed runs also leave the live containers alone.

- **PostgreSQL.** Twenty and Hindsight use `pg_basebackup` over their local sockets, with recovery WAL included. Each cluster can recover to a consistent point independently. Both backups land at the original data directory paths with the native owner and modes. Paperclip's retired PostgreSQL remains a frozen file copy.
- **SQLite.** Databases are detected by their header, including those without a database extension. Each gets a read-only online backup and integrity check. The source WAL, SHM and rollback journals are omitted. An unreadable or busy database is retried and fails the capture if it stays unreadable.
- **Redis.** Before copying, capture asks Redis for a fresh background save (`BGSAVE`) and waits up to 60 seconds for it to complete; Redis keeps serving throughout. Capture then copies the atomically published `dump.rdb`. AOF tails and temporary Redis files are excluded. The file-based restore seeds Redis 7's AOF from the RDB, so the existing Twenty Compose configuration loads that snapshot. Redis changes after the last completed save, including pending or delayed BullMQ jobs, may be lost on disaster recovery. A missing `dump.rdb`, or one older than an hour, refuses the capture.
- **Other files.** The archive records ownership, permissions and a digest of the bytes read for each file. Files, separate databases and Redis can reflect different instants. An in-flight job or update spanning multiple stores may need reconciliation after recovery.

Schema version 2 records `capture_method` for each archive entry (`file`, `sqlite-backup` or `pg-basebackup`). The archive keeps the file-based layout and the restore tool accepts both versions 1 and 2.

The recovery image extends the exact pinned official Hermes runtime. A new stopped holder container receives the archive explicitly in its unmounted writable layer; committing a live application's mounted volumes would omit their data. No private BuildKit cache is created. Temporary payloads and this job's local image tag are removed after the run.

Every run restores into separate storage and validates coverage, hashes and SQLite integrity. When present, the restored Twenty PostgreSQL is opened in single-user mode with networking disabled and must expose Twenty's migrated `core` schema; the manifest must carry the CRM flag, database and both credential files together or the snapshot is refused (to retire the CRM, move `twenty/` out of the root together with its flag; leaving the data without the flag makes captures fail loudly rather than restore a silently disabled CRM). The restored Redis dump passes `redis-check-rdb`. The restored Hindsight PostgreSQL starts in isolated single-user mode and must expose its `banks` table. The frozen archived Paperclip PostgreSQL is opened the same way (company and agent rows present), but only when its restored bytes differ from the last validated copy. No application, bot, group or agent task runs during verification. Paperclip’s documented permanent empty `.lock.sqlite` advisory files are preserved byte-for-byte; they are not application databases ([pinned upstream contract](https://github.com/paperclipai/paperclip/blob/d69631b01b9c658f80bf8bed389863dce82643e1/doc/workspace-restore-locks.md)). After upload, the remote manifest digest is pulled and the restore/database checks repeat against its payload before `last-success.json` is written. This proves database readability and file preservation; it does not replace post-disaster model/connector acceptance.

## Credentials in the private image

The private image contains the shared services’ credentials so they can be restored.

- T3: provider logins under `t3/home/`;
- Twenty: `db.env` (database password), `server.env` (`APP_SECRET`, `ENCRYPTION_KEY`) and the database itself. Because `docker compose config` inlines `env_file` values, these also land in the captured `deployment.json` and in the mode-600 `compose.json` produced by a restore;
- Hermes credentials as before.

Images captured before retirement may still contain the retired App key and provider sessions. Follow the [retirement runbook](runbooks/EMERGENCY-DISABLE.md) when restoring an older image.

The controls are unchanged: the repository must be explicitly private (checked before and after every push), tags are dated and never deleted by the job, and payloads never go to Git, Actions artifacts or logs. A restored host holds live credentials; treat the restore destination like production. If the image or the Docker Hub token is ever exposed, rotate the App key, revoke the provider logins and rotate Twenty's secrets.

Only state inside the declared root and the pinned runtime are covered. Unexpected external mounts/databases/links cause refusal. Host SSH keys, Docker Hub login, CI bootstrap and external Todoist/GitHub/Drive services are not backed up. Recreate the host access boundary separately. A restored OAuth login may still require provider reauthorization after token rotation or revocation.

The founder approval queue is captured too, and its host-side stores form one consistent recovery point. The status directory and queue database have a single writer, `nixos-approval.service`, which `flock`s the deploy lock and skips its run while the capture holds that lock for the whole snapshot. Hermes can still write receipts and outbox requests during capture. A skew between the two can only lose or duplicate a request: `approval.py request` rewrites the outbox on retry, and no queue status authorizes anything (the founder is the executor). Any restore point is up to a day older than the world, whatever the capture method. The restore creates `state/APPROVAL-RESTORE-HOLD` outside the agent mounts. Keep it in the state root when moving the restore. The host worker refuses to process requests while it exists. Before resuming, reconcile the restored outbox, queue, and receipts against Todoist activity and the founder. Quarantine requests whose outcome is unknown or already executed, including any matching pending queue entries. Only after reconciliation, remove `/srv/nix-clean/APPROVAL-RESTORE-HOLD` as the operator. The account-wide Todoist API token at `/srv/nix-clean/todoist/token` is excluded from the image. See the [queue runbook](FOUNDER-APPROVAL-QUEUE.md) for reactivation.

## Operator installation

Sign in from the `nixos` account on the VPS using a Docker Hub personal access token at the native password prompt. Creating the private repository requires **Repo Read, Write, Delete** permission; **Repo Read & Write** is sufficient for daily uploads after the repository exists. After creating the repository, reduce the same token to **Repo Read & Write**. Docker Hub allows changing an existing token’s permissions without generating a new token or repeating login ([permission reference](https://docs.docker.com/security/access-tokens/reference/)). Do not paste the token into chat or a shell argument.

```bash
ssh -l nixos vps
docker login --username YOUR_DOCKER_HUB_ACCOUNT
```

A trusted host administrator then creates the repository and performs the first verified publication:

```bash
export DOCKER_CONFIG="$(getent passwd nixos | cut -d: -f6)/.docker"
python3 /opt/nix-clean-source/automation/recovery/full_create.py \
  --apply --publish --create-repository \
  --image docker.io/YOUR_DOCKER_HUB_ACCOUNT/nixos-recovery
```

The authenticated account must equal the repository owner. Creation explicitly requests private visibility and refuses any existing public repository. Authentication, quota or API errors stop the operation before state publication; the code never falls back to automatic public creation.

After successful remote restore verification, install the reviewed units and configuration as root:

```bash
install -d -m 700 /etc/nixos
# Write the non-secret destination to mode-600 /etc/nixos/recovery.env:
# NIXOS_RECOVERY_IMAGE=docker.io/YOUR_DOCKER_HUB_ACCOUNT/nixos-recovery
# DOCKER_CONFIG=<the nixos account home>/.docker
install -m 644 /opt/nix-clean-source/automation/recovery/nixos-recovery.service /etc/systemd/system/
install -m 644 /opt/nix-clean-source/automation/recovery/nixos-recovery.timer /etc/systemd/system/
install -m 755 /opt/nix-clean-source/scripts/deploy-os.sh /usr/local/sbin/nix-os-deploy
systemctl daemon-reload
systemctl enable --now nixos-recovery.timer
```

The timer runs daily at **03:17 UTC**, with a persistent catch-up after downtime. Failed runs retry every 15 minutes. The root service reads only the selected native `nixos` account’s `.docker` login. Main-only CI/CD updates the reviewed backup implementation through the existing source pointer; no state-holding public GitHub runner is installed.

```bash
systemctl list-timers nixos-recovery.timer
systemctl status nixos-recovery.service
journalctl -u nixos-recovery.service --since yesterday
cat /var/lib/nixos-recovery/last-success.json
cat /var/lib/nixos-recovery/last-attempt.json
```

A failed attempt leaves the previous success receipt intact. Check completion time and manifest digest, not just timer activation. A manual local-only canary is available with `full_create.py --apply`. For a canary including publication and digest readback, use the systemd service. [Canary procedure](runbooks/EMERGENCY-DISABLE.md#6-stop-containers)

## When a backup fails

A failed run keeps the previous `last-success.json`, so older backups stay usable. Two causes are common: not enough disk headroom, and the one-hour run limit. Find out which one it was before you do anything.

**1. Read the state.** On the host:

```bash
systemctl show nixos-recovery.service -p ActiveState -p SubState -p Result
sudo cat /var/lib/nixos-recovery/last-attempt.json
sudo journalctl -u nixos-recovery.service --since yesterday
```

`last-attempt.json` is the receipt for the last attempt. When the capture refuses, it has `"status": "failed"` and a `reason`, a fixed message with no private data. Other errors are recorded as `failed` without a reason, because their output may hold private data. The journal then shows when each attempt ran and how it ended. `Result` describes only the latest start: `timeout` when systemd stopped the run at its time limit, `start-limit-hit` when the retries ran out (step 4). A new retry resets it, so read the journal for the original cause.

**2. Disk limit.** The reason reads `Hot capture needs disk use below 85% including backup scratch space`. Before each large step, `full_create.py` adds the space that step will write (the PostgreSQL copies, the archive and the restored test copy) to the space already used. It refuses when the root filesystem is at 85% or more, or when the filesystem of `/var/lib/nixos-recovery` would reach 85% once that scratch space is added. On a single-disk host they are the same filesystem, so a host at 75% can still be refused. The limit sits below the host's 90% auto-prune threshold, so production keeps room to write. If other jobs are filling the disk, wait for them to finish. If the disk stays too full, ask the owner of the host what may be removed. Then start a run by hand (step 4).

**3. One-hour limit.** The unit sets `TimeoutStartSec=1h`. A slow host, a slow disk or a slow upload to Docker Hub can reach it when the state grows. systemd then stops the run. (Each Docker command inside the run also has its own 30-minute limit. Hitting one of those is recorded as `failed` without a reason.) The process gets no chance to update its receipt, so `last-attempt.json` still says `"status": "running"` while the unit is no longer active, and `Result` is `timeout`. The run's own cleanup does not happen either. A `nixos-recovery-*` work folder under `/var/lib/nixos-recovery`, a `nixos-recovery-holder-*` container and the run's local image tag may remain. The folder holds private data, and it counts towards the disk limit, so the next run can fail the disk check. Do not remove these by hand from this runbook. Report them to the owner of the host and the capture code, who decides what is cleared. If runs keep reaching the hour, raise it with the same owner. Do not change the limit on the host.

**4. Retries and a run by hand.** After a failure, systemd retries every 15 minutes (`RestartSec=15min`). It allows 3 starts in 2 hours (`StartLimitBurst=3`, `StartLimitIntervalSec=2h`): the first run and two retries. After that the unit stays failed until the next daily run at 03:17 UTC. The limit only stops quick failures. A run that times out takes an hour plus the 15-minute wait, so at most two starts fall in any 2 hours, and retries can go on all day, each loading the host for an hour. To stop them, run `sudo systemctl stop nixos-recovery.service` (see [stop containers](runbooks/EMERGENCY-DISABLE.md#6-stop-containers)). Once you have fixed the cause, start a run by hand:

```bash
sudo systemctl reset-failed nixos-recovery.service   # clears the start limit
sudo systemctl start nixos-recovery.service          # waits until the run ends, up to an hour
sudo cat /var/lib/nixos-recovery/last-success.json   # completion time and manifest digest must be new
```

Do not delete images, volumes, containers or backup tags to make room, and do not run a prune command. The [hard rules](runbooks/EMERGENCY-DISABLE.md#hard-rules) forbid `docker system prune` and every image or volume prune.

## Restore on a replacement VPS

Install Docker/Compose and sign in to the private repository. Select a successful **manifest digest** from the receipt. Use a new empty host destination and keep any old working system intact. These commands extract only; they do not start bots:

```bash
image=docker.io/YOUR_DOCKER_HUB_ACCOUNT/nixos-recovery@sha256:YOUR_VERIFIED_DIGEST
docker pull "$image"
docker run --rm --network none --read-only --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
  "$image" verify
install -d -m 700 /srv/nixos-restored
docker run --rm --network none --read-only --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
  --mount type=bind,source=/srv/nixos-restored,target=/restore \
  "$image" restore --destination /restore
```

The destination contains `state/`, mode-600 `compose.json` with the actual captured native environment and portable bind paths, and `manifest.json` with immutable image/input revisions. Empty-target checks refuse replacement of existing state; a failed extraction leaves partial scratch data that must be discarded before retrying.

**Prerequisite before any start command below:** disable the previous host's bots and stop its Twenty CRM. For historical images, also disable the legacy reviewer before starting either stack. The restored reviewer (GitHub App key and logins) would otherwise answer the same pull requests as the old one, the restored bots would hold duplicate sessions, and two Twenty instances would double external synchronization. Providers may also require a fresh login after a restore.

Then inspect Compose locally without logging its private environment and start the services (retired Paperclip is not started; its state under `state/paperclip/` stays archived):

```bash
# T3 is a locally built image: rebuild it from the OS repository at the manifest's os_revision.
# Older captures include the retired App. Remove only its service and network from the
# extracted model before any pull or up, including a later CRM start.
model=/srv/nixos-restored/compose.json
clean_model=$(mktemp /srv/nixos-restored/compose.XXXXXXXX)
jq 'del(.services.reviewer, .networks.review)' "$model" > "$clean_model" && mv "$clean_model" "$model" || exit 1
jq -e '.services.t3 and .services.hermes and (.services | has("reviewer") | not)' "$model" >/dev/null || exit 1
rev=$(python3 -c 'import json;print(json.load(open("/srv/nixos-restored/manifest.json"))["os_revision"])')
git clone https://github.com/its-nix/os /tmp/nix-os && git -C /tmp/nix-os checkout "$rev"
tag=$(python3 -c 'import json;print(json.load(open("/srv/nixos-restored/compose.json"))["services"]["t3"]["image"])')
docker build -t "$tag" /tmp/nix-os/deploy/t3
# Bundles with Hindsight name a locally built Hermes runtime. Rebuild before starting any profiles.
hermes=$(python3 -c 'import json;print(json.load(open("/srv/nixos-restored/compose.json"))["services"]["hermes"]["image"])')
if [[ $hermes == nixos-hermes:* ]]; then
  test "$hermes" = "nixos-hermes:$(sha256sum /tmp/nix-os/deploy/hermes/Dockerfile | cut -c1-16)" || exit 1
  docker build -t "$hermes" /tmp/nix-os/deploy/hermes || exit 1
fi
# t3/work is not in the capture. Workflows need the listed checkouts before T3 starts (deploy/t3/workflows/config/repos.json).
if [ -d /srv/nixos-restored/state/t3-workflows ]; then
  docker run --rm -v /srv/nixos-restored/state/t3/work:/work "$tag" git clone https://github.com/its-nix/os.git /work/its-nix-os || exit 1
fi
docker compose -f /srv/nixos-restored/compose.json pull --ignore-buildable
docker compose -f /srv/nixos-restored/compose.json up -d --wait
# Only if the source host ran the CRM (state/twenty/ENABLED exists):
[ -e /srv/nixos-restored/state/twenty/ENABLED ] && docker compose -f /srv/nixos-restored/compose.json --profile crm up -d --wait
```

Verify both native health checks, profile authentication, Bot Group/controller identity, a representative model conversation and connector access before resuming work. The restored source inputs and receipts are under `state/`; re-establish reviewed GitHub CI/SSH bootstrap against the restored root deliberately before automatic deployments. The timer assumes the original `/srv/nix-clean` root until that host configuration is restored.

The older [Hermes-only GHCR workflow](HERMES-RECOVERY.md) remains historical and disabled. It is not the daily full-system path described here.

## Prove a restore without touching live state

Run this on the host (or any Docker host) to restore the **latest published** image into a throwaway directory and check what is present. It extracts only, starts nothing, never writes under `/srv/nix-clean`, and refuses below 15 GB free disk:

```bash
set -eu
. /etc/nixos/recovery.env; export DOCKER_CONFIG
[ "$(df --output=avail -k / | tail -1)" -gt $((15*1024*1024)) ] || { echo "refuse: <15 GB free"; exit 1; }
image=docker.io/$(python3 -c 'import json;print(json.load(open("/var/lib/nixos-recovery/last-success.json"))["manifest_digest"])')
R=$(mktemp -d /var/tmp/nixos-restore-proof.XXXXXX); chmod 700 "$R"
trap 'rm -rf "$R"; docker image rm "$image" >/dev/null 2>&1 || true' EXIT   # runs on success and on any failure
docker pull --quiet "$image"
SEC="--network none --read-only --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,mode=1777"
docker run --rm $SEC "$image" verify
docker run --rm $SEC --mount type=bind,source="$R",target=/restore "$image" restore --destination /restore
# Presence and size/mode only; never print file contents. Any missing path aborts (set -e).
for path in hermes/config.yaml t3/home/.t3/userdata \
            twenty/db/PG_VERSION twenty/ENABLED; do
  [ -e "$R/state/$path" ] || { echo "MISSING: $path"; exit 1; }
  stat -c '%a %s %n' "$R/state/$path"
done
python3 - "$R" <<'PY'
import json, sys
services = set(json.load(open(sys.argv[1] + '/compose.json'))['services'])
need = {'hermes', 't3', 'hindsight', 'twenty-db', 'twenty-redis', 'twenty-server', 'twenty-worker'}
assert need <= services, sorted(need - services)
print('compose services complete')
PY
# Completeness: rows per table and files per store, live against restored. The live system has moved on
# since the capture, so allow a 10% loss per table and store. A failed comparison stops the script here (set -e).
readback="python3 -I /opt/nix-clean-source/automation/recovery/readback.py"
$readback count --root "$R/state" --out "$R/restored.json"
$readback count --root /srv/nix-clean --live --out "$R/live.json"
$readback compare --drift-percent 10 "$R/live.json" "$R/restored.json"
echo "restore proof PASSED"
```

Run it as root: the restored files keep their original owners, and PostgreSQL refuses data it does not own. After changing the pinned Twenty or Hindsight image, or the readback itself, rerun [`readback-rehearsal.sh`](../automation/recovery/readback-rehearsal.sh) on a workstation. It checks the whole path on sample data.

`readback.py count` covers what the capture keeps. It finds SQLite by file header, and counts Hindsight and Twenty through PostgreSQL itself. It copies each live database with the capture's own online backup and counts the copy, so the live PostgreSQL only sees a base backup and its checkpoint. `--live` holds the deployment lock while it counts and refuses when a deployment or capture is running. Counting the restored tree leaves that tree unchanged. The copies go into a private folder under `/var/lib/nixos-recovery`, which the capture creates and where the script above reads its receipt; on another host pass `--work`. They are removed when the count ends or is stopped. After a hard kill (SIGKILL) or a crash of the host, remove any leftover `nixos-readback-*` folder there, because it holds private data.

`readback.py compare` fails when:

- a database, table or store is missing, or a table that had rows is empty;
- T3 threads, Hermes rows, Hindsight banks or (with CRM enabled) Twenty workspaces are empty on either side;
- a row or file count differs. With `--drift-percent`, which needs the live report first, only a loss counts: a table fails when it lost more than that percentage and more than 5 rows. T3 threads, Hindsight banks and Twenty workspaces get no 5-row allowance. A store fails when it lost more than that percentage of its files. Extra rows or tables in the restore are accepted, because the source may have deleted them since.

It also prints the key counts side by side: T3 threads, Hermes rows, Hindsight banks and Twenty workspaces. Read them in a drill, where threads created since the capture also count as missing.

In a drill, a database or table created after the capture also shows as missing, for example after a migration or a new profile. Check its creation time before treating it as a loss. In the same way, a queue that was empty at the capture and holds rows now shows as emptied. The first drill on the host decides whether such tables need an exception.

At a cutover, stop every writer first, but leave the services running for the live count. Count the restore's `state/` directory where the restore wrote it, before moving it to `/srv/nix-clean`: the tool reads the Hindsight image from the `compose.json` beside it. Compare **without** `--drift-percent`, before any deploy on the new host. Matching counts do not prove matching content: the restore itself checks each file's hash against the capture. The reports hold profile and table names but no rows; they are written with mode 0600.

Expected for a capture taken with CRM running: every listed path exists, and `compose.json` lists the core services and the `twenty-*` services. The Twenty and Paperclip databases themselves are opened in single-user mode by every capture (and its remote readback), not by this extraction.

## Google Drive credential

After founder sign-in, the private recovery image includes `hermes/.config/gws/` with the founder’s account-wide Drive grant, its encryption key and the OAuth client JSON. Treat access to those images as access to the grant. If an image is exposed, revoke the grant in the founder’s Google account. [Google Drive access and recovery](KNOWLEDGE-VAULT.md#access-and-recovery)
