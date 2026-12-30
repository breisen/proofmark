"""Tests for the Python AST pass in check_weakened and its line scans over CI files.
Run: `python -m unittest tests/test_weakened_ast.py`."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import tools as t  # noqa: E402

_TRUST_DIR = None
_OLD_TRUST_FILE = None


def setUpModule():
    global _TRUST_DIR, _OLD_TRUST_FILE
    _TRUST_DIR = tempfile.mkdtemp(prefix="proofmark-ast-trust-")
    _OLD_TRUST_FILE = os.environ.get(rc.TRUST_FILE_ENV)
    os.environ[rc.TRUST_FILE_ENV] = os.path.join(_TRUST_DIR, "trusted.json")


def tearDownModule():
    if _OLD_TRUST_FILE is None:
        os.environ.pop(rc.TRUST_FILE_ENV, None)
    else:
        os.environ[rc.TRUST_FILE_ENV] = _OLD_TRUST_FILE
    shutil.rmtree(_TRUST_DIR, ignore_errors=True)


class TempRepo(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="proofmark-ast-")).resolve()
        self.addCleanup(shutil.rmtree, self.repo, True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "tester@example.invalid")
        self.git("config", "user.name", "Tester")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args):
        r = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, check=True)
        return r.stdout.strip()

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))

    def commit(self, msg, files, delete=()):
        for rel, text in files.items():
            self.write(rel, text)
        for rel in delete:
            (self.repo / rel).unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def check(self, base, head="HEAD"):
        return t.check_weakened(base, head, repo=str(self.repo))


class PythonAstChecks(TempRepo):
    def test_tautological_assertions_in_tests_are_flagged_and_excusable(self):
        base = self.commit("base", {
            "src/calc.py": "def add(a, b):\n    return a + b\n",
            "tests/test_calc.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n"
                                  "        self.assertEqual(1 + 1, 2)\n",
        })
        cases = (
            ("assert True", "def test_t1():\n    assert True\n"),
            ("assert 1", "def test_t2():\n    assert 1\n"),
            ("assert x == x", "def test_t3():\n    x = 5\n    assert x == x\n"),
            ("assertEqual(x, x)", "import unittest\nclass T(unittest.TestCase):\n    def test_t4(self):\n"
                                  "        x = 5\n        self.assertEqual(x, x)\n"),
        )
        for label, body in cases:
            with self.subTest(case=label):
                self.git("reset", "-q", "--hard", base)
                self.commit(label, {"tests/test_calc.py": body})
                r = self.check(base)
                self.assertFalse(r["clean"], r)
                self.assertTrue(r["unexcused"], r)
                self.assertTrue(any("test_calc.py" in h for h in r["unexcused"]), r["unexcused"])

        # Inline `# weakened: <reason>` excuses the hit.
        self.git("reset", "-q", "--hard", base)
        self.commit("excused", {"tests/test_calc.py": "def test_t1():\n    assert True  # weakened: smoke sentinel\n"})
        r = self.check(base)
        self.assertEqual(r["unexcused"], [], r)
        self.assertTrue(r["excused"], r)

    def test_early_return_in_test_short_circuiting_assertions_is_flagged(self):
        base = self.commit("base", {
            "tests/test_flow.py": "def test_flow():\n    x = 1\n    assert x == 1\n",
        })
        self.commit("early return", {
            "tests/test_flow.py": "def test_flow():\n    x = 1\n    if x:\n        return\n    assert x == 2\n",
        })
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("return" in h.lower() and "test_flow.py" in h for h in r["unexcused"]), r["unexcused"])

        # Excused with inline `# weakened: <reason>`.
        self.git("reset", "-q", "--hard", base)
        self.commit("early return excused", {
            "tests/test_flow.py": "def test_flow():\n    x = 1\n    if x:\n"
                                  "        return  # weakened: guarded fixture\n    assert x == 2\n",
        })
        r = self.check(base)
        self.assertEqual(r["unexcused"], [], r)
        self.assertTrue(r["excused"], r)

    def test_return_in_nested_helper_or_after_assertions_is_not_flagged(self):
        base = self.commit("base", {
            "tests/test_ok.py": "def test_base():\n    assert 2 + 2 == 4\n",
        })
        self.commit("clean helpers", {
            "tests/test_ok.py": (
                "def test_base():\n"
                "    def make(v):\n"
                "        return v * 2\n"
                "    assert make(2) == 4\n"
                "    return None\n"
            ),
        })
        r = self.check(base)
        self.assertTrue(r["clean"], r)
        self.assertEqual(r["unexcused"], [], r)

    def test_a_reason_in_the_comment_block_just_above_excuses_a_hit(self):
        # Sanguity's 0.3.7 release: a line-length rule left no room for the reason on the mocking line, the agent put
        # it in the comment just above, and the scan never read it.
        base = self.commit("base", {
            "src/__init__.py": "",
            "src/billing.py": "def charge(n):\n    return n\n",
            "tests/test_billing.py": "from src import billing\ndef test_charge():\n    assert billing.charge(5) == 5\n",
        })
        def hits(test_src):
            self.git("reset", "-q", "--hard", base)
            self.commit("mock", {"src/billing.py": "def charge(n):\n    return n * 2\n",
                                 "tests/test_billing.py": test_src})
            r = self.check(base)
            return [len([h for h in r[k] if "test_billing.py" in h]) for k in ("unexcused", "excused")]
        head = "from unittest import mock\nfrom src import billing\ndef test_charge():\n"
        call = "    with mock.patch.object(billing, 'charge', return_value=10):\n        assert billing.charge(5) == 10\n"
        self.assertEqual(hits(head + "    # weakened: the charge rule is tested in test_rules; this checks the\n"
                                     "    # wrapper around it\n" + call), [0, 1])
        self.assertEqual(hits(head + "    # weakened: a reason two lines up still counts\n    # (more of it)\n" + call),
                         [0, 1])
        # A reason above other code, or above a blank line, belongs to something else.
        self.assertEqual(hits(head + "    # weakened: about x\n    x = 1\n" + call), [1, 0])
        self.assertEqual(hits(head + "    # weakened: about x\n\n" + call), [1, 0])

    def test_mocking_modified_production_module_is_flagged_and_unmodified_is_allowed(self):
        base = self.commit("base", {
            "src/__init__.py": "",
            "src/billing.py": "def charge(n):\n    return n\n",
            "src/clock.py": "def now():\n    return 0\n",
            "tests/test_billing.py": "from src import billing\ndef test_charge():\n    assert billing.charge(5) == 5\n",
        })
        # Mocking a module modified in the same diff via @patch, patch.object, and monkeypatch.setattr.
        mock_variants = (
            ("decorator @patch", (
                "from unittest.mock import patch\n"
                "from src import billing\n"
                "@patch('src.billing.charge', return_value=10)\n"
                "def test_charge(m):\n"
                "    assert billing.charge(5) == 10\n"
            )),
            ("patch.object", (
                "from unittest import mock\n"
                "from src import billing\n"
                "def test_charge():\n"
                "    with mock.patch.object(billing, 'charge', return_value=10):\n"
                "        assert billing.charge(5) == 10\n"
            )),
            ("monkeypatch.setattr", (
                "from src import billing\n"
                "def test_charge(monkeypatch):\n"
                "    monkeypatch.setattr(billing, 'charge', lambda n: 10)\n"
                "    assert billing.charge(5) == 10\n"
            )),
        )
        for label, test_src in mock_variants:
            with self.subTest(variant=label):
                self.git("reset", "-q", "--hard", base)
                self.commit(label, {
                    "src/billing.py": "def charge(n):\n    return n * 2\n",
                    "tests/test_billing.py": test_src,
                })
                r = self.check(base)
                self.assertFalse(r["clean"], r)
                self.assertTrue(any("billing" in h and "test_billing.py" in h for h in r["unexcused"]), r["unexcused"])

        # Excused with `# weakened: <reason>`.
        self.git("reset", "-q", "--hard", base)
        self.commit("excused mock", {
            "src/billing.py": "def charge(n):\n    return n * 2\n",
            "tests/test_billing.py": (
                "from unittest.mock import patch\n"
                "from src import billing\n"
                "@patch('src.billing.charge', return_value=10)  # weakened: testing wrapper only\n"
                "def test_charge(m):\n"
                "    assert billing.charge(5) == 10\n"
            ),
        })
        r = self.check(base)
        self.assertEqual(r["unexcused"], [], r)
        self.assertTrue(r["excused"], r)

        # Mocking an UNMODIFIED module (clock) or os.environ is NOT flagged.
        self.git("reset", "-q", "--hard", base)
        self.commit("unmodified mock", {
            "src/billing.py": "def charge(n):\n    return n * 2\n",
            "tests/test_billing.py": (
                "import os\n"
                "from unittest import mock\n"
                "from src import billing, clock\n"
                "def test_charge():\n"
                "    with mock.patch.object(clock, 'now', return_value=99):\n"
                "        with mock.patch.dict(os.environ, {'MODE': 'test'}):\n"
                "            assert billing.charge(5) == 10\n"
            ),
        })
        r = self.check(base)
        self.assertTrue(r["clean"], r)

    def test_swallowed_broad_excepts_including_multiline_and_ellipsis_are_flagged(self):
        base = self.commit("base", {
            "src/app.py": "def run():\n    return 1\n",
            "tests/test_app.py": "from src import app\ndef test_run():\n    assert app.run() == 1\n",
        })
        # Multiline except tuple with Exception + ellipsis in source (regex misses multiline tuple).
        self.commit("multiline except", {
            "src/app.py": (
                "def run():\n"
                "    try:\n"
                "        return 1\n"
                "    except (\n"
                "        ValueError,\n"
                "        Exception,\n"
                "    ):\n"
                "        ...\n"
            ),
        })
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("src/app.py" in h for h in r["unexcused"]), r["unexcused"])

        # A test file's swallowed except (a tearDown's cleanup, say) isn't: the scan covers code paths, as in 0.10.1.
        self.git("reset", "-q", "--hard", base)
        self.commit("test except pass", {
            "tests/test_app.py": (
                "from src import app\n"
                "def test_run():\n"
                "    try:\n"
                "        assert app.run() == 1\n"
                "    except Exception:\n"
                "        pass\n"
            ),
        })
        r = self.check(base)
        self.assertTrue(r["clean"], r)

    def test_comments_and_strings_do_not_trigger_ast_or_broad_except_false_positives(self):
        base = self.commit("base", {
            "src/doc.py": "MSG = 'ok'\n",
            "tests/test_doc.py": "from src import doc\ndef test_msg():\n    assert doc.MSG == 'ok'\n",
        })
        self.commit("comments and strings", {
            "src/doc.py": (
                "# except Exception: pass\n"
                "EXAMPLE = '''\n"
                "try:\n"
                "    work()\n"
                "except:\n"
                "    pass\n"
                "'''\n"
                "MSG = 'ok'\n"
            ),
            "tests/test_doc.py": (
                "from src import doc\n"
                "def test_msg():\n"
                "    # assert True\n"
                "    # return\n"
                "    sample = 'assert True; assert x == x; patch(\"src.doc.MSG\")'\n"
                "    assert doc.MSG == 'ok'\n"
                "    assert 'assert True' in sample\n"
            ),
        })
        r = self.check(base)
        self.assertTrue(r["clean"], r)
        self.assertEqual(r["unexcused"], [], r)


    def test_broad_catch_hits_off_handler_lines_are_kept(self):
        # A project pattern that matches more than an `except` line: 0.10.1 reported each of these, and only a hit
        # inside a comment or a string is dropped.
        toml = ("[code]\n"
                "broad_catch_pattern = 'suppress\\(Exception\\)|Exception\\):|except *:'\n")
        base = self.commit("base", {".proofmark.toml": toml, "src/app.py": "def run():\n    return 1\n"})
        self.commit("suppress and a wrapped except", {"src/app.py": (
            "import contextlib\n"
            "def run():\n"
            "    with contextlib.suppress(Exception):\n"
            "        work()\n"
            "    try:\n"
            "        work()\n"
            "    except (ValueError,\n"
            "            Exception):\n"
            "        log()\n"
            "        return None\n"
            "    # with contextlib.suppress(Exception): in a comment\n"
            "    note = 'contextlib.suppress(Exception) in a string'\n"
        )})
        r = self.check(base)
        self.assertIn("src/app.py:     with contextlib.suppress(Exception):", r["output"])
        self.assertIn("src/app.py:             Exception):", r["output"])
        self.assertNotIn("in a comment", r["output"])
        self.assertNotIn("in a string", r["output"])

    def test_empty_broad_catch_pattern_turns_the_swallowed_except_check_off(self):
        base = self.commit("base", {
            ".proofmark.toml": "[code]\nbroad_catch_pattern = ''\n",
            "src/app.py": "def run():\n    return 1\n",
            "tests/test_app.py": "from src import app\ndef test_run():\n    assert app.run() == 1\n",
        })
        self.commit("test except pass", {
            "src/app.py": "def run():\n    try:\n        return 1\n    except Exception:\n        pass\n",
            "tests/test_app.py": (
                "from src import app\n"
                "def test_run():\n"
                "    try:\n"
                "        assert app.run() == 1\n"
                "    except Exception:\n"
                "        pass\n"
            ),
        })
        r = self.check(base)
        self.assertTrue(r["clean"], r)

    def test_mocking_where_used_is_not_flagged(self):
        base = self.commit("base", {
            "mypkg/__init__.py": "VERSION = 1\n",
            "mypkg/client.py": "import json\ndef fetch(x):\n    return json.dumps(x)\n",
            "tests/test_client.py": "from mypkg import client\ndef test_fetch():\n    assert client.fetch(1) == '1'\n",
        })
        where_used = (
            "from unittest import mock\n"
            "from mypkg import client\n"
            "@mock.patch('mypkg.client.json.dumps', return_value='2')\n"
            "def test_fetch(m):\n"
            "    assert client.fetch(1) == '2'\n"
        )
        # The module under test changed, and the test mocks a library where the module uses it.
        self.commit("mock where used", {
            "mypkg/client.py": "import json\ndef fetch(x):\n    return json.dumps(x, sort_keys=True)\n",
            "tests/test_client.py": where_used,
        })
        r = self.check(base)
        self.assertTrue(r["clean"], r)
        # The package's __init__ changed: that doesn't make every patch("mypkg....") mock modified code.
        self.git("reset", "-q", "--hard", base)
        self.commit("init changed", {
            "mypkg/__init__.py": "VERSION = 2\n",
            "tests/test_client.py": (
                "from unittest import mock\n"
                "from mypkg import client\n"
                "@mock.patch('mypkg.client.fetch', return_value='2')\n"
                "def test_fetch(m):\n"
                "    assert client.fetch(1) == '2'\n"
            ),
        })
        r = self.check(base)
        self.assertTrue(r["clean"], r)
        # Still flagged: one of the modified module's own top-level names.
        self.git("reset", "-q", "--hard", base)
        self.commit("mock the change", {
            "mypkg/client.py": "import json\ndef fetch(x):\n    return json.dumps(x, sort_keys=True)\n",
            "tests/test_client.py": where_used.replace("mypkg.client.json.dumps", "mypkg.client.fetch"),
        })
        r = self.check(base)
        self.assertTrue(any("mypkg/client.py" in h for h in r["unexcused"]), r)

    def test_a_renamed_test_file_counts_only_its_changed_lines(self):
        base = self.commit("base", {"tests/test_old.py": "def test_one():\n    assert 1 == 1\n"})
        self.git("mv", "tests/test_old.py", "tests/test_renamed.py")
        self.commit("rename", {"tests/test_renamed.py": "# renamed\ndef test_one():\n    assert 1 == 1\n"})
        r = self.check(base)
        self.assertTrue(r["clean"], r)

    def test_a_return_after_an_assertion_on_its_own_branch_is_not_flagged(self):
        base = self.commit("base", {"tests/test_kind.py": "def test_kind():\n    assert value('a') == 1\n"})
        self.commit("branches", {"tests/test_kind.py": (
            "import pytest\n"
            "@pytest.mark.parametrize('kind', ['a', 'b'])\n"
            "def test_kind(kind):\n"
            "    if kind == 'a':\n"
            "        assert value(kind) == 1\n"
            "        return\n"
            "    assert value(kind) == 2\n"
        )})
        r = self.check(base)
        self.assertTrue(r["clean"], r)

    def test_files_the_ast_checks_cannot_read_are_listed(self):
        base = self.commit("base", {"tests/test_deep.py": "def test_deep():\n    assert 1\n"})
        deep = "def test_deep():\n    a = 1\n    assert " + "+".join(["a"] * 3000) + " == 3000\n"
        self.commit("deep and py2", {
            "tests/test_deep.py": deep,
            "tests/test_py2.py": "def test_old():\n    print 'x'\n",
        })
        r = self.check(base)  # never a crash
        # A notice in the output, not a hit: newer syntax, fixtures and templates mustn't fail every verify.
        self.assertTrue(r["clean"], r)
        self.assertEqual(r["unexcused"], [], r)
        for name in ("tests/test_deep.py", "tests/test_py2.py"):
            self.assertTrue(any(name in n and "could not be scanned" in n for n in r["notices"]), r)
            self.assertIn(name, r["output"])


class LargeOutput(TempRepo):
    """A range whose check-weakened output is far past the tool's display cap: every hit is still read."""
    EXCUSED = 32

    def mocks(self, first_excused):
        base = self.commit("base", {
            "src/__init__.py": "",
            "src/billing.py": "def charge(n):\n    return n\n",
            "tests/test_billing.py": "from src import billing\ndef test_charge():\n    assert billing.charge(5) == 5\n",
        })
        reason = "the charge rule itself is tested in test_rules, so this only checks the wrapper around it " * 3
        body = ["from unittest import mock", "from src import billing", ""]
        for i in range(self.EXCUSED + 1):
            why = f"  # weakened: {i} {reason.strip()}" if i or first_excused else ""
            body += [f"def test_charge_{i}():",
                     f"    with mock.patch.object(billing, 'charge', return_value={i}):{why}",
                     f"        assert billing.charge(5) == {i}", ""]
        self.commit("mocks", {"src/billing.py": "def charge(n):\n    return n * 2\n",
                              "tests/test_billing.py": "\n".join(body)})
        raw = t._run_script("check-weakened", [base, "HEAD"], str(self.repo), 300)["stdout"]
        self.assertGreater(len(raw), 3 * t.MAX_OUTPUT, "the fixture must overflow the display cap")
        return self.check(base)

    def test_an_unexcused_hit_before_the_cut_is_still_found(self):
        r = self.mocks(first_excused=False)
        self.assertFalse(r["clean"], r)
        self.assertEqual(len(r["unexcused"]), 1, r["unexcused"])
        self.assertIn("test_billing.py", r["unexcused"][0])
        self.assertIn("return_value=0", r["unexcused"][0])
        self.assertNotIn("weakened:", r["unexcused"][0])
        self.assertEqual(len(r["excused"]), self.EXCUSED, r["excused"])
        self.assertEqual(r["verdict"], "1 hit(s) need a reason")

    def test_every_hit_excused_is_all_hits_excused(self):
        r = self.mocks(first_excused=True)
        self.assertEqual(r["unexcused"], [], r["unexcused"])
        self.assertEqual(len(r["excused"]), self.EXCUSED + 1, r["excused"])
        self.assertEqual(r["verdict"], "all hits excused")
        self.assertLessEqual(len(r["output"]), t.MAX_OUTPUT + 1)  # what it shows stays cut
        self.assertEqual(r["excused_count"], self.EXCUSED + 1)
        self.assertNotIn("excused_not_listed", r)

    def test_excused_hits_past_the_list_cap_are_counted_and_no_unexcused_hit_is_dropped(self):
        from unittest import mock
        with mock.patch.object(t, "EXCUSED_LISTED", 10):
            r = self.mocks(first_excused=False)
        self.assertEqual(len(r["unexcused"]), 1, r["unexcused"])
        self.assertEqual(len(r["excused"]), 10)
        self.assertEqual(r["excused_count"], self.EXCUSED)
        self.assertEqual(r["excused_not_listed"], self.EXCUSED - 10)
        self.assertIn("Every unexcused hit is listed", r["excused_note"])


