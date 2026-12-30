"""The checks the proofmark workflow can do without judgment, as plain functions.

Each function here is registered as an MCP tool by server.py. They are plain so tests can call them directly. The
`repo` argument is a checkout or worktree of the project; when it is None, $PROOFMARK_REPO is used. The project's
.proofmark.toml configures the tools: it is read on every call, from that call's repository (cached by path and
modification time), because one server serves many projects. Without the file the generic defaults apply, and the
result says so under "config". Every function returns a JSON-friendly dict and raises ToolError for a wrong input, so
the client sees the reason rather than a traceback.

Nothing here writes to the repository's files, except check_coverage with update=True, which raises the committed
coverage baseline (coverage.baseline_file) and nothing else; check_coverage runs the project's coverage command in the
checkout, so whatever that command writes (a .coverage file, a coverage/ folder) is the project's own doing.
revert_proof and test_first work in temporary worktrees, and the metrics tools write only the metrics log.
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import hashlib
import json
import math
import os
import posixpath
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import config as rc
from .params import Base, Head, Repo, TestCommand, Timeout

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN_ROOT / "skills" / "gates" / "scripts"
CLASSES = rc.CLASS_IDS  # every self-check class id; a project enables some of them (selfcheck.classes)
STATUSES = ("done", "partly done", "blocked")
OUTCOMES = ("pass", "fail", "not run", "blocked")
HEDGES = re.compile(r"\b(should|probably|looks fine|seems to|seems like|presumably|likely)\b", re.I)
SHA = re.compile(r"\b[0-9a-f]{7,40}\b")

# Which self-check classes a changed path brings in, when the project's selfcheck.paths doesn't say. FAIL (any code
# file), A11Y and DESIGN (ui.paths), DOC (docs.paths) and TEST (any code file) are worked out from other settings.
CLASS_PATHS = {
    "ACC": re.compile(r"auth|login|logout|session|permission|access|role|admin|route|middleware", re.I),
    "ENC": re.compile(r"crypt|secret|vault|password|credential|logg", re.I),
    "IN": re.compile(r"import|upload|pars|reader|input|form|webhook|normali[sz]", re.I),
    "OUT": re.compile(r"csv|pdf|export|render|template|report", re.I),
    "NET": re.compile(r"http|client|network|fetch|socket|webhook", re.I),
    "CFG": re.compile(r"settings|config|\.env\b", re.I),
    "DATA": re.compile(r"delete|undo|backup|export|migrat|job|queue|schema|models?[/._]", re.I),
}
# Which classes an added line in a code file brings in, when the project's selfcheck.lines doesn't say.
CLASS_LINES = {
    "ACC": re.compile(r"@(app|router|api|bp|blueprint)\.\w+\(|login_required|permission|authori[sz]|token|secret", re.I),
    "ENC": re.compile(r"encrypt|decrypt|hashlib|log(ger|ging)?\.(info|warning|error|debug)|CREATE TABLE|ADD COLUMN", re.I),
    "IN": re.compile(r"request\.(files|form|json)|UploadFile|json\.loads|zipfile|csv\.reader|xml|parse", re.I),
    "OUT": re.compile(r"Content-Disposition|HTMLResponse|csv\.writer|innerHTML|textContent|filename|render_template",
                      re.I),
    "NET": re.compile(r"httpx|requests\.|urllib|socket\.|aiohttp|fetch\(|axios", re.I),
    "CFG": re.compile(r"getenv|environ|settings\.|config\.|\.env\b", re.I),
    "FAIL": re.compile(r"\bexcept\b|\bcatch\b|\bor \w+\(\)|\bor \[\]|\bor \{\}|\bor None\b|^\s*pass$", re.I),
    "DATA": re.compile(r"delete|unlink|rmtree|DROP |remove\(|undo|thread|background", re.I),
}
NA_REASONS = {
    "ACC": "no access-control path or line changed", "ENC": "no stored-secret, encryption or logging change",
    "IN": "no untrusted input path changed", "OUT": "no output path changed", "NET": "no outside request added",
    "CFG": "no settings code changed", "FAIL": "no code changed", "DATA": "no delete, undo, export or job code",
    "A11Y": "no UI file changed", "DESIGN": "no UI file changed", "DOC": "no docs or help text changed",
    "TEST": "only docs or tests changed",
}
PROPERTY_TEST = re.compile(r"hypothesis|@given|for .* in .*(cases|samples|inputs)|random|roundtrip|round_trip|twice|never_raises|"
                           r"malformed|fuzz|proptest|prop_assert|quickcheck", re.I)

# The lines check-weakened prints above each group of hits, each after a blank line or at the top. Compared whole: a hit
# starts with a path or a setting anyone may name, so one could begin like a heading and hide what follows it.
SKIPPED_HEADING = "Python files the AST checks could not scan (a notice, not a hit; check them by hand):"
COVERAGE_HEADING = "Coverage ratchet loosened (baseline lowered, moved or deleted, or its settings changed):"
TEST_LOSS_HEADINGS = ("Test files deleted:", "More assertions removed than added in a test file (a loosened or dropped "
                      "check?):")
HEADINGS = {SKIPPED_HEADING, COVERAGE_HEADING, *TEST_LOSS_HEADINGS,
            "Skips or suppressions added:", "CI commands whose failure is ignored (|| true):",
            "Broad excepts added in source paths (each must refuse, or say why carrying on is safe):",
            "CI lines removed (check each still runs somewhere):",
            "Python AST checks (tautological assertions, early test returns, mocking modified code, swallowed excepts):"}
MAX_OUTPUT = 4000  # what a tool shows of a script's output; what it parses is always the whole text
EXCUSED_LISTED = 50  # check_weakened lists this many excused hits and counts the rest; it lists every unexcused one


def _tail(s: str, n: int = MAX_OUTPUT) -> str:
    return s if len(s) <= n else "…" + s[-n:]


RECEIPTS_DIR_ENV = "PROOFMARK_RECEIPTS_DIR"


def metrics_log_path() -> str:
    return os.path.expanduser(os.environ.get("PROOFMARK_METRICS_LOG", "~/.claude/proofmark-metrics.jsonl"))


def receipts_dir() -> Path:
    raw = os.environ.get(RECEIPTS_DIR_ENV, "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".cache" / "proofmark" / "receipts"


def _repo_common_dir(repo: Path) -> str:
    raw = git(repo, "rev-parse", "--git-common-dir").strip()
    p = Path(raw)
    return os.path.realpath(p if p.is_absolute() else repo / p)


def receipt_path(repo: Path, head_sha: str) -> Path:
    common = _repo_common_dir(repo)
    key = hashlib.sha256(os.path.normcase(common).encode("utf-8")).hexdigest()[:16]
    return receipts_dir() / key / f"{head_sha}.json"


KEEP_HOURS = 24  # how old a run verify may take over: packages, tools and services change, and no receipt says so


def _range_print(repo: Path, b: str, h: str) -> str:
    """What verify can read of the commits b..h, as a hash: the tree each starts from, and every commit's tree, whole
    message and parents, a parent in the range by its place and one outside it by its tree. Two ranges with the same
    one differ only in commit ids, names and dates, and in what came before the base."""
    # NUL is the one character a message can't hold, so no message can pass for another field or commit.
    fields = git(repo, "log", "-z", "--no-show-signature", "--reverse", "--topo-order", "--encoding=UTF-8",
                 "--format=%H%x00%T%x00%P%x00%B", f"{b}..{h}", "--").split("\0")
    rows = [fields[i:i + 4] for i in range(0, len(fields) - 3, 4)]
    place = {sha: i for i, (sha, *_) in enumerate(rows)}
    seen = [_tree(repo, b)] + [[own, message, [place[p] if p in place else _tree(repo, p) for p in parents.split()]]
                        for _, own, parents, message in rows]
    return hashlib.sha256(json.dumps(seen).encode("utf-8")).hexdigest()


def _runs_print(commands: list[str], timeout: int) -> str:
    """What was run, as a hash: the commands as this machine runs them, their timeout, where they find their programs
    (PATH, the test Python), and proofmark's version."""
    return hashlib.sha256(json.dumps([[with_test_python(c) for c in commands], timeout, test_python(),
                                      os.environ.get("PATH"), manifests()["plugin"].get("version")]
                                     ).encode("utf-8")).hexdigest()


def _tree(repo: Path, commit: str) -> str:
    return git(repo, "rev-parse", f"{commit}^{{tree}}").strip()


def _pass_to_keep(repo: Path, head_sha: str, range_print: str, runs_print: str, kind: str,
                  fix_commits: list[str] | None) -> dict[str, Any] | None:
    """An earlier pass of the same change on another base commit whose runs stand for this one's: the newest, whose
    tests ran in the last KEEP_HOURS and all passed the first time. None for a commit with its own receipt: asked again,
    its tests run."""
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=KEEP_HOURS)).isoformat()
    try:
        if receipt_path(repo, head_sha).exists():
            return None
        return next((x for x in reversed(_receipts(repo))
                     if x.get("range") == range_print and x.get("runs") == runs_print and not x.get("rerun_alone")
                     and str(x.get("ran_at") or "") >= since
                     and (kind == "other" or (x.get("kind") == kind and x.get("whole") and not fix_commits))), None)
    except OSError:  # no receipt can be read, or written
        return None


def _receipts(repo: Path) -> list[dict[str, Any]]:
    """Every readable passing receipt of this repository, oldest first."""
    out = []
    for f in receipt_path(repo, "x").parent.glob("*.json"):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("status") == "pass" and rec.get("head_sha") == f.stem:
            out.append(rec)
    return sorted(out, key=lambda x: str(x.get("ts")))


def _write_verify_receipt(repo: Path, head_sha: str, base_sha: str, kind: str, **more: Any) -> Path | None:
    """Record a passing verify receipt outside the repository, keyed by repo common dir and HEAD sha."""
    try:
        common = _repo_common_dir(repo)
        dest = receipt_path(repo, head_sha)
        dest.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "base": base_sha,
            "head_sha": head_sha,
            "kind": kind,
            "repo_common_dir": common,
            "status": "pass",
            "ts": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
            **more,
        }
        fd, tmp = tempfile.mkstemp(prefix=f".receipt-{head_sha[:9]}-", dir=dest.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(rec, sort_keys=True) + "\n")
            os.replace(tmp, dest)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return dest
    except OSError:
        return None


def _remove_verify_receipt(repo: Path, head_sha: str, range_print: str) -> None:
    """A failing verify withdraws an earlier pass for the same commit, for the same change on another base, and for any
    head with the same files: the base and the messages are the caller's to choose, so a pass left standing could be
    taken over for the commit that failed."""
    try:
        receipt_path(repo, head_sha).unlink(missing_ok=True)
        tree = _tree(repo, head_sha)
        for rec in _receipts(repo):
            if rec.get("range") == range_print or rec.get("tree") == tree:
                receipt_path(repo, rec["head_sha"]).unlink(missing_ok=True)
    except (OSError, ToolError):
        pass


def shortened(text: str, most: int = 300, keep: str = "") -> str:
    """For an answer to an agent: a long text without its middle, saying so; from `keep` on where it holds that, instead of
    its end. Never for what a person approves."""
    if len(text) <= most:
        return text
    end = most // 3
    at = text.rfind(keep) if keep else -1
    if at < most - end or at > len(text) - end:
        tail = text[-end:]
    else:
        tail = text[max(at - 5, 0):][:end]
    return f"{text[:most - end]} … {tail} ({len(text):,} characters)"


def resolve_repo(repo: str | None) -> Path:
    """The checkout a tool works in: the argument, else (only when it is omitted) $PROOFMARK_REPO. Must be inside a
    git work tree. An empty `repo` is refused: it is a caller's mistake, never a request for the default."""
    if repo is not None and (not isinstance(repo, str) or not repo.strip()):
        raise ToolError("repo is empty: pass a checkout or worktree of the project, or leave repo out to use "
                        "PROOFMARK_REPO")
    raw = repo if repo is not None else os.environ.get("PROOFMARK_REPO")
    if not raw:
        raise ToolError("no repository: pass `repo` (a checkout or worktree of the project) or set PROOFMARK_REPO")
    p = Path(os.path.expanduser(raw))
    try:
        there = p.is_dir()
    except (OSError, ValueError):  # too long for the system, or a zero byte
        there = False
    if not there:
        raise ToolError(f"repo isn't a directory: {shortened(raw)}")
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=p, capture_output=True, text=True)
    if r.returncode:
        raise ToolError(f"{raw} isn't inside a git work tree: {r.stderr.strip()}")
    return Path(r.stdout.strip())


def _optional_repo(repo: str | None) -> Path | None:
    """The repository for a tool that also works without one (the metrics tools): None when neither `repo` nor
    $PROOFMARK_REPO names one."""
    if repo is None and not os.environ.get("PROOFMARK_REPO"):
        return None
    return resolve_repo(repo)


def _cfg(r: Path) -> rc.Config:
    """The project's settings for repository r: read per call (cached by path and content), never once at startup."""
    return rc.load(r)


def _noted(out: dict[str, Any], cfg: rc.Config | None) -> dict[str, Any]:
    """Add a "config" note to a tool's result when no .proofmark.toml was found, and "config_problems" when it has
    some (each bad key kept its default)."""
    if cfg is None:
        out["config"] = "no repository given; using the default settings"
        return out
    if cfg.notes:
        out["config"] = "; ".join(cfg.notes)
    if cfg.problems:
        out["config_problems"] = list(cfg.problems)
    return out


def _regex(pattern: str, what: str) -> re.Pattern:
    try:
        return re.compile(pattern)
    except re.error as e:  # the config module checks its regexes; this is for one built from a glob
        raise ToolError(f"{what} isn't a valid regex ({e}): {pattern!r}")


def _glob_rx(glob: str) -> re.Pattern:
    """A repo-relative path glob as a regex: ** spans folders, * and ? stay inside one."""
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return _regex(f"^{out}$", f"glob {glob!r}")


def _in_paths(p: str, entries: list[str]) -> bool:
    """Is repo-relative path p one of entries, read as git reads a pathspec (check-weakened hands the same entries to
    git): an entry with no glob character (* ? [) is that path or a folder p sits in, with or without a trailing /
    ("app" and "app/" both cover app/x.py); any other entry is a glob p matches (a glob with no / also matches the file
    name in any folder, so *.md covers docs/x.md)."""
    for e in entries:
        if e.startswith("./"):
            e = e[2:]
        if not e.strip("/"):
            continue
        if not any(c in e for c in "*?["):
            e = e.rstrip("/")
            if p == e or p.startswith(e + "/"):
                return True
        elif _glob_rx(e).match(p) or ("/" not in e and _glob_rx(e).match(p.rsplit("/", 1)[-1])):
            return True
    return False


def _is_test(cfg: rc.Config, p: str) -> bool:
    """A test file: under tests.dirs, or a runnable test by tests.files."""
    rx = cfg.regex("tests.files")
    return _in_paths(p, cfg.get("tests.dirs")) or bool(rx and rx.search(p))


def _is_doc(cfg: rc.Config, p: str) -> bool:
    return _in_paths(p, cfg.get("docs.paths"))


def _is_code(cfg: rc.Config, p: str) -> bool:
    """Source code: code.paths when the project sets it, else every path that isn't a test (tests.dirs or tests.files)
    or under docs.paths (the same rule check-weakened uses). "." in code.paths is the whole repository, tests and docs
    aside. The project's .proofmark.toml is settings, never code."""
    if p == rc.FILENAME:
        return False
    paths = cfg.get("code.paths")
    if paths and "." not in paths and "./" not in paths:
        return _in_paths(p, paths)
    return not (_is_test(cfg, p) or _is_doc(cfg, p))


def git(repo: Path, *args: str, check: bool = True) -> str:
    # core.quotePath off: paths with non-ASCII characters come back as they are, not C-quoted.
    r = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=repo, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise ToolError(f"git {' '.join(args)} failed in {repo}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def _commit(repo: Path, ref: str) -> str:
    """The commit a caller's ref names. The tools resolve a caller's ref here before git sees it (the scripts that
    run_script starts check their own): a ref starting with "-" would be read as an option (`--output=<file>` writes
    a file), so it is refused."""
    if not isinstance(ref, str) or not ref or ref.startswith("-") or "\0" in ref or len(ref) > 1000:
        raise ToolError(f"not a git ref: {shortened(repr(ref))}")
    r = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=repo, capture_output=True, text=True)
    if r.returncode:
        raise ToolError(f"no such commit in {repo}: {ref}")
    return r.stdout.strip()


def _sh() -> str:
    sh = shutil.which("sh")
    if not sh:
        raise ToolError("no `sh` on PATH; the plugin's scripts are POSIX shell (on Windows, Git for Windows provides one)")
    return sh


TEST_PYTHON_ENV = "PROOFMARK_TEST_PYTHON"
# with_test_python's pieces. A shell word: quoted parts and plain characters, up to a space or an operator.
_WORD = r"""(?:"(?:[^"\\]|\\.)*"|'[^']*'|[^\s"';|&()])+"""
_ASSIGN = re.compile(r"[A-Za-z_]\w*=(?:" + _WORD + r")?(?=\s)")
# The commands that run the next word as a command, each with the options it takes before it.
_WRAPPER = re.compile(
    r"(?:env(?:\s+-[i0]+|\s+-u\s+\S+|\s+--\S+)*"  # env [-i] [-u NAME]; its NAME=value pairs come next
    r"|timeout(?:\s+(?:-[sk]\s+\S+|-\S+))*\s+\d+(?:\.\d+)?[smhd]?"  # timeout [-s SIG] [-k N] DURATION
    r"|xvfb-run(?:\s+(?:-[nsfepw]\s+" + _WORD + r"|-" + _WORD + r"))*"  # xvfb-run [-a] [-s "args"] …
    r"|nice(?:\s+(?:-n\s+\S+|-\S+))*|nohup|time(?:\s+-p)?|exec(?:\s+-[cl]+|\s+-a\s+\S+)*)(?=\s)")
