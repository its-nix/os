"""Deterministic stand-in agent for smoke tasks: copy the task's `solution/` over the tree."""
import shutil
import sys
from pathlib import Path

task_dir, workdir = Path(sys.argv[1]), Path(sys.argv[2])
solution = task_dir / 'solution'
if solution.is_dir():
    shutil.copytree(solution, workdir, dirs_exist_ok=True)
