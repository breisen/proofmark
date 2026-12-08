"""Can Antigravity take a Superpowers implementer task now? `agy_can_take(cwd)` answers (True, "") or (False, reason).

The routing hook asks before every implementer dispatch, so it is fast, uses the standard library only (the system
python3 has no `mcp` package), never raises, and answers no on any doubt. All of these must hold:

- the project's `.proofmark.toml` sets `delegate.enabled` and is trusted;
- PROOFMARK_AGY_SKIP_PERMISSIONS is exactly `1` (the worker runs without permission prompts);
- PROOFMARK_OFF doesn't contain `agy_worker`;
- no busy lock in the jobs folder ($PROOFMARK_DELEGATE_DIR, default ~/.cache/proofmark/delegate): a lock is busy when
  its job folder has neither result.json nor cancelled.json and the lock file was touched within the job's
  timeout_seconds plus 300 s; a lock naming no job folder (the models tool's short query) is busy under 600 s old.
  Only file times and existence are read, never a pid: os.kill(pid, 0) terminates the process on Windows;
- models-cache.json there says `available`, was checked within the last 3,600 s (at most 60 s ahead), and every
  usage row of the group `Claude and GPT models` has left_percent of 20 or more (no row counts as available). A row
  whose `resets` time has passed is skipped, as delegate_start does. Only the models tool writes the cache, so a
  missing, unreadable or old one is named in the reason.
"""
from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "skills" / "gates" / "scripts" / "proofmark_config.py"
GROUP, MIN_LEFT = "Claude and GPT models", 20
CACHE_MAX_AGE, CACHE_MAX_AHEAD = 3600, 60
LOCK_GRACE, QUERY_LOCK_MAX = 300, 600


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _jobs() -> Path:
    return Path(os.path.expanduser(os.environ.get("PROOFMARK_DELEGATE_DIR", "~/.cache/proofmark/delegate")))


def _busy(jobs: Path, now: float) -> bool:
    lock = jobs / "delegate.lock"
    if not lock.exists():
        return False
    mtime = lock.stat().st_mtime
    data = json.loads(lock.read_text(encoding="utf-8"))
    job = data["job"]
    if not isinstance(job, str):
        raise ValueError("lock names no job")
    folder = jobs / job
    if job and "/" not in job and "\\" not in job and job not in (".", "..") and (folder / "job.json").is_file():
        if (folder / "result.json").exists() or (folder / "cancelled.json").exists():
            return False
        timeout = _num(json.loads((folder / "job.json").read_text(encoding="utf-8"))["timeout_seconds"])
        if timeout is None:
            raise ValueError("job has no timeout")
        return now - mtime <= timeout + LOCK_GRACE
    return now - mtime < QUERY_LOCK_MAX


def _check(cwd: str, now: float) -> tuple[bool, str]:
    off = os.environ.get("PROOFMARK_OFF", "")
    if "agy_worker" in off:
        return False, "agy_worker is turned off"
    if os.environ.get("PROOFMARK_AGY_SKIP_PERMISSIONS") != "1":
        return False, "PROOFMARK_AGY_SKIP_PERMISSIONS is not 1"
    spec = importlib.util.spec_from_file_location("proofmark_config_agy", CONFIG)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cfg = mod.load(cwd)
    if cfg.get("delegate.enabled") is not True:
        return False, "delegate is not enabled"
    if not cfg.trusted:
        return False, ".proofmark.toml is not trusted"
    jobs = _jobs()
    if _busy(jobs, now):
        return False, "Antigravity is busy with another job"
    try:
        cache = json.loads((jobs / "models-cache.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, "no models cache: the models tool writes it"
    except ValueError:
        return False, "models cache is unreadable: the models tool rewrites it"
    if cache["available"] is not True:
        return False, "Antigravity is not available"
    checked = _num(cache["checked"])
    if checked is None or not now - CACHE_MAX_AGE <= checked <= now + CACHE_MAX_AHEAD:
        return False, "models cache has no check in the last hour: the models tool refreshes it"
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))  # as agy writes `resets`, so they compare as text
    for row in cache.get("usage") or []:
        if isinstance(row, dict) and row.get("resets") and str(row["resets"]) <= now_iso:
            continue  # its window has reset since: the reading says nothing about now
        if isinstance(row, dict) and row.get("group") == GROUP:
            left = _num(row.get("left_percent"))
            if left is None or left < MIN_LEFT:
                return False, f"{GROUP} quota is low"
    return True, ""


def agy_can_take(cwd: str, now: float | None = None) -> tuple[bool, str]:
    try:
        return _check(cwd, time.time() if now is None else now)
    except Exception as e:  # weakened: any doubt is a no, so the task stays with Claude
        return False, f"could not tell ({type(e).__name__})"
