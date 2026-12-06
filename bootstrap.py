#!/usr/bin/env python3
"""Set up the proofmark MCP server on this machine and wire it into a coding agent. Standard library only, so
it runs before anything is installed. Every step is safe to run again.

  python bootstrap.py setup [--client NAME ...] [--repo PATH] [--dev] [--port N]
      check, install, start, verify, then connect each client named. The one command an agent needs.
  python bootstrap.py check                prerequisites: Python 3.11+, git, sh, which agent CLIs are on PATH, and
                                           whether your project's .proofmark.toml is there and valid
  python bootstrap.py install              create .venv and install the server into it
  python bootstrap.py start | stop | status   the HTTP server in the background (http://127.0.0.1:8766/mcp, /mcp/dev)
  python bootstrap.py verify [--dev]       connect as an agent would, over HTTP and stdio, and list the tools
  python bootstrap.py connect NAME [--dev] [--http]
                                           write NAME's MCP config for this project, or print it
  python bootstrap.py trust [--repo PATH] [--yes]
                                           show every command your project's .proofmark.toml sets, then trust it.
                                           Until then the tools withhold its commands. You run this, not an agent
  python bootstrap.py skills [--repo PATH] [--all-worktrees]
                                           copy the workflow and post-mortem skills into your project checkout's
                                           .agents/skills, for agents other than Claude Code. A new git worktree
                                           doesn't get them (or the configs): pass it as --repo, or --all-worktrees
  python bootstrap.py init [--repo PATH]   start your project's .proofmark.toml from templates/proofmark.toml (never
                                           over an existing one)

Clients (NAME): claude, antigravity, codex, gemini, cursor get a config that launches the server over stdio itself;
nothing needs to keep running. The Claude Code plugin's own .mcp.json already does that (with uv), so with the plugin
installed claude needs no connect; `connect claude` adds the same stdio server, from this .venv, in local scope, for
Claude Code without the plugin. `connect claude --http` instead points it at the one shared HTTP server, which must be
running. copilot always uses the HTTP server (.vscode/mcp.json). The Antigravity CLI (agy) is antigravity, though it runs Gemini; gemini is Gemini CLI, for a Gemini API key
or Gemini Code Assist. Those configs hold this machine's paths: they are git-ignored here, and when your project
checkout is known they are written there too, never over a file git tracks, and one bootstrap creates is listed in its
.git/info/exclude. When git fails in the checkout (e.g. "dubious ownership"), nothing is written there.

--repo is your project checkout: the tools work in it when a call names none. It is remembered in
.proofmark-mcp/state.json. Without it, $PROOFMARK_REPO, then the remembered one. The project's settings are its committed
.proofmark.toml; without one the tools use generic defaults.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
STATE_DIR = ROOT / ".proofmark-mcp"
STATE = STATE_DIR / "state.json"
PIDFILE = STATE_DIR / "server.pid"
LOG = STATE_DIR / "server.log"
NAME = "proofmark"
DEV_NAME = "proofmark-dev"
DEFAULT_PORT = 8766  # not 8765, so it can run beside another MCP server that took that one
CLIENTS = ("claude", "antigravity", "copilot", "codex", "gemini", "cursor")
CLIENT_CLIS = {"claude": "claude", "antigravity": "agy", "codex": "codex", "gemini": "gemini", "cursor": "cursor",
               "copilot (VS Code)": "code"}
# Skills other agents load from <workspace>/.agents/skills (Antigravity, Codex). Claude Code gets them from the plugin.
PORTABLE_SKILLS = {"gates": "proofmark", "post-mortem": "proofmark-post-mortem"}
SKILL_MARKER = ".installed-by-proofmark"
CONFIG_NAME = ".proofmark.toml"
TEMPLATE = ROOT / "templates" / "proofmark.toml"
CONFIG_SCRIPT = ROOT / "skills" / "gates" / "scripts" / "proofmark_config.py"
STDIO_CLIENTS = ("antigravity", "codex", "gemini", "cursor")
WINDOWS = os.name == "nt"


# A console on a legacy code page (cp1252 on Windows) must not crash setup over one character.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


def say(msg: str = "") -> None:
    print(msg, flush=True)


def fail(msg: str, code: int = 1) -> None:
    print(f"bootstrap: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


# ------------------------------------------------------------------------------------------------------------ state

def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(**kw) -> dict:
    s = {**load_state(), **{k: v for k, v in kw.items() if v is not None}}
    STATE_DIR.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(s, indent=1) + "\n", encoding="utf-8", newline="\n")
    return s


def port(a=None) -> int:
    if a is not None and getattr(a, "port", None):
        return a.port
    return int(os.environ.get("PROOFMARK_MCP_PORT") or load_state().get("port") or DEFAULT_PORT)


def base_url(p: int) -> str:
    return f"http://127.0.0.1:{p}"


def resolve_repo(given: str | None) -> str | None:
    """Your project checkout: --repo, then $PROOFMARK_REPO, then what was saved."""
    for cand, why in ((given, "--repo"), (os.environ.get("PROOFMARK_REPO"), "PROOFMARK_REPO"),
                      (load_state().get("repo"), "saved")):
        if not cand:
            continue
        p = Path(os.path.expanduser(cand)).resolve()
        if (p / ".git").exists():
            return str(p)
        if why == "--repo":
            fail(f"--repo {cand} isn't a git checkout")
    return None


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")


def plugin_version() -> str:
    try:
        return json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return "unknown"


def load_project_config(repo: str | Path):
    """The checkout's resolved .proofmark.toml (a proofmark_config.Config), or None when the config code can't load.
    The one source is skills/gates/scripts/proofmark_config.py, standard library only like this script."""
    try:
        mod = sys.modules.get("proofmark_config")
        if mod is None or Path(getattr(mod, "__file__", "") or "").resolve() != CONFIG_SCRIPT:
            import importlib.util
            spec = importlib.util.spec_from_file_location("proofmark_config", CONFIG_SCRIPT)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["proofmark_config"] = mod
            try:
                spec.loader.exec_module(mod)
            except BaseException:
                sys.modules.pop("proofmark_config", None)
                raise
        return mod.load(repo)
    except Exception:  # a broken install must not stop setup; the line says so instead
        return None


def config_lines(repo: str | None) -> list[str]:
    """What `check` (and so setup) says about the checkout's .proofmark.toml."""
    if not repo:
        return []
    if not (Path(repo) / CONFIG_NAME).is_file():
        return [f"  info {CONFIG_NAME}: none in {repo}; the tools use generic defaults "
                f"(`python bootstrap.py init --repo {repo}` starts one)"]
    cfg = load_project_config(repo)
    if cfg is None:
        return [f"  note {CONFIG_NAME}: found, but {CONFIG_SCRIPT} couldn't load to check it"]
    missing = [f"  note {CONFIG_NAME}: {m}" for m in getattr(cfg, "missing_files", lambda: [])()]
    trust = trust_lines(cfg, repo)
    if not cfg.problems:
        return ([f"  ok   {CONFIG_NAME}: {cfg.source} (project {cfg.get('project.name') or Path(repo).name})"]
                + missing + trust)
    return ([f"  note {CONFIG_NAME}: {len(cfg.problems)} problem(s) in {cfg.source}; each bad key keeps its default"]
            + [f"       {p}" for p in cfg.problems] + missing + trust)


