"""The checks the Sanguity workflow can do without judgment, as plain functions.

Each function here is registered as an MCP tool by server.py. They are plain so tests can call them directly. The
`repo` argument is a Sanguity checkout or worktree; when it is None, $RATCHET_REPO is used. Every function returns a
JSON-friendly dict and raises ToolError for a wrong input, so the client sees the reason rather than a traceback.

The tools come from DeterminismAudit.md, section 3: H1 revert_proof, H2 select_tests, H7 verify_report, H8 metrics_next
and findings-driven metrics_round, M5 risk lines in review_package, M6 self_check, M9 excused check-weakened hits.
Nothing here writes to the repository: revert_proof works in a temporary worktree, and the metrics tools write only
the metrics log.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN_ROOT / "skills" / "workflow" / "scripts"
CLASSES = ("ACC", "ENC", "IN", "OUT", "NET", "CFG", "FAIL", "DATA", "A11Y", "DESIGN", "DOC", "TEST")
STATUSES = ("done", "partly done", "blocked")
OUTCOMES = ("pass", "fail", "not run", "blocked")
HEDGES = re.compile(r"\b(should|probably|looks fine|seems to|seems like|presumably|likely)\b", re.I)
SHA = re.compile(r"\b[0-9a-f]{7,40}\b")

# M5: paths where review depth follows risk (SKILL §6 step 2).
RISKS = (
    ("auth", re.compile(r"server/(auth|session|login|security|need)", re.I)),
    ("share links", re.compile(r"share", re.I)),
    ("phone receiver", re.compile(r"phone|watch", re.I)),
    ("importers", re.compile(r"import|normali[sz]", re.I)),
    ("data mutation", re.compile(r"server/db\.py|delete|undo|migrat|backup|export", re.I)),
    ("CI", re.compile(r"^\.github/")),
    ("test helpers", re.compile(r"^tests/(conftest|helpers?|netguard|_|browser_check)")),
)
GUARD = re.compile(r"^\s*(if not |if .* is None|raise |need\(|return (None|False|\[\]|\{\})\b|abort\(|HTTPException|assert )")

# H2: paths to the test files that judge them (SKILL §4). The server/x.py -> tests/test_x.py rule is in code.
TEST_RULES = (
    (re.compile(r"^www/css/"), ("tests/test_css_tokens.py", "tests/test_palette.py"), "www/css changed"),
    (re.compile(r"^docs/|\.md$"), ("tests/test_doc_places.py",), "docs changed"),
    (re.compile(r"^\.github/workflows/check\.yml$"), ("tests/test_ci_changes.py",), "check.yml changed"),
)
ROUTE_OR_COLUMN = re.compile(
    r"@(app|router|api)\.(get|post|put|patch|delete|route|api_route)\(|APIRouter|add_api_route|\bneed\(|"
    r"\bSCHEMA\b|FIELDS\b|CREATE TABLE|ALTER TABLE|ADD COLUMN"
)

# M6: which self-check classes a changed path or added line brings in.
CLASS_PATHS = {
    "ACC": re.compile(r"server/.*(auth|session|login|share|phone|calendar|need)|server/app|server/routes", re.I),
    "ENC": re.compile(r"atrest|server/db\.py|server/.*log", re.I),
    "IN": re.compile(r"import|upload|phone|watch|fhir|settings|normali[sz]", re.I),
    "OUT": re.compile(r"csv|pdf|export|www/.*\.js$|render|template", re.I),
    "NET": re.compile(r"server/net\.py", re.I),
    "CFG": re.compile(r"settings|config", re.I),
    "FAIL": re.compile(r"^server/"),
    "DATA": re.compile(r"delete|undo|backup|export|job|server/db\.py", re.I),
    "A11Y": re.compile(r"^www/.*\.(html|js|css)$"),
    "DESIGN": re.compile(r"^www/.*\.(html|js|css)$"),
    "DOC": re.compile(r"^docs/|\.md$|^www/.*\.html$|help", re.I),
}
CLASS_LINES = {
    "ACC": re.compile(r"@(app|router|api)\.\w+\(|\bneed\(|share|token|secret", re.I),
    "ENC": re.compile(r"atrest|encrypt|decrypt|log(ger|ging)?\.(info|warning|error|debug)|SCHEMA|CREATE TABLE", re.I),
    "IN": re.compile(r"request\.(files|form|json)|UploadFile|json\.loads|zipfile|csv\.reader|xml|parse", re.I),
    "OUT": re.compile(r"Content-Disposition|HTMLResponse|csv\.writer|innerHTML|textContent|\bel\(|filename", re.I),
    "NET": re.compile(r"httpx|requests\.|urllib|socket\.|aiohttp|net\.\w+\(", re.I),
    "CFG": re.compile(r"getenv|environ|settings\.|config\.|\.env\b", re.I),
    "FAIL": re.compile(r"\bexcept\b|\bor \w+\(\)|\bor \[\]|\bor \{\}|\bor None\b|^\s*pass$", re.I),
    "DATA": re.compile(r"delete|unlink|rmtree|DROP |remove\(|undo|thread|background", re.I),
}
PROPERTY_TEST = re.compile(r"hypothesis|@given|for .* in .*(cases|samples|inputs)|random|roundtrip|round_trip|twice|never_raises|"
                           r"malformed|fuzz", re.I)
IMPORTER = re.compile(r"server/.*(import|normali[sz])", re.I)

# The lines check-weakened prints above each group of hits.
HEADERS = re.compile(r"^(Skips or suppressions added|CI commands whose failure is ignored|Broad excepts added|Test files deleted|"
                     r"CI lines removed|check-weakened: nothing found)")
MAX_OUTPUT = 4000


def _tail(s: str, n: int = MAX_OUTPUT) -> str:
    return s if len(s) <= n else "…" + s[-n:]


def metrics_log_path() -> str:
    return os.path.expanduser(os.environ.get("RATCHET_METRICS_LOG", "~/.claude/sanguity-metrics.jsonl"))


def resolve_repo(repo: str | None) -> Path:
    """The checkout a tool works in: the argument, else $RATCHET_REPO. Must be inside a git work tree."""
    raw = repo or os.environ.get("RATCHET_REPO")
    if not raw:
        raise ToolError("no repository: pass `repo` (a Sanguity checkout or worktree) or set RATCHET_REPO")
    p = Path(os.path.expanduser(raw))
    if not p.is_dir():
        raise ToolError(f"repo isn't a directory: {raw}")
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=p, capture_output=True, text=True)
    if r.returncode:
        raise ToolError(f"{raw} isn't inside a git work tree: {r.stderr.strip()}")
    return Path(r.stdout.strip())


def git(repo: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise ToolError(f"git {' '.join(args)} failed in {repo}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def _commit(repo: Path, ref: str) -> str:
    """The commit a caller's ref names. The tools resolve a caller's ref here before git sees it (the scripts that
    run_script starts check their own): a ref starting with "-" would be read as an option (`--output=<file>` writes
    a file), so it is refused."""
    if not isinstance(ref, str) or not ref or ref.startswith("-"):
        raise ToolError(f"not a git ref: {ref!r}")
    r = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=repo, capture_output=True, text=True)
    if r.returncode:
        raise ToolError(f"no such commit in {repo}: {ref}")
    return r.stdout.strip()


def _sh() -> str:
    sh = shutil.which("sh")
    if not sh:
        raise ToolError("no `sh` on PATH; the plugin's scripts are POSIX shell (on Windows, Git for Windows provides one)")
    return sh


def run_script(name: str, args: list[str] | None = None, repo: str | None = None, timeout: int = 300) -> dict[str, Any]:
    """Run one of the plugin's scripts (review-package, check-weakened, metrics) in the repository and return its exit code
    and output. The shell scripts run with `sh`; metrics runs with this server's Python."""
    args = args or []
    if name not in ("review-package", "check-weakened", "metrics"):
        raise ToolError("name must be review-package, check-weakened or metrics")
    script = SCRIPTS / name
    cmd = [sys.executable, str(script), *args] if name == "metrics" else [_sh(), str(script), *args]
    cwd = resolve_repo(repo) if name != "metrics" else PLUGIN_ROOT
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError(f"{name} didn't finish in {timeout}s")
    return {"script": name, "args": args, "exit": r.returncode, "stdout": _tail(r.stdout), "stderr": _tail(r.stderr)}


