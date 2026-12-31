# Changelog

Notable changes to proofmark. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Semantic
versioning applies to `.proofmark.toml` keys, MCP tool names and parameters, and `PROOFMARK_*` variables; while the
version is 0.x, a minor version may break them, and the entry says how.

## Unreleased

## 0.16.0 - 2026-12-31

- `check_weakened` reads every changed line. A `.gitattributes` line such as `*.py -diff`, a zero byte in the file, a line
  that starts with `++ `, or a git setting such as `color.ui=always` or `diff.external` used to hide new skips, broad
  catches and removed CI lines from it. It also takes a change to very many test files on Windows.
- `test_first`, and `verify` with kind `feature`, no longer take a test file added with the code for one that came first:
  it is red before the code only because it isn't there, even when it is empty. Nor do they take a new test in an older
  file, when the command names that test. A test cut down after the code is
  noticed whichever commit it was added in.
- `trust_project` and `trust` refuse a file that isn't valid TOML, and the dialog says that the same file is then trusted
  in any folder. A ref or a folder that can't be right is refused with a reason, and long arguments and values are
  shortened in what an agent gets back. What you approve is still shown whole.
- The push gate wants a passing `verify` for every commit since the branch point. A `verify` whose base was a later commit
  of the branch used to be enough, though nothing had looked at the commits before it. Commits already on the remote
  (for a pull request, on its base branch there) and ones an earlier pass covers need no new one. A base from before the
  branch point no longer counts, since a test the base branch gained in between could go unnoticed: after merging main
  into a branch, verify from main's commit, as the refusal says.
- `check_weakened` fails while `.proofmark.toml` is a symlink: a change to the file it points to can't be seen.

## 0.15.0 - 2026-12-30

- `check_weakened` compares assertions file by file. It used to compare one total over all test files, so new
  assertions anywhere, in another language too, hid removed ones. Now only the same assertion, moved to another test
  file in the same language, makes up for one a file lost, and each file that lost some is its own hit
  (`tests/test_a.py: -5 +0`). An assertion over several lines is compared whole. Commenting one out loses it, and so
  does putting it in a string (Python and Rust) or in a file the runner doesn't collect. Rust doc tests are counted
  apart. A change that rewrites assertions into another file, which passed before, now needs a reason (next entry).
- `check_weakened`: a `Test-removed: <path> -> <successor>: <reason>` trailer also covers a test file that is still
  there but lost assertions, when the successor gained one in the range. The successor may be the file itself, for
  assertions folded into a loop. The hit is listed as excused, with both counts. Assertions dropped with nothing in
  their place still can't be excused.
- `verify` runs the selected test files side by side, `tests.parallel` at a time (4 unless set;
  `PROOFMARK_TESTS_PARALLEL` sets it for one machine). They share one worktree, as before. One that fails while others
  run beside it is run again alone when they are done, from the commit's own files: that run counts, and the summary
  and `steps.tests.rerun_alone` say so when it passes. Set 1 to run them one after another, with no second try.
- `verify`, `revert_proof`, `revert_proofs` and `test_first` send progress every 15 seconds, so Claude Code no longer
  gives up a long call after 1,800 silent seconds. When a call is given up, or the client leaves, its test processes
  are stopped and its worktree removed, also when the server is ended with SIGTERM. They used to run on. An earlier
  passing receipt stays. This is over stdio, as the plugin runs; the HTTP server sends no progress.
- `verify`'s proof no longer runs every selected test twice more. It runs them without the change up to the first that
  fails, those the change touched first, and runs no more than those again at head. `timeout` is for each command, not
  for all.
- `verify` keeps a pass across a rebase that changed nothing. When an earlier pass covered the same change (the same
  files at the base, and the same files, message and order for every commit) with the same commands, timeout, `PATH`,
  test Python and proofmark version, ran in the last 24 hours and needed no second try, its test runs and proof are
  taken over. Test selection and `check_weakened` run again, and the result and the receipt name the commit the tests
  ran at (`reused_from`). Calling `verify` again for that commit runs the tests. A failing `verify` now withdraws the
  earlier passes of the same change, and of any head with the same files, too. Receipts written before this version
  are never taken over.
- `trust_project` shows a long settings file in the dialog. One line over 240 characters used to send you to a
  terminal as if the whole file were too long. Such a line now comes in numbered parts, and a long listing in up to 10
  numbered pages; only a yes to every page records the file. What changed since the last trusted version in git's
  history comes first, with the whole listing after it, in the terminal's `trust` too. You have an hour for each page.
- `approve_settings`: the owner approves one exact change to `.proofmark.toml`, in the client's dialog or with
  `proofmark_config.py approve` in a terminal, and `verify` and the push gate accept it. Before, a branch that changed
  the file could never be pushed. The approval holds for the file's exact contents at the base and at the head.
- `check_weakened` no longer misses hits after a file whose name starts like one of its headings, and reads the
  objects and history a push sends, not what `git replace` or a grafts file shows.
- `check_weakened` no longer fails on a change to only `project.description` or `github`'s label and backlog-milestone
  names, or to comments: it is a notice. Every other key fails, unknown ones too.

## 0.14.0 - 2026-12-28

- `tests.build_failure_pattern`: a regex for what a failed build prints, for compiled languages. When it matches a run
  that should show a failing test, `revert_proof`, `revert_proofs`, `test_first` and `verify` say the code didn't build
  and no test ran, instead of counting it as red. Colour codes in the output are ignored, and while the pattern isn't
  a valid regex nothing is proved. Off (`""`) by default.
