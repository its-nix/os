# Agent evals

A fixed set of tasks that measures whether a change to the agent setup (a skill, a prompt, a harness or model version, a removed guard) makes agents better or worse at real work. This is step 8a.1 of the self-improvement design (`docs/refactor/self-improvement.md`, which lands with the T3-native refactor plan).

- **In Git:** the runner, the task format and the synthetic smoke tasks in `smoke/`.
- **Never in Git:** the real-work corpus harvested from venture PRs (step 8a.2). It lives in host private state.

## Task format (version 1)

One `task.json` per directory:

| Field | Meaning |
| --- | --- |
| `version` | `1` |
| `id`, `venture` | Lowercase identifiers. IDs are unique across all roots |
| `split` | `train` or `heldout`. The self-improvement loop never sees `heldout` tasks; they decide keep or revert |
| `source` | Free-form provenance, for example `{"repo": "its-nix/algua", "pr": 812}` |
| `brief` | What the agent is asked to do |
| `base` | `{"fixture": "<dir>"}` inside the task directory, or `{"repo": "https://github.com/...", "rev": "<40-hex commit>"}` |
| `checks` | Argv lists, run without a shell in the finished tree. Each passes on exit 0 |
| `timeout_s` | Agent time limit, default 900. Each check also takes `timeout_s`, default 300 |

A task passes only when the agent exits 0 **and** every check passes.

## Run

```bash
python3 -m evals validate evals/smoke
python3 -m evals run evals/smoke \
  --agent "python3 -I $PWD/evals/smoke/scripted_agent.py {task_dir} {workdir}" \
  --expect evals/smoke/expected.json
```

The agent is any command. `{brief_file}`, `{workdir}` and `{task_dir}` are filled in, and it runs inside a fresh committed copy of the base tree. Give the agent's own path as an absolute path.

- **Environment:** the runner passes only `PATH`, `HOME`, `LANG` and `TMPDIR`, plus fixed git variables. Prompts are disabled, and fixture commits ignore host git config, hooks, signing and ignore rules.
- **Repository bases:** fetched one commit deep with no remote, so the merged fix a task came from is not reachable from the tree. An agent with network access could still fetch it again, so real-work runs should limit the network.
- **Agent and check commands** run with the real `HOME`, so host git config still applies to them.
- **Processes:** each command runs in its own process group, which is killed when the command ends. A child that leaves the group, for example with `setsid`, is not tracked; the container contains it.
- **Results:** each result and the summary are printed. `--out` writes the full report, with timing under `seconds`, apart from the results. `--logs` keeps each task's output. A deterministic agent produces identical results on every run.
- **`--expect`:** compares only the tasks in the selected `--split`, so one expectations file serves every split. An ID that names no task is an error.
- **Bad arguments:** an empty or unparseable agent command, an empty split, or an unusable `--out`, `--logs` or `--expect` stops the run before any task starts. A program that cannot be started is recorded per task as `not-runnable`, with the reason on stderr and in the agent log.
- **Errors:** the summary's `errors` counts tasks that failed for infrastructure reasons (`prepare-failed`, `agent-not-runnable`, `check-not-runnable`, `runner-error`), apart from agent failures. Any such error makes `run` exit 1, with or without `--expect`, even for a task expected to fail. `check-not-runnable` covers only bare program names looked up on PATH; a missing in-tree script (`./run-tests.sh`) may have been removed by the agent, so it stays an ordinary failure.
- **Repository limits:** submodules are not fetched and Git LFS files are not pulled, so do not harvest tasks from repositories that need either. A `git` timeout kills only `git` itself, not helpers it started.
- **Fixtures:** machine-made files (`__pycache__`, `*.pyc`, `.DS_Store`, tool caches) are left out of the base tree.
- **Signals:** `SIGTERM` and `SIGHUP` stop the run and kill the running command's process group. A `SIGHUP` that is already ignored, as under `nohup`, stays ignored.
- **Isolation:** the agent can read `{task_dir}` and the host files its user can read. The runner is not a sandbox, so run real-work tasks inside the T3 container, never on a host with production credentials. Before step 8a.2, checks need protecting from the agent, for example with verifier files outside its reach.