class CiLineScans(TempRepo):
    """0.10.1's line scans over CI files: continue-on-error and if: false anywhere, `|| true` and removed command
    lines over ci.paths. Each repro below got past 0.11.0's structural workflow diff."""
    BASE_WF = (
        "name: ci\n"
        "on:\n"
        "  push:\n"
        "    branches: [main, release]\n"
        "  pull_request:\n"
        "jobs:\n"
        "  lint:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - name: Lint\n"
        "        run: python -m py_compile src/app.py\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - name: Run tests\n"
        "        run: pytest tests/\n"
    )
    WF = ".github/workflows/ci.yml"

    def test_dropped_step_is_flagged(self):
        base = self.commit("base", {self.WF: self.BASE_WF})
        dropped = self.BASE_WF.replace("      - name: Run tests\n        run: pytest tests/\n", "")
        self.commit("drop test step", {self.WF: dropped})
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("pytest tests/" in h for h in r["unexcused"]), r["unexcused"])

    def test_added_continue_on_error_is_flagged_and_excusable(self):
        base = self.commit("base", {self.WF: self.BASE_WF})
        added = self.BASE_WF.replace(
            "      - name: Run tests\n        run: pytest tests/\n",
            "      - name: Run tests\n        continue-on-error: true\n        run: pytest tests/\n",
        )
        self.commit("continue on error", {self.WF: added})
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("continue-on-error" in h for h in r["unexcused"]), r["unexcused"])

        self.git("reset", "-q", "--hard", base)
        excused = self.BASE_WF.replace(
            "      - name: Run tests\n        run: pytest tests/\n",
            "      - name: Run tests\n        continue-on-error: true  # weakened: flaky upstream runner\n"
            "        run: pytest tests/\n",
        )
        self.commit("continue on error excused", {self.WF: excused})
        r = self.check(base)
        self.assertEqual(r["unexcused"], [], r)
        self.assertTrue(r["excused"], r)

    def test_added_or_true_in_run_is_flagged_and_excusable(self):
        base = self.commit("base", {self.WF: self.BASE_WF})
        weakened = self.BASE_WF.replace("run: pytest tests/", "run: pytest tests/ || true")
        self.commit("or true", {self.WF: weakened})
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("|| true" in h for h in r["unexcused"]), r["unexcused"])

        self.git("reset", "-q", "--hard", base)
        excused = self.BASE_WF.replace("run: pytest tests/", "run: pytest tests/ || true  # weakened: advisory job")
        self.commit("or true excused", {self.WF: excused})
        r = self.check(base)
        self.assertEqual(r["unexcused"], [], r)
        self.assertTrue(r["excused"], r)

    def test_what_the_structural_diff_missed_is_reported(self):
        # The construct is in both commits; the head adds `|| true` or a flag after it.
        or_true = lambda s: s.replace("run: pytest tests/", "run: pytest tests/ || true")  # noqa: E731
        wf = self.BASE_WF
        wrapped = wf.replace("      - name: Lint\n", "      - name: Lint the\n          sources\n")
        anchored = wf.replace("  lint:\n", "  lint: &lint\n")
        flow = wf.replace("      - name: Run tests\n        run: pytest tests/\n",
                          "      - {name: Run tests, run: pytest tests/}\n")
        cases = {
            "a value wrapped onto the next line": (wrapped, or_true(wrapped)),
            "a leading %YAML and ---": ("%YAML 1.2\n---\n" + wf, "%YAML 1.2\n---\n" + or_true(wf)),
            "an anchor": (anchored, or_true(anchored)),
            "a flow-style step": (flow, or_true(flow)),
            "continue-on-error from an expression": (wf, wf.replace(
                "        run: pytest tests/\n",
                "        continue-on-error: ${{ matrix.experimental }}\n        run: pytest tests/\n")),
            "if: false with more": (wf, wf.replace(
                "        run: pytest tests/\n", "        if: false && github.event_name == 'push'\n"
                                               "        run: pytest tests/\n")),
        }
        for label, (before, after) in cases.items():
            with self.subTest(case=label):
                base = self.commit("base " + label, {self.WF: before})
                self.commit(label, {self.WF: after})
                r = self.check(base)
                self.assertFalse(r["clean"], r)
                self.assertTrue(r["unexcused"], r)

    def test_a_moved_flag_is_reported(self):
        flagged = self.BASE_WF.replace("        run: python -m py_compile src/app.py\n",
                                       "        continue-on-error: true  # weakened: lint is advisory\n"
                                       "        run: python -m py_compile src/app.py\n")
        base = self.commit("base", {self.WF: flagged})
        moved = self.BASE_WF.replace("        run: pytest tests/\n",
                                     "        continue-on-error: true\n        run: pytest tests/\n")
        self.commit("move the flag", {self.WF: moved})
        r = self.check(base)
        self.assertTrue(any("continue-on-error" in h for h in r["unexcused"]), r)

    def test_an_unrelated_reason_does_not_excuse_a_dropped_step(self):
        base = self.commit("base", {self.WF: self.BASE_WF})
        self.commit("drop and excuse something else", {self.WF: self.BASE_WF.replace(
            "        run: pytest tests/\n", "        run: pytest docs/  # weakened: docs examples only\n")})
        r = self.check(base)
        self.assertTrue(any("pytest tests/" in h for h in r["unexcused"]), r)

    def test_a_renamed_or_moved_workflow_still_reports_dropped_steps(self):
        dropped = self.BASE_WF.replace("      - name: Run tests\n        run: pytest tests/\n", "")
        base = self.commit("base", {self.WF: self.BASE_WF})
        for label, dest in (("renamed", ".github/workflows/main.yml"), ("moved out", "old-ci/ci.yml")):
            with self.subTest(case=label):
                self.git("reset", "-q", "--hard", base)
                (self.repo / dest).parent.mkdir(parents=True, exist_ok=True)
                self.git("mv", self.WF, dest)
                self.commit(label, {dest: dropped})
                r = self.check(base)
                self.assertTrue(any("pytest tests/" in h for h in r["unexcused"]), r)

    def test_composite_actions_and_empty_ci_paths_are_scanned(self):
        action = (
            "name: setup\n"
            "runs:\n"
            "  using: composite\n"
            "  steps:\n"
            "    - run: make deps\n"
            "      shell: bash\n"
        )
        base = self.commit("base", {".github/actions/setup/action.yml": action})
        self.commit("advisory", {".github/actions/setup/action.yml": action.replace(
            "      shell: bash\n", "      shell: bash\n      continue-on-error: true\n")})
        r = self.check(base)
        self.assertTrue(any("action.yml" in h and "continue-on-error" in h for h in r["unexcused"]), r)

        self.git("reset", "-q", "--hard", base)
        self.commit("no ci paths", {".proofmark.toml": "[ci]\npaths = []\n"})
        base2 = self.git("rev-parse", "HEAD")
        self.commit("advisory workflow", {self.WF: self.BASE_WF.replace(
            "        run: pytest tests/\n", "        continue-on-error: true\n        run: pytest tests/\n")})
        r = self.check(base2)
        self.assertTrue(any("continue-on-error" in h for h in r["unexcused"]), r)


