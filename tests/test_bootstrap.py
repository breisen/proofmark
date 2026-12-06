"""Tests for bootstrap.py: the client configs it writes, that writing twice changes nothing, that it keeps what was
already in a config, and that a stdio config it writes actually starts the server. Run with the project's .venv python:
`python -m unittest tests/test_bootstrap.py`."""
import asyncio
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
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bootstrap  # noqa: E402

_TRUST_DIR = None
_TRUST_ENV = None


def setUpModule():
    """Every test, and every process one starts, uses a temporary trust store, never the user's own."""
    global _TRUST_DIR, _TRUST_ENV
    _TRUST_DIR = tempfile.mkdtemp(prefix="bootstrap-trust-")
    _TRUST_ENV = mock.patch.dict(os.environ, {"PROOFMARK_TRUST_FILE": os.path.join(_TRUST_DIR, "trusted.json")})
    _TRUST_ENV.start()


def tearDownModule():
    _TRUST_ENV.stop()
    shutil.rmtree(_TRUST_DIR, True)


class Connect(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="bootstrap-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_cursor_and_gemini_get_stdio_entries(self):
        bootstrap.connect("cursor", False, "/work/project", self.root)
        cfg = json.loads((self.root / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
        e = cfg["mcpServers"]["proofmark"]
        self.assertEqual(e["args"], ["-P", "-m", "proofmark_mcp", "--stdio", "main"])
        self.assertEqual(e["env"], {"PROOFMARK_REPO": "/work/project"})
        self.assertNotIn("proofmark-dev", cfg["mcpServers"])
        bootstrap.connect("gemini", True, None, self.root)
        g = json.loads((self.root / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(g["mcpServers"]["proofmark-dev"]["args"][-1], "dev")
        self.assertNotIn("env", g["mcpServers"]["proofmark"])
        self.assertIn("AGENTS.md", g["context"]["fileName"])

    def test_existing_config_is_kept(self):
        p = self.root / ".cursor" / "mcp.json"
        p.parent.mkdir()
        p.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "keep": 1}), encoding="utf-8")
        bootstrap.connect("cursor", False, None, self.root)
        cfg = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(cfg["mcpServers"]["other"], {"command": "x"})
        self.assertEqual(cfg["keep"], 1)
        self.assertIn("proofmark", cfg["mcpServers"])

    def test_codex_block_is_valid_toml_and_replaced_not_repeated(self):
        p = self.root / ".codex" / "config.toml"
        p.parent.mkdir()
        p.write_text('model = "x"\n', encoding="utf-8")
        bootstrap.connect("codex", True, r"C:\work\project", self.root)
        first = p.read_text(encoding="utf-8")
        bootstrap.connect("codex", True, r"C:\work\project", self.root)
        self.assertEqual(p.read_text(encoding="utf-8"), first)
        cfg = tomllib.loads(first)
        self.assertEqual(cfg["model"], "x")
        self.assertEqual(cfg["mcp_servers"]["proofmark"]["args"][-1], "main")
        self.assertEqual(cfg["mcp_servers"]["proofmark-dev"]["env"]["PROOFMARK_REPO"], r"C:\work\project")
        bootstrap.connect("codex", False, None, self.root)
        cfg = tomllib.loads(p.read_text(encoding="utf-8"))
        self.assertNotIn("proofmark-dev", cfg["mcp_servers"])
        self.assertEqual(p.read_text(encoding="utf-8").count(">>> proofmark"), 1)

    def claude(self, dev: bool, http: bool, cli: str | None = "C:/fake/claude"):
        """connect claude with the claude CLI faked: (lines, the commands it ran)."""
        ran = []

        def run(cmd, **kw):
            ran.append((cmd, kw.get("cwd")))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(bootstrap.shutil, "which", return_value=cli), \
                mock.patch.object(bootstrap.subprocess, "run", side_effect=run):
            lines = bootstrap.connect("claude", dev, None, self.root, http)
        return lines, ran

    def test_claude_gets_the_plugins_stdio_server_in_local_scope(self):
        lines, ran = self.claude(dev=True, http=False)
        self.assertIn("over stdio", lines[0])
        self.assertIn("uv run --project ${CLAUDE_PLUGIN_ROOT}", lines[0])
        self.assertFalse(any(self.root.iterdir()))  # local scope lives in ~/.claude.json, never a project file
        adds = {c[5]: json.loads(c[6]) for c, cwd in ran if c[1:3] == ["mcp", "add-json"]}
        self.assertTrue(all(cwd == str(self.root) and "--scope" in c and "local" in c for c, cwd in ran), ran)
        # each add is preceded by a remove of the same name, so running it again replaces rather than fails
        self.assertEqual([c[2] for c, _ in ran], ["remove", "add-json", "remove", "add-json"])
        plugin = bootstrap.plugin_stdio()
        main, dev = adds[bootstrap.NAME], adds[bootstrap.DEV_NAME]
        self.assertEqual(set(plugin), {"command", "args"})  # the plugin's own entry is stdio too
        self.assertEqual(main["type"], "stdio")
        self.assertEqual(main["command"], str(bootstrap.venv_python()))
        # The same server the plugin starts: its entry point's `--stdio main`, under the same name.
        self.assertEqual(main["args"][-2:], plugin["args"][-2:])
        self.assertEqual(main["args"], ["-P", "-m", "proofmark_mcp", "--stdio", "main"])
        self.assertEqual(dev["args"][-2:], ["--stdio", "dev"])

    def test_claude_http_points_at_the_shared_server_and_says_so(self):
        lines, ran = self.claude(dev=False, http=True)
        self.assertIn("over HTTP, the one shared server", lines[0])
        self.assertTrue(any("bootstrap.py start" in l for l in lines), lines)
        adds = [json.loads(c[6]) for c, _ in ran if c[2] == "add-json"]
        self.assertEqual(adds, [{"type": "http", "url": f"{bootstrap.base_url(bootstrap.port())}/mcp"}])

    def test_claude_without_its_cli_prints_the_commands(self):
        lines, ran = self.claude(dev=False, http=False, cli=None)
        self.assertEqual(ran, [])
        self.assertTrue(any("claude mcp add-json --scope local proofmark" in l for l in lines), lines)

    def test_copilot_gets_the_http_server(self):
        lines = bootstrap.connect("copilot", True, None, self.root)
        v = json.loads((self.root / ".vscode" / "mcp.json").read_text(encoding="utf-8"))
        self.assertTrue(v["servers"]["proofmark"]["url"].endswith("/mcp"))
        self.assertTrue(v["servers"]["proofmark-dev"]["url"].endswith("/mcp/dev"))
        self.assertIn("over HTTP", lines[0])

    def test_bad_json_is_refused_not_overwritten(self):
        p = self.root / ".cursor" / "mcp.json"
        p.parent.mkdir()
        p.write_text("{not json", encoding="utf-8")
        with self.assertRaises(SystemExit):
            bootstrap.connect("cursor", False, None, self.root)
        self.assertEqual(p.read_text(encoding="utf-8"), "{not json")

    def test_plugin_mcp_json_starts_the_server_over_stdio_with_uv(self):
        e = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][bootstrap.NAME]
        self.assertNotIn("url", e)
        self.assertEqual(e["command"], "uv")
        # `uv run --project` installs the plugin folder editable, so the server finds skills/ beside its package.
        # (`uvx --from` would build a wheel holding only proofmark_mcp/, and config.py could not load.)
        self.assertEqual(e["args"][:3], ["run", "--project", "${CLAUDE_PLUGIN_ROOT}"])
        py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertIn(e["args"][3], py["scripts"])
        self.assertEqual(e["args"][4:], ["--stdio", "main"])

    def test_sessions_in_this_repository_skip_the_plugins_own_mcp_json(self):
        # Claude Code reads the root .mcp.json as this folder's project config, where ${CLAUDE_PLUGIN_ROOT} is unset,
        # so its server failed to connect in every session here (suggestion box #26). The plugin's server is
        # plugin:proofmark:proofmark, not this name, so turning this one off leaves it alone.
        settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertIn(bootstrap.NAME, settings["disabledMcpjsonServers"])

    def test_licence_and_metadata(self):
        lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertTrue(lic.startswith("MIT License"))
        self.assertIn("Copyright (c) 2026 breisen", lic)
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(plugin["license"], "MIT")
        self.assertEqual(py["license"], "MIT")  # PEP 639: an SPDX expression, no licence classifier
        self.assertFalse(any(c.startswith("License ::") for c in py["classifiers"]))
        self.assertEqual(py["readme"], "README.md")
        self.assertEqual(set(py["urls"]), {"Homepage", "Repository", "Issues"})
        self.assertTrue(py["keywords"] and plugin["keywords"] and market["plugins"][0]["keywords"])
        one_line = plugin["description"]
        self.assertTrue(one_line.startswith("Gates and measurement for coding agents beside Superpowers"))
        self.assertEqual(market["plugins"][0]["description"], one_line)
        self.assertEqual(py["description"], one_line)
        # Every directly imported dependency is declared, each with an upper bound.
        deps = {re.split(r"[<>=!~ ]", d, maxsplit=1)[0]: d for d in py["dependencies"]}
        self.assertEqual(set(deps), {"mcp", "starlette", "uvicorn"})
        self.assertTrue(all("<" in d for d in deps.values()), deps)

    def test_the_three_manifests_agree(self):
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(plugin["name"], bootstrap.NAME)
        self.assertEqual(market["plugins"][0]["name"], bootstrap.NAME)
        self.assertEqual(plugin["version"], market["plugins"][0]["version"])
        self.assertEqual(plugin["version"], py["version"])
        self.assertEqual(py["name"], "proofmark-mcp")
        self.assertIn("proofmark-mcp", py["scripts"])


def git_repo(root: Path) -> Path:
    repo = root / "project"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def excluded(repo: Path) -> str:
    return (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")


def status(repo: Path) -> str:
    return subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo, capture_output=True,
                          text=True, check=True).stdout


class Checkout(unittest.TestCase):
    """What bootstrap writes into your project checkout: stdio configs and the portable skills, all locally excluded."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="bootstrap-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.here = self.root / "here"
        self.here.mkdir()
        self.repo = git_repo(self.root)

    def test_antigravity_config_goes_in_both_and_is_excluded(self):
        lines = bootstrap.connect("antigravity", True, str(self.repo), self.here)
        for w in (self.here, self.repo):
            cfg = json.loads((w / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["mcpServers"]["proofmark"]["args"][-1], "main")
            self.assertEqual(cfg["mcpServers"]["proofmark-dev"]["env"]["PROOFMARK_REPO"], str(self.repo))
        self.assertIn(".agents/mcp_config.json", excluded(self.repo).splitlines())
        self.assertIn("agy", lines[-1])
        bootstrap.connect("antigravity", True, str(self.repo), self.here)
        self.assertEqual(excluded(self.repo).count(".agents/mcp_config.json"), 1)

    def test_a_tracked_config_in_the_checkout_is_left_alone(self):
        p = self.repo / ".cursor" / "mcp.json"
        p.parent.mkdir()
        p.write_text('{"mcpServers": {}}', encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True)
        lines = bootstrap.connect("cursor", False, str(self.repo), self.here)
        self.assertEqual(p.read_text(encoding="utf-8"), '{"mcpServers": {}}')
        self.assertTrue(any(l.startswith("SKIP") for l in lines))
        self.assertTrue((self.here / ".cursor" / "mcp.json").exists())

    def test_skills_are_installed_renamed_and_marked(self):
        out = bootstrap.install_skills(self.repo)
        self.assertTrue(all(l.startswith("ok") for l in out), out)
        for name in ("proofmark", "proofmark-post-mortem"):
            d = self.repo / ".agents" / "skills" / name
            self.assertRegex((d / "SKILL.md").read_text(encoding="utf-8"), rf"(?m)^name: {name}$")
            self.assertEqual(json.loads((d / bootstrap.SKILL_MARKER).read_text(encoding="utf-8"))["version"],
                             bootstrap.plugin_version())
            self.assertFalse(list(d.rglob("__pycache__")))
        self.assertTrue((self.repo / ".agents/skills/proofmark/scripts/review-package").exists())
        # the scripts in the copy read .proofmark.toml through the config module beside them
        self.assertTrue((self.repo / ".agents/skills/proofmark/scripts/proofmark_config.py").exists())
        self.assertTrue((self.repo / ".agents/skills/proofmark-post-mortem/scripts/suggestion-box").exists())
        self.assertIn(".agents/skills/proofmark/", excluded(self.repo).splitlines())
        self.assertEqual(bootstrap.skills_state(str(self.repo)),
                         f"proofmark installed {bootstrap.plugin_version()}; "
                         f"proofmark-post-mortem installed {bootstrap.plugin_version()}")
        self.assertEqual(status(self.repo), "")  # nothing of ours shows as untracked

    def test_reinstall_replaces_ours_but_not_a_foreign_folder(self):
        bootstrap.install_skills(self.repo)
        stale = self.repo / ".agents/skills/proofmark/old-file"
        stale.write_text("x", encoding="utf-8")
        foreign = self.repo / ".agents/skills/proofmark-post-mortem"
        shutil.rmtree(foreign)
        foreign.mkdir()
        (foreign / "SKILL.md").write_text("mine", encoding="utf-8")
        out = bootstrap.install_skills(self.repo)
        self.assertFalse(stale.exists())
        self.assertEqual((foreign / "SKILL.md").read_text(encoding="utf-8"), "mine")
        self.assertTrue(any(l.startswith("SKIP .agents/skills/proofmark-post-mortem") for l in out), out)

    def test_skill_state_is_reported_per_skill(self):
        self.assertIn("proofmark not installed; proofmark-post-mortem not installed",
                      bootstrap.skills_state(str(self.repo)))
        bootstrap.install_skills(self.repo)
        m = self.repo / ".agents/skills/proofmark" / bootstrap.SKILL_MARKER
        m.write_text(json.dumps({"version": "0.0.1"}), encoding="utf-8")
        foreign = self.repo / ".agents/skills/proofmark-post-mortem"
        shutil.rmtree(foreign)
        foreign.mkdir()
        self.assertEqual(bootstrap.skills_state(str(self.repo)),
                         "proofmark stale 0.0.1 (run skills); "
                         "proofmark-post-mortem present but not ours (left alone)")
        # a tracked copy is the project's, marker or not
        shutil.rmtree(foreign)
        bootstrap.install_skills(self.repo)
        subprocess.run(["git", "-c", "core.autocrlf=false", "add", "-f", ".agents/skills/proofmark-post-mortem"],
                       cwd=self.repo, check=True)
        self.assertIn("proofmark-post-mortem present but not ours", bootstrap.skills_state(str(self.repo)))

    def test_a_failed_install_leaves_the_earlier_copy_and_a_rerun_repairs(self):
        real = shutil.copytree

        def half_copy(src, dst, *args, **kw):
            real(src, dst, *args, **kw)
            if not args:  # the outer call, once everything is copied
                raise OSError("disk full")

        marker = self.repo / ".agents/skills/proofmark" / bootstrap.SKILL_MARKER
        # a first install that fails must not leave an unmarked folder later runs take for someone else's
        with mock.patch.object(bootstrap.shutil, "copytree", half_copy):
            try:
                bootstrap.install_skills(self.repo)
            except OSError:
                pass
        self.assertFalse((self.repo / ".agents/skills/proofmark").exists())
        out = bootstrap.install_skills(self.repo)
        self.assertTrue(all(l.startswith("ok") for l in out), out)
        # a reinstall that fails keeps the earlier, marked copy
        marker.write_text(json.dumps({"version": "0.0.1"}), encoding="utf-8")
        with mock.patch.object(bootstrap.shutil, "copytree", half_copy):
            try:
                out = bootstrap.install_skills(self.repo)
                self.assertTrue(any(l.startswith("FAIL") for l in out), out)
            except OSError:
                pass
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["version"], "0.0.1")
        out = bootstrap.install_skills(self.repo)
        self.assertTrue(all(l.startswith("ok") for l in out), out)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["version"], bootstrap.plugin_version())
        self.assertEqual(sorted(p.name for p in (self.repo / ".agents/skills").iterdir()),
                         sorted(bootstrap.PORTABLE_SKILLS.values()))  # no temporary folders left

    def test_a_missing_name_line_is_a_fail_line_not_an_exit(self):
        with mock.patch.object(bootstrap.re, "subn", return_value=("x", 0)):
            out = bootstrap.install_skills(self.repo)
        self.assertTrue(all(l.startswith("FAIL") for l in out), out)
        self.assertFalse((self.repo / ".agents/skills/proofmark").exists())

    def test_a_link_is_skipped(self):
        target = self.root / "elsewhere"
        target.mkdir()
        link = self.repo / ".agents/skills/proofmark"
        link.parent.mkdir(parents=True)
        try:
            os.symlink(target, link, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            if r.returncode:
                self.skipTest("can't make a symlink or junction here")
        out = bootstrap.install_skills(self.repo)
        self.assertTrue(any(l.startswith("SKIP .agents/skills/proofmark") for l in out), out)
        self.assertTrue(target.exists())
        self.assertIn("proofmark present but not ours", bootstrap.skills_state(str(self.repo)))

    def test_only_our_folders_are_excluded_and_other_lines_are_kept(self):
        (self.repo / ".git" / "info" / "exclude").write_text("# mine\n*.log\n", encoding="utf-8")
        bootstrap.install_skills(self.repo)
        bootstrap.install_skills(self.repo)
        other = self.repo / ".agents/skills/proofmark-other"
        other.mkdir()
        (other / "SKILL.md").write_text("x", encoding="utf-8")
        lines = excluded(self.repo).splitlines()
        self.assertEqual(lines[:2], ["# mine", "*.log"])
        self.assertEqual(lines.count(".agents/skills/proofmark-post-mortem/"), 1)
        self.assertEqual(lines.count(bootstrap.EXCLUDE_HEAD), 1)
        self.assertIn(".agents/skills/proofmark-other/", status(self.repo))

    def test_a_failing_git_writes_nothing_in_the_checkout(self):
        real = subprocess.run

        def dubious(cmd, *args, **kw):
            if cmd and cmd[0] == "git":
                return subprocess.CompletedProcess(cmd, 128, "", "fatal: detected dubious ownership in repository")
            return real(cmd, *args, **kw)

        before = excluded(self.repo)
        with mock.patch.object(bootstrap.subprocess, "run", dubious):
            out = bootstrap.install_skills(self.repo)
            lines = bootstrap.connect("cursor", False, str(self.repo), self.here)
            state = bootstrap.skills_state(str(self.repo))
        self.assertTrue(state.startswith("can't tell") and "dubious ownership" in state, state)
        self.assertFalse((self.repo / ".agents").exists())
        self.assertFalse((self.repo / ".cursor").exists())
        self.assertEqual(excluded(self.repo), before)
        self.assertTrue(all(l.startswith("SKIP") and "dubious ownership" in l for l in out), out)
        self.assertTrue(any(l.startswith("SKIP") and "dubious ownership" in l for l in lines), lines)
        self.assertTrue((self.here / ".cursor" / "mcp.json").exists())  # this repo's own copy still gets written

    def test_gemini_context_is_kept_in_the_checkout_and_extended_here(self):
        (self.repo / ".gemini").mkdir()
        (self.repo / ".gemini" / "settings.json").write_text(
            json.dumps({"context": {"fileName": "GEMINI.md"}, "theme": "x"}), encoding="utf-8")
        (self.here / ".gemini").mkdir()
        (self.here / ".gemini" / "settings.json").write_text(
            json.dumps({"context": {"fileName": ["NOTES.md"]}}), encoding="utf-8")
        bootstrap.connect("gemini", False, str(self.repo), self.here)
        theirs = json.loads((self.repo / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(theirs["context"], {"fileName": "GEMINI.md"})
        self.assertEqual(theirs["theme"], "x")
        self.assertIn("proofmark", theirs["mcpServers"])
        ours = json.loads((self.here / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(ours["context"]["fileName"], ["NOTES.md", "AGENTS.md", "GEMINI.md"])

    def test_a_config_that_was_already_there_is_not_hidden(self):
        p = self.repo / ".cursor" / "mcp.json"
        p.parent.mkdir()
        p.write_text('{"mcpServers": {}}', encoding="utf-8")
        lines = bootstrap.connect("cursor", False, str(self.repo), self.here)
        self.assertNotIn(".cursor/mcp.json", excluded(self.repo))
        self.assertTrue(any(l.startswith("note") and "already there" in l for l in lines), lines)
        self.assertIn("proofmark", json.loads(p.read_text(encoding="utf-8"))["mcpServers"])
        bootstrap.connect("antigravity", False, str(self.repo), self.here)  # created by us: excluded
        self.assertIn(".agents/mcp_config.json", excluded(self.repo).splitlines())

    def test_files_are_written_with_lf(self):
        bootstrap.install_skills(self.repo)
        for c in ("codex", "gemini", "cursor"):
            bootstrap.connect(c, True, str(self.repo), self.here)
        files = [self.repo / ".agents/skills/proofmark/SKILL.md",
                 self.repo / ".agents/skills/proofmark" / bootstrap.SKILL_MARKER,
                 self.repo / ".git/info/exclude"]
        for w in (self.repo, self.here):
            files += [w / ".codex/config.toml", w / ".gemini/settings.json", w / ".cursor/mcp.json"]
        for f in files:
            self.assertNotIn(b"\r\n", f.read_bytes(), f)

    def test_skills_reach_linked_worktrees(self):
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "x"], cwd=self.repo, check=True)
        wt = self.root / "wt"
        subprocess.run(["git", "worktree", "add", "-q", str(wt)], cwd=self.repo, check=True)
        out = io.StringIO()
        with redirect_stdout(out):
            bootstrap.main(["skills", "--repo", str(self.repo), "--all-worktrees"])
        self.assertIn("worktree", out.getvalue())
        for w in (self.repo, wt):
            self.assertTrue((w / ".agents/skills/proofmark" / bootstrap.SKILL_MARKER).exists(), w)
            self.assertEqual(status(w), "", w)  # the shared info/exclude hides them in every worktree
        shutil.rmtree(self.repo / ".agents")
        with redirect_stdout(io.StringIO()):
            bootstrap.main(["skills", "--repo", str(wt)])  # one linked worktree, named directly
        self.assertTrue((wt / ".agents/skills/proofmark-post-mortem/SKILL.md").exists())
        self.assertFalse((self.repo / ".agents").exists())

    def test_setup_says_when_skills_were_not_installed(self):
        lines, skills = bootstrap.setup_clients(["cursor"], False, None, self.here)
        self.assertFalse(skills)
        self.assertTrue(any("weren't installed" in l and "skills --repo PATH" in l for l in lines), lines)
        self.assertNotIn(".agents/skills", bootstrap.done_line(bootstrap.DEFAULT_PORT, skills))
        lines, skills = bootstrap.setup_clients(["cursor"], False, str(self.repo), self.here)
        self.assertTrue(skills)
        self.assertTrue(any("worktree" in l for l in lines), lines)
        self.assertIn(".agents/skills", bootstrap.done_line(bootstrap.DEFAULT_PORT, skills))


def run_main(argv: list[str]) -> tuple[str, str, int]:
    """bootstrap.main with its output captured: (stdout, stderr, exit code)."""
    out, err, code = io.StringIO(), io.StringIO(), 0
    with redirect_stdout(out), mock.patch.object(sys, "stderr", err):
        try:
            bootstrap.main(argv)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    return out.getvalue(), err.getvalue(), code


class Init(unittest.TestCase):
    """`init` starts a project's .proofmark.toml from the template, and setup and check say when there is none."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="bootstrap-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.repo = git_repo(self.root)
        self.cfg = self.repo / bootstrap.CONFIG_NAME

    def test_init_writes_the_template_and_says_what_next(self):
        out, err, code = run_main(["init", "--repo", str(self.repo)])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.cfg.read_bytes(), bootstrap.TEMPLATE.read_bytes().replace(b"\r\n", b"\n"))
        self.assertNotIn(b"\r\n", self.cfg.read_bytes())
        self.assertIn(str(self.cfg), out)
        self.assertIn("run_one", out)
        self.assertIn("check --repo", out)
        self.assertIn("commit", out)
        # Trusting comes before committing, as in README's Quick start.
        self.assertIn(f"bootstrap.py trust --repo {self.repo}", out)
        self.assertLess(out.index("trust --repo"), out.index("Then commit"))
        # everything in the template is commented out: the project gets the defaults, with no problems
        cfg = bootstrap.load_project_config(str(self.repo))
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg.problems, [])
        self.assertEqual(Path(cfg.source).resolve(), self.cfg.resolve())

    def test_init_never_overwrites(self):
        self.cfg.write_text("[tests]\nrun_all = \"make test\"\n", encoding="utf-8")
        out, err, code = run_main(["init", "--repo", str(self.repo)])
        self.assertNotEqual(code, 0)
        self.assertIn("already exists", err)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), "[tests]\nrun_all = \"make test\"\n")

    def test_init_needs_a_checkout(self):
        with mock.patch.dict(os.environ, {"PROOFMARK_REPO": ""}), mock.patch.object(bootstrap, "load_state",
                                                                                   return_value={}):
            out, err, code = run_main(["init"])
        self.assertNotEqual(code, 0)
        self.assertIn("--repo", err)
        _, err, code = run_main(["init", "--repo", str(self.root / "nowhere")])
        self.assertNotEqual(code, 0)
        self.assertIn("isn't a git checkout", err)

    def test_no_checkout_is_guessed(self):
        # only --repo, $PROOFMARK_REPO or the saved one; no folder beside the plugin is taken for the project
        with mock.patch.dict(os.environ, {"PROOFMARK_REPO": ""}), mock.patch.object(bootstrap, "load_state",
                                                                                   return_value={}):
            self.assertIsNone(bootstrap.resolve_repo(None))

    def test_setup_and_check_say_when_there_is_no_config(self):
        line = bootstrap.no_config_line(str(self.repo))
        self.assertIn(f"bootstrap.py init --repo {self.repo}", line)
        self.assertIsNone(bootstrap.no_config_line(None))
        self.assertTrue(any("init --repo" in l for l in bootstrap.config_lines(str(self.repo))))
        out, _, _ = run_main(["init", "--repo", str(self.repo)])
        self.assertIn('the changelog is on by default: set [changelog] file = ""', out.replace("The", "the"))
        self.assertIsNone(bootstrap.no_config_line(str(self.repo)))
        lines = bootstrap.config_lines(str(self.repo))
        self.assertTrue(lines[0].lstrip().startswith("ok"))
        # The default rules file and changelog the checkout doesn't have are noted.
        self.assertEqual([("CONTRIBUTING.md" in l, "CHANGELOG.md" in l) for l in lines[1:3]],
                         [(True, False), (False, True)], lines)
        # The template sets no commands: not trusted yet, but nothing is withheld.
        self.assertEqual(len(lines), 4, lines)
        self.assertIn("sets no commands", lines[3])

    def test_check_reports_problems_in_the_config(self):
        self.cfg.write_text("[tests]\nrun_onee = \"pytest {files}\"\n", encoding="utf-8")
        lines = bootstrap.config_lines(str(self.repo))
        self.assertTrue(lines[0].lstrip().startswith("note"), lines)
        self.assertTrue(any("run_onee" in l for l in lines[1:]), lines)

    def test_done_line_names_the_project(self):
        self.cfg.write_text("[project]\nname = \"Widgets\"\n", encoding="utf-8")
        self.assertEqual(bootstrap.project_name(str(self.repo)), "Widgets")
        self.assertIn("for work in Widgets", bootstrap.done_line(bootstrap.DEFAULT_PORT, False, "Widgets"))
        self.assertIn("your project", bootstrap.done_line(bootstrap.DEFAULT_PORT, False))