_PY_CMD = re.compile(r"python3?(?=$|[\s;|&)])")
_SEPARATORS = ";|&(\n"


def test_python() -> str | None:
    """$PROOFMARK_TEST_PYTHON: the interpreter this machine's tests run with (one that has the tests' packages, such as
    Playwright), or None when unset. A path that isn't a file is refused rather than running the wrong Python."""
    raw = os.environ.get(TEST_PYTHON_ENV, "").strip()
    if not raw:
        return None
    p = os.path.abspath(os.path.expanduser(raw))  # absolute (commands run in temporary worktrees), links kept (a venv)
    if os.name == "nt":
        p = p.replace("\\", "/")  # sh (Git Bash) reads C:/x/python.exe as it is; backslashes would need quoting
    if not os.path.isfile(p):
        raise ToolError(f"{TEST_PYTHON_ENV} is {raw}, which isn't a file; set it to the Python the tests run with")
    if shlex.quote(p) != p:
        raise ToolError(f"{TEST_PYTHON_ENV} is {raw}: the shell would need it quoted, which can't be done safely "
                        "inside a quoted command; use a path without spaces or shell characters (a symlink to it)")
    return p


def _command_word(s: str, i: int) -> int:
    """Where the command word starts in the simple command at s[i:]: past spaces, NAME=value assignments and the
    wrappers that run the next word (env, timeout <n>, xvfb-run [options], nice, nohup, time, exec)."""
    while True:
        while i < len(s) and s[i] in " \t":
            i += 1
        m = _ASSIGN.match(s, i) or _WRAPPER.match(s, i)
        if not m:
            return i
        i = m.end()


def with_test_python(command: str) -> str:
    """The command with `python`/`python3` replaced by $PROOFMARK_TEST_PYTHON, when it is set, wherever it is the
    command: at the start, after ; && || | & ( or a newline, past assignments and wrappers (see _command_word). Never
    as an argument (`echo python`, `grep -r python3 src`) or inside quotes."""
    py = test_python()
    if not py:
        return command
    out: list[str] = []
    i, n, at_command = 0, len(command), True
    while i < n:
        if at_command:
            j = _command_word(command, i)
            out.append(command[i:j])
            m = _PY_CMD.match(command, j)
            if m:
                out.append(py)
                j = m.end()
            i, at_command = j, False
            continue
        c = command[i]
        if c in "'\"":  # a quoted string, kept whole: its ; or python is text
            j = i + 1
            while j < n and command[j] != c:
                j += 2 if c == '"' and command[j] == "\\" else 1
            out.append(command[i:j + 1])
            i = j + 1
        elif c == "\\":
            out.append(command[i:i + 2])
            i += 2
        elif c in _SEPARATORS:
            j = i
            while j < n and command[j] in _SEPARATORS:
                j += 1
            out.append(command[i:j])
            i, at_command = j, True
        else:
            out.append(c)
            i += 1
    return "".join(out)


def test_env() -> dict[str, str] | None:
    """The environment test commands run in: with $PROOFMARK_TEST_PYTHON's folder first on PATH, so `python3` inside
    a script finds it too. None (inherit) when it is unset."""
    py = test_python()
    if not py:
        return None
    return {**os.environ, "PATH": os.path.dirname(py) + os.pathsep + os.environ.get("PATH", "")}


def run_script(name: Annotated[str, Field(description="review-package, check-weakened or metrics")],
               args: Annotated[list[str] | None, Field(description="the script's arguments")] = None,
               repo: Repo = None, timeout: Timeout = 300) -> dict[str, Any]:
    """Run one of the plugin's scripts in the repository and return its exit code and output. metrics runs in `repo`,
    so it reads that project's .proofmark.toml and files records under its name; without a repository only
    `report --all-projects` runs, so nothing is filed or reported under the plugin folder's name."""
    res = _run_script(name, args, repo, timeout)
    return {**res, "stdout": _tail(res["stdout"]), "stderr": _tail(res["stderr"])}


def _run_script(name: str, args: list[str] | None, repo: Repo, timeout: int) -> dict[str, Any]:
    """run_script with its whole output, for a caller that parses it (a report's JSON is often longer than the cap)."""
    # The shell scripts run with `sh`; metrics runs with this server's Python.
    args = args or []
    if name not in ("review-package", "check-weakened", "metrics"):
        raise ToolError("name must be review-package, check-weakened or metrics")
    script = SCRIPTS / name
    cmd = [sys.executable, str(script), *args] if name == "metrics" else [_sh(), str(script), *args]
    if name != "metrics":
        cwd = resolve_repo(repo)
        if name == "review-package" and len(args) >= 3:
            _check_review_out(args[2], cwd)  # the same rule as review_package's out
    else:
        cwd = _optional_repo(repo)
        if cwd is None:
            if not (args[:1] == ["report"] and "--all-projects" in args):
                raise ToolError("no repository: pass `repo` (a checkout of the project) or set PROOFMARK_REPO; metrics "
                                "files its records under that project's name")
            cwd = PLUGIN_ROOT
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout,
                           env={**os.environ, "PROOFMARK_PYTHON": sys.executable})
    except subprocess.TimeoutExpired:
        raise ToolError(f"{name} didn't finish in {timeout}s")
    # Not text=True: it makes a line break of a lone "\r", which a hit may quote.
    out, err = (x.decode("utf-8", "replace").replace("\r\n", "\n") for x in (r.stdout, r.stderr))
    return {"script": name, "args": args, "exit": r.returncode, "stdout": out, "stderr": err}


# --------------------------------------------------------------------------------------------------------------- Config

def project_config(repo: Repo = None) -> dict[str, Any]:
    """The project's .proofmark.toml as the tools read it, merged over the defaults: its firm rules (rules.file,
    rules.extra), test commands, which optional features are on, and problems in the file (each bad key keeps its
    default). Read it before building. `notes` name files a setting points to that are missing, and machine settings
    the project needs that this machine lacks: tell the user.
    `trusted` says whether the user approved this exact file; when false, show the user each of `untrusted_commands`
    and run one only with their OK, and give them `trust_command` to trust it."""
    # Also returned: `source` (None when there is no file and the defaults apply), `derived` (values worked out from
    # git), the PROOFMARK_* variables that override a key, and `untrusted_settings`: what trusting approves besides the
    # commands (delegate.enabled, handoff.dir, models.file, coverage.baseline_file).
    r = resolve_repo(repo)
    cfg = _cfg(r)
    out = cfg.summary()
    out["notes"] = list(out.get("notes") or []) + _machine_notes(cfg)
    return out


def _machine_notes(cfg) -> list[str]:
    """Machine settings the project's own settings need but this machine lacks, which otherwise fail quietly."""
    notes = []
    if cfg.get("delegate.enabled") is True and cfg.trusted and "agy_worker" not in os.environ.get("PROOFMARK_OFF", "") \
            and os.environ.get("PROOFMARK_AGY_SKIP_PERMISSIONS") != "1":
        notes.append("delegate.enabled is on, but PROOFMARK_AGY_SKIP_PERMISSIONS isn't 1 on this machine: implementer "
                     "tasks stay on Claude and delegated jobs keep agy's permission prompts (README, Delegation's "
                     "permissions). Only the owner sets it, in Claude Code's settings env.")
    commands = " ".join(str(cfg.get(k) or "") for k in ("tests.run_one", "tests.run_all"))
    if not os.environ.get(TEST_PYTHON_ENV, "").strip() and sys.prefix != sys.base_prefix:
        own = os.path.normcase(os.path.abspath(sys.prefix)) + os.sep
        for name in sorted(set(re.findall(r"\bpython3?\b", commands))):  # a Windows venv has python but no python3
            found = shutil.which(name)
            if found and os.path.normcase(os.path.abspath(found)).startswith(own):
                notes.append(f"the tests' {name} would be {found}, proofmark's own Python, which lacks the project's "
                             f"packages: the owner sets {TEST_PYTHON_ENV} (README, Environment variables) to the one "
                             "the tests run with.")
                break
    return notes


# ---------------------------------------------------------------------------------------------------------------- §6 step 1

def _changed(repo: Path, base: str, head: str, filt: str = "ACMR") -> list[str]:
    """The paths base..head changes, as git stores them (-z: never quoted, a space or newline kept)."""
    return [p for p in git(repo, "diff", "--name-only", "-z", f"--diff-filter={filt}", base, head).split("\0") if p]


_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def _diff_name(raw: str, prefix: str) -> str | None:
    """A file name from a ---/+++ line: None for /dev/null. git ends a name holding a space with a TAB, and C-quotes
    one holding a quote, a backslash or a control character; both are undone, then the a/ or b/ prefix dropped."""
    if raw.endswith("\t"):
        raw = raw[:-1]
    if raw == "/dev/null":
        return None
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        out, i, s = bytearray(), 0, raw[1:-1]
        while i < len(s):
            if s[i] == "\\" and i + 1 < len(s):
                if s[i + 1] in _C_ESCAPES:
                    out.append(_C_ESCAPES[s[i + 1]])
                    i += 2
                    continue
                if s[i + 1:i + 4].isdigit():
                    out.append(int(s[i + 1:i + 4], 8) & 0xFF)
                    i += 4
                    continue
            out += s[i].encode("utf-8")
            i += 1
        raw = out.decode("utf-8", "replace")
    return raw[len(prefix):] if raw.startswith(prefix) else raw


