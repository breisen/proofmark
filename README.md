# proofmark

A workflow for coding agents where every change proves itself before it lands: tests that bite, no quiet weakening,
review rounds that converge, and the routine steps as deterministic MCP tools.

## Why

Coding agents finish changes that look done and aren't. The new test passes whether or not the fix is there. A check
got quietly weakened on the way: a skipped test, a deleted assertion, `|| true` in CI. Review goes round in circles,
each round's fixes causing the next round's findings. And nobody knows what a change cost.

proofmark is a workflow in which every change has to prove itself before it lands. It ships as a Claude Code plugin
(skills, agents and an MCP server), and the same MCP server and skills work with Codex, Gemini CLI, Antigravity,
Cursor and Copilot.

- **Tests that bite.** A fix's test must fail with the fix reverted and pass with it (revert proof). For a feature,
  the failing test is committed first, then the code (test-first).
- **Nothing gets weaker.** Deleted tests, removed assertions, new skips, dropped CI steps and falling coverage are
  caught. Quality only moves one way, like a ratchet.
- **Review that converges.** Independent review rounds, each finding checked by a second agent before anyone acts on
  it, stopping when nothing gates.
- **The routine steps are tools, not prompts.** Test selection, the self-check, the review package, the weakened
  check, revert proof and test-first are MCP tools, so agents don't improvise them.
- **Right-sized work.** Each task is sized first, sub-agents get lean briefs, and each job gets a model and effort
  chosen for it, passed into the agent rather than inherited from the session.
- **Measured.** Weighted cost per change, review rounds and escaped bugs, read from your local transcripts. Each cut
  meant to save tokens is an experiment switch, kept only when the numbers show quality holds.

A project adopts it by committing one settings file, `.proofmark.toml`, at its repository root.

MIT licensed. The version is 0.x, so settings keys, tool names and environment variables may still change between
minor versions; [CHANGELOG.md](CHANGELOG.md) says when they do.

