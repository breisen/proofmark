#!/usr/bin/env python3
"""Stdlib-only Python AST checks and structural GitHub Actions CI-YAML diff for check-weakened.

Invoked by `skills/gates/scripts/check-weakened` with Python 3.11+ (`python -I`), so checkout modules can never
shadow stdlib imports and zero external packages are required.

Usage:
  check_weakened_ast.py ast <scripts_dir> <base> <head>
  check_weakened_ast.py ci  <scripts_dir> <base> <head>
"""
from __future__ import annotations

import ast
import operator
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------------------------------------- git helpers

_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_EXCUSE_RE = re.compile(r"weakened:\s*\S")
_WORKFLOW_RE = re.compile(r"^\.github/workflows/.*\.ya?ml$", re.I)


def _git(*args: str) -> tuple[int, str]:
    r = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return r.returncode, r.stdout


def _git_show(rev: str, path: str) -> str | None:
    r = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True)
    if r.returncode != 0:
        return None
    return r.stdout.decode("utf-8", "replace")


def _diff_name(raw: str, prefix: str) -> str | None:
    if raw.endswith("\t"):
        raw = raw[:-1]
    if raw == "/dev/null":
        return None
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        out, i, s = bytearray(), 0, raw[1:-1]
        while i < len(s):
            if s[i] == "\\" and i + 1 < len(s):
                if s[i + 1] in _C_ESCAPES:
                    out.append(_C_ESCAPES[s[i + 1]])
                    i += 2
                    continue
                if s[i + 1:i + 4].isdigit():
                    out.append(int(s[i + 1:i + 4], 8) & 0xFF)
                    i += 4
                    continue
            out += s[i].encode("utf-8")
            i += 1
        raw = out.decode("utf-8", "replace")
    return raw[len(prefix):] if raw.startswith(prefix) else raw


def _changed_files(base: str, head: str, filt: str = "ACMR") -> list[str]:
    rc_code, out = _git("diff", "--name-only", "-z", f"--diff-filter={filt}", base, head)
    if rc_code != 0:
        return []
    return [p for p in out.split("\0") if p]


def _added_line_numbers(base: str, head: str, paths: list[str]) -> dict[str, set[int]]:
    """Map each path in `paths` to the set of 1-indexed line numbers added/modified in `head`."""
    if not paths:
        return {}
    rc_code, diff = _git(
        "--literal-pathspecs", "diff", "-U0", "--no-color", "--no-ext-diff",
        "--src-prefix=a/", "--dst-prefix=b/", base, head, "--", *paths,
    )
    if rc_code != 0:
        return {}
    added: dict[str, set[int]] = {}
    name: str | None = None
    lineno = 0
    in_hunk = False
    for raw in diff.split("\n"):
        line = raw[:-1] if raw.endswith("\r") else raw
        if line.startswith("diff --git "):
            name, in_hunk = None, False
        elif not in_hunk:
            if line.startswith("+++ "):
                name = _diff_name(line[4:], "b/")
                if name is not None:
                    added.setdefault(name, set())
            elif line.startswith("@@") and name is not None:
                m = re.search(r"\+(\d+)(?:,(\d+))?", line)
                if m:
                    lineno = int(m.group(1))
                    in_hunk = True
        else:
            if line.startswith("+"):
                if name is not None:
                    added.setdefault(name, set()).add(lineno)
                lineno += 1
            elif line.startswith("-"):
                pass
            elif line.startswith(" "):
                lineno += 1
            elif line.startswith("@@"):
                m = re.search(r"\+(\d+)(?:,(\d+))?", line)
                if m:
                    lineno = int(m.group(1))
    return added


# ------------------------------------------------------------------------------------------------- path classification

def _glob_rx(glob: str) -> re.Pattern:
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(f"^{out}$")


def _in_paths(p: str, entries: list[str]) -> bool:
    for e in entries:
        if e.startswith("./"):
            e = e[2:]
        if not e.strip("/"):
            continue
        if not any(c in e for c in "*?["):
            e = e.rstrip("/")
            if p == e or p.startswith(e + "/"):
                return True
        elif _glob_rx(e).match(p) or ("/" not in e and _glob_rx(e).match(p.rsplit("/", 1)[-1])):
            return True
    return False


def _is_test(cfg: Any, p: str) -> bool:
    rx = cfg.regex("tests.files")
    return _in_paths(p, cfg.get("tests.dirs")) or bool(rx and rx.search(p))


def _is_doc(cfg: Any, p: str) -> bool:
    return _in_paths(p, cfg.get("docs.paths"))


def _is_code(cfg: Any, rc_filename: str, p: str) -> bool:
    if p == rc_filename:
        return False
    paths = cfg.get("code.paths")
    if paths:
        return _in_paths(p, paths)
    return not (_is_test(cfg, p) or _is_doc(cfg, p))


# ---------------------------------------------------------------------------------------------------- Python AST pass

_CMP_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}


