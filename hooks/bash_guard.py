"""PreToolUse hook for the Bash tool: enforces verify receipts before push/PR and sp-implementer git guardrails.

Claude Code runs it before every Bash call, with the call as JSON on stdin. It enforces two deterministic gates:

- Push / PR gate: in a repository containing `.proofmark.toml`, blocks `git push` (except `--dry-run` / `-n`) and
  `gh pr create` unless tracked files have no uncommitted edits and `$PROOFMARK_RECEIPTS_DIR` (default
  `~/.cache/proofmark/receipts/`) holds a passing `verify` receipt for the current `HEAD` commit and repository common
  dir. Opt out with `PROOFMARK_OFF=push_gate`.
- Implementer git guardrails: when `agent_type` is `proofmark:sp-implementer` (or `sp-implementer`), blocks branch
  switching (`git checkout <branch>`, `git switch`), `git worktree`, branch-moving `git branch` flags/args, and
  branch-moving `git reset`, while allowing file restoration (`git checkout -- <path>`, `git checkout HEAD -- <path>`,
  `git restore`) and read-only `git branch` / safe unstaging `git reset`. Opt out with `PROOFMARK_OFF=git_guard`.

Standard library only; fails open (exit 0, empty stdout) on bad input or unexpected errors so a hook fault never traps
an agent. Input is read as UTF-8 on every platform.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RECEIPTS_DIR_ENV = "PROOFMARK_RECEIPTS_DIR"
IMPLEMENTER_TYPES = frozenset({"proofmark:sp-implementer", "sp-implementer"})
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


def _split_segments(command: str) -> list[list[str]]:
    """Split a POSIX shell command string into simple command token lists, respecting quotes and escapes."""
    segments: list[list[str]] = []
    tokens: list[str] = []
    buf: list[str] = []
    in_word = False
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
        elif c in " \t\r":
            flush_word()
            i += 1
        elif c in ";\n&|()`":
            flush_segment()
            if c in ("&", "|") and i + 1 < n and command[i + 1] == c:
                i += 2
            else:
                i += 1
        elif c == "$" and i + 1 < n and command[i + 1] == "(":
            flush_segment()
            i += 2
        else:
            in_word = True
            buf.append(c)
            i += 1
    flush_segment()
    return segments


def _unwrap_command(tokens: list[str]) -> list[str]:
    """Strip leading redirections, env assignments, and common wrapper commands."""
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        # Skip redirection operators.
        if tok in (">", ">>", "<", "<<", "<<<", "2>", "2>>", "&>", "&>>", "1>", "1>>"):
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
    if subcmd == "switch":
        return ("proofmark git guard (sp-implementer): `git switch` is forbidden; stay on the branch you were given "
                "(set PROOFMARK_OFF=git_guard to opt out).")
    if subcmd == "worktree":
        return ("proofmark git guard (sp-implementer): `git worktree` is forbidden; stay in your assigned checkout "
                "(set PROOFMARK_OFF=git_guard to opt out).")
    if subcmd == "checkout":
        if "--" in args:
            sep = args.index("--")
            before, after = args[:sep], args[sep + 1:]
            if after and not any(a in _CHECKOUT_FORBIDDEN_FLAGS or a.startswith(("--orphan=", "--track="))
                                 for a in before):
                positional = [a for a in before if not a.startswith("-")]
                if not positional or positional == ["HEAD"]:
                    return None
        return ("proofmark git guard (sp-implementer): branch-switching `git checkout` is forbidden; stay on your "
                "branch (restoring files with `git checkout -- <path>` or `git restore <path>` is allowed; set "
                "PROOFMARK_OFF=git_guard to opt out).")
    if subcmd == "branch":
        list_mode = False
        positional: list[str] = []
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--":
                positional.extend(args[i + 1:])
                break
            if any(a == flag or a.startswith(flag + "=") for flag in _BRANCH_MUTATING_LONG):
                return ("proofmark git guard (sp-implementer): moving or modifying branches with `git branch` is "
                        "forbidden; only read-only checks like `git branch --show-current` are allowed (set "
                        "PROOFMARK_OFF=git_guard to opt out).")
            if a.startswith("-") and not a.startswith("--"):
                shorts = set(a[1:])
                if shorts & _BRANCH_MUTATING_SHORT:
                    return ("proofmark git guard (sp-implementer): moving or modifying branches with `git branch` is "
                            "forbidden; only read-only checks like `git branch --show-current` are allowed (set "
                            "PROOFMARK_OFF=git_guard to opt out).")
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
            return ("proofmark git guard (sp-implementer): creating or moving a branch with `git branch` is "
                    "forbidden; stay on your assigned branch (set PROOFMARK_OFF=git_guard to opt out).")
        return None
    if subcmd == "reset":
        sep = args.index("--") if "--" in args else len(args)
        before = args[:sep]
        if any(a in _RESET_FORBIDDEN_FLAGS for a in before):
            return ("proofmark git guard (sp-implementer): `git reset` with --hard/--merge/--keep is forbidden "
                    "(set PROOFMARK_OFF=git_guard to opt out).")
        if "--soft" in before:
            return ("proofmark git guard (sp-implementer): moving HEAD with `git reset --soft` is forbidden "
                    "(set PROOFMARK_OFF=git_guard to opt out).")
        positional = [a for a in before if not a.startswith("-")]
        if positional and positional != ["HEAD"]:
            return ("proofmark git guard (sp-implementer): `git reset` onto another commit or branch is forbidden; "
                    "unstaging with `git reset [HEAD] [-- <path>]` is allowed (set PROOFMARK_OFF=git_guard to opt "
                    "out).")
        return None
    return None


def _run_git(cwd: str, *args: str) -> tuple[int, str]:
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10, stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return r.returncode, r.stdout


def _check_push_gate(cwd: str, action: str) -> str | None:
    """In a repo with `.proofmark.toml`, require a clean tracked tree and a passing `verify` receipt for HEAD."""
    if not os.path.isdir(cwd):
        return None
    rc_top, top_out = _run_git(cwd, "rev-parse", "--show-toplevel")
    if rc_top != 0 or not top_out.strip():
        return None
    root = Path(top_out.strip())
    if not (root / ".proofmark.toml").is_file():
        return None

    rc_st, st_out = _run_git(str(root), "status", "--porcelain", "--untracked-files=no")
    if rc_st == 0 and st_out.strip():
        return (f"proofmark push gate: refusing `{action}` because tracked files have uncommitted edits after "
                "verification. Commit or revert them and re-run proofmark's `verify` tool first (or set "
                "PROOFMARK_OFF=push_gate to opt out).")

    rc_head, head_out = _run_git(str(root), "rev-parse", "HEAD")
    rc_common, common_out = _run_git(str(root), "rev-parse", "--git-common-dir")
    if rc_head != 0 or rc_common != 0:
        return None
    head_sha = head_out.strip()
    raw_common = Path(common_out.strip())
    common_dir = os.path.realpath(raw_common if raw_common.is_absolute() else root / raw_common)
    key = hashlib.sha256(os.path.normcase(common_dir).encode("utf-8")).hexdigest()[:16]
    rec_file = receipts_dir() / key / f"{head_sha}.json"

    valid = False
    if rec_file.is_file():
        try:
            rec = json.loads(rec_file.read_text(encoding="utf-8"))
            valid = (
                isinstance(rec, dict)
                and rec.get("status") == "pass"
                and rec.get("head_sha") == head_sha
                and os.path.normcase(str(rec.get("repo_common_dir", ""))) == os.path.normcase(common_dir)
            )
        except (OSError, ValueError):
            valid = False
    if not valid:
        return (f"proofmark push gate: refusing `{action}` because HEAD {head_sha[:9]} has no passing `verify` "
                "receipt for this repository. Run proofmark's `verify` tool first (or set PROOFMARK_OFF=push_gate "
                "to opt out).")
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
    is_implementer = event.get("agent_type") in IMPLEMENTER_TYPES
    check_git_guard = is_implementer and "git_guard" not in off
    check_push = "push_gate" not in off

    for raw_seg in _split_segments(command):
        seg = _unwrap_command(raw_seg)
        if not seg:
            continue
        cmd = _cmd_name(seg[0])
        if cmd == "cd":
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
                if not any(a in ("-n", "--dry-run", "-h", "--help") for a in subargs):
                    reason = _check_push_gate(eff_cwd, "git push")
                    if reason:
                        return reason
        elif cmd == "gh" and check_push:
            sub = [a for a in seg[1:] if a != "--"]
            if len(sub) >= 2 and sub[0] == "pr" and sub[1] == "create":
                if not any(a in ("-h", "--help") for a in sub[2:]):
                    reason = _check_push_gate(cur_cwd, "gh pr create")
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
