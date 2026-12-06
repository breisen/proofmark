# proofmark 1.0: build plan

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
| **1.0 without the gateway** | | **15,450** | |
| Gateway: OmniRoute adapter (an MCP client) and a delegation backend | — | 900 | |
| **With the gateway** | | **16,350** | |

Tests: about 0.6–0.7 of code, so **9,500–11,000 lines**, mostly black-box (CLI and stdio MCP against fixture
repositories).

**Against design.md §1's target** ("well under" rust-port.md's 11,000–13,500 for a full port): **missed.** The cuts
(about 2,500 lines: bootstrap, HTTP, six clients, trust) are outweighed by what the design phase added (about 5,500:
ledger, job runner, `proofmark test`, ci_wait, ci local, composites, review slices, the experiments always on,
coverage, the gateway). The size is the owner's decisions working as intended, not drift, but it changes how 1.0
should be cut:

**Recommended:** ship in two steps. **1.0** replaces the Python build and has everything the workflow needs daily
(phases 1–8 below, about 15,000 lines). **1.1** adds what is new value but not needed to replace Python: the gateway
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
- Python stays on `main` for Sanguity, fixes only, until phase 8.

## Phases

### 0. Spike (half a day)

A one-tool rmcp stdio server and a one-command CLI, shipped as the plugin with the `exe/` launcher, MCP declared in
plugin.json (#26).
**Done when:** Claude Code on the laptop (Windows, the extensionless launcher path) and in the container starts it and
calls the tool; the CI workflow builds both targets. **Needs:** Rust in the container image and on the laptop.

### 1. Core (3,100)

Workspace layout (design.md §4); config (schema, defaults, did-you-mean, the default-branch rule for commands, `config
show|check|diff`); git runner and diff parser; git-pathspec matcher; regex wrapper with a backtrack limit; processes
(timeouts, no console window, detach, kill tree by recorded PID and identity); the ledger (tree-id keys, cached passes
with a time limit); the result shape (`verdict`, `failures`, `handle`) and `proofmark_read`; the parameter structs that
generate both MCP and CLI.
**Tests first:** refs starting with `-` refused; config read by content, two writes in one tick (#23); commands read
only from the default branch's copy, a branch edit ignored and shown by `config diff`; BOM and CRLF read alike; a
pattern that backtracks too far is a reported problem; kill by PID never by pattern (#5); MSYS temp paths on Windows;
the tool list's size budget.
**Done when:** `proofmark config show` matches Python's resolved values for Sanguity's file and the fixtures (less the
cut keys).

### 2. Checks (2,600) — lanes: weakened; review package; selection and proofs; self-check and coverage

check_weakened with the structural YAML diff (token-superset rule, #9; reorder and reflow can't hide a change, #12);
review_package sliced under one read (#21), with `--since-round` (re-review only what changed); selection with
`tests.mentions` (#19), `tests.serial` (#2) and `long_check.part_paths`; revert_proof and test_first (first-parent
rules and every refusal); self_check with `selfcheck.notes`; check_coverage (the ratchet's loopholes).
**Done when:** each check gives Python's verdict on the same fixtures, and Sanguity's last ten merged changes give the
same verdicts as the Python build did.

### 3. Jobs (2,650 in 1.0) — lanes: runner and test; delegation; CI

The job runner (detached worktree at the commit under test, #1; longest parts first; every part reported, #4;
notification, no polling); `proofmark test` (parallel, serial list, one rerun, flaky list, failures and a log path);
delegation to agy (detached runner, one-job lock, kill tree, refusal on low quota with the reset time, #17); ci_wait
with the first error block per failed job and red-on-main; PR labels while watching (#10).
**Tests first:** the Python delegate suite's cases (process identity, lock, cancel, crash), on Windows too.
**Done when:** a full Sanguity long check runs through the job runner in about the time of its longest part, and a
delegated second opinion runs and is cancelled on both systems.

### 4. Review planning and composites (1,700)

verify_plan (batches of eight by file, artifacts, the audit, back to full past 10%); review_plan (tier from risks,
slices per reviewer, lanes); verify_change; land_check; round_close (verify_plan, metrics_round, metrics_next).
**Done when:** one Sanguity change goes through verify_change and land_check with one call each, and a recorded
round goes through round_close.

### 5. Metrics and suggestions (2,500) — lanes: metrics; suggestion box

The incremental transcript index; metrics_round, metrics_escaped (by hand and from red CI, with fingerprints),
metrics_next; the report with weighted cost per change, the drift line, and before/after-1.0 comparison; the
suggestion box (`proofmark suggest`) on the same database.
**Tests first:** the metrics log only gains fields; the suggestion box's schema stays 2 and Python's script can still
read what Rust writes; a long-check listing typed other ways isn't a full run.
**Done when:** the report's numbers match Python's for the same log and transcripts, within rounding.

### 6. Models and briefs (1,000)

Roles with fallback lists and `min_quota_left`, agy quota as the source, ask-first models never picked (#14), the
second-opinion role; `proofmark brief` with the stable prefix first.
**Done when:** models gives the same picks as Python for each role when quota is plentiful, and skips a low one
with its reason and reset time.

### 7. Server, CLI and skills (900 code; the skills are markdown)

Every tool on stdio MCP and as `proofmark tool <name>`; the skills and role agents rewritten for the new tools: batched
verifiers, landing per area, second opinion per gating round, mockups, short fixed reports, chaining in one script, and
the checklist from design.md §10 (#3/6, #8, #13, #15, #16, #18, #20), with the tests: skill core budget, checklist
present, role-agent start-up under about 15k tokens, report templates under budget, no agent with `model: inherit`.
The agents (design.md §4, Agents): the role agents and app-user-tester updated; the new ui-design-reviewer and its
ui-design role; the three MCP testers and the mcp-test skill rewritten for stdio and the CLI, with the mcp-test role.
**Done when:** the tests pass, an idle agent of each role starts under budget in Claude Code, and the full mcp-test
run's verdict is "ship" or "fix first" with its fixes done.

### 8. Migration and cutover (200 code)

`config migrate` for Sanguity's file (cut keys dropped and named, part map written); Sanguity's subagent context
trimmed; one real Sanguity change end to end on 1.0; release job; the plugin switches to the binary; the Python
package removed from `main`.
**Done when:** that change lands with every proof from the ledger, and the owner agrees to retire Python.

### 1.1: gateway, `ci local`, fuller CI triage (1,700)

The OmniRoute adapter (quota, cost, health; gateway models as fallback), a delegation backend through the gateway;
`proofmark ci local` (CI's jobs run here, steps needing secrets or services named and skipped); CI triage with flaky
history.

## Order and lanes

```
0 ─ 1 ─┬─ 2 ─┬─ 4 ─┐
       ├─ 3 ─┘     ├─ 7 ─ 8
       ├─ 5 ───────┤
       └─ 6 ───────┘
```

After the core, checks (2), jobs (3), metrics (5) and models (6) run as parallel lanes; composites (4) need checks
and jobs; the server, CLI and skills (7) need all of them. Each lane is its own workflow run with its own review
rounds.

**How long:** about nine workflow runs (phase 0, the core, four lanes, composites, skills, cutover). The lanes run at
once, so the wall-clock path is 0 → 1 → 2/3 → 4 → 7 → 8. Two things don't speed up with more agents: the owner's
checks on the Windows laptop (phases 0, 3 and 7) and phase 8's real Sanguity change.

## Risks

- **Delegation and processes on Windows** (phase 3): the most code that only fails on one system. Its own lane,
  Windows CI from the first commit, and the Python delegate tests as the starting list.
- **rmcp churn:** pinned (`=` version), upgraded once per release.
- **Scope:** 15,000 lines is larger than any earlier plan. The per-phase size check is where it shows; a phase that
  runs past its estimate by half again stops for the owner before it continues.
- **Sanguity during the rebuild:** Python gets fixes only; anything Sanguity needs urgently goes into both builds
  and onto this plan.
