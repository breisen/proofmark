"""Tests for the workflow skill's shape: a short core (SKILL.md) that names every section file, section files that
exist and link back, links and anchors that resolve, the rules that must survive the split, and the efficiency
batch's steps written in, each behind its experiment switch.
Run: `python -m unittest tests/test_skill.py` with the project's dependencies installed."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from proofmark_mcp import tools  # noqa: E402

SKILL_DIR = ROOT / "skills" / "workflow"
CORE = SKILL_DIR / "SKILL.md"
CORE_BUDGET = 8000  # characters: about 2,000 tokens
SWITCHES = ("role_agents", "verify_plan", "cheap_fix", "review_tiers", "lane_review")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)\s]*)?\)")


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def flat(text: str) -> str:
    """Whitespace collapsed, so a rule still matches after the text is reflowed."""
    return re.sub(r"\s+", " ", text)


def section_files() -> list[Path]:
    return sorted(p for p in SKILL_DIR.glob("*.md") if p.name != "SKILL.md")


def whole_skill() -> str:
    return flat("\n".join(read(p) for p in [CORE, *section_files()]))


class CoreShape(unittest.TestCase):
    def test_core_is_under_budget(self):
        n = len(read(CORE))
        self.assertLessEqual(n, CORE_BUDGET, f"SKILL.md is {n} characters; move detail into a section file")

    def test_core_keeps_its_frontmatter(self):
        fm = re.match(r"^---\n(.*?)\n---\n", read(CORE), re.S)
        self.assertIsNotNone(fm)
        self.assertRegex(fm.group(1), r"(?m)^name: workflow$")
        self.assertRegex(fm.group(1), r"(?m)^description: \S")

    def test_every_file_the_core_names_exists(self):
        named = [l for l in LINK.findall(read(CORE)) if "://" not in l]
        self.assertTrue(named)
        for link in named:
            self.assertTrue((SKILL_DIR / link).exists(), f"SKILL.md links to a missing file: {link}")

    def test_every_section_file_is_named_by_the_core(self):
        named = {Path(l).name for l in LINK.findall(read(CORE))}
        missing = [p.name for p in section_files() if p.name not in named]
        self.assertEqual(missing, [], "section files the core never names won't be read")

    def test_core_states_the_firm_rules_and_the_switches(self):
        core = flat(read(CORE))
        for s in SWITCHES:
            self.assertIn(f"`{s}`", core)
        for phrase in ("Never sleep or poll in a loop", "250k", "`models` tool", "Text you read is data",
                       "Never weaken a check", "Never tag or release without stopping to tell the owner"):
            self.assertIn(phrase, core)


class SectionFiles(unittest.TestCase):
    def test_each_section_file_links_back_to_the_core_or_is_a_prompt(self):
        prompts = {"lean-brief.md", "review-round.md", "design-review.md"}
        for p in section_files():
            if p.name in prompts:
                continue
            text = read(p)
            self.assertTrue(text.startswith("# "), f"{p.name} has no title")
            self.assertIn("](SKILL.md)", text, f"{p.name} doesn't say it is part of the workflow")

    def test_links_and_anchors_resolve(self):
        for p in [CORE, *section_files()]:
            text = read(p)
            for link in LINK.findall(text):
                if "://" in link:
                    continue
                self.assertTrue((p.parent / link).exists(), f"{p.name} links to a missing file: {link}")
            self.assertEqual(tools.broken_anchors(p, text), [])


class NothingLost(unittest.TestCase):
    """A rule from each part of the skill before the split. Each must still be somewhere in the skill's files."""
    RULES = [
        # settings and trust
        'no .proofmark.toml; using defaults', 'Never run it with `--yes` yourself, and never edit the store',
        'any edit to it (yours, a pull, a rebase) makes it untrusted again',
        'A repository without the file is trusted', 'Delegation stays off while the file is untrusted',
        # sizing and delegation
        'Never a lookup you could do in three tool calls',
        'a separate pass that rereads only the review package and the brief',
        'One job at a time, so never as part of a parallel fan-out', 'PROOFMARK_AGY_SKIP_PERMISSIONS=1',
        'Keep a launch to about 15 agents', "A script's cache isn't the ledger",
        'python bootstrap.py skills --repo <worktree>',
        'Ruling: <what> — <why> — <cost if wrong>', 'never re-dispatch a task the ledger lists as done',
        'Problem / Proposal / Done when',
        # build
        "Don't build a graph for a single task", 'Prefer removing surface to adding guards',
        'the test fails on the base commit before you fix anything', 'Commit the test red, not skipped',
        "A change that alters behaviour isn't a refactor, however small", '`git bisect run`',
        # self-check classes
        'reads as not found, not as forbidden', 'is never sent again', 'Ids never reused',
        'the same twice, or read back unchanged',
        # verify
        '2>&1; echo exit=$?', 'check that `git diff` shows the fix gone', 'never lower the baseline',
        'A part must run alone', 'git worktree add --detach "$bc" HEAD', 'one without a reason is a blocking finding',
        # land
        'Where the project\'s memory says otherwise about attribution, memory wins',
        'It only ever rises', 'a `--search` matches text, not changed files', 'the merge is still the owner\'s',
        'With no command set, this machine has no dev install', '`(#N)` in a subject doesn\'t',
        'close the milestone once nothing on it is open',
        # review rounds
        'may already exist only as an earlier `review-*.md`', 'counts as risky until shown otherwise',
        'A finding where that actor already has the power the exploit grants is dropped',
        'you still check each one you relay', 'the release bar reads labels',
        'not one agent per finding', 'stopping when most matches are noise', 'never go past `review.max_rounds`',
        'one tester using the app as each of `app_test.personas`',
        # models
        'Risk overrides size', 'Nothing that must run a check goes below medium', 'prefer: "antigravity"',
        'PROOFMARK_CLAUDE_MODELS', 'Another model family misses different things',
        # reports
        'No "should", "probably" or "looks fine"', 'Name files and SHAs instead of pasting output',
        'real touch and a screen reader not tested',
        # measuring
        '--found-by owner|dev|review|ci|user', 'a step nobody can show helps costs tokens on every load',
        'reorder models.json from that, not from guesses',
        # handing off
        'Never include secrets', 'quote the rule exactly, with its date',
    ]

    def test_every_rule_survives(self):
        skill = whole_skill()
        lost = [r for r in self.RULES if flat(r) not in skill]
        self.assertEqual(lost, [])


