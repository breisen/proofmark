"""check-weakened's assertion count: each test file's assertions at BASE against the same file's at HEAD.

    check_weakened_asserts.py BASE HEAD < job.json

check-weakened runs it, in the repository. The job is a JSON object:
  tests    the pathspecs of the test files
  files    tests.files, the regex of the tests the runner collects ("" when not set)
  assert   tests.assert_pattern, read by grep -E as the rest of check-weakened reads it
  removed  the deleted files a Test-removed trailer excuses
  kept     {file still there: [[successor, reason], ...]}, from the trailers that name one

It prints one line per file that lost more assertions than it gained, "<path>: -<lost> +<gained>".

The files' contents are compared, not a diff: no git setting or .gitattributes line can hide a file. An assertion is
the statement that starts on a line the pattern matches, up to where its brackets close, without regard to the space
around its lines. Only code counts: a comment is no assertion, so commenting one out loses it, and in Python and Rust
neither is what a string holds. (In other languages only whole-line comments are known.) Rust's doc tests, in /// and
//! comments, run, but apart from the code: they are counted on their own.

An assertion a file lost is made up for by another file only when that file gained the very same one, is in the same
language, is collected by the runner if the first one was (or named by a test that is), and gained more than it lost.
Each does so once, and the deleted files a trailer excuses take theirs first. Any other replacement is named by a
trailer. For a file still there it counts when the successor gained an assertion in the range, and the line then ends
with "(weakened: replaced by ...)".

Exit 0, or 2 when grep can't read the pattern or git fails. Python 3.11+, standard library only.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tokenize
from collections import Counter
from dataclasses import dataclass

PLAIN = re.compile(r"[A-Za-z0-9._/+@-]+")
FAMILY = {x: "js" for x in ("js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts")} | {"pyi": "py", "pyw": "py"}
# How a line that is only a comment starts: by language, else "#", "//" and "/*".
SLASHES = r"//|/\*(?!.*\*/\s*\S)|\*(\s|$)"
COMMENT = {**dict.fromkeys(("js", "c", "h", "cc", "cpp", "hpp", "cs", "java", "kt", "swift", "go", "scala", "dart"), SLASHES),
           "php": SLASHES + r"|#(?!\[)", **dict.fromkeys(("lua", "sql", "hs"), "--")}
OTHER_COMMENT = SLASHES + "|#"
# What Rust code can hold that isn't code: comments, raw strings, strings, characters (not lifetimes).
RUST = re.compile(r"""//[^\n]*|/\*|(?<!\w)(?:b|c)?r(#*)".*?"\1|"(?:\\.|[^"\\])*"|'(?:\\[^\n']+|\\'|[^\\'\n])'""", re.S)
STATEMENT_LINES = 60  # an assertion whose brackets don't close by then is read this far


def fail(message: str) -> None:
    print("check-weakened: " + message, file=sys.stderr)
    sys.exit(2)


