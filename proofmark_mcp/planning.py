"""Planning tools for the lead: which findings need a verifier (verify_plan), and the state of the work in one short
read (status_digest), so the lead neither verifies every finding nor rebuilds state from many calls.

verify_plan sends to verifiers only the findings whose verdict changes a decision: gating findings without an artifact
(a repro test, a script, a screenshot) and findings a fixer will act on. A finding with an artifact is accepted
without a verifier; confidence alone never accepts one. One backlog finding in five is audited, picked by a hash of
its id, and when the audited rejection rate passes 10% over at least 10 audited findings, every finding is verified
again. A gating, low-confidence security finding always gets a verifier of its own.
"""
from __future__ import annotations

import hashlib
import json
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
SEVERITIES = ("gating", "backlog")
CONFIDENCES = ("high", "medium", "low")
DIGEST_MAX_CHARS = 2000  # about 500 tokens
DIGEST_WORKTREES = 6
DIGEST_JOBS = 4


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
        out.append({"id": fid, "file": file.strip().replace("\\", "/"), "severity": sev, "confidence": conf,
                    "category": str(cat).strip().lower() if cat else "", "artifact": (art or "").strip(),
                    "will_fix": will_fix})
    return out


def audit_pick(fid: str) -> bool:
    """Whether a backlog finding is in the audit sample: one id in AUDIT_EVERY, by a hash of the id, so the same
    finding is picked on every call and on every machine."""
    return int.from_bytes(hashlib.sha256(fid.encode("utf-8")).digest()[:8], "big") % AUDIT_EVERY == 0


