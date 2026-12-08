"""Hand a lean brief to the Antigravity CLI (`agy`, Gemini) working in its own git worktree, and check what comes back.

Delegation is optional and off by default: a project turns it on with `[delegate] enabled = true` in its .proofmark.toml,
read from the job's repository on each call, and the user must have trusted that file (`proofmark_config.py trust`),
since a repository's author could otherwise start an agent on anyone's machine who opens it. The tools stay
registered either way (one server serves many projects); delegate_start refuses for a project that hasn't turned it
on or whose file isn't trusted.

agy gets --dangerously-skip-permissions only when the user sets PROOFMARK_AGY_SKIP_PERMISSIONS=1 on their machine
(never a repository key). Otherwise agy keeps its own permission prompts; headless, with nobody to answer, it may
stall on one until the job's timeout, and delegate_start and delegate_status say so. read_paths must resolve inside
the repository, one of its worktrees, the jobs folder or the system temp folder.

A delegated task can run for an hour, longer than a tool call should block, so it is start and poll: delegate_start
launches a detached runner (delegate_runner.py) that outlives this server, delegate_status reads the job's files, and
delegate_cancel stops it. A job lives on disk in $PROOFMARK_DELEGATE_DIR (default ~/.cache/proofmark/delegate),
one folder per job: job.json, prompt.md, runner.pid, agy.pid, stdout.txt, stderr.txt, runner.log, and result.json
(plus response.md, agy's reply) or cancelled.json when it ends.

A process is named by its pid and its start time ({"pid", "started"}), so a pid reused after a reboot or a container
restart is not taken for the job's runner, and is never killed.

One job runs at a time per machine: two agy processes at once can overwrite its OAuth token file with an empty one.
The lock is delegate.lock in the jobs folder, naming the job. A lock whose job has ended, or whose runner is gone, is
stale and is taken over. Every read and change of the lock happens under an OS file lock on delegate.lock.guard,
which the OS frees if its holder dies, so two callers can't both take over one stale lock.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Annotated, Any, Iterator

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import config as rc
from .params import Repo
from .tools import PLUGIN_ROOT, _commit, git, resolve_repo, verify_report

WINDOWS = os.name == "nt"
# Windows process creation flags.
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW = 0x00000008, 0x00000200, 0x08000000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
LOCK = "delegate.lock"
GUARD = "delegate.lock.guard"
JOB_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MCP_CONFIG = ".agents/mcp_config.json"
AGENTS_IGNORE = ".agents/.gitignore"
MAX_RESPONSE = 8000
SKIP_PERMISSIONS_ENV = "PROOFMARK_AGY_SKIP_PERMISSIONS"
MAX_PROMPT = 30000  # Windows caps a command line at 32767 characters, and the prompt goes on it
LIST_LIMIT = 10
# Where the report starts in agy's reply: the last line opening with REPORT or STATUS:.
REPORT_START = re.compile(r"^\s*(?:#+\s*)?(?:REPORT\b|STATUS:)")


# ------------------------------------------------------------------------------------------------------- paths

def jobs_dir() -> Path:
    return Path(os.path.expanduser(os.environ.get("PROOFMARK_DELEGATE_DIR", "~/.cache/proofmark/delegate")))


def worktrees_root(repo: Path) -> Path:
    """Where delegated worktrees go: $PROOFMARK_DELEGATE_WORKTREES, else `<repo name>-delegate` next to the repo."""
    env = os.environ.get("PROOFMARK_DELEGATE_WORKTREES")
    return Path(os.path.expanduser(env)) if env else repo.parent / f"{repo.name}-delegate"


def worktree_dir(repo: Path, branch: str) -> Path:
    """The branch's worktree folder. '/' becomes '~', which a branch name can't hold, so two branches never share one."""
    return worktrees_root(repo) / branch.replace("/", "~")


def skip_permissions() -> bool:
    """Whether the user lets agy act without asking: $PROOFMARK_AGY_SKIP_PERMISSIONS is exactly 1."""
    return os.environ.get(SKIP_PERMISSIONS_ENV, "").strip() == "1"


PROMPTS_NOTE = (f"agy keeps its own permission prompts ({SKIP_PERMISSIONS_ENV} isn't 1): headless, with nobody to "
                "answer, it may stall on its first prompt until the timeout, or be refused the action. To let it act "
                f"without asking, the user sets {SKIP_PERMISSIONS_ENV}=1 where this server runs")


def _norm(p: Path | str) -> str:
    return os.path.normcase(os.path.realpath(p))


def _inside(p: str, root: str) -> bool:
    try:
        return os.path.commonpath([p, root]) == root
    except ValueError:  # another drive
        return False


def read_roots(repo: Path) -> list[str]:
    """Where read_paths may point: the repository, its worktrees, the jobs folder and the system temp folder."""
    roots = [repo, jobs_dir(), Path(tempfile.gettempdir())]
    r = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode == 0:
        roots += [Path(line[len("worktree "):]) for line in r.stdout.splitlines() if line.startswith("worktree ")]
    return list(dict.fromkeys(_norm(x) for x in roots))


def check_read_paths(repo: Path, read_paths: list[str] | None) -> list[str]:
    """The folders to add to agy's workspace: each read path's own folder (a file's parent), resolved through any
    links. Refuses a path that doesn't exist or resolves outside read_roots."""
    roots = read_roots(repo) if read_paths else []
    dirs = []
    for rp in read_paths or []:
        p = Path(os.path.expanduser(rp))
        if not p.exists():
            raise ToolError(f"read_paths: {rp} doesn't exist")
        real = _norm(p)
        if not any(_inside(real, root) for root in roots):
            raise ToolError(f"read_paths: {rp} is outside the repository, its worktrees, the jobs folder "
                            f"({jobs_dir()}) and the temp folder ({tempfile.gettempdir()}); put what agy should read "
                            "in one of them, such as a review package in the temp folder")
        rp_path = Path(os.path.realpath(p))
        dirs.append(str(rp_path if rp_path.is_dir() else rp_path.parent))
    return dirs


def find_agy() -> list[str]:
    """The command that runs agy: $PROOFMARK_AGY_CLI, else `agy` on PATH, else ~/.local/bin/agy. A .py file is run with
    this Python (tests use a fake)."""
    env = os.environ.get("PROOFMARK_AGY_CLI")
    if env:
        p = Path(os.path.expanduser(env))
        if not p.is_file():
            raise ToolError(f"PROOFMARK_AGY_CLI is set but {env} isn't a file")
        cand: str | None = str(p)
    else:
        cand = shutil.which("agy")
        if not cand:
            local = Path.home() / ".local" / "bin"
            cand = next((str(local / n) for n in ("agy", "agy.exe") if (local / n).is_file()), None)
    if not cand:
        raise ToolError("no agy (Antigravity CLI): not on PATH or in ~/.local/bin. Install it, or set PROOFMARK_AGY_CLI")
    return [sys.executable, cand] if cand.endswith(".py") else [cand]


def _bootstrap():
    """bootstrap.py at the plugin root, imported as a module for its skill installer and git helpers."""
    mod = sys.modules.get("proofmark_bootstrap")
    if mod is None:
        spec = importlib.util.spec_from_file_location("proofmark_bootstrap", PLUGIN_ROOT / "bootstrap.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["proofmark_bootstrap"] = mod
        spec.loader.exec_module(mod)
    return mod


# ----------------------------------------------------------------------------------------------------- files

def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def read_json(p: Path) -> dict | None:
    try:
        v = json.loads(p.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def write_json(p: Path, data: dict) -> None:
    """Write atomically. On Windows the rename fails while a reader has the file open, so it is retried."""
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    for i in range(50):
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if i == 49:
                raise
            time.sleep(0.1)


def read_proc(p: Path) -> dict | None:
    """A process recorded as {"pid", "started"}."""
    v = read_json(p)
    return v if v and isinstance(v.get("pid"), int) else None


def shell_path(p: str | Path) -> str:
    """A path quoted for a POSIX shell (Git Bash on Windows) and PowerShell, with forward slashes."""
    return shlex.quote(Path(p).as_posix())


# ------------------------------------------------------------------------------------------------- processes

def _proc_info(pid: int) -> tuple[str, bool] | None:
    """(start time, exited) for the process with this pid, or None when there is none. Exited means a zombie on POSIX,
    or on Windows a process that ended while something still holds a handle to it."""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None  # gone, or not ours: either way not a process we started
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(wintypes.HANDLE(h), *[ctypes.byref(x) for x in times]):
                return None
            code = wintypes.DWORD()
            k.GetExitCodeProcess(wintypes.HANDLE(h), ctypes.byref(code))
            return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime), code.value != 259  # STILL_ACTIVE
        finally:
            k.CloseHandle(wintypes.HANDLE(h))
    if os.path.isdir("/proc/self"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
        except OSError:
            return None
        fields = stat[stat.rindex(")") + 2:].split()  # fields[0] is field 3 (state); field 22 is the start time
        return f"{_boot_id()}:{fields[19]}", fields[0] in ("Z", "X")
    r = subprocess.run(["ps", "-o", "stat=", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
    out = r.stdout.strip()
    if r.returncode or not out:
        return None
    state, _, started = out.partition(" ")
    return started.strip(), state.startswith("Z")


def _boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return ""


def ident(pid: int) -> dict:
    """{"pid", "started"} for a process, to be checked later by alive() and kill_tree()."""
    info = _proc_info(pid)
    return {"pid": pid, "started": info[0] if info else None}


def alive(who: dict | None) -> bool:
    """Is this process ({"pid", "started"}) still running? A pid now held by a process that started at another time is
    not it. With no start time recorded, the pid alone decides."""
    if not who or not isinstance(who.get("pid"), int) or who["pid"] <= 0:
        return False
    info = _proc_info(who["pid"])
    return info is not None and not info[1] and who.get("started") in (None, info[0])


def _group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def kill_tree(who: dict | None, proc: subprocess.Popen | None = None, grace: float = 3.0) -> None:
    """Kill a process ({"pid", "started"}) and everything it started, only if it is still that process. proc, when the
    caller holds the Popen, is polled instead of reaped behind its back. On POSIX the process must lead its own process
    group (the runner and agy are started that way); the whole group gets SIGTERM, then SIGKILL after `grace`."""
    if not who or not isinstance(who.get("pid"), int) or who["pid"] <= 0:
        return
    pid = who["pid"]
    info = _proc_info(pid)
    same = info is not None and who.get("started") is not None and info[0] == who["started"]
    if WINDOWS:
        if not same or info[1]:
            return
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=CREATE_NO_WINDOW)
        for _ in range(50):
            if (proc.poll() is not None) if proc is not None else not alive(who):
                return
            time.sleep(0.1)
        return
    # The leader may be gone while its group lives on. A pid can't be reused while it names a live group, so a group
    # with this id whose leader is gone is still ours; a different process holding the pid means ours is long gone.
    if info is not None and not same:
        return
    if not _group_exists(pid):
        return
    _signal_group(pid, signal.SIGTERM)
    end = time.time() + grace
    while time.time() < end:
        if proc is not None:
            proc.poll()  # reap the leader, which otherwise keeps the group alive as a zombie
        if not _group_exists(pid):
            break
        time.sleep(0.1)
    _signal_group(pid, signal.SIGKILL)
    for _ in range(50):
        if proc is not None:
            proc.poll()
        if not _group_exists(pid):
            return
        time.sleep(0.1)


def spawn_detached(argv: list[str], **kw: Any) -> subprocess.Popen:
    """Start a process in its own session (POSIX) or its own process group, outside this process's job object where
    Windows allows it, so stopping whatever started it doesn't stop it. On Windows it gets a console with no window
    (CREATE_NO_WINDOW), never none (DETACHED_PROCESS): a venv's python.exe is a launcher whose child would otherwise
    get a new, visible console, and so would every git or agy it starts."""
    if not WINDOWS:
        return subprocess.Popen(argv, start_new_session=True, **kw)
    flags = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    try:
        return subprocess.Popen(argv, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **kw)
    except OSError as e:
        if getattr(e, "winerror", None) != 5:  # access denied: the job object doesn't allow breaking away
            raise
        return subprocess.Popen(argv, creationflags=flags, **kw)


# ------------------------------------------------------------------------------------------------------- lock

@contextlib.contextmanager
def _guard(root: Path, timeout: float = 15) -> Iterator[None]:
    """Hold an OS lock on delegate.lock.guard while the lock file is read and changed. The OS frees it when the holder
    dies, so it never goes stale; the file itself is never deleted."""
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root / GUARD, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        end = time.time() + timeout
        while True:
            try:
                if WINDOWS:
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > end:
                    raise ToolError(f"busy: couldn't lock {root / GUARD} for {timeout:.0f}s; try again")
                time.sleep(0.05)
        try:
            yield
        finally:
            if WINDOWS:
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _lock_live(root: Path, info: dict) -> bool:
    """Does the lock still belong to a running job? Its runner decides once it has one; until then, the starter."""
    job = str(info.get("job", ""))
    d = root / job if JOB_ID.fullmatch(job) else None
    if d is None:  # the models tool's short query: stale after ten minutes even if its server lives on
        try:
            if time.time() - float(info.get("t") or 0) > 600:
                return False
        except (TypeError, ValueError):
            return False
    if d is not None:
        if (d / "result.json").exists() or (d / "cancelled.json").exists():
            return False
        if alive(read_proc(d / "agy.pid")):  # agy outlived its runner: still one agy running
            return True
        runner = read_proc(d / "runner.pid")
        if runner is not None:
            return alive(runner)
    return alive({"pid": info.get("pid"), "started": info.get("started")})


def acquire_lock(root: Path, job: str) -> None:
    """Take the one-job lock for `job`, held by this process until the runner takes over. Refuses while a job runs."""
    path = root / LOCK
    with _guard(root):
        info = read_json(path)  # unreadable means garbage: lock writes are atomic, so never half written
        if info is not None and _lock_live(root, info):
            if not JOB_ID.fullmatch(str(info.get("job", ""))):
                raise ToolError("busy: the models tool is asking agy what it offers; try again in a minute. "
                                "Only one agy runs at a time")
            raise ToolError(f"busy: job {info.get('job')} is running (delegate_status / delegate_cancel). "
                            "Only one agy runs at a time")
        me = ident(os.getpid())
        write_json(path, {"job": job, "pid": me["pid"], "started": me["started"], "at": now(), "t": time.time()})


def release_lock(root: Path, job: str) -> None:
    """Free the lock if `job` still holds it; a lock some later job took over is left alone."""
    path = root / LOCK
    if not path.exists():
        return
    with _guard(root):
        info = read_json(path)
        if info and info.get("job") == job:
            path.unlink(missing_ok=True)


# ------------------------------------------------------------------------------------------------------ start

def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")


def _branch_exists(repo: Path, branch: str) -> bool:
    return _run_git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").returncode == 0


def _check_branch(repo: Path, branch: str) -> None:
    r = _run_git(repo, "check-ref-format", "--branch", branch)
    if r.returncode or r.stdout.strip() != branch or branch.startswith(("-", "refs/")) or branch == "@":
        raise ToolError(f"not a valid branch name: {branch!r}" + (" (give the short name, without refs/)"
                                                                   if branch.startswith("refs/") else ""))
    if _branch_exists(repo, branch):
        raise ToolError(f"branch {branch} already exists in {repo}; the agent's work goes on a new branch")
    if _run_git(repo, "rev-parse", "--verify", "-q", branch).returncode == 0:
        raise ToolError(f"{branch!r} already names a tag, remote branch or commit in {repo}; pick a name that doesn't, "
                        "so the branch can't be mistaken for it")


def _registered(repo: Path, wt: Path) -> bool:
    """Does git still list a worktree at this path, even one whose folder is gone?"""
    key = os.path.normcase(os.path.abspath(wt))
    return any(line.startswith("worktree ") and os.path.normcase(os.path.abspath(line[9:])) == key
               for line in _run_git(repo, "worktree", "list", "--porcelain").stdout.splitlines())


def _prepare_worktree(wt: Path) -> list[str]:
    """Install the portable skills and write agy's MCP config, both kept out of git. The config is ignored by a
    self-ignoring .agents/.gitignore in this worktree only, so the main checkout's own .agents/mcp_config.json stays
    visible to git. Returns warnings."""
    bs = _bootstrap()
    warnings = [f"skills: {line}" for line in bs.install_skills(wt) if not line.startswith("ok")]
    try:
        if bs.tracked(wt, MCP_CONFIG):
            return warnings + [f"git tracks {MCP_CONFIG}, so it wasn't written: agy has no proofmark tools"]
        if not bs.ignored(wt, MCP_CONFIG):
            gi = wt / AGENTS_IGNORE
            if gi.exists():  # the project's own .agents/.gitignore: not ours to change
                bs.git_exclude(wt, [MCP_CONFIG])
                warnings.append(f"the repository tracks {AGENTS_IGNORE}, so {MCP_CONFIG} was added to the shared "
                                "info/exclude: the main checkout now ignores that file too")
            else:
                gi.parent.mkdir(parents=True, exist_ok=True)
                gi.write_text("# delegate_start: this worktree's agy config, not for committing\n/.gitignore\n"
                              "/mcp_config.json\n", encoding="utf-8", newline="\n")
    except (bs.GitError, OSError) as e:
        return warnings + [f"{MCP_CONFIG} not written: couldn't keep it out of git ({e})"]
    path = wt / MCP_CONFIG
    data = read_json(path) or {}
    servers = data.setdefault("mcpServers", {})
    servers["proofmark"] = {"command": sys.executable, "args": ["-P", "-m", "proofmark_mcp", "--stdio", "main"],
                                    "cwd": str(PLUGIN_ROOT), "env": {"PROOFMARK_REPO": str(wt)}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    return warnings


KINDS = ("change", "review")

FOOTER = """

---
DELEGATION (added by the lead's delegate_start)
WORKTREE: {wt}   BRANCH: {branch}   BASE: {base}
You work alone in this worktree; nobody can answer questions, so decide and note it under DEVIATIONS or NEEDS.
The proofmark skill and MCP tools are set up in this worktree's .agents folder.
Commit all your work on this branch; leave nothing uncommitted. Don't push, open pull requests, or start other agents.
End your reply with this REPORT block (unless the brief gives its own), in plain text, with nothing after it; HEAD is
the branch's last commit. The lead checks it against git.

REPORT (under about 40 lines):
STATUS: done | partly done | blocked
HEAD: <sha>   COMMITS: <subjects>
RAN: <command> exit=<n>: pass | fail | not run | blocked, with the reason   (one line each)
REVERT PROOF: <the line revert_proof gives>   (for a fix; "n/a: feature, see TEST FIRST" or "n/a: refactor")
TEST FIRST: <the line test_first gives for BASE..HEAD>   (for a feature; "n/a: fix" or "n/a: refactor")
SELF-CHECK: <each class self_check returns>, each CLEAR file:line | FIXED | N/A (why)
DEVIATIONS: <from the brief, with the reason>
NOTICED, NOT FIXED: <one line each>
NEEDS: <anything the lead must decide>
"""

REVIEW_TASK = ("TASK: review the change below for defects: for each, the file:line, the input or actor that triggers "
               "it, what goes wrong, and a repro.")
REVIEW_OUTPUT = ("OUTPUT: one line per finding, `<Critical|Important|Minor> <file:line>: <what goes wrong, for which "
                 "input>; repro: <how>`, then `FINDINGS: <count>` as the last line (`FINDINGS: 0` when there are none).")

REVIEW_FOOTER = """

---
DELEGATION (a review, added by the lead's delegate_start)
WORKTREE: {wt}   at the commit under review ({base}), on branch {branch}
You work alone; nobody can answer questions. Read the code and run tests or the app freely, but change nothing: make
no commits, and leave `git status` clean (restore anything you touch). Don't push, open pull requests, or start other
agents. End your reply with the OUTPUT the brief asks for, in plain text, with nothing after it.
"""


def now_utc_iso() -> str:
    """Now in UTC as agy usage writes its reset times (2026-12-11T05:20:03Z), so the two compare as text."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _launch_runner(d: Path) -> dict:
    """Start the runner through a short-lived middle process (delegate_runner --spawn), so the runner is nobody's
    child: a client that kills this server's process tree doesn't reach it. Returns the runner's {"pid", "started"}."""
    with open(d / "runner.log", "ab") as log:
        mid = spawn_detached([sys.executable, "-m", "proofmark_mcp.delegate_runner", "--spawn", str(d)],
                             cwd=str(PLUGIN_ROOT), stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        code = mid.wait(timeout=60)
    except subprocess.TimeoutExpired:
        mid.kill()
        raise ToolError(f"the runner didn't start within 60s; see {d / 'runner.log'}")
    runner = read_proc(d / "runner.pid")
    if code or runner is None:
        raise ToolError(f"the runner didn't start (exit {code}): {_tail_file(d / 'runner.log', 600)}")
    return runner


def delegate_start(brief: Annotated[str, Field(description="the task, or for kind review the review request")],
                   base: Annotated[str, Field(
                       description="the commit the new branch starts from; for a review, the commit under review")],
                   branch: Annotated[str, Field(description="a new short branch name no tag or other ref uses")],
                   repo: Repo = None,
                   model: Annotated[str | None, Field(description="an agy model id; models picks one for a role")] = None,
                   effort: Annotated[str | None, Field(description="low, medium, high, xhigh or max")] = None,
                   timeout_minutes: Annotated[float | None, Field(
                       description="kill the job after this; default the project's delegate.timeout_minutes")] = None,
                   kind: Annotated[str, Field(
                       description='"change" (agy commits its work and ends with a REPORT) or "review" (agy changes '
                                   "nothing and ends with its findings)")] = "change",
                   read_paths: Annotated[list[str] | None, Field(
                       description="files or folders outside the worktree agy may read, such as a review package: in "
                                   "the repository, its worktrees, the jobs folder or the system temp folder")] = None
                   ) -> dict[str, Any]:
    """Start agy (Antigravity CLI) on a brief in a new git worktree on a new branch from base, and return at once;
    run the returned `watch` command in the background (it ends with the job), and read delegate_status once you
    need the result. Refuses a model whose quota the last check found spent. kind "review" is the second-opinion
    role. One job at a time per machine. Refuses unless the project's .proofmark.toml sets delegate.enabled and the user has trusted that file.
    agy gets --dangerously-skip-permissions only when the user set PROOFMARK_AGY_SKIP_PERMISSIONS=1; otherwise it may
    stall on a prompt (the result's `permissions` says which)."""
    # The worktree gets the proofmark skills and MCP tools; read_paths' folders are added to agy's workspace. A review
    # brief without a TASK or OUTPUT line gets the standard ones. agy runs headless.
    if not brief.strip():
        raise ToolError("brief is empty")
    if kind not in KINDS:
        raise ToolError(f"kind must be one of {', '.join(KINDS)}")
    if effort is not None and effort not in EFFORTS:
        raise ToolError(f"effort must be one of {', '.join(EFFORTS)}")
    if model is not None and not re.fullmatch(r"[\w.:/-]+", model):
        raise ToolError(f"not a model id: {model!r}")
    r = resolve_repo(repo)
    cfg = rc.load(r)
    if not cfg.get("delegate.enabled"):
        raise ToolError(f"delegation is off for {cfg.get('project.name')}: its .proofmark.toml doesn't set "
                        "`[delegate] enabled = true`. Do the job with a Claude Code agent instead, or ask the owner to "
                        "turn delegation on")
    if not cfg.trusted:
        raise ToolError(f"delegation is off for {cfg.get('project.name')} until the user trusts its .proofmark.toml "
                        f"(it changed, or was never approved): they run `{cfg.trust_command}` themselves after reading "
                        "it. Don't run that for them. Do the job with a Claude Code agent meanwhile")
    extra_dirs = check_read_paths(r, read_paths)
    if timeout_minutes is None:
        timeout_minutes = cfg.get("delegate.timeout_minutes")
    if (isinstance(timeout_minutes, bool) or not isinstance(timeout_minutes, (int, float))
            or not 0 < timeout_minutes <= rc.MAX_TIMEOUT_MINUTES):
        raise ToolError(f"timeout_minutes must be more than 0 and at most {rc.MAX_TIMEOUT_MINUTES}")
    b = _commit(r, base)
    _check_branch(r, branch)
    agy = find_agy()
    wt = worktree_dir(r, branch)
    if wt.exists():
        raise ToolError(f"{wt} already exists; remove it or pick another branch name")
    if _registered(r, wt):
        raise ToolError(f"git still lists a worktree at {wt} though the folder is gone; run "
                        f"`git -C {shell_path(r)} worktree prune`, or pick another branch name")
    if kind == "review":  # a review's TASK and OUTPUT are the same every time: added where the brief has none
        if not re.search(r"(?m)^\s*TASK:", brief):
            brief = REVIEW_TASK + "\n\n" + brief.lstrip()
        if not re.search(r"(?m)^\s*OUTPUT\b(?!_)", brief):
            brief = brief.rstrip() + "\n\n" + REVIEW_OUTPUT
    prompt = brief.rstrip() + (REVIEW_FOOTER if kind == "review" else FOOTER).format(wt=wt, branch=branch, base=b)
    if len(prompt) > MAX_PROMPT:
        raise ToolError(f"the brief is {len(brief)} characters; keep it under {MAX_PROMPT - 1000} (a lean brief is a page)")
    needs = ((("TASK:", "what to look for"), ("OUTPUT", "what to return")) if kind == "review" else
             (("TASK:", "what is done"), ("REPORT", "what to report, and verification will fail")))
    warnings = [f"the brief has no {k} line; agy may not know {why}" for k, why in needs if k not in brief]
    if model:
        from .models import known_model_ids  # models imports this module
        known = known_model_ids()
        if known is not None and model not in known:
            warnings.append(f"{model} wasn't in `agy models` at the last check (the models tool); agy exits at once "
                            "on a model it doesn't know")
        from .models import cached, group_of, quota_left
        last = cached()
        if last and last.get("usage"):
            # A reading whose window has reset since says nothing about now.
            current = [u for u in last["usage"] if not u.get("resets") or str(u["resets"]) > now_utc_iso()]
            ok, why = quota_left(group_of(model), current)
            if not ok:
                raise ToolError(f"{model}: {why} at the last check ({last.get('checked_at') or 'the models tool'}), so "
                                "agy would fail at once. Pick another model with the models tool (refresh=true asks "
                                "again), or do the job with a Claude Code agent")
    timeout = int(timeout_minutes * 60)
    skip = skip_permissions()
    if not skip:
        warnings.append(PROMPTS_NOTE)
    argv = agy + ["-p", prompt, "--output-format", "json"] + (["--dangerously-skip-permissions"] if skip else []) + [
        "--print-timeout", f"{timeout}s"]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    for x in dict.fromkeys(extra_dirs):
        argv += ["--add-dir", x]

    root = jobs_dir()
    job = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    acquire_lock(root, job)
    d = root / job
    adding = False
    try:
        d.mkdir(parents=True)
        wt.parent.mkdir(parents=True, exist_ok=True)
        adding = True  # worktree add makes the branch first, so a failed add can leave the branch behind
        git(r, "worktree", "add", "-q", "-b", branch, str(wt), b)
        warnings += _prepare_worktree(wt)
        (d / "prompt.md").write_text(prompt, encoding="utf-8", newline="\n")
        write_json(d / "job.json", {
            "job": job, "kind": kind, "repo": str(r), "base": b, "branch": branch, "worktree": str(wt), "model": model,
            "effort": effort, "read_paths": extra_dirs, "timeout_seconds": timeout, "started_at": now(),
            "started": time.time(), "skip_permissions": skip,
            "brief": brief, "argv": argv, "server_pid": os.getpid()})
        runner = _launch_runner(d)
    except BaseException as e:
        if adding:
            if _registered(r, wt):
                _run_git(r, "worktree", "remove", "--force", str(wt))
            if _branch_exists(r, branch):  # it didn't exist before (_check_branch), so it is ours
                _run_git(r, "branch", "-D", branch)
        shutil.rmtree(d, ignore_errors=True)
        release_lock(root, job)
        if isinstance(e, ToolError):
            raise
        raise ToolError(f"couldn't start the job: {type(e).__name__}: {e}") from e
    # -P: never import from the folder the lead runs it in (a project's secrets.py or mcp/ would shadow a module).
    watch = " ".join(shlex.quote(x) for x in (sys.executable, "-P", "-m", "proofmark_mcp.delegate_wait", str(d), job,
                                                str(timeout + 300)))
    # watch_step: the same wait, given up after 540 s, so one foreground call stays under the 10-minute limit; run it
    # again until it says the job ended.
    watch_step = watch.rsplit(" ", 1)[0] + " 540"
    return {"job": job, "kind": kind, "branch": branch, "worktree": str(wt), "base": b, "pid": runner["pid"], "dir": str(d),
            "timeout_minutes": timeout_minutes, "warnings": warnings, "watch": watch, "watch_step": watch_step,
            "permissions": "skipped (PROOFMARK_AGY_SKIP_PERMISSIONS=1)" if skip else "agy's own prompts",
            "next": f"run `watch` as a background command: it ends when the job does, so you are told without polling; "
                    f"then read delegate_status(job={job!r}). delegate_cancel stops it"}


# ----------------------------------------------------------------------------------------------------- status

def _job_dir(job: str) -> Path:
    if not JOB_ID.fullmatch(job or ""):
        raise ToolError(f"not a job id: {job!r} (delegate_status with no job lists them)")
    d = jobs_dir() / job
    if not (d / "job.json").is_file():
        raise ToolError(f"no job {job} in {jobs_dir()}")
    return d


def job_state(d: Path) -> tuple[str, dict | None]:
    """running, done, failed, timed_out or cancelled, and result.json when there is one."""
    if (d / "cancelled.json").exists():
        return "cancelled", read_json(d / "result.json")
    res = read_json(d / "result.json")
    if res is not None:
        if res.get("timed_out"):
            return "timed_out", res
        agy = res.get("agy") or {}
        ok = res.get("exit") == 0 and str(agy.get("status", "")).upper() == "SUCCESS"
        return ("done" if ok else "failed"), res
    running = alive(read_proc(d / "runner.pid")) or alive(read_proc(d / "agy.pid"))
    return ("running" if running else "failed"), None


def _tail_file(p: Path, n: int = 2000) -> str:
    try:
        s = p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return s if len(s) <= n else "…" + s[-n:]


def _git_lines(repo: Path, *args: str) -> list[str]:
    r = _run_git(repo, *args)
    return [x for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else [f"(git {args[0]} failed: "
                                                                                       f"{r.stderr.strip()[:200]})"]


def _elapsed(meta: dict, end: str | None) -> int:
    stop = time.time()
    if end:
        try:
            stop = dt.datetime.fromisoformat(end).timestamp()
        except ValueError:
            pass
    return int(stop - float(meta.get("started", stop)))


def report_part(response: str) -> str | None:
    """The REPORT block at the end of agy's reply: from the last line opening with REPORT or STATUS:. None if none."""
    lines = response.splitlines()
    starts = [i for i, ln in enumerate(lines) if REPORT_START.match(ln)]
    return "\n".join(lines[starts[-1]:]) if starts else None


def _remove_cmd(meta: dict, force: bool = True) -> str:
    """The shell command that removes the job's worktree and branch, runnable from any folder."""
    r = shell_path(meta.get("repo", "."))
    b = shlex.quote(str(meta.get("branch")))
    return (f"git -C {r} worktree remove {'--force ' if force else ''}{shell_path(meta.get('worktree', ''))} && "
            f"git -C {r} branch {'-D' if force else '-d'} {b}")


def _verify_review(meta: dict, response: str, wt: Path, uncommitted: list[str] | None) -> dict:
    """A review job changes nothing: its branch is still at base, the worktree is still on that branch and clean, and
    there is a reply."""
    repo, base, branch = Path(meta["repo"]), meta["base"], meta["branch"]
    problems = []
    tip = _run_git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}").stdout.strip()
    if not tip:
        problems.append(f"branch {branch} is gone")
    elif tip != base:
        ahead = len(_git_lines(repo, "rev-list", f"{base}..{tip}"))
        behind = len(_git_lines(repo, "rev-list", f"{tip}..{base}"))
        problems.append(f"the review job moved {branch} off the commit under review ({ahead} commit(s) ahead, "
                        f"{behind} behind)")
    if wt.is_dir():
        head_ref = _run_git(wt, "symbolic-ref", "-q", "HEAD").stdout.strip()
        head = _run_git(wt, "rev-parse", "HEAD").stdout.strip()
        if head_ref != f"refs/heads/{branch}":
            problems.append(f"the worktree is on {head_ref or 'a detached HEAD'}, not {branch}: the job switched "
                            "branches, and what it did there isn't shown")
        elif head != base and tip == base:
            problems.append(f"the worktree is at {head[:12]}, not the commit under review")
    if uncommitted is None:
        problems.append("the worktree is gone, so whether the job left it as it was is unknown")
    elif uncommitted:
        problems.append(f"{len(uncommitted)} file(s) changed in the worktree; a review leaves it as it was")
    if not response.strip():
        problems.append("the reply is empty")
    return {"ok": not problems, "problems": problems}


def _verify(meta: dict, response: str, wt: Path, uncommitted: list[str] | None) -> dict:
    """verify_report on the REPORT block, plus: the reported HEAD is the branch tip, and nothing is left uncommitted.
    A review job is checked for having changed nothing instead."""
    if meta.get("kind") == "review":
        return _verify_review(meta, response, wt, uncommitted)
    repo, base, branch = Path(meta["repo"]), meta["base"], meta["branch"]
    report = report_part(response)
    try:
        v = verify_report(base, report if report is not None else response, repo=str(wt if wt.is_dir() else repo))
    except ToolError as e:
        return {"ok": False, "problems": [f"verify_report refused: {e}"]}
    if report is None:
        v["problems"].append("no REPORT block in the reply (a line starting REPORT or STATUS:); the whole reply was "
                             "checked")
    tip = _run_git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}").stdout.strip()
    if not tip:
        v["problems"].append(f"branch {branch} is gone")
    elif v.get("head") and v["head"] != tip:
        v["problems"].append(f"reported HEAD {v['head'][:12]} isn't the tip of {branch} ({tip[:12]}): commits after "
                             "it weren't checked")
    if uncommitted:
        v["problems"].append(f"{len(uncommitted)} file(s) left uncommitted in the worktree; the report doesn't cover "
                             "them")
    v["ok"] = not v["problems"]
    return v


def delegate_status(job: Annotated[str | None, Field(
        description="the id delegate_start returned; leave it out for the recent jobs")] = None) -> dict[str, Any]:
    """With no job: the 10 most recent delegated jobs. With a job: its state (running, done, failed, timed_out,
    cancelled); once it ends, agy's reply, the branch's commits and diff stat, and `verification` of the reply against
    git. A change: review the diff, then merge the branch or drop it with `remove`. A review: verification checks it
    changed nothing; sort its findings with the round's, then remove it, never merge it."""
    # Also: elapsed time, agy's status, duration and usage, files left uncommitted. For a change, verification is
    # verify_report on the reply's REPORT block, plus whether the reported HEAD is the branch tip and the worktree is
    # clean. For a review: the branch is still at base, the worktree on that branch and clean, the reply not empty.
    if job is None:
        root = jobs_dir()
        dirs = sorted((p for p in root.iterdir() if JOB_ID.fullmatch(p.name) and (p / "job.json").is_file()),
                      key=lambda p: p.name, reverse=True) if root.is_dir() else []
        jobs = []
        for d in dirs[:LIST_LIMIT]:
            meta = read_json(d / "job.json") or {}
            jobs.append({"job": d.name, "branch": meta.get("branch"), "state": job_state(d)[0],
                         "started_at": meta.get("started_at")})
        holder = read_json(root / LOCK)
        return {"jobs": jobs, "dir": str(root), "lock": holder.get("job") if holder else None}
    d = _job_dir(job)
    meta = read_json(d / "job.json") or {}
    state, res = job_state(d)
    repo, wt = Path(meta["repo"]), Path(meta["worktree"])
    base, branch = meta["base"], meta["branch"]
    ref = f"refs/heads/{branch}"  # never the bare name, which a tag of the same name would shadow
    cancelled = read_json(d / "cancelled.json")
    end = (cancelled or {}).get("at") or (res or {}).get("finished_at")
    out: dict[str, Any] = {"job": job, "kind": meta.get("kind", "change"), "state": state, "branch": branch,
                           "worktree": str(wt), "base": base,
                           "repo": str(repo), "model": meta.get("model"), "effort": meta.get("effort"),
                           "started_at": meta.get("started_at"), "elapsed_seconds": _elapsed(meta, end), "dir": str(d)}
    commits = _git_lines(repo, "log", "--oneline", f"{base}..{ref}")
    if state == "running":
        out["commits_so_far"] = commits
        out["next"] = "still running: read delegate_status again once you need the result, or delegate_cancel"
        return out
    agy = (res or {}).get("agy") or {}
    response = agy.get("response")
    out.update({"exit": (res or {}).get("exit"), "agy_status": agy.get("status"),
                "duration_seconds": agy.get("duration_seconds"), "num_turns": agy.get("num_turns"),
                "usage": agy.get("usage"), "commits": commits,
                "diff_stat": "\n".join(_git_lines(repo, "diff", "--stat=100", base, ref))})
    if res and res.get("error"):
        out["runner_error"] = res["error"]
    elif res is None and state != "cancelled":
        out["runner_error"] = "the runner exited without recording a result; see runner_log"
    log = _tail_file(d / "runner.log")
    if log:
        out["runner_log"] = log
    if isinstance(response, str):
        out["response"] = response if len(response) <= MAX_RESPONSE else "…" + response[-MAX_RESPONSE:]
        if len(response) > MAX_RESPONSE:  # the report is at the end, so the end is kept
            full = d / "response.md"
            if not full.exists():
                full.write_text(response, encoding="utf-8", newline="\n")
            out["response_truncated"] = f"showing the last {MAX_RESPONSE} of {len(response)} characters; all of it is in {full}"
    if wt.is_dir():
        out["uncommitted"] = _git_lines(wt, "status", "--porcelain")
    else:
        out["uncommitted"] = None
        out["worktree_note"] = "the worktree is gone"
    if state != "done" or not isinstance(response, str):
        out["stderr"] = _tail_file(d / "stderr.txt")
        if not agy:
            out["stdout"] = _tail_file(d / "stdout.txt")
    if meta.get("skip_permissions") is False and state in ("timed_out", "failed"):
        out["permissions_note"] = (f"{PROMPTS_NOTE}. A job that {state.replace('_', ' ')} without a report may have "
                                   "been waiting on one")
    if state == "done" and isinstance(response, str):  # a failed agy's reply is its error, not a report
        out["verification"] = _verify(meta, response, wt, out["uncommitted"])
    out["remove"] = _remove_cmd(meta)
    if state == "done" and meta.get("kind") == "review":
        out["next"] = ("Sort its findings with the round's others and verify them like any finding; it is one "
                       f"reviewer's opinion, from another model family. Then remove the worktree: {out['remove']}")
    elif state == "done":
        out["next"] = (f"Review it as any agent's work: read the diff and the verification problems, and run the review "
                       f"the change needs. Then merge it (git merge {shlex.quote(ref)}) and remove the worktree: "
                       f"{_remove_cmd(meta, force=False)}. Or drop it unmerged: {out['remove']}")
    else:
        out["next"] = (f"The job {state.replace('_', ' ')}: read runner_error, stderr and the commits so far. Keep what "
                       f"is useful from {branch}, or drop it: {out['remove']}")
    return out


# ----------------------------------------------------------------------------------------------------- cancel

def delegate_cancel(job: Annotated[str, Field(description="the id delegate_start returned")]) -> dict[str, Any]:
    """Stop a running delegated job: kill agy and its runner, mark the job cancelled, free the lock. The worktree and
    branch stay, with any commits; `remove` is the command that drops them."""
    d = _job_dir(job)
    meta = read_json(d / "job.json") or {}
    state, _ = job_state(d)
    remove = _remove_cmd(meta)
    if state not in ("running", "cancelled"):
        raise ToolError(f"job {job} already ended ({state}); nothing to cancel. To drop its work: {remove}")
    if state == "running":
        write_json(d / "cancelled.json", {"at": now(), "by_pid": os.getpid()})
        kill_tree(read_proc(d / "agy.pid"))
        kill_tree(read_proc(d / "runner.pid"))
        release_lock(jobs_dir(), job)
    commits = _git_lines(Path(meta["repo"]), "log", "--oneline", f"{meta['base']}..refs/heads/{meta['branch']}")
    return {"job": job, "state": "cancelled", "branch": meta.get("branch"), "worktree": meta.get("worktree"),
            "commits": commits, "note": "already cancelled" if state == "cancelled" else "stopped", "remove": remove,
            "next": f"The worktree and branch are kept. To remove them: {remove}"}
