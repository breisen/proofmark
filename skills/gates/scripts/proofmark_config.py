#!/usr/bin/env python3
"""A project's proofmark settings: its committed .proofmark.toml merged over generic defaults. Standard library only.

  proofmark_config.py show [--repo P] [--json]   every setting, where it came from, and any problems
  proofmark_config.py get KEY [--repo P]         one value: text as is, a list one item per line, a table as JSON
  proofmark_config.py check [--repo P]           exit 1 when the file has problems (unknown keys, wrong types, bad regexes)
  proofmark_config.py trust [--repo P] [--yes]   show every command the file sets, then trust it (records its hash)

Trust: a .proofmark.toml comes from whoever wrote the repository, so the commands it sets (COMMAND_KEYS) are untrusted
until the user approves them with `trust`. The trust store holds the sha256 of each approved file's content (line
endings and a byte-order mark aside), so every clone and worktree of the same file is trusted and any edit makes it
untrusted again. The store is ~/.config/proofmark/trusted.json on every platform; PROOFMARK_TRUST_FILE overrides it.
With no .proofmark.toml there is nothing to trust: the defaults are proofmark's own.

Project values live in .proofmark.toml at the repository root (committed). Machine values live in PROOFMARK_* environment
variables (never committed); where both exist the variable wins (PROOFMARK_DEV_DEPLOY over deploy.dev_command,
PROOFMARK_DEV_URL over deploy.dev_url, PROOFMARK_TRANSCRIPTS over metrics.transcripts). With no .proofmark.toml every value
is a default.

Imported, it gives load(repo) -> Config, find_root(start) -> Path, and for trust COMMAND_KEYS, file_hash(root),
is_trusted(root), trust(root) and trust_file(). The MCP server loads this same file (one
source of truth), and reads it per call, from the call's repository: one server serves many projects.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import tomllib
from pathlib import Path
from typing import Any

FILENAME = ".proofmark.toml"
NOT_TOML = "is not valid TOML, so nothing it sets can be shown or used, and it can't be trusted: fix the file first"
NO_FILE_NOTE = f"no {FILENAME}; using defaults"

# The self-check classes. The ids are stable: metrics, models.json, lean briefs and review rounds use them.
CLASS_IDS = ("ACC", "ENC", "IN", "OUT", "NET", "CFG", "FAIL", "DATA", "A11Y", "DESIGN", "DOC", "TEST")
UI_CLASSES = ("A11Y", "DESIGN")
DEFAULT_CLASSES = [c for c in CLASS_IDS if c not in UI_CLASSES]

# Keys whose empty value means "work it out from git".
DERIVED_KEYS = ("project.name", "project.github_repo", "project.default_branch")

# An environment variable that, when set and not empty, wins over the key. A list key's variable holds its items
# separated by os.pathsep (":", ";" on Windows); an int key's must be a whole number in range, or it is ignored.
ENV_OVERRIDES = {"deploy.dev_command": "PROOFMARK_DEV_DEPLOY", "deploy.dev_url": "PROOFMARK_DEV_URL",
                 "metrics.transcripts": "PROOFMARK_TRANSCRIPTS",
                 # how many parts or tests this machine runs at once is the machine's, not a project rule
                 "tests.parallel": "PROOFMARK_TESTS_PARALLEL",
                 "long_check.parallel": "PROOFMARK_LONG_CHECK_PARALLEL"}

# The longest a delegated job may run, in minutes (delegate.timeout_minutes and delegate_start's argument).
MAX_TIMEOUT_MINUTES = 24 * 60

# Hosts whose remote URLs give project.github_repo. Another host (GitLab, GitHub Enterprise, a local path) leaves it
# "", so GitHub isn't asked about a repository that only shares the owner/name.
GITHUB_HOSTS = ("github.com", "ssh.github.com", "www.github.com")

# The coverage line coverage.py prints ("TOTAL ... 95%") and Jest/istanbul's text summary ("All files |  85.5 | ..."),
# with one group capturing the total percentage.
COVERAGE_PATTERN = r"(?m)^(?:TOTAL\s(?:.*\s)?(?=[\d.]+%\s*$)|All files\s*\|\s*(?=[\d.]+\s*\|))(\d+(?:\.\d+)?)"

# Paths that take untrusted input (parsers, importers, uploads, normalisers): a deep review pass and one
# property-style test by default.
INPUT_PATHS = r"(pars(e|er|ing)|import(er|s)?[/._]|upload|normali[sz])"

DEFAULTS: dict[str, Any] = {
    "project": {
        "name": "",
        "description": "",
        "github_repo": "",
        "default_branch": "",
    },
    "docs": {
        "map": ["README.md", "CONTRIBUTING.md"],
        "paths": ["docs/", "*.md"],
        "code_graph_dir": "",
    },
    "rules": {
        "file": "CONTRIBUTING.md",
        "extra": [],
        "fictional_data": True,
    },
    "code": {
        "paths": [],
        "broad_catch_pattern": r"except *(\(.*)?(Exception|BaseException)|except *:",
    },
    "tests": {
        "dirs": ["tests/"],
        "files": r"^tests/(.*/)?test_[^/]*\.py$",
        "run_one": "python -m pytest {files}",
        "run_all": "python -m pytest",
        "map": [{"source": r"^(src/|lib/)?(.*/)?(?P<name>\w+)\.py$", "tests": "tests/**/test_{name}*.py"}],
        "rules": [],
        "line_rules": [],
        "mentions": True,
        "assert_pattern": r"(self\.assert|\bassert\b|expect\()",
        "skip_patterns": ["@skip", "pytest.mark.skip", r"\.skip\(", "xfail"],
        "property_paths": INPUT_PATHS,
        "build_failure_pattern": "",
        "parallel": 4,
    },
    "long_check": {
        "command": "",
        "list_parts": "",
        "parallel": 4,
        "paths": "",
        "run_pattern": "",
    },
    "coverage": {
        "command": "",
        "pattern": COVERAGE_PATTERN,
        "baseline_file": ".proofmark-coverage.json",
        "tolerance": 0.1,
    },
    "ui": {
        "paths": "",
        "viewports": [375, 1280],
        "screenshot_widths": [375, 1280],
        "a11y_check": "",
    },
    "selfcheck": {
        "classes": list(DEFAULT_CLASSES),
        "paths": {},
        "lines": {},
        "notes": {},
    },
    "review": {
        "actors": ["anonymous visitor", "signed-in user", "admin", "whoever controls untrusted input"],
        "risks": [
            {"name": "auth", "paths": "(auth|login|session|token|permission)"},
            {"name": "data", "paths": "(migration|schema|models?)[/._]"},
            {"name": "ci", "paths": r"^\.github/"},
            {"name": "test helpers", "paths": "^tests/.*(conftest|helpers?|fixtures?)"},
            {"name": "input", "paths": INPUT_PATHS},
        ],
        "guard_pattern": r"^\s*(raise|throw\b|if not|assert|return .*(40[134]|forbidden|unauthori[sz]ed))",
        "risk_classes": ["ACC", "IN", "OUT", "NET", "ENC"],
        "areas": [],
        "remove_surface_round": 3,
        "tell_owner_round": 5,
        "max_rounds": 5,
    },
    "changelog": {
        "file": "CHANGELOG.md",
        "section": "## [Unreleased]",
    },
    "git": {
        "merge_method": "rebase",
        "open_prs": "ask",
        "pr_base": "",
    },
    "github": {
        "milestones": False,
        "backlog_milestone": "Backlog",
        "bug_label": "bug",
        "backlog_labels": ["polish", "pre-existing"],
        "severity_labels": ["security", "privacy", "safety"],
        "tracking_issue": 0,
    },
    "ci": {
        "paths": [".github/workflows/"],
        "command_pattern": "(run:|script:|python |pytest|npm |make )",
    },
    "shared_files": [],
    "schema": {
        "numbered_steps": False,
        "doc": "",
    },
    "metrics": {
        "adopted": "",
        "transcripts": [],
        "targets": {
            "share_peak_over_threshold": 0.05,
            "full_long_check_per_agent": 0.05,
            "median_rounds": 3,
            "changes_over_max_rounds": 0,
            "fix_induced_per_round": 0.5,
        },
        "peak_threshold": 300000,
    },
    "models": {
        "file": "",
        "ask_first": ["fable"],
    },
    "delegate": {
        "enabled": False,
        "timeout_minutes": 60,
    },
    "design": {
        "guide": "",
        "audience": "people using it to get a task done",
        "personas": ["a first-time user", "someone on a phone with text at 200%", "a hurried expert"],
        "token_test": "",
        "notes": [],
    },
    "app_test": {
        "start": "",
        "seed": "",
        "url": "",
        "accounts": ["admin", "user"],
        "personas": ["a first-time user", "a regular user", "someone on a phone with large text"],
        "hidden_paths": [],
        "user_docs": ["README.md"],
    },
    "deploy": {
        "dev_after_merge": False,
        "dev_command": "",
        "dev_url": "",
    },
    "handoff": {
        "dir": "~/.proofmark/handoff/{project}",
    },
}

# The [experiments] switches went with the workflow skill (0.7.0): none now. Records written before keep theirs, and
# `metrics report` still labels old changes by them.
EXPERIMENTS: tuple = ()

# Type of every key. Types: str, bool, int>=0, int>=1, int:LO..HI, number, regex (a str that compiles; "" allowed),
# ere (a regex check-weakened also hands to grep -E: no Python-only syntax such as (?...), \d, \w or \s), ere-awk (the
# same, matched by awk, so no \b or \B either), date ("" or YYYY-MM-DD), list[str], list[int], list[regex] and
# list[ere-awk] (no empty item: it would match every line), list[class] (self-check class ids), enum:a|b|c, records
# (a list of tables whose fields RECORDS gives), classmap[regex] and classmap[str] (a table from class id to a regex,
# or to a line of text), targets (a table
# from a metrics target name to a number).
SCHEMA: dict[str, str] = {
    "project.name": "str",
    "project.description": "str",
    "project.github_repo": "str",
    "project.default_branch": "str",
    "docs.map": "list[str]",
    "docs.paths": "list[str]",
    "docs.code_graph_dir": "str",
    "rules.file": "str",
    "rules.extra": "list[str]",
    "rules.fictional_data": "bool",
    "code.paths": "list[str]",
    "code.broad_catch_pattern": "ere-awk",
    "tests.dirs": "list[str]",
    "tests.files": "regex",
    "tests.run_one": "str",
    "tests.run_all": "str",
    "tests.map": "records",
    "tests.rules": "records",
    "tests.line_rules": "records",
    "tests.mentions": "bool",
    "tests.assert_pattern": "ere",
    "tests.skip_patterns": "list[ere-awk]",
    "tests.property_paths": "regex",
    "tests.build_failure_pattern": "regex",
    "tests.parallel": "int>=1",
    "long_check.command": "str",
    "long_check.list_parts": "str",
    "long_check.parallel": "int>=1",
    "long_check.paths": "regex",
    "long_check.run_pattern": "regex",
    "coverage.command": "str",
    "coverage.pattern": "regex",
    "coverage.baseline_file": "str",
    "coverage.tolerance": "number",
    "ui.paths": "regex",
    "ui.viewports": "list[int]",
    "ui.screenshot_widths": "list[int]",
    "ui.a11y_check": "str",
    "selfcheck.classes": "list[class]",
    "selfcheck.paths": "classmap[regex]",
    "selfcheck.lines": "classmap[regex]",
    "selfcheck.notes": "classmap[str]",
    "review.actors": "list[str]",
    "review.risks": "records",
    "review.guard_pattern": "regex",
    "review.risk_classes": "list[class]",
    "review.areas": "records",
    "review.remove_surface_round": "int>=1",
    "review.tell_owner_round": "int>=1",
    "review.max_rounds": "int>=1",
    "changelog.file": "str",
    "changelog.section": "str",
    "git.merge_method": "enum:rebase|squash|merge",
    "git.open_prs": "enum:ask|auto",
    "git.pr_base": "str",
    "github.milestones": "bool",
    "github.backlog_milestone": "str",
    "github.bug_label": "str",
    "github.backlog_labels": "list[str]",
    "github.severity_labels": "list[str]",
    "github.tracking_issue": "int>=0",
    "ci.paths": "list[str]",
    "ci.command_pattern": "ere-awk",
    "shared_files": "list[str]",
    "schema.numbered_steps": "bool",
    "schema.doc": "str",
    "metrics.adopted": "date",
    "metrics.transcripts": "list[str]",
    "metrics.targets": "targets",
    "metrics.peak_threshold": "int>=1",
    "models.file": "str",
    "models.ask_first": "list[str]",
    "delegate.enabled": "bool",
    "delegate.timeout_minutes": f"int:1..{MAX_TIMEOUT_MINUTES}",
    "design.guide": "str",
    "design.audience": "str",
    "design.personas": "list[str]",
    "design.token_test": "str",
    "design.notes": "list[str]",
    "app_test.start": "str",
    "app_test.seed": "str",
    "app_test.url": "str",
    "app_test.accounts": "list[str]",
    "app_test.personas": "list[str]",
    "app_test.hidden_paths": "list[str]",
    "app_test.user_docs": "list[str]",
    "deploy.dev_after_merge": "bool",
    "deploy.dev_command": "str",
    "deploy.dev_url": "str",
    "handoff.dir": "str",
}

# Fields of each records key: field -> (type, required). A missing optional field is filled with its empty value.
RECORDS: dict[str, dict[str, tuple[str, bool]]] = {
    "tests.map": {"source": ("regex", True), "tests": ("str", True)},
    "tests.rules": {"paths": ("regex", True), "tests": ("list[str]", True), "why": ("str", False)},
    "tests.line_rules": {"paths": ("regex", True), "lines": ("regex", True), "tests": ("list[str]", True),
                         "why": ("str", False)},
    "review.risks": {"name": ("str", True), "paths": ("regex", True)},
    "review.areas": {"name": ("str", True), "paths": ("regex", True)},
}

# Features that are off until the project sets the key named.
FEATURES = {
    "long_check": "long_check.command",
    "coverage": "coverage.command",
    "ui": "ui.paths",
    "design": "ui.paths",
    "app_test": "app_test.start",
    "changelog": "changelog.file",
    "delegate": "delegate.enabled",
    "milestones": "github.milestones",
    "schema": "schema.numbered_steps",
    "dev_deploy": "deploy.dev_after_merge",
    "code_graph": "docs.code_graph_dir",
    "tracking_issue": "github.tracking_issue",
}

# Every key whose value is run as a command (or names a test that is run). An untrusted .proofmark.toml's values for
# these are shown to the user, never run without their OK.
COMMAND_KEYS = ("tests.run_one", "tests.run_all", "long_check.command", "long_check.list_parts", "coverage.command",
                "app_test.start", "app_test.seed", "deploy.dev_command", "ui.a11y_check", "design.token_test")

# Settings that aren't commands but that trusting the file also approves, or that decide where agents read and
# write: the trust prompt shows them beside the commands.
TRUST_SETTING_KEYS = ("delegate.enabled", "handoff.dir", "models.file", "coverage.baseline_file")
TRUST_SETTING_NOTES = {
    "delegate.enabled": "turns on delegating work to agy (delegate_start refuses an untrusted file)",
    "handoff.dir": "where agents write their handoff notes",
    "models.file": "the model list agents pick from",
    "coverage.baseline_file": "the file check_coverage update=True writes",
}
# Settings no gate reads: a change to these alone needs no approval. Every other key does, one nobody knows included.
HARMLESS_KEYS = ("project.description", "github.backlog_milestone", "github.bug_label", "github.backlog_labels",
                 "github.severity_labels")
GITHUB_SLUG = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$")
TRUST_FILE_ENV = "PROOFMARK_TRUST_FILE"

_MISSING = object()
_WINDOWS = os.name == "nt"
_SELF = Path(__file__).resolve()
# `git replace` and .git/info/grafts show another object or history here than a push sends. Every git this process
# starts reads the real one (a grafts file that doesn't exist); the MCP server and the scripts all load this module.
os.environ.update(GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=str(_SELF.parent / "no-grafts"))
for _name in ("GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF", "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
              "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):  # they win over the options and pathspecs a diff is read with
    os.environ.pop(_name, None)


def _run_git(cwd: Path | str, *args: str) -> str | None:
    """git's stdout, stripped, or None when git fails or isn't installed. No console window on Windows."""
    kw: dict[str, Any] = {"creationflags": 0x08000000} if _WINDOWS else {}  # CREATE_NO_WINDOW
    try:
        p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30, stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def _toml(text: str) -> dict:
    """Parsed TOML. A whole number beyond 64 bits is an error, as TOML allows: Python can't even print a very long one."""
    def check(v: Any) -> None:
        if isinstance(v, int) and not -2 ** 63 <= v < 2 ** 63:
            raise tomllib.TOMLDecodeError("a number is beyond 64 bits")
        for x in v.values() if isinstance(v, dict) else v if isinstance(v, list) else ():
            check(x)
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise
    except (ValueError, RecursionError) as e:  # thousands of digits, or of brackets
        raise tomllib.TOMLDecodeError(str(e)) from e
    check(data)
    return data


