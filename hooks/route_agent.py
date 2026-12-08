"""PreToolUse hook for the Agent tool: picks a subagent's model from hooks/routing.json.

Claude Code runs it before every Agent call, with the call as JSON on stdin. It recognises the call's stage (a
Superpowers implementer, task reviewer, re-reviewer or code reviewer), then:

- fills in the stage's default model when the call names none (an omitted model inherits the session's, usually the
  most expensive);
- raises a model below the stage's floor, or below the risk floor when a review's prompt names a path matching the
  project's `review.risks`;
- never lowers a model, never picks Fable, and leaves every other agent alone;
- sends an implementer to the stage's `agy_agent` (proofmark:agy-implementer) when hooks/agy_ready.py says
  Antigravity can take the task now, and to its `agent` otherwise. A call naming the `agy_agent` is never refused for
  its type: that agent hands the task back to Claude by itself. Reviews never go to Antigravity.

A call that needs a change is refused, never rewritten: the refusal names the fields to resend (the stage's lean
agent as `subagent_type`, and the model), and the resend goes ahead untouched. Claude Code's auto mode reviews a call
before hooks run and refuses one a hook changed afterwards, so a rewrite cost the same round trip without saying what
to send. A lead that passes the lean agent and model from the start is never refused. Every Agent call is logged to
$PROOFMARK_ROUTING_LOG (default ~/.claude/proofmark-routing.jsonl) with its stage and what was done. PROOFMARK_OFF
containing `routing` turns it off. PROOFMARK_REVIEW_FLOOR (haiku, sonnet or opus) sets the per-task review's default
and floor on this machine; a review naming a risk path still runs on the risk floor. Any error leaves the call unchanged.

Standard library only, so it runs on the system python3 without the plugin's environment; the risk check reads
`.proofmark.toml` with tomllib, so it needs Python 3.11 and is skipped on older ones. Reading the settings runs `git`
in the session's folder (to find the repository root and default branch). Input is read as UTF-8 on every platform.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLE = HERE / "routing.json"
CONFIG = HERE.parent / "skills" / "gates" / "scripts" / "proofmark_config.py"
AGY_READY = HERE / "agy_ready.py"
PATH_TOKEN = re.compile(r"(?:[A-Za-z]:)?[/\\]?[\w.\-]+(?:[/\\][\w.\-]+)+|[\w\-]+\.[A-Za-z]{1,6}\b")
DIFF_PATH = re.compile(r"^(?:\+\+\+ b/|--- a/|diff --git a/)(\S+)", re.M)
MAX_TOKENS, MAX_TOKEN_LEN, MAX_DIFF_BYTES = 300, 300, 2_000_000


def log_path() -> Path:
    env = os.environ.get("PROOFMARK_ROUTING_LOG", "").strip()
    return Path(os.path.expanduser(env)) if env else Path.home() / ".claude" / "proofmark-routing.jsonl"


def write_log(entry: dict) -> None:
    try:
        p = log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError:
        pass  # logging never blocks an agent


def norm(model) -> str | None:
    """A model as one of the table's names: an alias, or a full id such as claude-opus-5-5."""
    if not isinstance(model, str) or not model.strip():
        return None
    m = model.lower()
    for name in ("haiku", "sonnet", "opus", "fable"):
        if name in m:
            return name
    return m


def agent_model(agent: str) -> str | None:
    """The model a plugin agent's frontmatter sets (agents/<name>.md), which a call naming it with no model runs on."""
    try:
        text = (HERE.parent / "agents" / f"{agent.split(':', 1)[-1]}.md").read_text(encoding="utf-8")
        front = text.split("---", 2)[1]
    except (OSError, IndexError):
        return None
    m = re.search(r"^model:\s*(\S+)\s*$", front, re.M)
    return norm(m.group(1)) if m else None


