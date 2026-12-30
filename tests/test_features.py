"""Tests for the coverage ratchet (check_coverage, and check-weakened's baseline rule) and test_first, against throwaway
git repositories. Run: `python -m unittest tests/test_features.py` with the project's dependencies installed."""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import tools as t  # noqa: E402

NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
_TRUST_DIR = None
_OLD_TRUST_FILE = None
_RECEIPTS_DIR = None
_OLD_RECEIPTS_DIR = None


def setUpModule():
    """Every test here uses its own trust store and receipts dir, never the user's."""
    global _TRUST_DIR, _OLD_TRUST_FILE, _RECEIPTS_DIR, _OLD_RECEIPTS_DIR
    _TRUST_DIR = tempfile.mkdtemp(prefix="proofmark-trust-")
    _OLD_TRUST_FILE = os.environ.get(rc.TRUST_FILE_ENV)
    os.environ[rc.TRUST_FILE_ENV] = os.path.join(_TRUST_DIR, "trusted.json")
    _RECEIPTS_DIR = tempfile.mkdtemp(prefix="proofmark-receipts-")
    _OLD_RECEIPTS_DIR = os.environ.get(t.RECEIPTS_DIR_ENV)
    os.environ[t.RECEIPTS_DIR_ENV] = _RECEIPTS_DIR


def tearDownModule():
    if _OLD_TRUST_FILE is None:
        os.environ.pop(rc.TRUST_FILE_ENV, None)
    else:
        os.environ[rc.TRUST_FILE_ENV] = _OLD_TRUST_FILE
    if _OLD_RECEIPTS_DIR is None:
        os.environ.pop(t.RECEIPTS_DIR_ENV, None)
    else:
        os.environ[t.RECEIPTS_DIR_ENV] = _OLD_RECEIPTS_DIR
    shutil.rmtree(_TRUST_DIR, ignore_errors=True)
    shutil.rmtree(_RECEIPTS_DIR, ignore_errors=True)