def values_at(root: str | os.PathLike, rev: str) -> dict:
    """The settings a commit's .proofmark.toml gives: the defaults merged with it, or the defaults alone when the
    commit has no such file or it doesn't parse. For comparing values (check-weakened); nothing here is trusted or
    run, and nothing is worked out from git."""
    text = _run_git(root, "show", f"{rev}:{FILENAME}")
    data: dict = {}
    if text:
        try:
            data = _toml(text.lstrip("﻿"))
        except tomllib.TOMLDecodeError:
            data = {}
    return validate(data)[0]


def coverage_loosened(old: dict, new: dict, had_baseline: bool) -> list[str]:
    """Which changes between two commits' coverage settings loosen the ratchet, one line each whatever a setting holds.
    `had_baseline`: the earlier commit has the baseline file it names. check-weakened prints these, and an approved
    settings change excuses exactly these."""
    out = []
    if old["command"] or had_baseline:
        if new["baseline_file"] != old["baseline_file"]:
            out.append(f"coverage.baseline_file: {old['baseline_file']} -> {new['baseline_file']}")
        if new["tolerance"] > old["tolerance"]:
            out.append(f"coverage.tolerance: {old['tolerance']} -> {new['tolerance']} points")
    if old["command"]:
        if new["command"] != old["command"]:
            out.append(f"coverage.command: {old['command']} -> {new['command'] or '(empty: the ratchet is off)'}")
        if new["pattern"] != old["pattern"]:
            out.append(f"coverage.pattern: {old['pattern']} -> {new['pattern']}")
    return [" ".join(x.split()) for x in out]