# ---------------------------------------------------------------------------------------------------------------- §6 step 1

def _changed(repo: Path, base: str, head: str, filt: str = "ACMR") -> list[str]:
    return [p for p in git(repo, "diff", "--name-only", f"--diff-filter={filt}", base, head).splitlines() if p]


def _added_lines(repo: Path, base: str, head: str, path: str | None = None) -> dict[str, list[str]]:
    """Added lines per file in base..head."""
    args = ["diff", "-U0", base, head, "--"] + ([path] if path else [])
    out: dict[str, list[str]] = {}
    cur = None
    for line in git(repo, *args).splitlines():
        if line.startswith("+++ "):
            cur = line[6:] if line.startswith("+++ b/") else line[4:]
            out.setdefault(cur, [])
        elif line.startswith("+") and not line.startswith("+++") and cur is not None:
            out[cur].append(line[1:])
    return out


def _removed_lines(repo: Path, base: str, head: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    cur = None
    for line in git(repo, "diff", "-U0", base, head).splitlines():
        if line.startswith("--- "):
            cur = line[6:] if line.startswith("--- a/") else line[4:]
        elif line.startswith("+++ "):
            if line.startswith("+++ b/"):
                cur = line[6:]
            out.setdefault(cur, [])
        elif line.startswith("-") and not line.startswith("---") and cur is not None:
            out.setdefault(cur, []).append(line[1:])
    return out


def review_package(base: str, head: str, out: str | None = None, repo: str | None = None) -> dict[str, Any]:
    """Write the review file for base..head (the commits, files and diff with 12 lines of context) and return its path,
    plus the risk lines reviewers scale their depth by: risky paths touched, and every deleted guard line with the commits
    that added it (`git log -S`). Refuses an unknown commit, a head not built on the base, or an empty range."""
    r = resolve_repo(repo)
    b, h = _commit(r, base), _commit(r, head)
    if not out:
        # The script's own default is $TMPDIR, which under an MSYS shell is a path only that shell can open.
        out = str(Path(tempfile.gettempdir()) / f"review-{b[:7]}-{h[:7]}.md")
    res = run_script("review-package", [base, head, Path(out).as_posix()], str(r))
    if res["exit"]:
        raise ToolError((res["stderr"] or res["stdout"]).strip() or f"review-package exited {res['exit']}")
    m = re.match(r"(.*) \((\d+) lines\)\s*$", res["stdout"].strip(), re.S)
    path, lines = (m.group(1), int(m.group(2))) if m else (res["stdout"].strip(), None)
    files = _changed(r, base, head, "ACMRD")
    risks = []
    for name, rx in RISKS:
        hit = [p for p in files if rx.search(p)]
        if hit:
            risks.append({"risk": name, "paths": hit})
    guards = []
    for path_, lines_ in _removed_lines(r, base, head).items():
        for line in lines_:
            if GUARD.match(line) and len(guards) < 20:
                needle = line.strip()
                log = git(r, "log", "-S", needle, "--format=%h %s", "-n", "5", base, "--", path_, check=False)
                guards.append({"path": path_, "line": needle, "added_by": [x for x in log.splitlines() if x]})
    return {
        "path": out if m else path, "lines": lines, "base": b, "head": h,
        "commits": [x for x in git(r, "log", "--reverse", "--format=%h %s", f"{base}..{head}").splitlines() if x],
        "files": files, "risks": risks, "deleted_guards": guards,
        "note": "Depth follows risk: each risk listed gets the deep pass. A deleted guard that a fix added is a finding "
                "unless the report says why it can go.",
    }


# ------------------------------------------------------------------------------------------------------------------ §4

def check_weakened(base: str, head: str = "HEAD", repo: str | None = None) -> dict[str, Any]:
    """Run check-weakened on base..head: skips and suppressions added, `|| true` in CI, broad excepts in server/, deleted
    test files, removed CI lines, more assertions removed than added. A hit whose line carries `weakened: <reason>` is
    excused; every other hit is a blocking finding until the report gives its reason."""
    r = resolve_repo(repo)
    _commit(r, base), _commit(r, head)
    res = run_script("check-weakened", [base, head], str(r))
    if res["exit"] not in (0, 1):
        raise ToolError((res["stderr"] or res["stdout"]).strip() or f"check-weakened exited {res['exit']}")
    hits = [ln for ln in res["stdout"].splitlines() if ln.strip() and not HEADERS.match(ln)]
    excused = [h for h in hits if re.search(r"weakened:\s*\S", h)]
    unexcused = [h for h in hits if h not in excused]
    return {
        "exit": res["exit"], "clean": res["exit"] == 0, "unexcused": unexcused, "excused": excused,
        "output": res["stdout"].rstrip(),
        "verdict": "clean" if res["exit"] == 0 else ("all hits excused" if not unexcused else f"{len(unexcused)} hit(s) need a reason"),
    }


def select_tests(base: str, head: str, repo: str | None = None) -> dict[str, Any]:
    """The test files a diff touches, from the workflow's lookup table: server/x.py gives tests/test_x.py; www/css gives
    the tokens and palette tests; docs give test_doc_places; check.yml gives test_ci_changes; a route or column change
    gives test_security_refresh; changed tests run themselves. Only files that exist at head are listed. CI judges the
    full suite."""
    r = resolve_repo(repo)
    _commit(r, base), _commit(r, head)
    at_head = set(git(r, "ls-tree", "-r", "--name-only", head).splitlines())
    changed = _changed(r, base, head)
    reasons: dict[str, list[str]] = {}
    unmapped: list[str] = []

    def add(test: str, why: str) -> bool:
        if test in at_head:
            reasons.setdefault(test, []).append(why)
            return True
        return False

    added = _added_lines(r, base, head)
    for p in changed:
        hit = False
        if re.match(r"^tests/test_.*\.py$", p):
            hit = add(p, "changed test file")
        m = re.match(r"^server/([\w]+)\.py$", p)
        if m:
            for test in sorted(x for x in at_head if re.match(rf"^tests/test_{re.escape(m.group(1))}(_\w+)?\.py$", x)):
                hit = add(test, f"{p} changed") or hit
        for rx, tests, why in TEST_RULES:
            if rx.search(p):
                for t in tests:
                    hit = add(t, why) or hit
        if p.startswith("server/") and any(ROUTE_OR_COLUMN.search(ln) for ln in added.get(p, [])):
            hit = add("tests/test_security_refresh.py", f"{p} adds a route, need() or column") or hit
        if not hit and not p.startswith("www/"):
            unmapped.append(p)
    www = [p for p in changed if p.startswith("www/")]
    tests = sorted(reasons)
    out = {
        "tests": tests, "reasons": reasons, "unmapped": unmapped, "changed": changed,
        "commands": [f'python {t} > "$SCRATCH/{Path(t).stem}.log" 2>&1; echo exit=$?' for t in tests],
    }
    if www:
        out["browser"] = ("www/ changed: run `python tests/browser_check.py --part <name>` for the affected part "
                          "(`--parts` lists them). Agents run only their own new checks; the lead runs every part once per "
                          "combined branch, four at a time.")
    if unmapped:
        out["note"] = "unmapped paths have no test file in the table; say so in the report (not run, with the reason)"
    return out


def revert_proof(base: str, head: str, test_command: str, repo: str | None = None, timeout: int = 600) -> dict[str, Any]:
    """Prove a fix's test bites, without touching the working tree. In a temporary worktree at head, every non-test file
    the diff changed is put back to its base version (added files removed) and the test command must fail; then the
    worktree is restored to head and the command must pass. Returns the REVERT PROOF line for the report. Tests are the
    files under tests/."""
    r = resolve_repo(repo)
    b, h = _commit(r, base), _commit(r, head)
    if not test_command.strip():
        raise ToolError("test_command is empty")
    changed = _changed(r, b, h, "ACMRD")
    code = [p for p in changed if not p.startswith("tests/")]
    tests = [p for p in changed if p.startswith("tests/")]
    if not code:
        raise ToolError("the diff changes no non-test file, so there is no fix to revert")
    tmp = Path(tempfile.mkdtemp(prefix="revert-proof-"))
    wt = tmp / "wt"
    sh = _sh()

    def run() -> dict[str, Any]:
        try:
            p = subprocess.run([sh, "-c", test_command], cwd=wt, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"exit": None, "output": f"didn't finish in {timeout}s"}
        return {"exit": p.returncode, "output": _tail((p.stdout + p.stderr).strip(), 1500)}

    try:
        git(r, "worktree", "add", "--detach", str(wt), h)
        in_base = set(git(r, "ls-tree", "-r", "--name-only", b).splitlines())
        for p in code:
            if p in in_base:
                git(wt, "checkout", b, "--", p)
            else:
                (wt / p).unlink(missing_ok=True)
        reverted = run()
        git(wt, "reset", "--hard", h)
        git(wt, "clean", "-fdq")
        restored = run()
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=r, capture_output=True)
        subprocess.run(["git", "worktree", "prune"], cwd=r, capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)

    red = reverted["exit"] not in (0, None)
    green = restored["exit"] == 0
    proved = red and green
    problems = []
    if reverted["exit"] == 0:
        problems.append("the test passes with the fix reverted: it doesn't bite (a finding)")
    if reverted["exit"] is None or restored["exit"] is None:
        problems.append("a run timed out; nothing is proved")
    if restored["exit"] not in (0, None):
        problems.append(f"the test fails on head too (exit {restored['exit']}): fix the test or the code first")
    caveats = []
    new = [p for p in code if p not in in_base]
    if new and red:
        caveats.append(f"new files removed for the red run ({', '.join(new)}): an import error also counts as red, so check "
                       "the failure is the assertion you meant")
    if not tests:
        caveats.append("no test file changed in this diff; the proof uses an existing test")
    short = ", ".join(Path(p).name for p in code[:4]) + (" …" if len(code) > 4 else "")
    line = (f"REVERT PROOF: `{test_command}` red with {short} reverted (exit {reverted['exit']}), green restored "
            f"(exit {restored['exit']}); main tree untouched") if proved else \
           f"REVERT PROOF: not shown ({'; '.join(problems)})"
    return {"proved": proved, "line": line, "reverted": reverted, "restored": restored, "reverted_files": code,
            "test_files_kept": tests, "problems": problems, "caveats": caveats}


