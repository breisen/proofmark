"""Tests for verify receipts (proofmark_mcp/tools.py) and hooks/bash_guard.py (PreToolUse Bash hook: push/PR gate
and sp-implementer git guardrails). Run: `python -m unittest tests/test_bash_guard.py`."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import tools as t  # noqa: E402

HOOK = ROOT / "hooks" / "bash_guard.py"

_TRUST_DIR = None
_OLD_TRUST_FILE = None
_RECEIPTS_DIR = None
_OLD_RECEIPTS_DIR = None


def setUpModule():
    """Isolate both trust store and verify receipts from the user's home directory."""
    global _TRUST_DIR, _OLD_TRUST_FILE, _RECEIPTS_DIR, _OLD_RECEIPTS_DIR
    _TRUST_DIR = tempfile.mkdtemp(prefix="proofmark-bg-trust-")
    _OLD_TRUST_FILE = os.environ.get(rc.TRUST_FILE_ENV)
    os.environ[rc.TRUST_FILE_ENV] = os.path.join(_TRUST_DIR, "trusted.json")
    _RECEIPTS_DIR = tempfile.mkdtemp(prefix="proofmark-bg-receipts-")
    _OLD_RECEIPTS_DIR = os.environ.get("PROOFMARK_RECEIPTS_DIR")
    os.environ["PROOFMARK_RECEIPTS_DIR"] = _RECEIPTS_DIR


def tearDownModule():
    if _OLD_TRUST_FILE is None:
        os.environ.pop(rc.TRUST_FILE_ENV, None)
    else:
        os.environ[rc.TRUST_FILE_ENV] = _OLD_TRUST_FILE
    if _OLD_RECEIPTS_DIR is None:
        os.environ.pop("PROOFMARK_RECEIPTS_DIR", None)
    else:
        os.environ["PROOFMARK_RECEIPTS_DIR"] = _OLD_RECEIPTS_DIR
    shutil.rmtree(_TRUST_DIR, ignore_errors=True)
    shutil.rmtree(_RECEIPTS_DIR, ignore_errors=True)


def run_bash_hook(command, cwd, receipts_dir, *, agent_type=None, tool_name="Bash", env=None, raw=None):
    """Run hooks/bash_guard.py as Claude Code invokes PreToolUse hooks; returns parsed JSON or None if allowed."""
    if raw is None:
        payload = {
            "session_id": "s1",
            "hook_event_name": "PreToolUse",
            "cwd": str(cwd),
            "tool_name": tool_name,
            "tool_input": {"command": command},
        }
        if agent_type is not None:
            payload["agent_type"] = agent_type
            payload["agent_id"] = "agent-123"
        raw = json.dumps(payload, ensure_ascii=False)
    e = {k: v for k, v in os.environ.items() if k != "PROOFMARK_OFF"}
    e["PROOFMARK_RECEIPTS_DIR"] = str(receipts_dir)
    if env:
        e.update(env)
    r = subprocess.run([sys.executable, str(HOOK)], input=raw.encode("utf-8"), capture_output=True, env=e, timeout=30)
    if r.returncode != 0:
        raise AssertionError(f"hook exited {r.returncode}: {r.stderr.decode('utf-8', 'replace')}")
    out = r.stdout.decode("utf-8").strip()
    return json.loads(out) if out else None


def deny_reason(result):
    if not result:
        return None
    hso = result["hookSpecificOutput"]
    if hso["hookEventName"] != "PreToolUse" or hso["permissionDecision"] != "deny":
        raise AssertionError(f"unexpected hook output: {result}")
    return hso["permissionDecisionReason"]


class VerifyReceipts(unittest.TestCase):
    def setUp(self):
        self.receipts = Path(tempfile.mkdtemp(prefix="proofmark-receipts-"))
        self.addCleanup(shutil.rmtree, self.receipts, True)
        self.old_dir = os.environ.get("PROOFMARK_RECEIPTS_DIR")
        os.environ["PROOFMARK_RECEIPTS_DIR"] = str(self.receipts)

    def tearDown(self):
        if self.old_dir is None:
            os.environ.pop("PROOFMARK_RECEIPTS_DIR", None)
        else:
            os.environ["PROOFMARK_RECEIPTS_DIR"] = self.old_dir

    def fixture(self, scenario):
        f = t.fixture_repo(scenario)
        self.addCleanup(shutil.rmtree, f["path"], True)
        rc.trust(f["path"])
        return f

    def test_passing_verify_writes_receipt_outside_repo(self):
        f = self.fixture("fix")
        r = t.verify(f["base"], f["head"], kind="fix", test_command=f["test_command"], repo=f["path"])
        self.assertEqual(r["verdict"], "pass", r)
        # Never writes into the repository itself.
        self.assertEqual(t.git(Path(f["path"]), "status", "--porcelain"), "")
        files = list(self.receipts.rglob("*.json"))
        self.assertEqual(len(files), 1, files)
        rec = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(rec["head_sha"], f["head"])
        self.assertEqual(rec["base"], f["base"])
        self.assertEqual(rec["kind"], "fix")
        self.assertEqual(rec["status"], "pass")
        self.assertTrue(rec["ts"])
        self.assertTrue(rec["repo_common_dir"])

    def test_failing_or_incomplete_verify_writes_no_receipt(self):
        unproved = self.fixture("unproved")
        r = t.verify(unproved["base"], unproved["head"], kind="fix", test_command=unproved["test_command"],
                     repo=unproved["path"])
        self.assertEqual(r["verdict"], "fail", r)
        self.assertEqual(list(self.receipts.rglob("*.json")), [])

        fix = self.fixture("fix")
        empty_trust = Path(tempfile.mkdtemp(prefix="proofmark-untrusted-"))
        self.addCleanup(shutil.rmtree, empty_trust, True)
        old = os.environ[rc.TRUST_FILE_ENV]
        try:
            os.environ[rc.TRUST_FILE_ENV] = str(empty_trust / "trusted.json")
            rc.clear_cache()
            inc = t.verify(fix["base"], fix["head"], kind="fix", repo=fix["path"])
            self.assertEqual(inc["verdict"], "incomplete", inc)
            self.assertEqual(list(self.receipts.rglob("*.json")), [])
        finally:
            os.environ[rc.TRUST_FILE_ENV] = old
            rc.clear_cache()

    def test_parallel_worktrees_keep_separate_head_receipts(self):
        f = self.fixture("fix")
        repo = Path(f["path"])
        wt = Path(tempfile.mkdtemp(prefix="proofmark-wt-")) / "branch2"
        self.addCleanup(shutil.rmtree, wt.parent, True)
        t.git(repo, "worktree", "add", "-q", "-b", "second", str(wt), f["head"])
        self.addCleanup(lambda: subprocess.run(["git", "worktree", "remove", "--force", str(wt)],
                                               cwd=repo, capture_output=True))
        (wt / "docs" / "usage.md").write_text("# Updated\n", encoding="utf-8", newline="\n")
        t.git(wt, "add", "docs/usage.md")
        t.git(wt, "commit", "-q", "-m", "docs on worktree")
        wt_head = t.git(wt, "rev-parse", "HEAD").strip()

        r1 = t.verify(f["base"], f["head"], kind="fix", test_command=f["test_command"], repo=str(repo))
        r2 = t.verify(f["head"], wt_head, kind="other", test_command=f["test_command"], repo=str(wt))
        self.assertEqual((r1["verdict"], r2["verdict"]), ("pass", "pass"))
        # Both HEADs remain verified simultaneously.
        self.assertIsNone(run_bash_hook("git push origin main", repo, self.receipts))
        self.assertIsNone(run_bash_hook("git push origin second", wt, self.receipts))


