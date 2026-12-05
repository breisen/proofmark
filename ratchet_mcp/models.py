"""Which model does which job: the role table in skills/workflow/models.json, checked against what Antigravity offers
right now and how much of its quota is left.

Claude Code's models can't be listed from here, so the ones a session may use come from $RATCHET_CLAUDE_MODELS (a
comma list of fable, opus, sonnet, haiku; all four when unset). Antigravity's come from `agy models` and `agy usage`,
cached for ten minutes in the delegate jobs folder. agy is only queried under the delegate lock, because two agy
processes at once can wipe its sign-in token: while a delegated job runs, the last check is shown instead.

A role's choice can shift with the job: `size="small"` takes its `small` list, `risk=True` its `risky` role, and
`escalate=n` the n-th step of its `escalate` ladder. A model under `ask_first` (Fable) is never picked, only offered:
the owner approves it each time. With $RATCHET_CLAUDE_SHORT set, roles marked `short` prefer Antigravity.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from . import delegate as d
from .tools import PLUGIN_ROOT

ROLES_FILE = PLUGIN_ROOT / "skills" / "workflow" / "models.json"
CACHE = "models-cache.json"
QUERY_JOB = "models-query"  # the lock's holder while agy is asked
TTL_SECONDS = 600
MIN_LEFT = 20  # percent: below this in either window, a usage group is skipped
CLAUDE_ALIASES = ("fable", "opus", "sonnet", "haiku")
CLAUDE_GROUP = "Claude and GPT models"
GEMINI_GROUP = "Gemini Models"
MODEL_ID = re.compile(r"[\w.:/-]+")
SIZES = ("small", "normal")


def claude_short() -> bool:
    """$RATCHET_CLAUDE_SHORT: the owner said Claude usage is short."""
    return os.environ.get("RATCHET_CLAUDE_SHORT", "").strip().lower() not in ("", "0", "false", "no")


def load_roles() -> dict:
    data = json.loads(ROLES_FILE.read_text(encoding="utf-8"))
    if not isinstance(data.get("roles"), list):
        raise ToolError(f"{ROLES_FILE} has no roles list")
    return data


def claude_models() -> list[str]:
    """The Claude Code models this session may pick: $RATCHET_CLAUDE_MODELS, else all four."""
    env = os.environ.get("RATCHET_CLAUDE_MODELS", "").strip()
    if not env:
        return list(CLAUDE_ALIASES)
    picked = [m.strip().lower() for m in env.split(",") if m.strip()]
    bad = [m for m in picked if m not in CLAUDE_ALIASES]
    if bad:
        raise ToolError(f"RATCHET_CLAUDE_MODELS names {', '.join(bad)}; use {', '.join(CLAUDE_ALIASES)}")
    return picked


def group_of(model_id: str) -> str:
    """The usage group `agy usage` counts a model against."""
    return CLAUDE_GROUP if model_id.startswith(("claude-", "gpt-")) else GEMINI_GROUP


# --------------------------------------------------------------------------------------------- reading agy

def parse_models(text: str) -> list[dict]:
    """`agy models` prints one `id<TAB>name` line per model, after a "Fetching..." line."""
    out = []
    for line in text.splitlines():
        parts = line.strip().split("\t")
        if len(parts) >= 2 and MODEL_ID.fullmatch(parts[0]):
            out.append({"id": parts[0], "name": parts[1].strip()})
    return out


def parse_usage(text: str) -> list[dict]:
    """`agy usage` prints `group<TAB>window label<TAB>NN%<TAB>reset time` lines. A reset time in 1970 means the window
    hasn't started, so it is left out."""
    out = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 3 or not re.fullmatch(r"\d+(?:\.\d+)?%", parts[2]):
            continue
        label = parts[1].lower()
        window = "weekly" if "week" in label else "five_hour" if "five" in label or "5" in label else label
        resets = parts[3] if len(parts) > 3 and parts[3] and not parts[3].startswith("1970") else None
        out.append({"group": parts[0], "window": window, "left_percent": float(parts[2][:-1]), "resets": resets})
    return out