def trust_lines(cfg, repo: str) -> list[str]:
    """Whether the user has trusted the file's commands. Untrusted is a note, not a failure: the tools still work,
    they just withhold the file's commands until the user runs `trust`."""
    try:
        if cfg.trusted:
            return [f"  ok   {CONFIG_NAME}: trusted"]
        cmds = cfg.untrusted_commands
        sets = getattr(cfg, "untrusted_settings", {})
    except Exception:  # an older config module without the trust store
        return []
    how = f"`python bootstrap.py trust --repo {repo}` (you run it, not an agent)"
    if not cmds and not sets:
        return [f"  info {CONFIG_NAME}: not trusted yet, but it sets no commands, so nothing is withheld; once it does, "
                f"trust it with {how}"]
    held = [f"its {len(cmds)} command(s)"] if cmds else []
    if sets.get("delegate.enabled"):
        held.append("delegation")
    what = " and ".join(held) or "nothing, but trusting it also approves the settings below"
    out = [f"  note {CONFIG_NAME}: NOT trusted, so the tools withhold {what} until you approve the file with {how}"]
    return (out + [f"       untrusted {k} = {v}" for k, v in cmds.items()]
            + [f"       untrusted {k} = {v} (a setting)" for k, v in sets.items()])


def project_name(repo: str | None) -> str | None:
    if not repo:
        return None
    cfg = load_project_config(repo)
    try:
        return (cfg.get("project.name") if cfg else None) or Path(repo).name
    except Exception:
        return Path(repo).name


# --------------------------------------------------------------------------------- files in your project checkout

def is_checkout(repo: str | Path | None) -> bool:
    return bool(repo) and (Path(repo) / ".git").exists()


class GitError(Exception):
    """git failed in the checkout (not installed, not a repo, 'dubious ownership' in a container...). Then we can't
    tell what it tracks, so nothing is written there."""


def git(repo: Path, *args: str, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    try:
        r = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True)
    except OSError as e:
        raise GitError(f"git {args[0]}: {e}") from e
    if r.returncode not in ok:
        raise GitError((r.stderr or r.stdout).strip()[:300] or f"git {args[0]} exited {r.returncode}")
    return r


def tracked(repo: Path, rel: str) -> bool:
    """Is anything at or under `rel` tracked by git in `repo`? Those files belong to the project, not to us. Raises
    GitError when git can't say."""
    return bool(git(repo, "ls-files", "--", rel).stdout.strip())


def ignored(repo: Path, rel: str) -> bool:
    return git(repo, "check-ignore", "-q", "--", rel, ok=(0, 1)).returncode == 0


EXCLUDE_HEAD = "# proofmark (bootstrap.py): files with this machine's paths, and installed skills"


