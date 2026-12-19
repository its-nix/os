#!/usr/bin/env bash
# Opt-in rehearsal of readback.py against the pinned Twenty PostgreSQL and Hindsight images, on sample data.
# Run it on a workstation with Docker, after changing either image or the readback:
#   bash automation/recovery/readback-rehearsal.sh
# Everything runs inside one throwaway Docker-in-Docker container, which needs --privileged and pulls the two
# images (several GB). It never touches this machine's containers or any Nix OS host.
set -euo pipefail

if [[ ${1:-} != inside ]]; then
  source_dir=$(cd "$(dirname "$0")/../.." && pwd)
  box=nixos-readback-rehearsal-$$
  trap 'docker rm -fv "$box" >/dev/null 2>&1 || true' EXIT
  docker run -d --privileged --name "$box" -v "$source_dir":/src:ro docker:29-dind >/dev/null
  for _ in {1..30}; do docker exec "$box" docker info >/dev/null 2>&1 && break; sleep 2; done
  docker exec "$box" docker info >/dev/null
  docker exec "$box" apk add -q python3 bash coreutils findutils
  docker exec "$box" bash /src/automation/recovery/readback-rehearsal.sh inside
  exit
fi

root=/srv/nix-clean work=/var/lib/nixos-recovery
readback="python3 -I /src/automation/recovery/readback.py"
image() { sed -n "s|^    image: \($1@sha256:[0-9a-f]*\).*|\1|p" /src/deploy/compose.yaml | head -1; }
hindsight=$(image ghcr.io/vectorize-io/hindsight-api)
# The archived Twenty's database image, which the readback itself uses.
postgres=$(sed -n "s|^TWENTY_DB_IMAGE = '\(postgres@sha256:[0-9a-f]*\)'.*|\1|p" /src/automation/recovery/full_create.py)
test -n "$hindsight"
test -n "$postgres"

mkdir -p "$work" /run/lock $root/{twenty/{db,redis/appendonlydir},hindsight,hermes,t3/home/.t3/userdata}
chown 999:999 $root/twenty/db
chown 1000:1000 $root/hindsight
docker run -d --name nixos-twenty-db -e POSTGRES_USER=twenty -e POSTGRES_PASSWORD=sample -e POSTGRES_DB=default \
  -v $root/twenty/db:/var/lib/postgresql/data "$postgres" >/dev/null
docker run -d --name nixos-hindsight -e HINDSIGHT_ENABLE_CP=false -e HINDSIGHT_API_LLM_PROVIDER=openai \
  -e HINDSIGHT_API_LLM_API_KEY=sample -e HINDSIGHT_API_SKIP_LLM_VERIFICATION=true -e HINDSIGHT_API_RERANKER_PROVIDER=rrf \
  -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -v $root/hindsight:/var/lib/hindsight "$hindsight" \
  sh -c 'HF_HOME="$HOME/.cache/huggingface" HOME=/var/lib/hindsight exec /app/start-all.sh' >/dev/null

# Sample data: two banks, one workspace with 25 people, two threads and three messages.
banks='import urllib.request
for bank in ("lnx", "engineer"):
    urllib.request.urlopen(urllib.request.Request("http://localhost:8888/v1/default/banks/" + bank, method="PUT",
                           data=b"{}", headers={"Content-Type": "application/json"}))'
for attempt in {1..60}; do
  docker exec nixos-hindsight /app/api/.venv/bin/python -c "$banks" 2>/dev/null && break
  [[ $attempt -lt 60 ]] || { echo "Hindsight did not start"; exit 1; }
  sleep 5
done
docker exec nixos-twenty-db psql -v ON_ERROR_STOP=1 -qU twenty -d default -c 'create schema core;
  create table core.workspace as select 1 id; create schema workspace_a;
  create table workspace_a.person as select generate_series(1, 25) id'