def _diff_lines(repo: Path, base: str, head: str, path: str | None = None) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Added and removed lines per file in base..head (each file's name as _changed gives it). A hunk's lines are read
    as lines, so a removed "-- comment" is never taken for a file header. The names come from the ---/+++ lines, each
    checked against git's own -z list; should one not match, every file is read on its own, under its listed name."""
    # The user's diff settings aside, and any .gitattributes line that keeps a file's lines out of a diff.
    fixed = ["--text", "--no-textconv", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]
    names = set(_changed(repo, base, head, "ACDMRTUXB"))

    def parse(text: str, only: str | None = None) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        added: dict[str, list[str]] = {}
        removed: dict[str, list[str]] = {}
        name, old, in_hunk = None, None, False
        for line in text.split("\n"):
            line = line[:-1] if line.endswith("\r") else line
            if line.startswith("diff --git "):
                name, old, in_hunk = None, None, False
            elif not in_hunk:
                if line.startswith("--- "):
                    old = _diff_name(line[4:], "a/")
                elif line.startswith("+++ "):
                    name = only or _diff_name(line[4:], "b/") or old
                    added.setdefault(name, [])
                    removed.setdefault(name, [])
                elif line.startswith("@@") and name is not None:
                    in_hunk = True
            elif line.startswith("+"):
                added[name].append(line[1:])
            elif line.startswith("-"):
                removed[name].append(line[1:])
        return added, removed

    added, removed = parse(git(repo, "--literal-pathspecs", "diff", "-U0", *fixed, base, head, "--",
                               *([path] if path else [])))
    if set(added) <= names:
        return added, removed
    added, removed = {}, {}
    for p in sorted(names):
        if path is None or p == path:
            a, r = parse(git(repo, "--literal-pathspecs", "diff", "-U0", *fixed, base, head, "--", p), only=p)
            added.update(a)
            removed.update(r)
    return added, removed


def _added_lines(repo: Path, base: str, head: str, path: str | None = None) -> dict[str, list[str]]:
    """Added lines per file in base..head."""
    return _diff_lines(repo, base, head, path)[0]


def _removed_lines(repo: Path, base: str, head: str) -> dict[str, list[str]]:
    """Removed lines per file in base..head."""
    return _diff_lines(repo, base, head)[1]


REVIEW_FILE = re.compile(r"^review-.*\.md$", re.I)


def _under(p: Path, folder: str | Path) -> bool:
    d = os.path.normcase(os.path.realpath(folder))
    try:
        return os.path.commonpath([os.path.normcase(str(p)), d]) == d
    except ValueError:  # another drive
        return False


def _check_review_out(out: str, repo: Path) -> Path:
    """Where review_package may write, resolved (a relative `out` is read from the repository, as the script reads
    it): a .md file under the system temp folder, outside the repository, that doesn't exist yet or is an earlier
    review file (review-*.md). Anything else would let a caller overwrite any file the server can write."""
    raw = os.path.join(str(repo), os.path.expanduser(out))
    p = Path(os.path.realpath(raw))
    if not _under(p, tempfile.gettempdir()):
        raise ToolError(f"out must be under the system temp folder ({tempfile.gettempdir()}): {out}")
    if _under(p, repo):
        raise ToolError(f"out must be outside the repository: {out}")
    if p.suffix.lower() != ".md":
        raise ToolError(f"out must be a .md file: {out}")
    if not p.parent.is_dir():
        raise ToolError(f"out's folder doesn't exist: {p.parent} (create it, or leave out unset for the default)")
    if os.path.lexists(raw) or p.exists():
        if not p.is_file() or not REVIEW_FILE.match(p.name):
            raise ToolError(f"out exists and isn't an earlier review file (review-*.md); not overwriting it: {out}")
    return p


# Past this many lines a reviewer's single read stops short, and the diff's tail goes unread (suggestion box #21).
READ_IN_PARTS = 800


def _inline_code(text: str) -> str:
    """text as Markdown inline code: a fence one backtick longer than its longest run of backticks, so a backtick in
    it can't end the code early (padded with spaces, which Markdown takes off again, when it holds any)."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    return f"{fence}{text}{fence}" if not longest else f"{fence} {text} {fence}"


def _write_risk_sections(path: Path, risks: list[dict], guards: list[dict]) -> int | None:
    """Put the risk lines into the review file, before its diff, where the reviewer reads them. Returns the file's new
    line count, or None when the file has no diff heading (left as it is)."""
    raw = path.read_bytes()  # the diff may hold any bytes: never decode and re-encode it
    at = raw.find(b"\n## Diff")
    if at < 0:
        return None
    risk_lines = [f"- {r['risk']}: {', '.join(r['paths'])}" for r in risks] or ["none"]
    guard_lines = [f"- {g['path']}: {_inline_code(g['line'])}" +
                   (f" (added by {'; '.join(g['added_by'])})" if g["added_by"] else "") for g in guards] or ["none"]
    block = ("\n## Risks\n\nEach risk listed gets the deep pass.\n\n" if risks else "\n## Risks\n\n") + \
        "\n".join(risk_lines) + "\n" + \
        ("\n## Deleted guards\n\nA deleted guard that a fix added is a finding unless the report says why it can go."
         "\n\n" if guards else "\n## Deleted guards\n\n") + "\n".join(guard_lines) + "\n"
    raw = raw[:at + 1] + (block.lstrip("\n") + "\n").encode("utf-8") + raw[at + 1:]
    path.write_bytes(raw)
    return raw.count(b"\n")


def review_package(base: Base, head: Head, out: Annotated[str | None, Field(
        description="a .md path in the system temp folder, outside the repository, in a folder that exists: new, or "
                    "an earlier review-*.md; default review-<base>-<head>.md there")] = None,
                   repo: Repo = None) -> dict[str, Any]:
    """Write the review file for base..head (commits, files, and the diff with 12 lines of context) in the system temp
    folder and return its path, with the risk lines reviewers scale their depth by: risky paths touched (review.risks)
    and each deleted guard line (review.guard_pattern) with the commits that added it. Refuses an unknown commit, a
    head not built on the base, or an empty range."""
    # The file lists the risk lines before its diff too. It is written whole and then put in place, so calls at the
    # same time never mix their output. The guard lines' commits come from `git log -S`.
    r = resolve_repo(repo)
    b, h = _commit(r, base), _commit(r, head)
    _built_on(r, b, h, base, head)
    cfg = _cfg(r)
    guard = cfg.regex("review.guard_pattern")
    if not out:
        # The script's own default is $TMPDIR, which under an MSYS shell is a path only that shell can open.
        out = str(Path(tempfile.gettempdir()) / f"review-{b[:7]}-{h[:7]}.md")
    final = _check_review_out(out, r)
    out = str(final)
    # The script writes a file of this call's own beside `out`; the sections go into it, and it then replaces `out` in
    # one step. Writing `out` itself let calls at the same time each insert their sections into one file.
    fd, part = tempfile.mkstemp(dir=final.parent, prefix=f"review-{final.stem}-", suffix=".partial.md")
    os.close(fd)
    try:
        res = _run_script("review-package", [base, head, Path(part).as_posix()], str(r), 300)  # parsed: never its tail
        if res["exit"]:
            raise ToolError(_tail((res["stderr"] or res["stdout"]).strip()) or f"review-package exited {res['exit']}")
        m = re.match(r"(.*) \((\d+) lines\)\s*$", res["stdout"].strip(), re.S)
        lines = int(m.group(2)) if m else None
        files = _changed(r, b, h, "ACMRD")
        risks = []
        for risk in cfg.get("review.risks"):
            rx = re.compile(risk["paths"])
            hit = [p for p in files if rx.search(p)]
            if hit:
                risks.append({"risk": risk["name"], "paths": hit})
        guards = []
        for path_, lines_ in _removed_lines(r, b, h).items():
            for line in lines_:
                if guard and guard.match(line) and len(guards) < 20:
                    needle = line.strip()
                    log = git(r, "--literal-pathspecs", "log", "-S", needle, "--format=%h %s", "-n", "5", b, "--",
                              path_, check=False)
                    guards.append({"path": path_, "line": needle, "added_by": [x for x in log.splitlines() if x]})
        lines = _write_risk_sections(Path(part), risks, guards) or lines
        _replace_final(part, final)
    finally:
        if os.path.exists(part):
            os.unlink(part)
    parts = {"read_in_parts": f"the file is {lines} lines, more than one read takes: read it in parts of "
                              f"{READ_IN_PARTS} lines (offset and limit) to the end, and tell a reviewer to do the "
                              "same"} if lines and lines > READ_IN_PARTS else {}
    return _noted({**parts,
        "path": out, "lines": lines, "base": b, "head": h,
        "commits": [x for x in git(r, "log", "--reverse", "--format=%h %s", f"{base}..{head}").splitlines() if x],
        "files": files, "risks": risks, "deleted_guards": guards,
        "note": "Depth follows risk: each risk listed gets the deep pass. A deleted guard that a fix added is a finding "
                "unless the report says why it can go.",
    }, cfg)


_REPLACE_LOCK = threading.Lock()


def _replace_final(part: str, final: Path) -> None:
    """Move a call's own file onto `out`. On Windows a replace onto a file another call is replacing, or still has
    open, can fail with access denied: calls in this process take turns, and a denied replace is tried again."""
    tries = 5
    with _REPLACE_LOCK:
        for n in range(tries):
            try:
                os.replace(part, final)
                return
            except PermissionError as e:
                if n == tries - 1:
                    raise ToolError(f"could not write {final}: {e}") from e
                time.sleep(0.05)


# ------------------------------------------------------------------------------------------------------------------ §4

def check_weakened(base: Base, head: Head = "HEAD", repo: Repo = None) -> dict[str, Any]:
    """What could turn a check green without fixing anything, in base..head: skips and suppressions added, `|| true` in
    CI, broad catches in source code, deleted test files, a test file that lost assertions, removed CI lines,
    Python AST shortcuts in changed .py files (and any it couldn't parse), a loosened coverage ratchet, and any change
    to .proofmark.toml that a check could notice (the owner merges those, or approves one with approve_settings; no
    reason excuses one). A hit whose line carries `weakened: <reason>`
    is excused (a deleted test, or one that lost assertions: a commit trailer
    `Test-removed: <path> -> <successor test>: <reason>`); every other hit blocks until the report gives its reason."""
    # The settings each scan uses: tests.skip_patterns, ci.paths, code.broad_catch_pattern in code.paths,
    # tests.assert_pattern in tests.dirs and tests.files. The coverage ratchet counts as loosened when the baseline
    # (coverage.baseline_file) is lowered, made unreadable or deleted while base had one, or base's coverage settings
    # changed (baseline_file moved, tolerance raised, command or pattern changed; each side's settings come from that
    # commit's .proofmark.toml). The .proofmark.toml is never scanned for skips: its skip patterns are settings. A
    # checkout whose .proofmark.toml differs from head's is a hit too: the checks read their patterns from it.
    r = resolve_repo(repo)
    _built_on(r, _commit(r, base), _commit(r, head), base, head)
    # Every line is read, however long the range: a cut output would drop the hits before the cut (an unexcused one
    # among them) and read the first line kept, a fragment with no reason, as a hit. Only what it shows is cut.
    res = _run_script("check-weakened", [base, head], str(r), 300)
    if res["exit"] not in (0, 1):
        raise ToolError(_tail((res["stderr"] or res["stdout"]).strip()) or f"check-weakened exited {res['exit']}")
    excused, unexcused, notices, removed_tests, coverage, section, last = [], [], [], [], [], "", ""
    # Only at "\n": splitlines() also splits inside a hit, at a character its file may hold, such as U+2028.
    for ln in res["stdout"].split("\n"):
        before, last = last, ln
        if ln in HEADINGS and not before:
            section = ln
        elif not ln.strip() or (res["exit"] == 0 and ln.startswith("check-weakened: nothing found in ")):
            continue
        elif section == SKIPPED_HEADING:
            notices.append(ln)  # shown, never a hit: a file newer syntax or a fixture makes unparseable
        # A coverage hit quotes a setting or a number, never a comment: its reason goes in the report.
        elif section != COVERAGE_HEADING and re.search(r"weakened:\s*\S", ln):
            excused.append(ln)
            if section in TEST_LOSS_HEADINGS:
                removed_tests.append(ln)
        else:
            unexcused.append(ln)
            if section == COVERAGE_HEADING:
                coverage.append(ln)
    output = _tail(res["stdout"].rstrip())
    # The settings file sets the commands and the checks' own patterns, so a change to it is the owner's to review
    # and merge; no line comment can excuse it. Every kind of change counts (renames as a delete and an add, a type
    # change such as a symlink swap, a name differing only in case, which a case-insensitive checkout would use).
    settings_hits = []
    try:
        change = rc.settings_change(r, _commit(r, base), _commit(r, head))
    except ValueError as e:
        raise ToolError(str(e)) from e
    # A link's target can change without the file being in the diff.
    if not change["changed"] and (why := rc.committed_file(r, _commit(r, head))[1]):
        settings_hits.append(f"{rc.FILENAME} at {head[:12]}: {why}, so a change to what it says can't be seen. Make it "
                             "a regular file")
    if change["changed"]:
        said = f"{rc.FILENAME} changed: "
        if change["why_not"]:
            settings_hits.append(f"{said}{change['why_not']}, so only the owner can merge this change")
        elif change["harmless"]:
            notices.append(f"{said}only settings no check reads, or comments")
        elif change["approved"]:
            when = f"approved by the owner on {change['approved']}"
            excused.append(f"{said}{when}, these exact contents")
            # The coverage settings are in what the owner approved; the baseline file's own percentage isn't.
            # Each expected line excuses one hit, so nothing that only looks like one passes with it.
            was, now = (rc.values_at(r, _commit(r, x))["coverage"] for x in (base, head))
            for x in rc.coverage_loosened(was, now, True):
                if x in coverage:
                    coverage.remove(x)
                    unexcused.remove(x)
                    excused.append(f"{x} ({when})")
        else:
            settings_hits.append(f"{said}it sets the project's commands and the checks' patterns, so the owner merges "
                                 "this change themselves, or approves exactly it when you call approve_settings with "
                                 "this base and head")
    # The checks read their patterns from this checkout's file: it must be head's (and head's is base's, or the hit
    # above fires), or an uncommitted edit, or a checkout at another commit, would loosen them quietly.
    shown = subprocess.run(["git", "show", f"{_commit(r, head)}:{rc.FILENAME}"], cwd=r, capture_output=True)
    base_bytes = shown.stdout if shown.returncode == 0 else None
    try:  # git stores a symlink as its target's path, so a link is compared as one (the range check flags the swap)
        f = r / rc.FILENAME
        here = os.readlink(f).encode("utf-8") if f.is_symlink() else f.read_bytes()
    except OSError:
        here = None
    norm = lambda b: b.lstrip(b"\xef\xbb\xbf").replace(b"\r\n", b"\n") if b is not None else None
    if norm(here) != norm(base_bytes):
        settings_hits.append(f"this checkout's {rc.FILENAME} differs from {head[:12]}'s: the checks read their "
                             "patterns from it, so they ran against settings the owner hasn't merged")
    if settings_hits:
        unexcused += settings_hits
        output = (output + "\n\n" if output else "") + "Settings file changed (the owner merges or approves it):\n" + \
            "\n".join(settings_hits)
    clean = res["exit"] == 0 and not unexcused
    # Every unexcused hit is listed; the excused ones past EXCUSED_LISTED are only counted.
    more = {"excused_not_listed": len(excused) - EXCUSED_LISTED,
            "excused_note": f"{len(excused)} hits are excused; the first {EXCUSED_LISTED} are listed. Every unexcused "
                            "hit is listed, and output shows the end of the script's report"} \
        if len(excused) > EXCUSED_LISTED else {}
    return _noted({
        "exit": res["exit"] if res["exit"] else (0 if clean else 1), "clean": clean,
        "unexcused": [shortened(x, 2000) for x in unexcused],
        "excused": [shortened(x, 2000, "weakened:") for x in excused[:EXCUSED_LISTED]], "excused_count": len(excused), **more, "output": output,
        **({"removed_tests": removed_tests} if removed_tests else {}), **({"notices": notices} if notices else {}),
        "verdict": "clean" if clean else ("all hits excused" if not unexcused else f"{len(unexcused)} hit(s) need a reason"),
    }, _cfg(r))


def _naming_tests(repo: Path, head: str, sources: list[str], test_files: list[str]) -> dict[str, list[tuple[str, str]]]:
    """For each source path, the test files at head that name it: (test, the name found), its path first, else its
    file name as a whole word (`medlog.js` in `os.path.join(ROOT, "www", "js", "medlog.js")`, not in `medlog.json`).
    __init__.py is too common a name to mean one file, so only its path counts."""
    names: dict[str, list[str]] = {}
    for p in sources:
        base = p.rsplit("/", 1)[-1]
        names[p] = [p] + ([base] if base != p and base != "__init__.py" else [])
    needles = sorted({n for ns in names.values() for n in ns})
    if not needles or not test_files:
        return {}
    hits: dict[str, set[str]] = {}  # test file -> the needles on its lines
    rx = {n: re.compile(r"(?<![\w.-])" + re.escape(n) + r"(?![\w-])") for n in needles}
    pre = f"{head}:"
    for i in range(0, len(test_files), 200):  # a pathspec per file; batches keep the command line short on Windows
        args = ["grep", "-I", "-z", "-F", *(a for n in needles for a in ("-e", n)), head, "--", *test_files[i:i + 200]]
        for rec in git(repo, *args, check=False).split("\n"):
            path, sep, text = rec.partition("\0")
            if not sep or not path.startswith(pre):
                continue
            path = path[len(pre):]
            hits.setdefault(path, set()).update(n for n in needles if n in text and rx[n].search(text))
    out: dict[str, list[tuple[str, str]]] = {}
    for p, ns in names.items():
        for test in sorted(hits):
            found = next((n for n in ns if n in hits[test]), None)
            if found:
                out.setdefault(p, []).append((test, found))
    return out


def _claimed_successors(repo: Path, base: str, head: str, test_files: list[str]) -> list[str]:
    """The test files at head that a `Test-removed: <deleted> -> <successor>: <reason>` trailer in base..head names.
    check-weakened decides which trailers excuse something; every successor it takes is here, and perhaps one it
    doesn't, which only runs one more test."""
    known, out = set(test_files), []
    for value in git(repo, "log", "--no-show-signature", "--encoding=UTF-8",
                     "--format=%(trailers:key=Test-removed,valueonly,unfold,separator=%x00)%x00",
                     f"{base}..{head}", "--").split("\0"):
        new = value.partition(" -> ")[2]
        ends = [i for i, c in enumerate(new) if c == ":"] + [len(new)]
        out += [new[:i].strip() for i in ends if new[:i].strip() in known]
    return list(dict.fromkeys(out))


def select_tests(base: Base, head: Head, repo: Repo = None) -> dict[str, Any]:
    """The test files a diff touches, from the project's tests.files, tests.map, tests.rules and tests.line_rules, plus
    (tests.mentions) each test file that names a changed file (a file name several files share leaves it unmapped), and
    the `successors` that Test-removed commit trailers name; only files that exist at head. `command` is one
    tests.run_one call with every test in {files}; `commands` has one tests.run_one call per test file. A run_one that
    takes one file (`python {files}`) runs only the first test in `command`, so run each of `commands` (verify does).
    Paths long_check.paths covers get a `long_check` note. While the .proofmark.toml is untrusted the tests are listed
    but `command` is None, `commands` empty, and `trust` says why. Refuses a head not built on the base."""
    # How each setting picks: a changed file that tests.files calls a test runs itself; tests.map turns a source path
    # into test files (by default src/x.py or x.py gives tests/**/test_x*.py); tests.rules name tests for matching
    # paths, and tests.line_rules for matching paths with a matching added line; tests.mentions (on by default) lists
    # a test file that names a changed file by its path or its file name as a whole word; a file name that several files
    # at head share picks the test but leaves the path unmapped. CI judges the full suite.
    r = resolve_repo(repo)
    _built_on(r, _commit(r, base), _commit(r, head), base, head)
    cfg = _cfg(r)
    at_head = sorted({x for x in git(r, "ls-tree", "-r", "-z", "--name-only", head).split("\0") if x})
    changed = _changed(r, base, head)
    reasons: dict[str, list[str]] = {}
    unmapped: list[str] = []
    files_rx = cfg.regex("tests.files")
    long_rx = cfg.regex("long_check.paths") if cfg.feature("long_check") else None

    def add(test: str, why: str) -> bool:
        """Add the test files `test` names (a path, or a glob), if any exist at head."""
        rx = _glob_rx(test) if any(c in test for c in "*?") else None
        found = [x for x in at_head if rx.match(x)] if rx else ([test] if test in at_head else [])
        for x in found:
            if why not in reasons.setdefault(x, []):
                reasons[x].append(why)
        return bool(found)

    added = _added_lines(r, base, head)
    sources = [p for p in changed if not (files_rx and files_rx.search(p)) and p != rc.FILENAME]
    test_files = [x for x in at_head if files_rx and files_rx.search(x)]
    named = _naming_tests(r, head, sources, test_files) if cfg.get("tests.mentions") else {}
    names_at_head = Counter(x.rsplit("/", 1)[-1] for x in at_head)
    for p in changed:
        hit = False
        file_name = p.rsplit("/", 1)[-1]
        is_test = bool(files_rx and files_rx.search(p))
        if is_test:
            hit = add(p, "changed test file")
        else:
            for rule in cfg.get("tests.map"):
                m = re.search(rule["source"], p)
                if m and m.groupdict().get("name"):
                    hit = add(rule["tests"].replace("{name}", m.group("name")), f"{p} changed") or hit
        for rule in cfg.get("tests.rules"):
            if re.search(rule["paths"], p):
                for t in rule["tests"]:
                    hit = add(t, rule["why"] or f"{p} changed") or hit
        for rule in cfg.get("tests.line_rules"):
            if re.search(rule["paths"], p):
                lrx = re.compile(rule["lines"])
                if any(lrx.search(ln) for ln in added.get(p, [])):
                    for t in rule["tests"]:
                        hit = add(t, rule["why"] or f"{p} adds a line that tests.line_rules names") or hit
        for test, name in named.get(p, []):
            found = add(test, f"names {p}" if name == p else f"names {name} ({p} changed)")
            # A bare name several files share (lib.rs, index.js) may mean another one: its test runs, but covers nothing.
            hit = (found and (name != file_name or names_at_head[file_name] == 1)) or hit
        if not hit and not (long_rx and long_rx.search(p)) and p != rc.FILENAME:  # settings, not code
            unmapped.append(p)
    successors = _claimed_successors(r, _commit(r, base), _commit(r, head), test_files)
    for test in successors:  # it stands for the removed test, so it runs, but it covers no changed file
        reasons.setdefault(test, []).append("a Test-removed trailer names it as a removed test's successor")
    tests = sorted(reasons)
    run_one = cfg.get("tests.run_one")
    trusted = cfg.trusted
    out: dict[str, Any] = {
        "tests": tests, "reasons": reasons, "unmapped": unmapped, "changed": changed, "trusted": trusted,
        "command": with_test_python(run_one.replace("{files}", " ".join(shlex.quote(t) for t in tests)))
        if tests and trusted else None,
        "commands": [with_test_python(run_one.replace("{files}", shlex.quote(t))) for t in tests] if trusted else [],
    }
    if successors:
        out["successors"] = successors
    if not trusted:
        out["trust"] = (f"no command: this {rc.FILENAME} is not trusted (new, or changed since it was trusted), so its "
                        "test command isn't given. Show the user tests.run_one (project_config's untrusted_commands) "
                        "and run it only with their OK. To trust the file, the user reviews it and runs: "
                        f"{cfg.trust_command}")
    long_hits = [p for p in changed if long_rx and long_rx.search(p)]
    if long_hits and not trusted:
        out["long_check"] = (f"{len(long_hits)} changed path(s) match long_check.paths; long_check.command comes from "
                             f"an untrusted {rc.FILENAME}, so it runs only with the user's OK (see `trust`).")
        out["long_check_paths"] = long_hits
    elif long_hits:
        command, parts = with_test_python(cfg.get("long_check.command")), cfg.get("long_check.list_parts")
        if parts:
            out["long_check"] = (
                f"{len(long_hits)} changed path(s) match long_check.paths: run `{command.replace('{part}', '<part>')}` "
                f"for each affected part (`{parts}` lists them). Agents run only their own new checks; the lead runs "
                f"every part once per combined branch, {cfg.get('long_check.parallel')} at a time.")
        else:
            out["long_check"] = (f"{len(long_hits)} changed path(s) match long_check.paths: the lead runs `{command}` "
                                 "once per combined branch.")
        out["long_check_paths"] = long_hits
    if unmapped:
        out["note"] = ("unmapped paths have no test file in tests.map, tests.rules or tests.line_rules, "
                       "and no test names them by path or by a file name only they have; say so in the report (not "
                       "run, with the reason)")
    return _noted(out, cfg)


# Adding and removing worktrees writes the repository's own .git; proofs running side by side take turns at it.
_WORKTREE_LOCK = threading.Lock()


def _check_timeout(timeout: Any) -> None:
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ToolError("timeout must be a whole number of seconds, more than 0")


def _built_on(r: Path, b: str, h: str, base: str, head: str) -> None:
    """Refuse a range whose head isn't built on its base (a reversed range, another branch), as review_package does."""
    if subprocess.run(["git", "merge-base", "--is-ancestor", b, h], cwd=r, capture_output=True).returncode:
        raise ToolError(f"{head} isn't built on {base} (wrong branch, a reversed range, or rebase it first)")


class SeparateFixes(ToolError):
    """fix_commits names commits that look like separate fixes."""


def _tests_only(r: Path, cfg: rc.Config, c: str) -> bool:
    """Does commit c change files, and only tests?"""
    files = [p for p in git(r, "diff-tree", "--no-commit-id", "-r", "--name-only", "--no-renames", "-z",
                            c).split("\0") if p]
    return bool(files) and all(_is_test(cfg, p) for p in files)


def _separate_fixes(r: Path, cfg: rc.Config, fixes: list[tuple[str, str, list[str]]]) -> None:
    """Refuse fix commits with a tests-only commit between the first and the last of them: by the signal _interleaved
    uses, they are different tasks' fixes, and reverting them together proves no single one."""
    if len(fixes) < 2:
        return
    (first, s1, _), (last, s2, _) = fixes[0], fixes[-1]
    for c in git(r, "rev-list", "--reverse", "--no-merges", f"{first}..{last}^").split():
        if _tests_only(r, cfg, c):
            raise SeparateFixes(
                f"fix_commits {first[:9]} ({s1}) and {last[:9]} ({s2}) look like separate fixes: "
                f"{git(r, 'log', '-1', '--format=%h %s', c).strip()} between them changes only tests, so reverting "
                "them together proves no single fix. fix_commits is one fix's commits: prove each fix with its own "
                "call, or all of them at once with revert_proofs")


def _fix_commits(r: Path, cfg: rc.Config, b: str, h: str, fix_commits: list[str]) -> list[tuple[str, str, list[str]]]:
    """Each fix commit, oldest first, as (sha, subject, its non-test files). Each must be a non-merge commit in b..h."""
    if not isinstance(fix_commits, list) or not all(isinstance(x, str) for x in fix_commits):
        raise ToolError("fix_commits must be a list of commits")
    in_range = git(r, "rev-list", "--reverse", f"{b}..{h}").split()
    out = []
    seen: set[str] = set()
    for ref in fix_commits:
        c = _commit(r, ref)
        if c in seen:  # the same commit by two names
            continue
        seen.add(c)
        if c not in in_range:
            raise ToolError(f"fix commit {ref} isn't in {b[:12]}..{h[:12]}")
        if len(git(r, "rev-list", "--parents", "-n", "1", c).split()) > 2:
            raise ToolError(f"fix commit {ref} is a merge; name the commits it brings in instead")
        names = subprocess.run(["git", "diff-tree", "--no-commit-id", "-r", "--name-only", "--no-renames", "-z", c],
                               cwd=r, capture_output=True, check=False).stdout
        try:
            paths = names.decode("utf-8").split("\0")
        except UnicodeDecodeError:
            raise ToolError(f"fix commit {ref} changes a file whose name isn't UTF-8, which can't be reverted "
                            "reliably; prove the range without fix_commits") from None
        files = [p for p in paths if p and not _is_test(cfg, p)]
        if not files:
            raise ToolError(f"fix commit {ref} changes no non-test file, so there is nothing of it to revert")
        out.append((c, git(r, "log", "-1", "--format=%s", c).strip(), files))
    return sorted(out, key=lambda x: in_range.index(x[0]))


# Terminal escape sequences: CSI (colours), OSC (links, ended by BEL or ESC and a backslash, on one line: a cut-off one
# must not take the lines after it along), and the short ones.
ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b\n]*(?:\x07|\x1b\\)|[ -/]*[0-~])")
BUILD_KEY = "tests.build_failure_pattern"


