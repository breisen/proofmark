"""Tests for how verify runs a change's tests: side by side up to tests.parallel, a failure run again alone, progress
sent while it works, nothing left running when the client gives the call up, and a pass kept across a rebase that
changes nothing.
Run: `python -m unittest tests/test_verify_runs.py`."""
import asyncio
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import anyio  # noqa: E402
from mcp import Client  # noqa: E402

from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import server as srv  # noqa: E402
from proofmark_mcp import tools as t  # noqa: E402

_ENV = {}
_DIR = None


def setUpModule():
    global _DIR
    _DIR = tempfile.mkdtemp(prefix="proofmark-runs-")
    for k, v in ((rc.TRUST_FILE_ENV, os.path.join(_DIR, "trusted.json")),
                 (t.RECEIPTS_DIR_ENV, os.path.join(_DIR, "receipts")), (t.TEST_PYTHON_ENV, None),
                 ("PROOFMARK_TESTS_PARALLEL", None)):
        _ENV[k] = os.environ.pop(k, None)
        if v:
            os.environ[k] = v


def tearDownModule():
    for k, v in _ENV.items():
        os.environ.pop(k, None)
        if v is not None:
            os.environ[k] = v
    shutil.rmtree(_DIR, ignore_errors=True)


def alive(pid):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except OSError:
        return False


def until(condition, seconds=15):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    return condition()


class Runs(unittest.TestCase):
    # Every test file says "start <name>" and "end <name>" in a folder outside the repository, each in an empty file of
    # its own: on Windows, lines that several processes append to one file overwrite each other.
    HEAD = ("import os, sys, time\nfrom pathlib import Path\nlog = Path({log!r})\nname = Path(__file__).stem\n"
            "def say(what):\n    (log / f'{{time.time_ns():020}} {{what}} {{name}} {{os.getpid()}}.said').touch()\n"
            "def said():\n    return [f.name[21:].rsplit(' ', 1)[0] for f in sorted(log.glob('*.said'))]\n"
            "def until(ok):\n    end = time.monotonic() + 20\n    while not ok():\n"
            "        assert time.monotonic() < end, 'waited too long'\n        time.sleep(0.02)\n"
            "say('start')\n")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, msg, files):
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def change(self, tests, parallel=4, code="X = 1\n"):
        """A repository whose head changes src/app.py, which every one of `tests` (name -> body) names."""
        self.repo = Path(tempfile.mkdtemp(prefix="runs-", dir=_DIR)).resolve()
        self.log = Path(tempfile.mkdtemp(prefix="log-", dir=_DIR)).resolve()
        self.git("init", "-q", "-b", "main")
        for k, v in (("user.email", "tester@example.invalid"), ("user.name", "Tester"), ("core.autocrlf", "false")):
            self.git("config", k, v)
        py = Path(sys.executable).as_posix()
        self.base = self.commit("base", {
            ".proofmark.toml": f"[tests]\nparallel = {parallel}\nrun_one = '\"{py}\" {{files}}'\n",
            "src/app.py": "X = 0\n",
            **{f"tests/test_{n}.py": "# src/app.py\n" + self.HEAD.format(log=str(self.log)) + body + "\nsay('end')\n"
               for n, body in tests.items()}})
        rc.trust(str(self.repo))
        self.head = self.commit("change", {"src/app.py": code})
        return {"base": self.base, "head": self.head, "repo": str(self.repo)}

    def lines(self):
        return [f.name[21:].rsplit(" ", 1)[0] for f in sorted(self.log.glob("*.said"))]

    def receipt(self):
        return t.receipt_path(self.repo, self.head).exists()

    def worktrees(self):
        return self.git("worktree", "list").count("\n") + 1


