"""approve_settings: the owner approves one exact change to .proofmark.toml in their client's own dialog, so that verify
and the push gate accept it.

The approval is for the file's exact bytes at the base and at the head, in this repository: any later edit, or a base
with another file, needs a new one. The agent can start the tool but can't answer it (see ask.py), and nothing it
writes, in an argument, a commit message or a file of the repository, is read as an approval.
"""
from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.resolve import Resolve
from pydantic import BaseModel, Field

from . import ask
from . import config as rc
from . import tools as t
from .params import Base, Head, Repo


class ApproveAnswer(BaseModel):
    approve: bool = Field(strict=True, title="Approve this change",
                          description="Yes: verify and the push gate accept exactly the change listed above.")


def _snapshot(base: str, head: str, repo: str | None, ctx: Context | None) -> dict[str, Any]:
    """The change as it is when the question is put: commits don't change, and each page names both files' hashes."""
    r = t.resolve_repo(repo)
    b, h = t._commit(r, base), t._commit(r, head)
    t._built_on(r, b, h, base, head)
    try:
        change = rc.settings_change(r, b, h)
    except ValueError as e:
        raise t.ToolError(str(e)) from e
    snap: dict[str, Any] = {"root": str(r), "base": b, "head": h, "change": change, "can_ask": ask.can_ask(ctx),
                            "pages": [], "unreadable": None}
    if change["changed"] and not (change["why_not"] or change["harmless"] or change["approved"]):
        found = ask.pages(f"An agent asks you to approve a change to this project's {rc.FILENAME}. Only you can answer.",
                          f"sha256 {change['id']['base']} to {change['id']['head']}",
                          rc.approval_listing(r, b, h, change))
        if not ask.plain(str(r)):
            snap["unreadable"] = "the repository's folder name has control or invisible characters"
        elif found is None:
            snap["unreadable"] = f"the listing would take more than {ask.MAX_PAGES} pages"
        elif snap["can_ask"]:
            snap["pages"] = found
    return snap


def approve_settings(base: Base, head: Head = "HEAD", repo: Repo = None,
                     snapshot: Annotated[dict | None, Resolve(_snapshot)] = None,
                     answer: Annotated[dict | None, Resolve(ask.question(_snapshot, ApproveAnswer))] = None
                     ) -> dict[str, Any]:
    """Ask the owner, in your client's own dialog, to approve the change to .proofmark.toml in base..head, so that
    verify and the push gate accept it: the dialog shows each value that changes, old and new, and only a person can
    answer it (you can't; the user saying yes in chat isn't an approval). Use it when verify fails on a settings change
    the user wants. Covers those exact contents, so call it once the file is final. Returns `approved`, and `recorded`
    when this call recorded it; a client that can't show the dialog gets `approve_command` for the user's terminal."""
    if snapshot is None:  # the framework always fills it; None only if called as a plain function
        snapshot = _snapshot(base, head, repo, None)
    change = snapshot["change"]
    out: dict[str, Any] = {"base": snapshot["base"], "head": snapshot["head"], "approved": False, "recorded": False,
                           "changes": [t.shortened(x) for x in change.get("values", [])]}
    if not change["changed"]:
        return {**out, "note": f"{rc.FILENAME} doesn't change in this range; nothing to approve"}
    if change["why_not"]:
        return {**out, "note": f"it can't be approved: {change['why_not']}. The owner merges such a change themselves."}
    if change["harmless"]:
        return {**out, "note": "no check reads these settings, so no approval is needed"}
    if change["approved"]:
        return {**out, "approved": True, "note": f"already approved on {change['approved']}"}
    command = rc.approve_command(rc.find_root(snapshot["root"]), snapshot["base"], snapshot["head"])
    if snapshot["unreadable"] or not snapshot["can_ask"]:
        why = snapshot["unreadable"] or "this client can't ask the user (no form elicitation)"
        return {**out, "approve_command": command,
                "note": f"no dialog: {why}, so nothing was recorded. Give the user approve_command to run in their own "
                        "terminal; you can't run it for them."}
    if not (answer and answer["yes"]):
        return {**out, "note": f"the user didn't approve it ({answer['how'] if answer else 'said no'}); verify still "
                               "fails on it"}
    try:
        when = rc.approve_change(change["id"])
    except OSError as e:
        raise t.ToolError(f"the approval couldn't be recorded: {e}") from e
    return {**out, "approved": True, "recorded": True, "note": f"approved on {when}; run verify again"}