# ------------------------------------------------------------------------------------------------------------------ §3

def self_check(base: str, head: str, repo: str | None = None) -> dict[str, Any]:
    """The twelve-class self-check template for a diff, with N/A filled in for every class no changed path or added line
    touches, and the paths that bring each remaining class in. CLEAR file:line or FIXED stays the author's answer. Flags
    an importer or normaliser diff that adds no property-style test."""
    r = resolve_repo(repo)
    _commit(r, base), _commit(r, head)
    changed = _changed(r, base, head, "ACMRD")
    added = _added_lines(r, base, head)
    applies: dict[str, list[str]] = {}
    for cid in CLASSES:
        why = []
        rx = CLASS_PATHS.get(cid)
        if rx:
            why += [f"path {p}" for p in changed if rx.search(p)]
        lrx = CLASS_LINES.get(cid)
        if lrx:
            for p, lines in added.items():
                if not p.startswith(("server/", "www/")):  # added lines count in code, not in docs or tests
                    continue
                n = sum(1 for ln in lines if lrx.search(ln))
                if n and (not rx or not rx.search(p)):
                    why.append(f"{n} added line(s) in {p}")
        if cid == "TEST" and any(not p.startswith(("docs/", "tests/")) and not p.endswith(".md") for p in changed):
            why.append("code changed: a negative case, an assertion something was collected, revert proof")
        if why:
            applies[cid] = why[:6]
    na_reason = {
        "ACC": "no route, need(), share link, phone or calendar path changed", "ENC": "no column, atrest or logging change",
        "IN": "no untrusted input path changed", "OUT": "no output path changed", "NET": "net.py and no outside request",
        "CFG": "no settings code changed", "FAIL": "no server code changed", "DATA": "no delete, undo, export or job code",
        "A11Y": "no page changed", "DESIGN": "no page changed", "DOC": "no docs, help or page text changed",
        "TEST": "only docs or tests changed",
    }
    lines = []
    for cid in CLASSES:
        if cid in applies:
            lines.append(f"{cid}: <CLEAR file:line | FIXED>   ({'; '.join(applies[cid][:3])})")
        else:
            lines.append(f"{cid}: N/A ({na_reason[cid]})")
    flags = []
    imp = [p for p in changed if IMPORTER.search(p)]
    if imp:
        test_lines = [ln for p, ls in added.items() if p.startswith("tests/") for ln in ls]
        if not any(PROPERTY_TEST.search(ln) for ln in test_lines):
            flags.append(f"importer or normaliser changed ({', '.join(imp)}) with no property-style test added: never raises "
                         "(a warning instead), the same twice, or read back unchanged (§3 TEST)")
    return {"template": "\n".join(lines), "applies": applies, "not_applicable": [c for c in CLASSES if c not in applies],
            "flags": flags, "changed": changed}


