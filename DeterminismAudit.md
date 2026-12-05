# Determinism audit: ratchet 0.3.1

Date: 2026-12-04. Scope: every instruction in this plugin (`SKILL.md`, `lean-brief.md`, `review-round.md`,
`design-review.md`, `README.md`), checked against the local Sanguity checkout at `b3ddb556` to see what its tests
and CI already enforce.

The question for each instruction: does it need judgment, or could a script, test, hook or permission rule do it
the same way every time? An instruction that a machine can check costs tokens on every skill load and still gets
skipped. A check costs nothing and doesn't get skipped.

## 1. What was pruned in this pass

| Where | Removed or changed | Why |
|---|---|---|
| README, "What changes when Claude uses it" | Replaced about 75 lines with a 5-bullet summary pointing at `SKILL.md` | It retold the skill section by section, including a second copy of the self-check table. Two copies drift. |
| README, Files table | Dropped "about 150 lines" | A size claim that goes stale on every edit. |
| SKILL §1 | Delegation rule cut to two sentences | Same meaning, fewer words. |
| SKILL §5 | Dropped "End with the attribution trailer your session's instructions give" | The harness already injects the trailer into every session. The line restated it. Restored in 0.9.4: agents followed an older memory note and left the trailer out, so the skill says it again. |
| SKILL §6 step 1 | Dropped what `review-package` refuses | The script enforces it and says so in its own error. The lead doesn't need to know. |
| SKILL §6 step 4 | Verifier rules now point to the verifier prompt in `review-round.md` | The rules were written out twice: once in the skill, once in the template the verifier actually gets. |
| `lean-brief.md` | Dropped the screenshot rule and the broad-`except` rule | The brief already tells the agent to load the skill and follow §3 and §4, which hold both rules. `check-weakened` also flags broad excepts. |
| `review-round.md` | Dropped the closing paragraph | It repeated §3 (prove-it) and §6 steps 4 and 5. The lead reads the skill, not this file. |
| `design-review.md` | Dropped the attribution sentence. Renamed "Mode: always operate" to "A quiet tool" | Provenance is already in the README's sources table. "Operate" is another project's jargon. |
| Both manifests | Version 0.3.0 to 0.3.1 | The README's "Changing it" rule. |

Net change: 97 lines removed, 33 added. The skill itself is 159 lines, down from 163.

**Overlap left on purpose.** The `lean-brief.md` report block and the skill's "Reports" section say similar
things. The brief is the template an agent fills in, the skill is the rule the lead checks against. The actor list
appears in §6 step 3 and in the reviewer prompt, for the same reason.

## 2. Already deterministic

These need no change. They are listed so nobody adds instructions that duplicate them.

| Rule | Enforced by |
|---|---|
| Health text encrypted or listed as plain on purpose | `test_security_refresh.py` (every text column is in `atrest.FIELDS` or `PLAIN`) |
| Every route has a session dependency and a least-role `need()` | `test_security_refresh.py` (`test_every_route_is_listed_with_what_it_needs`, `test_every_profile_route_checks_the_role`) |
| Outside requests only through `net.py` | `tests/netguard.py`, a socket-level guard in test runs. It catches code that goes around the gateway. |
| Dependencies only via `requirements*.in` and `uv pip compile` | check.yml, "Lock files match requirements.in" |
| No inline script | The pages' Content-Security-Policy, kept equal to nginx.conf by a test |
| CHANGELOG format | check.yml, "CHANGELOG.md is in the format the release workflow reads" |
| CSS tokens and palette | `test_css_tokens.py`, `test_palette.py` |
| A review range on the wrong branch, or an empty range | `review-package` exits 2 |
| Skips, suppressions, broad excepts, deleted tests, dropped assertions | `check-weakened` exits 1 |
| Token use per agent, full browser-check runs per agent | `metrics report`, read from transcripts |

## 3. Candidates to make deterministic

Ranked by value: how often the instruction is skipped or costs tokens, against the effort to automate it.
"Repo settings" means a committed `.claude/settings.json` in the Sanguity repo. Sanguity has none today.