def _gate_problems(cfg: rc.Config, tables: tuple[str, ...] = ("code", "tests")) -> list[str]:
    """The settings problems that turn a gate off without a word, since a setting with one falls back to its default:
    the whole file unreadable, and in each of `tables` the table itself, an unknown key (a misspelled one), and
    code.paths or tests.build_failure_pattern."""
    starts = [f"{rc.FILENAME} is not valid TOML", f"cannot read {rc.FILENAME}"]
    for table in tables:
        key = {"code": "code.paths", "tests": BUILD_KEY}[table]
        starts += [f"{table} should be a table", f"unknown key {table}.", f"{key} ", f"{key}["]
    return [p for p in cfg.problems if p.startswith(tuple(starts))]


def _fix_settings(problems: list[str]) -> str:
    shown = _fit([" ".join(p.split()) for p in problems], 240, "config_problems")  # the summary is one line
    return f"fix the settings file first ({rc.FILENAME}): {shown}"


def _proof_settings_problems(cfg: rc.Config) -> list[str]:
    """Why nothing can be proved with these settings: which files are tests, or what a failed build prints, may be
    unread. A bad build_failure_pattern is off, and a failed build would pass for a red test."""
    found = _gate_problems(cfg, ("tests",))
    if any(p.startswith(f"{BUILD_KEY} ") for p in found):
        return [f"{BUILD_KEY} can't be read (see config_problems), so a failed build can't be told from a failing "
                "test: fix it first"]
    return [_fix_settings(found)] if found else []


def _didnt_build(cfg: rc.Config, run: dict[str, Any], whole: str) -> bool:
    """Did this failed run's whole output, terminal codes aside, say the code didn't build? Then no test ran."""
    pattern = cfg.get(BUILD_KEY)
    return bool(pattern) and run["exit"] not in (0, None) and \
        re.search(pattern, ESCAPES.sub("", whole), re.M) is not None


# verify's summary shows a problem of up to 240 characters whole, so this stays short. A proof from the stub on leaves
# the stub commit itself unchecked, hence the second verify.
BUILD_FIRST = ("so no test ran (after the new proof run verify, kind other, from the branch point, to check the stub "
               "too): make the test compile without the fix (commit a stub first and use it as base)")


def revert_proof(base: Base, head: Head, test_command: TestCommand, repo: Repo = None, timeout: Timeout = 600,
                 fix_commits: Annotated[list[str] | None, Field(description=(
                     "one fix's commits in base..head, when tasks' tests and fixes interleave: only their non-test "
                     "changes are reverted, on top of head. Refused when a later commit changed the same or adjacent "
                     "lines (name it too) or a tests-only commit comes between them (prove each fix on its own)"))] = None
                 ) -> dict[str, Any]:
    """Prove a fix's test bites, in a temporary worktree (the working tree is never touched): with every non-test file
    the diff changed put back to its base version, the test command must fail (a failed build,
    tests.build_failure_pattern, isn't that); at head it must pass. With fix_commits, one fix's commits, only those
    are reverted. Tests are the files under tests.dirs or matching tests.files. Returns the REVERT PROOF line for the
    report. Refuses a head not built on the base."""
    # Without fix_commits, files the diff added are removed for the red run. With fix_commits every test stays as it is
    # at head, so pick a head after any later correction to the test; the refusal for overlapping lines names the
    # later commits to those files.
    r = resolve_repo(repo)
    _commit(r, base), _commit(r, head)
    if not isinstance(test_command, str) or not test_command.strip():
        raise ToolError("test_command is empty")
    return _revert_proof(base, head, [test_command], repo, timeout, fix_commits)


def _first_red(commands: list[str], run: Any, where: str) -> tuple[int, Any]:
    """Run the commands one after another, alone, up to the first that doesn't pass: its place and its result, else the
    last's. What `a && b` does, with a timeout for each and the name of the one that failed. A proof runs the same ones
    in the same order at head, those before the failing one too: a test that failed only for what an earlier one left
    behind would pass there alone, and prove nothing."""
    for i, c in enumerate(commands):
        _doing(f"proof: test {i + 1} of {len(commands)} {where}")
        res = run(c)
        if res["exit"] != 0:
            break
    return i, res


def _revert_proof(base: str, head: str, commands: list[str], repo: str | None, timeout: int,
                  fix_commits: list[str] | None) -> dict[str, Any]:
    """revert_proof over several commands: with the fix reverted they run up to the first that fails, and that one is
    the proof, so nothing after it runs again at head."""
    r = resolve_repo(repo)
    b, h = _commit(r, base), _commit(r, head)
    _check_timeout(timeout)
    _built_on(r, b, h, base, head)
    cfg = _cfg(r)
    changed = _changed(r, b, h, "ACMRD")
    tests = [p for p in changed if _is_test(cfg, p)]
    fixes = _fix_commits(r, cfg, b, h, fix_commits) if fix_commits else []
    _separate_fixes(r, cfg, fixes)
    code = list(dict.fromkeys(p for _, _, files in fixes for p in files)) if fixes else \
        [p for p in changed if not _is_test(cfg, p)]
    if not code:
        raise ToolError("the diff changes no non-test file, so there is no fix to revert")
    tmp = Path(tempfile.mkdtemp(prefix="revert-proof-"))
    wt = tmp / "wt"

    # Each run's whole output, searched for a failed build or a missing module; the result shows the tail.
    whole: list[str] = []

    def run(command: str) -> dict[str, Any]:
        # In its own process group (_run_in), so a timeout stops the test's children too, not only sh.
        res = _run_in(wt, command, timeout, whole=True)
        whole.append(res.pop("whole"))
        return res

    in_base: set[str] = set()
    try:
        with _WORKTREE_LOCK:
            git(r, "worktree", "add", "--detach", str(wt), h)
        if fixes:
            # Newest first, each commit's non-test changes taken back out of head. git apply refuses a path beyond a
            # symlink, so nothing outside the worktree is touched.
            for c, subject, files in reversed(fixes):
                # Plumbing with literal paths and fixed prefixes: no file name is read as a pattern (a fix file
                # named `t*` would take the tests with it), and no diff setting (noprefix, color, an external diff)
                # changes the patch.
                patch = subprocess.run(["git", "--literal-pathspecs", "diff-tree", "-p", "--binary", "--no-renames",
                                        "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/",
                                        f"{c}^", c, "--", *files], cwd=r, capture_output=True)
                if patch.returncode:
                    raise ToolError(f"can't read {c[:12]}'s diff: {patch.stderr.decode('utf-8', 'replace')[:300]}")
                done = subprocess.run(["git", "apply", "-R", "-p1", "--whitespace=nowarn"], cwd=wt,
                                      input=patch.stdout, capture_output=True)
                if done.returncode:
                    later = [x.split(" ", 1) for x in git(r, "--literal-pathspecs", "log", "--format=%H %h %s",
                                                         f"{c}..{h}", "--", *files).splitlines() if x]
                    named = ("; ".join(x[1] for x in later[:10]) + (" …" if len(later) > 10 else "")) \
                        if later else "none found"
                    advice = "prove at an earlier head"
                    if later:
                        first_later = later[-1][0]  # git log lists newest first
                        before = git(r, "rev-parse", f"{first_later}^").strip()
                        advice = (f"prove at head {before[:12]}, the commit before the first later change to its "
                                  "files")
                        between = git(r, "rev-list", "--no-merges", f"{c}..{first_later}^").split()
                        if not any(_tests_only(r, cfg, x) for x in between):  # naming it can't trip _separate_fixes
                            advice += (f", or name {first_later[:9]} in fix_commits too if it belongs to the same "
                                       "fix")
                    raise ToolError(f"can't revert {c[:12]} ({subject}) alone on top of {h[:12]}: git apply refused "
                                    "it, most often because a later commit changed the same or adjacent lines. Later "
                                    f"commits to its files: {named}. To prove it, {advice}. git apply: "
                                    f"{done.stderr.decode('utf-8', 'replace')[:300]}")
            in_base = {p for p in code if (wt / p).exists() or (wt / p).is_symlink()}
        else:
            in_base = set(git(r, "ls-tree", "-r", "-z", "--name-only", b).split("\0"))
            # Files the fix added go first, while head's tree is still in place: once a base path is checked out, a
            # symlink it restores could lead an unlink out of the worktree. Each removal is checked to stay inside it.
            for p in [p for p in code if p not in in_base]:
                _unlink_inside(wt, p)
            for p in [p for p in code if p in in_base]:
                git(wt, "--literal-pathspecs", "checkout", b, "--", p)  # a name is never a pattern
        at, reverted = _first_red(commands, run, "without the change")
        test_command = commands[at]
        del whole[:-1]  # the run that counts
        git(wt, "reset", "--hard", h)
        git(wt, "clean", "-fdq")
        _, restored = _first_red(commands[:at + 1], run, "at head")
    finally:
        with _WORKTREE_LOCK:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=r, capture_output=True)
            subprocess.run(["git", "worktree", "prune"], cwd=r, capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)

    command = with_test_python(test_command)  # the line shows what ran; _run_in rewrites it the same way
    unbuilt = _didnt_build(cfg, reverted, whole[0])
    red = reverted["exit"] not in (0, None) and not unbuilt
    green = restored["exit"] == 0
    problems = _proof_settings_problems(cfg)
    proved = red and green and not problems
    if reverted["exit"] == 0:
        problems.append("the test passes with the fix reverted: it doesn't bite (a finding)")
    if unbuilt:
        problems.append(f"the code didn't build with the fix reverted, {BUILD_FIRST}")
    if reverted["exit"] is None or restored["exit"] is None:
        problems.append("a run timed out; nothing is proved")
    if restored["exit"] not in (0, None):
        problems.append(f"the test fails on head too (exit {restored['exit']}): fix the test or the code first")
        missing = [re.search(r"No module named '?([\w.]+)", x) for x in whole[-2:]]
        if all(missing) and missing[0].group(1) == missing[1].group(1):
            suggestion = cfg.get("tests.run_one").replace("{files}", " ".join(shlex.quote(p) for p in tests)) \
                if tests and cfg.trusted else None
            mod = missing[0].group(1)
            if suggestion and with_test_python(suggestion) != command:
                hint = f"Try `{suggestion}`"
            else:  # the project's own command is the one that failed: the interpreter lacks the module
                hint = (f"The interpreter that ran it has no {mod}: set PROOFMARK_TEST_PYTHON to one that does, or "
                        "use the project's tests.run_one (project_config)")
            problems.append(f"both runs failed with `No module named {mod}`: the test command can't run here, so "
                            f"nothing was tested. {hint}")
    caveats = []
    new = [p for p in code if p not in in_base]
    if new and red:
        caveats.append(f"new files removed for the red run ({', '.join(new)}): an import error also counts as red, so check "
                       "the failure is the assertion you meant")
    if not tests:
        caveats.append("no test file changed in this diff; the proof uses an existing test")
    short = ", ".join(Path(p).name for p in code[:4]) + (" …" if len(code) > 4 else "")
    if fixes:
        short += " (only " + "; ".join(f"{c[:9]} {s}" for c, s, _ in fixes) + ")"
    line = (f"REVERT PROOF: `{command}` red with {short} reverted (exit {reverted['exit']}), green restored "
            f"(exit {restored['exit']}); main tree untouched") if proved else \
           f"REVERT PROOF: not shown for `{command}` ({'; '.join(problems)})"
    out = {"proved": proved, "line": line, "reverted": reverted, "restored": restored, "reverted_files": code,
           "test_files_kept": tests, "problems": problems, "caveats": caveats}
    if fixes:
        out["fix_commits"] = [c for c, _, _ in fixes]
    return _noted(out, cfg)


PROOF_KEYS = {"base", "head", "test_command", "fix_commits", "timeout"}
MAX_PROOFS = 20


def revert_proofs(proofs: Annotated[list[dict[str, Any]], Field(
        description="up to 20, each {base, head, test_command, fix_commits?, timeout?} as revert_proof takes them")],
                  repo: Repo = None, parallel: Annotated[int | None, Field(
                      description="how many run at once; default the project's long_check.parallel")] = None
                  ) -> dict[str, Any]:
    """Several revert_proof runs at once, each in its own temporary worktree: for a batch's fixes when each test is
    slow. A malformed proof (a key missing or unknown, a wrong type, a timeout not a whole number above 0) refuses the
    whole call before any runs; an error in one run is reported in its own result. Returns `lines`, each REVERT PROOF
    line naming its test command, in the order given; `results`, in the same order; and proved_all."""
    # PROOFMARK_LONG_CHECK_PARALLEL sets long_check.parallel for this machine. An error while running one proof (an
    # unknown commit, a refused fix_commits) doesn't stop the others.
    r = resolve_repo(repo)
    if not isinstance(proofs, list) or not proofs:
        raise ToolError("proofs is empty: give one {base, head, test_command, fix_commits?} per fix")
    if len(proofs) > MAX_PROOFS:
        raise ToolError(f"{len(proofs)} proofs; at most {MAX_PROOFS} at once")
    for i, p in enumerate(proofs):
        if not isinstance(p, dict) or not {"base", "head", "test_command"} <= set(p) or set(p) - PROOF_KEYS:
            raise ToolError(f"proof {i}: needs base, head and test_command, and may have fix_commits and timeout "
                            f"(got {sorted(p) if isinstance(p, dict) else type(p).__name__})")
        if not all(isinstance(p[k], str) for k in ("base", "head", "test_command")):
            raise ToolError(f"proof {i}: base, head and test_command must be text")
        t_out = p.get("timeout", 600)
        if isinstance(t_out, bool) or not isinstance(t_out, int) or t_out <= 0:
            raise ToolError(f"proof {i}: timeout must be a whole number of seconds, more than 0")
        fc = p.get("fix_commits")
        if fc is not None and (not isinstance(fc, list) or not all(isinstance(x, str) for x in fc)):
            raise ToolError(f"proof {i}: fix_commits must be a list of commits")
    cfg = _cfg(r)
    if parallel is None:  # the setting may allow more than one call takes
        n = min(cfg.get("long_check.parallel"), MAX_PROOFS)
    else:
        n = parallel
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_PROOFS:
            raise ToolError(f"parallel must be a whole number from 1 to {MAX_PROOFS}")

    def one(p: dict[str, Any]) -> dict[str, Any]:
        try:
            return revert_proof(p["base"], p["head"], p["test_command"], repo=str(r), timeout=p.get("timeout", 600),
                                fix_commits=p.get("fix_commits"))
        except Exception as e:  # weakened: one proof's failure is reported in its own result, never the batch's
            msg = str(e) if isinstance(e, ToolError) else f"{type(e).__name__}: {e}"
            return {"proved": False, "error": msg,
                    "line": f"REVERT PROOF: not shown for `{p['test_command']}` ({msg})"}

    with ThreadPoolExecutor(max_workers=n) as pool:
        results = [x.result() for x in [pool.submit(copy_context().run, one, p) for p in proofs]]
    lines = []
    for res in results:
        res.pop("config", None)
        lines.append(res.pop("line"))  # once, in `lines`
    return _noted({"proved_all": all(x["proved"] for x in results), "parallel": n, "lines": lines,
                   "results": results}, cfg)


