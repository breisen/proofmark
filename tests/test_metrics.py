"""Tests for `metrics report --by change`: tokens tied to changes from synthetic Claude Code transcripts, delegated
Antigravity jobs and the review-round log. Run: `python -m unittest tests/test_metrics.py`."""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METRICS = ROOT / "skills" / "workflow" / "scripts" / "metrics"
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


def job_dir(root, job, meta, result):
    d = root / job
    d.mkdir(parents=True)
    (d / "job.json").write_text(json.dumps(meta))
    (d / "result.json").write_text(json.dumps(result))


class ByChange(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="metrics-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        proj = self.tmp / "projects" / "-work-sanguity--claude-worktrees-bridge-1"
        start = "mcp__plugin_ratchet_ratchet__delegate_start"
        # A lead that starts on its worktree's placeholder, works on claude/feat (PR 42, one Antigravity job it
        # starts), then on claude/other, and ends on main. A line that is JSON but not an object is skipped.
        write(proj / "s1.jsonl", [
            {"type": "user", "timestamp": "2026-12-01T10:00:00Z", "gitBranch": "worktree-bridge-1",
             "message": {"role": "user", "content": "start"}},
            call("m1", "2026-12-01T10:01:00Z", "worktree-bridge-1", 100_000, cached=5_000_000),
            call("m2", "2026-12-01T10:02:00Z", "claude/feat", 200_000),
            call("m2", "2026-12-01T10:02:00Z", "claude/feat", 200_000),  # the same call twice: counted once
            {"type": "pr-link", "timestamp": "2026-12-01T10:03:00Z", "prNumber": 42, "prRepository": "sanguity/sanguity"},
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
            *tool("2026-12-01T12:01:00Z", "claude/b", "tu5", "mcp__ratchet__delegate_status",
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
             "prRepository": "sanguity/ratchet", "gitBranch": "claude/y"},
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
        rounds = [("claude/feat (#7)", 1, 0), ("claude/feat (#7)", 2, 1), ("#42 second pass", 3, 0), ("nope", 1, 0),
                  ("1290", 1, 0)]
        self.log.write_text("".join(json.dumps({"kind": "round", "change": c, "round": n, "gating": 1, "other": 0,
                                                "fix_induced": f, "at": "2026-12-01T11:00:00+00:00"}) + "\n"
                                    for c, n, f in rounds), encoding="utf-8")
        self.env = {**os.environ, "RATCHET_TRANSCRIPTS": str(self.tmp / "projects" / "-work-sanguity*"),
                    "RATCHET_METRICS_LOG": str(self.log), "RATCHET_DELEGATE_DIR": str(jobs)}

    def run_metrics(self, *args):
        return subprocess.run([sys.executable, str(METRICS), "report", *args], capture_output=True, text=True,
                              encoding="utf-8", env=self.env)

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
        proj = self.tmp / "projects" / "-work-sanguity-big"
        write(proj / "big.jsonl", [call(f"z{i}", f"2026-12-03T{i // 3600 % 24:02d}:{i // 60 % 60:02d}:{i % 60:02d}Z",
                                        "main", 10) for i in range(20_000)])
        t0 = time.monotonic()
        self.report()
        self.assertLess(time.monotonic() - t0, 20)

    def test_github_and_session_edge_cases(self):
        """A fresh tree: stale PR links, a PR open across a gap, a far placeholder, and --limit past the end."""
        proj = self.tmp / "edge" / "-work-sanguity-edge"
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
        self.env.update(RATCHET_TRANSCRIPTS=str(self.tmp / "edge" / "-work-sanguity*"), RATCHET_METRICS_LOG=str(log),
                        RATCHET_GH_CLI=str(fake))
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
        from ratchet_mcp import tools as t
        with self.assertRaises(t.ToolError):
            t.metrics_report(by="agent")
        with self.assertRaises(t.ToolError):
            t.metrics_report(limit=3)
        old = {k: os.environ.get(k) for k in ("RATCHET_TRANSCRIPTS", "RATCHET_METRICS_LOG", "RATCHET_DELEGATE_DIR")}
        os.environ.update({k: self.env[k] for k in old})
        try:
            r = t.metrics_report(by="change", limit=2)
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(len(r["changes"]), 2)
        self.assertEqual(r["by"], "change")


if __name__ == "__main__":
    unittest.main()