def git_exclude(repo: Path, patterns: list[str]) -> list[str]:
    """Add patterns to the checkout's info/exclude (local, never committed; in a linked worktree, the one all its
    worktrees share). Returns the ones added. Raises GitError or OSError when it can't, so call it before writing."""
    out = git(repo, "rev-parse", "--git-path", "info/exclude").stdout.strip()
    path = Path(out) if Path(out).is_absolute() else Path(repo) / out
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = text.splitlines()
    new = [p for p in patterns if p not in lines]
    if new:
        add = ([EXCLUDE_HEAD] if EXCLUDE_HEAD not in lines else []) + new
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(l + "\n" for l in lines + add), encoding="utf-8", newline="\n")
    return new


def is_link(p: Path) -> bool:
    """A symlink, or on Windows a junction (or other reparse point). We neither delete through nor write into one."""
    if os.path.islink(p):
        return True
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    if isjunction and isjunction(p):
        return True
    if WINDOWS:
        try:
            return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
        except OSError:
            return False
    return False


def build_skill(src: Path, dest: Path, name: str, version: str) -> None:
    """Build the copy in a sibling temporary folder, mark it, and only then swap it in, so a failure leaves the earlier
    copy (or nothing), never an unmarked half copy that later runs would take for someone else's."""
    tmp, old = dest.parent / f".{name}.tmp-install", dest.parent / f".{name}.tmp-old"
    for t in (tmp, old):  # leftovers of an interrupted run; the names are ours
        if is_link(t):
            raise OSError(f"{t} is a link; remove it")
        if t.exists():
            shutil.rmtree(t)
    try:
        shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        skill = tmp / "SKILL.md"
        text, n = re.subn(r"^name:.*$", f"name: {name}", skill.read_text(encoding="utf-8"), count=1, flags=re.M)
        if not n:
            raise ValueError(f"{src / 'SKILL.md'} has no name: line in its frontmatter")
        skill.write_text(text, encoding="utf-8", newline="\n")
        (tmp / SKILL_MARKER).write_text(json.dumps({"version": version, "source": str(src)}, indent=1) + "\n",
                                        encoding="utf-8", newline="\n")
        if dest.exists():
            dest.rename(old)
        try:
            tmp.rename(dest)
        except OSError:
            if old.exists() and not dest.exists():
                old.rename(dest)
            raise
        shutil.rmtree(old, ignore_errors=True)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def install_skills(repo: Path) -> list[str]:
    """Copy the portable skills into <repo>/.agents/skills/proofmark*, replacing an earlier copy of ours. A folder we
    didn't write (no marker), a link, or anything git tracks is left alone; so is everything when git fails."""
    out: list[str] = []
    version = plugin_version()
    for src, name in PORTABLE_SKILLS.items():
        rel = f".agents/skills/{name}"
        dest = repo / rel
        try:
            if tracked(repo, rel):
                out.append(f"SKIP {rel}: git tracks it in {repo}, so it isn't ours to replace")
                continue
        except GitError as e:
            out.append(f"SKIP {rel}: git can't tell what it tracks in {repo}, so nothing was written ({e})")
            continue
        if is_link(dest):
            out.append(f"SKIP {rel}: it is a link or junction; remove it to install")
            continue
        if dest.exists() and not (dest / SKILL_MARKER).is_file():
            out.append(f"SKIP {rel}: it exists and wasn't installed by bootstrap.py; move it away to install")
            continue
        try:
            git_exclude(repo, [rel + "/"])
        except (GitError, OSError) as e:
            out.append(f"SKIP {rel}: couldn't add it to git's info/exclude, so nothing was written ({e})")
            continue
        try:
            build_skill(ROOT / "skills" / src, dest, name, version)
        except (OSError, ValueError) as e:
            out.append(f"FAIL {rel}: {e}. Any earlier copy is unchanged; run `python bootstrap.py skills` again")
            continue
        out.append(f"ok   {rel} (version {version})")
    return out


def worktrees(repo: Path) -> list[Path]:
    """Every worktree of the checkout's repository that is on disk, main one first."""
    r = git(repo, "worktree", "list", "--porcelain")
    paths = [Path(l[len("worktree "):]) for l in r.stdout.splitlines() if l.startswith("worktree ")]
    return [p for p in paths if (p / ".git").exists()]


WORKTREE_NOTE = ("New git worktrees of the checkout don't get these: run `python bootstrap.py skills --repo <worktree>` "
                 "(or `skills --all-worktrees`), and copy the checkout's agent config (.agents/mcp_config.json, "
                 ".codex/config.toml, .gemini/settings.json, .cursor/mcp.json) into it, or put those entries in your "
                 "agent's user-level config. Those configs name the main checkout as PROOFMARK_REPO, so an agent in a worktree must pass "
                 "`repo` on each tool call.")


