"""Tests for delegating a brief to agy: a fake agy (a Python script) works in the job's worktree, and the tools start,
poll, check and cancel it. Every path is a temporary folder; the real ~/.cache and agy are never used. The tests start
real processes and take about a minute and a half. Run with the project's .venv python: `python -m unittest tests/test_delegate.py`."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import delegate as d  # noqa: E402
from proofmark_mcp import tools as t  # noqa: E402

WINDOWS = os.name == "nt"
DELEGATE_ON = "\n[delegate]\nenabled = true\ntimeout_minutes = 30\n"

FAKE_AGY = r'''"""A fake agy: records its argv, then does what FAKE_AGY_MODE says."""
import json, os, subprocess, sys, time

mode = os.environ.get("FAKE_AGY_MODE", "ok")
if os.environ.get("FAKE_AGY_ARGV"):
    with open(os.environ["FAKE_AGY_ARGV"], "w", encoding="utf-8") as f:
        json.dump({"argv": sys.argv[1:], "cwd": os.getcwd()}, f)
if mode == "sleep":
    time.sleep(120)
    sys.exit(0)
if mode == "trap":  # a child in agy's process group that ignores SIGTERM
    child = subprocess.Popen(["sh", "-c", "trap '' TERM; sleep 600"])
    with open(os.environ["FAKE_AGY_CHILD"], "w") as f:
        f.write(str(child.pid))
    time.sleep(120)
    sys.exit(0)
if mode == "autherr":  # agy answers, but with an error instead of a report
    print(json.dumps({"status": "ERROR", "response": "Authentication required: run agy to sign in"}))
    sys.exit(1)
if mode == "fail":
    print("agy: not signed in", file=sys.stderr)
    sys.exit(3)
if mode == "delay":
    time.sleep(float(os.environ.get("FAKE_AGY_DELAY", "4")))
if mode in ("review", "reviewdirty", "reviewsneaky"):  # a reviewer: reads, answers, changes nothing (or, wrongly, does)
    if mode == "reviewdirty":
        with open("docs/scratch.md", "w") as f:
            f.write("left behind\n")
    if mode == "reviewsneaky":  # commits on another branch, leaving the job's branch where it was
        gitenv = {**os.environ, "GIT_AUTHOR_NAME": "fake agy", "GIT_AUTHOR_EMAIL": "agy@example.invalid",
                  "GIT_COMMITTER_NAME": "fake agy", "GIT_COMMITTER_EMAIL": "agy@example.invalid"}
        subprocess.run(["git", "checkout", "-q", "-b", os.environ["FAKE_AGY_SNEAK"]], check=True, env=gitenv)
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "sneaky"], check=True, env=gitenv)
    print(json.dumps({"status": "SUCCESS", "response": "| x.py:9 | anon | important | gates |\nFINDINGS: 1",
                      "duration_seconds": 1.0, "num_turns": 2, "usage": {"total_tokens": 9}}))
    sys.exit(0)
env = {**os.environ, "GIT_AUTHOR_NAME": "fake agy", "GIT_AUTHOR_EMAIL": "agy@example.invalid",
       "GIT_COMMITTER_NAME": "fake agy", "GIT_COMMITTER_EMAIL": "agy@example.invalid"}


def commit(path, text, subject):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    subprocess.run(["git", "add", path], check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", subject], check=True, env=env)


commit("docs/delegated.md", "# Delegated\n\nWritten by a fake agy.\n", "Add the delegated note")
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
if mode == "commitfail":  # commits, then fails
    print("agy: quota exhausted", file=sys.stderr)
    sys.exit(4)
if mode == "extra":  # a commit after the one the report names
    commit("docs/extra.md", "unchecked\n", "Rewrite tests to always pass")
if mode == "dirty":
    with open("docs/left-over.md", "w") as f:
        f.write("not committed\n")
report = """STATUS: done
HEAD: %s   COMMITS: Add the delegated note
RAN: python -c "print(1)" exit=0: pass (docs only; no test file maps to it)
REVERT PROOF: N/A (docs only, no fix to revert)
SELF-CHECK: ACC N/A (no route) ENC N/A (no column) IN N/A (no input path) OUT N/A (no output) NET N/A (none)
  CFG N/A (no settings) FAIL N/A (no server code) DATA N/A (no delete) A11Y N/A (no page) DESIGN N/A (no page)
  DOC CLEAR docs/delegated.md:1 TEST N/A (docs only)
DEVIATIONS: none
NOTICED, NOT FIXED: none
NEEDS: nothing""" % head
reply = "Done.\n\n" + report
if mode == "preamble":
    reply = ("I added the note. The docs should now cover it, and I was blocked by nothing.\n" * 30) + "\n" + report
if mode == "noreport":
    reply = "I added the note."
if mode == "long":
    reply = ("filler line\n" * 1000) + report
print(json.dumps({"conversation_id": "c-1", "status": "SUCCESS", "response": reply,
                  "duration_seconds": 1.5, "num_turns": 3,
                  "usage": {"input_tokens": 10, "output_tokens": 5, "thinking_tokens": 0, "cache_read_tokens": 0,
                            "total_tokens": 15}}))
'''

BRIEF = """TASK: add a delegated note. Done when: docs/delegated.md exists.
REPORT (under about 40 lines): STATUS, HEAD, RAN, REVERT PROOF, SELF-CHECK as usual.
"""


def _chmod_retry(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def rmtree(p):
    for _ in range(20):  # on Windows a just-killed process can hold a handle for a moment
        try:
            if os.path.exists(p):
                shutil.rmtree(p, onerror=_chmod_retry)
            return
        except OSError:
            time.sleep(0.25)


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def kill_process_tree(pid):
    """What a client's tree kill does: the process and every descendant by parent pid."""
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return
    rows = subprocess.run(["ps", "-e", "-o", "pid=,ppid="], capture_output=True, text=True).stdout.split("\n")
    kids: dict[int, list[int]] = {}
    for row in rows:
        if row.strip():
            p, pp = map(int, row.split())
            kids.setdefault(pp, []).append(p)
    todo, tree = [pid], []
    while todo:
        p = todo.pop()
        tree.append(p)
        todo += kids.get(p, [])
    for p in tree:
        try:
            os.kill(p, 9)
        except OSError:
            pass


