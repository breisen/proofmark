"""Issues and milestones on GitHub: which issues a pull request or branch will close, set against its milestone when
the project uses milestones (github.milestones in .proofmark.toml), and what is left to close by hand after the merge.
It reads GitHub through the `gh` CLI and changes nothing there: the commands it returns are for the agent to run once
the owner agrees.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import config as rc
from .params import Repo
from .tools import _cfg, _commit, _noted, git, resolve_repo

# An issue reference: a full issue URL, owner/name#N, or #N; not part of a word, an HTML entity (&#7;) or a path.
REF = (r"(?:https://github\.com/(?P<uslug>[\w.-]+/[\w.-]+)/issues/(?P<unum>\d+)"
       r"|(?P<slug>[\w.-]+/[\w.-]+)?#(?P<num>\d+))(?!\w)")
# GitHub's closing keywords, an optional colon, then a reference.
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s*" + REF, re.I)
MENTION = re.compile(r"(?<![\w/&])" + REF)
ISSUE_LIMIT = 1000
SHELL_NOTE = "The commands are for a POSIX shell (bash, or Git Bash on Windows): their quoting isn't PowerShell's."


def find_gh() -> str:
    """$PROOFMARK_GH_CLI, else `gh` on PATH. A .py file is run with this Python (tests use a fake)."""
    env = os.environ.get("PROOFMARK_GH_CLI")
    if env:
        if not Path(env).is_file():
            raise ToolError(f"PROOFMARK_GH_CLI is set but {env} isn't a file")
        return env
    found = shutil.which("gh")
    if not found:
        raise ToolError("no gh (GitHub CLI) on PATH: install it and run `gh auth login`, or set PROOFMARK_GH_CLI")
    return found


def gh_json(repo: Path, *args: str) -> Any:
    exe = find_gh()
    argv = ([sys.executable, exe] if exe.endswith(".py") else [exe]) + list(args)
    kw: dict[str, Any] = {"creationflags": 0x08000000} if os.name == "nt" else {}  # no console window
    what = " ".join(a for a in args[:4] if not a.startswith("-"))
    try:
        p = subprocess.run(argv, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=120, **kw)
    except (OSError, subprocess.SubprocessError) as e:
        raise ToolError(f"gh {what} failed: {type(e).__name__}: {e}") from e
    if p.returncode:
        raise ToolError(f"gh {what} exited {p.returncode}: {(p.stderr or p.stdout).strip()[-400:]}")
    try:
        return json.loads(p.stdout or "null")
    except ValueError as e:
        raise ToolError(f"gh {what} didn't print JSON: {p.stdout[:200]!r}") from e


def gh_pages(repo: Path, path: str) -> list:
    """Every item of a paginated REST list."""
    pages = gh_json(repo, "api", "--paginate", "--slurp", path)
    return [x for page in pages or [] for x in (page if isinstance(page, list) else [page])]


def refs(text: str, slug: str) -> tuple[set[int], set[int]]:
    """Issue numbers in `text` that a closing keyword names, and every issue number it mentions, in this repository
    (#N, slug#N or the issue's URL; another repository's issues are left out)."""
    def ours(m: re.Match) -> int | None:
        other = m.group("uslug") or m.group("slug")
        if other and other.lower() != slug.lower():
            return None
        return int(m.group("unum") or m.group("num"))
    closing = {n for m in CLOSING.finditer(text or "") if (n := ours(m)) is not None}
    mentioned = {n for m in MENTION.finditer(text or "") if (n := ours(m)) is not None}
    return closing, mentioned


def _issue(i: dict) -> dict:
    ms = i.get("milestone") or {}
    return {"number": i["number"], "title": i.get("title"), "state": str(i.get("state", "")).lower(),
            "milestone": ms.get("title") if isinstance(ms, dict) else None}


def _milestone(r: Path, slug: str, title: str) -> dict:
    found = [x for x in gh_pages(r, f"repos/{slug}/milestones?state=all&per_page=100") if x.get("title") == title]
    if not found:
        raise ToolError(f"no milestone titled {title!r} in {slug}; `gh api repos/{slug}/milestones` lists them")
    return found[0]


def _default_base(r: Path, branch: str) -> str:
    """origin/<branch> when that ref exists here, else <branch> itself."""
    p = subprocess.run(["git", "rev-parse", "--verify", "-q", f"origin/{branch}^{{commit}}"], cwd=r,
                       capture_output=True, text=True)
    return f"origin/{branch}" if p.returncode == 0 else branch


def _slug(r: Path, cfg: rc.Config) -> str:
    """project.github_repo, else what `gh repo view` says; only owner/name passes."""
    slug = cfg.get("project.github_repo") or gh_json(r, "repo", "view", "--json", "nameWithOwner")["nameWithOwner"]
    if not isinstance(slug, str) or not rc.GITHUB_SLUG.match(slug):
        # It goes into URLs and into the commands this tool suggests, so only owner/name passes.
        raise ToolError(f"the GitHub repository {slug!r} isn't owner/name; fix project.github_repo")
    return slug


NO_REMOTE = re.compile(r"no git remotes found|none of the git remotes configured", re.I)
FAILED = {"failure", "timed_out", "startup_failure", "action_required"}
RUN_LIMIT = 100


def ci_status(repo: Repo = None) -> dict[str, Any]:
    """Scheduled CI on the default branch, for the start of a session: each workflow's latest finished scheduled run,
    and in `failing` the ones that failed, each with its URL and the `gh` command that prints the failed steps' log. A
    project with no GitHub remote gets a normal result saying so. It reads GitHub through `gh` and changes nothing."""
    # The default branch is project.default_branch. Failed means failure, timed out, startup failure or action
    # required; a run still going is left out until it finishes.
    r = resolve_repo(repo)
    cfg = _cfg(r)
    branch = cfg.get("project.default_branch")
    try:
        slug = _slug(r, cfg)
    except ToolError as e:
        # gh's words for a checkout with no remote, or none on GitHub: nothing scheduled to check, not an error.
        if cfg.get("project.github_repo") or not NO_REMOTE.search(str(e)):
            raise
        return _noted({"repo": None, "branch": branch, "failing": [], "passing": [],
                       "line": "CI: no GitHub remote (and no project.github_repo), so there is no scheduled CI to "
                               "check"}, cfg)
    runs = gh_json(r, "run", "list", "--repo", slug, "--branch", branch, "--event", "schedule", "--limit",
                   str(RUN_LIMIT), "--json", "databaseId,workflowName,status,conclusion,createdAt,url,headSha") or []
    latest: dict[str, dict] = {}
    for run in sorted(runs, key=lambda x: str(x.get("createdAt", "")), reverse=True):
        if run.get("status") == "completed" and run.get("workflowName") not in latest:
            latest[run["workflowName"]] = run
    failing, passing = [], []
    for name, run in sorted(latest.items()):
        if run.get("conclusion") in FAILED:
            rid = int(run["databaseId"])
            failing.append({"workflow": name, "run": rid, "conclusion": run["conclusion"],
                            "created": run.get("createdAt"), "commit": str(run.get("headSha", ""))[:12],
                            "url": run.get("url"), "log": f"gh run view {rid} --repo {shlex.quote(slug)} --log-failed"})
        else:
            passing.append(name)
    if not latest:
        line = f"CI: no scheduled runs finished on {branch} in the last {RUN_LIMIT} runs"
    elif failing:
        line = (f"CI: {len(failing)} scheduled workflow(s) failing on {branch}: "
                + ", ".join(f"{f['workflow']} ({f['conclusion']}, {f['created']})" for f in failing)
                + ". Tell the owner, and read each log before other work.")
    else:
        line = f"CI: every scheduled workflow's last run on {branch} passed ({', '.join(passing)})"
    return _noted({"repo": slug, "branch": branch, "line": line, "failing": failing, "passing": passing,
                   "shell": SHELL_NOTE}, cfg)


def github_issues(pr: Annotated[int | None, Field(description="the pull request number; or give branch")] = None,
                  branch: Annotated[str | None, Field(
                      description="a branch whose commits base..branch are read for Closes/Fixes #N")] = None,
                  base: Annotated[str | None, Field(description="default origin/<git.pr_base, else project.default_branch>")] = None,
                  milestone: Annotated[str | None, Field(
                      description="a milestone title; default the pull request's when github.milestones is set")] = None,
                  repo: Repo = None) -> dict[str, Any]:
    """Which issues a pull request (or, before there is one, a branch's commits) will close: `will_close` and
    `mentioned_only`; once it is merged, `still_open` with the `gh` commands that close them. With github.milestones
    or a milestone, also `will_not_close` (open issues on the milestone nothing closes), `not_on_milestone`, and the
    command that closes the milestone once nothing on it is open. It reads GitHub and changes nothing; run the commands
    only once the owner agrees. Without a GitHub remote (or project.github_repo) it says so."""
    # base falls back to the default branch itself when there is no origin copy. The repository is project.github_repo
    # (by default read from the origin remote), else what `gh repo view` says. For a pull request, will_close is
    # GitHub's own list plus the issues its commits close; mentioned_only are named without a closing keyword.
    r = resolve_repo(repo)
    if pr is None and branch is None:
        raise ToolError("give pr or branch")
    if pr is not None and branch is not None:
        raise ToolError("give pr or branch, not both")
    cfg = _cfg(r)
    use_ms = bool(cfg.get("github.milestones")) or milestone is not None
    try:
        slug = _slug(r, cfg)
    except ToolError as e:
        if cfg.get("project.github_repo") or not NO_REMOTE.search(str(e)):
            raise
        raise ToolError("no GitHub remote (and no project.github_repo), so there are no pull requests or issues to "
                        "read: add the GitHub remote, or set project.github_repo in .proofmark.toml") from None
    out: dict[str, Any] = {"repo": slug}
    if not use_ms:
        out["milestones"] = "off: the project doesn't set github.milestones, and no milestone was given"
    from_commits: set[int] = set()
    if pr is not None:
        p = gh_json(r, "pr", "view", str(pr), "--json",
                    "number,title,body,state,mergedAt,milestone,closingIssuesReferences,url")
        by_pr = {i["number"] for i in p.get("closingIssuesReferences") or []}
        messages = [c.get("commit", {}).get("message", "") for c in gh_pages(r, f"repos/{slug}/pulls/{pr}/commits")]
        commit_closing, mentioned = refs("\n".join([p.get("title") or "", p.get("body") or ""] + messages), slug)
        body_closing, _ = refs(p.get("body") or "", slug)
        from_commits = commit_closing - by_pr - body_closing
        will = by_pr | commit_closing
        merged = bool(p.get("mergedAt")) or str(p.get("state", "")).upper() == "MERGED"
        pr_ms = (p.get("milestone") or {}).get("title")
        out.update({"pr": p["number"], "url": p.get("url"), "state": str(p.get("state", "")).lower(),
                    "merged": merged, "pr_milestone": pr_ms, "commits": len(messages)})
        if len(p.get("closingIssuesReferences") or []) >= 100:
            out["warning"] = "GitHub lists at most 100 closing issues for a pull request; there may be more"
    else:
        base = base or _default_base(r, cfg.get("git.pr_base") or cfg.get("project.default_branch"))
        for ref in (base, branch):
            _commit(r, ref)  # refuses a ref starting with "-"
        log = git(r, "log", "--format=%B%x00", "--end-of-options", f"{base}..{branch}")
        will, mentioned = refs(log.replace("\x00", "\n"), slug)
        merged, pr_ms = False, None
        out.update({"branch": branch, "base": base, "commits": len([x for x in log.split("\x00") if x.strip()]),
                    "note": "read from commit messages; GitHub closes these when the commits reach the default "
                            "branch, or when a pull request lists them"})
    ms = (milestone or pr_ms) if use_ms else None
    ms_info = _milestone(r, slug, ms) if ms else None
    out["milestone"] = ms
    if use_ms and pr is not None and not pr_ms:
        out["pr_not_on_milestone"] = True
    if from_commits:
        out["closed_by_commits"] = sorted(from_commits)
        out["closed_by_commits_note"] = ("named with a closing keyword only in commit messages: GitHub closes them "
                                         "when those commits reach the default branch, which a squash merge may "
                                         "not keep. Add them to the pull request body to be sure.")

    on_ms: dict[int, dict] = {}
    if ms_info:
        for i in gh_json(r, "issue", "list", "--milestone", str(ms_info["number"]), "--state", "all", "--limit",
                         str(ISSUE_LIMIT), "--json", "number,title,state,milestone"):
            on_ms[i["number"]] = _issue(i)
    known = dict(on_ms)
    lookup = sorted((will | mentioned) - set(known))
    if lookup:  # a number past the newest issue or pull request (a colour like #151213) isn't looked up
        newest = gh_json(r, "api", f"repos/{slug}/issues?state=all&per_page=1&sort=created&direction=desc")
        top = newest[0]["number"] if newest else 0
        lookup = [n for n in lookup if n <= top or n in will]
    for n in lookup:
        try:
            known[n] = _issue(gh_json(r, "issue", "view", str(n), "--json", "number,title,state,milestone"))
        except ToolError:
            known[n] = {"number": n, "title": None, "state": "unknown (not an issue, or not readable)",
                        "milestone": None}

    def rows(ns):
        return [known[n] for n in sorted(ns) if n in known]
    out["will_close"] = rows(will)
    out["will_not_close"] = [i for i in on_ms.values() if i["state"] == "open" and i["number"] not in will]
    out["not_on_milestone"] = [known[n] for n in sorted(will) if ms and known[n]["milestone"] != ms]
    out["mentioned_only"] = rows(mentioned - will)
    out["counts"] = {"will_close": len(will), "milestone_open": sum(i["state"] == "open" for i in on_ms.values()),
                     "will_not_close": len(out["will_not_close"])}
    cmds: list[str] = []
    q = shlex.quote
    if use_ms and pr is not None and not pr_ms and ms:
        cmds.append(f"gh pr edit {pr} --repo {q(slug)} --milestone {q(ms)}")
    for i in out["not_on_milestone"]:
        cmds.append(f"gh issue edit {i['number']} --repo {q(slug)} --milestone {q(ms)}")
    if merged:
        still = [known[n] for n in sorted(will) if known[n]["state"] == "open"]
        out["still_open"] = still
        for i in still:
            cmds.append(f"gh issue close {i['number']} --repo {q(slug)} --comment {q(f'Done in #{pr}.')}")
        if ms_info and not out["will_not_close"] and ms_info.get("state") == "open":
            ms_api = f"repos/{slug}/milestones/{ms_info['number']}"
            out["close_milestone"] = f"gh api -X PATCH {q(ms_api)} -f state=closed"
        out["next"] = "Merged. still_open lists issues it named that GitHub didn't close: check each was really done, " \
                      "then close it."
        if ms:
            out["next"] += (" will_not_close lists open issues on the milestone it never named: they belong to other "
                            "work, or need closing with their own reason, so no command is given. Close the milestone "
                            "once nothing on it is open.")
        out["next"] += " Run commands only with the owner's go-ahead."
    elif ms:
        out["next"] = ("Before the merge: add `Closes #N` to the pull request body for each will_not_close issue this "
                       "work does, move each not_on_milestone issue (or leave it, if it belongs elsewhere), and put "
                       "the pull request on the milestone. The commands do the moves; run them with the owner's "
                       "go-ahead. Rerun after the merge for what is left.")
    else:
        out["next"] = ("Before the merge: add `Closes #N` to the pull request body for each issue this work finishes "
                       "that will_close doesn't list yet (mentioned_only shows the ones it names without a closing "
                       "keyword). Rerun after the merge for what is left.")
    out["commands"] = cmds
    if cmds or out.get("close_milestone"):
        out["shell"] = SHELL_NOTE
    return _noted(out, cfg)
