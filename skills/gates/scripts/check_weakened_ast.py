#!/usr/bin/env python3
"""Stdlib-only Python AST checks for check-weakened, over the .py files a range changes.

Invoked by `skills/gates/scripts/check-weakened` with Python 3.11+ (`python -I`), so checkout modules can never
shadow stdlib imports and zero external packages are required. It never imports or runs the repository's code.

Usage:
  check_weakened_ast.py <scripts_dir> <base> <head>

Prints one hit per line; then, when some changed file couldn't be parsed (a syntax error, Python 2, an expression too
deep for the parser), a line "--" and one line per such file. It never fails on a file's content.
"""
from __future__ import annotations

import ast
import operator
import re
import subprocess
import sys
from typing import Any

# --------------------------------------------------------------------------------------------------------- git helpers

_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_EXCUSE_RE = re.compile(r"weakened:\s*\S")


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
    rc_code, out = _git("diff", "--name-only", "-z", "-M", f"--diff-filter={filt}", base, head)
    if rc_code != 0:
        return []
    return [p for p in out.split("\0") if p]


def _added_line_numbers(base: str, head: str, paths: list[str]) -> dict[str, set[int]]:
    """Map each path in `paths` to the set of 1-indexed line numbers added/modified in `head`. The diff is of the
    whole range with rename detection on: a pathspec of new names only would show a renamed file as all added."""
    if not paths:
        return {}
    rc_code, diff = _git(
        "diff", "-U0", "-M", "--text", "--no-textconv", "--no-color", "--no-ext-diff",
        "--src-prefix=a/", "--dst-prefix=b/", base, head,
    )
    if rc_code != 0:
        return {}
    wanted = set(paths)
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
    return {k: v for k, v in added.items() if k in wanted}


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
    # The comment block directly above (no blank line or code between), where a reason goes when the line has no room.
    above = []
    ln = start - 1
    while 1 <= ln <= len(src_lines) and src_lines[ln - 1].strip().startswith("#"):
        above.insert(0, src_lines[ln - 1].rstrip("\r").strip())
        ln -= 1
    for i, txt in enumerate(above):
        if _EXCUSE_RE.search(txt):
            return f"{first}  {' '.join(above[i:])}"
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


def _top_level_names(tree: ast.AST) -> set[str]:
    """The names a module defines itself at top level (functions, classes, assignments), not the ones it imports."""
    names: set[str] = set()

    def targets(node: ast.AST) -> None:
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for e in node.elts:
                targets(e)

    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                targets(tgt)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets(node.target)
    return names


def _matches_modified_module(target: str, mod_map: dict[str, str], names_of) -> str | None:
    """The modified module `target` mocks: the module itself, or a name it defines at top level. Mocking where a name
    is used (`mypkg.client.requests.get`, a library the module imports) or another module of the package isn't."""
    parts = [x for x in target.split(".") if x]
    for i in range(len(parts), 0, -1):
        cand = ".".join(parts[:i])
        if cand in mod_map:
            rest = parts[i:]
            if not rest:
                return mod_map[cand]
            if len(rest) == 1:
                defined = names_of(mod_map[cand])
                if defined is None or rest[0] in defined:
                    return mod_map[cand]
            return None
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


def _contains_assertion(node: ast.AST) -> bool:
    return any(_is_assertion_node(n) for n in _walk_fn_scope([node]))


def _early_returns(body: list[ast.stmt]) -> list[ast.Return]:
    """Returns reached before any assertion on their own path: the statements before them in their block and in each
    enclosing block (a branch's test, a `with`'s items) assert nothing. Nested functions and classes are skipped."""
    found: list[ast.Return] = []

    def visit(stmts: list[ast.stmt], asserted: bool) -> bool:
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(st, ast.Return):
                if not asserted:
                    found.append(st)
                asserted = asserted or (st.value is not None and _contains_assertion(st.value))
                continue
            blocks: list[tuple[list[ast.stmt], bool]] = []
            if isinstance(st, (ast.If, ast.While)):
                head_asserts = asserted or _contains_assertion(st.test)
                blocks = [(st.body, head_asserts), (st.orelse, head_asserts)]
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                head_asserts = asserted or _contains_assertion(st.iter)
                blocks = [(st.body, head_asserts), (st.orelse, head_asserts)]
            elif isinstance(st, (ast.With, ast.AsyncWith)):
                head_asserts = asserted or any(_contains_assertion(it.context_expr) for it in st.items)
                blocks = [(st.body, head_asserts)]
            elif isinstance(st, ast.Try) or type(st).__name__ == "TryStar":
                blocks = [(st.body, asserted), *((h.body, asserted) for h in st.handlers),
                          (st.orelse, asserted), (st.finalbody, asserted)]
            elif type(st).__name__ == "Match":
                blocks = [(c.body, asserted) for c in st.cases]
            if blocks:
                for sub, flag in blocks:
                    visit(sub, flag)
                asserted = asserted or _contains_assertion(st)
            else:
                asserted = asserted or _contains_assertion(st)
        return asserted

    visit(body, False)
    return found