def find_root(start: str | os.PathLike | None = None) -> Path:
    """The git toplevel of `start` (a worktree's own toplevel). Outside git: the nearest folder upward holding a
    .proofmark.toml, else `start` itself (its folder when it is a file)."""
    p = Path(start if start is not None else os.getcwd()).expanduser().resolve()
    if p.is_file():
        p = p.parent
    top = _run_git(p, "rev-parse", "--show-toplevel") if p.is_dir() else None
    if top:
        return Path(top).resolve()
    for d in (p, *p.parents):
        if (d / FILENAME).is_file():
            return d
    return p


def _not_ere(pattern: str, awk: bool) -> str:
    """The first piece of `pattern` that POSIX extended regexes (grep -E; awk when `awk`) don't read, or ""."""
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            esc = pattern[i:i + 2]
            if esc[1] in "dDwWsS" or (awk and esc[1] in "bB"):
                return esc
            i += 2
            continue
        if pattern.startswith("(?", i):
            return "(?"
        i += 1
    return ""


def _github_repo_from_url(url: str) -> str:
    """owner/name from a GitHub remote URL (https, ssh or scp-like); "" for another host, a local path or a URL
    without host/owner/name."""
    u = url.strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    m = re.match(r"^([a-z][a-z0-9+.-]*)://", u, flags=re.I)
    if m:
        if m.group(1).lower() == "file":
            return ""
        u = u[m.end():]
    elif re.match(r"^([a-z]:)?[\\/]", u, flags=re.I) or u.startswith("."):
        return ""  # a local path: C:/x, /srv/x, \\server\x, ../x
    elif not re.match(r"^[^/:]+:", u):
        return ""  # no scheme and no scp-like host: a relative path
    u = re.sub(r"^[^/@]*@", "", u)  # user@
    m = re.match(r"^([^/:]+)(?::\d+)?[/:](.*)$", u.replace("\\", "/"))  # host, optional :port, then the path
    if not m or m.group(1).lower() not in GITHUB_HOSTS:
        return ""
    parts = [x for x in m.group(2).split("/") if x]
    return f"{parts[0]}/{parts[1]}" if len(parts) == 2 else ""


def _derive(root: Path) -> dict[str, str]:
    """project.name, github_repo and default_branch from git, for keys the file leaves empty."""
    out = {"project.name": root.name, "project.github_repo": "", "project.default_branch": "main"}
    common = _run_git(root, "rev-parse", "--git-common-dir")
    if common:
        c = Path(common)
        c = (c if c.is_absolute() else root / c).resolve()
        if c.parent.name:
            out["project.name"] = c.parent.name
    url = _run_git(root, "config", "--get", "remote.origin.url")
    if url:
        out["project.github_repo"] = _github_repo_from_url(url)
    head = _run_git(root, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    if head and head.startswith("refs/remotes/origin/"):
        out["project.default_branch"] = head[len("refs/remotes/origin/"):]
    return out


def encode_folder(path: str | os.PathLike) -> str:
    """Claude Code's name for a working folder's transcripts: the absolute path, every character that isn't a letter
    or a digit turned into "-" (C:\\Users\\me\\app -> C--Users-me-app, /work/app -> -work-app)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def main_worktree(root: str | os.PathLike) -> str:
    """The main worktree's folder: the parent of git's common dir (a linked worktree shares it). root when git can't
    say."""
    common = _run_git(root, "rev-parse", "--git-common-dir")
    if not common:
        return str(root)
    c = common if os.path.isabs(common) else os.path.join(str(root), common)
    return os.path.dirname(os.path.normpath(os.path.abspath(c)))


def transcript_globs(cfg: "Config") -> list[str]:
    """Where the project's Claude Code transcripts are: metrics.transcripts ($PROOFMARK_TRANSCRIPTS wins, its globs
    separated by os.pathsep), else Claude Code's folders under $CLAUDE_CONFIG_DIR or ~/.claude for the main worktree,
    this worktree and the worktrees under or beside them (their names start with the main one's and "-"). The metrics
    script and server_info both use this."""
    import glob
    own = cfg.get("metrics.transcripts")
    if own:
        return [os.path.expanduser(g) for g in own]
    base = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects")
    out: list[str] = []
    for folder in dict.fromkeys((main_worktree(cfg.root), str(cfg.root))):
        name = glob.escape(encode_folder(folder))
        for g in (os.path.join(base, name), os.path.join(base, name + "-*")):
            if g not in out:
                out.append(g)
    return out


# A change's records more than this many days apart belong to different changes that used the same name (a branch
# name reused later). The metrics script and the server's round readers both apply it, through last_stretch.
GAP_DAYS = 7


def epoch(ts: Any) -> float | None:
    """Seconds since 1970 for an ISO time ("...Z", "+00:00", with or without fractions); None when it isn't one."""
    if not isinstance(ts, str) or not ts:
        return None
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).timestamp()


def last_stretch(rounds: list[dict], now: float | None = None) -> list[dict]:
    """A change's round records in its latest stretch of activity: records no more than GAP_DAYS apart, counting back
    from `now` (seconds since 1970; a new record about to be written) or, without it, from the latest record. Older
    ones belong to an earlier change that used the same name. A record with no time can't be placed, so it always
    counts. Order is kept."""
    timed = sorted(((t, i) for i, t in enumerate(epoch(r.get("at")) for r in rounds) if t is not None),
                   reverse=True)
    keep: set[int] = {i for i, r in enumerate(rounds) if epoch(r.get("at")) is None}
    edge = now if now is not None else (timed[0][0] if timed else None)
    for t, i in timed:
        if edge - t > GAP_DAYS * 86400:
            break
        keep.add(i)
        edge = t
    return [r for i, r in enumerate(rounds) if i in keep]


def _derive_run_pattern(command: str) -> str:
    words = command.split()[:2]
    return r"\s+".join(re.escape(w) for w in words)


def _tname(v: Any) -> str:
    return {bool: "a boolean", int: "an integer", float: "a number", str: "a string", list: "a list",
            dict: "a table"}.get(type(v), type(v).__name__)