def stage_of(table: dict, call: dict) -> str:
    typ = call.get("subagent_type", "general-purpose")
    lean = {st.get(k) for st in table["stages"].values() for k in ("agent", "agy_agent") if st.get(k)}
    if typ != "general-purpose" and typ not in lean:
        return "other"  # typed agents (Explore, other plugin agents) carry their own models
    # Descriptions first: a stage's own description wins over another stage's words quoted inside a prompt.
    for field in ("description", "prompt"):
        for name, st in table["stages"].items():
            pattern = st.get("match", {}).get(field)
            if pattern and re.search(pattern, str(call.get(field, ""))) and \
                    typ in ("general-purpose", st.get("agent"), st.get("agy_agent")):
                return name
    return "other"


def changed_paths(root: Path, prompt: str) -> list[str]:
    """Repository-relative paths the prompt names, directly or in a diff file it names (Superpowers' reviewers get the
    change as a diff file). Absolute paths inside the repository, `./x` and `x\\y` are made relative with `/`."""
    out: list[str] = []
    for tok in PATH_TOKEN.findall(prompt)[:MAX_TOKENS]:
        if len(tok) > MAX_TOKEN_LEN:
            continue
        p = tok.rstrip(".").replace("\\", "/")
        f = Path(p)
        if f.is_absolute():
            try:
                if f.is_file() and f.stat().st_size <= MAX_DIFF_BYTES and f.suffix in (".diff", ".patch", ".md", ".txt"):
                    text = f.read_text(encoding="utf-8", errors="replace")
                    out += [m for m in DIFF_PATH.findall(text)[:MAX_TOKENS] if len(m) <= MAX_TOKEN_LEN]
                p = f.resolve().relative_to(root).as_posix()
            except (OSError, ValueError):
                continue
        while p.startswith("./"):
            p = p[2:]
        out.append(p)
    return out


def risks_named(cwd: str, prompt: str) -> list[str]:
    """The project's review.risks whose paths match a path the prompt names. Read only to raise a model, so an
    untrusted or broken settings file can't lower anything; any problem reading it means no risk found."""
    try:
        spec = importlib.util.spec_from_file_location("proofmark_config_hook", CONFIG)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cfg = mod.load(cwd)
        risks = cfg.get("review.risks") or []
        root = Path(cfg.root).resolve()
    except Exception:  # weakened: no risk found only means no raise; the call keeps its model or the stage default
        return []
    paths = changed_paths(root, prompt)
    hit = []
    for r in risks:
        try:
            rx = re.compile(r["paths"])
        except (re.error, KeyError, TypeError):
            continue
        if any(rx.search(p) for p in paths):
            hit.append(r.get("name", r["paths"]))
    return hit


def decide(table: dict, call: dict, cwd: str) -> tuple[str, str | None, str, list[str]]:
    """(stage, model to set or None, action, risks). The stage's lean agent is applied separately (lean_agent)."""
    order = table["order"]
    rank = {m: i for i, m in enumerate(order)}
    stage = stage_of(table, call)
    if stage == "other":
        return stage, None, "kept", []
    st = dict(table["stages"][stage])
    own = norm(os.environ.get("PROOFMARK_REVIEW_FLOOR", ""))
    if stage == "sp-task-review" and own in rank and own != "fable":
        st["default"] = st["floor"] = own  # the machine's own task-review model; a risk path still raises it below
    have = norm(call.get("model"))
    typ = call.get("subagent_type")
    if have is None and typ and typ in (st.get("agent"), st.get("agy_agent")):
        have = agent_model(typ)  # the lean agent runs on its frontmatter's model
    floors = [st.get("floor")]
    risks: list[str] = []
    rf = table.get("risk_floor") or {}
    if stage in rf.get("stages", []):
        risks = risks_named(cwd, str(call.get("prompt", "")))
        if risks:
            floors.append(rf.get("model"))
    floor = max((f for f in floors if f in rank), key=rank.get, default=None)
    if have is None:
        want = st.get("default")
        if floor and (want not in rank or rank[want] < rank[floor]):
            want = floor
        if want == "fable" or want not in rank:
            return stage, None, "kept", risks
        return stage, want, "filled", risks
    # An unknown value ("inherit", "default") counts as below every floor; with no floor it is left as it is.
    if floor and floor != "fable" and (have not in rank or rank[have] < rank[floor]):
        return stage, floor, "raised", risks
    return stage, None, "kept", risks