def _run_agy(agy: list[str], arg: str, timeout: float = 90) -> str:
    """Run `agy <arg>` in its own process group, so a timeout stops it and anything it started before the lock is
    given back."""
    kw: dict[str, Any] = ({"creationflags": d.CREATE_NEW_PROCESS_GROUP | d.CREATE_NO_WINDOW} if d.WINDOWS
                          else {"start_new_session": True})
    p = subprocess.Popen(agy + [arg], stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace", **kw)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        d.kill_tree(d.ident(p.pid), p)
        try:
            p.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise RuntimeError(f"`agy {arg}` didn't answer within {timeout:g}s; it was stopped")
    if p.returncode:
        raise RuntimeError(f"`agy {arg}` exited {p.returncode}: {(err or out).strip()[-300:]}")
    return out


def _cache_path() -> Path:
    return d.jobs_dir() / CACHE


def cached() -> dict | None:
    """The last good check, or None when there is none or the file isn't one this module wrote."""
    c = d.read_json(_cache_path())
    if not c or not c.get("available"):
        return None
    try:
        checked = float(c.get("checked"))
    except (TypeError, ValueError):
        return None
    models, usage = c.get("models"), c.get("usage", [])
    if (checked > time.time() + 60 or not isinstance(models, list) or not isinstance(usage, list)
            or not all(isinstance(x, dict) and isinstance(x.get("id"), str) for x in models)
            or not all(isinstance(u, dict) and isinstance(u.get("left_percent"), (int, float)) for u in usage)):
        return None
    return c


def known_model_ids() -> list[str] | None:
    """The model ids from the last successful check, for delegate_start's warning; None when there was none."""
    c = cached()
    return [m["id"] for m in c["models"]] if c else None


def query_antigravity(refresh: bool = False) -> dict:
    """What agy offers and how much quota is left: from the cache when it is under ten minutes old, else asked now."""
    c = cached()
    if c and not refresh and time.time() - float(c.get("checked", 0)) < TTL_SECONDS:
        return {**c, "cached": True}
    try:
        agy = d.find_agy()
    except ToolError as e:
        return {"available": False, "reason": str(e), "models": [], "usage": [], "cached": False}
    root = d.jobs_dir()
    try:
        d.acquire_lock(root, QUERY_JOB)
    except ToolError as e:
        if c:
            return {**c, "cached": True, "note": f"not asked again: {e}. This is the check from {c.get('checked_at')}"}
        return {"available": False, "reason": f"not asked: {e}", "models": [], "usage": [], "cached": False}
    try:
        models = parse_models(_run_agy(agy, "models"))
        usage = parse_usage(_run_agy(agy, "usage"))
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        return {"available": False, "reason": f"{type(e).__name__}: {e}"[:400], "models": [], "usage": [],
                "cached": False}
    finally:
        for attempt in range(3):  # a lock left behind goes stale on its own after ten minutes (delegate._lock_live)
            try:
                d.release_lock(root, QUERY_JOB)
                break
            except ToolError:
                time.sleep(1)
    if not models:  # not cached: the last good check stays, and the next call asks again
        return {"available": False, "reason": "`agy models` listed no models; is it signed in?", "models": [],
                "usage": usage, "cached": False}
    res = {"available": True, "reason": None, "models": models, "usage": usage, "checked": time.time(),
           "checked_at": d.now()}
    d.write_json(_cache_path(), res)
    return {**res, "cached": False}


# ------------------------------------------------------------------------------------------------- picking

def quota_left(group: str, usage: list[dict]) -> tuple[bool, str]:
    rows = [u for u in usage if u.get("group") == group]
    if not rows:
        return True, f"`agy usage` shows no {group} line"
    low = [u for u in rows if float(u.get("left_percent", 0)) < MIN_LEFT]
    if low:
        u = low[0]
        return False, (f"{group} has {u['left_percent']:g}% left of its {u['window']} quota"
                       + (f", until {u['resets']}" if u.get("resets") else ""))
    return True, ", ".join(f"{u['window']} {u['left_percent']:g}% left" for u in rows)


def pick(entry: dict, claude: list[str], ag: dict, size: str | None = None, escalate: int = 0,
         short: bool = False) -> dict:
    """One role: the first Claude Code model the session may use, and the first Antigravity model on offer with
    quota, with the reason any earlier choice was passed over. size="small" uses the role's `small` list; escalate=n
    the n-th step of its `escalate` ladder (past its end, the last step, and the owner is asked); short puts
    Antigravity first for a role marked `short`."""
    passed: list[str] = []
    notes: list[str] = []
    choices = entry.get("claude", [])
    if escalate:
        ladder = entry.get("escalate", [])
        if not ladder:
            notes.append(f"{entry['role']} has no escalation ladder: change the approach instead, or ask the owner"
                         + (" (ask_first offers a stronger model)" if entry.get("ask_first") else ""))
        else:
            step = min(escalate, len(ladder))
            choices = [ladder[step - 1]] + choices
            notes.append(f"escalation step {step} of {len(ladder)}")
            if escalate >= len(ladder):
                notes.append("top of the ladder: if this fails again, ask the owner"
                             + (" (ask_first offers a stronger model)" if entry.get("ask_first") else ""))
    elif size == "small" and entry.get("small"):
        choices = entry["small"]
        notes.append("small change with no risk line: the role's `small` list")
    c_pick = None
    for model, effort in choices:
        if model in claude:
            c_pick = {"model": model, "effort": effort}
            break
        passed.append(f"claude {model}: not in RATCHET_CLAUDE_MODELS")
    ask = None
    for model, effort in entry.get("ask_first", []):
        if model in claude:
            ask = {"model": model, "effort": effort,
                   "note": "never picked: use it only when the owner approves it for this job, asked each time"}
            break
    a_pick = None
    wanted = entry.get("antigravity", [])
    if wanted and not ag.get("available"):
        passed.append(f"antigravity: {ag.get('reason') or 'not available'}")
    elif wanted:
        offered = {m["id"] for m in ag.get("models", [])}
        for mid in wanted:
            if mid not in offered:
                passed.append(f"antigravity {mid}: `agy models` doesn't list it")
                continue
            ok, why = quota_left(group_of(mid), ag.get("usage", []))
            if not ok:
                passed.append(f"antigravity {mid}: {why}")
                continue
            a_pick = {"model": mid, "quota": why}
            break
    res = {"role": entry["role"], "what": entry.get("what"), "claude": c_pick, "antigravity": a_pick,
           "antigravity_when": entry.get("antigravity_when"), "why": entry.get("why"), "passed_over": passed}
    if short and entry.get("short"):
        if a_pick:
            res["prefer"] = "antigravity"
            notes.append("RATCHET_CLAUDE_SHORT is set: delegate it to Antigravity (delegate_start) rather than a "
                         "Claude agent")
        else:
            notes.append("RATCHET_CLAUDE_SHORT is set, but no Antigravity model is free: use the Claude pick")
    if ask:
        res["ask_first"] = ask
    if notes:
        res["notes"] = notes
    return res


def models(role: str | None = None, refresh: bool = False, size: str | None = None, risk: bool = False,
           escalate: int = 0) -> dict[str, Any]:
    """Which model to use for a job in the workflow. For each role (lead, closing-check, closing-verifier,
    security-review, pr-review, second-opinion, implement, fix, search, design-judge, app-test), or only `role`: the
    Claude Code model and effort to give an agent or workflow stage, and the Antigravity model to pass to
    delegate_start when the role's antigravity_when says to use it, chosen from what `agy models` lists now and
    skipping any usage group under 20% left. Antigravity is checked at most every ten minutes unless refresh is true,
    and not while a delegated job runs.
    size: "small" (a Small task in §1's table, with no risk line) or "normal". risk: true when review_package lists
    auth, share links or phone receiver, or the change touches ACC, IN, OUT, NET or ENC; a review role then takes the
    security-review model. escalate: 1, 2, … for each time the same class has failed two rounds in a row; it climbs the
    role's ladder. A model under ask_first (Fable) is offered, never picked: ask the owner before using it."""
    table = load_roles()
    by_name = {r["role"]: r for r in table["roles"]}
    names = list(by_name)
    if role is not None and role not in names:
        raise ToolError(f"no role {role!r}; roles are {', '.join(names)}")
    if size is not None and size not in SIZES:
        raise ToolError(f"size must be one of {', '.join(SIZES)}")
    if not isinstance(escalate, int) or isinstance(escalate, bool) or escalate < 0:
        raise ToolError("escalate must be a whole number, 0 or more")
    claude = claude_models()
    ag = query_antigravity(refresh)
    short = claude_short()
    roles = []
    for r in table["roles"]:
        if role is not None and r["role"] != role:
            continue
        if risk and r.get("risky") in by_name:
            target = by_name[r["risky"]]
            p = pick(target, claude, ag, None, escalate, short)
            p["notes"] = [f"risk: {r['role']} takes the {target['role']} model"] + p.get("notes", [])
            p["role"], p["what"] = r["role"], r.get("what")
        else:
            p = pick(r, claude, ag, None if risk else size, escalate, short)
        roles.append(p)
    return {
        "roles": roles,
        "claude_models": claude,
        **({"claude_short": True} if short else {}),
        "antigravity": {"available": ag.get("available", False), "reason": ag.get("reason"),
                        "models": [m["id"] for m in ag.get("models", [])], "usage": ag.get("usage", []),
                        "checked_at": ag.get("checked_at"), "cached": ag.get("cached", False),
                        **({"note": ag["note"]} if ag.get("note") else {})},
        "rule": "Antigravity runs one job at a time: one delegate_start at once, never as part of a parallel fan-out.",
        "table": str(ROLES_FILE.relative_to(PLUGIN_ROOT)),
    }
