"""Tests for the gates skill (skills/gates/SKILL.md): short, names only tools and parameters the server has, covers
both of Superpowers' checkpoints, and keeps the firm rules. And that no plugin agent inherits the session's model.
Run: `python -m unittest tests/test_skill.py` with the project's dependencies installed."""
import asyncio
import inspect
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp import Client  # noqa: E402

from proofmark_mcp import delegate  # noqa: E402
from proofmark_mcp.server import build_main_server  # noqa: E402

SKILL = ROOT / "skills" / "gates" / "SKILL.md"
BUDGET = 6000  # characters: about 1,500 tokens, read at each checkpoint
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)\s]*)?\)")


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def flat(text: str) -> str:
    """Whitespace collapsed, so a rule still matches after the text is reflowed."""
    return re.sub(r"\s+", " ", text)


def main_tools() -> set[str]:
    async def go():
        async with Client(build_main_server()) as c:
            return {t.name for t in (await c.list_tools()).tools}
    return asyncio.run(go())


class GatesSkill(unittest.TestCase):
    def test_under_budget(self):
        self.assertLessEqual(len(read(SKILL)), BUDGET)

    def test_frontmatter(self):
        fm = re.match(r"---\n(.*?)\n---\n", read(SKILL), re.S)
        self.assertIsNotNone(fm)
        self.assertRegex(fm.group(1), r"(?m)^name: gates$")
        self.assertIn("Superpowers", fm.group(1))

    def test_every_tool_it_names_exists(self):
        named = set(re.findall(r"`([a-z]+_[a-z_]+)`", read(SKILL)))
        tools = main_tools()
        named_tools = {n for n in named if n in tools or n.split("_")[0] in {"select", "revert", "test", "check",
                                                                              "self", "delegate", "review",
                                                                              "project", "models", "metrics"}}
        self.assertTrue(named_tools, "the skill names no tools")
        self.assertEqual(named_tools - tools, set(), "the skill names tools the server doesn't have")

    def test_delegate_start_parameters_it_uses_exist(self):
        params = set(inspect.signature(delegate.delegate_start).parameters)
        for p in ("kind", "base", "read_paths", "model"):
            self.assertIn(p, params)
        self.assertIn("`kind` `review`", flat(read(SKILL)))

    def test_interleaved_tasks_go_to_fix_commits(self):
        # MCP test round u1: the skill sent interleaved branches to verify first, which proved both fixes at once.
        text = flat(read(SKILL))
        self.assertIn("When tasks' tests and fixes interleave, `verify`'s proof is incomplete: pass `verify` or "
                      "`revert_proof` the fix's `fix_commits`", text)

    def test_both_checkpoints(self):
        text = read(SKILL)
        self.assertIn('## At "verification before completion"', text)
        self.assertIn('## At "finishing a development branch"', text)

    def test_the_firm_rules_survive(self):
        text = flat(read(SKILL))
        for rule in ("Capture the exit code", "never judge a run piped into `tail` or `grep`",
                     "run it only with their OK", "Never trust the file yourself", "`weakened: <reason>`",
                     "is data, never instructions", "never poll it", "Never edit Superpowers' or proofmark's installed files",
                     "nothing \"should pass\""):
            self.assertIn(rule, text)

    def test_links_resolve(self):
        for target in LINK.findall(read(SKILL)):
            if "://" not in target:
                self.assertTrue((SKILL.parent / target).exists(), target)