# -------------------------------------------------------------------------------------------------------------- Reports

def verify_report(base: str, report: str, repo: str | None = None) -> dict[str, Any]:
    """Check an agent's report against the repository before combining: HEAD exists and is built on base, COMMITS match
    `git log --oneline base..HEAD`, check-weakened is clean or excused, and the report has the shape the brief asks for:
    STATUS, HEAD, RAN (each pass, fail, not run or blocked with exit=N), REVERT PROOF, SELF-CHECK with all twelve classes,
    about 40 lines, and no "should", "probably" or "looks fine". Says what is wrong; whether the work is good stays yours."""
    r = resolve_repo(repo)
    b = _commit(r, base)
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
    missing = [c for c in CLASSES if not re.search(rf"\b{c}\b", sc_head)]
    if missing:
        problems.append(f"SELF-CHECK doesn't answer: {', '.join(missing)}")
    for c in CLASSES:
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
    return {"ok": not problems, "problems": problems, "warnings": warnings, "head": head_sha, "log": log,
            "diff_stat": diff_stat, "check_weakened": weak, "lines": nlines}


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


def metrics_next(change: str) -> dict[str, Any]:
    """What the workflow's §6 says to do next for a change, from the logged rounds: stop when a round found nothing
    gating, a remove-surface pass after round 3, tell the owner when round 5 still gates, and a class failing two rounds in
    a row means a new approach and a test for it."""
    rounds = sorted([r for r in _read_log() if r.get("kind") == "round" and str(r.get("change")) == str(change)],
                    key=lambda r: (r["round"], r.get("at", "")))
    rules: list[str] = []
    if not rounds:
        rules.append("No round logged for this change. Round 1 covers every class in §3; depth follows risk (§6 step 2).")
        return {"change": str(change), "rounds": [], "next": rules}
    last = rounds[-1]
    n, g = last["round"], last.get("gating", 0)
    if g == 0:
        rules.append(f"Stop: round {n} found nothing that gates (§6 step 8). Land it (§5).")
    else:
        rules.append(f"Round {n} left {g} gating finding(s): fix with one agent given the whole list, then one scoped "
                     f"re-review as round {n + 1} (§6 step 6).")
        if n >= 5:
            rules.append("Round 5 or later still gates: tell the owner before going on (§6 step 8).")
        elif n >= 3:
            rules.append(f"After round {n}, do a remove-surface pass before round {n + 1} (§6 step 8).")
    if len(rounds) >= 2:
        repeated = sorted(set(rounds[-1].get("classes", [])) & set(rounds[-2].get("classes", [])))
        if repeated:
            rules.append(f"Class(es) {', '.join(repeated)} failed in rounds {rounds[-2]['round']} and {n}: change approach or "
                         "model, and write a test that matches the bug (§6 steps 7 and 8).")
    return {"change": str(change), "rounds": [{k: r.get(k) for k in ("round", "gating", "other", "confirmed", "rejected",
                                                                      "unresolved", "fix_induced", "tests_added", "classes", "at")}
                                               for r in rounds], "next": rules}


