"""Tests for the planning tools: verify_plan (which findings go to verifiers) and status_digest (the work's state in
one short read). Temporary git repositories, metrics logs and job folders only; the user's are never read.
Run: `python -m unittest tests/test_planning.py` with the project's dependencies installed."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp import Client  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from proofmark_mcp import config as rc  # noqa: E402
from proofmark_mcp import delegate as d  # noqa: E402
from proofmark_mcp import planning as p  # noqa: E402
from proofmark_mcp import tools as t  # noqa: E402
from proofmark_mcp.server import build_main_server  # noqa: E402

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


def ids(pred, n, prefix="b"):
    """n finding ids for which pred(audit_pick(id)) holds, for findings in a.py with no line and no salt."""
    out, i = [], 0
    while len(out) < n:
        x = f"{prefix}{i}"
        if pred(p.audit_pick(x, "a.py")):
            out.append(x)
        i += 1
    return out


def finding(fid, file="a.py", severity="backlog", **kw):
    return {"id": fid, "file": file, "severity": severity, "will_fix": False, **kw}


NO_HISTORY = {"audited": 0, "rejected": 0}
SEASONED = {"audited": 50, "rejected": 0}  # past the warm-up, a low rate: targeted, with skipping


class VerifyPlan(unittest.TestCase):
    def plan(self, findings, history=SEASONED, **kw):
        return p.verify_plan(findings, audit_history=history, **kw)

    def test_short_ids_reused_every_round_are_each_audited_about_one_in_five(self):
        # reviewers number findings 1..N in every round; the id alone would pick the same few labels for ever
        short = [str(i) for i in range(1, 6)]
        rounds = [f"feature/x#{r}" for r in range(1, 401)]
        picks = {x: sum(p.audit_pick(x, "a.py", None, s) for s in rounds) for x in short}
        for x, n in picks.items():
            self.assertTrue(40 < n < 120, (x, n))  # about 80 of 400
        audited = [self.plan([finding(x) for x in short], salt=s)["audit"] for s in rounds[:40]]
        self.assertTrue(any(audited))
        self.assertEqual({x for a in audited for x in a}, set(short))
        # the same finding in the same round is picked the same way every time
        self.assertEqual(self.plan([finding(x) for x in short], salt="r#1")["audit"],
                         self.plan([finding(x) for x in short], salt="r#1")["audit"])
        # file and line count too: id 1 in twenty files isn't one label picked or not
        self.assertTrue(0 < sum(p.audit_pick("1", f"f{i}.py") for i in range(40)) < 40)
        with self.assertRaises(ToolError):
            self.plan([finding("1")], salt=3)

    def test_no_backlog_is_skipped_until_fifty_have_been_audited(self):
        fs = [finding(str(i)) for i in range(1, 11)] + [finding("g", severity="gating", artifact="t.py")]
        for history in (NO_HISTORY, {"audited": 49, "rejected": 0}):
            r = self.plan(fs, history)
            self.assertTrue(r["warming_up"], history)
            self.assertEqual(r["mode"], "targeted")
            self.assertEqual(r["skipped"], [])
            self.assertEqual(sorted(r["audit"]), sorted(str(i) for i in range(1, 11)))
            self.assertEqual(r["auto_accepted"], ["g"])  # an artifact still accepts a gating finding
            self.assertIn("50", r["mode_why"])
        r = self.plan(fs, SEASONED)
        self.assertFalse(r["warming_up"])
        self.assertTrue(r["skipped"])
        with mock.patch.object(t, "audit_rejection_rate", create=True, side_effect=ToolError("no log")):
            r = p.verify_plan(fs)  # no history at all is a warm-up too
        self.assertTrue(r["warming_up"])
        self.assertEqual(r["skipped"], [])

    def test_security_classes_count_as_security(self):
        for cat in ("ACC", "enc", "IN", "out", "Net", "CFG", "sec", "security"):
            r = self.plan([finding("s", severity="gating", category=cat, confidence="low", artifact="r.sh"),
                           finding("g", severity="gating")])
            self.assertEqual(r["batches"], [["s"], ["g"]], cat)
            self.assertEqual(r["auto_accepted"], [], cat)
        r = self.plan([finding("d", severity="gating", category="DATA", confidence="low", artifact="r.sh")])
        self.assertEqual(r["auto_accepted"], ["d"])  # not a security class: the artifact rule

    def test_spellings_of_one_path_are_one_file(self):
        fs = ([finding("a1", "src/a.py", "gating")] + [finding(f"b{i}", "b.py", "gating") for i in range(7)]
              + [finding("a2", "./src/a.py", "gating"), finding("a3", "src\\a.py", "gating")])
        r = self.plan(fs)
        self.assertEqual(r["batches"][0], ["a1", "a2", "a3"])
        self.assertEqual(r["batches"][1], [f"b{i}" for i in range(7)])

    def test_gating_without_an_artifact_is_verified_and_with_one_is_accepted(self):
        r = self.plan([finding("g1", severity="gating"), finding("g2", severity="gating", artifact="tests/test_x.py")])
        self.assertEqual(r["batches"], [["g1"]])
        self.assertEqual(r["auto_accepted"], ["g2"])
        self.assertEqual(r["mode"], "targeted")
        self.assertIn("artifact", r["why"]["g2"])

    def test_a_repro_of_none_is_no_artifact(self):
        # review-round.md's repro column says `none` when there is no repro: that must not skip the verifier.
        fs = [finding(f"g{i}", severity="gating", artifact=art) for i, art in enumerate(["none", "None", " n/a ", "-"])]
        r = self.plan(fs)
        self.assertEqual(r["auto_accepted"], [])
        self.assertEqual(sorted(sum(r["batches"], [])), ["g0", "g1", "g2", "g3"])

    def test_confidence_alone_never_accepts(self):
        r = self.plan([finding("g1", severity="gating", confidence="high")])
        self.assertEqual(r["batches"], [["g1"]])
        self.assertEqual(r["auto_accepted"], [])

    def test_a_backlog_finding_a_fixer_acts_on_is_verified(self):
        [x] = ids(lambda a: not a, 1)
        r = self.plan([finding(x, will_fix=True)])
        self.assertEqual(r["batches"], [[x]])
        self.assertEqual(r["audit"], [])

    def test_backlog_is_audited_one_in_five_and_the_rest_skipped(self):
        picked, not_picked = ids(bool, 2), ids(lambda a: not a, 3)
        r = self.plan([finding(x) for x in picked + not_picked])
        self.assertEqual(r["audit"], picked)
        self.assertEqual(r["audit_batches"], [picked])
        self.assertEqual(r["skipped"], not_picked)
        self.assertEqual(r["batches"], [])
        self.assertEqual(r["verifiers"], 1)
        # a backlog finding with an artifact that isn't audited is accepted, not skipped
        r = self.plan([finding(not_picked[0], artifact="shot.png")])
        self.assertEqual(r["auto_accepted"], [not_picked[0]])

    def test_the_audit_pick_is_deterministic_and_about_one_in_five(self):
        sample = [f"finding-{i}" for i in range(2000)]
        first = [p.audit_pick(x) for x in sample]
        self.assertEqual(first, [p.audit_pick(x) for x in sample])
        self.assertTrue(300 < sum(first) < 500, sum(first))

    def test_a_low_confidence_gating_security_finding_is_always_alone(self):
        fs = [finding("s1", severity="gating", category="security", confidence="low", artifact="repro.sh"),
              finding("g1", severity="gating"), finding("g2", severity="gating")]
        r = self.plan(fs)
        self.assertEqual(r["batches"], [["s1"], ["g1", "g2"]])
        self.assertNotIn("s1", r["auto_accepted"])
        r = self.plan(fs, {"audited": 20, "rejected": 10})  # full mode too
        self.assertEqual(r["batches"], [["s1"], ["g1", "g2"]])
        # medium confidence, or backlog: the ordinary rules
        r = self.plan([finding("s2", severity="gating", category="security", confidence="medium"),
                       finding("g3", severity="gating")])
        self.assertEqual(r["batches"], [["s2", "g3"]])

    def test_batches_keep_a_file_together_and_hold_at_most_eight(self):
        fs = ([finding(f"a{i}", "a.py", "gating") for i in range(10)] + [finding(f"b{i}", "b.py", "gating")
                                                                          for i in range(3)]
              + [finding(f"c{i}", "c.py", "gating") for i in range(4)])
        r = self.plan(fs)
        self.assertTrue(all(len(b) <= p.BATCH_MAX for b in r["batches"]))
        self.assertEqual(sorted(x for b in r["batches"] for x in b), sorted(f["id"] for f in fs))
        self.assertEqual(r["batches"][0], [f"a{i}" for i in range(8)])
        for prefix in ("b", "c"):  # a small file's findings stay in one batch
            holding = [b for b in r["batches"] if any(x.startswith(prefix) for x in b)]
            self.assertEqual(len(holding), 1, prefix)
        self.assertEqual(len(r["batches"]), 3)  # 8 | 2 + 3 | 4: small files share a batch

    def test_full_mode_after_a_high_audited_rejection_rate(self):
        picked = ids(bool, 1)
        fs = [finding("g1", severity="gating", artifact="t.py"), finding(picked[0]),
              finding(ids(lambda a: not a, 1, "zz")[0])]
        r = self.plan(fs, {"audited": 10, "rejected": 2})
        self.assertEqual(r["mode"], "full")
        self.assertEqual(r["auto_accepted"], [])
        # the audit sample is still named, so its verdicts are logged and the rate can come back down
        self.assertEqual(r["audit"], picked)
        self.assertEqual(r["audit_batches"], [picked])
        self.assertEqual(r["skipped"], [])
        self.assertEqual(sorted(x for b in r["batches"] + r["audit_batches"] for x in b), sorted(f["id"] for f in fs))
        self.assertIn("20%", r["mode_why"])
        self.assertIn("audit", r["next"])
        for history in ({"audited": 10, "rejected": 1}, {"audited": 9, "rejected": 9}):  # 10% exactly; too few
            self.assertEqual(self.plan(fs, history)["mode"], "targeted", history)

    def test_history_comes_from_the_metrics_helper_when_not_given(self):
        fs = [finding("g1", severity="gating", artifact="t.py")]
        with mock.patch.object(t, "audit_rejection_rate", create=True,
                               return_value={"audited": 12, "rejected": 3, "rate": 0.25}) as helper:
            r = p.verify_plan(fs, repo=None)
        helper.assert_called_once_with(None)
        self.assertEqual(r["mode"], "full")
        self.assertEqual(r["audit_history"], {"audited": 12, "rejected": 3})
        # a helper that answers nonsense or fails any way at all means no history, never a failed plan, and since the
        # history couldn't be read, nothing is skipped on it: every finding is verified
        for answer in ({"audited": 10, "rejected": 15}, {"audited": -1, "rejected": 0}, {"audited": "x"}, ["no"]):
            with mock.patch.object(t, "audit_rejection_rate", create=True, return_value=answer):
                r = p.verify_plan(fs)
            self.assertIsNone(r["audit_history"], answer)
            self.assertEqual(r["mode"], "full", answer)
        for err in (PermissionError("denied"), KeyError("audited"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")):
            with mock.patch.object(t, "audit_rejection_rate", create=True, side_effect=err):
                r = p.verify_plan(fs)
            self.assertIsNone(r["audit_history"], err)
            self.assertIn(type(err).__name__, r["mode_why"])
            self.assertEqual(r["mode"], "full", err)

    def test_a_log_the_helper_couldnt_read_is_not_a_clean_log(self):
        # audit_rejection_rate answers a bad line with zero counts and a note: that is "couldn't read", not
        # "nothing audited", and must not turn full mode off.
        tmp = Path(tempfile.mkdtemp(prefix="plan-log-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        log = tmp / "metrics.jsonl"
        log.write_text(json.dumps({"kind": "round", "change": "c", "round": 1, "gating": 0, "other": 0,
                                   "audited": 50, "audit_rejected": 25}) + "\n" + '{"kind": "rou\n',
                       encoding="utf-8")
        with mock.patch.dict(os.environ, {"PROOFMARK_METRICS_LOG": str(log), "PROOFMARK_REPO": ""}):
            self.assertIn("note", t.audit_rejection_rate())
            r = p.verify_plan([finding("g1", severity="gating", artifact="t.py")])
        self.assertEqual(r["mode"], "full")
        self.assertEqual(r["auto_accepted"], [])
        self.assertEqual(r["batches"], [["g1"]])
        self.assertIn("isn't JSON", r["mode_why"])
        self.assertIn("isn't JSON", r["history_source"])

    def test_the_warm_up_and_rate_can_count_one_reviewer_model(self):
        tmp = Path(tempfile.mkdtemp(prefix="plan-model-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        log = tmp / "metrics.jsonl"
        log.write_text(json.dumps({"kind": "round", "change": "c", "round": 1, "gating": 0, "other": 0,
                                   "model": "opus", "audited": 60, "audit_rejected": 0}) + "\n", encoding="utf-8")
        picked, not_picked = ids(bool, 1), ids(lambda a: not a, 3)
        fs = [finding(x) for x in picked + not_picked]
        with mock.patch.dict(os.environ, {"PROOFMARK_METRICS_LOG": str(log), "PROOFMARK_REPO": ""}):
            seasoned = p.verify_plan(fs, model="Opus")
            new = p.verify_plan(fs, model="sonnet")
            together = p.verify_plan(fs)
        self.assertFalse(seasoned["warming_up"])
        self.assertEqual(seasoned["skipped"], not_picked)
        # a model with no audits of its own is warmed up, whatever other models have behind them
        self.assertTrue(new["warming_up"])
        self.assertEqual(new["skipped"], [])
        self.assertIn("sonnet", new["history_source"])
        self.assertFalse(together["warming_up"])
        with self.assertRaises(ToolError):
            p.verify_plan(fs, model=3)

    def test_security_follows_the_projects_risk_classes(self):
        tmp = Path(tempfile.mkdtemp(prefix="plan-risk-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        git(tmp, "init", "-q")
        (tmp / ".proofmark.toml").write_text('[review]\nrisk_classes = ["ACC", "DATA"]\n', encoding="utf-8")
        rc.clear_cache()
        net = finding("n", severity="gating", category="NET", confidence="low", artifact="r.sh")
        data = finding("d", severity="gating", category="DATA", confidence="low", artifact="r.sh")
        cfg = finding("c", severity="gating", category="CFG", confidence="low", artifact="r.sh")
        r = p.verify_plan([net, data, cfg], repo=str(tmp), audit_history=SEASONED)
        self.assertEqual(r["auto_accepted"], ["n"])  # NET isn't one of this project's risk classes
        self.assertEqual(r["batches"], [["d"], ["c"]])  # DATA is; CFG always counts

    def test_no_metrics_helper_means_no_history(self):
        fs = [finding("g1", severity="gating", artifact="t.py")]
        with mock.patch.object(t, "audit_rejection_rate", create=True, side_effect=ToolError("log.jsonl:3 isn't JSON")):
            r = p.verify_plan(fs)
        self.assertEqual(r["mode"], "full")  # a log that can't be read verifies everything
        self.assertIn("isn't JSON", r["mode_why"])
        self.assertEqual(r["auto_accepted"], [])
        saved = getattr(t, "audit_rejection_rate", None)
        if saved is not None:
            delattr(t, "audit_rejection_rate")
        try:
            r = p.verify_plan(fs)
        finally:
            if saved is not None:
                t.audit_rejection_rate = saved
        self.assertEqual(r["mode"], "targeted")
        self.assertIsNone(r["audit_history"])
        self.assertEqual(r["auto_accepted"], ["g1"])

    def test_bad_findings_are_refused(self):
        bad = [
            "nope", [42], [{"file": "a.py", "severity": "gating"}],
            [finding("x"), finding("x")],
            [{"id": "x", "severity": "gating"}],
            [finding("x", severity="major")],
            [finding("x", confidence="sure")],
            [finding("x", artifact=3)],
            [finding("x", will_fix="yes")],
            [finding("x", line=-1)],
        ]
        for fs in bad:
            with self.subTest(findings=fs), self.assertRaises(ToolError):
                self.plan(fs)
        for history in ("x", {"audited": 2, "rejected": 3}, {"audited": "many"}):
            with self.subTest(history=history), self.assertRaises(ToolError):
                self.plan([finding("x")], history)

    def test_every_id_has_a_reason(self):
        fs = [finding(f"f{i}", severity=("gating" if i % 2 else "backlog"), artifact=("t" if i % 3 == 0 else None))
              for i in range(20)]
        r = self.plan(fs)
        self.assertEqual(set(r["why"]), {f["id"] for f in fs})
        placed = [x for b in r["batches"] for x in b] + r["auto_accepted"] + r["audit"] + r["skipped"]
        self.assertEqual(sorted(placed), sorted(f["id"] for f in fs))  # each in exactly one place


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class FakeCfg:
    """The real config with [experiments] answered, so the digest's switch list is tested before the schema has it."""

    def __init__(self, real, experiments):
        self._real, self._exp = real, experiments

    def get(self, key, *default):
        if key == "experiments":
            return dict(self._exp)
        return self._real.get(key, *default)

    def __getattr__(self, name):
        return getattr(self._real, name)


