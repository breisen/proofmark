"""Tests for the Python AST pass and structural CI-YAML diff in check_weakened.
Run: `python -m unittest tests/test_weakened_ast.py`."""
import os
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
        p.write_text(text, encoding="utf-8", newline="\n")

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

        # Swallowed broad except inside a test file is also caught.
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
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("test_app.py" in h for h in r["unexcused"]), r["unexcused"])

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


class StructuralCiYamlDiff(TempRepo):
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

    def test_harmless_reformatting_and_reordering_produce_no_false_positives(self):
        base = self.commit("base", {".github/workflows/ci.yml": self.BASE_WF})
        reformatted = (
            "name: \"ci\"\n"
            "on:\n"
            "  pull_request:\n"
            "  push:\n"
            "    branches:\n"
            "      - release\n"
            "      - main\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      # Reordered keys and multiline run block; comment mentions continue-on-error: true and || true\n"
            "      - uses: actions/checkout@v5\n"
            "      - run: |\n"
            "          pytest tests/\n"
            "        name: 'Run tests'\n"
            "  lint:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@v5\n"
            "      - name: Lint\n"
            "        run: python -m py_compile src/app.py src/extra.py\n"
        )
        self.commit("reformat and reorder", {".github/workflows/ci.yml": reformatted})
        r = self.check(base)
        self.assertTrue(r["clean"], r)
        self.assertEqual(r["unexcused"], [], r)

    def test_dropped_step_is_flagged_and_excusable(self):
        base = self.commit("base", {".github/workflows/ci.yml": self.BASE_WF})
        dropped = self.BASE_WF.replace("      - name: Run tests\n        run: pytest tests/\n", "")
        self.commit("drop test step", {".github/workflows/ci.yml": dropped})
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("pytest tests/" in h for h in r["unexcused"]), r["unexcused"])

    def test_added_continue_on_error_is_flagged_and_excusable(self):
        base = self.commit("base", {".github/workflows/ci.yml": self.BASE_WF})
        added = self.BASE_WF.replace(
            "      - name: Run tests\n        run: pytest tests/\n",
            "      - name: Run tests\n        continue-on-error: true\n        run: pytest tests/\n",
        )
        self.commit("continue on error", {".github/workflows/ci.yml": added})
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("continue-on-error" in h for h in r["unexcused"]), r["unexcused"])

        self.git("reset", "-q", "--hard", base)
        excused = self.BASE_WF.replace(
            "      - name: Run tests\n        run: pytest tests/\n",
            "      - name: Run tests\n        continue-on-error: true  # weakened: flaky upstream runner\n"
            "        run: pytest tests/\n",
        )
        self.commit("continue on error excused", {".github/workflows/ci.yml": excused})
        r = self.check(base)
        self.assertEqual(r["unexcused"], [], r)
        self.assertTrue(r["excused"], r)

    def test_added_or_true_in_run_is_flagged_and_excusable(self):
        base = self.commit("base", {".github/workflows/ci.yml": self.BASE_WF})
        weakened = self.BASE_WF.replace("run: pytest tests/", "run: pytest tests/ || true")
        self.commit("or true", {".github/workflows/ci.yml": weakened})
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("|| true" in h for h in r["unexcused"]), r["unexcused"])

        self.git("reset", "-q", "--hard", base)
        excused = self.BASE_WF.replace("run: pytest tests/", "run: pytest tests/ || true  # weakened: advisory job")
        self.commit("or true excused", {".github/workflows/ci.yml": excused})
        r = self.check(base)
        self.assertEqual(r["unexcused"], [], r)
        self.assertTrue(r["excused"], r)

    def test_narrowed_triggers_are_flagged_and_excusable(self):
        base = self.commit("base", {".github/workflows/ci.yml": self.BASE_WF})
        # Dropping pull_request trigger.
        no_pr = self.BASE_WF.replace("  pull_request:\n", "")
        self.commit("drop pr trigger", {".github/workflows/ci.yml": no_pr})
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("pull_request" in h for h in r["unexcused"]), r["unexcused"])

        # Narrowing push branches from [main, release] to [main].
        self.git("reset", "-q", "--hard", base)
        narrow_br = self.BASE_WF.replace("branches: [main, release]", "branches: [main]")
        self.commit("narrow branches", {".github/workflows/ci.yml": narrow_br})
        r = self.check(base)
        self.assertFalse(r["clean"], r)
        self.assertTrue(any("release" in h for h in r["unexcused"]), r["unexcused"])

        # Narrowed trigger excused with inline `# weakened: <reason>`.
        self.git("reset", "-q", "--hard", base)
        excused_br = self.BASE_WF.replace(
            "branches: [main, release]",
            "branches: [main]  # weakened: release branch retired",
        )
        self.commit("narrow branches excused", {".github/workflows/ci.yml": excused_br})
        r = self.check(base)
        self.assertEqual(r["unexcused"], [], r)
        self.assertTrue(r["excused"], r)


if __name__ == "__main__":
    unittest.main()