def _check(t: str, v: Any, key: str) -> tuple[Any, list[str]]:
    """(the value to keep, problems). The value is normalised (dates to text, record fields filled in)."""
    if t == "str":
        return v, [] if isinstance(v, str) else [f"{key} should be a string, not {_tname(v)}"]
    if t == "bool":
        return v, [] if isinstance(v, bool) else [f"{key} should be true or false, not {_tname(v)}"]
    if t.startswith("int>="):
        lo = int(t[5:])
        if not isinstance(v, int) or isinstance(v, bool):
            return v, [f"{key} should be an integer, not {_tname(v)}"]
        return v, [] if v >= lo else [f"{key} should be at least {lo}, not {v}"]
    if t.startswith("int:"):
        lo, hi = (int(x) for x in t[4:].split(".."))
        if not isinstance(v, int) or isinstance(v, bool):
            return v, [f"{key} should be an integer, not {_tname(v)}"]
        return v, [] if lo <= v <= hi else [f"{key} should be from {lo} to {hi}, not {v}"]
    if t == "number":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool)
        return v, [] if ok else [f"{key} should be a number, not {_tname(v)}"]
    if t == "regex":
        if not isinstance(v, str):
            return v, [f"{key} should be a regex string, not {_tname(v)}"]
        try:
            re.compile(v)
        except re.error as e:
            return v, [f"{key} is not a valid regex ({e}): {v!r}"]
        return v, []
    if t in ("ere", "ere-awk"):
        v2, probs = _check("regex", v, key)
        if probs:
            return v2, probs
        bad = _not_ere(v, awk=t == "ere-awk")
        return v, [f"{key} uses {bad}, which grep -E and awk don't read (check-weakened matches it with them): "
                   f"{v!r}"] if bad else []
    if t == "date":
        if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
            return v.isoformat(), []
        if isinstance(v, str):
            if v == "":
                return v, []
            try:
                dt.date.fromisoformat(v)
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                    return v, []
            except ValueError:
                pass
        return v, [f"{key} should be a date (YYYY-MM-DD) or \"\", not {v!r}"]
    if t.startswith("enum:"):
        allowed = t[5:].split("|")
        return v, [] if v in allowed else [f"{key} should be one of {', '.join(allowed)}, not {v!r}"]
    if t.startswith("list["):
        inner = t[5:-1]
        if not isinstance(v, list):
            return v, [f"{key} should be a list, not {_tname(v)}"]
        probs: list[str] = []
        for i, item in enumerate(v):
            if inner in ("regex", "ere-awk") and item == "":
                probs.append(f"{key}[{i}] is empty, which matches every line")
            elif inner == "class":
                if not isinstance(item, str) or item not in CLASS_IDS:
                    probs.append(f"{key}[{i}] is not a self-check class id: {item!r} (use {' '.join(CLASS_IDS)})")
            else:
                probs += _check({"int": "int>=0"}.get(inner, inner), item, f"{key}[{i}]")[1]
        return v, probs
    if t == "records":
        if not isinstance(v, list):
            return v, [f"{key} should be a list of tables, not {_tname(v)}"]
        fields = RECORDS[key]
        out, probs = [], []
        for i, rec in enumerate(v):
            where = f"{key}[{i}]"
            if not isinstance(rec, dict):
                probs.append(f"{where} should be a table, not {_tname(rec)}")
                continue
            for f in rec:
                if f not in fields:
                    probs.append(f"{where} has an unknown field {f!r} (fields: {', '.join(fields)})")
            r = {}
            for f, (ft, required) in fields.items():
                if f not in rec:
                    if required:
                        probs.append(f"{where} is missing {f!r}")
                    r[f] = [] if ft.startswith("list") else ""
                    continue
                r[f] = rec[f]
                probs += _check(ft, rec[f], f"{where}.{f}")[1]
            out.append(r)
        if key == "tests.map":
            for i, rec in enumerate(out):
                if isinstance(rec.get("source"), str) and "(?P<name>" not in rec["source"]:
                    probs.append(f"{key}[{i}].source needs a (?P<name>...) group")
                if isinstance(rec.get("tests"), str) and "{name}" not in rec["tests"]:
                    probs.append(f"{key}[{i}].tests needs {{name}}")
        return out, probs
    if t in ("classmap[regex]", "classmap[str]"):
        inner = t[len("classmap["):-1]
        if not isinstance(v, dict):
            return v, [f"{key} should be a table of class id = {'regex' if inner == 'regex' else 'text'}, "
                       f"not {_tname(v)}"]
        probs = []
        for c, item in v.items():
            if c not in CLASS_IDS:
                probs.append(f"{key}.{c} is not a self-check class id (use {' '.join(CLASS_IDS)})")
            probs += _check(inner, item, f"{key}.{c}")[1]
        return v, probs
    if t == "targets":
        if not isinstance(v, dict):
            return v, [f"{key} should be a table of target = number, not {_tname(v)}"]
        known = DEFAULTS["metrics"]["targets"]
        probs = []
        for name, num in v.items():
            if name not in known:
                probs.append(f"{key}.{name} is not a metrics target (targets: {', '.join(known)})")
            probs += _check("number", num, f"{key}.{name}")[1]
        merged = dict(known)
        merged.update(v)
        return merged, probs
    raise ValueError(f"unknown schema type {t!r} for {key}")  # a bug in SCHEMA, not in the user's file


def _suggest(key: str) -> str:
    near = difflib.get_close_matches(key, list(SCHEMA), n=1, cutoff=0.75)
    return f" (did you mean {near[0]}?)" if near else ""


def _get(d: dict, key: str) -> Any:
    cur: Any = d
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _set(d: dict, key: str, v: Any) -> None:
    parts = key.split(".")
    for part in parts[:-1]:
        d = d.setdefault(part, {})
    d[parts[-1]] = v


def _under_home(folder: str) -> bool:
    """Is `folder` (~ expanded; {project} counts as one plain name) a path inside the user's home directory, with no
    .. in it."""
    raw = folder.replace("\\", "/").replace("{project}", "project")
    if ".." in raw.split("/"):
        return False
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        return False
    home = os.path.normcase(str(Path.home().resolve()))
    real = os.path.normcase(os.path.realpath(p))
    return real == home or real.startswith(home.rstrip(os.sep) + os.sep)


def validate(data: dict) -> tuple[dict, list[str], set[str]]:
    """Merge parsed TOML over DEFAULTS. Returns (merged, problems, keys the file set). A key with a problem keeps its
    default, so tools still work while the owner fixes the file."""
    merged = copy.deepcopy(DEFAULTS)
    problems: list[str] = []
    seen: set[str] = set()
    tables = {k.split(".")[0] for k in SCHEMA if "." in k}
    for top, val in data.items():
        if top in SCHEMA:  # a top-level key (shared_files)
            keys = {top: val}
        elif top in tables:
            if not isinstance(val, dict):
                problems.append(f"{top} should be a table ([{top}]), not {_tname(val)}")
                continue
            keys = {f"{top}.{k}": v for k, v in val.items()}
        else:
            problems.append(f"unknown key {top}{_suggest(top)}")
            continue
        for key, v in keys.items():
            if key not in SCHEMA:
                problems.append(f"unknown key {key}{_suggest(key)}")
                continue
            norm, probs = _check(SCHEMA[key], v, key)
            if probs:
                problems += probs
                continue
            _set(merged, key, norm)
            seen.add(key)
    # Checks across keys. The keys a check names go back to their defaults, as a key with its own problem does.
    def reset(*keys: str) -> None:
        for k in keys:
            _set(merged, k, copy.deepcopy(_get(DEFAULTS, k)))
            seen.discard(k)

    if "{files}" not in merged["tests"]["run_one"]:
        problems.append("tests.run_one needs {files}, where the test files go")
        reset("tests.run_one")
    lc = merged["long_check"]
    if lc["list_parts"] and "{part}" not in lc["command"]:
        problems.append("long_check.list_parts is set but long_check.command has no {part}")
        reset("long_check.command", "long_check.list_parts")
    elif "{part}" in lc["command"] and not lc["list_parts"]:
        problems.append("long_check.command has {part} but long_check.list_parts is empty")
        reset("long_check.command", "long_check.list_parts")
    cov = merged["coverage"]
    if re.compile(cov["pattern"]).groups != 1:
        problems.append("coverage.pattern needs exactly one group, the one that captures the total percentage")
        reset("coverage.pattern")
    if cov["tolerance"] < 0:
        problems.append(f"coverage.tolerance should be 0 or more percentage points, not {cov['tolerance']}")
        reset("coverage.tolerance")
    bf = cov["baseline_file"].replace("\\", "/")
    if not bf or bf.startswith("/") or re.match(r"^[A-Za-z]:", bf) or ".." in bf.split("/"):
        problems.append(f"coverage.baseline_file should be a path inside the repository, not {cov['baseline_file']!r}")
        reset("coverage.baseline_file")
    gh = merged["project"]["github_repo"]
    if gh and not GITHUB_SLUG.match(gh):
        problems.append(f"project.github_repo should be owner/name (letters, digits, -, _ and .), not {gh!r}")
        reset("project.github_repo")
    name = merged["project"]["name"]
    if name and (name.strip(". ") == "" or re.search(r"[/\\\x00-\x1f]", name)):
        problems.append(f"project.name should be a plain name, without / or \\, not {name!r}")
        reset("project.name")
    hd = merged["handoff"]["dir"]
    if "handoff.dir" in seen and not _under_home(hd):
        problems.append(f"handoff.dir should be a folder under your home directory (~/...), without .., not {hd!r}")
        reset("handoff.dir")
    rv = merged["review"]
    if not rv["remove_surface_round"] <= rv["tell_owner_round"] <= rv["max_rounds"]:
        problems.append("review rounds should satisfy remove_surface_round <= tell_owner_round <= max_rounds "
                        f"(they are {rv['remove_surface_round']}, {rv['tell_owner_round']}, {rv['max_rounds']})")
        reset("review.remove_surface_round", "review.tell_owner_round", "review.max_rounds")
    return merged, problems, seen


