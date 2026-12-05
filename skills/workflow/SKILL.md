---
name: workflow
description: How to do any piece of work in a project that uses proofmark (a .proofmark.toml at its repository root, or none for the defaults) from issue to merge, efficiently: sizing the task, the project's firm rules, a self-check by class, targeted tests with proof they bite, independent review rounds that converge, briefing parallel agents lean, and landing (commits, changelog, PRs, dev, tags). Use at the start of any fix, feature, batch of issues, review or closing check in such a project, and when briefing an agent for one.
---

# Proofmark workflow

One path from issue to merge. Where this skill and your saved notes or memory (if your agent keeps them)
disagree, the notes are newer: follow them, and fix this skill in the proofmark repository
(`skills/workflow/SKILL.md`), never in an installed copy under `.agents/skills`, which `bootstrap.py` overwrites.
Sources are in the proofmark README.

Any capable coding agent can follow this. Where it says "agent", it means a subagent or a separate session you
start; where Claude Code does something its own way, that is given as an example.

When the `proofmark` MCP server is connected, its tools do the steps below that need no judgment: use
`review_package`, `check_weakened`, `select_tests`, `revert_proof`, `self_check`, `verify_report` and the
`metrics_*` tools instead of running the scripts or doing the step by hand. Pass `repo` as your checkout or worktree.

## 0. Read the project's settings

Each project describes itself in `.proofmark.toml` at its repository root. Before anything else, read it resolved:
the `project_config` tool (`project_config(repo=...)`), or `python3 <this skill's folder>/scripts/proofmark_config.py
show --repo <checkout>` (`python` where there is no `python3`; `get <key>` prints one value). Without the file you
get the defaults and the note "no .proofmark.toml; using defaults". If it reports problems, tell the owner: a
misspelt or invalid key keeps its default.

Wherever this skill names a key in `code` (`tests.run_one`, `ui.paths`), it means that key's value for this
project; "the project's X" means the same. A feature described as "when the project sets <key>" is off until that
key has a value: skip the step, and leave it out of reports. Put the values an agent needs into its brief, so it
needn't look them up.

## 1. Size the task

