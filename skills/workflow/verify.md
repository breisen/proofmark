# §4 Verify, and reports

Part of the proofmark workflow ([SKILL.md](SKILL.md)).

- Run only the test files the diff touches, plus the ones `tests.rules` and `tests.line_rules` name for the paths
  and lines you changed (`select_tests` lists both, with each rule's `why`). CI judges the full suite
  (`tests.run_all`).
- Capture the exit code; never pipe a test run into `tail` or `grep` and act on what's left: run `tests.run_one`
  with `{files}` filled in, as `<command> > "$SCRATCH/x.log" 2>&1; echo exit=$?`. From an untrusted file, only
  with the owner's OK ([settings.md](settings.md), Trust); the same goes for every command key below.
- **Revert proof** for every fix and new guard: revert just the fix and watch its test fail. Then restore it, watch
  it pass, and confirm `git status` shows only your intended files. A test that passes with the fix reverted is a
  finding. `revert_proof` does this from git. A revert by hand (sed, a script) can fail without an error: before
  running the test, check that `git diff` shows the fix gone, or a passing test proves nothing.
- **Test first** for every feature ([build.md](build.md)): `test_first(base, head, test_command)`, with `base` the
  feature's branch point (`git merge-base <default branch> HEAD`), `head` its tip, and `test_command` the
  `tests.run_one` command for the new tests. In a temporary worktree it finds the first commit in `base..head` that
  changes a non-test file (merge commits are skipped), checks that the commit before it changes test files only, and
  runs the command there (it must fail) and at `head` (it must pass). Its `line` goes in the report. "Not shown"
  names what is missing: no tests-only commit before the code (reorder the commits: the test alone, then the code),
  a test that passed before the code (it doesn't test the feature), a test file that lost lines or was deleted
  after the code (the test that went green isn't the one that went red), or a failure at head. Each is a finding,
  not a note. Without the tool, do the same by hand in a detached worktree (as for long checks below).
- **Coverage** (when the project sets `coverage.command`): run `check_coverage` (no `update`) before combining or
  merging. A run below the committed baseline (`coverage.baseline_file`) by more than `coverage.tolerance` fails
  with both numbers: add tests, never lower the baseline. "Not measured" (the command failed, or `coverage.pattern`
  matched nothing) is a fail too. The tool refuses while the file is untrusted.
- **The long check** (when the project sets `long_check.command`): a change in `long_check.paths` needs it. Run the
  affected part with `long_check.command`, `{part}` filled in (`long_check.list_parts` lists the parts). Agents run
  only their own new checks. The lead runs every part once per combined branch, `long_check.parallel` at a time as
  background jobs, and waits for them to finish ([handoff.md](handoff.md), Waiting), never polling. A part must run
  alone: what it needs from earlier parts, it makes itself.
- UI (when the project sets `ui.paths`): screenshots only where layout changed, at the `ui.screenshot_widths`.
- Run a check that takes minutes in a detached worktree at the commit under test, not in the one you edit: a dev
  server that reloads files as they change fails the run when an edit lands mid-run.
  `bc="$SCRATCH/bc-$(git rev-parse --short HEAD)"; git worktree add --detach "$bc" HEAD`, run the check from
  `$bc`, then `git worktree remove --force "$bc"`.
- **Before combining or merging:** run `sh <this skill's folder>/scripts/check-weakened BASE HEAD`. Every hit
  needs a reason; one without a reason is a blocking finding. Never weaken a check to get green. A loosened
  coverage ratchet (`Coverage ratchet loosened`: the baseline lowered, deleted or moved, `coverage.tolerance`
  raised, `coverage.command` or `coverage.pattern` changed) is weakening like a deleted test; its reason goes in the
  report, since neither file can carry one.

## Reports

The report shape an agent fills in is in [lean-brief.md](lean-brief.md); a role agent carries it in its own body.

- About 40 lines at most: head SHA, what ran with exit codes, the REVERT PROOF line for a fix or the TEST FIRST
  line for a feature (or "refactor: no new test", [build.md](build.md)), the COVERAGE line when the project sets
  `coverage.command`, the self-check, deviations, and what you noticed but didn't fix (it goes to the backlog, not
  into the next brief). Name files and SHAs instead of pasting output.
- Each check is **pass, fail, not run, or blocked**, with the reason. No "should", "probably" or "looks fine"
  about something that could have been run.
- **The lead checks agents' claims** before combining: `git log --oneline BASE..HEAD` and `git diff --stat` on the
  reported head must match the report, and `check-weakened` runs on it (`verify_report` does both; pass
  `role="fixer"` for a fixer's report, which answers only the classes its fixes touch). For a feature,
  `test_first` on the reported base and head must give the TEST FIRST line the agent reported.
- UI reports (when the project sets `ui.paths`) end with an evidence line saying what produced the evidence and what
  wasn't tested, e.g. "Chromium emulation at 375 and 1280 px, the accessibility check, keyboard walk; real touch and
  a screen reader not tested".
- The lead's final report lists every Ruling from the ledger ([handoff.md](handoff.md)).
