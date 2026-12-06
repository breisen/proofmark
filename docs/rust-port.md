# Porting proofmark to Rust

Goal: one static `proofmark` binary that is the MCP server, the helper commands and the setup tool, so a user needs
nothing else installed. The skills, agents and templates stay markdown and TOML. Target: proofmark 1.0.

Based on research done on 2026-12-05 into the rmcp SDK, binary distribution for agent plugins and the crates for each module, and on measurements of the workflow's real use before proofmark was made generic.

## Decisions

- **MCP SDK: rmcp** (the official Rust SDK), pinned `=3.12.x`. It covers everything the Python server does: both
  endpoints, stateless streamable HTTP, JSON responses, stdio, allowed hosts and origins, schemas from parameter
  structs, annotations, structured results. Bearer auth is about 20 lines of axum middleware (constant-time compare
  with `subtle`). It moves fast (three majors in five months), so pin it and plan small upgrades. Features: `server`,
  `macros`, `transport-io`, `transport-streamable-http-server`; no `auth` or `client`, which keeps OpenSSL out.
- **One binary, subcommands for everything:** `proofmark serve` (HTTP), `proofmark --stdio main|dev`, `proofmark
  config show|get|check|trust`, `proofmark init`, `proofmark connect <client>`, `proofmark status`, `proofmark
  weakened`, `proofmark review-package`, `proofmark metrics …`, `proofmark suggest …` (the suggestion box). proofmark's own
  logic needs no sh, awk or Python. Project commands from `.proofmark.toml` (tests, coverage, long checks) still run
  through a POSIX shell, because users write `&&`, quoting and env prefixes; on Windows that is Git Bash's `sh`, found
  the way the Python build finds it, with a clear error when it's missing.
- **One path matcher, with git's pathspec rules.** Today's glob code turns `*` into `[^/]*`, so `skills/*.md` misses
  `skills/workflow/SKILL.md` while `git ls-files -- 'skills/*.md'` includes it. The Rust build uses git's rules
  everywhere; the change goes in the CHANGELOG, and `config check` warns when an entry now matches different files.
- **Regexes:** every user pattern compiles through one wrapper: `regex` first, `fancy-regex` when the pattern needs
  lookaround or backreferences, with a backtrack limit around 100k. A pattern that gives up is a reported problem,
  never a crash or a silent non-match (better than today: Python's `re` has no limit). `config check` warns about the
  few places Python and Rust read a pattern differently (a stray `{`, `\Z`).
- **Crates:** toml (read) and toml_edit (Codex config writes), serde_json with `preserve_order`, clap, rusqlite
  (bundled) for the suggestion box, sha2, ureq with rustls for the few HTTP calls, axum + tokio for the server,
  directories for per-user paths, assert_cmd + insta + tempfile for tests. Git and gh stay subprocesses, with
  `CREATE_NO_WINDOW` on Windows.
- **Same data files:** the trust store, `.proofmark.toml`, the metrics log, the suggestion-box database and the
  delegate job folders keep their formats, so a user can switch between the Python and Rust builds and back.
- **Distribution (primary):** a Claude Code plugin whose `bin/proofmark` launcher picks the binary for the platform.
  On Windows, Claude Code resolves the extensionless `bin/proofmark` to `bin/proofmark.exe`. Binaries live in a
  separate repository, `breisen/proofmark-plugin`, one tagged commit per release, so the source repo's history
  stays free of binaries. The marketplace entry in this repo pins that repo by tag and commit sha. The same plugin
  serves VS Code / Copilot.
- **Distribution (fallback):** cargo-dist's shell and PowerShell installers from GitHub Releases (with sha256
  checksums and GitHub attestations), then `proofmark connect codex|gemini|cursor|antigravity|copilot|claude`, which
  writes the same project config bootstrap writes today.

## Before the port: the efficiency batch (Python, right after 0.3.0)