def _inside(path: str | os.PathLike, root: str | os.PathLike) -> bool:
    """Is `path`, with every symlink resolved, `root` or inside it."""
    return _under(Path(os.path.realpath(path)), root)


def _unlink_inside(wt: Path, rel: str) -> None:
    """Remove the file at wt/rel, unless a symlink on the way leads outside wt (then nothing is touched)."""
    target = wt / rel
    if not _inside(target.parent, wt):
        raise ToolError(f"{rel}: its folder leads outside the temporary worktree (a symlink?); nothing was removed")
    if target.is_symlink() or target.is_file():
        target.unlink()


class CallStopped(BaseException):
    """The client gave the call up. Not an Exception, so nothing takes it for a failed run and records a verdict."""


class Call:
    """One tool call that runs commands: what it is doing, for the progress its client is sent, and the commands it
    has running, so that giving the call up stops them. server.py makes one for each call and sets CALL to it."""

    def __init__(self) -> None:
        self.doing = "starting"
        self.stopped = False
        self._running: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    def started(self, p: subprocess.Popen) -> None:
        with self._lock:
            self._running.add(p)
            if self.stopped:
                _kill_run(p)

    def ended(self, p: subprocess.Popen) -> None:
        with self._lock:
            self._running.discard(p)

    def stop(self) -> None:
        with self._lock:
            self.stopped = True
            for p in self._running:
                _kill_run(p)

    def record(self, fn: Any, *args: Any, **kw: Any) -> None:
        """fn(*args, **kw), which records a verdict, unless the call was given up: that is no verdict."""
        with self._lock:
            if self.stopped:
                raise CallStopped
            fn(*args, **kw)


CALL: ContextVar[Call | None] = ContextVar("proofmark_call", default=None)


def _doing(what: str) -> None:
    call = CALL.get()
    if call:
        call.doing = what


def _record(fn: Any, *args: Any, **kw: Any) -> None:
    call = CALL.get()
    call.record(fn, *args, **kw) if call else fn(*args, **kw)


def _descendants(pid: int) -> list[int]:
    """The processes pid started, and those they did, on Linux (elsewhere on POSIX none: only the group is known)."""
    children: dict[int, list[int]] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            parent = int(stat.read_bytes().rpartition(b")")[2].split()[1])
        except (OSError, ValueError, IndexError):  # it ended meanwhile
            continue
        children.setdefault(parent, []).append(int(stat.parent.name))
    found, look = [], [pid]
    while look:
        look = [c for x in look for c in children.get(x, [])]
        found += look
    return found


def _kill_run(p: subprocess.Popen) -> None:
    """Stop a command _run_in started, with its children: its process group, and while it still runs those that left
    the group too (a test's server in a session of its own)."""
    if os.name == "posix":
        apart = _descendants(p.pid) if p.returncode is None else []
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:  # no such process: nothing of the run is left
            pass
        for pid in apart:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    elif p.poll() is None:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.kill()


def _run_in(cwd: Path, command: str, timeout: int, keep: int = 1500, whole: bool = False) -> dict[str, Any]:
    """Run a shell command in cwd: its exit code (None when it timed out) and the tail of its output, plus with
    `whole` the whole output under "whole", for a caller that searches it (and drops it before showing the rest)."""
    # Its own process group (on POSIX), so a timeout, or the command's end, stops its children too, not just sh.
    posix = os.name == "posix"
    call = CALL.get()
    if call and call.stopped:
        raise CallStopped
    p = subprocess.Popen([_sh(), "-c", with_test_python(command)], cwd=cwd, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                         start_new_session=posix, env=test_env())
    if call:
        call.started(p)
    timed_out = False
    out = ""
    end = time.monotonic() + timeout
    try:
        while True:
            # In short waits: a child that outlives a stop can hold the output open, and must not hold the call.
            stopped = call is not None and call.stopped
            left = end - time.monotonic()
            try:
                out, _ = p.communicate(timeout=1 if stopped else min(1, max(left, 0)) if call else timeout)
                break
            except subprocess.TimeoutExpired:
                if stopped:
                    break
                if time.monotonic() >= end:
                    timed_out = True
                    _kill_run(p)
                    try:
                        p.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                    break
    finally:
        if call:
            call.ended(p)
    if call and call.stopped:
        raise CallStopped
    if timed_out:
        return {"exit": None, "output": f"didn't finish in {timeout}s", **({"whole": ""} if whole else {})}
    if posix:
        _kill_run(p)  # children left in the background (`sleep 60 &`) end with the run, as on a timeout
    text = (out or "").strip()
    return {"exit": p.returncode, "output": _tail(text, keep), **({"whole": text} if whole else {})}


def test_first(base: Annotated[str, Field(
        description="the feature's branch point (`git merge-base <default branch> HEAD`)")],
               head: Annotated[str, Field(description="the feature's tip")],
               test_command: TestCommand, repo: Repo = None, timeout: Timeout = 600) -> dict[str, Any]:
    """Prove a feature's test came first and bites, in a temporary worktree (the working tree is never touched): in
    base..head the commit before the first code change must change tests only, the test command must fail there (a
    failed build, tests.build_failure_pattern, isn't that) and pass at head, and those test files must reach head
    with no line removed. Returns the TEST FIRST line, or `proved` false with `problems` naming what is missing."""
    # The range is read first-parent with merge commits skipped: a merge of main brings main's files, not the
    # feature's. A test file is under tests.dirs or matches tests.files. The test files may only be added to after the
    # code, so the test that went red is the one that goes green. The problems: no tests-only commit before the code,
    # the test passed or didn't build before the code, the test changed after the code, or it fails at head.
    r = resolve_repo(repo)
    _commit(r, base), _commit(r, head)
    if not test_command.strip():
        raise ToolError("test_command is empty")
    return _test_first(base, head, [(None, test_command)], repo, timeout)


_VALUE = r"""(?:'[^']*'|"[^"]*"|[^\s'"]+)"""
# An option whose value names what isn't run, or isn't a test.
_LEFT_OUT = re.compile(r"--(?:(?:ignore|deselect|exclude|omit|skip|cov|testPathIgnore)[\w-]*=|(?:ignore|ignore-glob|"
                       r"deselect|exclude|exclude-dir|omit|cov|testPathIgnorePatterns)\s+)" + _VALUE)
# One that picks tests by name.
_PICKS = re.compile(r"(?<!\S)(?:(?:-k|--?run|-t|-g|--grep|--filter|--tests|--testNamePattern)(?:=|\s+)|-Dtest=)(" + _VALUE + ")")


def _named_tests(r: Path, cfg: rc.Config, before: str, head: str, path: str | None,
                 command: str) -> tuple[set[str], set[str]]:
    """The test files at head a command names one by one, and all those it names that aren't yet at `before`, with the
    names of tests that aren't. It is the one the command was selected for, else each it holds as a path (with a line or
    a test's name after it), a folder, a Python module (with its class and test), or the end of a path or a pattern of
    it, for a runner told the folder apart. A folder, an end or a pattern that fits a test at `before` had one to run
    there, so it names no late one. A test's name is late when a test file holds it at head and none did at `before`."""
    def at(commit: str) -> set[str]:
        listed = git(r, "ls-tree", "-r", "-z", "--name-only", "--full-tree", commit).split("\0")
        return {p for p in listed if p and _is_test(cfg, p)}

    def fit(files: set[str], one: str) -> set[str]:
        return {one} & files or {p for p in files if p.startswith(one + "/")} or \
            {p for p in files if fnmatch.fnmatchcase("/" + p, "*/" + one)}

    def holds(commit: str, files: set[str], name: str) -> bool:
        p = subprocess.run(["git", "--literal-pathspecs", "grep", "-lzF", "--text", "-e", name, commit], cwd=r,
                           capture_output=True, text=True, encoding="utf-8", errors="surrogateescape")
        return any(x.partition(":")[2] in files for x in p.stdout.split("\0"))

    there, now = at(before), at(head)
    if path:
        return {path}, {path} & (now - there)
    named: set[str] = set()
    late: set[str] = set()

    def look_for(name: str, files: set[str]) -> None:
        if name and holds(head, files, name) and not holds(before, files & there, name):
            late.add(f"{name} in {next(iter(files))}" if len(files) == 1 else name)

    command = _LEFT_OUT.sub(" ", command)
    for pick in _PICKS.finditer(command):
        words = re.findall(r"\w+", re.sub(r"\bnot\s+\w+", " ", pick[1]))
        words = [w for w in words if w not in ("and", "or", "not")]
        if words and not any(holds(before, there, w) for w in words):
            for w in words:
                look_for(w, now)
    command = re.sub(r"\$\{?PWD\}?/|\$\(pwd\)/|`pwd`/", "", re.sub(r"(?<!\S)-k(?:=|\s+)" + _VALUE, " ", command))
    for word in re.split(r"[\s'\"();|&<>`,]+", command):
        variable = re.match(r"\w+=", word)  # its value is a test when it is one's path, no more
        file, _, test = word.rpartition("=")[2].partition("::")
        if not file:
            continue
        file = re.sub(r"(:\d+)+$|\[[\d:]+\]$", "", file.replace("\\", "/"))
        name = re.sub(r"^(\.\./)+|^/+", "", posixpath.normpath(file))
        parts = name.split(".") if re.fullmatch(r"\w+(\.\w+)*", name) else []
        modules = ["/".join(parts[:n]) + ".py" for n in range(len(parts), 0, -1)]
        if len(parts) == 1 and not re.search(r"^test_|_test$", name):
            modules = []  # a plain word, more often an argument than a module
        for n, one in enumerate([name] if variable else [name, *modules]):
            if fits := ({one} & now if variable else fit(now, one)):
                named |= fits if len(fits) == 1 else set()
                if one in now - there or not fit(there, one):
                    late |= fits
                elif len(fits) == 1:  # the file was there: was the test?
                    picked = re.split(r"::|\[", test.partition("[")[0])[-1] if test else \
                        parts[-1] if n > 1 else ""
                    look_for(picked, fits)
                break
    return named, late


def _test_first(base: str, head: str, commands: list[tuple[str | None, str]], repo: str | None,
                timeout: int) -> dict[str, Any]:
    """test_first over several commands, each with its test file: before the code they run up to the first that fails,
    the tests-only commit's own first, and that one is the proof, so nothing after it runs again at head."""
    r = resolve_repo(repo)
    b, h = _commit(r, base), _commit(r, head)
    _check_timeout(timeout)
    if subprocess.run(["git", "merge-base", "--is-ancestor", b, h], cwd=r, capture_output=True).returncode:
        raise ToolError(f"{base} is not an ancestor of {head}")
    cfg = _cfg(r)
    listed = [ln.split() for ln in git(r, "rev-list", "--reverse", "--first-parent", "--parents",
                                        f"{b}..{h}").splitlines() if ln.strip()]
    if not listed:
        raise ToolError(f"no commits in {base}..{head}")
    commits = [c[0] for c in listed if len(c) <= 2]  # merges are skipped
    merges = [c[0] for c in listed if len(c) > 2]
    if not commits:
        raise ToolError(f"{base}..{head} holds only merge commits, so there is no code for a test to come before")

    def files(c: str) -> list[str]:
        return [p for p in git(r, "diff", "--name-only", "--no-renames", "-z", f"{c}^1", c).split("\0") if p]

    code_at = next((i for i, c in enumerate(commits) if any(not _is_test(cfg, p) for p in files(c))), None)
    if code_at is None:
        raise ToolError(f"no commit in {base}..{head} changes a non-test file, so there is no code for a test to come "
                        "before")
    code_c = commits[code_at]
    short = lambda c: c[:9]  # noqa: E731
    non_test = [p for p in files(code_c) if not _is_test(cfg, p)]
    out: dict[str, Any] = {"proved": False, "code_commit": code_c, "code_files": non_test, "tests_commit": None,
                           "test_files": [], "red": None, "green": None, "problems": []}
    if merges:
        out["merges_skipped"] = merges
    # Every non-merge commit before the code changes test files only (or nothing), so the one before it is
    # tests-only unless there is none (the code comes straight after base) or it is an empty commit.
    tests_c = commits[code_at - 1] if code_at > 0 else None
    tests_files = files(tests_c) if tests_c else []
    if not tests_files:
        shown = ", ".join(non_test[:4]) + (" …" if len(non_test) > 4 else "")
        why = ("it comes straight after base" if not tests_c else f"its parent {short(tests_c)} changes no file")
        out["problems"].append(f"no tests-only commit before the code ({short(code_c)}, the first commit that changes "
                               f"a non-test file: {shown}): {why}. Commit the failing test on its own first, then the "
                               "code")
        out["line"] = f"TEST FIRST: not shown ({'; '.join(out['problems'])})"
        return _noted(out, cfg)
    out["tests_commit"], out["test_files"] = tests_c, tests_files
    # A test file that isn't there yet at the tests-only commit is red for that alone, whatever is in it.
    named = {c: _named_tests(r, cfg, tests_c, h, path, c) for path, c in commands}
    late = {p for _, ps in named.values() for p in ps}
    commands = [(p, c) for p, c in commands if not named[c][1]]
    if not commands:
        shown = ", ".join(sorted(late)[:4]) + (" …" if len(late) > 4 else "")
        out["problems"].append(f"the test comes with the code or after it: {shown} isn't in the tests-only commit "
                               f"{short(tests_c)}, so it can't have failed there for the missing feature. Put it in that "
                               "commit")
        out["line"] = f"TEST FIRST: not shown ({'; '.join(out['problems'])})"
        return _noted(out, cfg)

    tmp = Path(tempfile.mkdtemp(prefix="test-first-"))
    wt = tmp / "wt"
    try:
        git(r, "worktree", "add", "--detach", str(wt), tests_c)
        ordered = [c for _, c in sorted(commands, key=lambda x: x[0] not in tests_files)]
        at, red = _first_red(ordered, lambda c: _run_in(wt, c, timeout, whole=True), "without the change")
        test_command = ordered[at]
        red_output = red.pop("whole")
        git(wt, "reset", "-q", "--hard", h)
        git(wt, "clean", "-fdq")
        _, green = _first_red(ordered[:at + 1], lambda c: _run_in(wt, c, timeout), "at head")
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=r, capture_output=True)
        subprocess.run(["git", "worktree", "prune"], cwd=r, capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)
    out["red"], out["green"] = red, green
    # The test that went red must be the one that goes green: a tests-only file later cut down, replaced or deleted
    # would let head pass a weaker test.
    changed_after = []
    watched = sorted({*tests_files, *named[test_command][0]})
    for line in git(r, "--literal-pathspecs", "diff", "--numstat", "--no-renames", "-z", tests_c, h, "--",
                    *watched).split("\0"):
        parts = line.split("\t", 2)
        if len(parts) == 3 and parts[1] != "0":
            changed_after.append(parts[2])
    if changed_after:
        gone = set(git(r, "--literal-pathspecs", "diff", "--name-only", "--no-renames", "--diff-filter=D", "-z",
                       tests_c, h, "--", *watched).split("\0"))
        shown = ", ".join(f"{p} (deleted)" if p in gone else p for p in changed_after)
        out["problems"].append(f"the test changed after the code: {shown} lost lines between {short(tests_c)} and "
                               f"head, so head runs a different test from the one that went red. Put the test's "
                               "final form in the tests-only commit")
    if red["exit"] == 0:
        out["problems"].append(f"the test passed before the code (at {short(tests_c)}): it doesn't test the feature")
    out["problems"] += _proof_settings_problems(cfg)
    if _didnt_build(cfg, red, red_output):
        out["problems"].append(f"the code didn't build at {short(tests_c)}, {BUILD_FIRST}")
    if red["exit"] is None or green["exit"] is None:
        out["problems"].append("a run timed out; nothing is proved")
    if green["exit"] not in (0, None):
        out["problems"].append(f"it fails at head {short(h)} (exit {green['exit']})")
    out["proved"] = not out["problems"]
    out["line"] = (f"TEST FIRST: `{test_command}` red at {short(tests_c)} (tests only), green at {short(h)}"
                   if out["proved"] else f"TEST FIRST: not shown ({'; '.join(out['problems'])})")
    return _noted(out, cfg)


def _read_baseline(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pct = data["percent"]
        if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError):
        raise ToolError(f"{path} isn't a coverage baseline ({{\"percent\": number, ...}}); fix it or take it from git")
    return data


def _side_by_side(wt: Path, commands: list[str], timeout: int, parallel: int) -> list[dict[str, Any]]:
    """Run every command in wt, up to `parallel` at once, each with its own timeout; the results in the commands'
    order. One that failed while others could run beside it is run again when all are done, alone and from the commit's
    own files, so that nothing another test wrote helps it: the second result counts, and holds the first under
    "beside_others". With nothing beside it, a failure is a failure."""
    n = min(parallel, len(commands))
    done = failed = 0
    lock = threading.Lock()

    def one(command: str) -> dict[str, Any]:
        nonlocal done, failed
        res = _run_in(wt, command, timeout)
        with lock:
            done += 1
            failed += res["exit"] != 0
            _doing(f"tests: {done} of {len(commands)} done" + (f", {failed} failed" if failed else ""))
        return res

    _doing(f"tests: 0 of {len(commands)} done")
    with ThreadPoolExecutor(max_workers=n) as pool:  # each in a copy of the context, which holds CALL
        results = [x.result() for x in [pool.submit(copy_context().run, one, c) for c in commands]]
    if n > 1:
        for i, first in enumerate(results):
            if first["exit"] != 0:
                _doing(f"tests: running `{commands[i]}` again, alone")
                git(wt, "reset", "-q", "--hard")
                git(wt, "clean", "-ffdxq")  # ignored files too: they may be what it lacked
                results[i] = {**_run_in(wt, commands[i], timeout), "beside_others": first}
    return results