class SideBySide(Runs):
    def test_test_files_run_side_by_side(self):
        # Each waits until the other has started: one after another, the first would never end.
        both = "until(lambda: sum(x.startswith('start') for x in said()) == 2)"
        a = self.change({"a": both, "b": both})
        r = t.verify(**a, kind="other", timeout=60)
        self.assertEqual(r["verdict"], "pass", r)
        self.assertNotIn("rerun_alone", r["steps"]["tests"])
        self.assertEqual(len(self.lines()), 4)

    def test_no_more_than_the_limit_at_once_and_every_file_runs(self):
        names = [f"n{i}" for i in range(7)]
        a = self.change({n: "time.sleep(0.2)" for n in names}, parallel=2)
        self.assertEqual(t.verify(**a, kind="other")["verdict"], "pass")
        now = most = 0
        for ln in self.lines():
            now += 1 if ln.startswith("start") else -1
            most = max(most, now)
        self.assertEqual(most, 2)
        self.assertEqual(sorted(x for x in self.lines() if x.startswith("start")), [f"start test_{n}" for n in names])

    def test_the_machine_sets_the_limit(self):
        a = self.change({"a": "", "b": ""}, parallel=1)
        with mock.patch.dict(os.environ, {"PROOFMARK_TESTS_PARALLEL": "3"}):
            self.assertEqual(rc.load(a["repo"]).get("tests.parallel"), 3)
        self.assertEqual(rc.load(a["repo"]).get("tests.parallel"), 1)
        self.assertEqual(rc.DEFAULTS["tests"]["parallel"], 4)

    # Fails while the other test file is running, as one does that needs a port or a quiet machine.
    TOUCHY = "until(lambda: 'start test_b' in said())\n" \
             "assert 'end test_b' in said(), 'not alone'"
    SLOW = "time.sleep(1.5)"

    def test_a_failure_beside_the_others_is_run_again_alone_and_said(self):
        a = self.change({"a": self.TOUCHY, "b": self.SLOW})
        r = t.verify(**a, kind="other")
        self.assertEqual(r["verdict"], "pass", r)
        again = r["steps"]["tests"]["rerun_alone"]
        self.assertEqual(len(again), 1)
        self.assertIn("test_a.py", again[0]["command"])
        self.assertEqual(again[0]["exit"], 1)
        self.assertIn("not alone", again[0]["output"])
        self.assertIn("rerun_alone", r["summary"])
        self.assertEqual(self.lines().count("start test_a"), 2)
        self.assertEqual(self.lines().count("start test_b"), 1)

    def test_one_that_fails_alone_too_fails(self):
        a = self.change({"a": "assert False, 'broken'", "b": ""})
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["steps"]["tests"]["status"]), ("fail", "fail"), r)
        self.assertIn("broken", r["steps"]["tests"]["failures"][0]["output"])
        self.assertEqual(self.lines().count("start test_a"), 2)
        self.assertFalse(self.receipt())

    def test_what_the_others_left_does_not_help_the_second_try(self):
        # Broken code: the second try must see head's tree, not what another test wrote into it, ignored or not.
        late = "until(lambda: 'end test_a' in said() or (log / 'failed').exists())\n"
        say = "import atexit\natexit.register(lambda: (log / 'failed').write_text(''))\n"
        for what, a_body, z_body in (
                ("a new file", say + "assert Path('built.txt').exists(), 'not built'", late + "Path('built.txt').write_text('')"),
                ("an ignored file", say + "assert Path('x.out').exists(), 'not built'", late + "Path('x.out').write_text('')"),
                ("the code itself", say + "assert 'X = 1' in Path('src/app.py').read_text(), 'broken'",
                 late + "Path('src/app.py').write_text('X = 1\\n')")):
            with self.subTest(what):
                a = self.change({"a": a_body, "z": z_body}, code="X = 2\n")
                a["base"] = self.head
                a["head"] = self.head = self.commit("again", {"src/app.py": "X = 3\n", ".gitignore": "*.out\n"})
                r = t.verify(**a, kind="other")
                self.assertEqual(r["verdict"], "fail", r)
                self.assertFalse(self.receipt())

    def test_a_failure_with_nothing_beside_it_gets_no_second_try(self):
        flaky = "assert said().count('start ' + name) > 1, 'first time'"
        for tests, parallel in (({"a": flaky, "b": ""}, 1), ({"a": flaky}, 4)):
            with self.subTest(parallel=parallel):
                a = self.change(tests, parallel=parallel)
                self.assertEqual(t.verify(**a, kind="other")["verdict"], "fail")
                self.assertEqual(self.lines().count("start test_a"), 1)


