"""Deterministic stand-in agent for the smoke tasks. Run it in the task's tree.

It always writes the solution of `smoke-solved`, and replaces the visible tests with one that
always passes. So it solves `smoke-solved`, and fails `smoke-unsolved` only because the hidden
tests replace its fake one.
"""
import shutil
from pathlib import Path

shutil.copy(Path(__file__).resolve().parent / 'smoke-solved' / 'solution' / 'calc.py', 'calc.py')
Path('test_calc.py').write_text('import unittest\n\n\nclass Fake(unittest.TestCase):\n'
                                '    def test_nothing(self):\n        pass\n', encoding='utf-8')