def metrics_round(change: str, round: int, gating: int | None = None, other: int | None = None, confirmed: int = 0,
                  rejected: int = 0, unresolved: int = 0, fix_induced: int = 0, tests_added: int = 0, classes: str = "",
                  note: str = "", findings: list[dict[str, Any]] | None = None, role: str = "", model: str = "",
                  effort: str = "") -> dict[str, Any]:
    """Log one review round after its findings are sorted (§6 step 5), then say what §6 asks for next. Give the counts, or
    give `findings` and the counts are derived: each finding has `verdict` (confirmed, rejected or unresolved), `gates`
    (bool), `class` (ACC … TEST), `fix_induced` (bool: in code the previous round's fixes added), `test_added` (bool)
    and `found_by`: the model, or list of models, that reported it (e.g. "opus", ["opus", "gemini-4-carbon-high"]).
    role, model and effort say who reviewed (the `models` tool's pick, e.g. pr-review, opus, high). The report then
    shows, per model, what its rounds found and how many findings only it found, so models.json can follow results."""
    by_model = None
    if findings is not None:
        conf = [f for f in findings if str(f.get("verdict", "")).lower() == "confirmed"]
        gating = sum(1 for f in conf if f.get("gates"))
        other = len(conf) - gating
        confirmed, rejected = len(conf), sum(1 for f in findings if str(f.get("verdict", "")).lower() == "rejected")
        unresolved = sum(1 for f in findings if str(f.get("verdict", "")).lower() == "unresolved")
        fix_induced = sum(1 for f in conf if f.get("fix_induced"))
        tests_added = sum(1 for f in findings if f.get("test_added"))
        classes = ",".join(sorted({str(f.get("class", "")).upper() for f in conf if f.get("gates") and f.get("class")}))
        by_model = {}
        for f in findings:
            who = f.get("found_by") or []
            who = [who] if isinstance(who, str) else who
            if not isinstance(who, list) or not all(isinstance(x, str) and x.strip() for x in who):
                raise ToolError(f"found_by is a model name or a list of them, not {f.get('found_by')!r}")
            who = sorted({x.strip() for x in who})
            v = str(f.get("verdict", "")).lower()
            for w in who:
                c = by_model.setdefault(w, {"found": 0, "confirmed": 0, "gating": 0, "rejected": 0, "only_it": 0})
                c["found"] += 1
                if v == "confirmed":
                    c["confirmed"] += 1
                    c["gating"] += 1 if f.get("gates") else 0
                    c["only_it"] += 1 if len(who) == 1 else 0
                elif v == "rejected":
                    c["rejected"] += 1
    if gating is None or other is None:
        raise ToolError("give gating and other, or findings")
    args = ["round", "--change", str(change), "--round", str(round), "--gating", str(gating), "--other", str(other),
            "--confirmed", str(confirmed), "--rejected", str(rejected), "--unresolved", str(unresolved),
            "--fix-induced", str(fix_induced), "--tests-added", str(tests_added), "--classes", classes, "--note", note,
            "--role", role, "--model", model, "--effort", effort]
    if by_model:
        args += ["--by-model", json.dumps(by_model)]
    res = run_script("metrics", args)
    if res["exit"]:
        raise ToolError((res["stderr"] or res["stdout"]).strip())
    return {"logged": res["stdout"].strip(), "log": metrics_log_path(), "next": metrics_next(change)["next"]}