### High value

| # | Instruction now | Mechanism | Sketch | What stays judgment |
|---|---|---|---|---|
| H1 | §3 prove-it, §4 revert proof: the test fails on BASE, fails with the fix reverted, passes restored, tree clean | New script `revert-proof BASE HEAD -- <test command>` | In a temporary worktree: check out HEAD, restore BASE's version of every non-test file in the diff, run the test and expect non-zero. Then run on HEAD and expect zero. Print one line in the report's REVERT PROOF format. The main tree is never touched, so "tree clean" holds by construction. | Choosing which test proves the fix |
| H2 | §4 "Run only the test files the diff touches, plus these when they apply" | New script `select-tests BASE HEAD` | A path-to-tests table: `server/x.py` gives `tests/test_x.py`; `www/css` gives the tokens and palette tests; docs give `test_doc_places.py`; check.yml gives `test_ci_changes.py`; routes or columns give `test_security_refresh.py`; changed test files run themselves. Sanguity's `.github/scripts/changes.py` already maps paths to CI jobs and could be reused. | None: the list today is a lookup table written as prose |
| H3 | §4 "never pipe a test run into tail or grep" | PreToolUse hook on Bash in repo settings, or a `run-test` wrapper | The hook rejects a command matching `tests/\S+\.py.*\|\s*(tail\|head\|grep)` with the message the skill gives now. The wrapper writes the log to the scratchpad and prints `exit=N`. | None |
| H4 | §4, lean brief: agents never run the full `browser_check`; the lead runs three parts | PreToolUse hook on Bash in repo settings | Refuse `browser_check.py` without `--part`: under the workflow nobody needs a full run. The metrics baseline shows 0.51 full runs per agent, so this instruction is skipped about half the time. Blocking part runs in subagents too depends on the hook input naming the subagent; check that before relying on it. | None |
| H5 | §5 "Never tag or release without stopping to tell the owner"; "Pull requests only when the owner says so"; lean brief "Don't push, open PRs, redeploy dev, tag" | Permission rules in repo settings | `deny` for `Bash(git tag:*)`, `Bash(git push --tags:*)`, `Bash(gh release:*)`. `ask` for `Bash(gh pr create:*)`, `Bash(git push:*)` and the dev deploy command. A denied tag can't happen by accident, so the skill line can shrink to "the owner tags". | When the owner has already said yes |
| H6 | Lean brief "Don't read .env files or real records" | Permission rules in repo settings | `deny` for `Read(./.env*)` and `Read(**/.env*)`, plus any real-data folders. | Recognising real data that isn't in a known path |
| H7 | Reports: "the lead checks agents' claims", meaning `git log` and `git diff --stat` must match the report, and `check-weakened` runs | New script `verify-report BASE report.md` | Parse HEAD and COMMITS from the report, compare with `git log --oneline BASE..HEAD`, run `check-weakened`, and check the report shape: about 40 lines, STATUS/HEAD/RAN/REVERT PROOF/SELF-CHECK present, all twelve class ids answered, each check one of pass, fail, not run or blocked, and no "should", "probably" or "looks fine". Exit non-zero on a mismatch. | Whether the work is good |
| H8 | §6 steps 5 and 8: log the round, apply the stop rule, and turn a class seen in two rounds into a test | Extend `metrics` | Add `metrics round --from findings.json` so counts come from the findings rather than being typed by hand. Add `metrics next --change X`, which reads the log and prints the rule that now applies: round 3 means a remove-surface pass, round 5 still gating means tell the owner, and a class failing two rounds in a row means change approach or model and write a test for it. | Choosing the new approach |
| H9 | §1 ledger: "After a context compaction, trust the ledger" | SessionStart hook with matcher `compact`, in repo settings | Print the ledger back into context after compaction, so the instruction becomes automatic. The ledger needs a stable path the hook can find, such as `~/.claude/sanguity-ledger/<session_id>.md`, because the scratchpad path is app-specific. | What goes in a Ruling |