def skills_state(repo: str | None) -> str:
    """One state per skill: installed <v>, stale <v> (run skills), not installed, or present but not ours."""
    if not is_checkout(repo):
        return "no checkout"
    parts, missing = [], False
    for name in PORTABLE_SKILLS.values():
        d = Path(repo) / ".agents" / "skills" / name
        try:
            theirs = tracked(Path(repo), f".agents/skills/{name}")
        except GitError as e:
            return f"can't tell: git failed in {repo} ({e})"
        if is_link(d) or theirs or (d.exists() and not (d / SKILL_MARKER).is_file()):
            parts.append(f"{name} present but not ours (left alone)")
            continue
        if not d.exists():
            parts.append(f"{name} not installed")
            missing = True
            continue
        try:
            v = json.loads((d / SKILL_MARKER).read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError, AttributeError):
            v = None
        parts.append(f"{name} installed {v}" if v == plugin_version() else f"{name} stale {v} (run skills)")
    return "; ".join(parts) + (" (`python bootstrap.py skills` for agents other than Claude Code)" if missing else "")


# ------------------------------------------------------------------------------------------------------------ check

def cmd_check(a=None) -> bool:
    ok = True
    v = sys.version_info
    if v < (3, 11):
        say(f"  FAIL python {v.major}.{v.minor}: 3.11 or later is needed (run this script with a newer python)")
        ok = False
    else:
        say(f"  ok   python {v.major}.{v.minor}.{v.micro} ({sys.executable})")
    for tool, why in (("git", "the tools read git history"),
                      ("sh", "check-weakened and review-package are POSIX shell; on Windows, Git for Windows has it")):
        path = shutil.which(tool)
        say(f"  {'ok  ' if path else 'FAIL'} {tool}: {path or 'not on PATH, ' + why}")
        ok = ok and bool(path)
    uv = shutil.which("uv")
    say(f"  info uv: {uv or 'not on PATH'} (the Claude Code plugin starts the server with uv; bootstrap doesn't need "
        f"it. Install: https://docs.astral.sh/uv/getting-started/installation/)")
    found = [c for c, exe in CLIENT_CLIS.items() if shutil.which(exe)]
    say(f"  info agent CLIs on PATH: {', '.join(found) or 'none'} (any agent works; this only decides what `connect` can run)")
    repo = resolve_repo(getattr(a, "repo", None) if a else None)
    say(f"  info project checkout: {repo or 'none found; tools then need `repo` on each call (pass --repo to set one)'}")
    for line in config_lines(repo):
        say(line)
    return ok


# ---------------------------------------------------------------------------------------------------------- install

