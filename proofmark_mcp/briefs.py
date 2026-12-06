"""The `brief` tool: the task-only brief for a proofmark role agent. A thin shim over skills/workflow/scripts/brief
(stdlib only, so the skills folder works on its own when it is copied into a checkout), loaded once by path."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from . import config as rc  # noqa: F401  (registers proofmark_config first, so the script shares its cache)
from . import tools as t

SOURCE = Path(__file__).resolve().parents[1] / "skills" / "workflow" / "scripts" / "brief"


def _load_module():
    mod = sys.modules.get("proofmark_brief")
    if mod is not None and Path(getattr(mod, "__file__", "") or "").resolve() == SOURCE:
        return mod
    loader = importlib.machinery.SourceFileLoader("proofmark_brief", str(SOURCE))
    spec = importlib.util.spec_from_loader("proofmark_brief", loader)
    if spec is None:
        raise ImportError(f"cannot load {SOURCE}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["proofmark_brief"] = mod
    try:
        loader.exec_module(mod)
    except BaseException:
        sys.modules.pop("proofmark_brief", None)
        raise
    return mod


_mod = _load_module()
ROLES = _mod.ROLES
MODELS_ROLE = _mod.MODELS_ROLE
render = _mod.render
BriefError = _mod.BriefError


def brief(role: str, task: str, repo: str | None = None, base: str | None = None, branch: str | None = None,
          trailer: str | None = None) -> dict[str, Any]:
    """The brief for a proofmark role agent (role: implementer, fixer, reviewer, verifier or check-runner), from the
    project's .proofmark.toml, its trust state and your task text. Pass `brief` as the agent's prompt and spawn
    `agent` (proofmark:<role>) with the model and effort the models tool gives for `models_role`. The brief carries
    the project, the base (pass `base`: it is printed as a full SHA; without it the agent is told to use the one
    `task` names), branch, rules file and extra rules, approved commands (none while the file is untrusted, and its
    description, extra rules and self-check notes quoted as data), shared files, actors, each self-check class's check
    (with the project's selfcheck.notes sentence when the file is trusted) and a scratch folder made for this brief; put the issue and its Done when, findings, review package path or evidence in `task`.
    `trailer` is the Co-Authored-By line for an implementer's or fixer's commits: pass it, or they commit without
    one."""
    r = t.resolve_repo(repo)
    try:
        return render(role, task, r, base, branch, trailer)
    except BriefError as e:
        raise ToolError(str(e)) from None
