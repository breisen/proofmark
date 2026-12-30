"""The change check-weakened reads: every line and file of it, whatever says it should be shown another way.

    check_weakened_diff.py lines|deleted BASE HEAD < pathspecs, one a line

`lines` prints each added and removed line as "<path><TAB><line number at head><TAB><+ or -><text>" (0 for a removed
one). `deleted` prints the paths of the files that are gone and that git doesn't pair with a new one as a rename.

A .gitattributes line (-diff, binary, a driver) or a zero byte in a file would leave its lines out of `git diff`, and
the user's diff settings change how one looks, so the options below say all of it. A line is read by the hunk it is
counted in: one that itself starts like a header of the diff is a line. Pathspecs that would make a longer command than
Windows takes are applied here instead of by git.

Exit 0, or 2 when git fails. Python 3.11+, standard library only.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Iterator, NamedTuple

for _name in ("GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF", "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
              "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):  # they win over the options and pathspecs here
    os.environ.pop(_name, None)

AS_IT_IS = ("--text", "--no-textconv", "--no-ext-diff", "--no-color", "--no-relative", "--src-prefix=a/", "--dst-prefix=b/",
            "--inter-hunk-context=0", "--ignore-submodules=none", "--submodule=short")
LONGEST = 24_000  # characters of pathspecs in one command: Windows takes 32,767 for the whole of it
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_HUNK = re.compile(rb"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class File(NamedTuple):
    status: str  # A, D, M, T or R
    old: str  # its path at base, and at head: the same unless it was renamed
    new: str
    old_mode: str
    new_mode: str
    old_sha: str
    new_sha: str


def git(*args: str) -> bytes:
    p = subprocess.run(["git", "-c", "core.quotePath=false", *args], capture_output=True)
    if p.returncode:
        print("check-weakened: git " + args[0] + " failed: " + p.stderr.decode("utf-8", "replace").strip(), file=sys.stderr)
        sys.exit(2)
    return p.stdout


def text(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


def _raw(base: str, head: str, specs: list[str], renames: bool) -> list[File]:
    fields = text(git("diff", "--raw", "-z", "-M" if renames else "--no-renames", "--no-abbrev", "--no-relative",
                      "--no-ext-diff", "--ignore-submodules=none", base, head, "--", *specs)).split("\0")
    out, i = [], 0
    while i < len(fields) and fields[i].startswith(":"):
        old_mode, new_mode, old, new, status = fields[i][1:].split(" ")
        two = status[0] in "RC"
        out.append(File(status[0], fields[i + 1], fields[i + 2] if two else fields[i + 1], old_mode, new_mode, old, new))
        i += 3 if two else 2
    return out


def _short(specs: list[str]) -> bool:
    return sum(len(s) + 3 for s in specs) < LONGEST


def _names(base: str, head: str, specs: list[str]) -> set[str]:
    """The changed paths the pathspecs name. The literal ones, which check-weakened adds for each changed test file and
    which make a list long, are read here, the few others by git."""
    literal = {s.removeprefix(":(literal)") for s in specs if s.startswith(":(literal)")}
    left_out = {s.removeprefix(":(exclude,literal)") for s in specs if s.startswith(":(exclude,literal)")}
    rest = [s for s in specs if not s.startswith((":(literal)", ":(exclude,literal)"))]
    excludes = [s for s in rest if re.match(r":[!^]|:\([^)]*exclude", s)]
    every = lambda some: {f.new for f in _raw(base, head, some, False)}  # noqa: E731
    named = every(rest) if len(rest) > len(excludes) or not literal else set()
    named |= literal & (every(excludes) if excludes else literal)
    return named - left_out


def files(base: str, head: str, specs: list[str], renames: bool = True) -> list[File]:
    """The changed files the pathspecs name. A renamed one with only one of its paths named is new, or gone."""
    if _short(specs):
        return _raw(base, head, specs, renames)
    names, out = _names(base, head, specs), []
    for f in _raw(base, head, [], renames):
        if f.status != "R" or (f.old in names and f.new in names):
            out += [f] if f.new in names else []
        elif f.old in names:
            out.append(f._replace(status="D", new=f.old, new_mode="000000", new_sha="0" * len(f.new_sha)))
        elif f.new in names:
            out.append(f._replace(status="A", old=f.new, old_mode="000000", old_sha="0" * len(f.old_sha)))
    return out


def diff_name(raw: str, prefix: str) -> str | None:
    """The path in a ---/+++ line, unquoted; None for /dev/null."""
    raw = raw.removesuffix("\t")
    if raw == "/dev/null":
        return None
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        out, i, s = bytearray(), 0, raw[1:-1]
        while i < len(s):
            if s[i] == "\\" and s[i + 1:i + 2] in _C_ESCAPES:
                out.append(_C_ESCAPES[s[i + 1]])
                i += 2
            elif s[i] == "\\" and s[i + 1:i + 4].isdigit():
                out.append(int(s[i + 1:i + 4], 8) & 0xFF)
                i += 4
            else:
                out += s[i].encode("utf-8", "surrogateescape")
                i += 1
        raw = bytes(out).decode("utf-8", "surrogateescape")
    return raw.removeprefix(prefix)


def lines(base: str, head: str, specs: list[str]) -> Iterator[tuple[str, int, bytes]]:
    """(path, line number at head or 0, the line with its + or -) for each line added or removed."""
    named = whole = None
    if not _short(specs):
        chosen = files(base, head, specs)
        paired = {f.new for f in _raw(base, head, [], True) if f.status == "R"}
        whole = {f.new for f in chosen if f.status == "A" and f.new_mode != "160000"} & paired  # renamed from a file the pathspecs don't name
        named = {f.new for f in chosen} - whole
    old = path = None
    minus = plus = at = 0
    for ln in git("diff", "-U0", "-M", *AS_IT_IS, base, head, "--", *(specs if named is None else [])).split(b"\n"):
        if minus or plus:
            if ln[:1] == b"-":
                minus -= 1
                if path is not None:
                    yield path, 0, ln
            elif ln[:1] == b"+":
                plus -= 1
                if path is not None:
                    yield path, at, ln
                at += 1
            elif ln[:1] == b" ":  # a line around the change, should git show one all the same
                minus, plus, at = minus - 1, plus - 1, at + 1
        elif ln.startswith(b"diff --git "):
            old = path = None
        elif ln.startswith(b"--- "):
            old = diff_name(text(ln[4:]), "a/")
        elif ln.startswith(b"+++ "):
            path = diff_name(text(ln[4:]), "b/") or old
            path = path if named is None or path in named else None
        elif m := _HUNK.match(ln):
            minus, at, plus = int(m[1] or 1), int(m[2]), int(m[3] or 1)
    for path in sorted(whole or ()):
        for n, ln in enumerate(git("show", f"{head}:{path}").split(b"\n"), 1):
            yield path, n, b"+" + ln


def one_line(path: str) -> str:
    """A path as the report shows it: a line break or a tab in one can't pass for the report's own, nor "weakened:"
    for the reason that excuses a hit, with the colon the report puts after the path either. A byte that isn't UTF-8 is
    shown by its number."""
    path = re.sub(r"[\x00-\x1f\x7f]|(?<=weakened):|(?<=weakene)d$", lambda m: f"\\x{ord(m[0]):02x}", path)
    return re.sub(r"[\udc80-\udcff]", lambda m: f"\\x{ord(m[0]) - 0xdc00:02x}", path)


def main() -> int:
    what, base, head = sys.argv[1:]
    specs = [s for s in text(sys.stdin.buffer.read()).replace("\r\n", "\n").split("\n") if s]
    if what == "deleted":
        rows = [one_line(f.old).encode("utf-8", "surrogateescape") for f in files(base, head, specs) if f.status == "D"]
    else:
        rows = [f"{one_line(path)}\t{n}\t".encode("utf-8", "surrogateescape") + ln.replace(b"\0", b"")
                for path, n, ln in lines(base, head, specs)]
    sys.stdout.buffer.write(b"".join(r + b"\n" for r in rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