def language(path: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    return FAMILY.get(ext, ext)


def git(*args: str, data: bytes | None = None, fine: tuple[int, ...] = (0,)) -> bytes:
    p = subprocess.run(["git", *args], input=data, capture_output=True)
    if p.returncode not in fine:
        fail("git " + args[0] + " failed: " + p.stderr.decode("utf-8", "replace").strip())
    return p.stdout


def changed(base: str, head: str, job: dict) -> list[tuple[str, str, str]]:
    """Each changed test file as (path to report, its blob at base, its blob at head), "" where it has none. A renamed
    file is one file, unless a trailer names its old path, its language changed, or the runner no longer collects it:
    then it is one gone and one new."""
    fields = git("diff", "--raw", "-z", "-M", "--no-abbrev", "--no-ext-diff", base, head, "--", *job["tests"]) \
        .decode("utf-8", "surrogateescape").split("\0")
    removed, collected = set(job["removed"]), collects(job)
    out, i = [], 0
    while i < len(fields) and fields[i].startswith(":"):
        old_mode, new_mode, old, new, status = fields[i][1:].split(" ")
        path = fields[i + 1]
        old = "" if old_mode in ("000000", "160000") else old  # nothing there, or a submodule
        new = "" if new_mode in ("000000", "160000") else new
        if status[0] == "R":
            to = fields[i + 2]
            i += 3
            if path not in removed and language(path) == language(to) and \
                    collected(path) <= collected(to):
                out.append((to, old, new))
            else:
                out += [(path, old, ""), (to, "", new)]
        else:
            i += 2
            out.append((path, old, new))
    return out


def collects(job: dict):
    rx = re.compile(job["files"]) if job["files"] else None
    return lambda path: bool(rx and rx.search(path))


def blobs(shas: set[str]) -> dict[str, bytes]:
    raw = git("cat-file", "--batch", data="".join(s + "\n" for s in sorted(shas)).encode()) if shas else b""
    out, at = {}, 0
    while at < len(raw):
        end = raw.index(b"\n", at)
        head = raw[at:end].split(b" ")
        if len(head) != 3 or head[1] != b"blob":
            fail("git can't read " + raw[at:end].decode("utf-8", "replace"))
        size = int(head[2])
        out[head[0].decode()] = raw[end + 1:end + 1 + size]
        at = end + 1 + size + 1
    return out


def decoded(raw: bytes) -> str:
    """A file's text, its lines ended by \\n alone."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", "replace")
    else:
        text = raw.decode("utf-8", "surrogateescape").removeprefix("\ufeff")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def blanked(text: str, spans: list[tuple[int, int]]) -> str:
    """text with everything in the spans but line ends and quotes turned into spaces."""
    out, at = [], 0
    for a, b in spans:
        out += [text[at:a], re.sub(r"[^\n\"']", " ", text[a:b])]
        at = b
    return "".join(out) + text[at:]


def python_code(text: str) -> str | None:
    """Python with its comments and strings blanked, or None when this Python can't read it."""
    starts = [0]
    for ln in text.split("\n"):
        starts.append(starts[-1] + len(ln) + 1)
    skip = {tokenize.COMMENT, tokenize.STRING} | {getattr(tokenize, n) for n in ("FSTRING_MIDDLE", "TSTRING_MIDDLE")
                                                 if hasattr(tokenize, n)}
    spans = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text, newline="\n").readline):
            if tok.type in skip:
                spans.append((starts[tok.start[0] - 1] + tok.start[1], starts[tok.end[0] - 1] + tok.end[1]))
    except (tokenize.TokenError, SyntaxError, ValueError, IndexError):
        return None
    return blanked(text, spans)


def rust_code(text: str) -> tuple[str, str]:
    """Rust with its comments and strings blanked, and its doc comments with everything else blanked."""
    spans, docs, at = [], [], 0
    while m := RUST.search(text, at):
        a, at = m.span()
        if m[0] == "/*":  # they nest
            depth = 1
            for x in re.finditer(r"/\*|\*/", text[at:]):
                depth += 1 if x[0] == "/*" else -1
                if not depth:
                    at += x.end()
                    break
            else:
                at = len(text)
        elif re.match(r"//(/(?!/)|!)", m[0]):
            docs.append((a + 3, at))
        spans.append((a, at))
    rest, last = [], 0
    for a, b in docs:
        rest.append((last, a))
        last = b
    return blanked(text, spans), blanked(text, [*rest, (last, len(text))]) if docs else ""


def codes(path: str, was: str, now: str) -> list[tuple[str, str, str]]:
    """What of a file's text is code, as (kind, at base, at head)."""
    lang = language(path)
    if lang == "rs":
        (a, doc_a), (b, doc_b) = rust_code(was), rust_code(now)
        return [("", a, b), (" (doc tests)", doc_a, doc_b)]
    if lang == "py":
        a, b = python_code(was), python_code(now)
        if a is not None and b is not None:
            return [("", a, b)]
    rx = re.compile(r"[ \t]*(?:" + ("#" if lang == "py" else COMMENT.get(lang, OTHER_COMMENT)) + ")")
    drop = lambda text: "\n".join("" if rx.match(ln) else ln for ln in text.split("\n"))  # noqa: E731
    return [("", drop(was), drop(now))]


def matching(lines: set[str], pattern: str) -> set[str]:
    """The lines the pattern matches. It goes through the environment: as an argument from a Windows Python, Git Bash
    strips its backslashes."""
    ask = sorted(x for x in lines if x.strip())
    if not ask:
        return set()
    p = subprocess.run(["sh", "-c", 'grep -anE -e "$CW_ASSERT"'], env={**os.environ, "CW_ASSERT": pattern},
                       input="".join(x + "\n" for x in ask).encode("utf-8", "surrogateescape"), capture_output=True)
    if p.returncode not in (0, 1):
        fail(f"grep -E can't read tests.assert_pattern: {pattern}")
    return {ask[int(x.split(b":", 1)[0]) - 1] for x in p.stdout.split(b"\n") if x}


