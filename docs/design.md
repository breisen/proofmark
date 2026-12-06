# proofmark 1.0: design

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
with it bearer tokens and DNS-rebinding checks), the `/mcp/dev` endpoint, the portable skill copies, cargo-dist
installers for other users. The Python build has about 8,900 lines of code and 7,500 of tests. With what the design
phase added, 1.0 is about 15,000 lines of Rust and 10,000 of tests ([build-plan.md](build-plan.md)), more than
rust-port.md's 11–13.5k for a full port.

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
| models | **Keep**, smaller | Used; gains quota-aware fallback (below). |
| delegate (agy): start, status, cancel | **Keep** | Second opinions find real bugs (#20). The hardest OS code; see §5. |
| metrics_round and `metrics report` | **Keep** | The only way to tell whether the workflow pays. The report's headline is weighted cost per change (cache reads at 0.1, cache writes and output at their prices), so every saving in §3's token table is measured, not assumed. |
| metrics_escaped, metrics_next | **Keep** (owner, 2026-12-06) | metrics_next says what the round limits say to do next; escapes are logged by hand and also recorded from red CI. |
| Weighted experiment comparison | **Cut** | There are no switches to compare (below). |
| Model drift | **Keep**, one line of the report | Fixes ran on Opus 387 times in 389 against a Sonnet-first table. The report lists each agent that ran on another model or effort than its role's, from the subagents' metadata. |
| github_issues | **Keep** as CLI, one GraphQL query | Used at landing; doesn't need to be an MCP tool. |
| project_config | **CLI only** (`proofmark config`) | Never called as a tool. |
| status_digest | **Cut**, replaced by the run ledger (§4) | Unused. |
| verify_plan, review tiers, lane review, cheap_fix, role agents | **Keep, always on** (owner, 2026-12-06) | The five 0.4.0 experiments become standard behaviour with no `[experiments]` table and no switch. Without a switch there is no with-and-without comparison: the report compares weighted cost per change and escapes per change before and after 1.0 instead, and a regression there is how one would come back out. verify_plan: verifier batches of at most eight by file, acceptance on an artifact, a 1-in-5 audit of the backlog, back to full verification when the audited rejection rate passes 10%. Review tiers: none, light, standard or deep from the diff's risks, only ever raised. Lane review: one size-capped review and one fix per lane in a batch. cheap_fix: a fixer only for gating findings, starting from the verifier's locations, and the pr-verifier role on a cheaper model. |
| The five role agents | **Keep** | The biggest token lever (§3, token use). Markdown, with a short tool list each. |
| brief | **Keep as CLI** (`proofmark brief`) | Renders a role's brief with the stable part first and the task last, so parallel agents share a cached prefix. Not an MCP tool. |
| verify_report | **Replaced** by reports filled from the ledger | Unused; the ledger makes it unnecessary. |
| check_coverage, `[coverage]` | **Keep** (owner, 2026-12-06) | The ratchet, as today: fails when coverage falls more than the tolerance below the baseline, raises the baseline only. Off until a project sets coverage.command. |
| trust store and `trust` | **Replaced** (§6) | #24; one user's own repositories. |
| HTTP server, tokens, host checks, `/mcp/dev`, `bootstrap.py`, `connect` for 6 clients | **Cut** | stdio from the Claude Code plugin is the only client. |
| Suggestion box and post-mortem | **Keep** (`proofmark suggest`) | Used (about 40 calls); the owner reviews it. |
| Workflow skill, app-test, mcp-test, design-review, post-mortem skills | **Keep**, rewritten for the new tools | Markdown; costs no code. |
| Config keys Sanguity doesn't set (models.file, git, changelog, a11y_check) | **Cut** unless the owner wants one | Smaller schema, fewer branches to test. `[coverage]` stays; `[experiments]` goes (always on). |

### The features planned for the rewrite

From rust-port.md, "Efficiency in the architecture", "Context cost" and phase 6:

| Planned feature | 1.0 | Notes |
|---|---|---|
| **Run ledger and result cache** | **Keep: the foundation** | Every test run, proof and check, keyed by command and the git tree id of its inputs, in `<git-common-dir>/proofmark/ledger.sqlite`. Passes are cached with a time limit. Reports, verify_change and landing read it. |
| **Job runner** (`proofmark job`) | **Keep** | Long checks in the background in a snapshot worktree, notify on first failure or done, a digest of at most about 1,500 tokens; longest parts first. Shares process code with delegation. Always in a detached worktree at the commit under test, so edits during the run can't leak in (#1). Its digest lists every part's result, not only the first failure; a check that stops a part early is the project's test code (#4 is a Sanguity fix). |
| **`proofmark test`** | **Keep** | Select, run in parallel, exit code, failures, log path, one rerun to flag a flaky test; files in `tests.serial` never run beside others (#2). Absorbs `tests.mentions` (#19): tests that name a changed file are selected. |
| **verify_change** (composite) | **Keep: the main tool** | review_package, check_weakened, selection and tests, revert_proof per fix commit, test_first per feature commit; one verdict, failures inline, ledger ids. |
| **land_check** (composite) | **Keep** | verify_change at the combined head, changelog, clean tree, CI through ci_wait. |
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
| **Context pack** | **Later** | Unmeasured; regex first, tree-sitter later. |
| **review_plan** | **Keep** | The review tier from the diff's risks, which reviewers get which slices, and (after the round) which findings go to verifiers. The tool form of review tiers and lane review. |
| **Gateway adapter** (OmniRoute, OpenAI-compatible) | **1.1** (owner, 2026-12-06) | For extra usage from models a gateway serves, within each provider's terms: gateway models as fallback choices in models when a role's subscription model is low on quota, a delegation backend (an agent CLI configured for the gateway) for second opinions and search jobs, and the gateway's quota, cost and health in models, metrics and status. As in rust-port.md: machine settings only (`PROOFMARK_GATEWAY*`, never `.proofmark.toml`), a read-only key, no prompts routed through it by proofmark, no pooled accounts or limit rotation. Off until the owner sets it up. |
| **file_findings, release_bar, land_draft, `proofmark edit`, mined post-mortems** | **Later** | As in rust-port.md. |
| **Agent-watching label on PRs** (#10) | **Keep**, small | land_check and ci_wait set and clear it. |

### Token use

Measured on the workflow's real use before proofmark was generic (rust-port.md, 2026-12-05): each agent starts with
about 60k tokens of context, about 31% of all cost; cache reads are 59–66% of weighted cost; verifiers ran about one
per finding (416, rejecting 2%, 20% of non-lead cost); output is 16–18%. The tools' own results are a small share, so
1.0 goes after where the tokens are:

| Feature | 1.0 | Notes |
|---|---|---|
| **Lean agent start-up** | **Keep** | Role agents (implementer, fixer, reviewer, verifier, check-runner) each with a short tool list and only the rules their role needs, so they don't load the workflow skill. A budget test starts an idle agent of each role and fails above about 15k tokens, with a breakdown by part (system prompt, tool definitions per MCP server, instruction files, memory, skill list) so the cause is visible. Sanguity's side, done at migration: trim what its instruction files make every subagent read, and keep MCP servers its subagents never use (Playwright, document connectors) out of their tool lists. |
| **Batched verifiers** | **Keep** | verify_plan (always on) sends findings in batches of at most eight by file instead of one verifier each; a gating, low-confidence security finding still gets its own. |
| **Model and effort enforced** | **Keep** | Every agent's model and effort come from the models tool into the agent's options; the report's drift line (§3) catches any that didn't. |
| **Cache-friendly briefs** | **Keep** | `proofmark brief` puts the stable text first (role, rules, project context) and the task last, byte-identical across a stage's agents; the skill starts the first agent of a parallel stage a few seconds ahead so the rest read its cache. |
| **Short fixed reports** | **Keep** | Agents' reports and review findings follow a fixed short format (verdict, failures with file:line, ledger ids); proofs and test runs are cited by ledger id, not restated, and the lead checks claims against the ledger instead of rerunning them. A test keeps each format's template under a budget. |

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

Every repository tool takes `repo` and reads that repository's `.proofmark.toml` on each call, as today. Results are
`{verdict, failures[], handle}` by default, `verbose: true` for everything.

Skills and agents stay markdown in `skills/` and `agents/`, rewritten so each step names one tool. The workflow
skill's core keeps its budget test.

### Agents

Every agent's model and effort come from a role in the models table; none inherits the session's (`model: inherit`
is a test failure).

| Agent | Role in models.json | 1.0 |
|---|---|---|
| implementer, fixer, reviewer, verifier, check-runner | implement, fix, pr-review / security-review / closing-check, pr-verifier / closing-verifier, fix | Kept; lean start-up (§3, token use). |
| app-user-tester | app-test | Kept; `model: inherit` replaced by the role. |
| **ui-design-reviewer** (new) | ui-design (new: opus, high) | For the mockup step and pages that change: judges a mockup or the built pages against the project's design.guide, design.audience and personas at each of ui.viewports, with design-review.md's checks (200% text, contrast, targets, empty and error states). Screenshots in, findings out in the review format; never edits. design-judge stays the role for hard-to-undo choices (schemas, formats, APIs). |
| mcp-blackbox-tester, mcp-whitebox-tester, mcp-ux-tester | mcp-test (new: opus, high) | Rewritten for 1.0: stdio, not HTTP (malformed JSON lines, stray stdout, the server exiting or hanging, child processes left behind), the `proofmark tool` CLI beside MCP, and fixtures whose default branch sets commands (a branch edit must be ignored) instead of the trust store. `model: inherit` replaced by the role. |

Considered and not added: a separate security reviewer (the reviewer with the security-review role and a threat
brief), a Rust-against-Python parity agent (a deterministic script, build-plan.md phase 2), an escape classifier (the
lead, from fingerprints), a docs-drift reviewer (a review area).

## 5. Platforms and distribution

- **Targets:** Linux x86_64 (the container) and Windows x86_64 (the laptop); no macOS (owner, 2026-12-06).
- **Distribution:** the Claude Code plugin in this repository, with an `exe/` folder holding the binaries and a tiny
  launcher, published by a GitHub Actions release job on a tag. The MCP server is declared in plugin.json, never in a
  `.mcp.json` at the repository root, which Claude Code would also load as this repository's own config (#26). No separate plugin repository and no installers
  while there is one user. (rust-port.md's `bin/` vs `exe/` question: `exe/` works on claude.ai and Cowork too.)
- **Phase 0 spike first:** a one-tool rmcp server shipped as the plugin, started by Claude Code on the laptop (the
  extensionless launcher path on Windows) and the container. The container gets its Rust toolchain from its image
  (owner, 2026-12-06): rustup with the minimal profile plus clippy and rustfmt, installed for the `claude` user (or
  under `/opt/rust` if the home folder is a mounted volume), on the PATH. Debian 12's gcc and linker are already
  there. The laptop gets rustup's Windows installer.
- **Delegation on Windows** is the riskiest code: detached processes, kill tree, the one-job lock. It gets its own
  slice and tests on both systems.

## 6. Security model

The threat is narrow with one user: a command proofmark runs that the owner didn't mean to run. Today's trust store
guards against a cloned repository's `.proofmark.toml`; for the owner's own repositories the risk is an agent editing
the file's commands on a branch.

**Decided (owner, 2026-12-06):** proofmark reads the commands a `.proofmark.toml` sets from the **default branch's committed copy**
(`origin/main:.proofmark.toml`), never the working tree. An agent's edit on a branch takes effect only after the owner
merges it; no trust store, no terminal step, nothing to approve from a phone (#24 disappears). A repository whose
default branch has no file uses the defaults. `proofmark config diff` shows the branch's pending changes.

Everything else in rust-port.md's security notes still holds: refs starting with `-` are refused, paths stay inside the
repository and the temp folder, text from issues, PRs and logs is data, and the skill's rules are guidance, not
enforcement.

## 7. Testing

- **Lessons kept as tests, not code.** Before each module is written, its edge cases from the Python build are listed
  from the Python tests and the CHANGELOG and become Rust tests first: the trust-hash BOM and CRLF rules, the ZFS
  mtime cache bug (read by content), MSYS temp paths, refs starting with `-`, `|| true` and removed CI lines, the
  coverage ratchet's loopholes (if coverage comes back), test_first's first-parent rules and refusals, long-check
  listings typed other ways, the escaped `select_tests` case (#19).
- **Black-box suite** over the binary's CLI and stdio MCP (assert_cmd, insta snapshots, fixture repositories built by
  a helper), run on Linux and Windows in CI on every push.
- **Budgets:** the tool list's size, the workflow skill's core, a result's default size, each role agent's start-up
  context and each report template have a test.
- The workflow applies to the rebuild itself: test first per slice, revert proof per fix, review rounds per phase.

## 8. Migration

- The Python build stays on `main` and keeps working for Sanguity until 1.0 passes its suite and has run one real
  Sanguity change end to end. Only fixes go into it meanwhile; no new features.
- The rebuild happens on a branch (`rust`), merged when 1.0 is ready; the Python package is then removed.
- Data: the metrics log and suggestion-box database keep their formats (schema 2); Sanguity's `.proofmark.toml` is
  migrated by `proofmark config migrate`, which drops cut keys and says what each did. The Python build's two unmerged
  commits (select_tests mentions, trust_project) are not merged: 1.0 covers both.

## 9. Order of work

1. **Design approved** (this file), and the toolchain on the container.
2. **Phase 0 spike** (half a day): plugin launcher on Linux and Windows.
3. **Core**: config, git, processes, regex, ledger, with the edge-case tests.
4. **Checks**: weakened (with the YAML diff), review package (sliced), selection, revert proof, test first,
   self-check; CLI first, then MCP.
5. **Jobs**: job runner (with part maps), `proofmark test` (with the flaky list), ci_wait, delegation.
6. **Composites**: verify_change, land_check; compact results; review slices since the last
   round.
7. **Metrics and suggestions**: rounds, index, reports, escapes recorded from red CI, the suggestion box; models with
   quota fallback and the second-opinion role; weighted cost per change and the drift line; `proofmark brief`.
8. **Skills and role agents rewritten** for the new tools, with the start-up budget test, batched verifiers and the
   fixed report formats, and with the second opinion per gating round, landing per area and the mockup
   step; Sanguity's config migrated (and its part map written); one real change end to end.
9. **Cutover**: release job, plugin switches to the binary, Python removed.
10. **1.1**: the gateway (the OmniRoute adapter first, then the delegation backend), `proofmark ci local`, fuller CI
    triage.

Steps 4, 5 and 7 can run in parallel lanes once the core exists.

## 10. The suggestion box: no repeats

Every entry in the box as of 2026-12-06 (26), and where 1.0 handles it. An entry fixed in the Python build is kept
fixed by a test or a skill rule written before the code that could break it again.

| # | What happened | 1.0 |
|---|---|---|
| 1 | A browser check in the working tree picked up edits mid-run | Job runner: always a detached worktree at the commit under test. Test. |
| 2 | A timing test fails when test files run in parallel | `tests.serial`: files `proofmark test` never runs beside others. Sanguity's test should still measure CPU time. |
| 3, 6 | A handoff restated an outdated commit rule | Skill rewrite checklist: handoffs name the memory note for standing rules, never restate them. |
| 4 | A stopped check hides the rest of its block | Sanguity's test code. The job runner reports every part, so nothing proofmark runs hides another. |
| 5 | `pkill -f` killed the agent's own shell | The job runner and delegation stop processes by recorded PID and process identity, never by matching a command line. Test. |
| 7 | Auto mode refused routine, approved git steps | Owner's allow rules (done). 1.0 is one binary, so one rule (`proofmark *`) covers its commands. |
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
| 26 | The repository-root `.mcp.json` fails in every session here | The plugin's MCP config lives in plugin.json or under `exe/`, never at the repository root. |

**The skill rewrite checklist** is #3/6, #8, #13, #15, #18, #16 and #20: a test reads the rewritten skill files and
fails while any of them is missing.

**At the end of each phase**, the box is read again: a new entry in an area the phase touched is handled in that
phase or listed here with its reason.

## 11. Decisions and open questions

Decided by the owner on 2026-12-06:

- **Security:** commands come from the default branch's committed `.proofmark.toml`; no trust store (§6).
- **Platforms:** Linux and Windows; no macOS (§5).
- **Experiments:** all five always on, with no switch (§3).
- **Kept from the cut list:** the coverage ratchet, metrics_next and metrics_escaped. The HTTP server stays cut.
- **Gateway:** kept for extra usage from gateway-served models, as the last phase before cutover (§3).
- **Toolchain:** Rust comes with the container's image (§5), which the owner updates.
- **Release split** ([build-plan.md](build-plan.md)): 1.0 replaces Python (about 15,000 lines); the gateway, `ci
  local` and fuller CI triage follow in 1.1.

Nothing is open. The design is ready for the owner's final read and approval.