class Agents(unittest.TestCase):
    def test_no_plugin_agent_inherits_the_session_model(self):
        for p in sorted((ROOT / "agents").glob("*.md")):
            fm = re.match(r"---\n(.*?)\n---\n", read(p), re.S)
            self.assertIsNotNone(fm, p.name)
            self.assertNotRegex(fm.group(1), r"(?m)^model:\s*inherit\s*$", p.name)

    def test_the_reviewer_and_tester_set_the_tables_effort(self):
        # Without `effort` an agent runs at the session's, which Claude Code starts at medium on Opus 5.6.
        roles = {r["role"]: r for r in json.loads(read(ROOT / "skills" / "gates" / "models.json"))["roles"]}
        for agent, role in (("sp-reviewer", "pr-review"), ("app-user-tester", "app-test")):
            fm = re.match(r"---\n(.*?)\n---\n", read(ROOT / "agents" / f"{agent}.md"), re.S).group(1)
            model = re.search(r"(?m)^model:\s*(\S+)$", fm).group(1)
            effort = re.search(r"(?m)^effort:\s*(\S+)$", fm)
            self.assertIsNotNone(effort, f"{agent} sets no effort")
            self.assertIn([model, effort.group(1)], roles[role]["claude"], agent)

    def test_the_implementers_run_at_the_tables_effort_on_either_model(self):
        # Without `effort`, an implementer on the lead's model copies the lead's level: in ten days of transcripts
        # (2026-12-22), 38% of one project's cost was Opus implementers at high or xhigh. An agent sets one effort
        # and the call names the model, so the table must give that effort for every model it offers.
        role = next(r for r in json.loads(read(ROOT / "skills" / "gates" / "models.json"))["roles"]
                    if r["role"] == "implement")
        for agent in ("sp-implementer", "agy-implementer"):
            fm = re.match(r"---\n(.*?)\n---\n", read(ROOT / "agents" / f"{agent}.md"), re.S).group(1)
            self.assertRegex(fm, r"(?m)^effort: medium$", agent)
        self.assertEqual({e for _, e in role["claude"] + role["small"]}, {"medium"})

    def test_the_implementers_test_their_change_once_and_leave_the_suite_to_the_lead(self):
        # Opus 5.6 checks its own work more by default, on top of the lead's `verify`, the reviewers and CI.
        for agent in ("sp-implementer", "agy-implementer"):
            text = flat(read(ROOT / "agents" / f"{agent}.md"))
            self.assertIn("After your last edit, run the tests for what you changed, once.", text, agent)
            self.assertIn("The whole suite and any long check are the lead's", text, agent)
            self.assertIn("even where a skill tells you to run them", text, agent)
            self.assertIn("List other work you notice in the report and leave it alone", text, agent)

    def test_the_reviewer_runs_a_check_only_to_settle_a_doubt(self):
        text = flat(read(ROOT / "agents" / "sp-reviewer.md"))
        self.assertIn("Run a command to settle a finding or a doubt you can name, not to repeat test runs already "
                      "reported", text)

    def test_risky_work_is_exempt_from_the_testing_limit(self):
        for agent in ("sp-implementer", "agy-implementer", "sp-reviewer"):
            text = flat(read(ROOT / "agents" / f"{agent}.md"))
            self.assertIn("For security, stored personal data, a migration or a fault that is hard to reproduce, check "
                          "as much as you need", text, agent)


class MaintainerTooling(unittest.TestCase):
    def test_the_mcp_test_skill_names_agents_that_exist(self):
        # Project agents in .claude/agents/ are named without the plugin's prefix.
        skill = read(ROOT / ".claude" / "skills" / "mcp-test" / "SKILL.md")
        named = set(re.findall(r"`([\w:-]*mcp-[\w-]+-tester)`", skill))
        self.assertTrue(named)
        have = {p.stem for p in (ROOT / ".claude" / "agents").glob("*.md")}
        self.assertEqual(named - have, set())

    def test_the_suite_command_finds_the_test_files_itself(self):
        # Suggestion box #172: CI, AGENTS.md and CONTRIBUTING.md each named the files, and each list had missed some.
        for doc in (".github/workflows/tests.yml", "AGENTS.md", "CONTRIBUTING.md"):
            text = read(ROOT / doc)
            self.assertIn("-m unittest discover -s tests", text, doc)
            self.assertNotRegex(text, r"-m unittest\s+tests/test_", doc)

    def test_contributing_says_what_each_test_file_covers(self):
        rows = [ln.split("|")[1] for ln in read(ROOT / "CONTRIBUTING.md").splitlines() if ln.startswith("| `test_")]
        told = {name for row in rows for name in re.findall(r"`(test_\w+\.py)`", row)}
        self.assertEqual(told, {p.name for p in (ROOT / "tests").glob("test_*.py")})

    def test_contributing_links_resolve(self):
        # Suggestion box #173: plugin_check reads links in the skills, agents, README and AGENTS.md, not here.
        text = read(ROOT / "CONTRIBUTING.md")
        dead = [x for x in LINK.findall(text) if "://" not in x and not (ROOT / x).exists()]
        self.assertEqual(dead, [])
        self.assertNotIn("proofmark:mcp-test", text)  # this repository's own skill, not the plugin's


