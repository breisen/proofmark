"""Tests for hooks/route_agent.py, the PreToolUse hook that picks a subagent's model. Each test runs the hook as Claude
Code does: a process with the hook's JSON on stdin, reading its JSON answer from stdout. Run:
`python -m unittest tests/test_routing.py`."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "route_agent.py"
AGY = "proofmark:agy-implementer"


def load_config():
    import importlib.util
    spec = importlib.util.spec_from_file_location("proofmark_config_for_routing",
                                                  ROOT / "skills" / "gates" / "scripts" / "proofmark_config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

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
        self.trust_file = os.path.join(self.tmp, "trusted.json")  # never the owner's store
        self.jobs = os.path.join(self.tmp, "jobs")
        os.makedirs(self.jobs)

    def agy_ready(self):
        """Antigravity can take an implementer task: delegation on in a trusted file, a fresh models cache with
        quota, and the env run_hook passes when `agy` is set."""
        Path(self.repo, ".proofmark.toml").write_text("[delegate]\nenabled = true\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"PROOFMARK_TRUST_FILE": self.trust_file}):
            rc = load_config()
            rc.trust(self.repo)
        Path(self.jobs, "models-cache.json").write_text(json.dumps(
            {"available": True, "models": [{"id": "x"}], "checked": time.time() - 10,
             "usage": [{"group": "Claude and GPT models", "window": "five_hour", "left_percent": 80}]}),
            encoding="utf-8")
        return {"PROOFMARK_AGY_SKIP_PERMISSIONS": "1"}

    def run_hook(self, tool_input, tool_name="Agent", env=None, raw=None, cwd=None):
        payload = raw if raw is not None else json.dumps({
            "session_id": "s1", "hook_event_name": "PreToolUse", "cwd": cwd or self.repo,
            "tool_name": tool_name, "tool_input": tool_input}, ensure_ascii=False)  # raw UTF-8, as Claude Code sends
        e = {k: v for k, v in os.environ.items() if k not in ("PROOFMARK_OFF", "PROOFMARK_AGY_SKIP_PERMISSIONS")}
        e.update({"PROOFMARK_ROUTING_LOG": self.log, "PROOFMARK_TRUST_FILE": self.trust_file,
                  "PROOFMARK_DELEGATE_DIR": self.jobs, **(env or {})})
        r = subprocess.run([sys.executable, str(HOOK)], input=payload.encode("utf-8"), capture_output=True, env=e,
                           timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.decode("utf-8")
        if not out.strip():
            return None
        hso = json.loads(out)["hookSpecificOutput"]
        # The hook never rewrites a call (auto mode refuses a call a hook changed after review): it refuses it, naming
        # the fields to resend. What the caller would resend is the call with those fields set.
        self.assertNotIn("updatedInput", hso)
        self.assertEqual(hso["permissionDecision"], "deny")
        fields = json.loads(hso["permissionDecisionReason"].rsplit("\n", 1)[-1])
        return {**(tool_input or {}), **fields}

    def logged(self):
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def test_a_missing_model_is_filled_by_the_stage_default(self):
        self.assertEqual(self.run_hook(SP_IMPLEMENT)["model"], "sonnet")
        self.assertEqual(self.run_hook(SP_CODE_REVIEW)["model"], "opus")

    def test_a_call_is_refused_with_what_to_resend_never_rewritten(self):
        # Auto mode reviews a call before hooks run, so a rewritten input is refused as changed after review; a
        # refusal naming the fields costs the same one round trip and the resend passes unchanged.
        call = dict(SP_IMPLEMENT, run_in_background=True, isolation="worktree")
        out = self.run_hook(call)
        self.assertEqual((out["subagent_type"], out["model"]), ("proofmark:sp-implementer", "sonnet"))
        self.assertIsNone(self.run_hook(out))  # the resend goes ahead as it is
        self.assertEqual(self.logged()[-1]["action"], "kept")
        self.assertEqual(self.logged()[-1]["stage"], "sp-implement")

    def test_the_machine_can_lower_the_task_review_floor(self):
        # Suggestion box #64: the owner's lighter reviews (Sonnet task reviews) without editing the plugin.
        env = {"PROOFMARK_REVIEW_FLOOR": "sonnet"}
        self.assertIsNone(self.run_hook(dict(SP_REVIEW, subagent_type="proofmark:sp-reviewer", model="sonnet"), env=env))
        self.assertEqual(self.run_hook(dict(SP_REVIEW, model="haiku"), env=env)["model"], "sonnet")  # still a floor
        self.assertEqual(self.run_hook(SP_REVIEW, env=env)["model"], "sonnet")  # and the default
        # Not the final review, and a risk path still takes Opus.
        self.assertEqual(self.run_hook(dict(SP_CODE_REVIEW, model="sonnet"), env=env)["model"], "opus")
        Path(self.repo, ".proofmark.toml").write_text(
            "[[review.risks]]\nname = \"front end\"\npaths = '^www/js/'\n", encoding="utf-8")
        risky = dict(SP_REVIEW, prompt="Review the change to www/js/app.js", model="sonnet")
        self.assertEqual(self.run_hook(risky, env=env)["model"], "opus")
        # A value that isn't a model is ignored: the table's floor stands.
        self.assertEqual(self.run_hook(dict(SP_REVIEW, model="sonnet"), env={"PROOFMARK_REVIEW_FLOOR": "gpt"})["model"],
                         "opus")
        self.assertEqual(self.run_hook(dict(SP_REVIEW, model="haiku"), env={"PROOFMARK_REVIEW_FLOOR": "fable"})["model"],
                         "opus")  # never Fable, and never raised by this setting

    def test_a_lean_agent_without_a_model_runs_on_its_own(self):
        # Review: the skill says to pass the lean type; its frontmatter model already meets the stage, so no refusal.
        self.assertIsNone(self.run_hook(dict(SP_IMPLEMENT, subagent_type="proofmark:sp-implementer")))
        for call in (SP_REVIEW, SP_RE_REVIEW, SP_CODE_REVIEW):
            self.assertIsNone(self.run_hook(dict(call, subagent_type="proofmark:sp-reviewer")), call["description"])
            self.assertIsNone(self.run_hook(dict(call, subagent_type="proofmark:sp-reviewer", model="")))

    def test_a_lean_agent_call_is_still_routed(self):
        # The lead passes the lean agent from the start; its model still meets the stage's floor.
        typed = dict(SP_REVIEW, subagent_type="proofmark:sp-reviewer", model="sonnet")
        self.assertEqual(self.run_hook(typed)["model"], "opus")
        self.assertIsNone(self.run_hook(dict(typed, model="opus")))
        # A lean agent's type on a call that is no stage of its own is left alone.
        self.assertIsNone(self.run_hook({"subagent_type": "proofmark:sp-reviewer", "description": "Look", "prompt": "?"}))

    def test_an_explicit_model_is_kept_unless_under_a_floor(self):
        self.assertEqual(self.run_hook(dict(SP_IMPLEMENT, model="haiku"))["model"], "haiku")  # Superpowers' pick stands
        self.assertEqual(self.run_hook(dict(SP_REVIEW, model="sonnet"))["model"], "opus")  # raised to the floor
        self.assertEqual(self.run_hook(dict(SP_REVIEW, model="opus"))["model"], "opus")

    def test_nothing_is_ever_lowered_and_fable_is_never_picked(self):
        self.assertEqual(self.run_hook(dict(SP_IMPLEMENT, model="opus"))["model"], "opus")
        self.assertEqual(self.run_hook(dict(SP_REVIEW, model="fable"))["model"], "fable")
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

    def test_the_prompt_survives_any_locale(self):
        # Claude Code sends UTF-8; on Windows a pipe's locale encoding is cp1252, which would garble the input.
        call = dict(SP_IMPLEMENT, prompt="You are implementing Task 3 — café “quoted”")
        out = self.run_hook(call, env={"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"})
        self.assertEqual(out["model"], "sonnet")

    def test_the_hook_command_never_blocks_a_call(self):
        # Exit 2 from a PreToolUse hook blocks the tool call; a missing script (no CLAUDE_PLUGIN_ROOT, or a plugin
        # folder removed by an update) must let the call go ahead.
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        command = hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        for root in ("", "/nonexistent-plugin-root"):
            env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PLUGIN_ROOT"}
            if root:
                env["CLAUDE_PLUGIN_ROOT"] = root
            r = subprocess.run(["sh", "-c", command], input="{}", capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual((r.returncode, r.stdout), (0, ""), (root, r.stderr))

    def test_a_review_whose_diff_file_touches_a_risk_path(self):
        # Superpowers' reviewers get the changes in a diff file the prompt names, not as paths in the prompt.
        Path(self.repo, ".proofmark.toml").write_text(
            "[[review.risks]]\nname = \"front end\"\npaths = '^www/js/'\n", encoding="utf-8")
        diff = Path(self.tmp, "task-3.diff")
        diff.write_text("diff --git a/www/js/app.js b/www/js/app.js\n--- a/www/js/app.js\n+++ b/www/js/app.js\n"
                        "@@ -1 +1 @@\n-a\n+b\n", encoding="utf-8")
        out = self.run_hook(dict(SP_RE_REVIEW, prompt=f"Verify each finding. The fix diff is in {diff}."))
        self.assertEqual(out["model"], "opus")
        # Absolute, ./ and backslash forms of a path in the repository count as the same path.
        for form in (f"{self.repo}/www/js/app.js", "./www/js/app.js", "www\\js\\app.js"):
            out = self.run_hook(dict(SP_RE_REVIEW, prompt=f"Verify the fix to {form}."))
            self.assertEqual(out["model"], "opus", form)

    def test_a_description_match_beats_another_stages_prompt_match(self):
        call = {"subagent_type": "general-purpose", "description": "Review Task 3 (spec + quality)",
                "prompt": "Quoting the implementer: You are implementing Task 3", "model": "haiku"}
        self.assertEqual(self.run_hook(call)["model"], "opus")

    def test_an_unknown_model_value_still_meets_the_floor(self):
        self.assertEqual(self.run_hook(dict(SP_REVIEW, model="inherit"))["model"], "opus")
        self.assertEqual(self.run_hook(dict(SP_IMPLEMENT, model="inherit"))["model"], "inherit")  # no floor: as it is

    def test_superpowers_stages_run_as_lean_agents(self):
        # A general-purpose agent starts with every tool's definition (about 58k tokens in a Sanguity session); the
        # lean agents start with a short tool list, and Superpowers' prompt reaches them unchanged.
        self.assertEqual(self.run_hook(SP_IMPLEMENT)["subagent_type"], "proofmark:sp-implementer")
        for call in (SP_REVIEW, SP_RE_REVIEW, SP_CODE_REVIEW):
            self.assertEqual(self.run_hook(call)["subagent_type"], "proofmark:sp-reviewer", call["description"])
        out = self.run_hook({k: v for k, v in SP_IMPLEMENT.items() if k != "subagent_type"})  # type left out
        self.assertEqual(out["subagent_type"], "proofmark:sp-implementer")
        self.assertEqual(out["prompt"], SP_IMPLEMENT["prompt"])
        out = self.run_hook({k: v for k, v in SP_REVIEW.items() if k != "subagent_type"})  # a review's too
        self.assertEqual(out["subagent_type"], "proofmark:sp-reviewer")
        # A model Superpowers named is kept while the type changes.
        out = self.run_hook(dict(SP_IMPLEMENT, model="haiku"))
        self.assertEqual((out["subagent_type"], out["model"]), ("proofmark:sp-implementer", "haiku"))
        self.assertEqual(self.logged()[-1]["agent_out"], "proofmark:sp-implementer")

    def test_lean_agents_can_be_turned_off_alone(self):
        out = self.run_hook(SP_IMPLEMENT, env={"PROOFMARK_OFF": "lean_agents"})
        self.assertEqual(out["subagent_type"], "general-purpose")
        self.assertEqual(out["model"], "sonnet")  # routing itself still on
        self.assertIsNone(self.run_hook(dict(SP_IMPLEMENT, model="sonnet"), env={"PROOFMARK_OFF": "lean_agents"}))

    def test_other_general_purpose_calls_keep_their_type(self):
        call = {"subagent_type": "general-purpose", "description": "Answer a question", "prompt": "What?"}
        self.assertIsNone(self.run_hook(call))

    def test_the_lean_agents_exist_with_short_tool_lists(self):
        def tools(name):
            text = (ROOT / "agents" / f"{name}.md").read_text(encoding="utf-8")
            fm = text.split("---", 2)[1]
            line = next(l for l in fm.splitlines() if l.startswith("tools:"))
            return {t.strip() for t in line.split(":", 1)[1].split(",")}
        self.assertEqual(tools("sp-implementer"), {"Bash", "Read", "Edit", "Write", "Grep", "Glob"})
        self.assertEqual(tools("sp-reviewer"), {"Bash", "Read", "Grep", "Glob"})  # reviewers change nothing
        table = json.loads((ROOT / "hooks" / "routing.json").read_text(encoding="utf-8"))
        for st in table["stages"].values():
            for key in ("agent", "agy_agent"):
                if key in st:
                    self.assertTrue((ROOT / "agents" / f"{st[key].split(':', 1)[1]}.md").exists(), st[key])

    def test_an_implementer_goes_to_antigravity_when_it_can_take_it(self):
        env = self.agy_ready()
        for call in (SP_IMPLEMENT, dict(SP_IMPLEMENT, subagent_type="proofmark:sp-implementer"),
                     {k: v for k, v in SP_IMPLEMENT.items() if k != "subagent_type"}):
            out = self.run_hook(call, env=env)
            self.assertEqual(out["subagent_type"], AGY, call.get("subagent_type"))
            self.assertEqual(out["prompt"], SP_IMPLEMENT["prompt"])
            self.assertEqual(self.logged()[-1]["agy"], "ready")
        # A model it named is kept; the resend goes ahead.
        out = self.run_hook(dict(SP_IMPLEMENT, model="haiku"), env=env)
        self.assertEqual((out["subagent_type"], out["model"]), (AGY, "haiku"))
        self.assertIsNone(self.run_hook(out, env=env))
        self.assertEqual(self.logged()[-1]["agent_out"], None)

    def test_an_implementer_stays_on_claude_when_it_cant(self):
        env = self.agy_ready()
        for why in ({"PROOFMARK_AGY_SKIP_PERMISSIONS": "0"}, {"PROOFMARK_OFF": "agy_worker"},
                    {"PROOFMARK_DELEGATE_DIR": os.path.join(self.tmp, "no-such-dir")}):
            e = {**env, **why}
            out = self.run_hook(SP_IMPLEMENT, env=e)
            self.assertEqual((out["subagent_type"], out["model"]), ("proofmark:sp-implementer", "sonnet"), why)
            self.assertIsNone(self.run_hook(dict(SP_IMPLEMENT, subagent_type="proofmark:sp-implementer"), env=e))
            reason = self.logged()[-1]["agy"]
            self.assertTrue(reason and reason != "ready", why)
        # Without any Antigravity setup at all, exactly as before.
        out = self.run_hook(SP_IMPLEMENT)
        self.assertEqual((out["subagent_type"], out["model"]), ("proofmark:sp-implementer", "sonnet"))

    def test_an_agy_implementer_call_is_always_let_through(self):
        # The agent falls back to Claude by itself, so its type is never refused, ready or not.
        call = dict(SP_IMPLEMENT, subagent_type=AGY, model="sonnet")
        self.assertIsNone(self.run_hook(call))
        self.assertEqual(self.logged()[-1]["stage"], "sp-implement")
        self.assertNotEqual(self.logged()[-1]["agy"], "ready")
        self.assertIsNone(self.run_hook(call, env=self.agy_ready()))
        self.assertEqual(self.logged()[-1]["agy"], "ready")
        # A model below nothing is kept; only a missing one is filled, as for sp-implementer.
        self.assertIsNone(self.run_hook(dict(call, model="haiku")))

    def test_a_ready_agy_implementer_call_naming_no_model_runs_on_its_own(self):
        # Its frontmatter model meets the stage, so the call goes ahead as it is.
        env = self.agy_ready()
        self.assertIsNone(self.run_hook(dict(SP_IMPLEMENT, subagent_type=AGY), env=env))
        self.assertEqual(self.logged()[-1]["agy"], "ready")

    def test_reviews_are_never_sent_to_antigravity(self):
        env = self.agy_ready()
        for call in (SP_REVIEW, SP_RE_REVIEW, SP_CODE_REVIEW):
            self.assertEqual(self.run_hook(call, env=env)["subagent_type"], "proofmark:sp-reviewer", call["description"])
            self.assertNotIn("agy", self.logged()[-1])
        # A review sent as the Antigravity agent is no stage of it: the type is left alone, never re-routed.
        self.assertIsNone(self.run_hook({"subagent_type": AGY, "description": "Look", "prompt": "?"}, env=env))
        self.assertEqual(self.logged()[-1]["stage"], "other")

    def test_a_folder_outside_git_still_routes(self):
        plain = tempfile.mkdtemp(prefix="proofmark-routing-plain-")
        self.assertEqual(self.run_hook(SP_IMPLEMENT, cwd=plain)["model"], "sonnet")


if __name__ == "__main__":
    unittest.main()
