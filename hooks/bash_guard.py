"""PreToolUse hook for the Bash tool: the push / pull request gate on verify receipts, and the implementers' git guard.

Claude Code runs it before every Bash call, with the call as JSON on stdin. It enforces two deterministic gates:

- Push / PR gate: in a repository containing `.proofmark.toml`, `git push` and `gh pr create` (or `gh pr new`) need a
  passing `verify` receipt in `$PROOFMARK_RECEIPTS_DIR` (default `~/.cache/proofmark/receipts/`) for each commit they
  send: each refspec's source commit, or HEAD when none is named (`gh pr`: its `--head` branch, else HEAD). The receipt
  must name this repository, and a base that is an ancestor of that commit and not the commit itself; commits before
  that base must be on the remote, or have receipts of their own. When HEAD is sent, tracked files must have no uncommitted edits. Not gated: tag pushes, deletes, dry runs, help, a push of a
  branch the remote-tracking ref already has at that commit (a pull request is always checked). A refspec from a
  variable or a command substitution is checked as HEAD. When the gate isn't sure (a glob, a name that isn't a commit,
  a git call that errors or times out) it lets the call through: a wrongful block costs more than a rare wrongful
  pass. The owner can turn it off with `PROOFMARK_OFF=push_gate` in Claude Code's environment.
- Implementer git guard: when `agent_type` is `proofmark:sp-implementer` (or `sp-implementer`), refuses switching
  branches (`git checkout <branch>`, `git switch`), `git worktree` other than `list`, branch-moving `git branch`, `git
  reset` onto another commit, `git update-ref` of a branch or HEAD, and `git symbolic-ref` writing HEAD; file restores
  (`git checkout [<rev>] -- <path>`, `git restore`) and read-only checks pass. `proofmark:agy-implementer` (or
  `agy-implementer`) gets the same guard, except that it may clean up after an Antigravity job: `git worktree remove
  [--force] <path>` of an `agy/` job's worktree (a folder named `agy~<name>`, never the one it runs in), `git worktree
  prune`, and `git branch -d <agy/...>` (never `-D`). `git merge --ff-only` is never refused. `PROOFMARK_OFF=git_guard` turns it off.

The command string is parsed, never run: heredoc bodies with a closing line are removed first (inside "$(...)" too),
redirections are dropped from a command's words, a command substitution stands for an unknown word, and a `cd` inside
a subshell doesn't move the later commands. Git is run read-only (`--no-optional-locks`), each call with a 2-second
timeout. Standard library only; fails open (exit 0, empty stdout) on bad input or unexpected errors so a hook fault
never traps an agent. Input is read as UTF-8 on every platform.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# Read the objects and history a push sends, not what `git replace` or a grafts file (here one that doesn't exist) shows.
os.environ.update(GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=str(Path(__file__).resolve().parent / "no-grafts"))

RECEIPTS_DIR_ENV = "PROOFMARK_RECEIPTS_DIR"
CONFIG = Path(__file__).resolve().parent.parent / "skills" / "gates" / "scripts" / "proofmark_config.py"
AGY_IMPLEMENTER_TYPES = frozenset({"proofmark:agy-implementer", "agy-implementer"})
IMPLEMENTER_TYPES = frozenset({"proofmark:sp-implementer", "sp-implementer"}) | AGY_IMPLEMENTER_TYPES
GIT_TIMEOUT = 2.0  # seconds per git call
DEADLINE = 7.0  # seconds for all of them: hooks.json gives the hook 10
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GIT_OPTS_WITH_ARG = frozenset({
    "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env",
})
_CHECKOUT_FORBIDDEN_FLAGS = frozenset({"-b", "-B", "--orphan", "-t", "--track", "--detach", "-l"})
_BRANCH_MUTATING_LONG = (
    "--force", "--move", "--copy", "--delete", "--set-upstream-to", "--unset-upstream", "--edit-description",
)
_BRANCH_MUTATING_SHORT = frozenset({"f", "m", "M", "c", "C", "d", "D", "u"})
_BRANCH_READONLY_VALUE_OPTS = frozenset({
    "--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--sort", "--format", "--color",
    "--column", "--abbrev",
})
_RESET_FORBIDDEN_FLAGS = frozenset({"--hard", "--merge", "--keep"})
# Shell words that come before a command without being it.
_PREFIX_WORDS = frozenset({"{", "}", "!", "if", "then", "elif", "else", "while", "until", "do"})
_PUSH_OPTS_WITH_ARG = frozenset({"--repo", "--push-option", "--receive-pack", "--exec"})

# Marks a subshell's start and end among the parsed segments: `(`, `$(` and backquotes.
_OPEN: list[str] = ["\0("]
_CLOSE: list[str] = ["\0)"]

GUARD_TAIL = (" If your task needs it, stop and report that to the owner: only they can turn this guard off "
              "(PROOFMARK_OFF=git_guard in Claude Code's settings env).")
GATE_TAIL = (" If verify can't pass (the project's settings are untrusted, a test is flaky or needs an environment "
             "you don't have), stop and report it to the owner: only they can turn this gate off "
             "(PROOFMARK_OFF=push_gate in Claude Code's settings env).")

_started = time.monotonic()


def receipts_dir() -> Path:
    raw = os.environ.get(RECEIPTS_DIR_ENV, "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".cache" / "proofmark" / "receipts"


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _heredoc_word(command: str, i: int) -> tuple[str, int]:
    """The delimiter word of a heredoc starting at `i` (quotes removed), and the index after it."""
    n = len(command)
    out: list[str] = []
    while i < n and command[i] not in " \t\r\n;&|()<>":
        c = command[i]
        if c in "'\"":
            j = command.find(c, i + 1)
            j = n if j < 0 else j
            out.append(command[i + 1:j])
            i = j + 1
        elif c == "\\" and i + 1 < n:
            out.append(command[i + 1])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out), i


# `<<WORD`, `<<-WORD`, `<< 'WORD'`, `<<"WORD"`, `<<\WORD`: an identifier-like delimiter. Not `<<<`, and not a shift
# such as `$((1<<2))` (a digit before it, or no identifier after it).
_HEREDOC_RE = re.compile(r"(?<![<\d])<<(?!<)(-?)[ \t]*(?:'([A-Za-z_]\w*)'|\"([A-Za-z_]\w*)\"|\\?([A-Za-z_]\w*))"
                         r"(?=[\s;|&<>]|$)")


def _strip_heredocs(command: str) -> str:
    """The command without its heredoc bodies, wherever the `<<` is (inside "$(...)" too). A `<<` whose delimiter has
    no closing line after it isn't taken as a heredoc, so nothing after it is skipped."""
    lines = command.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for m in _HEREDOC_RE.finditer(line):
            strip = m.group(1) == "-"
            word = m.group(2) or m.group(3) or m.group(4)
            j = i
            while j < len(lines):
                body = lines[j].rstrip("\r")
                if (body.lstrip("\t") if strip else body) == word:
                    break
                j += 1
            if j < len(lines):
                i = j + 1  # skip the body and its closing line
    return "\n".join(out)