### Medium value

| # | Instruction now | Mechanism | Sketch |
|---|---|---|---|
| M1 | "A new test file goes in check.yml (except `test_importer_*`)" | Test in Sanguity | Every `tests/test_*.py` other than importer tests appears in check.yml. Today check.yml lists files by hand and nothing checks the list. |
| M2 | "A schema change is a new numbered SCHEMA step plus docs/database.md" | Test in Sanguity | `len(db.SCHEMA)` equals the schema version that docs/database.md states. Assigning numbers up front to parallel sessions stays a lead decision, recorded in the ledger. |
| M3 | "`el()` and `textContent`, never `innerHTML`" | Test in Sanguity | Today only two pages' JavaScript is asserted free of `innerHTML`. One repository-wide test over `www/` would make it complete. There are no assignments today, so it passes at once. |
| M4 | New issues use Problem / Proposal / Done when | Issue form in Sanguity, plus a `new-issue` script | The feature form asks "What you're trying to do / What would help / Anything else", which doesn't match the skill. Add a form with a required *Done when*. `gh issue create --body` bypasses forms, so Claude's own issues need a script that refuses a body without a *Done when* heading. |
| M5 | §6 step 2: depth scales with risk; for a deleted guard, run `git log -S` | Extend `review-package` | Print a RISK line naming each risky path touched (auth, share links, phone receiver, importers, data mutation, CI, test helpers). For deleted lines that look like guards, such as `need(`, `raise` or `if not`, run `git log -S` and list the commits that added them. |
| M6 | §3 self-check: which classes apply | New script `self-check BASE HEAD` | Map paths to classes and emit the twelve-line template with N/A filled in for classes no changed path touches. Flag an importer or normaliser diff that adds no property-style test. The CLEAR or FIXED answers stay judgment. |
| M7 | Reviewer output fields, "drop non-gating 50-confidence findings", verifier batches of about 8, "only confirmed and unresolved reach you" | A saved workflow script with schemas | Run reviews as a workflow with a JSON schema per finding: actor enum, severity enum, confidence 100, 75 or 50, pre-existing boolean. The drop rule, the batching and the confirmed-or-unresolved filter become code, and H8 consumes the same JSON. |
| M8 | Models: Fable for closing checks and verifiers, Opus for fixes; "tell the owner it's time to switch back" | Agent definitions shipped in the plugin's `agents/` folder | `model:` in each agent's frontmatter picks the model per role. The lead never switches, so the "switch back" line can go. |
| M9 | "Every hit needs a reason" for `check-weakened` | Extend `check-weakened` | Skip a hit whose line, or the line above, carries `# weakened: <reason>`. A missing reason then fails the script instead of relying on the report. Also add JavaScript skips and focus (`it.skip`, `test.only`, `describe.only`) and `\|\| true` outside `.github/`. |
| M10 | Design review, "Defaults we reject", and the motion range | Test in Sanguity, beside `test_css_tokens.py` | Grep `www/` for `linear-gradient`, `backdrop-filter`, `text-transform: uppercase` outside badges, transitions outside 150 to 250 ms, a missing `prefers-reduced-motion`, and a "→" in link text. Keep an allowlist with reasons. |

### Low value

| # | Instruction now | Mechanism |
|---|---|---|
| L1 | "If `graphify-out/` exists, ask the graph first" | A SessionStart hook that mentions it when the folder exists. |
| L2 | "A user-visible change gets a CHANGELOG entry" | A CI check: a `www/` or `server/` diff with no CHANGELOG change fails unless the pull request has a `no-changelog` label. |
| L3 | "Rebase-merged after one CI run" | A GitHub repository setting that allows rebase merges only. |
| L4 | "Run `metrics report` every ten changes or so"; the hard-coded `--split 2026-12-05` | `metrics` prints a reminder after the tenth logged change since the last report, and makes the split date its default. |
| L5 | Handoff note: "Never include secrets" | A secret-pattern scan in a `handoff` helper. |
| L6 | README "bump version in both manifests", then `claude plugin validate .` | A check in this repo, or a CI job, that the two versions match and validation passes. This repo has no CI today. |
| L7 | "Use the Sanguity workflow" to make sure the skill loads | A SessionStart hook in Sanguity's repo settings that tells the session to load `ratchet:workflow`. |

