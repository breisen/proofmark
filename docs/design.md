# proofmark 1.0: design

> **Parked (owner, 2026-12-06):** instead of this Rust rebuild, proofmark becomes a **thin Python layer of
> deterministic gates and metrics on top of Superpowers** (`superpowers@claude-plugins-official`), interfacing with
> it rather than forking it, with Gemini second opinions through agy kept. Sanguity runs a one-week trial of
> Superpowers plus today's proofmark tools from 2026-12-06. This file stays as the record of the analysis; the
> suggestion-box mapping (§10), the security rule (§6) and the token levers (§3) carry over to the thin build.

Status: **draft for the owner's review** (2026-12-06). Nothing is built until this is approved. It replaces
[rust-port.md](rust-port.md) as the plan: that file planned a module-by-module port; this is a rebuild from scratch in
Rust, designed for the one user proofmark has, keeping what the Python build learned as tests rather than as code.
rust-port.md stays as the record of the research (rmcp, crates, distribution, measurements) this draws on.

Decisions marked **Owner** are open questions; everything else is a recommendation the owner can overturn.

## 1. Purpose and scope

proofmark makes every change an agent lands prove itself: the test bites (revert proof, test first), nothing was
quietly weakened, review rounds converge, and the cost of all that is measured. It is a single Rust binary (MCP server
and CLI) plus markdown skills and agents for Claude Code.

**Who it is for:** one owner, working on their own repositories (Sanguity today), from Claude Code on a Windows laptop
and a Linux container on a TrueNAS, often through Remote Control from a phone. Antigravity's `agy` is used as a second
agent for second opinions and delegated work.

**Not in scope for 1.0:** other people's projects, other agent clients (Codex, Gemini CLI, Cursor, Copilot), a shared
HTTP server, public releases, signed binaries. Each can come back later; none shapes the core.

What this removes compared with the Python build: `bootstrap.py` and multi-client `connect`, the HTTP transport (and
with it bearer tokens and DNS-rebinding checks), the `/mcp/dev` endpoint, the portable skill copies (except the
minimal set a delegated agy job gets, §4), cargo-dist installers for other users. The Python build has about 8,900
lines of code and 7,500 of tests. With what the design phase added, 1.0 is about 15,500 lines of Rust and 12,000–13,000
of tests ([build-plan.md](build-plan.md)), more than rust-port.md's 11–13.5k for a full port.

## 2. Evidence

From this machine's Claude Code transcripts (2,210 files; the laptop's aren't included) and logs, 2026-12-06:

| Tool | Calls, all time |
|---|---|
| revert_proof | 40 |
| check_weakened | 36 |
| models | 16 |
| review_package | 14 |
| delegate_status / delegate_start | 13 / 4 |
| metrics_round | 13 |
| github_issues | 9 |
| self_check | 7 |
| select_tests | 5 |
| project_config, status_digest, verify_plan, brief, test_first, check_coverage, verify_report, metrics_report, metrics_next, metrics_escaped | 0 |