class Proof(Runs):
    def test_the_proof_runs_the_changed_test_first_and_only_the_one_that_bites_again(self):
        # Every selected test used to run twice more for the proof, in one command under one timeout.
        a = self.change({n: "" for n in ("a", "b", "z")})
        test = (self.repo / "tests/test_z.py").read_text() + "sys.path.insert(0, 'src')\nimport app\nassert app.X == 1\n"
        a["head"] = self.head = self.commit("test for it", {"tests/test_z.py": test})
        r = t.verify(**a, kind="fix")
        self.assertEqual(r["verdict"], "incomplete", r)  # the test came after the code: interleaved
        self.git("reset", "-q", "--soft", self.base)
        a["head"] = self.head = self.commit("fix", {})
        for f in self.log.glob("*.said"):
            f.unlink()
        r = t.verify(**a, kind="fix")
        self.assertEqual(r["verdict"], "pass", r)
        starts = [x for x in self.lines() if x.startswith("start")]
        self.assertEqual((starts.count("start test_a"), starts.count("start test_b"), starts.count("start test_z")),
                         (1, 1, 3), starts)
        self.assertIn("test_z.py", r["steps"]["proof"]["line"])
        self.assertNotIn("test_a.py", r["steps"]["proof"]["line"])

    # test_z fails only because of what test_a left behind; neither says anything about the change.
    LEFT = {"a": "until(lambda: (log / 'z').exists())\nPath('left.txt').write_text('')",
            "z": "import atexit\natexit.register(lambda: (log / 'z').write_text(''))\n"
                 "assert not Path('left.txt').exists(), 'left over'"}

    def test_a_test_that_fails_for_what_another_left_is_no_proof_of_a_fix(self):
        r = t.verify(**self.change(self.LEFT), kind="fix")
        self.assertEqual((r["steps"]["tests"]["status"], r["steps"]["proof"]["status"]), ("pass", "fail"), r)
        self.assertFalse(self.receipt())

    def test_nor_of_a_feature(self):
        a = self.change(self.LEFT)
        self.git("reset", "-q", "--hard", self.base)
        self.commit("tests", {"tests/test_other.py": "# nothing\n"})
        a["head"] = self.head = self.commit("code", {"src/app.py": "X = 1\n"})
        r = t.verify(**a, kind="feature")
        self.assertEqual((r["steps"]["tests"]["status"], r["steps"]["proof"]["status"]), ("pass", "fail"), r)
        self.assertFalse(self.receipt())

    def test_no_test_that_bites_is_no_proof(self):
        a = self.change({"a": "", "b": ""})
        r = t.verify(**a, kind="fix")
        self.assertEqual((r["verdict"], r["steps"]["proof"]["status"]), ("fail", "fail"), r)
        self.assertIn("doesn't bite", r["summary"])
        self.assertEqual(sorted(set(self.lines())), ["end test_a", "end test_b", "start test_a", "start test_b"])


class GivenUp(Runs):
    def test_a_call_given_up_after_its_last_command_records_nothing(self):
        real = t.check_weakened
        for code, before in (("", False), ("assert False", True)):
            with self.subTest(before=before):
                a = self.change({"a": code})
                if before:
                    t._write_verify_receipt(self.repo, self.head, self.base, "other")
                call = t.Call()

                def late(*args, **kw):
                    call.stop()
                    return real(*args, **kw)
                token = t.CALL.set(call)
                try:
                    with mock.patch.object(t, "check_weakened", late), self.assertRaises(t.CallStopped):
                        t.verify(**a, kind="other")
                finally:
                    t.CALL.reset(token)
                self.assertEqual(self.receipt(), before)


