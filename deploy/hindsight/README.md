# Hindsight memory

Long-term memory for T3 agents, over MCP. It does not hold current state: CRM, GitHub and task boards are still the source of truth for that.

## What runs

| Part | Where | Pin |
| --- | --- | --- |
| Server | `nixos-hindsight` (Compose service `hindsight`), own bridge network `nixos-memory`, published on `127.0.0.1:18888` only | `ghcr.io/vectorize-io/hindsight-api@sha256:ef1a5ac5…` (1.2.0) |
| State | `/srv/nix-clean/hindsight` mounted at `/var/lib/hindsight`: embedded Postgres in `.pg0`, the server's own Codex login in `codex/` | In the daily recovery capture, through a PostgreSQL base backup |
| API key | `/srv/nix-clean/hindsight.env` (root, `0600`), generated once by the deploy. Compose gives it to the server and to T3 | Compose `env_file` |

Models and providers (set in `deploy/compose.yaml`):

- **Extraction LLM:** `openai-codex` with `gpt-6-luna`, through the founder's ChatGPT subscription. It uses a separate device login made for Hindsight, never a copy of T3's.
- **Embeddings:** local `BAAI/bge-small-en-v1.5`, baked into the pinned image. The server runs with `HF_HUB_OFFLINE=1`, so nothing is downloaded at runtime.
- **Reranker:** `rrf` (rank fusion), so no reranker model is loaded. The image's default reranker (`hs-rerank-1`) was killed for running out of memory at a 1.5 GB limit while it loaded.
- **MCP:** on for T3, at `/mcp/<bank>/`, with the tools `recall` and `retain` only.
- **Off:** decision model and the bank-config write API. The file parser is `markitdown` (local).
- **Retention:** observations are on. The extraction mode is `concise`, with a reviewed retain mission: keep decisions, preferences, commitments, lessons and stable facts; skip small talk and status other systems already hold; never keep secrets. The mission is a second layer only; see [Secrets](#secrets).
- **API key:** the server runs Hindsight's built-in `ApiKeyTenantExtension`. Every bank call needs the key; `/health` does not. The bank LLM check is on, so the founder sign-in can test the model, and it sits behind the key.

## Banks

T3 has no company-wide MCP setting: the `company-memory` setting was removed on 2026-12-23, and the bank `company` stays in the database, unused. Cross-venture knowledge goes to the company brain (`brain add`). A venture project gets `venture-<id>` when it joins, set up as in [deploy/t3/README.md](../t3/README.md).

The banks of the old agent profiles (`lnx`, `engineer`, `reviewer`, `personal` and `venture-<name>`) stay in the database. Nothing has written to them since 2026-12-19.

## Threat model

Banks separate work **organizationally**. They are **not** a confidentiality boundary: the one API key in T3's environment opens every bank, the old banks included.

What the setup does keep out:

| Who | How |
| --- | --- |
| Other host processes and users | The API key. Root and the `nixos` operator (Docker group) can read the key anyway. |
| The internet | Published on `127.0.0.1` only; the deploy checks the listener. |

## Secrets

Memory Defense is applied by the server before it stores anything. `HINDSIGHT_API_DEFAULT_BANK_TEMPLATE` turns it on for every **new** bank, `company` included, and agents cannot turn it off because the bank-config API is off. Banks made before 2026-12 do not have it: give a bank the policy before pointing T3 at it.

Residual risk:

- A secret with no recognisable shape, such as a password written in plain prose, may not be caught. The retain mission tells the extraction model never to keep secrets, but that is an instruction, not a guarantee.
- Such text goes to the extraction model, OpenAI through the founder's ChatGPT subscription.
- Extracted facts and the retained text are kept in the local Hindsight Postgres (`/srv/nix-clean/hindsight`), and therefore in the daily private recovery image, until deleted.

## Founder: one-time sign-in

```bash
ssh -t -l nixos vps nix-hindsight-login
```

The deploy installs [`codex-login.sh`](codex-login.sh) as `/usr/local/bin/nix-hindsight-login`. It takes the deployment and recovery lock before sign-in and holds it through the model check. Approve the device code it prints. The script then:

1. Runs the Codex CLI pinned in the deployed T3 image as the server's user.
2. Stores `auth.json` in a file under `hindsight/codex`.
3. Restarts `nixos-hindsight` (the server loads its login only at start) and makes one test call to the extraction model. The call runs inside the server container with its own API key, so the key never appears on a host command line. The script reports success or failure without printing the model, key or token.

From then on Hindsight refreshes its own tokens. Until the sign-in is done, recall works but new turns are not extracted.

## Check

```bash
curl -s http://127.0.0.1:18888/health                                             # no key needed
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18888/v1/default/banks   # 401 without the key
docker logs nixos-hindsight 2>&1 | grep -ci 'vectorize.io'                # 0
```

Updating the server is a reviewed PR that changes the image pin.