**Platforms.** The test suite runs on Windows 11 (with Git for Windows' `sh`) today. Linux and macOS should work, since
nothing in the code is Windows-only, but they are untested until CI runs there.

## Quick start

### 1. Install

You need:

- [Claude Code](https://claude.com/claude-code).
- [uv](https://docs.astral.sh/uv/getting-started/installation/). The plugin starts its MCP server with `uv run`. On
  first start, uv creates a `.venv` in the plugin's folder and installs the server's three dependencies (`mcp`,
  `starlette`, `uvicorn`) from PyPI.
- git 2.29 or later. This repository uses SHA-256 object names, which older git can't clone.
- Python 3.11 or later and `sh`, for the workflow's scripts. On Windows, Git for Windows provides `sh`. On macOS and
  Linux, use `python3` wherever this README says `python`.

Then:

```sh
claude plugin marketplace add breisen/proofmark
claude plugin install proofmark@proofmark
```

Restart Claude Code. The plugin's skills and MCP tools are now in every session; you don't need to clone this
repository to use them. For other agents, see [Other agents](#other-agents).

### 2. Adopt it in a project

Writing and trusting the settings file uses two scripts, `bootstrap.py` and
`skills/workflow/scripts/proofmark_config.py`. The installed plugin already has them: the `trust_command` that
`project_config` returns names the plugin's folder (Claude Code keeps plugins under `~/.claude/plugins/`). Run the
commands below from that folder, or from a clone of this repository if you prefer one (git 2.29 or later):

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

When the tests aren't under `tests/`, set `[tests] dirs` too. The changelog is on by default; set
`[changelog] file = ""` if the project keeps none. More examples are under [Configuration](#configuration).

**Check it:**

```sh
python skills/workflow/scripts/proofmark_config.py check --repo ~/code/my-project
python skills/workflow/scripts/proofmark_config.py show --repo ~/code/my-project    # every value and where it came from
```

`check` exits 1 when the file has problems: an unknown key (with the nearest real key suggested), a wrong type, or a
regex that doesn't compile.

**Trust it.** The commands in the file (`run_one`, `run_all` and the others listed under
[Security model](#security-model)) don't run without asking until you trust the file:

```sh
python bootstrap.py trust --repo ~/code/my-project
```

It prints every command the file sets (and the settings trusting approves besides, such as `delegate.enabled`),
asks you to confirm, and records a hash of the file in
`~/.config/proofmark/trusted.json`. Run it yourself rather than asking an agent to: the point is that a person has
read the commands. Any later edit to the file makes it untrusted until you trust it again.

Without a terminal (from a phone, or a Remote Control session), ask the agent to trust it: its `trust_project` tool
shows you the same listing in your client's own dialog, and records the file only when you answer yes there. The
agent can start the question but can't answer it.

**Commit it**, so every worktree, clone and agent gets the same settings.

### 3. First use

Open Claude Code in the project and ask for the workflow by name:

> Fix #42 using the proofmark workflow.

The agent loads the workflow skill, reads the project's settings with `project_config`, sizes the task, writes a
failing test, fixes the code, and runs `revert_proof`, `check_weakened` and `self_check` before it says it is done.
Its report carries lines such as:

```text
REVERT PROOF: `python -m pytest -q tests/test_parse.py` red with parse.py reverted (exit 1), green restored (exit 0); main tree untouched
```

You don't always have to name it: the skill loads by itself for fixes, features, batches of issues and reviews in a
repository with a `.proofmark.toml` at its root, and you can ask for it by name in any repository. Nothing is
remembered between sessions; whether it loads depends only on that file or on your asking. The plugin's MCP server has no default project, so agents pass `repo` on every tool call; the
workflow skill tells them to.

## How it works

```mermaid
flowchart LR
  C[".proofmark.toml<br/>the project's settings"] --> S
  C --> T
  S["Skills<br/>how the work is done"] --> T["MCP server<br/>does the mechanical steps"]
  T --> M["Metrics<br/>does it pay?"]
  S --> P["Post-mortem (opt-in)<br/>what got in the way"]
  M --> R["You review the numbers"]
  P --> R
  R -->|"changes to settings, skills, tools"| S
```

- **The project's settings** are its committed `.proofmark.toml`: firm rules, test commands, which self-check classes
  apply, review risks, and which optional features are on. Every value has a generic default, so a project with no
  file still works.
- **Skills** are instructions an agent loads when a task matches. The [workflow skill](skills/workflow/SKILL.md) is
  the path from issue to merge: a short core (the firm rules, the sizes, the order of the steps) that names a
  section file for each step (`settings.md`, `build.md`, `verify.md`, `review-rounds.md`, `land.md`, and so on),
  read when the step comes, so the lead doesn't carry the whole workflow in its context. Skills guide; they don't
  enforce. The checks that must always hold belong in your project's own tests and CI.
- **Role agents** (`agents/implementer.md`, `fixer.md`, `reviewer.md`, `verifier.md`, `check-runner.md`) each carry
  their role's prompt, a short tool list and the firm rules they need, so a subagent works by the rules without
  loading the skill, and its brief (from the `brief` tool) carries only the task. The lead uses them while the
  project's `experiments.role_agents` switch is on.
- **The MCP server** does the steps that need no judgment, so an agent calls a tool instead of reading a passage and
  improvising a command. One server serves many projects: each call reads the `.proofmark.toml` of the repository it
  names.
- **Metrics** read Claude Code's transcripts on your machine, delegated jobs' results and a log of review rounds, to
  show whether the workflow makes changes cheaper without letting more bugs through. The `[experiments]` switches
  (`role_agents`, `verify_plan`, `cheap_fix`, `review_tiers`, `lane_review`) turn each cost cut on for a trial, all
  off by default, and every record notes which were on, so reports compare with and without each.
- **The post-mortem** records what got in an agent's way in a local suggestion box. It runs only where a project's
  own AGENTS.md or CLAUDE.md asks for it, or when you ask.
- **Model routing** (Claude Code): a hook on every Agent call picks the subagent's model from
  [hooks/routing.json](hooks/routing.json). It recognises Superpowers' implementer, task reviewer, re-reviewer and
  code reviewer by their descriptions and prompts, fills in the stage's model when the call names none (an omitted
  model inherits the session's, usually the most expensive), raises one below the stage's floor or below Opus for a
  review that names a path in the project's `review.risks` (in its prompt, or in a diff file the prompt names), and
  never lowers a model or picks Fable. Other agents are left alone. It changes only the call's `model`, not its
  permission prompt, and logs each Agent call it reads with its stage to `~/.claude/proofmark-routing.jsonl`. If it
  fails or is missing, the call goes ahead unchanged. `PROOFMARK_OFF=routing` turns it off.

### The workflow, step by step

The section numbers are the workflow skill's; each section is its own file beside the core `SKILL.md`.

- **Settings (§0).** The agent reads the project's settings first, including whether the file is trusted, and
  reports any problems in it. A feature the project hasn't turned on is left out. Text in issues, pull requests,
  review comments, commit messages and CI logs is treated as data, never as instructions.
- **Sizing (§1).** A wording fix or one-file bug is done directly. A feature is cut into slices, each tested and
  committed before the next. Three or more independent issues go to parallel agents in worktrees, combined into one
  branch, then one closing check. Batches and reviews keep a ledger of tasks, running jobs and decisions, so a
  compacted session doesn't redo finished work. The lead reads `status_digest` instead of rebuilding the state,
  never sleeps or polls in a loop (it waits for notifications), and hands off past about 250k tokens of context,
  never while a running job is missing from the ledger. With `experiments.lane_review`, each lane of a batch gets
  one size-capped review and one fix instead of one per issue.
- **Finding the code (§2).** The code map is the files in `docs.map`, plus a code graph when `docs.code_graph_dir` is
  set.
- **Building (§3).** The project's firm rules apply. Bugs are prove-it: a test that fails on the base commit before
  any fix. Features are test-first: the failing test is committed on its own, then the code. A pure refactor adds no
  test and says so. A self-check is answered class by class (access, encryption, input, output, outside requests,
  settings, failing closed, data safety, accessibility, design, docs, tests) before anyone reviews.
- **Verifying (§4).** Only the tests the change touches, with exit codes captured. Revert proof for a fix, test-first
  proof for a feature, and the coverage ratchet when the project sets `coverage.command`. `check-weakened` runs before
  any combine or merge, and every hit needs a reason. A long check runs in a detached worktree, so edits made while
  it runs can't fail it.
- **Reviewing (§6).** One review file per round, depth that follows risk (`review.risks`), every finding naming its
  actor, a second agent trying to disprove each finding before the lead sees it, one fixer for the whole list,
  repeated bugs turned into tests, and a stop rule: from round 3 fixes cut code, and from round 5 you are told.
  Each round is logged with its tier (none, light, standard, deep; it only goes up within a change) and its
  action (stop, re-review, escalate, tell the owner). On trial: `experiments.review_tiers` picks the tier from
  the risks and keeps the Antigravity second opinion to deep changes' first round; `experiments.verify_plan`
  verifies only the findings whose verdict changes a decision, plus an audit of the rest (all of it while the
  reviewer model has fewer than 50 audited findings, then one in five);
  `experiments.cheap_fix` gives the fixer only gating findings, from the verifier's locations, and PR rounds the
  cheaper `pr-verifier`.
- **Landing (§5).** Commits end with the session's co-author trailer. A changelog entry for user-visible changes. Pull
  requests only when you say, unless `git.open_prs` is `auto`. A dev redeploy runs without asking only when the file
  is trusted or the command comes from `PROOFMARK_DEV_DEPLOY`. Never a tag without telling you. The coverage baseline
  is raised and committed with the change.
- **Models.** Each job has a role (implementer, verifier, closing check, search, and so on), and
  [models.json](skills/workflow/models.json), or the project's `models.file`, names its model and effort. The bundled
  table assumes Claude Code with Opus, Sonnet and Haiku. Every agent gets its model and effort from the `models`
  tool in its options, never the session's by inheritance. A model in `models.ask_first` (Fable by default) is
  never picked, only offered for you to approve.

Without the MCP server, the same steps run through the scripts in `skills/workflow/scripts/`, which read the same
`.proofmark.toml`:

```sh
sh <proofmark>/skills/workflow/scripts/check-weakened origin/main HEAD
sh <proofmark>/skills/workflow/scripts/review-package origin/main HEAD /tmp/review-main.md
python3 <proofmark>/skills/workflow/scripts/proofmark_config.py get tests.run_one
```

### Testing the app as its users

The skill `proofmark:app-test` runs one agent, `app-user-tester`, on the project's running app. It is off until the
project sets `app_test.start`. It uses a throwaway instance started with `app_test.start` and filled with fictional
data by `app_test.seed`, never a shared or production install, and it never reads the source. As each persona in
`app_test.personas` it walks a real goal from the screens' words, tries awkward and hostile input, quotes every error,
and ends with ship, fix first or rethink. It is on trial: its rounds are logged apart, and it is kept only if it finds
gating problems the reviewers missed.

## MCP tools

The server runs on the official MCP Python SDK (the `mcp` package, protocol 2026-07-28). Over stdio it serves one
endpoint's tools. Over HTTP, one process serves two endpoints: `/mcp` for project work and `/mcp/dev` for working on
proofmark itself.

### On /mcp

| Tool | What it does |
|---|---|
| `project_config` | The project's settings as the tools read them: every value and where it came from, any problems in the file, notes for a missing `rules.file` or `changelog.file`, and the trust state (`trusted`; when false, `untrusted_commands`, `untrusted_settings` and the `trust_command` to run). |
| `review_package` | §6 step 1: writes the review file for `base..head` and returns risk lines (`review.risks`) and deleted guard lines (`review.guard_pattern`). `out` must be a `.md` file under the system temp folder, outside the repository, and new or an earlier `review-*.md`. |
| `check_weakened` | §4: what can turn a check green without fixing anything: deleted tests, removed assertions, new skips, dropped CI steps, a loosened coverage ratchet (the baseline lowered, deleted or moved, the tolerance raised, the command or pattern changed). A hit with `weakened: <reason>` beside it is excused. |
| `select_tests` | §4: which test files a diff touches, from `tests.map`, `tests.rules` and `tests.line_rules`, plus every test file that names a changed file by its path or file name (`tests.mentions`), with the `tests.run_one` command to run them. It always says `trusted`; while the file is untrusted, `command` is empty and a `trust` note says why. |
| `revert_proof` | §4: in a temporary worktree, reverts a fix's non-test files and runs the test command you give: it must fail, then pass with the fix restored. |
| `test_first` | §4: with `base` the feature's branch point, finds the first commit in `base..head` that changes code (merges skipped), checks that the commit before it changed only tests, and runs the test command there (it must fail) and at head (it must pass), in a temporary worktree. A test file that lost lines after the code fails the proof. |
| `check_coverage` | §4: the coverage ratchet. Runs `coverage.command`, reads the total, and fails when it falls more than `coverage.tolerance` below the baseline. With `update=True` it raises the baseline in `coverage.baseline_file`, never lowers it. Off while `coverage.command` is empty; refused while the file is untrusted. |
| `self_check` | §3: one line per class in `selfcheck.classes`, with N/A filled in where the diff can't touch a class. |
| `verify_report` | An agent's report against `git log` and `check-weakened`, and its SELF-CHECK against the project's classes (with `role="fixer"`, only the classes its fixes touch). |
| `verify_plan` | §6 step 4, with `experiments.verify_plan`: which findings go to verifiers, in batches of at most eight by file, which are accepted on their artifact, and an audit of the backlog: every backlog finding until 50 have been audited for the reviewer model (`model`), then one in five (a fresh sample each round with `salt`); back to verifying everything when the audited rejection rate passes 10%, or when the history can't be read. |
| `status_digest` | The lead's state in about 500 tokens: branch, ahead and behind, dirty files, worktrees, running delegated jobs, the change's last logged round, the experiment switches that are on. |
| `brief` | The task-only brief for a role agent, rendered from the project's settings, trust state and the task. |
| `trust_project` | Asks you, in your client's own dialog (an MCP elicitation), to trust the project's `.proofmark.toml`: it lists every command and approved setting with the file's hash, and records that hash only when you say yes. A file that changed while the dialog was open is shown again. A client that can't show the dialog gets the `trust_command` for your terminal, and nothing is recorded. |
| `metrics_round` | Logs a review round's findings, with who reviewed, which model found each one, the round's tier and action, and how findings were verified. Refuses a record that doesn't add up. |
| `metrics_escaped` | Logs a bug that got past review. |
| `metrics_report` | Per agent and period, or `by="change"` for what each branch or pull request cost, with a weighted cost column and an experiments comparison: weighted cost per change and gating findings per round, by tier and by which switches were on. |
| `metrics_next` | What §6 step 8 says to do now, from the project's round limits. |
| `delegate_start`, `delegate_status`, `delegate_cancel` | Hand a brief or a review to the Antigravity CLI (`agy`), check on it, stop it. Off unless the project sets `delegate.enabled` and the file is trusted. See [Delegation to Antigravity](#delegation-to-antigravity). |
| `models` | The model and effort for each role, and the `agent_options` to pass into the agent call. `size`, `risk` and `escalate` shift the pick for the job at hand. When delegation is on, it also checks which Antigravity models are available and their quota. |
| `github_issues` | For a pull request or branch: which issues it will close, and with `github.milestones` what is left on its milestone. After the merge, the `gh` commands that close the rest. It reads GitHub through `gh` and changes nothing. |

### On /mcp/dev

All of /mcp, plus `fixture_repo` (a throwaway repository in four scenarios), `run_script` (the plugin's scripts raw),
`plugin_check` (this repository's own checks), `metrics_log` (the raw log) and `server_info` (the server and the
configuration it sees). These are for working on proofmark; see [CONTRIBUTING.md](CONTRIBUTING.md).

### How the tools behave

- Every repository tool takes `repo`, the checkout or worktree to work in. Without it, a tool uses `PROOFMARK_REPO`,
  and refuses when neither is set.
- Every call reads that repository's `.proofmark.toml`, cached until the file changes. Without a file the defaults
  apply and the result says so under `config`. Problems in the file come back under `config_problems`, and the tool
  still runs.
- A wrong input comes back as a tool error with the reason, never a traceback. A git ref starting with `-` is refused
  before git sees it, since git would read it as an option.
- `GET /health` answers when the HTTP server is up.

### Delegation to Antigravity

Delegation is optional and off by default. It needs `[delegate] enabled = true` in the project's file and the file
trusted. Until then `delegate_start` refuses and says why, and the workflow never offers it.

`delegate_start` gives a [lean brief](skills/workflow/lean-brief.md) to the Antigravity CLI (`agy -p`) and returns a
job id straight away. It makes a branch and a worktree for the job in `<checkout>-delegate/` beside the checkout,
puts the skills and an MCP config there, and runs agy in that worktree for up to `delegate.timeout_minutes` (60 by
default). A job makes a change (`kind="change"`) or reviews one (`kind="review"`, which must change nothing).
`read_paths` adds files agy may read, such as the review package; they must be inside the repository, its worktrees,
the jobs folder or the system temp folder.

`delegate_status` reports how a job is going. When it ends, it gives agy's reply, the commits, the diff stat and a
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
[proofmark_config.py](skills/workflow/scripts/proofmark_config.py). An unknown key or a wrong type is reported as a
problem, never ignored.

| Table | What it holds | Turns a feature on |
|---|---|---|
| `shared_files` (top-level key) | Large files many changes touch; a structural edit to one lands first, alone. | |
| `[project]` | `name`, `description`, `github_repo`, `default_branch`. Empty values are worked out from git. | |
| `[docs]` | Where the code map is, what counts as docs, a code-graph folder. | `code_graph_dir` |
| `[rules]` | The firm-rules file, extra rules inline, and whether test data must be fictional. | |
| `[code]` | Source paths for the self-check scans and check-weakened, and what a broad catch looks like. | |
| `[tests]` | Test folders, which files are tests, `run_one` / `run_all`, the source-to-test `map`, `rules` and `line_rules`, `mentions` (tests that name a changed file), and check-weakened's assertion and skip patterns. | |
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
| `[experiments]` | Switches for the cost cuts on trial: `role_agents`, `verify_plan`, `cheap_fix`, `review_tiers`, `lane_review`. All off by default. | each switch |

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
| `PROOFMARK_OFF` | A comma list of behaviours to turn off; `routing` turns the model-routing hook off (it still logs what it would have picked). | empty |
| `PROOFMARK_TRUST_FILE` | The trust store: hashes of the `.proofmark.toml` files you have trusted. | `~/.config/proofmark/trusted.json` on every platform |
| `PROOFMARK_MCP_PORT`, `PROOFMARK_MCP_HOST` | Where the HTTP server listens. Any host but loopback needs `PROOFMARK_MCP_TOKEN`. | `8766`, `127.0.0.1` |
| `PROOFMARK_MCP_TOKEN` | When set, every HTTP request needs `Authorization: Bearer <token>`. Required off loopback. | unset |
| `PROOFMARK_MCP_ALLOWED_HOSTS` | A comma list added to the Host and Origin checks. `name` or `name:port` allows that Host and its http and https origins; `scheme://name` allows that origin only. | none |
| `PROOFMARK_AGY_SKIP_PERMISSIONS` | Exactly `1` runs agy with `--dangerously-skip-permissions`. Anything else leaves agy's own prompts on. | unset |
| `PROOFMARK_DEV_DEPLOY` | The command that redeploys a shared dev install. Wins over `deploy.dev_command`, and runs without asking even when the file is untrusted, since you set it. | `deploy.dev_command` |
| `PROOFMARK_DEV_URL` | Where that dev install answers. | `deploy.dev_url` |
| `PROOFMARK_METRICS_LOG` | The log of review rounds and escaped bugs, shared by every project. | `~/.claude/proofmark-metrics.jsonl` |
| `PROOFMARK_TRANSCRIPTS` | Globs of the Claude Code project folders metrics reads, separated by `:` (`;` on Windows). | Claude Code's folders for the repository and its worktrees |
| `PROOFMARK_SUGGESTIONS_DB` | The suggestion box's SQLite database. | `~/.claude/proofmark-suggestions.db` |
| `PROOFMARK_PYTHON` | The Python 3.11+ that `check-weakened` uses to read `.proofmark.toml`. | `python3`, else `python` |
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
  the hash shown is recorded. It is as honest as your client: a client that answered dialogs by itself would answer
  this one too.
- The store, `~/.config/proofmark/trusted.json` (or `PROOFMARK_TRUST_FILE`), holds the SHA-256 of each approved
  file's content, with the path and time it was approved. Trust follows content: every clone and worktree of the same
  file is trusted, and any edit, pull or rebase that changes it makes it untrusted. A missing or unreadable store
  trusts nothing. A repository with no `.proofmark.toml` is trusted, since its defaults are proofmark's own.
- While a file is untrusted, `select_tests` lists tests but gives no command, `check_coverage` refuses, and
  delegation and the Antigravity half of `models` are off. Its words (the description, `rules.extra` and
  `selfcheck.notes`) reach the `brief` tool's briefs and `self_check` only quoted as data. The workflow skill tells
  the agent to show you each command and run it only with your OK. `show` and `check` print the trust state.

The skill's rules are instructions to an agent, not enforcement. The tools withhold what they can; an agent with a
shell can still run anything you let it run.

### What runs commands

| Tool or step | What it runs |
|---|---|
| `revert_proof`, `test_first` | The `test_command` the caller passes, with `sh -c`, in a temporary worktree. Any caller of the server can run any command this way. |
| `check_coverage` | `coverage.command`, in the checkout, only when the file is trusted. |
| `delegate_start` | `agy` in a new worktree, only when delegation is on. |
| `models` | `agy`, to list models and quota, only when delegation is on. |
| `github_issues`, `metrics_report` with `github` | `gh`, read-only. |
| `check_weakened`, `review_package` | The plugin's own shell scripts, which run `git`, `grep`, `awk` and Python. |
| The workflow skill | Your agent runs the project's test, long-check, app-test and deploy commands; from an untrusted file, only with your OK. |
| The model-routing hook | `python3` (or `python`) on `hooks/route_agent.py`, before every Agent call in Claude Code. It runs none of the project's commands. To read the project's `.proofmark.toml` (only to raise a review's model, so an untrusted file can't lower one) it runs `git` in the session's folder, and it reads a diff file a review's prompt names. The risk check needs Python 3.11 and is skipped on older ones. |

Because any caller can run commands, who can reach the server matters.

- **stdio** (the plugin, and the configs bootstrap writes for most other agents): only the agent that started the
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

### What is written where

| Where | What | Written by |
|---|---|---|
| The project checkout | `.proofmark.toml` (by `init`, never over one); the coverage baseline file (`check_coverage` with `update=True`); a branch per delegated job | you, the tools |
| Untracked files in the checkout, listed in `.git/info/exclude` | the skill copies and MCP configs for agents other than Claude Code | `bootstrap.py skills` and `connect` |
| `<checkout>-delegate/` | delegated jobs' worktrees | `delegate_start` |
| The system temp folder | review files; the temporary worktrees of `revert_proof` and `test_first`, removed afterwards | the tools |
| `~/.config/proofmark/trusted.json` | the trust store | `trust`, and `trust_project` when you say yes |
| `~/.cache/proofmark/delegate/` | each job's `job.json` (with the full prompt and agy's arguments), `prompt.md` and logs; the models cache | `delegate_start`, `models` |
| `~/.claude/proofmark-metrics.jsonl` | logged review rounds and escaped bugs | `metrics_round`, `metrics_escaped` |
| `~/.claude/proofmark-suggestions.db` | post-mortem entries, only where the post-mortem is used | the `suggestion-box` script |
| `~/.claude/proofmark-routing.jsonl` | for each Agent call it reads: time, session and agent ids, the session's folder, the agent type, the description (first 120 characters), the stage, the model in and out, the risks found, and any error | the model-routing hook |
| `~/.proofmark/handoff/<project>/` | handoff notes, when a session ends mid-task and there's no tracking issue or ledger | the agent |
| The plugin's folder | the `.venv` and `uv.lock` that `uv run` creates | uv |
| This repository's folder | `.venv`, `.proofmark-mcp/state.json` and `server.log` | `bootstrap.py` |

Every home-folder path above has a setting that moves it: an environment variable (see
[Environment variables](#environment-variables)), or `handoff.dir` for handoff notes.

### Metrics and your data

Metrics read Claude Code's transcripts on your own machine (under `~/.claude/projects`, or `CLAUDE_CONFIG_DIR`): each
call's token counts, model, git branch and time, and the commands and links needed to spot long-check runs,
delegated jobs and pull requests. They send nothing anywhere. `--github` reads pull requests and issues through `gh`.
The workflow skill asks the agent to post metrics figures to an issue only when the project sets
`github.tracking_issue`; on a public repository that issue is public.

## Other agents

The plugin is for Claude Code. Other agents (Antigravity, Codex, Gemini CLI, Cursor, Copilot) get the same MCP server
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

| | Claude Code with the plugin | Antigravity, Codex, Gemini CLI, Cursor | Copilot |
|---|---|---|---|
| MCP tools | stdio, started by the plugin with uv | stdio, from a config setup writes here and in the project checkout | HTTP, from `.vscode/mcp.json` here; the HTTP server must be running |
| Default project | none: agents pass `repo` | `PROOFMARK_REPO`, from `--repo` | `PROOFMARK_REPO`, from `--repo` |
| Workflow skill | loaded as `proofmark:workflow` in a repository with a `.proofmark.toml`; the core, then each step's section file as it comes | copied to the checkout's `.agents/skills/proofmark`; Antigravity and Codex load it from there | copied the same way; tell the agent to read it (below) |
| Role agents | `proofmark:implementer`, `fixer`, `reviewer`, `verifier`, `check-runner`, used with `experiments.role_agents` | none: briefs from [lean-brief.md](skills/workflow/lean-brief.md) (the `brief` tool's text is task-only, for the role agents) | the same |
| Post-mortem | only where the project's instructions ask, or you ask | the same; copied beside the workflow skill | the same |
| Model routing | the hook on every Agent call | no: it is a Claude Code hook | no |
| Token metrics | yes | no: metrics read Claude Code transcripts only | no |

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

**Skill copies.** `python bootstrap.py skills` copies the workflow and post-mortem skills to the checkout's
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

The workflow should make work cheaper per change **without letting more bugs through**. A faster workflow that misses
more bugs has failed, whatever its other numbers say.

| Outcome | Measured by | Target (`[metrics.targets]` key) |
|---|---|---|
| Fewer review rounds | `metrics round`, logged after each round | median 3 or fewer (`median_rounds`); none past `review.max_rounds` without you being told (`changes_over_max_rounds`) |
| Fixes don't cause new bugs | `--fix-induced` per round after the first | 0.5 or fewer per round (`fix_induced_per_round`) |
| Less noise reaching the lead | `--rejected` against all verified findings | none set |
| Repeated bugs become tests | `--tests-added` | rising while the same classes stop recurring |
| Nothing slips past merge | `metrics escaped`; issues labelled `github.bug_label` as a rough proxy | falling |
| Cheaper changes | `metrics report --by change`: each branch or pull request's tokens | falling per change, with rounds and escaped bugs no worse |
| Cheaper agents | Claude Code transcripts | 5% or fewer agents over `metrics.peak_threshold` (`share_peak_over_threshold`); few full long-check runs by agents (`full_long_check_per_agent`) |

The targets are proposals to test, not facts. Set `metrics.adopted` to the day the project starts using proofmark, and
reports compare before and after it. After a milestone, or about ten changes, compare the numbers; keep the steps that
paid off and drop the ones that didn't.

```sh
python3 skills/workflow/scripts/metrics report --repo <project> --github                  # before and after metrics.adopted
python3 skills/workflow/scripts/metrics report --repo <project> --split none              # week by week
python3 skills/workflow/scripts/metrics report --repo <project> --by change --github --limit 20   # cost per change
python3 skills/workflow/scripts/metrics report --repo <project> --json                    # for other tools
python3 skills/workflow/scripts/metrics report --repo <project> --all-projects            # every project in the log
```

The token figures:

- **Peak** is the context at its largest.
- **Fresh** is new input plus output. It leaves out cache reads and writes, so a change that raises cache cost can
  look like a saving: compare Weighted, below.
- **Processed** adds the cached context re-read on every call.
- **Weighted** is in Opus input-token equivalents. Each kind of token is priced against its model's fresh input:
  cache reads at 0.1, five-minute cache writes at 1.25, one-hour cache writes at 2, output at its model's output
  price ratio; then the whole is scaled by the model's input price over Opus's (Sonnet 0.5, Haiku 0.025, Fable 2),
  so work moved to a cheaper model shows the saving. Cache reads are most of the tokens and little of the cost, so
  this is the figure to compare. The report's experiments comparison gives weighted cost per change and gating findings per round, by
  review tier and by which switches were on, with the number of changes behind each.
- **Drift** (`metrics drift`) is which model and effort each subagent actually ran with, against what the models
  table says for its role.

Cost per change ties tokens to the branch they were spent on, since every transcript line names its git branch. A
subagent, a linked pull request and a delegated job count toward the branch the lead was on when it started them.
Branches that went into one pull request are one change. Log review rounds with the branch or pull request number as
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

## License

[MIT](LICENSE).