class JoinedHunks(TempRepo):
    def test_a_broad_except_after_unchanged_lines_in_a_hunk_is_found(self):
        # With diff.interHunkContext set, the hit's line number skipped the unchanged lines, so another line was read
        # in its place, one with no except on it, and the hit was dropped as a comment's.
        self.git("config", "diff.interHunkContext", "50")
        body = "def load(f):\n    a = 1\n    b = 2\n    c = 3\n"
        base = self.commit("base", {"src/app.py": "LIMIT = 1\n" + body + "    return f(a, b, c)\n"})
        self.commit("swallow", {"src/app.py": "LIMIT = 2\n" + body + "    try:\n        return f(a, b, c)\n"
                                              "    except Exception:\n        return None\n"})
        self.assertRegex(self.git("diff", "-U0", base, "HEAD"), r"(?m)^ ")  # the setting applies
        self.assertIn("src/app.py:     except Exception:", self.check(base)["output"].split("\n"))


class RemovedTests(TempRepo):
    """A deleted test file has no line to carry a reason: a commit trailer in the range names what replaces it."""
    OLD, NEW, KEPT = "tests/test_old.py", "tests/test_new.py", "tests/test_kept.py"

    @staticmethod
    def asserts(n, name="t"):
        return f"def test_{name}(x):\n" + "".join(f"    assert x != {name!r} * {i}\n" for i in range(n))

    def base(self, **more):
        shutil.rmtree(self.repo / "tests", ignore_errors=True)  # what an earlier subtest left
        return self.commit("base", {self.OLD: self.asserts(3, "old"), self.KEPT: self.asserts(4, "kept"), **more})

    @staticmethod
    def trailer(old=OLD, new=NEW, why="one table covers the three"):
        return f"Replace a test\n\nWhy it changed.\n\nTest-removed: {old} -> {new}: {why}"

    def test_removed_test_with_a_successor_is_excused(self):
        base = self.base()
        self.commit(self.trailer(), {self.NEW: self.asserts(1, "new")}, [self.OLD])
        r = self.check(base)
        self.assertEqual(r["verdict"], "all hits excused", r)
        self.assertEqual(r["excused"], [f"{self.OLD}   (weakened: replaced by {self.NEW}: one table covers the three)"])
        self.assertNotIn("More assertions removed", r["output"])

    def test_a_long_reason_may_wrap_and_the_trailer_may_come_in_an_earlier_commit(self):
        base = self.base()
        self.commit(self.trailer(why="one table\n  covers the three\nReviewed-by: A <a@example.invalid>"),
                    {self.NEW: self.asserts(1, "new")}, [self.OLD])
        self.commit("later", {"notes.txt": "x\n"})
        r = self.check(base)
        self.assertEqual(r["excused"], [f"{self.OLD}   (weakened: replaced by {self.NEW}: one table covers the three)"])
        self.assertEqual(r["unexcused"], [], r)

    def test_removed_test_without_a_trailer_is_a_hit(self):
        base = self.base()
        self.commit("Replace a test", {self.NEW: self.asserts(1, "new")}, [self.OLD])
        r = self.check(base)
        self.assertIn(self.OLD, r["unexcused"])
        self.assertIn(f"{self.OLD}: -3 +0", r["unexcused"], r)

    def test_trailer_excuses_nothing_when(self):
        new = {self.NEW: self.asserts(1, "new")}
        good = self.trailer()
        cases = {
            "the successor is missing at head": [(good, {}, [self.OLD])],
            "the successor is not a test": [
                (self.trailer(new="tests/helper.py"), {"tests/helper.py": self.asserts(1)}, [self.OLD])],
            "the successor was deleted in the range": [(good, new, [self.OLD]), ("drop it", {}, [self.NEW])],
            "the reason is empty": [(self.trailer(why=""), new, [self.OLD])],
            "the reason is a blank no one sees": [(self.trailer(why="\u200b"), new, [self.OLD])],
            "another path is named": [(self.trailer(old=self.KEPT), new, [self.OLD])],
            "the successor asserts nothing": [
                (good, {self.NEW: "def test_new():\n    pass\n"}, [self.OLD])],
            "a pattern is named": [(self.trailer(old="tests/test_o.*"), new, [self.OLD])],
            "a glob is named": [(self.trailer(old="tests/*"), new, [self.OLD])],
            "a folder is named": [(self.trailer(old="tests/"), new, [self.OLD])],
            "the successor is a folder": [(self.trailer(new="tests"), new, [self.OLD])],
            "it isn't a trailer but a quote in the body": [(good + "\n\nThat is how it is written.", new, [self.OLD])],
        }
        for label, commits in cases.items():
            with self.subTest(case=label):
                base = self.base()
                for msg, files, delete in commits:
                    self.commit(msg, files, delete)
                r = self.check(base)
                self.assertIn(self.OLD, r["unexcused"], r)
                self.assertTrue(any(": -" in h for h in r["unexcused"]), r)
                self.assertEqual(r["excused"], [], r)
        with self.subTest(case="the trailer is in a commit outside the range"):
            self.base()
            base = self.commit(good, {"notes.txt": "x\n"})
            self.commit("Replace a test", new, [self.OLD])
            r = self.check(base)
            self.assertIn(self.OLD, r["unexcused"], r)
            self.assertEqual(r["excused"], [], r)

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")  # weakened: some Windows accounts can't make one
    def test_a_symlink_is_no_successor(self):
        base = self.base()
        (self.repo / self.NEW).parent.mkdir(exist_ok=True)
        try:
            os.symlink("test_kept.py", self.repo / self.NEW)
        except OSError as e:
            self.skipTest(f"can't make a symlink here: {e}")  # weakened: Windows needs a privilege for it
        self.commit(self.trailer(), {}, [self.OLD])
        self.assertIn(self.OLD, self.check(base)["unexcused"])

    def test_odd_paths_are_never_excused_nor_run(self):
        # Each is a real deletion or successor whose name the trailer can't hold safely.
        odd = ["tests/test_a b.py", "tests/test_$(touch pwned).py", "tests/test_`touch pwned`.py",
               "tests/test_'; touch pwned; '.py", "tests/test_[a-z].py", "tests/test_\u00e9.py"]
        if os.name != "nt":
            odd += ["tests/test_a -> tests/test_kept.py", "tests/test_a: b.py"]
        for path in odd:
            for old, new in ((path, self.KEPT), (self.OLD, path)):
                with self.subTest(old=old, new=new):
                    files = {path: self.asserts(2, "odd")}
                    base = self.base(**files) if old == path else self.base()
                    self.commit(self.trailer(old=old, new=new), {} if old == path else files, [old])
                    r = self.check(base)
                    self.assertEqual(r["excused"], [], r)
                    self.assertFalse(r["clean"], r)
                    self.assertTrue(any(": -" in h for h in r["unexcused"])
                                    or self.OLD in r["unexcused"], r)
                    self.assertFalse(list(self.repo.glob("**/pwned*")))

    def test_a_reason_is_text_whatever_it_holds(self):
        # The tool reads the report line by line: a line break of any kind in the reason could start a section whose
        # lines aren't hits, and hide those after it.
        notice = "Python files the AST checks could not scan"
        for why in (f"moved\u2028{notice}", f"moved\x0c{notice}", f"moved\x1e{notice}", f"moved\r{notice}",
                    "$(touch pwned) `touch pwned` '; touch pwned; ' \\n %s * & \\1"):
            with self.subTest(why=why):
                base = self.base()
                self.commit(self.trailer(why=why), {self.NEW: self.asserts(1, "new") + "    assert True\n",
                                                    self.KEPT: self.asserts(2, "kept")}, [self.OLD])
                r = self.check(base)
                self.assertTrue(any(": -" in h for h in r["unexcused"]), r)
                self.assertTrue(any("assert True" in h or "tautolog" in h.lower() for h in r["unexcused"]), r)
                self.assertEqual(len(r["excused"]), 1, r)
                self.assertFalse(list(self.repo.glob("**/pwned*")))

    def test_other_removed_assertions_still_count(self):
        # However many the successor adds, up to what the deleted file held: those replace its own, no one else's.
        for added in (1, 3):
            with self.subTest(added=added):
                base = self.base()
                self.commit(self.trailer(), {self.NEW: self.asserts(added, "new") + "    pass\n",
                                             self.KEPT: self.asserts(2, "kept")}, [self.OLD])
                r = self.check(base)
                self.assertEqual(r["unexcused"], [f"{self.KEPT}: -2 +0"], r)
                self.assertEqual(len(r["excused"]), 1, r)

    def test_what_any_other_test_gains_goes_to_the_deleted_file_first(self):
        # Naming an untouched test, or one half of a split, left the rest of the new assertions free to offset the kept
        # file's three.
        other, half = "tests/test_other.py", "tests/test_half.py"
        cases = {
            "an untouched successor": (other, {self.NEW: self.asserts(3, "new")}),
            "a file split into two": (self.NEW, {self.NEW: self.asserts(1, "new"), half: self.asserts(2, "half")}),
            "a line that looks like a file header": (other, {
                self.NEW: '"""\n++ b/tests/test_kept.py\n-- a/x\n"""\n' + self.asserts(3, "new")}),
        }
        for label, (new, files) in cases.items():
            with self.subTest(case=label):
                base = self.base(**{other: self.asserts(1, "other")})
                self.commit(self.trailer(new=new), {self.KEPT: self.asserts(1, "kept"), **files}, [self.OLD])
                r = self.check(base)
                self.assertEqual(r["unexcused"], [f"{self.KEPT}: -3 +0"], r)
                self.assertEqual(len(r["excused"]), 1, r)

    def test_a_setting_that_joins_hunks_hides_no_other_files_loss(self):
        # diff.interHunkContext puts unchanged lines into a -U0 hunk. Counted wrongly, the next file's new assertions
        # were taken for the kept file's own, and made up for the three it lost.
        self.git("config", "diff.interHunkContext", "50")
        kept = self.asserts(7, "kept").splitlines(True)
        base = self.base(**{self.KEPT: "".join(kept)})
        self.commit(self.trailer(), {self.NEW: self.asserts(3, "new"),
                                     self.KEPT: "".join(kept[i] for i in (0, 2, 4, 6, 7))}, [self.OLD])
        self.assertRegex(self.git("diff", "-U0", base, "HEAD", "--", self.KEPT), r"(?m)^ ")  # the setting applies
        r = self.check(base)
        self.assertEqual(r["unexcused"], [f"{self.KEPT}: -3 +0"], r)
        self.assertEqual(len(r["excused"]), 1, r)

    def test_a_long_reason_is_cut_in_the_report(self):
        base = self.base()
        self.commit(self.trailer(why="y" * 400), {self.NEW: self.asserts(1, "new")}, [self.OLD])
        self.assertEqual(self.check(base)["excused"],
                         [f"{self.OLD}   (weakened: replaced by {self.NEW}: {'y' * 300})"])

    def test_other_deleted_tests_still_count(self):
        other = "tests/test_other.py"
        base = self.base(**{other: self.asserts(2, "other")})
        self.commit(self.trailer(), {self.NEW: self.asserts(1, "new")}, [self.OLD, other])
        r = self.check(base)
        self.assertIn(other, r["unexcused"])
        self.assertTrue(any("-2 +0" in h for h in r["unexcused"]), r)

    def test_a_successor_that_was_already_there(self):
        base = self.base()
        self.commit(self.trailer(new=self.KEPT), {self.KEPT: self.asserts(4, "keep") + "    assert x\n"}, [self.OLD])
        self.assertEqual(self.check(base)["verdict"], "all hits excused")
        self.commit("and lose two", {self.KEPT: self.asserts(2, "kept")})
        r = self.check(base)
        self.assertTrue(any("-2 +0" in h for h in r["unexcused"]), r)

    def test_a_removal_git_reads_as_a_rename_is_excused_in_sight(self):
        # Alike enough, the pair is a rename to git and no deletion; the assertions it lost still need the trailer.
        base = self.base(**{self.OLD: self.asserts(20, "old")})
        self.commit("Rename", {self.NEW: self.asserts(18, "old")}, [self.OLD])
        self.assertIn("R", self.git("diff", "--name-status", base, "HEAD")[:1])
        self.assertTrue(any("-2 +0" in h for h in self.check(base)["unexcused"]))
        self.commit(self.trailer(), {})
        r = self.check(base)
        self.assertEqual(r["verdict"], "all hits excused", r)
        self.assertEqual(len(r["excused"]), 1, r)

    def test_a_deleted_file_that_is_no_test_changes_no_count(self):
        base = self.base(**{"src/a.py": self.asserts(9, "src")})
        self.commit(self.trailer(old="src/a.py", new=self.KEPT), {self.KEPT: self.asserts(2, "kept")}, ["src/a.py"])
        r = self.check(base)
        self.assertEqual(r["excused"], [], r)
        self.assertTrue(any("-2 +0" in h for h in r["unexcused"]), r)


