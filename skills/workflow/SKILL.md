---
name: workflow
description: How to do any piece of Sanguity work (sanguity/sanguity) from issue to merge, efficiently: sizing the task, the project's firm rules, a Sanguity-specific self-check, targeted tests with proof they bite, independent review rounds that converge, briefing parallel agents lean, and landing (commits, changelog, PRs, dev, tags). Use at the start of any Sanguity fix, feature, batch of issues, review or closing check, and when briefing an agent for one. Not for the website repo (sanguity/sanguity.com).
---

# Sanguity workflow

One path from issue to merge. Where this skill and your saved notes or memory (if your agent keeps them)
disagree, the notes are newer: follow them, and fix this skill in the ratchet repository
(`skills/workflow/SKILL.md`), never in an installed copy under `.agents/skills`, which `bootstrap.py` overwrites.
Sources are in the ratchet README.

Any capable coding agent can follow this. Where it says "agent", it means a subagent or a separate session you
start; where Claude Code does something its own way, that is given as an example.

When the `ratchet` MCP server is connected, its tools do the steps below that need no judgment: use
`review_package`, `check_weakened`, `select_tests`, `revert_proof`, `self_check`, `verify_report` and the
`metrics_*` tools instead of running the scripts or doing the step by hand. Pass `repo` as your checkout or worktree.

## 1. Size the task