def lean_agent(table: dict, stage: str, agy: bool = False) -> str | None:
    """The agent a stage runs as instead of general-purpose: a short tool list, so it starts lean. With `agy`, the
    stage's Antigravity agent when it has one."""
    st = table["stages"].get(stage) or {}
    for key in (("agy_agent", "agent") if agy else ("agent",)):
        if isinstance(st.get(key), str) and st.get(key):
            return st[key]
    return None


def agy_check(cwd: str) -> tuple[bool, str]:
    """hooks/agy_ready.py's answer; any failure loading it is a no, so the task stays with Claude."""
    try:
        spec = importlib.util.spec_from_file_location("proofmark_agy_ready_hook", AGY_READY)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ok, why = mod.agy_can_take(cwd)
        return bool(ok is True), str(why)
    except Exception as e:  # weakened: no answer means no Antigravity, the call routes as before
        return False, f"could not tell ({type(e).__name__})"


def main() -> int:
    try:
        # Claude Code sends UTF-8; the locale encoding (cp1252 on Windows) would garble the prompt sent back.
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (ValueError, OSError):
        return 0
    if not isinstance(event, dict) or event.get("tool_name") not in ("Agent", "Task"):
        return 0
    call = event.get("tool_input")
    if not isinstance(call, dict):
        return 0
    entry = {"ts": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
             "session_id": event.get("session_id"), "agent_id": event.get("agent_id"), "cwd": event.get("cwd"),
             "subagent_type": call.get("subagent_type", "general-purpose"),
             "description": str(call.get("description", ""))[:120], "model_in": call.get("model")}
    off = {x.strip() for x in os.environ.get("PROOFMARK_OFF", "").split(",")}
    try:
        table = json.loads(TABLE.read_text(encoding="utf-8"))
        stage, model, action, risks = decide(table, call, event.get("cwd") or os.getcwd())
    except Exception as e:  # weakened: fail open, the call goes ahead unchanged and the error is logged
        write_log({**entry, "stage": None, "model_out": None, "action": "error", "error": repr(e)[:200], "risk": []})
        return 0
    # stage_of only names a stage for general-purpose calls (or a type left out) and the stage's own lean agents, so
    # another typed agent is never swapped.
    agy_agent = (table["stages"].get(stage) or {}).get("agy_agent") if stage != "other" else None
    agy_ok = False
    if agy_agent:  # only an implementer: reviews have no agy_agent, so they never go to Antigravity
        agy_ok, why = agy_check(event.get("cwd") or os.getcwd())
        entry["agy"] = "ready" if agy_ok else (why or "not ready")
    agent = lean_agent(table, stage, agy_ok) if stage != "other" and "lean_agents" not in off else None
    if call.get("subagent_type", "general-purpose") in (agent, agy_agent):
        agent = None  # already the lean agent, or the Antigravity one, which hands back to Claude by itself
    if "routing" in off and (model or agent):
        write_log({**entry, "stage": stage, "model_out": None, "agent_out": None, "action": "off", "would": model,
                   "would_agent": agent, "risk": risks})
        return 0
    write_log({**entry, "stage": stage, "model_out": model, "agent_out": agent, "action": action, "risk": risks})
    if model or agent:
        fields = {**({"subagent_type": agent} if agent else {}), **({"model": model} if model else {})}
        why = ([f"it runs as {agent}, which starts with a short tool list"] if agent else []) + \
              ([f"its model is {model} ({action} by the stage's routing{', a risk path: ' + ', '.join(risks) if risks else ''})"]
               if model else [])
        reason = (f"proofmark routing: this is a Superpowers {stage} call; {'; '.join(why)}. Resend the same call with "
                  "only these fields changed (and pass them from the start next time):\n" + json.dumps(fields))
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