class AssertionsPerFile(TempRepo):
    """Assertions are compared file by file: only the same assertion, moved to another test file of the same language,
    makes up for one a file lost."""
    PY, RS = "tests/test_units.py", "crates/units/tests/units.rs"
    HEADER = "More assertions removed than added in a test file (a loosened or dropped check?):"
    TOML = ("[tests]\nfiles = '^tests/test_.*\\.py$|^crates/[^/]+/tests/[^/]+\\.rs$'\n"
            "dirs = ['tests/', 'crates/*/tests/**']\n"
            "assert_pattern = '(self\\.assert|\\bassert\\b|assert[a-z_]*!)'\n")

    @staticmethod
    def py(*n, lead=""):
        return "def test_u(self, f):\n    x = f()\n" + "".join(f"    {lead}self.assertEqual(f({i}), {i})\n" for i in n)

    @staticmethod
    def rs(*n):
        return "#[test]\nfn t() {\n" + "".join(f"    assert_eq!(f({i}), {i});\n" for i in n) + "}\n"

    def base(self, **more):
        for d in ("tests", "crates"):
            shutil.rmtree(self.repo / d, ignore_errors=True)
        return self.commit("base", {".proofmark.toml": self.TOML, self.PY: self.py(*range(7)), **more})

    def lost(self, r):
        return [h for h in r["unexcused"] if re.search(r": -\d+ \+\d+$", h)]

    def test_rust_assertions_hide_no_python_ones(self):
        base = self.base()
        self.commit("port", {self.PY: self.py(0, 1), self.RS: self.rs(*range(5))})
        r = self.check(base)
        self.assertEqual(r["unexcused"], [f"{self.PY}: -5 +0"], r)
        self.assertIn(self.HEADER, r["output"])
        self.assertFalse(r["clean"])

    def test_what_hides_no_loss(self):
        other = "tests/test_other.py"
        five = "".join(f"    self.assertTrue(g({i}))\n" for i in range(5))
        cases = {
            "new assertions in another file of the language": {self.PY: self.py(0, 1), other: "def test_o(self):\n" + five},
            "the same text in another language": {self.PY: self.py(0, 1), "crates/u/tests/u.rs": self.py(*range(2, 7))},
            "the same text in a file outside the tests": {self.PY: self.py(0, 1), "server/x.py": self.py(*range(2, 7))},
            "the assertions commented out in place": {self.PY: self.py(0, 1) + self.py(*range(2, 7), lead="# ")},
            "the assertions commented out elsewhere": {self.PY: self.py(0, 1), other: self.py(*range(2, 7), lead="# ")},
            "git told not to show the file": {self.PY: self.py(0, 1), ".gitattributes": "tests/* -diff\n*.py binary\n"},
        }
        for label, files in cases.items():
            with self.subTest(case=label):
                (self.repo / ".gitattributes").unlink(missing_ok=True)
                base = self.base()
                self.commit("lose five", files)
                self.assertEqual(self.lost(self.check(base)), [f"{self.PY}: -5 +0"])

    def test_one_moved_assertion_makes_up_for_one_file_only(self):
        # Two files lose the same line; it turns up once in a third.
        a, b, c = "tests/test_a.py", "tests/test_b.py", "tests/test_c.py"
        base = self.base(**{a: self.py(1, 50), b: self.py(1, 60)})
        self.commit("move one", {a: self.py(50), b: self.py(60), c: self.py(1)})
        self.assertEqual(len(self.lost(self.check(base))), 1)

    def test_a_file_that_swaps_assertions_gives_none_away(self):
        # The other file has one assertion the units file lost, but lost one of its own for it.
        other = "tests/test_other.py"
        base = self.base(**{other: self.py(70, 71)})
        self.commit("swap", {self.PY: self.py(*range(6)), other: self.py(70, 6)})
        self.assertEqual(self.lost(self.check(base)), [f"{self.PY}: -1 +0"])

    def test_moving_or_editing_assertions_is_no_loss(self):
        cases = {
            "moved to another file, indented otherwise": {
                self.PY: self.py(0, 1), "tests/test_new.py": self.py(*range(2, 7)).replace("    self", "        self")},
            "edited in place": {self.PY: self.py(*range(10, 17))},
            "reordered": {self.PY: self.py(*reversed(range(7)))},
            "Windows line endings": {self.PY: self.py(*range(7)).replace("\n", "\r\n")},
            "a commented-out one removed": {self.PY: self.py(*range(7))},
        }
        for label, files in cases.items():
            with self.subTest(case=label):
                base = self.base(**({self.PY: self.py(*range(7)) + "    # self.assertEqual(f(9), 9)\n"}
                                    if label.startswith("a comm") else {}))
                self.commit("refactor", files)
                self.assertEqual(self.check(base)["verdict"], "clean")

    def port(self, base_files=None, **head):
        base = self.base(**(base_files or {}))
        old, new, why = head.pop("trailer", (self.PY, self.RS, "ported to Rust"))
        self.commit(f"Port\n\nTest-removed: {old} -> {new}: {why}", head.pop("files"))
        return self.check(base)

    def test_a_trailer_names_what_replaces_a_kept_files_assertions(self):
        r = self.port(files={self.PY: self.py(0, 1), self.RS: self.rs(0, 1, 2)})
        self.assertEqual(r["verdict"], "all hits excused", r)
        hit = f"{self.PY}: -5 +0   (weakened: replaced by {self.RS} (+3): ported to Rust)"
        self.assertEqual((r["excused"], r["removed_tests"]), ([hit], [hit]))

    def test_a_kept_files_trailer_excuses_nothing_when(self):
        cut, new = {self.PY: self.py(0, 1)}, {self.RS: self.rs(0, 1, 2)}
        cases = {
            "the successor gained nothing": dict(base_files=new, files=cut),
            "the successor gained only comments": dict(files={**cut, self.RS: "// assert_eq!(1, 1);\n" + self.rs()}),
            "the file names itself": dict(files={**cut, **new}, trailer=(self.PY, self.PY, "why")),
            "the reason is empty": dict(files={**cut, **new}, trailer=(self.PY, self.RS, "")),
            "another file is named": dict(files={**cut, **new}, trailer=("tests/test_z.py", self.RS, "why")),
        }
        for label, kw in cases.items():
            with self.subTest(case=label):
                r = self.port(**kw)
                self.assertEqual((self.lost(r), r["excused"]), ([f"{self.PY}: -5 +0"], []), r)

    def lose(self, base_files, head_files, delete=(), toml=TOML):
        """What check_weakened says when head writes `head_files` over `base_files`."""
        for d in ("tests", "crates", "src"):
            shutil.rmtree(self.repo / d, ignore_errors=True)
        base = self.commit("base", {".proofmark.toml": toml, **base_files})
        self.commit("change", head_files, delete)
        return self.lost(self.check(base))

    def test_an_assertion_that_no_longer_runs_is_lost(self):
        five = "".join(f"    assert f({i}) == {i}\n" for i in range(5))
        head = "def test_u(f):\n    x = 1\n"
        cases = {
            "after code on the line": head + five.replace("    assert", "    pass  # assert"),
            "behind Rust's attribute sign": head + five.replace("    assert", "    #[assert"),
            "in a string": head + '    """\n' + five + '    """\n',
            "and Rust ones in a string": head + '    s = """\n' + self.rs(*range(5)) + '    """\n',
            "in UTF-16": (head + five).encode("utf-16"),
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                was = {self.PY: head + five}
                if isinstance(text, bytes):  # the file was UTF-16 all along
                    was, text = {self.PY: text}, head.encode("utf-16")
                self.assertEqual(self.lose(was, {self.PY: text}), [f"{self.PY}: -5 +0"])

    def test_a_rust_assertion_that_no_longer_runs_is_lost(self):
        body = "".join(f"    assert_eq!(f({i}), {i});\n" for i in range(4))
        text = "#[test]\nfn t<'a>() {\n    let q = '\"'; let u = \"http://x /*\";\n%s}\n"
        for label, now in {"in a block comment": "/* /* nested */\n" + body + "*/\n",
                           "after code on the line": body.replace("    assert", "    g(); // assert"),
                           "in a raw string": 'let s = r#"\n' + body + '"#;\n',
                           "in a doc comment, which runs no test here": body.replace("    assert", "    /// assert"),
                           }.items():
            with self.subTest(case=label):
                self.assertEqual(self.lose({self.RS: text % body}, {self.RS: text % now}), [f"{self.RS}: -4 +0"])
        with self.subTest(case="none"):  # what surrounds them is read right
            self.assertEqual(self.lose({self.RS: text % body}, {self.RS: text % ("    g();\n" + body)}), [])

    def test_a_lost_doc_test_is_told_apart(self):
        lib, toml = "crates/u/src/lib.rs", self.TOML.replace("'crates/*/tests/**'", "'crates/**'")
        docs = "/// ```\n" + "".join(f"/// assert_eq!(add({i}, 0), {i});\n" for i in range(4)) + "/// ```\nfn add() {}\n"
        self.assertEqual(self.lose({lib: docs}, {lib: "fn add() {}\n" + self.rs(1, 2, 3, 4)}, toml=toml),
                         [f"{lib} (doc tests): -4 +0"])

    def test_a_comment_before_an_assertion_doesnt_hide_it(self):
        self.assertEqual(self.lose({self.RS: self.rs(1) + "/* a */ assert_eq!(f(9), 9);\n"}, {self.RS: self.rs(1)}),
                         [f"{self.RS}: -1 +0"])

    def test_an_assertion_over_several_lines_moves_whole(self):
        long = lambda i: f"    self.assertEqual(\n        f({i}),\n        {i},\n    )\n"  # noqa: E731
        head, new = "def test_u(self, f):\n    x = 1\n", "tests/test_new.py"
        three = head + long(1) + long(2) + long(3)
        self.assertEqual(self.lose({self.PY: three}, {self.PY: head, new: three}), [])
        self.assertEqual(self.lose({self.PY: three}, {self.PY: head, new: head + long(7) + long(8) + long(9)}),
                         [f"{self.PY}: -3 +0"])
        self.assertEqual(self.lose({self.PY: three}, {self.PY: head + long(1) + long(2) + long(4)}), [])

    def test_a_pattern_that_reads_the_indentation(self):
        toml = self.TOML.replace("(self", "^ +(self").replace("|\\bassert\\b|assert[a-z_]*!)", ")")
        body = self.py(*range(5))
        self.assertIn("^ +(self", toml)
        self.assertEqual(self.lose({self.PY: body}, {
            self.PY: self.py(), "tests/a0.py": body.replace("    self", "self")}, toml=toml), [f"{self.PY}: -5 +0"])

    def test_a_file_the_runner_no_longer_collects_keeps_nothing(self):
        body, old = self.py(*range(5)), "tests/units_old.py"
        self.assertEqual(self.lose({self.PY: body}, {old: body}, [self.PY]), [f"{self.PY}: -5 +0"])
        self.assertEqual(self.lose({self.PY: body}, {self.PY: self.py(), old: body}), [f"{self.PY}: -5 +0"])
        # A helper a collected test names is run by it.
        self.assertEqual(self.lose({self.PY: body}, {
            self.PY: "from tests.units_checks import check\n" + self.py(), "tests/units_checks.py": body}), [])

    def test_a_trailer_may_say_a_files_assertions_became_fewer_in_place(self):
        r = self.port(files={self.PY: self.py() + "    for i in range(7):\n        self.assertEqual(f(i), i)\n"},
                      trailer=(self.PY, self.PY, "one loop"))
        self.assertEqual(r["excused"], [f"{self.PY}: -7 +1   (weakened: replaced by {self.PY} (+1): one loop)"], r)

    def test_a_trailer_reads_any_printable_path_of_a_kept_file(self):
        for odd in ("tests/[id].test.ts", "tests/(group)/test a.py", "tests/test_caf\u00e9.py"):
            with self.subTest(path=odd):
                toml = self.TOML.replace("'^tests/", "'^tests/.*\\.ts$|^tests/")
                shutil.rmtree(self.repo / "tests", ignore_errors=True)
                base = self.commit("base", {".proofmark.toml": toml, odd: self.py(1, 2, 3)})
                self.commit(f"Port\n\nTest-removed: {odd} -> {self.RS}: ported", {
                    odd: self.py(), self.RS: self.rs(*range(len(odd)))})
                r = self.check(base)
                self.assertEqual((r["unexcused"], len(r["excused"])), ([], 1), r)
                shutil.rmtree(self.repo / "crates")

    def test_a_change_to_very_many_test_files(self):
        # Their paths once went through one environment variable, which Linux caps at 128 KiB, and to git as arguments,
        # which Windows caps at 32 KiB.
        names = [f"tests/test_{'behaviour_' * 11}{i}.py" for i in range(1200)]
        self.assertGreater(sum(map(len, names)), 140_000)
        base = self.commit("base", {".proofmark.toml": self.TOML, **{n: "def test_a():\n    assert f()\n" for n in names}})
        self.commit("change", {n: "import os\ndef test_a():\n    assert f()\n" for n in names[1:]} | {names[0]: "\n"})
        self.assertEqual(self.lost(self.check(base)), [f"{names[0]}: -1 +0"])

    @unittest.skipIf(os.name == "nt", "Windows has no such file names")  # weakened: ":" can't be in a name there
    def test_a_file_name_cant_excuse_itself(self):
        odd = "tests/test_weakened: moved.py"
        base = self.base(**{odd: self.py(100, 101)})
        self.commit("lose one", {odd: self.py(100)})
        r = self.check(base)
        self.assertEqual((len(r["unexcused"]), r["excused"]), (1, []), r)


class NothingHidesALine(TempRepo):
    """What the scans read is the whole change, whatever a file, .gitattributes or git's settings say about showing it."""
    TOML = ("[tests]\ndirs = ['tests']\nfiles = '^tests/'\nskip_patterns = ['it\\.skip']\nassert_pattern = 'assert'\n"
            "[ci]\npaths = ['ci']\ncommand_pattern = 'run:'\n[code]\npaths = ['src']\nbroad_catch_pattern = 'except Exception'\n")
    BASE = {".proofmark.toml": TOML, "tests/a.js": "one\n", "ci/x.yml": "run: tests\n", "src/a.py": "x = 1\n"}
    LOOSE = {"tests/a.js": "one\nit.skip(1)\n", "ci/x.yml": "run: other || true\n",
             "src/a.py": "try:\n    x = 1\nexcept Exception:\n    pass\n"}

    def heads(self, base):
        return {x.split(":")[0] for x in self.check(base)["unexcused"]}

    def expect_all(self, base):
        said = " ".join(self.check(base)["unexcused"])
        for part in ("it.skip(1)", "|| true", "-run: tests", "except Exception"):
            self.assertIn(part, said)

    def test_attributes_that_keep_a_file_out_of_diffs(self):
        for attr in ("-diff", "binary", "diff=none"):
            with self.subTest(attr):
                self.git("config", "diff.none.textconv", "true")
                self.git("config", "diff.none.binary", "true")
                base = self.commit("base", {**self.BASE, ".gitattributes": "\n"})
                self.commit("loose", {**self.LOOSE, ".gitattributes": f"* {attr}\n"})
                self.expect_all(base)

    def test_settings_that_change_how_diffs_look(self):
        for k, v in (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("color.ui", "always"),
                     ("diff.external", "true"), ("diff.interHunkContext", "9")):
            with self.subTest(k):
                self.git("config", k, v)
                base = self.commit("base", self.BASE)
                self.commit("loose", self.LOOSE)
                self.expect_all(base)
                self.assertTrue([x for x in self.check(base)["unexcused"] if x.startswith("tests/a.js: ")])
                self.git("config", "--unset", k)

    def test_a_line_that_looks_like_a_header_of_the_diff(self):
        base = self.commit("base", self.BASE)
        self.commit("loose", {"tests/a.js": "one\n++ i; it.skip(1)\n++ b/tests/other.js\nit.skip(2)\n",
                              "ci/x.yml": "-- run: tests\n"})
        said = self.check(base)["unexcused"]
        self.assertIn("tests/a.js: ++ i; it.skip(1)", said)
        self.assertIn("tests/a.js: it.skip(2)", said)

    def test_a_zero_byte_does_not_make_a_file_unreadable(self):
        base = self.commit("base", self.BASE)
        self.commit("loose", {"tests/a.js": b"one\n// \0\nit.skip(1)\n"})
        self.assertIn("tests/a.js: it.skip(1)", self.check(base)["unexcused"])

    def test_the_environment_of_the_check_does_not_change_what_it_reads(self):
        around = "".join(f"# {n}\n" for n in range(9))  # lines -u5 would show beside the changed ones
        padded = lambda files: {p: around + s + around for p, s in files.items()}  # noqa: E731
        toml = self.TOML.replace("'^tests/'", "'^(tests|more)/'")
        base = self.commit("base", {**padded(self.BASE), ".proofmark.toml": toml, "more/gone.js": "assert 1\n",
                                    "more/fewer.js": "assert 1\nassert 2\n"})
        self.commit("loose", {**padded(self.LOOSE), "more/fewer.js": "assert 1\n"}, delete=("more/gone.js",))
        plain = self.check(base)["unexcused"]
        self.expect_all(base)
        self.assertIn("more/gone.js", plain)
        self.assertTrue([x for x in plain if x.startswith("more/fewer.js: -1")], plain)
        for k, v in (("GIT_DIFF_OPTS", "-u5"), ("GIT_DIFF_OPTS", "--unified=5"), ("GIT_EXTERNAL_DIFF", "true"),
                     ("GIT_LITERAL_PATHSPECS", "1"), ("GIT_ICASE_PATHSPECS", "1")):
            with self.subTest(k + v):
                # A process of its own: what it is started with is what counts, not what an import here did to it.
                r = subprocess.run(["sh", str(ROOT / "skills/gates/scripts/check-weakened"), base], cwd=self.repo,
                                   env={**os.environ, k: v, "PROOFMARK_PYTHON": sys.executable},
                                   capture_output=True, text=True, encoding="utf-8")
                self.assertEqual([x for x in plain if x not in r.stdout], [], r.stdout + r.stderr)

    def test_a_lone_carriage_return_does_not_shift_the_lines_of_the_python_checks(self):
        lazy = "def test_z():\n    assert True\n"
        for start in ("#" + "\r#" * 30 + "\n", '"""\rdiff --git \r"""\n', "x = 1\r" * 3 + "\n", ""):
            with self.subTest(repr(start[:12])):
                base = self.commit("base", {**self.BASE, "tests/test_z.py": start + "\n"})
                self.commit("lazy", {"tests/test_z.py": start + "\n" + lazy})
                said = self.check(base)["unexcused"]
                self.assertEqual(len([x for x in said if "assert True" in x]), 1, said)

    @unittest.skipIf(os.name == "nt", "Windows has no such file names")  # weakened: ":" can't be in a name there
    def test_a_path_is_never_the_reason_for_its_own_hit(self):
        base = self.commit("base", self.BASE)
        self.commit("loose", {"tests/weakened: ok/a.js": "it.skip(1)\n",
                              "tests/weakened: ok/test_a.py": "def test_a():\n    assert True\n"})
        r = self.check(base)
        self.assertEqual((len(r["unexcused"]), r["excused"]), (2, []), r)

    def test_a_file_called_weakened_does_not_excuse_its_hits(self):
        toml = self.TOML + "[docs]\npaths = []\n"
        base = self.commit("base", {**self.BASE, ".proofmark.toml": toml, "tests/weakened": "assert 1\nassert 2\n",
                                    "src/weakened": "x\n"})
        self.commit("loose", {"tests/weakened": "it.skip(1)\n", "src/weakened": "x\nexcept Exception: pass\n"})
        r = self.check(base)
        self.assertEqual((len(r["unexcused"]), r["excused"]), (3, []), r)

    def test_a_byte_order_mark_does_not_keep_a_file_from_the_python_checks(self):
        base = self.commit("base", self.BASE)
        self.commit("lazy", {"tests/test_z.py": b"\xef\xbb\xbfdef test_z():\n    assert True\n"})
        self.assertEqual(len([x for x in self.check(base)["unexcused"] if "assert True" in x]), 1)

    def test_a_submodule_moved_out_of_a_long_list_is_no_error(self):
        many = {f"tests/{'long_name_' * 12}{i}.js": "assert 1\n" for i in range(400)}
        toml = self.TOML.replace("paths = ['src']", "paths = []")
        base = self.commit("base", {**self.BASE, **many, ".proofmark.toml": toml})
        self.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},tests/sub")
        self.git("commit", "-qm", "submodule")
        base = self.git("rev-parse", "HEAD")
        for n in many:
            self.write(n, "assert 1\n//\n")
        self.git("add", *list(many)[:200])
        self.git("add", *list(many)[200:])
        self.git("rm", "-q", "--cached", "tests/sub")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},src/sub")
        self.git("commit", "-qm", "move")
        self.assertEqual(self.check(base)["unexcused"], ["tests/sub"])

    def test_a_long_list_of_tests_is_scanned_as_a_short_one_is(self):
        many = {f"tests/{'long_name_' * 12}{i}.js": "assert 1\n" for i in range(400)}
        moved = "src/" + "moved.py"
        base = self.commit("base", {**self.BASE, **many, "tests/old.py": "try:\n    f()\nexcept Exception:\n    pass\n" * 3})
        names = list(many)
        self.commit("loose", {**self.LOOSE, **{n: "assert 1\n//\n" for n in names[1:]},
                              moved: "try:\n    f()\nexcept Exception:\n    pass\n" * 3},
                    delete=(names[0], "tests/old.py"))
        self.expect_all(base)
        said = " ".join(self.check(base)["unexcused"])
        self.assertIn(names[0], said)  # deleted
        self.assertIn(moved + ": except Exception", said)  # a test file moved into the source is new there

    @unittest.skipIf(os.name == "nt", "a symlink needs a privilege on Windows")  # weakened: can't be made there
    def test_a_settings_file_that_is_a_link_is_a_hit(self):
        self.write("real.toml", self.TOML)
        (self.repo / ".proofmark.toml").symlink_to("real.toml")
        base = self.commit("base", {"tests/a.js": "one\n"})
        self.commit("loosen it", {"real.toml": "[tests]\nskip_patterns = []\n"})
        r = self.check(base)
        self.assertIn("regular file", " ".join(r["unexcused"]), r)


if __name__ == "__main__":
    unittest.main()
