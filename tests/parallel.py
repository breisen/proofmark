"""Every test, several processes at a time: a class each, and the long classes in pieces.

    python tests/parallel.py [-j N] [part of a test's name ...]

The same tests as `python -m unittest discover -s tests`, sooner. Because each class has a process of its own, a test
that only works or only fails after another class's shows up in the one-process run alone, so CI keeps that one on
Linux. Exit 1 when a test failed, or when a part ran another number of tests than it holds.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIECE = 12  # tests: a longer class is split into pieces of this many


def ids(suite: unittest.TestSuite) -> list[str]:
    return [i for x in suite for i in (ids(x) if isinstance(x, unittest.TestSuite) else [x.id()])]


def parts(words: list[str]) -> list[list[str]]:
    """The tests, as lists of names for one process each."""
    classes: dict[str, list[str]] = {}
    for i in ids(unittest.TestLoader().discover(str(ROOT / "tests"))):
        # A file that can't be imported is one failing test, named after it.
        name = "tests." + i.removeprefix("unittest.loader._FailedTest.")
        if not words or any(w in name for w in words):
            classes.setdefault(name.rsplit(".", 1)[0] if name.count(".") > 2 else name, []).append(name)
    return [names[i::-(-len(names) // PIECE)] for names in classes.values() for i in range(-(-len(names) // PIECE))]


def run(names: list[str]) -> tuple[bool, int, str]:
    p = subprocess.run([sys.executable, "-m", "unittest", *names], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    m = re.search(r"^Ran (\d+) tests? in ", p.stderr, re.M)
    n = int(m[1]) if m else 0
    return p.returncode == 0 and n == len(names), n, p.stdout + p.stderr


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("-j", type=int, default=min(8, os.cpu_count() or 1), help="processes at a time (default %(default)s)")
    ap.add_argument("words", nargs="*", help="only tests with one of these in their name")
    a = ap.parse_args()
    started, todo = time.monotonic(), parts(a.words)
    if not todo:
        print("no such test", file=sys.stderr)
        return 1
    ran = failed = 0
    with ThreadPoolExecutor(max(1, a.j)) as pool:
        for names, (ok, n, said) in zip(todo, pool.map(run, todo)):
            ran += n
            if not ok:
                failed += 1
                print(f"{'=' * 70}\n{names[0]} and {len(names) - 1} more: failed\n{said}", flush=True)
    print(f"Ran {ran} tests in {time.monotonic() - started:.0f}s, {a.j} processes at a time: "
          + (f"{failed} of {len(todo)} parts FAILED" if failed else "OK"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
