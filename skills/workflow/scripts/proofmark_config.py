#!/usr/bin/env python3
"""A project's proofmark settings: its committed .proofmark.toml merged over generic defaults. Standard library only.

  proofmark_config.py show [--repo P] [--json]   every setting, where it came from, and any problems
  proofmark_config.py get KEY [--repo P]         one value: text as is, a list one item per line, a table as JSON
  proofmark_config.py check [--repo P]           exit 1 when the file has problems (unknown keys, wrong types, bad regexes)

Project values live in .proofmark.toml at the repository root (committed). Machine values live in PROOFMARK_* environment
variables (never committed); where both exist the variable wins (PROOFMARK_DEV_DEPLOY over deploy.dev_command,
PROOFMARK_DEV_URL over deploy.dev_url, PROOFMARK_TRANSCRIPTS over metrics.transcripts). With no .proofmark.toml every value
is a default.

Imported, it gives load(repo) -> Config and find_root(start) -> Path. The MCP server loads this same file (one
source of truth), and reads it per call, from the call's repository: one server serves many projects.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import difflib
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
NO_FILE_NOTE = f"no {FILENAME}; using defaults"

# The self-check classes. The ids are stable: metrics, models.json, lean briefs and review rounds use them.
CLASS_IDS = ("ACC", "ENC", "IN", "OUT", "NET", "CFG", "FAIL", "DATA", "A11Y", "DESIGN", "DOC", "TEST")
UI_CLASSES = ("A11Y", "DESIGN")
DEFAULT_CLASSES = [c for c in CLASS_IDS if c not in UI_CLASSES]

# Keys whose empty value means "work it out from git".
DERIVED_KEYS = ("project.name", "project.github_repo", "project.default_branch")

# An environment variable that, when set and not empty, wins over the key. A list key's variable holds its items
# separated by os.pathsep (":", ";" on Windows).
ENV_OVERRIDES = {"deploy.dev_command": "PROOFMARK_DEV_DEPLOY", "deploy.dev_url": "PROOFMARK_DEV_URL",
                 "metrics.transcripts": "PROOFMARK_TRANSCRIPTS"}

# The longest a delegated job may run, in minutes (delegate.timeout_minutes and delegate_start's argument).
MAX_TIMEOUT_MINUTES = 24 * 60

# Hosts whose remote URLs give project.github_repo. Another host (GitLab, GitHub Enterprise, a local path) leaves it
# "", so GitHub isn't asked about a repository that only shares the owner/name.
GITHUB_HOSTS = ("github.com", "ssh.github.com", "www.github.com")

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
        "assert_pattern": r"(self\.assert|\bassert\b|expect\()",
        "skip_patterns": ["@skip", "pytest.mark.skip", r"\.skip\(", "xfail"],
        "property_paths": INPUT_PATHS,
    },
    "long_check": {
        "command": "",
        "list_parts": "",
        "parallel": 4,
        "paths": "",
        "run_pattern": "",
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

# Type of every key. Types: str, bool, int>=0, int>=1, int:LO..HI, number, regex (a str that compiles; "" allowed),
# ere (a regex check-weakened also hands to grep -E: no Python-only syntax such as (?...), \d, \w or \s), ere-awk (the
# same, matched by awk, so no \b or \B either), date ("" or YYYY-MM-DD), list[str], list[int], list[regex] and
# list[ere-awk] (no empty item: it would match every line), list[class] (self-check class ids), enum:a|b|c, records
# (a list of tables whose fields RECORDS gives), classmap[regex] (a table from class id to regex), targets (a table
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
    "tests.assert_pattern": "ere",
    "tests.skip_patterns": "list[ere-awk]",
    "tests.property_paths": "regex",
    "long_check.command": "str",
    "long_check.list_parts": "str",
    "long_check.parallel": "int>=1",
    "long_check.paths": "regex",
    "long_check.run_pattern": "regex",
    "ui.paths": "regex",
    "ui.viewports": "list[int]",
    "ui.screenshot_widths": "list[int]",
    "ui.a11y_check": "str",
    "selfcheck.classes": "list[class]",
    "selfcheck.paths": "classmap[regex]",
    "selfcheck.lines": "classmap[regex]",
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

_MISSING = object()
_WINDOWS = os.name == "nt"


def _run_git(cwd: Path | str, *args: str) -> str | None:
    """git's stdout, stripped, or None when git fails or isn't installed. No console window on Windows."""
    kw: dict[str, Any] = {"creationflags": 0x08000000} if _WINDOWS else {}  # CREATE_NO_WINDOW
    try:
        p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30, stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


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
    if t == "classmap[regex]":
        if not isinstance(v, dict):
            return v, [f"{key} should be a table of class id = regex, not {_tname(v)}"]
        probs = []
        for c, rx in v.items():
            if c not in CLASS_IDS:
                probs.append(f"{key}.{c} is not a self-check class id (use {' '.join(CLASS_IDS)})")
            probs += _check("regex", rx, f"{key}.{c}")[1]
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
    rv = merged["review"]
    if not rv["remove_surface_round"] <= rv["tell_owner_round"] <= rv["max_rounds"]:
        problems.append("review rounds should satisfy remove_surface_round <= tell_owner_round <= max_rounds "
                        f"(they are {rv['remove_surface_round']}, {rv['tell_owner_round']}, {rv['max_rounds']})")
        reset("review.remove_surface_round", "review.tell_owner_round", "review.max_rounds")
    return merged, problems, seen


class Config:
    """One project's resolved settings. get("tests.run_one") for a value, get("tests") for a table."""

    def __init__(self, root: Path, source: Path | None, values: dict, problems: list[str], notes: list[str],
                 file_keys: set[str], derived: set[str]):
        self.root = root
        self.source = source  # the .proofmark.toml read, or None
        self.problems = problems  # what is wrong with the file; each a sentence naming the key
        self.notes = notes  # e.g. "no .proofmark.toml; using defaults"
        self.file_keys = file_keys  # keys the file set (and that passed validation)
        self.derived = derived  # keys whose value came from git or another key
        self._values = values

    def __repr__(self) -> str:
        return f"Config(root={str(self.root)!r}, source={str(self.source) if self.source else None!r}, " \
               f"problems={len(self.problems)})"

    @property
    def overridden(self) -> dict[str, str]:
        """Keys an environment variable currently overrides: key -> variable name."""
        return {k: env for k, env in ENV_OVERRIDES.items() if os.environ.get(env, "").strip()}

    @staticmethod
    def _env_value(key: str) -> Any:
        """The value ENV_OVERRIDES' variable gives `key`: the text, or for a list key its items split on os.pathsep."""
        raw = os.environ[ENV_OVERRIDES[key]].strip()
        if SCHEMA[key].startswith("list["):
            return [x.strip() for x in raw.split(os.pathsep) if x.strip()]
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
        if key in ENV_OVERRIDES and os.environ.get(ENV_OVERRIDES[key], "").strip():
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
        """Is an optional feature on: long_check, ui, design, app_test, changelog, delegate, milestones, schema,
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
        """What the project_config tool returns: root, source, notes, problems, values."""
        return {"root": str(self.root), "source": str(self.source) if self.source else None, "notes": self.notes,
                "problems": self.problems, "derived": sorted(self.derived), "env_overrides": self.overridden,
                "values": self.as_dict()}


_cache: dict[tuple[str, int | None], Config] = {}
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def load(repo: str | os.PathLike | None = None) -> Config:
    """The settings of the repository holding `repo` (default: the current folder): defaults merged with its
    .proofmark.toml. Cached by (root, the file's mtime), so an edit is seen on the next call. Values worked out from git
    (DERIVED_KEYS) are worked out again on every call, so a new origin remote or default branch is seen too."""
    root = find_root(repo)
    path = root / FILENAME
    try:
        mtime: int | None = path.stat().st_mtime_ns
    except OSError:
        mtime = None
    ck = (str(root), mtime)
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
    if mtime is None:
        notes.append(NO_FILE_NOTE)
    else:
        source = path
        try:
            raw = path.read_bytes()
            if raw.startswith(b"\xef\xbb\xbf"):  # a byte-order mark, as Windows PowerShell 5.1 and some editors write
                notes.append(f"a byte-order mark at the start of {FILENAME} was ignored")
            data = tomllib.loads(raw.decode("utf-8-sig"))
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
    cfg = Config(root, source, values, problems, notes, file_keys, derived)
    with _lock:
        for k in [k for k in _cache if k[0] == ck[0]]:
            del _cache[k]
        _cache[ck] = cfg
    return cfg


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
    a = ap.parse_args(argv)
    if a.repo and not Path(a.repo).expanduser().is_dir():
        print(f"proofmark_config: --repo {a.repo}: no such folder", file=sys.stderr)
        return 2
    cfg = load(a.repo)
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
        if cfg.problems:
            return 1
        print(f"ok: {cfg.source}" if cfg.source else "ok")
        return 0
    if a.json:
        print(json.dumps(cfg.summary(), indent=2))
        return 0
    print(f"root: {cfg.root}")
    print(f"source: {cfg.source or '(none)'}")
    for msg in cfg.notes:
        print(f"note: {msg}")
    for msg in cfg.problems:
        print(f"problem: {msg}")
    over = cfg.overridden
    for key, v in _flat(cfg.as_dict()):
        mark = (f"  (from ${over[key]})" if key in over else "  (derived)" if key in cfg.derived
                else "  (file)" if key in cfg.file_keys else "")
        print(f"{key} = {json.dumps(v)}{mark}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