def check_python_ast(cfg: Any, rc_filename: str, base: str, head: str) -> tuple[list[str], list[str]]:
    """(hits, files not scanned). A file that doesn't parse, or is too deep for the parser, is listed, never skipped
    in silence and never a crash."""
    changed = _changed_files(base, head, "ACMR")
    py_files = [p for p in changed if p.endswith(".py") and p != rc_filename]
    if not py_files:
        return [], []
    added_map = _added_line_numbers(base, head, py_files)
    non_test_py = [p for p in py_files if not _is_test(cfg, p)]
    mod_map = _module_candidates(non_test_py)
    broad_re_str = cfg.get("code.broad_catch_pattern") or ""
    try:
        broad_rx = re.compile(broad_re_str) if broad_re_str else None
    except re.error:
        broad_rx = None
    hits: list[str] = []
    skipped: list[str] = []
    names_cache: dict[str, set[str] | None] = {}

    def names_of(mod_path: str) -> set[str] | None:
        if mod_path not in names_cache:
            text = _git_show(head, mod_path)
            try:
                names_cache[mod_path] = _top_level_names(ast.parse(text, filename=mod_path)) if text else None
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                names_cache[mod_path] = None
        return names_cache[mod_path]

    for path in py_files:
        added = added_map.get(path)
        if not added:
            continue
        src = _git_show(head, path)
        if src is None:
            continue
        found: list[str] = []
        try:
            tree = ast.parse(src, filename=path)
        except (SyntaxError, ValueError) as e:  # ValueError: a null byte, on older Pythons
            where = f" at line {e.lineno}" if getattr(e, "lineno", None) else ""
            skipped.append(f"{path}: could not be scanned (it doesn't parse as Python 3: {type(e).__name__}{where})")
            continue
        except (RecursionError, MemoryError) as e:
            skipped.append(f"{path}: could not be scanned (too deeply nested for the parser: {type(e).__name__})")
            continue
        try:
            _scan_file(cfg, rc_filename, path, tree, src, added, mod_map, names_of, broad_rx, found)
        except (RecursionError, MemoryError) as e:
            skipped.append(f"{path}: could not be scanned (too deeply nested to check: {type(e).__name__})")
            continue
        hits.extend(found)
    return hits, skipped


def _scan_file(cfg: Any, rc_filename: str, path: str, tree: ast.AST, src: str, added: set[int],
               mod_map: dict[str, str], names_of, broad_rx, hits: list[str]) -> None:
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

        # 2. Early return inside test_* functions, before any assertion on its own path, short-circuiting later ones.
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                assert_lines = [sub.lineno for sub in _walk_fn_scope(node.body)
                                if _is_assertion_node(sub) and getattr(sub, "lineno", None)]
                if not assert_lines:
                    continue
                last_assert = max(assert_lines)
                for ret in _early_returns(node.body):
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
                        target_mod_path = _matches_modified_module(arg0.value, mod_map, names_of)
                        kind = f"patch({arg0.value!r})"
                elif resolved in ("unittest.mock.patch.object", "mock.patch.object", "patch.object") or chain.endswith("patch.object"):
                    arg0 = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "target"), None)
                    if arg0 is not None:
                        dotted = _resolve_expr_to_dotted(arg0, aliases)
                        if dotted:
                            dotted = _with_attribute(dotted, node, 1, "attribute")
                            target_mod_path = _matches_modified_module(dotted, mod_map, names_of)
                            kind = f"patch.object({dotted})"
                elif chain == "monkeypatch.setattr" or chain.endswith(".monkeypatch.setattr"):
                    arg0 = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "target"), None)
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        target_mod_path = _matches_modified_module(arg0.value, mod_map, names_of)
                        kind = f"monkeypatch.setattr({arg0.value!r})"
                    elif arg0 is not None:
                        dotted = _resolve_expr_to_dotted(arg0, aliases)
                        if dotted:
                            dotted = _with_attribute(dotted, node, 1, "name")
                            target_mod_path = _matches_modified_module(dotted, mod_map, names_of)
                            kind = f"monkeypatch.setattr({dotted})"
                if target_mod_path:
                    line = _node_line_with_excuse(src_lines, node.lineno, node.end_lineno)
                    hits.append(f"{path}:{node.lineno}: {kind} mocks modified module `{target_mod_path}` | {line}")

    # 4. Broad/swallowed exception handlers (`except: pass`, `except Exception: pass`/`...`) in source paths, as
    # check-weakened's broad-catch scan (a test's cleanup may swallow). An empty code.broad_catch_pattern turns it off.
    if broad_rx is not None and is_code_file:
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


def _with_attribute(dotted: str, call: ast.Call, index: int, keyword: str) -> str:
    """`patch.object(billing, "charge")` mocks billing.charge: the object's dotted name plus the attribute named."""
    arg = call.args[index] if len(call.args) > index else next(
        (kw.value for kw in call.keywords if kw.arg == keyword), None)
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value:
        return f"{dotted}.{arg.value}"
    return dotted


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    if len(sys.argv) != 4:
        print("usage: check_weakened_ast.py <scripts_dir> <base> <head>", file=sys.stderr)
        return 2
    scripts_dir, base, head = sys.argv[1:4]
    sys.path.insert(0, scripts_dir)
    import proofmark_config as rc  # noqa: E402
    cfg = rc.load(".")
    hits, skipped = check_python_ast(cfg, rc.FILENAME, base, head)
    for h in hits:
        print(" ".join(h.split("\n")))
    if skipped:
        print("--")
        for h in skipped:
            print(h)
    return 0


if __name__ == "__main__":
    sys.exit(main())