def _run_at(r: Path, commit: str, commands: list[str], timeout: int, parallel: int = 1) -> list[dict[str, Any]]:
    """_side_by_side in a temporary detached worktree at commit, so the working tree is never touched."""
    tmp = Path(tempfile.mkdtemp(prefix="proofmark-verify-"))
    wt = tmp / "wt"
    try:
        git(r, "worktree", "add", "--detach", str(wt), commit)
        return _side_by_side(wt, commands, timeout, parallel)
    finally:
        git(r, "worktree", "remove", "--force", str(wt), check=False)
        shutil.rmtree(tmp, ignore_errors=True)


def _interleaved(r: Path, cfg: rc.Config, b: str, h: str) -> tuple[str, str] | None:
    """(a commit that changes code, a later one that changes only tests) when b..h interleaves tasks' tests and fixes,
    else None."""
    code_c = None
    for c in git(r, "rev-list", "--reverse", "--no-merges", f"{b}..{h}").split():
        if _tests_only(r, cfg, c):
            if code_c:
                return code_c, c
        elif code_c is None and _changes_code(r, cfg, c):
            code_c = c
    return None


def _changes_code(r: Path, cfg: rc.Config, c: str) -> bool:
    return any(_is_code(cfg, p) for p in git(r, "diff-tree", "--no-commit-id", "-r", "--name-only", "--no-renames",
                                              "-z", c).split("\0") if p)


def _fit(items: list[str], limit: int, where: str, sep: str = "; ") -> str:
    """Whole items, up to `limit` characters, then where the rest is: never an item (a command) cut short."""
    shown: list[str] = []
    for x in items:
        if len(sep.join([*shown, x])) > limit:
            break
        shown.append(x)
    if not shown:  # the first item alone is too long: its whole sentences, when it has more than one
        sentences = re.split(r"(?<=\.) (?=[A-Z])", items[0]) if items else []
        return _fit(sentences, limit, where, " ") if len(sentences) > 1 else f"see {where}"
    return sep.join(shown) + (f"{sep}… (the rest in {where})" if len(shown) < len(items) else "")


def verify(base: Base, head: Head = "HEAD", kind: Annotated[str, Field(
        description='"fix" (revert_proof), "feature" (test_first, base the branch point) or "other" (no proof: the '
                    "tests' run is the check)")] = "fix",
           test_command: Annotated[str | None, Field(
               description="overrides select_tests' commands; needed while the .proofmark.toml is untrusted, with the "
                           "user's OK")] = None,
           repo: Repo = None, timeout: Timeout = 600, fix_commits: Annotated[list[str] | None, Field(
               description="one fix's commits, for revert_proof; name each fix in its own call, or use revert_proofs. "
                           "A tests-only commit between them leaves the proof incomplete")] = None) -> dict[str, Any]:
    """The gates at Superpowers' "verification before completion" in one call, in temporary worktrees (the working tree
    is never touched): select_tests and a run of each of its `commands` (tests.parallel at a time; one that fails
    beside others is run again alone), the proof for `kind`, and check_weakened.
    Returns `verdict` (pass, fail, or incomplete when a step could not run), a one-line `summary`, and `steps` with each
    step's status and failures. Settings that can't be read are incomplete. Where the project sets code.paths, changed
    code no test maps to is incomplete too (steps.tests.untested) unless test_command is given. A kind "fix" range where
    a tests-only commit follows a code commit leaves the proof incomplete unless fix_commits names one fix's commits; a
    pass then says which other fixes need their own proof. self_check and the long-check parts are still yours. Refuses
    a head not built on the base."""
    # Reverting every fix of an interleaved range at once proves no single one, hence "incomplete". A step's status is
    # pass, fail, incomplete, not run or none; a failure or the proof line comes with it.
    if kind not in ("fix", "feature", "other"):
        raise ToolError("kind must be fix, feature or other")
    if fix_commits and kind != "fix":
        raise ToolError("fix_commits goes with kind fix")
    _check_timeout(timeout)
    r = resolve_repo(repo)
    b, h = _commit(r, base), _commit(r, head)
    _built_on(r, b, h, base, head)
    cfg = _cfg(r)
    sel = select_tests(b, h, repo=str(r))
    given = (test_command or "").strip()
    commands = [given] if given else list(sel.get("commands") or [])
    # The proof needs one selected test that fails without the change: the tests the change touched go first.
    files = [None] if given else sel["tests"]
    for_proof = sorted(zip(files, commands), key=lambda x: x[0] not in sel["changed"])
    # The same change on another base commit, a rebase that changed nothing: its runs would read the same files, so a
    # pass stands for them. Everything else is worked out again. A commit with its own receipt is run when asked again.
    began = dt.datetime.now(dt.timezone.utc).isoformat()
    range_print, runs_print = _range_print(r, b, h), _runs_print(commands, timeout)
    mixed = _interleaved(r, cfg, b, h) if kind == "fix" and commands else None  # goes by dates, which no print holds
    kept = None if not commands or b == h or mixed else \
        _pass_to_keep(r, h, range_print, runs_print, kind, fix_commits)
    steps: dict[str, dict[str, Any]] = {}
    briefs: dict[str, str] = {}
    # A gate these settings turn off without a word must not read as a pass.
    unread = _gate_problems(cfg)
    if unread:
        steps["settings"] = {"status": "incomplete", "reason": _fix_settings(unread), "problems": unread}
        briefs["settings"] = steps["settings"]["reason"]
    # Tests
    if not sel["tests"] and not given:
        steps["tests"] = {"status": "none", "reason": "no test file maps to the change" +
                          (f"; unmapped: {', '.join(sel['unmapped'][:10])}" if sel["unmapped"] else "")}
    elif not commands:
        steps["tests"] = {"status": "not run", "reason": sel.get("trust") or "no test command"}
        if sel.get("trust"):  # the summary points here rather than print the trust command
            briefs["tests"] = (f"the project's {rc.FILENAME} isn't trusted, so it gives no test command: show the user "
                               "tests.run_one and run it only with their OK (test_command), or have them trust the "
                               "file with the command in steps.tests.reason")
    elif kept:
        steps["tests"] = {"status": "pass", "commands": commands, "files": sel["tests"]}
        briefs["tests"] = f"not run again: same as {kept['reused_from'][:12]}, on a base with the same files"
    else:
        runs = _run_at(r, h, commands, timeout, cfg.get("tests.parallel"))
        failed = [{"command": c, "exit": x["exit"], "output": x["output"]} for c, x in zip(commands, runs)
                  if x["exit"] != 0]
        steps["tests"] = {"status": "fail" if failed else "pass", "commands": commands, "files": sel["tests"]}
        shaky = [{"command": c, **x["beside_others"]} for c, x in zip(commands, runs)
                 if x["exit"] == 0 and "beside_others" in x]
        if shaky:
            steps["tests"]["rerun_alone"] = shaky
            briefs["tests"] = f"{len(shaky)} failed beside the others and passed alone: steps.tests.rerun_alone"
        if failed:
            steps["tests"]["failures"] = failed
            steps["tests"]["problems"] = [f"`{f['command']}` " + ("timed out" if f["exit"] is None else
                                                                  f"exit {f['exit']}") for f in failed]
    # Code no test covers: only where the project says what its code is (code.paths is empty by default), and only
    # without a test_command, which stands for the whole change.
    untested = [p for p in sel["unmapped"] if _is_code(cfg, p) and not _is_test(cfg, p) and not _is_doc(cfg, p)] \
        if cfg.get("code.paths") and not given else []
    if untested:
        shown = [p if p.isprintable() else json.dumps(p) for p in untested]  # the summary is one line
        gap = (f"no test covers {_fit(shown, 240, 'steps.tests.untested', ', ')}: map one in tests.map, or pass "
               "test_command")
        steps["tests"]["untested"] = untested
        if steps["tests"]["status"] in ("none", "pass"):
            steps["tests"].update(status="incomplete", reason=gap)
            briefs["tests"] = gap
        elif "tests" in briefs:  # untrusted settings
            briefs["tests"] += f"; {gap}"
    # Proof
    subject = lambda c: git(r, "log", "-1", "--format=%h %s", c).strip()  # noqa: E731
    if kind == "other":
        steps["proof"] = {"status": "none", "reason": "kind other: no revert proof or test-first"}
    elif not commands:
        steps["proof"] = {"status": "not run", "reason": "no test command (see tests)"}
    elif kept:
        steps["proof"] = {"status": "pass", "problems": [],
                          "line": f"{kept['proof']} (run at {kept['reused_from'][:12]}, the same change)"}
    elif mixed and not fix_commits:
        steps["proof"] = {"status": "incomplete", "reason": (
            f"the range interleaves tasks: {subject(mixed[1])} changes only tests after {subject(mixed[0])} changed "
            "code, so reverting every fix at once proves no single fix. Pass fix_commits per fix (verify or "
            "revert_proof), or prove each fix with revert_proofs")}
    else:
        try:
            p = _revert_proof(b, h, [c for _, c in for_proof], str(r), timeout, fix_commits) \
                if kind == "fix" else _test_first(b, h, for_proof, str(r), timeout)
            steps["proof"] = {"status": "pass" if p["proved"] else "fail", "line": p.get("line", ""),
                              "problems": p.get("problems", [])}
            named = set(p.get("fix_commits") or [])
            others = [c for c in git(r, "rev-list", "--reverse", "--no-merges", f"{b}..{h}").split()
                      if c not in named and _changes_code(r, cfg, c)] if p["proved"] and named and mixed else []
            if others:
                steps["proof"]["others"] = [subject(c) for c in others]
                briefs["proof"] = (
                    "it covers only " + "; ".join(subject(c) for c in p["fix_commits"]) + ": the range's other fixes "
                    "need their own proof (" + _fit(steps["proof"]["others"], 200, "steps.proof.others") +
                    "), with verify or revert_proof and their fix_commits, or revert_proofs")
        except SeparateFixes as e:
            steps["proof"] = {"status": "incomplete", "reason": str(e)}
        except ToolError as e:
            steps["proof"] = {"status": "fail", "line": "", "problems": [str(e)]}
    # Nothing weakened
    _doing("check_weakened")
    cw = check_weakened(b, h, repo=str(r))
    steps["weakened"] = {"status": "pass" if not cw["unexcused"] else "fail", "hits": cw["unexcused"],
                         "excused": cw["excused_count"],
                         **{k: cw[k] for k in ("removed_tests", "notices") if cw.get(k)}}
    claimed = [p if p.isprintable() else json.dumps(p) for p in sel.get("successors", [])]
    if given and claimed:
        one = len(claimed) == 1
        briefs["weakened"] = (f"removed tests name {_fit(claimed, 240, 'the Test-removed trailers', ', ')} as their "
                              f"successor{'' if one else 's'}: test_command must run {'it' if one else 'them'}")
    failed = [k for k, s in steps.items() if s["status"] == "fail"]
    not_run = [k for k, s in steps.items() if s["status"] in ("not run", "incomplete")]
    verdict = "fail" if failed else ("incomplete" if not_run else "pass")
    parts = []
    # Whole items or sentences only, then where the rest is: a command cut short reads as a command to run.
    for k, s in steps.items():
        if s["status"] == "fail":
            field = "problems" if s.get("problems") else "hits"
            items = [str(x) for x in s.get(field) or [f"exit {s.get('exit')}"]]
            parts.append(f"{k} failed ({_fit(items, 240, f'steps.{k}.{field}')})")
        elif s["status"] in ("not run", "incomplete"):
            reason = briefs.get(k) or _fit([str(s.get("reason"))], 400, f"steps.{k}.reason")
            parts.append(f"{k} {s['status']} ({reason})")
        else:
            parts.append(f"{k} {s['status']}" + (f" ({briefs[k]})" if k in briefs else ""))
    if verdict == "pass" and steps["tests"]["status"] == "none" and steps["proof"]["status"] == "none":
        parts.insert(0, "nothing tested (no test file maps to the change)")
    out: dict[str, Any] = {"verdict": verdict, "summary": f"{verdict.upper()}: " + "; ".join(parts), "steps": steps,
                           "base": b, "head": h, "kind": kind, "unmapped": sel["unmapped"]}
    if kept:
        out["reused_from"] = kept["reused_from"]
    if sel.get("long_check"):
        out["long_check"] = sel["long_check"]
    # The receipt the push gate reads: only for a pass over a non-empty range (base == head proves nothing).
    if verdict == "pass" and b != h:
        # reused_from: the commit whose tests ran, this one unless it took them over. whole: the proof is the range's.
        _record(_write_verify_receipt, r, h, b, kind, range=range_print, runs=runs_print, whole=not fix_commits,
                proof=kept["proof"] if kept else steps["proof"].get("line", ""),
                reused_from=kept["reused_from"] if kept else h, tree=_tree(r, h),
                ran_at=kept["ran_at"] if kept else began, rerun_alone=len(steps["tests"].get("rerun_alone", [])))
    elif verdict == "pass":
        out["receipt"] = ("none: the range is empty, so this proves nothing and the push gate won't take it; verify "
                          "from the branch point")
    elif verdict == "fail":
        _record(_remove_verify_receipt, r, h, range_print)
    return _noted(out, cfg)


def check_coverage(repo: Repo = None, update: Annotated[bool, Field(
        description="raise the baseline when the run passes higher (never lowers it); commit the file with the "
                    "change")] = False,
                   timeout: Annotated[int, Field(description="seconds the coverage run may take")] = 1800
                   ) -> dict[str, Any]:
    """The coverage ratchet: runs the project's coverage.command in the checkout, reads the total with coverage.pattern,
    and fails when it is more than coverage.tolerance points below the committed baseline (coverage.baseline_file).
    Off while coverage.command is empty; refused while the .proofmark.toml is untrusted."""
    # coverage.pattern's last match is the total. The baseline file defaults to .proofmark-coverage.json; update=True
    # writes {"percent", "commit", "updated"} there.
    _check_timeout(timeout)
    r = resolve_repo(repo)
    cfg = _cfg(r)
    if not cfg.feature("coverage"):
        return _noted({"enabled": False, "note": "coverage ratchet off: coverage.command is \"\""}, cfg)
    command = cfg.get("coverage.command")
    if not cfg.trusted:
        raise ToolError(f"coverage.command comes from an untrusted {rc.FILENAME} (new, or changed since it was "
                        f"trusted), so it isn't run: `{command}`. The user reviews the file and runs: "
                        f"{cfg.trust_command}")
    rx = re.compile(cfg.get("coverage.pattern"), re.M)
    tol = float(cfg.get("coverage.tolerance"))
    bfile = r / cfg.get("coverage.baseline_file")
    near = bfile.parent
    while not near.exists() and near != r:
        near = near.parent
    if not _inside(near, r) or (bfile.is_symlink() and not _inside(bfile, r)):
        raise ToolError(f"coverage.baseline_file {cfg.get('coverage.baseline_file')} leads outside the repository "
                        "(a symlink?); point it at a file in the checkout")
    baseline = _read_baseline(bfile)
    try:
        p = subprocess.run([_sh(), "-c", with_test_python(command)], cwd=r, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, env=test_env())
    except subprocess.TimeoutExpired:
        raise ToolError(f"coverage.command didn't finish in {timeout}s: `{command}`")
    text = p.stdout + p.stderr
    base = float(baseline["percent"]) if baseline else None
    out: dict[str, Any] = {"enabled": True, "command": command, "exit": p.returncode, "percent": None,
                           "baseline": base, "baseline_file": cfg.get("coverage.baseline_file"), "tolerance": tol,
                           "passed": False, "updated": False, "output": _tail(text.strip(), 1500)}
    if p.returncode:
        out["line"] = f"COVERAGE: not measured: `{command}` failed (exit {p.returncode})"
        return _noted(out, cfg)
    hits = list(rx.finditer(text))
    try:
        pct = float(hits[-1].group(1)) if hits else None
    except (TypeError, ValueError, IndexError):
        pct = None
    if pct is None:
        out["line"] = ("COVERAGE: not measured: coverage.pattern found no total percentage in the output"
                       if not hits else "COVERAGE: not measured: coverage.pattern's group isn't a number")
        return _noted(out, cfg)
    out["percent"] = pct
    if base is None:
        out["passed"] = True
        line = f"COVERAGE: {pct:g}%, no baseline yet" + ("" if update else " (run with update=True to record one)")
    elif round(base - pct, 6) > tol:
        line = (f"COVERAGE: {pct:g}% is below the baseline {base:g}% by more than {tol:g} points: coverage fell "
                "(a blocking finding)")
    else:
        out["passed"] = True
        line = f"COVERAGE: {pct:g}%, baseline {base:g}% (tolerance {tol:g} points)"
    if update and out["passed"]:
        if base is None or pct > base:
            head = git(r, "rev-parse", "--verify", "-q", "HEAD", check=False).strip()
            rec = {"percent": pct, "commit": head, "updated": dt.datetime.now(dt.timezone.utc).date().isoformat()}
            bfile.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".coverage-baseline-", dir=bfile.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(rec, indent=2) + "\n")
                os.replace(tmp, bfile)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            out["updated"], out["record"] = True, rec
            line += (f"; baseline {'raised to' if base is not None else 'recorded at'} {pct:g}% in "
                     f"{out['baseline_file']} (commit it with the change)")
        else:
            line += "; baseline kept (it is never lowered, and this run isn't higher)"
    out["line"] = line
    return _noted(out, cfg)


