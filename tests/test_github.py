"""Tests for github_issues: closing references read from commits and from a pull request, set against a milestone. A
fake gh (a Python script answering from a JSON file) stands in for GitHub.
Run: `python -m unittest tests/test_github.py` with the project's dependencies installed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from proofmark_mcp import github as g  # noqa: E402

FAKE_GH = r'''"""A fake gh: answers from $FAKE_GH_DATA by the command's first words, records each call."""
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_CALLS"], "a", encoding="utf-8") as f:
    f.write(" ".join(args) + "\n")
data = json.load(open(os.environ["FAKE_GH_DATA"], encoding="utf-8"))
if args[:2] == ["repo", "view"] and os.environ.get("FAKE_GH_NO_REMOTE"):
    print("no git remotes found", file=sys.stderr)
    sys.exit(1)
if args[:2] == ["repo", "view"]:
    out = {"nameWithOwner": "owner/app"}
elif args[:2] == ["pr", "view"]:
    out = data["prs"].get(args[2])
elif args[:2] == ["issue", "list"]:
    ms = args[args.index("--milestone") + 1]
    if ms.isdigit():
        ms = next(m["title"] for m in data["milestones"] if m["number"] == int(ms))
    out = [i for i in data["issues"].values() if (i.get("milestone") or {}).get("title") == ms]
elif args[:2] == ["run", "list"]:
    out = data["runs"]
elif args[:2] == ["issue", "view"]:
    out = data["issues"].get(args[2])
elif args[0] == "api" and "milestones" in args[-1]:
    out = [data["milestones"]]
elif args[0] == "api" and "/commits" in args[-1]:
    n = args[-1].split("/pulls/")[1].split("/")[0]
    out = [[{"commit": {"message": m}} for m in data["commits"].get(n, [])]]
elif args[0] == "api" and "/issues?" in args[-1]:
    out = [{"number": 100}]
else:
    out = None
if out is None:
    print("not found", file=sys.stderr)
    sys.exit(1)
