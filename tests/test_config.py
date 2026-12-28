"""Tests for skills/gates/scripts/proofmark_config.py and its shim proofmark_mcp/config.py."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from proofmark_mcp import config as rc  # noqa: E402

SCRIPT = ROOT / "skills" / "gates" / "scripts" / "proofmark_config.py"
TEMPLATE = ROOT / "templates" / "proofmark.toml"
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, **NO_WINDOW)


def uncomment(text):
    """The template with its settings uncommented: a line starting `#` then a character that is neither space nor
    `#` is a setting or a table header; `# ...` is prose."""
    return "\n".join(line[1:] if re.match(r"#[^\s#]", line) else line for line in text.splitlines()) + "\n"


class Base(unittest.TestCase):
    def setUp(self):
        rc.clear_cache()
        self.tmp = Path(tempfile.mkdtemp(prefix="proofmark-config-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "widget"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.store = self.tmp / "trust" / "trusted.json"
        env = mock.patch.dict(os.environ, {**{k: "" for k in rc.ENV_OVERRIDES.values()},
                                           rc.TRUST_FILE_ENV: str(self.store)})
        env.start()
        self.addCleanup(env.stop)

    def write(self, text, repo=None):
        p = (repo or self.repo) / ".proofmark.toml"
        p.write_text(text, encoding="utf-8")
        return p

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = rc._mod.main(list(args))
        return code, out.getvalue(), err.getvalue()


class Defaults(Base):
    def test_no_file_gives_defaults_and_a_note(self):
        cfg = rc.load(self.repo)
        self.assertIsNone(cfg.source)
        self.assertEqual(cfg.problems, [])
        self.assertEqual(cfg.notes, ["no .proofmark.toml; using defaults"])
        self.assertEqual(cfg.root, self.repo)
        self.assertEqual(cfg.get("tests.run_one"), "python -m pytest {files}")
        self.assertEqual(cfg.get("selfcheck.classes"), rc.DEFAULT_CLASSES)
        self.assertNotIn("A11Y", cfg.get("selfcheck.classes"))
        self.assertFalse(cfg.feature("ui"))
        self.assertFalse(cfg.feature("long_check"))
        self.assertTrue(cfg.feature("changelog"))
        d = cfg.as_dict()
        for key in rc.SCHEMA:
            if key in ("project.name", "project.github_repo", "project.default_branch"):
                continue
            self.assertEqual(rc._mod._get(d, key), rc._mod._get(rc.DEFAULTS, key), key)

    def test_schema_and_defaults_cover_the_same_keys(self):
        self.assertEqual(set(rc.SCHEMA), {k for k, _ in rc._mod._flat(rc.DEFAULTS)})
        merged, problems, _ = rc.validate({})
        self.assertEqual(problems, [])
        self.assertEqual(merged, rc.DEFAULTS)

    def test_get_unknown_key_and_table(self):
        cfg = rc.load(self.repo)
        with self.assertRaises(KeyError):
            cfg.get("tests.run_onee")
        self.assertIsNone(cfg.get("nope", None))
        self.assertEqual(cfg.get("git"), {"merge_method": "rebase", "open_prs": "ask", "pr_base": ""})
        # A returned value is a copy.
        cfg.get("docs.map").append("x")
        self.assertEqual(cfg.get("docs.map"), ["README.md", "CONTRIBUTING.md"])

    def test_handoff_dir(self):
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.handoff_dir(), Path(os.path.expanduser("~/.proofmark/handoff/widget")))


FULL = r"""
shared_files = ["src/db.py"]

[project]
name = "widget"
description = "a to-do list for small teams"
github_repo = "acme/widget"
default_branch = "trunk"

[tests]
run_one = "npm test -- {files}"
rules = [{paths = '^src/auth/', tests = ["tests/test_security.py"], why = "routes"}]
line_rules = [{paths = '^src/', lines = 'open\(', tests = ["tests/test_io.py"]}]

[[tests.map]]
source = '^src/(?P<name>\w+)\.ts$'
tests = "tests/{name}.test.ts"

[long_check]
command = "python tests/ui_check.py --part {part}"
list_parts = "python tests/ui_check.py --parts"
parallel = 2

[ui]
paths = '^www/'

[selfcheck.paths]
ACC = '^src/routes/'

[review]
areas = [{name = "api", paths = '^src/api/'}]
max_rounds = 6

[git]
merge_method = "squash"

[github]
tracking_issue = 12

[metrics]
adopted = 2026-11-01
targets = {median_rounds = 2}