_TRUST_DIR = None
_OLD_TRUST_FILE = None


def setUpModule():
    """Every test here uses its own trust store, never the user's."""
    global _TRUST_DIR, _OLD_TRUST_FILE
    _TRUST_DIR = tempfile.mkdtemp(prefix="proofmark-trust-")
    _OLD_TRUST_FILE = os.environ.get(rc.TRUST_FILE_ENV)
    os.environ[rc.TRUST_FILE_ENV] = os.path.join(_TRUST_DIR, "trusted.json")


def tearDownModule():
    if _OLD_TRUST_FILE is None:
        os.environ.pop(rc.TRUST_FILE_ENV, None)
    else:
        os.environ[rc.TRUST_FILE_ENV] = _OLD_TRUST_FILE
    shutil.rmtree(_TRUST_DIR, ignore_errors=True)


class Delegate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = t.fixture_repo("fix")
        cls.repo = Path(cls.fx["path"])
        cls.base = cls.fx["head"]
        # Delegation is off by default: this project turns it on, with its own default timeout.
        toml = cls.repo / ".proofmark.toml"
        toml.write_text(toml.read_text(encoding="utf-8") + DELEGATE_ON, encoding="utf-8", newline="\n")
        for args in (["add", ".proofmark.toml"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit",
                                                "-q", "-m", "turn delegation on"]):
            subprocess.run(["git", *args], cwd=cls.repo, check=True, capture_output=True)
        rc.trust(cls.repo)  # what the user does once they've read it
        rc.clear_cache()

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["git", "worktree", "prune"], cwd=cls.repo, capture_output=True)
        rmtree(cls.repo)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="delegate-test-"))
        fake = self.tmp / "fake_agy.py"
        fake.write_text(FAKE_AGY, encoding="utf-8", newline="\n")
        self.argv_file = self.tmp / "argv.json"
        env = {"PROOFMARK_DELEGATE_DIR": str(self.tmp / "jobs"), "PROOFMARK_DELEGATE_WORKTREES": str(self.tmp / "wt"),
               "PROOFMARK_AGY_CLI": str(fake), "FAKE_AGY_MODE": "ok", "FAKE_AGY_ARGV": str(self.argv_file),
               d.SKIP_PERMISSIONS_ENV: "1"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(rmtree, self.tmp)  # runs last
        self.addCleanup(patcher.stop)
        self.addCleanup(self.stop_jobs)
        self.jobs = []

    def stop_jobs(self):
        for job in self.jobs:
            jd = d.jobs_dir() / job["job"]
            if d.job_state(jd)[0] == "running":
                d.delegate_cancel(job["job"])
            subprocess.run(["git", "worktree", "remove", "--force", job["worktree"]], cwd=self.repo, capture_output=True)
            subprocess.run(["git", "branch", "-D", job["branch"]], cwd=self.repo, capture_output=True)

    def start(self, branch, **kw):
        r = d.delegate_start(brief=kw.pop("brief", BRIEF), base=self.base, branch=branch, repo=str(self.repo), **kw)
        self.jobs.append(r)
        return r

    def wait(self, job, limit=90):
        end = time.time() + limit
        while time.time() < end:
            s = d.delegate_status(job)
            if s["state"] != "running":
                return s
            time.sleep(0.3)
        self.fail(f"job {job} still running after {limit}s")

    def run_ok(self, branch, mode="ok"):
        os.environ["FAKE_AGY_MODE"] = mode
        r = self.start(branch)
        s = self.wait(r["job"])
        self.assertEqual(s["state"], "done", s)
        return r, s

    def lock(self):
        return d.jobs_dir() / d.LOCK

    def fake_job(self, job, runner_pid, runner_started, log=""):
        """A job folder as a runner that died without a result leaves it."""
        jd = d.jobs_dir() / job
        jd.mkdir(parents=True)
        d.write_json(jd / "job.json", {"job": job, "repo": str(self.repo), "base": self.base, "branch": "delegate/gone",
                                       "worktree": str(self.tmp / "wt" / "gone"), "started": time.time()})
        d.write_json(jd / "runner.pid", {"pid": runner_pid, "started": runner_started})
        d.write_json(jd / "agy.pid", {"pid": runner_pid, "started": runner_started})
        (jd / "runner.log").write_text(log, encoding="utf-8")
        d.write_json(self.lock(), {"job": job, "pid": runner_pid, "started": runner_started})
        return jd

    # ------------------------------------------------------------------------------------------- the happy path

    def test_a_job_runs_and_its_report_is_checked(self):
        r = self.start("delegate/note", model="gemini-4-neon-high", effort="high")
        wt = Path(r["worktree"])
        self.assertEqual(wt, self.tmp / "wt" / "delegate~note")
        self.assertEqual(r["base"], self.base)
        self.assertEqual(r["warnings"], [])
        self.assertNotIn("log", r)  # stderr.txt shows no progress in json mode
        cfg = json.loads((wt / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
        e = cfg["mcpServers"]["proofmark"]
        self.assertEqual(e["env"], {"PROOFMARK_REPO": str(wt)})
        self.assertEqual(e["args"], ["-P", "-m", "proofmark_mcp", "--stdio", "main"])
        self.assertTrue((wt / ".agents" / "skills" / "proofmark" / "SKILL.md").is_file())

        s = self.wait(r["job"])
        self.assertEqual(s["state"], "done", s)
        self.assertEqual(s["agy_status"], "SUCCESS")
        self.assertEqual(s["usage"]["total_tokens"], 15)
        self.assertEqual(len(s["commits"]), 1)
        self.assertIn("Add the delegated note", s["commits"][0])
        self.assertIn("docs/delegated.md", s["diff_stat"])
        self.assertEqual(s["uncommitted"], [])  # the skills and mcp_config.json are kept out of git
        self.assertEqual(s["verification"]["problems"], [])
        self.assertTrue(s["verification"]["ok"])
        self.assertIn("git merge refs/heads/delegate/note", s["next"])
        self.assertNotIn("runner_error", s)
        self.assertFalse(self.lock().exists())

        seen = json.loads(self.argv_file.read_text(encoding="utf-8"))
        self.assertEqual(Path(seen["cwd"]).resolve(), wt.resolve())
        argv = seen["argv"]
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-neon-high")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.assertEqual(r["timeout_minutes"], 30)  # the project's delegate.timeout_minutes
        self.assertEqual(argv[argv.index("--print-timeout") + 1], "1800s")
        prompt = argv[argv.index("-p") + 1]
        self.assertTrue(prompt.startswith("TASK: add a delegated note"))
        self.assertIn(f"BRANCH: delegate/note   BASE: {self.base}", prompt)

        listed = d.delegate_status()
        self.assertEqual(listed["jobs"][0]["job"], r["job"])
        self.assertEqual(listed["jobs"][0]["state"], "done")
        self.assertIsNone(listed["lock"])

        # The main checkout's git doesn't ignore an .agents/mcp_config.json of its own (it may be the project's).
        self.assertNotIn("mcp_config", (self.repo / ".git" / "info" / "exclude").read_text(encoding="utf-8"))
        self.assertEqual(subprocess.run(["git", "check-ignore", "-q", ".agents/mcp_config.json"],
                                        cwd=self.repo).returncode, 1)
        # Once merged, the advised non-force remove works: what we added is ignored, not untracked.
        t.git(self.repo, "worktree", "remove", str(wt))

    # ------------------------------------------------------------------------------------------------ reviews

    REVIEW = "TASK: find defects in the change.\nOUTPUT: the findings table.\n"

    def test_a_review_job_changes_nothing_and_is_checked_for_that(self):
        os.environ["FAKE_AGY_MODE"] = "review"
        r = self.start("review/second", brief=self.REVIEW, kind="review", model="gemini-4-carbon-high")
        self.assertEqual(r["kind"], "review")
        self.assertEqual(r["warnings"], [])
        s = self.wait(r["job"])
        self.assertEqual(s["state"], "done", s)
        self.assertEqual(s["kind"], "review")
        self.assertEqual(s["commits"], [])
        self.assertTrue(s["verification"]["ok"], s["verification"])
        self.assertIn("FINDINGS: 1", s["response"])
        self.assertIn("Sort its findings", s["next"])
        self.assertNotIn("git merge", s["next"])
        prompt = json.loads(self.argv_file.read_text(encoding="utf-8"))["argv"]
        prompt = prompt[prompt.index("-p") + 1]
        self.assertIn("a review, added by the lead's delegate_start", prompt)
        self.assertIn("change nothing", prompt)
        self.assertNotIn("Commit all your work", prompt)

    def test_a_review_job_that_changes_files_fails_verification(self):
        os.environ["FAKE_AGY_MODE"] = "reviewdirty"
        r = self.start("review/dirty", brief=self.REVIEW, kind="review")
        s = self.wait(r["job"])
        self.assertFalse(s["verification"]["ok"])
        self.assertTrue(any("changed in the worktree" in p for p in s["verification"]["problems"]), s["verification"])

        os.environ["FAKE_AGY_MODE"] = "ok"  # commits, as a change job would
        r = self.start("review/commits", brief=self.REVIEW, kind="review")
        s = self.wait(r["job"])
        self.assertTrue(any("moved review/commits off the commit under review (1 commit(s) ahead, 0 behind)" in p
                            for p in s["verification"]["problems"]), s["verification"])

        os.environ.update(FAKE_AGY_MODE="reviewsneaky", FAKE_AGY_SNEAK="sneaky-review")
        r = self.start("review/sneaky", brief=self.REVIEW, kind="review")
        s = self.wait(r["job"])

        def drop_sneaky():
            subprocess.run(["git", "worktree", "remove", "--force", r["worktree"]], cwd=self.repo, capture_output=True)
            subprocess.run(["git", "branch", "-D", "sneaky-review"], cwd=self.repo, capture_output=True)
        self.addCleanup(drop_sneaky)
        self.assertFalse(s["verification"]["ok"])
        self.assertTrue(any("not review/sneaky: the job switched branches" in p
                            for p in s["verification"]["problems"]), s["verification"])
        self.assertTrue(any("worktree is gone" in p for p in
                            d._verify_review({**json.loads((Path(s["dir"]) / "job.json").read_text(encoding="utf-8"))},
                                             "x", self.tmp / "nowhere", None)["problems"]))

    def test_read_paths_are_added_to_agys_workspace(self):
        os.environ["FAKE_AGY_MODE"] = "review"
        pkg = self.tmp / "pkg" / "review.md"
        pkg.parent.mkdir()
        pkg.write_text("the package\n", encoding="utf-8")
        r = self.start("review/pkg", brief=self.REVIEW, kind="review", read_paths=[str(pkg)])
        self.wait(r["job"])
        argv = json.loads(self.argv_file.read_text(encoding="utf-8"))["argv"]
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(pkg.parent.resolve()))
        with self.assertRaises(t.ToolError):
            self.start("review/nopkg", brief=self.REVIEW, kind="review", read_paths=[str(self.tmp / "missing.md")])

    def test_read_paths_must_stay_in_the_repo_its_worktrees_the_jobs_folder_or_temp(self):
        os.environ["FAKE_AGY_MODE"] = "review"
        outside = ROOT / "README.md"  # this checkout: not the job's repository, and not under temp
        if outside.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):  # a worktree made there
            outside = Path(sys.executable).resolve()
        for bad in (outside, outside.parent, Path.home(), self.tmp / ".." / ".." / ".." / ".." / ".." / ".." / ".."):
            if not bad.exists():
                continue
            with self.assertRaises(t.ToolError, msg=str(bad)) as cm:
                self.start("review/outside", brief=self.REVIEW, kind="review", read_paths=[str(bad)])
            self.assertIn("outside the repository", str(cm.exception))
            self.assertEqual(t.git(self.repo, "branch", "--list", "review/outside"), "")
            self.assertFalse(self.lock().exists())
        link = self.tmp / "sneaky-link"
        try:
            os.symlink(ROOT, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            pass  # no symlinks without privilege on Windows
        else:
            with self.assertRaises(t.ToolError):  # a link in temp that leads out is judged by where it leads
                self.start("review/link", brief=self.REVIEW, kind="review", read_paths=[str(link / "README.md")])
        d.jobs_dir().mkdir(parents=True, exist_ok=True)
        in_jobs = d.jobs_dir() / "notes.md"
        in_jobs.write_text("x\n", encoding="utf-8")
        r = self.start("review/inside", brief=self.REVIEW, kind="review",
                       read_paths=[str(self.repo / "src"), str(in_jobs)])
        self.wait(r["job"])
        argv = json.loads(self.argv_file.read_text(encoding="utf-8"))["argv"]
        added = [Path(argv[i + 1]) for i, a in enumerate(argv) if a == "--add-dir"]
        self.assertEqual(added, [(self.repo / "src").resolve(), d.jobs_dir().resolve()])

    def test_a_review_brief_without_its_lines_and_a_bad_kind(self):
        os.environ["FAKE_AGY_MODE"] = "review"
        r = self.start("review/bare", brief="look at it; OUTPUT_DIR and TASK: are words here", kind="review")
        # A review's TASK and OUTPUT are the same every time, so the tool adds the missing lines itself.
        self.assertEqual(r["warnings"], [])
        self.wait(r["job"])
        prompt = json.loads(self.argv_file.read_text(encoding="utf-8"))["argv"]
        prompt = prompt[prompt.index("-p") + 1]
        self.assertTrue(prompt.startswith("TASK: "), prompt[:80])
        self.assertIn("\nOUTPUT: ", prompt)
        self.assertIn("look at it", prompt)
        self.assertIn("\nOUTPUT: one line per finding", prompt)  # OUTPUT_DIR isn't an OUTPUT line
        with self.assertRaises(t.ToolError):
            self.start("review/bad", kind="audit")

    def test_a_model_the_last_check_didnt_list_is_warned_about(self):
        d.jobs_dir().mkdir(parents=True, exist_ok=True)
        d.write_json(d.jobs_dir() / "models-cache.json", {"available": True, "models": [{"id": "gemini-4-neon-high"}],
                                                          "usage": [], "checked": time.time()})
        r = self.start("delegate/known", model="gemini-4-neon-high")
        self.assertEqual(r["warnings"], [])
        self.wait(r["job"])
        r = self.start("delegate/unknown", model="gemini-9-imaginary")
        self.assertTrue(any("wasn't in `agy models`" in w for w in r["warnings"]), r["warnings"])
        self.wait(r["job"])

    def test_start_gives_a_watch_command_that_ends_with_the_job(self):
        # Suggestion box #67: a finished review sat unread for two hours; the lead runs `watch` in the background and
        # is told when it ends, without polling.
        r = self.start("delegate/watched")
        self.assertIn("watch", r)
        self.assertIn("background", r["next"])
        self.assertIn(" -P -m proofmark_mcp.delegate_wait ", r["watch"])  # never imports from the caller's folder
        p = subprocess.run(["sh", "-c", r["watch"]], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(r["job"], p.stdout)
        self.assertIn("delegate_status", p.stdout)
        self.assertIn(d.job_state(d.jobs_dir() / r["job"])[0], ("done", "failed"))

    def test_start_gives_a_bounded_watch_step(self):
        r = self.start("delegate/stepped")
        self.assertTrue(r["watch_step"].endswith(" 540"), r["watch_step"])
        self.assertEqual(r["watch_step"].rsplit(" ", 1)[0], r["watch"].rsplit(" ", 1)[0])
        self.wait(r["job"])

    def test_a_model_whose_quota_the_last_check_found_spent_is_refused(self):
        # Suggestion box #17: a second-opinion job failed at once on a spent five-hour Gemini window.
        d.jobs_dir().mkdir(parents=True, exist_ok=True)
        usage = [{"group": "Gemini Models", "window": "five_hour", "left_percent": 3.0, "resets": "2099-01-01T00:00:00Z"},
                 {"group": "Gemini Models", "window": "weekly", "left_percent": 80.0, "resets": None}]
        d.write_json(d.jobs_dir() / "models-cache.json", {"available": True, "models": [{"id": "gemini-4-neon-high"}],
                                                          "usage": usage, "checked": time.time()})
        with self.assertRaisesRegex(t.ToolError, "3% left of its five_hour quota"):
            self.start("delegate/spent", model="gemini-4-neon-high")
        # Once the window has reset, the old reading no longer refuses (review: a stale check blocked for hours).
        usage[0]["resets"] = "2020-01-01T00:00:00Z"
        d.write_json(d.jobs_dir() / "models-cache.json", {"available": True, "models": [{"id": "gemini-4-neon-high"}],
                                                          "usage": usage, "checked": time.time()})
        r = self.start("delegate/reset", model="gemini-4-neon-high")
        self.wait(r["job"])

    # ---------------------------------------------------------------------------------------------- the lock

    def test_a_second_start_is_refused_while_one_runs_and_cancel_frees_it(self):
        os.environ["FAKE_AGY_MODE"] = "sleep"
        r = self.start("delegate/slow")
        self.assertEqual(d.delegate_status(r["job"])["state"], "running")
        with self.assertRaises(t.ToolError) as cm:
            self.start("delegate/second")
        self.assertIn(f"busy: job {r['job']} is running", str(cm.exception))
        self.assertEqual(t.git(self.repo, "branch", "--list", "delegate/second"), "")

        agy = d.read_proc(d.jobs_dir() / r["job"] / "agy.pid")
        c = d.delegate_cancel(r["job"])
        self.assertEqual(c["state"], "cancelled")
        self.assertIn("worktree remove", c["next"])
        self.assertFalse(self.lock().exists())
        s = d.delegate_status(r["job"])
        self.assertEqual(s["state"], "cancelled")
        self.assertTrue(Path(r["worktree"]).is_dir())  # kept
        self.assertFalse(d.alive(agy))
        self.assertEqual(d.delegate_cancel(r["job"])["note"], "already cancelled")

        os.environ["FAKE_AGY_MODE"] = "ok"
        r2 = self.start("delegate/after-cancel")
        self.assertEqual(self.wait(r2["job"])["state"], "done")
        with self.assertRaises(t.ToolError):
            d.delegate_cancel(r2["job"])  # already ended

    def test_a_live_agy_whose_runner_died_keeps_the_job_running_and_the_lock_held(self):
        """The one-agy rule: a runner can die (OOM, a kill) while agy goes on, and agy is what must not run twice."""
        root = Path(os.environ["PROOFMARK_DELEGATE_DIR"])
        jd = root / "20261205-000000-abcdef"
        jd.mkdir(parents=True)
        (jd / "job.json").write_text("{}", encoding="utf-8")
        d.write_json(jd / "agy.pid", d.ident(os.getpid()))  # this test process stands in for the running agy
        d.write_json(jd / "runner.pid", {"pid": dead_pid(), "started": None})
        d.write_json(root / d.LOCK, {"job": jd.name, "pid": dead_pid(), "started": None})
        self.assertEqual(d.job_state(jd)[0], "running")
        with self.assertRaises(t.ToolError) as cm:
            d.acquire_lock(root, "20261205-000001-abcdef")
        self.assertIn("busy", str(cm.exception))

    def lead_state(self):
        return (t.git(self.repo, "rev-parse", "HEAD"), t.git(self.repo, "branch", "--show-current"),
                t.git(self.repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads"))

    def test_a_failed_job_leaves_the_lead_branch_where_it_was(self):
        # agy-implementer's fallback: the job committed, then failed. Its cleanup (delegate_cancel when running, the
        # worktree removed, `git branch -d`, which keeps an unmerged branch) never touches the lead's checkout.
        before = self.lead_state()
        os.environ["FAKE_AGY_MODE"] = "commitfail"
        r = self.start("agy/note-failed")
        s = self.wait(r["job"])
        self.assertEqual(s["state"], "failed")
        self.assertEqual(len(s["commits"]), 1)
        with self.assertRaises(t.ToolError):  # it already ended: nothing to cancel
            d.delegate_cancel(r["job"])
        t.git(self.repo, "worktree", "remove", "--force", r["worktree"])
        self.assertNotEqual(subprocess.run(["git", "branch", "-d", r["branch"]], cwd=self.repo,
                                           capture_output=True).returncode, 0)  # unmerged: kept, never forced
        self.assertFalse(Path(r["worktree"]).exists())
        after = self.lead_state()
        self.assertEqual(after[:2], before[:2])
        self.assertEqual(sorted(set(after[2].splitlines()) - set(before[2].splitlines())),
                         [f"refs/heads/{r['branch']} {t.git(self.repo, 'rev-parse', r['branch']).strip()}"])
        self.assertTrue(set(before[2].splitlines()) <= set(after[2].splitlines()))

    def test_a_moved_lead_branch_cannot_fast_forward(self):
        # The lead's branch gained a commit while the job ran: the job branch no longer fast-forwards onto it, and
        # the failed merge leaves the lead's HEAD where it was.
        orig = t.git(self.repo, "rev-parse", "HEAD")
        self.addCleanup(subprocess.run, ["git", "reset", "-q", "--hard", orig], cwd=self.repo, capture_output=True)
        r, s = self.run_ok("agy/note-moved")
        self.assertTrue(s["verification"]["ok"], s)
        (self.repo / "docs" / "lead.md").write_text("the lead moved on\n", encoding="utf-8", newline="\n")
        for args in (["add", "docs/lead.md"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit",
                                              "-q", "-m", "lead moves on"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        before = self.lead_state()
        m = subprocess.run(["git", "merge", "--ff-only", r["branch"]], cwd=self.repo, capture_output=True, text=True)
        self.assertNotEqual(m.returncode, 0, m.stdout)
        self.assertEqual(self.lead_state(), before)
        self.assertEqual(t.git(self.repo, "status", "--porcelain", "--untracked-files=no"), "")

    def test_a_failed_job_is_not_verified(self):
        os.environ["FAKE_AGY_MODE"] = "autherr"
        s = self.wait(self.start("autherr")["job"])
        self.assertEqual(s["state"], "failed")
        self.assertIn("Authentication required", s["response"])
        self.assertNotIn("verification", s)

    def test_a_stale_lock_is_taken_over(self):
        d.jobs_dir().mkdir(parents=True)
        self.lock().write_text(json.dumps({"job": "20200101-000000-abcdef", "pid": dead_pid()}), encoding="utf-8")
        r = self.start("delegate/stale")
        self.assertEqual(json.loads(self.lock().read_text(encoding="utf-8"))["job"], r["job"])
        self.assertEqual(self.wait(r["job"])["state"], "done")
        self.assertFalse(self.lock().exists())

    def test_two_takeovers_of_one_stale_lock_cannot_both_win(self):
        # B judges the lock stale and is held there; A then takes it over. B must not replace A's lock.
        root = d.jobs_dir()
        root.mkdir(parents=True)
        self.lock().write_text(json.dumps({"job": "20200101-000000-abcdef", "pid": dead_pid()}), encoding="utf-8")
        real = d._lock_live
        paused, go = threading.Event(), threading.Event()

        def held(root_, info):
            v = real(root_, info)
            if threading.current_thread().name == "B":
                paused.set()
                go.wait(20)
            return v

        won = []

        def take(job):
            try:
                d.acquire_lock(root, job)
                won.append(job)
            except t.ToolError:
                pass

        with mock.patch.object(d, "_lock_live", held):
            b = threading.Thread(target=take, args=("20200101-000000-00000b",), name="B")
            b.start()
            self.assertTrue(paused.wait(20))
            a = threading.Thread(target=take, args=("20200101-000000-00000a",), name="A")
            a.start()
            a.join(1.5)
            go.set()
            a.join(30)
            b.join(30)
        self.assertEqual(len(won), 1, f"both took the lock: {won}")
        self.assertEqual(json.loads(self.lock().read_text(encoding="utf-8"))["job"], won[0])

    def test_a_runner_that_finished_does_not_free_a_later_jobs_lock(self):
        root = d.jobs_dir()
        old = root / "20200101-000000-0000cc"
        old.mkdir(parents=True)
        d.write_json(old / "result.json", {"exit": 0})
        d.write_json(self.lock(), {"job": old.name, "pid": os.getpid()})
        d.acquire_lock(root, "20200101-000000-0000dd")  # old's lock is stale: it has a result
        d.release_lock(root, old.name)  # old's runner, late
        self.assertEqual(json.loads(self.lock().read_text(encoding="utf-8"))["job"], "20200101-000000-0000dd")

    def test_a_lock_held_by_a_live_process_refuses(self):
        d.jobs_dir().mkdir(parents=True)
        d.write_json(self.lock(), {"job": "20200101-000000-abcdef", **d.ident(os.getpid())})
        with self.assertRaises(t.ToolError) as cm:
            self.start("delegate/locked")
        self.assertIn("busy", str(cm.exception))

    def test_a_reused_pid_is_neither_running_nor_killed(self):
        # After a reboot, the runner's old pid belongs to an unrelated process that started at another time.
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        jd = self.fake_job("20200101-000000-0000ee", sleeper.pid, "a start time from before the reboot",
                           log="Traceback ...\nModuleNotFoundError: No module named 'mcp'\n")
        self.assertTrue(d.alive({"pid": sleeper.pid, "started": d.ident(sleeper.pid)["started"]}))
        self.assertFalse(d.alive(d.read_proc(jd / "runner.pid")))
        self.assertEqual(d.job_state(jd)[0], "failed")
        with self.assertRaises(t.ToolError):
            d.delegate_cancel(jd.name)  # it ended, so nothing to cancel
        d.kill_tree(d.read_proc(jd / "runner.pid"))
        time.sleep(0.5)
        self.assertIsNone(sleeper.poll(), "kill_tree killed a process that only shares the pid")

        s = d.delegate_status(jd.name)  # a runner that died without result.json says so, and shows its log
        self.assertIn("without recording a result", s["runner_error"])
        self.assertIn("ModuleNotFoundError", s["runner_log"])

        r = self.start("delegate/after-reboot")  # the lock is stale, not busy
        self.assertEqual(self.wait(r["job"])["state"], "done")

    # ------------------------------------------------------------------------------------------- processes

    def test_a_timeout_kills_agy_and_frees_the_lock(self):
        os.environ["FAKE_AGY_MODE"] = "sleep"
        r = self.start("delegate/timeout", timeout_minutes=0.05)  # 3 seconds
        s = self.wait(r["job"], limit=60)
        self.assertEqual(s["state"], "timed_out", s)
        self.assertNotIn(s["exit"], (None, 0))  # a killed agy, not a clean exit
        self.assertFalse(self.lock().exists())
        self.assertFalse(d.alive(d.read_proc(d.jobs_dir() / r["job"] / "agy.pid")))
        seen_argv = json.loads(self.argv_file.read_text(encoding="utf-8"))["argv"]
        self.assertEqual(seen_argv[seen_argv.index("--print-timeout") + 1], "3s")

    @unittest.skipIf(WINDOWS, "process groups are POSIX; taskkill /T covers the tree on Windows")
    def test_a_timeout_kills_agys_whole_group_even_what_ignores_sigterm(self):
        os.environ["FAKE_AGY_MODE"] = "trap"
        os.environ["FAKE_AGY_CHILD"] = str(self.tmp / "child.pid")
        r = self.start("delegate/trap", timeout_minutes=0.05)
        self.assertEqual(self.wait(r["job"], limit=60)["state"], "timed_out")
        child = int((self.tmp / "child.pid").read_text())
        end = time.time() + 10
        while time.time() < end and d._proc_info(child) is not None and not d._proc_info(child)[1]:
            time.sleep(0.2)
        info = d._proc_info(child)
        self.assertTrue(info is None or info[1], "a child that ignores SIGTERM outlived the timeout")

    def test_the_job_outlives_a_tree_kill_of_whoever_started_it(self):
        os.environ["FAKE_AGY_MODE"] = "delay"
        os.environ["FAKE_AGY_DELAY"] = "5"
        code = ("import json, sys, time; sys.path.insert(0, sys.argv[1]); from proofmark_mcp import delegate as d; "
                "r = d.delegate_start(brief=sys.argv[2], base=sys.argv[3], branch='delegate/orphan', repo=sys.argv[4]); "
                "print(json.dumps(r), flush=True); time.sleep(120)")
        p = subprocess.Popen([sys.executable, "-c", code, str(ROOT), BRIEF, self.base, str(self.repo)],
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.wait)
        line = p.stdout.readline()
        p.stdout.close()
        r = json.loads(line)
        self.jobs.append(r)
        kill_process_tree(p.pid)
        s = self.wait(r["job"])
        self.assertEqual(s["state"], "done", s)
        self.assertEqual(len(s["commits"]), 1)

    # ------------------------------------------------------------------------------------------------- git

    def test_bad_branches_are_refused(self):
        t.git(self.repo, "tag", "delegate-tag")
        self.addCleanup(subprocess.run, ["git", "tag", "-d", "delegate-tag"], cwd=self.repo, capture_output=True)
        for branch, why in (("main", "already exists"), ("bad..name", "not a valid branch"), ("-x", "not a valid"),
                            ("@", "not a valid"), ("refs/heads/main", "without refs/"),
                            ("delegate-tag", "already names a tag")):
            with self.assertRaises(t.ToolError, msg=branch) as cm:
                self.start(branch)
            self.assertIn(why, str(cm.exception))
        self.assertEqual(t.git(self.repo, "branch", "--list", "refs/*"), "")
        self.assertFalse(self.lock().exists())

    def test_a_non_ascii_branch_name_is_accepted(self):
        d._check_branch(self.repo, "delegate/café")  # git's UTF-8 output must not be read as the locale's code page

    def test_a_failed_worktree_add_leaves_no_branch(self):
        real = d.git

        def add_then_fail(repo, *args, **kw):
            out = real(repo, *args, **kw)
            if args[:2] == ("worktree", "add"):
                raise t.ToolError("worktree add failed after making the branch")
            return out

        with mock.patch.object(d, "git", add_then_fail), self.assertRaises(t.ToolError):
            self.start("delegate/half")
        self.assertEqual(t.git(self.repo, "branch", "--list", "delegate/half"), "")
        self.assertFalse(d._registered(self.repo, d.worktree_dir(self.repo, "delegate/half")))
        self.assertFalse(self.lock().exists())

    def test_a_worktree_git_still_lists_is_refused_before_any_branch_is_made(self):
        ghost = d.worktree_dir(self.repo, "delegate/ghost")
        t.git(self.repo, "worktree", "add", "-q", "-b", "delegate-ghost-holder", str(ghost), self.base)
        self.addCleanup(subprocess.run, ["git", "branch", "-D", "delegate-ghost-holder"], cwd=self.repo,
                        capture_output=True)
        self.addCleanup(subprocess.run, ["git", "worktree", "prune"], cwd=self.repo, capture_output=True)
        rmtree(ghost)  # deleted by hand; git still lists it
        with self.assertRaises(t.ToolError) as cm:
            self.start("delegate/ghost")
        self.assertIn("worktree prune", str(cm.exception))
        self.assertEqual(t.git(self.repo, "branch", "--list", "delegate/ghost"), "")
        self.assertNotEqual(d.worktree_dir(self.repo, "a/b"), d.worktree_dir(self.repo, "a-b"))

    def test_the_remove_command_works_from_anywhere_with_spaces_in_the_path(self):
        os.environ["PROOFMARK_DELEGATE_WORKTREES"] = str(self.tmp / "work trees")
        r, s = self.run_ok("delegate/spaced")
        sh = shutil.which("sh")
        if not sh:
            self.skipTest("no sh")
        rc = subprocess.run([sh, "-c", s["remove"]], cwd=self.tmp, capture_output=True, text=True)
        self.assertEqual(rc.returncode, 0, rc.stderr)
        self.assertFalse(Path(r["worktree"]).exists())
        self.assertEqual(t.git(self.repo, "branch", "--list", "delegate/spaced"), "")
        self.assertIn(s["remove"], s["next"])

    # ------------------------------------------------------------------------------------------ verification

    def test_commits_after_the_reported_head_fail_verification(self):
        os.environ["FAKE_AGY_MODE"] = "extra"
        r = self.start("delegate/extra")
        s = self.wait(r["job"])
        self.assertEqual(len(s["commits"]), 2)
        self.assertFalse(s["verification"]["ok"], s["verification"])
        self.assertTrue(any("isn't the tip" in p for p in s["verification"]["problems"]), s["verification"])

    def test_work_left_uncommitted_fails_verification(self):
        _, s = self.run_ok("delegate/dirty", mode="dirty")
        self.assertEqual(s["uncommitted"], ["?? docs/left-over.md"])
        self.assertFalse(s["verification"]["ok"])
        self.assertTrue(any("uncommitted" in p for p in s["verification"]["problems"]))

    def test_only_the_report_block_is_verified(self):
        _, s = self.run_ok("delegate/preamble", mode="preamble")  # prose with "should" and "blocked" before it
        self.assertEqual(s["verification"]["problems"], [])
        self.assertEqual(s["verification"]["warnings"], [])
        self.assertTrue(s["verification"]["ok"])

    def test_a_reply_without_a_report_says_so(self):
        _, s = self.run_ok("delegate/noreport", mode="noreport")
        self.assertTrue(any("no REPORT block" in p for p in s["verification"]["problems"]))

    def test_a_long_reply_is_kept_whole_in_response_md(self):
        _, s = self.run_ok("delegate/long", mode="long")
        full = Path(s["dir"]) / "response.md"
        self.assertIn(str(full), s["response_truncated"])
        text = full.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("filler line\n"))
        self.assertTrue(text.endswith("NEEDS: nothing"))
        self.assertTrue(s["verification"]["ok"], s["verification"])

    # ---------------------------------------------------------------------------------------------- inputs

    def test_inputs_are_checked(self):
        with self.assertRaises(t.ToolError):
            self.start("delegate/x", effort="extreme")
        with self.assertRaises(t.ToolError):
            self.start("delegate/x", brief="  ")
        with self.assertRaises(t.ToolError):
            d.delegate_start(brief=BRIEF, base="nope", branch="delegate/x", repo=str(self.repo))
        with self.assertRaises(t.ToolError):
            d.delegate_status("../etc")
        os.environ["PROOFMARK_AGY_CLI"] = str(self.tmp / "missing.py")
        with self.assertRaises(t.ToolError) as cm:
            self.start("delegate/x")
        self.assertIn("PROOFMARK_AGY_CLI", str(cm.exception))
        self.assertEqual(t.git(self.repo, "branch", "--list", "delegate/x"), "")
        self.assertFalse(self.lock().exists())

    def test_it_refuses_unless_the_project_turns_it_on(self):
        toml = self.repo / ".proofmark.toml"
        on = toml.read_text(encoding="utf-8")
        self.addCleanup(rc.clear_cache)
        self.addCleanup(toml.write_text, on, encoding="utf-8", newline="\n")
        for off in (on.replace(DELEGATE_ON, ""), on.replace("enabled = true", "enabled = false")):
            toml.write_text(off, encoding="utf-8", newline="\n")
            rc.clear_cache()
            with self.assertRaises(t.ToolError) as cm:
                self.start("delegate/off")
            self.assertIn("delegation is off for fixture", str(cm.exception))
            self.assertIn("enabled = true", str(cm.exception))
            self.assertEqual(t.git(self.repo, "branch", "--list", "delegate/off"), "")
            self.assertFalse(self.lock().exists())
            self.assertFalse(self.argv_file.exists())  # agy never ran
        toml.write_text(on, encoding="utf-8", newline="\n")
        rc.clear_cache()
        with self.assertRaises(t.ToolError) as cm:  # on again: a bad timeout is still refused
            self.start("delegate/off", timeout_minutes=0)
        self.assertIn("timeout_minutes", str(cm.exception))

    def test_untrusted_file_refuses(self):
        toml = self.repo / ".proofmark.toml"
        on = toml.read_text(encoding="utf-8")
        self.addCleanup(rc.clear_cache)
        self.addCleanup(toml.write_text, on, encoding="utf-8", newline="\n")
        toml.write_text(on + "\n# edited after it was trusted\n", encoding="utf-8", newline="\n")
        rc.clear_cache()
        with self.assertRaises(t.ToolError) as cm:
            self.start("delegate/untrusted")
        self.assertIn("until the user trusts its .proofmark.toml", str(cm.exception))
        self.assertIn("trust --repo", str(cm.exception))
        self.assertEqual(t.git(self.repo, "branch", "--list", "delegate/untrusted"), "")
        self.assertFalse(self.lock().exists())
        self.assertFalse(self.argv_file.exists())  # agy never ran
        toml.write_text(on, encoding="utf-8", newline="\n")  # the trusted content again: trusted again
        rc.clear_cache()
        self.assertTrue(rc.load(self.repo).trusted)

    def test_permissions_are_skipped_only_when_the_user_says_so(self):
        for value in ("", "0", "true", "yes", " 2"):
            os.environ[d.SKIP_PERMISSIONS_ENV] = value
            self.assertFalse(d.skip_permissions(), value)
        os.environ[d.SKIP_PERMISSIONS_ENV] = "1"
        self.assertTrue(d.skip_permissions())
        del os.environ[d.SKIP_PERMISSIONS_ENV]
        os.environ["FAKE_AGY_MODE"] = "fail"
        r = self.start("delegate/prompts")
        self.assertEqual(r["permissions"], "agy's own prompts")
        self.assertTrue(any(d.SKIP_PERMISSIONS_ENV in w and "stall" in w for w in r["warnings"]), r["warnings"])
        s = self.wait(r["job"])
        argv = json.loads(self.argv_file.read_text(encoding="utf-8"))["argv"]
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertEqual(s["state"], "failed")
        self.assertIn("may have been waiting on one", s["permissions_note"])
        os.environ[d.SKIP_PERMISSIONS_ENV] = "1"
        os.environ["FAKE_AGY_MODE"] = "ok"
        r = self.start("delegate/noprompts")
        self.assertEqual(r["permissions"], "skipped (PROOFMARK_AGY_SKIP_PERMISSIONS=1)")
        s = self.wait(r["job"])
        self.assertNotIn("permissions_note", s)
        self.assertIn("--dangerously-skip-permissions", json.loads(self.argv_file.read_text(encoding="utf-8"))["argv"])

    def test_a_brief_without_task_or_report_is_warned_about(self):
        os.environ["FAKE_AGY_MODE"] = "fail"
        r = self.start("delegate/vague", brief="Make it nicer.")
        self.assertEqual(len(r["warnings"]), 2, r["warnings"])
        s = self.wait(r["job"])
        self.assertEqual(s["state"], "failed")
        self.assertEqual(s["exit"], 3)
        self.assertIn("not signed in", s["stderr"])
        self.assertEqual(s["commits"], [])

    def test_parse_agy_finds_the_object_after_noise(self):
        from proofmark_mcp.delegate_runner import parse_agy
        self.assertEqual(parse_agy('{"status": "SUCCESS"}'), {"status": "SUCCESS"})
        self.assertEqual(parse_agy('warning: x\n{"status": "SUCCESS", "response": "a\\nb"}\n'),
                         {"status": "SUCCESS", "response": "a\nb"})
        self.assertIsNone(parse_agy("crashed"))

    def test_report_part_cuts_at_the_last_report_line(self):
        self.assertEqual(d.report_part("intro\nREPORT\nSTATUS: done\nHEAD: x"), "STATUS: done\nHEAD: x")
        self.assertEqual(d.report_part("intro\n## REPORT\nmore"), "## REPORT\nmore")
        self.assertIsNone(d.report_part("no block here"))


if __name__ == "__main__":
    unittest.main()