def _split_segments(command: str) -> list[list[str]]:
    """Split a POSIX shell command string into simple command token lists, respecting quotes and escapes. Heredoc
    bodies are removed first; `_OPEN` and `_CLOSE` mark where a subshell starts and ends."""
    command = _strip_heredocs(command)
    segments: list[list[str]] = []
    tokens: list[str] = []
    buf: list[str] = []
    in_word = False
    in_backquote = False
    # For each open `(`, `$(` or backquote: the words of the command around it (a command substitution is one of
    # that command's words, which the gate can't know), or None for a plain subshell.
    outer: list[list[str] | None] = []
    i, n = 0, len(command)

    def flush_word() -> None:
        nonlocal in_word
        if in_word:
            tokens.append("".join(buf))
            buf.clear()
            in_word = False

    def flush_segment() -> None:
        flush_word()
        if tokens:
            segments.append(list(tokens))
            tokens.clear()

    while i < n:
        c = command[i]
        if c == "'":
            in_word = True
            i += 1
            while i < n and command[i] != "'":
                buf.append(command[i])
                i += 1
            if i < n:
                i += 1
        elif c == '"':
            in_word = True
            i += 1
            while i < n and command[i] != '"':
                if command[i] == "\\" and i + 1 < n and command[i + 1] in ('"', "\\", "$", "`", "\n"):
                    i += 1
                    if command[i] != "\n":
                        buf.append(command[i])
                    i += 1
                else:
                    buf.append(command[i])
                    i += 1
            if i < n:
                i += 1
        elif c == "\\" and i + 1 < n:
            if command[i + 1] == "\n":
                i += 2
            else:
                in_word = True
                buf.append(command[i + 1])
                i += 2
        elif c == "#" and not in_word:
            while i < n and command[i] != "\n":
                i += 1
        elif c == "<" and command.startswith("<<", i) and not command.startswith("<<<", i):
            flush_word()
            i += 2
            strip = i < n and command[i] == "-"
            if strip:
                i += 1
            while i < n and command[i] in " \t":
                i += 1
            _, i = _heredoc_word(command, i)  # its body is already gone
        elif c in " \t\r":
            flush_word()
            i += 1
        elif c == "&" and ((in_word and buf and buf[-1] in "<>") or command.startswith("&>", i)):
            if command.startswith("&>", i) and not (buf and buf[-1] in "<>"):
                flush_word()  # `name&>file`: the name is a word of its own
            in_word = True  # part of a redirection: 2>&1, >&2, &>file
            buf.append(c)
            i += 1
        elif c == "\n":
            flush_segment()
            i += 1
        elif c in ";&|":
            flush_segment()
            if i + 1 < n and command[i + 1] == c:
                i += 2
            else:
                i += 1
        elif c == "(" or (c == "$" and i + 1 < n and command[i + 1] == "(") or (c == "`" and not in_backquote):
            if c == "(":
                flush_segment()
                outer.append(None)
            else:  # the substitution stands for a word the shell computes: "$(...)" marks it unknown
                flush_word()
                outer.append(tokens[:] + ["$(...)"])
                tokens.clear()
            segments.append(_OPEN)
            if c == "`":
                in_backquote = True
            i += 2 if c == "$" else 1
        elif c == ")" or c == "`":
            flush_segment()
            segments.append(_CLOSE)
            if c == "`":
                in_backquote = False
            saved = outer.pop() if outer else None
            if saved:
                tokens[:] = saved
            i += 1
        else:
            if c in "<>" and in_word and buf and buf[-1] not in "<>&" and not "".join(buf).isdigit():
                flush_word()  # `name>file`: a redirection starts here (`2>file` keeps its descriptor)
            in_word = True
            buf.append(c)
            i += 1
    flush_segment()
    return segments