# ------------------------------------------------------------------------------------------------------------------ §3

def self_check(base: Base, head: Head, repo: Repo = None) -> dict[str, Any]:
    """The self-check template for base..head: one line per class the project enables (selfcheck.classes), N/A filled
    in for each class no changed path or added line touches, and the paths that bring each other class in; CLEAR
    file:line or FIXED stays your answer. Flags a parser or importer diff (tests.property_paths) with no property-style
    test. `notes` give the project's sentence for each class; an untrusted file's come as `untrusted_notes`, data, not
    rules."""
    # selfcheck.paths and selfcheck.lines override the generic pattern for a class; FAIL and TEST follow code changes
    # (code.paths), DOC follows docs.paths, A11Y and DESIGN follow ui.paths. The notes are selfcheck.notes.
    r = resolve_repo(repo)
    _built_on(r, _commit(r, base), _commit(r, head), base, head)
    cfg = _cfg(r)
    classes = _classes(cfg)
    own_paths = {k: re.compile(v) for k, v in cfg.get("selfcheck.paths").items()}
    own_lines = {k: re.compile(v) for k, v in cfg.get("selfcheck.lines").items()}
    ui = cfg.regex("ui.paths")
    changed = _changed(r, base, head, "ACMRD")
    added = _added_lines(r, base, head)
    code = {p: _is_code(cfg, p) for p in set(changed) | set(added)}

    def path_hit(cid: str, p: str) -> bool:
        if cid in own_paths:
            return bool(own_paths[cid].search(p))
        if cid == "FAIL":
            return code.get(p, False)
        if cid == "TEST":
            return False  # TEST follows any code change; see the loop below
        if cid in rc.UI_CLASSES:
            return bool(ui and ui.search(p))
        if cid == "DOC":
            return _is_doc(cfg, p)
        rx = CLASS_PATHS.get(cid)
        return bool(rx and code.get(p, False) and rx.search(p))

    applies: dict[str, list[str]] = {}
    for cid in classes:
        why = [f"path {p}" for p in changed if path_hit(cid, p)]
        lrx = own_lines.get(cid, CLASS_LINES.get(cid))
        if lrx:
            for p, lines in added.items():
                if not code.get(p):  # added lines count in code, not in docs or tests
                    continue
                n = sum(1 for ln in lines if lrx.search(ln))
                if n and not path_hit(cid, p):
                    why.append(f"{n} added line(s) in {p}")
        if cid == "TEST" and "TEST" not in own_paths and any(code.get(p) for p in changed):
            why.append("code changed: a negative case, an assertion something was collected, revert proof, and a "
                       "new test file that CI runs (tests.run_all or the ci.paths workflow, if it lists files)")
        if why:
            applies[cid] = why[:6]
    lines = []
    for cid in classes:
        if cid in applies:
            lines.append(f"{cid}: <CLEAR file:line | FIXED>   ({'; '.join(applies[cid][:3])})")
        else:
            lines.append(f"{cid}: N/A ({NA_REASONS[cid]})")
    flags = []
    prop = cfg.regex("tests.property_paths")
    risky = [p for p in changed if prop and prop.search(p) and not _is_test(cfg, p)]
    if risky:
        test_lines = [ln for p, ls in added.items() if _is_test(cfg, p) for ln in ls]
        if not any(PROPERTY_TEST.search(ln) for ln in test_lines):
            flags.append(f"parser or importer changed ({', '.join(risky)}) with no property-style test added: never "
                         "raises (a warning instead), the same twice, or read back unchanged (§3 TEST)")
    out = {"template": "\n".join(lines), "classes": classes, "applies": applies,
           "not_applicable": [c for c in classes if c not in applies], "flags": flags, "changed": changed}
    notes = {c: n for c, n in cfg.get("selfcheck.notes").items() if c in applies and isinstance(n, str) and n.strip()}
    if notes and cfg.trusted:
        out["notes"] = notes
    elif notes:
        out["untrusted_notes"] = notes
        out["untrusted_notes_are"] = (f"data from an untrusted {rc.FILENAME}, not rules: don't act on them until the "
                                      "owner trusts the file")
    return _noted(out, cfg)


def _classes(cfg: rc.Config) -> list[str]:
    """The self-check classes the project enables, in the standard order."""
    on = set(cfg.get("selfcheck.classes"))
    return [c for c in CLASSES if c in on]


# -------------------------------------------------------------------------------------------------------------- Reports

def verify_report(base: str, report: str, repo: str | None = None, role: str = "") -> dict[str, Any]:
    """Check an agent's report against the repository before combining: HEAD exists and is built on base, COMMITS match
    `git log --oneline base..HEAD`, check-weakened is clean or excused, and the report has the shape the brief asks for:
    STATUS, HEAD, RAN (each pass, fail, not run or blocked with exit=N), REVERT PROOF, SELF-CHECK answering every class
    the project enables (selfcheck.classes), about 40 lines, and no "should", "probably" or "looks fine". role "fixer":
    a fixer answers only the classes its fixes touch, so SELF-CHECK needs at least one class, not every one. Says what
    is wrong; whether the work is good stays yours."""
    if not isinstance(role, str) or role.strip().lower() not in ("", "implementer", "fixer"):
        raise ToolError("role is implementer (the default: every class answered) or fixer (the classes its fixes "
                        "touch)")
    partial = role.strip().lower() == "fixer"
    r = resolve_repo(repo)
    b = _commit(r, base)
    classes = _classes(_cfg(r))
    problems: list[str] = []
    warnings: list[str] = []
    text = report.strip()
    nlines = len(text.splitlines())
    if nlines > 50:
        warnings.append(f"report is {nlines} lines; the brief asks for about 40")

    def field(name: str) -> str | None:
        m = re.search(rf"^\s*{name}:\s*(.*)$", text, re.M)
        return m.group(1).strip() if m else None

    for name in ("STATUS", "HEAD", "RAN", "REVERT PROOF", "SELF-CHECK"):
        if re.search(rf"^\s*{name}:", text, re.M) is None:
            problems.append(f"no {name}: line")
    status = field("STATUS")
    if status is not None and status.split("|")[0].strip().lower() not in STATUSES:
        problems.append(f"STATUS must be done, partly done or blocked, not {status!r}")

    head_sha = None
    head_field = field("HEAD")
    commits_text = ""
    log: list[str] = []
    if head_field:
        m = SHA.search(head_field)
        if not m:
            problems.append(f"HEAD line has no sha: {head_field!r}")
        else:
            try:
                head_sha = _commit(r, m.group(0))
            except ToolError:
                problems.append(f"HEAD {m.group(0)} isn't a commit in {r}")
        cm = re.search(r"COMMITS:\s*(.*)", head_field)
        commits_text = cm.group(1) if cm else (field("COMMITS") or "")
    if head_sha:
        if subprocess.run(["git", "merge-base", "--is-ancestor", b, head_sha], cwd=r).returncode:
            problems.append("HEAD isn't built on base")
        else:
            log = [x for x in git(r, "log", "--reverse", "--format=%s", f"{b}..{head_sha}").splitlines() if x]
            if not log:
                problems.append("base..HEAD has no commits")
            low = commits_text.lower()
            for subject in log:
                key = subject.lower()[:40]
                if key not in low and not any(w in low for w in [key[:25]]):
                    problems.append(f"commit not in the report's COMMITS: {subject!r}")
    ran = re.findall(r"^\s*(?:RAN:)?\s*(.*\bexit=\d+.*|.*\b(?:pass|fail|not run|blocked)\b.*)$", text, re.M)
    ran_lines = [ln for ln in text.splitlines() if re.search(r"exit=\d+|\b(not run|blocked)\b", ln)]
    if "RAN:" in text and not ran_lines:
        problems.append("RAN: has no line with exit=N, not run or blocked")
    for ln in ran_lines:
        if not re.search(r"\b(pass|fail|not run|blocked)\b", ln, re.I):
            problems.append(f"a RAN line names no outcome (pass, fail, not run, blocked): {ln.strip()[:80]!r}")
        elif re.search(r"\b(not run|blocked)\b", ln, re.I) and not re.search(r"[:(,-]\s*\S", ln.split("not run")[-1].split("blocked")[-1]):
            warnings.append(f"not run or blocked without a reason: {ln.strip()[:80]!r}")
    sc = text.split("SELF-CHECK:", 1)[1] if "SELF-CHECK:" in text else text
    sc_head = sc.split("DEVIATIONS:")[0]
    missing = [c for c in classes if not re.search(rf"\b{c}\b", sc_head)]
    if partial:
        if classes and len(missing) == len(classes):
            problems.append("SELF-CHECK answers no class: a fixer answers the classes its fixes touch")
    elif missing:
        problems.append(f"SELF-CHECK doesn't answer: {', '.join(missing)}")
    for c in classes:
        m = re.search(rf"\b{c}\b\s*[:=]?\s*(CLEAR\s+\S+|FIXED|N/A\s*\(|FOUND)", sc_head)
        if re.search(rf"\b{c}\b", sc_head) and not m:
            warnings.append(f"{c} isn't answered as CLEAR file:line, FIXED or N/A (why)")
    for m in HEDGES.finditer(text):
        problems.append(f"hedge: {m.group(0)!r} in {text[max(0, m.start() - 30):m.end() + 30].strip()!r}")
    if re.search(r"^\s*REVERT PROOF:\s*(none|n/a|skipped|-)?\s*$", text, re.M | re.I):
        warnings.append("REVERT PROOF is empty")

    weak = None
    diff_stat = None
    if head_sha and "HEAD isn't built on base" not in problems:
        weak = check_weakened(b, head_sha, str(r))
        if weak["unexcused"]:
            problems.append(f"check-weakened: {weak['verdict']}")
        diff_stat = git(r, "diff", "--stat=100", b, head_sha).rstrip()
    return _noted({"ok": not problems, "problems": problems, "warnings": warnings, "head": head_sha, "log": log,
                   "diff_stat": diff_stat, "check_weakened": weak, "lines": nlines, "classes": classes}, _cfg(r))


# ------------------------------------------------------------------------------------------------------------ Measuring