- `verify` is `incomplete`, with no receipt for the push gate, when changed code has no test: no test file maps to it
  and `long_check.paths` doesn't cover it. It used to pass with "nothing tested". `steps.tests.untested` lists the
  paths; map a test to them, or pass `test_command`. Only for a project that sets `code.paths` itself.
- `tests.mentions`: a test that names a changed file only by a file name several files share (`lib.rs`, `index.js`) is
  still selected and run, but no longer counts as covering it: the file stays in `unmapped` unless a map, a rule or a
  mention by path covers it.
- `select_tests` finds test files with a double quote, a backslash or a control character (a tab, say) in their names.
  git quotes such names, so they were never selected.
- `check_weakened`: a removed test file can name its successor, in a commit trailer in the range:
  `Test-removed: <deleted path> -> <successor path>: <reason>`. Its deletion is then excused and its own assertions
  aren't counted, when the successor is a test that asserts something. Before, a deleted file had nowhere to put a
  reason, so replacing a test file never passed. `select_tests` picks the successor too, so `verify` runs it even when
  the change leaves it alone; with a `test_command`, the summary says which successors that command must run.
- `verify` is `incomplete` while `.proofmark.toml`, its `[code]` or `[tests]` table, `code.paths` or
  `tests.build_failure_pattern` can't be read, or either table has an unknown key; `revert_proof`, `revert_proofs` and
  `test_first` prove nothing while the file or `[tests]` is like that. They used to go on with the defaults.
- `code.paths = ["."]` is the whole repository, tests and docs aside. It matched nothing before. Tests and docs under
  `code.paths` are not untested code.
- `revert_proof` and `test_first` read file names git quotes (a double quote, a backslash, a control character).
  `revert_proof` deleted such a file for the red run instead of putting it back, and could prove a test that doesn't
  bite.
- `check_weakened`: with git's `diff.interHunkContext` set, a broad except below unchanged lines could go unreported.
- `self_check` knows Rust's property tests: `proptest`, `prop_assert` and `quickcheck`.

## 0.13.4 - 2026-12-22

- `sp-implementer` and `agy-implementer` set `effort: medium`. An implementer on the session's own model used to copy
  the session's level: over ten days in one project, Opus implementers at high or xhigh were 38% of the cost. The
  models table's `implement` role is medium on both models, and the gates skill has the lead resend an implementer at
  high after two failed rounds.
- Implementers run the tests for what they changed once, after the last edit, and leave the whole suite and long checks
  to the lead; `sp-reviewer` runs a command to settle a doubt, not to repeat reported runs. Opus 5.6 checks its own work
  more by default. Security, stored personal data, migrations and hard-to-reproduce faults are exempt.

## 0.13.3 - 2026-12-22

- Ready for Opus 5.6 and Sonnet 5.6. The models table lists their Antigravity ids first and keeps the 5.5 ids as the
  fallback, and a `tier` pick takes the newest Claude model `agy models` lists, not the first.
- `sp-reviewer` and `app-user-tester` set `effort: high`, the models table's effort for their roles. They ran at the
  session's effort before, which Claude Code starts at medium on Opus 5.6.
- Weighted cost prices cache reads by model family: 0.05 for Opus and Sonnet, 0.1 for Haiku, 0.025 for Fable. It used
  0.1 for all, so cache-heavy work read up to twice (Fable four times) its cache cost. Reports recompute from
  transcripts; don't compare their weighted figures with ones noted from an earlier version.

## 0.13.2 - 2026-12-19

- `check_weakened` read only the last 4,000 characters of the script's report, so on a large range (a release's
  whole range in Sanguity: 219 commits, 42 hit lines of about 300 characters) it missed every hit before the cut, an
  unexcused one among them, and read the first line it kept, a fragment such as "…aited here", as an unexcused hit,
  failing `verify` and the push gate. It reads the whole report now and cuts only what it shows in `output`. Every
  unexcused hit is listed; past 50 excused hits the rest are counted (`excused_count`, `excused_not_listed`).
  `verify`'s `excused` count comes from `excused_count`.
- `revert_proof` looks for a missing module (`No module named ...`) in each run's whole output, not only in the
  1,500 characters it shows, and `review_package` reads the script's line count from its whole output.

## 0.13.1 - 2026-12-13

- The `gates` and `app-test` skills and the `app-user-tester` agent had frontmatter that strict YAML rejects (an unquoted
  description holding `: `). Claude Code read it, but Codex, OpenCode, pi and OpenClaw drop such a skill, so in a
  checkout set up for Codex the gates skill never loaded. The descriptions are quoted now, and `plugin_check` reports
  frontmatter a strict parser would reject. Found with NVIDIA SkillEvaluator's harness check.

## 0.13.0 - 2026-12-12

Fixes for what got in the way in Sanguity's first week on the thin workflow: pull requests into a branch other than
the default, machine settings that were missing without a word, and two `check_weakened` excuses that couldn't be
given.

- `metrics_report` with `by="change"` no longer fails with "printed no JSON" on a real project: the tool kept only
  the last 4,000 characters of the script's output, and a project's per-change report runs to tens of kilobytes.