class Config:
    """One project's resolved settings. get("tests.run_one") for a value, get("tests") for a table."""

    def __init__(self, root: Path, source: Path | None, values: dict, problems: list[str], notes: list[str],
                 file_keys: set[str], derived: set[str], file_hash: str | None = None):
        self.root = root
        self.source = source  # the .proofmark.toml read, or None
        self.problems = problems  # what is wrong with the file; each a sentence naming the key
        self.notes = notes  # e.g. "no .proofmark.toml; using defaults"
        self.file_keys = file_keys  # keys the file set (and that passed validation)
        self.derived = derived  # keys whose value came from git or another key
        self.file_hash = file_hash  # sha256 of the content read (see _content_hash), or None without a file
        self._values = values

    @property
    def trusted(self) -> bool:
        """May the commands this file sets run without asking: True with no file (the defaults are proofmark's own),
        else whether the trust store holds the hash of exactly the content these values came from. Read from the store
        on every access, so a `trust` in another process is seen at once."""
        if self.source is None:
            return True
        return bool(self.file_hash) and self.file_hash in _read_store()["trusted"]

    @property
    def commands(self) -> dict[str, Any]:
        """The command keys the file sets, and the file's values (listed even where an environment variable overrides
        the key today: trusting the file trusts every command in it)."""
        return {k: copy.deepcopy(_get(self._values, k)) for k in COMMAND_KEYS if k in self.file_keys}

    @property
    def untrusted_commands(self) -> dict[str, Any]:
        """The command keys an untrusted file sets: key -> value. Empty when the file is trusted or there is none."""
        return {} if self.trusted else self.commands

    @property
    def settings(self) -> dict[str, Any]:
        """The TRUST_SETTING_KEYS the file sets, and the file's values: what trusting it approves besides commands."""
        return {k: copy.deepcopy(_get(self._values, k)) for k in TRUST_SETTING_KEYS if k in self.file_keys}

    @property
    def untrusted_settings(self) -> dict[str, Any]:
        """The TRUST_SETTING_KEYS an untrusted file sets: key -> value. Empty when it is trusted or there is none."""
        return {} if self.trusted else self.settings

    @property
    def trust_command(self) -> str:
        """The command the user runs to review and trust this file."""
        import shlex
        return f"python {shlex.quote(str(_SELF))} trust --repo {shlex.quote(str(self.root))}"

    def trust_summary(self) -> dict:
        """trusted, and when it isn't, the commands the file sets and how the user trusts it."""
        if self.trusted:
            return {"trusted": True}
        return {"trusted": False, "untrusted_commands": self.untrusted_commands,
                "untrusted_settings": self.untrusted_settings, "trust_command": self.trust_command,
                "trust_note": (f"{FILENAME} is not trusted (new, or changed since it was trusted): show the user each "
                               "command it sets and run one only with their OK; untrusted_settings are what trusting "
                               "it approves besides (delegation stays off until then). To trust the file, the user "
                               f"reviews it and runs: {self.trust_command}")}

    def __repr__(self) -> str:
        return f"Config(root={str(self.root)!r}, source={str(self.source) if self.source else None!r}, " \
               f"problems={len(self.problems)})"

    @property
    def overridden(self) -> dict[str, str]:
        """Keys an environment variable currently overrides: key -> variable name."""
        return {k: env for k, env in ENV_OVERRIDES.items() if self._env_value(k) is not None}

    @staticmethod
    def _env_value(key: str) -> Any:
        """The value ENV_OVERRIDES' variable gives `key`: the text, for a list key its items split on os.pathsep, for
        an `int>=1` key the number. None when the variable is unset, empty, or not a valid value."""
        raw = os.environ.get(ENV_OVERRIDES[key], "").strip()
        if not raw:
            return None
        if SCHEMA[key].startswith("list["):
            return [x.strip() for x in raw.split(os.pathsep) if x.strip()]
        if SCHEMA[key] == "int>=1":
            return int(raw) if raw.isascii() and raw.isdigit() and int(raw) >= 1 else None
        return raw

    def as_dict(self) -> dict:
        """Every setting, resolved (defaults, file, derived values, environment overrides). A fresh copy."""
        out = copy.deepcopy(self._values)
        for key in self.overridden:
            _set(out, key, self._env_value(key))
        return out

    def get(self, key: str, default: Any = _MISSING) -> Any:
        """A value by dotted key ("tests.run_one") or a whole table ("tests"). KeyError for a key that doesn't exist,
        unless `default` is given."""
        if key in ENV_OVERRIDES and self._env_value(key) is not None:
            return self._env_value(key)
        v = _get(self._values, key)
        if v is _MISSING:
            if default is not _MISSING:
                return default
            raise KeyError(f"no setting {key}{_suggest(key)}")
        if isinstance(v, dict):
            return _get(self.as_dict(), key)
        return copy.deepcopy(v)

    def __getitem__(self, key: str) -> Any:
        return self.get(key)

    def regex(self, key: str) -> re.Pattern | None:
        """The compiled regex at `key`, or None when it is "" (the feature is off)."""
        v = self.get(key)
        return re.compile(v) if v else None

    def feature(self, name: str) -> bool:
        """Is an optional feature on: long_check, coverage, ui, design, app_test, changelog, delegate, milestones, schema,
        dev_deploy, code_graph, tracking_issue."""
        if name not in FEATURES:
            raise KeyError(f"no feature {name} (features: {', '.join(FEATURES)})")
        return bool(self.get(FEATURES[name]))

    def handoff_dir(self) -> Path:
        """handoff.dir with {project} filled in and ~ expanded."""
        return Path(os.path.expanduser(self.get("handoff.dir").replace("{project}", self.get("project.name"))))

    def missing_files(self) -> list[str]:
        """Notes for files the settings name that the checkout doesn't have (rules.file, changelog.file)."""
        out = []
        rules, log = self.get("rules.file"), self.get("changelog.file")
        if rules and not (self.root / rules).exists():
            out.append(f"rules.file {rules} not found; set [rules] file to where the firm rules are")
        if log and not (self.root / log).exists():
            out.append(f"changelog.file {log} not found; set [changelog] file = \"\" if the project keeps none")
        return out

    def summary(self) -> dict:
        """What the project_config tool returns: root, source, notes (with missing_files), problems, trusted (and
        when false untrusted_commands, untrusted_settings, trust_command, trust_note), values."""
        return {"root": str(self.root), "source": str(self.source) if self.source else None,
                "notes": self.notes + self.missing_files(), "problems": self.problems, "derived": sorted(self.derived), "env_overrides": self.overridden,
                **self.trust_summary(), "values": self.as_dict()}