def _is_pure(node: ast.AST) -> bool:
    if isinstance(node, (ast.Constant, ast.Name)):
        return True
    if isinstance(node, ast.Attribute):
        return _is_pure(node.value)
    if isinstance(node, ast.Subscript):
        return _is_pure(node.value) and _is_pure(node.slice)
    if isinstance(node, ast.Slice):
        return all(x is None or _is_pure(x) for x in (node.lower, node.upper, node.step))
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_pure(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all((k is None or _is_pure(k)) and _is_pure(v) for k, v in zip(node.keys, node.values))
    if isinstance(node, ast.UnaryOp):
        return _is_pure(node.operand)
    if isinstance(node, ast.BinOp):
        return _is_pure(node.left) and _is_pure(node.right)
    return False


def _overlaps(node: ast.AST, added: set[int]) -> bool:
    start = getattr(node, "lineno", None)
    if start is None:
        return False
    end = getattr(node, "end_lineno", start) or start
    return any(ln in added for ln in range(start, end + 1))


def _node_line_with_excuse(src_lines: list[str], start: int, end: int | None = None) -> str:
    end = end or start
    first = src_lines[start - 1].rstrip("\r").strip() if 1 <= start <= len(src_lines) else ""
    if _EXCUSE_RE.search(first):
        return first
    for ln in range(start + 1, min(end, len(src_lines)) + 1):
        txt = src_lines[ln - 1].rstrip("\r").strip()
        if _EXCUSE_RE.search(txt):
            return f"{first}  {txt}"
    return first


def _attr_chain(node: ast.AST) -> str | None:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _collect_imports(tree: ast.AST) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                aliases[local] = alias.name if alias.asname else alias.name.split(".", 1)[0]
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                aliases[local] = f"{mod}.{alias.name}" if mod else alias.name
    return aliases


def _resolve_expr_to_dotted(node: ast.AST, aliases: dict[str, str]) -> str | None:
    chain = _attr_chain(node)
    if not chain:
        return None
    parts = chain.split(".")
    head = aliases.get(parts[0])
    if head:
        return ".".join([head, *parts[1:]])
    return chain


def _module_candidates(py_paths: list[str]) -> dict[str, str]:
    """Map dotted module names to repo-relative `.py` paths for modified non-test modules."""
    out: dict[str, str] = {}
    for p in py_paths:
        if not p.endswith(".py"):
            continue
        stem = p[:-3]
        parts = stem.split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if not parts:
            continue
        full = ".".join(parts)
        out[full] = p
        if len(parts) > 1 and parts[0] in ("src", "lib"):
            out[".".join(parts[1:])] = p
    return out


def _matches_modified_module(target: str, mod_map: dict[str, str]) -> str | None:
    parts = [x for x in target.split(".") if x]
    for i in range(len(parts), 0, -1):
        cand = ".".join(parts[:i])
        if cand in mod_map:
            return mod_map[cand]
    return None


def _is_broad_type(node: ast.AST | None) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Name):
        return node.id in ("Exception", "BaseException")
    if isinstance(node, ast.Attribute):
        return node.attr in ("Exception", "BaseException")
    if isinstance(node, ast.Tuple):
        return any(_is_broad_type(e) for e in node.elts)
    return False


def _is_swallowed_body(body: list[ast.stmt]) -> bool:
    if not body:
        return False
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            if stmt.value.value is Ellipsis or isinstance(stmt.value.value, str):
                continue
        return False
    return True


def _walk_fn_scope(stmts: list[ast.stmt]):
    """Yield AST nodes belonging directly to a function body, skipping nested def/class/lambda scopes."""
    stack: list[ast.AST] = [s for s in reversed(stmts)
                            if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda))]
    while stack:
        node = stack.pop()
        yield node
        for child in reversed(list(ast.iter_child_nodes(node))):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            stack.append(child)


def _is_assertion_node(node: ast.AST) -> bool:
    if isinstance(node, ast.Assert):
        return True
    if isinstance(node, ast.Call):
        name = _attr_chain(node.func) or ""
        tail = name.rsplit(".", 1)[-1]
        if tail.startswith("assert") or tail in ("fail", "raises"):
            return True
    return False


