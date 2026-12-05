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


if __name__ == "__main__":
    unittest.main()
