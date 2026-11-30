"""Check lint debt by repository-relative file and rule."""

import argparse
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
BASELINE = "quality/baseline.json"
ESLINT = "eslint@9.39.2"


def run(command, root, allowed=(0,)):
    result = subprocess.run(command, cwd=root, capture_output=True, check=False)
    if result.returncode not in allowed:
        raise ValueError(f"{command[0]} {command[1]} exited with code {result.returncode}")
    return result


def collect_counts(root):
    files = run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], root)
    paths = sorted({path for path in files.stdout.decode().split("\0") if (root / path).is_file()})
    counts = defaultdict(Counter)
    python = [path for path in paths if path.endswith((".py", ".pyi"))]
    if python:
        command = ["ruff", "check", "--config", "ruff.toml", "--ignore-noqa", "--no-cache", "--output-format", "json"]
        for item in json.loads(run([*command, "--", *python], root, (0, 1)).stdout):
            filename = Path(item["filename"]).relative_to(root).as_posix()
            counts[filename][item["code"] or "invalid-syntax"] += 1

    valid_modules = []
    for path in paths:
        if path.endswith(".mjs"):
            result = run(["node", "--check", "--", path], root, (0, 1))
            if result.returncode == 1:
                counts[path]["JS/syntax"] += 1
            else:
                valid_modules.append(path)
    if valid_modules:
        command = ["npx", "--yes", ESLINT, "--no-config-lookup", "--no-ignore", "--config",
                   "quality/eslint.config.mjs", "--format", "json"]
        for item in json.loads(run([*command, "--", *valid_modules], root, (0, 1)).stdout):
            filename = Path(item["filePath"]).relative_to(root).as_posix()
            for message in item["messages"]:
                rule = message["ruleId"] or "syntax"
                counts[filename][f"JS/{rule}"] += 1
    return counts


def parse_baseline(raw):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError("Expected an object in the lint baseline")
    for rules in data.values():
        if not isinstance(rules, dict) or not rules:
            raise ValueError("Expected a nonempty rule-count object for each baseline file")
        if any(type(count) is not int or count < 1 for count in rules.values()):
            raise ValueError("Expected positive integer baseline counts")
    return data


def read_base_baseline(root, sha):
    entry = run(["git", "ls-tree", sha, "--", BASELINE], root)
    if not entry.stdout:
        return None
    return parse_baseline(run(["git", "show", f"{sha}:{BASELINE}"], root).stdout)


def report_increases(current, ceiling, label):
    regressed = False
    for filename, rules in sorted(current.items()):
        allowed = ceiling.get(filename, {})
        for rule, count in sorted(rules.items()):
            previous = allowed.get(rule, 0)
            if count > previous:
                print(f"{label}: {filename} {rule}: {previous} -> {count}")
                regressed = True
    return regressed


def evaluate(root, update, base_sha):
    path = root / BASELINE
    baseline = parse_baseline(path.read_bytes()) if path.exists() or not update else None
    base = read_base_baseline(root, base_sha) if base_sha else None
    current = collect_counts(root)
    if baseline is not None and report_increases(current, baseline, "Lint regression"):
        return 1
    proposed = current if update else baseline
    if base is not None and report_increases(proposed, base, "Baseline increase"):
        return 1
    if current == baseline:
        print("Quality ratchet passed. Lint counts match the baseline.")
        return 0
    tighter = json.dumps(current, indent=2, sort_keys=True) + "\n"
    if update:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as directory:
            temporary_path = Path(directory) / path.name
            temporary_path.write_text(tighter, encoding="utf-8")
            temporary_path.replace(path)
        print(f"Wrote {BASELINE}.")
    else:
        print("Lint debt decreased. Run python3 -I scripts/quality_ratchet.py --update and commit the baseline.")
        print(tighter, end="")
    return 0


def main(argv=None, *, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="Write the initial or tightened baseline")
    parser.add_argument("--base-sha", help="Compare the checked-in baseline with this PR base commit")
    args = parser.parse_args(argv)
    if args.base_sha and not re.fullmatch(r"[0-9a-f]{40}", args.base_sha):
        parser.error("--base-sha must be a full Git commit SHA")
    try:
        status = evaluate(root, args.update, args.base_sha)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Quality gate could not run: {error}", file=sys.stderr)
        status = 2
    return status


if __name__ == "__main__":
    raise SystemExit(main())
