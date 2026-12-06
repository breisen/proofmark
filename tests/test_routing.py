"""Tests for hooks/route_agent.py, the PreToolUse hook that picks a subagent's model. Each test runs the hook as Claude
Code does: a process with the hook's JSON on stdin, reading its JSON answer from stdout. Run:
`python -m unittest tests/test_routing.py`."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "route_agent.py"

SP_IMPLEMENT = {"subagent_type": "general-purpose", "description": "Implement Task 3: parse dates",
                "prompt": "You are implementing Task 3: parse dates\n\n## Task Description\n\nRead your task brief first: /tmp/b.md"}
SP_REVIEW = {"subagent_type": "general-purpose", "description": "Review Task 3 (spec + quality)",
             "prompt": "You are reviewing one task's implementation: first whether it matches its requirements"}
SP_RE_REVIEW = {"subagent_type": "general-purpose", "description": "Re-review Task 3 fix round 1",
                "prompt": "Verify each finding was addressed. The fix touched www/js/app.js."}
SP_CODE_REVIEW = {"subagent_type": "general-purpose", "description": "Review code changes",
                  "prompt": "You are a Senior Code Reviewer with expertise in software architecture"}


class RouteAgent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="proofmark-routing-")
        self.log = os.path.join(self.tmp, "routing.jsonl")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        subprocess.run(["git", "init", "-q", self.repo], check=True)

    def run_hook(self, tool_input, tool_name="Agent", env=None, raw=None, cwd=None):
        payload = raw if raw is not None else json.dumps({
            "session_id": "s1", "hook_event_name": "PreToolUse", "cwd": cwd or self.repo,
            "tool_name": tool_name, "tool_input": tool_input})
        e = {k: v for k, v in os.environ.items() if k != "PROOFMARK_OFF"}
        e.update({"PROOFMARK_ROUTING_LOG": self.log, **(env or {})})
        r = subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True, text=True, env=e,
                           timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["updatedInput"] if r.stdout.strip() else None

    def logged(self):
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def test_a_missing_model_is_filled_by_the_stage_default(self):
        self.assertEqual(self.run_hook(SP_IMPLEMENT)["model"], "sonnet")
        self.assertEqual(self.run_hook(SP_CODE_REVIEW)["model"], "opus")

    def test_the_whole_input_is_kept(self):
        # updatedInput replaces the tool's input, so every field must be copied, not only the model.
        call = dict(SP_IMPLEMENT, run_in_background=True, isolation="worktree")
        out = self.run_hook(call)
        self.assertEqual({k: v for k, v in out.items() if k != "model"}, call)

    def test_an_explicit_model_is_kept_unless_under_a_floor(self):
        self.assertIsNone(self.run_hook(dict(SP_IMPLEMENT, model="haiku")))  # Superpowers' own pick stands
        self.assertEqual(self.run_hook(dict(SP_REVIEW, model="sonnet"))["model"], "opus")  # raised to the floor
        self.assertIsNone(self.run_hook(dict(SP_REVIEW, model="opus")))

    def test_nothing_is_ever_lowered_and_fable_is_never_picked(self):
        self.assertIsNone(self.run_hook(dict(SP_IMPLEMENT, model="opus")))
        self.assertIsNone(self.run_hook(dict(SP_REVIEW, model="fable")))
        for call in (SP_IMPLEMENT, SP_REVIEW, SP_RE_REVIEW, SP_CODE_REVIEW):
            out = self.run_hook(call)
            self.assertNotEqual((out or {}).get("model"), "fable")

    def test_a_review_naming_a_risk_path_runs_on_opus(self):
        Path(self.repo, ".proofmark.toml").write_text(
            "[[review.risks]]\nname = \"front end\"\npaths = '^www/js/'\n", encoding="utf-8")
        self.assertEqual(self.run_hook(SP_RE_REVIEW)["model"], "opus")
        self.assertEqual(self.run_hook(dict(SP_RE_REVIEW, model="sonnet"))["model"], "opus")
        entry = self.logged()[-1]
        self.assertEqual(entry["risk"], ["front end"])
        # Without the risk, a re-review takes its cheaper default.
        self.assertEqual(self.run_hook(dict(SP_RE_REVIEW, prompt="Verify each finding."))["model"], "sonnet")

    def test_other_agents_are_left_alone(self):
        for call in ({"subagent_type": "Explore", "description": "Find the parser", "prompt": "Where is it?"},
                     {"subagent_type": "proofmark:reviewer", "description": "Review", "prompt": "Review this"},
                     {"subagent_type": "general-purpose", "description": "Answer a question", "prompt": "What?"}):
            self.assertIsNone(self.run_hook(call), call)
        self.assertIsNone(self.run_hook({"command": "ls"}, tool_name="Bash"))

    def test_every_agent_call_is_logged_with_its_stage(self):
        self.run_hook(SP_IMPLEMENT)
        self.run_hook(dict(SP_REVIEW, model="sonnet"))
        self.run_hook({"subagent_type": "Explore", "description": "Find it", "prompt": "?"})
        got = [(e["stage"], e["model_in"], e["model_out"], e["action"]) for e in self.logged()]
        self.assertEqual(got, [("sp-implement", None, "sonnet", "filled"),
                               ("sp-task-review", "sonnet", "opus", "raised"),
                               ("other", None, None, "kept")])
        self.assertEqual(self.logged()[0]["session_id"], "s1")

    def test_the_off_switch(self):
        self.assertIsNone(self.run_hook(SP_IMPLEMENT, env={"PROOFMARK_OFF": "verify_plan, routing"}))
        self.assertEqual(self.logged()[-1]["action"], "off")
        self.assertEqual(self.run_hook(SP_IMPLEMENT, env={"PROOFMARK_OFF": "verify_plan"})["model"], "sonnet")

    def test_bad_input_changes_nothing(self):
        self.assertIsNone(self.run_hook(None, raw="not json"))
        self.assertIsNone(self.run_hook(None, raw=json.dumps({"tool_name": "Agent", "tool_input": "x"})))
        Path(self.repo, ".proofmark.toml").write_text("this is [not toml", encoding="utf-8")
        self.assertEqual(self.run_hook(SP_IMPLEMENT)["model"], "sonnet")  # a bad settings file only skips the risk check

    def test_a_folder_outside_git_still_routes(self):
        plain = tempfile.mkdtemp(prefix="proofmark-routing-plain-")
        self.assertEqual(self.run_hook(SP_IMPLEMENT, cwd=plain)["model"], "sonnet")


if __name__ == "__main__":
    unittest.main()