- New `.proofmark.toml` key `git.pr_base`: the branch pull requests go into when it isn't the default branch. The push
  gate's refusal names the branch point against it (or against `gh pr create --base`), and `github_issues` reads a
  branch from it. Before, a branch made from `dev` was told to verify from where it leaves `main`, which pulled every
  `dev`-only change into the range.
- `project_config`'s `notes` name machine settings the project needs that this machine lacks: delegation on without
  `PROOFMARK_AGY_SKIP_PERMISSIONS=1` (implementer tasks then never go to Antigravity), and no `PROOFMARK_TEST_PYTHON`
  while the tests' `python3` would be the server's own. Both failed quietly for days in Sanguity. The gates skill
  has the agent pass the notes on.
- The server tests no longer fail on a machine that sets `PROOFMARK_TEST_PYTHON` or `PROOFMARK_AGY_SKIP_PERMISSIONS`.
- `check_weakened`: a deliberately replaced CI command can be excused. The run line that replaces it says
  `weakened: replaces "<10 or more characters of the removed line>": <reason>`. Before, a removed line had nowhere
  to carry a reason, so the push gate blocked such a branch for good. A reason that doesn't quote the removed line
  still excuses nothing.
- `check_weakened`: a Python hit's reason may sit in the comment block directly above it, for a line with no room
  left. The gates skill starts a release from `git.pr_base` with `check_weakened` over the whole range, where a test
  mocking a module another pull request changed first shows.

## 0.12.0 - 2026-12-08

Antigravity as a worker for Superpowers' implementer tasks, and manifests for Gemini CLI and Antigravity.

- `metrics report --by change` rows gain `antigravity_commits` (commits past the default branch with an
  `Implemented-by: antigravity/` trailer, from the pull request with `--github`, else the live branch, else `null`) and `antigravity_jobs` (delegated `change` jobs); delegated jobs a subagent
  started, as `agy-implementer` does, now count for the change too.
- The routing hook picks Superpowers' implementer: `proofmark:agy-implementer` (`agy_agent` in `routing.json`) when
  `hooks/agy_ready.py` says Antigravity can take the task, else `proofmark:sp-implementer`, and logs why as `agy`. A
  call naming `proofmark:agy-implementer` is never refused for its type; reviews never go to Antigravity.
  `PROOFMARK_OFF=agy_worker` keeps implementers on Claude. Where delegation is on, the gates skill has the lead call
  `models` once at the start of the session, which writes the models cache the hook needs; the hook's `agy` reason
  names the models cache when it is missing, unreadable or over an hour old.
- `review_package` takes turns in one process for its last step, and retries a replace that Windows answers with
  access denied (five tries), then removes its partial file and raises an error naming `out`.