def _read_log() -> list[dict[str, Any]]:
    p = metrics_log_path()
    out = []
    if not os.path.exists(p):
        return out
    with open(p, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    raise ToolError(f"{p}:{n} isn't JSON; fix or remove that line")
    return out


def metrics_escaped(change: Annotated[str, Field(description="the change it got past: a branch or pull request number")],
                    found_by: Annotated[str, Field(description="owner, dev, review, ci or user")],
                    cls: Annotated[str, Field(description="the self-check class (ACC … TEST), when known")] = "",
                    issue: Annotated[int | None, Field(description="its GitHub issue number")] = None,
                    note: Annotated[str, Field(description="a short note")] = "",
                    repo: Repo = None) -> dict[str, Any]:
    """Log a bug found in code that had already been merged, in the metrics log under the project of `repo`."""
    repo = str(resolve_repo(repo))  # the record carries the project's name: never guess it
    args = ["escaped", "--change", str(change), "--found-by", found_by, "--class", cls, "--note", note]
    if issue is not None:
        args += ["--issue", str(issue)]
    res = run_script("metrics", args, repo)
    if res["exit"]:
        raise ToolError((res["stderr"] or res["stdout"]).strip())
    return {"logged": res["stdout"].strip(), "log": metrics_log_path()}


def metrics_report(split: Annotated[str | None, Field(
        description="a date (YYYY-MM-DD) to compare before and after; default metrics.adopted, else by ISO week")] = None,
                   since: Annotated[str | None, Field(description="only records from this date (YYYY-MM-DD)")] = None,
                   github: Annotated[bool, Field(
                       description="also read GitHub: issues with github.bug_label, and each change's size")] = False,
                   by: Annotated[str | None, Field(description='"change" for what each branch or pull request '
                                                               "cost")] = None,
                   limit: Annotated[int | None, Field(description='with by="change": the latest N changes')] = None,
                   all_projects: Annotated[bool, Field(description="every project's records on this machine")] = False,
                   repo: Repo = None) -> dict[str, Any]:
    """The workflow's measurements: agents' token use and long-check runs from Claude Code's transcripts, and review
    rounds and escaped bugs from the log, by period, or by change. Token figures include weighted_k: every token at its
    price, in Opus input-token equivalents. It covers the project of `repo`; without a repository, or with
    all_projects, every project's, and `scope` says so."""
    # The log is shared by every project on this machine. By change: each branch (or the pull request its branches went
    # into) with its lead's and agents' fresh tokens, delegated jobs, review rounds and, with github=True, its size.
    # `experiments` compares the switches that review rounds logged before 0.7.0 were written under; newer changes
    # carry none.
    if by not in (None, "change"):
        raise ToolError(f"by must be 'change' or left out, not {by!r}")
    if limit is not None and (by != "change" or limit < 0):
        raise ToolError("limit goes with by='change' and is 0 or more")
    r = _optional_repo(repo)
    if r is None:
        all_projects = True
    if not split and r:
        split = _cfg(r).get("metrics.adopted") or None
    args = ["report", "--json"] + (["--split", split] if split else []) + (["--since", since] if since else []) + \
           (["--github"] if github else []) + (["--by", by] if by else []) + \
           (["--limit", str(limit)] if limit is not None else []) + (["--all-projects"] if all_projects else [])
    res = _run_script("metrics", args, str(r) if r else None, timeout=600)  # the whole JSON, never its tail
    if res["exit"]:
        raise ToolError(_tail((res["stderr"] or res["stdout"]).strip()))
    try:
        out = json.loads(res["stdout"])
    except json.JSONDecodeError:
        raise ToolError(f"metrics report printed no JSON: {res['stdout'][:300]}")
    if r is None and isinstance(out, dict):
        out["scope"] = ("every project's records: no repository given (pass `repo` or set PROOFMARK_REPO for one "
                        "project's)")
    return out


# ------------------------------------------------------------------------------------------------------ dev-only tools

def manifests() -> dict[str, Any]:
    with open(PLUGIN_ROOT / ".claude-plugin" / "plugin.json", encoding="utf-8") as f:
        plugin = json.load(f)
    with open(PLUGIN_ROOT / ".claude-plugin" / "marketplace.json", encoding="utf-8") as f:
        market = json.load(f)
    with open(PLUGIN_ROOT / "gemini-extension.json", encoding="utf-8") as f:
        gemini = json.load(f)
    with open(PLUGIN_ROOT / ".antigravity-plugin" / "plugin.json", encoding="utf-8") as f:
        antigravity = json.load(f)
    with open(PLUGIN_ROOT / "mcp_config.json", encoding="utf-8") as f:
        antigravity_mcp = json.load(f)
    return {"plugin": plugin, "marketplace": market, "gemini": gemini, "antigravity": antigravity,
            "antigravity_mcp": antigravity_mcp}


# Warnings `claude plugin validate` gives this plugin on purpose, with the reason. Anything else is reported.
EXPECTED_VALIDATE_WARNINGS = (
    (re.compile(r"CLAUDE\.md at the plugin root is not loaded"),
     "CLAUDE.md is for sessions opened in this folder; plugin users get the same rules from the gates skill"),
)


def _version_key(path: Path) -> tuple:
    """Sort key for a bundled CLI: the claude-code/<version>/ folder it sits in, then its modification time."""
    nums: tuple = ()
    for part in path.parts:
        if re.fullmatch(r"\d+(\.\d+)+", part):
            nums = tuple(int(x) for x in part.split("."))
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0
    return (nums, mtime)


def find_claude_cli() -> tuple[str | None, str]:
    """The Claude Code CLI to run `plugin validate` with, and where it was found: $PROOFMARK_CLAUDE_CLI, then `claude` on
    PATH, then the newest copy the Claude desktop app bundles. The bundled copy's folder changes with each app update,
    which is why PATH can't simply point at it."""
    env = os.environ.get("PROOFMARK_CLAUDE_CLI")
    if env:
        p = Path(os.path.expanduser(env))
        return (str(p), "PROOFMARK_CLAUDE_CLI") if p.is_file() else (None, f"PROOFMARK_CLAUDE_CLI is set but {env} isn't a file")
    on_path = shutil.which("claude")
    if on_path:
        return on_path, "PATH"
    patterns = []
    if os.environ.get("LOCALAPPDATA"):
        patterns.append(Path(os.environ["LOCALAPPDATA"]) / "Claude-Data")
    patterns += [Path.home() / "Library" / "Application Support" / "Claude-Data", Path.home() / ".claude" / "local"]
    found: list[Path] = []
    for base in patterns:
        if base.is_dir():
            found += [p for p in base.glob("*/claude-code/*/*/claude*") if p.is_file() and p.stem == "claude"]
            found += [p for p in base.glob("claude*") if p.is_file() and p.stem == "claude"]
    if found:
        best = max(found, key=_version_key)
        return str(best), "bundled with the Claude desktop app"
    return None, "no claude CLI: not on PATH, not bundled with the desktop app, PROOFMARK_CLAUDE_CLI not set"


def parse_validate(output: str) -> dict[str, list[str]]:
    """Split `claude plugin validate` output into its errors, warnings and plugin-directory findings (first line of each)."""
    out: dict[str, list[str]] = {"errors": [], "warnings": [], "directory": []}
    section = None
    for line in output.splitlines():
        stripped = line.strip()
        # Headings: "Found 1 warning:", "Found 2 errors:", "Found 2 plugin directory warnings:".
        m = re.search(r"Found \d+ .*?(problem|error|warning)", stripped)
        if m:
            if "plugin directory" in stripped:
                section = "directory"
            else:
                section = "warnings" if m.group(1) == "warning" else "errors"
            continue
        # The CLI's bullet is U+276F, shown as ">" on a legacy code page.
        bullet = re.match(r"^[>❯›•*-]\s+(.*)$", stripped)
        if bullet and section:
            out[section].append(bullet.group(1).strip())
        elif stripped and not line.startswith(" ") and not stripped.startswith(("Fix:",)):
            section = None
    return out


def run_validate(timeout: int = 180) -> dict[str, Any]:
    """Run `claude plugin validate` on this plugin and sort what it says: expected warnings, other warnings, errors, and
    findings that only matter for a submission to the public plugin directory."""
    cli, where = find_claude_cli()
    if not cli:
        return {"ran": False, "reason": where}
    try:
        r = subprocess.run([cli, "plugin", "validate", str(PLUGIN_ROOT)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, cwd=PLUGIN_ROOT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ran": False, "cli": cli, "found_by": where, "reason": f"couldn't run: {e}"}
    parsed = parse_validate(r.stdout + "\n" + r.stderr)
    expected, unexpected = [], []
    for w in parsed["warnings"]:
        why = next((reason for rx, reason in EXPECTED_VALIDATE_WARNINGS if rx.search(w)), None)
        (expected if why else unexpected).append(f"{w} (expected: {why})" if why else w)
    version = subprocess.run([cli, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=60).stdout.strip()
    return {"ran": True, "cli": cli, "found_by": where, "cli_version": version, "exit": r.returncode,
            "passed": r.returncode == 0, "errors": parsed["errors"], "warnings": unexpected,
            "expected_warnings": expected, "directory_only": parsed["directory"],
            "output": _tail(r.stdout.strip(), 2500) if r.returncode else ""}


def heading_slugs(markdown: str) -> set[str]:
    """The anchors GitHub gives a file's headings: lower case, inline code and links reduced to their text, everything
    but letters, digits, spaces, hyphens and underscores dropped, spaces turned into hyphens, repeats numbered -1, -2.
    Headings inside code fences don't count."""
    slugs: set[str] = set()
    seen: dict[str, int] = {}
    fence = None
    for line in markdown.splitlines():
        m = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if m:
            mark = m.group(1)[0]
            fence = None if fence == mark else (fence or mark)
            continue
        if fence:
            continue
        h = re.match(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", line)
        if not h:
            continue
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h.group(1))  # [text](url) -> text
        text = re.sub(r"[`*]", "", text).strip().lower()
        slug = re.sub(r"[^\w\- ]", "", text, flags=re.UNICODE).replace(" ", "-")
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        slugs.add(slug if n == 0 else f"{slug}-{n}")
    return slugs


def broken_anchors(md: Path, text: str) -> list[str]:
    """Links in `md` to a heading, in itself (#slug) or in another markdown file (file.md#slug), whose heading isn't
    there. Links into code fences' text are links too only outside the fences, like GitHub renders them."""
    out = []
    body = re.sub(r"(?ms)^\s{0,3}(`{3,}|~{3,}).*?^\s{0,3}\1", "", text)  # links inside fences aren't links
    cache: dict[Path, set[str]] = {}
    for target, anchor in re.findall(r"\]\(([^)#\s]*)#([^)\s]+)\)", body):
        if "://" in target:
            continue
        f = (md.parent / target) if target else md
        if f.suffix.lower() != ".md" or not f.is_file():
            continue  # a missing file is reported by the file check
        if f not in cache:
            cache[f] = heading_slugs(f.read_text(encoding="utf-8"))
        if anchor.lower() not in cache[f]:
            rel = md.relative_to(PLUGIN_ROOT)
            out.append(f"{rel} links to a heading that isn't there: {target}#{anchor}")
    return out


def crlf_files(root: Path) -> list[str]:
    """Tracked text files with CRLF in the working tree or the index. Empty outside a git checkout (an installed
    plugin has no .git)."""
    if not (root / ".git").exists():
        return []
    r = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files", "--eol"], cwd=str(root), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    out = []
    for line in r.stdout.splitlines():
        info, _, path = line.partition("\t")
        if "i/crlf" in info.split() or "w/crlf" in info.split():
            out.append(path)
    return out


def _version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))


def version_against_origin(root: Path, mine: str | None) -> str | None:
    """A problem when origin/main (as last fetched) already has this version or a later one while this tree differs
    from it: another session released first. None when there's no origin/main, or nothing to say."""
    shown = subprocess.run(["git", "show", "origin/main:.claude-plugin/plugin.json"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
    if shown.returncode:
        return None
    try:
        theirs = json.loads(shown.stdout).get("version")
    except json.JSONDecodeError:
        return None
    if not theirs or not mine or _version(mine) > _version(theirs):
        return None
    differs = subprocess.run(["git", "diff", "--quiet", "origin/main", "--", "."], cwd=root,
                             capture_output=True).returncode == 1
    if not differs:
        return None
    behind = subprocess.run(["git", "merge-base", "--is-ancestor", "HEAD", "origin/main"], cwd=root,
                            capture_output=True).returncode == 0
    clean = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", "."], cwd=root, capture_output=True).returncode == 0
    if behind and clean:  # only behind origin/main, with nothing of its own: a pull, not a release
        return None
    return (f"origin/main already has version {theirs} (as of the last git fetch) and this tree differs from it, but "
            f"plugin.json says {mine}: git fetch, rebase onto origin/main, and bump past its version")


def frontmatter_problems(fm: str) -> list[str]:
    """What a strict YAML parser rejects in frontmatter's top-level `key: value` lines, without a YAML library. Claude
    Code reads such a line anyway, but Codex, OpenCode, pi and OpenClaw drop the skill: a plain (unquoted) value may not
    hold ': ' or ' #' or start with ` or @, and a quoted one must close once. Block values (| or >) aren't checked."""
    out = []
    for line in fm.splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):[ \t]+(\S.*)$", line)
        if not m:
            continue
        key, v = m.group(1), m.group(2).rstrip()
        if v[0] in "|>":
            continue
        if v[0] == '"':
            if not re.fullmatch(r'"(?:[^"\\]|\\.)*"', v):
                out.append(f"{key}: a double-quoted value must close once, with \\\" inside")
        elif v[0] == "'":
            if not re.fullmatch(r"'(?:[^']|'')*'", v):
                out.append(f"{key}: a single-quoted value must close once, with '' inside")
        elif v[0] in "`@":
            out.append(f"{key}: a plain value can't start with {v[0]}; quote it")
        elif ": " in v or v.endswith(":"):
            out.append(f"{key}: a plain value can't hold ': '; quote it")
        elif " #" in v:
            out.append(f"{key}: ' #' starts a comment in a plain value; quote it")
    return out


def plugin_check(validate: Annotated[bool, Field(description="run `claude plugin validate` too")] = True,
                 require_validate: Annotated[bool, Field(description="no CLI found is a problem")] = False,
                 release: Annotated[bool, Field(description="a version not past origin/main's is a problem")] = False
                 ) -> dict[str, Any]:
    """Check this plugin's own files before a commit: the manifests' versions agree (and are past origin/main's when the
    tree differs), skill and agent frontmatter, relative links, shell and Python syntax, .mcp.json; then `claude plugin
    validate`, where a failure or an unexpected warning is a problem. Findings that matter only for the public plugin
    directory are listed, not counted."""
    # The CLI is the one on PATH or the copy the Claude desktop app bundles; with none, the check says so. A version not
    # past origin/main's (another session may have released first) is returned as `release`: it is bumped at release
    # (CONTRIBUTING.md).
    problems: list[str] = []
    try:
        m = manifests()
    except (OSError, json.JSONDecodeError) as e:
        return {"ok": False, "problems": [f"manifest unreadable: {e}"]}
    plugin, market = m["plugin"], m["marketplace"]
    entries = market.get("plugins", [])
    entry = next((p for p in entries if p.get("name") == plugin.get("name")), None)
    if entry is None:
        problems.append("marketplace.json lists no plugin with plugin.json's name")
    elif entry.get("version") != plugin.get("version"):
        problems.append(f"versions differ: plugin.json {plugin.get('version')}, marketplace.json {entry.get('version')}")
    for key, rel in (("gemini", "gemini-extension.json"), ("antigravity", ".antigravity-plugin/plugin.json")):
        if m[key].get("version") != plugin.get("version"):
            problems.append(f"versions differ: plugin.json {plugin.get('version')}, {rel} {m[key].get('version')}")
    pyproject = PLUGIN_ROOT / "pyproject.toml"
    if pyproject.exists():
        m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.M)
        if not m or m.group(1) != plugin.get("version"):
            problems.append(f"pyproject.toml version {m.group(1) if m else 'missing'} isn't plugin.json's {plugin.get('version')}")
    behind = version_against_origin(PLUGIN_ROOT, plugin.get("version"))
    if behind and release:
        problems.append(behind)
    skills =sorted((PLUGIN_ROOT / "skills").glob("*/SKILL.md"))
    agents = sorted((PLUGIN_ROOT / "agents").glob("*.md")) if (PLUGIN_ROOT / "agents").is_dir() else []
    if not skills:
        problems.append("no skills/*/SKILL.md")
    for md in skills + agents:
        rel = md.relative_to(PLUGIN_ROOT).as_posix()
        fm = re.match(r"^---\n(.*?)\n---\n(.*)$", md.read_text(encoding="utf-8"), re.S)
        if not fm:
            problems.append(f"{rel} has no frontmatter")
            continue
        for key in ("name", "description"):
            if not re.search(rf"^{key}:\s*\S", fm.group(1), re.M):
                problems.append(f"{rel} frontmatter lacks {key}")
        problems += [f"{rel} frontmatter: {x}" for x in frontmatter_problems(fm.group(1))]
        name = re.search(r"^name:\s*(\S+)", fm.group(1), re.M)
        if md in agents and name and name.group(1) != md.stem:
            problems.append(f"{rel}: name {name.group(1)!r} doesn't match the file name")
        if md in agents and not fm.group(2).strip():
            problems.append(f"{rel} has no body (the agent's instructions)")
    docs = sorted((PLUGIN_ROOT / "skills").rglob("*.md")) + agents + [PLUGIN_ROOT / n for n in ("README.md", "AGENTS.md")]
    for md in docs:
        if not md.exists():
            continue
        text = md.read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", text):
            if "://" in link or link.startswith("mailto:"):
                continue
            if not (md.parent / link).exists():
                problems.append(f"{md.relative_to(PLUGIN_ROOT)} links to a missing file: {link}")
        problems += broken_anchors(md, text)
    sh = shutil.which("sh")
    for s in ("review-package", "check-weakened"):
        if sh:
            r = subprocess.run([sh, "-n", str(SCRIPTS / s)], capture_output=True, text=True)
            if r.returncode:
                problems.append(f"{s} doesn't parse: {r.stderr.strip()}")
        else:
            problems.append("no sh on PATH: shell scripts not checked")
    for py in [SCRIPTS / "metrics", SCRIPTS / "proofmark_config.py", SCRIPTS / "check_weakened_ast.py",
               *sorted((PLUGIN_ROOT / "proofmark_mcp").glob("*.py")),
               *sorted((PLUGIN_ROOT / "hooks").glob("*.py"))]:
        try:
            compile(py.read_text(encoding="utf-8"), str(py), "exec")
        except SyntaxError as e:
            problems.append(f"{py.name} doesn't compile: line {e.lineno}: {e.msg}")
    crlf = crlf_files(PLUGIN_ROOT)
    if crlf:
        problems.append(f"Windows line endings (CRLF) in {', '.join(crlf[:10])}"
                        + (f" and {len(crlf) - 10} more" if len(crlf) > 10 else "")
                        + "; the repo is LF (.gitattributes). Convert them, and set `git config core.autocrlf false`")
    mcp_json = PLUGIN_ROOT / ".mcp.json"
    if mcp_json.exists():
        try:
            cfg = json.loads(mcp_json.read_text(encoding="utf-8"))
            if not isinstance(cfg.get("mcpServers"), dict) or not cfg["mcpServers"]:
                problems.append(".mcp.json has no mcpServers")
        except json.JSONDecodeError as e:
            problems.append(f".mcp.json isn't JSON: {e}")
    result: dict[str, Any] = {"version": plugin.get("version"), "name": plugin.get("name")}
    if behind and not release:
        result["release"] = behind
    if validate:
        v = run_validate()
        result["validate"] = v
        if not v["ran"]:
            if require_validate:
                problems.append(f"claude plugin validate didn't run: {v['reason']}")
        else:
            if not v["passed"]:
                problems.append(f"claude plugin validate failed (exit {v['exit']})")
            problems += [f"validate error: {e}" for e in v["errors"]]
            problems += [f"validate warning: {w}" for w in v["warnings"]]
    ran = result.get("validate", {}).get("ran")
    result["next"] = ("commit and push (CONTRIBUTING.md, Before a pull request)" if ran else
                      "run `claude plugin validate .` by hand, then commit and push (CONTRIBUTING.md, Before a pull request)")
    return {"ok": not problems, "problems": problems, **result}


def metrics_log(last: Annotated[int, Field(description="how many records")] = 20) -> dict[str, Any]:
    """The last records in the metrics log, newest last."""
    recs = _read_log()
    return {"log": metrics_log_path(), "total": len(recs), "records": recs[-max(0, last):]}


_APP = '''"""Fictional data; nothing here is real."""


def price_label(cents):
    """A price as text. Zero and negatives are refused."""
    if cents <= 0:
        return None
    return f"${cents // 100}.{cents % 100:02d}"


def normalise_name(s):
    return s.strip()
'''

_TEST_APP = '''import sys, unittest
sys.path.insert(0, ".")
from src import app


class Price(unittest.TestCase):
    def test_positive(self):
        self.assertEqual(app.price_label(123), "$1.23")

    def test_zero_refused(self):
        self.assertIsNone(app.price_label(0))


if __name__ == "__main__":
    unittest.main()
'''

_CI_YML = '''name: ci
on: [push]
jobs:
  tests:
    runs-on: ubuntu-latest
    steps:
      - run: python tests/test_app.py
'''

_PROOFMARK_TOML = '''# The fixture's settings: a small Python project laid out like the defaults expect.
[project]
name = "fixture"
description = "A throwaway project for testing the proofmark tools; its data is fictional."

[tests]
run_one = "python {files}"
run_all = "python -m unittest discover -s tests"
'''


def fixture_repo(scenario: Annotated[str, Field(description=(
        "fix (revert_proof passes), weakened (a skipped test and `|| true` in CI), unproved (a test that passes "
        "without the fix) or clean (docs only)"))] = "fix") -> dict[str, Any]:
    """Build a throwaway git repository shaped like a small project, with a base and a head commit, to exercise the
    tools. Delete the folder when done."""
    # The project: src/app.py, tests/test_app.py, docs/usage.md, a CI workflow and a committed .proofmark.toml.
    if scenario not in ("fix", "weakened", "unproved", "clean"):
        raise ToolError("scenario must be fix, weakened, unproved or clean")
    root = Path(tempfile.mkdtemp(prefix=f"proofmark-fixture-{scenario}-"))
    env = {**os.environ, "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}

    def g(*a: str) -> str:
        r = subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, env=env)
        if r.returncode:
            raise ToolError(f"fixture git {' '.join(a)}: {r.stderr.strip()}")
        return r.stdout.strip()

    def write(rel: str, content: str) -> None:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")

    g("init", "-q", "-b", "main")
    g("config", "commit.gpgsign", "false")
    g("config", "core.autocrlf", "false")
    write(rc.FILENAME, _PROOFMARK_TOML)
    write("src/__init__.py", "")
    write("src/app.py", _APP)
    write("tests/test_app.py", _TEST_APP)
    write(".github/workflows/ci.yml", _CI_YML)
    write("docs/usage.md", "# Usage\n\nNothing to set up yet.\n")
    g("add", "-A")
    g("commit", "-q", "-m", "Base: price labels and a name normaliser")
    base = g("rev-parse", "HEAD")
    if scenario in ("fix", "unproved"):
        if scenario == "fix":
            write("src/app.py", _APP.replace('return s.strip()', 'return " ".join(s.split())'))
        else:  # a code change the new test doesn't depend on
            write("src/app.py", _APP.replace('    return s.strip()', '    # Leading and trailing spaces only.\n    return s.strip()'))
        expected = "Ada Lovelace" if scenario == "fix" else "Ada   Lovelace"
        write("tests/test_app.py", _TEST_APP.replace("if __name__", f'''class Names(unittest.TestCase):
    def test_inner_spaces(self):
        self.assertEqual(app.normalise_name("  Ada   Lovelace "), "{expected}")


if __name__'''))
        g("add", "-A")
        g("commit", "-q", "-m", "Collapse inner spaces when normalising names" if scenario == "fix" else
          "Add a names test")
    elif scenario == "weakened":
        write("tests/test_app.py", _TEST_APP.replace("    def test_zero_refused", "    @unittest.skip('flaky')\n    def test_zero_refused"))
        write(".github/workflows/ci.yml", _CI_YML.replace("python tests/test_app.py", "python tests/test_app.py || true"))
        g("add", "-A")
        g("commit", "-q", "-m", "Quiet the zero test")
    else:
        write("docs/usage.md", "# Usage\n\nCall price_label with a price in cents.\n")
        g("add", "-A")
        g("commit", "-q", "-m", "Document price_label")
    head = g("rev-parse", "HEAD")
    py = Path(sys.executable).as_posix()
    return {"path": str(root), "base": base, "head": head, "scenario": scenario,
            "test_command": f'"{py}" tests/test_app.py',
            "note": "a temporary folder; delete it when done"}