## 4. What should stay as instructions

These need judgment. A script would only add false confidence.

- Sizing a task, slicing a feature, and choosing what to delegate.
- Root-cause work on hard bugs, beyond the advice to build a deterministic signal first.
- Answering each self-check class: CLEAR with a location, FIXED, or N/A with a reason.
- Naming the actor and judging whether they already hold the power an exploit grants.
- Severity, gating and which backlog label a finding gets. M7 enforces the fields, not the call.
- The design direction, the cognitive-load walk and the inconsistency classification.
- "No medical advice". A word list catches some phrasing but not advice in plain words, so treat a lint as a signal.
- "Prefer removing surface to adding guards", and "where this skill and a memory disagree, the memory wins".

## 5. Side findings

- **Transcript path.** The `metrics` script looks for transcripts in `~/.claude/projects/-work-sanguity*`. On
  this machine they are in `~/.claude/projects/C--Users-benre-projects-sanguity*`. Without
  `RATCHET_TRANSCRIPTS` set, `metrics report` finds no agents here. Either set the variable or make the script
  try both globs.
- **Issue forms disagree with the skill.** See M4.
- **The "no hooks" promise.** The README says the plugin has no hooks. H3, H4, H9 and L7 are hooks. Putting them in
  Sanguity's committed `.claude/settings.json`, beside H5 and H6, keeps that promise: the rules live with the
  repository they protect, and the plugin stays scripts and text.

## 6. Suggested order

1. H5 and H6, which are permission rules in one settings file and take minutes.
2. H3 and H4, hooks in the same file. H4 targets the most-skipped instruction the metrics can see.
3. H1, H2 and H7, the three scripts. Each lets a long passage of the skill shrink to one line naming the script.
4. M1 to M4, small Sanguity tests and an issue form.
5. H8 and M7 together, since the workflow's findings JSON feeds the metrics.

After each step, delete or shorten the instruction it replaces. Leaving both in place defeats the point of the
audit.

## 7. What 0.4.0 did: the MCP server

The candidates that are scripts became tools on an MCP server (`ratchet_mcp/`, README → MCP server), so an agent
calls them instead of reading a passage and running a command. The dev endpoint's `audit_status` tool prints this
table from the live code.

| Done as a tool | Where it stops |
|---|---|
| H1 `revert_proof` | Choosing the test is still the author's. |
| H2 `select_tests` | The table is code; a path with no test is reported as unmapped. |
| H7 `verify_report` | Says what disagrees with git or the brief's shape; whether the work is good is still the lead's. |
| H8 `metrics_round` from findings, `metrics_next` | The next approach is still a choice. |
| M5 risk lines and deleted guards in `review_package` | |
| M6 `self_check` | CLEAR or FIXED is still the author's answer. |
| M9 `check_weakened` excuses a hit with `weakened: <reason>` beside it | The JavaScript patterns are not added yet. |
| L6 `plugin_check` on `/mcp/dev` | |

H3 to H6, H9 and L7 are hooks and permission rules; they belong in Sanguity's committed `.claude/settings.json`,
not in this server. M1 to M4 and M10 are tests in Sanguity. M7, M8, L1, L2, L4 and L5 are not done. 0.5.0 added
the plugin's first agent definitions (`agents/`, the three MCP testers), the mechanism M8 proposes, though not yet
for the workflow's own roles.

A side finding from building it: `check-weakened` passed its regular expressions to `awk -v`, which strips
backslashes, so the broad-`except` check failed with a fatal awk error on any `server/` diff. The pattern now goes
through the environment. The fixture repository the dev endpoint builds caught it.