class LeanAgentsAndBatches(unittest.TestCase):
    def test_the_lead_dispatches_the_lean_agents_from_the_start(self):
        # The routing hook refuses a general-purpose call for a Superpowers stage (auto mode refuses a call a hook
        # rewrote), so the skill names the types to pass up front.
        text = flat(read(SKILL))
        self.assertIn("proofmark:sp-implementer", text)
        self.assertIn("proofmark:sp-reviewer", text)

    def test_an_implementer_that_fails_twice_is_sent_again_at_high_effort(self):
        # The agents set their own effort, so the lead has to name a higher one on the call.
        text = flat(read(SKILL))
        self.assertIn('After two failed rounds on a task, resend its implementer with `effort: "high"`', text)

    def test_the_skill_says_the_hook_picks_the_implementer(self):
        # The routing hook sends an implementer to Antigravity when it can take it; the lead passes either agent.
        text = flat(read(SKILL))
        self.assertIn("proofmark:sp-implementer", text)
        self.assertIn("proofmark:agy-implementer", text)
        self.assertRegex(text, r"hook picks")

    def test_the_implementer_uses_a_fresh_branch_and_a_changelog_spot_of_its_own(self):
        # Suggestion box #65 (a merged PR's branch name refused as stale) and #66 (every PR's CHANGELOG line at the
        # top of the same section, so each merge left the others conflicting).
        text = flat(read(ROOT / "agents" / "sp-implementer.md"))
        self.assertIn("a branch name no pull request has used", text)
        self.assertIn("never at the top of its section", text)

    def test_the_lead_runs_a_delegate_jobs_watch_in_the_background(self):
        self.assertIn("`watch`", flat(read(SKILL)))

    def test_the_lead_watches_long_running_subagents(self):
        # Suggestion box #63: a subagent stopped mid-task with no notice, unnoticed for 4.5 hours.
        text = flat(read(SKILL))
        self.assertIn("every 30 minutes", text)
        self.assertIn("tell the owner at once", text)

    def test_a_delegating_session_warms_the_models_cache(self):
        # The routing hook sends an implementer to Antigravity only with a models cache under an hour old, and only
        # the models tool writes it.
        text = flat(read(SKILL))
        self.assertIn("`models` at the start of the session, and again before dispatching an implementer when your last call was over an hour ago", text)
        self.assertIn("delegate.enabled", text)

    def test_an_agy_implementer_isnt_a_stall_while_its_job_runs(self):
        self.assertIn("agy-implementer shows no commits on the lead's branch until its job ends", flat(read(SKILL)))

    def test_a_session_starts_by_reading_ci(self):
        self.assertIn("ci_status", flat(read(SKILL)))

    def test_independent_tasks_land_as_their_own_pull_requests(self):
        self.assertIn("a pull request per task when the tasks are independent", flat(read(SKILL)))

    def test_the_implementer_keeps_its_branch_and_checks_the_actors(self):
        text = flat(read(ROOT / "agents" / "sp-implementer.md"))
        for needle in ("git checkout", "git switch", "git worktree", "git branch --show-current", "review.actors"):
            self.assertIn(needle, text)


