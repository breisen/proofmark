"""PreToolUse hook for the Bash tool: the push / pull request gate on verify receipts, and sp-implementer's git guard.

Claude Code runs it before every Bash call, with the call as JSON on stdin. It enforces two deterministic gates:

- Push / PR gate: in a repository containing `.proofmark.toml`, `git push` and `gh pr create` (or `gh pr new`) need a
  passing `verify` receipt in `$PROOFMARK_RECEIPTS_DIR` (default `~/.cache/proofmark/receipts/`) for each commit they
  send: each refspec's source commit, or HEAD when none is named (`gh pr`: its `--head` branch, else HEAD). The receipt
  must name this repository, and a base that is an ancestor of that commit and not the commit itself. Tracked files must
  have no uncommitted edits. Not gated: tag pushes, deletes, dry runs, help. The owner can turn it off with
  `PROOFMARK_OFF=push_gate` in Claude Code's environment.
- Implementer git guard: when `agent_type` is `proofmark:sp-implementer` (or `sp-implementer`), refuses switching
  branches (`git checkout <branch>`, `git switch`), `git worktree` other than `list`, branch-moving `git branch`, `git
  reset` onto another commit, `git update-ref` of a branch or HEAD, and `git symbolic-ref` writing HEAD; file restores
  (`git checkout [<rev>] -- <path>`, `git restore`) and read-only checks pass. `PROOFMARK_OFF=git_guard` turns it off.

The command string is parsed, never run: heredoc bodies are skipped, and a `cd` inside a subshell doesn't move the later
commands. Git is run read-only (`--no-optional-locks`), each call with a 2-second timeout. Standard library only;
fails open (exit 0, empty stdout) on bad input or unexpected errors so a hook fault never traps an agent. Input is
read as UTF-8 on every platform.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

RECEIPTS_DIR_ENV = "PROOFMARK_RECEIPTS_DIR"
IMPLEMENTER_TYPES = frozenset({"proofmark:sp-implementer", "sp-implementer"})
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


def _split_segments(command: str) -> list[list[str]]:
    """Split a POSIX shell command string into simple command token lists, respecting quotes and escapes. Heredoc
    bodies are skipped; `_OPEN` and `_CLOSE` mark where a subshell starts and ends."""
    segments: list[list[str]] = []
    tokens: list[str] = []
    buf: list[str] = []
    in_word = False
    in_backquote = False
    heredocs: list[tuple[str, bool]] = []  # (delimiter, strip leading tabs) still to skip after this line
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
            word, i = _heredoc_word(command, i)
            if word:
                heredocs.append((word, strip))
        elif c in " \t\r":
            flush_word()
            i += 1
        elif c == "\n":
            flush_segment()
            i += 1
            for word, strip in heredocs:  # each body runs to a line that is its delimiter alone
                while i < n:
                    j = command.find("\n", i)
                    j = n if j < 0 else j
                    line = command[i:j].rstrip("\r")
                    i = j + 1
                    if (line.lstrip("\t") if strip else line) == word:
                        break
            heredocs.clear()
        elif c in ";&|":
            flush_segment()
            if i + 1 < n and command[i + 1] == c:
                i += 2
            else:
                i += 1
        elif c == "(" or (c == "$" and i + 1 < n and command[i + 1] == "("):
            flush_segment()
            segments.append(_OPEN)
            i += 1 if c == "(" else 2
        elif c == ")":
            flush_segment()
            segments.append(_CLOSE)
            i += 1
        elif c == "`":
            flush_segment()
            segments.append(_CLOSE if in_backquote else _OPEN)
            in_backquote = not in_backquote
            i += 1
        else:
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


def _check_implementer_git(subcmd: str, args: list[str]) -> str | None:
    """Return a denial reason if `git <subcmd> <args>` violates sp-implementer's branch guardrails, else None."""
    pre = "proofmark git guard (sp-implementer): "
    if subcmd == "switch":
        return pre + "`git switch` is forbidden; stay on the branch you were given." + GUARD_TAIL
    if subcmd == "worktree":
        if args[:1] == ["list"]:
            return None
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
        if "--stdin" in args or any(a == "HEAD" or a.startswith("refs/heads/") for a in args):
            return pre + "moving a branch or HEAD with `git update-ref` is forbidden." + GUARD_TAIL
        return None
    if subcmd == "symbolic-ref":
        positional = [a for a in args if not a.startswith("-")]
        if any(a in ("-d", "--delete") for a in args) or len(positional) >= 2:
            return pre + "pointing HEAD elsewhere with `git symbolic-ref` is forbidden (reading it is allowed)." \
                + GUARD_TAIL
        return None
    return None


