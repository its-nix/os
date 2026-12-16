# Agent evals

A fixed set of tasks that measures whether a change to the agent setup (a skill, a prompt, a harness or model version, a removed guard) makes agents better or worse at coding. **Parked since 2026-12-15:** the [self-improvement loop](../docs/refactor/self-improvement.md) is judged by how often the founder corrects agents, not by these tasks.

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
| `setup` | Optional list of argv lists, run in the base tree before the agent starts, for example `[["npm", "ci"]]`. A failure is an infrastructure error, not an agent failure |
| `verifier` | Optional directory inside the task directory. Its files are copied over the tree after the agent has finished and before the checks run, so the agent can neither read nor change them. Put the tests that judge the work here |
| `checks` | Argv lists, run without a shell in the finished tree. Each passes on exit 0. Name the test program and files directly rather than a script in the repository, which the agent could edit |
| `timeout_s` | Agent time limit, default 900. Each check also takes `timeout_s`, default 300 |

A task passes only when the agent exits 0 **and** every check passes.

Beside `task.json`, a `solution.patch` holds a known good change. `python3 -m evals prove` uses it to show that the task can tell solved from unsolved: the checks must fail on the untouched tree and pass with the patch applied. Add no task to a corpus before it is proven.

## Run

```bash
python3 -m evals validate evals/smoke
python3 -m evals prove evals/smoke
python3 -m evals run evals/smoke \
  --agent "python3 -I $PWD/evals/smoke/scripted_agent.py" \
  --expect evals/smoke/expected.json
```

The agent is any command. `{brief_file}` and `{workdir}` are filled in, and it runs inside a fresh committed copy of the base tree. Give the agent's own path as an absolute path.

- **Environment:** the runner passes only `PATH`, `HOME`, `LANG` and `TMPDIR`. Git prompts are disabled, and fixture commits use a fixed identity and ignore host git config, hooks, signing and ignore rules.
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
- **Isolation:** the agent is never told where the task directory is, but the runner is not a sandbox: a process that searches the disk can read any file its user can, including the corpus. Run real-work tasks inside a container that does not mount the corpus, never on a host with production credentials.