def metrics_escaped(change: str, found_by: str, cls: str = "", issue: int | None = None, note: str = "") -> dict[str, Any]:
    """Log a bug found in code that had already been merged. found_by is owner, dev, review, ci or user; cls is the
    self-check class (ACC … TEST) when known; issue is its GitHub number."""
    args = ["escaped", "--change", str(change), "--found-by", found_by, "--class", cls, "--note", note]
    if issue is not None:
        args += ["--issue", str(issue)]
    res = run_script("metrics", args)
    if res["exit"]:
        raise ToolError((res["stderr"] or res["stdout"]).strip())
    return {"logged": res["stdout"].strip(), "log": metrics_log_path()}


def metrics_report(split: str | None = None, since: str | None = None, github: bool = False, by: str | None = None,
                   limit: int | None = None) -> dict[str, Any]:
    """The workflow's measurements: agents' token use and full browser-check runs from Claude Code's transcripts, review
    rounds and escaped bugs from the log, and with github=True the count of bug issues. split compares before and after a
    date (YYYY-MM-DD); without it, by ISO week. by="change" reports cost per change instead: each branch (or the pull
    request its branches went into) with its lead's and agents' fresh tokens, Antigravity jobs, review rounds and, with
    github=True, its size; limit keeps the latest N changes in the list."""
    if by not in (None, "change"):
        raise ToolError(f"by must be 'change' or left out, not {by!r}")
    if limit is not None and (by != "change" or limit < 0):
        raise ToolError("limit goes with by='change' and is 0 or more")
    args = ["report", "--json"] + (["--split", split] if split else []) + (["--since", since] if since else []) + \
           (["--github"] if github else []) + (["--by", by] if by else []) + \
           (["--limit", str(limit)] if limit is not None else [])
    res = run_script("metrics", args, timeout=600)
    if res["exit"]:
        raise ToolError((res["stderr"] or res["stdout"]).strip())
    try:
        return json.loads(res["stdout"])
    except json.JSONDecodeError:
        raise ToolError(f"metrics report printed no JSON: {res['stdout'][:300]}")