def _run_git(cwd: str, *args: str) -> tuple[int, str]:
    """Run a read-only git command; (1, "") when it fails, times out, or the hook's time is up."""
    left = DEADLINE - (time.monotonic() - _started)
    if left <= 0:
        return 1, ""
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        r = subprocess.run(["git", "--no-optional-locks", *args], cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=min(GIT_TIMEOUT, left),
                           stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return r.returncode, r.stdout


def _commit_of(root: str, rev: str) -> str | None:
    if rev.startswith("-"):
        return None
    rc, out = _run_git(root, "rev-parse", "--verify", "-q", rev + "^{commit}")
    return out.strip() if rc == 0 and out.strip() else None


def _ref_exists(root: str, ref: str) -> bool:
    return _run_git(root, "show-ref", "--verify", "-q", ref)[0] == 0


def _push_targets(args: list[str], root: str) -> list[tuple[str, str | None]] | None:
    """The commits `git push <args>` sends, as (what, sha). [] when nothing is gated (a dry run, help, tags only, a
    delete), None for the default push (HEAD). A source that isn't a commit here comes with sha None."""
    dry = delete = tags = every_branch = have_repo_opt = False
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
                have_repo_opt = have_repo_opt or name == "--repo"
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
    if every_branch or any("*" in r for r in refspecs):
        _, out = _run_git(root, "for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads")
        return [(f"branch {ln.split(' ', 1)[1]}", ln.split(" ", 1)[0]) for ln in out.splitlines() if " " in ln]
    if not refspecs:
        return [] if tags else None
    targets: list[tuple[str, str]] = []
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
        src, _, dst = spec.partition(":")
        if not src:  # `:branch` deletes it
            continue
        if src.startswith("refs/tags/") or dst.startswith("refs/tags/"):
            continue
        if not src.startswith("refs/") and src != "HEAD" and not _ref_exists(root, "refs/heads/" + src) \
                and _ref_exists(root, "refs/tags/" + src):
            continue  # a tag's name
        targets.append((spec, _commit_of(root, src)))
    return targets


def _gh_pr_head(args: list[str]) -> tuple[bool, str | None]:
    """(gated, head branch) for `gh pr create|new <args>`: not gated for help or a dry run."""
    head = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-h", "--help", "--dry-run"):
            return False, None
        if a in ("-H", "--head") and i + 1 < len(args):
            head = args[i + 1]
            i += 2
            continue
        if a.startswith("--head="):
            head = a.split("=", 1)[1]
        elif a.startswith("-H") and len(a) > 2:
            head = a[2:]
        i += 1
    if head and ":" in head:  # owner:branch
        head = head.split(":", 1)[1]
    return True, head or None


def _branch_point(root: str, sha: str) -> str:
    _, upstream = _run_git(root, "rev-parse", "--abbrev-ref", "origin/HEAD")
    for ref in [upstream.strip()] + ["origin/main", "origin/master", "main", "master"]:
        if not ref or ref == "origin/HEAD":
            continue
        rc, mb = _run_git(root, "merge-base", sha, ref)
        if rc == 0 and mb.strip() and mb.strip() != sha:
            return f"{mb.strip()[:12]}, where it leaves {ref}"
    return "where the branch leaves the default branch: `git merge-base <commit> origin/main`"


def _receipt_problem(root: str, common_dir: str, sha: str) -> str | None:
    """Why `sha` has no usable receipt, or None when it has one."""
    key = hashlib.sha256(os.path.normcase(common_dir).encode("utf-8")).hexdigest()[:16]
    rec_file = receipts_dir() / key / f"{sha}.json"
    try:
        rec = json.loads(rec_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "has no passing `verify` receipt"
    if not (isinstance(rec, dict) and rec.get("status") == "pass" and rec.get("head_sha") == sha
            and os.path.normcase(str(rec.get("repo_common_dir", ""))) == os.path.normcase(common_dir)):
        return "has no passing `verify` receipt"
    base = rec.get("base")
    if not isinstance(base, str) or not base or base == sha:
        return "has only a `verify` of an empty range (base = head), which proves nothing"
    if _run_git(root, "merge-base", "--is-ancestor", base, sha)[0] != 0:
        return f"has a `verify` receipt whose base {base[:12]} isn't in its history"
    return None


def _check_push_gate(cwd: str, action: str, push_args: list[str] | None = None,
                     pr_head: str | None = None) -> str | None:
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
        # A branch only on the remote got there by a push, which this gate saw (or someone else made).
        sha = _commit_of(root, "refs/heads/" + pr_head) or _commit_of(root, pr_head) \
            or _commit_of(root, "refs/remotes/origin/" + pr_head)
        targets = [(f"--head {pr_head}", sha)] if sha else []
    else:
        targets = None
    if targets is None:
        targets = [("HEAD", head_sha)]
    if not targets:
        return None

    rc_st, st_out = _run_git(root, "status", "--porcelain", "--untracked-files=no")
    if rc_st == 0 and st_out.strip():
        return (f"proofmark push gate: refusing `{action}`: tracked files have uncommitted edits. A push sends "
                "commits, and `verify` proves a commit: commit the edits (and run `verify` on the new commit) or "
                "revert them, then try again." + GATE_TAIL)

    for what, sha in targets:
        if sha is None:
            return (f"proofmark push gate: refusing `{action}`: `{what}` isn't a commit in this repository, so the "
                    "gate can't tell what it sends. Push a local branch or commit by name." + GATE_TAIL)
        problem = _receipt_problem(root, common_dir, sha)
        if problem:
            sent = "HEAD" if what == "HEAD" else f"`{what}`"
            return (f"proofmark push gate: refusing `{action}`: it sends commit {sha[:12]} ({sent}), which {problem}. "
                    f"Call proofmark's `verify` with head {sha[:12]} and base the branch point "
                    f"({_branch_point(root, sha)}); kind \"other\" is enough for this gate, though the gates skill "
                    "asks for fix or feature where they apply. Run it last, on the final commit, before pushing or "
                    "opening a pull request: every new commit needs it again." + GATE_TAIL)
    return None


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
        seg = _unwrap_command(raw_seg)
        if not seg:
            continue
        cmd = _cmd_name(seg[0])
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
                reason = _check_implementer_git(subcmd, subargs)
                if reason:
                    return reason
            if check_push and subcmd == "push":
                reason = _check_push_gate(eff_cwd, "git push", push_args=subargs)
                if reason:
                    return reason
        elif cmd == "gh" and check_push:
            rest = seg[1:]
            while rest and rest[0] in ("-R", "--repo"):  # gh's own -R owner/repo before the command
                rest = rest[2:]
            sub = [a for a in rest if a != "--"]
            if len(sub) >= 2 and sub[0] == "pr" and sub[1] in ("create", "new"):
                gated, head = _gh_pr_head(sub[2:])
                if gated:
                    reason = _check_push_gate(cur_cwd, "gh pr " + sub[1], pr_head=head)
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
