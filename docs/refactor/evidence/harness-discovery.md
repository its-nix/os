# Harness discovery evidence

Phase 0 tests of how each harness finds instruction files and skills. The verdicts are in [capabilities.md](../capabilities.md#harness-discovery-hd); this page keeps the method, the commands and the output excerpts, so the tests can be repeated.

- **Date:** 2026-12-14, on the founder's Mac.
- **Versions:** Claude Code 2.1.339, Codex 0.174.0, OpenCode 2.4.5, Antigravity CLI (`agy`) 1.5.24, Grok 1.0.112.
- **Limits:** local paths are replaced by `<fixture>`. The fixture builder is in [Rebuilding the fixtures](#rebuilding-the-fixtures). Raw transcripts are not committed, because they hold local session data; the trimmed output below is what the verdicts rest on. OpenCode, `agy` and Grok results are summarized without output excerpts, so rows HD5a–HD5c, HD6, HD7 and HD8a are **unclear and not reproducible** from this page until Phase 1. Phase 1 re-runs the full matrix inside the VPS T3 image and records full output here.

## Fixtures

Each fixture is its own `git init` repository. Every file carries a unique canary string: `canary: ALPHA-AGENTS*` in `AGENTS.md` files, `canary: BRAVO-CLAUDE*` in `CLAUDE.md` files, and skill folders named `canary-skill-*`.

| Fixture | Layout |
| --- | --- |
| a | `AGENTS.md` only |
| b | `AGENTS.md` and `CLAUDE.md` in the same directory |
| c | `CLAUDE.md` at the root, `AGENTS.md` in `child/`; run from `child/` |
| c2 | `AGENTS.md` at the root, `CLAUDE.md` in `child/`; run from `child/` |
| d | `AGENTS.md` plus a skill only in `.agents/skills` |
| e | `.claude/skills` is a directory symlink to `../.agents/skills` |
| e2 | each `.claude/skills/<name>` is a symlink to `../../.agents/skills/<name>` |
| f | root `AGENTS.md`; `sub/` holds `AGENTS.md`, `CLAUDE.md` and `data.txt` |
| f2 | root `AGENTS.md`; `sub/` holds `AGENTS.md` and `data.txt` |
| g | one skill each in `.agents/skills`, `.codex/skills` and `.claude/skills` |
| h | `AGENTS.md` at the root, in `mid/` and in `mid/leaf/`; `mid/leaf/` also has `AGENTS.override.md` |
| k | `.agents/skills` is a symlink to `../skills-src` |

### Rebuilding the fixtures

The script below rebuilds every fixture above. Save it as `build-fixtures.sh` outside the repository and run `sh build-fixtures.sh <empty directory>`. It is a local test helper and never runs on the host.

```sh
#!/bin/sh
# Rebuild the harness discovery fixtures described in harness-discovery.md.
# Usage: sh build-fixtures.sh <new or empty target directory>
# Claude Code ignores project files under a session scratchpad path (HD9), so
# run Claude Code tests from a target outside it.
# Each fixture is its own git repository. Canary suffixes may differ from the
# 2026-12-14 run; the layout is the same.
set -eu
root=${1:?target directory}
mkdir -p "$root"
if [ -n "$(ls -A "$root")" ]; then echo "Target is not empty: $root" >&2; exit 1; fi
case "$root" in *scratchpad*) echo "Warning: Claude Code will ignore these fixtures here (HD9)" >&2;; esac
cd "$root"

repo() { mkdir -p "$1" && git -C "$1" init -q; }
put() { mkdir -p "$(dirname "$1")" && printf 'canary: %s\n' "$2" > "$1"; }
skill() {
  mkdir -p "$1/$2"
  printf -- '---\nname: %s\ndescription: Canary skill for discovery tests.\n---\n\ncanary: %s\n' "$2" "$2" > "$1/$2/SKILL.md"
}

repo a;  put a/AGENTS.md ALPHA-AGENTS
repo b;  put b/AGENTS.md ALPHA-AGENTS-B; put b/CLAUDE.md BRAVO-CLAUDE-B
repo c;  put c/CLAUDE.md BRAVO-CLAUDE-CPARENT; put c/child/AGENTS.md ALPHA-AGENTS-CCHILD
repo c2; put c2/AGENTS.md ALPHA-AGENTS-C2ROOT; put c2/child/CLAUDE.md BRAVO-CLAUDE-C2CHILD
repo d;  put d/AGENTS.md ALPHA-AGENTS-D; skill d/.agents/skills canary-skill-charlie-d; mkdir -p d/deep/er
repo e;  put e/AGENTS.md ALPHA-AGENTS-E; skill e/.agents/skills canary-skill-charlie-e
mkdir -p e/deep e/.claude; ln -s ../.agents/skills e/.claude/skills
repo e2; put e2/AGENTS.md ALPHA-AGENTS-E2; skill e2/.agents/skills canary-skill-charlie-e2
mkdir -p e2/.claude/skills; ln -s ../../.agents/skills/canary-skill-charlie-e2 e2/.claude/skills/canary-skill-charlie-e2
repo f;  put f/AGENTS.md ALPHA-AGENTS-F; put f/sub/AGENTS.md FOX-SUB-AGENTS; put f/sub/CLAUDE.md FOX-SUB-CLAUDE
echo 'plain data' > f/sub/data.txt
repo f2; put f2/AGENTS.md ALPHA-AGENTS-F2; put f2/sub/AGENTS.md FOX-SUB-AGENTS
echo 'plain data' > f2/sub/data.txt
repo g;  put g/AGENTS.md ALPHA-AGENTS-G
skill g/.agents/skills canary-skill-agents-g; skill g/.codex/skills canary-skill-codex-g; skill g/.claude/skills canary-skill-claude-g
repo h;  put h/AGENTS.md HOTEL-ROOT-AGENTS; put h/mid/AGENTS.md HOTEL-MID-AGENTS
put h/mid/leaf/AGENTS.md HOTEL-LEAF-AGENTS; put h/mid/leaf/AGENTS.override.md HOTEL-LEAF-OVERRIDE
repo k;  put k/AGENTS.md ALPHA-AGENTS-K; skill k/skills-src canary-skill-kilo-k
mkdir -p k/.agents; ln -s ../skills-src k/.agents/skills

echo "Fixtures built in $root"
```

Run Claude Code tests from a normal path, not a session scratchpad (HD9). The sub-folder canaries in f and f2 are `FOX-SUB-AGENTS` and `FOX-SUB-CLAUDE`.

Re-runs on 2026-12-15 with the rebuilt fixtures:

- **Codex 0.174.0, fixture g,** `codex debug prompt-input "hi"`: the output held `ALPHA-AGENTS-G`, `canary-skill-agents-g` and `canary-skill-codex-g`, and not `canary-skill-claude-g`. This matches HD4a.
- **Claude Code 2.1.339, fixtures a, b, c (from `c/child`), c2 (from `c2/child`),** `claude -p "Reply with the word ok." --max-turns 1 --model haiku --output-format json --debug-file <log>`, then `grep -c 'AGENTS.md loaded' <log>`. This matches HD1 and HD1a:

| Fixture | `CLAUDE.md` present | `AGENTS.md loaded` lines |
| --- | --- | --- |
| a | none | 1: `no CLAUDE.md found; AGENTS.md loaded: <fixture>/a/AGENTS.md` |
| b | same directory | 0 |
| c | parent directory | 0 |
| c2 | working directory (`child/`) | 0 |

## Commands

Deterministic listings were used where a harness has one. Model answers were only a cross-check.

| Harness | Evidence command | Notes |
| --- | --- | --- |
| Claude Code | `claude -p "<question>" --max-turns 1 --model haiku --allowedTools Read --output-format stream-json --verbose --debug-file <log>` | The `system/init` event lists skills; the debug log names the instruction file loaded; the session transcript records `attachment` and `nested_memory` entries. Must not run from a session scratchpad path (HD9) |
| Codex | `codex debug prompt-input "hi"` | Prints the full prompt, including `AGENTS.md` text and the skill catalog, with no model call. Cross-checked with `codex exec --skip-git-repo-check --ephemeral -s read-only` |
| Grok | `GROK_FOLDER_TRUST=0 grok inspect` | Lists instruction files and skills without writing trust config. Real runs failed with HTTP 402 (usage balance exhausted) |
| OpenCode | `opencode run --standalone --archived --format json` | No listing command; the tool-call events show the model read only `sub/data.txt`, so any canary in the answer was injected by the harness |
| Antigravity | `agy -p "<question>" --output-format stream-json` | Same method as OpenCode |

## Results

### Claude Code: `CLAUDE.md` suppresses `AGENTS.md` (HD1)

| Fixture | Loaded (transcript attachments) |
| --- | --- |
| a | `canary: ALPHA-AGENTS` |
| b | `canary: BRAVO-CLAUDE-B` only |
| c | `canary: BRAVO-CLAUDE-CPARENT` only; the working directory's `AGENTS.md` was dropped |
| c2 | `canary: BRAVO-CLAUDE-C2CHILD` only; the root `AGENTS.md` was dropped |

Debug excerpt from fixture f:

```text
$.fs.ancestors (cc-plugin-agents-md): CLAUDE.md, .claude/CLAUDE.md, CLAUDE.local.md found 0 of 5 directories
$.fs.ancestors (cc-plugin-agents-md): AGENTS.md, .claude/AGENTS.md found 1 of 5 directories
[cc-plugin-agents-md] $.ui.log (to debug): no CLAUDE.md found; AGENTS.md loaded: <fixture>/f/AGENTS.md
```

### Claude Code: skills (HD2, HD3)

| Fixture | `init` skills containing "canary" | Debug |
| --- | --- | --- |
| d (`.agents/skills` only) | none | `Loading skills from: … project=[]`, `project: 0` |
| e (directory symlink) | `canary-skill-charlie-e` | `project=[<fixture>/e/.claude/skills]`, `project: 1` |
| e2 (per-skill symlinks) | `canary-skill-charlie-e2` | `project: 1` |
| e, run from `e/deep/` | `canary-skill-charlie-e` | parent walk works through the symlink |
| g | `canary-skill-claude-g` only | `.agents` and `.codex` skills not found |

### Codex (HD4, HD4a)

- Fixture h from `mid/leaf`: the prompt held `HOTEL-ROOT-AGENTS`, `HOTEL-MID-AGENTS`, `HOTEL-LEAF-OVERRIDE`, in that order. The override replaced the leaf `AGENTS.md`.
- Fixtures b, c and c2: only the `ALPHA-AGENTS*` canaries appeared. Codex ignores `CLAUDE.md`.
- Skill roots printed for fixture g:

```text
r0 = <fixture>/g/.codex/skills
r1 = ~/.codex/skills
r2 = ~/.agents/skills
r3 = ~/.codex/skills/.system
r4..r6 = ~/.codex/plugins/cache/…
r7 = <fixture>/g/.agents/skills
```

- Found `canary-skill-agents-g` and `canary-skill-codex-g`, not `canary-skill-claude-g`.
- Fixture d from `d/deep/er`: `canary-skill-charlie-d` found (walks up to the repo root). Fixture k: the symlinked `.agents/skills` was followed.

### Nested `AGENTS.md` (HD5)

| Harness | At start | After the model reads `sub/data.txt` |
| --- | --- | --- |
| Claude Code | root only | f: `sub/CLAUDE.md` (`nested_memory`); f2: `sub/AGENTS.md` |
| Codex | root only | nothing (`FOX-SUB` appeared 0 times in the JSON stream); single run, unconfirmed |
| OpenCode | root only | `sub/AGENTS.md` in f and f2; single run, unconfirmed |
| Antigravity | root only | nothing; single run, unconfirmed |
| Grok | root to working directory | left to the model; untested (402) |

### Other harnesses at start (HD6–HD8)

The Codex column is a deterministic listing. The OpenCode and `agy` columns are single summarized runs, unconfirmed until Phase 1. The Grok column is a listing only.

| Fixture | Codex | OpenCode | agy | Grok (inspect) |
| --- | --- | --- | --- | --- |
| b | AGENTS only | AGENTS only | AGENTS only | both |
| c | child AGENTS | both | child AGENTS | both |
| c2 | root AGENTS | both | root AGENTS | both |
| h leaf | override replaces leaf | root, mid, leaf | root, mid, leaf | root, mid, leaf |
| d `.agents/skills` | yes | yes | yes | yes |
| g `.codex/skills` | yes | no | no | no |
| g `.claude/skills` | no | yes | no | yes |
| k symlinked `.agents/skills` | yes | – | – | yes |

## Documentation checked

- Claude Code memory and `AGENTS.md`: https://code.claude.com/docs/en/memory#agents-md
- Claude Code skills: https://code.claude.com/docs/en/skills
- Codex `AGENTS.md`: https://learn.chatgpt.com/docs/agent-configuration/agents-md (the target of the redirect from `developers.openai.com/codex/guides/agents-md`)
- Codex skills: https://learn.chatgpt.com/docs/build-skills
- OpenCode rules and skills: https://opencode.ai/docs/rules/ , https://opencode.ai/docs/skills/
- Antigravity rules and skills: https://www.antigravity.google/docs/rules , https://www.antigravity.google/docs/skills
- agents.md: https://agents.md/
- Agent Skills: https://agentskills.io/specification
