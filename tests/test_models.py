"""Tests for the models tool: models.json's role table, reading `agy models` and `agy usage`, and picking a model for a
role. A fake agy (a Python script) answers; the real one and ~/.cache are never used.
Run: `python -m unittest tests/test_models.py` with the project's dependencies installed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import delegate as d  # noqa: E402
from proofmark_mcp import models as m  # noqa: E402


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


def project(path, toml, trusted=True):
    """A git repository at path whose .proofmark.toml says toml, trusted by the user unless trusted is false."""
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True, capture_output=True)
    (path / ".proofmark.toml").write_text(toml, encoding="utf-8", newline="\n")
    if trusted:
        rc.trust(path)
    rc.clear_cache()
    return path

# What the real agy printed on 2026-12-05, shortened.
MODELS_OUT = """Fetching available models...
gemini-4-neon-high\tGemini 4 Neon (High)
gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)
gemini-4-carbon-high\tGemini 4 Carbon (High)
gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)
gemini-pro-orchestrator\tOrchestrator (Carbon)
claude-opus-5-5-high\tClaude Opus 5.5 (High)
claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)
"""
USAGE_OUT = """Gemini Models\tWeekly Limit Remaining\t96%\t2026-12-11T05:20:03Z
Gemini Models\tFive Hour Limit Remaining\t99%\t2026-12-05T06:37:26Z
Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z
Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z
"""

FAKE_AGY = r'''"""A fake agy for `models` and `usage`: prints $FAKE_<ARG>, counts its calls, exits $FAKE_EXIT."""
import os, sys
arg = sys.argv[1]
calls = os.environ["FAKE_CALLS"]
with open(calls, "a", encoding="utf-8") as f:
    f.write(arg + "\n")
if os.environ.get("FAKE_HANG"):  # starts a child holding our output, then hangs
    import subprocess, time
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open(os.environ["FAKE_HANG"], "w").write(str(child.pid))
    time.sleep(60)
code = int(os.environ.get("FAKE_EXIT", "0"))
if code:
    print("not signed in", file=sys.stderr)
    sys.exit(code)
sys.stdout.write(open(os.environ["FAKE_" + arg.upper()], encoding="utf-8").read())
'''


class Table(unittest.TestCase):
    def test_every_role_names_known_models(self):
        table = m.load_roles()
        names = [r["role"] for r in table["roles"]]
        self.assertEqual(len(names), len(set(names)))
        for want in ("lead", "closing-check", "closing-verifier", "security-review", "pr-review", "pr-verifier",
                     "second-opinion", "implement", "fix", "search", "design-judge"):
            self.assertIn(want, names)
        for r in table["roles"]:
            for model, effort in r["claude"]:
                self.assertIn(model, m.CLAUDE_ALIASES, r["role"])
                self.assertIn(effort, d.EFFORTS, r["role"])
            for mid in r["antigravity"]:
                self.assertRegex(mid, r"^[\w.:/-]+$", r["role"])
            for key in ("small", "escalate", "ask_first"):
                for model, effort in r.get(key, []):
                    self.assertIn(model, m.CLAUDE_ALIASES, (r["role"], key))
                    self.assertIn(effort, d.EFFORTS, (r["role"], key))
            if "risky" in r:
                self.assertIn(r["risky"], names, r["role"])
            self.assertTrue(r["claude"] or r["antigravity"], r["role"])
            for k in ("what", "why", "antigravity_when"):
                self.assertTrue(r.get(k), (r["role"], k))

    def test_every_claude_choice_states_its_effort(self):
        for r in m.load_roles()["roles"]:
            for key in ("claude", "small", "escalate", "ask_first"):
                for choice in r.get(key, []):
                    self.assertEqual(len(choice), 2, (r["role"], key, choice))

    def test_the_pr_verifier_tries_sonnet_and_escalates_to_opus(self):
        r = next(r for r in m.load_roles()["roles"] if r["role"] == "pr-verifier")
        self.assertEqual(r["claude"], [["sonnet", "high"], ["opus", "high"]])
        self.assertEqual(r["escalate"][0][0], "opus")
        self.assertEqual(r["antigravity"], [])

    def test_the_second_opinion_is_another_family(self):
        r = next(r for r in m.load_roles()["roles"] if r["role"] == "second-opinion")
        self.assertEqual(r["claude"], [])
        self.assertTrue(r["antigravity"])
        self.assertFalse([x for x in r["antigravity"] if m.group_of(x) == m.CLAUDE_GROUP])

    def test_the_second_opinion_starts_with_neon(self):
        # Carbon took 33 minutes and ~96% of a five-hour Gemini quota on one whole-branch package; Neon at medium
        # found two real Important issues in 6 minutes (Sanguity batch 2, 2026-12-06).
        r = next(r for r in m.load_roles()["roles"] if r["role"] == "second-opinion")
        self.assertEqual(r["antigravity"][0], "gemini-4-neon-medium")
        self.assertIn("gemini-4-hydrogen-high", r["antigravity"])


class Parsing(unittest.TestCase):
    def test_models_lines_are_read_and_the_header_skipped(self):
        ids = [x["id"] for x in m.parse_models(MODELS_OUT)]
        self.assertEqual(ids[0], "gemini-4-neon-high")
        self.assertIn("claude-opus-5-5-high", ids)
        self.assertNotIn("Fetching", " ".join(ids))
        self.assertEqual(m.parse_models("Fetching available models...\n"), [])

    def test_usage_lines_are_read(self):
        u = m.parse_usage(USAGE_OUT)
        self.assertEqual(len(u), 4)
        self.assertEqual(u[0], {"group": "Gemini Models", "window": "weekly", "left_percent": 96.0,
                                "resets": "2026-12-11T05:20:03Z"})
        self.assertEqual(u[1]["window"], "five_hour")
        self.assertIsNone(u[2]["resets"])  # 1970: the window hasn't started

    def test_groups(self):
        self.assertEqual(m.group_of("claude-opus-5-5-high"), m.CLAUDE_GROUP)
        self.assertEqual(m.group_of("gemini-4-carbon-high"), m.GEMINI_GROUP)


class Picking(unittest.TestCase):
    AG = {"available": True, "models": m.parse_models(MODELS_OUT), "usage": m.parse_usage(USAGE_OUT)}

    def entry(self, name):
        return next(r for r in m.load_roles()["roles"] if r["role"] == name)

    def test_the_first_allowed_claude_model_is_picked(self):
        p = m.pick(self.entry("closing-verifier"), ["fable", "opus", "sonnet", "haiku"], self.AG)
        self.assertEqual(p["claude"], {"model": "opus", "effort": "high"})
        p = m.pick(self.entry("closing-verifier"), ["sonnet", "haiku"], self.AG)
        self.assertEqual(p["claude"], {"model": "sonnet", "effort": "high"})
        self.assertIn("claude opus: not in PROOFMARK_CLAUDE_MODELS", p["passed_over"])

    def test_model_effort_and_agent_options_follow_the_claude_pick(self):
        p = m.pick(self.entry("pr-verifier"), ["opus", "sonnet"], self.AG)
        self.assertEqual((p["model"], p["effort"]), ("sonnet", "high"))
        self.assertEqual(p["agent_options"], {"model": "sonnet", "effort": "high"})
        p = m.pick(self.entry("pr-verifier"), ["opus", "sonnet"], self.AG, escalate=1)
        self.assertEqual(p["agent_options"], {"model": "opus", "effort": "high"})
        p = m.pick(self.entry("second-opinion"), ["opus"], self.AG)  # Antigravity only: nothing to pass an agent
        self.assertIsNone(p["model"])
        self.assertIsNone(p["agent_options"])

    def test_fable_is_offered_never_picked(self):
        for r in m.load_roles()["roles"]:
            for key in ("claude", "small", "escalate"):
                self.assertNotIn("fable", [x[0] for x in r.get(key, [])], (r["role"], key))
        p = m.pick(self.entry("closing-check"), list(m.CLAUDE_ALIASES), self.AG)
        self.assertEqual(p["claude"], {"model": "opus", "effort": "high"})
        self.assertEqual(p["ask_first"]["model"], "fable")
        self.assertIn("owner approves", p["ask_first"]["note"])
        p = m.pick(self.entry("closing-check"), ["opus", "sonnet"], self.AG)
        self.assertNotIn("ask_first", p)  # left out by PROOFMARK_CLAUDE_MODELS: not offered either
        self.assertNotIn("ask_first", m.pick(self.entry("pr-review"), list(m.CLAUDE_ALIASES), self.AG))

    def test_ask_first_follows_the_project(self):
        every = list(m.CLAUDE_ALIASES)
        # A project that holds nothing back: the role's ask_first model tops its ladder, and is never just offered.
        p = m.pick(self.entry("closing-check"), every, self.AG, ask_first=[])
        self.assertEqual(p["claude"], {"model": "opus", "effort": "high"})
        self.assertNotIn("ask_first", p)
        p = m.pick(self.entry("closing-check"), every, self.AG, escalate=9, ask_first=[])
        self.assertEqual(p["claude"], {"model": "fable", "effort": "high"})
        self.assertIn("escalation step 3 of 3", p["notes"])
        p = m.pick(self.entry("security-review"), every, self.AG, escalate=1, ask_first=[])  # no ladder of its own
        self.assertEqual(p["claude"], {"model": "fable", "effort": "high"})
        # A project that also holds opus back: never picked, passed over, and offered after the role's own offer.
        p = m.pick(self.entry("closing-verifier"), every, self.AG, ask_first=["fable", "opus"])
        self.assertEqual(p["claude"], {"model": "sonnet", "effort": "high"})
        self.assertIn("claude opus: the project asks first (models.ask_first)", p["passed_over"])
        self.assertEqual(p["ask_first"]["model"], "opus")
        p = m.pick(self.entry("closing-check"), every, self.AG, ask_first=["fable", "opus"])
        self.assertIsNone(p["claude"])
        self.assertEqual(p["ask_first"]["model"], "fable")

    def test_a_small_change_uses_the_small_list(self):
        p = m.pick(self.entry("pr-review"), ["opus", "sonnet"], self.AG, size="small")
        self.assertEqual(p["claude"], {"model": "opus", "effort": "medium"})
        p = m.pick(self.entry("implement"), ["opus", "sonnet"], self.AG, size="small")
        self.assertEqual(p["claude"], {"model": "sonnet", "effort": "medium"})
        p = m.pick(self.entry("closing-check"), ["opus"], self.AG, size="small")  # no small list: unchanged
        self.assertEqual(p["claude"], {"model": "opus", "effort": "high"})
        self.assertNotIn("notes", p)

    def test_escalation_climbs_the_ladder_and_stops_at_the_owner(self):
        p = m.pick(self.entry("pr-review"), ["opus", "sonnet"], self.AG, escalate=1)
        self.assertEqual(p["claude"], {"model": "opus", "effort": "xhigh"})
        self.assertIn("escalation step 1 of 2", p["notes"])
        p = m.pick(self.entry("pr-review"), ["opus", "sonnet"], self.AG, escalate=5)
        self.assertEqual(p["claude"], {"model": "opus", "effort": "max"})
        self.assertTrue(any("ask the owner" in n for n in p["notes"]))
        p = m.pick(self.entry("closing-check"), list(m.CLAUDE_ALIASES), self.AG, escalate=2)
        self.assertEqual(p["claude"]["model"], "opus")  # never Fable, however high
        self.assertTrue(any("ask_first" in n for n in p["notes"]))
        p = m.pick(self.entry("fix"), ["sonnet", "haiku"], self.AG, escalate=1)  # opus left out: falls back
        self.assertEqual(p["claude"], {"model": "sonnet", "effort": "medium"})
        p = m.pick(self.entry("search"), ["haiku"], self.AG, escalate=1)
        self.assertTrue(any("no escalation ladder" in n for n in p["notes"]))

    def test_short_prefers_antigravity_for_short_roles_only(self):
        p = m.pick(self.entry("fix"), ["opus", "sonnet"], self.AG, short=True)
        self.assertEqual(p["prefer"], "antigravity")
        self.assertEqual(p["antigravity"]["model"], "claude-sonnet-5-5-high")
        self.assertNotIn("prefer", m.pick(self.entry("pr-review"), ["opus"], self.AG, short=True))
        claude_spent = [dict(u, left_percent=10.0) if u["group"] == m.CLAUDE_GROUP else u for u in self.AG["usage"]]
        p = m.pick(self.entry("implement"), ["opus"], {**self.AG, "usage": claude_spent}, short=True)
        self.assertEqual((p["prefer"], p["antigravity"]["model"]), ("antigravity", "gemini-4-neon-high"))
        p = m.pick(self.entry("implement"), ["opus"], {"available": False, "reason": "no agy"}, short=True)
        self.assertNotIn("prefer", p)
        self.assertTrue(any("no Antigravity model is free" in n for n in p["notes"]))
        for v, want in (("1", True), ("yes", True), ("", False), ("0", False), ("false", False)):
            with mock.patch.dict(os.environ, {"PROOFMARK_CLAUDE_SHORT": v}):
                self.assertEqual(m.claude_short(), want, v)

    def test_implement_and_fix_prefer_claude_through_antigravity(self):
        for role, want in (("implement", "claude-opus-5-5-high"), ("fix", "claude-sonnet-5-5-high")):
            p = m.pick(self.entry(role), ["opus", "sonnet"], self.AG)
            self.assertEqual((p["prefer"], p["antigravity"]["model"]), ("antigravity", want), role)
            self.assertTrue(any("Google's quota" in n for n in p["notes"]), role)
            self.assertIsNotNone(p["claude"], role)  # the fallback for further slices or a busy delegate
        # Claude's group spent: a Gemini model is picked, but not preferred without PROOFMARK_CLAUDE_SHORT.
        claude_spent = [dict(u, left_percent=10.0) if u["group"] == m.CLAUDE_GROUP else u for u in self.AG["usage"]]
        p = m.pick(self.entry("implement"), ["opus"], {**self.AG, "usage": claude_spent})
        self.assertEqual(p["antigravity"]["model"], "gemini-4-neon-high")
        self.assertNotIn("prefer", p)
        self.assertNotIn("prefer", m.pick(self.entry("implement"), ["opus"], {"available": False, "reason": "x"}))
        for role in ("pr-review", "closing-check", "second-opinion", "design-judge", "pr-verifier"):
            self.assertNotIn("prefer", m.pick(self.entry(role), ["opus"], self.AG), role)
        # An escalated job takes the stronger Claude pick, never the Antigravity model it started on.
        for role in ("implement", "fix"):
            for esc in (1, 2):
                p = m.pick(self.entry(role), ["opus", "sonnet", "haiku"], self.AG, escalate=esc)
                self.assertNotIn("prefer", p, (role, esc))
                self.assertFalse(any("Google's quota" in n for n in p.get("notes", [])), (role, esc))
        marked = sorted(r["role"] for r in m.load_roles()["roles"] if r.get("prefer_antigravity_claude"))
        self.assertEqual(marked, ["fix", "implement"])

    def test_the_first_listed_antigravity_model_with_quota_is_picked(self):
        p = m.pick(self.entry("second-opinion"), ["opus"], self.AG)
        self.assertEqual(p["antigravity"]["model"], "gemini-4-hydrogen-high")  # this listing has no neon-medium
        self.assertIsNone(p["claude"])

    def test_an_unlisted_model_and_a_spent_group_are_passed_over(self):
        ag = {"available": True, "models": [x for x in self.AG["models"] if x["id"] != "gemini-4-hydrogen-high"],
              "usage": self.AG["usage"]}
        p = m.pick(self.entry("second-opinion"), ["opus"], ag)
        self.assertEqual(p["antigravity"]["model"], "gemini-4-neon-high")
        self.assertIn("antigravity gemini-4-hydrogen-high: `agy models` doesn't list it", p["passed_over"])

        spent = [dict(u, left_percent=5.0) if u["group"] == m.GEMINI_GROUP and u["window"] == "weekly" else u
                 for u in self.AG["usage"]]
        p = m.pick(self.entry("second-opinion"), ["opus"], {**self.AG, "usage": spent})
        self.assertIsNone(p["antigravity"])  # every choice is a Gemini model
        self.assertTrue(any("5% left of its weekly quota, until 2026-12-11" in x for x in p["passed_over"]))
        p = m.pick(self.entry("design-judge"), ["opus"], {**self.AG, "usage": spent})
        self.assertIsNone(p["antigravity"])

        claude_spent = [dict(u, left_percent=10.0) if u["group"] == m.CLAUDE_GROUP else u for u in self.AG["usage"]]
        p = m.pick(self.entry("implement"), ["opus"], {**self.AG, "usage": claude_spent})
        self.assertEqual(p["antigravity"]["model"], "gemini-4-neon-high")  # its group still has quota
        self.assertTrue(any(x.startswith("antigravity claude-opus-5-5-high: Claude and GPT models has 10% left")
                            for x in p["passed_over"]), p["passed_over"])

    def test_a_role_with_no_model_says_what_to_do(self):
        # MCP test round b12: second-opinion with delegation off had every pick null and nothing said what to do.
        p = m.pick(self.entry("second-opinion"), ["opus"], {"available": False, "reason": "no agy"})
        self.assertEqual((p["model"], p["antigravity"], p["agent_options"]), (None, None, None))
        self.assertTrue(any("skip the second opinion and say so in the report" in n for n in p["notes"]), p)
        p = m.pick(self.entry("closing-verifier"), ["haiku"], self.AG)  # no allowed model at all
        self.assertTrue(any("no model" in n for n in p.get("notes", [])), p)
        p = m.pick(self.entry("second-opinion"), ["opus"], self.AG)  # Antigravity picked: nothing to skip
        self.assertFalse(any("skip" in n for n in p.get("notes", [])), p)

    def test_no_antigravity_says_why(self):
        p = m.pick(self.entry("second-opinion"), ["opus"], {"available": False, "reason": "no agy"})
        self.assertIsNone(p["antigravity"])
        self.assertEqual(p["passed_over"], ["antigravity: no agy"])
        p = m.pick(self.entry("search"), ["haiku"], {"available": False, "reason": "no agy"})
        self.assertEqual(p["passed_over"], [])  # it never wanted Antigravity

    def test_claude_models_from_the_environment(self):
        with mock.patch.dict(os.environ, {"PROOFMARK_CLAUDE_MODELS": "Opus, sonnet"}):
            self.assertEqual(m.claude_models(), ["opus", "sonnet"])
        with mock.patch.dict(os.environ, {"PROOFMARK_CLAUDE_MODELS": "opus,gpt"}):
            with self.assertRaises(ToolError):
                m.claude_models()
        with mock.patch.dict(os.environ, {"PROOFMARK_CLAUDE_MODELS": ""}):
            self.assertEqual(m.claude_models(), list(m.CLAUDE_ALIASES))


class Tool(unittest.TestCase):
    """models() end to end against a fake agy."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="models-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        fake = self.tmp / "fake_agy.py"
        fake.write_text(FAKE_AGY, encoding="utf-8", newline="\n")
        (self.tmp / "models.txt").write_text(MODELS_OUT, encoding="utf-8", newline="\n")
        (self.tmp / "usage.txt").write_text(USAGE_OUT, encoding="utf-8", newline="\n")
        self.calls = self.tmp / "calls.txt"
        # Antigravity is asked only for a project that turns delegation on.
        self.repo = project(self.tmp / "repo", "[delegate]\nenabled = true\n")
        env = {"PROOFMARK_DELEGATE_DIR": str(self.tmp / "jobs"), "PROOFMARK_AGY_CLI": str(fake),
               "FAKE_MODELS": str(self.tmp / "models.txt"), "FAKE_USAGE": str(self.tmp / "usage.txt"),
               "FAKE_CALLS": str(self.calls), "FAKE_EXIT": "0", "PROOFMARK_CLAUDE_MODELS": "",
               "PROOFMARK_REPO": str(self.repo)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def asked(self):
        return self.calls.read_text(encoding="utf-8").split() if self.calls.exists() else []

    def test_it_asks_agy_then_uses_the_cache(self):
        r = m.models()
        self.assertTrue(r["antigravity"]["available"])
        self.assertFalse(r["antigravity"]["cached"])
        self.assertIn("gemini-4-carbon-high", r["antigravity"]["models"])
        self.assertEqual(self.asked(), ["models", "usage"])
        self.assertEqual({x["role"] for x in r["roles"]}, {x["role"] for x in m.load_roles()["roles"]})
        self.assertFalse((d.jobs_dir() / d.LOCK).exists())  # the lock was given back

        one = m.models(role="second-opinion")
        self.assertTrue(one["antigravity"]["cached"])
        self.assertEqual(len(one["roles"]), 1)
        # neon-medium isn't in this listing, so the next model in the role's list is taken.
        self.assertEqual(one["roles"][0]["antigravity"]["model"], "gemini-4-hydrogen-high")
        self.assertEqual(self.asked(), ["models", "usage"])  # not asked again

        m.models(refresh=True)
        self.assertEqual(self.asked(), ["models", "usage", "models", "usage"])
        self.assertEqual(m.known_model_ids()[0], "gemini-4-neon-high")

    def test_a_tier_picks_that_claude_model(self):
        for tier, want in (("sonnet", "claude-sonnet-5-5-high"), ("opus", "claude-opus-5-5-high")):
            r = m.models(role="implement", tier=tier)["roles"][0]
            self.assertEqual(r["antigravity"]["model"], want)
        r = m.models(role="implement", tier="haiku")["roles"][0]
        self.assertIsNone(r["antigravity"])
        self.assertTrue(any("haiku" in x for x in r["passed_over"]), r["passed_over"])
        self.assertEqual(m.models(role="implement")["roles"][0]["antigravity"]["model"], "claude-opus-5-5-high")

    def test_the_newest_claude_model_is_picked_when_agy_lists_several(self):
        # agy lists the older model first, and a two-digit version sorts after a one-digit one.
        both = MODELS_OUT + "claude-opus-5-6-high\tClaude Opus 5.6 (High)\nclaude-sonnet-5-6-high\tClaude Sonnet 5.6 (High)\n"
        listed = self.tmp / "models.txt"
        listed.write_text(both, encoding="utf-8")
        r = m.models(role="implement", refresh=True)["roles"][0]
        self.assertEqual(r["antigravity"]["model"], "claude-opus-5-6-high")
        self.assertEqual(m.models(role="fix")["roles"][0]["antigravity"]["model"], "claude-sonnet-5-6-high")
        for tier in ("opus", "sonnet"):
            r = m.models(role="implement", tier=tier)["roles"][0]
            self.assertEqual(r["antigravity"]["model"], f"claude-{tier}-5-6-high")
        listed.write_text(both + "claude-opus-5-10-high\tClaude Opus 5.10 (High)\n", encoding="utf-8")
        r = m.models(role="implement", tier="opus", refresh=True)["roles"][0]
        self.assertEqual(r["antigravity"]["model"], "claude-opus-5-10-high")

    def test_a_tier_leaves_a_gemini_only_role_alone(self):
        plain = {r["role"]: r["antigravity"] for r in m.models()["roles"]}
        tiered = {r["role"]: r["antigravity"] for r in m.models(tier="opus")["roles"]}
        self.assertIsNotNone(plain["second-opinion"])
        self.assertEqual(tiered["second-opinion"], plain["second-opinion"])
        self.assertEqual(m.models(role="second-opinion", tier="opus", risk=True)["roles"][0]["antigravity"],
                         m.models(role="second-opinion", risk=True)["roles"][0]["antigravity"])

    def test_the_machine_names_its_own_second_opinion(self):
        with mock.patch.dict(os.environ, {"PROOFMARK_SECOND_OPINION_MODEL": "gemini-4-hydrogen-high"}):
            one = m.models(role="second-opinion")["roles"][0]
        self.assertEqual(one["antigravity"]["model"], "gemini-4-hydrogen-high")
        self.assertIn("PROOFMARK_SECOND_OPINION_MODEL", " ".join(one.get("notes", [])))
        # A model `agy models` doesn't list is still the owner's pick (agy takes ids it doesn't list), with a note.
        with mock.patch.dict(os.environ, {"PROOFMARK_SECOND_OPINION_MODEL": "gemini-4-neon-medium"}):
            one = m.models(role="second-opinion")["roles"][0]
        self.assertEqual(one["antigravity"]["model"], "gemini-4-neon-medium")
        self.assertIn("doesn't list", " ".join(one.get("notes", [])))
        # Other roles are untouched.
        with mock.patch.dict(os.environ, {"PROOFMARK_SECOND_OPINION_MODEL": "gemini-4-hydrogen-high"}):
            other = m.models(role="fix")["roles"][0]
        self.assertNotEqual((other.get("antigravity") or {}).get("model"), "gemini-4-hydrogen-high")

    def test_an_old_cache_is_refreshed(self):
        m.models()
        c = m.cached()
        d.write_json(m._cache_path(), dict(c, checked=time.time() - m.TTL_SECONDS - 1))
        m.models()
        self.assertEqual(len(self.asked()), 4)

    def test_a_check_older_than_the_last_job_is_asked_again(self):
        # Suggestion box #17: a delegated job spends quota, so the check from before it can't be trusted.
        m.models()
        self.assertEqual(len(self.asked()), 2)
        job = d.jobs_dir() / "20261207-000000-abcdef"
        job.mkdir(parents=True)
        d.write_json(job / "job.json", {"job": job.name})
        os.utime(job / "job.json", (time.time() + 5, time.time() + 5))
        m.models()
        self.assertEqual(len(self.asked()), 4)

    def test_while_a_job_runs_agy_is_not_asked(self):
        m.models()
        d.write_json(m._cache_path(), dict(m.cached(), checked=0))  # stale, so it would ask
        me = d.ident(os.getpid())
        d.write_json(d.jobs_dir() / d.LOCK, {"job": "20260101-000000-abcdef", **me})
        r = m.models()
        self.assertEqual(len(self.asked()), 2)
        self.assertTrue(r["antigravity"]["cached"])
        self.assertIn("busy", r["antigravity"]["note"])
        (d.jobs_dir() / d.LOCK).unlink()

        shutil.rmtree(d.jobs_dir())  # no cache either
        d.jobs_dir().mkdir()
        d.write_json(d.jobs_dir() / d.LOCK, {"job": "20260101-000000-abcdef", **me})
        r = m.models()
        self.assertFalse(r["antigravity"]["available"])
        self.assertIn("not asked", r["antigravity"]["reason"])

    def test_a_failing_agy_is_reported_and_not_cached(self):
        os.environ["FAKE_EXIT"] = "1"
        r = m.models(role="second-opinion")
        self.assertFalse(r["antigravity"]["available"])
        self.assertIn("exited 1", r["antigravity"]["reason"])
        self.assertIn("not signed in", r["antigravity"]["reason"])
        self.assertIsNone(r["roles"][0]["antigravity"])
        self.assertIsNone(m.cached())
        self.assertIsNone(m.known_model_ids())
        self.assertFalse((d.jobs_dir() / d.LOCK).exists())

    def test_an_empty_answer_keeps_the_last_good_check(self):
        m.models()
        (self.tmp / "models.txt").write_text("Fetching available models...\n", encoding="utf-8")
        r = m.models(refresh=True)
        self.assertFalse(r["antigravity"]["available"])
        self.assertIn("signed in", r["antigravity"]["reason"])
        self.assertTrue(m.cached()["available"])  # not overwritten
        self.assertEqual(m.known_model_ids()[0], "gemini-4-neon-high")
        r = m.models()  # the cache is still good and fresh
        self.assertTrue(r["antigravity"]["available"])

    def test_a_bad_cache_is_ignored(self):
        root = d.jobs_dir()
        root.mkdir(parents=True)
        for bad in ({"available": True, "checked": "yesterday", "models": []},
                    {"available": True, "checked": time.time(), "models": ["x"]},
                    {"available": True, "checked": time.time() + 365 * 86400, "models": []},
                    {"available": True, "checked": time.time(), "models": [], "usage": [{"left_percent": "lots"}]}):
            d.write_json(m._cache_path(), bad)
            self.assertIsNone(m.cached(), bad)
            self.assertIsNone(m.known_model_ids())
        r = m.models()  # asks agy instead
        self.assertFalse(r["antigravity"]["cached"])
        self.assertTrue(r["antigravity"]["available"])

    def test_a_hung_agy_is_stopped_with_what_it_started(self):
        pidfile = self.tmp / "child.pid"
        os.environ["FAKE_HANG"] = str(pidfile)
        start = time.time()
        with self.assertRaises(RuntimeError) as e:
            m._run_agy(d.find_agy(), "models", timeout=3)
        self.assertLess(time.time() - start, 20)
        self.assertIn("didn't answer within 3s", str(e.exception))
        child = int(pidfile.read_text())
        for _ in range(50):
            if d._proc_info(child) is None:
                break
            time.sleep(0.1)
        self.assertIsNone(d._proc_info(child), "the hung agy's child is still running")
        del os.environ["FAKE_HANG"]

    def test_the_lock_names_a_models_check_and_goes_stale(self):
        me = d.ident(os.getpid())
        root = d.jobs_dir()
        root.mkdir(parents=True)
        d.write_json(root / d.LOCK, {"job": m.QUERY_JOB, **me, "t": time.time()})
        with self.assertRaises(ToolError) as e:
            d.acquire_lock(root, "20260101-000000-abcdef")
        self.assertIn("the models tool is asking agy", str(e.exception))
        d.write_json(root / d.LOCK, {"job": m.QUERY_JOB, **me, "t": time.time() - 601})
        d.acquire_lock(root, "20260101-000000-abcdef")  # taken over
        d.release_lock(root, "20260101-000000-abcdef")

    def test_no_agy(self):
        with mock.patch.dict(os.environ, {"PROOFMARK_AGY_CLI": ""}), \
                mock.patch.object(d.shutil, "which", return_value=None), \
                mock.patch.object(Path, "home", return_value=self.tmp):
            r = m.models(role="lead")
        self.assertFalse(r["antigravity"]["available"])
        self.assertIn("no agy", r["antigravity"]["reason"])
        self.assertEqual(r["roles"][0]["claude"], {"model": "opus", "effort": "medium"})

    def test_risk_size_and_escalate_through_the_tool(self):
        with mock.patch.dict(os.environ, {"PROOFMARK_AGY_CLI": "", "PROOFMARK_CLAUDE_SHORT": ""}), \
                mock.patch.object(d.shutil, "which", return_value=None), \
                mock.patch.object(Path, "home", return_value=self.tmp):
            r = m.models(role="pr-review", risk=True, size="small")["roles"][0]
            self.assertEqual(r["role"], "pr-review")
            self.assertEqual(r["claude"], {"model": "opus", "effort": "max"})  # security-review's, not small's
            self.assertIn("risk: pr-review takes the security-review model", r["notes"])
            self.assertEqual(r["ask_first"]["model"], "fable")
            r = m.models(role="pr-review", size="small")["roles"][0]
            self.assertEqual(r["claude"], {"model": "opus", "effort": "medium"})
            self.assertEqual(r["agent_options"], {"model": "opus", "effort": "medium"})
            r = m.models(role="pr-verifier")["roles"][0]
            self.assertEqual((r["model"], r["effort"]), ("sonnet", "high"))
            r = m.models(role="fix", risk=True)["roles"][0]  # no risky role: unchanged
            self.assertEqual(r["claude"], {"model": "sonnet", "effort": "medium"})
            r = m.models(role="closing-check", escalate=1)["roles"][0]
            self.assertEqual(r["claude"], {"model": "opus", "effort": "xhigh"})
            for bad in ({"size": "huge"}, {"escalate": -1}, {"escalate": True}):
                with self.assertRaises(ToolError):
                    m.models(role="lead", **bad)

    def test_without_delegation_agy_is_not_asked(self):
        off = project(self.tmp / "off", '[project]\nname = "off"\n')
        for kw in ({"repo": str(off)}, {}):
            env = {} if kw else {"PROOFMARK_REPO": ""}  # no project at all: the defaults, so delegation is off too
            with mock.patch.dict(os.environ, env):
                r = m.models(role="second-opinion", **kw)
            self.assertFalse(r["antigravity"]["available"])
            self.assertIn("delegate.enabled", r["antigravity"]["reason"])
            self.assertIsNone(r["roles"][0]["antigravity"])
            self.assertEqual(r["ask_first"], ["fable"])
        self.assertEqual(self.asked(), [])

    def test_an_untrusted_file_turns_antigravity_off(self):
        """delegate.enabled from a file the user hasn't trusted is ignored: agy isn't asked, and it says how to trust."""
        # Not the setUp project's text: trust is by content, so that one is trusted already.
        mine = project(self.tmp / "mine", '[project]\nname = "mine"\n[delegate]\nenabled = true\n', trusted=False)
        r = m.models(role="second-opinion", repo=str(mine))
        self.assertFalse(r["antigravity"]["available"])
        self.assertIn("isn't trusted", r["antigravity"]["reason"])
        self.assertIn("trust --repo", r["antigravity"]["reason"])
        self.assertIsNone(r["roles"][0]["antigravity"])
        self.assertEqual(self.asked(), [])
        rc.trust(mine)
        r = m.models(role="second-opinion", repo=str(mine))
        self.assertTrue(r["antigravity"]["available"])
        self.assertEqual(self.asked(), ["models", "usage"])
        (mine / ".proofmark.toml").write_text("[delegate]\nenabled = true\ntimeout_minutes = 5\n", encoding="utf-8")
        rc.clear_cache()
        r = m.models(role="second-opinion", repo=str(mine), refresh=True)  # edited: untrusted again
        self.assertFalse(r["antigravity"]["available"])
        self.assertEqual(len(self.asked()), 2)

    def test_the_project_sets_ask_first_and_the_role_table(self):
        free = project(self.tmp / "free", '[models]\nask_first = []\n[delegate]\nenabled = true\n')
        r = m.models(role="closing-check", escalate=3, repo=str(free))
        self.assertEqual(r["roles"][0]["claude"], {"model": "fable", "effort": "high"})  # allowed: it tops the ladder
        self.assertNotIn("ask_first", r["roles"][0])
        self.assertEqual(r["ask_first"], [])
        self.assertTrue(r["antigravity"]["available"])
        self.assertEqual(Path(r["table"]).as_posix(), "skills/gates/models.json")
        rp = project(self.tmp / "own", '[models]\nask_first = []\nfile = "roles.json"\n')
        (rp / "roles.json").write_text(json.dumps({"roles": [
            {"role": "reviewer", "what": "w", "why": "y", "antigravity_when": "never", "antigravity": [],
             "claude": [["fable", "high"], ["sonnet", "high"]]}]}), encoding="utf-8")
        rc.clear_cache()
        r = m.models(repo=str(rp))
        self.assertEqual([x["role"] for x in r["roles"]], ["reviewer"])
        self.assertEqual(Path(r["table"]).resolve(), (rp / "roles.json").resolve())
        self.assertEqual(r["roles"][0]["claude"], {"model": "fable", "effort": "high"})
        held = project(self.tmp / "held", '[models]\nfile = "roles.json"\n')
        shutil.copy(rp / "roles.json", held / "roles.json")
        r = m.models(repo=str(held))
        self.assertEqual(r["roles"][0]["claude"], {"model": "sonnet", "effort": "high"})  # fable held back by default
        self.assertEqual(r["roles"][0]["ask_first"]["model"], "fable")
        # a project table from before pr-verifier existed borrows the bundled entry for it, and says so
        r = m.models(role="pr-verifier", repo=str(rp))
        self.assertEqual(r["roles"][0]["role"], "pr-verifier")
        self.assertEqual(r["roles"][0]["agent_options"], {"model": "sonnet", "effort": "high"})
        self.assertIn("bundled", " ".join(r["roles"][0]["notes"]))
        with self.assertRaises(ToolError):
            m.models(role="tester", repo=str(rp))
        with self.assertRaises(ToolError) as e:
            m.models(repo=str(project(self.tmp / "bad", '[models]\nfile = "missing.json"\n')))
        self.assertIn("missing.json", str(e.exception))

    def test_an_unknown_role_is_refused(self):
        with self.assertRaises(ToolError) as e:
            m.models(role="tester")
        self.assertIn("closing-check", str(e.exception))


if __name__ == "__main__":
    unittest.main()