def _unwrap_command(tokens: list[str]) -> list[str]:
    """Strip leading redirections, env assignments, shell keywords and common wrapper commands."""
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in _PREFIX_WORDS:
            i += 1
            continue
        # Skip redirection operators.
        if tok in (">", ">>", "<", "<<<", "2>", "2>>", "&>", "&>>", "1>", "1>>"):
            i += 2
            continue
        if re.match(r"^(?:\d*>&\d*|\d*[<>].*)$", tok):
            i += 1
            continue
        if _ASSIGN_RE.match(tok):
            i += 1
            continue
        base = os.path.basename(tok).lower()
        if base.endswith(".exe"):
            base = base[:-4]
        if base == "env":
            i += 1
            while i < n:
                t = tokens[i]
                if t in ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"):
                    i += 2
                elif t.startswith("-") or _ASSIGN_RE.match(t):
                    i += 1
                else:
                    break
            continue
        if base == "command":
            j = i + 1
            query_only = False
            while j < n and tokens[j].startswith("-"):
                if tokens[j] in ("-v", "-V"):
                    query_only = True
                j += 1
            if query_only:
                return tokens[i:]
            i = j
            continue
        if base in ("nohup", "time"):
            i += 1
            while i < n and tokens[i] in ("-p", "--"):
                i += 1
            continue
        if base == "nice":
            i += 1
            while i < n and tokens[i].startswith("-"):
                if tokens[i] == "-n":
                    i += 2
                else:
                    i += 1
            continue
        if base == "exec":
            i += 1
            while i < n and tokens[i].startswith("-"):
                if tokens[i] == "-a":
                    i += 2
                else:
                    i += 1
            continue
        if base == "timeout":
            i += 1
            while i < n and tokens[i].startswith("-"):
                if tokens[i] in ("-s", "-k", "--signal", "--kill-after"):
                    i += 2
                else:
                    i += 1
            if i < n:
                i += 1  # duration
            continue
        break
    return tokens[i:]


_REDIR_RE = re.compile(r"^(?:\d*|&)(?:>&|<&|>>|>\||<<<|<>|>|<)(.*)$")