def _history(repo: str | None, given: Any) -> tuple[dict[str, Any] | None, str]:
    """The audit history ({audited, rejected}) and where it came from: `given`, else the metrics log's
    audit_rejection_rate when that helper exists. None when there is none."""
    if given is not None:
        if not isinstance(given, dict):
            raise ToolError("audit_history is {\"audited\": N, \"rejected\": M}")
        try:
            audited, rejected = int(given.get("audited", 0)), int(given.get("rejected", 0))
        except (TypeError, ValueError):
            raise ToolError("audit_history's audited and rejected are whole numbers")
        if audited < 0 or rejected < 0 or rejected > audited:
            raise ToolError("audit_history: rejected is between 0 and audited")
        return {"audited": audited, "rejected": rejected}, "audit_history argument"
    try:
        from .tools import audit_rejection_rate  # lane M's helper; older servers don't have it
    except (ImportError, AttributeError):
        return None, "no audit history: the metrics log can't report audits yet"
    try:
        h = audit_rejection_rate(repo)
    except ToolError as e:
        return None, f"no audit history: {e}"
    if not isinstance(h, dict):
        return None, "no audit history"
    try:
        return {"audited": int(h.get("audited") or 0), "rejected": int(h.get("rejected") or 0)}, "metrics log"
    except (TypeError, ValueError):
        return None, "no audit history: the metrics log's audit counts aren't numbers"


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
                audit_history: dict[str, int] | None = None) -> dict[str, Any]:
    """Which review findings to send to verifiers. Each finding: id, file, line (optional), severity (gating or
    backlog), category (optional, e.g. security), confidence (high, medium or low; optional), artifact (optional: a
    repro test, a script or a screenshot path that shows it), will_fix (true when a fixer will act on it).
    Returns batches (lists of ids, one verifier each, at most 8, a file's findings together), auto_accepted (ids with
    an artifact, no verifier needed; confidence alone never accepts), audit (one backlog finding in five, picked by a
    hash of its id: verify these too, and log what they found), skipped (backlog ids not audited) and why per id.
    mode is "full" (every finding batched) when the audited rejection rate is above 10% over at least 10 audited
    findings, from audit_history ({audited, rejected}) or else the metrics log of `repo` (or $PROOFMARK_REPO).
    A gating, low-confidence security finding is always verified, in a batch of its own."""
    fs = _check_findings(findings)
    hist, source = _history(repo, audit_history)
    rate = (hist["rejected"] / hist["audited"]) if hist and hist["audited"] else None
    full = bool(hist and hist["audited"] >= FULL_MIN_AUDITED and rate is not None and rate > FULL_RATE)
    if full:
        mode_why = (f"full: {hist['rejected']} of {hist['audited']} audited findings were rejected "
                    f"({rate:.0%}, above {FULL_RATE:.0%}), so every finding is verified")
    elif hist and hist["audited"] >= FULL_MIN_AUDITED:
        mode_why = f"targeted: {hist['rejected']} of {hist['audited']} audited findings were rejected ({rate:.0%})"
    elif hist:
        mode_why = (f"targeted: {hist['audited']} audited finding(s) so far; full verification needs a rejection "
                    f"rate above {FULL_RATE:.0%} over at least {FULL_MIN_AUDITED}")
    else:
        mode_why = f"targeted: {source}"
    why: dict[str, str] = {}
    alone: list[str] = []
    to_verify: dict[str, list[str]] = {}
    audit_by_file: dict[str, list[str]] = {}
    auto, skipped = [], []
    for f in fs:
        fid = f["id"]
        if f["severity"] == "gating" and f["category"] == "security" and f["confidence"] == "low":
            alone.append(fid)
            why[fid] = "gating, low-confidence security finding: always its own verifier"
        elif full:
            to_verify.setdefault(f["file"], []).append(fid)
            why[fid] = "full mode: every finding is verified"
        elif f["severity"] == "gating" or f["will_fix"]:
            what = "gating" if f["severity"] == "gating" else "a fixer will act on it"
            if f["artifact"]:
                auto.append(fid)
                why[fid] = f"{what}, and its artifact shows it: accepted without a verifier"
            else:
                to_verify.setdefault(f["file"], []).append(fid)
                why[fid] = f"{what}, with no artifact: its verdict decides what is fixed"
        elif audit_pick(fid):
            audit_by_file.setdefault(f["file"], []).append(fid)
            why[fid] = f"backlog: in the 1-in-{AUDIT_EVERY} audit sample (by a hash of its id)"
        elif f["artifact"]:
            auto.append(fid)
            why[fid] = "backlog with an artifact: accepted without a verifier"
        else:
            skipped.append(fid)
            why[fid] = "backlog, not acted on now, not in the audit sample: no verifier"
    batches = [[x] for x in alone] + _pack(to_verify)
    audit = [x for ids in audit_by_file.values() for x in ids]
    return {
        "mode": "full" if full else "targeted",
        "mode_why": mode_why,
        "audit_history": hist,
        "batches": batches,
        "auto_accepted": auto,
        "audit": audit,
        "audit_batches": _pack(audit_by_file),
        "skipped": skipped,
        "why": why,
        "verifiers": len(batches) + len(_pack(audit_by_file)),
        "next": ("Send each batch, and each audit batch, to one verifier (the models tool's pr-verifier or "
                 "closing-verifier role). Log the round with metrics_round, counting the audited findings and how "
                 "many of them the verifier rejected, so the next plan knows the rejection rate."),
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


def _worktrees(repo: Path) -> dict[str, Any]:
    code, out = _git(repo, "worktree", "list", "--porcelain")
    items: list[str] = []
    if code == 0:
        path = None
        for line in out.splitlines() + [""]:
            if line.startswith("worktree "):
                path = line[len("worktree "):]
            elif line.startswith("branch ") and path is not None:
                items.append(line[len("branch "):].removeprefix("refs/heads/"))
                path = None
            elif line == "detached" and path is not None:
                items.append(f"(detached) {Path(path).name}")
                path = None
    return {"count": len(items), "branches": items[:DIGEST_WORKTREES],
            **({"more": len(items) - DIGEST_WORKTREES} if len(items) > DIGEST_WORKTREES else {})}


def _running_jobs() -> list[dict[str, Any]]:
    root = d.jobs_dir()
    if not root.is_dir():
        return []
    out = []
    for jd in sorted((p for p in root.iterdir() if p.is_dir() and d.JOB_ID.fullmatch(p.name)), reverse=True)[:50]:
        if (jd / "result.json").exists() or (jd / "cancelled.json").exists():
            continue
        state, _ = d.job_state(jd)
        if state != "running":
            continue
        meta = d.read_json(jd / "job.json") or {}
        out.append({"job": jd.name, "branch": meta.get("branch"), "kind": meta.get("kind", "change"),
                    "started_at": meta.get("started_at")})
    return out[:DIGEST_JOBS]


def _last_round(change: str, project: str | None) -> tuple[dict[str, Any] | None, str | None]:
    try:
        log = t._read_log()
    except ToolError as e:
        return None, str(e)
    rounds = [x for x in log if x.get("kind") == "round" and str(x.get("change")) == change
              and (not project or x.get("project") in (None, "", project))]
    if not rounds:
        return None, None
    last = max(rounds, key=lambda x: (x.get("round", 0), x.get("at", "")))
    keys = ("round", "gating", "other", "confirmed", "rejected", "tier", "action", "at")
    return {k: last[k] for k in keys if last.get(k) is not None}, None


def status_digest(repo: str | None = None) -> dict[str, Any]:
    """The work's state in about 500 tokens, for the lead to read instead of rebuilding it: branch, commits ahead of
    and behind origin, how many files are uncommitted, the worktrees, running delegated jobs, the last metrics round
    for this branch (the change id), the [experiments] switches that are on, and whether .proofmark.toml is trusted.
    repo: a checkout or worktree (default $PROOFMARK_REPO)."""
    r = t.resolve_repo(repo)
    cfg = rc.load(r)
    code, branch = _git(r, "rev-parse", "--abbrev-ref", "HEAD")
    branch = branch if code == 0 else "(unknown)"
    code, porcelain = _git(r, "status", "--porcelain")
    dirty = len([x for x in porcelain.splitlines() if x.strip()]) if code == 0 else None
    exp = cfg.get("experiments", {})
    on = sorted(k for k, v in (exp.items() if isinstance(exp, dict) else []) if v is True)
    rnd, log_problem = _last_round(branch, cfg.get("project.name", None))
    out: dict[str, Any] = {
        "repo": r.name,
        "branch": branch,
        "origin": _ahead_behind(r, branch),
        "dirty_files": dirty,
        "worktrees": _worktrees(r),
        "running_jobs": _running_jobs(),
        "last_round": rnd,
        "experiments_on": on,
        "trusted": cfg.trusted,
    }
    if log_problem:
        out["metrics_problem"] = log_problem[:200]
    if cfg.problems:
        out["config_problems"] = len(cfg.problems)
    while len(json.dumps(out)) > DIGEST_MAX_CHARS and out["worktrees"]["branches"]:
        wt = out["worktrees"]
        wt["branches"] = wt["branches"][:-1]
        wt["more"] = wt["count"] - len(wt["branches"])
    return out


__all__ = ["verify_plan", "status_digest", "audit_pick", "BATCH_MAX", "AUDIT_EVERY"]
