"""Planning tools for the lead: which findings need a verifier (verify_plan), and the state of the work in one short
read (status_digest), so the lead neither verifies every finding nor rebuilds state from many calls.

verify_plan sends to verifiers only the findings whose verdict changes a decision: gating findings without an artifact
(a repro test, a script, a screenshot) and findings a fixer will act on. A finding with an artifact is accepted
without a verifier; confidence alone never accepts one. One backlog finding in five is audited, picked by a hash of
the finding (its id, file and line, salted with the change and round), and when the audited rejection rate passes 10%
over at least 10 audited findings, every finding is verified again (the audit sample is still named, so its verdicts
keep the rate current). Until 50 findings have been audited (for the reviewer model named, when one is), no backlog
finding is skipped: every one is audited. A history that can't be read verifies every finding. A gating,
low-confidence security finding (a class in the project's review.risk_classes, or CFG) always gets a verifier of its
own.
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import subprocess
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from . import config as rc
from . import delegate as d
from . import tools as t

BATCH_MAX = 8
AUDIT_EVERY = 5  # one backlog finding in five is audited
FULL_RATE = 0.10  # an audited rejection rate above this ...
FULL_MIN_AUDITED = 10  # ... over at least this many audited findings turns verification back to full
WARMUP_AUDITED = 50  # skipping backlog verification waits until this many findings have been audited
SEVERITIES = ("gating", "backlog")
CONFIDENCES = ("high", "medium", "low")
# categories that count as security with the default review.risk_classes: the word itself, and the workflow's security
# classes (self-check.md). verify_plan reads the project's review.risk_classes (plus CFG) through _security_categories.
SECURITY_CATEGORIES = ("security", "sec", "acc", "enc", "in", "out", "net", "cfg")
DIGEST_MAX_CHARS = 2000  # about 500 tokens
DIGEST_WORKTREES = 6
DIGEST_JOBS = 4
DIGEST_CLIP = 60  # long names are cut to this many characters when the digest is over budget


# ------------------------------------------------------------------------------------------------ verify_plan

def _check_findings(findings: Any) -> list[dict[str, Any]]:
    if not isinstance(findings, list):
        raise ToolError("findings is a list of objects with id, file, severity and will_fix")
    seen: set[str] = set()
    out = []
    for n, f in enumerate(findings):
        where = f"findings[{n}]"
        if not isinstance(f, dict):
            raise ToolError(f"{where} isn't an object")
        fid = f.get("id")
        if not isinstance(fid, (str, int)) or isinstance(fid, bool) or not str(fid).strip():
            raise ToolError(f"{where}: id is a non-empty string")
        fid = str(fid).strip()
        if fid in seen:
            raise ToolError(f"{where}: id {fid!r} is used twice")
        seen.add(fid)
        file = f.get("file")
        if not isinstance(file, str) or not file.strip():
            raise ToolError(f"{where} ({fid}): file is the path the finding is in")
        sev = str(f.get("severity", "")).strip().lower()
        if sev not in SEVERITIES:
            raise ToolError(f"{where} ({fid}): severity is one of {', '.join(SEVERITIES)}, not {f.get('severity')!r}")
        conf = f.get("confidence")
        if conf is not None:
            conf = str(conf).strip().lower()
            if conf not in CONFIDENCES:
                raise ToolError(f"{where} ({fid}): confidence is one of {', '.join(CONFIDENCES)}, not "
                                f"{f.get('confidence')!r}")
        art = f.get("artifact")
        if art is not None and not isinstance(art, str):
            raise ToolError(f"{where} ({fid}): artifact is a string (a repro test, a script, a screenshot path)")
        will_fix = f.get("will_fix", False)
        if not isinstance(will_fix, bool):
            raise ToolError(f"{where} ({fid}): will_fix is true or false")
        line = f.get("line")
        if line is not None and (not isinstance(line, int) or isinstance(line, bool) or line < 0):
            raise ToolError(f"{where} ({fid}): line is a whole number")
        cat = f.get("category")
        path = posixpath.normpath(file.strip().replace("\\", "/"))
        out.append({"id": fid, "file": path, "group": path.lower() if os.name == "nt" else path, "line": line,
                    "severity": sev, "confidence": conf, "category": str(cat).strip().lower() if cat else "",
                    "artifact": _artifact(art), "will_fix": will_fix})
    return out


NO_ARTIFACT = {"", "none", "n/a", "na", "-", "no"}


def _artifact(art: Any) -> str:
    """A finding's artifact, or "" when the reviewer's repro column says there is none (`none`, `n/a`, `-`)."""
    a = str(art or "").strip()
    return "" if a.lower() in NO_ARTIFACT else a


def audit_pick(fid: str, file: str = "", line: int | None = None, salt: str = "") -> bool:
    """Whether a backlog finding is in the audit sample: one in AUDIT_EVERY, by a hash of the finding's id, file and
    line, salted (verify_plan's `salt`: the change and round). Reviewers number findings 1..N in every round, so the
    id alone would pick the same few labels every time; the same finding in the same round is picked on every call
    and on every machine."""
    key = "\0".join((salt, posixpath.normpath(file.replace("\\", "/")) if file else "",
                     "" if line is None else str(line), fid))
    return int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big") % AUDIT_EVERY == 0


def _counts(h: Any, what: str) -> dict[str, int]:
    """{audited, rejected} from h, refused (ToolError naming `what`) unless 0 <= rejected <= audited."""
    if not isinstance(h, dict):
        raise ToolError(f"{what} is {{\"audited\": N, \"rejected\": M}}")
    a, r = h.get("audited", 0), h.get("rejected", 0)
    try:
        audited, rejected = int(a or 0), int(r or 0)
    except (TypeError, ValueError):
        raise ToolError(f"{what}'s audited and rejected are whole numbers")
    if isinstance(a, bool) or isinstance(r, bool) or audited != (a or 0) or rejected != (r or 0):
        raise ToolError(f"{what}'s audited and rejected are whole numbers")
    if audited < 0 or rejected < 0 or rejected > audited:
        raise ToolError(f"{what}: rejected is between 0 and audited")
    return {"audited": audited, "rejected": rejected}


def _history(repo: str | None, given: Any, model: str = "") -> tuple[dict[str, Any] | None, str, bool]:
    """The audit history ({audited, rejected}), where it came from, and whether reading it failed: `given`, else the
    metrics log's audit_rejection_rate when that helper exists (for `model`'s rounds alone when one is named). None
    when there is none; failed is True when the helper raised, answered nonsense or noted that it couldn't read the
    log or the repository (the reason is in the second value)."""
    if given is not None:
        return _counts(given, "audit_history"), "audit_history argument", False
    try:
        from .tools import audit_rejection_rate  # lane M's helper; older servers don't have it
    except (ImportError, AttributeError):
        return None, "no audit history: the metrics log can't report audits yet", False
    try:
        h = audit_rejection_rate(repo, model=model) if model else audit_rejection_rate(repo)
    except Exception as e:  # noqa: BLE001 -- any failure reading the log means no history, never a failed plan
        why = f"{type(e).__name__ + ': ' if not isinstance(e, ToolError) else ''}{e}"
        return None, f"the audit history couldn't be read: {why}"[:300], True
    if isinstance(h, dict) and h.get("note"):  # the helper's own way of saying it couldn't read the log
        return None, f"the audit history couldn't be read: {h['note']}"[:300], True
    try:
        return _counts(h, "the metrics log's audit history"), (f"metrics log, {model}'s rounds" if model
                                                               else "metrics log, every reviewer model's rounds"), False
    except ToolError as e:
        return None, f"the audit history couldn't be read: {e}"[:300], True


def _security_categories(repo: str | None) -> tuple[set[str], str]:
    """The categories that count as security, and where they came from: "security", "sec", CFG and the project's
    review.risk_classes (the default risk_classes without a repository, or when it can't be read)."""
    risk = rc.DEFAULTS["review"]["risk_classes"]
    source = "the default review.risk_classes"
    try:
        r = t._optional_repo(repo)
        if r is not None:
            got = rc.load(r).get("review.risk_classes")
            if isinstance(got, list):
                risk, source = got, "the project's review.risk_classes"
    except Exception:  # noqa: BLE001 -- a repository that can't be read keeps the defaults; _history reports it
        pass
    return {"security", "sec", "cfg"} | {str(c).strip().lower() for c in risk}, source


def _pack(ids_by_file: dict[str, list[str]]) -> list[list[str]]:
    """Batches of at most BATCH_MAX ids: a file's findings stay together (split only when a file has more than
    BATCH_MAX), and small files share a batch, so there are as few verifiers as the cap allows."""
    batches: list[list[str]] = []
    cur: list[str] = []
    for ids in ids_by_file.values():
        for i in range(0, len(ids), BATCH_MAX):
            chunk = ids[i:i + BATCH_MAX]
            if cur and len(cur) + len(chunk) > BATCH_MAX:
                batches.append(cur)
                cur = []
            cur = cur + chunk
            if len(cur) == BATCH_MAX:
                batches.append(cur)
                cur = []
    if cur:
        batches.append(cur)
    return batches


def verify_plan(findings: list[dict[str, Any]], repo: str | None = None,
                audit_history: dict[str, int] | None = None, salt: str | None = None,
                model: str | None = None) -> dict[str, Any]:
    """Which review findings to send to verifiers. Each finding: id, file, line (optional), severity (gating or
    backlog), category (optional: "security", or the finding's class id as the reviewer gave it; security is
    "security", "sec", CFG, or a class in the project's review.risk_classes (default ACC, IN, OUT, NET, ENC), in any
    case), confidence (high, medium or low; optional), artifact (optional: a repro test, a script or a screenshot path
    that shows it), will_fix (true when a fixer will act on it).
    salt: the change and round, e.g. "feature/x#3", so each round audits a fresh sample even though reviewers reuse
    ids 1..N; without it the sample still varies by file and line.
    model: the reviewer model whose findings these are (the models tool's pick, e.g. "opus"): the warm-up and the
    rejection rate then count only the rounds logged with that model, so a model new to the project is warmed up on
    its own. Without it, every model's audits count together.
    Returns batches (lists of ids, one verifier each, at most 8, a file's findings together; small files share a
    batch), auto_accepted (ids with an artifact, no verifier needed; confidence alone never accepts), audit (backlog
    findings to verify and count as audited: one in five, picked by a hash of the finding, or every backlog finding
    while fewer than 50 have been audited), skipped (backlog ids not audited) and why per id.
    mode is "full" (every finding verified; the one-in-five audit sample is still named in `audit`, so the rate keeps
    moving) when the audited rejection rate is above 10% over at least 10 audited findings, from audit_history
    ({audited, rejected}) or else the metrics log of `repo` (or $PROOFMARK_REPO). When the log's history can't be read
    (a line that isn't JSON, a bad repository), mode is "full" too: a plan never skips verification on a history it
    couldn't read. history_source says where the history came from, or why there is none. warming_up is true while
    fewer than 50 findings have been audited (no history counts as none): no backlog finding is skipped then.
    A gating, low-confidence security finding is always verified, in a batch of its own."""
    fs = _check_findings(findings)
    if salt is not None and not isinstance(salt, str):
        raise ToolError("salt is a string: the change and round, e.g. \"feature/x#3\"")
    salt = (salt or "").strip()
    if model is not None and not isinstance(model, str):
        raise ToolError("model is the reviewer model's name, e.g. \"opus\"")
    model = (model or "").strip()
    hist, source, failed = _history(repo, audit_history, model)
    security, _ = _security_categories(repo)
    rate = (hist["rejected"] / hist["audited"]) if hist and hist["audited"] else None
    full = failed or bool(hist and hist["audited"] >= FULL_MIN_AUDITED and rate is not None and rate > FULL_RATE)
    audited = hist["audited"] if hist else 0
    warming = audited < WARMUP_AUDITED
    if failed:
        mode_why = f"full: {source}, so every finding is verified"
    elif full:
        mode_why = (f"full: {hist['rejected']} of {hist['audited']} audited findings were rejected "
                    f"({rate:.0%}, above {FULL_RATE:.0%}), so every finding is verified; the audit sample is "
                    "still named so its verdicts bring the rate up to date")
    elif hist and hist["audited"] >= FULL_MIN_AUDITED:
        mode_why = f"targeted: {hist['rejected']} of {hist['audited']} audited findings were rejected ({rate:.0%})"
    elif hist:
        mode_why = (f"targeted: {hist['audited']} audited finding(s) so far; full verification needs a rejection "
                    f"rate above {FULL_RATE:.0%} over at least {FULL_MIN_AUDITED}")
    else:
        mode_why = f"targeted: {source}"
    if warming and not full:
        mode_why += (f"; {audited} of the {WARMUP_AUDITED} audited findings skipping needs, so every backlog finding "
                     "is audited")
    why: dict[str, str] = {}
    alone: list[str] = []
    to_verify: dict[str, list[str]] = {}
    audit_by_file: dict[str, list[str]] = {}
    auto, skipped = [], []
    for f in fs:
        fid, group = f["id"], f["group"]
        backlog_only = f["severity"] == "backlog" and not f["will_fix"]
        picked = backlog_only and audit_pick(fid, f["file"], f["line"], salt)
        if f["severity"] == "gating" and f["category"] in security and f["confidence"] == "low":
            alone.append(fid)
            why[fid] = "gating, low-confidence security finding: always its own verifier"
        elif full and picked:
            audit_by_file.setdefault(group, []).append(fid)
            why[fid] = f"full mode, and in the 1-in-{AUDIT_EVERY} audit sample: verified and counted as audited"
        elif full:
            to_verify.setdefault(group, []).append(fid)
            why[fid] = "full mode: every finding is verified"
        elif not backlog_only:
            what = "gating" if f["severity"] == "gating" else "a fixer will act on it"
            if f["artifact"]:
                auto.append(fid)
                why[fid] = f"{what}, and its artifact shows it: accepted without a verifier"
            else:
                to_verify.setdefault(group, []).append(fid)
                why[fid] = f"{what}, with no artifact: its verdict decides what is fixed"
        elif picked:
            audit_by_file.setdefault(group, []).append(fid)
            why[fid] = f"backlog: in the 1-in-{AUDIT_EVERY} audit sample (by a hash of the finding)"
        elif warming:
            audit_by_file.setdefault(group, []).append(fid)
            why[fid] = (f"backlog: fewer than {WARMUP_AUDITED} findings audited so far, so it is audited rather "
                        "than skipped")
        elif f["artifact"]:
            auto.append(fid)
            why[fid] = "backlog with an artifact: accepted without a verifier"
        else:
            skipped.append(fid)
            why[fid] = "backlog, not acted on now, not in the audit sample: no verifier"
    batches = [[x] for x in alone] + _pack(to_verify)
    audit = [x for ids in audit_by_file.values() for x in ids]
    audit_batches = _pack(audit_by_file)
    return {
        "mode": "full" if full else "targeted",
        "mode_why": mode_why,
        "warming_up": warming,
        "audit_history": hist,
        "history_source": source,
        "batches": batches,
        "auto_accepted": auto,
        "audit": audit,
        "audit_batches": audit_batches,
        "skipped": skipped,
        "why": why,
        "verifiers": len(batches) + len(audit_batches),
        "next": ("Send each batch, and each audit batch, to one verifier (the models tool's closing-verifier role, "
                 "or pr-verifier with experiments.cheap_fix on). Log the round with metrics_round, counting the findings in `audit` as "
                 "audited (in full mode too) and how many of them the verifier rejected, so the next plan knows the "
                 "rejection rate."),
    }


# ---------------------------------------------------------------------------------------------- status_digest

def _git(repo: Path, *args: str) -> tuple[int, str]:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    return r.returncode, r.stdout.strip()


def _ahead_behind(repo: Path, branch: str) -> dict[str, Any] | None:
    """Commits ahead of and behind the upstream, else origin/<branch>; None when there is neither."""
    for ref in ("@{upstream}", f"refs/remotes/origin/{branch}"):
        code, _ = _git(repo, "rev-parse", "--verify", "--quiet", ref)
        if code:
            continue
        code, out = _git(repo, "rev-list", "--left-right", "--count", f"HEAD...{ref}")
        if code == 0 and len(out.split()) == 2:
            ahead, behind = (int(x) for x in out.split())
            _, name = _git(repo, "rev-parse", "--abbrev-ref", ref)
            return {"against": name or ref, "ahead": ahead, "behind": behind}
    return None


def _same_path(a: str) -> str:
    return os.path.normcase(os.path.realpath(a))


def _worktrees(repo: Path) -> tuple[dict[str, Any], set[str]]:
    """The worktrees' branches for the digest, and every worktree's path (normalised) for matching jobs to this
    repository."""
    code, out = _git(repo, "worktree", "list", "--porcelain")
    items: list[str] = []
    paths: set[str] = set()
    if code == 0:
        path = None
        for line in out.splitlines() + [""]:
            if line.startswith("worktree "):
                path = line[len("worktree "):]
                paths.add(_same_path(path))
            elif line.startswith("branch ") and path is not None:
                items.append(line[len("branch "):].removeprefix("refs/heads/"))
                path = None
            elif line == "detached" and path is not None:
                items.append(f"(detached) {Path(path).name}")
                path = None
    paths.add(_same_path(str(repo)))
    return ({"count": len(items), "branches": items[:DIGEST_WORKTREES],
             **({"more": len(items) - DIGEST_WORKTREES} if len(items) > DIGEST_WORKTREES else {})}, paths)


def _running_jobs(ours: set[str]) -> list[dict[str, Any]]:
    """This repository's running delegated jobs, newest first: a job whose job.json names another repository is left
    out; one that names none is kept, since it can't be told apart."""
    root = d.jobs_dir()
    if not root.is_dir():
        return []
    out = []
    unfinished = (p for p in sorted((p for p in root.iterdir() if p.is_dir() and d.JOB_ID.fullmatch(p.name)),
                                    reverse=True)
                  if not (p / "result.json").exists() and not (p / "cancelled.json").exists())
    # Finished jobs are dropped before the cap, so a long job started before many short ones is still seen; the cap
    # only bounds how many unfinished folders are read.
    for jd in [p for _, p in zip(range(200), unfinished)]:
        meta = d.read_json(jd / "job.json") or {}
        where = meta.get("repo")
        if isinstance(where, str) and where and _same_path(where) not in ours:
            continue
        state, _ = d.job_state(jd)
        if state != "running":
            continue
        out.append({"job": jd.name, "branch": meta.get("branch"), "kind": meta.get("kind", "change"),
                    "started_at": meta.get("started_at")})
    return out


def _last_round(change: str, project: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """The change's last logged round (highest round number, then latest `at`) in its latest stretch of activity (as
    metrics_next and metrics_round read it: a branch name reused more than a week later starts again), and a problem
    with the log if any. A record whose round isn't a whole number is left out and counted in the problem."""
    try:
        log = t._read_log()
    except (ToolError, OSError, ValueError) as e:
        return None, str(e)
    rounds = [x for x in log if isinstance(x, dict) and x.get("kind") == "round" and str(x.get("change")) == change
              and (not project or x.get("project") in (None, "", project))]
    whole = [x for x in rounds if isinstance(x.get("round"), int) and not isinstance(x.get("round"), bool)]
    problem = (f"{len(rounds) - len(whole)} round record(s) for {change} have no whole-number round and were left out"
               if len(whole) < len(rounds) else None)
    good = t._change_rounds(log, change, project)
    if not good:
        return None, problem
    last = max(good, key=lambda x: (x["round"], str(x.get("at") or "")))
    keys = ("round", "gating", "other", "confirmed", "rejected", "tier", "action", "at")
    return {k: last[k] for k in keys if last.get(k) is not None}, problem


def _clip(s: Any, n: int = DIGEST_CLIP) -> Any:
    return s[:n - 1] + "…" if isinstance(s, str) and len(s) > n else s


def _fit(out: dict[str, Any]) -> dict[str, Any]:
    """Bring the digest under DIGEST_MAX_CHARS: first cut long names, then drop worktree branches, then running
    jobs, then experiment switches, each with a count of what was left out. over_budget says when even that wasn't
    enough."""
    def over() -> bool:
        return len(json.dumps(out)) > DIGEST_MAX_CHARS
    if over():
        out["branch"] = _clip(out["branch"])
        wt = out["worktrees"]
        wt["branches"] = [_clip(b) for b in wt["branches"]]
        for j in out["running_jobs"]:
            j["branch"] = _clip(j.get("branch"))
        out["experiments_on"] = [_clip(x, 40) for x in out["experiments_on"]]
        if out["last_round"]:
            out["last_round"] = {k: _clip(v, 40) for k, v in out["last_round"].items()}
    while over() and out["worktrees"]["branches"]:
        wt = out["worktrees"]
        wt["branches"] = wt["branches"][:-1]
        wt["more"] = wt["count"] - len(wt["branches"])
    while over() and out["running_jobs"]:
        out["running_jobs"] = out["running_jobs"][:-1]
        out["running_jobs_more"] = out.get("running_jobs_more", 0) + 1
    total = len(out["experiments_on"]) + out.get("experiments_more", 0)
    while over() and out["experiments_on"]:
        out["experiments_on"] = out["experiments_on"][:-1]
        out["experiments_more"] = total - len(out["experiments_on"])
    if over():
        out["over_budget"] = True
    return out


def status_digest(repo: str | None = None, change: str | None = None) -> dict[str, Any]:
    """The work's state in about 500 tokens, for the lead to read instead of rebuilding it: branch, commits ahead of
    and behind origin, how many files are uncommitted, the worktrees, this repository's running delegated jobs, the
    last metrics round for the change, the [experiments] switches that are on, and whether .proofmark.toml is trusted.
    repo: a checkout or worktree (default $PROOFMARK_REPO). change: the id the rounds were logged under
    (metrics_round's change: the branch or the PR number); default the current branch. On a detached HEAD there is
    no branch, so origin is null and the round is looked up only when `change` is given."""
    r = t.resolve_repo(repo)
    cfg = rc.load(r)
    if change is not None and (not isinstance(change, (str, int)) or isinstance(change, bool)
                               or not str(change).strip()):
        raise ToolError("change is the id rounds were logged under: the branch or the PR number")
    code, branch = _git(r, "rev-parse", "--abbrev-ref", "HEAD")
    branch = branch if code == 0 else "(unknown)"
    detached = branch in ("HEAD", "(unknown)")
    code, porcelain = _git(r, "status", "--porcelain")
    dirty = len([x for x in porcelain.splitlines() if x.strip()]) if code == 0 else None
    exp = cfg.get("experiments", {})
    on = sorted(k for k, v in (exp.items() if isinstance(exp, dict) else []) if v is True)
    change_id = str(change).strip() if change is not None else (None if detached else branch)
    rnd, log_problem = _last_round(change_id, cfg.get("project.name", None)) if change_id else (None, None)
    worktrees, ours = _worktrees(r)
    jobs = _running_jobs(ours)
    out: dict[str, Any] = {
        "repo": r.name,
        "branch": "(detached)" if branch == "HEAD" else branch,
        "origin": None if detached else _ahead_behind(r, branch),
        "dirty_files": dirty,
        "worktrees": worktrees,
        "running_jobs": jobs[:DIGEST_JOBS],
        **({"running_jobs_more": len(jobs) - DIGEST_JOBS} if len(jobs) > DIGEST_JOBS else {}),
        "change": change_id,
        "last_round": rnd,
        "experiments_on": on,
        "trusted": cfg.trusted,
    }
    if log_problem:
        out["metrics_problem"] = log_problem[:200]
    if cfg.problems:
        out["config_problems"] = len(cfg.problems)
    return _fit(out)


__all__ = ["verify_plan", "status_digest", "audit_pick", "BATCH_MAX", "AUDIT_EVERY"]