def cmd_install(a=None) -> None:
    if sys.version_info < (3, 11):
        fail("python 3.11 or later is needed to create the environment")
    py = venv_python()
    if not py.exists():
        say(f"  creating {VENV.name} with {sys.executable}")
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    elif subprocess.run([str(py), "-m", "pip", "--version"], capture_output=True).returncode:
        # A .venv made by `uv run` (the plugin's .mcp.json) has no pip: add it rather than fail.
        say(f"  {VENV.name} has no pip (uv makes it that way); adding it with ensurepip")
        r = subprocess.run([str(py), "-m", "ensurepip", "--upgrade"], capture_output=True, text=True)
        if r.returncode:
            fail(f"{VENV} has no pip and ensurepip couldn't add it; delete {VENV} and run install again:\n"
                 f"{r.stdout[-1000:]}{r.stderr[-1000:]}")
    say("  installing the server and its dependencies (mcp, uvicorn) into .venv")
    r = subprocess.run([str(py), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-e", str(ROOT)],
                       capture_output=True, text=True)
    if r.returncode:
        fail(f"pip install failed:\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
    r = subprocess.run([str(py), "-c", "import importlib.metadata as m; print(m.version('mcp'))"], capture_output=True,
                       text=True)
    say(f"  ok   installed; mcp SDK {r.stdout.strip()}")


def need_install() -> Path:
    py = venv_python()
    if not py.exists():
        fail("not installed yet: run `python bootstrap.py install` (or `setup`)")
    return py


# ------------------------------------------------------------------------------------------------- start / stop

def health(p: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"{base_url(p)}/health", timeout=2) as r:
            body = json.loads(r.read())
            return body if body.get("name") == NAME else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def port_busy(p: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", p)) == 0


def cmd_start(a=None) -> None:
    py = need_install()
    p = port(a)
    repo = resolve_repo(getattr(a, "repo", None) if a else None)
    running = health(p)
    if running:
        say(f"  ok   already running: {base_url(p)}/mcp (version {running.get('version')})")
        if repo and load_state().get("repo") not in (None, repo):
            say("  note the saved checkout changed; run `python bootstrap.py stop` then `start` to use it")
        save_state(port=p, repo=repo)
        return
    if port_busy(p):
        fail(f"port {p} is taken by something else; pass --port N and set PROOFMARK_MCP_PORT=N where your agent runs "
             f"(.mcp.json reads it)")
    STATE_DIR.mkdir(exist_ok=True)
    cmd = [str(py), "-m", "proofmark_mcp", "--port", str(p), "--log-level", "warning"] + (["--repo", repo] if repo else [])
    log = open(LOG, "ab")
    kw: dict = {"cwd": str(ROOT), "stdout": log, "stderr": log, "stdin": subprocess.DEVNULL}
    if WINDOWS:
        # NEW_PROCESS_GROUP | NO_WINDOW: a console with no window, which the venv launcher's child python and every
        # git it runs inherit. DETACHED_PROCESS (no console) would make Windows open a visible one for each of them.
        kw["creationflags"] = 0x00000200 | 0x08000000
    else:
        kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kw)
    PIDFILE.write_text(str(proc.pid), encoding="utf-8")
    save_state(port=p, repo=repo)
    for _ in range(60):
        if health(p):
            say(f"  ok   started (pid {proc.pid}): {base_url(p)}/mcp for agents, {base_url(p)}/mcp/dev for development")
            say(f"       log: {LOG}")
            return
        if proc.poll() is not None:
            break
        time.sleep(0.25)
    fail(f"the server didn't answer on {base_url(p)}/health; see {LOG}")


def cmd_stop(a=None) -> None:
    p = port(a)
    pid = None
    try:
        pid = int(PIDFILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    if pid is None:
        say("  ok   nothing started by bootstrap" + (" (but a server answers; stop it where it was started)" if health(p) else ""))
        return
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(pid, 15)
        except (ProcessLookupError, PermissionError):
            pass
    PIDFILE.unlink(missing_ok=True)
    for _ in range(20):
        if not health(p):
            break
        time.sleep(0.25)
    say(f"  ok   stopped (pid {pid})" if not health(p) else f"  FAIL pid {pid} stopped but {base_url(p)} still answers")


def cmd_status(a=None) -> None:
    p = port(a)
    h = health(p)
    repo = resolve_repo(getattr(a, "repo", None) if a else None)  # --repo, $PROOFMARK_REPO, saved
    say(f"  server: {'running ' + base_url(p) + ' (version ' + str(h.get('version')) + ')' if h else 'not running'}")
    say(f"  installed: {'yes' if venv_python().exists() else 'no'}   checkout: {repo or 'none'}")
    say(f"  portable skills: {skills_state(repo)}")
    for line in config_lines(repo):
        say(line)


# ------------------------------------------------------------------------------------------------------- verify

def cmd_verify(a=None) -> bool:
    py = need_install()
    dev = bool(getattr(a, "dev", False))
    args = [str(py), "-m", "proofmark_mcp.selfcheck", "--stdio"] + (["--dev"] if dev else [])
    p = port(a)
    if health(p):
        args += ["--http", base_url(p)]
    else:
        say(f"  note no HTTP server on {base_url(p)}; checking stdio only (`python bootstrap.py start` for HTTP)")
    r = subprocess.run(args, capture_output=True, text=True, cwd=str(ROOT), timeout=180)
    try:
        res = json.loads(r.stdout)
    except ValueError:
        fail(f"selfcheck printed no JSON:\n{r.stdout[-1500:]}{r.stderr[-1500:]}")
    for k, v in res.items():
        say(f"  {'ok  ' if v['ok'] else 'FAIL'} {k}: " + (f"{v['tools']} tools, protocol {v['protocol']}" if v["ok"] else v["error"]))
    return r.returncode == 0


# ------------------------------------------------------------------------------------------------------ connect

def stdio_entry(dev: bool, repo: str | None) -> dict:
    py = str(venv_python())
    # -P: never import from the client's working folder, even if a client ignores "cwd" and starts it in a checkout.
    e: dict = {"command": py, "args": ["-P", "-m", "proofmark_mcp", "--stdio", "dev" if dev else "main"],
               "cwd": str(ROOT)}
    if repo:
        e["env"] = {"PROOFMARK_REPO": repo}
    return e


def merge_json(path: Path, key: str, entries: dict, edit=None) -> None:
    """Add `entries` under `key`, keeping everything else; `edit(data)` may change more."""
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        except ValueError:
            fail(f"{path} isn't valid JSON; fix it first, then run connect again")
    data.setdefault(key, {}).update(entries)
    if edit:
        edit(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


GEMINI_CONTEXT = ["AGENTS.md", "GEMINI.md"]


def gemini_context(append: bool):
    """Set Gemini's context.fileName when it has none. With `append`, also add our names to a list already there. A
    value someone chose otherwise is kept."""
    def edit(data: dict) -> None:
        ctx = data.setdefault("context", {})
        if not isinstance(ctx, dict):
            return
        cur = ctx.get("fileName")
        if cur is None:
            ctx["fileName"] = list(GEMINI_CONTEXT)
        elif append and isinstance(cur, list):
            cur += [n for n in GEMINI_CONTEXT if n not in cur]
    return edit


def toml_str(s: str) -> str:
    return json.dumps(s)  # a JSON string is a valid TOML basic string


def codex_block(dev: bool, repo: str | None) -> str:
    lines = ["# >>> proofmark (written by bootstrap.py; run it again to update) >>>"]
    for name, d in ((NAME, False), (DEV_NAME, True)) if dev else ((NAME, False),):
        e = stdio_entry(d, repo)
        lines += [f"[mcp_servers.{toml_str(name)}]", f"command = {toml_str(e['command'])}",
                  f"args = [{', '.join(toml_str(x) for x in e['args'])}]", f"cwd = {toml_str(e['cwd'])}"]
        if repo:
            lines += [f"[mcp_servers.{toml_str(name)}.env]", f"PROOFMARK_REPO = {toml_str(repo)}"]
        lines.append("")
    lines.append("# <<< proofmark <<<")
    return "\n".join(lines) + "\n"


def write_codex(path: Path, dev: bool, repo: str | None) -> None:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    block = codex_block(dev, repo)
    pat = re.compile(r"# >>> proofmark .*?# <<< proofmark <<<\n?", re.S)
    text = pat.sub(lambda _: block, text) if pat.search(text) else (text.rstrip() + "\n\n" if text.strip() else "") + block
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def plugin_stdio() -> dict:
    """The server entry in the plugin's .mcp.json: what Claude Code runs when the plugin is installed."""
    try:
        return json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][NAME]
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def claude_entry(dev: bool, repo: str | None, http: bool) -> dict:
    """A Claude Code server entry. stdio: the plugin's server (same name, transport and `--stdio` endpoint), started
    from this .venv instead of uv, with the checkout as PROOFMARK_REPO. http: the shared server's endpoint."""
    if http:
        return {"type": "http", "url": f"{base_url(port())}{'/mcp/dev' if dev else '/mcp'}"}
    e = stdio_entry(dev, repo)
    out: dict = {"type": "stdio", "command": e["command"], "args": e["args"]}
    if "env" in e:
        out["env"] = e["env"]
    return out


def connect_claude(dev: bool, repo: str | None, root: Path, http: bool) -> list[str]:
    """Register proofmark (and proofmark-dev) with Claude Code in local scope for the checkout (else `root`): in
    ~/.claude.json, never in a project file. Run again, it replaces its own entries."""
    where = Path(repo) if is_checkout(repo) else root
    names = {NAME: claude_entry(False, repo, http)}
    if dev:
        names[DEV_NAME] = claude_entry(True, repo, http)
    plugin_cmd = " ".join([plugin_stdio().get("command", "uv")] + plugin_stdio().get("args", []))
    out = [f"claude: over {'HTTP, the one shared server' if http else 'stdio'}. The proofmark plugin's .mcp.json "
           f"already starts the server over stdio itself (`{plugin_cmd}`; uv is its one prerequisite), so with the "
           f"plugin installed Claude Code needs nothing more."]
    claude = shutil.which("claude")
    cmds = []
    for name, e in names.items():
        cmds.append((["claude", "mcp", "remove", "--scope", "local", name], True))
        cmds.append((["claude", "mcp", "add-json", "--scope", "local", name, json.dumps(e)], False))
    if claude:
        for cmd, may_fail in cmds:
            r = subprocess.run([claude] + cmd[1:], capture_output=True, text=True, cwd=str(where))
            if r.returncode and not may_fail:
                out.append(f"`{' '.join(cmd)}` failed in {where}: {(r.stderr or r.stdout).strip()[:200]}")
                break
        else:
            out.append(f"added {', '.join(names)} ({'HTTP' if http else 'stdio, from ' + str(venv_python())}) for "
                       f"{where} in local scope, for Claude Code without the plugin. With the plugin installed too, "
                       f"its tools appear twice; keep one (`claude mcp remove --scope local {NAME}`).")
    else:
        out.append(f"No claude CLI on PATH. Without the plugin, run these in {where}:")
        out += [f"  {' '.join(c[:-1])} '{c[-1]}'" for c, may_fail in cmds if not may_fail]
    if http:
        out.append(f"Keep the HTTP server running (`python bootstrap.py start`; run it again after a reboot).")
    out.append("In Claude Code, run /mcp to see the server.")
    return out


def connect(client: str, dev: bool, repo: str | None, root: Path = ROOT, http: bool = False) -> list[str]:
    """Wire one client to the server. Returns the lines to show. `root` is where project config goes (tests use a
    temporary folder). `http` (claude only) points Claude Code at the shared HTTP server instead of stdio."""
    out: list[str] = []
    names = {NAME: stdio_entry(False, repo)}
    if dev:
        names[DEV_NAME] = stdio_entry(True, repo)
    if client == "claude":
        return connect_claude(dev, repo, root, http)
    if client == "copilot":
        p = port()
        servers = {NAME: {"type": "http", "url": f"{base_url(p)}/mcp"}}
        if dev:
            servers[DEV_NAME] = {"type": "http", "url": f"{base_url(p)}/mcp/dev"}
        merge_json(root / ".vscode" / "mcp.json", "servers", servers)
        out.append(f"copilot: over HTTP, the one shared server. Wrote {root / '.vscode' / 'mcp.json'} with "
                   f"{', '.join(servers)} at {base_url(p)}. Keep the server running (`python bootstrap.py start`; run "
                   f"it again after a reboot).")
        out.append("In VS Code, open the Chat view's MCP servers list and start `proofmark` if it is stopped.")
    elif client in STDIO_CLIENTS:
        rel = STDIO_CONFIG[client]
        where = [root] + ([Path(repo)] if is_checkout(repo) and Path(repo).resolve() != Path(root).resolve() else [])
        written = []
        for w in where:
            path = w / rel
            if w != root:
                # In the checkout: never a tracked file; exclude a file we create before creating it; a file that was
                # already there stays visible to git (it may be theirs), with a note.
                try:
                    if tracked(w, rel):
                        out.append(f"SKIP {path}: git tracks it there; add the entries by hand")
                        continue
                    if not path.exists():
                        git_exclude(w, [rel])
                    elif not ignored(w, rel):
                        out.append(f"note {path} was already there and git doesn't ignore it; it now holds this "
                                   f"machine's paths, so keep it out of commits")
                except (GitError, OSError) as e:
                    out.append(f"SKIP {path}: git can't tell what it tracks there, so nothing was written ({e})")
                    continue
            if client == "codex":
                write_codex(path, dev, repo)
            elif client == "gemini":  # in the checkout, only the servers, unless it names no context files at all
                merge_json(path, "mcpServers", names, gemini_context(append=w == root))
            else:  # cursor, antigravity: the same mcpServers shape
                merge_json(path, "mcpServers", names)
            written.append(str(path))
        if written:
            out.append(f"wrote {' and '.join(written)} ({', '.join(names)}, over stdio). {STDIO_NEXT[client]}")
    else:
        fail(f"unknown client {client!r}; one of {', '.join(CLIENTS)}")
    return out


STDIO_CONFIG = {"antigravity": ".agents/mcp_config.json", "codex": ".codex/config.toml",
                "gemini": ".gemini/settings.json", "cursor": ".cursor/mcp.json"}
STDIO_NEXT = {
    "antigravity": "Start agy (or `agy -p`) in that folder; `agy` lists the servers with /mcp.",
    "codex": "Codex reads project config only for trusted projects: trust the folder when Codex asks, or copy the "
             "block into ~/.codex/config.toml.",
    "gemini": "AGENTS.md is set as context where no context file was named. Restart Gemini CLI.",
    "cursor": "Enable them under Cursor Settings, MCP.",
}


def cmd_connect(a) -> None:
    need_install()
    repo = resolve_repo(a.repo)
    for client in a.clients:
        for line in connect(client, a.dev, repo, http=a.http):
            say(f"  {line}")


def cmd_trust(a) -> None:
    """The user's approval of the checkout's .proofmark.toml commands: proofmark_config.py trust, with this terminal
    as its stdin so it can ask. Exits with its code (2: no terminal and no --yes)."""
    repo = resolve_repo(a.repo)
    if not repo:
        fail("no project checkout: pass --repo PATH")
    cmd = [sys.executable, str(CONFIG_SCRIPT), "trust", "--repo", repo] + (["--yes"] if a.yes else [])
    try:
        code = subprocess.run(cmd).returncode
    except OSError as e:
        fail(f"couldn't run {CONFIG_SCRIPT}: {e}")
    if code:
        sys.exit(code)


def cmd_skills(a) -> None:
    repo = resolve_repo(a.repo)
    if not repo:
        fail("no project checkout: pass --repo PATH")
    targets = [Path(repo)]
    if getattr(a, "all_worktrees", False):
        try:
            targets = worktrees(Path(repo)) or targets
        except GitError as e:
            fail(f"can't list the worktrees of {repo}: {e}")
    for t in targets:
        if len(targets) > 1:
            say(f"  {t}")
        for line in install_skills(t):
            say(f"  {line}")
    say(f"  {WORKTREE_NOTE}")


def setup_clients(clients: list[str], dev: bool, repo: str | None, root: Path = ROOT,
                  http: bool = False) -> tuple[list[str], bool]:
    """Setup's steps 5 and 6: connect each client, then the portable skills when an agent other than Claude Code may
    use them. Returns the lines to show and whether the skills are in the checkout."""
    out = [f"5. Connecting {', '.join(clients)}"]
    for c in clients:
        out += [f"  {line}" for line in connect(c, dev, repo, root, http)]
    if not any(c != "claude" for c in clients):
        return out, False
    if not repo:
        out.append("6. The portable skills weren't installed: there is no project checkout. Run "
                   "`python bootstrap.py skills --repo PATH` to put them in its .agents/skills.")
        return out, False
    out.append(f"6. Installing the portable skills into {repo}")
    lines = install_skills(Path(repo))
    out += [f"  {line}" for line in lines] + [f"  {WORKTREE_NOTE}"]
    return out, any(l.startswith("ok") for l in lines)


def done_line(p: int, skills: bool, project: str | None = None) -> str:
    return (f"Done. Tools: {base_url(p)}/mcp (agents) and /mcp/dev (development). In Claude Code load the skill "
            f"`proofmark:gates` (with Superpowers) for work in {project or 'your project'}" +
            ("; other agents find it as `proofmark` in the checkout's .agents/skills." if skills else "."))


def init_next_steps(repo: str) -> list[str]:
    cfg = Path(repo) / CONFIG_NAME
    return [f"Next: open {cfg}. Every setting is commented out and shows its default; uncomment only what differs.",
            "  At least set [tests] run_one and run_all to this project's test commands, and [rules] file to where "
            "its firm rules are.",
            "  Turn on the optional parts it uses (long_check, ui, app_test, ...) by setting the key each names. The "
            "changelog is on by default: set [changelog] file = \"\" if the project keeps none.",
            f"  Check it: python {CONFIG_SCRIPT} check --repo {repo}",
            f"  Trust it yourself (not an agent): python {Path(__file__).name} trust --repo {repo}. It shows each "
            "command and setting the file sets and asks before trusting it.",
            f"  Then commit {CONFIG_NAME}, so every worktree and every agent gets the same settings."]


def cmd_init(a) -> None:
    repo = resolve_repo(a.repo)
    if not repo:
        fail("no project checkout: pass --repo PATH")
    dest = Path(repo) / CONFIG_NAME
    try:
        text = TEMPLATE.read_bytes()
    except OSError as e:
        fail(f"can't read the template {TEMPLATE}: {e}")
    try:
        with open(dest, "xb") as f:  # "x": never over a file that is already there, even one made a moment ago
            f.write(text.replace(b"\r\n", b"\n"))
    except FileExistsError:
        fail(f"{dest} already exists; it is left as it is. Edit it, or move it away and run init again")
    except OSError as e:
        fail(f"can't write {dest}: {e}")
    say(f"  ok   wrote {dest} from {TEMPLATE.relative_to(ROOT).as_posix()}")
    for line in init_next_steps(repo):
        say(f"  {line}")


# -------------------------------------------------------------------------------------------------------- setup

def cmd_setup(a) -> None:
    say("1. Checking prerequisites")
    if not cmd_check(a):
        fail("fix the FAIL lines above, then run setup again")
    say("2. Installing")
    cmd_install(a)
    say("3. Starting the HTTP server")
    cmd_start(a)
    say("4. Verifying, as an agent would connect")
    if not cmd_verify(a):
        fail("verification failed; see above and .proofmark-mcp/server.log")
    clients = a.clients or []
    skills = False
    repo = resolve_repo(a.repo)
    if clients:
        lines, skills = setup_clients(clients, a.dev, repo, http=a.http)
        for line in lines:
            say(line)
    else:
        say("5. No --client given. The Claude Code plugin starts its own server over stdio (with uv); for others run "
            "`python bootstrap.py connect claude|copilot|antigravity|codex|gemini|cursor`.")
    say("")
    say(done_line(port(a), skills, project_name(repo)))
    line = no_config_line(repo)
    if line:
        say(line)


def no_config_line(repo: str | None) -> str | None:
    """Setup's last word when the project has no .proofmark.toml yet."""
    if not repo or (Path(repo) / CONFIG_NAME).is_file():
        return None
    return (f"{repo} has no {CONFIG_NAME}, so the tools use generic defaults (pytest, tests/ ...). Run "
            f"`python bootstrap.py init --repo {repo}` to start one from the template, fill in its test commands "
            f"and rules, and commit it.")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="bootstrap.py", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, client_arg: str | None = None):
        p.add_argument("--repo", help="your project checkout (where its .proofmark.toml goes); the tools default to it")
        p.add_argument("--port", type=int, help=f"HTTP port (default $PROOFMARK_MCP_PORT or {DEFAULT_PORT})")
        p.add_argument("--dev", action="store_true", help="also wire the development endpoint")
        if client_arg == "option":
            p.add_argument("--client", dest="clients", action="append", choices=CLIENTS, help="repeatable")
        elif client_arg == "positional":
            p.add_argument("clients", nargs="+", choices=CLIENTS)
        return p

    http_help = ("claude: point Claude Code at the one shared HTTP server instead of starting one over stdio "
                 "(the other clients ignore it: copilot is always HTTP, the rest always stdio)")
    common(sub.add_parser("setup", help="check, install, start, verify, connect"), "option").add_argument(
        "--http", action="store_true", help=http_help)
    common(sub.add_parser("check"))
    common(sub.add_parser("install"))
    common(sub.add_parser("start"))
    common(sub.add_parser("stop"))
    common(sub.add_parser("status"))
    common(sub.add_parser("verify"))
    common(sub.add_parser("connect"), "positional").add_argument("--http", action="store_true", help=http_help)
    tr = sub.add_parser("trust", help="show the commands your project's .proofmark.toml sets, then trust it "
                                      "(you run this, not an agent)")
    tr.add_argument("--repo", help="your project checkout")
    tr.add_argument("--yes", action="store_true", help="trust without asking (needed when stdin isn't a terminal)")
    sk = common(sub.add_parser("skills", help="install the portable skills into your project checkout"))
    sk.add_argument("--all-worktrees", action="store_true",
                    help="install into every worktree of the checkout (`git worktree list`)")
    common(sub.add_parser("init", help="write a commented .proofmark.toml into your project checkout"))
    a = ap.parse_args(argv)
    {"setup": cmd_setup, "install": cmd_install, "start": cmd_start, "stop": cmd_stop, "status": cmd_status,
     "connect": cmd_connect, "skills": cmd_skills, "init": cmd_init, "trust": cmd_trust}.get(a.cmd, lambda _a: None)(a)
    if a.cmd == "check" and not cmd_check(a):
        sys.exit(1)
    if a.cmd == "verify" and not cmd_verify(a):
        sys.exit(1)


if __name__ == "__main__":
    main()