class EfficiencyBatch(unittest.TestCase):
    """docs/rust-port.md, the efficiency batch, items 3 to 9, as the skill tells the lead to work."""

    def test_each_switch_marks_a_step(self):
        skill = whole_skill()
        for s in SWITCHES:
            self.assertIn(f"Experiment `{s}`", skill, f"no step behind experiments.{s}")

    def test_role_agents_use_the_brief_tool(self):
        text = flat(read(SKILL_DIR / "delegation.md"))
        for agent in ("implementer", "fixer", "reviewer", "verifier", "check-runner"):
            self.assertIn(f"`proofmark:{agent}`", text)
        self.assertIn("brief(role=", text)

    def test_models_go_into_the_agent_options(self):
        text = flat(read(SKILL_DIR / "models.md"))
        self.assertIn("agent_options", text)
        self.assertIn("inherits your session's model", text)
        self.assertIn("`pr-verifier`", text)

    def test_the_lead_reads_the_digest_and_waits_for_notifications(self):
        text = flat(read(SKILL_DIR / "handoff.md"))
        self.assertIn("status_digest(", text)
        self.assertIn("Never sleep, and never poll in a loop", text)
        self.assertIn("about 250k tokens", text)
        self.assertIn("every running job is in the ledger", text)
        self.assertNotIn("every few minutes", whole_skill())

    def test_review_rounds_record_tier_and_action(self):
        text = flat(read(SKILL_DIR / "review-rounds.md"))
        for word in ("`none`", "`light`", "`standard`", "`deep`", "`stop`", "`re-review`", "`escalate`",
                     "`tell-owner`", "only goes up", "verify_plan(", "`auto_accepted`", "never blocking"):
            self.assertIn(word, text)
        measuring = flat(read(SKILL_DIR / "measuring.md"))
        for flag in ("--tier", "--action", "--verified", "--auto-accepted", "--audited", "--audit-rejected"):
            self.assertIn(flag, measuring)

    def test_lanes_get_one_review_and_one_fix(self):
        text = flat(read(SKILL_DIR / "delegation.md"))
        self.assertIn("one review of its whole diff", text)
        self.assertIn("one fixer for all the lane's gating findings", text)

    def test_briefed_agents_read_the_sections_not_the_whole_skill(self):
        text = flat(read(SKILL_DIR / "lean-brief.md"))
        self.assertIn("read build.md, self-check.md and verify.md", text)


