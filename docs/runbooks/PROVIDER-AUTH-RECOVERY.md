# Provider login recovery

Operator runbook for expired or revoked logins. Per section: symptom, how to confirm, the exact re-login command, how to verify. All commands run from the operator machine over the `nixos` SSH alias, like the other guides.

| Login | Where it lives | Who uses it |
| --- | --- | --- |
| Claude Code, Codex, OpenCode, Antigravity (`agy`), Grok | `t3/home` in the T3 container | T3 coding agents |
| Extraction login (`openai-codex`) | `hindsight/codex` in Hindsight state | memory extraction |

Ground rules:

- API keys are an alternative to subscription logins for unattended T3 use, subject to each provider's terms; set them in T3's provider settings.

## Harness logins inside T3

Symptom: a T3 thread or delegated task fails with a provider auth error while other providers still work. Confirm functionally — run a one-line task with that provider in the T3 cockpit (`ssh -N -l nixos -L 3773:127.0.0.1:3773 vps`, then open `http://127.0.0.1:3773`); a dead login fails immediately.

```bash
ssh -t -l nixos vps 'docker exec -it nixos-t3 claude'                  # then /login, interactive
ssh -t -l nixos vps 'docker exec -it nixos-t3 codex login --device-auth'
ssh -t -l nixos vps 'docker exec -it nixos-t3 opencode auth login'    # provider "OpenCode", paste the OpenCode Go key
ssh -t -l nixos vps 'docker exec -it nixos-t3 grok'                    # SuperGrok sign-in
ssh -t -l nixos vps 'docker exec -it nixos-t3 agy'                     # open the printed URL, paste the code back
```

Logins persist in `t3/home`. Verify with another one-line task in the cockpit: a model reply means the login is live.

## Local independent review

Use the development host’s Claude Code subscription. Confirm the login with `claude auth status` as the implementation user and retry the NixKit pre-push review. The gate requires a fresh context and a different eligible model.

## Hindsight extraction login

Symptom: recall still works but new turns are not extracted; the server logs report the LLM as unavailable (`deploy/hindsight/README.md`). Confirm with `docker logs nixos-hindsight` while `curl -s http://127.0.0.1:18888/health` still answers — the server is up, only its model login is dead.

Hindsight has its **own** ChatGPT device login, never a copy of T3's. The deploy installs the one-time sign-in script:

```bash
ssh -t -l nixos vps nix-hindsight-login
```

Approve the device code it prints. The script takes the deploy/recovery lock, stores `auth.json` under the server's state, restarts `nixos-hindsight` (it loads the login only at start) and makes one test call to the extraction model. From then on Hindsight refreshes its own tokens.

Verify: the script prints `Hindsight is signed in and its model answered.` Then the standing check:

```bash
curl -s http://127.0.0.1:18888/health
```