| Size | Examples | How |
|---|---|---|
| **Small** | a wording fix, one bug in one file | Do it yourself: no agents, no plan. §3–§5. |
| **Feature** | one issue, several files | Read the issue's *Done when*. Slice it (schema → server → UI → docs); test and commit each slice before the next. |
| **Batch** | 3+ independent issues | Parallel agents with [lean-brief.md](lean-brief.md), each in its own git worktree. Combine into one branch, then one closing check and one browser check. |
| **Review / closing check** | a milestone, the release bar | §6. One agent per area plus one for grouping and navigation, on the `closing-check` model (see [Models](#models)). |

Delegate only really parallel work, or a wide search where you need the answer and not the files. Never a lookup
you could do in three tool calls.

**Without subagents:** do a batch's tasks one after another, each from the lean brief in its own worktree and
branch, then combine. Run reviewers and verifiers as a fresh session or agent if you can; if not, as a separate
pass that rereads only the review package and the brief, not your own notes or verdict.

**Handing a brief to Antigravity:** where the MCP server has `delegate_start` and agy is signed in, a brief can go
to the Antigravity CLI instead of a subagent, on the model the `models` tool names for the role (see
[Models](#models)): `delegate_start(brief, base, branch, model=...)`, then `delegate_status(job)` every few
minutes. A lean brief makes a change (`kind="change"`, the default); a [review-round.md](review-round.md) prompt
with `kind="review"` and `base` at the commit under review gets a review that changes nothing. One job at a time,
so never as part of a parallel fan-out. Its `verification` checks the report, not the work: review the diff, or
verify the findings, as you would any agent's.

**Ultracode** (Claude Code's Workflow tool): with it off, run a workflow script only when the owner asks. With it
on, script only a Batch or a closing check; questions, lookups, Small tasks and a Feature's build stay with you, and
a Feature's review gets plain agents. Tokens may be free, but the owner's time isn't:
- Before each launch, say how many agents and how long. Keep a launch to about 15 agents. If a stage runs past the
  time you gave, stop it and finish here.
- End the script wherever your judgment is needed: combining, sorting findings, settling CANNOT VERIFY,
  `metrics round`. So a Batch's agents are one launch, its closing check another, fix and re-review a third.
- Closing check: one finder per area plus one for grouping and navigation; in a deep-pass area, a second finder
  split by actor. Verifiers take findings in batches of about 8; a second verifier only for blocking or important
  gating findings. Round 2 and later check only what the fixes touched.
- Set each stage's model and effort from the `models` tool. No judge panels or extra critics: the gating rule and
  the reviewers' COVERED / NOT COVERED lists do that job. Antigravity stays outside the script. A script's cache
  isn't the ledger.

**Skills in a worktree:** outside Claude Code (which loads this skill from the plugin), the installed copy in
`.agents/skills` is untracked, so a new worktree lacks it. Read it in the main checkout (the folder above
`git rev-parse --git-common-dir`), or run `python bootstrap.py skills --repo <worktree>` from the ratchet
repository.

**The lead's ledger** (Batch and Review): keep `ledger.md` in a temp folder outside the repo (your session's
scratchpad, where your agent has one; call that folder `$SCRATCH`), never in the repo. Add one line per task as
it changes (issue, branch, head SHA, status), and record every decision you make for the owner as
`Ruling: <what> — <why> — <cost if wrong>`. When your context is summarised or reset, trust the ledger and
`git log`, not your recollection, and never re-dispatch a task the ledger lists as done. The final report lists every Ruling.

New issues use **Problem / Proposal / Done when**. *Done when* is what review checks against.

## 2. Find the code

- The map is in README → Development, `docs/database.md` (tables, encrypted columns, what a delete removes) and
  `docs/importers.md`. CONTRIBUTING.md → "Run the tests" says which test file covers what.
- If `graphify-out/` exists, ask the graph first (`query_graph`, `affected`). Don't build one for a single task.
- Read the code a change calls, not only the lines it edits.

## 3. Build

**Firm rules** (CONTRIBUTING.md; tests enforce most of them, so this list is a reminder, not the guard):
fictional data only · anything health-related is encrypted (`atrest.FIELDS`, or listed as plain on purpose) ·
every route has its session dependency and a least-role `need()`, and goes in `test_security_refresh.py` and
docs/security-review.md · `el()` and `textContent`, never `innerHTML`, no inline script · outside requests only
through `server/net.py` and only when opted in · a schema change is a new numbered `SCHEMA` step plus
docs/database.md, with numbers assigned up front for parallel sessions · dependencies only via `requirements*.in`
plus `uv pip compile` · a new test file goes in check.yml (except `test_importer_*`) · no medical advice ·
prefer removing surface to adding guards.

**Bugs are prove-it:** the test fails on the base commit before you fix anything. Server tests always; browser
checks only when they guard a bug.

**Hard bugs:** build a fast, deterministic pass/fail signal before forming any theory. That signal is the main
work. In order of preference: a failing test at the right seam; a replay of a minimal fictional file or payload;
a loop that feeds malformed input; `git bisect run`. Pin the time and seeds. Find the root cause before changing
code; when it's unclear, log at each component boundary rather than guessing.

**Self-check before review.** For every class that applies to the diff, answer `CLEAR file:line`, `FIXED` or
`N/A (why)`. Reviewers sweep the same list.

| Id | Class | Check |
|---|---|---|
| ACC | Access | Route dependency + least-role `need()`. A profile not shared with you reads as not found, admins included. Share links, calendar feeds and phone secrets are scoped to one profile and revocable. |
| ENC | At rest and in logs | Health text encrypted on disk and in the DB. Nothing health-related in logs, errors or URLs. The activity log records only what it was designed to record. |
| IN | Untrusted input | Uploads, imports, phone and watch payloads, FHIR, settings files: size cap before read, unsafe paths and zips refused, one parser per input, a malformed input gives a warning (never a 500 or a half-finished import), stable source keys. |
| OUT | Output | Each output escaped for its format: HTML via `el()`, CSV, PDF text, log lines, filenames in headers. |
| NET | Outside requests | Only through `net.py`, only when opted in. Credentials never follow a redirect to another host. A request that timed out after it was sent has an unknown outcome and is never sent again. |
| CFG | Settings | Two reasonable settings must not combine to bypass ACC, NET or ENC; derive the pairs from the guard conditions in the code. A missing or unreadable setting means refusal, not a default that opens something. Know which wins: the settings file or the default. |
| FAIL | Fail closed | An exception, empty list or bad parse ends in refusal or nothing written. "Done" is shown only after the write succeeded. Every new broad `except`, `or default` and `pass` either refuses or says beside it why carrying on is safe. |
| DATA | Data safety | Delete and undo reach every copy (raw files, phone data, exports, backups). Ids never reused. State recorded only after the action. An interrupted background job leaves nothing behind. |
| A11Y | Accessibility | Focus kept and visible, spoken name contains the visible text, changes announced, works at 375/412 px, axe passes in browser_check. |
| DESIGN | Interface | Pages that change: the checks in [design-review.md](design-review.md). |
| DOC | Words | Docs, help text and CHANGELOG say what the code does today. No advice wording. |
| TEST | Tests bite | A negative case, an assertion that something was collected, revert proof (§4). Importer or normaliser diffs get one property-style test: never raises (a warning instead), the same twice, or read back unchanged. |

## 4. Verify

- Run only the test files the diff touches, plus these when they apply: `test_security_refresh.py` (routes,
  columns), `test_css_tokens.py` and `test_palette.py` (any `www/css` change), `test_doc_places.py` (docs naming
  app places), `test_ci_changes.py` (check.yml). CI judges the full suite.
- Capture the exit code; never pipe a test run into `tail` or `grep` and act on what's left:
  `python tests/test_x.py > "$SCRATCH/x.log" 2>&1; echo exit=$?`.
- **Revert proof** for every fix and new guard: revert just the fix and watch its test fail. Then restore it, watch
  it pass, and confirm `git status` shows only your intended files. A test that passes with the fix reverted is a
  finding. `revert_proof` does this from git. A revert by hand (sed, a script) can fail without an error: before
  running the test, check that `git diff` shows the fix gone, or a passing test proves nothing.
- UI: `python tests/browser_check.py --part <name>` for the affected part (`--parts` lists the twelve, each about 5-9
  minutes: opening, records to records-3, views and views-2, pages to pages-6). Agents run only their own new checks.
  The lead runs every part once per combined branch, four at a time as background jobs. A part runs alone: what it
  needs from earlier parts is made by an `if PART == …` prelude through the app, and a module goes in the file's
  top imports (`tests/test_browser_parts.py`). Screenshots only where layout changed, at 412 and 1400 px.
- Run a browser check that takes minutes in a detached worktree at the commit under test, not in the one you
  edit: its server reloads files as they change, and an edit made mid-run fails the run.
  `bc="$SCRATCH/bc-$(git rev-parse --short HEAD)"; git worktree add --detach "$bc" HEAD`, run the check from
  `$bc`, then `git worktree remove --force "$bc"`.
- **Before combining or merging:** run `sh <this skill's folder>/scripts/check-weakened BASE HEAD`. Every hit
  needs a reason; one without a reason is a blocking finding. Never weaken a check to get green.

## 5. Land

- Commit verified work without asking. Subjects say what changed. Put `Closes #N` in the body. End each message
  with the Co-Authored-By trailer your session's instructions give, and tell every agent you brief to do the same.
  Where the project's memory says otherwise about attribution, memory wins.
- A user-visible change gets an entry under `## [Unreleased]` in CHANGELOG.md.
- A structural edit of a large shared file (re-indenting or moving blocks of `tests/browser_check.py`) conflicts with
  every open PR touching it. Check them first (`gh pr list --json number,files --jq '.[] | select(any(.files[];
  .path == "<path>")) | .number'`; a `--search` matches text, not changed files), then land the structural commit
  first and alone, or keep it last in a stack and redo it on the new main rather than rebase it.
- Pull requests only when the owner says so. A tested stack is one PR, rebase-merged after one CI run.
  Merge-commit subjects name the PR and any conflict decisions.
- **Watch CI after every PR you open or push to**, without being asked: follow `gh pr checks <N>` until nothing is
  pending (in Claude Code, a Monitor that polls it), fix each failure on the branch, push, and watch again. Report when
  it's green or blocked on something real; the merge is still the owner's.
- **After every merge to main, redeploy dev from main** without asking (`$RATCHET_DEV_DEPLOY main`; dev is then at
  `$RATCHET_DEV_URL`), check it answers, and say so in the report. Deploying a branch before its merge changes a
  shared install: ask first unless the owner asked. If the variable isn't set, this machine has no dev install.
- **Never tag or release without stopping to tell the owner**, even when the release bar is met.
- When the task is done, run the post-mortem skill before your final message (`ratchet:post-mortem` in
  Claude Code, `sanguity-post-mortem` where it is installed in `.agents/skills`).

### Issues and milestones

Changes on GitHub are seen by everyone watching the repository. Beyond what this skill tells you to file or post
(backlog issues in §6 step 5, the hand-off comment), make them when the owner asked, or ask first.
- A new issue gets *Problem / Proposal / Done when*, a label from `gh label list`, and the milestone of the feature
  group or batch it belongs to. Findings that don't gate go to *Redesign backlog* (§6 step 5).
- Only a closing keyword closes an issue: `(#N)` in a subject doesn't. Each commit body says `Closes #N`, and the
  pull request body lists every issue it does, one `Closes #N` each. Put the pull request on the milestone.
- Before opening the pull request, run `github_issues(branch=...)`, and `github_issues(pr=N)` before asking for the
  merge. Each issue the work did must be in `will_close`. One in `will_not_close` is added to the body, or stays open
  on purpose and the body says why. Move each `not_on_milestone` issue, or say why it stays where it is.
- After the merge, run `github_issues(pr=N)` again. Close each `still_open` issue the work really did, with the
  commands it gives, and close the milestone once nothing on it is open.

## 6. Review rounds that converge

1. **Package:** `sh <this skill's folder>/scripts/review-package BASE HEAD [OUT]` writes the commits, files and
   diff to one file. Reviewers read that file, and look outside the diff only for a named risk.
2. **Brief** with [review-round.md](review-round.md): the package, the issue's *Done when*, the self-check, but not
   your verdict. Depth scales with risk, not size: auth, share links, the phone receiver, importers, data
   mutation, a deleted check, or changes to CI and test helpers get the deep pass. A "small refactor" in those
   paths counts as risky until shown otherwise. For a deleted guard, run `git log -S` to see whether a fix added it.
3. **Every finding names its actor:** anonymous, share-link holder, phone-secret holder, viewer, member, admin, or
   the author of an imported file. A finding where that actor already has the power the exploit grants is dropped.
4. **Verify before relaying:** a fresh agent per batch of about 8 findings runs the verifier prompt in
   [review-round.md](review-round.md), on the `closing-verifier` model (see [Models](#models); without
   subagents: a separate pass, as in §1).
   Only confirmed and unresolved findings reach you, and you still check each one you relay.
5. **Sort:** gating means a regression in a path the round changed, data safety, privacy, security, or an
   accessibility blocker. Everything else gets one issue each in *Redesign backlog* (#20), labelled `polish`,
   `pre-existing`, `palette`, or `privacy` (a trade-off needing the owner). A data-safety fault that predates the
   round, in a path the round didn't change, goes to the backlog as `pre-existing,safety`. Findings bundled into one
   issue (a closing check's issue per area) take the most serious label of any of them (`security`, `privacy`,
   `safety`), or those items get their own issue: the release bar reads labels. Requirements the
   reviewer could not verify from the diff come back as their own list, and the lead settles each. Then log the
   round (see [Measuring](#measuring)).
6. **Fix with one agent** given the whole list of gating findings, not one agent per finding. Then run one scoped
   re-review: each fix checked, and the code it added attacked.
7. **Make it a check:** for a confirmed gating bug, write a pattern that matches it and show that it hits the
   original. Widen it one step at a time, stopping when most matches are noise. Keep it as a test in `tests/`.
   The same class turning up in two rounds always becomes a test.
8. **Stop** when a round finds nothing that gates. After round 3, do a remove-surface pass before round 4, and tell
   the owner if round 5 still gates. The same class failing two rounds in a row means changing approach or model:
   ask `models` again with `escalate` one higher, and at the top of the ladder ask the owner.
9. **Before a release**, or at a closing check whose milestone changed pages people use, also run the `app-test`
   skill: one tester using the app as five kinds of user. Its findings are sorted as in step 5.

### Models

Each job has a role, and [models.json](models.json) says which model takes it. Ask the `models` tool
(`models(role="closing-check")`) before giving work out: it returns the Claude Code model and effort for the agent or
workflow stage, and the Antigravity model to pass to `delegate_start` when the role uses one, from what agy offers
now and with quota left. Without the tool, read models.json as its `about` says. Tell it about the job:
  - `size="small"` for a Small task (§1) with no risk line: PR review drops to medium effort, implementation to
    Sonnet. Most changes are small, so this is where most of the saving is.
  - `risk=True` when `review_package` lists auth, share links or the phone receiver, or the change touches ACC, IN,
    OUT, NET or ENC: PR and closing-check reviewers take the `security-review` model. Risk overrides size.
  - `escalate=1`, then 2, when the same class fails two rounds in a row (§6 step 8): it climbs the role's ladder
    (e.g. Opus high, xhigh, max). Past the top it tells you to ask the owner.
- **Fable is never picked.** The owner's rule: not unless absolutely necessary, and ask first. Where it would help
  most (closing checks, security re-reviews, design judging) the tool offers it under `ask_first`; use it only when
  the owner approves it for that job. Opus for you, implementation, reviews and verifiers; Sonnet for fixes, rebases
  and CI; Haiku for wide searches. Nothing that must run a check goes below medium.
- Set the model on the agent or the workflow stage (`model: 'fable'`, `effort: 'high'`), not by switching your
  session. If the owner switched the session to Fable for a check, tell them when it's done so they can switch back.
- **A second opinion:** beside each PR review or closing-check round, hand the same prompt to Antigravity as a
  review job on the `second-opinion` model, with the package in `read_paths` so agy can open it. Another model
  family misses different things. Verify its findings like any others.
- Claude models through Antigravity use Google's quota, not the owner's Anthropic plan. When the owner says Claude
  usage is short, a self-contained `implement` or `fix` brief can go there. With `RATCHET_CLAUDE_SHORT=1` set, the
  tool says so itself (`prefer: "antigravity"`) for those roles, so the owner needn't tell every session.
- The owner can leave a model out with `RATCHET_CLAUDE_MODELS` (e.g. `opus,sonnet,haiku` where Fable costs credits).

## Reports

- About 40 lines at most: head SHA, what ran with exit codes, the self-check, deviations, and what you noticed but
  didn't fix (it goes to the backlog, not into the next brief). Name files and SHAs instead of pasting output.
- Each check is **pass, fail, not run, or blocked**, with the reason. No "should", "probably" or "looks fine"
  about something that could have been run.
- **The lead checks agents' claims** before combining: `git log --oneline BASE..HEAD` and `git diff --stat` on the
  reported head must match the report, and `check-weakened` runs on it.
- UI reports end with an evidence line saying what produced the evidence and what wasn't tested, e.g.
  "Chromium emulation at 412 and 1400 px, axe, keyboard walk; real touch and a screen reader not tested".

## Measuring

Whether this workflow pays is measured, not assumed. Claude Code agents' token use and full browser-check runs come from
their transcripts on their own; other agents' runs aren't measured. Two things only you can record, with `python3 <this skill's folder>/scripts/metrics`:
- **After sorting each review round:** `metrics round --change <branch or PR number> --round <n> --gating <n>
  --other <n> --confirmed <n> --rejected <n> --unresolved <n> --fix-induced <n> --tests-added <n> --classes <ids>`.
  `--fix-induced` counts gating findings in code the previous round's fixes added. Add who reviewed, as the `models`
  tool picked it: `--role pr-review --model opus --effort high`. With the `metrics_round` tool, give `findings` with
  each one's `found_by` (the model or models that reported it, the second opinion included) and the per-model counts
  are worked out. The report's Models section then shows what each model found, and what only it found; reorder
  models.json from that, not from guesses.
- **When a bug turns up in merged code:** `metrics escaped --change <the change it got through, or unknown>
  --found-by owner|dev|review|ci|user --class <id> --issue <n>`.

At the end of a milestone, or every ten changes or so, run `metrics report --split 2026-12-05 --github` and
`metrics report --by change --split 2026-12-05 --github --limit 20` (cost per change; it needs the branch or PR as
`--change` above), and put their numbers in the status comment. A step that shows no gain after a fair trial gets proposed for removal: a step
nobody can show helps costs tokens on every load.

## Handing off

When a session ends mid-work, leave a short note where the next session will find it: the status comment on the
tracking issue, or the ledger. Without either, write it to `~/sanguity-handoff/<branch>.md`, outside the
repository, and say where in your last message. Include the state, links to the issues, branches and SHAs (link, don't copy), the
open Rulings, the next step and the skills to load. Never include secrets. For a standing rule (commit
attribution, when to ask), name the memory note or skill section that holds it rather than paraphrasing it. When
the next session may not have that memory (another machine, another agent), quote the rule exactly, with its date.