- The `proofmark:agy-implementer` agent: it hands a Superpowers implementer task to Antigravity (`delegate_start`,
  `kind="change"`, 30-minute timeout, the implement role's Antigravity model of its own tier), waits with `watch_step`,
  and brings verified commits over with `git merge --ff-only`; otherwise it cleans up and does the task itself as
  `sp-implementer` would (BLOCKED if its branch moved under the job). It checks `PROOFMARK_AGY_SKIP_PERMISSIONS` and
  `PROOFMARK_OFF=agy_worker` itself before each job. The brief tells agy to work only in the job's worktree; the
  agent reports BLOCKED when its own checkout's `git status --porcelain` changed during the job, gives up on a job
  after 35 minutes, counts the commits' `Implemented-by: antigravity/` trailers, re-runs the job's focused tests in
  its checkout as the report's test evidence, and appends a fix report in fix rounds. The Bash guard gives it
  sp-implementer's guardrails plus `git worktree remove` of an `agy/` job's worktree, `git worktree prune` and
  `git branch -d agy/<name>`.
- `hooks/agy_ready.py` answers whether Antigravity can take an implementer task now (delegation on and trusted,
  `PROOFMARK_AGY_SKIP_PERMISSIONS=1`, no busy job, a fresh models cache, Claude quota at 20% or more, skipping usage
  rows whose window has reset); the routing hook uses it.
- `models` takes `tier` (sonnet or opus): Antigravity's pick is its Claude model of that tier. `delegate_start` also
  returns `watch_step`, the watch command bounded to 540 seconds, to run repeatedly in the foreground.
- Gemini CLI and Antigravity can install proofmark directly: `gemini-extension.json` (with a context file,
  `gemini/proofmark.md`), `.antigravity-plugin/plugin.json` and `mcp_config.json`. `plugin_check` and `manifests()` now
  check that their versions match `plugin.json`'s; release bumps them too.

## 0.11.1 - 2026-12-08

Fixes 0.11.0 after three rounds of independent review. The structural CI-YAML diff is removed; the push gate
checks what a push sends.

### Removed

- `check_weakened`'s structural GitHub Actions diff. Its YAML reader dropped the rest of a file at a wrapped value, a
  leading `%YAML`/`---` or an anchor, renamed or moved workflows hid removed steps, and composite actions, an empty
  `ci.paths` and other CI files went unscanned. 0.10.1's line scans are back: `continue-on-error` and `if: false` in
  the repository-wide skip scan, `|| true` and removed command lines over `ci.paths`.

### Fixed

- `check_weakened`'s broad-except scan keeps a `code.broad_catch_pattern` hit off an `except` line (a
  `contextlib.suppress(Exception)`, the second line of a wrapped `except (A,\n Exception):`); only hits inside comments
  or strings are dropped. The AST pass's swallowed-except check covers source paths only, as the broad-catch scan
  does (a test's cleanup may swallow), and an empty pattern turns it off.
- The AST checks: a renamed test file counts only its changed lines; mocking where a name is used
  (`patch("pkg.client.requests.get")`) or after an `__init__.py` change isn't flagged, only the modified module or a
  name it defines; a `return` after an assertion on its own branch isn't an early return; a file too deep for the
  parser, or that this Python can't parse (newer syntax, Python 2, a broken fixture), is listed as a notice
  (`notices`; not a hit, so it doesn't fail `verify`) instead of crashing `check_weakened` or being skipped.
- The push gate checks each commit a push sends (refspecs, or HEAD by default) and `gh pr create`/`gh pr new`'s
  `--head`; tag pushes, deletes, dry runs (`-fn` too) and a push of a branch the remote already has at that commit
  pass (a pull request is always checked), and uncommitted edits matter only when HEAD is sent. A refspec from a
  variable or a command substitution (`"$BR"`, `$(git branch --show-current)`) is checked as HEAD. When it isn't sure
  (a glob, a name that isn't a commit here, a git call that errors or times out) it lets the call through. A receipt
  needs a non-empty range whose base is in the commit's history: `verify` writes none for base = head, and a failing `verify` removes the commit's receipt. The
  refusal names the commit and the base to verify, and tells the agent to report to the owner, who alone can set
  `PROOFMARK_OFF` (the hook reads Claude Code's environment). The gates skill says to run `verify` last, before
  pushing. Heredoc bodies aren't read as commands (inside `"$(...)"` too; `$((1<<2))` isn't one), redirections
  such as `2>&1` aren't refspecs, `gh --repo=o/r pr create` is gated, a `cd` in a subshell doesn't move later commands, `git status`
  runs with `--no-optional-locks`, and each git call times out after 2 seconds.
- The `sp-implementer` git guard allows `git checkout <rev> -- <path>` and `git worktree list`, and refuses
  `git update-ref` writing a branch or HEAD (other refs pass) and `git symbolic-ref` writing HEAD.

## 0.11.0 - 2026-12-08

Receipt-gated `PreToolUse(Bash)` hook (push/PR `verify` gate and `sp-implementer` git guardrails), plus Python AST checks and structural GitHub Actions CI-YAML diff in `check_weakened`.

### Added

- Passing `verify` calls write a local receipt under `$PROOFMARK_RECEIPTS_DIR` (default `~/.cache/proofmark/receipts/`,
  never inside the repository), keyed by repository common dir and `HEAD` commit.
- `PreToolUse(Bash)` hook (`hooks/bash_guard.py`) in Claude Code: gates `git push` and `gh pr create` in repositories
  with `.proofmark.toml` on a clean tracked tree and a passing `verify` receipt (`PROOFMARK_OFF=push_gate` opts out),
  and enforces `proofmark:sp-implementer` branch/worktree git guardrails (`PROOFMARK_OFF=git_guard` opts out).
- `check_weakened` adds a stdlib Python AST pass (`skills/gates/scripts/check_weakened_ast.py`) catching tautological
  test assertions, early `return`s short-circuiting test assertions, tests mocking non-test modules modified in the
  same diff, and swallowed broad `except` handlers (plus ignoring comments/strings), and a structural GitHub Actions
  CI-YAML diff that ignores harmless reformatting/reordering while still catching dropped steps, `continue-on-error`,
  `|| true`, `if: false`, and narrowed `on:` triggers.

## 0.10.1 - 2026-12-07

proofmark is public, with CI on Linux and Windows.

### Fixed

- `PROOFMARK_TEST_PYTHON` works on Windows: the path is given with forward slashes, which Git Bash's `sh` reads as it
  is. Before, every Windows path was refused as needing shell quoting.

### Changed (contributors)

- CI runs the full suite on Linux and Windows, Python 3.11 and 3.13, on every pull request and push to main. Tests
  that make file names Windows forbids skip there.
- The repository's history uses SHA-1 object names again, so any git can clone it; the SHA-256 history was
  converted (commit IDs changed) and the repository recreated.

## 0.10.0 - 2026-12-07

From the suggestion box (#17, #65, #66, #67, #68), and a README overview.

### Added

- README: "At a glance", a change's five points and the parts that act at each.
- `delegate_start` returns `watch`, a command the lead runs in the background: it ends when the job does, so a finished
  review is noticed without polling. The gates skill says to use it.

### Changed

- `delegate_start` refuses a model whose usage group the last check found under 20%, and `models` asks agy again
  when a delegated job has started since its last check: a second opinion no longer fails at once on a spent quota.
- `sp-implementer` pushes each pull request from a branch name no pull request has used, and puts a CHANGELOG line
  after the existing line closest to its change, never at the top of the section, so parallel pull requests don't
  conflict on every merge.

### Fixed

- `revert_proof` says when both runs fail with the same missing module (`No module named ...`): the test command
  can't run here, so nothing was tested, and it suggests the project's `tests.run_one` with the test files.

## 0.9.0 - 2026-12-06

From the Sanguity batch 2 session's report (suggestion box #16, #34, #35, #36, #45 to #49).

- **Breaking:** the routing hook refuses a Superpowers implementer or reviewer call started as general-purpose,
  naming the fields to resend; pass `proofmark:sp-implementer` or `proofmark:sp-reviewer` from the start. An empty
  `repo` is refused by every tool instead of meaning `PROOFMARK_REPO`. `revert_proofs`' results no longer carry
  `line` (use `lines`).

### Changed

- **The routing hook refuses instead of rewriting.** A Superpowers call that needs the lean agent or another model is
  refused with the fields to resend, and the resend goes ahead untouched. Auto mode refused the rewritten call anyway
  (the hook changed it after review), which cost a dispatch a session without saying what to send. The hook now
  routes a call that already names `proofmark:sp-implementer` or `proofmark:sp-reviewer`, and the gates skill tells
  the lead to pass those from the start.
- **The second opinion starts with `gemini-4-neon-medium`**, then Hydrogen, Neon high and Carbon. Neon at medium
  found two real Important issues the final review missed in six minutes; Carbon took 33 minutes and most of a
  five-hour Gemini quota on one package.
- **The gates skill** says to plan a pull request per task when tasks are independent.
- **`sp-implementer`** stays on its branch (no `git checkout`/`switch`/`worktree`, the branch checked before each
  commit) and checks its change against the project's `review.actors` before reporting.
- **A leaner tool listing.** Each tool's description says what it does, when to use it, and what it refuses or
  writes, on one line. Its parameters carry their own descriptions in the schema, and the server's instructions only
  say when to call which tool. Mechanics an agent rarely needs moved to code comments and the README. /mcp's
  listing plus instructions went from 32,898 characters (about 8,200 tokens) to 27,876 (about 7,000), and /mcp/dev's
  from 38,108 to 32,254. A test holds each under a budget.

### Added

- `PROOFMARK_TEST_PYTHON`: the interpreter for `python`/`python3` in every test command the tools build or run.
- `PROOFMARK_LONG_CHECK_PARALLEL`: how many long-check parts this machine runs at once, without a re-trust.
- `PROOFMARK_SECOND_OPINION_MODEL`: this machine's second-opinion model.
- `PROOFMARK_REVIEW_FLOOR`: the model for Superpowers' per-task reviews on this machine, without editing the
  plugin; risk paths still take Opus.
- The gates skill tells the lead to check a running subagent's commits about every 30 minutes and tell the owner at
  once if it stopped: Claude Code can stop one without notice.
- `review_package` writes its risks and deleted guards into the review file, before the diff, and past 800 lines
  says to read the file in parts.
- `delegate_start` with `kind="review"` adds a standard TASK or OUTPUT line when the brief has none.
- `revert_proof` takes `fix_commits`: only those commits' non-test changes are reverted, on top of head, so one fix
  among interleaved test/fix commits can be proved, with its test as corrected later.
- `revert_proofs`: several revert proofs in parallel, each in its own worktree, `parallel` at a time.
- `ci_status`: each scheduled workflow's last run on the default branch, and which failed, for the start of a
  session; the gates skill calls it first.

### Changed (contributors)

- `plugin_check` reports a version not past origin/main's under `release`, not as a problem; `release=True` at
  release time makes it one. The suite is green on a branch again.
- `.claude/settings.json` turns off the root `.mcp.json`'s server for sessions opened in this repository, where
  `${CLAUDE_PLUGIN_ROOT}` is unset and it failed to connect every time.

### Fixed

- A refusal of `fix_commits` whose fix a later commit changed names the head to prove at, and offers naming the later commit only when that can work. `check_weakened`, `self_check` and `review_package` refuse a reversed range in the same words as the other tools.
- `check_weakened` no longer flags a broad `except` whose body ends in a bare `raise`.

From an MCP test round on the server:

- **`verify` runs every selected test.** It ran `select_tests`' `command`, every test in one `tests.run_one` call, so
  with a runner that takes one file (`python3 {files}`) only the first test ran and a broken second one passed. It
  now runs each of `commands` and reports each failure. `select_tests`' description and the template say what
  `command` and `commands` are, and the gates skill says to run each of `commands`.
- **`verify` takes `fix_commits`**, passed to `revert_proof`. Without it, a `fix` range that interleaves tasks (a
  tests-only commit after a code commit) gives the proof `incomplete`, pointing to `fix_commits` or `revert_proofs`,
  instead of a PASS that reverted every fix at once.
- A changed path with a space in its name kept git's trailing TAB, so `review_package`'s `added_by` was empty and
  `tests.line_rules` never matched it. A removed line starting with `-- ` is no longer taken for a file header.
- `review_package` calls at the same time on one `out` no longer insert their sections into one file: each writes its
  own file beside `out` and puts it in place. An `out` in a folder that doesn't exist is refused, naming the folder.
  A deleted guard line holding backticks stays intact in the file. Its `read_in_parts` sentence is whole again. It
  is no longer marked read-only.
- `revert_proof`: a timeout stops the test's child processes too, not only `sh`; a head not built on the base is
  refused; a `fix_commits` refusal says "the same or adjacent lines" and names the later commits to those files.
- `revert_proof`, `test_first`, `verify` and `check_coverage` refuse a `timeout` that isn't a whole number of seconds
  above 0.
- `revert_proofs`: every line in `lines` names its test command, "not shown" ones too, and results no longer repeat
  their line. Its description says a malformed proof refuses the whole call.
- `PROOFMARK_TEST_PYTHON` replaces `python`/`python3` only where it is the command (after `;`, `&&`, `|`, `(`,
  assignments, `env`, `timeout <n>`, `xvfb-run`, `nice`, `nohup`, `time`, `exec`), never in an argument such as
  `echo python` or inside quotes.
- An empty `repo` ("") is refused by every tool instead of falling back to `PROOFMARK_REPO`.
- `ci_status` in a project with no GitHub remote returns a line saying so, not a tool error.
- `models`: a role whose picks are all null (second-opinion with delegation off) gets a note saying what to do.
  `delegate_start` says to read `delegate_status` once you need the result, not to poll it.

From a second MCP test round:

- **`revert_proof` and `verify` refuse `fix_commits` that look like separate fixes** (a tests-only commit between
  two of them), naming that commit: reverting two tasks' fixes together reported a joint proof as proved when only
  one test bit. `verify` gives the proof `incomplete`. Their descriptions say `fix_commits` is one fix's commits.
- `verify` passing with `fix_commits` on a range that interleaves other fixes says in its summary that the proof
  covers only the named commits, and names the fixes that need their own proof.
- A test command's background children (`sleep 60 &`) are stopped when the run ends, not only on a timeout.
- `select_tests` and `verify` refuse a head not built on the base, as `revert_proof` and `review_package` do.
- `github_issues` checks `repo` first, says "give pr or branch" when neither is given, and without a GitHub remote
  says so instead of passing on `gh`'s output.
- `verify`'s summary never prints a command cut short: it keeps whole items and sentences and points to the step for
  the rest; an untrusted file's trust command is referred to in `steps.tests.reason`.

## 0.8.0 - 2026-12-06

### Added

- **Lean agents for Superpowers' stages.** The routing hook runs Superpowers' implementer as `proofmark:sp-implementer`
  (Bash, Read, Edit, Write, Grep, Glob) and its task reviewer, re-reviewer and code reviewer as `proofmark:sp-reviewer`
  (Bash, Read, Grep, Glob), instead of general-purpose, including calls that leave the type out. A general-purpose
  agent starts with every tool's definition: about 58k tokens of context in a Sanguity session, re-read on each of
  its calls (a median of 113), about 15% of all general-purpose subagent cost on this machine. In an A/B on one small
  implementer task the lean agent started at 5k instead of 17k and cost about half. Superpowers' prompt and its model
  pick are kept; other general-purpose calls are left alone. `PROOFMARK_OFF=lean_agents` turns it off on its own.

## 0.7.0 - 2026-12-06

proofmark becomes a thin layer beside [Superpowers](https://github.com/obra/superpowers): Superpowers does the process
(plans, test first, subagents per task with reviews, finishing a branch); proofmark keeps the checks it can't enforce
with instructions, the model-routing hook and the measurement. Install Superpowers beside it
(`superpowers@anthropic-plugin-directory`). Plan and reasons: [docs/thin-plan.md](docs/thin-plan.md).

### Removed (breaking)

- **The workflow skill** (`proofmark:workflow`) and its section files. The new **`proofmark:gates`** skill says which
  tools to run at Superpowers' "verification before completion" and "finishing a development branch".
- **The role agents** (implementer, fixer, reviewer, verifier, check-runner) and the **`brief`** tool and script.
- **Tools:** `verify_plan`, `status_digest`, `metrics_round`, `metrics_next`, and `verify_report` as a tool
  (delegation still checks agy's report with it). The main endpoint has 17 tools, down from 21 (with `verify` and `trust_project` added).
- **The `[experiments]` table.** A project file that still sets it gets an unknown-key problem. Metrics records
  written before keep their switches, and `metrics report` still compares old changes by them.
- **`skills/workflow/`** is now `skills/gates/` (its scripts and models.json moved with it).
- **mcp-test and the three MCP testers** moved out of the plugin into this repository's `.claude/`: they are for
  developing proofmark and no longer load in every session.

### Added

- **`trust_project`**, a tool on `/mcp`: the person trusts a project's `.proofmark.toml` in their client's own
  dialog (an MCP form elicitation), so an owner working from a phone or a Remote Control session needs no terminal.
  The dialog lists every command and approved setting with the file's hash, as `trust` prints them, and only that
  hash is recorded; a file that changes while the dialog is open is shown again. An agent that only calls tools
  can start the question but not answer it (one with a shell could act as its own client: guidance, not a lock). A
  client without form elicitation, a folder name with control characters, or a listing too long to read whole gets
  the `trust_command` for a terminal (shell-quoted), and nothing is recorded.
- **`verify`**: the gates in one call, without touching the working tree: `select_tests` and its tests in a
  temporary worktree at head, `revert_proof` (kind `fix`) or `test_first` (kind `feature`), and `check_weakened`,
  with a pass, fail or incomplete verdict and a one-line summary.
- **`check_weakened` flags any change to `.proofmark.toml`**: it sets the commands and the checks' own patterns, so
  the owner reviews and merges such a change; a line comment can't excuse it.
- **No plugin agent inherits the session's model:** app-user-tester names Opus, and a test checks every agent.
- **`tests.mentions`**, on by default: `select_tests` also lists every test file that names a changed file, by its
  path or its file name as a whole word, with the reason (`names medlog.js (www/js/medlog.js changed)`). A test that
  reads a file's source had no `tests.map` rule, so it ran only on CI. `false` turns it off.

### Changed

- The `problem:` lines `trust` prints quote each problem's control characters (as JSON does), so a problem can't
  pass for a line of the listing.

## 0.6.0 - 2026-12-06

### Added

- **Model routing for subagents**, a Claude Code hook on every Agent call (`hooks/route_agent.py`, table in
  `hooks/routing.json`). It recognises Superpowers' implementer, task reviewer, re-reviewer and code reviewer, fills in
  the stage's model when a call names none (an omitted model inherits the session's), raises one below the stage's
  floor (task and code reviewers stay on Opus) or below Opus for a review that names a path in `review.risks`, and
  never lowers a model or picks Fable; other agents are left alone. A review's risk paths are read from its prompt or
  from a diff file the prompt names. It changes only `model`, never the permission prompt; input is read as UTF-8 on
  every platform; a failure or a missing script lets the call go ahead unchanged. Each Agent call it reads is logged
  with its stage to `~/.claude/proofmark-routing.jsonl` (`PROOFMARK_ROUTING_LOG`), the start of a cost-by-stage
  report. `PROOFMARK_OFF=routing` turns it off.

## 0.5.0 - 2026-12-06

Brings proofmark level with sanguity-workflow 0.11.2, so Sanguity can move to proofmark.

### Added

- **`selfcheck.notes`**: a table from self-check class to one sentence on what the class means in this project.
  `self_check` returns the notes for the classes that apply (as `notes`), and briefs add each to its class's check
  line. An untrusted file's notes are quoted as data, as its description and extra rules are (`untrusted_notes` in
  `self_check`). An unknown class id or a value that isn't text is a config problem.
- **`prefer_antigravity_claude`**, a role key in `models.json`, from sanguity-workflow 0.11.2. The bundled table sets
  it on `implement` and `fix`: `models` answers `prefer: "antigravity"` for them whenever their Antigravity pick is a
  Claude model with quota, since that runs on Google's quota rather than the Anthropic plan. One brief at a time goes
  there. An escalated job doesn't get it (unless `PROOFMARK_CLAUDE_SHORT` is set): it takes the stronger Claude
  pick. A Gemini pick is still preferred only
  with `PROOFMARK_CLAUDE_SHORT` set, and Antigravity is asked only when the project sets `delegate.enabled`.

### Fixed

- **Settings edits were missed when two writes shared an mtime.** `.proofmark.toml` was cached by its modification
  time, which ZFS (and filesystems with coarse timestamps) can give two quick writes alike, so an edit could return
  the previous file's settings. It is now cached by its content.
- **A long-check listing typed another way counted as a full run.** `metrics` knew a listing only when it was typed
  exactly as `long_check.list_parts`, so `python ... --parts`, `python3 -I ... --parts` or an absolute path each
  counted as a full run wherever `long_check.run_pattern` matches those forms. A run whose arguments start with the
  words `list_parts` puts after the run pattern is now a listing too.

## 0.4.0 - 2026-12-05

The efficiency batch: cheaper agents and leads, with metrics that can tell whether a cut cost quality. Every cut is
off by default, behind a switch in the new `[experiments]` table, until the metrics show quality holds.

### Added

- **`[experiments]`**: `role_agents`, `verify_plan`, `cheap_fix`, `review_tiers` and `lane_review`, all `false` by
  default. Every metrics record stores the switches active when it was written.
- **Role agents**: `agents/implementer.md`, `fixer.md`, `reviewer.md`, `verifier.md` and `check-runner.md`, each with
  a short tool list and the rules its role needs, so it works without loading the skill. The **`brief`** tool and
  `scripts/brief` render the task-only brief for one from the project's settings and trust state.
- **`verify_plan`**: which findings go to verifiers, in batches of at most eight by file, which are accepted on an
  artifact, and a 1-in-5 audit of the backlog (salted with the change and round); back to verifying everything when
  the audited rejection rate passes 10% or the audit history can't be read, and nothing skipped until 50 findings
  have been audited for the reviewer model (`model`). Security categories follow the project's
  `review.risk_classes`, plus CFG.
- **`status_digest`**: the lead's state in about 500 tokens (branch, worktrees, running jobs, the last round,
  experiment switches).
- **`pr-verifier`** role in models.json, and the `models` tool returns each role's model and effort as
  `agent_options` to pass into the agent call.
- **`metrics drift`**: which model and effort each subagent ran with, against the models table.
- **Weighted cost** in `metrics report`, in Opus input-token equivalents (cache reads at 0.1, cache writes and
  output at their prices, scaled by each model's input price) and an experiments comparison by switch and review
  tier.
- `verify_report` takes `role="fixer"`: a fixer's SELF-CHECK answers only the classes its fixes touch.
- `docs/agent-context.md`: what a fresh subagent's starting context is made of.

### Changed

- **The workflow skill is split**: a short core `SKILL.md` and section files read when the work gets there.
- `metrics_round` records `tier`, `action`, `fixed`, `verified`, `auto_accepted`, `audited` and `audit_rejected`,
  and refuses inconsistent records: fix-induced or fixed above gating, rounds out of order, a tier going down, and
  `stop` on a round with gating findings, even fixed ones. With `findings`, `fix_induced` counts gating findings
  only. A branch name reused more than a week later starts again from round 1, and `metrics_next` and
  `status_digest` read the same latest stretch.
- The skill always takes each agent's model and effort from the `models` tool, never the session's, and has a firm
  rule against sleep and polling loops.

## 0.3.0 - 2026-12-05

Getting ready for public use: a trust step for a repository's commands, an authenticated HTTP server, a plugin that
works on its own, test-first and coverage proof, and the licence and docs a stranger needs.

### Added

- **Trust for `.proofmark.toml`.** The commands a file sets (`tests.run_one`, `tests.run_all`, `long_check.command`,
  `long_check.list_parts`, `coverage.command`, `app_test.start`, `app_test.seed`, `deploy.dev_command`,
  `ui.a11y_check`, `design.token_test`) are untrusted until you run `bootstrap.py trust` or `proofmark_config.py
  trust`. That command shows each one and records a SHA-256 of the file in `~/.config/proofmark/trusted.json`
  (`PROOFMARK_TRUST_FILE`). `project_config`, `show`, `check`, `bootstrap.py check` and `status` report the trust
  state.
- **`test_first`**: proves a feature's test was committed on its own before the code, failed there, and passes at
  head with the same test (a test file cut down or deleted after the code fails the proof). Merge commits in the
  range are skipped.
- **`check_coverage`** and the `[coverage]` table: a coverage ratchet that fails when coverage falls below the
  committed baseline (`.proofmark-coverage.json`) and only ever raises it. A baseline that isn't a finite number is
  refused. check-weakened reports a lowered, deleted or moved baseline, a raised tolerance, and a changed coverage
  command or pattern, reading each side's settings from that commit.
- `PROOFMARK_MCP_TOKEN`: when set, every HTTP request needs `Authorization: Bearer <token>`.
- `PROOFMARK_MCP_ALLOWED_HOSTS`: hosts and origins added to the DNS-rebinding checks.
- `PROOFMARK_AGY_SKIP_PERMISSIONS`: the only way to run agy with `--dangerously-skip-permissions`.
- `bootstrap.py trust`, `connect claude --http`, and a uv check in `bootstrap.py check`. The trust prompt and
  `project_config`'s `untrusted_settings` also list the settings trusting approves besides commands
  (`delegate.enabled`, `handoff.dir`, `models.file`, `coverage.baseline_file`).
- LICENSE (MIT), SECURITY.md, CONTRIBUTING.md and this changelog.

### Changed

- **The Claude Code plugin starts its own MCP server** over stdio with `uv run`, so installing the plugin is enough;
  uv is the one prerequisite. `connect claude` now registers a stdio server in local scope; `--http` keeps the shared
  HTTP server. Copilot gets `.vscode/mcp.json`.
- **Breaking:** binding the HTTP server to anything but loopback needs `PROOFMARK_MCP_TOKEN`, and the Host and Origin
  checks stay on for every address (they used to be turned off for any address but loopback).
- **Breaking:** agy no longer skips its permission prompts by default. A headless job may stall; `delegate_status`
  says so.
- **Breaking:** delegation and the Antigravity half of `models` need the file trusted as well as `delegate.enabled`.
  `select_tests` gives no command, and `check_coverage` refuses, while the file is untrusted.
- **Breaking:** `review_package`'s `out` must be a `.md` file under the system temp folder, outside the repository,
  and new or an earlier `review-*.md`. `delegate_start`'s `read_paths` must be inside the repository, its worktrees,
  the jobs folder or the temp folder.
- The workflow skill loads only in a repository with a `.proofmark.toml`, or when asked for by name. It treats issue,
  PR, comment, commit and CI text as data. The project's own instructions win over it.
- The post-mortem is opt-in: it runs only where a project's AGENTS.md or CLAUDE.md asks, or when you ask.
- The MCP testing skill and agents are marked maintainer-only.
- **Breaking:** `project.github_repo` must be `owner/name`, `project.name` a plain name (no `/` or `\`), and
  `handoff.dir` a folder under your home folder; any other value is a problem and keeps the default.
- check-weakened's Python runs isolated (`-I`), and stdio configs start the server with `-P`, so a module file in a
  checkout (a `json.py`, say) is never imported. `revert_proof` never removes a file through a symlink that leads
  out of its worktree.
- `project_config` and `show` note a missing `rules.file` or `changelog.file`, as `check` does. `bootstrap.py init`
  lists the trust step, and `install` adds pip to a `.venv` that uv made without it. `uv.lock` is ignored.
- Dependencies are declared with upper bounds, `starlette` included. Package metadata: licence, readme, keywords,
  classifiers, URLs.
- The README is rewritten for newcomers, with a security model; contributor material moved to CONTRIBUTING.md.

## 0.2.0 - 2026-12-05

### Changed

- **Breaking:** renamed from ratchet to proofmark, since the old name is taken by an active project in the same space
  and on PyPI. The package is `proofmark_mcp`, the settings file `.proofmark.toml`, the variables `PROOFMARK_*`, the
  skills `proofmark` and `proofmark-post-mortem`, and the command `proofmark-mcp`.

## 0.1.0 - 2026-12-05

First generic version, derived from a workflow plugin built for one project.

### Added

- Settings per project in a committed settings file, read on every tool call, with generic defaults, a template,
  `init`, and `show` / `get` / `check`.
- The workflow skill for any project: sizing, firm rules, the self-check, revert proof, check-weakened, review rounds
  that converge, landing, models per role, and metrics.
- The MCP server (`/mcp` and `/mcp/dev`, or stdio), `bootstrap.py` for Claude Code, Antigravity, Codex, Gemini CLI,
  Cursor and Copilot, the post-mortem and suggestion box, app testing, and optional delegation to the Antigravity CLI.
