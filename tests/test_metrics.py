"""Tests for `metrics report --by change`: tokens tied to changes from synthetic Claude Code transcripts, delegated
Antigravity jobs and the review-round log; what a project's .proofmark.toml changes in metrics; and check-weakened
reading its settings from .proofmark.toml. Run: `python -m unittest tests/test_metrics.py`."""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METRICS = ROOT / "skills" / "workflow" / "scripts" / "metrics"
CHECK_WEAKENED = ROOT / "skills" / "workflow" / "scripts" / "check-weakened"
JOB = "20261201-100400-abcdef"
LISTED = "20261130-090000-123456"
TIMED_OUT = "20261202-100105-fedcba"


def call(id_, ts, branch, fresh, cached=0):
    return {"type": "assistant", "timestamp": ts, "gitBranch": branch,
            "message": {"id": id_, "model": "claude-opus-5-5",
                        "usage": {"input_tokens": fresh, "output_tokens": 0, "cache_read_input_tokens": cached}}}


def tool(ts, branch, tool_id, name, result, msg_id):
    """A tool call (no usage of its own) and its result, as two transcript lines."""
    return [{"type": "assistant", "timestamp": ts, "gitBranch": branch,
             "message": {"id": msg_id, "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": {}}]}},
            {"type": "user", "timestamp": ts, "gitBranch": branch,
             "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id,
                                                       "content": json.dumps(result)}]}}]


def write(path, lines, extra=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines) + extra, encoding="utf-8", newline="\n")


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


def git_repo(path, toml=None, files=None):
    """A git repository with one commit holding .proofmark.toml (when given) and files."""
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    files = {**({".proofmark.toml": toml} if toml is not None else {}), **(files or {"README.md": "x\n"})}
    for rel, text in files.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text, encoding="utf-8", newline="\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    return path.resolve()


def bash(ts, branch, tool_id, command, msg_id):
    """A Bash tool call, as a transcript line."""
    return {"type": "assistant", "timestamp": ts, "gitBranch": branch,
            "message": {"id": msg_id, "content": [{"type": "tool_use", "id": tool_id, "name": "Bash",
                                                   "input": {"command": command}}]}}