_cache: dict[tuple[str, str | None], Config] = {}
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def load(repo: str | os.PathLike | None = None) -> Config:
    """The settings of the repository holding `repo` (default: the current folder): defaults merged with its
    .proofmark.toml. Cached by (root, the SHA-256 of the file's raw bytes), so an edit is seen on the next call: not by
    _content_hash, which ignores a byte-order mark and line endings, and not by its mtime,
    which two quick writes can share (ZFS, and filesystems with coarse timestamps, give them the same mtime_ns). The
    file is small, so reading it on every call costs little. Values worked out from git (DERIVED_KEYS) are worked out
    again on every call, so a new origin remote or default branch is seen too."""
    root = find_root(repo)
    path = root / FILENAME
    raw: bytes | None = None
    read_error: OSError | None = None
    try:
        path.stat()
        exists = True
    except OSError:
        exists = False
    if exists:
        try:
            raw = path.read_bytes()
        except OSError as e:
            read_error = e
    fhash: str | None = _content_hash(raw) if raw is not None else None
    # The raw bytes, not fhash: fhash ignores a BOM and line endings, which change the notes this returns.
    ck = (str(root), hashlib.sha256(raw).hexdigest() if raw is not None else ("unreadable" if exists else None))
    with _lock:
        hit = _cache.get(ck)
    if hit is not None:
        again = [k for k in DERIVED_KEYS if k in hit.derived]
        if again:
            got = _derive(root)
            with _lock:
                for k in again:
                    _set(hit._values, k, got[k])
        return hit
    notes: list[str] = []
    problems: list[str] = []
    data: dict = {}
    source: Path | None = None
    if not exists:
        notes.append(NO_FILE_NOTE)
    else:
        source = path
        try:
            if raw is None:
                raise read_error or OSError("unreadable")
            if raw.startswith(b"\xef\xbb\xbf"):  # a byte-order mark, as Windows PowerShell 5.1 and some editors write
                notes.append(f"a byte-order mark at the start of {FILENAME} was ignored")
            data = _toml(raw.decode("utf-8-sig"))
        except tomllib.TOMLDecodeError as e:
            problems.append(f"{FILENAME} is not valid TOML ({e}); using defaults")
        except (OSError, UnicodeDecodeError) as e:
            problems.append(f"cannot read {FILENAME} ({e}); using defaults")
    values, probs, file_keys = validate(data)
    problems += probs
    derived: set[str] = set()
    if any(not _get(values, k) for k in DERIVED_KEYS):
        got = _derive(root)
        for k in DERIVED_KEYS:
            if not _get(values, k):
                _set(values, k, got[k])
                derived.add(k)
    if "selfcheck.classes" not in file_keys and values["ui"]["paths"]:
        values["selfcheck"]["classes"] = [c for c in CLASS_IDS if c in DEFAULT_CLASSES or c in UI_CLASSES]
        derived.add("selfcheck.classes")
    if not values["long_check"]["run_pattern"] and values["long_check"]["command"]:
        values["long_check"]["run_pattern"] = _derive_run_pattern(values["long_check"]["command"])
        derived.add("long_check.run_pattern")
    cfg = Config(root, source, values, problems, notes, file_keys, derived, fhash)
    with _lock:
        for k in [k for k in _cache if k[0] == ck[0]]:
            del _cache[k]
        _cache[ck] = cfg
    return cfg


# ---------------------------------------------------------------------------------------------------------------- Trust

_store_lock = threading.Lock()


def trust_file() -> Path:
    """The trust store: $PROOFMARK_TRUST_FILE, else ~/.config/proofmark/trusted.json (on every platform)."""
    env = os.environ.get(TRUST_FILE_ENV, "").strip()
    return Path(os.path.expanduser(env)) if env else Path.home() / ".config" / "proofmark" / "trusted.json"