class Trust(unittest.TestCase):
    """`bootstrap.py trust` wraps proofmark_config.py trust, and check reports the trust state."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="bootstrap-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.repo = git_repo(self.root)
        (self.repo / bootstrap.CONFIG_NAME).write_text('[tests]\nrun_all = "make test"\n', encoding="utf-8")

    def bootstrap(self, *args: str) -> subprocess.CompletedProcess:
        # stdin is not a terminal, as for an agent's shell
        return subprocess.run([sys.executable, str(ROOT / "bootstrap.py"), *args], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)

    def test_check_names_the_untrusted_commands_and_how_to_trust(self):
        lines = bootstrap.config_lines(str(self.repo))
        note = next(l for l in lines if "NOT trusted" in l)
        self.assertIn(f"bootstrap.py trust --repo {self.repo}", note)
        self.assertIn("untrusted tests.run_all = make test", "\n".join(lines))

    def test_check_says_delegation_is_withheld(self):
        (self.repo / bootstrap.CONFIG_NAME).write_text("[delegate]\nenabled = true\n", encoding="utf-8")
        lines = bootstrap.config_lines(str(self.repo))
        note = next(l for l in lines if "NOT trusted" in l)
        self.assertIn("withhold delegation", note)
        self.assertNotIn("nothing is withheld", "\n".join(lines))
        self.assertIn("untrusted delegate.enabled = True (a setting)", "\n".join(lines))

    def test_trust_refuses_without_a_terminal_and_records_with_yes(self):
        r = self.bootstrap("trust", "--repo", str(self.repo))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("--yes", r.stderr)
        self.assertFalse(bootstrap.load_project_config(str(self.repo)).trusted)
        r = self.bootstrap("trust", "--repo", str(self.repo), "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("make test", r.stdout)  # it showed what it trusted
        self.assertTrue(bootstrap.load_project_config(str(self.repo)).trusted)
        self.assertIn("trusted", bootstrap.config_lines(str(self.repo))[-1])
        r = self.bootstrap("trust", "--repo", str(self.repo), "--yes")
        self.assertEqual(r.returncode, 0)
        self.assertIn("already trusted", r.stdout)

    def test_trust_needs_a_checkout(self):
        with mock.patch.dict(os.environ, {"PROOFMARK_REPO": ""}), mock.patch.object(bootstrap, "load_state",
                                                                                   return_value={}):
            _, err, code = run_main(["trust", "--yes"])
        self.assertNotEqual(code, 0)
        self.assertIn("--repo", err)


class Install(unittest.TestCase):
    """install on a .venv that has no pip (as `uv run` makes it) adds pip instead of failing."""

    def calls(self, ensurepip_code):
        seen = []

        def fake_run(cmd, *a, **kw):
            seen.append(cmd[1:3])
            code = 0
            if cmd[1:3] == ["-m", "pip"] and "--version" in cmd:
                code = 1
            elif cmd[1:3] == ["-m", "ensurepip"]:
                code = ensurepip_code
            return subprocess.CompletedProcess(cmd, code, stdout="2.0\n", stderr="")
        with mock.patch.object(bootstrap, "venv_python", return_value=Path(sys.executable)), \
                mock.patch.object(bootstrap.subprocess, "run", side_effect=fake_run):
            out, err, code = run_main(["install"])
        return seen, out, err, code

    def test_a_venv_without_pip_gets_it(self):
        seen, out, err, code = self.calls(0)
        self.assertEqual(code, 0, err)
        self.assertIn(["-m", "ensurepip"], seen)
        self.assertLess(seen.index(["-m", "ensurepip"]), seen.index(["-m", "pip"], 1))
        self.assertIn("has no pip", out)

    def test_when_ensurepip_fails_it_says_to_delete_the_venv(self):
        seen, out, err, code = self.calls(1)
        self.assertNotEqual(code, 0)
        self.assertIn("delete", err)


class StdioFromConfig(unittest.TestCase):
    """Start the server exactly as a written config says, and list its tools."""

    def test_written_entry_starts_the_server(self):
        if not bootstrap.venv_python().exists():
            self.skipTest("no .venv; run `python bootstrap.py install` first")
        from mcp import Client, StdioServerParameters
        e = bootstrap.stdio_entry(True, None)

        async def go():
            async with Client(StdioServerParameters(command=e["command"], args=e["args"], cwd=e["cwd"])) as c:
                return {t.name for t in (await c.list_tools()).tools}
        names = asyncio.run(go())
        self.assertIn("fixture_repo", names)
        self.assertIn("revert_proof", names)

    def test_plugin_mcp_json_starts_the_server(self):
        """The plugin's .mcp.json, run as Claude Code runs it (CLAUDE_PLUGIN_ROOT is this folder), from somewhere
        else, answers initialize and tools/list over stdio."""
        if not shutil.which("uv"):
            self.skipTest("uv isn't on PATH")
        from mcp import Client, StdioServerParameters
        e = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][bootstrap.NAME]
        cwd = tempfile.mkdtemp(prefix="bootstrap-plugin-")
        self.addCleanup(shutil.rmtree, cwd, True)
        # A copy of the plugin folder: `uv run --project` writes a .venv and uv.lock there, never in this checkout.
        plugin = Path(cwd) / "plugin"
        shutil.copytree(ROOT, plugin, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".proofmark-mcp",
                                                                    "uv.lock", "*.egg-info"))
        args = [a.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin)) for a in e["args"]]

        async def go():
            async with Client(StdioServerParameters(command=shutil.which(e["command"]), args=args, cwd=cwd)) as c:
                return {t.name for t in (await c.list_tools()).tools}
        names = asyncio.run(go())
        self.assertIn("select_tests", names)
        self.assertNotIn("fixture_repo", names)  # main, not dev


if __name__ == "__main__":
    unittest.main()
