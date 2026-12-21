"""Which model does which job: the role table (skills/gates/models.json, or the project's own under `models.file`),
checked against what Antigravity offers right now and how much of its quota is left.

Claude Code's models can't be listed from here, so the ones a session may use come from $PROOFMARK_CLAUDE_MODELS (a
comma list of fable, opus, sonnet, haiku; all four when unset). Antigravity's come from `agy models` and `agy usage`,
cached for ten minutes in the delegate jobs folder. agy is only queried under the delegate lock, because two agy
processes at once can wipe its sign-in token: while a delegated job runs, the last check is shown instead.

A role's choice can shift with the job: `size="small"` takes its `small` list, `risk=True` its `risky` role, and
`escalate=n` the n-th step of its `escalate` ladder. A model the project lists in `models.ask_first` is never picked,
only offered: the owner approves it each time. A role's own `ask_first` model the project doesn't list there becomes
the top step of its ladder instead. Roles marked `prefer_antigravity_claude` prefer Antigravity whenever its pick is
a Claude model with quota, since that runs on Google's quota, unless the job is escalated. With
$PROOFMARK_CLAUDE_SHORT set, roles marked `short`
prefer Antigravity whatever model it picks. $PROOFMARK_SECOND_OPINION_MODEL names this machine's own second-opinion
model, tried before the role's list.

The settings come from the project's .proofmark.toml (the call's `repo`, else $PROOFMARK_REPO; defaults without either).
Antigravity is asked only when the project sets `delegate.enabled` and the user has trusted its .proofmark.toml, the
same two conditions delegate_start needs.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import config as rc
from .params import Repo
from . import delegate as d
from .tools import PLUGIN_ROOT, resolve_repo

ROLES_FILE = PLUGIN_ROOT / "skills" / "gates" / "models.json"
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
    """$PROOFMARK_CLAUDE_SHORT: the owner said Claude usage is short."""
    return os.environ.get("PROOFMARK_CLAUDE_SHORT", "").strip().lower() not in ("", "0", "false", "no")


def project_config(repo: str | None = None) -> rc.Config | None:
    """The project's settings: `repo`, else $PROOFMARK_REPO. None when neither names one (the defaults apply). An
    empty `repo` is refused (resolve_repo), never read as "no repository"."""
    if repo is None and not os.environ.get("PROOFMARK_REPO"):
        return None
    return rc.load(resolve_repo(repo))


def roles_file(cfg: rc.Config | None = None) -> Path:
    """models.file (relative to the repository root, or absolute), else the bundled table."""
    f = cfg.get("models.file") if cfg else ""
    if not f:
        return ROLES_FILE
    p = Path(os.path.expanduser(f))
    return p if p.is_absolute() else cfg.root / p


def load_roles(path: Path | None = None) -> dict:
    path = path or ROLES_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ToolError(f"can't read the role table {path} (models.file): {e}")
    except json.JSONDecodeError as e:
        raise ToolError(f"the role table {path} isn't JSON: {e}")
    if not isinstance(data, dict) or not isinstance(data.get("roles"), list):
        raise ToolError(f"{path} has no roles list")
    return data


def claude_models() -> list[str]:
    """The Claude Code models this session may pick: $PROOFMARK_CLAUDE_MODELS, else all four."""
    env = os.environ.get("PROOFMARK_CLAUDE_MODELS", "").strip()
    if not env:
        return list(CLAUDE_ALIASES)
    picked = [m.strip().lower() for m in env.split(",") if m.strip()]
    bad = [m for m in picked if m not in CLAUDE_ALIASES]
    if bad:
        raise ToolError(f"PROOFMARK_CLAUDE_MODELS names {', '.join(bad)}; use {', '.join(CLAUDE_ALIASES)}")
    return picked


def version_of(model_id: str) -> tuple[int, ...]:
    """The numbers in a model id, for sorting versions: claude-opus-5-10-high is (5, 10), after claude-opus-5-6-high."""
    return tuple(int(n) for n in re.findall(r"\d+", model_id))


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


def _job_since(c: dict) -> bool:
    """Has a delegated job started since this check? It spends quota, so the check no longer says what is left."""
    try:
        newest = max((p.stat().st_mtime for p in d.jobs_dir().glob("*/job.json")), default=0.0)
    except OSError:
        return False
    return newest > float(c.get("checked", 0))


def query_antigravity(refresh: bool = False) -> dict:
    """What agy offers and how much quota is left: from the cache when it is under ten minutes old, else asked now."""
    c = cached()
    if c and not refresh and time.time() - float(c.get("checked", 0)) < TTL_SECONDS and not _job_since(c):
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


SECOND_OPINION_ENV = "PROOFMARK_SECOND_OPINION_MODEL"


def own_second_opinion() -> str | None:
    """$PROOFMARK_SECOND_OPINION_MODEL: the agy model id the owner picks for second opinions on this machine."""
    v = os.environ.get(SECOND_OPINION_ENV, "").strip()
    if v and not re.fullmatch(r"[\w.:/-]+", v):
        raise ToolError(f"{SECOND_OPINION_ENV} is {v!r}, which isn't an agy model id")
    return v or None


def pick(entry: dict, claude: list[str], ag: dict, size: str | None = None, escalate: int = 0,
         short: bool = False, ask_first: list[str] | None = None, own: str | None = None,
         tier: str | None = None) -> dict:
    """One role: the first Claude Code model the session may use, and the first Antigravity model on offer with
    quota, with the reason any earlier choice was passed over. size="small" uses the role's `small` list; escalate=n
    the n-th step of its `escalate` ladder (past its end, the last step, and the owner is asked); short puts
    Antigravity first for a role marked `short`. ask_first: the models never picked, only offered (the project's
    `models.ask_first`; its default when None). The role's own `ask_first` model, when the project doesn't hold it
    back, is the top step of its ladder. own: an Antigravity model the owner named for this role, tried first; it is
    picked even when `agy models` doesn't list it (agy takes ids it doesn't list), as long as its group has quota.
    tier: "sonnet" or "opus" (or any name): Antigravity's pick is the newest `claude-<tier>-...-high` model with
    quota, and nothing else, for a role whose own list has a Claude model (others ignore it); null, with the reason in passed_over, when there is none."""
    held = set(rc.DEFAULTS["models"]["ask_first"] if ask_first is None else ask_first)
    passed: list[str] = []
    notes: list[str] = []
    offers = [x for x in entry.get("ask_first", []) if x[0] in held]
    ladder = list(entry.get("escalate", [])) + [x for x in entry.get("ask_first", []) if x[0] not in held]
    choices = entry.get("claude", [])
    if escalate:
        if not ladder:
            notes.append(f"{entry['role']} has no escalation ladder: change the approach instead, or ask the owner"
                         + (" (ask_first offers a stronger model)" if offers else ""))
        else:
            step = min(escalate, len(ladder))
            choices = [ladder[step - 1]] + choices
            notes.append(f"escalation step {step} of {len(ladder)}")
            if escalate >= len(ladder):
                notes.append("top of the ladder: if this fails again, ask the owner"
                             + (" (ask_first offers a stronger model)" if offers else ""))
    elif size == "small" and entry.get("small"):
        choices = entry["small"]
        notes.append("small change with no risk line: the role's `small` list")
    c_pick = None
    for model, effort in choices:
        if model in held:  # a table that lists it outright: offer it instead
            passed.append(f"claude {model}: the project asks first (models.ask_first)")
            offers.append([model, effort])
            continue
        if model in claude:
            c_pick = {"model": model, "effort": effort}
            break
        passed.append(f"claude {model}: not in PROOFMARK_CLAUDE_MODELS")
    ask = None
    for model, effort in offers:
        if model in claude:
            ask = {"model": model, "effort": effort,
                   "note": "never picked: use it only when the owner approves it for this job, asked each time"}
            break
    a_pick = None
    wanted = list(dict.fromkeys(([own] if own else []) + entry.get("antigravity", [])))
    if tier and any(x.startswith("claude-") for x in entry.get("antigravity", [])):  # not a Gemini-only role
        found = [m["id"] for m in ag.get("models", [])
                 if m["id"].startswith(f"claude-{tier}-") and m["id"].endswith("-high")]
        found.sort(key=version_of, reverse=True)  # agy's order isn't newest first
        if ag.get("available") and not found:
            passed.append(f"antigravity {tier}: `agy models` lists no claude-{tier}-...-high model")
        wanted = found[:1] if ag.get("available") else wanted
        own = None
    if wanted and not ag.get("available"):
        passed.append(f"antigravity: {ag.get('reason') or 'not available'}")
    elif wanted:
        offered = {m["id"] for m in ag.get("models", [])}
        for mid in wanted:
            if mid == own:
                ok, why = quota_left(group_of(mid), ag.get("usage", []))
                if not ok:
                    passed.append(f"antigravity {mid} ({SECOND_OPINION_ENV}): {why}")
                    continue
                a_pick = {"model": mid, "quota": why}
                notes.append(f"{SECOND_OPINION_ENV} names {mid}"
                             + ("" if mid in offered else "; `agy models` doesn't list it, so check agy accepts it"))
                break
            if mid not in offered:
                passed.append(f"antigravity {mid}: `agy models` doesn't list it")
                continue
            ok, why = quota_left(group_of(mid), ag.get("usage", []))
            if not ok:
                passed.append(f"antigravity {mid}: {why}")
                continue
            a_pick = {"model": mid, "quota": why}
            break
    res = {"role": entry["role"], "what": entry.get("what"), "claude": c_pick,
           "model": c_pick["model"] if c_pick else None, "effort": c_pick["effort"] if c_pick else None,
           "agent_options": dict(c_pick) if c_pick else None, "antigravity": a_pick,
           "antigravity_when": entry.get("antigravity_when"), "why": entry.get("why"), "passed_over": passed}
    if short and entry.get("short"):
        if a_pick:
            res["prefer"] = "antigravity"
            notes.append("PROOFMARK_CLAUDE_SHORT is set: delegate it to Antigravity (delegate_start) rather than a "
                         "Claude agent")
        else:
            notes.append("PROOFMARK_CLAUDE_SHORT is set, but no Antigravity model is free: use the Claude pick")
    elif (entry.get("prefer_antigravity_claude") and a_pick and group_of(a_pick["model"]) == CLAUDE_GROUP
          and not escalate):  # an escalated job takes the stronger Claude pick, not the model that failed
        res["prefer"] = "antigravity"
        notes.append("a Claude model through Antigravity has quota: delegate one self-contained brief to it "
                     "(delegate_start), on Google's quota rather than the owner's Anthropic plan. Only one job at a "
                     "time: further slices, a brief that needs this session's context, or a busy delegate_start take "
                     "the Claude pick")
    if ask:
        res["ask_first"] = ask
    if not c_pick and not a_pick:
        # Every pick is null: say what to do instead of leaving the caller to read passed_over.
        notes.append("no model is available for this role here (see passed_over): "
                     + ("skip the second opinion and say so in the report" if entry["role"] == "second-opinion"
                        else "ask the owner which model to use" + (" (ask_first offers one)" if ask else "")))
    if notes:
        res["notes"] = notes
    return res


def models(role: Annotated[str | None, Field(description="one role of the table; default every role")] = None,
           refresh: Annotated[bool, Field(description="ask agy again now rather than use its last answer")] = False,
           size: Annotated[str | None, Field(
               description="small (a small change with no risk line: the role's `small` list) or normal")] = None,
           risk: Annotated[bool, Field(
               description="the change touches a review.risks path or a review.risk_classes class: a review role "
                           "takes the security-review model")] = False,
           escalate: Annotated[int, Field(
               description="how many times the same class has failed two rounds in a row; climbs the role's "
                           "ladder")] = 0,
           tier: Annotated[str | None, Field(
               description="sonnet or opus: Antigravity's pick is its Claude model of that tier")] = None,
           repo: Repo = None) -> dict[str, Any]:
    """Which model and effort to give each workflow role (or only `role`), from the role table (models.json, or the
    project's models.file). Pass a role's `agent_options` ({"model", "effort"}) into the agent or stage's options;
    never let an agent inherit the session's model. When the project sets delegate.enabled and its file is trusted,
    also the Antigravity model to pass to delegate_start, from what agy offers now with quota left. A model in
    models.ask_first is offered, never picked: ask the owner first. A role with no pick carries a note saying what to
    do (second-opinion: skip it and say so in the report)."""
    # Antigravity's pick follows the role's antigravity_when and skips any usage group under 20% left. agy is asked at
    # most every ten minutes (sooner once a delegated job has started since) unless refresh is true, and not while a
    # delegated job runs. A `role` the project's own table lacks but the bundled table has (pr-verifier, for a table
    # from before 0.4.0) comes from the bundled table, with a note saying so. `model` and `effort` are null for a role
    # with no Claude pick (second-opinion is another family's).
    cfg = project_config(repo)
    path = roles_file(cfg)
    table = load_roles(path)
    held = cfg.get("models.ask_first") if cfg else None
    by_name = {r["role"]: r for r in table["roles"]}
    names = list(by_name)
    borrowed = None
    if role is not None and role not in names and path.resolve() != ROLES_FILE.resolve():
        # A project table written before a role existed (pr-verifier came in 0.4.0) borrows the bundled entry.
        bundled = {r["role"]: r for r in load_roles(ROLES_FILE)["roles"]}
        if role in bundled:
            borrowed = bundled[role]
            table = {**table, "roles": table["roles"] + [borrowed]}
            by_name[role] = borrowed
    if role is not None and role not in by_name:
        raise ToolError(f"no role {role!r}; roles are {', '.join(names)}")
    if size is not None and size not in SIZES:
        raise ToolError(f"size must be one of {', '.join(SIZES)}")
    if not isinstance(escalate, int) or isinstance(escalate, bool) or escalate < 0:
        raise ToolError("escalate must be a whole number, 0 or more")
    claude = claude_models()
    if cfg is not None and cfg.get("delegate.enabled") and cfg.trusted:
        ag = query_antigravity(refresh)
    elif cfg is not None and cfg.get("delegate.enabled"):
        ag = {"available": False, "models": [], "usage": [], "cached": False,
              "reason": "the project sets delegate.enabled, but its .proofmark.toml isn't trusted, so nothing is "
                        f"delegated to Antigravity until the user runs `{cfg.trust_command}`"}
    else:
        ag = {"available": False, "models": [], "usage": [], "cached": False,
              "reason": "the project doesn't set delegate.enabled, so nothing is delegated to Antigravity"}
    short = claude_short()
    roles = []
    for r in table["roles"]:
        if role is not None and r["role"] != role:
            continue
        if risk and r.get("risky") in by_name:
            target = by_name[r["risky"]]
            p = pick(target, claude, ag, None, escalate, short, held, None, tier)
            p["notes"] = [f"risk: {r['role']} takes the {target['role']} model"] + p.get("notes", [])
            p["role"], p["what"] = r["role"], r.get("what")
        else:
            p = pick(r, claude, ag, None if risk else size, escalate, short, held,
                     own_second_opinion() if r["role"] == "second-opinion" else None, tier)
        if r is borrowed:
            p["notes"] = [f"the project's table ({path.name}) has no {role} role, so this is the bundled table's "
                          "entry; add the role to the project's table to choose its own"] + p.get("notes", [])
        roles.append(p)
    try:
        shown = str(path.relative_to(PLUGIN_ROOT))
    except ValueError:
        shown = str(path)
    return {
        "roles": roles,
        "claude_models": claude,
        "ask_first": list(rc.DEFAULTS["models"]["ask_first"] if held is None else held),
        **({"claude_short": True} if short else {}),
        "antigravity": {"available": ag.get("available", False), "reason": ag.get("reason"),
                        "models": [m["id"] for m in ag.get("models", [])], "usage": ag.get("usage", []),
                        "checked_at": ag.get("checked_at"), "cached": ag.get("cached", False),
                        **({"note": ag["note"]} if ag.get("note") else {})},
        "rule": "Antigravity runs one job at a time: one delegate_start at once, never as part of a parallel fan-out.",
        "table": shown,
        **({"config_problems": cfg.problems} if cfg is not None and cfg.problems else {}),
    }