def _content_hash(raw: bytes) -> str:
    """sha256 of a .proofmark.toml's content, without a byte-order mark and with CRLF read as LF, so a checkout that
    converts line endings has the same hash as one that doesn't (TOML reads both the same)."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _read_store() -> dict:
    """The trust store as {"trusted": {hash: {"path", "approved"}}}; empty when it is missing or unreadable (an
    unreadable store trusts nothing)."""
    try:
        data = json.loads(trust_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"trusted": {}}
    if not isinstance(data, dict) or not isinstance(data.get("trusted"), dict):
        return {"trusted": {}}
    return data


def file_hash(root: str | os.PathLike | None = None) -> str | None:
    """The content hash of the .proofmark.toml of the repository holding `root`, or None when it has none."""
    path = find_root(root) / FILENAME
    try:
        return _content_hash(path.read_bytes())
    except OSError:
        return None


def is_trusted(root: str | os.PathLike | None = None) -> bool:
    """May the commands in the .proofmark.toml of the repository holding `root` run: True when there is no file,
    else whether its current content was trusted."""
    h = file_hash(root)
    return h is None or h in _read_store()["trusted"]


def trust(root: str | os.PathLike | None = None, expected_hash: str | None = None) -> dict:
    """Record the .proofmark.toml of the repository holding `root` as trusted: its content hash, with the path and the
    time, for display. `expected_hash` (the hash of the content the user was shown) refuses with ValueError when the
    file changed since, and one that isn't valid TOML is refused the same way. Returns {"root", "source", "hash", "approved", "commands"}; with no file, records nothing and
    returns {"root", "source": None, "hash": None, "note"}."""
    r = find_root(root)
    path = r / FILENAME
    if not path.is_file():
        return {"root": str(r), "source": None, "hash": None, "note": f"no {FILENAME}; nothing to trust"}
    raw = path.read_bytes()
    h = _content_hash(raw)
    if _parsed(raw) is None:
        raise ValueError(f"{path} {NOT_TOML}")
    if expected_hash is not None and h != expected_hash:
        raise ValueError(f"{path} changed since it was shown; nothing recorded. Review it again.")
    approved = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    store_path = trust_file()
    with _store_lock:
        store = _read_store()
        store.setdefault("version", 1)
        store["trusted"][h] = {"path": str(path), "approved": approved}
        store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = store_path.with_name(f"{store_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(store, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, store_path)
    cfg = load(r)
    return {"root": str(r), "source": str(path), "hash": h, "approved": approved,
            "commands": cfg.commands if cfg.file_hash == h else {}}


# ------------------------------------------------------------------------------------------ Approving one settings change

def approvals_file() -> Path:
    """The settings changes the owner approved, beside the trust store."""
    return trust_file().with_name("approved-settings.json")


def _read_approvals() -> dict:
    try:
        found = json.loads(approvals_file().read_text(encoding="utf-8"))["approved"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


def committed_file(root: Path, rev: str) -> tuple[bytes | None, str]:
    """The .proofmark.toml of a commit: (its bytes, ""), (None, "") when it has none, or (None, why it can't be read)."""
    raw = _git_bytes(root, "ls-tree", "-z", "--full-tree", rev, "--", FILENAME)
    if raw is None:
        return None, f"git can't read {rev[:12]}"
    if not raw:
        return None, ""
    mode, _, sha = raw.split(b"\t", 1)[0].decode("ascii").split(" ")
    if mode not in ("100644", "100755"):  # a symlink or a submodule: its content isn't all there is to it
        return None, "it isn't a plain regular file"
    data = _git_bytes(root, "cat-file", "blob", sha)
    return (data, "") if data is not None else (None, f"git can't read it at {rev[:12]}")


def settings_change(root: str | os.PathLike, base: str, head: str) -> dict:
    """How .proofmark.toml differs between two commits: {"changed"} and, when it does, "values" (changed_values' lines),
    "problems" (what is wrong with the file at head), "why_not" (why it can't be approved here, or None), "harmless" (only HARMLESS_KEYS, comments or layout changed),
    "approved" (when the owner approved exactly this change, or None) and "id" (what such an approval is for: this
    repository, the file's exact bytes at base and at head). Reads commits only, never the checkout."""
    r = find_root(root)
    names = _git_bytes(r, "diff", "--name-only", "--no-renames", "--no-ext-diff", "-z", base, head)
    if names is None:
        raise ValueError(f"git can't compare {base[:12]} and {head[:12]}")
    touched = {n for n in names.decode("utf-8", "replace").split("\0") if n.lower() == FILENAME.lower()}
    if not touched:
        return {"changed": False}
    out: dict[str, Any] = {"changed": True, "values": [], "problems": [], "why_not": None, "harmless": False, "approved": None,
                           "id": None}
    (old, old_why), (new, new_why) = committed_file(r, base), committed_file(r, head)
    data = _parsed(new) if new is not None else None
    if touched != {FILENAME}:
        out["why_not"] = f"another file's name differs from {FILENAME} only in case"
    elif old_why or new_why:
        out["why_not"] = old_why or new_why
    elif new is None:
        out["why_not"] = "the file is deleted"
    elif data is None:
        out["why_not"] = "it isn't valid TOML"
    if out["why_not"]:
        return out
    before = _parsed(old) if old is not None else {}
    changes = changed_values(before or {}, data)
    out["values"] = [text for _, text in changes]
    out["problems"] = validate(data)[1]
    if before is None:
        out["values"].insert(0, "(the earlier file isn't valid TOML, so everything counts as new)")
    else:
        def harmless(k: tuple[str, ...]) -> bool:
            if len(k) == 1:  # a known table, empty on one side: what else is in it has lines of its own
                return any(x.startswith(k[0] + ".") for x in SCHEMA) and all(
                    isinstance(d.get(k[0], {}), dict) for d in (before, data))
            return len(k) == 2 and ".".join(k) in HARMLESS_KEYS
        worse = set(out["problems"]) - set(validate(before)[1])
        out["harmless"] = old is not None and not worse and all(harmless(k) for k, _ in changes)
    common = _run_git(r, "rev-parse", "--git-common-dir")
    if not common:
        raise ValueError(f"{r} isn't a git checkout")
    what = {"repo": os.path.normcase(os.path.realpath(r / common)),
            "base": hashlib.sha256(old).hexdigest() if old is not None else "none",
            "head": hashlib.sha256(new).hexdigest()}
    out["id"] = what
    entry = _read_approvals().get(_approval_key(what))
    if isinstance(entry, dict) and all(entry.get(k) == v for k, v in what.items()) and entry.get("approved"):
        out["approved"] = str(entry["approved"])
    return out


def _approval_key(what: dict) -> str:
    return hashlib.sha256(json.dumps([what["repo"], what["base"], what["head"]]).encode("utf-8")).hexdigest()


def approve_change(what: dict) -> str:
    """Record that the owner approved the change with this "id" (settings_change); returns when. Only for a yes a person
    gave to approval_listing."""
    when = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    path = approvals_file()
    with _store_lock:
        found = _read_approvals()
        found[_approval_key(what)] = {**what, "approved": when}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps({"version": 1, "approved": found}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    return when


def approve_command(root: Path, base: str, head: str) -> str:
    import shlex
    return (f"python {shlex.quote(str(_SELF))} approve --repo {shlex.quote(str(root))} --base {shlex.quote(base)} "
            f"--head {shlex.quote(head)}")


def approval_listing(root: Path, base: str, head: str, change: dict) -> list[str]:
    """What a person approves: every value that differs, old and new, as JSON (see changed_values)."""
    what = change["id"]
    return [json.dumps(str(root / FILENAME))[1:-1],
            f"before: sha256 {what['base']} (in commit {base[:12]})", f"after:  sha256 {what['head']} (in commit {head[:12]})",
            "A yes lets verify, and so the push gate, pass with exactly this change. Any later edit needs a new yes. It "
            "doesn't",
            "trust the file's commands: that is a question of its own.",
            "These values change (comments and layout aren't shown):",
            *([f"  {text}" for text in change["values"]] or ["  none"]),
            *(["The new file has problems. Where a value has one, the default is used in its place:"]
              if change["problems"] else []),
            *(f"problem: {json.dumps(p)[1:-1]}" for p in change["problems"])]


def _approve_cli(root: Path, base: str, head: str) -> int:
    revs = [_run_git(root, "rev-parse", "--verify", "-q", "--end-of-options", f"{x}^{{commit}}") for x in (base, head)]
    if not all(revs):
        print(f"proofmark_config: no such commit: {base if not revs[0] else head}", file=sys.stderr)
        return 2
    try:
        change = settings_change(root, *revs)
    except ValueError as e:
        print(f"proofmark_config: {e}", file=sys.stderr)
        return 2
    if not change["changed"]:
        print(f"{FILENAME} doesn't change between {base} and {head}; nothing to approve")
        return 0
    if change["why_not"]:
        print(f"proofmark_config: can't be approved: {change['why_not']}", file=sys.stderr)
        return 2
    for line in approval_listing(root, *revs, change):
        print(line)
    if change["harmless"] or change["approved"]:
        print("already approved" if change["approved"] else "no check reads these; no approval needed")
        return 0
    if not _interactive():
        print("proofmark_config: not approved: stdin isn't a terminal, so nobody can be asked. The owner runs this "
              "themselves.", file=sys.stderr)
        return 2
    try:
        answer = input("Approve this change? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("not approved")
        return 1
    try:
        when = approve_change(change["id"])
    except OSError as e:
        print(f"proofmark_config: {e}", file=sys.stderr)
        return 2
    print(f"approved: recorded in {approvals_file()} at {when}")
    return 0


def _flat(d: dict, prefix: str = "") -> list[tuple[str, Any]]:
    out = []
    for k, v in d.items():
        key = f"{prefix}{k}"
        if key in SCHEMA:
            out.append((key, v))
        else:
            out += _flat(v, key + ".")
    return out


def _print_value(v: Any) -> None:
    if isinstance(v, dict):
        print(json.dumps(v, indent=2))
    elif isinstance(v, list):
        for item in v:
            print(item if isinstance(item, (str, int, float)) and not isinstance(item, bool) else json.dumps(item))
    elif isinstance(v, bool):
        print("true" if v else "false")
    else:
        print(v)


def _print_trust(cfg: Config) -> None:
    """The trust line `show` and `check` print, and the commands an untrusted file sets."""
    if cfg.source is None:
        print("trust: no file; nothing to trust")
    elif cfg.trusted:
        print("trust: trusted")
    else:
        print(f"trust: NOT trusted; its commands run only with the user's OK. To trust it: {cfg.trust_command}")
        for key, v in cfg.untrusted_commands.items():
            print(f"  untrusted {key} = {json.dumps(v)}")
        for key, v in cfg.untrusted_settings.items():
            print(f"  untrusted {key} = {json.dumps(v)} ({TRUST_SETTING_NOTES[key]})")


def _interactive() -> bool:
    """Is stdin a terminal someone can answer at. On Windows isatty() is also true for NUL, so the console is asked."""
    stdin = sys.stdin
    if stdin is None or not stdin.isatty():
        return False
    if not _WINDOWS:
        return True
    try:
        import ctypes
        import msvcrt
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(stdin.fileno()), ctypes.byref(mode)))
    except (OSError, ValueError, AttributeError, ImportError):
        return False


def _leaves(d: dict, at: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    """Every value of a parsed file by its keys, one key per level: a quoted key with a dot in it stays one."""
    out: dict[tuple[str, ...], Any] = {}
    for k, v in d.items():
        out.update(_leaves(v, (*at, k)) if isinstance(v, dict) and v else {(*at, k): v})
    return out


def _key_text(key: tuple[str, ...]) -> str:
    return ".".join(k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k) for k in key)


def _value_text(v: Any) -> str:
    """A TOML value as one line of ASCII. No two different values look the same: a date isn't written as a string, nor
    1 as 1.0 or true."""
    if isinstance(v, dict):
        return "{" + ", ".join(f"{json.dumps(k)}: {_value_text(x)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(map(_value_text, v)) + "]"
    return json.dumps(v) if isinstance(v, (str, int, float)) else f"{type(v).__name__}({v})"


def changed_values(old: dict, new: dict) -> list[tuple[tuple[str, ...], str]]:
    """What differs between two parsed .proofmark.toml files: (the key, "key: old -> new"), in the keys' order. First key
    by key as the files are written, unknown keys too; then each setting that is now another in effect though its own
    line doesn't say so, because a value was invalid, needed another key, or was set twice (a quoted "tests.run_all"
    is that setting too, and the later one wins)."""
    def differ(a: dict, b: dict) -> list[tuple[tuple[str, ...], str, str]]:
        show = lambda d, k: _value_text(d[k]) if k in d else "(not set)"  # noqa: E731
        both = [(k, show(a, k), show(b, k)) for k in sorted({*a, *b})]
        return [x for x in both if x[1] != x[2]]
    out = [(k, f"{_key_text(k)}: {x} -> {y}") for k, x, y in differ(_leaves(old), _leaves(new))]
    told = {text for _, text in out}
    used = [{tuple(k.split(".")): _get(values, k) for k in SCHEMA} for values in (validate(old)[0], validate(new)[0])]
    for k, x, y in differ(*used):
        # Its own line says enough when it names both values. "(not set)" there names only the default: a key taken out
        # can also leave the setting to another line.
        default = _value_text(_get(DEFAULTS, ".".join(k)))
        own = {f"{_key_text(k)}: {p} -> {q}" for p in (x, *["(not set)"] * (x == default))
               for q in (y, *["(not set)"] * (y == default))}
        if not own & told:
            out.append((k, f"{_key_text(k)}, as used: {x} -> {y}"))
    return out


def _git_bytes(root: Path, *args: str, stdin: bytes = b"") -> bytes | None:
    try:
        p = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=30, input=stdin,
                           **({"creationflags": 0x08000000} if _WINDOWS else {}))
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def parses(root: Path) -> bool:
    """Is the checkout's .proofmark.toml valid TOML."""
    return _parsed((root / FILENAME).read_bytes()) is not None


