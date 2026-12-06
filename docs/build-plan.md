# proofmark 1.0: build plan

> **Parked (owner, 2026-12-06):** instead of this Rust rebuild, proofmark becomes a **thin Python layer of
> deterministic gates and metrics on top of Superpowers** (`superpowers@claude-plugins-official`), interfacing with
> it rather than forking it, with Gemini second opinions through agy kept. Sanguity runs a one-week trial of
> Superpowers plus today's proofmark tools from 2026-12-06. This file stays as the record of the analysis; the
> suggestion-box mapping (§10), the security rule (§6) and the token levers (§3) carry over to the thin build.

Status: **draft, release split decided** (2026-12-06), from [design.md](design.md). The design says what 1.0 is; this says in what order it is
built, how big each part is, and when each part is done.

## Size

Estimated from the Python build's sizes per area (8,944 lines of Python, shell and awk; 7,504 of tests), at about
1.3–1.6 Rust lines per Python line for ported logic, less what 1.0 cuts, plus the new features.

| Area | Python today | Rust estimate | What drives it |
|---|---|---|---|
| Core: config, git, pathspec, processes, regex, ledger, paths | config 1,235; parts of tools 400 | 3,100 | Config without trust or HTTP keys (1,300); processes with Windows detach and kill tree (600); ledger (400); git and diff (500) |
| Checks: weakened + YAML diff, review package + slices, selection, revert proof, test first, self-check, coverage | tools 1,000; scripts 250 | 2,600 | The YAML diff (400) and slicing (300) are new |
| Jobs: job runner, `proofmark test`, delegation, ci_wait + triage, `ci local` | delegate 966 | 3,450 | Delegation (1,300) is the riskiest code; ci local (500) and triage (500) are new |
| Review planning: verify_plan, review_plan, round_close, tiers, lanes | planning 477 | 800 | |
| Composites and landing: verify_change, land_check, PR labels, github_issues | github 224 | 900 | |
| Metrics: index, rounds, reports, cost per change, drift, escapes, metrics_next | metrics 1,386 | 1,900 | The incremental index (400) is new |
| Suggestion box | 510 | 600 | Same database schema (2) |
| Models with quota fallback; `proofmark brief` | models 391; brief 457 | 1,000 | |
| Server and CLI: rmcp stdio, clap, one set of parameter structs, handles | server 351 | 900 | |
| `config migrate` | — | 200 | |
| Added by the design review: slots, ports, state folder, logs, `gc`, the environment fingerprint, agy's worktree setup, `doctor`, `status`, `init`, `plugin check`, kill switches | bootstrap 931 (in part) | 1,000 | |
| **Everything above** | | **16,450** | |
| **1.0** (less ci local 500 and fuller triage 300, which go to 1.1) | | **15,650** | |
| 1.1: the gateway (900), ci local (500), fuller CI triage (300) | | 1,700 | |

Tests: about 0.8 of code, as in the Python build (0.84), since the suite is black-box and runs on Windows too: **about
12,000–13,000 lines** for 1.0.

**Against the first estimate** (the design's first draft aimed well under rust-port.md's 11,000–13,500 for a full
port): **missed.** The cuts
(about 2,500 lines: bootstrap, HTTP, six clients, trust) are outweighed by what the design phase added (about 5,500:
ledger, job runner, `proofmark test`, ci_wait, ci local, composites, review slices, the experiments always on,
coverage, the gateway). The size is the owner's decisions working as intended, not drift, but it changes how 1.0
should be cut:

**Recommended:** ship in two steps. **1.0** replaces the Python build and has everything the workflow needs daily
(phases 1–8 below, about 15,650 lines). **1.1** adds what is new value but not needed to replace Python: the gateway
(900), `ci local` (500) and CI-log triage beyond the first error block (300). Python is retired one release sooner, and
the riskiest new integrations don't hold up the cutover. **Decided by the owner, 2026-12-06.**

## How each phase runs

- Each phase is one proofmark workflow run on branch `rust` (sub-branches per lane): build, review rounds, fix, until
  the round limits say stop. Then the owner is told, and the next phase starts.
- **Tests first.** A phase opens by writing its tests: the black-box contract for each tool or command, and the edge
  cases listed for it below, taken from the Python tests and the suggestion box (design.md §10). Code follows, test
  first per slice, revert proof per fix.