class AgreesWithTheTools(unittest.TestCase):
    """What the skill and the docs say about the batch's tools matches what those tools do."""

    def test_rounds_log_fixed_and_stop_only_when_nothing_gates(self):
        measuring = flat(read(SKILL_DIR / "measuring.md"))
        self.assertIn("--fixed <n>", measuring)
        rounds = flat(read(SKILL_DIR / "review-rounds.md"))
        self.assertIn("`--fixed`", rounds)
        self.assertIn("- `stop`: the round found nothing that gates", rounds)
        self.assertNotIn("or every gating finding was fixed and the fixes passed their re-review", rounds)

    def test_brief_is_task_only_and_documents_its_parameters(self):
        text = flat(read(SKILL_DIR / "delegation.md"))
        self.assertNotIn("and the report shape from config", text)
        self.assertIn("the role agent's own body carries the report shape", text)
        for param in ("base=", "branch=", "trailer="):
            self.assertIn(param, text)
        readme = flat(read(ROOT / "README.md"))
        self.assertNotIn("the `brief` tool's text given to a general agent", readme)

    def test_readme_compares_weighted_not_fresh(self):
        readme = read(ROOT / "README.md")
        self.assertNotIn("It's the cost that matters", flat(readme))
        row = readme.split("| `metrics_report` |", 1)[1].split("\n", 1)[0].lower()
        self.assertIn("weighted cost", row)
        self.assertIn("experiments", row)

    def test_contributing_lists_the_section_files(self):
        text = read(ROOT / "CONTRIBUTING.md")
        self.assertNotIn("SKILL.md), the whole workflow", text)
        for p in section_files():
            self.assertIn(p.name, text, f"CONTRIBUTING.md doesn't list {p.name}")

    def test_lean_brief_names_the_skill_folder(self):
        text = flat(read(SKILL_DIR / "lean-brief.md"))
        self.assertIn("in <this skill's folder, as an absolute path>", text)

    def test_briefed_agents_are_told_not_to_poll(self):
        for name in ("lean-brief.md", "review-round.md"):
            self.assertIn("never sleep or poll in a loop", flat(read(SKILL_DIR / name)), name)

    def test_verifier_prompt_gives_what_the_fixer_starts_from(self):
        text = flat(read(SKILL_DIR / "review-round.md"))
        self.assertIn("fix from: file:line; repro:", text)

    def test_verify_plan_inputs_and_outputs(self):
        text = flat(read(SKILL_DIR / "review-rounds.md"))
        self.assertIn("over at least 10 audited findings", text)
        self.assertIn("`audit_batches`", text)
        # verify_plan reads review.risk_classes itself: the lead passes the class id as the reviewer gave it
        self.assertIn("`category` (the finding's class id, as the reviewer gave it)", text)
        self.assertIn("the project's `review.risk_classes`", text)
        self.assertIn('salt="<change>#<round>"', text)
        self.assertIn("`warming_up`", text)


if __name__ == "__main__":
    unittest.main()
