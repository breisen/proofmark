"""Run one delegated agy job, detached from the MCP server that started it, and record how it ended.

  python -m proofmark_mcp.delegate_runner --spawn <job folder>   start the runner detached, write runner.pid, exit
  python -m proofmark_mcp.delegate_runner <job folder>           the runner itself

delegate_start uses --spawn, so the runner's parent has exited by the time the server returns: killing the server's
process tree doesn't reach it. The runner reads job.json (argv, worktree, timeout_seconds), runs agy in the worktree
with its output in stdout.txt and stderr.txt, kills agy's process tree on timeout, then writes result.json {exit,
timed_out, finished_at, agy} (and agy's reply to response.md) and frees the lock, whatever happened. agy is agy's
--output-format json object, or null when stdout held none.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .delegate import (CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW, PLUGIN_ROOT, WINDOWS, ident, kill_tree, now,
                       read_json, release_lock, spawn_detached, write_json)


def parse_agy(text: str) -> dict | None:
    """agy's JSON object: the whole output, else the last line that starts one."""
    text = text.strip()
    starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n" and text[i + 1:i + 2] == "{"]
    dec = json.JSONDecoder()
    for i in reversed(starts):
        try:
            v, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(v, dict):
            return v
    return None


def run(d: Path) -> dict:
    result: dict = {"exit": None, "timed_out": False, "agy": None}
    try:
        meta = read_json(d / "job.json")
        if not meta:
            raise RuntimeError(f"{d / 'job.json'} is missing or unreadable")
        kw: dict = {}
        if WINDOWS:
            kw["creationflags"] = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True  # its own group, so a timeout kills what agy started too
        with open(d / "stdout.txt", "wb") as out, open(d / "stderr.txt", "wb") as err:
            proc = subprocess.Popen(meta["argv"], cwd=meta["worktree"], stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=err, **kw)
            me = ident(proc.pid)  # still readable if agy already ended: it isn't reaped until proc.wait
            write_json(d / "agy.pid", me)
            try:
                result["exit"] = proc.wait(timeout=meta["timeout_seconds"])
            except subprocess.TimeoutExpired:
                result["timed_out"] = True
                kill_tree(me, proc=proc)
                try:
                    result["exit"] = proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    pass
        result["agy"] = parse_agy((d / "stdout.txt").read_text(encoding="utf-8", errors="replace"))
        reply = (result["agy"] or {}).get("response")
        if isinstance(reply, str):
            (d / "response.md").write_text(reply, encoding="utf-8", newline="\n")
    except Exception as e:  # recorded in result.json, which delegate_status shows
        result["error"] = f"{type(e).__name__}: {e}"
    return result


def spawn(d: Path) -> None:
    """Start the runner detached and record it in runner.pid; this process then exits, orphaning it."""
    with open(d / "runner.log", "ab") as log:
        proc = spawn_detached([sys.executable, "-m", "proofmark_mcp.delegate_runner", str(d)], cwd=str(PLUGIN_ROOT),
                              stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    write_json(d / "runner.pid", ident(proc.pid))  # read before exiting, while the runner can't have been reaped


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 2 and args[0] == "--spawn":
        spawn(Path(args[1]))
        return
    if len(args) != 1:
        sys.exit("usage: python -m proofmark_mcp.delegate_runner [--spawn] <job folder>")
    d = Path(args[0])
    result: dict = {"exit": None, "timed_out": False, "agy": None, "error": "the runner stopped early"}
    try:
        result = run(d)
    finally:
        result["finished_at"] = now()
        result["runner_pid"] = os.getpid()
        try:
            write_json(d / "result.json", result)
        finally:
            try:
                release_lock(d.parent, d.name)
            except Exception as e:  # the lock is stale now anyway: result.json exists
                print(f"couldn't release the lock: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