class Repo(unittest.TestCase):
    """A throwaway repository per test."""

    def setUp(self):
        rc.clear_cache()
        self.path = Path(tempfile.mkdtemp(prefix="proofmark-features-")).resolve()
        self.addCleanup(shutil.rmtree, self.path, ignore_errors=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "tester@example.test")
        self.git("config", "user.name", "Tester")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args):
        r = subprocess.run(["git", *args], cwd=self.path, capture_output=True, text=True, check=True, **NO_WINDOW)
        return r.stdout.strip()

    def write(self, rel, text):
        p = self.path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, msg, **files):
        """Write files (keyword names use __ for /, _dot_ for a leading dot) and commit; a value of None deletes."""
        for name, text in files.items():
            rel = name.replace("__", "/").replace("_dot_", ".")
            if text is None:
                (self.path / rel).unlink()
            else:
                self.write(rel, text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def status(self):
        return self.git("status", "--porcelain")

    def worktrees(self):
        return [ln for ln in self.git("worktree", "list", "--porcelain").splitlines() if ln.startswith("worktree ")]


COV = '[coverage]\ncommand = "cat cov.txt"\n'


class CheckCoverage(Repo):
    def configure(self, toml=COV, trusted=True):
        # Trust follows the content and the store is shared by the module, so each test's file is its own.
        self.write(".proofmark.toml", f"# {self.id()}\n{toml}")
        self.commit("config")
        rc.clear_cache()
        if trusted:
            rc.trust(self.path)

    def measure(self, text, **kw):
        self.write("cov.txt", text)
        return t.check_coverage(repo=str(self.path), **kw)

    def baseline(self):
        return json.loads((self.path / ".proofmark-coverage.json").read_text(encoding="utf-8"))

    def test_off_and_quiet_without_a_command(self):
        self.commit("start", README_dot_md="x\n")
        r = t.check_coverage(repo=str(self.path))
        self.assertFalse(r["enabled"])
        self.assertNotIn("percent", r)
        self.assertFalse((self.path / ".proofmark-coverage.json").exists())

    def test_untrusted_file_is_refused_and_says_how_to_trust(self):
        self.configure(trusted=False)
        self.write("cov.txt", "TOTAL 10 1 90%\n")
        with self.assertRaises(t.ToolError) as e:
            t.check_coverage(repo=str(self.path), update=True)
        msg = str(e.exception)
        self.assertIn("untrusted", msg)
        self.assertIn("cat cov.txt", msg)
        self.assertIn(rc.load(self.path).trust_command, msg)
        self.assertFalse((self.path / ".proofmark-coverage.json").exists())

    def test_no_baseline_then_recorded(self):
        self.configure()
        r = self.measure("Name Stmts Miss Cover\nTOTAL 10 1 90%\n")
        self.assertTrue(r["passed"])
        self.assertEqual(r["percent"], 90.0)
        self.assertIsNone(r["baseline"])
        self.assertFalse(r["updated"])
        self.assertIn("no baseline yet", r["line"])
        self.assertFalse((self.path / ".proofmark-coverage.json").exists())
        r = self.measure("TOTAL 10 1 90%\n", update=True)
        self.assertTrue(r["updated"])
        b = self.baseline()
        self.assertEqual(b, {"percent": 90.0, "commit": self.git("rev-parse", "HEAD"),
                             "updated": dt.datetime.now(dt.timezone.utc).date().isoformat()})
        self.assertEqual(r["line"], "COVERAGE: 90%, no baseline yet; baseline recorded at 90% in "
                                    ".proofmark-coverage.json (commit it with the change)")

    def test_ratchet_raises_and_never_lowers(self):
        self.configure()
        self.measure("TOTAL 10 1 90%\n", update=True)
        r = self.measure("TOTAL 10 1 92.5%\n", update=True)
        self.assertTrue(r["passed"] and r["updated"])
        self.assertEqual(self.baseline()["percent"], 92.5)
        # Within the tolerance (0.1 points): passes, and the baseline stays.
        r = self.measure("TOTAL 10 1 92.4%\n", update=True)
        self.assertTrue(r["passed"])
        self.assertFalse(r["updated"])
        self.assertIn("baseline kept", r["line"])
        self.assertEqual(self.baseline()["percent"], 92.5)
        # Below it: fails with both numbers, and update doesn't lower it.
        r = self.measure("TOTAL 10 1 91%\n", update=True)
        self.assertFalse(r["passed"])
        self.assertFalse(r["updated"])
        self.assertEqual(r["percent"], 91.0)
        self.assertEqual(r["baseline"], 92.5)
        self.assertIn("91%", r["line"])
        self.assertIn("92.5%", r["line"])
        self.assertIn("below the baseline", r["line"])
        self.assertEqual(self.baseline()["percent"], 92.5)

    def test_tolerance_and_pattern_from_the_file(self):
        self.configure(COV + "tolerance = 2\npattern = 'covered: (\\d+)'\nbaseline_file = 'ci/cov.json'\n")
        self.measure("covered: 80\n", update=True)
        self.assertEqual(json.loads((self.path / "ci" / "cov.json").read_text())["percent"], 80.0)
        self.assertTrue(self.measure("covered: 78\n")["passed"])
        self.assertFalse(self.measure("covered: 77\n")["passed"])

    def test_the_last_total_counts(self):
        self.configure()
        r = self.measure("TOTAL 1 1 10%\nrerun\nTOTAL 10 1 90%\n")
        self.assertEqual(r["percent"], 90.0)

    def test_jest_summary(self):
        self.configure()
        r = self.measure("File | % Stmts | % Branch\nAll files |   85.5 |    70 |\n")
        self.assertEqual(r["percent"], 85.5)

    def test_not_measured(self):
        self.configure()
        r = self.measure("no summary here\n", update=True)
        self.assertFalse(r["passed"])
        self.assertIsNone(r["percent"])
        self.assertIn("found no total percentage", r["line"])
        self.configure(COV.replace("cat cov.txt", "cat cov.txt; exit 3"))
        r = self.measure("TOTAL 10 1 90%\n", update=True)
        self.assertFalse(r["passed"])
        self.assertEqual(r["exit"], 3)
        self.assertIn("failed (exit 3)", r["line"])
        self.assertFalse((self.path / ".proofmark-coverage.json").exists())

    @unittest.skipUnless(hasattr(os, "symlink") and os.name != "nt", "needs symlinks (POSIX)")
    def test_a_baseline_folder_that_leads_outside_the_repository_is_refused(self):
        outside = Path(tempfile.mkdtemp(prefix="proofmark-outside-"))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        os.symlink(outside, self.path / "ci")
        self.configure(COV + "baseline_file = 'ci/cov.json'\n")
        with self.assertRaises(t.ToolError) as e:
            self.measure("TOTAL 10 1 90%\n", update=True)
        self.assertIn("leads outside the repository", str(e.exception))
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_broken_baseline_is_refused(self):
        self.configure()
        for text in ("not json", '{"percent": "90"}', "[]", '{"commit": "x"}', '{"percent": NaN}',
                     '{"percent": Infinity}', '{"percent": -Infinity}'):
            with self.subTest(text=text):
                self.write(".proofmark-coverage.json", text)
                with self.assertRaises(t.ToolError) as e:
                    self.measure("TOTAL 10 1 90%\n", update=True)
                self.assertIn("isn't a coverage baseline", str(e.exception))
                self.assertEqual((self.path / ".proofmark-coverage.json").read_text(), text)


class WeakenedBaseline(Repo):
    BASE = '{"percent": 85.0, "commit": "abc", "updated": "2026-01-01"}\n'

    def setUp(self):
        super().setUp()
        self.write("app.py", "x = 1\n")
        self.write(".proofmark-coverage.json", self.BASE)
        self.base = self.commit("start")

    def check(self):
        """check_weakened with its settings-file flag set aside (these tests change .proofmark.toml on purpose; the
        flag has its own test), so each judges only the coverage ratchet."""
        r = t.check_weakened(self.base, "HEAD", repo=str(self.path))
        r["unexcused"] = [h for h in r["unexcused"] if not h.startswith(".proofmark.toml changed")]
        r["clean"] = not r["unexcused"] and not r["excused"]
        return r

    def test_lowered_baseline_is_a_hit(self):
        self.write(".proofmark-coverage.json", self.BASE.replace("85.0", "80.5"))
        self.commit("lower")
        r = self.check()
        self.assertFalse(r["clean"])
        self.assertEqual(r["unexcused"], [".proofmark-coverage.json: percent 85.0 -> 80.5"])
        self.assertIn("Coverage ratchet loosened (baseline lowered, moved or deleted, or its settings changed):",
                      r["output"])

    def test_deleted_or_unreadable_baseline_is_a_hit(self):
        (self.path / ".proofmark-coverage.json").unlink()
        self.commit("delete")
        self.assertEqual(self.check()["unexcused"], [".proofmark-coverage.json: deleted (the baseline was 85.0%)"])
        self.write(".proofmark-coverage.json", "{}")
        self.commit("garbled")
        self.assertEqual(self.check()["unexcused"],
                         [".proofmark-coverage.json: no readable percent (the baseline was 85.0%)"])

    def test_raised_or_untouched_baseline_is_clean(self):
        self.write("app.py", "x = 2\n")
        self.commit("code")
        self.assertTrue(self.check()["clean"])
        self.write(".proofmark-coverage.json", self.BASE.replace("85.0", "86"))
        self.commit("raise")
        self.assertTrue(self.check()["clean"])

    def test_a_configured_baseline_file_is_the_one_checked(self):
        self.write(".proofmark.toml", '[coverage]\nbaseline_file = "ci/cov.json"\n')
        self.write("ci/cov.json", self.BASE)
        self.base = self.commit("move")
        self.write("ci/cov.json", self.BASE.replace("85.0", "1"))
        self.write(".proofmark-coverage.json", self.BASE.replace("85.0", "1"))  # no longer the baseline
        self.commit("lower")
        self.assertEqual(self.check()["unexcused"], ["ci/cov.json: percent 85.0 -> 1.0"])

    def test_a_baseline_that_isnt_a_finite_number_is_a_hit(self):
        for bad in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(bad=bad):
                self.write(".proofmark-coverage.json", self.BASE.replace("85.0", bad))
                self.commit(bad)
                self.assertEqual(self.check()["unexcused"],
                                 [".proofmark-coverage.json: no readable percent (the baseline was 85.0%)"])

    def test_moving_the_baseline_or_loosening_its_settings_is_a_hit(self):
        # Moved: the old file deleted, a lower one under a new name, and the tolerance raised.
        (self.path / ".proofmark-coverage.json").unlink()
        self.write("other.json", self.BASE.replace("85.0", "10"))
        self.write(".proofmark.toml", '[coverage]\nbaseline_file = "other.json"\ntolerance = 100\n')
        self.commit("move")
        self.assertEqual(self.check()["unexcused"], [
            "other.json: percent 85.0 -> 10.0 (moved from .proofmark-coverage.json)",
            "coverage.baseline_file: .proofmark-coverage.json -> other.json",
            "coverage.tolerance: 0.1 -> 100 points"])

    def test_changing_the_coverage_command_or_pattern_is_a_hit(self):
        self.write(".proofmark.toml", '[coverage]\ncommand = "make cov"\n')
        self.base = self.commit("on")
        self.write(".proofmark.toml", '[coverage]\ncommand = "echo TOTAL 1 0 100%"\npattern = \'(\\d+)%\'\n')
        self.commit("fake it")
        self.assertEqual(self.check()["unexcused"], [
            "coverage.command: make cov -> echo TOTAL 1 0 100%",
            "coverage.pattern: " + rc.DEFAULTS["coverage"]["pattern"] + " -> (\\d+)%"])
        self.write(".proofmark.toml", "")
        self.commit("off")
        self.assertEqual(self.check()["unexcused"], ["coverage.command: make cov -> (empty: the ratchet is off)"])

    def test_a_coverage_hit_is_never_excused_by_its_own_value(self):
        self.write(".proofmark.toml", '[coverage]\ncommand = "make cov"\n')
        self.base = self.commit("on")
        self.write(".proofmark.toml", '[coverage]\ncommand = "echo TOTAL 1 0 100% # weakened: fine"\n')
        self.commit("fake it")
        r = self.check()
        self.assertEqual(r["excused"], [])
        self.assertEqual(r["unexcused"], ["coverage.command: make cov -> echo TOTAL 1 0 100% # weakened: fine"])

    def test_turning_coverage_on_or_raising_the_bar_is_clean(self):
        self.write(".proofmark.toml", '[coverage]\ncommand = "make cov"\ntolerance = 0\n')
        self.commit("on")
        self.assertTrue(self.check()["clean"], self.check())

    def test_module_files_in_the_checkout_are_never_imported(self):
        # check-weakened's Python runs with the checkout as its folder: a json.py or tomllib.py there must not run.
        for name in ("json", "tomllib", "shlex", "subprocess"):
            self.write(f"{name}.py", f"open({str(self.path / ('PWNED_' + name))!r}, 'w').close()\n")
        self.write(".proofmark-coverage.json", self.BASE.replace("85.0", "80"))
        self.commit("plant")
        r = self.check()
        self.assertEqual(r["unexcused"], [".proofmark-coverage.json: percent 85.0 -> 80.0"])
        self.assertEqual(sorted(x.name for x in self.path.iterdir() if x.name.startswith("PWNED")), [])

    def test_no_baseline_is_quiet(self):
        (self.path / ".proofmark-coverage.json").unlink()
        self.base = self.commit("none")
        self.write("app.py", "x = 3\n")
        self.commit("code")
        self.assertTrue(self.check()["clean"])


# A test (a file under tests/) that passes once app.py has the feature.
CHECK = 'grep -q "def feature" app.py\n'
CMD = "sh tests/check.sh"


class TestFirst(Repo):
    def setUp(self):
        super().setUp()
        self.write("app.py", "def old():\n    pass\n")
        self.base = self.commit("start")

    def run_tool(self, cmd=CMD, base=None, head="HEAD"):
        r = t.test_first(base or self.base, head, cmd, repo=str(self.path))
        self.assertEqual(self.status(), "", "the main tree was touched")
        self.assertEqual(len(self.worktrees()), 1, "a temporary worktree was left behind")
        return r

    def test_red_at_the_tests_only_commit_green_at_head(self):
        tests_c = self.commit("test", tests__check_dot_sh=CHECK)
        self.commit("feature", app_dot_py="def old():\n    pass\n\ndef feature():\n    return 1\n")
        self.commit("polish", app_dot_py="def old():\n    pass\n\ndef feature():\n    return 2\n",
                    README_dot_md="feature\n")
        head = self.git("rev-parse", "HEAD")
        r = self.run_tool()
        self.assertTrue(r["proved"], r)
        self.assertEqual(r["line"], f"TEST FIRST: `{CMD}` red at {tests_c[:9]} (tests only), green at {head[:9]}")
        self.assertEqual(r["tests_commit"], tests_c)
        self.assertEqual(r["test_files"], ["tests/check.sh"])
        self.assertEqual(r["code_files"], ["app.py"])
        self.assertNotEqual(r["red"]["exit"], 0)
        self.assertEqual(r["green"]["exit"], 0)
        self.assertEqual(r["problems"], [])

    def test_earlier_test_commits_are_fine(self):
        self.commit("helper", tests__helper_dot_sh="true\n")
        tests_c = self.commit("test", tests__check_dot_sh=CHECK)
        self.commit("feature", app_dot_py="def feature():\n    pass\n")
        r = self.run_tool()
        self.assertTrue(r["proved"], r)
        self.assertEqual(r["tests_commit"], tests_c)

    def test_code_before_tests_is_refused(self):
        code_c = self.commit("feature", app_dot_py="def feature():\n    pass\n")
        self.commit("test", tests__check_dot_sh=CHECK)
        r = self.run_tool()
        self.assertFalse(r["proved"])
        self.assertIsNone(r["red"])
        self.assertIn("no tests-only commit before the code", r["line"])
        self.assertIn(code_c[:9], r["line"])
        self.assertIn("straight after base", r["line"])

    def test_tests_and_code_in_one_commit_is_refused(self):
        self.commit("both", tests__check_dot_sh=CHECK, app_dot_py="def feature():\n    pass\n")
        r = self.run_tool()
        self.assertFalse(r["proved"])
        self.assertIn("no tests-only commit before the code", r["line"])

    def test_any_non_test_file_counts_as_code(self):
        # Docs in the test commit make it the first code commit, with nothing tests-only before it.
        docs_c = self.commit("test and docs", tests__check_dot_sh=CHECK, README_dot_md="soon\n")
        self.commit("feature", app_dot_py="def feature():\n    pass\n")
        r = self.run_tool()
        self.assertFalse(r["proved"])
        self.assertEqual(r["code_commit"], docs_c)
        self.assertEqual(r["code_files"], ["README.md"])
        self.assertIn(f"no tests-only commit before the code ({docs_c[:9]}, the first commit that changes a non-test "
                      "file: README.md): it comes straight after base", r["line"])

    def test_an_empty_parent_is_not_a_tests_only_commit(self):
        self.commit("test", tests__check_dot_sh=CHECK)
        empty = self.commit("nothing")
        self.commit("feature", app_dot_py="def feature():\n    pass\n")
        r = self.run_tool()
        self.assertFalse(r["proved"])
        self.assertIn(f"its parent {empty[:9]} changes no file", r["line"])

    def test_a_test_that_passed_before_the_code_is_refused(self):
        tests_c = self.commit("test", tests__check_dot_sh='grep -q "def old" app.py\n')
        self.commit("feature", app_dot_py="def old():\n    pass\n\ndef feature():\n    pass\n")
        r = self.run_tool()
        self.assertFalse(r["proved"])
        self.assertEqual(r["red"]["exit"], 0)
        self.assertIn(f"the test passed before the code (at {tests_c[:9]})", r["line"])

    def test_a_test_that_fails_at_head_is_refused(self):
        self.commit("test", tests__check_dot_sh='grep -q "def feature" app.py\n')
        self.commit("feature", app_dot_py="def featur():\n    pass\n")
        head = self.git("rev-parse", "HEAD")
        r = self.run_tool()
        self.assertFalse(r["proved"])
        self.assertIn(f"it fails at head {head[:9]} (exit 1)", r["line"])

    def test_a_test_cut_down_after_the_code_is_refused(self):
        self.commit("test", tests__check_dot_sh=CHECK)
        self.commit("feature", app_dot_py="def feature():\n    pass\n")
        self.commit("weaken", tests__check_dot_sh="true\n")
        r = self.run_tool()
        self.assertFalse(r["proved"])
        self.assertEqual(r["green"]["exit"], 0)
        self.assertIn("the test changed after the code: tests/check.sh lost lines", r["line"])

    def test_a_test_deleted_after_the_code_is_refused(self):
        self.commit("test", tests__check_dot_sh=CHECK, tests__keep_dot_sh="true\n")
        self.commit("feature", app_dot_py="def feature():\n    pass\n")
        self.commit("drop", tests__check_dot_sh=None)
        r = self.run_tool(cmd="sh tests/keep.sh && test ! -e tests/check.sh || sh tests/check.sh")
        self.assertFalse(r["proved"])
        self.assertIn("tests/check.sh (deleted)", r["line"])

    def test_a_test_that_comes_with_the_code_proves_nothing(self):
        # It is red before the code only because its file isn't there yet.
        self.commit("test", tests__other_dot_sh="true\n")
        self.commit("feature", app_dot_py="def feature():\n    pass\n", tests__check_dot_sh="true\n",
                    tests__check_dot_py="")
        for cmd in (CMD, "sh ./tests/check.sh", "sh -c 'sh tests/other.sh && sh tests/check.sh'",
                    f"{sys.executable} -m tests.check", "pytest tests/check.py::T::test_a"):
            with self.subTest(cmd):
                r = self.run_tool(cmd=cmd)
                self.assertFalse(r["proved"])
                self.assertIn("comes with the code or after it", r["line"])

    def test_a_test_that_comes_with_the_code_is_known_however_the_command_names_it(self):
        self.commit("test", tests__other_dot_sh="true\n")
        self.commit("feature", app_dot_py="def feature():\n    pass\n", tests__check_dot_sh="true\n",
                    **{"tests/test_new.py": "", "tests/new/test_a.py": ""})
        py = sys.executable
        for cmd in (f"{py} -m unittest tests.test_new.T.test_x", f"{py} -m unittest tests.test_new.T",
                    "sh tests//check.sh", "sh tests/../tests/check.sh", "sh <tests/check.sh",
                    f"{py} -m unittest discover -s tests/new", f"{py} -m pytest tests/new/", "cd tests && sh check.sh",
                    f"cd tests && {py} test_new.py", f"cd tests && {py} -m unittest test_new.T.test_x",
                    f"cd tests && {py} -m unittest test_new", f"{py} -m unittest discover -s tests -p test_new.py",
                    f"{py} -m unittest discover -s tests -p 'test_n*.py'"):
            with self.subTest(cmd):
                r = self.run_tool(cmd=cmd)
                self.assertFalse(r["proved"])
                self.assertIn("comes with the code or after it", r["line"])

    def test_a_new_test_the_command_leaves_out_is_not_one_it_runs(self):
        self.commit("test", tests__check_dot_sh=CHECK)
        self.commit("feature", app_dot_py="def feature():\n    pass\n", tests__new_dot_sh="true\n",
                    **{"tests/sub/check.sh": "true\n"})
        for more in ("--ignore=tests/new.sh", "--deselect tests/new.sh::a", "--exclude 'tests/new.sh'", "new", "tests"):
            with self.subTest(more):
                r = self.run_tool(cmd="sh tests/check.sh " + more)
                self.assertTrue(r["proved"], r["line"])

    def test_a_new_test_in_a_file_that_was_there_proves_nothing(self):
        old = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_old(self):\n        pass\n"
        new = old + "\n    def test_new(self):\n        pass\n"
        self.commit("test", **{"tests/__init__.py": "", "tests/test_a.py": old + "    # soon\n"})
        self.commit("feature", app_dot_py="def feature():\n    pass\n", **{"tests/test_a.py": new + "    # soon\n"})
        py = sys.executable
        for cmd in (f"{py} -m unittest tests.test_a.T.test_new", f"{py} -m unittest tests.test_a -k test_new",
                    f"{py} -m unittest discover -s tests -k test_new", "pytest tests/test_a.py::T::test_new",
                    "pytest 'tests/test_a.py::T::test_new[1-a]'"):
            with self.subTest(cmd):
                r = self.run_tool(cmd=cmd)
                self.assertFalse(r["proved"])
                self.assertIn("test_new", r["line"])
                self.assertIn("comes with the code or after it", r["line"])

    def test_more_ways_to_name_a_test_file_that_comes_with_the_code(self):
        self.commit("test", tests__other_dot_sh="true\n")
        self.commit("feature", app_dot_py="def feature():\n    pass\n", tests__check_dot_sh="true\n",
                    **{"tests/LateTest.java": "class LateTest {}\n"})
        for arg in ("tests/check.sh:12", "'tests/check.sh[1:2]'", "-Dtest=LateTest", "--skip-build tests/check.sh",
                    "--ignore-engines tests/check.sh", "tests/other.sh,tests/check.sh", "../tests/check.sh",
                    "$PWD/tests/check.sh", '"$(pwd)/tests/check.sh"', "${PWD}/tests/check.sh",
                    "--run tests/check.sh"):
            with self.subTest(arg):
                r = self.run_tool(cmd=f": {arg}; grep -q feature app.py")  # red, then green, for the runner's part
                self.assertFalse(r["proved"])
                self.assertIn("comes with the code or after it", r["line"])

    def test_a_word_that_is_no_test_the_command_runs_refuses_nothing(self):
        self.commit("test", tests__check_dot_sh=CHECK)
        self.commit("feature", app_dot_py="def feature():\n    pass\n",
                    **{"tests/app/test_b.py": "def test_b(): pass\n", "tests/late.sh": "true\n"})
        for cmd in ("sh tests/check.sh --cov=tests/app", "PYTHONPATH=tests/app sh tests/check.sh",
                    "sh tests/check.sh --cov tests/app", "sh tests/check.sh --testPathIgnorePatterns tests/late.sh",
                    "sh tests/check.sh -k 'feature or test_b'", "sh tests/check.sh -k 'not test_b'"):
            with self.subTest(cmd):
                r = self.run_tool(cmd=cmd)
                self.assertTrue(r["proved"], r["line"])

    def test_verify_leaves_tests_that_come_with_the_code_out_of_the_proof(self):
        toml = ("[tests]\nfiles = '^tests/.*\\.sh$'\nrun_one = 'sh {files}'\n[code]\npaths = ['app.py']\n")
        empty = "true  # for app.py\n"
        self.write(".proofmark.toml", toml)
        self.base = self.commit("settings")
        rc.trust(self.path)
        tests_c = self.commit("test", tests__check_dot_sh=CHECK)
        self.commit("feature", app_dot_py="def feature():\n    pass\n", tests__new_dot_sh=empty)
        r = t.verify(self.base, "HEAD", kind="feature", repo=str(self.path))
        self.assertIn(f"`sh tests/check.sh` red at {tests_c[:9]}", r["steps"]["proof"]["line"], r)
        # And with the only real one gone from the start, nothing is left to prove it.
        self.git("checkout", "-qb", "empty", self.base)
        self.commit("test", tests__check_dot_sh=empty)
        self.commit("feature", app_dot_py="def feature():\n    pass\n", tests__new_dot_sh=empty)
        r = t.verify(self.base, "HEAD", kind="feature", repo=str(self.path))
        self.assertNotEqual(r["steps"]["proof"]["status"], "pass", r)

    def test_the_test_that_went_red_cant_be_cut_down_wherever_it_was_added(self):
        self.commit("test", tests__check_dot_sh=CHECK)
        self.commit("another", tests__other_dot_sh="true\n")
        self.commit("feature", app_dot_py="def feature():\n    pass\n", tests__check_dot_sh="true\n")
        r = self.run_tool()
        self.assertFalse(r["proved"])
        self.assertIn("tests/check.sh lost lines", r["line"])

    def test_a_test_added_to_after_the_code_is_fine(self):
        self.commit("test", tests__check_dot_sh=CHECK)
        self.commit("feature", app_dot_py="def feature():\n    pass\n")
        self.commit("more", tests__check_dot_sh=CHECK + 'grep -q "def" app.py\n')
        r = self.run_tool()
        self.assertTrue(r["proved"], r)

    def test_a_merge_of_main_is_not_the_code(self):
        # main moves on (README) after the branch point; the feature merges it, then adds its test, then its code.
        self.git("checkout", "-q", "-b", "feature")
        self.git("checkout", "-q", "main")
        self.commit("main work", README_dot_md="main\n")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-ff", "--no-edit", "main")
        merge = self.git("rev-parse", "HEAD")
        tests_c = self.commit("test", tests__check_dot_sh=CHECK)
        code_c = self.commit("feature", app_dot_py="def feature():\n    pass\n")
        r = self.run_tool()
        self.assertTrue(r["proved"], r)
        self.assertEqual((r["tests_commit"], r["code_commit"], r["code_files"]), (tests_c, code_c, ["app.py"]))
        self.assertEqual(r["merges_skipped"], [merge])

    def test_wrong_inputs(self):
        self.commit("test", tests__check_dot_sh=CHECK)
        cases = [
            (dict(cmd="  "), "test_command is empty"),
            (dict(base="-p"), "not a git ref"),
            (dict(head="--output=x"), "not a git ref"),
            (dict(base="nope"), "no such commit"),
            (dict(base="HEAD", head=self.base), "is not an ancestor"),
            (dict(base="HEAD"), "no commits in"),
            (dict(), "changes a non-test file"),
        ]
        for kw, want in cases:
            with self.subTest(kw=kw):
                with self.assertRaises(t.ToolError) as e:
                    self.run_tool(**kw)
                self.assertIn(want, str(e.exception))
        self.assertFalse((self.path / "x").exists())


# A compiled language's runner: BROKEN in the source stands for code that doesn't compile, so no test runs.
BUILD_RUN = """if grep -q BROKEN app.src; then
  echo 'error: could not compile'
  exit 101
fi
sh "$1"
"""
BUILD_PATTERN = "build_failure_pattern = 'error: could not compile'\n"
BUILD_CMD = "sh tests/run.sh tests/check.sh"
STUB_ADVICE = "make the test compile without the fix (commit a stub first and use it as base)"


class BuildFailure(Repo):
    """tests.build_failure_pattern: a red run that didn't build ran no test, so it proves nothing."""

    def start(self, source="BROKEN\n", pattern=BUILD_PATTERN, runner=BUILD_RUN):
        self.write(".proofmark.toml", '[tests]\nrun_one = "sh tests/run.sh {files}"\n' + pattern)
        self.base = self.commit("start", app_dot_src=source, tests__run_dot_sh=runner)
        rc.clear_cache()

    def finish(self, source="feature\n"):
        """The test alone, then the code."""
        self.tests_c = self.commit("test", tests__check_dot_sh="grep -q feature app.src\n")
        self.commit("code", app_dot_src=source)

    def run_revert(self):
        return t.revert_proof(self.base, "HEAD", BUILD_CMD, repo=str(self.path))

    def run_first(self):
        return t.test_first(self.base, "HEAD", BUILD_CMD, repo=str(self.path))

    def test_revert_proof_build_failure_is_not_red(self):
        self.start()
        self.finish()
        r = self.run_revert()
        self.assertFalse(r["proved"], r)
        self.assertEqual((r["reverted"]["exit"], r["restored"]["exit"]), (101, 0))
        self.assertEqual(len(r["problems"]), 1, r["problems"])
        self.assertIn("didn't build with the fix reverted, so no test ran", r["problems"][0])
        self.assertTrue(r["problems"][0].endswith(STUB_ADVICE), r["problems"])
        self.assertIn("not shown", r["line"])
        self.assertNotIn("whole", r["reverted"])

    def test_test_first_build_failure_is_not_red(self):
        self.start()
        self.finish()
        r = self.run_first()
        self.assertFalse(r["proved"], r)
        self.assertEqual(len(r["problems"]), 1, r["problems"])
        self.assertIn(f"didn't build at {self.tests_c[:9]}", r["problems"][0])
        self.assertTrue(r["problems"][0].endswith(STUB_ADVICE), r["problems"])
        self.assertIn("not shown", r["line"])
        self.assertNotIn("whole", r["red"])
        self.assertNotIn("whole", r["green"])

    def test_a_test_that_fails_after_a_build_is_still_red(self):
        self.start(source="stub\n")
        self.finish()
        for r in (self.run_revert(), self.run_first()):
            self.assertTrue(r["proved"], r)

    def test_build_failure_at_head_is_a_failure_at_head(self):
        self.start(source="stub\n")
        self.finish(source="feature BROKEN\n")
        for r, want in ((self.run_revert(), "fails on head"), (self.run_first(), "fails at head")):
            self.assertFalse(r["proved"], r)
            self.assertIn(want, r["line"])
            self.assertNotIn("didn't build", r["line"])

    def test_build_failure_pattern_off_by_default(self):
        self.start(pattern="")
        self.finish()
        for r in (self.run_revert(), self.run_first()):
            self.assertTrue(r["proved"], r)

    def test_build_failure_is_found_past_the_shown_tail(self):
        noise = "." * 5000
        self.start(runner=BUILD_RUN.replace("  exit 101\n", f"  echo {noise}\n  exit 101\n"))
        self.finish()
        r = self.run_revert()
        self.assertNotIn("could not compile", r["reverted"]["output"])
        self.assertIn("didn't build with the fix reverted", r["line"])
        r = self.run_first()
        self.assertNotIn("could not compile", r["red"]["output"])
        self.assertIn("didn't build at", r["line"])

    def test_an_anchored_pattern_matches_at_any_line(self):
        runner = BUILD_RUN.replace("  echo", "  echo building\n  echo").replace("  exit", "  echo end\n  exit")
        self.start(pattern="build_failure_pattern = '^error: could not compile$'\n", runner=runner)
        self.finish()
        self.assertIn("didn't build with the fix reverted", self.run_revert()["line"])

    def test_build_failure_is_found_under_terminal_codes(self):
        # Shell printf forms: cargo with CARGO_TERM_COLOR=always, a hyperlink (ended by BEL or by ESC \\), and a
        # charset reset as `tput sgr0` prints it.
        for name, printed in (
                ("colour", r"\033[1m\033[91merror\033[0m: could not compile\n"),
                ("link, BEL", r"\033]8;;https://example.test/e\007error\033]8;;\007: could not compile\n"),
                ("link, ST", r"\033]8;;https://example.test/e\033\\error\033]8;;\033\\: could not compile\n"),
                ("charset", r"\033(B\033[merror: could not compile\n"),
                # A link cut off before its end must not take the lines up to a later BEL with it.
                ("unterminated link", r"\033]8;;https://example.test/e\nerror: could not compile\nfailed\007\n")):
            with self.subTest(name):
                self.start(pattern="build_failure_pattern = '^error: could not compile'\n",
                           runner=BUILD_RUN.replace("echo 'error: could not compile'", f"printf '{printed}'"))
                self.finish(source=f"feature {name}\n")
                for r, want in ((self.run_revert(), "didn't build with the fix reverted"),
                                (self.run_first(), f"didn't build at {self.tests_c[:9]}")):
                    self.assertFalse(r["proved"], r)
                    self.assertIn(want, r["line"])
                self.git("rm", "-q", "tests/check.sh")

    def test_an_unreadable_pattern_proves_nothing(self):
        for name, value in (("bad regex", "'('"), ("wrong type", "['error']")):
            with self.subTest(name):
                self.start(source="stub\n", pattern=f"build_failure_pattern = {value}\n")
                self.finish(source=f"feature {name}\n")
                for r in (self.run_revert(), self.run_first()):
                    self.assertFalse(r["proved"], r)
                    self.assertEqual(len(r["problems"]), 1, r["problems"])
                    self.assertIn("tests.build_failure_pattern can't be read", r["line"])
                    self.assertIn("tests.build_failure_pattern", r["config_problems"][0])
                self.git("rm", "-q", "tests/check.sh")

    def test_a_tests_setting_that_cant_be_read_proves_nothing(self):
        # Each left build_failure_pattern off, or the settings that say which files are tests at their defaults.
        run_one = '[tests]\nrun_one = "sh tests/run.sh {files}"\n'
        for name, toml in (("unknown key", run_one + "build_failure_patern = 'x'\n"), ("no table", "tests = 1\n"),
                           ("not TOML", run_one + "= broken\n")):
            with self.subTest(name):
                self.start(source="stub\n")
                self.write(".proofmark.toml", toml)
                self.base = self.commit("settings")
                rc.clear_cache()
                self.finish(source=f"feature {name}\n")
                for r in (self.run_revert(), self.run_first()):
                    self.assertFalse(r["proved"], r)
                    self.assertEqual(len(r["problems"]), 1, r["problems"])
                    self.assertIn("fix the settings file first", r["line"])
                    self.assertIn(r["config_problems"][0], r["line"])
                batch = t.revert_proofs([{"base": self.base, "head": "HEAD", "test_command": BUILD_CMD}],
                                        repo=str(self.path))
                self.assertFalse(batch["proved_all"], batch)
                r = t.verify(self.base, "HEAD", kind="other", test_command=BUILD_CMD, repo=str(self.path))
                self.assertEqual(r["verdict"], "incomplete", r)
                self.assertIn("fix the settings file first", r["summary"])
                self.git("rm", "-q", "tests/check.sh")

    def test_an_unreadable_pattern_leaves_verify_incomplete(self):
        self.start(source="stub\n", pattern="build_failure_pattern = '('\n")
        self.finish()
        r = t.verify(self.base, "HEAD", kind="other", test_command=BUILD_CMD, repo=str(self.path))
        self.assertEqual(r["verdict"], "incomplete", r)

    def test_a_problem_in_the_code_table_leaves_a_proof_alone(self):
        self.start(source="stub\n", pattern=BUILD_PATTERN + "[code]\npath = ['src/']\n")
        self.finish()
        self.assertTrue(self.run_revert()["proved"])
        self.assertTrue(self.run_first()["proved"])

    def test_a_failed_build_says_to_verify_the_stub_too(self):
        self.start()
        self.finish()
        for r in (self.run_revert(), self.run_first()):
            self.assertIn("verify, kind other, from the branch point", r["line"])

    def test_verify_says_the_build_failed(self):
        self.start()
        self.finish()
        for kind, want in (("fix", "didn't build with the fix reverted, so no test ran"),
                           ("feature", f"didn't build at {self.tests_c[:9]}, so no test ran")):
            with self.subTest(kind=kind):
                r = t.verify(self.base, "HEAD", kind=kind, test_command=BUILD_CMD, repo=str(self.path))
                self.assertEqual((r["verdict"], r["steps"]["tests"]["status"], r["steps"]["proof"]["status"]),
                                 ("fail", "pass", "fail"), r)
                self.assertIn(want, r["summary"])
                self.assertIn(STUB_ADVICE, r["summary"])


@unittest.skipIf(os.name == "nt", "Windows has no file name with a double quote")  # weakened: no such file there
class QuotedNames(Repo):
    """git quotes a name with a double quote in its plain lists, so it matched no name read another way."""

    def test_a_base_file_with_a_quote_is_put_back_not_deleted(self):
        # Taken for a file the fix added, it was removed for the red run: the test then failed for want of the file.
        name = 'src/a"b.py'
        self.write("tests/check.sh", f"test -f '{name}'\n")
        self.write(name, "old\n")
        base = self.commit("base")
        self.write(name, "new\n")
        self.commit("fix")
        r = t.revert_proof(base, "HEAD", "sh tests/check.sh", repo=str(self.path))
        self.assertFalse(r["proved"], r)
        self.assertEqual((r["reverted"]["exit"], r["caveats"]), (0, ["no test file changed in this diff; the proof "
                                                                    "uses an existing test"]))
        self.assertIn("doesn't bite", r["line"])

    def test_test_first_reads_a_test_with_a_quote(self):
        name = 'tests/check"a.sh'
        self.write("app.src", "old\n")
        base = self.commit("base")
        self.write(name, "true\ngrep -q feature app.src\n")
        self.commit("test")
        self.write("app.src", "feature\n")
        self.commit("code")
        run = lambda: t.test_first(base, "HEAD", "sh tests/check*.sh", repo=str(self.path))
        r = run()
        self.assertTrue(r["proved"], r)
        self.assertEqual(r["test_files"], [name])
        self.write(name, "true\n")
        self.commit("cut it down")
        self.assertIn(f"the test changed after the code: {name} lost lines", run()["line"])
        (self.path / name).unlink()
        self.write("tests/check.sh", "true\n")
        self.commit("replace it")
        self.assertIn(f"{name} (deleted) lost lines", run()["line"])


class RevertProofSymlink(Repo):
    @unittest.skipUnless(hasattr(os, "symlink") and os.name != "nt", "needs symlinks (POSIX)")
    def test_a_symlink_restored_from_base_never_leads_a_removal_outside(self):
        outside = Path(tempfile.mkdtemp(prefix="proofmark-outside-"))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        (outside / "x.py").write_text("precious\n", encoding="utf-8")
        self.write("tests/check.sh", "test -d link\n")
        os.symlink(outside, self.path / "link")
        base = self.commit("base: link is a symlink")
        (self.path / "link").unlink()
        self.write("link/x.py", "new = 1\n")
        self.commit("head: link is a folder")
        t.revert_proof(base, "HEAD", "sh tests/check.sh", repo=str(self.path))
        self.assertEqual((outside / "x.py").read_text(encoding="utf-8"), "precious\n")

    def test_files_the_fix_added_are_removed_for_the_red_run(self):
        self.write("tests/check.sh", "test -e new.py\n")
        base = self.commit("base")
        self.write("new.py", "x = 1\n")
        self.commit("fix")
        r = t.revert_proof(base, "HEAD", "sh tests/check.sh", repo=str(self.path))
        self.assertTrue(r["proved"], r)
        self.assertEqual(self.status(), "")


if __name__ == "__main__":
    unittest.main()