- **Done when** is checked by `cargo test` on Linux and Windows in CI, plus the phase's own line.
- At each phase's end: the suggestion box is reread (design.md §10), sizes are compared with this table, and the
  table is updated with the real numbers.
- **MCP testing.** At the end of each phase that adds tools (2–6), the black-box tester runs on the new tools, over
  stdio and the CLI. At the end of phase 7, the full mcp-test run (black box, white box, UX) is the cutover gate: a
  "rethink" verdict stops phase 8, and every confirmed white-box finding becomes a test before its fix is done.
- **Local-only checks** (design.md §7: start-up budgets, agy, GitHub, Sanguity parity) are run by the lead at the
  phase's end and reported as local runs.
- Python stays on `main` for Sanguity, fixes only, until phase 8.

## Phases

### 0. Spike (half a day)

A one-tool rmcp stdio server and a one-command CLI, shipped as the plugin with the `bin/` launcher (honouring
`PROOFMARK_BIN`), MCP declared in plugin.json (#26). A Rust-aware `.proofmark.toml` for this repository (cargo
commands, Rust test paths), proposed as its own PR for the owner to merge into `main` (design.md §6, §7).
**Done when:** Claude Code on the laptop (Windows, the extensionless launcher path) and in the container starts it,
calls the tool, and an agent runs `proofmark` from the shell by name; the CI workflow builds both targets.
**Needs:** Rust in the container image and on the laptop.

### 1. Core (3,100)

