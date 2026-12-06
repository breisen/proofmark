"""Tests for the gates skill (skills/gates/SKILL.md): short, names only tools and parameters the server has, covers
both of Superpowers' checkpoints, and keeps the firm rules. And that no plugin agent inherits the session's model.
Run: `python -m unittest tests/test_skill.py` with the project's dependencies installed."""
import asyncio
import inspect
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


class Readme(unittest.TestCase):
    def test_readme_compares_weighted_not_fresh(self):
        readme = read(ROOT / "README.md")
        self.assertNotIn("It's the cost that matters", flat(readme))
        row = readme.split("| `metrics_report` |", 1)[1].split("\n", 1)[0].lower()
        self.assertIn("weighted cost", row)


if __name__ == "__main__":
    unittest.main()
