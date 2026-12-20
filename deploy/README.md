# Nix OS deployment

The Compose project is `nixos`, with the containers `nixos-t3` and `nixos-hindsight`. Official image repositories and digests are pinned in `versions.json`.

**Retired:** Hermes was retired on 2026-12-19. Its container, images and code are removed, and its state on the host is deleted by hand once this removal deploys. Its last copies are in the backups of 2026-12-17 and 2026-12-19. The Twenty CRM is stopped, not removed: the deploy never starts it and leaves `twenty/` on disk, and the nightly backup keeps it. Paperclip was retired earlier; its archived state stays in the backup.

Ongoing delivery and the `nixos` operator are in [Tracked VPS delivery](../docs/OS-DELIVERY.md). The T3 container, its mounts and its one-time setup are in [deploy/t3](t3/README.md). Memory is in [deploy/hindsight](hindsight/README.md).

## What a deploy does

`scripts/deploy-os.sh` is the root launcher. It checks out an exact `main` revision and runs `scripts/deploy-os.py`, which:

1. Refuses when the host's `/srv/nix-clean/installed-inputs.json` differs from `native_inputs()` of the release, or when the host's dependency pins differ from `versions.json`.
2. Creates any missing T3, approval and Hindsight state, builds the T3 image only when its tag is missing, and prepares the skill packs from the pinned Kit checkout at `/srv/nix-clean/inputs/kit`.
3. Runs `docker compose config`, `pull` and `up --wait`. It never runs `down`, removes volumes or repairs ownership recursively. It stops a retired container that still runs, and never removes it.
4. Reads back both images and their health, and checks that ports 3773 (T3) and 18888 (Hindsight) listen on loopback only.
5. Installs the recovery units and the Hindsight login helper, then moves the source pointer and writes the receipts.

A failed deploy leaves the previous healthy receipt and a failed attempt. There is no automatic rollback.

## Native inputs

`native_inputs()` hashes the dependency pins in `versions.json` and five files: `deploy/pilot.json`, `scripts/prepare-clean-os.py` and `deploy/roles/{lead,engineer,reviewer}.md`. These five files are from the Paperclip and Hermes pilot, and nothing else reads them now. They stay byte-identical, because a change makes every deploy refuse until an operator records the new `native_inputs()` in `installed-inputs.json` on the host. Removing them is a separate change with that host step. The `knowledgebase` pin in `versions.json` and `prepare-clean-os.py` keep the old repository name for the same reason: the company brain was renamed `its-nix/brain`, and GitHub redirects the old name.

## Prepare a host by hand

The CI deployment does this on every run. To create every directory and key file that Compose mounts with the deployment's own functions:

```bash
python3 - <<'PY'
import importlib.util
from pathlib import Path
spec = importlib.util.spec_from_file_location('deploy', 'scripts/deploy-os.py')
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)
state = Path('/srv/nix-clean')
deploy.ensure_t3_state(state)
deploy.ensure_approval_state(state)
deploy.ensure_hindsight_state(state)
deploy.ensure_t3_workflow_inputs(Path('.').resolve(), state)
PY
echo "T3_BUILD_TAG=\"$(sha256sum deploy/t3/Dockerfile | cut -c1-16)\"" >> /srv/nix-clean/deployment.env
docker build -t "nixos-t3:$(sha256sum deploy/t3/Dockerfile | cut -c1-16)" deploy/t3
docker compose --env-file /srv/nix-clean/deployment.env -f deploy/compose.yaml config --quiet
docker compose --env-file /srv/nix-clean/deployment.env -f deploy/compose.yaml up -d --wait
```

A new host is normally restored from a backup instead: see [Daily private OS recovery](../docs/DOCKERHUB-RECOVERY.md).

## Operator access

```bash
ssh -N -l nixos -L 3773:127.0.0.1:3773 vps     # then open http://127.0.0.1:3773
```

Never publish either listener. Stop only this project with the same Compose file and env file; it keeps all native state.
