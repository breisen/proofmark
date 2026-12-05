"""Tests for skills/post-mortem/scripts/suggestion-box, run as a command against a temporary database, as the skill
runs it. `python -m unittest tests/test_suggestion_box.py`."""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "post-mortem" / "scripts" / "suggestion-box"


def load_box():
    """The script as a module, to call one function of it on a connection the test holds."""
    loader = importlib.machinery.SourceFileLoader("suggestion_box", str(SCRIPT))
    spec = importlib.util.spec_from_loader("suggestion_box", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class SuggestionBox(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="suggestion-box-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = os.path.join(self.dir, "box.db")

    def run_box(self, *args, ok=True):
        env = {**os.environ, "PROOFMARK_SUGGESTIONS_DB": self.db}
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env, cwd=self.dir)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def add(self, summary, **kw):
        args = ["add", "--kind", kw.get("kind", "friction"), "--area", kw.get("area", "script:x"), "--summary", summary,
                "--project", "p", "--task", kw.get("task", "t1"), "--severity", str(kw.get("severity", 2))]
        for k in ("proposal", "fixer", "evidence"):
            if k in kw:
                args += [f"--{k}", kw[k]]
        out = self.run_box(*args).stdout
        return int(out.split("#")[1].split()[0])

    def entries(self, *args):
        return json.loads(self.run_box("list", "--json", *args).stdout)

    def test_add_list_show(self):
        i = self.add("tests are slow", area="Tests", proposal="cache the fixture", fixer="plugin")
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], i)
        self.assertEqual(rows[0]["area"], "tests")  # areas are kept lower-case so they group
        self.assertEqual(rows[0]["status"], "open")
        show = self.run_box("show", str(i)).stdout
        self.assertIn("cache the fixture", show)
        self.assertIn("costly", show)

    def test_ranking_is_severity_times_sightings(self):
        a = self.add("minor but frequent", severity=1)
        b = self.add("blocking once", severity=3)
        for n in range(3):
            self.run_box("seen", str(a), "--task", f"t{n + 2}", "--project", "p")
        rows = self.entries()
        self.assertEqual([r["id"] for r in rows], [a, b])  # 1 x 4 = 4 beats 3 x 1 = 3
        self.assertEqual(rows[0]["sightings"], 4)

    def test_search_finds_open_only_by_default(self):
        i = self.add("permission prompt for git status every time", area="permissions")
        self.assertIn(f"#{i}", self.run_box("search", "git status prompt").stdout)
        self.run_box("resolve", str(i), "--status", "fixed", "--note", "allow rule added")
        self.assertIn("no match", self.run_box("search", "git status prompt").stdout)
        self.assertIn(f"#{i}", self.run_box("search", "git status prompt", "--all").stdout)

    def test_seen_after_fixed_reopens(self):
        i = self.add("flaky browser check")
        self.run_box("resolve", str(i), "--status", "fixed", "--note", "pinned the clock")
        self.assertEqual(self.entries(), [])
        out = self.run_box("seen", str(i), "--task", "t9", "--project", "p").stdout
        self.assertIn("open again", out)
        rows = self.entries()
        self.assertEqual(rows[0]["status"], "open")
        self.assertIn("reopened", rows[0]["resolution"])

    def test_duplicate_moves_sightings(self):
        a = self.add("brief too long")
        b = self.add("lean brief is long")
        self.run_box("seen", str(b), "--task", "t2", "--project", "p")
        self.run_box("resolve", str(b), "--status", "duplicate", "--dup-of", str(a))
        rows = self.entries()
        self.assertEqual([r["id"] for r in rows], [a])
        self.assertEqual(rows[0]["sightings"], 3)  # itself, b's sighting, and b
        self.run_box("seen", str(b), "--task", "t3", "--project", "p")  # a sighting of a duplicate lands on the original
        self.assertEqual(self.entries()[0]["sightings"], 4)
        r = self.run_box("resolve", str(a), "--status", "duplicate", ok=False)
        self.assertEqual(r.returncode, 2)

    def test_summary_counts_clean_tasks(self):
        self.add("x", task="t1")
        self.run_box("none", "--task", "t2", "--project", "p")
        self.run_box("none", "--task", "t3", "--project", "p")
        s = json.loads(self.run_box("summary", "--json").stdout)
        self.assertEqual((s["tasks_recorded"], s["clean_tasks"], s["open"]), (3, 2, 1))
        text = self.run_box("summary").stdout
        self.assertIn("3 tasks recorded, 2 with nothing to report", text)

    def test_accepted_stays_open_in_the_review(self):
        i = self.add("x")
        self.run_box("resolve", str(i), "--status", "accepted", "--note", "next milestone")
        self.assertEqual(self.entries()[0]["status"], "accepted")
        self.assertEqual(self.entries("--status", "resolved"), [])

    def test_bad_input_is_refused(self):
        self.assertEqual(self.run_box("add", "--kind", "rant", "--area", "x", "--summary", "y", ok=False).returncode, 2)
        self.assertEqual(self.run_box("add", "--kind", "pain", "--area", "x", "--summary", " ", ok=False).returncode, 2)
        self.assertEqual(self.run_box("show", "99", ok=False).returncode, 2)
        self.assertEqual(self.run_box("seen", "0", ok=False).returncode, 2)

    def test_export_markdown_escapes_pipes(self):
        self.add("a | b in output", proposal="use x || y")
        md = self.run_box("export").stdout
        self.assertIn("a \\| b in output", md)
        rows = [ln for ln in md.splitlines() if ln.startswith("|")]
        self.assertEqual(len(rows), 3)  # header, rule, one row
        self.assertEqual(rows[2].count(" | "), 8)  # nine cells: the escaped pipes didn't add any

    def test_database_is_sqlite_with_a_schema_version(self):
        self.add("x")
        con = sqlite3.connect(self.db)
        try:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM entries").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):  # a new database has the new CHECK
                con.execute("UPDATE entries SET fixer = 'claude'")
        finally:
            con.close()

    def test_fixer_claude_is_stored_as_agent(self):
        a = self.add("x", fixer="claude")
        b = self.add("y", fixer="agent")
        rows = self.entries("--fixer", "claude")  # the old name filters too
        self.assertEqual(sorted(r["id"] for r in rows), [a, b])
        self.assertEqual({r["fixer"] for r in rows}, {"agent"})

    def version_1_database(self, extra=""):
        """A schema-1 database as 0.7 wrote it: fixer 'claude' allowed, one entry with it, one sighting of it, and a
        second entry marked a duplicate of the first. `extra` is SQL run after."""
        con = sqlite3.connect(self.db)
        try:
            con.executescript(V1_SCHEMA)
            con.execute("INSERT INTO entries (id, created, project, kind, area, summary, fixer, severity) "
                        "VALUES (7, '2026-01-01', 'p', 'friction', 'tests', 'slow tests', 'claude', 3)")
            con.execute("INSERT INTO entries (id, created, project, kind, area, summary, fixer, status, duplicate_of) "
                        "VALUES (9, '2026-01-02', 'p', 'pain', 'tests', 'tests slow', 'user', 'duplicate', 7)")
            con.execute("INSERT INTO sightings (entry_id, created, task) VALUES (7, '2026-01-03', 't2')")
            con.execute("INSERT INTO tasks (created, project, task, entries) VALUES ('2026-01-01', 'p', 't1', 1)")
            con.execute("PRAGMA user_version = 1")
            con.commit()
            con.executescript(extra)
        finally:
            con.close()

    def dump(self):
        con = sqlite3.connect(self.db)
        try:
            return {"version": con.execute("PRAGMA user_version").fetchone()[0],
                    "entries": con.execute("SELECT id, fixer, summary, duplicate_of FROM entries ORDER BY id").fetchall(),
                    "sightings": con.execute("SELECT entry_id, task FROM sightings").fetchall(),
                    "tasks": con.execute("SELECT task FROM tasks").fetchall(),
                    "indexes": sorted(r[0] for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'entries' AND sql IS NOT NULL")),
                    "fk": con.execute("PRAGMA foreign_key_check").fetchall(),
                    "leftover": con.execute("SELECT name FROM sqlite_master WHERE name = 'entries_new'").fetchall()}
        finally:
            con.close()

    def test_version_1_database_migrates_to_2(self):
        self.version_1_database()
        rows = self.entries("--status", "all")  # any command opens the database, and that migrates it
        self.assertEqual([(r["id"], r["fixer"]) for r in rows], [(7, "agent"), (9, "user")])
        self.assertEqual(rows[0]["sightings"], 2)  # the sighting still points at #7
        d = self.dump()
        self.assertEqual(d["version"], 2)
        self.assertEqual(d["entries"], [(7, "agent", "slow tests", None), (9, "user", "tests slow", 7)])
        self.assertEqual(d["sightings"], [(7, "t2")])
        self.assertEqual(d["tasks"], [("t1",)])
        self.assertEqual(d["indexes"], ["entries_status"])  # dropped with the old table, made again
        self.assertEqual((d["fk"], d["leftover"]), ([], []))
        con = sqlite3.connect(self.db)
        try:
            with self.assertRaises(sqlite3.IntegrityError):  # the CHECK is the new one
                con.execute("UPDATE entries SET fixer = 'claude' WHERE id = 7")
        finally:
            con.close()
        self.run_box("seen", "7", "--task", "t3", "--project", "p")  # foreign keys are on again and still hold
        self.assertEqual(self.entries()[0]["sightings"], 3)

    def test_migrating_twice_changes_nothing(self):
        self.version_1_database()
        self.run_box("list")
        first = self.dump()
        self.run_box("list")
        self.assertEqual(self.dump(), first)

    def test_an_orphan_from_before_doesnt_stop_the_migration(self):
        # A sighting of an entry that no longer exists: the rebuild didn't break it, so it isn't the migration's fault.
        self.version_1_database("INSERT INTO sightings (entry_id, created, task) VALUES (99, '2026-01-04', 'gone');")
        self.run_box("list")
        d = self.dump()
        self.assertEqual(d["version"], 2)
        self.assertEqual(d["entries"][0][:2], (7, "agent"))
        self.assertEqual(d["sightings"], [(7, "t2"), (99, "gone")])  # left as it was
        self.assertEqual([tuple(r)[:3] for r in d["fk"]], [("sightings", 2, "entries")])

    # A row the new CHECK refuses, written past the old one: the copy into entries_new fails halfway through.
    BAD_ROW = ("PRAGMA ignore_check_constraints = ON; INSERT INTO entries (id, created, project, kind, area, summary, "
               "fixer) VALUES (11, '2026-01-05', 'p', 'pain', 'tests', 'odd', 'robot'); "
               "PRAGMA ignore_check_constraints = OFF;")

    def assert_still_version_1(self):
        d = self.dump()
        self.assertEqual(d["version"], 1)
        self.assertEqual([e[:2] for e in d["entries"]], [(7, "claude"), (9, "user"), (11, "robot")])
        self.assertEqual(d["sightings"], [(7, "t2")])
        self.assertEqual(d["indexes"], ["entries_status"])
        self.assertEqual(d["leftover"], [])

    def test_a_failed_migration_leaves_the_database_alone(self):
        self.version_1_database(self.BAD_ROW)
        r = self.run_box("list", ok=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("couldn't migrate", r.stderr)
        self.assertIn("left unchanged", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assert_still_version_1()

    def test_a_failed_migration_rolls_back_on_the_same_connection(self):
        # In process, so the rollback has to be the migration's own: closing the connection can't do it for it.
        self.version_1_database(self.BAD_ROW)
        box = load_box()
        con = sqlite3.connect(self.db)
        try:
            con.execute("PRAGMA foreign_keys = OFF")
            with self.assertRaises(sqlite3.IntegrityError):
                box.migrate_1_to_2(con)
            self.assertFalse(con.in_transaction)
            self.assertEqual(con.execute("SELECT name FROM sqlite_master WHERE name = 'entries_new'").fetchall(), [])
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(con.isolation_level, "")
        finally:
            con.close()
        self.assert_still_version_1()

    def test_migration_already_done_by_another_process_changes_nothing(self):
        # The caller read version 1, then another process migrated before this one got the lock. Simulated by a
        # schema-1 table marked version 2: the migration must look again under the lock and leave it alone.
        self.version_1_database("PRAGMA user_version = 2;")
        before = self.dump()
        box = load_box()
        con = sqlite3.connect(self.db)
        try:
            box.migrate_1_to_2(con)
            self.assertFalse(con.in_transaction)
        finally:
            con.close()
        self.assertEqual(self.dump(), before)
        self.assertEqual(before["entries"][0][:2], (7, "claude"))  # not rebuilt

    def test_newer_database_is_refused(self):
        con = sqlite3.connect(self.db)
        con.execute("PRAGMA user_version = 3")
        con.close()
        r = self.run_box("list", ok=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("newer", r.stderr)
        self.assertIn("update the proofmark plugin", r.stderr)
        self.assertIn("bootstrap.py skills", r.stderr)  # a copy in .agents/skills is updated that way


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


class ProjectName(unittest.TestCase):
    """The project an entry is filed under, when --project isn't given."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="suggestion-box-")).resolve()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = str(self.dir / "box.db")

    def project_of(self, cwd, script=SCRIPT):
        env = {**os.environ, "PROOFMARK_SUGGESTIONS_DB": self.db}
        r = subprocess.run([sys.executable, str(script), "none", "--task", "t"], capture_output=True, text=True,
                           env=env, cwd=cwd)
        self.assertEqual(r.returncode, 0, r.stderr)
        con = sqlite3.connect(self.db)
        try:
            return con.execute("SELECT project FROM tasks ORDER BY id DESC LIMIT 1").fetchone()[0]
        finally:
            con.close()

    def repo(self, name, toml=None):
        r = self.dir / name
        r.mkdir()
        git(r, "init", "-q", "-b", "main")
        git(r, "config", "user.email", "t@example.com")
        git(r, "config", "user.name", "T")
        (r / "README.md").write_text("x\n", encoding="utf-8")
        if toml is not None:
            (r / ".proofmark.toml").write_text(toml, encoding="utf-8")
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "init")
        return r

    def test_the_name_in_proofmark_toml_wins(self):
        r = self.repo("checkout", '[project]\nname = "app"\n')
        (r / "sub").mkdir()
        self.assertEqual(self.project_of(r / "sub"), "app")

    def test_a_worktree_files_under_its_main_checkout(self):
        r = self.repo("shop")
        git(r, "worktree", "add", "-q", "-b", "claude/x", str(self.dir / "shop-claude-x"))
        self.assertEqual(self.project_of(self.dir / "shop-claude-x"), "shop")  # not the worktree's folder name

    def test_outside_git_the_folder_name(self):
        d = self.dir / "loose"
        d.mkdir()
        self.assertEqual(self.project_of(d), "loose")

    def test_a_checkout_copy_reads_the_workflow_skills_config(self):
        """bootstrap.py skills copies both skills into .agents/skills: proofmark/ and proofmark-post-mortem/."""
        skills = self.dir / "copy" / ".agents" / "skills"
        (skills / "proofmark-post-mortem" / "scripts").mkdir(parents=True)
        (skills / "proofmark" / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, skills / "proofmark-post-mortem" / "scripts" / "suggestion-box")
        shutil.copy(SCRIPT.parents[2] / "workflow" / "scripts" / "proofmark_config.py", skills / "proofmark" / "scripts")
        r = self.repo("named", '[project]\nname = "from-config"\n')
        self.assertEqual(self.project_of(r, skills / "proofmark-post-mortem" / "scripts" / "suggestion-box"),
                         "from-config")


V1_SCHEMA = """
CREATE TABLE entries (
  id INTEGER PRIMARY KEY,
  created TEXT NOT NULL,
  project TEXT NOT NULL,
  task TEXT NOT NULL DEFAULT '',
  agent TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL CHECK (kind IN ('pain', 'friction', 'suggestion')),
  area TEXT NOT NULL,
  summary TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  evidence TEXT NOT NULL DEFAULT '',
  cost TEXT NOT NULL DEFAULT '',
  proposal TEXT NOT NULL DEFAULT '',
  fixer TEXT NOT NULL DEFAULT 'unknown' CHECK (fixer IN ('user', 'claude', 'plugin', 'unknown')),
  severity INTEGER NOT NULL DEFAULT 2 CHECK (severity BETWEEN 1 AND 3),
  status TEXT NOT NULL DEFAULT 'open',
  resolution TEXT NOT NULL DEFAULT '',
  resolved TEXT,
  duplicate_of INTEGER REFERENCES entries(id)
);
CREATE TABLE sightings (
  id INTEGER PRIMARY KEY,
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  created TEXT NOT NULL,
  task TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY,
  created TEXT NOT NULL,
  project TEXT NOT NULL,
  task TEXT NOT NULL,
  entries INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX entries_status ON entries(status);
CREATE INDEX sightings_entry ON sightings(entry_id);
"""


if __name__ == "__main__":
    unittest.main()