def check_python_ast(cfg: Any, rc_filename: str, base: str, head: str) -> list[str]:
    changed = _changed_files(base, head, "ACMR")
    py_files = [p for p in changed if p.endswith(".py") and p != rc_filename]
    if not py_files:
        return []
    added_map = _added_line_numbers(base, head, py_files)
    non_test_py = [p for p in py_files if not _is_test(cfg, p)]
    mod_map = _module_candidates(non_test_py)
    broad_re_str = cfg.get("code.broad_catch_pattern") or ""
    broad_rx = re.compile(broad_re_str) if broad_re_str else None
    hits: list[str] = []

    for path in py_files:
        added = added_map.get(path)
        if not added:
            continue
        src = _git_show(head, path)
        if src is None:
            continue
        try:
            tree = ast.parse(src, filename=path)
        except SyntaxError:
            continue
        src_lines = src.split("\n")
        is_test_file = _is_test(cfg, path)
        is_code_file = _is_code(cfg, rc_filename, path)
        aliases = _collect_imports(tree) if is_test_file else {}

        if is_test_file:
            # 1. Tautological assertions.
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert) and _overlaps(node, added):
                    expr = node.test
                    reason = None
                    if isinstance(expr, ast.Constant) and bool(expr.value):
                        reason = f"tautological assertion (`assert {expr.value!r}`)"
                    elif isinstance(expr, ast.Compare) and len(expr.ops) == 1:
                        op = expr.ops[0]
                        left, right = expr.left, expr.comparators[0]
                        if isinstance(op, (ast.Eq, ast.Is, ast.LtE, ast.GtE)) and _is_pure(left) and (
                                ast.dump(left) == ast.dump(right)):
                            reason = "tautological assertion (identical operands)"
                        elif isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
                            fn = _CMP_OPS.get(type(op))
                            if fn is not None:
                                try:
                                    if fn(left.value, right.value) is True:
                                        reason = "tautological assertion (constant comparison)"
                                except TypeError:
                                    pass
                    if reason:
                        line = _node_line_with_excuse(src_lines, node.lineno, node.end_lineno)
                        hits.append(f"{path}:{node.lineno}: {reason} | {line}")

                elif isinstance(node, ast.Call) and _overlaps(node, added):
                    chain = _attr_chain(node.func) or ""
                    tail = chain.rsplit(".", 1)[-1]
                    reason = None
                    if tail in ("assertEqual", "assertIs") and len(node.args) >= 2:
                        if _is_pure(node.args[0]) and ast.dump(node.args[0]) == ast.dump(node.args[1]):
                            reason = f"tautological assertion ({tail} with identical operands)"
                    elif tail == "assertTrue" and len(node.args) >= 1:
                        if isinstance(node.args[0], ast.Constant) and bool(node.args[0].value):
                            reason = f"tautological assertion (assertTrue({node.args[0].value!r}))"
                    elif tail == "assertFalse" and len(node.args) >= 1:
                        if isinstance(node.args[0], ast.Constant) and not bool(node.args[0].value):
                            reason = f"tautological assertion (assertFalse({node.args[0].value!r}))"
                    if reason:
                        line = _node_line_with_excuse(src_lines, node.lineno, node.end_lineno)
                        hits.append(f"{path}:{node.lineno}: {reason} | {line}")

            # 2. Early return inside test_* functions short-circuiting assertions.
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                    returns: list[ast.Return] = []
                    assert_lines: list[int] = []
                    for sub in _walk_fn_scope(node.body):
                        if isinstance(sub, ast.Return):
                            returns.append(sub)
                        elif _is_assertion_node(sub) and getattr(sub, "lineno", None):
                            assert_lines.append(sub.lineno)
                    if not assert_lines:
                        continue
                    last_assert = max(assert_lines)
                    for ret in returns:
                        if ret.lineno in added and ret.lineno < last_assert:
                            line = _node_line_with_excuse(src_lines, ret.lineno, ret.end_lineno)
                            hits.append(f"{path}:{ret.lineno}: early return in `{node.name}` short-circuits assertions | {line}")

            # 3. Newly added patch / monkeypatch.setattr targeting a non-test module modified in the diff.
            if mod_map:
                for node in ast.walk(tree):
                    if not (isinstance(node, ast.Call) and _overlaps(node, added)):
                        continue
                    chain = _attr_chain(node.func) or ""
                    resolved = _resolve_expr_to_dotted(node.func, aliases) or chain
                    target_mod_path = None
                    kind = None
                    if resolved in ("unittest.mock.patch", "mock.patch", "patch") or chain in ("patch", "mock.patch", "unittest.mock.patch"):
                        arg0 = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "target"), None)
                        if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                            target_mod_path = _matches_modified_module(arg0.value, mod_map)
                            kind = f"patch({arg0.value!r})"
                    elif resolved in ("unittest.mock.patch.object", "mock.patch.object", "patch.object") or chain.endswith("patch.object"):
                        arg0 = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "target"), None)
                        if arg0 is not None:
                            dotted = _resolve_expr_to_dotted(arg0, aliases)
                            if dotted:
                                target_mod_path = _matches_modified_module(dotted, mod_map)
                                kind = f"patch.object({dotted})"
                    elif chain == "monkeypatch.setattr" or chain.endswith(".monkeypatch.setattr"):
                        arg0 = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "target"), None)
                        if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                            target_mod_path = _matches_modified_module(arg0.value, mod_map)
                            kind = f"monkeypatch.setattr({arg0.value!r})"
                        elif arg0 is not None:
                            dotted = _resolve_expr_to_dotted(arg0, aliases)
                            if dotted:
                                target_mod_path = _matches_modified_module(dotted, mod_map)
                                kind = f"monkeypatch.setattr({dotted})"
                    if target_mod_path:
                        line = _node_line_with_excuse(src_lines, node.lineno, node.end_lineno)
                        hits.append(f"{path}:{node.lineno}: {kind} mocks modified module `{target_mod_path}` | {line}")

        # 4. Broad/swallowed exception handlers (`except: pass`, `except Exception: pass`/`...`).
        if is_test_file or (is_code_file and broad_rx is not None):
            for node in ast.walk(tree):
                if not isinstance(node, ast.ExceptHandler):
                    continue
                if not _overlaps(node, added):
                    continue
                if not (_is_broad_type(node.type) and _is_swallowed_body(node.body)):
                    continue
                # Avoid duplicating single-line hits already reported by the regex Broad excepts pass in source files.
                header_line = src_lines[node.lineno - 1].rstrip("\r") if 1 <= node.lineno <= len(src_lines) else ""
                if is_code_file and broad_rx is not None and node.lineno in added and broad_rx.search(header_line):
                    continue
                line = _node_line_with_excuse(src_lines, node.lineno, node.end_lineno)
                hits.append(f"{path}:{node.lineno}: broad exception swallowed | {line}")

    return hits