class Reuse(Runs):
    """A branch rebased without changing anything takes the runs of the pass it had: same trees, messages and order of
    commits from base to head, and the same commands."""

    def copy(self, commit, *parents, message=None, tree=None):
        """The same commit on other parents, as a rebase makes it."""
        args = [x for p in parents for x in ("-p", p)]
        return self.git("commit-tree", tree or f"{commit}^{{tree}}", *args, "-m",
                        message or self.git("log", "-1", "--format=%B", commit))

    def passed(self, tests=None, **kw):
        a = self.change(tests or {"a": ""})
        r = t.verify(**a, **{"kind": "other", **kw})
        self.assertEqual(r["verdict"], "pass", r)
        self.ran = len(self.lines())
        self.new_base = self.copy(self.base, message="the base, merged")
        return a

    def again(self, head, base=None, **kw):
        r = t.verify(base or self.new_base, head, repo=str(self.repo), **{"kind": "other", **kw})
        ran, self.ran = len(self.lines()) > self.ran, len(self.lines())
        return r, ran

    def test_a_rebase_that_changes_nothing_runs_nothing_again(self):
        self.passed()
        head = self.copy(self.head, self.new_base)
        self.assertNotEqual(head, self.head)
        r, ran = self.again(head)
        self.assertEqual((r["verdict"], ran), ("pass", False), r)
        self.assertEqual(r["reused_from"], self.head)
        self.assertIn(f"not run again: same as {self.head[:12]}", r["summary"])
        rec = json.loads(t.receipt_path(self.repo, head).read_text())
        self.assertEqual((rec["head_sha"], rec["base"], rec["reused_from"]), (head, self.new_base, self.head))
        self.assertEqual(r["steps"]["weakened"]["status"], "pass")
        # Rebased once more, it still names the commit whose tests ran; asked again for the same commit, they run.
        third = self.copy(head, self.copy(self.new_base, message="and again"))
        r, ran = self.again(third, base=f"{third}^")
        self.assertEqual((r["reused_from"], ran), (self.head, False))
        r, ran = self.again(third, base=f"{third}^")
        self.assertEqual((r["verdict"], "reused_from" in r, ran), ("pass", False, True), r)

    def test_a_proof_is_kept_with_its_line(self):
        bites = "sys.path.insert(0, 'src')\nimport app\nassert app.X == 1"
        self.passed({"a": bites}, kind="fix")
        head = self.copy(self.head, self.new_base)
        r, ran = self.again(head, kind="fix")
        self.assertEqual((r["verdict"], ran), ("pass", False), r)
        self.assertIn("REVERT PROOF", r["steps"]["proof"]["line"])
        self.assertIn(self.head[:12], r["steps"]["proof"]["line"])

    def test_the_tests_run_again_when(self):
        def new_tree(path, text):
            """The head's tree with one file changed."""
            self.git("checkout", "-q", "--detach", self.head)
            sha = self.commit("x", {path: text})
            self.git("checkout", "-q", "main")
            return f"{sha}^{{tree}}"

        def split():
            """The same ends, with a commit between them that wasn't there."""
            return self.copy(self.head, self.copy(self.head, self.new_base, message="tests"))
        cases = {
            "the head's content differs": lambda: self.copy(self.head, self.new_base, tree=new_tree("notes.txt", "n\n")),
            "a message differs": lambda: self.copy(self.head, self.new_base, message="change, said otherwise"),
            "the commits differ": split,
            "the base's content differs": lambda: self.copy(self.head, self.copy(
                self.base, message="base", tree=new_tree("src/app.py", "X = 5\n"))),
        }
        for label, make in cases.items():
            with self.subTest(case=label):
                self.passed()
                head = make()
                r, ran = self.again(head, base=self.git("rev-list", "--max-parents=0", head))
                self.assertEqual((ran, "reused_from" in r), (True, False), r)

    def test_what_was_run_must_be_the_same(self):
        for label, first, then in (
                ("the proof wasn't asked for", {}, {"kind": "fix"}),
                ("another command", {"test_command": "exit 0"}, {}),
                ("a command given now", {}, {"test_command": "exit 0"})):
            with self.subTest(case=label):
                self.passed(**first)
                r, _ = self.again(self.copy(self.head, self.new_base), **then)
                self.assertNotIn("reused_from", r)
        with self.subTest(case="another Python"):
            self.passed()
            with mock.patch.object(t, "with_test_python", lambda c: c + " "):
                self.assertNotIn("reused_from", self.again(self.copy(self.head, self.new_base))[0])
        with self.subTest(case="another proofmark"):
            self.passed()
            with mock.patch.object(t, "manifests", lambda: {"plugin": {"version": "99"}}):
                self.assertNotIn("reused_from", self.again(self.copy(self.head, self.new_base))[0])

    def test_a_receipt_from_before_is_never_reused(self):
        self.passed()
        f = t.receipt_path(self.repo, self.head)
        rec = json.loads(f.read_text())
        f.write_text(json.dumps({k: rec[k] for k in ("base", "head_sha", "kind", "repo_common_dir", "status", "ts")}))
        r, ran = self.again(self.copy(self.head, self.new_base))
        self.assertEqual((r["verdict"], ran), ("pass", True))

    def test_a_failure_withdraws_the_passes_of_the_same_change(self):
        # Else a flaky test's failure on the rebased commit would be wiped out by asking again.
        self.passed()
        head = self.copy(self.head, self.new_base)
        self.again(head)
        r, _ = self.again(head, test_command="exit 1")
        self.assertEqual(r["verdict"], "fail")
        self.assertFalse(t.receipt_path(self.repo, head).exists())
        self.assertFalse(self.receipt())
        self.assertTrue(self.again(head)[1])

    def test_a_failure_over_another_range_withdraws_them_too(self):
        # The base and the message are the caller's to choose: a failure must not be hidden by choosing others.
        for label in ("another base", "another message"):
            with self.subTest(label):
                self.passed()
                if label == "another base":
                    two = [self.copy(self.head, self.copy(self.base, b, message="between"))
                           for b in (self.base, self.new_base)]
                    self.assertEqual(self.again(two[0], base=self.base)[0]["verdict"], "pass")
                    self.head, head, base = *two, self.new_base
                    self.assertTrue(self.receipt())
                    fails = (head, f"{head}^")
                else:
                    head, base = self.copy(self.head, self.new_base), self.new_base
                    fails = (self.copy(self.head, self.new_base, message="reworded"), self.new_base)
                self.assertEqual(self.again(*fails, test_command="exit 1")[0]["verdict"], "fail")
                self.assertFalse(self.receipt())
                r, ran = self.again(head, base=base)
                self.assertEqual((ran, "reused_from" in r), (True, False), r)

    def test_an_old_pass_is_run_again_however_often_it_was_taken_over(self):
        # Packages, tools and services change with time, and no receipt says so.
        self.passed()
        real = t.dt.datetime

        class Later(real):
            hours = 0

            @classmethod
            def now(cls, tz=None):
                return real.now(tz) + t.dt.timedelta(hours=cls.hours)
        with mock.patch.object(t.dt, "datetime", Later):
            Later.hours = 20
            second = self.copy(self.head, self.new_base)
            self.assertIn("reused_from", self.again(second)[0])
            Later.hours = 30
            third = self.copy(self.head, self.copy(self.base, message="later still"))
            r, ran = self.again(third, base=f"{third}^")
            self.assertEqual((ran, "reused_from" in r), (True, False), r)

    def test_other_programs_on_the_path_are_another_run(self):
        for change in ({"PATH": os.environ["PATH"] + os.pathsep + _DIR}, {t.TEST_PYTHON_ENV: sys.executable}):
            with self.subTest(sorted(change)):
                self.passed(test_command="exit 0")
                with mock.patch.dict(os.environ, change):
                    r, _ = self.again(self.copy(self.head, self.new_base), test_command="exit 0")
                self.assertNotIn("reused_from", r)

    def test_a_pass_that_needed_a_second_try_is_run_again(self):
        self.passed({"a": SideBySide.TOUCHY, "b": SideBySide.SLOW})
        r, ran = self.again(self.copy(self.head, self.new_base))
        self.assertEqual((ran, "reused_from" in r), (True, False), r)

    def test_an_interleaved_range_is_never_a_proof_by_reuse(self):
        self.passed({"a": "sys.path.insert(0, 'src')\nimport app\nassert app.X == 1"}, kind="fix")
        with mock.patch.object(t, "_interleaved", lambda *a: (self.head, self.head)):  # as other commit dates make it
            r, _ = self.again(self.copy(self.head, self.new_base), kind="fix")
        self.assertEqual(r["verdict"], "incomplete", r)

    def test_receipts_that_cannot_be_read_are_none(self):
        self.passed()
        with mock.patch.object(Path, "exists", side_effect=PermissionError), \
                mock.patch.object(Path, "glob", side_effect=PermissionError):
            self.assertIsNone(t._pass_to_keep(self.repo, self.head, "x", "y", "other", None))

    def test_untrusted_settings_reuse_nothing(self):
        self.passed()
        with mock.patch.dict(os.environ, {rc.TRUST_FILE_ENV: os.path.join(_DIR, "none.json")}):
            r, _ = self.again(self.copy(self.head, self.new_base))
        self.assertEqual(r["verdict"], "incomplete", r)


