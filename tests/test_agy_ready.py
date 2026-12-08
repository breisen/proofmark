"""Tests for hooks/agy_ready.py: can Antigravity take an implementer task now. Run:
`python -m unittest tests/test_agy_ready.py`."""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ready = load("agy_ready_under_test", "hooks/agy_ready.py")
rc = load("proofmark_config_for_agy_ready", "skills/gates/scripts/proofmark_config.py")
CLAUDE = "Claude and GPT models"


class AgyReady(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="proofmark-agyready-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.jobs = self.tmp / "jobs"
        self.jobs.mkdir()
        env = {"PROOFMARK_DELEGATE_DIR": str(self.jobs), "PROOFMARK_TRUST_FILE": str(self.tmp / "trusted.json"),
               "PROOFMARK_AGY_SKIP_PERMISSIONS": "1", "PROOFMARK_OFF": ""}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.now = time.time()
        self.settings('[delegate]\nenabled = true\n[tests]\nrun_one = "make test FILES={files}"\n', trust=True)
        self.cache()

    def settings(self, text, trust=False):
        (self.repo / ".proofmark.toml").write_text(text, encoding="utf-8")
        rc.clear_cache()
        if trust:
            rc.trust(self.repo)
            rc.clear_cache()

    def cache(self, **over):
        data = {"available": True, "models": [{"id": "x"}], "checked": self.now - 10,
                "usage": [{"group": CLAUDE, "window": "five_hour", "left_percent": 80, "resets": None},
                          {"group": CLAUDE, "window": "weekly", "left_percent": 50, "resets": None}]}
        data.update(over)
        (self.jobs / "models-cache.json").write_text(json.dumps(data), encoding="utf-8")

    def lock(self, job, age=10, timeout=600, make_job=True, ended=None):
        lock = self.jobs / "delegate.lock"
        lock.write_text(json.dumps({"job": job, "pid": 1, "t": self.now - age}), encoding="utf-8")
        os.utime(lock, (self.now - age, self.now - age))
        if make_job:
            d = self.jobs / job
            d.mkdir(exist_ok=True)
            (d / "job.json").write_text(json.dumps({"timeout_seconds": timeout}), encoding="utf-8")
            if ended:
                (d / ended).write_text("{}", encoding="utf-8")

    def can(self):
        return ready.agy_can_take(str(self.repo), self.now)

    def test_ready_when_everything_holds(self):
        self.assertEqual(self.can(), (True, ""))

    def test_not_without_delegation_or_trust(self):
        self.settings("[tests]\nrun_one = \"make test FILES={files}\"\n", trust=True)
        self.assertFalse(self.can()[0])
        self.settings('[delegate]\nenabled = true\n[tests]\nrun_one = "make other {files}"\n')  # edited: untrusted
        ok, why = self.can()
        self.assertFalse(ok)
        self.assertTrue(why)

    def test_not_without_skip_permissions(self):
        for v in ("", "0", "true", "1 ", "yes"):
            with self.subTest(v=v), mock.patch.dict(os.environ, {"PROOFMARK_AGY_SKIP_PERMISSIONS": v}):
                self.assertFalse(self.can()[0])
        with mock.patch.dict(os.environ):
            del os.environ["PROOFMARK_AGY_SKIP_PERMISSIONS"]
            self.assertFalse(self.can()[0])

    def test_not_when_turned_off(self):
        for v in ("agy_worker", "routing,agy_worker"):
            with self.subTest(v=v), mock.patch.dict(os.environ, {"PROOFMARK_OFF": v}):
                self.assertFalse(self.can()[0])
        with mock.patch.dict(os.environ, {"PROOFMARK_OFF": "routing"}):
            self.assertTrue(self.can()[0])

    def test_not_while_a_job_runs(self):
        self.lock("20261208-010101-aaaaaa", age=100, timeout=600)
        self.assertFalse(self.can()[0])
        self.lock("nojob-query", make_job=False, age=100)  # no job folder: a short query, under 600 s old
        self.assertFalse(self.can()[0])

    def test_a_stale_lock_doesnt_block(self):
        self.lock("20261208-010101-aaaaaa", age=600 + 301, timeout=600)
        self.assertTrue(self.can()[0])
        self.lock("20261208-010102-bbbbbb", age=100, timeout=600, ended="result.json")
        self.assertTrue(self.can()[0])
        self.lock("20261208-010103-cccccc", age=100, timeout=600, ended="cancelled.json")
        self.assertTrue(self.can()[0])
        self.lock("nojob-query", make_job=False, age=601)
        self.assertTrue(self.can()[0])

    def test_not_with_a_missing_corrupt_future_or_old_cache(self):
        (self.jobs / "models-cache.json").unlink()
        self.assertFalse(self.can()[0])
        (self.jobs / "models-cache.json").write_text("{not json", encoding="utf-8")
        self.assertFalse(self.can()[0])
        for over in ({"checked": self.now + 61}, {"checked": self.now - 3601}, {"checked": "now"},
                     {"checked": None}, {"available": False}, {"available": "yes"}):
            with self.subTest(over=over):
                self.cache(**over)
                self.assertFalse(self.can()[0])
        self.cache(checked=self.now - 3599)
        self.assertTrue(self.can()[0])
        self.cache(checked=self.now + 30)
        self.assertTrue(self.can()[0])

    def test_the_reason_names_the_models_cache_when_it_is_the_cause(self):
        # The routing hook logs this reason as `agy`; a cold cache is the usual cause, and the fix is the models tool.
        (self.jobs / "models-cache.json").unlink()
        ok, why = self.can()
        self.assertFalse(ok)
        self.assertIn("models cache", why)
        (self.jobs / "models-cache.json").write_text("{not json", encoding="utf-8")
        self.assertIn("models cache", self.can()[1])
        self.cache(checked=self.now - 3601)
        self.assertIn("models cache", self.can()[1])

    def test_a_usage_row_whose_window_has_reset_is_skipped(self):
        # As delegate_start does: a reading whose window has reset since says nothing about now.
        past = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 60))
        future = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now + 3600))
        self.cache(usage=[{"group": CLAUDE, "window": "five_hour", "left_percent": 0, "resets": past}])
        self.assertTrue(self.can()[0])
        self.cache(usage=[{"group": CLAUDE, "window": "five_hour", "left_percent": 0, "resets": future}])
        self.assertFalse(self.can()[0])

    def test_not_when_claude_quota_is_low(self):
        self.cache(usage=[{"group": CLAUDE, "window": "five_hour", "left_percent": 80},
                          {"group": CLAUDE, "window": "weekly", "left_percent": 19.9}])
        self.assertFalse(self.can()[0])
        self.cache(usage=[{"group": CLAUDE, "window": "weekly", "left_percent": 20}])
        self.assertTrue(self.can()[0])
        self.cache(usage=[{"group": "Gemini", "window": "weekly", "left_percent": 1}])  # no row for the group
        self.assertTrue(self.can()[0])
        self.cache(usage=[{"group": CLAUDE, "window": "weekly", "left_percent": "lots"}])
        self.assertFalse(self.can()[0])

    def test_any_error_is_a_no(self):
        (self.jobs / "delegate.lock").write_text("garbage", encoding="utf-8")
        self.assertFalse(self.can()[0])
        (self.jobs / "delegate.lock").unlink()
        (self.jobs / "delegate.lock").mkdir()  # unreadable as a file
        self.assertFalse(self.can()[0])
        (self.jobs / "delegate.lock").rmdir()
        self.assertEqual(ready.agy_can_take(str(self.tmp / "missing-folder"), self.now)[0], False)
        self.assertEqual(ready.agy_can_take(None, self.now)[0], False)
        self.lock("20261208-010101-aaaaaa")
        (self.jobs / "20261208-010101-aaaaaa" / "job.json").write_text("[]", encoding="utf-8")
        self.assertFalse(self.can()[0])
        with mock.patch.object(ready, "_check", side_effect=RuntimeError("boom")):
            self.assertEqual(ready.agy_can_take(str(self.repo), self.now)[0], False)


if __name__ == "__main__":
    unittest.main()