# -------------------------------------------------------------------------------------- Structural GitHub Actions YAML

@dataclass
class YamlNode:
    value: Any
    lineno: int
    raw_lines: list[tuple[str, int]] = field(default_factory=list)


def _strip_comment_and_unquote(s: str) -> str:
    s = s.strip()
    if not s:
        return ""
    if s[0] == "'":
        # Single-quoted YAML scalar: '' escapes a single quote.
        out = []
        i = 1
        while i < len(s):
            if s[i] == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                break
            out.append(s[i])
            i += 1
        return "".join(out)
    if s[0] == '"':
        out = []
        i = 1
        while i < len(s):
            if s[i] == "\\" and i + 1 < len(s):
                esc = s[i + 1]
                out.append({"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}.get(esc, esc))
                i += 2
                continue
            if s[i] == '"':
                break
            out.append(s[i])
            i += 1
        return "".join(out)
    # Plain scalar: strip inline `# comment` only when preceded by whitespace.
    for i, ch in enumerate(s):
        if ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s


def _split_kv(text: str) -> tuple[str, str] | None:
    """Split a YAML mapping entry `key: value` outside quotes, returning (key, rest) or None."""
    i, n = 0, len(text)
    in_sq = in_dq = False
    while i < n:
        ch = text[i]
        if in_sq:
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
        elif in_dq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
        else:
            if ch == "'":
                in_sq = True
            elif ch == '"':
                in_dq = True
            elif ch == "#" and (i == 0 or text[i - 1] in " \t"):
                return None
            elif ch == ":" and (i + 1 == n or text[i + 1] in " \t"):
                key = _strip_comment_and_unquote(text[:i])
                rest = text[i + 1:].strip()
                return key, rest
        i += 1
    return None


def _parse_flow_items(text: str) -> list[str]:
    """Split top-level comma-separated items inside `[...]` or `{...}`."""
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    in_sq = in_dq = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if in_sq:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    buf.append(text[i + 1])
                    i += 2
                    continue
                in_sq = False
        elif in_dq:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_dq = False
        else:
            if ch == "'":
                in_sq = True
                buf.append(ch)
            elif ch == '"':
                in_dq = True
                buf.append(ch)
            elif ch in "[{":
                depth += 1
                buf.append(ch)
            elif ch in "]}":
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "," and depth == 0:
                items.append("".join(buf).strip())
                buf.clear()
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _parse_inline_scalar(rest: str, lineno: int) -> YamlNode:
    s = rest.strip()
    if not s or s.startswith("#"):
        return YamlNode(None, lineno)
    if s.startswith("["):
        end = s.rfind("]")
        inner = s[1:end] if end > 0 else s[1:]
        return YamlNode([_parse_inline_scalar(it, lineno) for it in _parse_flow_items(inner)], lineno)
    if s.startswith("{"):
        end = s.rfind("}")
        inner = s[1:end] if end > 0 else s[1:]
        mapping: dict[str, YamlNode] = {}
        for it in _parse_flow_items(inner):
            kv = _split_kv(it)
            if kv:
                mapping[kv[0]] = _parse_inline_scalar(kv[1], lineno)
        return YamlNode(mapping, lineno)
    raw = _strip_comment_and_unquote(s)
    if not (s.startswith("'") or s.startswith('"')):
        low = raw.lower()
        if low == "true":
            return YamlNode(True, lineno)
        if low == "false":
            return YamlNode(False, lineno)
        if low in ("null", "~"):
            return YamlNode(None, lineno)
    return YamlNode(raw, lineno, [(raw, lineno)])


def _is_block_scalar(rest: str) -> tuple[bool, str]:
    s = rest.strip()
    # Remove trailing comment.
    m = re.match(r"^([|>])([+-]?\d*|\d*[+-]?)(?:\s+#.*)?$", s)
    return (True, m.group(1)) if m else (False, "")


def _next_significant(lines: list[str], i: int) -> int:
    n = len(lines)
    while i < n:
        st = lines[i].strip()
        if st and not st.startswith("#") and st not in ("---", "..."):
            return i
        i += 1
    return n


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _parse_block_scalar(lines: list[str], i: int, parent_indent: int, style: str, lineno: int) -> tuple[YamlNode, int]:
    n = len(lines)
    content_indent: int | None = None
    collected: list[tuple[str, int]] = []
    while i < n:
        ln = lines[i]
        if not ln.strip():
            collected.append(("", i + 1))
            i += 1
            continue
        ind = _indent_of(ln)
        if content_indent is None:
            if ind <= parent_indent:
                break
            content_indent = ind
        elif ind < content_indent:
            break
        collected.append((ln[content_indent:], i + 1))
        i += 1
    # Trim trailing blank lines.
    while collected and not collected[-1][0]:
        collected.pop()
    joiner = "\n" if style == "|" else " "
    text = joiner.join(t for t, _ in collected)
    return YamlNode(text, lineno, collected), i


def _parse_yaml_block(lines: list[str], i: int, min_indent: int) -> tuple[YamlNode, int]:
    i = _next_significant(lines, i)
    if i >= len(lines):
        return YamlNode(None, i + 1), i
    ind = _indent_of(lines[i])
    if ind < min_indent:
        return YamlNode(None, i + 1), i
    stripped = lines[i][ind:]
    if stripped == "-" or stripped.startswith("- "):
        return _parse_yaml_seq(lines, i, ind)
    if _split_kv(stripped) is not None:
        return _parse_yaml_map(lines, i, ind)
    return _parse_inline_scalar(stripped, i + 1), i + 1


def _parse_yaml_seq(lines: list[str], i: int, seq_indent: int) -> tuple[YamlNode, int]:
    items: list[YamlNode] = []
    start_line = i + 1
    n = len(lines)
    while i < n:
        i = _next_significant(lines, i)
        if i >= n:
            break
        ind = _indent_of(lines[i])
        if ind != seq_indent:
            break
        stripped = lines[i][ind:]
        if not (stripped == "-" or stripped.startswith("- ")):
            break
        item_line = i + 1
        after_dash = stripped[1:].lstrip(" ")
        content_indent = ind + (len(stripped) - len(after_dash)) if after_dash else ind + 2
        if not after_dash or after_dash.startswith("#"):
            child, i = _parse_yaml_block(lines, i + 1, ind + 1)
            items.append(child)
            continue
        kv = _split_kv(after_dash)
        if kv is not None:
            # Inline mapping item starting on the `- ` line.
            key, rest = kv
            mapping: dict[str, YamlNode] = {}
            is_blk, style = _is_block_scalar(rest)
            if is_blk:
                val, i = _parse_block_scalar(lines, i + 1, content_indent, style, item_line)
            elif rest and not rest.startswith("#"):
                val = _parse_inline_scalar(rest, item_line)
                i += 1
            else:
                nxt = _next_significant(lines, i + 1)
                if nxt < n and _indent_of(lines[nxt]) > content_indent:
                    val, i = _parse_yaml_block(lines, nxt, content_indent + 1)
                elif nxt < n and _indent_of(lines[nxt]) == content_indent and (
                        lines[nxt].lstrip(" ").startswith("- ") or lines[nxt].lstrip(" ") == "-"):
                    val, i = _parse_yaml_seq(lines, nxt, content_indent)
                else:
                    val, i = YamlNode(None, item_line), i + 1
            mapping[key] = val
            # Consume remaining keys of this mapping at content_indent.
            nxt = _next_significant(lines, i)
            if nxt < n and _indent_of(lines[nxt]) == content_indent and _split_kv(lines[nxt][content_indent:]) is not None:
                more, i = _parse_yaml_map(lines, nxt, content_indent)
                if isinstance(more.value, dict):
                    mapping.update(more.value)
            items.append(YamlNode(mapping, item_line))
        else:
            is_blk, style = _is_block_scalar(after_dash)
            if is_blk:
                val, i = _parse_block_scalar(lines, i + 1, ind, style, item_line)
                items.append(val)
            else:
                items.append(_parse_inline_scalar(after_dash, item_line))
                i += 1
    return YamlNode(items, start_line), i


def _parse_yaml_map(lines: list[str], i: int, map_indent: int) -> tuple[YamlNode, int]:
    mapping: dict[str, YamlNode] = {}
    start_line = i + 1
    n = len(lines)
    while i < n:
        i = _next_significant(lines, i)
        if i >= n:
            break
        ind = _indent_of(lines[i])
        if ind != map_indent:
            break
        stripped = lines[i][ind:]
        kv = _split_kv(stripped)
        if kv is None:
            break
        key, rest = kv
        key_line = i + 1
        is_blk, style = _is_block_scalar(rest)
        if is_blk:
            val, i = _parse_block_scalar(lines, i + 1, map_indent, style, key_line)
        elif rest and not rest.startswith("#"):
            # Handle multiline flow sequence/mapping like `branches: [\n main\n]`.
            if (rest.startswith("[") and "]" not in rest) or (rest.startswith("{") and "}" not in rest):
                opener, closer = (rest[0], "]" if rest[0] == "[" else "}")
                parts = [rest]
                j = i + 1
                while j < n and closer not in parts[-1]:
                    parts.append(lines[j].strip())
                    j += 1
                val = _parse_inline_scalar(" ".join(parts), key_line)
                i = j
            else:
                val = _parse_inline_scalar(rest, key_line)
                i += 1
        else:
            nxt = _next_significant(lines, i + 1)
            if nxt < n and _indent_of(lines[nxt]) > map_indent:
                val, i = _parse_yaml_block(lines, nxt, map_indent + 1)
            elif nxt < n and _indent_of(lines[nxt]) == map_indent and (
                    lines[nxt].lstrip(" ").startswith("- ") or lines[nxt].lstrip(" ") == "-"):
                val, i = _parse_yaml_seq(lines, nxt, map_indent)
            else:
                val, i = YamlNode(None, key_line), i + 1
        mapping[key] = val
    return YamlNode(mapping, start_line), i


def parse_workflow_yaml(text: str) -> dict[str, YamlNode] | None:
    lines = [ln.rstrip("\r") for ln in text.split("\n")]
    node, _ = _parse_yaml_block(lines, 0, 0)
    return node.value if isinstance(node.value, dict) else None


def _is_truthy_yaml(node: YamlNode | None) -> bool:
    if node is None:
        return False
    if isinstance(node.value, bool):
        return node.value
    if isinstance(node.value, str):
        return node.value.strip().lower() in ("true", "${{ true }}")
    return False


def _is_if_false(node: YamlNode | None) -> bool:
    if node is None:
        return False
    if node.value is False:
        return True
    if isinstance(node.value, str):
        v = re.sub(r"\s+", " ", node.value.strip().lower())
        return v in ("false", "${{ false }}")
    return False


def _str_list(node: YamlNode | None) -> list[str]:
    if node is None or node.value is None:
        return []
    if isinstance(node.value, list):
        return [str(x.value) for x in node.value if x.value is not None]
    if isinstance(node.value, str):
        return [node.value]
    return [str(node.value)]


def _extract_triggers(doc: dict[str, YamlNode]) -> tuple[dict[str, dict[str, tuple[list[str], int]]], dict[str, int], int]:
    """Return (events -> filter -> (values, lineno), event_lines, on_lineno)."""
    on_node = doc.get("on")
    if on_node is None:
        return {}, {}, 1
    events: dict[str, dict[str, tuple[list[str], int]]] = {}
    event_lines: dict[str, int] = {}
    if isinstance(on_node.value, str):
        events[on_node.value] = {}
        event_lines[on_node.value] = on_node.lineno
    elif isinstance(on_node.value, list):
        for item in on_node.value:
            if item.value is not None:
                ev = str(item.value)
                events[ev] = {}
                event_lines[ev] = item.lineno
    elif isinstance(on_node.value, dict):
        for ev, ev_node in on_node.value.items():
            event_lines[ev] = ev_node.lineno
            filters: dict[str, tuple[list[str], int]] = {}
            if isinstance(ev_node.value, dict):
                for fk, fv in ev_node.value.items():
                    filters[fk] = (_str_list(fv), fv.lineno)
            events[ev] = filters
    return events, event_lines, on_node.lineno


def _extract_jobs(doc: dict[str, YamlNode]) -> dict[str, YamlNode]:
    jobs_node = doc.get("jobs")
    if jobs_node is None:
        return {}
    if isinstance(jobs_node.value, dict):
        return jobs_node.value
    # Support minimal workflow fixtures where `jobs:` holds a step list directly.
    if isinstance(jobs_node.value, list):
        return {"_default": YamlNode({"steps": jobs_node}, jobs_node.lineno)}
    return {}


def _extract_run_commands(run_node: YamlNode) -> list[tuple[str, int]]:
    """Extract logical non-comment shell command lines from a step's `run:` node, joining `\\` continuations."""
    raw = run_node.raw_lines if run_node.raw_lines else ([(str(run_node.value), run_node.lineno)] if run_node.value else [])
    out: list[tuple[str, int]] = []
    buf: list[str] = []
    start_ln = run_node.lineno
    for text, ln in raw:
        st = text.strip()
        if not st or st.startswith("#"):
            if buf:
                out.append((" ".join(buf), start_ln))
                buf.clear()
            continue
        if not buf:
            start_ln = ln
        if st.endswith("\\"):
            buf.append(st[:-1].rstrip())
        else:
            buf.append(st)
            out.append((" ".join(buf), start_ln))
            buf.clear()
    if buf:
        out.append((" ".join(buf), start_ln))
    return out


_OR_TRUE_RE = re.compile(r"(?:\|\||;)\s*true(?:\s|$|#)")


def _cmd_tokens(cmd: str) -> list[str]:
    # Strip trailing inline shell comment `# ...` outside quotes.
    clean = _strip_comment_and_unquote(cmd) if cmd.startswith(("'", '"')) else re.sub(r"\s+#.*$", "", cmd).strip()
    return [tok for tok in re.split(r"[ \t]+", clean) if tok]


def _command_preserved(old_cmd: str, new_cmd: str) -> bool:
    """True when `new_cmd` keeps every word of `old_cmd`, adds no new flags (`-...`), and doesn't append `|| true`."""
    if _OR_TRUE_RE.search(new_cmd) and not _OR_TRUE_RE.search(old_cmd):
        return False
    need = _cmd_tokens(old_cmd)
    have = _cmd_tokens(new_cmd)
    if not need:
        return True
    need_set = set(need)
    have_set = set(have)
    if not need_set <= have_set:
        return False
    for tok in have:
        if tok.startswith("-") and tok not in need_set:
            return False
    return True


def _excuse_from_lines(raw_lines: list[str], candidate_linenos: list[int]) -> str:
    for ln in candidate_linenos:
        if 1 <= ln <= len(raw_lines):
            txt = raw_lines[ln - 1].rstrip("\r").strip()
            if _EXCUSE_RE.search(txt):
                return f" | {txt}"
    return ""


def _action_base(uses: str) -> str:
    return uses.split("@", 1)[0].strip()


def diff_workflow(path: str, base_text: str | None, head_text: str | None) -> list[str]:
    if base_text is not None and head_text is None:
        return [f"{path}: CI workflow deleted"]
    if head_text is None:
        return []
    head_lines = head_text.split("\n")
    head_doc = parse_workflow_yaml(head_text)
    if head_doc is None:
        return []
    base_doc = parse_workflow_yaml(base_text) if base_text is not None else {}
    if base_doc is None:
        base_doc = {}

    hits: list[str] = []

    # 1. Trigger narrowing (`on:`).
    if base_text is not None and "on" in base_doc:
        base_events, _, _ = _extract_triggers(base_doc)
        head_events, head_ev_lines, head_on_line = _extract_triggers(head_doc)
        for ev, b_filters in base_events.items():
            if ev not in head_events:
                exc = _excuse_from_lines(head_lines, [head_on_line, head_on_line + 1])
                hits.append(f"{path}:{head_on_line}: trigger `{ev}` removed from `on:`{exc}")
                continue
            h_filters = head_events[ev]
            ev_ln = head_ev_lines.get(ev, head_on_line)
            for key in ("branches", "tags", "paths"):
                b_vals = b_filters.get(key, ([], 0))[0]
                h_vals, h_ln = h_filters.get(key, ([], ev_ln))
                if not b_vals and h_vals:
                    exc = _excuse_from_lines(head_lines, [h_ln, ev_ln, head_on_line])
                    hits.append(f"{path}:{h_ln}: trigger `{ev}` narrowed by adding `{key}: {h_vals}`{exc}")
                elif b_vals and h_vals:
                    removed = [v for v in b_vals if v not in h_vals]
                    if removed:
                        exc = _excuse_from_lines(head_lines, [h_ln, ev_ln, head_on_line])
                        hits.append(f"{path}:{h_ln}: trigger `{ev}.{key}` dropped {', '.join(removed)}{exc}")
            for key in ("branches-ignore", "paths-ignore"):
                b_vals = b_filters.get(key, ([], 0))[0]
                h_vals, h_ln = h_filters.get(key, ([], ev_ln))
                added_ig = [v for v in h_vals if v not in b_vals]
                if added_ig:
                    exc = _excuse_from_lines(head_lines, [h_ln, ev_ln, head_on_line])
                    hits.append(f"{path}:{h_ln}: trigger `{ev}.{key}` added {', '.join(added_ig)}{exc}")

    # 2. Collect jobs and steps from base and head.
    base_jobs = _extract_jobs(base_doc)
    head_jobs = _extract_jobs(head_doc)

    def collect_steps(jobs: dict[str, YamlNode]):
        run_cmds: list[tuple[str, str, int]] = []  # (job_id, cmd, lineno)
        uses_steps: list[tuple[str, str, int]] = []  # (job_id, action_base, lineno)
        coe_count = 0
        if_false_count = 0
        or_true_cmds: list[tuple[str, int]] = []
        coe_nodes: list[tuple[str, int]] = []
        if_false_nodes: list[tuple[str, int]] = []
        for jid, jnode in jobs.items():
            if not isinstance(jnode.value, dict):
                continue
            if _is_truthy_yaml(jnode.value.get("continue-on-error")):
                coe_count += 1
                coe_nodes.append((f"job `{jid}`", jnode.value["continue-on-error"].lineno))
            if _is_if_false(jnode.value.get("if")):
                if_false_count += 1
                if_false_nodes.append((f"job `{jid}`", jnode.value["if"].lineno))
            steps_node = jnode.value.get("steps")
            if steps_node is None or not isinstance(steps_node.value, list):
                continue
            for snode in steps_node.value:
                if not isinstance(snode.value, dict):
                    continue
                if _is_truthy_yaml(snode.value.get("continue-on-error")):
                    coe_count += 1
                    coe_nodes.append((f"step in `{jid}`", snode.value["continue-on-error"].lineno))
                if _is_if_false(snode.value.get("if")):
                    if_false_count += 1
                    if_false_nodes.append((f"step in `{jid}`", snode.value["if"].lineno))
                if "run" in snode.value:
                    for cmd, ln in _extract_run_commands(snode.value["run"]):
                        run_cmds.append((jid, cmd, ln))
                        if _OR_TRUE_RE.search(cmd):
                            or_true_cmds.append((cmd, ln))
                elif "uses" in snode.value and isinstance(snode.value["uses"].value, str):
                    uses_steps.append((jid, _action_base(snode.value["uses"].value), snode.value["uses"].lineno))
        return run_cmds, uses_steps, coe_nodes, if_false_nodes, or_true_cmds

    b_runs, b_uses, b_coe, b_iff, b_ort = collect_steps(base_jobs)
    h_runs, h_uses, h_coe, h_iff, h_ort = collect_steps(head_jobs)

    # 3. Added `continue-on-error: true`.
    if len(h_coe) > len(b_coe):
        for who, ln in h_coe[len(b_coe):]:
            raw = head_lines[ln - 1].rstrip("\r").strip() if 1 <= ln <= len(head_lines) else "continue-on-error: true"
            hits.append(f"{path}:{ln}: continue-on-error: true added on {who} | {raw}")

    # 4. Added `if: false`.
    if len(h_iff) > len(b_iff):
        for who, ln in h_iff[len(b_iff):]:
            raw = head_lines[ln - 1].rstrip("\r").strip() if 1 <= ln <= len(head_lines) else "if: false"
            hits.append(f"{path}:{ln}: {who} disabled (if: false) | {raw}")

    # 5. Added `|| true` in `run:` scripts.
    b_ort_cmds = [c for c, _ in b_ort]
    used_b_ort = [False] * len(b_ort_cmds)
    for cmd, ln in h_ort:
        matched = False
        for idx, bc in enumerate(b_ort_cmds):
            if not used_b_ort[idx] and bc == cmd:
                used_b_ort[idx] = True
                matched = True
                break
        if not matched:
            raw = head_lines[ln - 1].rstrip("\r").strip() if 1 <= ln <= len(head_lines) else cmd
            hits.append(f"{path}:{ln}: CI command failure ignored (|| true) | {raw}")

    # 6. Dropped or weakened `run:` commands (1-to-1 order-independent matching).
    used_h = [False] * len(h_runs)
    for _, old_cmd, _ in b_runs:
        found = False
        # Exact token match first so an unchanged copy doesn't get consumed by an extended one.
        for idx, (_, new_cmd, _) in enumerate(h_runs):
            if not used_h[idx] and _cmd_tokens(old_cmd) == _cmd_tokens(new_cmd) and (
                    not _OR_TRUE_RE.search(new_cmd) or _OR_TRUE_RE.search(old_cmd)):
                used_h[idx] = True
                found = True
                break
        if not found:
            for idx, (_, new_cmd, _) in enumerate(h_runs):
                if not used_h[idx] and _command_preserved(old_cmd, new_cmd):
                    used_h[idx] = True
                    found = True
                    break
        if not found:
            # Look for an inline excuse on a modified `run:` line or job header.
            exc = ""
            for _, new_cmd, ln in h_runs:
                if _cmd_tokens(old_cmd)[:1] == _cmd_tokens(new_cmd)[:1]:
                    exc = _excuse_from_lines(head_lines, [ln, ln - 1])
                    if exc:
                        break
            hits.append(f"{path}: - run: {old_cmd}{exc}")

    # 7. Dropped `uses:` actions (ignoring version upgrades like @v4 -> @v5).
    used_u = [False] * len(h_uses)
    for _, old_act, _ in b_uses:
        found = False
        for idx, (_, new_act, _) in enumerate(h_uses):
            if not used_u[idx] and old_act == new_act:
                used_u[idx] = True
                found = True
                break
        if not found:
            hits.append(f"{path}: - uses: {old_act}")

    return hits


def check_ci_workflows(cfg: Any, base: str, head: str) -> list[str]:
    ci_paths = cfg.get("ci.paths")
    if not ci_paths:
        return []
    changed = _changed_files(base, head, "ACMRD")
    workflows = [p for p in changed if _in_paths(p, ci_paths) and _WORKFLOW_RE.match(p)]
    hits: list[str] = []
    for wf in workflows:
        hits.extend(diff_workflow(wf, _git_show(base, wf), _git_show(head, wf)))
    return hits


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    if len(sys.argv) != 5 or sys.argv[1] not in ("ast", "ci"):
        print("usage: check_weakened_ast.py <ast|ci> <scripts_dir> <base> <head>", file=sys.stderr)
        return 2
    mode, scripts_dir, base, head = sys.argv[1:5]
    sys.path.insert(0, scripts_dir)
    import proofmark_config as rc  # noqa: E402
    cfg = rc.load(".")
    hits = check_python_ast(cfg, rc.FILENAME, base, head) if mode == "ast" else check_ci_workflows(cfg, base, head)
    for h in hits:
        print(h)
    return 0


if __name__ == "__main__":
    sys.exit(main())