def _parsed(raw: bytes) -> dict | None:
    try:
        return _toml(raw.decode("utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None


TRUSTED_LOOK_BACK = 200  # how many commits that changed the file are searched for a version trusted before
LARGEST_LOOKED_AT = 256 * 1024  # bytes: a larger old version isn't read


def _old_versions(root: Path) -> list[bytes]:
    """The file's contents in git's history, each once."""
    # A version may be only in a merge or in the first commit, which a plain log of changes leaves out.
    log = _git_bytes(root, "-c", "log.showRoot=true", "-c", "log.diffMerges=separate", "log", "--all", "-m",
                     f"-n{TRUSTED_LOOK_BACK}", "--no-show-signature", "--no-renames", "--raw", "--no-abbrev",
                     "--format=", "--", FILENAME) or b""
    shas = dict.fromkeys(m[1] for m in re.finditer(rb"^:\d+ \d+ [0-9a-f]+ ([0-9a-f]{40,64}) ", log, re.M))
    ask = b"".join(x + b"\n" for x in shas if x.strip(b"0"))
    sizes = [x.split() for x in (_git_bytes(root, "cat-file", "--batch-check", stdin=ask) or b"").splitlines()]
    ask = b"".join(x[0] + b"\n" for x in sizes if len(x) == 3 and x[1] == b"blob" and int(x[2]) <= LARGEST_LOOKED_AT)
    got = (_git_bytes(root, "cat-file", "--batch", stdin=ask) if ask else None) or b""
    out, at = [], 0
    while at < len(got):  # "<sha> blob <size>\n<content>\n" each
        end = got.index(b"\n", at)
        size = int(got[at:end].split()[2])
        out.append(got[end + 1:end + 1 + size])
        at = end + size + 2
    return out


def since_trusted(cfg: Config) -> list[str]:
    """What changed since the version of this file in git's history that was trusted last, for the top of the listing;
    empty when there is none. The trust store has only hashes, so an old version is found by hashing those in history:
    one that was trusted but never committed isn't."""
    trusted = _read_store()["trusted"]
    best: tuple[str, str, dict] | None = None
    for raw in _old_versions(cfg.root) if trusted else []:
        entry = trusted.get(_content_hash(raw))
        when = str(entry.get("approved") or "") if isinstance(entry, dict) else ""
        data = _parsed(raw) if when and (best is None or when > best[0]) else None
        if data is not None:
            best = (when, _content_hash(raw), data)
    try:
        raw = (cfg.root / FILENAME).read_bytes()
        now = _parsed(raw) if _content_hash(raw) == cfg.file_hash else None  # the content the listing is about
    except OSError:
        now = None
    if best is None or now is None:
        return []
    changes = changed_values(best[2], now)
    return [f"Changed since the last version in git's history that you trusted (on {json.dumps(best[0][:10])[1:-1]}, "
            f"sha256 {best[1]}):",
            *([f"  {text}" for _, text in changes] or ["  no value, only comments or layout"]),
            "Every value not named above is as it was. What a yes approves, changed or not, is listed whole below."]


def trust_listing(cfg: Config, changes: bool = True) -> list[str]:
    """What a person approves by trusting the file: its path and hash, every command it sets and the settings trust
    approves besides, each value as JSON (so a newline in one can't pass for a line of this listing), and its
    problems. `trust` prints it; the trust_project tool shows it in the client's dialog. When a version
    was trusted before, what changed since comes first, unless `changes` is False: then a line says it is left out."""
    out = [json.dumps(str(cfg.source))[1:-1], f"sha256 {cfg.file_hash}"]  # the path escaped like the values
    if not cfg.trusted:
        out += since_trusted(cfg) if changes else ["What changed since a version you trusted before is too long to "
                                                   "show here. This is the whole listing:"]
    cmds = cfg.commands
    if cmds:
        out.append("It sets these commands, which proofmark's tools and agents will run without asking once it is "
                   "trusted:")
        out += [f"  {key} = {json.dumps(v)}" for key, v in cmds.items()]
    else:
        out.append("It sets no commands.")
    sets = cfg.settings
    if sets:
        out.append("Trusting it also approves these settings:")
        out += [f"  {key} = {json.dumps(v)} ({TRUST_SETTING_NOTES[key]})" for key, v in sets.items()]
    out += [f"problem: {json.dumps(msg)[1:-1]}" for msg in cfg.problems]
    return out


def _trust_cli(cfg: Config, yes: bool) -> int:
    if cfg.source is None:
        print(f"no {FILENAME} in {cfg.root}; nothing to trust (the defaults are proofmark's own)")
        return 0
    for line in trust_listing(cfg):
        print(line)
    if cfg.trusted:
        print("already trusted")
        return 0
    if _parsed(cfg.source.read_bytes()) is None:
        print(f"proofmark_config: {FILENAME} {NOT_TOML}", file=sys.stderr)
        return 2
    if not yes:
        if not _interactive():
            print("proofmark_config: not trusted: stdin isn't a terminal, so nobody can be asked. Review the commands "
                  "above and run again with --yes to trust the file.", file=sys.stderr)
            return 2
        try:
            answer = input("Trust this file? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("not trusted")
            return 1
    try:
        got = trust(cfg.root, expected_hash=cfg.file_hash)
    except (ValueError, OSError) as e:
        print(f"proofmark_config: {e}", file=sys.stderr)
        return 2
    print(f"trusted: recorded in {trust_file()} at {got['approved']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="proofmark_config.py", description="A project's proofmark settings.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("show", help="every setting, where it came from, and any problems")
    p.add_argument("--repo")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("get", help="one setting: text as is, a list one item per line, a table as JSON")
    p.add_argument("key")
    p.add_argument("--repo")
    p = sub.add_parser("check", help="exit 1 when .proofmark.toml has problems")
    p.add_argument("--repo")
    p = sub.add_parser("trust", help="show every command .proofmark.toml sets, then trust the file (records its hash)")
    p.add_argument("--repo")
    p.add_argument("--yes", action="store_true", help="trust without asking (needed when stdin isn't a terminal)")
    p = sub.add_parser("approve", help="show how .proofmark.toml changes between two commits and ask the owner to "
                                       "approve exactly that; only at a terminal")
    p.add_argument("--repo")
    p.add_argument("--base", required=True, help="the commit the change starts from, as given to verify")
    p.add_argument("--head", default="HEAD")
    a = ap.parse_args(argv)
    if a.repo and not Path(a.repo).expanduser().is_dir():
        print(f"proofmark_config: --repo {a.repo}: no such folder", file=sys.stderr)
        return 2
    if a.cmd == "approve":
        return _approve_cli(find_root(a.repo), a.base, a.head)
    cfg = load(a.repo)
    if a.cmd == "trust":
        return _trust_cli(cfg, a.yes)
    if a.cmd == "get":
        try:
            v = cfg.get(a.key)
        except KeyError as e:
            print(f"proofmark_config: {e.args[0]}", file=sys.stderr)
            return 2
        _print_value(v)
        return 0
    if a.cmd == "check":
        if _run_git(cfg.root, "rev-parse", "--show-toplevel") is None:
            print(f"note: {cfg.root} isn't a git checkout")
        for msg in cfg.notes:
            print(msg)
        for msg in cfg.missing_files():
            print(f"note: {msg}")
        for msg in cfg.problems:
            print(f"problem: {msg}")
        _print_trust(cfg)
        if cfg.problems:
            return 1
        print(f"ok: {cfg.source}" if cfg.source else "ok")
        return 0
    if a.json:
        print(json.dumps(cfg.summary(), indent=2))
        return 0
    print(f"root: {cfg.root}")
    print(f"source: {cfg.source or '(none)'}")
    for msg in cfg.notes + cfg.missing_files():
        print(f"note: {msg}")
    for msg in cfg.problems:
        print(f"problem: {msg}")
    _print_trust(cfg)
    over = cfg.overridden
    for key, v in _flat(cfg.as_dict()):
        mark = (f"  (from ${over[key]})" if key in over else "  (derived)" if key in cfg.derived
                else "  (file)" if key in cfg.file_keys else "")
        print(f"{key} = {json.dumps(v)}{mark}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
