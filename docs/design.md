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
HTTP server, public releases, signed binaries, a gateway. Each can come back later; none shapes the core.

What this removes compared with the Python build: `bootstrap.py` and multi-client `connect`, the HTTP transport (and
with it bearer tokens and DNS-rebinding checks), the `/mcp/dev` endpoint, the portable skill copies, cargo-dist
installers for other users. The Python build has about 8,600 lines of code and 7,700 of tests; the target for 1.0 is
well under the 11–13.5k lines rust-port.md estimated for a full port.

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
| metrics_round and `metrics report` | **Keep** | The only way to tell whether the workflow pays. |
| metrics_escaped, metrics_next, drift, weighted experiment comparison | **Cut** (later if wanted) | Unused. |
| github_issues | **Keep** as CLI, one GraphQL query | Used at landing; doesn't need to be an MCP tool. |
| project_config | **CLI only** (`proofmark config`) | Never called as a tool. |
| status_digest | **Cut**, replaced by the run ledger (§4) | Unused. |
| verify_plan, review tiers, lane review, cheap_fix, `[experiments]` | **Cut** | No data after a day; the workflow skill keeps the review-round rules in prose. Revisit with metrics. |
| brief and the five role agents | **Owner** | Role agents cut context cost, but never ran. Recommended: keep the agent files (markdown, no code), drop the brief tool; briefs come from lean-brief.md. |
| verify_report | **Replaced** by reports filled from the ledger | Unused; the ledger makes it unnecessary. |
| check_coverage, `[coverage]` | **Cut** | Sanguity doesn't set it. |
| trust store and `trust` | **Replaced** (§6) | #24; one user's own repositories. |
| HTTP server, tokens, host checks, `/mcp/dev`, `bootstrap.py`, `connect` for 6 clients | **Cut** | stdio from the Claude Code plugin is the only client. |
| Suggestion box and post-mortem | **Keep** (`proofmark suggest`) | Used (about 40 calls); the owner reviews it. |
| Workflow skill, app-test, mcp-test, design-review, post-mortem skills | **Keep**, rewritten for the new tools | Markdown; costs no code. |
| Config keys Sanguity doesn't set (coverage, experiments, models.file, git, changelog, a11y_check) | **Cut** unless the owner wants one | Smaller schema, fewer branches to test. |

### The features planned for the rewrite

From rust-port.md, "Efficiency in the architecture", "Context cost" and phase 6:

| Planned feature | 1.0 | Notes |
|---|---|---|
| **Run ledger and result cache** | **Keep: the foundation** | Every test run, proof and check, keyed by command and the git tree id of its inputs, in `<git-common-dir>/proofmark/ledger.sqlite`. Passes are cached with a time limit. Reports, verify_change and landing read it. |
| **Job runner** (`proofmark job`) | **Keep** | Long checks in the background in a snapshot worktree, notify on first failure or done, a digest of at most about 1,500 tokens; longest parts first. Shares process code with delegation. Fixes #4 by running every block's checks and listing what each failure hid. |
| **`proofmark test`** | **Keep** | Select, run in parallel, exit code, failures, log path, one rerun to flag a flaky test. Absorbs `tests.mentions` (#19): tests that name a changed file are selected. |
| **verify_change** (composite) | **Keep: the main tool** | review_package, check_weakened, selection and tests, revert_proof per fix commit, test_first per feature commit; one verdict, failures inline, ledger ids. |
| **land_check** (composite) | **Keep** | verify_change at the combined head, changelog, clean tree, CI through ci_wait. |
| **round_close** (composite) | **Later** | Depends on verify_plan, which is cut. |
| **ci_wait and CI-log triage** | **Keep** | One call instead of polling; first error block per failed job, red on main or not, flaky history. |
| **Compact results with handles** | **Keep** | Every tool: a one-line verdict and failures inline; the rest behind a handle (`proofmark_read`). Fixes #21: a review package is sliced, never one 1,100-line file. |
| **Structural CI-YAML diff** in check_weakened | **Keep** | #12 and two more suggestions came from the line-based check. |
| **Incremental metrics index** | **Keep** | Reports read only what's new (today 3.1 GB in 8.5 s). |
| **Quota-aware fallback** in models | **Keep** | #17: never offer a model whose window is under 20%; say why and when it resets. |
| **Lean tool definitions** with a size budget test | **Keep** | About 2,000 tokens for the whole tool list. |
| **CLI parity**: every tool is `proofmark tool <name>` from the same structs | **Keep** | Cheap with one definition; lets scripts and CI use the tools. |
| **Lazy mode** (four meta-tools) | **Cut** | Claude Code already defers tool definitions; only other clients needed it. |
| **Scripting client** (typed Python module) | **Later** | Composites cover the known chains first. |
| **Context pack** | **Later** | Unmeasured; regex first, tree-sitter later. |
| **review_plan** | **Later** | With verify_plan, once rounds have data. |
| **Gateway adapter** (OmniRoute, OpenAI-compatible) | **Owner**; recommended cut | Only useful if the owner runs a gateway. |
| **file_findings, release_bar, land_draft, `proofmark edit`, mined post-mortems** | **Later** | As in rust-port.md. |
| **Agent-watching label on PRs** (#10) | **Keep**, small | land_check and ci_wait set and clear it. |

### Added in the design phase

Ideas to raise quality, efficiency, velocity, coverage and design work, weighed on 2026-12-06 by value against cost.
The kept ones reuse the ledger, job runner and models table, or are skill changes, so they add little code.

| Feature | 1.0 | Notes |
|---|---|---|
| **Re-review only what changed** | **Keep** | From round 2 on, a reviewer gets the diff since the head the last round reviewed, plus the context of each fix, not the whole package again. Rounds are recorded in the ledger with the tree id they reviewed; `review_package --since-round N` builds the slice. A round that touches a risk path (review.risks) or deletes a guard still gets the full package. Review rounds are the costliest stage; this cuts their input most. |
| **Escapes recorded from red CI** | **Keep** | metrics_escaped was never called by hand. ci_wait and land_check see every red CI run: a failure on main, or one on a PR whose local checks were green, is recorded as an escape with its job, first error block and the change that caused it, keyed by a fingerprint of the error so repeats count. `proofmark metrics escapes` lists them by class; a class that escapes three times is proposed (never added silently) as a `selfcheck.notes` line or a `tests.rules` entry for the owner to accept. #11 and #19 are the model cases. |
| **CI's jobs run locally first** | **Keep** | `proofmark ci local` reads the project's CI workflow (the same YAML parser as the CI diff), and runs the jobs and steps that can run here through the job runner, skipping steps that need secrets or services and saying which. land_check runs it before the push; ci_wait still judges the real CI. #11 and #19 each cost a CI round a local run would have caught. |
| Mutation testing on changed lines | Later | Stronger than revert proof per line; needs a mutator per language (cargo-mutants, mutmut). |
| **A different model family on every gating round** | **Keep** | #20: Gemini found a gating bug three Opus rounds missed. A `second-opinion` role in the models table and a skill rule: every round with a gating finding, and round 1 of a risky change, also goes to the other family through delegation. Quota-aware fallback decides; when its quota is out, it runs on the final package before merge rather than being skipped. Never blocks a round from starting. |
| Experiments that run themselves | Later | Alternate a switch across changes and compare in the report; once cut features come back. |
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

## 5. Platforms and distribution

- **Targets:** Linux x86_64 (the container), Windows x86_64 (the laptop). **Owner:** is macOS needed?
- **Distribution:** the Claude Code plugin in this repository, with an `exe/` folder holding the binaries and a tiny
  launcher, published by a GitHub Actions release job on a tag. No separate plugin repository and no installers
  while there is one user. (rust-port.md's `bin/` vs `exe/` question: `exe/` works on claude.ai and Cowork too.)
- **Phase 0 spike first:** a one-tool rmcp server shipped as the plugin, started by Claude Code on the laptop (the
  extensionless launcher path on Windows) and the container. This needs a Rust toolchain on the container, which
  needs the owner's OK (the rustup install was blocked by the permission check).
- **Delegation on Windows** is the riskiest code: detached processes, kill tree, the one-job lock. It gets its own
  slice and tests on both systems.

## 6. Security model

The threat is narrow with one user: a command proofmark runs that the owner didn't mean to run. Today's trust store
guards against a cloned repository's `.proofmark.toml`; for the owner's own repositories the risk is an agent editing
the file's commands on a branch.

**Recommended:** proofmark reads the commands a `.proofmark.toml` sets from the **default branch's committed copy**
(`origin/main:.proofmark.toml`), never the working tree. An agent's edit on a branch takes effect only after the owner
merges it; no trust store, no terminal step, nothing to approve from a phone (#24 disappears). A repository whose
default branch has no file uses the defaults. `proofmark config diff` shows the branch's pending changes.
**Owner:** accept this, or keep a trust store?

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
- **Budgets:** the tool list's size, the workflow skill's core, and a result's default size each have a test.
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
5. **Jobs**: job runner (with part maps), `proofmark test` (with the flaky list), ci_wait, delegation,
   `proofmark ci local`.
6. **Composites**: verify_change, land_check (with the local CI run); compact results; review slices since the last
   round.
7. **Metrics and suggestions**: rounds, index, reports, escapes recorded from red CI, the suggestion box; models with
   quota fallback and the second-opinion role.
8. **Skills rewritten** for the new tools, with the second opinion per gating round, landing per area and the mockup
   step; Sanguity's config migrated (and its part map written); one real change end to end.
9. **Cutover**: release job, plugin switches to the binary, Python removed.

Steps 4, 5 and 7 can run in parallel lanes once the core exists.

## 10. Open questions for the owner

1. **Security (§6):** read commands from the default branch's committed `.proofmark.toml` instead of a trust store?
2. **Platforms (§5):** Linux and Windows only, or macOS too?
3. **Role agents and the brief tool:** keep the agent files and drop the tool, as recommended?
4. **Gateway:** do you run one (OmniRoute, LiteLLM, OpenRouter)? If not, it's cut.
5. **Cut list:** anything in §3's cuts you use and want kept (coverage, experiments, metrics_next, the HTTP server for
   another client)?
6. **Toolchain:** OK to install Rust (rustup, minimal profile) on the container?