- The metrics log holds 14 review rounds over 8 changes. No round ran with an `[experiments]` switch on.
- Antigravity ran 6 delegated jobs. Its second opinion found a gating bug three Opus rounds missed (suggestion #20).
- The suggestion box (16 open) names the pain the design should remove: select_tests missing tests that read a file's
  source (#19), trust needing a terminal (#24), review packages longer than one Read (#21), the models tool offering
  Antigravity with no quota left (#17), CI checks that regexes miss (#12), long checks that hide later failures (#4).
- Sanguity's `.proofmark.toml` (176 lines) sets project, docs, rules, code, tests, long_check, ui, selfcheck, review,
  github, ci, schema, metrics, delegate, design, app_test, deploy and handoff. It never sets coverage, experiments,
  models, git, changelog or ui.a11y_check.

The tool counts are low partly because the MCP server is new; the skill's steps ran as scripts before. Still: a few
tools carry the use, and none of the 0.4.0 efficiency switches has data behind it.

## 3. What 1.0 keeps, cuts, or leaves for later

### Today's features

| Feature | 1.0 | Why |
|---|---|---|
| revert_proof, check_weakened, review_package, select_tests, self_check | **Keep** | The core; most used. |
| test_first | **Keep** | Unused as a tool, but it is revert_proof's twin for features; runs inside verify_change. |
| models | **Keep** | Used. Everything it does today stays: roles with `size`, `risk` and the `escalate` ladder, `ask_first` (never picked), `prefer_antigravity_claude`, `PROOFMARK_CLAUDE_SHORT`, and the agy model list. It gains quota-aware fallback (below) and the ui-design and mcp-test roles; pr-verifier becomes the normal PR verifier. The project's own `models.file` goes (one bundled table). |
| delegate (agy): start, status, cancel | **Keep** | Second opinions find real bugs (#20). The hardest OS code; see §5. |
| metrics_round and `metrics report` | **Keep** | The only way to tell whether the workflow pays. The report's headline is weighted cost per change (cache reads at 0.1, cache writes and output at their prices), with tokens per issue fixed, issues fixed per day and the CI failure rate beside it (build-plan.md, Baseline), so every saving in §3's token table is measured, not assumed. |
| metrics_escaped, metrics_next | **Keep** (owner, 2026-12-06) | metrics_next says what the round limits say to do next; escapes are logged by hand and also recorded from red CI. |
| Weighted experiment comparison | **Cut** | There are no switches to compare (below). |
| Model drift | **Keep**, one line of the report | Fixes ran on Opus 387 times in 389 against a Sonnet-first table. The report lists each agent that ran on another model or effort than its role's, from the subagents' metadata. |
| github_issues | **Keep** as CLI, one GraphQL query | Used at landing; doesn't need to be an MCP tool. |
| project_config | **CLI only** (`proofmark config`) | Never called as a tool. |
| status_digest | **Cut**, replaced by the run ledger (§4) | Unused. |
| verify_plan, review tiers, lane review, cheap_fix, role agents | **Keep, always on** (owner, 2026-12-06) | The five 0.4.0 experiments become standard behaviour with no `[experiments]` table and no switch. Without a switch there is no with-and-without comparison: the report compares weighted cost per change and escapes per change before and after 1.0 instead, and a regression there is how one would come back out. verify_plan: verifier batches of at most eight by file, acceptance on an artifact, a 1-in-5 audit of the backlog, back to full verification when the audited rejection rate passes 10%, and nothing skipped for a reviewer model until 50 of its findings have been audited (so from day one everything is verified, in batches). Review tiers: none, light, standard or deep from the diff's risks, only ever raised. Lane review: one size-capped review and one fix per lane in a batch. cheap_fix: a fixer only for gating findings, starting from the verifier's locations, and the pr-verifier role on a cheaper model. **Kill switches** (added after the design review): `PROOFMARK_OFF`, a machine setting listing any of `verify_plan`, `review_tiers`, `lane_review`, `cheap_fix`, `role_agents`, turns that behaviour off without a release, so a regression can be traced to one of them; every metrics record stores which were off. Off by default: all five run. |
| The role agents | **Keep** four (implementer, fixer, reviewer, verifier); check-runner cut | The biggest token lever (§3, token use). Markdown, with a short tool list each. |
| brief | **Keep as CLI** (`proofmark brief`) | Renders a role's brief with the stable part first and the task last, so parallel agents share a cached prefix. Not an MCP tool. |
| verify_report | **Replaced** by reports filled from the ledger | Unused; the ledger makes it unnecessary. |
| check_coverage, `[coverage]` | **Keep** (owner, 2026-12-06) | The ratchet, as today: fails when coverage falls more than the tolerance below the baseline, raises the baseline only. Off until a project sets coverage.command. |
| trust store and `trust` | **Replaced** (§6) | #24; one user's own repositories. |
| HTTP server, tokens, host checks, `/mcp/dev`, `bootstrap.py`, `connect` for 6 clients | **Cut** | stdio from the Claude Code plugin is the only client. |
| What replaces bootstrap and the dev endpoint | **Keep**, small | `proofmark doctor` (bootstrap's `check`: git, `sh`, agy, gh, the config and where it was read from), `proofmark status` (server_info and bootstrap's `status`: version, binary path, data paths, running jobs), `proofmark init` (writes a commented `.proofmark.toml`, never over one), `proofmark plugin check` (plugin_check: versions, manifests, links, `claude plugin validate`), and fixture repositories as a test helper plus `proofmark dev fixture` for the MCP testers. |
| Suggestion box and post-mortem | **Keep** (`proofmark suggest`) | Used (about 40 calls); the owner reviews it. |
| Workflow skill, app-test, mcp-test, design-review, post-mortem skills | **Keep**, rewritten for the new tools | Markdown; costs no code. |
| Config keys | **Keep all but four** | Every key in today's schema stays, with its default, except `[experiments]` (always on), `models.file` (one bundled table), `ui.a11y_check` and `docs.code_graph_dir` (unused). `git.merge_method` and `git.open_prs` stay (Sanguity squash-merges; the default is rebase), and `[changelog]` stays (land_check reads it). |

### The features planned for the rewrite

From rust-port.md, "Efficiency in the architecture", "Context cost" and phase 6:

| Planned feature | 1.0 | Notes |
|---|---|---|
| **Run ledger and result cache** | **Keep: the foundation** | Every test run, proof and check, in `<git-common-dir>/proofmark/ledger.sqlite`. A cached pass is keyed by the command, the git tree id of the inputs, a clean working tree, and an environment fingerprint: the OS, the versions of the tools the command starts (the interpreter it names, `cargo`, `node`), the hashes of the lockfiles present (`requirements*.txt`, `Cargo.lock`, `package-lock.json`, and `tests.env_files` if set) and the values of `tests.env_keys`. Only passes are cached, with a time limit; a pass after a rerun (a flaky pass) never is. The cache is never used by land_check or at the combined head, and `--force` skips it anywhere. Reports, verify_change and landing read the ledger. |
| **Job runner** (`proofmark job`) | **Keep** | Long checks in the background in a snapshot worktree, notify on first failure or done, a digest of at most about 1,500 tokens; longest parts first. Shares process code with delegation. Always in a detached worktree at the commit under test, so edits during the run can't leak in (#1). Its digest lists every part's result, not only the first failure; a check that stops a part early is the project's test code (#4 is a Sanguity fix). |
| **`proofmark test`** | **Keep** | Select, run in parallel, exit code, failures, log path, one rerun to flag a flaky test; files in `tests.serial` never run beside others (#2). Absorbs `tests.mentions` (#19): tests that name a changed file are selected. |
| **verify_change** (composite) | **Keep: the main tool** | review_package, check_weakened, selection and tests, revert_proof per fix commit, test_first per feature commit; one verdict, failures inline, ledger ids. |
| **land_check** (composite) | **Keep** | verify_change at the combined head (no cached results), the changelog entry (`[changelog]`), clean tree, CI through ci_wait, merged with `git.merge_method`. Refuses to merge a change that edits `.proofmark.toml` (§6). |
| **round_close** (composite) | **Keep** | verify_plan, then metrics_round with the plan's counts, then metrics_next: the verifier batches and what to do next in one call. |
| **ci_wait and CI-log triage** | **Keep** | One call instead of polling; first error block per failed job, red on main or not, flaky history. |
| **Compact results with handles** | **Keep** | Every tool: a one-line verdict and failures inline; the rest behind a handle (`proofmark_read`). Fixes #21: a review package is sliced, never one 1,100-line file. |
| **Structural CI-YAML diff** in check_weakened | **Keep** | #12 and two more suggestions came from the line-based check. |
| **Incremental metrics index** | **Keep** | Reports read only what's new (today 3.1 GB in 8.5 s). |
| **Quota-aware fallback** in models | **Keep** | #17: never offer a model whose window is under 20%; say why and when it resets. |
| **Lean tool definitions** with a size budget test | **Keep** | About 2,000 tokens for the whole tool list. |
| **CLI parity**: every tool is `proofmark tool <name>` from the same structs | **Keep** | Cheap with one definition; lets scripts and CI use the tools. |
| **Chaining in one script** (Code Mode) | **Keep**: a skill rule | From Cloudflare's "Code Mode" (2025): a model writes code more reliably than it chains tool calls, and a chain's intermediate results needn't pass through its context. The composites cover the fixed chains; for any other chain, the skill tells agents with a shell to call several `proofmark tool` commands in one script and print only the verdict and failures. No tool runs model-written code inside the server: the agents already have a shell, and such a tool would be a second way around the client's permission prompts. |
| **Lazy mode** (four meta-tools) | **Cut** | Claude Code already defers tool definitions; only other clients needed it. |
| **Scripting client** (typed Python module) | **Later** | Composites and the CLI's JSON cover the known chains first; add it if transcripts show agents struggling to script the CLI. |
| **Context pack** | **Measure first** | See Token use below. |
| **review_plan** | **Keep** | The review tier from the diff's risks, which reviewers get which slices, and (after the round) which findings go to verifiers. The tool form of review tiers and lane review. |
| **Gateway adapter** (OmniRoute, OpenAI-compatible) | **1.1** (owner, 2026-12-06) | For extra usage from models a gateway serves, within each provider's terms: gateway models as fallback choices in models when a role's subscription model is low on quota, a delegation backend (an agent CLI configured for the gateway) for second opinions and search jobs, and the gateway's quota, cost and health in models, metrics and status. As in rust-port.md: machine settings only (`PROOFMARK_GATEWAY*`, never `.proofmark.toml`), a read-only key, no prompts routed through it by proofmark, no pooled accounts or limit rotation. Off until the owner sets it up. |
| **file_findings, release_bar, land_draft, `proofmark edit`, mined post-mortems** | **Later** | As in rust-port.md. |
| **Agent-watching label on PRs** (#10) | **Keep**, small | land_check and ci_wait set and clear it. |

### Environment variables

Machine settings stay environment variables, with the same names, so the owner's settings keep pointing 1.0 at the
same data (the owner sets `PROOFMARK_METRICS_LOG`, `PROOFMARK_SUGGESTIONS_DB` and `PROOFMARK_DELEGATE_DIR` to
non-default paths; falling back to the defaults would split the data). `proofmark status` prints each one in effect.

| Variable | 1.0 |
|---|---|
| `PROOFMARK_REPO`, `PROOFMARK_METRICS_LOG`, `PROOFMARK_SUGGESTIONS_DB`, `PROOFMARK_DELEGATE_DIR`, `PROOFMARK_DELEGATE_WORKTREES`, `PROOFMARK_TRANSCRIPTS` | Keep, same meaning |
| `PROOFMARK_DEV_DEPLOY`, `PROOFMARK_DEV_URL` | Keep: the owner's dev redeploy, which wins over `deploy.dev_command` |
| `PROOFMARK_AGY_CLI`, `PROOFMARK_AGY_SKIP_PERMISSIONS`, `PROOFMARK_GH_CLI`, `PROOFMARK_CLAUDE_CLI`, `PROOFMARK_CLAUDE_MODELS`, `PROOFMARK_CLAUDE_SHORT` | Keep |
| `PROOFMARK_OFF` | New: the kill switches (§3) |
| `PROOFMARK_BIN` | New: the launcher runs this binary instead of the plugin's, for testing a working copy (replaces `connect claude --dev`) |
| `PROOFMARK_SLOTS`, `PROOFMARK_STATE_DIR` | New: machine-wide job slots and the state folder (§4) |
| `PROOFMARK_GATEWAY*` | 1.1 |
| `PROOFMARK_TRUST_FILE`, `PROOFMARK_MCP_TOKEN`, `PROOFMARK_MCP_PORT`, `PROOFMARK_MCP_HOST`, `PROOFMARK_MCP_ALLOWED_HOSTS`, `PROOFMARK_PYTHON`, `PROOFMARK_TOML` | Cut (no trust store, no HTTP, no Python) |

### Token use

Measured on the workflow's real use before proofmark was generic (rust-port.md, 2026-12-05): each agent starts with
about 60k tokens of context, about 31% of all cost; cache reads are 59–66% of weighted cost; verifiers ran about one
per finding (416, rejecting 2%, 20% of non-lead cost); output is 16–18%. The tools' own results are a small share, so
1.0 goes after where the tokens are:

| Feature | 1.0 | Notes |
|---|---|---|
| **Lean agent start-up** | **Keep** | Role agents (implementer, fixer, reviewer, verifier) each with a short tool list and only the rules their role needs, so they don't load the workflow skill. A budget test starts an idle agent of each role and fails above about 15k tokens, with a breakdown by part (system prompt, tool definitions per MCP server, instruction files, memory, skill list) so the cause is visible. Sanguity's side, done at migration: trim what its instruction files make every subagent read, and keep MCP servers its subagents never use (Playwright, document connectors) out of their tool lists. |
| **Batched verifiers** | **Keep** | verify_plan (always on) sends findings in batches of at most eight by file instead of one verifier each; a gating, low-confidence security finding still gets its own. |
| **Model and effort enforced** | **Keep** | Every agent's model and effort come from the models tool into the agent's options; the report's drift line (§3) catches any that didn't. |
| **Cache-friendly briefs** | **Keep** | `proofmark brief` puts the stable text first (role, rules, project context) and the task last, byte-identical across a stage's agents; the skill starts the first agent of a parallel stage a few seconds ahead so the rest read its cache. |
| **Short fixed reports** | **Keep** | Agents' reports and review findings follow a fixed short format (verdict, failures with file:line, ledger ids); proofs and test runs are cited by ledger id, not restated, and the lead checks claims against the ledger instead of rerunning them. A test keeps each format's template under a budget. |
| **A small lead** | **Keep** | Each lead turn re-reads its whole context, so a lead at 200k pays about four times as much per turn as one at 50k. The lead hands off at about 120k tokens (not 250k), and each phase or stage starts with a fresh lead that reads its state from the ledger and `proofmark status` instead of rebuilding it. A handoff is still refused while a running job is missing from the ledger. Expected: 5–15%. |
| **No check-runner agent** | **Keep** | The lead starts long checks with the job runner and waits for its notification; no agent starts up just to run and wait. Expected: 1–3%. |
| **The round-1 reviewer continues** | **Keep** | A re-review (round 2 on) goes to the round-1 reviewer, continued with the diff since the head it reviewed, instead of a new agent re-reading the package. It is checking fixes to its own findings, so a fresh read adds little; a new reviewer comes in when the round's tier rises or a risk path is touched. Verifiers always start fresh. Expected: 3–6%. |
| **Linters before review** | **Keep** | `review.precheck`, a list of the project's own lint, type and format commands (a command key, read from the default branch, §6). verify_change runs them first and returns their failures inline; no reviewer starts while one fails, so agents don't spend tokens on what a tool finds. Expected: 2–5%. |
| **More work on Antigravity's quota** | **Keep** | Besides implement and fix, verifier batches and wide searches prefer an agy model while its quota has room (quota-aware fallback decides; one agy job at a time still holds, so the rest go to Claude). Cuts Anthropic-plan tokens by about 5–10%, not total tokens. |
| **Context pack** | **Measure first** | Phase 1 measures, from transcripts, the share of reviewer and fixer tokens spent on reading and searching code. It is built (changed functions, their callers and mapped tests, within a budget) only if that share is large; otherwise it stays later. Possible: 3–8%. |

**Expected total** against today's Python workflow: about 50–60% fewer weighted tokens per change (the levers
overlap, so their sum overstates it). Against the owner's own plain-Claude work on Sanguity (measured, build-plan.md
Baseline: about 5.0M weighted tokens per issue fixed, agent-heavy and all on Opus), that is about 2–3M per issue:
cheaper than working without the plugin, not dearer, with proven tests, review and a second opinion. Measured two
weeks after cutover, the same way.

### Added in the design phase

Ideas to raise quality, efficiency, velocity, coverage and design work, weighed on 2026-12-06 by value against cost.
The kept ones reuse the ledger, job runner and models table, or are skill changes, so they add little code.

| Feature | 1.0 | Notes |
|---|---|---|
| **Re-review only what changed** | **Keep** | From round 2 on, a reviewer gets the diff since the head the last round reviewed, plus the context of each fix, not the whole package again. Rounds are recorded in the ledger with the tree id they reviewed; `review_package --since-round N` builds the slice. A round that touches a risk path (review.risks) or deletes a guard still gets the full package. Review rounds are the costliest stage; this cuts their input most. |
| **Escapes recorded from red CI** | **Keep** | metrics_escaped was never called by hand. ci_wait and land_check see every red CI run: a failure on main, or one on a PR whose local checks were green, is recorded as an escape with its job, first error block and the change that caused it, keyed by a fingerprint of the error so repeats count. `proofmark metrics escapes` lists them by class; a class that escapes three times is proposed (never added silently) as a `selfcheck.notes` line or a `tests.rules` entry for the owner to accept. #11 and #19 are the model cases. |
| **CI's jobs run locally first** | **1.1** | `proofmark ci local` reads the project's CI workflow (the same YAML parser as the CI diff), and runs the jobs and steps that can run here through the job runner, skipping steps that need secrets or services and saying which. land_check runs it before the push; ci_wait still judges the real CI. #11 and #19 each cost a CI round a local run would have caught. |
| Mutation testing on changed lines | Later | Stronger than revert proof per line; needs a mutator per language (cargo-mutants, mutmut). |
| **A different model family on every gating round** | **Keep** | #20: Gemini found a gating bug three Opus rounds missed. A `second-opinion` role in the models table and a skill rule: every round with a gating finding, and round 1 of a risky change, also goes to the other family through delegation. Quota-aware fallback decides; when its quota is out, it runs on the final package before merge rather than being skipped. Never blocks a round from starting. |
| Experiments that run themselves | Cut | There are no switches (§3: the experiments are always on). |
| **Land each area as it converges** | **Keep** | #16 (costly, twice): a batch's small fixes waited three rounds on one growing UI change. A skill change: a change to shared behaviour (navigation, history, a guard many pages use) is a feature of its own, never in a batch, and a batch lands one PR per area as each converges, each through land_check. |
| **Flaky-test quarantine** | **Keep**, small | #2: `proofmark test` already reruns a failure once; a test that fails then passes is recorded in the ledger, and one flagged twice is listed as flaky, rerun automatically, and shown to the owner, never skipped silently. A test the change touched is never treated as flaky. |
| Diff coverage | Later | Share of changed lines that a test runs, instead of a total ratchet. |
| **Long-check parts mapped to files** | **Keep** | #4: Sanguity's long check is 20–25 minutes. `long_check.part_paths` maps each part to the paths it exercises; a change runs only its parts (longest first), a change to shared code or an unmapped path runs all of them, and the full run happens once per combined branch before landing. |
| Test-gap report | Later | Source files no test names or maps to, from select_tests' unmapped paths. |
| Screenshot diffs per viewport | Later | Against main's, on one page the owner reviews from a phone; design-judge scores them against design.guide. |
| **A mockup step before UI features** | **Keep** | A skill change: a feature that adds or changes pages starts with a mockup (screens at the project's ui.viewports, using design.guide), shown to the owner on one page they can open from a phone, approved before any code. Design rework moves ahead of review rounds. |

## 4. Architecture

One binary, `proofmark`, in a Cargo workspace under `rust/` in this repository:

- `proofmark-core`: config (schema, validation with did-you-mean, defaults), git (runner, diff parser, pathspec
  matcher with git's rules), processes (no console window, timeouts, kill tree, detached runners), the regex wrapper
  (`regex`, `fancy-regex` with a backtrack limit), the ledger (rusqlite), paths.
- `proofmark-checks`: weakened, review package, test selection, revert proof, test first, self-check, CI-YAML diff.
- `proofmark-jobs`: the job runner, `proofmark test`, delegation to agy, ci_wait.
- `proofmark-metrics`: rounds, transcript index, reports, the suggestion box.
- `proofmark` (bin): clap CLI and the rmcp stdio server, both generated from one set of parameter structs, so a tool
  and its CLI form can't drift.

Every repository tool takes `repo` and reads that repository's settings on each call, from where §6 says (not the
working tree, which the Python build reads). Results are `{verdict, failures[], handle}` by default, `verbose: true` for everything, and
every result names the config's commit and age.

### Running beside other sessions

Up to four sessions share the container (16 CPUs, 20 GB), each with many worktrees.

- **State folder:** `~/.local/state/proofmark` (`%LOCALAPPDATA%\proofmark` on Windows, `PROOFMARK_STATE_DIR`
  overrides): job slots, ports, the agy lock, logs.
- **Job slots:** long checks and test runs take slots from one machine-wide pool (`PROOFMARK_SLOTS`, default: CPUs ÷
  4), by OS file locks, so four sessions queue instead of overcommitting; each part takes one, longest parts first.
  `long_check.parallel` becomes a per-run maximum within the pool.
- **Ports:** parts and the app test get a free port from a range (default 8900–8999), claimed by a lock file, so two
  runs never collide.
- **Ledger:** SQLite in WAL mode with a 5-second busy timeout, shared by all worktrees of a repository; writes are short
  transactions. Its schema is versioned; an older binary refuses a newer ledger with a message, as the suggestion box
  does.
- **agy:** one job per machine, by the same lock file the Python build uses (`delegate.lock` and its guard in the
  delegate folder), so both builds respect it during the overlap. Second opinions and delegated implementation share
  the one slot: a second opinion waits for a running job rather than taking another.

### Operations

- **Cleanup:** `proofmark gc` removes snapshot worktrees of finished jobs, delegate worktrees older than 14 days whose
  branch is merged or deleted, ledger rows older than 90 days (keeping each change's final proofs), and logs older
  than 30 days. land_check runs it for the change it landed; the owner can run it whenever. It never removes a
  worktree with uncommitted changes, and lists what it skipped.
- **Logs:** the stdio server writes only protocol to stdout; its log goes to the state folder (rotated by size) and
  errors to stderr. A panic in a tool is caught and returned as an error result naming the log line.
- **Plugin updates:** the launcher runs the binary of the plugin version that started it; detached runners copy their
  binary to the state folder first, so an update (or a locked `.exe` on Windows) never breaks a running job.
- **Delegation's minimal setup:** a delegated agy worktree gets `.agents/mcp_config.json` pointing at the binary's
  stdio server and the workflow skill in `.agents/skills/proofmark`, both excluded from git, as today; nothing else
  for other clients.

Skills and agents stay markdown in `skills/` and `agents/`, rewritten so each step names one tool. The workflow
skill's core keeps its budget test.

### Agents

Every agent's model and effort come from a role in the models table; none inherits the session's (`model: inherit`
is a test failure).

| Agent | Role in models.json | 1.0 |
|---|---|---|
| implementer, fixer, reviewer, verifier | implement, fix, pr-review / security-review / closing-check, pr-verifier / closing-verifier | Kept; lean start-up (§3, token use). The round-1 reviewer is continued for re-reviews. |
| check-runner | — | **Cut**: the lead uses the job runner directly (§3, token use). |
| app-user-tester | app-test | Kept; `model: inherit` replaced by the role. |
| **ui-design-reviewer** (new) | ui-design (new: opus, high) | For the mockup step and pages that change: judges a mockup or the built pages against the project's design.guide, design.audience and personas at each of ui.viewports, with design-review.md's checks (200% text, contrast, targets, empty and error states). Screenshots in, findings out in the review format; never edits. design-judge stays the role for hard-to-undo choices (schemas, formats, APIs). |
| mcp-blackbox-tester, mcp-whitebox-tester, mcp-ux-tester | mcp-test (new: opus, high) | Rewritten for 1.0: stdio, not HTTP (malformed JSON lines, stray stdout, the server exiting or hanging, child processes left behind), the `proofmark tool` CLI beside MCP, and fixtures whose default branch sets commands (a branch edit must be ignored) instead of the trust store. `model: inherit` replaced by the role. |

Considered and not added: a separate security reviewer (the reviewer with the security-review role and a threat
brief), a Rust-against-Python parity agent (a deterministic script, build-plan.md phase 2), an escape classifier (the
lead, from fingerprints), a docs-drift reviewer (a review area).

## 5. Platforms and distribution

- **Targets:** Linux x86_64 (the container) and Windows x86_64 (the laptop); no macOS (owner, 2026-12-06).
- **Distribution:** the Claude Code plugin in this repository, with a `bin/` folder holding the binaries and a tiny
  launcher, published by a GitHub Actions release job on a tag. `bin/` puts `proofmark` on the agents' PATH in Claude
  Code, so scripts call `proofmark tool …` and one allow rule (`proofmark *`) covers it; claude.ai and Cowork, which
  refuse a plugin with `bin/`, are out of scope (this replaces rust-port.md's `exe/` choice). The MCP server is
  declared in plugin.json, never in a `.mcp.json` at the repository root (#26). `PROOFMARK_BIN` points the launcher at
  a working-copy build. No separate plugin repository and no installers while there is one user.
- **Phase 0 spike first:** a one-tool rmcp server shipped as the plugin, started by Claude Code on the laptop (the
  extensionless launcher path on Windows) and the container. The container gets its Rust toolchain from its image
  (owner, 2026-12-06): rustup with the minimal profile plus clippy and rustfmt, installed for the `claude` user (or
  under `/opt/rust` if the home folder is a mounted volume), on the PATH. Debian 12's gcc and linker are already
  there. The laptop gets rustup's Windows installer.
- **Windows:**
  - Project commands run through a POSIX `sh`: Git Bash's, found as the Python build finds it, with a clear error
    from `proofmark doctor` when it is missing.
  - Sanguity's commands call `python3`, which Windows Python doesn't install. `doctor` says so; the owner adds a
    `python3` alias, or the migrated config uses `python`.
  - Worktrees proofmark creates go under a short root (`%LOCALAPPDATA%\pm\wt`), and `core.longpaths` is set for them,
    to stay inside the 260-character limit.
  - Delegation is the riskiest code here: detached processes, kill tree, the one-job lock. It gets its own lane and
    Windows CI from its first commit.

## 6. Security model

The threat with one user: proofmark running a command, or judging a change by settings, that the owner didn't
approve. Today's trust store guards against a cloned repository's file; for the owner's own repositories the risk is
an agent editing `.proofmark.toml` on a branch, to change a command or to loosen the checks that judge its own
change.

**Decided (owner, 2026-12-06), tightened after the design review:**

- **Every setting is read from the default branch's committed `.proofmark.toml`**, never the working tree or the
  branch: the commands, the settings trusting approved before (`delegate.enabled`, `handoff.dir`,
  `coverage.baseline_file`), and the settings the checks judge by (`tests.skip_patterns`, `tests.assert_pattern`,
  `review.guard_pattern`, `review.risks`, `ci.*`, `code.*`). A branch can't loosen the check that judges it.
- **The default branch** is `project.default_branch` from that file, else `origin/HEAD`. proofmark fetches it before
  reading (10-second limit; on failure it uses the local ref and says how old it is). Every result names the
  config's commit and age. A repository with no remote reads the local default branch.
- **Changes to the file are the owner's to merge.** check_weakened reports any change to `.proofmark.toml` as a
  finding, `proofmark config diff` shows it, and land_check refuses to merge it: the owner merges such a change
  themselves. A repository whose default branch has no file uses the defaults.
- **What this doesn't cover, stated plainly:** the change's own code runs whenever its tests run (that is the point
  of running them); revert_proof and test_first run the test command their caller passes, and the caller is the
  agent; an agent with a shell can rewrite a local ref or run anything the owner's permissions allow. The rule stops
  an edit on a branch from changing what proofmark runs or how it judges; it doesn't sandbox agents.
- Placeholders (`{files}`, `{part}`, `{port}`) are always shell-quoted (a test).

Everything else in rust-port.md's security notes still holds: refs starting with `-` are refused, paths stay inside the
repository, the state folder and the temp folder, text from issues, PRs and logs is data, and the skill's rules are
guidance, not enforcement. Secrets: none are stored; job files and the ledger hold prompts and output on the owner's
own machine.

## 7. Testing

- **Lessons kept as tests, not code.** Before each module is written, its edge cases from the Python build are listed
  from the Python tests and the CHANGELOG and become Rust tests first: BOM and CRLF read alike, the ZFS mtime cache bug
  (read by content), MSYS temp paths, refs starting with `-`, `|| true` and removed CI lines, the coverage ratchet's
  loopholes, test_first's first-parent rules and refusals, long-check listings typed other ways, the escaped
  `select_tests` case (#19), quoted placeholders.
- **Black-box suite** over the binary's CLI and stdio MCP (assert_cmd, insta snapshots, fixture repositories built by
  a helper), run on Linux and Windows in CI on every push.
- **Local-only tests**, run by the lead at each phase's end and listed as such in the report: the role agents'
  start-up budget (needs Claude Code), delegation to agy (needs a signed-in agy), github_issues and ci_wait against
  GitHub (need `gh` and a token), and the Sanguity parity checks (need the Sanguity checkout).
- **Budgets:** the tool list's size, the workflow skill's core, a result's default size, each role agent's start-up
  context and each report template have a test. **Performance:** a tool call's overhead under 100 ms, reading the
  config under 20 ms, an incremental metrics report under 2 s, github_issues under 2 s (rust-port.md measured 8.5 s
  and 10.7 s in Python).
- The workflow applies to the rebuild itself: test first per slice, revert proof per fix, review rounds per phase.
  For that, proofmark's own `main` gets a Rust-aware `.proofmark.toml` in phase 0 (cargo commands, Rust test paths),
  merged by the owner (§6).

## 8. Migration and rollback

- The Python build stays on `main` and keeps working for Sanguity until 1.0 passes its suite and has run one real
  Sanguity change end to end. Only fixes go into it meanwhile; no new features.
- **A last Python release, 0.5.1, before Sanguity's config changes:** it reports the keys 1.0 adds as notes, not
  problems, and it merges the set-aside `trust_project` tool (`42675b2`, `d1f1811`, after its review), so the owner can
  re-trust Sanguity's migrated file from a phone instead of a terminal (#24) while Python still serves Sanguity.
- **`proofmark config migrate` is additive until Python is retired:** it adds 1.0's keys (`long_check.part_paths`,
  `tests.serial`, `tests.mentions`) and leaves cut keys in place; `config migrate --finish` drops them after cutover.
  It names every change. The owner merges the result (§6).
- The rebuild happens on a branch (`rust`), merged when 1.0 is ready; the Python package is then removed.
- Data: the metrics log, the suggestion-box database (schema 2) and the delegate folder keep their formats and paths
  (the same environment variables, §3); the ledger is new and Python ignores it. Sanguity's stale
  `.agents/mcp_config.json`, which still points at sanguity-workflow, is removed.
- **Rollback:** `v0.5.1` is tagged as the last Python release. If 1.0 misbehaves after cutover, the owner reinstalls
  the plugin at that tag; every shared data file is still readable by it, and Sanguity's file still has the keys it
  knows until `--finish` runs.

## 9. Order of work

The phases, their sizes, lanes and done-when lines are in [build-plan.md](build-plan.md); this file doesn't repeat
them.

## 10. The suggestion box: no repeats

Every entry in the box as of 2026-12-06 (27), and where 1.0 handles it. An entry fixed in the Python build is kept
fixed by a test or a skill rule written before the code that could break it again.

| # | What happened | 1.0 |
|---|---|---|
| 1 | A browser check in the working tree picked up edits mid-run | Job runner: always a detached worktree at the commit under test. Test. |
| 2 | A timing test fails when test files run in parallel | `tests.serial`: files `proofmark test` never runs beside others. Sanguity's test should still measure CPU time. |
| 3, 6 | A handoff restated an outdated commit rule | Skill rewrite checklist: handoffs name the memory note for standing rules, never restate them. |
| 4 | A stopped check hides the rest of its block | Sanguity's test code. The job runner reports every part, so nothing proofmark runs hides another. |
| 5 | `pkill -f` killed the agent's own shell | The job runner and delegation stop processes by recorded PID and process identity, never by matching a command line. Test. |
| 7 | Auto mode refused routine, approved git steps | Owner's allow rules (done). 1.0 is one binary on the PATH (`bin/`, §5), so one rule (`proofmark *`) covers its commands. |
| 8 | A re-indent of a shared file collided with an open PR | Skill rewrite checklist: before a structural edit of a shared file, check open PRs touching it; land the edit alone and first. |
| 9 | check-weakened flagged a CI line that was only extended | The YAML diff compares commands by tokens; the token-superset rule is a test. |
| 10 | No way to tell an open PR is being watched | Agent-watching label, set and cleared by land_check and ci_wait. |
| 11 | A CI-only layout hid a change to a shared line | Sanguity's to fix (the duplicate preludes). In 1.1, `proofmark ci local` runs CI's own jobs before the push. |
| 12 | Regex guards over CI YAML kept missing edits | check_weakened parses the YAML (§3). Sanguity's own test should too. |
| 13 | A bundle issue's label hid a security sub-item | Skill rewrite checklist: a bundle takes its most serious sub-item's label, or security items get their own issue. |
| 14 | Fable was picked by default | The models table picks no Fable; it is ask-first only. Test. |
| 15 | "200% text" didn't say how | Skill rewrite checklist: design-review.md keeps the method (double the type tokens; page zoom separately). |
| 16 | A batch waited on its slowest piece | Landing per area (§3). |
| 17 | The second opinion was offered with no quota left | Quota fallback in models, and delegate_start refuses before starting when the chosen model's window is under the minimum, with the reset time. Test. |
| 18 | A fix's regression was caught only by the lead's full check | Skill rewrite checklist: a round whose fixes touch save, reload or navigation paths runs those paths' long-check parts (part maps make this cheap); the full run per combined head stays a gate. |
| 19 | A test that reads a JS file's source wasn't selected | `proofmark test` selects tests that name a changed file. Test. |
| 20 | The second opinion found what three rounds missed | Second opinion on every gating round (§3). |
| 21 | A review package was longer than one Read | Packages are sliced; no slice is longer than one read. Test (a budget). |
| 22 | AGENTS.md and a handoff disagreed about bumping the version | The rebuild's AGENTS.md says a handoff from the owner that says "release" is a release request. |
| 23 | Settings cached by mtime missed edits on ZFS | Config is cached by content. Test (two writes in the same tick). |
| 24 | Trust needed a terminal | No trust store (§6). |
| 25 | The Rust toolchain install was blocked | Owner: install once, or allow it (§11). |
| 26 | The repository-root `.mcp.json` fails in every session here | The plugin's MCP config lives in plugin.json, never at the repository root. |
| 27 | Nothing triggered the MCP testers, so a new tool went untested by them | The black-box tester per phase that adds tools and the full run as the cutover gate (build-plan.md); the rewritten workflow names mcp-test whenever a change in this repository adds or changes a tool. |

**The skill rewrite checklist** is #3/6, #8, #13, #15, #18, #16 and #20: a test reads the rewritten skill files and
fails while any of them is missing.

**At the end of each phase**, the box is read again: a new entry in an area the phase touched is handled in that
phase or listed here with its reason.

## 11. Decisions and open questions

Decided by the owner on 2026-12-06:

- **Security:** every setting comes from the default branch's committed `.proofmark.toml`; changes to it are the owner's to merge; no trust store (§6).
- **Platforms:** Linux and Windows; no macOS (§5).
- **Experiments:** all five always on; `PROOFMARK_OFF` can turn one off without a release (§3).
- **Kept from the cut list:** the coverage ratchet, metrics_next and metrics_escaped. The HTTP server stays cut.
- **Gateway:** kept for extra usage from gateway-served models, in 1.1 (§3).
- **Toolchain:** Rust comes with the container's image (§5), which the owner updates.
- **Release split** ([build-plan.md](build-plan.md)): 1.0 replaces Python (about 15,650 lines); the gateway, `ci
  local` and fuller CI triage follow in 1.1.

Nothing is open. The design is ready for the owner's final read and approval.
- **Design review applied** (2026-12-06): a fresh reviewer's six gating and six minor findings are folded into §1–§10
  and build-plan.md.