def _drop_redirections(tokens: list[str]) -> list[str]:
    """The words without redirections (`2>&1`, `>log`, `> out.txt`, `&>/dev/null`) wherever they are."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        m = _REDIR_RE.match(tokens[i])
        if m:
            i += 1 if m.group(1) else 2  # a bare operator takes the next word as its target
            continue
        out.append(tokens[i])
        i += 1
    return out


def _cmd_name(tok: str) -> str:
    name = os.path.basename(tok).lower()
    return name[:-4] if name.endswith(".exe") else name


def _parse_git(tokens: list[str], cwd: str) -> tuple[str | None, list[str], str]:
    """Return (subcommand, subargs, effective_cwd) for a git invocation."""
    i = 1
    n = len(tokens)
    eff_cwd = cwd
    while i < n:
        tok = tokens[i]
        if tok == "--":
            i += 1
            break
        if tok == "-C" and i + 1 < n:
            eff_cwd = os.path.normpath(os.path.join(eff_cwd, os.path.expanduser(tokens[i + 1])))
            i += 2
            continue
        if tok.startswith("-C") and len(tok) > 2:
            eff_cwd = os.path.normpath(os.path.join(eff_cwd, os.path.expanduser(tok[2:])))
            i += 1
            continue
        if tok in _GIT_OPTS_WITH_ARG and i + 1 < n:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok, tokens[i + 1:], eff_cwd
    return None, [], eff_cwd


def _is_inside(path: str, folder: str) -> bool:
    """`path` is `folder` or somewhere under it."""
    p, f = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    return p == f or p.startswith(f.rstrip(os.sep) + os.sep)


def _agy_cleanup_ok(subcmd: str, args: list[str], cwd: str) -> bool:
    """agy-implementer's cleanup after an Antigravity job: remove an `agy/` job's worktree (its folder is `agy~<name>`;
    never the one it runs in), prune worktree records, and delete merged `agy/` branches with `-d` (git refuses an
    unmerged one)."""
    if subcmd == "worktree":
        if args[:1] == ["prune"]:
            return all(a in ("-n", "--dry-run", "-v", "--verbose") or a.startswith("--expire") for a in args[1:])
        if args[:1] == ["remove"]:
            rest = args[1:]
            forces = [a for a in rest if a in ("-f", "--force")]
            paths = [a for a in rest if not a.startswith("-")]
            if len(forces) > 1 or len(paths) != 1 or len(forces) + len(paths) != len(rest):
                return False
            if any(ch in paths[0] for ch in "$`*?["):
                return False
            target = os.path.normpath(os.path.join(cwd, os.path.expanduser(paths[0])))
            # delegate names an `agy/<x>` job's worktree folder `agy~<x>`: no other worktree, never its own.
            return os.path.basename(target).startswith("agy~") and not _is_inside(cwd, target)
        return False
    if subcmd == "branch":
        if not args or args[0] not in ("-d", "--delete"):
            return False
        names = args[1:]
        return bool(names) and all(n.startswith("agy/") and len(n) > 4 for n in names)
    return False


def _check_implementer_git(subcmd: str, args: list[str], agent: str = "sp-implementer", cwd: str = ".") -> str | None:
    """Return a denial reason if `git <subcmd> <args>` violates an implementer's branch guardrails, else None."""
    pre = f"proofmark git guard ({agent}): "
    if agent == "agy-implementer" and _agy_cleanup_ok(subcmd, args, cwd):
        return None
    if subcmd == "switch":
        return pre + "`git switch` is forbidden; stay on the branch you were given." + GUARD_TAIL
    if subcmd == "worktree":
        if args[:1] == ["list"]:
            return None
        if agent == "agy-implementer":
            return pre + ("`git worktree` is forbidden except `list`, `prune` and `remove [--force] <path>` of an agy/ "
                          "job's worktree (its folder is named agy~<name>; never the one you work in).") + GUARD_TAIL
        return pre + "`git worktree` (other than `git worktree list`) is forbidden; stay in your assigned checkout." \
            + GUARD_TAIL
    if subcmd == "checkout":
        if "--" in args:
            sep = args.index("--")
            before, after = args[:sep], args[sep + 1:]
            if after and not any(a in _CHECKOUT_FORBIDDEN_FLAGS or a.startswith(("--orphan=", "--track="))
                                 for a in before):
                positional = [a for a in before if not a.startswith("-")]
                if len(positional) <= 1:  # `git checkout [<rev>] -- <path>...` restores files, HEAD stays put
                    return None
        return pre + ("branch-switching `git checkout` is forbidden; stay on your branch (restoring files with "
                      "`git checkout [<rev>] -- <path>` or `git restore <path>` is allowed).") + GUARD_TAIL
    if subcmd == "branch":
        branch_msg = pre + ("moving or modifying branches with `git branch` is forbidden; only read-only checks like "
                            "`git branch --show-current` are allowed.") + GUARD_TAIL
        if agent == "agy-implementer":
            branch_msg = branch_msg.replace(" are allowed.", " are allowed, and `git branch -d agy/<name>` (never -D, "
                                            "no other flag) for a job's branch.", 1)
        list_mode = False
        positional: list[str] = []
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--":
                positional.extend(args[i + 1:])
                break
            if any(a == flag or a.startswith(flag + "=") for flag in _BRANCH_MUTATING_LONG):
                return branch_msg
            if a.startswith("-") and not a.startswith("--"):
                shorts = set(a[1:])
                if shorts & _BRANCH_MUTATING_SHORT:
                    return branch_msg
                if "l" in shorts:
                    list_mode = True
                i += 1
                continue
            if a == "--list":
                list_mode = True
                i += 1
                continue
            if a in _BRANCH_READONLY_VALUE_OPTS:
                i += 2
                continue
            if a.startswith("--"):
                i += 1
                continue
            positional.append(a)
            i += 1
        if positional and not list_mode:
            return pre + "creating or moving a branch with `git branch` is forbidden; stay on your assigned branch." \
                + GUARD_TAIL
        return None
    if subcmd == "reset":
        sep = args.index("--") if "--" in args else len(args)
        before = args[:sep]
        if any(a in _RESET_FORBIDDEN_FLAGS for a in before):
            return pre + "`git reset` with --hard/--merge/--keep is forbidden." + GUARD_TAIL
        if "--soft" in before:
            return pre + "moving HEAD with `git reset --soft` is forbidden." + GUARD_TAIL
        positional = [a for a in before if not a.startswith("-")]
        if positional and positional != ["HEAD"]:
            return pre + ("`git reset` onto another commit or branch is forbidden; unstaging with "
                          "`git reset [HEAD] [-- <path>]` is allowed.") + GUARD_TAIL
        return None
    if subcmd == "update-ref":
        positional: list[str] = []
        i = 0
        while i < len(args):
            if args[i] == "-m":
                i += 2
                continue
            if not args[i].startswith("-") or args[i] == "-":
                positional.append(args[i])
            i += 1
        ref = positional[0] if positional else ""
        if "--stdin" in args or ref == "HEAD" or ref.startswith("refs/heads/"):
            return pre + "moving a branch or HEAD with `git update-ref` is forbidden." + GUARD_TAIL
        return None
    if subcmd == "symbolic-ref":
        positional = [a for a in args if not a.startswith("-")]
        if any(a in ("-d", "--delete") for a in args) or len(positional) >= 2:
            return pre + "pointing HEAD elsewhere with `git symbolic-ref` is forbidden (reading it is allowed)." \
                + GUARD_TAIL
        return None
    return None