def assertions(text: str, code: str, hits: set[str]) -> Counter:
    """The assertions of a file, each by its whole statement's text, and how often each comes."""
    out: Counter = Counter()
    full, lines = text.split("\n"), code.split("\n")
    for i, ln in enumerate(lines):
        if ln not in hits:
            continue
        depth, end = 0, i
        for end in range(i, min(i + STATEMENT_LINES, len(lines))):
            depth += sum(lines[end].count(c) for c in "([{") - sum(lines[end].count(c) for c in ")]}")
            if depth <= 0:
                break
        out[" ".join(x.strip() for x in full[i:end + 1])] += 1
    return out


@dataclass
class File:
    path: str
    kind: str
    lost: Counter
    gained: Counter
    moved: int = 0

    def __post_init__(self) -> None:
        self.plus, self.minus = self.gained.total(), self.lost.total()
        self.net = self.plus - self.minus
        self.spare = max(0, self.net)  # how many of the assertions it gained can stand for another file's


def named_by_a_test(path: str, head: str, collected) -> bool:
    """Does a test the runner collects name this file (a helper it imports), by its name without the ending?"""
    parts = path.rsplit("/", 2)
    stem = parts[-1].split(".")[0]
    if stem in ("mod", "index", "__init__") and len(parts) > 1:
        stem = parts[-2]
    out = git("grep", "-l", "-z", "-w", "-F", "-e", stem, head, "--", fine=(0, 1)).decode("utf-8", "surrogateescape")
    return any(collected(x.partition(":")[2]) for x in out.split("\0") if x)


def shown(path: str) -> str:
    """A path as the report prints it. One that isn't plain is quoted, and can't hold "weakened:": in a hit's line that
    reads as its reason."""
    return path if PLAIN.fullmatch(path) else json.dumps(path).replace(":", "\\u003a")


def main() -> int:
    base, head = sys.argv[1:3]
    job = json.loads(sys.stdin.buffer.read())
    removed, collected = set(job["removed"]), collects(job)
    pairs = changed(base, head, job)
    raw = blobs({s for _, old, new in pairs for s in (old, new) if s})
    parts = []
    for path, old, new in pairs:
        was, now = decoded(raw.get(old, b"")), decoded(raw.get(new, b""))
        parts += [(path, kind, was, now, a, b) for kind, a, b in codes(path, was, now)]
    hits = matching({ln for *_, a, b in parts for code in (a, b) for ln in code.split("\n")}, job["assert"])
    files = []
    for path, kind, was, now, a, b in parts:
        before, after = assertions(was, a, hits), assertions(now, b, hits)
        files.append(File(path, kind, before - after, after - before))
    can_take: dict[str, bool] = {}

    def stands_for(to: File, gone: File) -> bool:
        if to.kind != gone.kind or language(to.path) != language(gone.path):
            return False
        if not collected(gone.path) or collected(to.path):
            return True
        if to.path not in can_take:
            can_take[to.path] = named_by_a_test(to.path, head, collected)
        return can_take[to.path]

    where: dict[str, list[File]] = {}  # an assertion -> the files that gained it and can spare it
    for f in files:
        if f.spare:
            for text in f.gained:
                where.setdefault(text, []).append(f)
    # The files a trailer excuses first: what replaced theirs can't make up for a loss elsewhere too.
    for f in sorted((f for f in files if f.net < 0), key=lambda f: f.path not in removed):
        for text, n in f.lost.items():
            for to in where.get(text, []):
                take = min(n, to.gained[text], to.spare, -f.net - f.moved)
                if take > 0 and stands_for(to, f):
                    to.gained[text] -= take
                    to.spare -= take
                    f.moved += take
                    n -= take
    gains: Counter = Counter()
    for f in files:
        gains[f.path] += f.plus
    out = []
    for f in files:
        if f.path in removed or f.net + f.moved >= 0:
            continue
        hit = f"{shown(f.path)}{f.kind}: -{f.minus} +{f.plus + f.moved}"
        for successor, why in job["kept"].get(f.path, []):
            if gains[successor]:
                hit += f"   (weakened: replaced by {shown(successor)} (+{gains[successor]}): {why})"
                break
        out.append(hit + "\n")
    sys.stdout.buffer.write("".join(out).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