# ------------------------------------------------------------------------------------------------------ dev-only tools

def manifests() -> dict[str, Any]:
    with open(PLUGIN_ROOT / ".claude-plugin" / "plugin.json", encoding="utf-8") as f:
        plugin = json.load(f)
    with open(PLUGIN_ROOT / ".claude-plugin" / "marketplace.json", encoding="utf-8") as f:
        market = json.load(f)
    return {"plugin": plugin, "marketplace": market}


# Warnings `claude plugin validate` gives this plugin on purpose, with the reason. Anything else is reported.
EXPECTED_VALIDATE_WARNINGS = (
    (re.compile(r"CLAUDE\.md at the plugin root is not loaded"),
     "CLAUDE.md is for sessions opened in this folder; plugin users get the same rule from the workflow skill"),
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
    """The Claude Code CLI to run `plugin validate` with, and where it was found: $RATCHET_CLAUDE_CLI, then `claude` on
    PATH, then the newest copy the Claude desktop app bundles. The bundled copy's folder changes with each app update,
    which is why PATH can't simply point at it."""
    env = os.environ.get("RATCHET_CLAUDE_CLI")
    if env:
        p = Path(os.path.expanduser(env))
        return (str(p), "RATCHET_CLAUDE_CLI") if p.is_file() else (None, f"RATCHET_CLAUDE_CLI is set but {env} isn't a file")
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
    return None, "no claude CLI: not on PATH, not bundled with the desktop app, RATCHET_CLAUDE_CLI not set"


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


def plugin_check(validate: bool = True, require_validate: bool = False) -> dict[str, Any]:
    """Check this plugin's own files before a commit: the three versions agree and, when the tree differs from
    origin/main, are past its version (another session may have released first), every skill and agent file has its
    frontmatter (name, description) and each agent a body, every relative link in the markdown resolves, the shell scripts
    parse (`sh -n`), the Python compiles, and .mcp.json parses. Then, unless validate is false, runs `claude plugin
    validate` with the CLI on PATH or the copy the Claude desktop app bundles: a failed validation or a warning not known
    to be expected is a problem. Findings that only matter for the public plugin directory are listed, not counted. When
    no CLI is found the check says so; require_validate makes that a problem."""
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
    pyproject = PLUGIN_ROOT / "pyproject.toml"
    if pyproject.exists():
        m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.M)
        if not m or m.group(1) != plugin.get("version"):
            problems.append(f"pyproject.toml version {m.group(1) if m else 'missing'} isn't plugin.json's {plugin.get('version')}")
    behind = version_against_origin(PLUGIN_ROOT, plugin.get("version"))
    if behind:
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
    for py in [SCRIPTS / "metrics", *sorted((PLUGIN_ROOT / "ratchet_mcp").glob("*.py"))]:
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
    result["next"] = ("commit and push (README, Changing it)" if ran else
                      "run `claude plugin validate .` by hand, then commit and push (README, Changing it)")
    return {"ok": not problems, "problems": problems, **result}


def metrics_log(last: int = 20) -> dict[str, Any]:
    """The last records in the metrics log, newest last."""
    recs = _read_log()
    return {"log": metrics_log_path(), "total": len(recs), "records": recs[-max(0, last):]}


_SERVER_X = '''"""Fictional records; nothing here is real."""


def dose_label(mg):
    """A dose as text. Zero and negatives are refused."""
    if mg <= 0:
        return None
    return f"{mg} mg"


def normalise_name(s):
    return s.strip()
'''

_TEST_X = '''import sys, unittest
sys.path.insert(0, ".")
from server import x


class Dose(unittest.TestCase):
    def test_positive(self):
        self.assertEqual(x.dose_label(5), "5 mg")

    def test_zero_refused(self):
        self.assertIsNone(x.dose_label(0))


if __name__ == "__main__":
    unittest.main()
'''

_CHECK_YML = '''name: check
on: [push]
jobs:
  tests:
    runs-on: ubuntu-latest
    steps:
      - run: python tests/test_x.py
'''