Workspace layout (design.md §4); config (schema, defaults, did-you-mean, every setting from the default branch with
fetch, commit and age, no-remote fallback, `config show|check|diff`); git runner and diff parser; git-pathspec matcher;
regex wrapper with a backtrack limit; processes (timeouts, no console window, detach, kill tree by recorded PID and
identity); the state folder, job slots and ports (design.md §4, Running beside other sessions); logs and caught
panics; the ledger (WAL, busy timeout, schema version, the cache key with the environment fingerprint, cached passes
with a time limit, `--force`); the result shape (`verdict`, `failures`, `handle`) and `proofmark_read`; the parameter
structs that generate both MCP and CLI; `doctor`, `status`, `init`; `PROOFMARK_OFF`. Beside the code, a
measurement from the transcripts: the share of reviewer and fixer tokens spent reading and searching code, which
decides whether the context pack is built (design.md §3).
**Tests first:** refs starting with `-` refused; config read by content, two writes in one tick (#23); every setting
read only from the default branch's copy, a branch edit to a command or a check pattern ignored and shown by `config
diff`, a stale or unreachable remote reported with its age, a repository without a remote; a cached pass not reused
when a lockfile, the interpreter or a listed environment value changes, nor after a rerun; four processes contending
for slots and the ledger; BOM and CRLF read alike; a
pattern that backtracks too far is a reported problem; kill by PID never by pattern (#5); MSYS temp paths on Windows;
the tool list's size budget.
**Done when:** `proofmark config show` matches Python's resolved values for Sanguity's file and the fixtures (less the
cut keys), and every path pattern in Sanguity's file matches the same files under git's pathspec rules as under
Python's, or each difference is listed for the owner.

### 2. Checks (2,600) — lanes: weakened; review package; selection and proofs; self-check and coverage

Opens by recording the Python build's verdicts on Sanguity's last ten merged changes (none were kept). check_weakened
with the structural YAML diff (token-superset rule, #9; reorder and reflow can't hide a change, #12) and a finding for
any change to `.proofmark.toml`;
review_package sliced under one read (#21), with `--since-round` (re-review only what changed); selection with
`tests.mentions` (#19), `tests.serial` (#2) and `long_check.part_paths`; revert_proof and test_first (first-parent
rules and every refusal); self_check with `selfcheck.notes`; check_coverage (the ratchet's loopholes).
**Done when:** each check gives Python's verdict on the same fixtures, and on Sanguity's last ten merged changes each
verdict matches the recorded Python one or the difference is listed with its cause (the YAML diff, `tests.mentions`
and pathspec rules change some on purpose).

### 3. Jobs (2,650 in 1.0) — lanes: runner and test; delegation; CI

The job runner (detached worktree at the commit under test, #1; slots from the machine pool, longest parts first;
ports; every part reported, #4; notification, no polling; its binary copied first); `proofmark test` (parallel within
slots, serial list, one rerun, flaky list, failures and a log path); delegation to agy (detached runner, the one-job
lock shared with the Python build, kill tree, the worktree's minimal `.agents` setup, refusal on low quota with the
reset time from phase 6's quota source, #17); ci_wait with the first error block per failed job and red-on-main; PR
labels while watching (#10); `proofmark gc`.
**Tests first:** the Python delegate suite's cases (process identity, lock, cancel, crash), on Windows too.
**Done when:** a full Sanguity long check through the job runner takes no longer than the Python build's run with
the same parallelism, two sessions' long checks at once queue for slots instead of overcommitting, and a delegated
second opinion runs and is cancelled on both systems while the Python build's lock is respected.

### 4. Review planning and composites (1,700)

verify_plan (batches of eight by file, artifacts, the audit, back to full past 10%); `review.precheck` run first by
verify_change, failures inline; review_plan (tier from risks,
slices per reviewer, lanes); verify_change; land_check; round_close (verify_plan, metrics_round, metrics_next).
**Done when:** one Sanguity change goes through verify_change and land_check with one call each, and a recorded
round goes through round_close.

### 5. Metrics and suggestions (2,500) — lanes: metrics; suggestion box

The incremental transcript index; metrics_round, metrics_escaped (by hand and from red CI, with fingerprints),
metrics_next; the report with weighted cost per change, the drift line, the baseline's numbers (tokens per issue
fixed, issues fixed per day, the CI failure rate, from transcripts and GitHub), and the before/after-1.0 comparison; the
suggestion box (`proofmark suggest`) on the same database.
**Tests first:** the metrics log only gains fields; the suggestion box's schema stays 2 and Python's script can still
read what Rust writes; a long-check listing typed other ways isn't a full run.
**Done when:** the report's numbers match Python's for the same log and transcripts, within rounding, and its
baseline numbers match `docs/baseline/`'s scripts for 11-17 – 12-06.

### 6. Models and briefs (1,000)

Roles with fallback lists and `min_quota_left`, agy quota as the source, ask-first models never picked (#14), the
second-opinion role, verifier batches and search preferring agy while its quota has room; `proofmark brief` with the stable prefix first.
**Done when:** for each role whose entry 1.0 doesn't change, models gives Python's pick when quota is plentiful;
changed and new roles (pr-verifier as the normal verifier, second-opinion per gating round, ui-design, mcp-test) give
the table's pick; a low choice is skipped with its reason and reset time.

### 7. Server, CLI and skills (900 code; the skills are markdown)

Every tool on stdio MCP and as `proofmark tool <name>`; the skills and role agents rewritten for the new tools: batched
verifiers, landing per area, second opinion per gating round, mockups, short fixed reports, chaining in one script, the
lead's handoff at about 120k and a fresh lead per phase, the round-1 reviewer continued for re-reviews, no
check-runner (the lead uses the job runner), and
the checklist from design.md §10 (#3/6, #8, #13, #15, #16, #18, #20), with the tests: skill core budget, checklist
present, role-agent start-up under about 15k tokens, report templates under budget, no agent with `model: inherit`.
The agents (design.md §4, Agents): the role agents and app-user-tester updated; the new ui-design-reviewer and its
ui-design role; the three MCP testers and the mcp-test skill rewritten for stdio and the CLI, with the mcp-test role.
**Done when:** the tests pass, an idle agent of each role starts under budget in Claude Code in a fixture project
(no project instruction files, so the number is proofmark's own; Sanguity's is measured in phase 8 after its trims),
and the full mcp-test run's verdict is "ship" or "fix first" with its fixes done.

### 8. Migration and cutover (200 code)

First the last Python release, 0.5.1 (1.0's keys as notes, `trust_project` merged after its review), tagged as the
rollback point. Then `config migrate` for Sanguity's file (additive: 1.0's keys and the part map added, cut keys left
for Python), merged by the owner; Sanguity's stale `.agents/mcp_config.json` removed; Sanguity's subagent context
trimmed and its start-up measured; one real Sanguity change end to end on 1.0; release job; the plugin switches to
the binary; after the owner agrees, `config migrate --finish` and the Python package removed from `main`.
**Done when:** that change lands with every proof from the ledger, the rollback to `v0.5.1` has been tried once on
the laptop, and the owner agrees to retire Python.

### 1.1: gateway, `ci local`, fuller CI triage (1,700)

The OmniRoute adapter (quota, cost, health; gateway models as fallback), a delegation backend through the gateway;
`proofmark ci local` (CI's jobs run here, steps needing secrets or services named and skipped); CI triage with flaky
history.

## Order and lanes

```
0 ─ 1 ─┬─ 2 ─────────┐
       ├─ 5 ─────────┼─ 4 ─ 7 ─ 8
       └─ 6 ─ 3 ─────┘
```

After the core, checks (2), metrics (5) and models (6) run as parallel lanes. Jobs (3) follow models, because
delegation's quota refusal reads models' quota source; its runner and test lane can start beside 6 and wait only for
the delegation slice. Composites (4) need checks, jobs and metrics (round_close calls metrics_round and metrics_next).
The server, CLI and skills (7) need all of them. Each lane is its own workflow run with its own review rounds.

**How long:** about nine workflow runs (phase 0, the core, four lanes, composites, skills, cutover). The lanes run at
once, so the wall-clock path is 0 → 1 → 6 → 3 → 4 → 7 → 8. Two things don't speed up with more agents: the owner's
checks on the Windows laptop (phases 0, 3 and 7) and phase 8's real Sanguity change.

## Baseline and the after measurement

The "before" for 1.0 is how the owner worked on Sanguity on this machine, measured on 2026-12-06 from Claude Code
transcripts and GitHub with [docs/baseline/](baseline/) (`tokens_per_day.py`, `github_per_day.sh`). Weighted tokens
are Opus input-token equivalents (cache read 0.1, cache write 1.25, output 5; Sonnet 0.6 and Haiku 0.2 of Opus).

| | Plain Claude, no workflow (11-17 – 12-01, 15 days) | Python workflow (12-04 – 12-06, about 2.5 days) |
|---|---|---|
| Weighted tokens | 3,040M | 324M |
| Issues closed by a merged PR | 603 | 77 |
| Tokens per issue fixed | about 5.0M | about 4.2M |
| Issues fixed per day | about 40 | about 26 |
| `check` CI runs failed | 123 of 381 (32%) | 6 of 33 (18%) |
| Spend in subagents / on Opus | mostly over 90% / 100% | 20–80% / 97–100% |

The plain-Claude period already ran agents heavily, all on Opus, so it is not a lean single-agent baseline. The
workflow sample is small, its first day merged nothing, work straddles 12-04, and the issue mix differs (the plain
period fixed many bugs; the workflow period closed mostly polish from a closing check). The laptop's sessions aren't
included.

**After:** two weeks after cutover, the same three numbers on the same machine, computed the same way (by 1.0's
metrics report, which gains them in phase 5; the scripts until then): tokens per issue fixed, issues fixed per day,
and the `check` failure rate, plus escapes per issue from 1.0's recorded escapes. **Expected:** about 2–3M tokens per
issue (against 5.0M plain and 4.2M with the Python workflow), a failure rate below 18%, and issues per day back
toward the plain period's as part maps and fewer CI round trips shorten each change. If tokens per issue come out
above 4.2M, `PROOFMARK_OFF` is used one behaviour at a time to find the lever that isn't paying.

## Risks

- **Delegation and processes on Windows** (phase 3): the most code that only fails on one system. Its own lane,
  Windows CI from the first commit, and the Python delegate tests as the starting list.
- **rmcp churn:** pinned (`=` version), upgraded once per release.
- **Scope:** about 15,650 lines is larger than any earlier plan. The per-phase size check is where it shows; a phase that
  runs past its estimate by half again stops for the owner before it continues.
- **Sanguity during the rebuild:** Python gets fixes only; anything Sanguity needs urgently goes into both builds
  and onto this plan.
- **A thin baseline:** the token and CI baseline (above) covers 15 days of plain Claude but only 2.5 of the Python
  workflow, and the metrics log holds 14 review rounds; escapes were never logged by hand, so escapes are compared from
  1.0's first recorded ones onward, never against Python's zero. A
  regression in cost or escapes is traced with `PROOFMARK_OFF`, one behaviour at a time.