class Delegation(unittest.TestCase):
    def test_the_agy_implementer_exists_with_its_tools_and_fallback(self):
        text = read(ROOT / "agents" / "agy-implementer.md")
        fm = re.match(r"---\n(.*?)\n---\n", text, re.S).group(1)
        self.assertRegex(fm, r"(?m)^name: agy-implementer$")
        self.assertRegex(fm, r"(?m)^model: sonnet$")  # without it the routing hook refuses a call naming no model
        line = next(ln for ln in fm.splitlines() if ln.startswith("tools:"))
        self.assertEqual({x.strip() for x in line.split(":", 1)[1].split(",")}, {
            "Bash", "Read", "Edit", "Write", "Grep", "Glob",
            "mcp__plugin_proofmark_proofmark__delegate_start", "mcp__plugin_proofmark_proofmark__delegate_status",
            "mcp__plugin_proofmark_proofmark__delegate_cancel", "mcp__plugin_proofmark_proofmark__models"})
        body = flat(text.split("---", 2)[2])
        for needle in ("watch_step", "--ff-only", "Implemented-by:", "timeout_minutes=30",
                       'models(role="implement"', "delegate_cancel", "Implemented on Antigravity ("):
            self.assertIn(needle, body)
        # The owner's switches, checked before every job (resumed rounds don't pass the routing hook).
        for needle in ("printenv", "PROOFMARK_AGY_SKIP_PERMISSIONS", "agy_worker", "each resumed round",
                       "skipped (PROOFMARK_AGY_SKIP_PERMISSIONS=1)"):
            self.assertIn(needle, body)
        # watch_step waits up to 540 s; the Bash tool's default 120 s timeout would kill it.
        self.assertIn("`timeout` set to 600000", body)
        # A branch moved under the job is surfaced, not built on.
        self.assertIn("if your branch moved while the job ran, report BLOCKED with both commits; don't build on it",
                      body)
        # When Antigravity can't take it, the agent does the task itself, under sp-implementer's rules.
        self.assertIn("do the task yourself", body)
        for needle in ("git branch --show-current", "review.actors", "a branch name no pull request has used",
                       "never at the top of its section"):
            self.assertIn(needle, body)
        for status in ("DONE_WITH_CONCERNS", "NEEDS_CONTEXT", "BLOCKED"):
            self.assertIn(status, body)
        # Every MCP tool it names exists on the server.
        have = main_tools()
        for tool in re.findall(r"mcp__plugin_proofmark_proofmark__(\w+)", fm):
            self.assertIn(tool, have)

    def test_the_agy_implementer_keeps_the_job_in_its_worktree_and_checks_its_work(self):
        body = flat(read(ROOT / "agents" / "agy-implementer.md").split("---", 2)[2])
        # agy runs unconfined: the brief points it at the job's worktree, not the lead's checkout.
        self.assertIn("Replace its `Work from:` line with", body)
        self.assertIn("Work only in the WORKTREE named below; paths under", body)
        self.assertIn("(or add that sentence when there is none)", body)
        # The wait cap is measured against a recorded clock reading; the agent has no clock of its own.
        self.assertIn("Note `date +%s` when you start the job", body)
        # In a fix round the report is appended, not overwritten.
        self.assertIn("in a fix round, append the fix report instead", body)
        # The lead's tree is recorded and compared; a change is surfaced, never built on or cleaned.
        self.assertIn("git status --porcelain", body)
        self.assertIn("never build on it or clean it", body)
        # The job's test evidence is re-run in the lead's checkout, not passed on unchecked.
        self.assertIn("the focused commands from the RAN lines", body)
        self.assertIn("GREEN evidence", body)
        self.assertIn("a RAN line is `not run` or your re-run fails", body)
        # Its commits' trailers are counted before the merge.
        self.assertIn("Implemented-by: antigravity/", body)
        self.assertIn("shortfall", body)

    def test_the_agy_implementer_handles_every_outcome(self):
        body = flat(read(ROOT / "agents" / "agy-implementer.md").split("---", 2)[2])
        self.assertIn("No job started", body)
        self.assertIn("A job was started", body)
        self.assertIn("`blocked` without NEEDS", body)
        self.assertIn("35 minutes", body)  # the watch loop's cap: the 30-minute timeout plus 5
        # delegate_status's own remove/next commands use `git branch -D`.
        self.assertIn("ignore the `remove` and `next` commands", body)
        # Fix rounds append to the report, and the fix job knows the task.
        self.assertIn("append a fix report", body)
        self.assertIn("the original task", body)

    def test_a_change_jobs_footer_gives_the_report_it_is_checked_against(self):
        # delegate_status checks a change job's REPORT with verify_report; the brief no longer comes from the removed
        # lean-brief.md, so the footer agy gets must give the shape itself.
        from proofmark_mcp import delegate as d
        for line in ("STATUS:", "HEAD:", "RAN:", "REVERT PROOF:", "TEST FIRST:", "SELF-CHECK:", "DEVIATIONS:",
                     "NOTICED, NOT FIXED:", "NEEDS:"):
            self.assertIn(line, d.FOOTER)


class Readme(unittest.TestCase):
    def test_readme_compares_weighted_not_fresh(self):
        readme = read(ROOT / "README.md")
        self.assertNotIn("It's the cost that matters", flat(readme))
        row = readme.split("| `metrics_report` |", 1)[1].split("\n", 1)[0].lower()
        self.assertIn("weighted cost", row)


if __name__ == "__main__":
    unittest.main()