class StatusDigest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="digest-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        origin = self.tmp / "origin.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        self.repo = self.tmp / "work"
        git(self.tmp, "clone", "-q", str(origin), str(self.repo))
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "checkout", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "a")
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "checkout", "-q", "-b", "feature/x")
        git(self.repo, "push", "-q", "-u", "origin", "feature/x")
        for i in range(2):
            (self.repo / f"b{i}.txt").write_text("b\n", encoding="utf-8")
            git(self.repo, "add", ".")
            git(self.repo, "commit", "-q", "-m", f"b{i}")
        (self.repo / "dirty1.txt").write_text("x\n", encoding="utf-8")
        (self.repo / "a.txt").write_text("changed\n", encoding="utf-8")
        rc.clear_cache()
        env = {"PROOFMARK_METRICS_LOG": str(self.tmp / "metrics.jsonl"),
               "PROOFMARK_DELEGATE_DIR": str(self.tmp / "jobs"), "PROOFMARK_REPO": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_digest_has_the_state(self):
        name = rc.load(self.repo).get("project.name")
        with open(self.tmp / "metrics.jsonl", "w", encoding="utf-8") as f:
            for rec in ({"kind": "round", "change": "feature/x", "round": 1, "gating": 3, "other": 1, "project": name,
                         "at": "2026-12-01T00:00:00+00:00"},
                        {"kind": "round", "change": "feature/x", "round": 2, "gating": 0, "other": 2, "project": name,
                         "tier": "standard", "action": "stop", "at": "2026-12-02T00:00:00+00:00"},
                        {"kind": "round", "change": "other", "round": 5, "gating": 9, "other": 0, "project": name,
                         "at": "2026-12-03T00:00:00+00:00"}):
                f.write(json.dumps(rec) + "\n")
        git(self.repo, "worktree", "add", "-q", "-b", "lane/one", str(self.tmp / "wt1"))
        elsewhere = self.tmp / "other-project"
        elsewhere.mkdir()
        running = {"20261205-120000-abcdef": {"branch": "agy/slice", "kind": "change",
                                              "started_at": "2026-12-05T12:00:00"},  # names no repository: kept
                   "20261205-120100-abcdef": {"branch": "agy/ours", "repo": str(self.tmp / "wt1")},  # a worktree
                   "20261205-120200-abcdef": {"branch": "agy/theirs", "repo": str(elsewhere)}}  # another project
        for job, meta in running.items():
            jd = self.tmp / "jobs" / job
            jd.mkdir(parents=True)
            d.write_json(jd / "job.json", meta)
            d.write_json(jd / "runner.pid", d.ident(os.getpid()))
        done = self.tmp / "jobs" / "20261205-110000-abcdef"
        done.mkdir()
        d.write_json(done / "job.json", {"branch": "agy/old"})
        d.write_json(done / "result.json", {"exit": 0})
        cancelled = self.tmp / "jobs" / "20261205-130000-abcdef"
        cancelled.mkdir()
        d.write_json(cancelled / "job.json", {"branch": "agy/cancelled", "repo": str(self.repo)})
        d.write_json(cancelled / "runner.pid", d.ident(os.getpid()))
        d.write_json(cancelled / "cancelled.json", {"at": "now"})
        real = rc.load
        with mock.patch.object(p.rc, "load", lambda r: FakeCfg(real(r), {"verify_plan": True, "cheap_fix": False})):
            s = p.status_digest(str(self.repo))
        self.assertEqual(s["branch"], "feature/x")
        self.assertEqual(s["origin"], {"against": "origin/feature/x", "ahead": 2, "behind": 0})
        self.assertEqual(s["dirty_files"], 2)
        self.assertEqual(s["worktrees"]["count"], 2)
        self.assertIn("lane/one", s["worktrees"]["branches"])
        self.assertEqual([j["branch"] for j in s["running_jobs"]], ["agy/ours", "agy/slice"])
        self.assertEqual(s["change"], "feature/x")
        self.assertEqual(s["last_round"]["round"], 2)
        self.assertEqual((s["last_round"]["tier"], s["last_round"]["action"]), ("standard", "stop"))
        self.assertEqual(s["experiments_on"], ["verify_plan"])
        self.assertTrue(s["trusted"])
        self.assertLessEqual(len(json.dumps(s)), p.DIGEST_MAX_CHARS)

    def test_no_upstream_no_log_no_jobs(self):
        git(self.repo, "checkout", "-q", "-b", "local-only")
        s = p.status_digest(str(self.repo))
        self.assertIsNone(s["origin"])
        self.assertIsNone(s["last_round"])
        self.assertEqual(s["running_jobs"], [])
        self.assertEqual(s["experiments_on"], [])

    def test_a_broken_metrics_log_is_noted_not_fatal(self):
        (self.tmp / "metrics.jsonl").write_text("{not json\n", encoding="utf-8")
        s = p.status_digest(str(self.repo))
        self.assertIsNone(s["last_round"])
        self.assertIn("isn't JSON", s["metrics_problem"])

    def test_many_long_worktrees_stay_under_budget(self):
        for i in range(12):
            git(self.repo, "worktree", "add", "-q", "-b", f"lane/{'x' * 120}-{i}", str(self.tmp / f"w{i}"))
        s = p.status_digest(str(self.repo))
        self.assertEqual(s["worktrees"]["count"], 13)
        self.assertLessEqual(len(json.dumps(s)), p.DIGEST_MAX_CHARS)
        self.assertEqual(s["worktrees"]["more"], 13 - len(s["worktrees"]["branches"]))

    def write_log(self, *records):
        with open(self.tmp / "metrics.jsonl", "w", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps({"kind": "round", **rec}) + "\n")

    def test_rounds_logged_by_pr_number_are_found_with_change(self):
        self.write_log({"change": "123", "round": 2, "gating": 1, "at": "2026-12-02T00:00:00+00:00"})
        self.assertIsNone(p.status_digest(str(self.repo))["last_round"])  # by branch: nothing logged
        s = p.status_digest(str(self.repo), change="123")
        self.assertEqual(s["change"], "123")
        self.assertEqual(s["last_round"]["round"], 2)
        self.assertEqual(p.status_digest(str(self.repo), change=123)["last_round"]["round"], 2)
        with self.assertRaises(ToolError):
            p.status_digest(str(self.repo), change=" ")

    def test_the_highest_round_wins_and_bad_round_numbers_are_left_out(self):
        self.write_log({"change": "feature/x", "round": 3, "gating": 1, "at": "2026-12-01T00:00:00+00:00"},
                       {"change": "feature/x", "round": 1, "gating": 7, "at": "2026-12-03T00:00:00+00:00"},
                       {"change": "feature/x", "round": None, "gating": 9},
                       {"change": "feature/x", "round": "4", "gating": 9})
        s = p.status_digest(str(self.repo))
        self.assertEqual((s["last_round"]["round"], s["last_round"]["gating"]), (3, 1))
        self.assertIn("2 round record(s)", s["metrics_problem"])

    def test_a_branch_name_reused_later_starts_again(self):
        # March's rounds 1-5 belong to an earlier change of the same name: metrics_round accepts a new round 1 for
        # it, and the digest and metrics_next must describe the new change, not March's round 5.
        old = [{"change": "feature/x", "round": n, "gating": 2, "classes": ["IN"], "at": f"2026-03-0{n}T00:00:00+00:00"}
               for n in range(1, 6)]
        self.write_log(*old, {"change": "feature/x", "round": 1, "gating": 0, "tier": "standard", "action": "stop",
                              "at": "2026-12-04T00:00:00+00:00"})
        s = p.status_digest(str(self.repo))
        self.assertEqual((s["last_round"]["round"], s["last_round"]["gating"]), (1, 0))
        nxt = t.metrics_next("feature/x")
        self.assertEqual([r["round"] for r in nxt["rounds"]], [1])
        self.assertTrue(nxt["next"][0].startswith("Stop: round 1"), nxt["next"])
        self.assertFalse(any("owner" in x or "Class" in x for x in nxt["next"]), nxt["next"])
        # Read later than a week after, the latest stretch still counts from its own last record.
        self.write_log(*old)
        self.assertEqual(p.status_digest(str(self.repo))["last_round"]["round"], 5)

    def test_a_running_job_behind_fifty_finished_ones_is_seen(self):
        jobs = self.tmp / "jobs"
        long = jobs / "20261201-090000-abcdef"
        long.mkdir(parents=True)
        d.write_json(long / "job.json", {"branch": "agy/long", "repo": str(self.repo)})
        d.write_json(long / "runner.pid", d.ident(os.getpid()))
        for i in range(60):
            jd = jobs / f"20261205-1{i // 60:01d}{i % 60:02d}00-abcdef"
            jd.mkdir()
            d.write_json(jd / "job.json", {"branch": f"agy/short-{i}", "repo": str(self.repo)})
            d.write_json(jd / "result.json", {"exit": 0})
        s = p.status_digest(str(self.repo))
        self.assertEqual([j["branch"] for j in s["running_jobs"]], ["agy/long"])

    def test_origin_branch_counts_without_an_upstream(self):
        git(self.repo, "checkout", "-q", "-b", "feature/y")
        git(self.repo, "push", "-q", "origin", "feature/y")  # no -u: origin/feature/y, no upstream
        (self.repo / "c.txt").write_text("c\n", encoding="utf-8")
        git(self.repo, "add", "c.txt")
        git(self.repo, "commit", "-q", "-m", "c")
        s = p.status_digest(str(self.repo))
        self.assertEqual(s["origin"], {"against": "origin/feature/y", "ahead": 1, "behind": 0})

    def test_a_detached_head_has_no_origin_or_round(self):
        self.write_log({"change": "HEAD", "round": 1, "gating": 1})
        git(self.repo, "checkout", "-q", "--detach")
        s = p.status_digest(str(self.repo))
        self.assertEqual(s["branch"], "(detached)")
        self.assertIsNone(s["origin"])
        self.assertIsNone(s["last_round"])
        self.assertIsNone(s["change"])

    def test_long_names_and_many_jobs_stay_under_budget(self):
        git(self.repo, "checkout", "-q", "-b", "b" * 140)
        (self.tmp / "metrics.jsonl").write_text("{not json\n", encoding="utf-8")
        for i in range(6):
            jd = self.tmp / "jobs" / f"20261205-12000{i}-abcdef"
            jd.mkdir(parents=True)
            d.write_json(jd / "job.json", {"branch": f"agy/{'j' * 150}-{i}", "started_at": "2026-12-05T12:00:00"})
            d.write_json(jd / "runner.pid", d.ident(os.getpid()))
        for i in range(4):
            git(self.repo, "worktree", "add", "-q", "-b", f"lane/{'w' * 120}-{i}", str(self.tmp / f"w{i}"))
        real = rc.load
        switches = {f"switch_{'s' * 80}_{i}": True for i in range(10)}
        with mock.patch.object(p.rc, "load", lambda r: FakeCfg(real(r), switches)):
            s = p.status_digest(str(self.repo))
        self.assertLessEqual(len(json.dumps(s)), p.DIGEST_MAX_CHARS)
        self.assertNotIn("over_budget", s)
        self.assertLessEqual(len(s["branch"]), p.DIGEST_CLIP)
        self.assertEqual(len(s["running_jobs"]) + s.get("running_jobs_more", 0), 6)
        self.assertEqual(len(s["experiments_on"]) + s.get("experiments_more", 0), 10)
        self.assertIn("isn't JSON", s["metrics_problem"])

    def test_without_a_repository_it_is_refused(self):
        with self.assertRaises(ToolError):
            p.status_digest(None)


class ThroughTheServer(unittest.TestCase):
    def test_both_tools_are_served_and_read_only(self):
        async def go():
            async with Client(build_main_server()) as c:
                tools = {x.name: x for x in (await c.list_tools()).tools}
                r = await c.call_tool("verify_plan", {"findings": [finding("g1", severity="gating")],
                                                      "audit_history": NO_HISTORY})
                bad = await c.call_tool("verify_plan", {"findings": [finding("g1", severity="huge")]})
            return tools, r, bad
        tools, r, bad = asyncio.run(go())
        for name in ("verify_plan", "status_digest"):
            self.assertIn(name, tools)
            self.assertTrue(tools[name].annotations.read_only_hint, name)
        self.assertFalse(r.is_error)
        self.assertEqual(r.structured_content["batches"], [["g1"]])
        self.assertTrue(bad.is_error)
        self.assertIn("severity", bad.content[0].text)


if __name__ == "__main__":
    unittest.main()
