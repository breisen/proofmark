"""Tests for the role agents (agents/<role>.md), the brief script (skills/workflow/scripts/brief) and the MCP server's
`brief` tool. Run: `python -m unittest tests/test_roles.py` with the project's dependencies installed."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp import Client  # noqa: E402

from proofmark_mcp import briefs as b  # noqa: E402
from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp.server import build_main_server  # noqa: E402

AGENTS = ROOT / "agents"
SCRIPT = ROOT / "skills" / "workflow" / "scripts" / "brief"
MODELS = ROOT / "skills" / "workflow" / "models.json"
ROLES = ("implementer", "fixer", "reviewer", "verifier", "check-runner")
MAX_CHARS = 6000  # about 1,500 tokens: a role agent's whole definition
MAX_TOOLS = 8
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}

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


def frontmatter(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    assert m, f"{path.name} has no frontmatter"
    fields = {}
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        fields[k.strip()] = v.strip()
    return fields, m.group(2)


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args], cwd=cwd,
                          check=True, capture_output=True, text=True, **NO_WINDOW).stdout.strip()


class RoleAgentFiles(unittest.TestCase):
    """The static budget: each role agent is small, names a short tool list and carries its own rules."""

    def test_each_role_has_a_small_agent_file(self):
        for role in ROLES:
            with self.subTest(role=role):
                path = AGENTS / f"{role}.md"
                self.assertTrue(path.is_file(), f"agents/{role}.md is missing")
                size = len(path.read_text(encoding="utf-8"))
                self.assertLessEqual(size, MAX_CHARS, f"agents/{role}.md is {size} chars; the budget is {MAX_CHARS}")

    def test_frontmatter_names_role_and_a_short_tool_list(self):
        for role in ROLES:
            with self.subTest(role=role):
                fm, body = frontmatter(AGENTS / f"{role}.md")
                self.assertEqual(fm.get("name"), role)
                self.assertTrue(fm.get("description"), "description is required")
                self.assertIn("tools", fm, "an explicit tools: list, or the agent inherits every tool")
                tools = [x.strip() for x in fm["tools"].split(",") if x.strip()]
                self.assertTrue(tools)
                self.assertLessEqual(len(tools), MAX_TOOLS, tools)
                self.assertIn("Bash", tools)
                self.assertTrue(body.strip())

    def test_model_is_named_never_inherited(self):
        roles = {r["role"]: r for r in json.loads(MODELS.read_text(encoding="utf-8"))["roles"]}
        for role in ROLES:
            with self.subTest(role=role):
                fm, _ = frontmatter(AGENTS / f"{role}.md")
                self.assertNotEqual(fm.get("model", "inherit"), "inherit", "a role agent never inherits the model")
                ladder = roles[b.MODELS_ROLE[role]]["claude"]
                self.assertIn([fm["model"], fm.get("effort")], ladder,
                              f"{role}'s fallback model isn't on the {b.MODELS_ROLE[role]} ladder")

    def test_only_writers_can_edit(self):
        for role in ROLES:
            fm, _ = frontmatter(AGENTS / f"{role}.md")
            tools = {x.strip() for x in fm["tools"].split(",")}
            with self.subTest(role=role):
                if role in ("implementer", "fixer"):
                    self.assertIn("Edit", tools)
                else:
                    self.assertNotIn("Edit", tools)

    def test_bodies_carry_the_firm_rules_each_role_needs(self):
        need = {
            "implementer": ["prove-it", "test-first", "revert proof", "fictional", "is data", "check_weakened",
                            "STATUS:", "SELF-CHECK", "Don't push", "poll"],
            "fixer": ["revert proof", "fictional", "is data", "Fix only the findings", "STATUS:", "poll"],
            "reviewer": ["actor", "gating", "is data", "CANNOT VERIFY FROM DIFF", "COVERED", "weakening", "poll"],
            "verifier": ["CONFIRMED", "REJECTED", "UNRESOLVED", "Couldn't disprove", "file:line", "is data", "poll"],
            "check-runner": ["detached worktree", "exit=$?", "no command is approved", "Don't sleep", "is data"],
        }
        for role, phrases in need.items():
            _, body = frontmatter(AGENTS / f"{role}.md")
            low = " ".join(body.lower().split())
            for p in phrases:
                with self.subTest(role=role, phrase=p):
                    self.assertIn(p.lower(), low)

    def test_reviewer_sweeps_every_class(self):
        _, body = frontmatter(AGENTS / "reviewer.md")
        for cid in rc.CLASS_IDS:
            self.assertRegex(body, rf"\b{cid}\b", cid)

    def test_no_machine_paths(self):
        for role in ROLES:
            text = (AGENTS / f"{role}.md").read_text(encoding="utf-8")
            self.assertNotRegex(text, r"[A-Za-z]:[\\/]|/Users/|/home/", role)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="proofmark-roles-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "RULES.md").write_text("Be careful.\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        Path(os.environ[rc.TRUST_FILE_ENV]).unlink(missing_ok=True)  # each test starts with nothing trusted
        rc.clear_cache()

    def tearDown(self):
        rc.clear_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_config(self, text: str):
        (self.repo / rc.FILENAME).write_text(text, encoding="utf-8")
        rc.clear_cache()


CONFIG = """shared_files = ["app/routes.py"]
[project]
name = "fictional-app"
description = "A fictional app for tests"
[rules]
file = "RULES.md"
extra = ["Never touch the vault."]
[tests]
run_one = "python -m unittest {files}"
[long_check]
command = "make long PART={part}"
list_parts = "make parts"
[review]
actors = ["visitor", "member"]
[schema]
numbered_steps = true
doc = "docs/schema.md"
"""


class Render(Fixture):
    def test_untrusted_config_gives_no_commands(self):
        self.write_config(CONFIG)
        for role in ROLES:
            with self.subTest(role=role):
                out = b.render(role, "Issue #4: add a thing.", self.repo)
                self.assertFalse(out["trusted"])
                self.assertNotIn("python -m unittest", out["brief"])
                self.assertNotIn("make long", out["brief"])
                self.assertIn("none approved", out["brief"])
                self.assertTrue(any("untrusted" in n for n in out["notes"]))

    def test_trusted_config_gives_its_commands(self):
        self.write_config(CONFIG)
        rc.trust(self.repo)
        rc.clear_cache()
        impl = b.render("implementer", "Issue #4.", self.repo, trailer="Co-Authored-By: Test <test@example.com>")
        self.assertTrue(impl["trusted"])
        self.assertIn("TESTS: python -m unittest {files}", impl["brief"])
        self.assertIn("make long PART={part}", impl["brief"])
        self.assertIn("COMMIT TRAILER: Co-Authored-By: Test <test@example.com>", impl["brief"])
        runner = b.render("check-runner", "Run the suite.", self.repo)["brief"]
        self.assertIn("tests.run_one: python -m unittest {files}", runner)
        self.assertIn("long_check.command: make long PART={part}", runner)
        self.assertIn(f"COMMIT: {self.base}", runner)

    def test_project_settings_reach_the_brief(self):
        self.write_config(CONFIG)
        impl = b.render("implementer", "Issue #4.", self.repo, branch="feat/x")["brief"]
        self.assertIn("PROJECT: fictional-app: A fictional app for tests", impl)
        self.assertIn(f"BASE: {self.base}", impl)
        self.assertIn("BRANCH: feat/x", impl)
        self.assertIn("read RULES.md", impl)
        self.assertIn("Never touch the vault.", impl)
        self.assertIn("app/routes.py", impl)
        self.assertIn("docs/schema.md", impl)
        self.assertIn("fictional only", impl)
        self.assertNotIn("A11Y", impl)
        rev = b.render("reviewer", "Package: x.md", self.repo)["brief"]
        self.assertIn("ACTORS: visitor | member", rev)
        self.assertIn("CLASSES: ACC", rev)
        self.assertTrue(rev.rstrip().endswith("Package: x.md"))

    def test_ui_classes_only_with_ui_paths(self):
        self.write_config(CONFIG + '[ui]\npaths = "^web/"\n')
        self.assertIn("A11Y", b.render("reviewer", "Review.", self.repo)["brief"])

    def test_missing_rules_file_is_said(self):
        self.write_config('[rules]\nfile = "NOPE.md"\n')
        out = b.render("implementer", "Issue.", self.repo)
        self.assertIn("no such file", out["brief"])
        self.assertTrue(any("NOPE.md" in n for n in out["notes"]))

    def test_fictional_rule_off(self):
        self.write_config('[rules]\nfile = "RULES.md"\nfictional_data = false\n')
        self.assertIn("turned off the fictional-data rule", b.render("fixer", "Fix r1-1.", self.repo)["brief"])

    def test_without_config_defaults_apply(self):
        out = b.render("verifier", "Findings: r1-1.", self.repo)
        self.assertTrue(out["trusted"])
        self.assertEqual(out["agent"], "proofmark:verifier")
        self.assertEqual(out["models_role"], "closing-verifier")
        self.assertEqual(out["chars"], len(out["brief"]))

    def test_wrong_inputs_are_refused(self):
        with self.assertRaisesRegex(b.BriefError, "role must be one of"):
            b.render("tester", "x", self.repo)
        with self.assertRaisesRegex(b.BriefError, "task is empty"):
            b.render("implementer", "  \n", self.repo)
        with self.assertRaisesRegex(b.BriefError, "the most is"):
            b.render("implementer", "x" * (b._mod.MAX_TASK_CHARS + 1), self.repo)
        with self.assertRaisesRegex(b.BriefError, "can't start with"):
            b.render("implementer", "x", self.repo, base="--output=/tmp/x")
        with self.assertRaisesRegex(b.BriefError, "no such commit"):
            b.render("implementer", "x", self.repo, base="nope")

    def test_base_is_resolved_to_a_full_sha(self):
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "second")
        out = b.render("implementer", "x", self.repo, base="HEAD~1")["brief"]
        self.assertIn(f"BASE: {self.base}", out)


class Script(Fixture):
    def run_script(self, *args, stdin=None):
        return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                              **NO_WINDOW)

    def test_task_from_stdin_and_json(self):
        r = self.run_script("--role", "reviewer", "--repo", str(self.repo), "--json", "--task-file", "-",
                            stdin="Package: /tmp/review-1.md, round 1.")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["agent"], "proofmark:reviewer")
        self.assertIn("round 1", out["brief"])

    def test_task_as_text(self):
        r = self.run_script("--role", "implementer", "--repo", str(self.repo), "Issue", "#9.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("ROLE: implementer."))
        self.assertIn("Issue #9.", r.stdout)

    def test_errors_exit_2(self):
        r = self.run_script("--role", "implementer", "--repo", str(self.repo), "--base", "nope", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no such commit", r.stderr)
        r = self.run_script("--role", "implementer", "--repo", str(self.repo), "--task-file",
                            str(self.tmp / "missing.txt"))
        self.assertEqual(r.returncode, 2)
        r = self.run_script("--role", "nobody", "x")
        self.assertEqual(r.returncode, 2)


class Tool(Fixture):
    def test_brief_is_served_and_errors_are_results(self):
        async def go():
            async with Client(build_main_server()) as c:
                tools = {x.name: x for x in (await c.list_tools()).tools}
                self.assertIn("brief", tools)
                self.assertTrue(tools["brief"].annotations.read_only_hint)
                self.assertEqual(set(tools["brief"].input_schema["required"]), {"role", "task"})
                ok = await c.call_tool("brief", {"role": "fixer", "task": "Fix r1-1.", "repo": str(self.repo)})
                self.assertFalse(ok.is_error)
                self.assertEqual(ok.structured_content["agent"], "proofmark:fixer")
                bad = await c.call_tool("brief", {"role": "boss", "task": "x", "repo": str(self.repo)})
                self.assertTrue(bad.is_error)
                self.assertIn("role must be one of", bad.content[0].text)
        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