def encode(path):
    """Claude Code's folder name for a working folder."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def job_dir(root, job, meta, result):
    d = root / job
    d.mkdir(parents=True)
    (d / "job.json").write_text(json.dumps(meta))
    (d / "result.json").write_text(json.dumps(result))


class ByChange(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="metrics-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = git_repo(self.tmp / "app", '[project]\nname = "app"\ngithub_repo = "owner/app"\n')
        proj = self.tmp / "projects" / "-work-app--claude-worktrees-bridge-1"
        start = "mcp__plugin_proofmark_proofmark__delegate_start"
        # A lead that starts on its worktree's placeholder, works on claude/feat (PR 42, one Antigravity job it
        # starts), then on claude/other, and ends on main. A line that is JSON but not an object is skipped.
        write(proj / "s1.jsonl", [
            {"type": "user", "timestamp": "2026-12-01T10:00:00Z", "gitBranch": "worktree-bridge-1",
             "message": {"role": "user", "content": "start"}},
            call("m1", "2026-12-01T10:01:00Z", "worktree-bridge-1", 100_000, cached=5_000_000),
            call("m2", "2026-12-01T10:02:00Z", "claude/feat", 200_000),
            call("m2", "2026-12-01T10:02:00Z", "claude/feat", 200_000),  # the same call twice: counted once
            {"type": "pr-link", "timestamp": "2026-12-01T10:03:00Z", "prNumber": 42, "prRepository": "owner/app"},
            *tool("2026-12-01T10:04:00Z", "claude/feat", "tu1", start,
                  {"job": JOB, "kind": "review", "dir": f"/x/delegate/{JOB}"}, "m2t"),
            call("m3", "2026-12-01T10:05:00Z", "claude/other", 300_000),
            call("m4", "2026-12-01T10:06:00Z", "main", 10_000),
        ], extra="[1, 2]\n\"text\"\n")
        # A subagent on its own branch counts toward the change its lead was on when it started; so does a workflow's.
        write(proj / "s1" / "subagents" / "agent-a.jsonl", [call("a1", "2026-12-01T10:02:30Z", "sub-branch", 50_000)])
        write(proj / "s1" / "subagents" / "workflows" / "wf1" / "agent-b.jsonl",
              [call("b1", "2026-12-01T10:05:30Z", "claude/other", 40_000)])
        # The session resumed: its file repeats m2, which counts once, and adds m5.
        write(proj / "s1-resumed.jsonl", [call("m2", "2026-12-01T10:02:00Z", "claude/feat", 200_000),
                                          call("m5", "2026-12-01T10:07:00Z", "claude/feat", 20_000)])
        # A lead on claude/b that only lists jobs: none of them is its own.
        write(proj / "s5.jsonl", [
            call("c1", "2026-12-01T12:00:00Z", "claude/b", 150_000),
            *tool("2026-12-01T12:01:00Z", "claude/b", "tu5", "mcp__proofmark__delegate_status",
                  {"jobs": [{"job": LISTED}, {"job": JOB}], "dir": "/x/delegate"}, "c1t"),
        ])
        # claude/x, then main (a placeholder), then claude/y. The lead's call on main and the agent it started there
        # both go to claude/y. A timed-out job counts its minutes, not tokens. A PR in another repository is ignored.
        write(proj / "s8.jsonl", [
            call("x1", "2026-12-02T09:00:00Z", "claude/x", 150_000),
            call("x2", "2026-12-02T09:30:00Z", "main", 50_000),
            call("y1", "2026-12-02T10:00:00Z", "claude/y", 150_000),
            *tool("2026-12-02T10:01:05Z", "claude/y", "tu8", start, {"job": TIMED_OUT}, "y1t"),
            {"type": "pr-link", "timestamp": "2026-12-02T10:02:00Z", "prNumber": 12,
             "prRepository": "owner/other", "gitBranch": "claude/y"},
        ])
        write(proj / "s8" / "subagents" / "agent-c.jsonl", [call("c9", "2026-12-02T09:31:00Z", "claude/x", 60_000)])
        # A lead on main all along, one that glanced at an old branch, a later change, and claude/other used again
        # three weeks later: a change of its own.
        write(proj / "s2.jsonl", [call("n1", "2026-12-08T09:00:00Z", "main", 7_000),
                                  {"type": "pr-link", "timestamp": "2026-12-08T09:01:00Z", "prNumber": 5}])
        write(proj / "s3.jsonl", [call("t1", "2026-12-08T09:30:00Z", "stray", 5_000)])
        write(proj / "s4.jsonl", [call("l1", "2026-12-08T10:00:00Z", "claude/late", 120_000)])
        write(proj / "s7.jsonl", [call("o9", "2026-12-20T10:00:00Z", "claude/other", 130_000)])
        # A session that only linked someone's pull request: listed, not counted.
        write(proj / "s9.jsonl", [call("q1", "2026-12-09T10:00:00Z", "claude/look", 2_000),
                                  {"type": "pr-link", "timestamp": "2026-12-09T10:01:00Z", "prNumber": "#77"}])

        jobs = self.tmp / "delegate"
        job_dir(jobs, JOB, {"job": JOB, "kind": "review", "model": "gemini-4-carbon-high"},
                {"exit": 0, "agy": {"status": "SUCCESS", "duration_seconds": 120,
                                    "usage": {"input_tokens": 1_000_000, "output_tokens": 200_000,
                                              "thinking_tokens": 300_000, "cache_read_tokens": 9_000_000}}})
        job_dir(jobs, LISTED, {"job": LISTED}, {"exit": 0, "agy": {"duration_seconds": 60,
                                                                   "usage": {"input_tokens": 9_000_000}}})
        started = dt.datetime(2026, 12, 2, 10, 1, 5, tzinfo=dt.timezone.utc).timestamp()
        job_dir(jobs, TIMED_OUT, {"job": TIMED_OUT, "started": started},
                {"exit": None, "timed_out": True, "agy": None, "finished_at": "2026-12-02T10:31:05+00:00"})
        self.log = self.tmp / "log.jsonl"
        # The log is the machine's: this project's rounds, one written before records named a project (it counts
        # too), and another project's round on a branch of the same name (it doesn't, unless --all-projects).
        rounds = [("claude/feat (#7)", 1, 0, "app"), ("claude/feat (#7)", 2, 1, "app"), ("#42 second pass", 3, 0, None),
                  ("nope", 1, 0, "app"), ("1290", 1, 0, "app"), ("claude/feat", 9, 4, "other")]
        self.log.write_text("".join(json.dumps({"kind": "round", "change": c, "round": n, "gating": 1, "other": 0,
                                                "fix_induced": f, "at": "2026-12-01T11:00:00+00:00",
                                                **({"project": pr} if pr else {})}) + "\n"
                                    for c, n, f, pr in rounds), encoding="utf-8")
        self.env = {**os.environ, "PROOFMARK_TRANSCRIPTS": str(self.tmp / "projects" / "-work-app*"),
                    "PROOFMARK_METRICS_LOG": str(self.log), "PROOFMARK_DELEGATE_DIR": str(jobs)}

    def run_metrics(self, *args):
        return subprocess.run([sys.executable, str(METRICS), "report", "--repo", str(self.repo), *args],
                              capture_output=True, text=True, encoding="utf-8", env=self.env)

    def report(self, *args):
        p = self.run_metrics("--by", "change", "--json", *args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def rows(self, *args):
        return {x["change"]: x for x in self.report(*args)["changes"]}

    def test_tokens_go_to_the_change_they_were_spent_on(self):
        r = self.report()
        rows = {x["change"]: x for x in r["changes"]}
        self.assertEqual(sorted(rows), ["PR #42", "PR #77", "claude/b", "claude/late", "claude/other",
                                        "claude/other (2026-12-20)", "claude/x", "claude/y", "stray"])
        self.assertFalse(rows["PR #77"]["counted"])
        feat = rows["PR #42"]  # claude/feat, named by the PR the session linked
        self.assertEqual(feat["branches"], ["claude/feat"])
        # The placeholder's 100k goes to the next real branch; m2 counts once though two files hold it.
        self.assertEqual(feat["lead_fresh_k"], 320)
        self.assertEqual((feat["agent_fresh_k"], feat["agents"]), (50, 1))
        self.assertEqual((feat["agy_jobs"], feat["agy_tokens_k"], feat["agy_minutes"]), (1, 1500, 2.0))
        self.assertEqual((feat["rounds"], feat["fix_induced"], feat["gating"]), (3, 1, 3))  # branch and PR both match
        other = rows["claude/other"]
        self.assertEqual(other["lead_fresh_k"], 310)  # main at the end goes to the branch before it
        self.assertEqual((other["agent_fresh_k"], other["agents"]), (40, 1))
        self.assertNotIn("agy_jobs", other)
        self.assertEqual(rows["claude/other (2026-12-20)"]["total_fresh_k"], 130)
        self.assertNotIn("agy_jobs", rows["claude/b"])  # it only listed jobs
        self.assertFalse(rows["stray"]["counted"])
        self.assertEqual(r["unattributed_k"], {"2026-W50": 7})
        notes = " ".join(r["notes"])
        self.assertIn("nope", notes)
        self.assertIn("1290", notes)  # an issue number doesn't join
        self.assertIn("2 change(s)", notes)

    def test_a_placeholder_and_what_starts_on_it_go_to_the_same_change(self):
        rows = self.rows()
        self.assertEqual((rows["claude/x"]["total_fresh_k"], rows["claude/x"]["agents"]), (150, 0))
        y = rows["claude/y"]
        self.assertEqual((y["lead_fresh_k"], y["agent_fresh_k"], y["agents"]), (200, 60, 1))
        self.assertEqual((y["agy_jobs"], y["agy_tokens_k"], y["agy_minutes"], y["agy_jobs_without_tokens"]),
                         (1, 0, 30.0, 1))
        self.assertTrue(all(not c.startswith("PR #12") for c in rows))  # another repository's PR

    def test_split_since_and_limit(self):
        r = self.report("--split", "2026-12-05")
        before, after = r["summary"]["before"], r["summary"]["after"]
        self.assertEqual(before["changes"], 5)  # PR #42, claude/other, claude/b, claude/x, claude/y
        self.assertEqual(before["median_fresh_k"], 260)  # 150, 150, 260, 350, 370
        self.assertEqual(before["changes_using_antigravity"], 2)
        self.assertEqual(before["median_rounds"], 3)
        self.assertEqual((after["changes"], after["median_fresh_k"]), (2, 125))  # claude/late and claude/other again
        self.assertEqual(r["unattributed_k"], {"after": 7})
        r = self.report("--split", "2026-12-05", "--limit", "1")
        self.assertEqual([x["change"] for x in r["changes"]], ["claude/other (2026-12-20)"])
        self.assertEqual(r["change_count"], 9)
        self.assertEqual(self.report("--limit", "0")["changes"], [])
        rows = self.rows("--since", "2026-12-05T00:00")  # a time without a zone is UTC
        self.assertEqual(sorted(rows), ["PR #77", "claude/late", "claude/other (2026-12-20)", "stray"])

    def test_text_output_and_bad_input(self):
        p = self.run_metrics("--by", "change", "--split", "2026-12-05")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("cost per change", p.stdout)
        self.assertIn("PR #42", p.stdout)
        self.assertIn("(stray, not in the summary)", p.stdout)
        self.assertIn("vs before", p.stdout)
        self.assertNotIn("changes                        5  (", p.stdout)  # counts aren't compared
        p = self.run_metrics("--limit", "3")
        self.assertEqual(p.returncode, 2)
        self.assertIn("--limit goes with --by change", p.stderr)
        p = self.run_metrics("--by", "change", "--since", "soon")
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a date", p.stderr)

    def test_long_placeholder_sessions_stay_fast(self):
        proj = self.tmp / "projects" / "-work-app-big"
        write(proj / "big.jsonl", [call(f"z{i}", f"2026-12-03T{i // 3600 % 24:02d}:{i // 60 % 60:02d}:{i % 60:02d}Z",
                                        "main", 10) for i in range(20_000)])
        t0 = time.monotonic()
        self.report()
        self.assertLess(time.monotonic() - t0, 20)

    def test_github_and_session_edge_cases(self):
        """A fresh tree: stale PR links, a PR open across a gap, a far placeholder, and --limit past the end."""
        proj = self.tmp / "edge" / "-work-app-edge"
        # Claude Code repeats the last-linked PR on later turns, on whatever branch the session is on.
        write(proj / "e1.jsonl", [
            call("e1", "2026-11-20T10:00:00Z", "claude/a", 200_000),
            {"type": "pr-link", "timestamp": "2026-11-20T10:01:00Z", "prNumber": 10},
            call("e2", "2026-11-20T11:00:00Z", "claude/b", 200_000),
            {"type": "pr-link", "timestamp": "2026-11-20T11:01:00Z", "prNumber": 10},
            {"type": "pr-link", "timestamp": "2026-11-20T11:30:00Z", "prNumber": 10},
        ])
        # claude/x: work, then a review fix nine days later while its PR is still open.
        write(proj / "e2.jsonl", [call("x1", "2026-11-01T10:00:00Z", "claude/x", 400_000),
                                  {"type": "pr-link", "timestamp": "2026-11-01T11:00:00Z", "prNumber": 30}])
        write(proj / "e3.jsonl", [call("x2", "2026-11-10T10:00:00Z", "claude/x", 150_000)])
        # Work on claude/p, cleanup on main a day later, claude/q nine days after that.
        write(proj / "e4.jsonl", [call("p1", "2026-11-03T10:00:00Z", "claude/p", 300_000),
                                  call("p2", "2026-11-04T10:00:00Z", "main", 120_000),
                                  call("q1", "2026-11-13T10:00:00Z", "claude/q", 300_000)])
        fake = self.tmp / "fake_gh.py"
        fake.write_text("import json\nprint(json.dumps(" + repr([
            {"number": 30, "headRefName": "claude/x", "additions": 50, "deletions": 10,
             "createdAt": "2026-11-01T11:00:00Z", "mergedAt": "2026-11-11T09:00:00Z"},
            {"number": 11, "headRefName": "claude/b", "additions": 5, "deletions": 5,
             "createdAt": "2026-11-20T12:00:00Z", "mergedAt": None}]) + "))\n", encoding="utf-8")
        log = self.tmp / "edge-log.jsonl"
        log.write_text(json.dumps({"kind": "round", "change": "claude/x", "round": 2, "gating": 1, "other": 0,
                                   "at": "2026-11-10T12:00:00+00:00"}) + "\n", encoding="utf-8")
        self.env.update(PROOFMARK_TRANSCRIPTS=str(self.tmp / "edge" / "-work-app*"), PROOFMARK_METRICS_LOG=str(log),
                        PROOFMARK_GH_CLI=str(fake))
        rows = self.rows()
        self.assertEqual(rows["PR #10"]["branches"], ["claude/a"])  # the repeats on claude/b don't count
        self.assertEqual(rows["claude/b"]["total_fresh_k"], 200)
        self.assertEqual(rows["claude/p"]["total_fresh_k"], 420)  # main a day later, not nine days early on q
        self.assertEqual(rows["claude/q"]["total_fresh_k"], 300)
        self.assertIn("claude/x (2026-11-10)", rows)  # without GitHub, nothing says the PR was still open
        rows = self.rows("--github")
        self.assertNotIn("claude/x (2026-11-10)", rows)  # with it, both parts of claude/x are PR #30
        x = rows["PR #30"]
        self.assertEqual((x["total_fresh_k"], x["rounds"], x["lines"]), (550, 2, 60))
        self.assertEqual((rows["PR #11"]["branches"], rows["PR #11"]["lines"]), (["claude/b"], 10))  # by its head
        n = len(rows)
        self.assertEqual(len(self.report("--github", "--limit", str(n + 1))["changes"]), n)

    def test_the_per_agent_report_is_unchanged(self):
        r = json.loads(self.run_metrics("--json").stdout)
        self.assertIn("agents", r)
        self.assertNotIn("changes", r)
        self.assertEqual(sum(v["agents"] for v in r["agents"].values()), 3)

    def test_the_mcp_tool_checks_its_arguments(self):
        sys.path.insert(0, str(ROOT))
        from proofmark_mcp import tools as t
        with self.assertRaises(t.ToolError):
            t.metrics_report(by="agent")
        with self.assertRaises(t.ToolError):
            t.metrics_report(limit=3)
        old = {k: os.environ.get(k) for k in ("PROOFMARK_TRANSCRIPTS", "PROOFMARK_METRICS_LOG", "PROOFMARK_DELEGATE_DIR",
                                              "PROOFMARK_REPO")}
        os.environ.update({k: self.env[k] for k in old if k != "PROOFMARK_REPO"}, PROOFMARK_REPO=str(self.repo))
        try:
            r = t.metrics_report(by="change", limit=2)
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(len(r["changes"]), 2)
        self.assertEqual(r["by"], "change")
        self.assertEqual(r["project"], "app")

    # ------------------------------------------------------------------------------------- the project's settings

    def test_a_report_reads_only_its_projects_records(self):
        self.assertEqual(self.rows()["PR #42"]["rounds"], 3)  # the other project's round 9 on claude/feat isn't here
        feat = self.rows("--all-projects")["PR #42"]
        self.assertEqual((feat["rounds"], feat["fix_induced"]), (9, 5))
        r = json.loads(self.run_metrics("--json").stdout)
        self.assertEqual(r["project"], "app")
        self.assertEqual(sum(v["changes"] for v in r["rounds"].values()), 4)  # three of app's and the unnamed one
        r = json.loads(self.run_metrics("--json", "--all-projects").stdout)
        self.assertEqual(r["project"], "all")
        self.assertEqual(sum(v["changes"] for v in r["rounds"].values()), 5)

    def test_records_name_their_project(self):
        for args in (["round", "--change", "claude/z", "--round", "1", "--gating", "0", "--other", "0"],
                     ["escaped", "--change", "claude/z", "--found-by", "user"]):
            p = subprocess.run([sys.executable, str(METRICS), *args, "--repo", str(self.repo)], capture_output=True,
                               text=True, encoding="utf-8", env=self.env)
            self.assertEqual(p.returncode, 0, p.stderr)
        recs = [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()][-2:]
        self.assertEqual([(r["kind"], r["project"]) for r in recs], [("round", "app"), ("escaped", "app")])

    def test_targets_thresholds_and_the_default_branch_come_from_the_project(self):
        (self.repo / ".proofmark.toml").write_text(
            '[project]\nname = "app"\ndefault_branch = "develop"\n[review]\nremove_surface_round = 1\n'
            'tell_owner_round = 2\nmax_rounds = 2\n[metrics]\npeak_threshold = 45000\n[metrics.targets]\n'
            'median_rounds = 1\n', encoding="utf-8")
        r = json.loads(self.run_metrics("--json").stdout)
        agents = next(iter(r["agents"].values()))
        self.assertEqual(agents["share_peak_over_threshold"], 0.67)  # 50k and 60k of 40k, 50k and 60k pass 45k
        self.assertNotIn("full_long_check_per_agent", agents)  # no long check: not counted
        self.assertTrue(any("long-check runs aren't counted" in n for n in r["notes"]))
        self.assertEqual(sum(v["changes_over_max_rounds"] for v in r["rounds"].values()), 1)  # #42 went to round 3, past 2
        text = self.run_metrics().stdout
        self.assertIn("app: workflow metrics", text)
        self.assertIn("[target <= 1]", text)
        # With develop the default branch, main is a change of its own (here PR #5, linked from it).
        self.assertEqual(self.rows()["PR #5"]["branches"], ["main"])

    def test_split_defaults_to_the_adoption_date(self):
        (self.repo / ".proofmark.toml").write_text('[project]\nname = "app"\n[metrics]\nadopted = 2026-12-05\n',
                                                encoding="utf-8")
        r = self.report()
        self.assertEqual(r["split"], "2026-12-05")
        self.assertEqual(sorted(r["summary"]), ["after", "before"])
        r = self.report("--split", "none")
        self.assertIsNone(r["split"])
        self.assertTrue(all(k.startswith("2026-W") for k in r["summary"]))

    def test_github_asks_about_the_projects_repository_and_label(self):
        argv = self.tmp / "gh-argv.json"
        fake = self.tmp / "fake_gh.py"
        fake.write_text(f"import json, sys\nopen({str(argv)!r}, 'w').write(json.dumps(sys.argv[1:]))\nprint('[]')\n",
                        encoding="utf-8")
        self.env["PROOFMARK_GH_CLI"] = str(fake)
        (self.repo / ".proofmark.toml").write_text(
            '[project]\nname = "app"\ngithub_repo = "owner/app"\n[github]\nbug_label = "defect"\n', encoding="utf-8")
        r = json.loads(self.run_metrics("--json", "--github").stdout)
        seen = json.loads(argv.read_text())
        self.assertEqual(seen[seen.index("--repo") + 1], "owner/app")
        self.assertEqual(seen[seen.index("--label") + 1], "defect")
        self.assertFalse(any("GitHub not counted" in n for n in r["notes"]))
        argv.unlink()
        (self.repo / ".proofmark.toml").write_text('[project]\nname = "app"\n', encoding="utf-8")  # and no origin
        r = json.loads(self.run_metrics("--json", "--github").stdout)
        self.assertTrue(any("project.github_repo is unknown" in n for n in r["notes"]), r["notes"])
        self.assertFalse(argv.exists())  # gh wasn't run
        self.assertTrue(any("pull requests not matched" in n for n in self.report("--github")["notes"]))


class Transcripts(unittest.TestCase):
    """Where metrics finds transcripts, and what it counts in them, from the project's settings."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="metrics-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {k: v for k, v in os.environ.items() if k != "PROOFMARK_TRANSCRIPTS"}
        self.env.update(PROOFMARK_METRICS_LOG=str(self.tmp / "log.jsonl"), PROOFMARK_DELEGATE_DIR=str(self.tmp / "jobs"),
                        CLAUDE_CONFIG_DIR=str(self.tmp / "claude"))

    def report(self, repo, *args):
        p = subprocess.run([sys.executable, str(METRICS), "report", "--json", "--repo", str(repo), *args],
                           capture_output=True, text=True, encoding="utf-8", env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_the_default_folders_are_claude_codes_for_this_repository_and_its_worktrees(self):
        repo = git_repo(self.tmp / "app", '[project]\nname = "app"\n')
        wt = self.tmp / "elsewhere"
        git(repo, "worktree", "add", "-q", "-b", "claude/w", str(wt))
        wt = wt.resolve()
        projects = self.tmp / "claude" / "projects"
        for folder, branch in ((encode(repo), "claude/a"), (encode(repo) + "--claude-worktrees-b", "claude/b"),
                               (encode(wt), "claude/w"), (encode(repo) + "2", "claude/sibling")):
            write(projects / folder / "s.jsonl", [call(branch, "2026-12-01T10:00:00Z", branch, 200_000)])
        rows = {x["change"] for x in self.report(repo, "--by", "change")["changes"]}
        self.assertEqual(rows, {"claude/a", "claude/b"})  # not the sibling app2's, nor a worktree elsewhere's
        rows = {x["change"] for x in self.report(wt, "--by", "change")["changes"]}
        self.assertEqual(rows, {"claude/a", "claude/b", "claude/w"})  # from a worktree: the main one's too
        (repo / ".proofmark.toml").write_text(  # metrics.transcripts replaces the derived folders
            f'[metrics]\ntranscripts = [{str(projects / encode(wt))!r}]\n', encoding="utf-8")
        rows = {x["change"] for x in self.report(repo, "--by", "change")["changes"]}
        self.assertEqual(rows, {"claude/w"})

    def test_long_check_runs_follow_the_projects_command(self):
        repo = git_repo(self.tmp / "app", '[long_check]\ncommand = "python tests/ui_check.py --part {part}"\n'
                                          'list_parts = "python tests/ui_check.py --parts"\n')
        lead = self.tmp / "claude" / "projects" / encode(repo) / "s1"
        write(lead / "subagents" / "agent-a.jsonl", [
            call("a1", "2026-12-01T10:00:00Z", "claude/a", 1000),
            bash("2026-12-01T10:01:00Z", "claude/a", "t1", "python tests/ui_check.py", "a2"),  # full
            bash("2026-12-01T10:02:00Z", "claude/a", "t2", "cd x && python tests/ui_check.py --part login", "a3"),
            bash("2026-12-01T10:03:00Z", "claude/a", "t3", "python tests/ui_check.py --parts", "a4"),  # a listing
            bash("2026-12-01T10:04:00Z", "claude/a", "t4", "grep -n part tests/ui_check.py", "a5"),  # a read
        ])
        write(lead / "subagents" / "agent-b.jsonl", [
            call("b1", "2026-12-01T10:00:00Z", "claude/a", 1000),
            bash("2026-12-01T10:05:00Z", "claude/a", "t5",
                 "python tests/ui_check.py --part=login; python tests/ui_check.py", "b2"),  # a part, then full
        ])
        agents = next(iter(self.report(repo)["agents"].values()))
        self.assertEqual((agents["agents"], agents["full_long_check_per_agent"]), (2, 1.0))

    def test_a_listing_typed_another_way_is_not_a_full_run(self):
        # run_pattern matches python or python3, flags and a path before tests/; list_parts spells out one form.
        repo = git_repo(self.tmp / "app", '[long_check]\ncommand = "python3 tests/ui_check.py --part {part}"\n'
                                          'list_parts = "python3 tests/ui_check.py --parts"\n'
                                          "run_pattern = '\\bpython3?(?:\\s+-[A-Za-z]+)*\\s+(?:\\S*/)?tests/ui_check\\.py\\b'\n")
        lead = self.tmp / "claude" / "projects" / encode(repo) / "s1"
        write(lead / "subagents" / "agent-a.jsonl", [
            call("a1", "2026-12-01T10:00:00Z", "claude/a", 1000),
            bash("2026-12-01T10:01:00Z", "claude/a", "t1", "python tests/ui_check.py --parts", "a2"),
            bash("2026-12-01T10:02:00Z", "claude/a", "t2", "python3 -I tests/ui_check.py --parts", "a3"),
            bash("2026-12-01T10:03:00Z", "claude/a", "t3", "cd /x && python3 /x/tests/ui_check.py --parts | head", "a4"),
            bash("2026-12-01T10:04:00Z", "claude/a", "t4", "python3 -I tests/ui_check.py --part views", "a5"),
            bash("2026-12-01T10:05:00Z", "claude/a", "t5", "python3 tests/ui_check.py", "a6"),  # the one full run
        ])
        agents = next(iter(self.report(repo)["agents"].values()))
        self.assertEqual((agents["agents"], agents["full_long_check_per_agent"]), (1, 1.0))
        # A list_parts that pipes its output is cut where a run's arguments are, so the check still fires.
        (repo / ".proofmark.toml").write_text((repo / ".proofmark.toml").read_text(encoding="utf-8").replace(
            'list_parts = "python3 tests/ui_check.py --parts"', 'list_parts = "python3 tests/ui_check.py --parts | sort"'),
            encoding="utf-8")
        agents = next(iter(self.report(repo)["agents"].values()))
        self.assertEqual((agents["agents"], agents["full_long_check_per_agent"]), (1, 1.0))


class CheckWeakenedSettings(unittest.TestCase):
    """check-weakened reads tests.dirs, tests.assert_pattern, tests.skip_patterns, code.paths, ci.paths and
    ci.command_pattern from .proofmark.toml: here, a JavaScript project with GitLab CI."""

    TOML = r"""[tests]
dirs = ["spec/"]
assert_pattern = '(expect\(|assert\.)'
skip_patterns = ['xit\(', '\.only\(']
[code]
paths = ["lib/"]
[ci]
paths = [".gitlab-ci.yml"]
command_pattern = '(script:|npm )'
"""

    @unittest.skipUnless(shutil.which("sh"), "check-weakened is a POSIX shell script")
    def test_a_javascript_project(self):
        tmp = Path(tempfile.mkdtemp(prefix="weakened-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        repo = git_repo(tmp / "web", self.TOML, {
            "spec/a.test.js": "it('adds', () => {\n  expect(add(1, 1)).toBe(2)\n  expect(add(1, 2)).toBe(3)\n})\n",
            "spec/b.test.js": "it('b', () => { expect(1).toBe(1) })\n",
            "tests/old_test.py": "assert True\n",
            ".gitlab-ci.yml": "test:\n  script:\n    - npm test\n",
            "lib/x.py": "x = 1\n", "scripts/y.py": "y = 1\n"})
        base = git(repo, "rev-parse", "HEAD")
        (repo / "spec" / "a.test.js").write_text("it('adds', () => {\n  expect(add(1, 1)).toBe(2)\n})\n"
                                                 "xit('later', () => {})\n", encoding="utf-8", newline="\n")
        (repo / "spec" / "b.test.js").unlink()
        (repo / "tests" / "old_test.py").unlink()  # not a test folder here
        (repo / ".gitlab-ci.yml").write_text("test:\n  script:\n    - npm run lint || true\n", encoding="utf-8",
                                             newline="\n")
        (repo / "lib" / "x.py").write_text("try:\n    x = 1\nexcept Exception:\n    pass\n", encoding="utf-8")
        (repo / "scripts" / "y.py").write_text("try:\n    y = 1\nexcept:\n    pass\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "head")
        p = subprocess.run([shutil.which("sh"), str(CHECK_WEAKENED), base, "HEAD"], cwd=repo, capture_output=True,
                           text=True, encoding="utf-8", env={**os.environ, "PROOFMARK_PYTHON": sys.executable})
        self.assertEqual(p.returncode, 1, p.stderr)
        out = p.stdout
        self.assertIn("Skips or suppressions added:\nspec/a.test.js: xit('later', () => {})", out)
        self.assertIn("CI commands whose failure is ignored (|| true):\n.gitlab-ci.yml:     - npm run lint || true", out)
        self.assertIn("Broad excepts added in source paths", out)
        self.assertIn("lib/x.py: except Exception:", out)
        self.assertNotIn("scripts/y.py", out)  # outside code.paths
        self.assertIn("Test files deleted:\nspec/b.test.js\n", out)
        self.assertNotIn("old_test.py", out)
        self.assertIn("CI lines removed (check each still runs somewhere):\n-    - npm test", out)
        self.assertIn("More assertions removed than added in the test folders: -2 +0", out)
        self.assertEqual(p.stderr, "")

    def run_check(self, repo, base):
        p = subprocess.run([shutil.which("sh"), str(CHECK_WEAKENED), base, "HEAD"], cwd=repo, capture_output=True,
                           text=True, encoding="utf-8", env={**os.environ, "PROOFMARK_PYTHON": sys.executable})
        return p

    def commit(self, repo, files, delete=()):
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text, encoding="utf-8", newline="\n")
        for rel in delete:
            (repo / rel).unlink()
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "head")

    def tmp(self):
        tmp = Path(tempfile.mkdtemp(prefix="weakened-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        return tmp

    @unittest.skipUnless(shutil.which("sh"), "check-weakened is a POSIX shell script")
    def test_the_adopting_commit_is_clean(self):
        # The template's commented skip_patterns line holds the very markers the skip scan looks for.
        repo = git_repo(self.tmp() / "adopt", None, {"README.md": "x\n"})
        base = git(repo, "rev-parse", "HEAD")
        template = (ROOT / "templates" / "proofmark.toml").read_text(encoding="utf-8")
        self.commit(repo, {".proofmark.toml": template})
        p = self.run_check(repo, base)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("nothing found", p.stdout)

    @unittest.skipUnless(shutil.which("sh"), "check-weakened is a POSIX shell script")
    def test_tests_files_count_outside_tests_dirs(self):
        # tests.dirs left at tests/, the tests in test/: tests.files still makes them tests.
        toml = "[tests]\nfiles = '^test/.*\\.test\\.js$'\nassert_pattern = 'expect\\('\n"
        repo = git_repo(self.tmp() / "js", toml, {
            "test/a.test.js": "it('a', () => {\n  expect(add(1, 2)).toBe(3);\n})\n",
            "test/b.test.js": "it('b', () => { expect(1).toBe(1) })\n",
            "src/a.js": "export const add = (a, b) => a + b\n"})
        base = git(repo, "rev-parse", "HEAD")
        self.commit(repo, {"test/a.test.js": "it('a', () => {\n})\n"}, delete=["test/b.test.js"])
        out = self.run_check(repo, base).stdout
        self.assertIn("Test files deleted:\ntest/b.test.js\n", out)
        self.assertIn("More assertions removed than added in the test folders: -2 +0", out)

    @unittest.skipUnless(shutil.which("sh"), "check-weakened is a POSIX shell script")
    def test_broad_catch_pattern(self):
        js = "[code]\nbroad_catch_pattern = 'catch *\\([^)]*\\) *\\{ *\\}|catch *\\{'\n"
        repo = git_repo(self.tmp() / "js", js, {"src/a.js": "x()\n"})
        base = git(repo, "rev-parse", "HEAD")
        self.commit(repo, {"src/a.js": "try { x() } catch (e) {}\n"})
        out = self.run_check(repo, base).stdout
        self.assertIn("Broad excepts added in source paths", out)
        self.assertIn("src/a.js: try { x() } catch (e) {}", out)
        self.commit(repo, {".proofmark.toml": "[code]\nbroad_catch_pattern = ''\n",
                           "src/a.js": "try { y() } catch (e) {}\n"})  # "" turns the scan off
        p = self.run_check(repo, "HEAD~1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


class Efficiency(unittest.TestCase):
    """The efficiency batch's measuring: weighted cost, records that can't be right refused, the [experiments]
    switches on every record and compared in the report, and which model each agent really ran with."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="metrics-eff-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = git_repo(self.tmp / "app", '[project]\nname = "app"\n')
        self.proj = self.tmp / "projects" / "-work-app"
        self.log = self.tmp / "log.jsonl"
        self.env = {**os.environ, "PROOFMARK_TRANSCRIPTS": str(self.tmp / "projects" / "-work-app*"),
                    "PROOFMARK_METRICS_LOG": str(self.log), "PROOFMARK_DELEGATE_DIR": str(self.tmp / "jobs")}

    def metrics(self, *args):
        return subprocess.run([sys.executable, str(METRICS), *args, "--repo", str(self.repo)], capture_output=True,
                              text=True, encoding="utf-8", env=self.env)

    def round(self, change, n, gating=0, *extra):
        return self.metrics("round", "--change", change, "--round", str(n), "--gating", str(gating), "--other", "0",
                            *extra)

    def records(self):
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines() if x.strip()]

    def set_toml(self, text):
        (self.repo / ".proofmark.toml").write_text('[project]\nname = "app"\n' + text, encoding="utf-8")

    # ------------------------------------------------------------------------------------------------ weighted cost

    def test_weighted_cost_prices_each_kind_of_token(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("metrics_script", str(METRICS))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("metrics_script", loader))
        loader.exec_module(m)
        u = {"input_tokens": 1000, "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 10_000,
             "cache_creation": {"ephemeral_5m_input_tokens": 6_000, "ephemeral_1h_input_tokens": 4_000},
             "output_tokens": 1000}
        # 1000 + 1,000,000 x 0.1 + 6000 x 1.25 + 4000 x 2 + 1000 x 5
        self.assertEqual(m.weighted("claude-opus-5-5", u), 121_500)
        # Without the split, every cache write is a five-minute one; an unknown model's output takes the default.
        self.assertEqual(m.weighted("some-model", {"cache_creation_input_tokens": 100, "output_tokens": 10}),
                         100 * 1.25 + 10 * m.DEFAULT_OUTPUT_RATIO)
        self.assertEqual(m.weighted(None, {}), 0)

    def test_reports_show_weighted_cost(self):
        u = {"input_tokens": 1000, "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 10_000,
             "cache_creation": {"ephemeral_5m_input_tokens": 6_000, "ephemeral_1h_input_tokens": 4_000},
             "output_tokens": 1000}
        write(self.proj / "s1.jsonl", [{"type": "assistant", "timestamp": "2026-12-01T10:00:00Z",
                                        "gitBranch": "claude/w", "message": {"id": "w1", "model": "claude-opus-5-5",
                                                                             "usage": u}},
                                       call("w2", "2026-12-01T10:01:00Z", "claude/w", 200_000)])
        write(self.proj / "s1" / "subagents" / "agent-a.jsonl",
              [call("a1", "2026-12-01T10:00:30Z", "claude/w", 50_000, cached=100_000)])
        self.assertEqual(self.round("claude/w", 1).returncode, 0)
        p = self.metrics("report", "--json", "--by", "change")
        self.assertEqual(p.returncode, 0, p.stderr)
        row = {r["change"]: r for r in json.loads(p.stdout)["changes"]}["claude/w"]
        self.assertEqual((row["lead_weighted_k"], row["agent_weighted_k"], row["weighted_k"]), (322, 60, 382))
        self.assertIn("weighted", self.metrics("report", "--by", "change").stdout)
        r = json.loads(self.metrics("report", "--json", "--split", "none").stdout)
        self.assertEqual(next(iter(r["agents"].values()))["total_weighted_m"], 0.1)
        self.assertEqual(next(iter(r["leads"].values()))["total_weighted_m"], 0.3)

    # ------------------------------------------------------------------------------------------- refused records

    def test_a_round_that_cant_be_right_is_refused(self):
        bad = [
            (("claude/r", 1, 1, "--fix-induced", "7"), "fix_induced (7) is above gating (1)"),
            (("claude/r", 1, 1, "--fixed", "2"), "fixed (2) is above gating (1)"),
            (("claude/r", 1, 0, "--audited", "2", "--audit-rejected", "3"), "audit_rejected (3) is above audited"),
            (("claude/r", 1, 2, "--action", "stop", "--fixed", "1"), "action stop on a round with 2 gating"),
            # Even fixed, a round's gating findings get a scoped re-review as the next round before anything stops.
            (("claude/r", 1, 2, "--action", "stop", "--fixed", "2"), "action stop on a round with 2 gating"),
            (("claude/r", 1, 0, "--tier", "huge"), "invalid choice"),
            (("claude/r", 1, 0, "--action", "pause"), "invalid choice"),
        ]
        for args, why in bad:
            p = self.round(*args)
            self.assertNotEqual(p.returncode, 0, args)
            self.assertIn(why, p.stderr, args)
        self.assertEqual(self.records(), [])  # nothing written
        # Good records: a re-review once the gating findings are fixed; a skipped round number; a tier that goes up;
        # a stop on a round that found nothing that gates.
        self.assertEqual(self.round("claude/r", 1, 2, "--tier", "light", "--fixed", "2", "--action",
                                    "re-review").returncode, 0)
        self.assertEqual(self.round("claude/r", 3, 0, "--tier", "deep", "--action", "stop").returncode, 0)
        for args, why in (((3, 0), "round 3 isn't after round 3"), ((2, 0), "round 2 isn't after round 3"),
                          ((4, 0, "--tier", "standard"), "tier standard is below deep")):
            p = self.round("claude/r", *args)
            self.assertNotEqual(p.returncode, 0, args)
            self.assertIn(why, p.stderr)
        self.assertEqual(self.round("claude/r", 4, 0, "--tier", "deep").returncode, 0)
        self.assertEqual(self.round("claude/other", 1, 0, "--tier", "none").returncode, 0)  # another change: its own
        recs = self.records()
        self.assertEqual([(r["change"], r["round"], r.get("tier"), r.get("action")) for r in recs],
                         [("claude/r", 1, "light", "re-review"), ("claude/r", 3, "deep", "stop"),
                          ("claude/r", 4, "deep", None), ("claude/other", 1, "none", None)])
        # Another project's rounds of the same name don't count against this one's.
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "round", "change": "claude/n", "round": 5, "gating": 0, "other": 0,
                                "tier": "deep", "project": "elsewhere"}) + "\n")
        self.assertEqual(self.round("claude/n", 1, 0, "--tier", "light").returncode, 0)

    def test_every_record_stores_the_experiment_switches(self):
        self.round("claude/e", 1)
        self.set_toml("[experiments]\nverify_plan = true\nreview_tiers = true\n")
        self.round("claude/e", 2, 0, "--verified", "3", "--auto-accepted", "1", "--audited", "2",
                   "--audit-rejected", "1")
        self.metrics("escaped", "--change", "claude/e", "--found-by", "user")
        a, b, c = self.records()
        off = {k: False for k in ("role_agents", "verify_plan", "cheap_fix", "review_tiers", "lane_review")}
        self.assertEqual(a["experiments"], off)
        self.assertEqual(b["experiments"], {**off, "verify_plan": True, "review_tiers": True})
        self.assertEqual(c["experiments"], b["experiments"])
        self.assertEqual((b["verified"], b["auto_accepted"], b["audited"], b["audit_rejected"]), (3, 1, 2, 1))
        self.assertNotIn("verified", a)  # not given: not recorded as 0
        # The switches are config like any other: false by default, a non-boolean is a problem.
        sys.path.insert(0, str(ROOT))
        from proofmark_mcp import config as rc
        rc.clear_cache()
        cfg = rc.load(self.repo)
        self.assertTrue(cfg.get("experiments.verify_plan"))
        self.assertFalse(cfg.get("experiments.cheap_fix"))
        self.set_toml("[experiments]\nlane_review = \"yes\"\nnot_a_switch = true\n")
        rc.clear_cache()
        cfg = rc.load(self.repo)
        self.assertFalse(cfg.get("experiments.lane_review"))
        self.assertTrue(any("experiments.lane_review should be true or false" in p for p in cfg.problems), cfg.problems)
        self.assertTrue(any("unknown key experiments.not_a_switch" in p for p in cfg.problems), cfg.problems)

    def test_the_report_compares_experiments_by_tier(self):
        write(self.proj / "s1.jsonl", [call("b1", "2026-12-01T10:00:00Z", "claude/base", 400_000),
                                       call("c1", "2026-12-01T12:00:00Z", "claude/cut", 100_000),
                                       call("d1", "2026-12-01T14:00:00Z", "claude/cut2", 300_000),
                                       call("n1", "2026-12-01T16:00:00Z", "claude/none", 150_000)])
        at = "2026-12-01T17:00:00+00:00"
        on = {"verify_plan": True}
        recs = [("claude/base", 1, 2, "standard", {}), ("claude/base", 2, 0, "standard", {}),
                ("claude/cut", 1, 1, "light", on), ("claude/cut", 2, 0, "standard", on),
                ("claude/cut2", 1, 0, "standard", on)]
        self.log.write_text("".join(json.dumps({"kind": "round", "change": c, "round": n, "gating": g, "other": 0,
                                                "tier": t, "experiments": e, "project": "app", "at": at}) + "\n"
                                    for c, n, g, t, e in recs), encoding="utf-8")
        p = self.metrics("report", "--json", "--by", "change")
        self.assertEqual(p.returncode, 0, p.stderr)
        ex = json.loads(p.stdout)["experiments"]
        self.assertEqual(ex["none"]["standard"], {"changes": 1, "rounds": 2, "gating": 2, "gating_per_round": 1.0,
                                                  "changes_with_cost": 1, "median_weighted_k_per_change": 400})
        self.assertEqual(ex["verify_plan"]["standard"], {"changes": 2, "rounds": 3, "gating": 1,
                                                         "gating_per_round": 0.33, "changes_with_cost": 2,
                                                         "median_weighted_k_per_change": 200})
        self.assertEqual(ex["no round logged"]["no round logged"]["changes"], 1)  # claude/none
        self.assertEqual(list(ex)[0], "none")  # the baseline first
        rows = {r["change"]: r for r in json.loads(p.stdout)["changes"]}
        self.assertEqual((rows["claude/cut"]["experiments"], rows["claude/cut"]["tier"]), ("verify_plan", "standard"))
        text = self.metrics("report", "--by", "change").stdout
        self.assertIn("Experiments:", text)
        self.assertIn("median_weighted_k_per_change 200", text)
        # The plain report compares the rounds alone.
        r = json.loads(self.metrics("report", "--json", "--split", "none").stdout)
        self.assertEqual(r["experiments"]["verify_plan"]["standard"]["changes"], 2)
        self.assertNotIn("median_weighted_k_per_change", r["experiments"]["verify_plan"]["standard"])
        self.assertIn("Experiments (from the log)", self.metrics("report", "--split", "none").stdout)

    # ------------------------------------------------------------------------------------------------------- drift

    def agent(self, name, meta, model="claude-opus-5-5", effort=None, ts="2026-12-01T10:00:00Z"):
        line = {"type": "assistant", "timestamp": ts, "gitBranch": "claude/d",
                "message": {"id": name, "model": model, "usage": {"input_tokens": 10, "output_tokens": 1}}}
        if effort:
            line["effort"] = effort
        p = self.proj / "s1" / "subagents" / f"agent-{name}.jsonl"
        write(p, [line])
        if meta is not None:
            (p.parent / f"agent-{name}.meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def drift(self, *args):
        p = self.metrics("drift", "--json", *args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_drift_compares_what_agents_ran_with_against_the_models_table(self):
        # As Claude Code writes them: model in .meta.json, effort on the transcript's lines.
        self.agent("f1", {"agentType": "proofmark:fixer", "description": "fix round 1", "model": "claude-opus-5-5",
                          "modelNotNamed": True}, effort="high")
        self.agent("f2", {"agentType": "general-purpose", "description": "fix: the null check",
                          "model": "claude-sonnet-5-5"}, model="claude-sonnet-5-5", effort="medium")
        self.agent("v1", {"agentType": "workflow-subagent", "description": "Check finding 3", "workflowPhase": "Verify",
                          "model": "claude-haiku-5-5", "modelNotNamed": True}, effort="medium")
        self.agent("r1", {"agentType": "workflow-subagent", "description": "pr-review round 2", "workflowPhase": "Review",
                          "model": "claude-sonnet-5-5"}, model="claude-sonnet-5-5", effort="low")
        self.agent("u1", {"agentType": "web-fetch", "description": "Look something up"})  # model from the transcript
        self.agent("m1", None, effort="high", ts="2026-11-01T10:00:00Z")  # no .meta.json at all; before --since
        r = self.drift()
        self.assertEqual((r["agents"], r["drifted"], r["inherited"]), (6, 2, 2))
        fix = r["by_role"]["fix"]
        self.assertEqual((fix["agents"], fix["drift"], fix["not_first_choice"]), (2, 0, 1))  # opus high: escalation
        self.assertEqual(fix["ran"], {"opus high": 1, "sonnet medium": 1})
        self.assertEqual(fix["told_by"], {"agent type": 1, "description": 1})
        verifier = r["by_role"]["closing-verifier"]  # no pr-verifier role in this table: the closing one
        self.assertEqual((verifier["drift"], verifier["told_by"]), (1, {"workflow phase": 1}))
        self.assertEqual(r["by_role"]["pr-review"]["drift"], 1)  # sonnet low isn't on the table
        self.assertEqual(r["unknown_role"]["agents"], 2)
        self.assertEqual(r["unknown_role"]["ran"], {"opus": 1, "opus high": 1})
        self.assertEqual(sorted(d["ran"] for d in r["drifted_agents"]), ["haiku medium", "sonnet low"])
        self.assertTrue(any("name no effort" in n for n in r["notes"]))
        self.assertEqual(self.drift("--since", "2026-11-15")["agents"], 5)
        self.assertEqual(self.drift("--limit", "0")["drifted_agents"], [])
        text = self.metrics("drift").stdout
        self.assertIn("off the table for their role 2", text)
        self.assertIn("(role not told)", text)
        # The project's own table (models.file) is the one compared against.
        (self.repo / "roles.json").write_text(json.dumps({"roles": [
            {"role": "fix", "claude": [["haiku", "low"]]}, {"role": "pr-verifier", "claude": [["haiku", "medium"]]}]}),
            encoding="utf-8")
        # cheap_fix on: a PR round's verifier is judged as pr-verifier.
        self.set_toml('[models]\nfile = "roles.json"\n[experiments]\ncheap_fix = true\n')
        r = self.drift()
        self.assertEqual(r["models_table"], "roles.json")
        self.assertEqual(r["by_role"]["fix"]["drift"], 2)
        self.assertEqual(r["by_role"]["pr-verifier"]["drift"], 0)
        # pr-review isn't in this table: it is borrowed from the bundled one, as the models tool does
        self.assertEqual(r["by_role"]["pr-review"]["agents"], 1)
        (self.repo / "roles.json").write_text("{", encoding="utf-8")
        r = self.drift()
        self.assertTrue(any("can't read the models table" in n for n in r["notes"]), r["notes"])
        self.assertEqual(r["unknown_role"]["agents"], 6)

    # --------------------------------------------------------------------------------------------- the MCP side

    def test_the_mcp_tools_record_and_read_the_new_fields(self):
        sys.path.insert(0, str(ROOT))
        from proofmark_mcp import tools as t
        keys = ("PROOFMARK_METRICS_LOG", "PROOFMARK_REPO")
        old = {k: os.environ.get(k) for k in keys}
        os.environ.update(PROOFMARK_METRICS_LOG=str(self.log), PROOFMARK_REPO=str(self.repo))
        try:
            self.assertEqual(t.audit_rejection_rate(), {"audited": 0, "rejected": 0, "rate": None})
            findings = [
                {"verdict": "confirmed", "gates": True, "fix_induced": True, "fixed": True, "verified": True},
                {"verdict": "confirmed", "gates": False, "fix_induced": True, "auto_accepted": True},
                {"verdict": "rejected", "gates": False, "audited": True, "verified": True},
                {"verdict": "confirmed", "gates": False, "audited": True, "verified": True},
            ]
            with self.assertRaises(t.ToolError) as cm:  # a round with gating findings never stops, fixed or not
                t.metrics_round(change="claude/m", round=1, findings=findings, tier="standard", action="stop")
            self.assertIn("action stop on a round with 1 gating", str(cm.exception))
            r = t.metrics_round(change="claude/m", round=1, findings=findings, tier="standard", action="re-review")
            rec = json.loads(r["logged"].split(": ", 1)[1])
            self.assertEqual((rec["gating"], rec["fix_induced"], rec["fixed"]), (1, 1, 1))  # gating ones only
            self.assertEqual((rec["verified"], rec["auto_accepted"], rec["audited"], rec["audit_rejected"]),
                             (3, 1, 2, 1))
            self.assertEqual((rec["tier"], rec["action"]), ("standard", "re-review"))
            self.assertEqual(t.metrics_next("claude/m")["rounds"][0]["tier"], "standard")
            # Its fixes are checked: next is the scoped re-review, not "fix with one agent".
            self.assertTrue(r["next"][0].startswith("Round 1's 1 gating finding(s) are fixed and checked: run one "
                                                    "scoped re-review as round 2"), r["next"])
            with self.assertRaises(t.ToolError) as cm:
                t.metrics_round(change="claude/m", round=2, gating=1, other=0, fix_induced=2)
            self.assertIn("fix_induced (2) is above gating (1)", str(cm.exception))
            with self.assertRaises(t.ToolError) as cm:
                t.metrics_round(change="claude/m", round=2, gating=0, other=0, tier="light")
            self.assertIn("a tier only goes up", str(cm.exception))
            t.metrics_round(change="claude/m2", round=1, gating=0, other=0, audited=8, audit_rejected=0)
            self.assertEqual(t.audit_rejection_rate(), {"audited": 10, "rejected": 1, "rate": 0.1})
            with self.log.open("a", encoding="utf-8") as f:  # another project's audits count only without a repo
                f.write(json.dumps({"kind": "round", "change": "x", "round": 1, "gating": 0, "other": 0,
                                    "audited": 10, "audit_rejected": 9, "project": "elsewhere"}) + "\n")
            self.assertEqual(t.audit_rejection_rate(repo=str(self.repo))["audited"], 10)
            os.environ.pop("PROOFMARK_REPO")
            self.assertEqual(t.audit_rejection_rate(), {"audited": 20, "rejected": 10, "rate": 0.5})
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    # ------------------------------------------------------------------------------------- review fixes (round 1)

    def tools(self):
        """proofmark_mcp.tools with this test's log and repository in the environment (restored afterwards)."""
        sys.path.insert(0, str(ROOT))
        from proofmark_mcp import tools as t
        keys = ("PROOFMARK_METRICS_LOG", "PROOFMARK_REPO")
        old = {k: os.environ.get(k) for k in keys}
        os.environ.update(PROOFMARK_METRICS_LOG=str(self.log), PROOFMARK_REPO=str(self.repo))
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old.items()])
        return t

    def test_an_explicit_fixed_stands_when_findings_dont_say(self):
        t = self.tools()
        r = t.metrics_round(change="c1", round=1, findings=[{"verdict": "confirmed", "gates": True}], fixed=1,
                            action="re-review")
        self.assertEqual(json.loads(r["logged"].split(": ", 1)[1])["fixed"], 1)
        # When a finding says, the findings decide.
        r = t.metrics_round(change="c2", round=1, fixed=1, action="re-review",
                            findings=[{"verdict": "confirmed", "gates": True, "fixed": False}])
        self.assertEqual(json.loads(r["logged"].split(": ", 1)[1])["fixed"], 0)
        self.assertTrue(r["next"][0].startswith("Round 1 logged re-review with 0 of 1 gating finding(s) fixed"),
                        r["next"])
        r = t.metrics_round(change="c3", round=1, gating=2, other=0, fixed=1)  # no action, one of two fixed
        self.assertTrue(r["next"][0].startswith("Round 1 left 2 gating finding(s): fix with one agent"), r["next"])

    def test_stop_is_refused_while_an_unresolved_finding_gates(self):
        t = self.tools()
        with self.assertRaises(t.ToolError) as cm:
            t.metrics_round(change="c5", round=1, findings=[{"verdict": "unresolved", "gates": True}], action="stop")
        self.assertIn("1 unresolved gating finding(s)", str(cm.exception))
        self.assertEqual(self.records(), [])
        # An unresolved finding that doesn't gate doesn't hold the stop; re-review is fine either way.
        t.metrics_round(change="c5", round=1, findings=[{"verdict": "unresolved", "gates": False}], action="stop")
        t.metrics_round(change="c6", round=1, findings=[{"verdict": "unresolved", "gates": True}],
                        action="re-review")

    def test_fixed_is_stored_only_when_given(self):
        self.assertEqual(self.round("claude/f", 1, 1).returncode, 0)
        self.assertEqual(self.round("claude/f", 2, 1, "--fixed", "0").returncode, 0)
        a, b = self.records()
        self.assertNotIn("fixed", a)
        self.assertEqual(b["fixed"], 0)
        t = self.tools()
        r = t.metrics_round(change="claude/g", round=1, gating=0, other=0)
        self.assertNotIn("fixed", json.loads(r["logged"].split(": ", 1)[1]))

    def test_drift_text_prints_any_character_through_a_narrow_pipe(self):
        self.agent("x1", {"agentType": "proofmark:reviewer", "description": "Review a → b 审查",
                          "model": "claude-haiku-5-5"}, model="claude-haiku-5-5", effort="low")
        env = {k: v for k, v in self.env.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        env["PYTHONIOENCODING"] = "cp1252"  # what a pipe gets on Windows
        p = subprocess.run([sys.executable, str(METRICS), "drift", "--repo", str(self.repo)], capture_output=True,
                           env=env)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        self.assertIn("Review a → b 审查", p.stdout.decode("utf-8"))

    def test_a_malformed_round_record_is_named_not_a_traceback(self):
        self.log.write_text(json.dumps({"kind": "round", "change": "c3", "round": "x", "project": "app"}) + "\n"
                            + json.dumps({"kind": "round", "change": "c4", "round": 1, "gating": "2",
                                          "project": "app"}) + "\n", encoding="utf-8")
        for args in (("round", "--change", "c3", "--round", "2", "--gating", "0", "--other", "0"),
                     ("report", "--split", "none"), ("report", "--by", "change")):
            p = self.metrics(*args)
            self.assertEqual(p.returncode, 2, (args, p.stderr))
            self.assertNotIn("Traceback", p.stderr)
            self.assertIn(":1 is a round record whose round 'x' isn't a whole number", p.stderr)
        self.log.write_text(self.log.read_text(encoding="utf-8").splitlines(True)[1], encoding="utf-8")
        p = self.metrics("report", "--split", "none")
        self.assertIn(":1 is a round record whose gating '2'", p.stderr)
        # Another project's bad record isn't this project's problem.
        self.log.write_text(json.dumps({"kind": "round", "change": "c3", "round": "x", "project": "elsewhere"}) + "\n",
                            encoding="utf-8")
        self.assertEqual(self.round("c3", 1).returncode, 0)

    def test_audit_history_is_empty_not_an_error_on_a_bad_log(self):
        t = self.tools()
        self.log.write_text('{"kind": "round", "change": "x", "round": 1, "audited": 3\n', encoding="utf-8")
        r = t.audit_rejection_rate()
        self.assertEqual((r["audited"], r["rejected"], r["rate"]), (0, 0, None))
        self.assertIn("isn't JSON", r["note"])
        os.environ["PROOFMARK_REPO"] = str(self.tmp / "no-such-folder")
        self.assertIsNone(t.audit_rejection_rate()["rate"])

    def test_a_branch_name_used_again_later_starts_its_rounds_over(self):
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=200)).isoformat(timespec="seconds")
        self.log.write_text("".join(json.dumps({"kind": "round", "change": "claude/docs", "round": n, "gating": 0,
                                                "other": 0, "tier": "deep", "project": "app", "at": old}) + "\n"
                                    for n in (1, 2)), encoding="utf-8")
        p = self.round("claude/docs", 1, 0, "--tier", "light")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = self.round("claude/docs", 1, 0)  # the new stretch's own rounds still count
        self.assertIn("round 1 isn't after round 1", p.stderr)
        self.assertIn("pull request's number", p.stderr)

    def test_weighted_cost_puts_every_model_in_opus_terms(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("metrics_script2", str(METRICS))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("metrics_script2", loader))
        loader.exec_module(m)
        u = {"input_tokens": 1000, "output_tokens": 100}
        opus = m.weighted("claude-opus-5-5", u)
        self.assertEqual(opus, 1500)
        self.assertEqual(m.weighted("claude-sonnet-5-5", u), opus * 0.5)
        self.assertEqual(m.weighted("claude-haiku-5-5", u), opus * 0.025)
        self.assertEqual(m.weighted("claude-fable-5-2", u), opus * 2)

    def test_the_comparison_counts_bugs_that_escaped_per_switch_set(self):
        at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        on = {"verify_plan": True}
        lines = [{"kind": "round", "change": "claude/cut", "round": 1, "gating": 0, "other": 0, "tier": "light",
                  "experiments": on, "project": "app", "at": at},
                 {"kind": "escaped", "change": "claude/cut", "found_by": "user", "experiments": {}, "project": "app",
                  "at": at},
                 {"kind": "escaped", "change": "unknown", "found_by": "user", "experiments": {}, "project": "app",
                  "at": at}]
        self.log.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        ex = json.loads(self.metrics("report", "--json", "--split", "none").stdout)["experiments"]
        self.assertEqual(ex["verify_plan"]["light"]["escaped"], 1)  # the change's switches, not the bug record's
        self.assertEqual(ex["none"]["no round logged"]["escaped"], 1)
        text = self.metrics("report", "--split", "none").stdout
        self.assertIn("escaped", text)
        self.assertIn("count as two", text)  # the plain report says it doesn't join a branch to its PR

    def test_drift_tells_closing_checks_and_phases_before_a_first_word(self):
        # A closing check described as a review, on opus medium (pr-review's small list): drift for closing-check.
        self.agent("c1", {"agentType": "general-purpose", "description": "Review the batch (closing check)",
                          "model": "claude-opus-5-5"}, effort="medium")
        # A security review described as "Review ...", on opus max: its own role's model.
        self.agent("s1", {"agentType": "general-purpose", "description": "Review auth for security",
                          "model": "claude-opus-5-5"}, effort="max")
        # The workflow phase outranks the description's first word.
        self.agent("v1", {"agentType": "workflow-subagent", "description": "Review finding 2", "workflowPhase": "Verify",
                          "model": "claude-opus-5-5"}, effort="high")
        r = self.drift()
        self.assertEqual(r["by_role"]["closing-check"]["drift"], 1)
        self.assertEqual(r["by_role"]["security-review"]["drift"], 0)
        self.assertEqual(r["by_role"]["closing-verifier"]["told_by"], {"workflow phase": 1})
        self.assertNotIn("pr-review", r["by_role"])
        self.assertIn("role told by", self.metrics("drift").stdout)

    def test_drift_judges_a_verifier_by_the_cheap_fix_switch(self):
        # Without experiments.cheap_fix a PR round's verifiers take closing-verifier (opus high first): sonnet high is
        # its second choice, not pr-verifier's first.
        self.agent("p1", {"agentType": "proofmark:verifier", "description": "Verify batch 1",
                          "model": "claude-sonnet-5-5"}, model="claude-sonnet-5-5", effort="high")
        self.agent("p2", {"agentType": "workflow-subagent", "description": "verify: finding 4", "workflowPhase": "Verify",
                          "model": "claude-sonnet-5-5"}, model="claude-sonnet-5-5", effort="high")
        self.agent("c1", {"agentType": "proofmark:verifier", "description": "Verify closing-check findings",
                          "model": "claude-opus-5-5"}, effort="high")
        # Named a closing check, on sonnet high: closing-verifier's second choice, not moved to pr-verifier.
        self.agent("c2", {"agentType": "proofmark:verifier", "description": "Verify the closing check's batch 2",
                          "model": "claude-sonnet-5-5"}, model="claude-sonnet-5-5", effort="high")
        # An agent type naming the role exactly keeps it: pr-verifier's escalation, opus high, is on its table.
        self.agent("x1", {"agentType": "pr-verifier", "description": "Verify batch 3", "model": "claude-opus-5-5"},
                   effort="high")
        r = self.drift()
        cv, pv = r["by_role"]["closing-verifier"], r["by_role"]["pr-verifier"]
        self.assertEqual((cv["agents"], cv["drift"], cv["not_first_choice"]), (4, 0, 3))
        self.assertEqual((pv["agents"], pv["drift"], pv["not_first_choice"]), (1, 0, 1))
        # With cheap_fix on, the PR-round verifiers are pr-verifier, on its first choice.
        self.set_toml("[experiments]\ncheap_fix = true\n")
        r = self.drift()
        pv, cv = r["by_role"]["pr-verifier"], r["by_role"]["closing-verifier"]
        self.assertEqual((pv["agents"], pv["drift"], pv["not_first_choice"]), (3, 0, 1))
        self.assertEqual((cv["agents"], cv["drift"], cv["not_first_choice"]), (2, 0, 1))
        # A project table from before pr-verifier: the role is borrowed from the bundled table.
        (self.repo / "roles.json").write_text(json.dumps({"roles": [
            {"role": "closing-verifier", "claude": [["opus", "high"], ["sonnet", "high"]]}]}), encoding="utf-8")
        self.set_toml('[models]\nfile = "roles.json"\n[experiments]\ncheap_fix = true\n')
        self.assertEqual(self.drift()["by_role"]["pr-verifier"]["agents"], 3)

    def test_drift_accepts_a_risky_roles_models(self):
        (self.repo / "roles.json").write_text(json.dumps({"roles": [
            {"role": "pr-review", "claude": [["opus", "high"]], "escalate": [["opus", "xhigh"]],
             "risky": "security-review"},
            {"role": "security-review", "claude": [["opus", "max"]]}]}), encoding="utf-8")
        self.set_toml('[models]\nfile = "roles.json"\n')
        self.agent("r1", {"agentType": "proofmark:reviewer", "description": "pr-review", "model": "claude-opus-5-5"},
                   effort="max")
        r = self.drift()
        self.assertEqual(r["by_role"]["pr-review"]["drift"], 0)
        self.assertIn("opus max", r["by_role"]["pr-review"]["expected"])


if __name__ == "__main__":
    unittest.main()