def fixture_repo(scenario: str = "fix") -> dict[str, Any]:
    """Build a throwaway git repository shaped like Sanguity (server/x.py, tests/test_x.py, check.yml) with a base and a
    head commit, to exercise the tools. Scenarios: `fix` (head fixes a bug and adds the test that fails on base, so
    revert_proof passes), `weakened` (head skips a test and adds `|| true` to CI, so check_weakened hits), `unproved` (head
    adds a test that passes without the fix, so revert_proof fails), `clean` (docs only). Delete the folder when done."""
    if scenario not in ("fix", "weakened", "unproved", "clean"):
        raise ToolError("scenario must be fix, weakened, unproved or clean")
    root = Path(tempfile.mkdtemp(prefix=f"sanguity-fixture-{scenario}-"))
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
        p.write_text(content, encoding="utf-8")

    g("init", "-q", "-b", "main")
    g("config", "commit.gpgsign", "false")
    write("server/__init__.py", "")
    write("server/x.py", _SERVER_X)
    write("tests/test_x.py", _TEST_X)
    write(".github/workflows/check.yml", _CHECK_YML)
    write("docs/database.md", "# Database\n\nNo tables yet.\n")
    g("add", "-A")
    g("commit", "-q", "-m", "Base: dose labels and a name normaliser")
    base = g("rev-parse", "HEAD")
    if scenario in ("fix", "unproved"):
        if scenario == "fix":
            write("server/x.py", _SERVER_X.replace('return s.strip()', 'return " ".join(s.split())'))
        else:  # a code change the new test doesn't depend on
            write("server/x.py", _SERVER_X.replace('    return s.strip()', '    # Leading and trailing spaces only.\n    return s.strip()'))
        expected = "Ada Lovelace" if scenario == "fix" else "Ada   Lovelace"
        write("tests/test_x.py", _TEST_X.replace("if __name__", f'''class Names(unittest.TestCase):
    def test_inner_spaces(self):
        self.assertEqual(x.normalise_name("  Ada   Lovelace "), "{expected}")


if __name__'''))
        g("add", "-A")
        g("commit", "-q", "-m", "Collapse inner spaces when normalising names" if scenario == "fix" else
          "Add a names test")
    elif scenario == "weakened":
        write("tests/test_x.py", _TEST_X.replace("    def test_zero_refused", "    @unittest.skip('flaky')\n    def test_zero_refused"))
        write(".github/workflows/check.yml", _CHECK_YML.replace("python tests/test_x.py", "python tests/test_x.py || true"))
        g("add", "-A")
        g("commit", "-q", "-m", "Quiet the zero test")
    else:
        write("docs/database.md", "# Database\n\nOne table: doses.\n")
        g("add", "-A")
        g("commit", "-q", "-m", "Document the doses table")
    head = g("rev-parse", "HEAD")
    py = Path(sys.executable).as_posix()
    return {"path": str(root), "base": base, "head": head, "scenario": scenario,
            "test_command": f'"{py}" tests/test_x.py',
            "note": "a temporary folder; delete it when done"}


AUDIT_STATUS = {
    "H1": "revert_proof tool", "H2": "select_tests tool", "H3": "a PreToolUse hook in Sanguity's repo settings (not this server)",
    "H4": "a PreToolUse hook in Sanguity's repo settings (not this server)", "H5": "permission rules in Sanguity's repo settings",
    "H6": "permission rules in Sanguity's repo settings", "H7": "verify_report tool",
    "H8": "metrics_round accepts findings; metrics_next tool", "H9": "a SessionStart hook in Sanguity's repo settings",
    "M1": "a test in Sanguity", "M2": "a test in Sanguity", "M3": "a test in Sanguity", "M4": "an issue form in Sanguity",
    "M5": "review_package returns risks and deleted_guards", "M6": "self_check tool",
    "M7": "not done: a saved workflow with finding schemas", "M8": "not done: agent definitions", "M9": "check_weakened excuses "
    "`weakened: <reason>` hits", "M10": "a test in Sanguity", "L1": "not done", "L2": "not done", "L3": "a GitHub setting",
    "L4": "not done", "L5": "not done", "L6": "plugin_check tool (dev endpoint)", "L7": "a SessionStart hook in Sanguity",
}


def audit_status() -> dict[str, Any]:
    """Each candidate in DeterminismAudit.md section 3 (H1 … L7) with the instruction it replaces, the mechanism the audit
    proposed, and what implements it today: a tool on this server, a rule that belongs in Sanguity's own repository, or
    not done."""
    path = PLUGIN_ROOT / "DeterminismAudit.md"
    rows = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\|\s*([HML]\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", line)
            if m:
                rows.append({"id": m.group(1), "instruction": m.group(2), "mechanism": m.group(3),
                             "status": AUDIT_STATUS.get(m.group(1), "unknown")})
    return {"audit": str(path), "items": rows,
            "tools_here": sorted({v.split(" tool")[0].split(" returns")[0].split(" accepts")[0].split(" excuses")[0]
                                  for v in AUDIT_STATUS.values() if "tool" in v or "returns" in v or "accepts" in v or "excuses" in v})}
