# proofmark

Know when your coding agent's "done" is really done. proofmark sits beside
[Superpowers](https://github.com/obra/superpowers) and checks each change against git: the fix's test fails without
the fix, nothing was quietly weakened on the way, each subagent ran on the model its job needs, and you can see what
the change cost.

## At a glance

Superpowers runs the work; proofmark checks it at fixed points and measures what it cost. A change goes through
five points, and a hook picks each subagent's model along the way:

```mermaid
flowchart LR
  S["1 · Session start<br/>CI status, settings"] --> W["2 · The work<br/>Superpowers' tasks<br/>and reviews"]
  W --> V["3 · Before 'done'<br/>tests, revert proof,<br/>nothing weakened"]
  V --> M["4 · Before merge<br/>final review,<br/>slow suites"]
  M --> L["5 · Afterwards<br/>cost, escaped bugs,<br/>suggestion box"]
  L -. "you fix the causes" .-> S
```

| Part | What it is | When it acts |
|---|---|---|
| [Gates skill](skills/gates/SKILL.md) | Short instructions: which check to run at each point, and what blocks | Session start, before "done", before merge |
| [MCP tools](#mcp-tools) | The checks themselves, run against git in scratch worktrees | When the skill calls them |
| [Routing hook](#how-it-works) | A Claude Code hook on every subagent call | Each time a subagent starts |
| Lean agents | Superpowers' implementer and reviewers with short tool lists | Every task and review |
| [`.proofmark.toml`](#proofmarktoml) | The project's settings and test commands, which you trust once | Read by every tool |
| [Second opinion](#delegation-to-antigravity) (optional) | A review from Gemini through Antigravity, another model family | The final review |
| [Metrics](#measuring) | Cost per change and the bugs that got past review | When you look back over a run of work |
| [Suggestion box](#the-post-mortem-and-the-suggestion-box) | Agents' notes on what slowed them | After each task; you review it |

The checks run on your machine and their records stay there; only the optional second opinion and reading GitHub
reach outside. The details are under [How it works](#how-it-works).

## Why

Coding agents finish changes that look done and aren't. The new test passes whether or not the fix is there. A check
got quietly weakened on the way: a skipped test, a deleted assertion, `|| true` in CI. And nobody knows what a change
cost.

Superpowers gives an agent a good process: a plan, test first, a fresh subagent per task with a review after each,
verification before completion. It enforces that process with instructions. proofmark adds what instructions can't
enforce: checks against git and the project's own settings, run as tools, and the numbers to see whether it all pays.

### Quality: catching what agents miss

- **A "done" you can trust.** "Tests pass" means little if the new test would pass without the fix. proofmark takes
  the fix back out in a scratch worktree and runs the test: it has to fail there and pass with the fix, or the fix
  isn't proved. A feature's test has to have been committed, and failed, before the code. One `verify` call gives a
  one-line verdict, and your working tree is never touched.
- **No quiet shortcuts.** A skipped test, a deleted assertion, `|| true` in CI, a lowered coverage baseline or an
  edit to proofmark's own settings is flagged, and blocks until the agent says why it's safe.
- **Review depth follows risk.** A change to a path your project marks risky (`review.risks`) gets its review on the
  strong model and a deep pass, and every guard line a change deletes is listed with the commit that added it.
- **A second pair of eyes from another model family.** The final review can go to Gemini through Antigravity. On
  one security batch it found two real issues the Claude review had missed, with no overlap.

### Efficiency: less spent per change, and less waiting

- **The right model for each job.** A hook puts each subagent on the model its job needs, so nothing quietly
  inherits your most expensive one. Superpowers' implementers and reviewers run as lean agents: in one A/B, the lean
  implementer started with 5k tokens of context instead of 17k and cost about half.
- **Only the checks that matter, run at once.** Only the tests a change touches run. A slow suite (a browser suite,
  say) runs in parts, and a batch's fix proofs run side by side, each in its own worktree.
- **Fewer round trips.** The gates are one tool call, not a dozen improvised commands. A reviewer reads one prepared
  file instead of crawling the repository. A scheduled CI run that failed overnight is named at the start of a
  session, not found by you hours later.
- **Friction gets fixed, not repeated.** Agents note what got in their way in a local suggestion box. You review it
  after a run of work and fix the causes, so the next session doesn't stumble on the same thing.

### Measured, so you know it pays

Cheaper only counts if no more bugs get through. proofmark reports each change's cost (weighted by model price, from
your own Claude Code transcripts) and the bugs that got past review, before and after the day you adopted it, and
keeps it on your machine. Keep the steps that pay off and drop the ones that don't: see [Measuring](#measuring).

### With and without it

What happens in a Claude Code session with Superpowers alone, and with proofmark beside it:

| When | Superpowers alone | With proofmark |
|---|---|---|
| An agent says a fix is done | Superpowers asks it to watch the test fail first, and to run the tests before claiming success. Nothing checks that it did, or that the test fails without the fix. | The fix is taken back out in a scratch worktree: the test must fail there and pass with the fix, or the fix isn't proved. |
| A check got weaker on the way | A skipped test, a deleted assertion or `\|\| true` in CI is caught only if a reviewer spots it. | `check_weakened` lists each one, and it blocks until the agent gives a reason. |
| Choosing tests to run | The whole suite, or the agent's guess. | The tests the change touches, from the project's map; a slow suite in parts. |
| A subagent is started without a model | It inherits the session's model, usually the most expensive. | The hook fills in the stage's model and keeps reviews on the strong one; implementers and reviewers start lean. |
| A change touches a risky path | Reviewed like any other. | Reviewed on the strong model with a deep pass; deleted guard lines are listed with the commit that added them. |
| The final review | One model family. | Optionally a second opinion from Gemini, which misses different things. |
| A batch of fixes in one branch | Each fix proved by hand: worktree, revert, run, restore. | One `fix_commits` per fix, and all of them in parallel with `revert_proofs`. |
| The nightly CI failed | You find out when you look. | `ci_status` names it at the start of the next session. |
| What a change cost | Unknown. | Weighted cost per change, before and after adopting proofmark, beside the bugs that got past review. |
| Something keeps getting in the agent's way | Forgotten when the session ends. | Recorded in the suggestion box, for you to fix once. |

What it costs you: one committed settings file, which you trust once (again after each change to its commands); about
7k tokens of tool descriptions in each session that loads the server; and the gates' own run time, mostly the tests
they run.

### Compared with other tools

Most tools in this space are skills: instructions an agent is asked to follow. proofmark's gates are code that runs
against git and gives a result the agent can't talk its way past. It sits beside the others more than it replaces
them. Checked against each project's own repository or docs in December 2026:

| Tool | What it does well | What proofmark adds beside it |
|---|---|---|
| [Superpowers](https://github.com/obra/superpowers) | The process: plans, test first, a subagent per task with reviews, finishing a branch. It enforces by instruction; its only hook loads the skills. | Checks that the process happened: the test fails without the fix, nothing was weakened, each subagent ran on the right model. |
| [Compound Engineering](https://github.com/EveryInc/compound-engineering-plugin) | Review that picks reviewers from the diff and sizes its depth by risk, a cross-model second opinion (Gemini through Antigravity among others), many agent hosts, and a file of lessons learned. | The revert and test-first proofs and the weakened-test check as tools that run, and cost per change beside escaped bugs. Its review is broader than proofmark's. |
| [agent-skills](https://github.com/addyosmani/agent-skills) | Lifecycle skills, including one that tells the agent to watch the diff for a weakened bar (skipped tests, stripped assertions, lowered thresholds). | A checker that runs on every change and blocks until each hit has a reason, rather than relying on the agent to look. |
| [TDD Guard](https://github.com/nizos/tdd-guard) and its successor [Probity](https://github.com/nizos/probity) | Hooks that block a write that breaks test-first (or another rule) before it happens, in Claude Code, Codex and Copilot CLI. | Proof after the fact from git: the fix's test fails with the fix taken out. Use both: one stops bad steps, the other proves the result. |
| Claude Code's `/code-review` and Anthropic's [code-review and security plugins](https://github.com/anthropics/claude-plugins-official) | Multi-agent review on request, and security pattern checks on edits and commits. | Gates that prove tests bite, depth set by the project's own risk paths, and optionally a second model family. |
| AI pull-request review ([CodeRabbit](https://docs.coderabbit.ai), [Copilot code review](https://docs.github.com/en/copilot/concepts/agents/code-review)) | Hosted review on every pull request. | Local checks before the pull request exists, against git rather than a reading of the diff. |
| Mutation testing ([Stryker](https://github.com/stryker-mutator/stryker-js), [mutmut](https://github.com/boxed/mutmut), [PIT](https://github.com/hcoles/pitest)) | Many synthetic bugs across the codebase: how strong the whole suite is. | One targeted, cheap check per change: this test catches this fix. Mutation testing goes deeper; it is slower and isn't tied to a fix. |
| [ccusage](https://github.com/ccusage/ccusage) | Token and cost reports by day, week and session, for many agent CLIs. | Cost per change and per agent, set beside the bugs that got past review, so a saving that costs quality shows. |

Two parts had no counterpart we could find: model routing done by a hook (other plugins choose models in their
prompts, which an agent can skip), and the suggestion box where agents record what got in their way.

A project adopts it by committing one settings file, `.proofmark.toml`, at its repository root. proofmark is built
for Claude Code with Superpowers; its tools also work over MCP from other agents.

MIT licensed. The version is 0.x, so settings keys, tool names and environment variables may still change between
minor versions; [CHANGELOG.md](CHANGELOG.md) says when they do.

**Platforms.** CI runs the test suite on Linux and Windows (with Git for Windows' `sh`), on Python 3.11 and 3.13.

## Quick start

### 1. Install

You need:

- [Claude Code](https://claude.com/claude-code).
- [uv](https://docs.astral.sh/uv/getting-started/installation/). The plugin starts its MCP server with `uv run`. On
  first start, uv creates a `.venv` in the plugin's folder and installs the server's dependencies from PyPI.
- git.
- Python 3.11 or later and `sh`, for the scripts and the model-routing hook. On Windows, Git for Windows provides
  `sh`. On macOS and Linux, use `python3` wherever this README says `python`.

Then install both plugins:

```sh
claude plugin install superpowers@anthropic-plugin-directory
claude plugin marketplace add breisen/proofmark
claude plugin install proofmark@proofmark
```

Restart Claude Code. For other agents, see [Other agents](#other-agents). Gemini CLI and Antigravity install it
straight from GitHub, with uv on your PATH:

```sh
gemini extensions install https://github.com/breisen/proofmark
agy plugin install https://github.com/breisen/proofmark
```

They get the MCP tools and proofmark's skills (gates, post-mortem, app-test) from the extension or plugin; the hooks, routing, lean agents and metrics are Claude Code's (below).

### 2. Adopt it in a project

Writing and trusting the settings file uses two scripts, `bootstrap.py` and
`skills/gates/scripts/proofmark_config.py`. The installed plugin already has them: the `trust_command` that
`project_config` returns names the plugin's folder (Claude Code keeps plugins under `~/.claude/plugins/`). Run the
commands below from that folder, or from a clone of this repository:

```sh
cd <the plugin's folder, or your clone>
python bootstrap.py init --repo ~/code/my-project
```

`init` copies [templates/proofmark.toml](templates/proofmark.toml) to `~/code/my-project/.proofmark.toml`, and never
overwrites a file that is already there. Every key in it is commented out, shows its default and says in one line
what it does.

**Edit it.** Uncomment only what differs from the defaults. At least set the project's test commands and where its
firm rules are written:

```toml
[project]
description = "A library that turns CSV exports into monthly summary tables"

[tests]
run_one = "python -m pytest -q {files}"
run_all = "python -m pytest -q"

[rules]
file = "CONTRIBUTING.md"
```

When the tests aren't under `tests/`, set `[tests] dirs` too. More examples are under [Configuration](#configuration).

**Check it:**

```sh
python skills/gates/scripts/proofmark_config.py check --repo ~/code/my-project
python skills/gates/scripts/proofmark_config.py show --repo ~/code/my-project    # every value and where it came from
```

`check` exits 1 when the file has problems: an unknown key (with the nearest real key suggested), a wrong type, or a
regex that doesn't compile.

**Trust it.** The commands in the file (`run_one`, `run_all` and the others listed under
[Security model](#security-model)) don't run without asking until you trust the file:

```sh
python bootstrap.py trust --repo ~/code/my-project
```

It prints every command the file sets (and the settings trusting approves besides, such as `delegate.enabled`),
asks you to confirm, and records a hash of the file in `~/.config/proofmark/trusted.json`. Run it yourself rather
than asking an agent to: the point is that a person has read the commands. Any later edit to the file makes it
untrusted until you trust it again.

Without a terminal (from a phone, or a Remote Control session), ask the agent to trust it: its `trust_project` tool
shows you the same listing in your client's own dialog, and records the file only when you answer yes there. An
agent that only calls tools can start the question but can't answer it. An agent with a shell could still act as its
own MCP client and answer, as it could run the terminal command itself: the dialog makes your yes the normal path, it
doesn't lock the store. Nothing is cut off: a line over 240 characters comes in numbered parts, and a long listing in
numbered pages, each a question of its own; only a yes to every page records the file. When git's history holds a
version you trusted, what changed since the last such one comes first, and the whole listing still follows. A folder name with
control characters, or a listing of more than 10 pages, gets no dialog: you get the terminal command instead.

**Commit it**, so every worktree, clone and agent gets the same settings.

### 3. First use

Open Claude Code in the project and work as Superpowers has you work:

> Fix #42.

Superpowers drives the work. At the start, the `proofmark:gates` skill has the agent call `ci_status` and tell you
about any scheduled CI run failing on the default branch. At Superpowers' "verification before completion" and
"finishing a development branch" steps, it has the agent run proofmark's tools, usually one call to `verify`, and
report each result:

```text
PASS: tests pass; proof pass; weakened pass
REVERT PROOF: `python -m pytest -q tests/test_parse.py` red with parse.py reverted (exit 1), green restored (exit 0); main tree untouched
```

The plugin's MCP server has no default project, so agents pass `repo` on every tool call; the gates skill tells them
to.

## How it works

```mermaid
flowchart LR
  SP["Superpowers<br/>the process"] --> G["proofmark:gates<br/>when to check"]
  C[".proofmark.toml<br/>the project's settings"] --> T
  G --> T["MCP tools<br/>the checks"]
  H["Routing hook<br/>each subagent's model"] --> M
  T --> M["Metrics<br/>does it pay?"]
  M --> R["You review the numbers"]
  P["Post-mortem<br/>what got in the way"] --> R
```

- **Superpowers** does the process: brainstorming, plans, test-driven development, a subagent per task with a
  review after each, a final whole-branch review, verification before completion, finishing a branch.
- **The gates skill** ([skills/gates/SKILL.md](skills/gates/SKILL.md)) is short. It says which proofmark tools to
  run at Superpowers' two checkpoints and what blocks. It guides; the tools check.
- **The project's settings** are its committed `.proofmark.toml`: firm rules, test commands, the test map, self-check
  classes, review risks, and which optional features are on. Every value has a generic default, so a project with no
  file still works.
- **The MCP server** does the checks that need no judgment, so an agent calls a tool instead of improvising a
  command. One server serves many projects: each call reads the `.proofmark.toml` of the repository it names.
- **Model routing** (Claude Code): a hook on every Agent call picks the subagent's model from
  [hooks/routing.json](hooks/routing.json). It recognises Superpowers' implementer, task reviewer, re-reviewer and
  code reviewer by their descriptions and prompts, fills in the stage's model when the call names none (an omitted
  model inherits the session's, usually the most expensive), raises one below the stage's floor or below Opus for a
  review that names a path in the project's `review.risks` (in its prompt, or in a diff file the prompt names), and
  never lowers a model or picks Fable. It also runs those stages as lean agents: `proofmark:sp-implementer` (Bash,
  Read, Edit, Write, Grep, Glob) and `proofmark:sp-reviewer` (read-only) instead of general-purpose, which starts with
  every tool's definition (about 58k tokens of context in a Sanguity session, against about 5k). It never rewrites a
  call: one that needs another type or model is refused with the fields to resend, since Claude Code's auto mode
  refuses a call a hook changed after review. The gates skill tells the lead to pass the lean agents from the start,
  so a lead that does is never refused. Superpowers' prompt reaches them unchanged; a model it named is kept. They set
  their own effort, whatever the session's: medium for the implementers, high for the reviewer. Other
  agents are left alone. It logs each Agent call it reads with its stage and the agent it chose to
  `~/.claude/proofmark-routing.jsonl`. If it fails or is missing, the call goes ahead unchanged.
  `PROOFMARK_OFF=routing` turns it off; `PROOFMARK_OFF=lean_agents` keeps general-purpose but still routes models.
  The hook also picks the implementer: `proofmark:agy-implementer` (Antigravity) when
  [hooks/agy_ready.py](hooks/agy_ready.py) says it can take the task now (delegation on in a trusted
  `.proofmark.toml`, `PROOFMARK_AGY_SKIP_PERMISSIONS=1`, no other job running, a models cache under an hour old with
  Claude quota at 20% or more), else `proofmark:sp-implementer`; any doubt or error keeps it on Claude, and it logs
  the reason as `agy`. A call naming `proofmark:agy-implementer` is never refused for its type, and reviews never go
  to Antigravity. `PROOFMARK_OFF=agy_worker` keeps implementers on Claude.
  [agents/agy-implementer.md](agents/agy-implementer.md) (sp-implementer's tools plus `models`, `delegate_start`,
  `delegate_status` and `delegate_cancel`) starts a `kind="change"` job from its branch's HEAD on the implement role's
  Antigravity Claude model of its own tier, with a 30-minute timeout and an `Implemented-by: antigravity/<model>`
  trailer asked for on each commit; the brief tells agy to work only in the job's worktree. It waits with
  `watch_step` (35 minutes at most), and when the job is done and verified it brings the commits over with
  `git merge --ff-only`, removes the job's worktree and branch, and re-runs the job's focused tests in its own checkout
  for the report's test evidence. Before each job it checks
  `PROOFMARK_AGY_SKIP_PERMISSIONS=1` and `PROOFMARK_OFF` itself, since resumed fix rounds don't pass the hook. If the
  job can't start, fails, times out or fails verification, it cleans up and does the task itself as `sp-implementer`
  would; its report's first line says which happened. If its branch moved while the job ran (so the job can't
  fast-forward), it reports BLOCKED with both commits rather than building on it, and likewise when its checkout's
  `git status --porcelain` changed. In a session with delegation on, the gates skill has the lead call `models` once
  at the start, since the hook needs that fresh models cache.
  `PROOFMARK_REVIEW_FLOOR=sonnet` runs per-task reviews on Sonnet on your machine; risk paths still take Opus.
- **Bash guardrails** (Claude Code): a hook on every Bash call ([hooks/bash_guard.py](hooks/bash_guard.py)) enforces
  two deterministic gates without extra MCP tools:
  - *Push / PR gate*: in any repository with a `.proofmark.toml`, `git push` and `gh pr create` (or `gh pr new`)
    need a passing `verify` for each commit they send: each refspec's source commit, or `HEAD` when the push names
    none; for `gh pr`, its `--head` branch, else `HEAD`. A passing `verify` over a non-empty range writes a receipt
    to `~/.cache/proofmark/receipts/` (or `PROOFMARK_RECEIPTS_DIR`); the gate takes it when it names this repository
    and a base in the commit's history, and a later failing `verify` of that commit, of the same change on another
    base, or of a head with the same files withdraws it. When `HEAD` is sent, tracked files must have no uncommitted edits. Tag pushes, deletes and dry runs (`-n`, `--dry-run`) aren't
    gated, nor is a push of a branch the remote-tracking ref already has at that commit (a pull request is always
    checked: it asks for a merge). A refspec from a variable or a command substitution (`"$BR"`,
    `"$(git branch --show-current)"`) is checked as `HEAD`. When the gate can't be sure, it lets the call through: a
    glob refspec, a name that isn't a commit here, quoting it can't follow, or a git call that fails or takes over 2
    seconds. Where the receipt's base comes after the branch point, the commits up to it need to be on the remote
    already (for a pull request, on its base branch there), or to have a pass of their own. A base without the branch
    point in its history doesn't count: what the base branch gained since isn't in that range. To satisfy it, run
    `verify` last, on the final commit, with `base` the branch point (`kind` other is enough for the gate, though
    where `code.paths` is set, code no test covers still needs a test or a `test_command`); every new
    commit needs it again. The refusal says which commit and which base: where the commit leaves the branch its pull
    request goes into (`gh pr create`'s `--base`, else `git.pr_base`, else the default branch: the latest of every
    remote's `HEAD`, `main` and `master`). When `verify` can't
    pass, the agent reports
    it to you; only you can turn the gate off, with `PROOFMARK_OFF=push_gate` in Claude Code's environment (its
    settings' `env`): the hook reads Claude Code's environment, not the command's.
  - *Implementer git guardrails*: when `agent_type` is `proofmark:sp-implementer`, refuses branch-switching
    `git checkout <branch>`, `git switch`, `git worktree` other than `list`, branch-moving `git branch` flags/args,
    branch-moving `git reset`, `git update-ref` of a branch or `HEAD`, and `git symbolic-ref` writing `HEAD`, while
    allowing file restores (`git checkout [<rev>] -- <path>`, `git restore`) and read-only checks.
    `proofmark:agy-implementer` gets the same guard, plus the cleanup after its job: `git worktree remove [--force]
    <path>` of an `agy/` job's worktree (a folder named `agy~<name>`, never the one it runs in), `git worktree prune`,
    and `git branch -d agy/<name>` (never `-D`, so a branch with unmerged commits stays). `git merge --ff-only` is never refused.
    `PROOFMARK_OFF=git_guard` in Claude Code's environment turns it off.
  The hook parses the command without running it: a heredoc body (one with its closing line, inside `"$(...)"` too)
  isn't a command, redirections such as `2>&1` aren't arguments, and a `cd` in a subshell doesn't move later
  commands. If the hook fails or is missing, the call goes ahead unchanged.
- **Second opinions** from another model family: `models` picks a Gemini model when Antigravity's quota allows, and
  `delegate_start` with `kind="review"` runs it (see [Delegation to Antigravity](#delegation-to-antigravity)).
- **Metrics** read Claude Code's transcripts on your machine, delegated jobs' results and a log of escaped bugs, to
  show what changes cost and whether bugs get through.
- **The post-mortem** records what got in an agent's way in a local suggestion box. It runs only where a project's
  own AGENTS.md or CLAUDE.md asks for it, or when you ask.

Without the MCP server, the checks run through the scripts in `skills/gates/scripts/`, which read the same
`.proofmark.toml`:

```sh
sh <proofmark>/skills/gates/scripts/check-weakened origin/main HEAD
sh <proofmark>/skills/gates/scripts/review-package origin/main HEAD /tmp/review-main.md
python3 <proofmark>/skills/gates/scripts/proofmark_config.py get tests.run_one
```

### Testing the app as its users

The skill `proofmark:app-test` runs one agent, `app-user-tester`, on the project's running app. It is off until the
project sets `app_test.start`. It uses a throwaway instance started with `app_test.start` and filled with fictional
data by `app_test.seed`, never a shared or production install, and it never reads the source. As each persona in
`app_test.personas` it walks a real goal from the screens' words, tries awkward and hostile input, quotes every error,
and ends with ship, fix first or rethink. It is on trial: it is kept only if it finds gating problems the reviewers
missed.

## MCP tools

The server runs on the official MCP Python SDK (the `mcp` package, protocol 2026-07-28). Over stdio it serves one
endpoint's tools. Over HTTP, one process serves two endpoints: `/mcp` for project work and `/mcp/dev` for working on
proofmark itself.

### On /mcp

| Tool | What it does |
|---|---|
| `project_config` | The project's settings as the tools read them: every value and where it came from, any problems in the file, notes for a missing `rules.file` or `changelog.file` and for a machine setting the project needs but this machine lacks (`PROOFMARK_AGY_SKIP_PERMISSIONS` with delegation on, `PROOFMARK_TEST_PYTHON` when the tests' `python3` would be the server's own), and the trust state (`trusted`; when false, `untrusted_commands`, `untrusted_settings` and the `trust_command` to run). |
| `review_package` | Writes the review file for `base..head` and returns risk lines (`review.risks`) and deleted guard lines (`review.guard_pattern`), which the file also lists before its diff. Past 800 lines it says to read the file in parts. `out` must be a `.md` file under the system temp folder, outside the repository, and new or an earlier `review-*.md`. |
| `check_weakened` | What can turn a check green without fixing anything: deleted tests, assertions a test file lost, new skips (`continue-on-error` and `if: false` anywhere), `|| true` and removed command lines in CI files, Python AST shortcuts in the changed `.py` files (tautological assertions, a `return` before a test's assertions, a test mocking a name a modified module defines, broad swallowed `except`s in source paths; a file the checker's Python can't parse, such as newer syntax or a fixture, is listed as a notice that isn't a hit), a loosened coverage ratchet (the baseline lowered, deleted or moved, the tolerance raised, the command or pattern changed), and any change to `.proofmark.toml` that a check could notice (the owner merges those, or approves exactly one with `approve_settings`; a change to only `project.description` or the `github` label and backlog-milestone names is a notice). A hit with `weakened: <reason>` beside it is excused, except a settings-file change, which only the owner's approval excuses. For a Python hit the reason may instead be in the comment block just above it. A removed CI line has no place for one: the run line that replaces it says `weakened: replaces "<part of the removed line>": <reason>`. A deleted test file has none either: a commit in the range names the test that replaces it, in a trailer (the message's last paragraph), `Test-removed: <deleted path> -> <successor path>: <reason>`. That excuses the deletion and the file's own assertions, nothing else, when the successor is a test file at head with an assertion in it; a path with spaces or characters beyond ASCII letters, digits and `. _ / + @ -` excuses nothing. Assertions are compared file by file: only the same assertion, added to another test file in the same language that the runner collects (or a collected test names), makes up for one a file lost. One that is commented out, or put in a string in Python or Rust, is a lost one; in other languages only whole-line comments are known. What replaces the assertions a kept file lost (a port to another language, or five folded into one loop) is named by the same trailer with that file's path first; there the successor must have gained an assertion in the range, and may be the file itself. Assertions dropped with nothing in their place can't be excused. When A was replaced by B in one pull request and B by C in a later one, a check over both needs an `A -> C` trailer in the last. A test file renamed in the same range as a trailer may need its own trailer. `removed_tests` lists the trailers' claims. The whole report is read, however long the range; every unexcused hit is listed, the excused ones past 50 are counted, and `output` shows the report's last 4,000 characters. |
| `select_tests` | Which test files a diff touches, from `tests.map`, `tests.rules` and `tests.line_rules`, plus every test file that names a changed file by its path or file name (`tests.mentions`), with the `tests.run_one` commands to run them: `command` runs them all in one call, `commands` one per file (the form for a runner that takes one file, such as `python {files}`). A test that gives only a file name several files share (`lib.rs`, `index.js`) is run, but the changed file stays in `unmapped` unless something else covers it. A test that a `Test-removed` trailer names as a successor is run too (`successors`), and covers no changed file. It always says `trusted`; while the file is untrusted, `command` is empty and a `trust` note says why. A head not built on the base is refused. |
| `verify` | The gates at "verification before completion" in one call, without touching the working tree: `select_tests` and a run of each of its `commands` (in a temporary worktree at head, `tests.parallel` at a time; one that fails while others run beside it is run again alone, from the commit's own files, and `steps.tests.rerun_alone` lists those that then passed), the proof for `kind` (`fix`: `revert_proof`; `feature`: `test_first`; `other`: none) and `check_weakened`. Returns `pass`, `fail` or `incomplete` with a one-line summary and each step's failures. `test_command` overrides the selected commands. `fix_commits` (one fix's commits) goes to `revert_proof`; without it, a `fix` range that interleaves tasks (a tests-only commit after a code commit) leaves the proof `incomplete`, as do fix commits with a tests-only commit between them. A pass on one fix of such a range says which other fixes need their own proof. Where the project sets `code.paths`, a changed or added code file no test maps to (and `long_check.paths` doesn't cover) leaves the tests `incomplete`, listed in `steps.tests.untested`: map a test to it, or pass `test_command`. With a `test_command`, the summary names the successors that `Test-removed` trailers claim, which that command must run. While the settings file, its `[code]` or `[tests]` table, `code.paths` or `tests.build_failure_pattern` can't be read, or either table has an unknown key, the verdict is `incomplete`. A head not built on the base is refused. The proof runs the tests the change touched first, one after another, up to the first that fails without the change, then those same ones at head. `verify`, `revert_proof`, `revert_proofs` and `test_first` send progress every 15 seconds to a client that asks for it, and stop their commands when it gives the call up (all but a process that has cut itself loose from the test that started it); over HTTP neither happens, since the server answers with one JSON reply. After a rebase that changed nothing, the runs aren't repeated: when an earlier pass covered the same change (the base's files, and each commit's files, message and place, all the same) with the same commands, timeout, `PATH`, test Python and proofmark version, and its tests ran in the last 24 hours and passed without a second try, `verify` takes its tests and proof, checks the rest again, names the commit they ran at (`reused_from`) and writes a receipt. Ask again for the same commit to run them anyway. What it can't see is what a test reads from elsewhere: the commit id, the date, history before the base, another environment variable, an upgraded package, a service. |
| `revert_proof` | In a temporary worktree, reverts a fix's non-test files and runs the test command you give: it must fail, then pass with the fix restored. A run whose output matches `tests.build_failure_pattern` didn't build, so it doesn't count as failing. While the settings file or its `[tests]` table can't be read, or that table has an unknown key, nothing is proved. `fix_commits` names the commits of one fix when a branch interleaves several tasks' tests and fixes: only their non-test changes are reverted, on top of head, so each test stays as it is at head. Fix commits with a tests-only commit between them look like separate fixes and are refused. With `PROOFMARK_TEST_PYTHON` set, `python`/`python3` in the test commands every tool builds or runs is that interpreter. |
| `revert_proofs` | Several `revert_proof` runs at once, each in its own temporary worktree, `parallel` at a time (default `long_check.parallel`, or `PROOFMARK_LONG_CHECK_PARALLEL`). For a batch whose tests are slow. A malformed proof refuses the call; an error while running one is reported in its result. Each line in `lines` names its test command. |
| `test_first` | With `base` the feature's branch point, finds the first commit in `base..head` that changes code (merges skipped), checks that the commit before it changed only tests, and runs the test command there (it must fail, and not because the build did: `tests.build_failure_pattern`) and at head (it must pass), in a temporary worktree. A test file that lost lines after the code fails the proof, and one that isn't in the tests-only commit proves nothing: it could only be red there for being missing. The same goes for a test the command picks by name (`::name`, `-k name`, `module.Class.test`) that no test file held yet. |
| `check_coverage` | The coverage ratchet. Runs `coverage.command`, reads the total, and fails when it falls more than `coverage.tolerance` below the baseline. With `update=True` it raises the baseline in `coverage.baseline_file`, never lowers it. Off while `coverage.command` is empty; refused while the file is untrusted. |
| `self_check` | One line per class in `selfcheck.classes`, with N/A filled in where the diff can't touch a class. FAIL and TEST follow code changes (`code.paths`), DOC follows `docs.paths`, A11Y and DESIGN follow `ui.paths`; `selfcheck.paths` and `selfcheck.lines` replace a class's generic pattern. |
| `trust_project` | Asks you, in your client's own dialog (an MCP elicitation), to trust the project's `.proofmark.toml`: it lists every command and approved setting with the file's hash, and records that hash only when you say yes. A file that changed while the dialog was open is shown again. A client that can't show the dialog gets the `trust_command` for your terminal, and nothing is recorded. |
| `approve_settings` | Asks you, in your client's own dialog, to approve the change to `.proofmark.toml` in `base..head`, showing each value that changes, old and new. Your yes lets `verify`, and so the push gate, pass with exactly those contents at the base and at the head; any later edit, or a base with another file, needs a new one. It doesn't trust the file's commands. A client that can't show the dialog gets the `approve_command` for your terminal. |
| `metrics_escaped` | Logs a bug that got past review. |
| `metrics_report` | Per agent and period, or `by="change"` for what each branch or pull request cost, with a weighted cost column. |
| `delegate_start`, `delegate_status`, `delegate_cancel` | Hand a review (a second opinion) or a self-contained change to the Antigravity CLI (`agy`), check on it, stop it. Off unless the project sets `delegate.enabled` and the file is trusted. See [Delegation to Antigravity](#delegation-to-antigravity). |
| `models` | The model and effort for each role, and the `agent_options` to pass into the agent call. `size`, `risk` and `escalate` shift the pick for the job at hand. When delegation is on, it also checks which Antigravity models are available and their quota, skipping a usage group under 20% left; agy is asked again after ten minutes, or once a delegated job has started since the last check (`refresh` asks now), and never while a delegated job runs. |
| `ci_status` | Each scheduled workflow's last finished run on the default branch, and which failed, with the `gh` command that prints a failed run's log. For the start of a session; a project with no GitHub remote gets a line saying so. It reads GitHub through `gh` and changes nothing. |
| `github_issues` | For a pull request or branch (read from `git.pr_base`, else the default branch, unless `base` is given): which issues it will close, and with `github.milestones` what is left on its milestone. After the merge, the `gh` commands that close the rest. Without a GitHub remote (or `project.github_repo`) it says so. It reads GitHub through `gh` and changes nothing. |

### On /mcp/dev

All of /mcp, plus `fixture_repo` (a throwaway repository in four scenarios), `run_script` (the plugin's scripts raw),
`plugin_check` (this repository's own checks), `metrics_log` (the raw log) and `server_info` (the server and the
configuration it sees). These are for working on proofmark; see [CONTRIBUTING.md](CONTRIBUTING.md).

### How the tools behave

- Every repository tool takes `repo`, the checkout or worktree to work in. Without it, a tool uses `PROOFMARK_REPO`,
  and refuses when neither is set. An empty `repo` is refused, never taken for `PROOFMARK_REPO`.
- Every call reads that repository's `.proofmark.toml`, cached until the file changes. Without a file the defaults
  apply and the result says so under `config`. Problems in the file come back under `config_problems`, and the tool
  still runs.
- A wrong input comes back as a tool error with the reason, never a traceback. A git ref starting with `-` is refused
  before git sees it, since git would read it as an option.
- Each tool's description says what it does, when to use it, and what it refuses or writes; each parameter's meaning is in the tool's input schema. A test holds the listing and the server's instructions under a size budget (`LISTING_BUDGET` in tests/test_mcp_server.py), since every session that loads the server pays for them.
- `GET /health` answers when the HTTP server is up.

### Delegation to Antigravity

Delegation is optional and off by default. It needs `[delegate] enabled = true` in the project's file and the file
trusted. Until then `delegate_start` refuses and says why.

`delegate_start` gives a brief to the Antigravity CLI (`agy -p`) and returns a
job id straight away. It makes a branch and a worktree for the job in `<checkout>-delegate/` beside the checkout,
puts the skills and an MCP config there, and runs agy in that worktree for up to `delegate.timeout_minutes` (60 by
default). A job makes a change (`kind="change"`) or reviews one (`kind="review"`, which must change nothing; a review brief
without a TASK or OUTPUT line gets the standard one).
`read_paths` adds files agy may read, such as the review package; they must be inside the repository, its worktrees,
the jobs folder or the system temp folder.

`delegate_start` also returns `watch`, a command to run in the background that ends when the job does, so you
hear about a finished job without polling. A model whose usage group the last check found under 20% is refused
before anything starts. `delegate_status` reports how a job is going. When it ends, it gives agy's reply, the commits, the diff stat and a
`verification` of the reply's report against git. Passing verification means the report is honest, not that the work
is good: review it like any agent's work. `delegate_cancel` stops a job and keeps its branch. One job runs at a time
on a machine, because two agy processes at once can lose its sign-in.

Claude models through Antigravity run on Google's quota, not the Anthropic plan. With delegation on, `models` answers
`prefer: "antigravity"` for `implement` and `fix` whenever its Antigravity pick is a Claude model with quota and the
job isn't escalated, so one
self-contained brief at a time goes there; other slices, and briefs that need the session's context, take the Claude
pick.

agy is not sandboxed: see [Delegation's permissions](#delegations-permissions).

## Configuration

There are two kinds of setting, kept apart:

- **Project values** live in the project's `.proofmark.toml`, committed at its repository root.
- **Machine values** live in `PROOFMARK_*` environment variables, never in a committed file. Where both exist, the
  variable wins.

### .proofmark.toml

[templates/proofmark.toml](templates/proofmark.toml) lists every key with its default and a line on what it does;
`bootstrap.py init` copies it into a project. The single source for keys, defaults and types is
[proofmark_config.py](skills/gates/scripts/proofmark_config.py). An unknown key or a wrong type is reported as a
problem, never ignored.

| Table | What it holds | Turns a feature on |
|---|---|---|
| `shared_files` (top-level key) | Large files many changes touch; a structural edit to one lands first, alone. | |
| `[project]` | `name`, `description`, `github_repo`, `default_branch`. Empty values are worked out from git. | |
| `[docs]` | Where the code map is, what counts as docs, a code-graph folder. | `code_graph_dir` |
| `[rules]` | The firm-rules file, extra rules inline, and whether test data must be fictional. | |
| `[code]` | Source paths for the self-check scans and check-weakened, and what a broad catch looks like. Once `paths` is set, `verify` is `incomplete` for changed code there that no test, `long_check.paths` or `test_command` covers. An entry is a folder (`src/`), a file, `.` for the whole repository (tests and docs aside), or a glob that matches the files themselves (`crates/*/src/**`, or `*.rs` in any folder). | |
| `[tests]` | Test folders, which files are tests, `run_one` / `run_all`, the source-to-test `map`, `rules` and `line_rules`, `mentions` (tests that name a changed file), check-weakened's assertion and skip patterns, what a failed build prints (`build_failure_pattern`), and how many test files `verify` runs at once (`parallel`). | |
| `[long_check]` | A slow suite: its command (with `{part}` when it runs in parts), how to list parts, how many run at once, which paths need it. | `command` |
| `[coverage]` | The coverage command, the pattern that reads its total, the baseline file (`.proofmark-coverage.json`) and the tolerance (0.1 points). | `command` |
| `[ui]` | Which paths are the user interface, the widths a page must work at, an accessibility command. | `paths` |
| `[selfcheck]` | The classes the project uses, per-class patterns that replace the generic ones, and per-class notes on what each class means in this project. | |
| `[review]` | Actors, risk paths, the removed-guard pattern, classes that go to the security-review model, closing-check areas, round limits. | |
| `[changelog]` | The changelog file and heading. `file = ""` means none. | `file` (on by default) |
| `[git]` | `merge_method` and `open_prs` (ask, auto). | |
| `[github]` | Milestones as release bars, labels, a tracking issue. | `milestones`, `tracking_issue` |
| `[ci]` | Where CI configuration lives, and what a command line in it looks like. | |
| `[schema]` | Numbered schema steps, and the doc that describes the schema. | `numbered_steps` |
| `[metrics]` | The adoption date reports split at, transcript folders, the peak threshold, `[metrics.targets]`. | |
| `[models]` | A project role table instead of the bundled one, and the models only offered (`ask_first`). | |
| `[delegate]` | Antigravity delegation and its timeout. | `enabled` (with the file trusted) |
| `[design]` | The design guide, audience, personas, a token test. Used only when `ui.paths` is set. | |
| `[app_test]` | How to start and seed a throwaway instance, its accounts and personas. | `start` |
| `[deploy]` | Redeploying a shared dev install after a merge. | `dev_after_merge` |
| `[handoff]` | Where handoff notes go. | |

Write regexes as TOML literal strings (`'...'`), so a backslash is just a backslash. check-weakened runs
`tests.assert_pattern`, `tests.skip_patterns` and `ci.command_pattern` with `grep -E` and `awk`, so keep those to
POSIX extended regexes; `check` says when one isn't.

### Examples

A web app with its code in `app/`, fast unit tests in `tests/unit/` and a slow browser suite that runs in parts:

```toml
shared_files = ["app/routes.py", "app/static/style.css"]

[project]
description = "A web app where members of a reading club track the books they lend each other"

[rules]
file = "CONTRIBUTING.md"
extra = [
  "Every route that changes data checks that the signed-in member owns the record.",
  "No page loads scripts or fonts from another site.",
]

[code]
paths = ["app/"]

[tests]
dirs = ["tests/"]
files = '^tests/unit/test_[^/]*\.py$'
run_one = "python -m pytest -q {files}"
run_all = "python -m pytest -q tests/unit"

[[tests.map]]
source = '^app/(.*/)?(?P<name>\w+)\.py$'
tests = "tests/unit/test_{name}*.py"

[[tests.rules]]
paths = '^app/(auth|permissions)\.py$'
tests = ["tests/unit/test_access.py"]
why = "every access rule is checked in one place"

[long_check]
command = "python tests/browser/run.py --part {part}"
list_parts = "python tests/browser/run.py --list"
parallel = 4
paths = '^app/(templates|static|routes)'

[coverage]
command = "python -m pytest -q --cov=app --cov-report=term tests/unit"

[ui]
paths = '^app/(templates|static)/'
viewports = [375, 1280]

[review]
actors = ["anonymous visitor", "member", "club admin", "whoever controls an uploaded file"]

[[review.areas]]
name = "accounts"
paths = '^app/(auth|members)'

[[review.areas]]
name = "books"
paths = '^app/books'
```

With this file, `select_tests` maps `app/books.py` to `tests/unit/test_books*.py` and notes that a change under
`app/templates/` needs the browser suite, and the self-check adds the accessibility and design classes.

A TypeScript project with vitest and its tests in `test/`:

```toml
[tests]
dirs = ["test/"]
files = '^test/.*\.test\.[jt]s$'
run_one = "npx vitest run {files}"
run_all = "npx vitest run"
assert_pattern = '(expect\(|assert)'
skip_patterns = ['\.skip\(', '(^|[^a-z])xit\(', '\.todo\(']

[[tests.map]]
source = '^src/(.*/)?(?P<name>\w+)\.[jt]s$'
tests = "test/**/{name}.test.[jt]s"

[code]
broad_catch_pattern = 'catch *\([^)]*\) *\{ *\}|catch *\{'

[review]
guard_pattern = '^\s*(throw\b|if \(!|assert|return .*(40[134]))'
```

### Environment variables

All are optional. Set the skill's variables (`PROOFMARK_DEV_DEPLOY`, `PROOFMARK_DEV_URL`) where your agent runs, for
example under `"env"` in `~/.claude/settings.json`. A server your agent starts over stdio gets the agent's
environment. The shared HTTP server reads its variables from the shell that ran `python bootstrap.py start`; restart
it after changing one.

| Variable | What it is | Default |
|---|---|---|
| `PROOFMARK_REPO` | The project checkout the tools use when a call names no `repo`. | none |
| `PROOFMARK_ROUTING_LOG` | Where the model-routing hook logs each Agent call: stage, model in and out, action. | `~/.claude/proofmark-routing.jsonl` |
| `PROOFMARK_REVIEW_FLOOR` | The model for Superpowers' per-task reviews on this machine (`haiku`, `sonnet` or `opus`): their default and floor. A review that names a path in `review.risks` still runs on Opus, and the final review is unchanged. | `opus` (routing.json) |
| `PROOFMARK_OFF` | A comma list of behaviours to turn off: `routing` turns the model-routing hook off (it still logs what it would have picked); `lean_agents` keeps Superpowers' stages on general-purpose (and so off Antigravity); `agy_worker` keeps Superpowers' implementers on Claude (the routing hook never picks `proofmark:agy-implementer`); `push_gate` turns off the Bash push/PR verify-receipt gate; `git_guard` turns off the implementers' Bash git guardrails. | empty |
| `PROOFMARK_RECEIPTS_DIR` | Where `verify` writes passing verification receipts and the Bash push/PR gate reads them (never inside the repository). | `~/.cache/proofmark/receipts` |
| `PROOFMARK_TRUST_FILE` | The trust store: hashes of the `.proofmark.toml` files you have trusted. | `~/.config/proofmark/trusted.json` on every platform |
| `PROOFMARK_MCP_PORT`, `PROOFMARK_MCP_HOST` | Where the HTTP server listens. Any host but loopback needs `PROOFMARK_MCP_TOKEN`. | `8766`, `127.0.0.1` |
| `PROOFMARK_MCP_TOKEN` | When set, every HTTP request needs `Authorization: Bearer <token>`. Required off loopback. | unset |
| `PROOFMARK_MCP_ALLOWED_HOSTS` | A comma list added to the Host and Origin checks. `name` or `name:port` allows that Host and its http and https origins; `scheme://name` allows that origin only. | none |
| `PROOFMARK_AGY_SKIP_PERMISSIONS` | Exactly `1` runs agy with `--dangerously-skip-permissions`. Anything else leaves agy's own prompts on. | unset |
| `PROOFMARK_DEV_DEPLOY` | The command that redeploys a shared dev install. Wins over `deploy.dev_command`, and runs without asking even when the file is untrusted, since you set it. | `deploy.dev_command` |
| `PROOFMARK_DEV_URL` | Where that dev install answers. | `deploy.dev_url` |
| `PROOFMARK_METRICS_LOG` | The log of escaped bugs (and review rounds logged before 0.7.0), shared by every project. | `~/.claude/proofmark-metrics.jsonl` |
| `PROOFMARK_TRANSCRIPTS` | Globs of the Claude Code project folders metrics reads, separated by `:` (`;` on Windows). | Claude Code's folders for the repository and its worktrees |
| `PROOFMARK_SUGGESTIONS_DB` | The suggestion box's SQLite database. | `~/.claude/proofmark-suggestions.db` |
| `PROOFMARK_PYTHON` | The Python 3.11+ that `check-weakened` uses to read `.proofmark.toml` and run its stdlib Python AST checks (`python -I`). | `python3`, else `python` |
| `PROOFMARK_TEST_PYTHON` | The Python this machine's tests run with (one that has their packages, such as Playwright). `select_tests`' commands and the commands `revert_proof`, `test_first`, `verify` and `check_coverage` run use it for `python`/`python3`, with its folder first on `PATH`. A path that isn't a file, or that the shell would need quoted, is refused. | unset: the `python3` on `PATH` |
| `PROOFMARK_TESTS_PARALLEL` | How many test files `verify` runs at once on this machine. Wins over `tests.parallel` without a re-trust; a value that isn't a whole number of 1 or more is ignored. | `tests.parallel` |
| `PROOFMARK_LONG_CHECK_PARALLEL` | How many long-check parts this machine runs at once. Wins over `long_check.parallel` without a re-trust; a value that isn't a whole number of 1 or more is ignored. | `long_check.parallel` |
| `PROOFMARK_SECOND_OPINION_MODEL` | The agy model id `models` tries first for the `second-opinion` role, picked even when `agy models` doesn't list it, while its group has quota. | the role's list |
| `PROOFMARK_AGY_CLI` | The Antigravity CLI. | `agy` on PATH, else `~/.local/bin/agy` |
| `PROOFMARK_CLAUDE_MODELS` | The Claude Code models `models` may pick or offer, e.g. `opus,sonnet,haiku`. | `fable,opus,sonnet,haiku` |
| `PROOFMARK_CLAUDE_SHORT` | Set while Claude usage is short: `models` prefers Antigravity for `implement` and `fix` even when its pick is a Gemini model. Without it, they prefer Antigravity only for its Claude models. | unset |
| `PROOFMARK_GH_CLI` | The GitHub CLI. | `gh` on PATH |
| `PROOFMARK_DELEGATE_DIR` | Delegated jobs' state and logs, and the models cache. | `~/.cache/proofmark/delegate` |
| `PROOFMARK_DELEGATE_WORKTREES` | Where delegated jobs' worktrees go. | `<checkout>-delegate/` beside the checkout |
| `PROOFMARK_CLAUDE_CLI` | The Claude Code CLI `plugin_check` validates with (for contributors). | `claude` on PATH, else the desktop app's bundled copy |

## Security model

proofmark's tools run commands on your machine, as you. This section says which ones, what decides it, and what is
written where. To report a vulnerability, see [SECURITY.md](SECURITY.md).

### Trusting a project's settings

A `.proofmark.toml` comes from whoever wrote the repository, so the commands it sets are untrusted until you approve
them. The command keys are `tests.run_one`, `tests.run_all`, `long_check.command`, `long_check.list_parts`,
`coverage.command`, `app_test.start`, `app_test.seed`, `deploy.dev_command`, `ui.a11y_check` and
`design.token_test`.

- `python bootstrap.py trust --repo <checkout>` prints every command the file sets, and the settings trusting
  approves besides (`delegate.enabled`, `handoff.dir`, `models.file`, `coverage.baseline_file`), and asks before
  recording it.
  `project_config` gives the same step as `trust_command`, which runs `proofmark_config.py trust` from wherever the
  plugin is installed. Without a terminal it refuses unless given `--yes`. It is for you to run, not an agent.
- The `trust_project` tool is the same step for a person without a terminal: the agent calls it, and your client
  shows you the listing and asks. The answer comes from the client's dialog, never from the tool's arguments, and only
  the hash shown is recorded, after a yes to every page of the listing. When the file changes
  while you read, the answers you gave don't count: it is shown again from the first page, or the call ends with
  nothing recorded. It is as honest as your client: a client that answered dialogs by itself would answer this one
  too.
- The store, `~/.config/proofmark/trusted.json` (or `PROOFMARK_TRUST_FILE`), holds the SHA-256 of each approved
  file's content, with the path and time it was approved. Trust follows content: every clone and worktree of the same
  file is trusted, and any edit, pull or rebase that changes it makes it untrusted. A missing or unreadable store
  trusts nothing. A repository with no `.proofmark.toml` is trusted, since its defaults are proofmark's own.
- Approving a change is a separate question. `check_weakened` fails on a change to the file, since it sets what the
  checks look for. `approve_settings` (or `proofmark_config.py approve --base <commit>` in your terminal, which has
  no `--yes`) shows you every value that changes and records your yes in `approved-settings.json` beside the trust
  store, for this repository and the SHA-256 of the file at both commits. A commit message, a comment or an argument
  saying you agreed counts for nothing. A deleted file, a symlink, a second name that differs only in case, a file
  that isn't valid TOML, and a checkout whose file isn't the head's still fail. A check compares only the base
  and head it is given, so the push gate asks for a pass over every commit since the branch point. The Bash hook
  refuses the terminal command to an agent, but like trust this is no lock: an agent with a shell runs
  as you and could write the store.
- While a file is untrusted, `select_tests` lists tests but gives no command, `check_coverage` refuses, and
  delegation and the Antigravity half of `models` are off. Its words (the description, `rules.extra` and
  `selfcheck.notes`) reach `self_check` only quoted as data. The gates skill tells the agent to show you each
  command and run it only with your OK. `show` and `check` print the trust state.

The skill's rules are instructions to an agent, not enforcement. The tools withhold what they can; an agent with a
shell can still run anything you let it run.

### What runs commands

| Tool or step | What it runs |
|---|---|
| `revert_proof`, `revert_proofs`, `test_first` | The `test_command` the caller passes, with `sh -c`, in a temporary worktree (with `PROOFMARK_TEST_PYTHON` set, its `python`/`python3` is that interpreter). On POSIX each run has its own process group, stopped when the run ends or times out, so a background child doesn't outlive it (one that leaves the group, with `setsid`, isn't tracked). Any caller of the server can run any command this way. |
| `check_coverage` | `coverage.command`, in the checkout, only when the file is trusted. |
| `delegate_start` | `agy` in a new worktree, only when delegation is on. |
| `models` | `agy`, to list models and quota, only when delegation is on. |
| `github_issues`, `ci_status`, `metrics_report` with `github` | `gh`, read-only. |
| `check_weakened`, `review_package` | The plugin's own shell scripts, which run `git`, `grep`, `awk` and isolated stdlib Python (`python -I`, including `check_weakened_ast.py` for the AST checks, which parses the changed `.py` files and never imports or runs repository code). |
| `verify` | The selected tests' commands (from a trusted file, or the `test_command` the caller passes), with `sh -c`, in a temporary worktree; then `revert_proof` or `test_first`. On `pass` over a non-empty range, writes a local receipt under `~/.cache/proofmark/receipts/`; on `fail`, removes that commit's receipt, and those for the same change on another base or a head with the same files. |
| The gates skill | Your agent runs the project's test, long-check, app-test and deploy commands; from an untrusted file, only with your OK. |
| The model-routing hook | `python3` (or `python`) on `hooks/route_agent.py`, before every Agent call in Claude Code. It can refuse a Superpowers call, naming the fields to resend, and never changes one. It runs none of the project's commands. To read the project's `.proofmark.toml` (only to raise a review's model, so an untrusted file can't lower one) it runs `git` in the session's folder, and it reads a diff file a review's prompt names. For an implementer it also reads the same file's `delegate.enabled` and its trust, and the delegate folder's lock and `models-cache.json` (file times and contents, never a process), to choose between `proofmark:agy-implementer` and `proofmark:sp-implementer`; any doubt picks the Claude one. The risk check needs Python 3.11 and is skipped on older ones. |
| The Bash guard hook | `python3` (or `python`) on `hooks/bash_guard.py`, before every Bash call in Claude Code. It runs none of the project's commands: it parses the command string and, for `git push` / `gh pr create` / `gh pr new` in repos with `.proofmark.toml`, runs read-only `git` (`--no-optional-locks`: `rev-parse`, `show-ref`, `merge-base`, `for-each-ref`, `rev-list`, `status --porcelain`; 2 seconds each) to find the commits sent and check their `verify` receipts, and reads `git.pr_base` from the project's `.proofmark.toml` (a branch name, trusted or not; loading the file runs read-only `git` for the remote and default branch, 30 seconds each) to know the branch point; for `proofmark:sp-implementer` and `proofmark:agy-implementer`, it blocks branch-switching and worktree commands (the latter may remove its job's worktree and merged `agy/` branch). When it can't be sure (a git call that errors or times out, an argument it can't resolve, quoting it can't follow) or the hook itself fails, the call goes ahead. |

Because any caller can run commands, who can reach the server matters.

- **stdio** (the plugin, the Gemini CLI extension, the Antigravity plugin, and the configs bootstrap writes for most other agents): only the agent that started the
  server can talk to it.
- **HTTP** (`bootstrap.py start`): it binds to 127.0.0.1 by default, and any process on your machine that can reach
  that port can call the tools. Set `PROOFMARK_MCP_TOKEN` to require `Authorization: Bearer <token>` on every request,
  `/health` included; the token is compared in constant time. The server refuses to bind any address but loopback
  without a token. The Host and Origin checks against DNS rebinding are on for every address and can't be turned
  off; `PROOFMARK_MCP_ALLOWED_HOSTS` adds names to them. HTTP clients then need the header, for example a `headers`
  entry in their MCP config. `bootstrap.py`'s own `start`, `status` and `verify` don't send the token yet, so with
  one set they report the server as not answering.

### Delegation's permissions

agy is not sandboxed. A delegated job can run any command you could, read any file you can, and reach the network.
It works in its own worktree, but nothing confines it there. By default agy keeps its own permission prompts, so a
headless job may stall until its timeout, or be refused; `delegate_status` then says why (`permissions_note`). Only
when you set `PROOFMARK_AGY_SKIP_PERMISSIONS=1` on your machine does it run with `--dangerously-skip-permissions`.
That is a machine setting, never a repository key, and every result reports which mode was used (`permissions`).
The routing hook sends implementer tasks to Antigravity only with it set, and only for a trusted file that enables
delegation.

`proofmark:agy-implementer`, the Claude agent that hands such a task to agy, has sp-implementer's tools and git guard,
plus proofmark's `models`, `delegate_start`, `delegate_status` and `delegate_cancel`. Its brief tells agy to work
only in the job's worktree; nothing enforces that, so it compares its own checkout's `git status --porcelain` before
and after the job and reports BLOCKED, without cleaning anything, when it changed. It brings a job's commits onto
its branch only with `git merge --ff-only`, after `delegate_status` verified the job's report against git, and the
guard lets it delete only `agy/` jobs' worktrees (never the one it runs in) and `agy/` branches git agrees are
merged.
Like any implementer's work, those commits then go through the task review and proofmark's gates.

### What is written where

| Where | What | Written by |
|---|---|---|
| The project checkout | `.proofmark.toml` (by `init`, never over one); the coverage baseline file (`check_coverage` with `update=True`); a branch per delegated job | you, the tools |
| Untracked files in the checkout, listed in `.git/info/exclude` | the skill copies and MCP configs for agents other than Claude Code | `bootstrap.py skills` and `connect` |
| `<checkout>-delegate/` | delegated jobs' worktrees | `delegate_start` |
| The system temp folder | review files (each written beside its path first, then put in place); the temporary worktrees of `revert_proof`, `test_first` and `verify` (`proofmark-verify-*`), removed afterwards | the tools |
| `~/.config/proofmark/trusted.json` | the trust store | `trust`, and `trust_project` when you say yes |
| `~/.config/proofmark/approved-settings.json` | the settings changes you approved | `approve_settings` when you say yes, `proofmark_config.py approve` |
| `~/.cache/proofmark/delegate/` | each job's `job.json` (with the full prompt and agy's arguments), `prompt.md` and logs; the models cache | `delegate_start`, `models` |
| `~/.cache/proofmark/receipts/` | passing `verify` receipts (`<repo-hash>/<head-sha>.json`, with the base) read by the Bash push/PR gate | `verify` (a failing one removes its commit's, and those for the same change on another base or a head with the same files) |
| `~/.claude/proofmark-metrics.jsonl` | escaped bugs, and review rounds logged with `metrics round` (the app tester's, and the old workflow's before 0.7.0) | `metrics_escaped`, the `metrics` script |
| `~/.claude/proofmark-suggestions.db` | post-mortem entries, only where the post-mortem is used | the `suggestion-box` script |
| `~/.claude/proofmark-routing.jsonl` | for each Agent call it reads: time, session and agent ids, the session's folder, the agent type, the description (first 120 characters), the stage, the model in and out, the risks found, for an implementer whether Antigravity could take it (`agy`), and any error | the model-routing hook |
| `~/.proofmark/handoff/<project>/` | handoff notes, when a session ends mid-task and there's no tracking issue or ledger | the agent |
| The plugin's folder | the `.venv` and `uv.lock` that `uv run` creates | uv |
| This repository's folder | `.venv`, `.proofmark-mcp/state.json` and `server.log` | `bootstrap.py` |

Every home-folder path above has a setting that moves it: an environment variable (see
[Environment variables](#environment-variables)), or `handoff.dir` for handoff notes.

### Metrics and your data

Metrics read Claude Code's transcripts on your own machine (under `~/.claude/projects`, or `CLAUDE_CONFIG_DIR`): each
call's token counts, model, git branch and time, and the commands and links needed to spot long-check runs,
delegated jobs and pull requests. They send nothing anywhere. `--github` reads pull requests and issues through `gh`.
Agents post metrics figures to an issue only when the project sets
`github.tracking_issue`; on a public repository that issue is public.

## Other agents

The plugin is for Claude Code; Gemini CLI and Antigravity can install it as an extension or plugin (Quick start). Other agents (Antigravity, Codex, Gemini CLI, Cursor, Copilot) get the same MCP server
and skills through [bootstrap.py](bootstrap.py), which needs a clone of this repository and Python 3.11+. Open the
clone in your agent and say *"set this project up"*: it reads [AGENTS.md](AGENTS.md) and runs setup naming itself.
By hand:

```sh
python bootstrap.py setup --client codex --repo ~/code/my-project    # or antigravity, copilot, gemini, cursor, claude
```

The Antigravity CLI (`agy`) is `antigravity`, even though it runs Gemini. `gemini` is Gemini CLI, for a Gemini API key
or Gemini Code Assist.

Setup checks prerequisites, creates `.venv`, installs the server from this checkout, starts the HTTP server on
http://127.0.0.1:8766, connects to it the way an agent would, and writes each client's config. It is safe to run
again. `--repo` is remembered in `.proofmark-mcp/state.json`.

### What each agent gets

| | Claude Code with the plugin | Gemini CLI extension, Antigravity plugin | Antigravity, Codex, Gemini CLI, Cursor, set up with `bootstrap.py` | Copilot |
|---|---|---|---|---|
| MCP tools | stdio, started by the plugin with uv | stdio, started with uv from `gemini-extension.json` or `mcp_config.json` | stdio, from a config setup writes here and in the project checkout | HTTP, from `.vscode/mcp.json` here; the HTTP server must be running |
| Default project | none: agents pass `repo` | none: agents pass `repo` | `PROOFMARK_REPO`, from `--repo` | `PROOFMARK_REPO`, from `--repo` |
| Gates skill | `proofmark:gates`, at Superpowers' checkpoints | the extension or plugin's `skills/` (gates, post-mortem, app-test); Gemini CLI also gets a context file (`gemini/proofmark.md`) that points at the gates skill | copied to the checkout's `.agents/skills/proofmark`; Antigravity and Codex load it from there | copied the same way; tell the agent to read it (below) |
| Post-mortem | only where the project's instructions ask, or you ask | the same | the same; copied beside the gates skill | the same |
| Model routing | the hook on every Agent call | no: it is a Claude Code hook | no | no |
| Bash guardrails | the hook on every Bash call (push/PR verify gate and the implementers' git guard) | no: it is a Claude Code hook | no | no |
| Lean agents | `proofmark:sp-implementer`, `proofmark:sp-reviewer`, and `proofmark:agy-implementer`, which hands an implementer task to Antigravity | no | no | no |
| Token metrics | yes | no: metrics read Claude Code transcripts only | no | no |

Gemini CLI, Cursor and Copilot don't load skills from `.agents/skills`, so tell them, in your prompt or their own
instructions: "for work in this repository, read `.agents/skills/proofmark/SKILL.md`".

Claude Code without the plugin: `python bootstrap.py connect claude` registers the same stdio server, from this
repository's `.venv` and with `PROOFMARK_REPO` set, in Claude Code's local scope. `connect claude --http` points it at
the shared HTTP server instead. With the plugin installed as well, the tools appear twice; remove one.

### How each client connects

| Client | Transport | What `connect` writes |
|---|---|---|
| `claude` | stdio, or HTTP with `--http` | a local-scope entry through `claude mcp add-json`, or the commands to run when the CLI isn't found |
| `copilot` | HTTP | `.vscode/mcp.json` |
| `antigravity` | stdio | `.agents/mcp_config.json` |
| `codex` | stdio | `.codex/config.toml`. Codex reads it only for trusted projects. |
| `gemini` | stdio | `.gemini/settings.json`, which also makes `AGENTS.md` and `GEMINI.md` its context files |
| `cursor` | stdio | `.cursor/mcp.json` |

The stdio configs hold this machine's paths. `connect` writes them here, where they are git-ignored, and in the
project checkout when it knows it. There, a file it creates is listed in `.git/info/exclude`, a file git tracks is
never written, and only its own entries are replaced. When git fails in the checkout (for example "dubious
ownership"), nothing is written there. It never writes your user-level agent config; when that is needed, it prints
what to add.

**Skill copies.** `python bootstrap.py skills` copies the gates and post-mortem skills to the checkout's
`.agents/skills/proofmark` and `.agents/skills/proofmark-post-mortem`, untracked and marked with the version they came
from. Run it again after updating this repository, and never edit a copy. A new git worktree starts without the
copies and configs: run `skills --all-worktrees` (or `--repo <worktree>`).

### Commands

| Command | Does |
|---|---|
| `python bootstrap.py setup [--client NAME ...] [--repo PATH] [--dev] [--port N] [--http]` | `check`, `install`, `start`, `verify`, then connects each client named. |
| `python bootstrap.py check` | Python 3.11+, git, `sh`, whether uv is on PATH, which agent CLIs are there, and whether the project's `.proofmark.toml` is valid and trusted. |
| `python bootstrap.py install` | Creates `.venv` and installs the server into it. Run it again after updating this repository. |
| `python bootstrap.py status` | Whether the server is running and installed, which checkout it uses, and that checkout's settings and trust. |
| `python bootstrap.py start` / `stop` | Starts or stops the background HTTP server. Run `start` again after a reboot. The log is `.proofmark-mcp/server.log`. |
| `python bootstrap.py verify [--dev]` | Lists the tools over HTTP and stdio, as an agent sees them. |
| `python bootstrap.py connect <client> [--dev] [--http]` | Only the wiring, for another agent. |
| `python bootstrap.py init [--repo PATH]` | Writes a commented `.proofmark.toml` from the template into the checkout, never over an existing one. |
| `python bootstrap.py trust [--repo PATH] [--yes]` | Shows every command the project's `.proofmark.toml` sets, then trusts it. You run this, not an agent. |
| `python bootstrap.py skills [--repo PATH] [--all-worktrees]` | Copies the portable skills into the checkout, or every worktree of it. |

`--port N` on setup or `start` serves on another port than 8766; run `connect` again afterwards so HTTP clients'
configs name it.

## Measuring

proofmark should make work cheaper per issue fixed **without letting more bugs through**. A cheaper process that
misses more bugs has failed, whatever its other numbers say.

| Outcome | Measured by | Target (`[metrics.targets]` key) |
|---|---|---|
| Nothing slips past merge | `metrics escaped`; issues labelled `github.bug_label` as a rough proxy | falling |
| Cheaper changes | `metrics report --by change`: each branch or pull request's tokens | falling per change, with escaped bugs no worse |
| Cheaper agents | Claude Code transcripts | 5% or fewer agents over `metrics.peak_threshold` (`share_peak_over_threshold`); few full long-check runs by agents (`full_long_check_per_agent`) |
| Fewer CI round trips | failed CI runs per change (`docs/baseline/github_per_day.sh` until the report has it) | falling |

The targets are proposals to test, not facts. Set `metrics.adopted` to the day the project starts using proofmark, and
reports compare before and after it. After a milestone, or about ten changes, compare the numbers; keep the steps that
paid off and drop the ones that didn't.

```sh
python3 skills/gates/scripts/metrics report --repo <project> --github                  # before and after metrics.adopted
python3 skills/gates/scripts/metrics report --repo <project> --split none              # week by week
python3 skills/gates/scripts/metrics report --repo <project> --by change --github --limit 20   # cost per change
python3 skills/gates/scripts/metrics report --repo <project> --json                    # for other tools
python3 skills/gates/scripts/metrics report --repo <project> --all-projects            # every project in the log
```

The token figures:

- **Peak** is the context at its largest.
- **Fresh** is new input plus output. It leaves out cache reads and writes, so a change that raises cache cost can
  look like a saving: compare Weighted, below.
- **Processed** adds the cached context re-read on every call.
- **Weighted** is in Opus input-token equivalents. Each kind of token is priced against its model's fresh input:
  cache reads at 0.05 (Haiku 0.1, Fable 0.025), five-minute cache writes at 1.25, one-hour cache writes at 2, output at its model's output
  price ratio; then the whole is scaled by the model's input price over Opus's (Sonnet 0.5, Haiku 0.025, Fable 2),
  so work moved to a cheaper model shows the saving. Cache reads are most of the tokens and little of the cost, so
  this is the figure to compare. Changes from before 0.7.0 are still compared by the experiment switches their
  review rounds were logged under.
- **Drift** (`metrics drift`) is which model and effort each subagent actually ran with, against what the models
  table says for its role.

Cost per change ties tokens to the branch they were spent on, since every transcript line names its git branch. A
subagent, a linked pull request and a delegated job (one a subagent started too) count toward the branch the lead was on
when it started them. Each row also gives `antigravity_jobs` (delegated `change` jobs) and `antigravity_commits`
(commits with an `Implemented-by: antigravity/` trailer: with `--github`, those of the pull request, which GitHub keeps after a
rebase-merge; else those of the live branch past the default branch, counted for its latest segment only; `null` when neither can say).
Branches that went into one pull request are one change. Log escaped bugs with the branch or pull request number as
`--change`, so they join.

### The post-mortem and the suggestion box

The [post-mortem skill](skills/post-mortem/SKILL.md) is opt-in: it runs only where a project's AGENTS.md or CLAUDE.md
asks for it, or when you ask. It looks back over a task for what got in the agent's way (pain, friction, a
suggestion) and records each cause, with its evidence, cost and a proposed fix, in a local SQLite database. When the
same thing happens again, it adds a sighting instead of a new entry. Entries never hold secrets or real user data.

After a run of work, ask your agent to *"check the suggestion box"*: it ranks open entries by severity times sightings
and works through them with you. By hand:

```sh
python3 skills/post-mortem/scripts/suggestion-box summary --project <name>
python3 skills/post-mortem/scripts/suggestion-box export --format md
```

## Changing it

See [CONTRIBUTING.md](CONTRIBUTING.md): development setup, the tests, `plugin_check`, testing the MCP server, and how
releases are made.

## Where the ideas come from

This plugin takes ideas, not code or text. It installs nothing from these sources, several of which use hooks or send
data to outside services.

| Source | What was taken |
|---|---|
| [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | Prove-it tests; reviewing with a fresh context |
| [ChiefGyk3D/department-of-internal-arguments](https://github.com/ChiefGyk3D/department-of-internal-arguments) | Checking every class in round one, revert proof, a stop rule |
| [obra/superpowers](https://github.com/obra/superpowers) | The ledger and its recorded decisions, the review file, the "can't verify from the diff" list, one fixer, verifying before claiming success |
| [mattpocock/skills](https://github.com/mattpocock/skills) | Hard bugs start with a feedback loop, findings become checks, handoff notes, lean wording |
| [EveryInc/compound-engineering-plugin](https://github.com/EveryInc/compound-engineering-plugin) | Confidence and pre-existing fields on findings, depth that follows risk, catching checks that pass silently |
| [trailofbits/skills](https://github.com/trailofbits/skills) | Disproving findings and naming the attacker, turning a bug into a pattern search, insecure defaults, property-based tests |
| [anthropics/claude-plugins-official](https://github.com/anthropics/claude-plugins-official) | The security verifier, checking how settings combine, a list of generated-looking design defaults |
| [pbakaus/impeccable](https://github.com/pbakaus/impeccable) | Treating the app as a quiet tool, a minimum quality bar, sorting inconsistencies by cause, cognitive load, numbered design findings |
| [Cloudflare's Code Mode](https://blog.cloudflare.com/code-mode/) | Running a fixed chain of tool calls as one call (`verify`), so no intermediate result passes through the model's context |

## License

[MIT](LICENSE).