for name in twenty/ENABLED twenty/db.env twenty/server.env twenty/redis/dump.rdb \
            twenty/redis/appendonlydir/appendonly.aof.1.base.rdb hermes/config.yaml; do
  echo sample > "$root/$name"
done
docker stop nixos-twenty-db >/dev/null  # Twenty is archived: the capture and the readback copy its files
mkdir $root/approvals  # makes the restore add its approval hold
python3 - <<'PY'
import sqlite3
for path, table, rows in (('t3/home/.t3/userdata/statev2.sqlite', 'orchestration_v2_projection_threads', 2),
                          ('hermes/state.db', 'messages', 3)):
    conn = sqlite3.connect('/srv/nix-clean/' + path)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute(f'CREATE TABLE {table} (id)')
    conn.executemany(f'INSERT INTO {table} VALUES (?)', [(n,) for n in range(rows)])
    conn.commit()
    conn.close()
PY

$readback count --root $root --live --out /tmp/live.json
python3 - <<'PY'  # the capture's own backup, archive and restore code
import importlib.util, json, pathlib
spec = importlib.util.spec_from_file_location('full_create', '/src/automation/recovery/full_create.py')
create = importlib.util.module_from_spec(spec)
spec.loader.exec_module(create)
state, root, work = create.state, pathlib.Path('/srv/nix-clean'), pathlib.Path('/tmp/capture')
work.mkdir()
copies = {state.HINDSIGHT_DATA: create.pg_backup('nixos-hindsight', root / state.HINDSIGHT_DATA, work / 'nixos-hindsight')}
payload = work / 'payload'
payload.mkdir()
files = state.snapshot(root, payload / 'snapshot.tar.gz', pg_copies=copies)
image = create.run(['docker', 'inspect', '--format', '{{.Config.Image}}', 'nixos-hindsight'])
(payload / 'deployment.json').write_text(json.dumps({'services': {'hindsight': {'image': image}}}))
(payload / 'manifest.json').write_text(json.dumps({
    'schema_version': 2, 'state_root': str(root), 'files': files,
    'archive_sha256': state.digest(payload / 'snapshot.tar.gz'),
    'deployment_sha256': state.digest(payload / 'deployment.json')}))
state.restore_bundle(payload, pathlib.Path('/tmp/restored'))
PY
tree() { (cd /tmp/restored/state && find . -type f -exec sha256sum {} + | sort); }
before=$(tree)
$readback count --root /tmp/restored/state --out /tmp/restored.json
test "$before" = "$(tree)" || { echo "the count changed the restored tree"; exit 1; }

fails_with() {  # fails_with TEXT COMMAND...: the command must fail and say TEXT
  local text=$1 output; shift
  if output=$("$@" 2>&1); then echo "expected a failure: $*"; exit 1; fi
  grep -qF -- "$text" <<<"$output" || { echo "wrong failure for: $*"; echo "$output"; exit 1; }
}
loses() {  # loses TABLE FROM TO: a restore that lost rows in TABLE must fail and name it
  sed "s/\($1\"\): $2\(,\{0,1\}\)\$/\1: $3\2/" /tmp/restored.json > /tmp/lost.json
  fails_with "$1 has $3 rows, expected $2" $readback compare /tmp/live.json /tmp/lost.json
}
$readback compare /tmp/live.json /tmp/restored.json
$readback compare --drift-percent 10 /tmp/live.json /tmp/restored.json
fails_with 'live report first' $readback compare --drift-percent 10 /tmp/restored.json /tmp/live.json
loses workspace_a.person 25 24
loses public.banks 2 1
loses orchestration_v2_projection_threads 2 1
rm /tmp/restored/state/hermes/config.yaml
$readback count --root /tmp/restored/state --out /tmp/fewer-files.json
fails_with 'files in hermes' $readback compare /tmp/live.json /tmp/fewer-files.json
fails_with 'pass --live' $readback count --root $root --out /tmp/unused.json  # PostgreSQL is running
test -z "$(ls -A "$work")"
echo "readback rehearsal PASSED"
