"""check-weakened's assertion count: each test file's assertions at BASE against the same file's at HEAD.

    check_weakened_asserts.py BASE HEAD

check-weakened runs it, in the repository, with these environment variables:
  CW_TESTS     the pathspecs of the test files, one per line
  CW_ASSERT    tests.assert_pattern, read by grep -E as the rest of check-weakened reads it
  CW_REMOVED   JSON: the deleted files a Test-removed trailer excuses
  CW_KEPT      JSON: {kept file: [[successor, reason], ...]}, the trailers that name a file still at HEAD

It prints one line per file that lost more assertions than it gained, "<path>: -<lost> +<gained>". The contents are
compared, not a diff: no git setting or .gitattributes line can hide a file, and moving, re-indenting or converting
the line endings of a line changes nothing. A line that is only a comment is no assertion, so commenting one out loses
it.

An assertion a file lost is made up for by another file only when that file gained the very same line, is in the same
language, and gained more than it lost; each gained line makes up for one loss, and the deleted files a trailer excuses
take theirs first. Any other replacement is named by a trailer. For a file still there it counts when the successor is
another file whose own count went up, and the line then ends with "(weakened: replaced by ...)".

Exit 0, or 2 when grep can't read the pattern or git fails. Python 3.11+, standard library only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import Counter

PLAIN = re.compile(r"[A-Za-z0-9._/+@-]+")
# A whole-line comment: # (not Rust's #[...] and #![...]), //, /* and the * lines inside one.
COMMENT = re.compile(rb"#(?!!?\[)|//|/\*|\*(\s|$)")
FAMILY = {x: "js" for x in ("js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts")} | {"pyi": "py", "pyw": "py"}


def language(path: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    return FAMILY.get(ext, ext)


def git(*args: str, data: bytes | None = None) -> bytes:
    p = subprocess.run(["git", *args], input=data, capture_output=True)
    if p.returncode:
        sys.exit("check-weakened: git " + args[0] + " failed: " + p.stderr.decode("utf-8", "replace").strip())
    return p.stdout


def changed(base: str, head: str, specs: list[str], removed: set[str]) -> list[tuple[str, str, str]]:
    """Each changed test file as (path to report, its blob at base, its blob at head), "" where it has none. A renamed
    file is one file, unless a trailer names its old path or its language changed: then it is one gone and one new."""
    fields = git("diff", "--raw", "-z", "-M", "--no-abbrev", "--no-ext-diff", base, head, "--", *specs) \
        .decode("utf-8", "surrogateescape").split("\0")
    out, i = [], 0
    while i < len(fields) and fields[i].startswith(":"):
        old_mode, new_mode, old, new, status = fields[i][1:].split(" ")
        path = fields[i + 1]
        old = "" if old_mode in ("000000", "160000") else old  # nothing there, or a submodule
        new = "" if new_mode in ("000000", "160000") else new
        if status[0] in "RC":
            to = fields[i + 2]
            i += 3
            if status[0] == "R" and path not in removed and language(path) == language(to):
                out.append((to, old, new))
            else:
                out += [(path, old, "")] if status[0] == "R" else []
                out.append((to, "", new))
        else:
            i += 2
            out.append((path, old, new))
    return out


def blobs(shas: set[str]) -> dict[str, bytes]:
    raw = git("cat-file", "--batch", data="".join(s + "\n" for s in sorted(shas)).encode()) if shas else b""
    out, at = {}, 0
    while at < len(raw):
        end = raw.index(b"\n", at)
        head = raw[at:end].split(b" ")
        if len(head) != 3 or head[1] != b"blob":
            sys.exit("check-weakened: git can't read " + raw[at:end].decode("utf-8", "replace"))
        size = int(head[2])
        out[head[0].decode()] = raw[end + 1:end + 1 + size]
        at = end + 1 + size + 1
    return out


def lines_of(text: bytes) -> tuple[Counter, dict[bytes, bytes]]:
    """How often each line comes, by its text without the space around it, and one full line for each."""
    count: Counter = Counter()
    full: dict[bytes, bytes] = {}
    for ln in text.split(b"\n"):
        key = ln.strip()
        if key and not COMMENT.match(key):
            count[key] += 1
            full.setdefault(key, ln.rstrip(b"\r"))
    return count, full


def matching(lines: list[bytes], pattern: str) -> set[int]:
    """Which of `lines` the pattern matches. It goes through the environment: as an argument from a Windows Python, Git
    Bash strips its backslashes."""
    if not lines:
        return set()
    p = subprocess.run(["sh", "-c", 'grep -anE -e "$CW_ASSERT"'], input=b"\n".join(lines) + b"\n",
                       env={**os.environ, "CW_ASSERT": pattern}, capture_output=True)
    if p.returncode not in (0, 1):
        print(f"check-weakened: grep -E can't read tests.assert_pattern: {pattern}", file=sys.stderr)
        sys.exit(2)
    return {int(x.split(b":", 1)[0]) - 1 for x in p.stdout.split(b"\n") if x}


def shown(path: str) -> str:
    """A path as the report prints it. One that isn't plain is quoted, and can't hold "weakened:": in a hit's line that
    reads as its reason."""
    return path if PLAIN.fullmatch(path) else json.dumps(path).replace(":", "\\u003a")


def main() -> int:
    base, head = sys.argv[1:3]
    specs = [x for x in os.environ["CW_TESTS"].split("\n") if x]
    removed = set(json.loads(os.environ["CW_REMOVED"]))
    kept = json.loads(os.environ["CW_KEPT"])
    files = changed(base, head, specs, removed)
    text = blobs({s for _, old, new in files for s in (old, new) if s})
    lost: list[Counter] = []
    gained: list[Counter] = []
    where: dict[bytes, int] = {}  # each changed line, asked of grep once
    ask: list[bytes] = []
    for _, old, new in files:
        (was, full_was), (now, full_now) = lines_of(text.get(old, b"")), lines_of(text.get(new, b""))
        lost.append(was - now)
        gained.append(now - was)
        for key in (*lost[-1], *gained[-1]):
            if key not in where:
                where[key] = len(ask)
                ask.append(full_was.get(key) or full_now[key])
    is_assert = matching(ask, os.environ["CW_ASSERT"])
    keep = lambda c: Counter({k: n for k, n in c.items() if where[k] in is_assert})  # noqa: E731
    lost, gained = [keep(c) for c in lost], [keep(c) for c in gained]
    net = [g.total() - x.total() for g, x in zip(gained, lost)]
    spare = [max(0, n) for n in net]  # how many of its gained lines a file can give to others
    moved = [0] * len(files)
    # The files a trailer excuses first: what replaced theirs can't make up for a loss elsewhere too.
    for i in sorted((i for i, n in enumerate(net) if n < 0), key=lambda i: files[i][0] not in removed):
        for key, n in lost[i].items():
            for j in range(len(files)):
                if spare[j] and gained[j][key] and language(files[j][0]) == language(files[i][0]):
                    take = min(n, gained[j][key], spare[j], -net[i] - moved[i])
                    gained[j][key] -= take
                    spare[j] -= take
                    moved[i] += take
                    n -= take
    up = {path: n for (path, _, _), n in zip(files, net) if n > 0}
    hits = []
    for i, (path, _, _) in enumerate(files):
        if path in removed or net[i] + moved[i] >= 0:
            continue
        minus = lost[i].total()
        hit = f"{shown(path)}: -{minus} +{minus + net[i] + moved[i]}"
        named = next(((s, why) for s, why in kept.get(path, []) if s != path and s in up), None)
        hits.append(hit + (f"   (weakened: replaced by {named[0]} (+{up[named[0]]}): {named[1]})" if named else ""))
    sys.stdout.buffer.write("".join(h + "\n" for h in hits).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