class PushAndPrGate(unittest.TestCase):
    def setUp(self):
        self.receipts = Path(tempfile.mkdtemp(prefix="proofmark-gate-receipts-"))
        self.addCleanup(shutil.rmtree, self.receipts, True)
        self.old_dir = os.environ.get("PROOFMARK_RECEIPTS_DIR")
        os.environ["PROOFMARK_RECEIPTS_DIR"] = str(self.receipts)
        self.fx = t.fixture_repo("fix")
        self.addCleanup(shutil.rmtree, self.fx["path"], True)
        rc.trust(self.fx["path"])
        self.repo = Path(self.fx["path"])

    def tearDown(self):
        if self.old_dir is None:
            os.environ.pop("PROOFMARK_RECEIPTS_DIR", None)
        else:
            os.environ["PROOFMARK_RECEIPTS_DIR"] = self.old_dir

    def verify_head(self):
        r = t.verify(self.fx["base"], self.fx["head"], kind="fix", test_command=self.fx["test_command"],
                     repo=str(self.repo))
        self.assertEqual(r["verdict"], "pass", r)

    def test_push_and_pr_create_denied_without_receipt(self):
        for cmd in ("git push", "git push -u origin main", "gh pr create --fill", "git -C . push origin main"):
            with self.subTest(cmd=cmd):
                res = run_bash_hook(cmd, self.repo, self.receipts)
                reason = deny_reason(res)
                self.assertIsNotNone(reason, cmd)
                self.assertIn("verify", reason.lower())

    def test_push_and_pr_create_allowed_with_passing_receipt(self):
        self.verify_head()
        # A refspec is checked by its own commit: main is the verified one (feat/x doesn't exist here).
        for cmd in ("git push", "git push -u origin main", "gh pr create --title test --body ok"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(run_bash_hook(cmd, self.repo, self.receipts), cmd)

    def test_new_commit_invalidates_previous_receipt(self):
        self.verify_head()
        self.assertIsNone(run_bash_hook("git push", self.repo, self.receipts))
        (self.repo / "docs" / "usage.md").write_text("# More docs\n", encoding="utf-8", newline="\n")
        t.git(self.repo, "add", "docs/usage.md")
        t.git(self.repo, "commit", "-q", "-m", "unverified commit")
        reason = deny_reason(run_bash_hook("git push", self.repo, self.receipts))
        self.assertIsNotNone(reason)
        self.assertIn("verify", reason.lower())

    def test_dirty_tracked_files_block_even_with_receipt(self):
        self.verify_head()
        # Untracked files do not invalidate the verified HEAD commit.
        (self.repo / "notes.tmp").write_text("scratch\n", encoding="utf-8")
        self.assertIsNone(run_bash_hook("git push", self.repo, self.receipts))
        # Uncommitted edit to a tracked file must block.
        (self.repo / "src" / "app.py").write_text("# edited after verify\n", encoding="utf-8")
        reason = deny_reason(run_bash_hook("git push", self.repo, self.receipts))
        self.assertIsNotNone(reason)
        self.assertIn("uncommitted", reason.lower())
        # Staged edit to a tracked file must also block.
        t.git(self.repo, "add", "src/app.py")
        reason = deny_reason(run_bash_hook("gh pr create --fill", self.repo, self.receipts))
        self.assertIsNotNone(reason)
        self.assertIn("uncommitted", reason.lower())

    def test_repo_without_proofmark_toml_is_not_gated(self):
        plain = Path(tempfile.mkdtemp(prefix="proofmark-plain-"))
        self.addCleanup(shutil.rmtree, plain, True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(plain)], check=True)
        subprocess.run(["git", "-C", str(plain), "config", "user.email", "t@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(plain), "config", "user.name", "t"], check=True)
        (plain / "a.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(plain), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(plain), "commit", "-q", "-m", "init"], check=True)
        self.assertIsNone(run_bash_hook("git push origin main", plain, self.receipts))
        self.assertIsNone(run_bash_hook("gh pr create --fill", plain, self.receipts))

    def test_compound_cd_and_git_c_resolve_target_repo(self):
        other = Path(tempfile.mkdtemp(prefix="proofmark-outside-"))
        self.addCleanup(shutil.rmtree, other, True)
        self.assertIsNotNone(deny_reason(run_bash_hook(f"cd '{self.repo}' && git push", other, self.receipts)))
        self.assertIsNotNone(deny_reason(run_bash_hook(f"git -C '{self.repo}' push origin main", other, self.receipts)))
        self.verify_head()
        self.assertIsNone(run_bash_hook(f"cd '{self.repo}' && git push", other, self.receipts))
        self.assertIsNone(run_bash_hook(f"git -C '{self.repo}' push origin main", other, self.receipts))

    def test_quoted_mentions_and_dry_run_are_allowed(self):
        for cmd in (
            'echo "git push origin main"',
            "git commit -m 'fix git push and gh pr create'",
            "git status",
            "git push --dry-run origin main",
            "git push -n origin main",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(run_bash_hook(cmd, self.repo, self.receipts), cmd)

    def test_push_gate_opt_out(self):
        env = {"PROOFMARK_OFF": "push_gate"}
        self.assertIsNone(run_bash_hook("git push origin main", self.repo, self.receipts, env=env))
        self.assertIsNone(run_bash_hook("gh pr create --fill", self.repo, self.receipts, env=env))
        # Unrelated opt-out still enforces push_gate.
        self.assertIsNotNone(deny_reason(
            run_bash_hook("git push origin main", self.repo, self.receipts, env={"PROOFMARK_OFF": "git_guard"})))


class ImplementerGitGuardrails(unittest.TestCase):
    def setUp(self):
        self.receipts = Path(tempfile.mkdtemp(prefix="proofmark-guard-receipts-"))
        self.addCleanup(shutil.rmtree, self.receipts, True)
        self.repo = Path(tempfile.mkdtemp(prefix="proofmark-guard-repo-"))
        self.addCleanup(shutil.rmtree, self.repo, True)

    def run_as_impl(self, cmd, agent_type="proofmark:sp-implementer", env=None):
        return run_bash_hook(cmd, self.repo, self.receipts, agent_type=agent_type, env=env)

    def test_forbidden_git_commands_are_denied_for_implementer(self):
        blocked = (
            "git checkout main",
            "git checkout -b other-branch",
            "git checkout -B other-branch",
            "git checkout -",
            "git switch main",
            "git switch -c feat/new",
            "git worktree add ../wt main",
            "git worktree remove ../wt",
            "git update-ref refs/heads/main HEAD~1",
            "git update-ref -d refs/heads/old",
            "git symbolic-ref HEAD refs/heads/other",
            "git update-ref HEAD 1a2b3c4",
            "git update-ref -m why refs/heads/main 1a2b3c4",
            "git branch -f main HEAD",
            "git branch --force feat/x HEAD~1",
            "git branch -D old-branch",
            "git branch -M new-name",
            "git branch new-branch main",
            "git reset --hard origin/main",
            "git reset --hard",
            "git reset origin/main",
            "git reset --soft HEAD~1",
            "git reset --mixed main",
            "echo ok && git switch main",
            "git -C /tmp/repo checkout other",
        )
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                reason = deny_reason(self.run_as_impl(cmd))
                self.assertIsNotNone(reason, cmd)
                self.assertIn("sp-implementer", reason)

    def test_unqualified_sp_implementer_agent_type_also_guarded(self):
        self.assertIsNotNone(deny_reason(self.run_as_impl("git switch main", agent_type="sp-implementer")))

    def test_allowed_git_commands_pass_for_implementer(self):
        allowed = (
            "git checkout -- src/app.py",
            "git checkout HEAD -- src/app.py tests/test_app.py",
            "git restore src/app.py",
            "git restore --staged src/app.py",
            "git branch --show-current",
            "git branch --list",
            "git branch -a",
            "git branch",
            "git status",
            "git diff",
            "git add src/app.py",
            "git commit -m 'implement git switch guardrails'",
            "git reset",
            "git reset HEAD",
            "git reset -- src/app.py",
            "git reset HEAD -- src/app.py",
            'echo "git checkout main && git worktree add"',
            "git checkout main -- src/app.py",
            "git checkout 1a2b3c4 -- src/app.py tests/test_app.py",
            "git checkout origin/main~2 -- docs",
            "git worktree list",
            "git worktree list --porcelain",
            "git symbolic-ref HEAD",
            "git symbolic-ref --short HEAD",
            "git update-ref refs/remotes/origin/x HEAD",
            "git update-ref refs/proofmark/mark HEAD~1",
        )
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.run_as_impl(cmd), cmd)

    def test_other_agents_and_lead_are_not_blocked_by_git_guard(self):
        for agent_type in (None, "general-purpose", "proofmark:sp-reviewer", "Explore"):
            with self.subTest(agent_type=agent_type):
                self.assertIsNone(self.run_as_impl("git switch main", agent_type=agent_type))
                self.assertIsNone(self.run_as_impl("git worktree list", agent_type=agent_type))

    def test_git_guard_opt_out(self):
        self.assertIsNone(self.run_as_impl("git switch main", env={"PROOFMARK_OFF": "git_guard"}))
        self.assertIsNone(self.run_as_impl("git worktree add ../wt", env={"PROOFMARK_OFF": "routing, git_guard"}))
        # Unrelated opt-out still enforces git_guard.
        self.assertIsNotNone(deny_reason(self.run_as_impl("git switch main", env={"PROOFMARK_OFF": "push_gate"})))


    def test_agy_implementer_has_the_implementer_guardrails_plus_cleanup(self):
        # It brings an Antigravity job's branch over and removes the job's worktree and branch; nothing else changes.
        for agent_type in ("proofmark:agy-implementer", "agy-implementer"):
            with self.subTest(agent_type=agent_type):
                for cmd in ("git checkout main", "git switch main", "git worktree add ../wt main",
                            "git branch -D x", "git branch -D agy/x", "git branch -d -f agy/x",
                            "git branch --delete --force agy/x", "git branch -df agy/x", "git branch -d main",
                            "git branch -d agy/x main", "git reset --hard origin/main", "git branch new-branch",
                            "git worktree remove -f -f /x/agy~x", f"git worktree remove {self.repo}",
                            "git worktree remove /x", "git worktree remove --force ../other-session",
                            f"git worktree remove --force {self.repo.parent}", "git worktree remove .",
                            "git worktree remove", "git worktree move /x /y", "git worktree lock /x"):
                    reason = deny_reason(self.run_as_impl(cmd, agent_type=agent_type))
                    self.assertIsNotNone(reason, cmd)
                    self.assertIn("agy-implementer", reason)
                for cmd in ("git worktree remove /x/agy~x", "git worktree remove --force '/x y/agy~task-3-1a2b'",
                            "git worktree prune",
                            "git branch -d agy/x", "git branch --delete agy/task-3-1a2b3c4",
                            "git merge --ff-only agy/x", "git worktree list", "git branch --show-current",
                            "git checkout -- src/app.py"):
                    self.assertIsNone(self.run_as_impl(cmd, agent_type=agent_type), cmd)
        # sp-implementer still gets none of it.
        for cmd in ("git worktree remove /x/agy~x", "git worktree prune", "git branch -d agy/x"):
            self.assertIsNotNone(deny_reason(self.run_as_impl(cmd)), cmd)
        self.assertIsNone(self.run_as_impl("git worktree add /x", agent_type="proofmark:agy-implementer",
                                           env={"PROOFMARK_OFF": "git_guard"}))

    def test_denials_tell_the_agent_to_report_rather_than_opt_out(self):
        reason = deny_reason(self.run_as_impl("git switch main"))
        self.assertNotIn("PROOFMARK_OFF=git_guard to opt out", reason)
        self.assertIn("owner", reason)
        self.assertIn("settings", reason)


def git_in(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


class PushGateWhatIsPushed(unittest.TestCase):
    """The gate checks the commits a push or pull request sends, not the checked-out HEAD, and a receipt proves a
    non-empty range whose base the pushed commit is built on."""

    def setUp(self):
        self.receipts = Path(tempfile.mkdtemp(prefix="proofmark-what-receipts-"))
        self.addCleanup(shutil.rmtree, self.receipts, True)
        self.old_dir = os.environ.get("PROOFMARK_RECEIPTS_DIR")
        os.environ["PROOFMARK_RECEIPTS_DIR"] = str(self.receipts)
        self.addCleanup(self.restore)
        self.fx = t.fixture_repo("fix")
        self.addCleanup(shutil.rmtree, self.fx["path"], True)
        rc.trust(self.fx["path"])
        self.repo = Path(self.fx["path"])

    def restore(self):
        if self.old_dir is None:
            os.environ.pop("PROOFMARK_RECEIPTS_DIR", None)
        else:
            os.environ["PROOFMARK_RECEIPTS_DIR"] = self.old_dir

    def hook(self, cmd, cwd=None):
        return deny_reason(run_bash_hook(cmd, cwd or self.repo, self.receipts))

    def verify_main(self):
        r = t.verify(self.fx["base"], self.fx["head"], kind="fix", test_command=self.fx["test_command"],
                     repo=str(self.repo))
        self.assertEqual(r["verdict"], "pass", r)

    def unverified_branch(self, name="other"):
        git_in(self.repo, "checkout", "-q", "-b", name)
        (self.repo / "docs" / "usage.md").write_text("# Other\n", encoding="utf-8", newline="\n")
        git_in(self.repo, "commit", "-qam", "unverified")
        sha = git_in(self.repo, "rev-parse", "HEAD")
        git_in(self.repo, "checkout", "-q", "main")
        return sha

    def test_an_empty_range_writes_no_receipt(self):
        r = t.verify("HEAD", "HEAD", kind="other", repo=str(self.repo))
        self.assertEqual(list(self.receipts.rglob("*.json")), [], r)
        self.assertIsNotNone(self.hook("git push origin main"))

    def test_a_receipt_needs_a_non_empty_range_built_under_the_pushed_commit(self):
        head = self.fx["head"]
        self.verify_main()
        (rec_file,) = list(self.receipts.rglob("*.json"))
        rec = json.loads(rec_file.read_text(encoding="utf-8"))
        rec["base"] = head
        rec_file.write_text(json.dumps(rec), encoding="utf-8")
        self.assertIsNotNone(self.hook("git push origin main"), "empty range")
        # A base on another line of history: not the branch the push sends.
        git_in(self.repo, "checkout", "-q", "--orphan", "elsewhere")
        git_in(self.repo, "commit", "-qm", "unrelated", "--allow-empty")
        rec["base"] = git_in(self.repo, "rev-parse", "HEAD")
        git_in(self.repo, "checkout", "-qf", "main")
        rec_file.write_text(json.dumps(rec), encoding="utf-8")
        self.assertIsNotNone(self.hook("git push origin main"), "base not an ancestor")
        rec["base"] = self.fx["base"]
        rec_file.write_text(json.dumps(rec), encoding="utf-8")
        self.assertIsNone(self.hook("git push origin main"))

    def commit_on(self, name, text):
        (self.repo / "docs" / "usage.md").write_text(text, encoding="utf-8", newline="\n")
        git_in(self.repo, "commit", "-qam", name)
        return git_in(self.repo, "rev-parse", "HEAD")

    def pass_for(self, base, head):
        r = t.verify(base, head, kind="other", test_command="exit 0", repo=str(self.repo))
        self.assertEqual(r["verdict"], "pass", r)

    def test_a_base_after_the_branch_point_needs_the_commits_before_it_verified(self):
        start = git_in(self.repo, "rev-parse", "main")
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        first, second, third = (self.commit_on(x, f"# {x}\n") for x in ("first", "second", "third"))
        for remote in (False, True):
            with self.subTest(remote=remote):
                if remote:
                    git_in(self.repo, "update-ref", "refs/remotes/origin/main", start)
                shutil.rmtree(self.receipts)
                self.pass_for(second, third)
                reason = self.hook("git push origin feature")
                self.assertIn(second[:12], reason or "")
                self.assertIn(start[:12], reason)
                self.assertIsNotNone(self.hook("gh pr create --fill"))
                self.pass_for(first, second)
                self.assertIn(first[:12], self.hook("git push origin feature") or "")
                self.pass_for(start, first)  # each part has its own pass now
                self.assertIsNone(self.hook("git push origin feature"))
                shutil.rmtree(self.receipts)
                self.pass_for(start, third)
                self.assertIsNone(self.hook("git push origin feature"))

    def test_commits_the_remote_has_need_no_receipt_here(self):
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        first, second = (self.commit_on(x, f"# {x}\n") for x in ("first", "second"))
        self.pass_for(first, second)
        git_in(self.repo, "update-ref", "refs/remotes/origin/below", first)  # a stacked branch, or an earlier push
        self.assertIsNone(self.hook("git push origin feature"))

    def test_a_pull_request_counts_only_what_its_base_branch_has(self):
        start = git_in(self.repo, "rev-parse", "main")
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        first, second = (self.commit_on(x, f"# {x}\n") for x in ("first", "second"))
        self.pass_for(first, second)
        git_in(self.repo, "update-ref", "refs/remotes/origin/main", start)
        git_in(self.repo, "update-ref", "refs/remotes/origin/feature", first)  # pushed past the gate, by a glob say
        for cmd in ("gh pr create --fill", "gh pr create --base main", "gh pr create -B main",
                    "gh pr create --base no-such-branch", "gh pr create --base '*'"):
            with self.subTest(cmd):
                self.assertIn(first[:12], self.hook(cmd) or "")
        git_in(self.repo, "update-ref", "refs/remotes/origin/team/below", first)  # the pull request is stacked on it
        self.assertIsNone(self.hook("gh pr create --base team/below"))
        self.assertIsNotNone(self.hook("gh pr create --base main"))
        self.pass_for(start, first)
        self.assertIsNone(self.hook("gh pr create --base main"))

    def remote(self, name, sha):
        git_in(self.repo, "update-ref", f"refs/remotes/{name}", sha)

    def test_a_pass_from_before_the_branch_point_is_none(self):
        # What the base branch gained since isn't in that range, so nothing said the branch takes it away again.
        before = git_in(self.repo, "rev-parse", "main")
        point = self.commit_on("gained", "# gained\n")
        self.remote("origin/main", point)
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        self.pass_for(before, self.commit_on("drops it", "# old again\n"))
        for cmd in ("git push origin feature", "gh pr create --fill", "gh pr create --base main"):
            with self.subTest(cmd):
                self.assertIn(point[:12], self.hook(cmd) or "")
        self.pass_for(point, "HEAD")
        self.assertIsNone(self.hook("git push origin feature"))

    def test_a_merge_that_drops_what_the_base_branch_gained_needs_its_own_pass(self):
        start = git_in(self.repo, "rev-parse", "main")
        gained = self.commit_on("gained", "# gained\n")
        self.remote("origin/main", gained)
        git_in(self.repo, "checkout", "-q", "-b", "feature", start)
        mine = self.commit_on("mine", "# mine\n")
        self.pass_for(start, mine)
        git_in(self.repo, "merge", "-q", "-s", "ours", "-m", "merge", "origin/main")
        self.commit_on("more", "# more\n")
        self.pass_for(mine, "HEAD")
        self.assertIn(gained[:12], self.hook("git push origin feature") or "")
        self.pass_for(gained, "HEAD")
        self.assertIsNone(self.hook("git push origin feature"))

    def test_an_unrelated_first_commit_merged_in_is_no_base(self):
        point = git_in(self.repo, "rev-parse", "main")
        self.remote("origin/main", point)
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        self.commit_on("cut down", "# cut down\n")
        orphan = git_in(self.repo, "commit-tree", "HEAD^{tree}", "-m", "orphan")
        git_in(self.repo, "merge", "-q", "--allow-unrelated-histories", "-s", "ours", "-m", "merge", orphan)
        self.commit_on("more", "# more\n")
        self.pass_for(orphan, "HEAD")
        for cmd in ("git push origin feature", "gh pr create --fill"):
            self.assertIn(point[:12], self.hook(cmd) or "", cmd)

    def test_an_old_default_branch_or_a_fork_behind_is_not_the_base(self):
        old = git_in(self.repo, "rev-parse", "main")
        point = self.commit_on("newer", "# newer\n")
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        head = self.commit_on("mine", "# mine\n")
        for stale, real in (("origin/master", "origin/main"), ("origin/main", "upstream/main")):
            with self.subTest(real):
                shutil.rmtree(self.receipts, ignore_errors=True)
                self.remote(stale, old)
                self.remote(real, point)
                git_in(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/{stale}")
                self.assertIn(f"{point[:12]}, where it leaves {real}", self.hook("gh pr create --fill") or "")
                self.pass_for(point, head)
                self.assertIsNone(self.hook("gh pr create --fill"))
                self.assertIsNone(self.hook("git push origin feature"))
                for ref in (stale, real):
                    git_in(self.repo, "update-ref", "--no-deref", "-d", f"refs/remotes/{ref}")

    def test_a_base_the_shell_fills_in_counts_every_remote_branch(self):
        self.remote("origin/main", git_in(self.repo, "rev-parse", "main"))
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        point = self.commit_on("develop", "# develop\n")
        self.remote("origin/develop", point)
        self.pass_for(point, self.commit_on("mine", "# mine\n"))
        self.assertIsNone(self.hook("gh pr create --base develop"))
        self.assertIsNone(self.hook('gh pr create --base "$BASE"'))
        self.assertIsNotNone(self.hook("gh pr create --base main"))

    def test_a_first_commit_has_nothing_before_it_to_verify(self):
        root = git_in(self.repo, "rev-list", "--max-parents=0", "HEAD")
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        self.pass_for(root, self.commit_on("first", "# first\n"))
        tree = git_in(self.repo, "write-tree")
        git_in(self.repo, "update-ref", "refs/remotes/origin/main", git_in(self.repo, "commit-tree", tree, "-m", "other"))
        self.assertIsNone(self.hook("git push origin feature"))

    def test_a_long_chain_of_passes_is_followed_to_its_end(self):
        start = git_in(self.repo, "rev-parse", "main")
        git_in(self.repo, "checkout", "-q", "-b", "feature")
        tree = git_in(self.repo, "write-tree")
        unchecked = last = git_in(self.repo, "commit-tree", tree, "-p", start, "-m", "unchecked")
        for n in range(105):
            now = git_in(self.repo, "commit-tree", tree, "-p", last, "-m", str(n))
            t._write_verify_receipt(self.repo, now, last, "other")
            last = now
        git_in(self.repo, "reset", "-q", "--hard", last)
        self.assertIn(unchecked[:12], self.hook("git push origin feature") or "")
        t._write_verify_receipt(self.repo, unchecked, start, "other")
        self.assertIsNone(self.hook("git push origin feature"))

    def test_a_later_failing_verify_removes_the_receipt(self):
        self.verify_main()
        self.assertIsNone(self.hook("git push origin main"))
        r = t.verify(self.fx["base"], self.fx["head"], kind="other", test_command="exit 1", repo=str(self.repo))
        self.assertEqual(r["verdict"], "fail", r)
        self.assertIsNotNone(self.hook("git push origin main"))

    def test_explicit_refspecs_are_checked_not_head(self):
        self.verify_main()
        other = self.unverified_branch()
        for cmd in ("git push origin other", "git push origin other:main", "git push origin +other:refs/heads/x",
                    f"git push origin {other}:refs/heads/main", "git push origin main other",
                    "git push -u origin other"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.hook(cmd), cmd)
        for cmd in ("git push origin main", "git push origin main:release", "git push origin HEAD", "git push"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hook(cmd), cmd)
        # Checked out on the unverified branch, pushing the verified one is fine; the default push is not.
        git_in(self.repo, "checkout", "-q", "other")
        self.assertIsNone(self.hook("git push origin main"))
        self.assertIsNotNone(self.hook("git push"))
        self.assertIsNotNone(self.hook("git push origin HEAD"))

    def test_tags_deletes_and_dry_runs_are_not_gated(self):
        git_in(self.repo, "tag", "v1")
        git_in(self.repo, "tag", "-a", "v2", "-m", "two")
        for cmd in ("git push origin v1", "git push origin v2", "git push --tags", "git push origin --tags",
                    "git push origin refs/tags/v1", "git push origin tag v1", "git push origin v1:refs/tags/v1",
                    "git push --delete origin feat", "git push origin --delete feat", "git push -d origin feat",
                    "git push origin :feat", "git push -fn origin main", "git push -nf", "git push --dry-run",
                    "git push -n"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hook(cmd), cmd)

    def test_gh_pr_create_and_new_check_the_head_branch(self):
        self.verify_main()
        self.unverified_branch()
        self.assertIsNone(self.hook("gh pr create --fill"))
        self.assertIsNone(self.hook("gh pr new --fill"))
        self.assertIsNotNone(self.hook("gh pr create --head other --fill"))
        self.assertIsNotNone(self.hook("gh pr new -H other --fill"))
        self.assertIsNotNone(self.hook("gh pr create --head=other"))
        git_in(self.repo, "checkout", "-q", "other")
        self.assertIsNotNone(self.hook("gh pr new --fill"))
        self.assertIsNone(self.hook("gh pr create --head main --fill"))

    def test_the_denial_says_what_to_verify_and_who_can_turn_it_off(self):
        reason = self.hook("git push origin main")
        self.assertIn(self.fx["head"][:9], reason)
        self.assertIn("branch point", reason)
        self.assertIn("other", reason)
        self.assertIn("new commit", reason)
        self.assertNotIn("PROOFMARK_OFF=push_gate to opt out", reason)
        self.assertIn("owner", reason)
        self.assertIn("settings", reason)
        # A dirty tree before any verify isn't "after verification".
        (self.repo / "src" / "app.py").write_text("# edited\n", encoding="utf-8")
        reason = self.hook("git push origin main")
        self.assertIn("uncommitted", reason)
        self.assertNotIn("after verification", reason)

    def test_heredoc_bodies_are_not_commands(self):
        self.assertIsNone(self.hook("cat > notes.txt <<'EOF'\ngit push origin main\nEOF"))
        self.assertIsNone(self.hook("cat > notes.txt <<-EOF\n\tgit push origin main\n\tEOF\necho done"))
        self.assertIsNotNone(self.hook("cat > notes.txt <<'EOF'\nhello\nEOF\ngit push origin main"))

    def test_cd_in_a_subshell_does_not_change_the_later_folder(self):
        plain = Path(tempfile.mkdtemp(prefix="proofmark-plain-"))
        self.addCleanup(shutil.rmtree, plain, True)
        self.assertIsNotNone(self.hook(f"(cd '{plain}') && git push origin main"))
        self.assertIsNotNone(self.hook(f"(cd '{plain}'; ls) ; git push origin main"))
        self.assertIsNone(self.hook(f"(cd '{plain}' && git push origin main)"))

    def test_the_gate_never_writes_the_index(self):
        self.verify_main()
        index = self.repo / ".git" / "index"
        before = index.stat().st_mtime_ns
        app = self.repo / "src" / "app.py"
        st = app.stat()
        os.utime(app, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))  # stat changed, content not
        self.assertIsNone(self.hook("git push origin main"))
        self.assertEqual(index.stat().st_mtime_ns, before)

    def test_each_git_call_has_a_short_timeout(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("bash_guard_under_test", HOOK)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        seen = []
        real = subprocess.run

        def fake(*a, **kw):
            seen.append(kw.get("timeout"))
            return real(*a, **kw)

        mod.subprocess.run = fake
        try:
            mod._run_git(str(self.repo), "rev-parse", "HEAD")
        finally:
            mod.subprocess.run = real
        self.assertTrue(seen and all(x is not None and x <= 2 for x in seen), seen)

    def load_hook(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("bash_guard_unsure", HOOK)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_redirections_and_expansions_are_not_refspecs(self):
        self.verify_main()
        for cmd in ("git push -u origin main 2>&1", "git push -u origin main 2>&1 | tail -5",
                    "git push origin main > /tmp/proofmark-out.txt", "git push origin main >log 2>&1",
                    "git push origin main &>/dev/null", "git push origin main 2> err.txt"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hook(cmd), cmd)
        # A glob, or a name that isn't a commit here, is let through.
        self.unverified_branch()
        git_in(self.repo, "checkout", "-q", "other")
        for cmd in ("git push origin 'refs/heads/*:refs/heads/*'", "git push origin no-such-branch"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hook(cmd), cmd)
        # Redirections don't hide a refspec that is checked, with or without a space before them.
        for cmd in ("git push origin other 2>&1 | tail -5", "git push origin other>/dev/null",
                    "git push origin other&>/dev/null"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.hook(cmd), cmd)
        git_in(self.repo, "branch", "m2", "other")
        for cmd in ("git push origin m2>/dev/null", "git push origin m2&>/dev/null", "git push origin m2 2>/dev/null"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.hook(cmd), cmd)

    def test_a_refspec_from_a_substitution_or_variable_is_checked_as_head(self):
        self.verify_main()
        self.unverified_branch()
        git_in(self.repo, "checkout", "-q", "other")
        subs = ('git push -u origin $(git branch --show-current)', 'git push -u origin "$(git branch --show-current)"',
                "git push -u origin `git branch --show-current`", 'git push origin "$(git rev-parse --abbrev-ref HEAD)"',
                'git push origin "$BR"', "git push origin $BR:refs/heads/other")
        for cmd in subs:
            with self.subTest(cmd=cmd, head="unverified"):
                self.assertIsNotNone(self.hook(cmd), cmd)
        # The remote already has HEAD at that commit: nothing is sent.
        git_in(self.repo, "update-ref", "refs/remotes/origin/other", "other")
        git_in(self.repo, "remote", "add", "origin", str(self.repo / "no-such-remote"))
        git_in(self.repo, "branch", "-q", "--set-upstream-to=origin/other")
        for cmd in subs:
            with self.subTest(cmd=cmd, head="already on the remote"):
                self.assertIsNone(self.hook(cmd), cmd)
        # On the verified branch, they pass.
        git_in(self.repo, "checkout", "-q", "main")
        for cmd in subs:
            with self.subTest(cmd=cmd, head="verified"):
                self.assertIsNone(self.hook(cmd), cmd)

    def test_a_pull_request_is_checked_even_when_the_branch_is_pushed(self):
        other = self.unverified_branch()
        git_in(self.repo, "checkout", "-q", "other")
        git_in(self.repo, "update-ref", "refs/remotes/origin/other", other)
        git_in(self.repo, "remote", "add", "origin", str(self.repo / "no-such-remote"))
        git_in(self.repo, "branch", "-q", "--set-upstream-to=origin/other")
        for cmd in ("gh pr create --fill", "gh pr create --base main", "gh pr new --fill",
                    "gh pr create --head other --fill"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.hook(cmd), cmd)

    def test_heredocs_inside_command_substitutions(self):
        self.verify_main()
        self.unverified_branch()
        # Wrongful pass: the apostrophe inside the heredoc must not swallow the push after it.
        self.assertIsNotNone(self.hook(
            "git commit -m \"$(cat <<'EOF'\nFix the \"it's broken\" message\nEOF\n)\" && git push origin other"))
        # Wrongful block: a push quoted in a pull request's body isn't a command.
        self.assertIsNone(self.hook(
            "gh pr create --title \"t\" --body \"$(cat <<'EOF'\nBefore, \"`git push origin other`\" was "
            "refused.\nEOF\n)\""))
        self.assertIsNone(self.hook("echo \"$(cat <<EOF\nrun git push origin other later\nEOF\n)\""))
        # Arithmetic shifts aren't heredocs: the rest of the command is still read.
        self.assertIsNotNone(self.hook("echo $((1<<2))\ngit push origin other"))
        # Without a closing line it isn't a heredoc.
        self.assertIsNotNone(self.hook("cat <<EOF\ngit push origin other"))

    def test_git_failures_and_timeouts_let_the_push_through(self):
        self.verify_main()
        real = None

        def failing(which, rc):
            def run(cwd, *args):
                if args[:len(which)] == which:
                    return rc, ""
                return real(cwd, *args)
            return run

        for which, rc in ((("merge-base", "--is-ancestor"), None), (("merge-base", "--is-ancestor"), 128),
                          (("rev-parse", "--verify"), None), (("rev-parse", "--verify"), 128),
                          (("show-ref",), None)):
            with self.subTest(which=which, rc=rc):
                mod = self.load_hook()
                real = mod._run_git
                mod._run_git = failing(which, rc)
                # main's receipt is fine; git failing to answer must not turn into a refusal.
                self.assertIsNone(mod._check_push_gate(str(self.repo), "git push", push_args=["origin", "main"]))
        # The documented "no" still refuses: an unrelated base, merge-base exit 1.
        mod = self.load_hook()
        real = mod._run_git
        mod._run_git = failing(("merge-base", "--is-ancestor"), 1)
        self.assertIsNotNone(mod._check_push_gate(str(self.repo), "git push", push_args=["origin", "main"]))

    def test_a_dirty_tree_matters_only_when_head_is_sent(self):
        self.verify_main()
        self.unverified_branch("feat2")
        git_in(self.repo, "checkout", "-q", "feat2")
        r = t.verify(self.fx["head"], git_in(self.repo, "rev-parse", "HEAD"), kind="other",
                     test_command=self.fx["test_command"], repo=str(self.repo))
        self.assertEqual(r["verdict"], "pass", r)
        git_in(self.repo, "checkout", "-q", "main")
        (self.repo / "src" / "app.py").write_text("# edited\n", encoding="utf-8")
        self.assertIsNone(self.hook("git push origin feat2"))
        self.assertIn("uncommitted", self.hook("git push origin main"))

    def test_a_branch_already_on_the_remote_sends_nothing(self):
        other = self.unverified_branch()
        git_in(self.repo, "update-ref", "refs/remotes/origin/other", other)
        self.assertIsNone(self.hook("git push origin other"))
        self.assertIsNotNone(self.hook("git push origin other:release"))

    def test_gh_repo_flag_with_equals_is_gated(self):
        self.assertIsNotNone(self.hook("gh --repo=o/r pr create --fill"))
        self.assertIsNotNone(self.hook("gh -Ro/r pr create --fill"))
        self.assertIsNotNone(self.hook("gh --repo o/r pr create --fill"))

    def test_the_gates_skill_says_to_verify_before_pushing(self):
        skill = (ROOT / "skills" / "gates" / "SKILL.md").read_text(encoding="utf-8")
        finishing = " ".join(skill.split("## At \"finishing a development branch\"", 1)[1].split())
        for words in ("`verify`", "final commit", "branch point", "push", "pull request", "new commit"):
            self.assertIn(words, finishing)


class HookFailOpenAndWiring(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="proofmark-bg-misc-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_bad_input_and_non_bash_tool_fail_open(self):
        self.assertIsNone(run_bash_hook("", self.tmp, self.tmp, raw="not json"))
        self.assertIsNone(run_bash_hook("", self.tmp, self.tmp, raw=json.dumps({"tool_name": "Bash", "tool_input": "x"})))
        self.assertIsNone(run_bash_hook("git push", self.tmp, self.tmp, tool_name="Agent"))

    def test_hooks_json_registers_bash_guard_and_fails_open(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        entries = hooks["hooks"]["PreToolUse"]
        bash_entries = [e for e in entries if e.get("matcher") == "Bash"]
        self.assertEqual(len(bash_entries), 1, entries)
        command = bash_entries[0]["hooks"][0]["command"]
        self.assertIn("bash_guard.py", command)
        for root in ("", "/nonexistent-plugin-root"):
            env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PLUGIN_ROOT"}
            if root:
                env["CLAUDE_PLUGIN_ROOT"] = root
            r = subprocess.run(["sh", "-c", command], input="{}", capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual((r.returncode, r.stdout), (0, ""), (root, r.stderr))


class PushGateBranchPoint(unittest.TestCase):
    """The base the gate tells you to verify from is where the branch leaves the branch its pull requests go into
    (git.pr_base, or gh pr create's --base), not always the default branch: in a repo whose PRs go into dev, a base
    on main pulls every dev-only change into the range."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="proofmark-branch-point-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        origin, self.repo = self.tmp / "origin.git", self.tmp / "app"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(self.repo)], check=True, capture_output=True)
        for k, v in (("user.email", "t@example.com"), ("user.name", "t"), ("commit.gpgsign", "false")):
            git_in(self.repo, "config", k, v)
        (self.repo / ".proofmark.toml").write_text("", encoding="utf-8")
        git_in(self.repo, "add", ".")
        git_in(self.repo, "commit", "-qm", "start")
        git_in(self.repo, "push", "-q", "origin", "main")
        git_in(self.repo, "checkout", "-qb", "dev")
        for i in range(3):  # dev is ahead of main
            (self.repo / f"dev{i}.txt").write_text(str(i), encoding="utf-8")
            git_in(self.repo, "add", ".")
            git_in(self.repo, "commit", "-qm", f"dev {i}")
        git_in(self.repo, "push", "-q", "origin", "dev")
        self.dev = git_in(self.repo, "rev-parse", "origin/dev")
        self.main = git_in(self.repo, "rev-parse", "origin/main")
        git_in(self.repo, "checkout", "-qb", "claude/feat", "origin/dev")
        (self.repo / "feat.txt").write_text("x", encoding="utf-8")
        git_in(self.repo, "add", ".")
        git_in(self.repo, "commit", "-qm", "feat")
        self.receipts = self.tmp / "receipts"

    def hook(self, cmd):
        return deny_reason(run_bash_hook(cmd, self.repo, self.receipts))

    def set_pr_base(self, branch):
        (self.repo / ".proofmark.toml").write_text(f'[git]\npr_base = "{branch}"\n', encoding="utf-8")
        git_in(self.repo, "commit", "-qam", "pr_base")

    def test_without_a_pr_base_it_is_where_the_branch_leaves_the_default_branch(self):
        reason = self.hook("git push -u origin claude/feat")
        self.assertIn(f"{self.main[:12]}, where it leaves origin/main", reason)

    def test_with_git_pr_base_it_is_where_the_branch_leaves_that_branch(self):
        self.set_pr_base("dev")
        reason = self.hook("git push -u origin claude/feat")
        self.assertIn(f"{self.dev[:12]}, where it leaves origin/dev", reason)
        self.assertNotIn(self.main[:12], reason)

    def test_gh_pr_create_base_wins(self):
        for cmd in ("gh pr create --base dev --fill", "gh pr create -B dev --fill", "gh pr create --base=dev"):
            reason = self.hook(cmd)
            self.assertIn(f"{self.dev[:12]}, where it leaves origin/dev", reason, cmd)

    def test_a_pr_base_the_remote_lacks_falls_back_to_the_default_branch(self):
        self.set_pr_base("nope")
        self.assertIn("where it leaves origin/main", self.hook("git push -u origin claude/feat"))


if __name__ == "__main__":
    unittest.main()