def _run_git(cwd: str, *args: str) -> tuple[int | None, str]:
    """Run a read-only git command: (exit code, stdout), or (None, "") when it can't run, times out, or the hook's
    time is up. Callers read only a command's documented answers; anything else lets the call through."""
    left = DEADLINE - (time.monotonic() - _started)
    if left <= 0:
        return None, ""
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        r = subprocess.run(["git", "--no-optional-locks", *args], cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=min(GIT_TIMEOUT, left),
                           stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    return r.returncode, r.stdout


def _commit_of(root: str, rev: str) -> str | None:
    """The commit `rev` names, or None: not a commit here, or git didn't answer. Either way the gate can't check it."""
    if rev.startswith("-"):
        return None
    rc, out = _run_git(root, "rev-parse", "--verify", "-q", rev + "^{commit}")
    return out.strip() if rc == 0 and out.strip() else None


def _ref_exists(root: str, ref: str) -> bool | None:
    """True or False as show-ref answers (exit 0 or 1); None when it doesn't."""
    rc = _run_git(root, "show-ref", "--verify", "-q", ref)[0]
    return True if rc == 0 else (False if rc == 1 else None)


def _unexpanded(word: str) -> bool:
    """A word the shell would still expand: the gate can't tell what it names."""
    return any(ch in word for ch in "$`*?[")


def _substituted(word: str) -> bool:
    """A word with a variable or a command substitution: in practice the current branch, so it is checked as HEAD."""
    return "$" in word or "`" in word


def _push_targets(args: list[str], root: str) -> list[tuple[str, str, str | None]] | None:
    """The commits `git push <args>` sends, as (what, sha, the remote-tracking ref it updates or None). [] when
    nothing is gated (a dry run, help, tags only, a delete), None for the default push (HEAD). A refspec with a
    variable or command substitution stands for HEAD. One the gate can't resolve (a glob, a name that isn't a commit
    here, git not answering) is left out: when it isn't sure, it lets the push through."""
    dry = delete = tags = every_branch = have_repo_opt = False
    remote = None
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            positional.extend(args[i + 1:])
            break
        if a.startswith("--"):
            name = a.split("=", 1)[0]
            if name == "--dry-run":
                dry = True
            elif name == "--help":
                return []
            elif name == "--delete":
                delete = True
            elif name == "--tags":
                tags = True
            elif name in ("--all", "--branches", "--mirror"):
                every_branch = True
            elif name in _PUSH_OPTS_WITH_ARG:
                if name == "--repo":
                    have_repo_opt = True
                    remote = a.split("=", 1)[1] if "=" in a else (args[i + 1] if i + 1 < len(args) else None)
                if "=" not in a:
                    i += 1
            i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            letters = a[1:]
            for k, ch in enumerate(letters):
                if ch == "n":
                    dry = True
                elif ch == "d":
                    delete = True
                elif ch == "h":
                    return []
                elif ch == "o":  # -o <option>: the rest of the word, or the next one
                    if k == len(letters) - 1:
                        i += 1
                    break
            i += 1
            continue
        positional.append(a)
        i += 1
    if dry or delete:
        return []
    refspecs = positional if have_repo_opt else positional[1:]
    if not have_repo_opt and positional:
        remote = positional[0]
    if remote is not None and (_unexpanded(remote) or "/" in remote or ":" in remote):
        remote = None  # a URL or path: no remote-tracking refs to compare with
    if every_branch:
        rc, out = _run_git(root, "for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads")
        if rc != 0:
            return []
        return [(f"branch {name}", sha, f"refs/remotes/{remote}/{name}" if remote else None)
                for sha, _, name in (ln.partition(" ") for ln in out.splitlines()) if name]
    if not refspecs:
        return [] if tags else None
    targets: list[tuple[str, str, str | None]] = []
    j = 0
    while j < len(refspecs):
        spec = refspecs[j]
        j += 1
        if spec == "tag":  # `tag <name>` pushes refs/tags/<name>
            j += 1
            continue
        spec = spec[1:] if spec.startswith("+") else spec
        if spec.startswith("^"):  # a negative refspec excludes, pushes nothing
            continue
        if _substituted(spec):  # `origin "$(git branch --show-current)"`, `origin "$BR"`: checked as HEAD
            head = _commit_of(root, "HEAD")
            if head:
                targets.append((spec, head, "HEAD@{upstream}"))
            continue
        if _unexpanded(spec):  # a glob: let through
            continue
        src, _, dst = spec.partition(":")
        if not src:  # `:branch` deletes it
            continue
        if src.startswith("refs/tags/") or dst.startswith("refs/tags/"):
            continue
        if not src.startswith("refs/") and src != "HEAD":
            is_branch = _ref_exists(root, "refs/heads/" + src)
            if is_branch is None:
                continue
            if not is_branch:
                is_tag = _ref_exists(root, "refs/tags/" + src)
                if is_tag or is_tag is None:
                    continue  # a tag's name, or git didn't say
        sha = _commit_of(root, src)
        if not sha:
            continue
        name = dst or ("" if src == "HEAD" else src)
        name = name[len("refs/heads/"):] if name.startswith("refs/heads/") else name
        tracking = f"refs/remotes/{remote}/{name}" if remote and name and not name.startswith("refs/") else None
        targets.append((spec, sha, tracking))
    return targets


def _gh_pr_head(args: list[str]) -> tuple[bool, str | None, str | None]:
    """(gated, head branch, base branch) for `gh pr create|new <args>`: not gated for help or a dry run."""
    found: dict[str, str] = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-h", "--help", "--dry-run"):
            return False, None, None
        for key, short, long in (("head", "-H", "--head"), ("base", "-B", "--base")):
            if a in (short, long) and i + 1 < len(args):
                found[key] = args[i + 1]
                i += 1
            elif a.startswith(long + "="):
                found[key] = a.split("=", 1)[1]
            elif a.startswith(short) and len(a) > 2:
                found[key] = a[2:]
        i += 1
    head = found.get("head")
    if head and ":" in head:  # owner:branch
        head = head.split(":", 1)[1]
    return True, head or None, found.get("base") or None


def _pr_base(root: str) -> str | None:
    """git.pr_base from the project's .proofmark.toml (a branch name, not a command: trust doesn't matter); any
    trouble reading it is no answer."""
    try:
        spec = importlib.util.spec_from_file_location("proofmark_config_gate", CONFIG)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return str(mod.load(root).get("git.pr_base") or "").strip() or None
    except Exception:  # weakened: a broken file only loses the hint; the gate itself still refuses
        return None


def _base_refs(root: str, base: str | None) -> list[str]:
    """The branch a pull request goes into, as the refs that may be it: gh pr create's --base, else git.pr_base, else the
    default branch, which any remote's HEAD, main or master can be (one may be a fork behind, or a branch no longer
    used). On the remotes; one named that no remote has, or without a remote, here."""
    rc, out = _run_git(root, "for-each-ref", "--format=%(refname) %(symref)", "refs/remotes", "refs/heads")
    refs = {p[0]: p[-1] for p in map(str.split, out.splitlines()) if p} if rc == 0 else {}
    for names in ([base] if base and not _unexpanded(base) else [], [_pr_base(root)], ["HEAD", "main", "master"]):
        there = [to for r, to in refs.items() if r.startswith("refs/remotes/") and r.split("/", 3)[-1] in names]
        if there := there or [r for r in refs if r.startswith("refs/heads/") and r.split("/", 2)[2] in names]:
            return list(dict.fromkeys(there))
    return []


def _points(root: str, sha: str, refs: list[str]) -> list[tuple[str, list[str]]]:
    """Where `sha` leaves each of the refs: (ref, its merge bases). None for one that has `sha`, or shares nothing."""
    found = [(ref, _run_git(root, "merge-base", "--all", sha, ref)[1].split()) for ref in refs]
    return [(ref, at) for ref, at in found if at and sha not in at]


def _misses(root: str, base: str, points: list[tuple[str, list[str]]]) -> str | None:
    """The first branch point that isn't in `base`'s history (of a ref with several, one is enough), or None."""
    return next((at[0] for _, at in points
                 if all(_run_git(root, "merge-base", "--is-ancestor", x, base)[0] == 1 for x in at)), None)


def _branch_point(root: str, points: list[tuple[str, list[str]]]) -> str:
    """The branch point to verify from, in words: the latest of them."""
    for ref, at in points:
        if not _misses(root, at[0], points):
            return f"{at[0][:12]}, where it leaves {ref.split('/', 2)[2]}"
    return "where the branch leaves the default branch: `git merge-base <commit> origin/main`"


def _receipt(common_dir: str, sha: str) -> object:
    key = hashlib.sha256(os.path.normcase(common_dir).encode("utf-8")).hexdigest()[:16]
    try:
        return json.loads((receipts_dir() / key / f"{sha}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _receipt_problem(root: str, common_dir: str, sha: str) -> str | None:
    """Why `sha` has no usable receipt, or None when it has one (or git can't say whether its base is an ancestor)."""
    rec = _receipt(common_dir, sha)
    if not (isinstance(rec, dict) and rec.get("status") == "pass" and rec.get("head_sha") == sha
            and os.path.normcase(str(rec.get("repo_common_dir", ""))) == os.path.normcase(common_dir)):
        return "has no passing `verify` receipt"
    base = rec.get("base")
    if not isinstance(base, str) or not base or base == sha:
        return "has only a `verify` of an empty range (base = head), which proves nothing"
    # --is-ancestor: 0 yes, 1 no; anything else (an unknown base, a timeout) is git not answering.
    if _run_git(root, "merge-base", "--is-ancestor", base, sha)[0] == 1:
        return f"has a `verify` receipt whose base {base[:12]} isn't in its history"
    return None


def _unchecked_before(root: str, common_dir: str, sha: str, points: list[tuple[str, list[str]]],
                      only: list[str]) -> str | None:
    """Why the passes leading to `sha` (whose own receipt _receipt_problem accepted) leave part of its branch unchecked,
    or None: also when git doesn't answer.

    A receipt's base must have the branch point in its history: from an earlier or an unrelated one, what the base
    branch gained since isn't in the range, nor that the branch takes it away again. And the commits up to that base
    must be verified: by a receipt of their own, up to the next base, or by being on a remote, where a push this gate saw
    or someone else put them. `only`: the refs that count for that, for a pull request its base branch, since its own
    branch being there shows nothing; empty for any on a remote, or without one the default branch here. A commit without
    a parent counts too: no range can include it."""
    if not only:
        rc, out = _run_git(root, "for-each-ref", "--count=1", "--format=%(refname)", "refs/remotes")
        if rc != 0:
            return None
        only = ["--remotes"] if out.strip() else _base_refs(root, None)
        if not only:
            return None  # no branch to have left
    rc, out = _run_git(root, "rev-list", "--parents", sha, "--not", *only)
    if rc != 0:
        return None
    new = {ln.split()[0]: ln.split()[1:] for ln in out.splitlines()}
    seen = {sha}
    while True:
        base = _receipt(common_dir, sha)["base"]
        if missed := _misses(root, base, points):
            return (f"has a `verify` receipt from {base[:12]} on, which doesn't have {missed[:12]}, where the branch "
                    "leaves its base: what the base branch gained by then is in no range checked")
        if not new.get(base):
            return None
        if base in seen or _receipt_problem(root, common_dir, base):
            return f"has a `verify` receipt from {base[:12]} on, and the branch's commits up to there have none"
        seen.add(base)
        sha = base


def _check_push_gate(cwd: str, action: str, push_args: list[str] | None = None,
                     pr_head: str | None = None, pr_base: str | None = None) -> str | None:
    """In a repo with `.proofmark.toml`, require a clean tracked tree and a usable `verify` receipt for each commit
    sent. `push_args` (git push) or `pr_head` (gh pr) say which commits; neither: HEAD."""
    if not os.path.isdir(cwd):
        return None
    rc_top, out = _run_git(cwd, "rev-parse", "--show-toplevel", "--git-common-dir", "HEAD")
    lines = out.splitlines()
    if rc_top != 0 or len(lines) < 3:
        return None
    root = lines[0].strip()
    if not (Path(root) / ".proofmark.toml").is_file():
        return None
    raw_common = Path(lines[1].strip())
    common_dir = os.path.realpath(raw_common if raw_common.is_absolute() else Path(cwd) / raw_common)
    head_sha = lines[2].strip()

    if push_args is not None:
        targets = _push_targets(push_args, root)
    elif pr_head:
        # A branch only on the remote got there by a push, which this gate saw (or someone else made). One the gate
        # can't resolve is let through.
        sha = _commit_of(root, "refs/heads/" + pr_head) or _commit_of(root, pr_head) \
            or _commit_of(root, "refs/remotes/origin/" + pr_head)
        targets = [(f"--head {pr_head}", sha, None)] if sha and not _unexpanded(pr_head) else []
    else:
        targets = None
    if targets is None:
        # A pull request sends no commits, it asks for a merge: the remote having the branch doesn't excuse it.
        targets = [("HEAD", head_sha, "HEAD@{upstream}" if push_args is not None else None)]
    # A branch the remote already has at that commit sends nothing.
    targets = [x for x in targets if not (x[2] and _commit_of(root, x[2]) == x[1])]
    if not targets:
        return None

    # Uncommitted edits matter only when the commit sent is the one checked out.
    if any(sha == head_sha for _, sha, _ in targets):
        rc_st, st_out = _run_git(root, "status", "--porcelain", "--untracked-files=no")
        if rc_st == 0 and st_out.strip():
            return (f"proofmark push gate: refusing `{action}`: tracked files have uncommitted edits. A push sends "
                    "commits, and `verify` proves a commit: commit the edits (and run `verify` on the new commit) "
                    "or revert them, then try again." + GATE_TAIL)

    refs = _base_refs(root, pr_base)
    only = [r for r in refs if r.startswith("refs/remotes/")] if push_args is None and not _substituted(pr_base or "") else []
    for what, sha, _ in targets:
        points = _points(root, sha, refs)
        problem = _receipt_problem(root, common_dir, sha) or _unchecked_before(root, common_dir, sha, points, only)
        if problem:
            sent = "HEAD" if what == "HEAD" else f"`{what}`"
            return (f"proofmark push gate: refusing `{action}`: it sends commit {sha[:12]} ({sent}), which {problem}. "
                    f"Call proofmark's `verify` with head {sha[:12]} and base the branch point "
                    f"({_branch_point(root, points)}); kind \"other\" is enough for this gate, though the gates skill "
                    "asks for fix or feature where they apply. Run it last, on the final commit, before pushing or "
                    "opening a pull request: every new commit needs it again." + GATE_TAIL)
    return None


def _approves(cmd: str, seg: list[str]) -> bool:
    """Does this command run proofmark_config.py approve, itself or through an interpreter or a shell. It asks at a
    terminal, which an agent could fake (`script`); this is the plain refusal, not a lock."""
    if cmd in ("git", "gh", "echo", "printf", "cat", "less", "head", "tail", "ls", "wc", "grep", "rg", "sed", "awk", "diff"):
        return False
    # By its end: a Windows path without quotes has lost its backslashes here.
    script = next((i for i, x in enumerate(seg) if x.endswith(("proofmark_config.py", "proofmark_config"))), None)
    if script is not None and "approve" in (x.strip("$'\"") for x in seg[script + 1:]):
        return True
    # A command inside an argument: only for what runs one, since others' arguments are often prose about it.
    runs = cmd in ("sh", "bash", "zsh", "dash", "ksh", "script", "eval", "expect", "unbuffer", "tmux", "screen", "su",
                   "ssh", "xargs", "watch") or (
        re.match(r"(python|py$|pypy|perl|ruby|node)", cmd) and any(x in ("-c", "-e") for x in seg))
    return bool(runs) and re.search(r"proofmark_config(\.py)?\b.*\bapprove\b", " ".join(seg), re.S) is not None


def inspect_command(event: dict, off: set[str]) -> str | None:
    """Return a denial reason if the Bash tool call should be blocked, else None."""
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return None

    cur_cwd = str(event.get("cwd") or os.getcwd())
    outer: list[str] = []  # the folder outside each open subshell
    is_implementer = event.get("agent_type") in IMPLEMENTER_TYPES
    guard_agent = "agy-implementer" if event.get("agent_type") in AGY_IMPLEMENTER_TYPES else "sp-implementer"
    check_git_guard = is_implementer and "git_guard" not in off
    check_push = "push_gate" not in off

    for raw_seg in _split_segments(command):
        if raw_seg is _OPEN:
            outer.append(cur_cwd)
            continue
        if raw_seg is _CLOSE:
            if outer:
                cur_cwd = outer.pop()
            continue
        seg = _drop_redirections(_unwrap_command(raw_seg))
        if not seg:
            continue
        cmd = _cmd_name(seg[0])
        if _approves(cmd, seg):
            return ("proofmark: refusing `proofmark_config.py approve`: only the owner approves a settings change, in "
                    "their own terminal or in the dialog the `approve_settings` tool opens. Call that tool, or give "
                    "them the command.")
        if cmd in ("cd", "pushd"):
            target = next((a for a in seg[1:] if not a.startswith("-")), None)
            if target and target != "-" and not any(ch in target for ch in "$*?["):
                cur_cwd = os.path.normpath(os.path.join(cur_cwd, os.path.expanduser(target)))
            continue
        if cmd == "git":
            subcmd, subargs, eff_cwd = _parse_git(seg, cur_cwd)
            if not subcmd:
                continue
            if check_git_guard:
                reason = _check_implementer_git(subcmd, subargs, guard_agent, eff_cwd)
                if reason:
                    return reason
            if check_push and subcmd == "push":
                reason = _check_push_gate(eff_cwd, "git push", push_args=subargs)
                if reason:
                    return reason
        elif cmd == "gh" and check_push:
            rest = seg[1:]
            while rest and rest[0].startswith(("-R", "--repo")):  # gh's own -R owner/repo before the command
                rest = rest[2:] if rest[0] in ("-R", "--repo") else rest[1:]
            sub = [a for a in rest if a != "--"]
            if len(sub) >= 2 and sub[0] == "pr" and sub[1] in ("create", "new"):
                gated, head, base = _gh_pr_head(sub[2:])
                if gated:
                    reason = _check_push_gate(cur_cwd, "gh pr " + sub[1], pr_head=head, pr_base=base)
                    if reason:
                        return reason
    return None


def main() -> int:
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (ValueError, OSError):
        return 0
    if not isinstance(event, dict) or event.get("tool_name") != "Bash":
        return 0
    off = {x.strip() for x in os.environ.get("PROOFMARK_OFF", "").split(",") if x.strip()}
    try:
        reason = inspect_command(event, off)
    except Exception:  # weakened: fail open, unexpected hook error must never trap an agent
        return 0
    if reason:
        print(json.dumps(_deny(reason)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