[delegate]
enabled = true
"""


class FullFile(Base):
    def test_full_file(self):
        self.write(FULL)
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.problems, [])
        self.assertEqual(cfg.notes, [])
        self.assertEqual(cfg.source, self.repo / ".proofmark.toml")
        self.assertEqual(cfg.get("shared_files"), ["src/db.py"])
        self.assertEqual(cfg.get("project.default_branch"), "trunk")
        self.assertEqual(cfg.get("tests.run_one"), "npm test -- {files}")
        self.assertEqual(cfg.get("tests.rules")[0]["why"], "routes")
        self.assertEqual(cfg.get("tests.line_rules")[0]["why"], "")  # optional field filled in
        self.assertEqual(cfg.get("tests.map"), [{"source": r"^src/(?P<name>\w+)\.ts$", "tests": "tests/{name}.test.ts"}])
        self.assertEqual(cfg.get("long_check.run_pattern"), r"python\s+tests/ui_check\.py")
        self.assertIn("long_check.run_pattern", cfg.derived)
        self.assertEqual(cfg.get("selfcheck.classes"), list(rc.CLASS_IDS))  # A11Y and DESIGN join with ui.paths
        self.assertEqual(cfg.get("selfcheck.paths"), {"ACC": "^src/routes/"})
        self.assertEqual(cfg.get("review.max_rounds"), 6)
        self.assertEqual(cfg.get("metrics.adopted"), "2026-11-01")  # a TOML date becomes text
        self.assertEqual(cfg.get("metrics.targets")["median_rounds"], 2)
        self.assertEqual(cfg.get("metrics.targets")["changes_over_max_rounds"], 0)  # unset targets keep their defaults
        self.assertTrue(cfg.feature("delegate") and cfg.feature("ui") and cfg.feature("long_check"))
        self.assertTrue(cfg.feature("tracking_issue"))
        self.assertEqual(cfg.regex("ui.paths").pattern, "^www/")
        self.assertEqual(cfg.regex("tests.property_paths").pattern, rc.DEFAULTS["tests"]["property_paths"])
        self.assertIn("git.merge_method", cfg.file_keys)

    def test_env_wins_over_file(self):
        self.write('[deploy]\ndev_command = "deploy.sh"\ndev_url = "http://a"\n')
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.get("deploy.dev_command"), "deploy.sh")
        with mock.patch.dict(os.environ, {"PROOFMARK_DEV_DEPLOY": "/opt/dev/deploy"}):
            self.assertEqual(cfg.get("deploy.dev_command"), "/opt/dev/deploy")
            self.assertEqual(cfg.get("deploy")["dev_command"], "/opt/dev/deploy")
            self.assertEqual(cfg.as_dict()["deploy"]["dev_url"], "http://a")
            self.assertEqual(cfg.overridden, {"deploy.dev_command": "PROOFMARK_DEV_DEPLOY"})

    def test_long_check_parallel_comes_from_the_machine(self):
        # How many parts this machine runs at once isn't a project rule: no re-trust to change it.
        self.write('[long_check]\nparallel = 4\n')
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.get("long_check.parallel"), 4)
        with mock.patch.dict(os.environ, {"PROOFMARK_LONG_CHECK_PARALLEL": "7"}):
            self.assertEqual(cfg.get("long_check.parallel"), 7)
            self.assertEqual(cfg.get("long_check")["parallel"], 7)
            self.assertEqual(cfg.overridden, {"long_check.parallel": "PROOFMARK_LONG_CHECK_PARALLEL"})
        for bad in ("0", "many", "-2", "\u00b2", "\u0663"):
            with mock.patch.dict(os.environ, {"PROOFMARK_LONG_CHECK_PARALLEL": bad}):
                self.assertEqual(cfg.get("long_check.parallel"), 4, bad)  # ignored, not an error
                self.assertEqual(cfg.overridden, {}, bad)

    def test_transcripts_env_wins_split_on_pathsep(self):
        self.write('[metrics]\ntranscripts = ["/file/glob*"]\n')
        cfg = rc.load(self.repo)
        self.assertEqual(rc.transcript_globs(cfg), ["/file/glob*"])
        with mock.patch.dict(os.environ, {"PROOFMARK_TRANSCRIPTS": os.pathsep.join(["/a/x*", "/b/y*"])}):
            self.assertEqual(cfg.get("metrics.transcripts"), ["/a/x*", "/b/y*"])
            self.assertEqual(cfg.overridden, {"metrics.transcripts": "PROOFMARK_TRANSCRIPTS"})
            self.assertEqual(cfg.summary()["values"]["metrics"]["transcripts"], ["/a/x*", "/b/y*"])
            self.assertEqual(rc.transcript_globs(cfg), ["/a/x*", "/b/y*"])

    def test_default_transcripts_follow_claude_config_dir(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "cfg")}):
            globs = rc.transcript_globs(rc.load(self.repo))
        self.assertTrue(globs and all(g.startswith(str(self.tmp / "cfg" / "projects")) for g in globs), globs)


class Problems(Base):
    def problems(self, text):
        self.write(text)
        return rc.load(self.repo).problems

    def test_selfcheck_notes_are_text_per_class(self):
        self.assertEqual(self.problems('[selfcheck.notes]\nNET = "Only through src/net.py."\n'), [])
        self.assertEqual(rc.load(self.repo).get("selfcheck.notes"), {"NET": "Only through src/net.py."})
        p = self.problems('[selfcheck.notes]\nNOPE = "x"\nACC = 3\n')
        self.assertEqual(len(p), 2, p)
        self.assertIn("selfcheck.notes.NOPE is not a self-check class id", p[0])
        self.assertIn("selfcheck.notes.ACC should be a string", p[1])
        self.assertIn("should be a table of class id = text", self.problems('[selfcheck]\nnotes = "x"\n')[0])
        self.assertIn("should be a table of class id = regex", self.problems('[selfcheck]\nlines = "x"\n')[0])
        self.assertEqual(rc.load(self.repo).get("selfcheck.notes"), {})

    def test_github_repo_must_be_owner_name(self):
        for bad in ("o/r/milestones?a=$(id)#", "o/r x", "owner", "o/r;id", "-o/r/../x"):
            with self.subTest(bad=bad):
                p = self.problems(f'[project]\ngithub_repo = "{bad}"\n')
                self.assertEqual(len(p), 1, p)
                self.assertIn("project.github_repo should be owner/name", p[0])
                self.assertEqual(rc.load(self.repo).get("project.github_repo"), "")
        self.assertEqual(self.problems('[project]\ngithub_repo = "acme-co/widget_2.js"\n'), [])

    def test_project_name_is_a_plain_name(self):
        for bad in ("..", ".", "a/b", "a\\\\b", "x\\u0007"):
            with self.subTest(bad=bad):
                p = self.problems(f'[project]\nname = "{bad}"\n')
                self.assertEqual(len(p), 1, p)
                self.assertIn("project.name should be a plain name", p[0])
        self.assertEqual(self.problems('[project]\nname = "My widget 2.0"\n'), [])

    def test_handoff_dir_stays_under_home(self):
        outside = "C:/Windows/Temp/x" if os.name == "nt" else "/tmp/x"
        for bad in (outside, "~/../elsewhere", "relative/dir", "~/a/../../b"):
            with self.subTest(bad=bad):
                p = self.problems(f'[handoff]\ndir = "{bad}"\n')
                self.assertEqual(len(p), 1, p)
                self.assertIn("handoff.dir should be a folder under your home directory", p[0])
                self.assertEqual(rc.load(self.repo).get("handoff.dir"), rc.DEFAULTS["handoff"]["dir"])
        self.assertEqual(self.problems('[handoff]\ndir = "~/notes/{project}"\n'), [])

    def test_unknown_key(self):
        p = self.problems('[tests]\nrun_onee = "x {files}"\n')
        self.assertEqual(len(p), 1)
        self.assertIn("unknown key tests.run_onee", p[0])
        self.assertIn("did you mean tests.run_one", p[0])
        self.assertIn("unknown key bogus", self.problems("bogus = 1\n")[0])
        self.assertIn("unknown key nosuch", self.problems("[nosuch]\na = 1\n")[0])

    def test_wrong_type_keeps_the_default(self):
        self.write('[long_check]\nparallel = "4"\n[rules]\nfictional_data = "yes"\n[docs]\nmap = "README.md"\n')
        cfg = rc.load(self.repo)
        self.assertEqual(len(cfg.problems), 3, cfg.problems)
        self.assertTrue(any("long_check.parallel should be an integer" in p for p in cfg.problems))
        self.assertTrue(any("rules.fictional_data should be true or false" in p for p in cfg.problems))
        self.assertTrue(any("docs.map should be a list" in p for p in cfg.problems))
        self.assertEqual(cfg.get("long_check.parallel"), 4)
        self.assertIn("project should be a table", self.problems('project = "x"\n')[0])
        self.assertIn("should be one of rebase, squash, merge", self.problems('[git]\nmerge_method = "ff"\n')[0])
        self.assertIn("at least 1", self.problems("[review]\nmax_rounds = 0\nremove_surface_round = 0\n"
                                                  "tell_owner_round = 0\n")[0])
        self.assertIn("should be a date", self.problems('[metrics]\nadopted = "Dec 5"\n')[0])
        self.assertIn("is missing 'tests'", self.problems("[[tests.rules]]\npaths = 'x'\n")[0])
        self.assertIn("unknown field", self.problems("[[review.areas]]\nname = 'a'\npaths = 'x'\nglob = 'y'\n")[0])
        self.assertIn("not a metrics target", self.problems("[metrics.targets]\nmedian = 2\n")[0])

    def test_bad_regex(self):
        p = self.problems("[tests]\nfiles = '^tests/(['\n")
        self.assertEqual(len(p), 1)
        self.assertIn("tests.files is not a valid regex", p[0])
        self.assertIn("tests.build_failure_pattern is not a valid regex",
                      self.problems("[tests]\nbuild_failure_pattern = '('\n")[0])
        self.assertIn("review.risks[0].paths is not a valid regex",
                      self.problems("[[review.risks]]\nname = 'x'\npaths = '('\n")[0])
        self.assertIn("tests.skip_patterns[1]", self.problems("[tests]\nskip_patterns = ['ok', '*bad']\n")[0])
        self.assertIn("(?P<name>", self.problems("[[tests.map]]\nsource = 'src/'\ntests = 'tests/{name}.py'\n")[0])

    def test_bad_class_id(self):
        p = self.problems('[selfcheck]\nclasses = ["ACC", "AUTH"]\n')
        self.assertEqual(len(p), 1)
        self.assertIn("not a self-check class id: 'AUTH'", p[0])
        self.assertIn("review.risk_classes[0]", self.problems('[review]\nrisk_classes = ["acc"]\n')[0])
        self.assertIn("selfcheck.lines.XSS", self.problems("[selfcheck.lines]\nXSS = 'innerHTML'\n")[0])
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.get("selfcheck.lines"), {})

    def test_cross_key_checks(self):
        self.assertIn("needs {files}", self.problems('[tests]\nrun_one = "pytest"\n')[0])
        self.assertIn("has no {part}", self.problems('[long_check]\ncommand = "x"\nlist_parts = "y"\n')[0])
        self.assertIn("remove_surface_round <= tell_owner_round",
                      self.problems("[review]\ntell_owner_round = 9\n")[0])

    def test_cross_key_problems_keep_the_defaults(self):
        self.write('[tests]\nrun_one = "make test"\n[long_check]\ncommand = "x --part {part}"\n'
                   '[review]\ntell_owner_round = 9\n')
        cfg = rc.load(self.repo)
        self.assertEqual(len(cfg.problems), 3, cfg.problems)
        self.assertEqual(cfg.get("tests.run_one"), rc.DEFAULTS["tests"]["run_one"])
        self.assertEqual(cfg.get("long_check.command"), "")
        self.assertFalse(cfg.feature("long_check"))
        self.assertEqual(cfg.get("review.tell_owner_round"), rc.DEFAULTS["review"]["tell_owner_round"])
        self.assertFalse({"tests.run_one", "long_check.command", "review.tell_owner_round"} & cfg.file_keys)

    def test_timeout_has_an_upper_bound(self):
        self.assertIn("from 1 to 1440", self.problems("[delegate]\ntimeout_minutes = 5000\n")[0])
        self.assertEqual(rc.load(self.repo).get("delegate.timeout_minutes"), 60)
        self.assertEqual(self.problems("[delegate]\ntimeout_minutes = 1440\n"), [])

    def test_patterns_check_weakened_matches_keep_to_ere(self):
        p = self.problems("[tests]\nassert_pattern = '(?i)\\bassert\\b'\n")
        self.assertEqual(len(p), 1)
        self.assertIn("tests.assert_pattern uses (?", p[0])
        self.assertEqual(rc.load(self.repo).get("tests.assert_pattern"), rc.DEFAULTS["tests"]["assert_pattern"])
        self.assertEqual(self.problems("[tests]\nassert_pattern = '\\bassert\\b'\n"), [])  # grep reads \b
        self.assertIn("uses \\b", self.problems("[tests]\nskip_patterns = ['\\bxit']\n")[0])  # awk doesn't
        self.assertIn("uses \\d", self.problems("[ci]\ncommand_pattern = 'run\\d'\n")[0])
        self.assertIn("uses \\s", self.problems("[code]\nbroad_catch_pattern = 'catch\\s'\n")[0])
        self.assertEqual(self.problems("[ci]\ncommand_pattern = 'run\\\\d'\n"), [])  # an escaped backslash
        p = self.problems('[tests]\nskip_patterns = ["", "xfail"]\n')
        self.assertEqual(len(p), 1)
        self.assertIn("tests.skip_patterns[0] is empty", p[0])

    def test_byte_order_mark_is_ignored(self):
        p = self.repo / ".proofmark.toml"
        p.write_bytes(b"\xef\xbb\xbf[git]\nopen_prs = \"auto\"\n")
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.problems, [])
        self.assertEqual(cfg.get("git.open_prs"), "auto")
        self.assertTrue(any("byte-order mark" in n for n in cfg.notes), cfg.notes)

    def test_invalid_toml(self):
        p = self.problems("[tests\n")
        self.assertEqual(len(p), 1)
        self.assertIn("not valid TOML", p[0])
        self.assertEqual(rc.load(self.repo).get("tests.dirs"), ["tests/"])


class Derived(Base):
    def test_name_repo_branch_from_git(self):
        git(self.repo, "remote", "add", "origin", "git@github.com:acme/widget-app.git")
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.get("project.name"), "widget")
        self.assertEqual(cfg.get("project.github_repo"), "acme/widget-app")
        self.assertEqual(cfg.get("project.default_branch"), "trunk")
        self.assertEqual(set(rc._mod.DERIVED_KEYS), cfg.derived & set(rc._mod.DERIVED_KEYS))

    def test_without_remote(self):
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.get("project.github_repo"), "")
        self.assertEqual(cfg.get("project.default_branch"), "main")

    def test_url_forms(self):
        f = rc._mod._github_repo_from_url
        self.assertEqual(f("https://github.com/acme/widget.git"), "acme/widget")
        self.assertEqual(f("https://user@github.com/acme/widget/"), "acme/widget")
        self.assertEqual(f("ssh://git@github.com:22/acme/widget.git"), "acme/widget")
        self.assertEqual(f("git@github.com:acme/widget"), "acme/widget")
        self.assertEqual(f("widget"), "")
        # Only a GitHub origin names a GitHub repository.
        for url in ("git@gitlab.com:acme/widget.git", "https://gitlab.com/group/sub/proj.git",
                    "https://github.example.com/acme/w.git", "C:/repos/upstream/proj", "/srv/git/team/proj.git",
                    "file:///srv/git/team/proj.git", "../upstream/proj"):
            with self.subTest(url=url):
                self.assertEqual(f(url), "")

    def test_derived_values_follow_git_after_a_cache_hit(self):
        first = rc.load(self.repo)
        self.assertEqual((first.get("project.github_repo"), first.get("project.default_branch")), ("", "main"))
        git(self.repo, "remote", "add", "origin", "https://github.com/acme/widget.git")
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        again = rc.load(self.repo)
        self.assertEqual((again.get("project.github_repo"), again.get("project.default_branch")),
                         ("acme/widget", "trunk"))

    def test_file_value_wins(self):
        git(self.repo, "remote", "add", "origin", "https://github.com/acme/widget.git")
        self.write('[project]\nname = "Widget"\ngithub_repo = "acme/other"\n')
        cfg = rc.load(self.repo)
        self.assertEqual((cfg.get("project.name"), cfg.get("project.github_repo")), ("Widget", "acme/other"))
        self.assertNotIn("project.name", cfg.derived)

    def test_worktree_root_and_name(self):
        self.write('[tests]\ndirs = ["spec/"]\n')
        git(self.repo, "add", ".proofmark.toml")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init")
        wt = self.tmp / "widget-feature"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "feature")
        (wt / "src").mkdir()
        self.assertEqual(rc.find_root(wt / "src"), wt)
        cfg = rc.load(wt / "src")
        self.assertEqual(cfg.root, wt)
        self.assertEqual(cfg.source, wt / ".proofmark.toml")
        self.assertEqual(cfg.get("tests.dirs"), ["spec/"])
        self.assertEqual(cfg.get("project.name"), "widget")  # the main worktree's folder, not widget-feature

    def test_find_root_outside_git(self):
        plain = Path(tempfile.mkdtemp(prefix="proofmark-plain-")).resolve()
        self.addCleanup(shutil.rmtree, plain, ignore_errors=True)
        (plain / ".proofmark.toml").write_text("", encoding="utf-8")
        (plain / "a" / "b").mkdir(parents=True)
        if subprocess.run(["git", "rev-parse"], cwd=plain, capture_output=True, **NO_WINDOW).returncode == 0:
            self.skipTest("the temp folder is inside a git repository")
        self.assertEqual(rc.find_root(plain / "a" / "b"), plain)


class Cache(Base):
    def test_cache_hit_and_invalidation_on_mtime(self):
        p = self.write('[git]\nopen_prs = "ask"\n')
        first = rc.load(self.repo)
        self.assertIs(rc.load(self.repo), first)
        self.assertIs(rc.load(self.repo / "."), first)
        p.write_text('[git]\nopen_prs = "auto"\n', encoding="utf-8")
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        second = rc.load(self.repo)
        self.assertIsNot(second, first)
        self.assertEqual(second.get("git.open_prs"), "auto")
        p.unlink()
        third = rc.load(self.repo)
        self.assertIsNone(third.source)
        self.assertEqual(third.get("git.open_prs"), "ask")

    def test_an_edit_with_the_same_mtime_is_seen(self):
        # Two quick writes can share an mtime_ns (ZFS does this), and an edit can keep the size: the cache must
        # still see the new content.
        p = self.write('[git]\nopen_prs = "ask"\n')
        before = os.stat(p).st_mtime_ns
        self.assertEqual(rc.load(self.repo).problems, [])
        p.write_text('[git]\nopen_prs = "aut"\n', encoding="utf-8")  # same size, not an allowed value
        os.utime(p, ns=(before, before))
        self.assertIn("git.open_prs", " ".join(rc.load(self.repo).problems))
        p.write_text('[git]\nopen_prs = "ask"\n', encoding="utf-8")
        os.utime(p, ns=(before, before))
        self.assertEqual(rc.load(self.repo).problems, [])

    def test_a_bom_added_or_removed_is_seen(self):
        # The values don't change, but the note about the byte-order mark must follow the file.
        p = self.write('[git]\nopen_prs = "ask"\n')
        before = os.stat(p).st_mtime_ns
        bom = "a byte-order mark"
        self.assertFalse(any(bom in n for n in rc.load(self.repo).notes))
        p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
        os.utime(p, ns=(before, before))
        self.assertTrue(any(bom in n for n in rc.load(self.repo).notes))
        p.write_bytes(p.read_bytes()[3:])
        os.utime(p, ns=(before, before))
        self.assertFalse(any(bom in n for n in rc.load(self.repo).notes))

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs POSIX modes, not root")  # weakened: chmod 0 blocks no read by root or on Windows; a new test
    def test_a_file_that_becomes_unreadable_gives_defaults(self):
        p = self.write('[git]\nopen_prs = "auto"\n')
        self.assertEqual(rc.load(self.repo).get("git.open_prs"), "auto")
        os.chmod(p, 0)
        self.addCleanup(os.chmod, p, 0o644)
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.get("git.open_prs"), "ask")
        self.assertTrue(any("cannot read" in x for x in cfg.problems), cfg.problems)

    def test_one_module_shared(self):
        self.assertIs(sys.modules["proofmark_config"], rc._mod)
        self.assertEqual(Path(rc._mod.__file__).resolve(), SCRIPT.resolve())


class Cli(Base):
    def test_get(self):
        self.write('[docs]\nmap = ["README.md", "docs/map.md"]\n')
        code, out, _ = self.run_cli("get", "docs.map", "--repo", str(self.repo))
        self.assertEqual((code, out), (0, "README.md\ndocs/map.md\n"))
        code, out, _ = self.run_cli("get", "tests.run_one", "--repo", str(self.repo))
        self.assertEqual(out, "python -m pytest {files}\n")
        code, out, _ = self.run_cli("get", "rules.fictional_data", "--repo", str(self.repo))
        self.assertEqual(out, "true\n")
        code, out, _ = self.run_cli("get", "git", "--repo", str(self.repo))
        self.assertEqual(json.loads(out), {"merge_method": "rebase", "open_prs": "ask", "pr_base": ""})
        code, out, _ = self.run_cli("get", "review.risks", "--repo", str(self.repo))
        self.assertEqual(json.loads(out.splitlines()[0]), rc.DEFAULTS["review"]["risks"][0])
        code, _, err = self.run_cli("get", "tests.nope", "--repo", str(self.repo))
        self.assertEqual(code, 2)
        self.assertIn("no setting tests.nope", err)

    def test_check(self):
        code, out, _ = self.run_cli("check", "--repo", str(self.repo))
        self.assertEqual(code, 0)
        self.assertIn("no .proofmark.toml; using defaults", out)
        self.write("[tests]\nbogus = 1\n")
        code, out, _ = self.run_cli("check", "--repo", str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn("problem: unknown key tests.bogus", out)

    def test_summary_and_show_carry_the_missing_file_notes(self):
        self.write("")
        notes = rc.load(self.repo).summary()["notes"]
        self.assertIn("rules.file CONTRIBUTING.md not found; set [rules] file to where the firm rules are", notes)
        self.assertTrue(any(n.startswith("changelog.file CHANGELOG.md not found") for n in notes), notes)
        code, out, _ = self.run_cli("show", "--repo", str(self.repo))
        self.assertIn("note: rules.file CONTRIBUTING.md not found", out)
        code, out, _ = self.run_cli("show", "--repo", str(self.repo), "--json")
        self.assertEqual(json.loads(out)["notes"], notes)
        (self.repo / "CONTRIBUTING.md").write_text("rules\n", encoding="utf-8")
        (self.repo / "CHANGELOG.md").write_text("log\n", encoding="utf-8")
        self.assertEqual(rc.load(self.repo).summary()["notes"], [])

    def test_check_notes_missing_files_and_refuses_a_missing_folder(self):
        self.write("")
        code, out, _ = self.run_cli("check", "--repo", str(self.repo))
        self.assertEqual(code, 0)
        self.assertIn("note: rules.file CONTRIBUTING.md not found", out)
        self.assertIn("note: changelog.file CHANGELOG.md not found", out)
        (self.repo / "CONTRIBUTING.md").write_text("rules\n", encoding="utf-8")
        self.write('[changelog]\nfile = ""\n')
        code, out, _ = self.run_cli("check", "--repo", str(self.repo))
        self.assertNotIn("not found", out)
        code, out, err = self.run_cli("check", "--repo", str(self.tmp / "nosuch"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no such folder", err)

    def test_show(self):
        self.write('[git]\nmerge_method = "merge"\n')
        code, out, _ = self.run_cli("show", "--repo", str(self.repo))
        self.assertEqual(code, 0)
        self.assertIn('git.merge_method = "merge"  (file)', out)
        self.assertIn('project.name = "widget"  (derived)', out)
        self.assertIn("tests.run_all = ", out)
        code, out, _ = self.run_cli("show", "--repo", str(self.repo), "--json")
        data = json.loads(out)
        self.assertEqual(data["values"]["git"]["merge_method"], "merge")
        self.assertEqual(data["problems"], [])
        self.assertEqual(Path(data["source"]), self.repo / ".proofmark.toml")

    def test_runs_as_a_script(self):
        p = subprocess.run([sys.executable, str(SCRIPT), "get", "git.open_prs", "--repo", str(self.repo)],
                           capture_output=True, text=True, **NO_WINDOW)
        self.assertEqual((p.returncode, p.stdout), (0, "ask\n"), p.stderr)


class Coverage(Base):
    def test_off_by_default_with_the_documented_defaults(self):
        cfg = rc.load(self.repo)
        self.assertFalse(cfg.feature("coverage"))
        self.assertEqual(cfg.get("coverage.baseline_file"), ".proofmark-coverage.json")
        self.assertEqual(cfg.get("coverage.tolerance"), 0.1)
        self.assertIn("coverage.command", rc.COMMAND_KEYS)

    def test_default_pattern_reads_coverage_py_and_jest(self):
        rx = re.compile(rc.load(self.repo).get("coverage.pattern"))
        self.assertEqual(rx.groups, 1)
        cases = {
            "Name    Stmts   Miss  Cover\napp.py     10      1    90%\nTOTAL      120      6    95%\n": "95",
            "TOTAL 120 6 40 3 94.50%\r\n": "94.50",
            "File      | % Stmts | % Branch |\nAll files |   85.5 |    70 |\n": "85.5",
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual([m.group(1) for m in rx.finditer(text)], [want])
        for text in ("TOTAL 3 | x\n", "TOTAL 3 4\n", "app.py 10 1 90%\n", "all files | 80 |\n"):
            with self.subTest(text=text):
                self.assertIsNone(rx.search(text))

    def test_set_and_untrusted(self):
        self.write('[coverage]\ncommand = "make cov"\ntolerance = 0.5\nbaseline_file = "ci/cov.json"\n'
                   "pattern = 'cov: (\\d+)'\n")
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.problems, [])
        self.assertTrue(cfg.feature("coverage"))
        self.assertEqual(cfg.get("coverage.pattern"), r"cov: (\d+)")
        self.assertEqual(cfg.untrusted_commands, {"coverage.command": "make cov"})

    def test_problems_keep_the_defaults(self):
        cases = {
            "pattern = 'no group'": "exactly one group",
            "pattern = '(a)(b)'": "exactly one group",
            "pattern = '('": "not a valid regex",
            "tolerance = -1": "0 or more",
            'tolerance = "a"': "should be a number",
            'baseline_file = ""': "inside the repository",
            'baseline_file = "../cov.json"': "inside the repository",
            'baseline_file = "/tmp/cov.json"': "inside the repository",
            "baseline_file = 'C:\\cov.json'": "inside the repository",
            "command = 3": "should be a string",
        }
        for line, want in cases.items():
            with self.subTest(line=line):
                rc.clear_cache()
                self.write(f"[coverage]\n{line}\n")
                cfg = rc.load(self.repo)
                self.assertEqual(len(cfg.problems), 1, cfg.problems)
                self.assertIn(want, cfg.problems[0])
                for k in ("pattern", "tolerance", "baseline_file", "command"):
                    self.assertEqual(cfg.get(f"coverage.{k}"), rc.DEFAULTS["coverage"][k])


class Trust(Base):
    COMMANDS ='[tests]\nrun_one = "make test FILES={files}"\nrun_all = "make test"\n[app_test]\nstart = "./serve"\n'

    def test_command_keys_are_in_the_schema(self):
        for key in rc.COMMAND_KEYS:
            self.assertIn(key, rc.SCHEMA)

    def test_no_file_is_trusted(self):
        cfg = rc.load(self.repo)
        self.assertTrue(cfg.trusted)
        self.assertTrue(rc.is_trusted(self.repo))
        self.assertIsNone(rc.file_hash(self.repo))
        self.assertEqual(cfg.untrusted_commands, {})
        self.assertEqual(cfg.summary()["trusted"], True)
        self.assertEqual(rc.trust(self.repo)["hash"], None)
        self.assertFalse(self.store.exists())  # nothing recorded

    def test_untrusted_file_lists_its_commands(self):
        self.write(self.COMMANDS)
        cfg = rc.load(self.repo)
        self.assertFalse(cfg.trusted)
        self.assertFalse(rc.is_trusted(self.repo))
        self.assertEqual(cfg.untrusted_commands, {"tests.run_one": "make test FILES={files}",
                                                  "tests.run_all": "make test", "app_test.start": "./serve"})
        s = cfg.summary()
        self.assertFalse(s["trusted"])
        self.assertEqual(s["untrusted_commands"], cfg.untrusted_commands)
        self.assertIn(" trust --repo ", s["trust_command"])
        self.assertIn(str(self.repo), s["trust_command"])

    def test_trusting_records_the_hash_and_an_edit_untrusts(self):
        trusted_mtime = os.stat(self.write(self.COMMANDS)).st_mtime_ns
        got = rc.trust(self.repo)
        h = rc.file_hash(self.repo)
        self.assertEqual(got["hash"], h)
        self.assertEqual(set(got["commands"]), {"tests.run_one", "tests.run_all", "app_test.start"})
        store = json.loads(self.store.read_text(encoding="utf-8"))
        self.assertEqual(store["trusted"][h]["path"], str(self.repo / ".proofmark.toml"))
        self.assertIn("approved", store["trusted"][h])
        cfg = rc.load(self.repo)
        self.assertTrue(cfg.trusted)
        self.assertEqual(cfg.untrusted_commands, {})
        self.assertNotIn("untrusted_commands", cfg.summary())
        # An edit makes it untrusted again, even a small one, and even with the trusted file's mtime.
        p = self.write(self.COMMANDS.replace("./serve", "./serve --evil"))
        os.utime(p, ns=(trusted_mtime, trusted_mtime))
        self.assertFalse(rc.load(self.repo).trusted)
        self.assertFalse(rc.is_trusted(self.repo))
        self.assertEqual(rc.load(self.repo).untrusted_commands["app_test.start"], "./serve --evil")

    def test_trust_refuses_content_that_changed_since_it_was_shown(self):
        self.write(self.COMMANDS)
        shown = rc.file_hash(self.repo)
        self.write(self.COMMANDS + '[deploy]\ndev_command = "deploy-it"\n')
        with self.assertRaises(ValueError):
            rc.trust(self.repo, expected_hash=shown)
        self.assertFalse(rc.is_trusted(self.repo))

    def test_line_endings_and_bom_keep_the_hash(self):
        self.write(self.COMMANDS)
        rc.trust(self.repo)
        p = self.repo / ".proofmark.toml"
        p.write_bytes(b"\xef\xbb\xbf" + self.COMMANDS.replace("\n", "\r\n").encode("utf-8"))
        self.assertTrue(rc.is_trusted(self.repo))

    def test_a_worktree_of_a_trusted_file_is_trusted(self):
        self.write(self.COMMANDS)
        git(self.repo, "add", ".proofmark.toml")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init")
        rc.trust(self.repo)
        wt = self.tmp / "widget-feature"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "feature")
        self.assertTrue(rc.is_trusted(wt))
        self.assertTrue(rc.load(wt).trusted)

    def test_a_broken_store_trusts_nothing(self):
        self.write(self.COMMANDS)
        self.store.parent.mkdir(parents=True)
        self.store.write_text("not json", encoding="utf-8")
        self.assertFalse(rc.is_trusted(self.repo))
        rc.trust(self.repo)  # and trusting rewrites it
        self.assertTrue(rc.is_trusted(self.repo))

    def test_cli_refuses_non_interactively_without_yes(self):
        self.write(self.COMMANDS)
        with mock.patch.object(sys, "stdin", io.StringIO("y\n")):  # not a terminal
            code, out, err = self.run_cli("trust", "--repo", str(self.repo))
        self.assertEqual(code, 2)
        self.assertIn('tests.run_one = "make test FILES={files}"', out)  # shown before refusing
        self.assertIn("--yes", err)
        self.assertFalse(rc.is_trusted(self.repo))
        p = subprocess.run([sys.executable, str(SCRIPT), "trust", "--repo", str(self.repo)], capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, **NO_WINDOW)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertFalse(rc.is_trusted(self.repo))

    def test_cli_trusts_with_yes_and_show_and_check_say_so(self):
        self.write(self.COMMANDS)
        code, out, _ = self.run_cli("check", "--repo", str(self.repo))
        self.assertIn("trust: NOT trusted", out)
        self.assertIn("untrusted app_test.start", out)
        code, out, _ = self.run_cli("show", "--repo", str(self.repo))
        self.assertIn("trust: NOT trusted", out)
        code, out, err = self.run_cli("trust", "--repo", str(self.repo), "--yes")
        self.assertEqual(code, 0, err)
        self.assertIn("app_test.start", out)
        self.assertTrue(rc.is_trusted(self.repo))
        code, out, _ = self.run_cli("check", "--repo", str(self.repo))
        self.assertIn("trust: trusted", out)
        code, out, _ = self.run_cli("show", "--repo", str(self.repo), "--json")
        self.assertTrue(json.loads(out)["trusted"])

    def test_settings_trust_approves_are_shown_beside_the_commands(self):
        self.write('[delegate]\nenabled = true\n[handoff]\ndir = "~/notes"\n')
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.untrusted_commands, {})
        self.assertEqual(cfg.untrusted_settings, {"delegate.enabled": True, "handoff.dir": "~/notes"})
        s = cfg.summary()
        self.assertEqual(s["untrusted_settings"], cfg.untrusted_settings)
        self.assertIn("untrusted_settings", s["trust_note"])
        with mock.patch.object(sys, "stdin", io.StringIO("")):
            code, out, _ = self.run_cli("trust", "--repo", str(self.repo))
        self.assertIn("It sets no commands.", out)
        self.assertIn("Trusting it also approves these settings:", out)
        self.assertIn("delegate.enabled = true (turns on delegating work to agy", out)
        code, out, _ = self.run_cli("check", "--repo", str(self.repo))
        self.assertIn('untrusted handoff.dir = "~/notes" (where agents write their handoff notes)', out)
        rc.trust(self.repo)
        self.assertEqual(rc.load(self.repo).untrusted_settings, {})
        self.assertNotIn("untrusted_settings", rc.load(self.repo).summary())

    def test_cli_asks_at_a_terminal(self):
        self.write(self.COMMANDS)
        tty = mock.patch.object(rc._mod, "_interactive", return_value=True)
        with tty, mock.patch("builtins.input", return_value="n"):
            code, out, _ = self.run_cli("trust", "--repo", str(self.repo))
        self.assertEqual(code, 1)
        self.assertFalse(rc.is_trusted(self.repo))
        with tty, mock.patch("builtins.input", return_value="y"):
            code, out, _ = self.run_cli("trust", "--repo", str(self.repo))
        self.assertEqual(code, 0)
        self.assertTrue(rc.is_trusted(self.repo))


class Template(Base):
    def test_uncommented_template_states_the_defaults(self):
        text = uncomment(TEMPLATE.read_text(encoding="utf-8"))
        data = tomllib.loads(text)
        merged, problems, seen = rc.validate(data)
        self.assertEqual(problems, [])
        self.assertEqual(seen, set(rc.SCHEMA), "the template should show every key")
        self.assertEqual(merged, rc.DEFAULTS)
        self.write(text)
        cfg = rc.load(self.repo)
        self.assertEqual(cfg.problems, [])
        self.assertEqual(cfg.get("project.name"), "widget")

    def test_the_rust_build_failure_example_tells_a_failed_build_from_a_failing_test(self):
        # Lines cargo 1.100.1 prints.
        example = re.search(r"e\.g\.\s+(?:# )?build_failure_pattern = '(.+)'", TEMPLATE.read_text(encoding="utf-8"))
        rx = re.compile(example.group(1), re.M)
        for line in ("error[E0425]: cannot find function `g` in crate `widget`",
                     "error: could not compile `widget` (test \"a\") due to 1 previous error",
                     "error: failed to load manifest for workspace member `/work/widget`",
                     "error: cannot create the lock file /work/Cargo.lock because --locked was passed to prevent this",
                     "error: no test target named `a` in default-run packages"):
            self.assertRegex(f"   Compiling widget\n{line}\n", rx)
        for line in ("error: test failed, to rerun pass `--test a`", "error: doctest failed, to rerun pass `--doc`",
                     "error: 1 target failed:", "error: 2 targets failed:", "test a ... FAILED"):
            self.assertNotRegex(f"running 1 test\n{line}\n", rx)

    def test_template_as_is_parses_to_nothing(self):
        self.assertEqual(tomllib.loads(TEMPLATE.read_text(encoding="utf-8")), {})

    def test_template_is_lf_and_mentions_env(self):
        raw = TEMPLATE.read_bytes()
        self.assertNotIn(b"\r\n", raw)
        self.assertIn(b"PROOFMARK_", raw)


if __name__ == "__main__":
    unittest.main()