Measured on the workflow's real use on one project before proofmark was made generic (two machines, 2026-12-05): each agent starts with
about 60k tokens of context, about 31% of all cost, and agents never load the workflow skill (2 Skill calls in 734
subagents, neither proofmark's), so they work without its firm rules. Verifiers ran about one per finding (416 on the
laptop, 20% of non-lead cost) and rejected 2%. Fixes ran on Opus 387 times in 389 against a Sonnet-first policy.
Agents polled slow checks 1,470 times over 55 hours. The metrics' "fresh tokens" leave out cache reads (59 to 66% of
weighted cost), and `fix_induced` accepted a record of 7 out of 1 gating finding. These ship in Python first, so the
metrics prove each saving before the port carries it over. All of them together are worth at most 45 to 60% of spend:
the savings overlap and don't add up.

1. **Trustworthy metrics, first.** A weighted cost column (cache reads at 0.1, cache writes and output at their
   prices), `metrics_round` refusing inconsistent records (fix_induced above gating, rounds out of order), a
   `verified` field per finding, the review tier per round, and a drift report of which model and effort each agent
   actually ran with (from the subagents' `.meta.json`).
2. **An experiment switch for every cut.** Each change below is behind a config switch. The before/after comparison
   is weighted cost per change and gating findings per round, by review tier, over a stated number of changes, and
   the report shows it. A cut becomes the default only when quality holds.
3. **Role agents.** `agents/implementer.md`, `fixer.md`, `reviewer.md`, `verifier.md` and `check-runner.md`, each with
   an explicit short `tools:` list, its role prompt and the firm rules it needs in its own body. The brief carries the
   task only (`proofmark brief --role` renders it from config, trust state and the issue). First, half a day to check
   that a Workflow script and the Agent tool can pick a plugin agent type, and to break the 60k down by part (system
   prompt, each connected MCP server's tool schemas, CLAUDE.md and AGENTS.md, memory, the skill list). A budget test
   fails when a no-op agent of any role starts above about 15k. Identical role bodies and tool lists also let parallel
   agents in one stage share a cached prefix: start the first a few seconds ahead of the rest.
4. **`verify_plan`.** Groups findings by file into batches of at most eight, and sends to verifiers only the findings
   whose verdict changes a decision: gating findings without a recorded artifact (a repro test, a script, a
   screenshot), and findings a fixer will act on. Backlog findings are audited one in five. Auto-confirming needs an
   artifact, never confidence alone; skipping verification for a reviewer model waits until it has 50 or more audited
   findings. Verification goes back to full when the audited rejection rate passes 10%. A gating, low-confidence
   security finding always gets its own verifier.
5. **Enforced model choice and a cheaper fix stage.** Each agent's model and effort come from the `models` tool and go
   into the agent's options, never left to inherit the session's. A fixer only for gating findings, starting from the
   verifier's locations and repro. Add a `pr-verifier` role (try a cheaper model; the audited sample shows whether it
   holds) and record effort per role, since output is 16 to 18% of weighted cost.
6. **A cheaper lead.** `proofmark status --digest` (about 500 tokens), a firm rule against sleep and polling loops,
   and a handoff once the lead's context passes about 250k, refused while a running job is missing from the ledger.
7. **Review tiers in the skill.** none, light, standard or deep, from the diff's risks; a tier only goes up on its
   own. Each round records an `action` (stop, re-review, escalate, tell the owner) that `metrics_round` enforces.
   Antigravity's second opinion only on deep changes, round 1, never blocking.
8. **One reviewer and one fixer per lane.** In a batch, each lane implements its issues, then one size-capped review
   and one fix for the lane, instead of review and fix per issue (one batch ran 32 implement, 32 review and 32 fix
   agents). Watch metric: gating findings that escape to the closing check.
9. **The split skill** (from "Context cost" item 4) ships in the same batch: the lead reads the short core; the role
   agents carry their own rules.

## Efficiency in the architecture (Rust)

- **Job runner for long checks (phase 2).** `proofmark job run <command> --notify first-fail|done` runs a check in a
  snapshot worktree in the background, with config patterns for done and fail lines, and returns a digest of at most
  about 1,500 tokens. Agents wait for the notification instead of polling. It reuses the delegate process code
  (detach, identity, kill tree). A machine-wide slot scheduler runs the longest parts first, from recorded part
  timings, so a full long check takes about as long as its longest part.
- **Result cache and run ledger (phase 2).** `<git-common-dir>/proofmark/results.sqlite`, keyed by command, part and
  the git tree id of the inputs. Only passes are cached, with a time limit; `--force` for the final run on the
  combined branch. The same store is the run ledger: every test run, revert proof, test-first and coverage result,
  with its tree id.
- **`proofmark test` (phase 4).** Selects, runs files in parallel (longest first, a `tests.serial` list for files that
  can't share), returns the exit code, the failures and a log path, and reruns a failure once to flag it flaky (never
  for test files the change touched).
- **Context pack (phase 4).** For a change or a symbol: the file outline, the enclosing function, its call sites and
  the tests mapped to it, within a token budget. Regex-based first, tree-sitter later.
- **`review_plan` (phase 4).** The review tier from the diff, which reviewers and slices of the review package each
  gets, and which findings need verifying (the tool form of batch items 4 and 7).
- **Composite tools for the fixed chains (phase 4).** From Cloudflare's "Code Mode" (2025): when a model chains tool
  calls, every intermediate result passes through its context only to be copied into the next call. proofmark's
  chains are fixed, so they become tools rather than code the model writes each time:
  - `verify_change(base, head, repo)`: review_package, check_weakened, select_tests and the selected tests,
    revert_proof for each fix commit, test_first for each feature commit, check_coverage. Returns one verdict (pass,
    fail, or needs-owner), each failure inline with its file:line, the ledger ids of every proof, and a handle for the
    full results. It runs the steps in parallel where they don't depend on each other and stops early only when asked
    (`stop_on: first-fail`).
  - `land_check(branch, repo)`: verify_change at the combined head plus the landing checks (CHANGELOG entry, version
    bump past the remote's when the project sets one, clean tree, CI state through ci_wait).
  - `round_close(change, round, findings, repo)`: verify_plan, then metrics_round with the plan's counts, returning
    the verifier batches and what to do next in one call.
  Each step stays a tool of its own for one-off use. The composite is deterministic and tested, costs the model
  nothing to write, and gives a client one permission prompt for a chain it already allows step by step. The
  skill's verify and land sections then call one tool instead of six. Measure first: before building, count from the
  ledger and transcripts how many tool calls per change are these chains and how many tokens their intermediate
  results take; build the composites whose chains cost most.
- **Compact results with drill-down handles (phase 4).** Each tool returns a one-line verdict and the failures inline;
  the rest is behind a handle (`proofmark_read(handle)`), with `verbose: true` for the full shape.
- **Reports from the ledger (phase 4).** The RAN, REVERT PROOF and TEST FIRST lines are filled from the ledger, and
  `verify_report` checks a report against it, so the lead stops rerunning proofs to check agents' claims.
- **`ci_wait` and CI-log triage (phase 4).** Waits on CI in one call (up to about nine minutes), then returns the first
  error block per failed job, whether the same job is red on main, and its flaky history: a few hundred tokens instead
  of 5k to 20k of log.
- **Structural CI-YAML diff (phase 3).** check-weakened aligns workflow jobs and steps with a YAML parser and compares
  commands by their tokens, keeping today's line rules as the fallback. Three suggestion-box entries came from the
  line-based check.
- **Incremental metrics index (phase 3).** A SQLite index of transcript offsets and calls keyed by message id;
  reports read only what's new (`--rebuild` for a full scan). Today a report reads 3.1 GB in 8.5 seconds, and growing.
- **`github_issues` as one GraphQL query (phase 4)** with a 60-second cache: about 1 to 2 seconds instead of 10.7.
- **Later:** `file_findings`, `release_bar` and `land_draft` (backlog issues with fingerprints, a bundle labelled by its
  worst item, PR text from the ledger), `proofmark edit` (exactly-once JSON edits that keep line endings) and
  post-mortem drafts mined from transcripts.
- **Not built:** a warm worktree pool (adding one takes 0.56 s, removing 0.23 s: nothing to win), coverage-based
  test-impact maps for 1.0 (large and unmeasured; `long_check.part_paths` plus the result cache first), and a UI
  measurement suite.

## Port correctness

These save nothing but must be in the architecture from the start: regex parity (the guard pattern is matched
anchored at the start, coverage takes the last match per line, group-count checks, case-insensitive classes); the
trust hash byte for byte (BOM removed, CRLF as LF) with tests that a file trusted by one build is trusted by the
other; the suggestion box's schema version stays 2 and the metrics log only gains fields until cutover; config
`show --json` compared byte for byte over about 30 fixtures; setup and the skill installer never touch tracked files.
The conformance suite starts with the tools field use has never exercised: test_first's refusals, the coverage
ratchet's cases and `metrics_next`'s stop rules.

## Phases

Each phase is one workflow run (build, then review and verify, then fix) and ends green on the conformance suite for
what it covers. The Python version stays the reference until phase 8.

0. **Spike (half a day).** Install rustup on the laptop and the container. Build a hello-world rmcp server with one
   tool, ship it as a test plugin with the launcher, and confirm Claude Code starts it on Windows (the extensionless
   path), Linux and macOS (CI runner). This settles the riskiest unverified assumption before any porting.
1. **Conformance suite.** Turn the Python tests that call `tools.*` directly into black-box tests that drive the MCP
   server over stdio and the CLI, selected by `PROOFMARK_IMPL=python|rust`. Green against Python first. This suite
   is the definition of done for the port.
2. **Core library.** Config (schema, validation with did-you-mean, derived values, env overrides, the trust store),
   the git runner and diff parser, process helpers (no console window, timeouts, kill tree), the regex wrapper, paths.
   Plus two pieces of architecture used from then on: the **job runner** and the **result cache and run ledger**
   (see "Efficiency in the architecture").
3. **Helper commands.** `config`, `weakened`, `review-package`, `metrics`, `suggest`. The skills switch from
   `scripts/…` to `proofmark <cmd>`. Conformance for the CLI green on both builds. `weakened` gets the structural
   CI-YAML diff, and `metrics` the incremental index (both below).
4. **MCP server.** All tools on rmcp, both endpoints, stdio, host/origin checks, bearer token, `/health`, with lean
   definitions, lazy mode and the generated `proofmark tool` CLI (see "Context cost" below), compact results with drill-down
   handles, and the new tools in "Efficiency in the architecture" (`proofmark test`, context pack, `review_plan`,
   `ci_wait`, report drafts from the ledger, the composite tools `verify_change`, `land_check` and `round_close`), and
   the scripting client. Full conformance green on both builds.
5. **Setup.** `init`, `connect`, `serve`, `status`, `trust`, `skills`, with the skills (in their split form) and
   templates embedded in the binary. Replaces bootstrap.py.
6. **Delegation and models.** The hardest OS code: detached runner processes, process identity, kill tree, the
   one-job-per-machine lock, agy output parsing. Plus **quota-aware fallback** and the optional **gateway adapter**
   (both below).
   The models table's `pr-verifier` role (added in Python in 0.4.0, used behind `experiments.cheap_fix`) carries over.
7. **Release pipeline.** cargo-dist (`release.yml`: Linux musl x64 and arm64, macOS universal, Windows x64), the
   `proofmark-plugin` publish job, the marketplace pin PR, smoke tests on every OS through the launcher (including
   `debian:11`, `alpine` and the Windows extensionless path), and a CI matrix for every push.
8. **Cutover: 1.0.** The plugin switches to the binary. The Python package stays installable for one release as a
   fallback, then is removed.

## Context cost: progressive disclosure (phases 4 and 5, and one step before the port)

Measured on 2026-12-05 (Python, mid-0.3.0): the `/mcp` tool definitions are about 6,500 tokens (18 tools, plus about
480 of server instructions), `/mcp/dev` about 7,600, loaded in every session where the server is connected. The
workflow skill is about 8,300 tokens, read before any proofmark task. Claude Code already defers MCP tool definitions
behind tool search; other clients may load them all every time. The idea, borrowed from openai/mcpfs ("an MCP server
as a directory"): show a small catalog up front and load detail when it's needed. Typed tools stay, because clients
use them for per-tool permissions and models call typed parameters more reliably.

1. **Lean definitions (phase 4).** Each tool's description becomes a one- or two-sentence summary plus its schema with
   short field descriptions; the long prose moves to the tool's `--help` and the docs. Target: about 2,000 tokens for
   `/mcp`. A test fails when the definitions grow past a budget (`tools/list` size checked in CI).
2. **Lazy mode (phase 4)**, for clients that don't defer tools: `PROOFMARK_MCP_TOOLS=lazy` (or `--tools lazy`)
   exposes four tools instead of the full set:
   - `proofmark_list`: the catalog, one line per tool;
   - `proofmark_help(tool)`: that tool's schema and help;
   - `proofmark_read(tool, args)`: runs a read-only tool;
   - `proofmark_run(tool, args)`: runs a tool that executes commands or writes (revert_proof, test_first,
     check_coverage, delegate_start, metrics writes), so a client can still auto-allow reads and ask before runs.
   Arguments are validated against the same schemas as the typed tools, with errors that name the field and show the
   expected form. `proofmark connect <client>` offers lazy mode for clients known not to defer tools.
3. **The CLI as the directory (phase 4).** Every MCP tool is also `proofmark tool <name>`, generated from the same
   parameter structs as the MCP schemas, so the two can't drift: `proofmark tool` lists them, `proofmark tool <name>
   --help` shows the schema and help, and it takes named options (`--base main`) or a JSON object as an argument or on
   stdin, and prints JSON (`--pretty` to indent). Agents with a shell can use every tool with nothing loaded up front,
   on every OS, and CI jobs and people get the same results. The skill says how.
   **Scripting the tools (phase 4)**, the rest of Code Mode's idea for chains no composite covers: a small typed
   client, a Python module and the JSON the CLI reads, with one function per tool and each tool's help as its
   docstring, generated from the same parameter structs. The skill tells agents with a shell to chain several tools
   in one script and print only the verdict and failures, never the intermediate results. No tool that runs
   arbitrary code inside the MCP server: coding agents already have a shell, and such a tool would be a second way
   around the trust gate and the client's permission prompts. Cloudflare's sandbox exists because its agents have
   no shell; proofmark's do.
4. **A short skill with sections loaded on demand (before the port, in Python, right after 0.3.0).** A core
   `SKILL.md` of about 1,500 to 2,000 tokens: what proofmark is for, sizing, the firm rules, the order of steps, and
   which file to read at each step. The detail moves into files the agent reads when it gets there: the self-check
   classes, review rounds, landing, delegation, models, measuring, handing off (lean-brief.md and review-round.md
   already work this way). A test keeps the core under its budget and checks every section it names exists. The Rust
   build embeds the same files (phase 5).

## Quota-aware fallback (phase 6)

Today the `models` tool checks Antigravity's five-hour and weekly quota and climbs a role's `escalate` ladder only
when the same class fails twice. It never notices that the first choice is about to run out.

- Every quota source answers one question: how much is left in each window, and when does it reset. Sources are
  plug-ins behind one trait: Antigravity (`agy usage`, as today), a gateway (below), and none (no data: pick as now).
- A role's choices become an ordered fallback list, not just a first pick. The tool takes the first choice with at
  least `models.min_quota_left` percent left in every window (default 20), and says why it skipped the ones before it
  ("opus: 8% of the five-hour window left, resets 14:30").
- When every choice is low it doesn't pick a stronger, costlier model on its own: it returns the cheapest choice that
  still has quota, or tells the agent to wait until the reset time, and says which.
- `ask_first` models are never reached by fallback; they're still only offered.
- The result names the quota source and its age, so a stale reading is visible. Readings are cached for a few minutes.

## Working with an LLM gateway (optional, phase 6)

Some users already run a gateway such as OmniRoute, LiteLLM or OpenRouter between their agents and the providers.
proofmark doesn't route traffic and never becomes a gateway; it can read from one so its choices and its cost numbers
are better. Off unless the user turns it on.

- **Machine settings only**, never `.proofmark.toml` (a cloned repo must not point your agents at an endpoint or see
  your key): `PROOFMARK_GATEWAY` (`omniroute` or `openai`), `PROOFMARK_GATEWAY_URL` (default
  `http://localhost:20128` for OmniRoute), `PROOFMARK_GATEWAY_KEY`. The docs say to create a key with read-only
  permissions (OmniRoute: `mcp:connect`, `read:quota`, `read:usage`, `read:health`) and nothing else.
- **What proofmark does with it:**
  - **Quota:** OmniRoute's `omniroute_check_quota` becomes a quota source for the fallback above, so a role whose
    subscription model is nearly out can fall back to a model the gateway serves (`gateway:<model or combo>` entries in
    the roles file; the list of names comes from the gateway's `/v1/models`).
  - **Cost:** `metrics report` shows the gateway's cost report (`omniroute_cost_report`) beside the transcript-based
    numbers for the same period, so costs from agents proofmark can't see (Codex, Gemini, Cursor) are counted.
    Exact cost per change needs the gateway to tag requests by change; until one does, per-change numbers stay
    transcript-based and the report says so.
  - **Health:** `proofmark status` shows whether the gateway answers and which providers it has benched.
  - **Delegation (later, if wanted):** a second delegate backend that runs an agent CLI configured for the gateway,
    gated by trust and `delegate.enabled` exactly like Antigravity.
- **How:** an adapter trait with OmniRoute first (its MCP server over streamable HTTP at `/api/mcp/stream`, as an
  MCP client) and a plain OpenAI-compatible adapter second (`/v1/models` only, no quota). This needs rmcp's `client`
  and streamable-HTTP client features (reqwest with rustls), built only into the gateway feature if binary size or
  TLS matters.
- **What the docs will say:** proofmark reads quota, cost and health from a gateway you run; it doesn't send prompts
  through it or store its key anywhere but your environment. Use a gateway with your own accounts and keys, within
  each provider's terms; proofmark doesn't support pooling subscriptions or rotating accounts to get around limits.
- **Tests:** a fake gateway (a small MCP server in the test suite) for quota, cost and health, including stale,
  missing and malformed answers; the fallback order with and without a gateway.

## Size

About 11,000 to 13,500 lines of Rust (against 7,160 of Python, sh and awk today) and 6,000 to 8,000 lines of tests.
Largest parts: the tools (2,100–2,500), config (1,600–1,900), delegation and process handling (1,800–2,250),
metrics (1,300–1,600), setup (1,000–1,300). With agents, phases 1 to 7 are roughly 6 to 8 workflow runs over a few
days.

## Risks

- **rmcp churn.** Pin it; one upgrade per proofmark minor release; the conformance suite catches behaviour changes.
- **Unverified platform behaviour:** Windows extensionless resolution (phase 0), whether Codex expands
  `${CLAUDE_PLUGIN_ROOT}` in a Claude-format `.mcp.json`, whether Cursor and Antigravity have a plugin format, and
  whether archive-sourced plugins keep execute bits. Each is tested before the docs claim it.
- **Unsigned Windows binaries.** Windows Smart App Control (on some clean installs) blocks unsigned code of unknown
  reputation. Azure Artifact Signing through cargo-dist fixes it for x64; cost and individual enrollment unverified.
- **TOML 1.1 vs 1.0.** The Rust reader accepts a little more than Python's tomllib; while both builds exist, a file
  Rust accepts could fail in Python. `config check` can flag 1.1-only syntax.
- **Regex dialect.** Patterns users wrote for Python mostly work unchanged; the wrapper and `config check` handle
  the rest.

## Decisions for the owner

1. **Plugin binaries in a separate public repo (`breisen/proofmark-plugin`)?** Recommended: it keeps binaries out of
   the source history, and tag-plus-sha pins never break.
2. **`bin/` or `exe/` for the binaries?** `bin/` puts `proofmark` on the agent's PATH in Claude Code, but claude.ai
   and Cowork won't install a plugin with a top-level `bin/`. `exe/` works everywhere and skills call
   `${CLAUDE_PLUGIN_ROOT}/exe/proofmark`. Recommended: `exe/`, unless claude.ai/Cowork don't matter to you.
3. **Windows code signing:** later, once there are users; it costs a monthly fee.