| Size | Examples | How |
|---|---|---|
| **Small** | a wording fix, one bug in one file | Do it yourself: no agents, no plan. §3–§5. |
| **Feature** | one issue, several files | Read the issue's *Done when*. Slice it (data → logic → interface → docs); test and commit each slice before the next. |
| **Batch** | 3+ independent issues | Parallel agents with [lean-brief.md](lean-brief.md), each in its own git worktree. Combine into one branch, then one closing check, and one full long check when the project sets `long_check.command`. |
| **Review / closing check** | a milestone, a release | §6. One agent per area (`review.areas`, or each top-level folder when it is empty), plus one for grouping and navigation when the project sets `ui.paths`, on the `closing-check` model (see [Models](#models)). |

Delegate only really parallel work, or a wide search where you need the answer and not the files. Never a lookup
you could do in three tool calls.

**Without subagents:** do a batch's tasks one after another, each from the lean brief in its own worktree and
branch, then combine. Run reviewers and verifiers as a fresh session or agent if you can; if not, as a separate
pass that rereads only the review package and the brief, not your own notes or verdict.

**Handing a brief to Antigravity** (when the project sets `delegate.enabled`): where the MCP server has
`delegate_start` and agy is signed in, a brief can go to the Antigravity CLI instead of a subagent, on the model the
`models` tool names for the role (see [Models](#models)): `delegate_start(brief, base, branch, model=...)`, then
`delegate_status(job)` every few minutes. A lean brief makes a change (`kind="change"`, the default); a
[review-round.md](review-round.md) prompt with `kind="review"` and `base` at the commit under review gets a review
that changes nothing. One job at a time, so never as part of a parallel fan-out. Its `verification` checks the
report, not the work: review the diff, or verify the findings, as you would any agent's.

**Ultracode** (Claude Code's Workflow tool): with it off, run a workflow script only when the owner asks. With it
on, script only a Batch or a closing check; questions, lookups, Small tasks and a Feature's build stay with you, and
a Feature's review gets plain agents. Tokens may be free, but the owner's time isn't:
- Before each launch, say how many agents and how long. Keep a launch to about 15 agents. If a stage runs past the
  time you gave, stop it and finish here.
- End the script wherever your judgment is needed: combining, sorting findings, settling CANNOT VERIFY,
  `metrics round`. So a Batch's agents are one launch, its closing check another, fix and re-review a third.
- Closing check: one finder per area, plus one for grouping and navigation when the project sets `ui.paths`; in a
  deep-pass area, a second finder split by actor. Verifiers take findings in batches of about 8; a second verifier
  only for blocking or important gating findings. Round 2 and later check only what the fixes touched.
- Set each stage's model and effort from the `models` tool. No judge panels or extra critics: the gating rule and
  the reviewers' COVERED / NOT COVERED lists do that job. Antigravity stays outside the script. A script's cache
  isn't the ledger.

**Skills in a worktree:** outside Claude Code (which loads this skill from the plugin), the installed copy in
`.agents/skills` is untracked, so a new worktree lacks it. Read it in the main checkout (the folder above
`git rev-parse --git-common-dir`), or run `python bootstrap.py skills --repo <worktree>` from the proofmark
repository. `.proofmark.toml` is tracked, so every worktree has its own.

**The lead's ledger** (Batch and Review): keep `ledger.md` in a temp folder outside the repo (your session's
scratchpad, where your agent has one; call that folder `$SCRATCH`), never in the repo. Add one line per task as
it changes (issue, branch, head SHA, status), and record every decision you make for the owner as
`Ruling: <what> — <why> — <cost if wrong>`. When your context is summarised or reset, trust the ledger and
`git log`, not your recollection, and never re-dispatch a task the ledger lists as done. The final report lists every Ruling.

New issues use **Problem / Proposal / Done when**. *Done when* is what review checks against.

## 2. Find the code

- The map is in the files `docs.map` names: what lives where, how to run things, and which test file covers what.
- When the project sets `docs.code_graph_dir` and that folder exists, ask the code-graph tool that built it first
  (for example graphify's MCP server: `query_graph`, `affected`). Proofmark doesn't provide these tools; without them,
  read the folder's report directly. Don't build a graph for a single task.
- Read the code a change calls, not only the lines it edits.

## 3. Build

**Firm rules** are in the project's rules file (`rules.file`), plus any stated in `rules.extra`. Read them before
you build. Tests enforce most of them, so they are a reminder, not the guard. In every project:
- Test and demo data is fictional, never real people's (unless the project sets `rules.fictional_data = false`).
- Prefer removing surface to adding guards.
- When the project sets `schema.numbered_steps`, a schema change is a new numbered step, described in
  `schema.doc`, with numbers assigned up front for parallel sessions.

**Bugs are prove-it:** the test fails on the base commit before you fix anything. Unit and integration tests
always; slow checks (the long check, browser steps) only when they guard a bug.

**Hard bugs:** build a fast, deterministic pass/fail signal before forming any theory. That signal is the main
work. In order of preference: a failing test at the right seam; a replay of a minimal fictional file or payload;
a loop that feeds malformed input; `git bisect run`. Pin the time and seeds. Find the root cause before changing
code; when it's unclear, log at each component boundary rather than guessing.

**Self-check before review.** For every class in `selfcheck.classes` that applies to the diff, answer
`CLEAR file:line`, `FIXED` or `N/A (why)`. Reviewers sweep the same list. A11Y and DESIGN apply only when the
project sets `ui.paths`. The rules file may add project-specific checks to any class. `self_check` scans the paths
and added lines that `selfcheck.paths` and `selfcheck.lines` give, or generic ones where they give none.

| Id | Class | Check |
|---|---|---|
| ACC | Access | Every entry point (route, command, handler, job) checks who is calling and grants the least role that needs it. A resource the caller may not see reads as not found, not as forbidden. Links, tokens and keys handed out are scoped to one resource and revocable. |
| ENC | At rest and in logs | Data the rules call sensitive is protected on disk and in the database as they require. Nothing sensitive in logs, errors or URLs. Each log records only what it was designed to record. |
| IN | Untrusted input | Uploads, imports, request bodies, files and payloads from other systems: size cap before read, unsafe paths and archives refused, one parser per input, a malformed input gives a warning (never a crash, a 500 or a half-finished import), stable source keys. |
| OUT | Output | Each output escaped for its format: HTML, SQL, shell, CSV, PDF text, log lines, filenames in headers. |
| NET | Outside requests | Only through the project's one place for them, and only when enabled. Credentials never follow a redirect to another host. A request that timed out after it was sent has an unknown outcome and is never sent again. |
| CFG | Settings | Two reasonable settings must not combine to bypass ACC, NET or ENC; derive the pairs from the guard conditions in the code. A missing or unreadable setting means refusal, not a default that opens something. Know which wins: the settings file or the default. |
| FAIL | Fail closed | An exception, empty list or bad parse ends in refusal or nothing written. "Done" is shown only after the write succeeded. Every new broad `except`, `or default` and `pass` either refuses or says beside it why carrying on is safe. |
| DATA | Data safety | Delete and undo reach every copy (raw files, caches, exports, backups). Ids never reused. State recorded only after the action. An interrupted background job leaves nothing behind. |
| A11Y | Accessibility | Only when the project sets `ui.paths`. Focus kept and visible, spoken name contains the visible text, changes announced, works at each `ui.viewports` width, and `ui.a11y_check` passes (a check by hand when it is empty). |
| DESIGN | Interface | Only when the project sets `ui.paths`. Pages that change: the checks in [design-review.md](design-review.md). |
| DOC | Words | Docs (`docs.paths`), help text and the changelog say what the code does today. |
| TEST | Tests bite | A negative case, an assertion that something was collected, revert proof (§4). A new test file is run by CI: check that `tests.run_all`, or the workflow under `ci.paths` that runs the tests, picks it up when it lists files by name. Diffs in `tests.property_paths` (by default parsers, importers, uploads and normalisers; "" turns it off) get one property-style test: never raises (a warning instead), the same twice, or read back unchanged. |

## 4. Verify

- Run only the test files the diff touches, plus the ones `tests.rules` and `tests.line_rules` name for the paths
  and lines you changed (`select_tests` lists both, with each rule's `why`). CI judges the full suite
  (`tests.run_all`).
- Capture the exit code; never pipe a test run into `tail` or `grep` and act on what's left: run `tests.run_one`
  with `{files}` filled in, as `<command> > "$SCRATCH/x.log" 2>&1; echo exit=$?`.
- **Revert proof** for every fix and new guard: revert just the fix and watch its test fail. Then restore it, watch
  it pass, and confirm `git status` shows only your intended files. A test that passes with the fix reverted is a
  finding. `revert_proof` does this from git. A revert by hand (sed, a script) can fail without an error: before
  running the test, check that `git diff` shows the fix gone, or a passing test proves nothing.
- **The long check** (when the project sets `long_check.command`): a change in `long_check.paths` needs it. Run the
  affected part with `long_check.command`, `{part}` filled in (`long_check.list_parts` lists the parts). Agents run
  only their own new checks. The lead runs every part once per combined branch, `long_check.parallel` at a time as
  background jobs. A part must run alone: what it needs from earlier parts, it makes itself.
- UI (when the project sets `ui.paths`): screenshots only where layout changed, at the `ui.screenshot_widths`.
- Run a check that takes minutes in a detached worktree at the commit under test, not in the one you edit: a dev
  server that reloads files as they change fails the run when an edit lands mid-run.
  `bc="$SCRATCH/bc-$(git rev-parse --short HEAD)"; git worktree add --detach "$bc" HEAD`, run the check from
  `$bc`, then `git worktree remove --force "$bc"`.
- **Before combining or merging:** run `sh <this skill's folder>/scripts/check-weakened BASE HEAD`. Every hit
  needs a reason; one without a reason is a blocking finding. Never weaken a check to get green.

## 5. Land

- Commit verified work without asking. Subjects say what changed. Put `Closes #N` in the body. End each message
  with the Co-Authored-By trailer your session's instructions give, and tell every agent you brief to do the same.
  Where the project's memory says otherwise about attribution, memory wins.
- A user-visible change gets an entry under `changelog.section` in `changelog.file`, unless the project sets
  `changelog.file = ""` (no changelog).
- A structural edit of a large shared file (re-indenting or moving blocks of one in `shared_files`) conflicts with
  every open PR touching it. Check them first (`gh pr list --json number,files --jq '.[] | select(any(.files[];
  .path == "<path>")) | .number'`; a `--search` matches text, not changed files), then land the structural commit
  first and alone, or keep it last in a stack and redo it on the new default branch rather than rebase it.
- Pull requests: with `git.open_prs = "ask"` (the default), only when the owner says so; with `"auto"`, open one
  when a stack is tested. A tested stack is one PR, merged by `git.merge_method` after one CI run. Merge-commit
  subjects name the PR and any conflict decisions.
- **Watch CI after every PR you open or push to**, without being asked: follow `gh pr checks <N>` until nothing is
  pending (in Claude Code, a Monitor that polls it), fix each failure on the branch, push, and watch again. Report when
  it's green or blocked on something real; the merge is still the owner's.
- **After every merge to `project.default_branch`, redeploy dev from it** without asking, when the project sets
  `deploy.dev_after_merge`: run `deploy.dev_command` (`$PROOFMARK_DEV_DEPLOY` wins) with the branch name; dev then
  answers at `deploy.dev_url` (`$PROOFMARK_DEV_URL` wins). Check it answers, and say so in the report. Deploying a
  branch before its merge changes a shared install: ask first unless the owner asked. With no command set, this
  machine has no dev install.
- **Never tag or release without stopping to tell the owner**, even when the release bar is met (when the project
  sets `github.milestones`: nothing open on the milestone carries a label in `github.severity_labels`).
- When the task is done, run the post-mortem skill before your final message (`proofmark:post-mortem` in
  Claude Code, `proofmark-post-mortem` where it is installed in `.agents/skills`).

### Issues and milestones

Changes on GitHub are seen by everyone watching the repository. Beyond what this skill tells you to file or post
(backlog issues in §6 step 5, the hand-off comment), make them when the owner asked, or ask first.
- A new issue gets *Problem / Proposal / Done when*, a label from `gh label list` (`github.bug_label` for a bug),
  and, when the project sets `github.milestones`, the milestone of the feature group or batch it belongs to.
  Findings that don't gate go to the backlog (§6 step 5).
- Only a closing keyword closes an issue: `(#N)` in a subject doesn't. Each commit body says `Closes #N`, and the
  pull request body lists every issue it does, one `Closes #N` each. With milestones, put the pull request on the
  milestone.
- Before opening the pull request, run `github_issues(branch=...)`, and `github_issues(pr=N)` before asking for the
  merge. Each issue the work did must be in `will_close`. One in `will_not_close` is added to the body, or stays open
  on purpose and the body says why. Move each `not_on_milestone` issue, or say why it stays where it is.
- After the merge, run `github_issues(pr=N)` again. Close each `still_open` issue the work really did, with the
  commands it gives, and close the milestone once nothing on it is open.

## 6. Review rounds that converge

1. **Package:** `sh <this skill's folder>/scripts/review-package BASE HEAD [OUT]` writes the commits, files and
   diff to one file. Reviewers read that file, and look outside the diff only for a named risk.
2. **Brief** with [review-round.md](review-round.md): the package, the issue's *Done when*, the self-check, but not
   your verdict. Depth scales with risk, not size: a path in `review.risks` (by default auth, data and schema, CI,
   test helpers, and untrusted input: parsers, importers, uploads), a change touching a class in
   `review.risk_classes`, data mutation, or a deleted check gets the deep pass. A "small refactor" in those paths
   counts as risky until shown otherwise. For a deleted guard, run `git log -S` to see whether a fix added it.
3. **Every finding names its actor**, one of `review.actors`. A finding where that actor already has the power the
   exploit grants is dropped.
4. **Verify before relaying:** a fresh agent per batch of about 8 findings runs the verifier prompt in
   [review-round.md](review-round.md), on the `closing-verifier` model (see [Models](#models); without
   subagents: a separate pass, as in §1).
   Only confirmed and unresolved findings reach you, and you still check each one you relay.
5. **Sort:** gating means a regression in a path the round changed, data safety, privacy, security, or an
   accessibility blocker. Everything else gets one issue each in the backlog (on the `github.backlog_milestone`
   milestone when the project sets `github.milestones`), labelled with one of `github.backlog_labels`, or with the
   privacy entry of `github.severity_labels` for a trade-off needing the owner. A data-safety fault that predates
   the round, in a path the round didn't change, goes to the backlog labelled with the pre-existing entry of
   `github.backlog_labels` and the data-safety entry of `github.severity_labels`. Where the project has no such
   entry, use the closest label `gh label list` shows, and say so. Findings bundled into one issue (a closing
   check's issue per area) take the most serious label of any of them (the first that applies in `github.severity_labels`), or
   those items get their own issue: the release bar reads labels. Requirements the reviewer could not verify from
   the diff come back as their own list, and the lead settles each. Then log the round (see [Measuring](#measuring)).
6. **Fix with one agent** given the whole list of gating findings, not one agent per finding. Then run one scoped
   re-review: each fix checked, and the code it added attacked.
7. **Make it a check:** for a confirmed gating bug, write a pattern that matches it and show that it hits the
   original. Widen it one step at a time, stopping when most matches are noise. Keep it as a test in `tests.dirs`.
   The same class turning up in two rounds always becomes a test.
8. **Stop** when a round finds nothing that gates. After round `review.remove_surface_round` (3 by default), do a
   remove-surface pass before the next round; tell the owner if round `review.tell_owner_round` still gates; never
   go past `review.max_rounds`. The same class failing two rounds in a row means changing approach or model: ask
   `models` again with `escalate` one higher, and at the top of the ladder ask the owner.
9. **Before a release**, or at a closing check whose milestone changed pages people use, also run the `app-test`
   skill when the project sets `app_test.start`: one tester using the app as each of `app_test.personas`. Its
   findings are sorted as in step 5.

### Models

Each job has a role, and [models.json](models.json) (or the project's `models.file`) says which model takes it. Ask
the `models` tool (`models(role="closing-check")`) before giving work out: it returns the Claude Code model and
effort for the agent or workflow stage, and, when the project sets `delegate.enabled`, the Antigravity model to pass
to `delegate_start` when the role uses one, from what agy offers now and with quota left. Without the tool, read
models.json as its `about` says. Tell it about the job:
  - `size="small"` for a Small task (§1) with no risk line: PR review drops to medium effort, implementation to
    Sonnet. Most changes are small, so this is where most of the saving is.
  - `risk=True` when `review_package` lists a risk (a path in `review.risks`), or the change touches a class in
    `review.risk_classes`: PR and closing-check reviewers take the `security-review` model. Risk overrides size.
  - `escalate=1`, then 2, when the same class fails two rounds in a row (§6 step 8): it climbs the role's ladder
    (e.g. Opus high, xhigh, max). Past the top it tells you to ask the owner.
- **A model in `models.ask_first` is never picked** (by default Fable: not unless absolutely necessary, and ask
  first). Where it would help most (closing checks, security re-reviews, design judging) the tool offers it under
  `ask_first`; use it only when the owner approves it for that job. Opus for you, implementation, reviews and
  verifiers; Sonnet for fixes, rebases and CI; Haiku for wide searches. Nothing that must run a check goes below
  medium.
- Set the model on the agent or the workflow stage (`model: 'opus'`, `effort: 'high'`), not by switching your
  session. If the owner switched the session's model for a check, tell them when it's done so they can switch back.
- **A second opinion** (when the project sets `delegate.enabled`): beside each PR review or closing-check round,
  hand the same prompt to Antigravity as a review job on the `second-opinion` model, with the package in
  `read_paths` so agy can open it. Another model family misses different things. Verify its findings like any
  others.
- Claude models through Antigravity use Google's quota, not the owner's Anthropic plan. When the owner says Claude
  usage is short, a self-contained `implement` or `fix` brief can go there (with `delegate.enabled`). With
  `PROOFMARK_CLAUDE_SHORT=1` set, the tool says so itself (`prefer: "antigravity"`) for those roles, so the owner
  needn't tell every session.
- The owner can leave a model out with `PROOFMARK_CLAUDE_MODELS` (e.g. `opus,sonnet,haiku` where Fable costs credits).

## Reports

- About 40 lines at most: head SHA, what ran with exit codes, the self-check, deviations, and what you noticed but
  didn't fix (it goes to the backlog, not into the next brief). Name files and SHAs instead of pasting output.
- Each check is **pass, fail, not run, or blocked**, with the reason. No "should", "probably" or "looks fine"
  about something that could have been run.
- **The lead checks agents' claims** before combining: `git log --oneline BASE..HEAD` and `git diff --stat` on the
  reported head must match the report, and `check-weakened` runs on it.
- UI reports (when the project sets `ui.paths`) end with an evidence line saying what produced the evidence and what
  wasn't tested, e.g. "Chromium emulation at 375 and 1280 px, the accessibility check, keyboard walk; real touch and
  a screen reader not tested".

## Measuring

Whether this workflow pays is measured, not assumed. Claude Code agents' token use and full long-check runs (the
commands `long_check.run_pattern` matches) come from their transcripts on their own; other agents' runs aren't
measured. Each record carries `project.name`, and reports show only this project unless asked for all. Two things
only you can record, with `python3 <this skill's folder>/scripts/metrics`:
- **After sorting each review round:** `metrics round --change <branch or PR number> --round <n> --gating <n>
  --other <n> --confirmed <n> --rejected <n> --unresolved <n> --fix-induced <n> --tests-added <n> --classes <ids>`.
  `--fix-induced` counts gating findings in code the previous round's fixes added. Add who reviewed, as the `models`
  tool picked it: `--role pr-review --model opus --effort high`. With the `metrics_round` tool, give `findings` with
  each one's `found_by` (the model or models that reported it, the second opinion included) and the per-model counts
  are worked out. The report's Models section then shows what each model found, and what only it found; reorder
  models.json from that, not from guesses.
- **When a bug turns up in merged code:** `metrics escaped --change <the change it got through, or unknown>
  --found-by owner|dev|review|ci|user --class <id> --issue <n>`.

At the end of a milestone, or every ten changes or so, run `metrics report --github` and
`metrics report --by change --github --limit 20` (cost per change; it needs the branch or PR as `--change` above).
Both split before and after `metrics.adopted` when the project sets it; `--split <date>` splits elsewhere. Put their
numbers in the status comment (on `github.tracking_issue`, when the project sets it). They are judged against
`metrics.targets`. A step that shows no gain after a fair trial gets proposed for removal: a step nobody can show
helps costs tokens on every load.

## Handing off

When a session ends mid-work, leave a short note where the next session will find it: the status comment on the
tracking issue (`github.tracking_issue`, when the project sets it), or the ledger. Without either, write it to
`<handoff.dir>/<branch>.md` (`{project}` in it is `project.name`; by default
`~/.proofmark/handoff/<project.name>`), outside the repository, and say where in your last message. Include the
state, links to the issues, branches and SHAs (link, don't copy), the open Rulings, the next step and the skills to
load. Never include secrets. For a standing rule (commit attribution, when to ask), name the memory note or skill
section that holds it rather than paraphrasing it. When the next session may not have that memory (another
machine, another agent), quote the rule exactly, with its date.