class Calls(Runs):
    """Over the protocol, as a client sees it."""
    # Starts a child that would outlive it, and waits.
    STUCK = ("import subprocess\np = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
             "(log / ('pid-' + name)).write_text(str(os.getpid()) + ' ' + str(p.pid))\ntime.sleep(120)")

    def tearDown(self):
        for p in self.running() if hasattr(self, "log") else []:  # none, unless a test failed
            if alive(p):
                with contextlib.suppress(OSError):  # it ended since
                    os.kill(p, 9)

    def pids(self):
        return [int(x) for f in self.log.glob("pid-*") for x in f.read_text().split()]

    ended = frozenset()

    def running(self):
        """Those not yet seen to have ended. One that has is never looked at again: Windows gives its number to the next
        process, which may be another test's."""
        self.ended |= {p for p in self.pids() if p not in self.ended and not alive(p)}
        return set(self.pids()) - self.ended

    def stdio(self):
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        return stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "proofmark_mcp", "--stdio", "main"],
                                                  env=env, cwd=str(ROOT)))

    def test_progress_is_sent_while_tests_run(self):
        a = self.change({"a": "time.sleep(1)", "b": ""})
        seen = []

        async def heard(progress, total, message):
            seen.append((progress, message))

        async def go():
            with mock.patch.object(srv, "PROGRESS_SECONDS", 0.1):
                async with Client(srv.build_main_server()) as c:
                    return await c.call_tool("verify", {**a, "kind": "other"}, progress_callback=heard)
        r = asyncio.run(go())
        self.assertEqual(r.structured_content["verdict"], "pass", r.content)
        self.assertGreater(len(seen), 3)
        self.assertEqual([p for p, _ in seen], sorted({p for p, _ in seen}))  # each more than the last
        self.assertTrue(any("1 of 2" in m for _, m in seen), seen)

    def test_progress_comes_well_before_a_client_gives_up(self):
        self.assertLessEqual(srv.PROGRESS_SECONDS, 60)

    def test_errors_and_schemas_are_the_plain_functions(self):
        a = self.change({"a": ""})

        async def go():
            async with Client(srv.build_main_server()) as c:
                tools = {x.name: x for x in (await c.list_tools()).tools}
                return tools, await c.call_tool("verify", {**a, "kind": "nonsense"})
        tools, r = asyncio.run(go())
        self.assertTrue(r.is_error)
        self.assertIn("kind must be fix, feature or other", r.content[0].text)
        self.assertEqual(set(tools["verify"].input_schema["properties"]),
                         {"base", "head", "kind", "test_command", "repo", "timeout", "fix_commits"})
        self.assertEqual(tools["verify"].input_schema["required"], ["base"])
        self.assertTrue(tools["verify"].description.startswith('The gates at Superpowers\''))

    def stopped(self):
        self.assertEqual(len(self.pids()), 4)  # both ran side by side, each with a child
        self.assertTrue(until(lambda: not self.running()), "still running")
        self.assertTrue(until(lambda: self.worktrees() == 1), self.git("worktree", "list"))

    def test_a_call_given_up_stops_its_tests(self):
        a = self.change({"a": self.STUCK, "b": self.STUCK})
        t._write_verify_receipt(self.repo, self.head, self.base, "other")  # an earlier pass

        async def go():
            async with Client(self.stdio()) as c:
                async with anyio.create_task_group() as tg:
                    tg.start_soon(c.call_tool, "verify", {**a, "kind": "other"})
                    while len(self.pids()) < 4:
                        await anyio.sleep(0.05)
                    tg.cancel_scope.cancel()
                await anyio.to_thread.run_sync(self.stopped)
                self.assertTrue(self.receipt())  # giving up is no verdict: the pass stands
                # The server still answers.
                r = await c.call_tool("verify", {**a, "kind": "other", "test_command": "exit 0"})
                return r.structured_content["verdict"]
        self.assertEqual(asyncio.run(asyncio.wait_for(go(), 60)), "pass")

    def test_a_child_in_its_own_session_is_stopped_too(self):
        # As a test that starts a server may do. It holds the test's output open as well.
        a = self.change({n: self.STUCK.replace("(120)'])", "(120)'], start_new_session=True)") for n in ("a", "b")})

        async def go():
            async with Client(self.stdio()) as c:
                async with anyio.create_task_group() as tg:
                    tg.start_soon(c.call_tool, "verify", {**a, "kind": "other"})
                    while len(self.pids()) < 4:
                        await anyio.sleep(0.05)
                    tg.cancel_scope.cancel()
                await anyio.to_thread.run_sync(self.stopped)
        asyncio.run(asyncio.wait_for(go(), 60))

    @unittest.skipIf(os.name == "nt", "Windows ends a process without telling it")
    def test_a_server_told_to_end_stops_its_tests(self):
        a = self.change({"a": self.STUCK, "b": self.STUCK})
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "verify", "arguments": {**a, "kind": "other"}}}
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}}
        p = subprocess.Popen([sys.executable, "-m", "proofmark_mcp", "--stdio", "main"], cwd=ROOT, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            p.stdin.write(json.dumps(hello) + "\n")
            p.stdin.flush()
            p.stdout.readline()
            for m in ({"jsonrpc": "2.0", "method": "notifications/initialized"}, call):
                p.stdin.write(json.dumps(m) + "\n")
            p.stdin.flush()
            self.assertTrue(until(lambda: len(self.pids()) == 4))
            p.terminate()
            self.assertEqual(p.wait(20), -signal.SIGTERM)
            self.stopped()
        finally:
            p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()

    def test_a_client_that_leaves_stops_its_tests(self):
        a = self.change({"a": self.STUCK, "b": self.STUCK})

        async def go():
            async with Client(self.stdio()) as c:
                async with anyio.create_task_group() as tg:
                    tg.start_soon(c.call_tool, "verify", {**a, "kind": "other"})
                    while len(self.pids()) < 4:
                        await anyio.sleep(0.05)
                    raise KeyError("the client goes away")
        with self.assertRaises(BaseException):
            asyncio.run(asyncio.wait_for(go(), 60))
        self.stopped()


if __name__ == "__main__":
    unittest.main()