print(json.dumps(out))
'''

MS = {"title": "Price labels"}
OTHER = {"title": "Redesign backlog"}


def issue(n, state="OPEN", ms=MS):
    return {"number": n, "title": f"Issue {n}", "state": state, "milestone": ms}


DATA = {
    "issues": {"10": issue(10), "11": issue(11), "12": issue(12), "13": issue(13, ms=OTHER),
               "14": issue(14, "CLOSED"), "20": issue(20, ms=None), "30": issue(30, ms={"title": "Small"}),
               "31": issue(31, "CLOSED", ms={"title": "Small"})},
    "prs": {
        "5": {"number": 5, "title": "Price labels (#10)", "url": "https://github.com/owner/app/pull/5",
              "body": "Closes #10, fixes #13. See #20; colour #151213.", "state": "OPEN", "mergedAt": None,
              "milestone": None, "closingIssuesReferences": [{"number": 10}, {"number": 13}]},
        "6": {"number": 6, "title": "Price labels", "url": "u", "body": "Closes #10", "state": "MERGED",
              "mergedAt": "2026-12-05T00:00:00Z", "milestone": MS, "closingIssuesReferences": [{"number": 10}]},
        "7": {"number": 7, "title": "Small", "url": "u", "body": "Closes #30", "state": "MERGED",
              "mergedAt": "2026-12-05T00:00:00Z", "milestone": {"title": "Small"},
              "closingIssuesReferences": [{"number": 30}]},
    },
    "commits": {"5": ["Names (#11)\n\nResolves other/repo#12", "Tidy\n\nFixes #14"]},
    "runs": [  # newest first, as gh lists them
        {"databaseId": 905, "workflowName": "nightly", "status": "in_progress", "conclusion": "",
         "createdAt": "2026-12-06T03:00:00Z", "url": "https://x/905", "headSha": "abc1234def"},
        {"databaseId": 904, "workflowName": "nightly", "status": "completed", "conclusion": "failure",
         "createdAt": "2026-12-05T03:00:00Z", "url": "https://x/904", "headSha": "abc1234def"},
        {"databaseId": 903, "workflowName": "deps", "status": "completed", "conclusion": "success",
         "createdAt": "2026-12-05T02:00:00Z", "url": "https://x/903", "headSha": "abc1234def"},
        {"databaseId": 902, "workflowName": "nightly", "status": "completed", "conclusion": "success",
         "createdAt": "2026-12-04T03:00:00Z", "url": "https://x/902", "headSha": "0001234def"},
        {"databaseId": 901, "workflowName": "deps", "status": "completed", "conclusion": "timed_out",
         "createdAt": "2026-12-04T02:00:00Z", "url": "https://x/901", "headSha": "0001234def"},
    ],
    "milestones": [{"number": 7, "title": "Price labels", "state": "open"},
                   {"number": 3, "title": "Redesign backlog", "state": "open"},
                   {"number": 9, "title": "Small", "state": "open"}],
}


class Refs(unittest.TestCase):
    def test_closing_keywords_and_mentions(self):
        text = ("Closes #1. fixes: #2\nResolved #3, close owner/app#4 and fixes other/repo#5.\n"
                "See #6 and &#7; not an issue: a#8. FIXES #9. Fixes https://github.com/owner/app/issues/10, "
                "fixes https://github.com/other/repo/issues/11, see https://github.com/owner/app/issues/12.")
        closing, mentioned = g.refs(text, "owner/app")
        self.assertEqual(closing, {1, 2, 3, 4, 9, 10})
        self.assertEqual(mentioned, {1, 2, 3, 4, 6, 9, 10, 12})


class Tool(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="github-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        fake = self.tmp / "fake_gh.py"
        fake.write_text(FAKE_GH, encoding="utf-8", newline="\n")
        (self.tmp / "data.json").write_text(json.dumps(DATA), encoding="utf-8")
        self.calls = self.tmp / "calls.txt"
        repo = self.tmp / "repo"
        repo.mkdir()

        def run(*a):
            subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True,
                           env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})
        run("init", "-q", "-b", "main")
        run("commit", "-q", "--allow-empty", "-m", "base")
        run("checkout", "-q", "-b", "work")
        run("commit", "-q", "--allow-empty", "-m", "Names (#11)", "-m", "Closes #10\n\nFixes #13; see #14.")
        run("commit", "-q", "--allow-empty", "-m", "More", "-m", "fixes owner/app#12")
        self.repo = str(repo)
        self.toml = repo / ".proofmark.toml"
        self.toml.write_text("[github]\nmilestones = true\n", encoding="utf-8")  # the tests below use milestones
        patcher = mock.patch.dict(os.environ, {"PROOFMARK_GH_CLI": str(fake), "FAKE_GH_DATA": str(self.tmp / "data.json"),
                                               "FAKE_GH_CALLS": str(self.calls)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def nums(self, rows):
        return [r["number"] for r in rows]

    def test_ci_status_names_failed_scheduled_runs(self):
        # Sanguity batch 2: nothing told the session the nightly had failed; the owner had to.
        r = g.ci_status(repo=self.repo)
        self.assertEqual(r["branch"], "main")
        self.assertEqual([x["workflow"] for x in r["failing"]], ["nightly"])  # deps' failure was fixed since
        self.assertEqual(r["failing"][0]["run"], 904)
        self.assertEqual(r["failing"][0]["conclusion"], "failure")
        self.assertIn("gh run view 904 --repo owner/app --log-failed", r["failing"][0]["log"])
        self.assertEqual(r["passing"], ["deps"])
        self.assertIn("failing", r["line"])
        call = [c for c in self.calls.read_text(encoding="utf-8").splitlines() if c.startswith("run list")][0]
        for part in ("--branch main", "--event schedule", "--repo owner/app"):
            self.assertIn(part, call)

    def test_ci_status_all_clear(self):
        data = json.loads((self.tmp / "data.json").read_text(encoding="utf-8"))
        data["runs"] = [x for x in data["runs"] if x["conclusion"] != "failure"]
        (self.tmp / "data.json").write_text(json.dumps(data), encoding="utf-8")
        r = g.ci_status(repo=self.repo)
        self.assertEqual(r["failing"], [])
        self.assertTrue(r["line"].startswith("CI: "), r["line"])
        data["runs"] = []
        (self.tmp / "data.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("no scheduled runs", g.ci_status(repo=self.repo)["line"])

    def test_ci_status_without_a_github_remote_is_a_result(self):
        # MCP test round u10: a project with no remote got a tool error at the session's start.
        with mock.patch.dict(os.environ, {"FAKE_GH_NO_REMOTE": "1"}):
            r = g.ci_status(repo=self.repo)
            self.assertEqual(r["failing"], [])
            self.assertIn("no GitHub remote", r["line"])
            self.assertIsNone(r["repo"])
            with self.assertRaises(g.ToolError):  # github_issues needs the repository
                g.github_issues(branch="work", base="main", repo=self.repo)

    def test_github_issues_wants_pr_or_branch_and_a_github_remote(self):
        # MCP test rerun n4: with neither it said "not both"; with repo="" that came before the empty-repo refusal.
        with self.assertRaises(ToolError) as e:
            g.github_issues(repo=self.repo)
        self.assertIn("give pr or branch", str(e.exception))
        self.assertNotIn("not both", str(e.exception))
        with self.assertRaisesRegex(ToolError, "not both"):
            g.github_issues(pr=5, branch="work", repo=self.repo)
        with self.assertRaisesRegex(ToolError, "repo is empty"):
            g.github_issues(repo="")
        # n5: no remote gave gh's own words; it says what is missing, as ci_status does.
        with mock.patch.dict(os.environ, {"FAKE_GH_NO_REMOTE": "1"}):
            with self.assertRaises(ToolError) as e:
                g.github_issues(branch="work", base="main", repo=self.repo)
        self.assertIn("no GitHub remote (and no project.github_repo)", str(e.exception))
        self.assertNotIn("gh repo view", str(e.exception))

    def test_a_branch_is_read_from_its_commits(self):
        r = g.github_issues(branch="work", base="main", milestone="Price labels", repo=self.repo)
        self.assertEqual(r["commits"], 2)
        self.assertEqual(self.nums(r["will_close"]), [10, 12, 13])
        self.assertEqual(self.nums(r["will_not_close"]), [11])  # named, but without a closing keyword
        self.assertEqual(self.nums(r["not_on_milestone"]), [13])
        self.assertEqual(self.nums(r["mentioned_only"]), [11, 14])
        self.assertEqual(r["counts"], {"will_close": 3, "milestone_open": 3, "will_not_close": 1})
        self.assertEqual(r["commands"], ["gh issue edit 13 --repo owner/app --milestone 'Price labels'"])
        self.assertNotIn("still_open", r)

    def test_an_open_pull_request_uses_githubs_own_list(self):
        r = g.github_issues(pr=5, repo=self.repo, milestone="Price labels")
        self.assertEqual(self.nums(r["will_close"]), [10, 13, 14])  # not other/repo#12; #14 from a commit
        self.assertEqual(r["closed_by_commits"], [14])
        self.assertEqual(r["commits"], 2)
        self.assertEqual(self.nums(r["will_not_close"]), [11, 12])
        self.assertTrue(r["pr_not_on_milestone"])
        self.assertEqual(self.nums(r["mentioned_only"]), [11, 20])  # not the colour #151213
        self.assertNotIn("issue view 151213", self.calls.read_text(encoding="utf-8"))
        self.assertIn("POSIX", r["shell"])
        self.assertEqual(r["commands"][0], "gh pr edit 5 --repo owner/app --milestone 'Price labels'")
        self.assertIn("Before the merge", r["next"])
        self.assertFalse(r["merged"])

    def test_a_merged_pull_request_lists_what_is_left_to_close(self):
        r = g.github_issues(pr=6, repo=self.repo)
        self.assertEqual(r["milestone"], "Price labels")  # the pull request's own
        self.assertTrue(r["merged"])
        # GitHub hasn't closed #10 yet in this data. #11 and #12 were never named: listed, not closed.
        self.assertEqual(self.nums(r["still_open"]), [10])
        self.assertEqual(self.nums(r["will_not_close"]), [11, 12])
        self.assertEqual(r["commands"], ["gh issue close 10 --repo owner/app --comment 'Done in #6.'"])
        self.assertNotIn("close_milestone", r)  # #11 and #12 are still open on it
        self.assertNotIn("pr_not_on_milestone", r)

        r = g.github_issues(pr=7, repo=self.repo)
        self.assertEqual(self.nums(r["still_open"]), [30])
        self.assertEqual(r["close_milestone"], "gh api -X PATCH repos/owner/app/milestones/9 -f state=closed")

    def test_without_milestones_it_lists_what_closes_and_nothing_about_milestones(self):
        self.toml.unlink()  # no .proofmark.toml: github.milestones is off by default
        r = g.github_issues(pr=5, repo=self.repo)
        self.assertEqual(r["config"], "no .proofmark.toml; using defaults")
        self.assertIn("off", r["milestones"])
        self.assertIsNone(r["milestone"])
        self.assertEqual(self.nums(r["will_close"]), [10, 13, 14])
        self.assertEqual(self.nums(r["mentioned_only"]), [11, 20])
        self.assertEqual((r["will_not_close"], r["not_on_milestone"], r["commands"]), ([], [], []))
        self.assertNotIn("pr_not_on_milestone", r)
        self.assertNotIn("milestone", r["next"])
        self.assertNotIn("milestones", self.calls.read_text(encoding="utf-8"))
        merged = g.github_issues(pr=7, repo=self.repo)
        self.assertEqual(merged["commands"], ["gh issue close 30 --repo owner/app --comment 'Done in #7.'"])
        self.assertNotIn("close_milestone", merged)
        # A milestone given by name still works with the setting off.
        named = g.github_issues(branch="work", base="main", milestone="Price labels", repo=self.repo)
        self.assertEqual(self.nums(named["not_on_milestone"]), [13])

    def test_the_repository_and_base_come_from_the_config(self):
        self.toml.write_text('[project]\ngithub_repo = "owner/app"\ndefault_branch = "main"\n', encoding="utf-8")
        r = g.github_issues(branch="work", repo=self.repo)  # base: no origin/main here, so main
        self.assertEqual((r["repo"], r["base"], r["commits"]), ("owner/app", "main", 2))
        self.assertEqual(self.nums(r["will_close"]), [10, 12, 13])
        self.assertNotIn("repo view", self.calls.read_text(encoding="utf-8"))  # not asked of gh
        subprocess.run(["git", "update-ref", "refs/remotes/origin/main", "main"], cwd=self.repo, check=True)
        self.assertEqual(g.github_issues(branch="work", repo=self.repo)["base"], "origin/main")

    def test_the_base_is_git_pr_base_when_pull_requests_go_elsewhere(self):
        # Sanguity's PRs go into dev: from main, a dev branch's range holds every issue dev's other changes close.
        self.toml.write_text('[project]\ngithub_repo = "owner/app"\n[git]\npr_base = "dev"\n', encoding="utf-8")
        subprocess.run(["git", "branch", "dev", "work~1"], cwd=self.repo, check=True)
        r = g.github_issues(branch="work", repo=self.repo)
        self.assertEqual((r["base"], r["commits"]), ("dev", 1))
        subprocess.run(["git", "update-ref", "refs/remotes/origin/dev", "dev"], cwd=self.repo, check=True)
        self.assertEqual(g.github_issues(branch="work", repo=self.repo)["base"], "origin/dev")

    def test_a_repository_that_isnt_owner_name_never_reaches_a_command(self):
        hostile = "owner/app/milestones?a=$(id)#"
        # From the config: a problem, and the key keeps its default (here gh says owner/app).
        self.toml.write_text(f'[github]\nmilestones = true\n[project]\ngithub_repo = "{hostile}"\n', encoding="utf-8")
        r = g.github_issues(branch="work", base="main", milestone="Price labels", repo=self.repo)
        self.assertEqual(r["repo"], "owner/app")
        self.assertTrue(any("project.github_repo should be owner/name" in p for p in r["config_problems"]), r)
        self.assertFalse(any("$(" in c for c in r["commands"]))
        # From gh itself: refused.
        self.toml.write_text("[github]\nmilestones = true\n", encoding="utf-8")
        with mock.patch.object(g, "gh_json", return_value={"nameWithOwner": hostile}):
            with self.assertRaises(ToolError) as e:
                g.github_issues(branch="work", base="main", milestone="Price labels", repo=self.repo)
        self.assertIn("isn't owner/name", str(e.exception))

    def test_it_only_reads(self):
        g.github_issues(pr=6, repo=self.repo)
        for line in self.calls.read_text(encoding="utf-8").splitlines():
            self.assertTrue(line.split()[0] in ("repo", "pr", "issue", "api"), line)
            self.assertNotIn(" edit", line)
            self.assertNotIn(" close", line)
            self.assertNotIn("-X", line)

    def test_bad_input(self):
        with self.assertRaises(ToolError):
            g.github_issues(repo=self.repo)
        with self.assertRaises(ToolError):
            g.github_issues(pr=5, branch="work", repo=self.repo)
        with self.assertRaises(ToolError) as e:
            g.github_issues(pr=99, repo=self.repo)
        self.assertIn("not found", str(e.exception))
        with self.assertRaises(ToolError) as e:
            g.github_issues(pr=5, milestone="Price lables", repo=self.repo)
        self.assertIn("no milestone titled 'Price lables'", str(e.exception))
        out = Path(self.repo) / "written"
        for bad in (f"--output={out}", "-p"):
            with self.assertRaises(ToolError):
                g.github_issues(branch="work", base=bad, repo=self.repo)
            with self.assertRaises(ToolError):
                g.github_issues(branch=bad, base="main", repo=self.repo)
        self.assertFalse(list(Path(self.repo).glob("written*")))
        with self.assertRaises(ToolError):
            g.github_issues(branch="no-such-branch", base="main", repo=self.repo)
        with mock.patch.dict(os.environ, {"PROOFMARK_GH_CLI": ""}), mock.patch.object(g.shutil, "which", return_value=None):
            with self.assertRaises(ToolError) as e:
                g.github_issues(pr=5, repo=self.repo)
        self.assertIn("no gh", str(e.exception))


if __name__ == "__main__":
    unittest.main()
