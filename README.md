# proofmark

How coding agents work on any repository that adds a `.proofmark.toml`: taking an issue to a merged change with as few
wasted tokens and review rounds as possible, without shipping the kinds of bugs the project's reviews have found
before.

It is a Claude Code plugin with skills and agents, plus an MCP server that any MCP-capable agent can use. A project
adopts it by committing one settings file, `.proofmark.toml`, at its repository root. To get started, clone this
repository, open it in your agent and say *"set this project up"*. See [Getting started](#getting-started) and
[Adopting proofmark in a project](#adopting-proofmark-in-a-project).

## How it fits together

There are five parts. The project's settings feed the skills and the tools; the rest feed back into them.

```mermaid
flowchart LR
  C[".proofmark.toml<br/>the project's settings"] --> S
  C --> T
  S["Skills<br/>how the work is done"] --> T["MCP server<br/>does the mechanical steps"]
  T --> M["Metrics<br/>does it pay?"]
  S --> P["Post-mortem<br/>what got in the way"]
  M --> R["Owner review"]
  P --> R
  R -->|"changes to skills, tools, settings"| S
```

- **The project's settings** are its committed `.proofmark.toml`: its firm rules, test commands, which self-check
  classes apply, review risks, and which optional features are on. Every value has a generic default, so a project
  with no file still works. An agent reads them first (the workflow skill's §0, the `project_config` tool).
- **Skills** are instructions an agent loads when a task matches. The [workflow skill](skills/workflow/SKILL.md) is
  the path from issue to merge: sizing, firm rules, a self-check, tests that bite, review rounds that converge, and
  landing. They guide, but they don't enforce: the checks that must always hold live in your project's own tests and
  CI.
- **The MCP server** does the steps that need no judgment, so an agent calls a tool instead of reading a passage and
  running a command. It says which model takes which job, can hand a brief or a review to the Antigravity CLI (`agy`)
  when the project turns that on, and checks the issues a pull request closes. It serves many projects at once:
  every call reads the `.proofmark.toml` of the repository it names.
- **Metrics** read Claude Code's transcripts (its workflow agents' too), delegated jobs' results and a log of review
  rounds to show whether the workflow makes changes cheaper without letting more bugs through, per agent and per
  change.
- **The post-mortem** runs after every task. It records what got in the agent's way in the suggestion box, which the
  owner reviews with an agent after a run of work.

Nothing here changes the project repository's tracked files. `bootstrap.py init` writes a new `.proofmark.toml` for you
to edit and commit, and never overwrites one. The tools read the project's git history, and `revert_proof` works in a
temporary worktree it removes afterwards. `delegate_start` adds a branch and a worktree for each job (see
[Handing a brief to Antigravity](#handing-a-brief-to-antigravity)). Outside this repository's own folder, the tools
write only a review file in the temp folder, the metrics log, the suggestion-box database, and delegated jobs' state
and the models cache. `github_issues` reads GitHub and changes nothing there.
For agents other than Claude Code, `bootstrap.py` also puts the skills and MCP configs in the project checkout as
untracked files, and lists the ones it creates in the checkout's `.git/info/exclude` (see
[Setup in detail](#setup-in-detail)). `delegate_start` does the same in each job's worktree.

## Getting started

**Any agent.** Clone this repository, open it in your coding agent and say *"set this project up"*. The agent reads
[`AGENTS.md`](AGENTS.md), or [`CLAUDE.md`](CLAUDE.md) in Claude Code, and runs [`bootstrap.py`](bootstrap.py)
naming itself. By hand:

```sh
python bootstrap.py setup --client claude --repo <path-to-your-project>    # or antigravity, copilot, codex, gemini, cursor
```

The Antigravity CLI (`agy`) is `antigravity`, even though it runs Gemini. `gemini` is Gemini CLI, for a Gemini API
key or Gemini Code Assist.

Setup needs Python 3.11 or later, git and `sh`. On Windows, Git for Windows provides `sh`. Setup creates `.venv`,
installs the server and its dependencies from PyPI, starts the server in the background on http://127.0.0.1:8766,
connects to it the way an agent would, and wires up each `--client`. It is safe to run again. It also says whether
the project has a `.proofmark.toml`, and when it has none, suggests `bootstrap.py init`.

**Claude Code: also install the plugin.** Setup gives you the server. The skills and the testing agents reach Claude
Code sessions in other folders, such as your project's checkout, only through the plugin:

```sh
claude plugin marketplace add breisen/proofmark
claude plugin install proofmark@proofmark
```

Fetching the marketplace needs read access to that GitHub repository (`gh auth login` or a git credential) while it
is private. Restart Claude Code afterwards. The plugin's `.mcp.json` points at the server setup started, so keep it
running.

### What each agent gets

| | Claude Code, plugin installed | Claude Code in this folder, no plugin | Antigravity, Codex, Gemini CLI, Cursor, Copilot |
|---|---|---|---|
| MCP tools | Yes, over HTTP while the server runs | Yes, from this folder's `.mcp.json` | Yes. Copilot reads `.mcp.json` here. Setup writes the others' configs here and in the project checkout. |
| Project settings | `project_config` tool, or `proofmark_config.py show` | The same | The same; the script is copied with the skills |
| Workflow skill | Loaded when a task in a project that uses proofmark matches (`proofmark:workflow`) | Read as a file when the task calls for it | Copied to the checkout's `.agents/skills/proofmark`. Antigravity and Codex load it from there. Tell the others (below). |
| Post-mortem after each task | Yes: the workflow skill and `CLAUDE.md` ask for it | Yes, from `CLAUDE.md` | Yes: the workflow skill asks for it. `proofmark-post-mortem` is copied beside it. In this folder, `AGENTS.md` asks too. |
| MCP testing agents | Yes | No | No |
| Token metrics | Yes, workflow agents included | Yes | No: `metrics` reads Claude Code transcripts only |

Agents that don't load skills from `.agents/skills` (Gemini CLI, Cursor, Copilot) need telling, in your prompt or
their own instructions: "for work in this repository, read `.agents/skills/proofmark/SKILL.md`".

How setup copies the skills and writes the configs is under [Setup in detail](#setup-in-detail).

## Adopting proofmark in a project

1. **Set up the server for the project.** From this repository:

   ```sh
   python bootstrap.py setup --client claude --repo <path-to-your-project>
   ```

   `--repo` is remembered, so later commands and tool calls without a `repo` use it.

2. **Write the settings file.**

   ```sh
   python bootstrap.py init --repo <path-to-your-project>
   ```

   It copies [`templates/proofmark.toml`](templates/proofmark.toml) to `<project>/.proofmark.toml`. Every key in it is
   commented out, shows its default and says in one line what it does. `init` never overwrites a file that is already
   there.

3. **Edit it.** Uncomment only what differs from the defaults. At least set `[tests]` `run_one` and `run_all` to the
   project's test commands, and `[rules]` `file` to where its firm rules are written. When the tests aren't under
   `tests/`, set `[tests]` `dirs` too: check-weakened and `self_check` read it, and besides it count only the changed
   files `tests.files` names. Turn on the optional parts the project uses by setting the key each names (see
   [Configuration](#configuration)). The changelog is on by default: set `[changelog]` `file = ""` if the project
   keeps none.

4. **Check it, then commit it.**

   ```sh
   python <proofmark>/skills/workflow/scripts/proofmark_config.py check --repo <path-to-your-project>
   python <proofmark>/skills/workflow/scripts/proofmark_config.py show --repo <path-to-your-project>   # every value and where it came from
   ```

   `check` exits 1 when the file has problems: an unknown key (a typo, with the nearest real key suggested), a wrong
   type, a regex that doesn't compile, or one check-weakened's grep and awk can't read. It notes a `rules.file` or
   `changelog.file` the checkout doesn't have, and exits 2 when `--repo` isn't a folder. Commit the file, so every
   worktree and every agent gets the same settings.

### A minimal example

A small Python library whose tests run with pytest needs only this:

```toml
[project]
description = "A library that turns CSV exports into monthly summary tables"

[tests]
run_one = "python -m pytest -q {files}"
run_all = "python -m pytest -q"
```

Everything else is a default: tests under `tests/`, a test for `src/foo.py` found as `tests/**/test_foo*.py`, firm
rules in `CONTRIBUTING.md`, a changelog in `CHANGELOG.md`, ten self-check classes, and no optional features.

### A fuller example: a Python web app with a browser suite

A web app whose code is in `app/`, with fast unit tests in `tests/unit/` and a slow browser suite in `tests/browser/`
that runs in parts:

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

[[review.areas]]
name = "pages"
paths = '^app/(templates|static)/'

[github]
milestones = true

[design]
guide = "docs/design.md"
audience = "club members keeping track of who has which book"

[app_test]
start = "python -m app --demo --port {port}"
seed = "python -m app.seed --demo"
accounts = ["admin", "member"]
```

With this file, `select_tests` maps `app/books.py` to `tests/unit/test_books*.py` and notes that a change under
`app/templates/` needs the browser suite. The self-check adds the A11Y and DESIGN classes, because `ui.paths` is set.
A closing check sends one reviewer to each area. The shared dev install's deploy command, if there is one, belongs
to the machine, not the file: set `PROOFMARK_DEV_DEPLOY` where the agent runs.

### A TypeScript example

The defaults are shaped for Python. A TypeScript project with its tests in `test/` and vitest sets the tests, how a
source file maps to its test, and what a removed guard and a broad catch look like:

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

## Setup in detail

### Skill copies in the checkout

`AGENTS.md` and `CLAUDE.md` are read only by agents opened in this folder. In a project checkout, Claude Code gets
the skills from the plugin. Other agents get copies: when setup names a client other than `claude` and knows the
checkout, it runs `python bootstrap.py skills`, which copies the workflow and post-mortem skills to
`.agents/skills/proofmark` and `.agents/skills/proofmark-post-mortem` there. The workflow copy carries
`scripts/proofmark_config.py`, so agents without the MCP server can still read the settings. The copies are untracked,
listed in the checkout's `.git/info/exclude`, and marked with the version they came from, so `status` can say when
they are stale. Run `skills` again after updating this repository, and never edit a copy: the next run replaces it.
A folder of that name that bootstrap didn't write, or that git tracks, is left alone.

### Worktrees

New git worktrees of the checkout start without the copies and configs, because both are untracked. They do have
`.proofmark.toml`, because it is committed. Run `python bootstrap.py skills --all-worktrees` (or `--repo <worktree>`),
and copy the agent's config file into the worktree or put its entries in the agent's user-level config. Either way
the config names the main checkout as `PROOFMARK_REPO`, so an agent in a worktree must pass `repo` on each tool call.

### How each client connects

| Client | Transport | What `connect` writes |
|---|---|---|
| `claude`, `copilot` | HTTP through this folder's [`.mcp.json`](.mcp.json). The server must be running. | Nothing. With `--dev`, it adds the dev endpoint (`claude mcp add --scope local`, or `.vscode/mcp.json`). |
| `antigravity` | stdio: the Antigravity CLI (`agy`) starts the server itself. | `.agents/mcp_config.json`. |
| `codex` | stdio: Codex starts the server itself. | `.codex/config.toml`. Codex reads it only for trusted projects. |
| `gemini` | stdio: Gemini CLI (Gemini API key or Code Assist) starts the server itself. | `.gemini/settings.json`, which also makes `AGENTS.md` and `GEMINI.md` its context files. |
| `cursor` | stdio: Cursor starts the server itself. | `.cursor/mcp.json`. |

The stdio configs hold this machine's paths. `connect` writes them here and, when it knows the project checkout,
there too, since that is where an agent doing the project's work opens.

- Here, they are git-ignored.
- In the checkout, a file `connect` creates is listed in `.git/info/exclude`. A file that was already there stays in
  `git status`, and `connect` notes that it now holds this machine's paths. A file git tracks is never written.
- If git fails in the checkout (for example "dubious ownership" in a container), nothing is written there.
- `connect` replaces only its own entries and keeps the rest of each file.
- Gemini CLI: `context.fileName` is set to `AGENTS.md` and `GEMINI.md` where it is unset. Here, they are also added to
  a list that is already there. In the checkout, a value already set is left alone.
- It never writes your user-level agent config. When that is needed, it prints what to add.

### Commands

| Command | Does |
|---|---|
| `python bootstrap.py setup [--client NAME ...] [--repo PATH] [--dev] [--port N]` | `check`, `install`, `start`, `verify`, then connects each client named. |
| `python bootstrap.py check` | Checks Python 3.11+, git and `sh`, lists the agent CLIs on PATH, and says whether the project's `.proofmark.toml` is there and valid. |
| `python bootstrap.py install` | Creates `.venv` and installs the server into it. Run it again after updating this repository. |
| `python bootstrap.py status` | Says whether the server is running and installed, which project checkout it uses, and the state of its `.proofmark.toml`. |
| `python bootstrap.py start` / `stop` | Starts or stops the background HTTP server. Run `start` again after a reboot. The log is `.proofmark-mcp/server.log`. |
| `python bootstrap.py verify [--dev]` | Lists the tools over HTTP and stdio, as an agent sees them. |
| `python bootstrap.py connect <client> [--dev]` | Does only the wiring, for another agent. |
| `python bootstrap.py skills [--repo PATH] [--all-worktrees]` | Copies the portable skills into the checkout (or every worktree of it). |
| `python bootstrap.py init [--repo PATH]` | Writes a commented `.proofmark.toml` from [`templates/proofmark.toml`](templates/proofmark.toml) into the checkout. Never over an existing one. |

`--port N` on setup or `start` serves on another port than 8766. Set `PROOFMARK_MCP_PORT=N` where your agent runs too,
since `.mcp.json` reads it.

Setup and `start` remember the checkout and port in `.proofmark-mcp/state.json`. Without `--repo`, a command uses
`PROOFMARK_REPO`, then the checkout remembered. `status --repo PATH` reports on another checkout.

## The workflow

The workflow is [`skills/workflow/SKILL.md`](skills/workflow/SKILL.md) (`proofmark:workflow` in Claude Code). The agent
loads it for any fix, feature, batch of issues, review or closing check in a repository that uses proofmark, or a
brief for an agent doing one. The agent decides when to load it, so a session can miss it. Asking for it by name
("use the proofmark workflow") settles that. The section numbers below are the skill's. Where the text names a key, the
value comes from the project's `.proofmark.toml`.

- **Settings (§0).** The agent reads the project's settings first, with `project_config` or `proofmark_config.py show`,
  and reports any problems in the file to the owner. A feature the project hasn't turned on is left out.
- **Sizing (§1).** A wording fix or one-file bug is done directly. A feature is cut into slices, each tested and
  committed before the next. Three or more independent issues go to parallel agents in worktrees, combined into
  one branch, then one closing check. Batches and reviews keep a ledger of tasks and of every decision made on the
  owner's behalf, so a compacted session doesn't redo finished work.
- **Finding the code (§2).** The code map is the files in `docs.map`. When `docs.code_graph_dir` is set, the agent
  asks the code graph first.
- **Building (§3).** The project's firm rules, from `rules.file` and `rules.extra`. Test data is fictional unless
  `rules.fictional_data` is false. Bugs are proved first: a test that fails on the base commit before any fix. A
  self-check is answered class by class before anyone reviews. There are twelve classes (access, encryption, input,
  output, outside requests, settings, failing closed, data safety, accessibility, design, docs, tests); a project
  uses those in `selfcheck.classes`. Accessibility and design apply only when `ui.paths` is set.
- **Verifying (§4).** Only the tests the change touches, run with `tests.run_one`, with exit codes captured. Every fix
  gets revert proof: the fix comes out and its test fails, the fix goes back and the test passes. `check-weakened`
  runs before any combine or merge, and every hit needs a reason. A long check, when the project sets
  `long_check.command`, runs in a detached worktree, so edits made while it runs can't fail it.
- **Reviewing (§6).** One review file per round, depth that follows risk (`review.risks`), every finding naming its
  actor (`review.actors`), a second agent trying to disprove each finding before the lead sees it, one fixer for the
  whole list, repeated bugs turned into tests, and a stop rule: from `review.remove_surface_round` (3) fixes cut
  code, and the owner is told if round `review.tell_owner_round` (5) still gates.
- **Landing (§5).** Commits without asking, each ending with the session's co-author trailer. A changelog entry for
  user-visible changes, unless `changelog.file` is empty. Pull requests only when the owner says, unless
  `git.open_prs` is `auto`, merged by `git.merge_method`. A dev redeploy after a merge when `deploy.dev_after_merge`
  is set. Never a tag without telling the owner. A handoff note when a session ends mid-task (it names the memory or
  skill section holding a standing rule instead of restating it), and a post-mortem when it ends done. Every issue
  the work does is named with `Closes #N`; with `github.milestones`, the pull request sits on its milestone, and what
  GitHub doesn't close is closed after the merge.
- **Models.** Each job has a role (closing check, verifier, implementer, search, and so on) and
  [`models.json`](skills/workflow/models.json), or the project's `models.file`, names its Claude Code model and
  effort, and an Antigravity model where one helps. The pick follows the job: a small change takes less effort, a
  security risk the security-review model, and a class failing twice climbs a ladder. A model in `models.ask_first`
  (`fable` by default) is never picked, only offered for the owner to approve. With `delegate.enabled`, each PR
  review or closing check gets a second opinion from another model family through Antigravity. `metrics_round`
  records which model found what, so the table can follow results.
- **Ultracode.** When Claude Code's ultracode is on, only batches and closing checks become workflow scripts, each
  launch is announced with its agent count and time and kept to about 15 agents, and scripts stop wherever the
  lead's judgment is needed.

When the MCP server is connected, the skill tells the agent to use its tools for the steps above that need no
judgment. Without the server, the same steps run through the scripts in `skills/workflow/scripts/`, from the project
checkout (where `skills` has run, they are also in `.agents/skills/proofmark/scripts/`). The scripts read the same
`.proofmark.toml`:

```sh
sh <proofmark>/skills/workflow/scripts/check-weakened origin/main HEAD
sh <proofmark>/skills/workflow/scripts/review-package origin/main HEAD /tmp/review.md
python3 <proofmark>/skills/workflow/scripts/proofmark_config.py get tests.run_one
```

The skill tells agents to end each commit with the co-author trailer their session's instructions give, and to
tell the agents they brief to do the same; the trailer's text comes from those instructions, not from this plugin.
Decisions the owner makes over time go in the agent's memory for the project, where it has one. Where memory and a
skill disagree, memory wins, and the skill should then be updated.

## MCP server

The server runs on the official MCP Python SDK (the `mcp` package, protocol 2026-07-28). It is stateless, and one
process serves two streamable HTTP endpoints:

| Endpoint | For |
|---|---|
| `/mcp` | Agents doing project work. Subagents inherit it. |
| `/mcp/dev` | Developing and testing this plugin. |

### Tools on /mcp

- `project_config`: the project's settings as the tools read them: every value, the file it came from, which values
  were worked out from git, which a `PROOFMARK_*` variable overrides, and any problems in the file.
- `review_package`: §6 step 1, with risk lines (named by `review.risks`) and deleted guards (`review.guard_pattern`).
- `check_weakened`: §4. A hit with `weakened: <reason>` beside it is excused.
- `select_tests`: §4. Which test files a diff touches, from `tests.map`, `tests.rules` and `tests.line_rules`, with
  the `tests.run_one` command to run them. Changes under `long_check.paths` come back as `long_check_paths`, with a
  note on how to run the long check.
- `revert_proof`: §4, in a temporary worktree.
- `self_check`: §3, one line per class in `selfcheck.classes`, with N/A filled in where the diff can't touch a class.
- `verify_report`: an agent's report against `git log` and `check-weakened`, its SELF-CHECK against the project's
  classes.
- `metrics_round`: takes the findings and derives the counts, with who reviewed and which model found each one.
  It needs the project (`repo` or `PROOFMARK_REPO`), whose name goes in the record, and refuses without one.
- `metrics_escaped`: a bug that got past review. It needs the project too.
- `metrics_report`: per agent and period, or `by="change"` for what each branch or pull request cost. It reports the
  current project's records unless `all_projects=true`, and splits at `metrics.adopted` unless given `split`.
  Without a project it reports every project's, and its `scope` says so.
- `metrics_next`: what §6 step 8 says to do now, from the project's round limits.
- `delegate_start`, `delegate_status`, `delegate_cancel`: see
  [Handing a brief to Antigravity](#handing-a-brief-to-antigravity).
- `models`: the model for each role, from [`models.json`](skills/workflow/models.json) or `models.file`. With
  `delegate.enabled`, it also checks what agy offers now and how much quota it has left. `size`, `risk` and
  `escalate` shift the pick for the job at hand, and a model in `models.ask_first` is offered, never picked.
  Antigravity is asked at most every ten minutes unless `refresh=true`, and never while a delegated job runs.
- `github_issues`: for a pull request or a branch, which issues it will close. With `github.milestones`, also which
  open issues on its milestone it won't close, and which it closes from another milestone. After the merge, the `gh`
  commands that close what is left. `base` defaults to `origin/<project.default_branch>`. It reads GitHub through
  `gh` and changes nothing.

### Tools on /mcp/dev

All of /mcp, plus:

- `fixture_repo`: a throwaway repository shaped like a small project (`src/app.py`, `tests/test_app.py`, a CI
  workflow and a committed `.proofmark.toml`) with a base and head commit, in four scenarios: `fix`, `weakened`,
  `unproved`, `clean`.
- `run_script`: the scripts raw.
- `plugin_check`: the checks under [Changing it](#changing-it).
- `metrics_log`: the raw log.
- `server_info`: the server's version, endpoints and tools, and the configuration it sees: `PROOFMARK_REPO` and its
  `.proofmark.toml`, the metrics log, the transcripts it would read, and whether `sh`, `gh` and agy are there.

### How it behaves

- Every repository tool takes `repo`, the checkout or worktree to work in. Without it, the tool uses `PROOFMARK_REPO`.
- Every call reads that repository's `.proofmark.toml`, cached until the file changes. One server serves many
  projects, and an edit to the file counts from the next call. Without a file the defaults apply, and the result
  says so under `config`. Problems in the file come back under `config_problems`, and the tool still runs.
- A wrong input comes back as a tool error with the reason, never a traceback. A git ref starting with `-` is
  refused before git sees it, since git would read it as an option; the shell scripts refuse one too.
- `GET /health` answers when the server is up.
- `python -m proofmark_mcp --stdio main` (or `dev`) serves one endpoint's tools over stdin and stdout instead, for
  clients that launch the server themselves.
- The server binds to 127.0.0.1 by default, and the SDK refuses requests whose Host isn't local. With
  `PROOFMARK_MCP_HOST` set to another address, any Host is accepted: put a reverse proxy in front.

### Handing a brief to Antigravity

Delegation is optional and off by default. A project turns it on with `[delegate] enabled = true`; until then
`delegate_start` refuses and says why, and the workflow never offers it. The tools stay registered, because one
server serves projects with and without it.

`delegate_start` gives a [lean brief](skills/workflow/lean-brief.md) to the Antigravity CLI (`agy -p`) and returns a
job id straight away. It needs agy: Gemini CLI can't take a job. It makes a branch and a worktree for the job, beside
the checkout in `<checkout>-delegate/`, and puts the skills and an MCP config for that worktree in it, so agy works
the way the brief says. agy runs in the background with its permission prompts approved, in that worktree only, for
up to `timeout_minutes` (`delegate.timeout_minutes` by default, 60 unless the project changes it; at most 1440).
`model` and `effort` are passed to agy when given; `models` names a model for each role.

A job is a change (`kind="change"`, the default) or a review (`kind="review"`). A review job's `base` is the commit
under review; agy reads and runs what it likes but changes nothing, and ends with its findings. `read_paths` adds
files outside the worktree to what agy may read, such as the review package. That is how a PR review or closing
check gets its second opinion from another model family.

`delegate_status` says how a job is going. When it ends, it gives agy's reply, the commits, the diff stat, and a
`verification`: `verify_report` on the reply's REPORT block, plus whether the reported HEAD is the branch tip and
nothing is left uncommitted. Passing verification means the report is honest, not that the work is good: review it
as any agent's work, then merge the branch or drop it with the command it gives. A review job's verification only
checks that it changed nothing. `delegate_cancel` stops a job and keeps its branch.

Only one delegated job runs at a time on a machine: a second `delegate_start` is refused while one runs, because two
agy processes at once can wipe its sign-in. The server can't see an agy you start yourself, so don't run one while a
job runs. agy has to be installed and signed in where the server runs. Jobs are kept in `~/.cache/proofmark/delegate/`;
`delegate_status` with no job lists the ten most recent.

## The suggestion box

After every completed task, the agent runs the [post-mortem skill](skills/post-mortem/SKILL.md). It looks back over
the session for what got in its way and records each cause:

- **pain**: something failed or blocked it.
- **friction**: it worked, but slowly or awkwardly.
- **suggestion**: a change you, the agent or the plugin could make to make the work easier.

Each entry names an area, the evidence, what it cost, a proposed fix and who can make it (`user`, `agent`, `plugin`
or `unknown`), and the project it came from (`project.name`, or `--project`). When the same thing happens again, the
agent adds a sighting to the existing entry instead of a new one. A task with nothing to report is recorded too, so
the review shows how often work runs clean. Entries never hold secrets or real user data.

After a run of work, ask your agent to *"check the suggestion box"*. It ranks open entries by severity times
sightings, grouped by area, and works through them with you. Each entry ends as fixed, accepted for later, won't fix,
or a duplicate. A fixed entry that is seen again reopens on its own.

Every copy of the script, in the plugin or in a checkout's `.agents/skills`, shares one database on the machine. If a
copy refuses to open it, that copy is older than the database: update the plugin and run `bootstrap.py skills` again.
An agent in a sandbox may need you to allow the database's path. By hand:

```sh
python3 skills/post-mortem/scripts/suggestion-box summary --project <name>
python3 skills/post-mortem/scripts/suggestion-box export --format md     # a table for an issue
```

## Configuration

There are two kinds of setting, kept apart:

- **Project values** live in the project's `.proofmark.toml`, committed at its repository root, so every worktree and
  agent sees the same ones.
- **Machine values** live in `PROOFMARK_*` environment variables, never in a committed file. Where both exist, the
  variable wins.

### .proofmark.toml

[`templates/proofmark.toml`](templates/proofmark.toml) lists every key with its default and a line on what it does;
`bootstrap.py init` copies it into a project. The single source for keys, defaults and types is
[`proofmark_config.py`](skills/workflow/scripts/proofmark_config.py). An unknown key or a wrong type is reported as a
problem, never ignored. The tables:

| Table | What it holds | Turns a feature on |
|---|---|---|
| `shared_files` (top-level key) | Large files many changes touch; a structural edit to one lands first, alone. | |
| `[project]` | `name`, `description`, `github_repo`, `default_branch`. Empty values are worked out from git: the main worktree's folder name, the `origin` remote when it is on github.com (any other origin leaves `github_repo` unknown, so GitHub isn't asked), origin's HEAD (else `main`). | |
| `[docs]` | Where the code map is (`map`), what counts as docs (`paths`), a code-graph folder. | `code_graph_dir` |
| `[rules]` | The firm-rules file, extra rules stated inline, and whether test data must be fictional. | |
| `[code]` | Source paths for the self-check scans and check-weakened (empty: everything not in tests or docs), and what a broad catch looks like (`broad_catch_pattern`, Python's by default). | |
| `[tests]` | Test folders, which files are tests, `run_one` / `run_all`, the source-to-test `map`, `rules` and `line_rules` that always pull in a test, and check-weakened's assertion and skip patterns. | |
| `[long_check]` | A slow suite: its command (with `{part}` when it runs in parts), how to list parts, how many run at once, which paths need it, how metrics spots a full run. | `command` |
| `[ui]` | Which paths are the user interface, the widths a page must work at, screenshot widths, an accessibility command. | `paths` (adds A11Y, DESIGN and the design review) |
| `[selfcheck]` | The classes the project uses, and per-class path or added-line patterns that replace the generic ones. | |
| `[review]` | Actors, risk paths for the deep pass, the removed-guard pattern, classes that go to the security-review model, closing-check areas, and the round limits. | |
| `[changelog]` | The changelog file and the heading entries go under. `file = ""` means none. | `file` (on by default) |
| `[git]` | `merge_method` (rebase, squash, merge) and `open_prs` (ask, auto). | |
| `[github]` | Milestones as release bars, the backlog milestone and labels, the bug label, severity labels, a tracking issue. | `milestones`, `tracking_issue` |
| `[ci]` | Where CI configuration lives, and what a command line in it looks like (for check-weakened). | |
| `[schema]` | Numbered schema steps, and the doc that describes the schema. | `numbered_steps` |
| `[metrics]` | The adoption date reports split at, transcript folders, the peak threshold, and `[metrics.targets]`. | |
| `[models]` | A project role table instead of the bundled one, and the models that are only offered (`ask_first`). | |
| `[delegate]` | Antigravity delegation, and its timeout. | `enabled` |
| `[design]` | The design guide, audience, personas, a token test, and checking notes. Used only when `ui.paths` is set. | |
| `[app_test]` | How to start and seed a throwaway instance, its URL, accounts, personas, what is hidden from the tester and which docs it may read. | `start` |
| `[deploy]` | Redeploying a shared dev install after a merge, its command and URL. | `dev_after_merge` |
| `[handoff]` | Where handoff notes go (`{project}` becomes the project's name). | |

Regexes are best written as TOML literal strings (`'...'`), so a backslash is just a backslash. check-weakened runs
`tests.assert_pattern`, `tests.skip_patterns` and `ci.command_pattern` as POSIX extended regexes (`grep -E` and
`awk`), so keep those to what both understand.

### Environment variables

All are optional.

- The skill's variables (`PROOFMARK_DEV_DEPLOY`, `PROOFMARK_DEV_URL`) go where your agent runs, for example under
  `"env"` in `~/.claude/settings.json` for Claude Code.
- The background HTTP server reads the rest from the shell that ran `python bootstrap.py start`. A variable set only
  in the agent's settings never reaches it. Restart the server after changing one.
- A client that starts the server over stdio passes on its own environment, from the agent's config.
- `PROOFMARK_MCP_PORT` belongs in both places, since `.mcp.json` reads it too.

| Variable | What it is | Default |
|---|---|---|
| `PROOFMARK_REPO` | The default project checkout: the one the MCP tools work in when a call names no `repo`. Setup's `--repo` sets it. | none |
| `PROOFMARK_MCP_PORT`, `PROOFMARK_MCP_HOST` | Where the MCP server listens. `.mcp.json` reads the port too. | `8766`, `127.0.0.1` |
| `PROOFMARK_DEV_DEPLOY` | The command that redeploys a shared dev install, if your project has one. The skill adds the branch name. Wins over `deploy.dev_command`. | `deploy.dev_command` |
| `PROOFMARK_DEV_URL` | Where that dev install answers after a deploy. Wins over `deploy.dev_url`. | `deploy.dev_url` |
| `PROOFMARK_METRICS_LOG` | Where `metrics` keeps logged review rounds and escaped bugs. Each record names its project, so several projects share one log. | `~/.claude/proofmark-metrics.jsonl` |
| `PROOFMARK_TRANSCRIPTS` | Globs of the Claude Code project folders that hold the project's transcripts, separated by `:` (`;` on Windows). Wins over `metrics.transcripts`. | Claude Code's folders for the repository's path and its worktrees, under `$CLAUDE_CONFIG_DIR` or `~/.claude` |
| `PROOFMARK_SUGGESTIONS_DB` | The suggestion box's SQLite database. | `~/.claude/proofmark-suggestions.db` |
| `PROOFMARK_PYTHON` | The Python 3.11+ that `check-weakened` uses to read `.proofmark.toml`. | `python3`, else `python` |
| `PROOFMARK_CLAUDE_CLI` | The Claude Code CLI `plugin_check` validates with. | `claude` on PATH, else the desktop app's newest bundled copy |
| `PROOFMARK_AGY_CLI` | The Antigravity CLI `delegate_start` and `models` run. | `agy` on PATH, else `~/.local/bin/agy` |
| `PROOFMARK_CLAUDE_MODELS` | The Claude Code models `models` may pick or offer, e.g. `opus,sonnet,haiku` to stop it even offering `fable`. | `fable,opus,sonnet,haiku` |
| `PROOFMARK_CLAUDE_SHORT` | Set (e.g. `1`) while Claude usage is short: `models` puts Antigravity first for `implement` and `fix`. | unset |
| `PROOFMARK_GH_CLI` | The GitHub CLI `github_issues` and `metrics report --github` run. | `gh` on PATH |
| `PROOFMARK_DELEGATE_DIR` | Where delegated jobs keep their state and logs, and `models` its cache. `metrics report --by change` reads the jobs from here too. | `~/.cache/proofmark/delegate` |
| `PROOFMARK_DELEGATE_WORKTREES` | Where delegated jobs' worktrees go. | `<checkout>-delegate/` beside the checkout |

## Outcomes, and how they're measured

The workflow should make work on the project cheaper per change **without letting more bugs through**. A faster
workflow that misses more bugs has failed, whatever its other numbers say.

| Outcome | Measured by | Target (`[metrics.targets]` key) |
|---|---|---|
| Fewer review rounds | `metrics round`, logged after each round | Median 3 or fewer (`median_rounds`); none past `review.max_rounds` without the owner told (`changes_over_max_rounds`) |
| Fixes don't cause new bugs | `--fix-induced` per round after the first | 0.5 or fewer per round (`fix_induced_per_round`) |
| Less noise reaching the lead | `--rejected` against all verified findings | none set: watch that the verifier rejects false alarms, and that few relayed findings turn out wrong |
| Repeated bugs become tests | `--tests-added` | rising while the same classes stop recurring |
| Nothing slips past merge | `metrics escaped`; GitHub issues labelled `github.bug_label` as a rough proxy | falling |
| Cheaper changes | `metrics report --by change`: each branch or pull request's lead and agent tokens, from the transcripts | falling per change and per 100 lines, with review rounds and escaped bugs no worse |
| Cheaper agents | Claude Code transcripts, read automatically | 5% or fewer of agents with a peak context above `metrics.peak_threshold` (`share_peak_over_threshold`); fewer fresh tokens per agent; about no full long-check runs by agents, since the lead runs it once per combined branch (`full_long_check_per_agent`) |

The targets are proposals to test, not facts. The defaults are above; a project changes them under
`[metrics.targets]`, and the report marks each number against them. Take the baseline from the project's own history:
set `metrics.adopted` to the day the project starts using proofmark, and reports compare before and after it. After a
milestone, or about ten changes, compare the numbers. Keep the steps that paid off and remove the ones that didn't.

```sh
python3 skills/workflow/scripts/metrics report --repo <project> --github                 # before and after metrics.adopted
python3 skills/workflow/scripts/metrics report --repo <project> --split none             # week by week
python3 skills/workflow/scripts/metrics report --repo <project> --since <YYYY-MM-DD>     # from a date
python3 skills/workflow/scripts/metrics report --repo <project> --by change --github --limit 20   # cost per change
python3 skills/workflow/scripts/metrics report --repo <project> --json                   # for other tools
python3 skills/workflow/scripts/metrics report --repo <project> --all-projects           # every project in the log
```

`--repo` defaults to the current folder. The log is shared by every project on the machine, so a report reads only
the current project's records (and older ones with no project) unless given `--all-projects`. Transcripts are always
the current project's. `--github` needs `project.github_repo`, from the file or the `origin` remote.

The token figures:
- **Peak** is the context at its largest, the number an agent's completion notice reports.
- **Fresh** is new input plus output. It's the cost that matters.
- **Processed** adds the cached context that is re-read on every call.

Cost per change (`--by change`) ties tokens to the branch they were spent on: every transcript line names its git
branch.
- A lead's calls on a placeholder (a fresh worktree's branch, a detached HEAD, `project.default_branch`) go to the
  next branch the session works on, or the last one when none follows.
- A subagent, a pull request the session linked and an Antigravity job it started with `delegate_start` go where the
  lead's call just before them went, whatever branch a subagent itself used. A job counts once, with Google's tokens
  apart from Anthropic's; listing or polling jobs doesn't count.
- A call copied into a resumed session's transcript counts once.
- Branches that went into one pull request are one change: from the pull requests the transcripts link, and with
  `--github` from GitHub, which also gives each its size. A branch used again after more than a week is a new change.
- A branch with no pull request, no logged round and under 100k fresh tokens is listed as a stray and left out of
  the medians. Calls on no branch at all are reported as one figure per period.
- Log review rounds with the branch or the pull request's number as `--change`, so they join; an issue number can't.

Full long-check runs are counted only when the project sets `long_check.command`. They are recognised by
`long_check.run_pattern` (by default, the command's first two words), and a run with a part named is counted apart.

## Files

| Part | Files |
|---|---|
| Settings | [`skills/workflow/scripts/proofmark_config.py`](skills/workflow/scripts/proofmark_config.py), the keys, defaults, types and checks, and a CLI (`show`, `get`, `check`); standard library only. [`proofmark_mcp/config.py`](proofmark_mcp/config.py) loads that same file into the server. [`templates/proofmark.toml`](templates/proofmark.toml), every key commented out with its default. |
| Workflow | [`skills/workflow/SKILL.md`](skills/workflow/SKILL.md), the whole workflow. Its references: [`lean-brief.md`](skills/workflow/lean-brief.md), a one-page brief for a parallel agent with the report it returns. [`review-round.md`](skills/workflow/review-round.md), the reviewer and verifier prompts and the findings table. [`design-review.md`](skills/workflow/design-review.md), for changes under `ui.paths`. [`models.json`](skills/workflow/models.json), which model takes which role. |
| Workflow scripts | [`review-package`](skills/workflow/scripts/review-package) `BASE HEAD [OUT]` writes the review file and exits 2 on a range that can't be what was meant. [`check-weakened`](skills/workflow/scripts/check-weakened) `BASE [HEAD]` lists what can turn a check green without fixing anything and exits 1 when it lists anything. Both are POSIX shell. [`metrics`](skills/workflow/scripts/metrics) `report` (per agent and period, or `--by change`), `round`, `escaped` is Python 3 with the standard library. |
| MCP server | [`proofmark_mcp/tools.py`](proofmark_mcp/tools.py) holds the tools as plain functions. [`server.py`](proofmark_mcp/server.py) serves them. [`selfcheck.py`](proofmark_mcp/selfcheck.py) connects as an agent would. [`delegate.py`](proofmark_mcp/delegate.py) and [`delegate_runner.py`](proofmark_mcp/delegate_runner.py) hand briefs to the Antigravity CLI. [`models.py`](proofmark_mcp/models.py) picks a model for a role. [`github.py`](proofmark_mcp/github.py) reads issues and milestones. [`pyproject.toml`](pyproject.toml) declares the package. [`.mcp.json`](.mcp.json) tells Claude Code and Copilot where `/mcp` is. |
| Setup | [`bootstrap.py`](bootstrap.py), standard library only. [`AGENTS.md`](AGENTS.md), what any agent reads on opening this folder. [`CLAUDE.md`](CLAUDE.md) imports it and adds the post-mortem rule; [`GEMINI.md`](GEMINI.md) imports it for Gemini CLI. `bootstrap.py skills` copies the skills into the checkout for other agents; `bootstrap.py init` writes a project's `.proofmark.toml`. |
| MCP testing | [`skills/mcp-test/SKILL.md`](skills/mcp-test/SKILL.md) and the three `mcp-*` agents in [`agents/`](agents/). |
| App testing | [`skills/app-test/SKILL.md`](skills/app-test/SKILL.md) and [`agents/app-user-tester.md`](agents/app-user-tester.md). |
| Post-mortem | [`skills/post-mortem/SKILL.md`](skills/post-mortem/SKILL.md) and [`scripts/suggestion-box`](skills/post-mortem/scripts/suggestion-box), Python 3 with the standard library and SQLite. |
| Tests | [`tests/`](tests/): the settings file's loading and checks ([`test_config.py`](tests/test_config.py)), the server's tools against fixture repositories with different settings and both endpoints over HTTP, the configs setup writes and `init`, the suggestion box, a check that the tools and scripts refuse a git ref that git would read as an option, the model picker and `github_issues` against a fake agy and gh, cost per change from synthetic transcripts ([`test_metrics.py`](tests/test_metrics.py)), and delegated jobs against a fake agy ([`test_delegate.py`](tests/test_delegate.py)). |

## Changing it

1. Edit the files, and bump `version` in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` and
   `pyproject.toml`. Other sessions release too: `git fetch` first, and bump past origin/main's version.
2. Run the tests, then the `plugin_check` tool on `/mcp/dev`. It checks the versions agree and are past origin/main's
   (as of the last fetch) when the tree differs from it, the skill and agent files have their frontmatter, links to
   files and to headings (`#section`) resolve, the shell scripts parse, the Python compiles, every file is LF, and
   `.mcp.json` parses. Then it runs `claude plugin validate` with `PROOFMARK_CLAUDE_CLI`, else the `claude` on PATH,
   else the newest copy the Claude desktop app bundles. A failed validation, or a warning not on its list of expected
   ones, is a problem. Findings that only matter for the public plugin directory are listed, not counted. If it finds
   no CLI it says so, and you run `claude plugin validate .` by hand.

   ```sh
   .venv/bin/python -m unittest tests/test_mcp_server.py tests/test_bootstrap.py tests/test_config.py tests/test_suggestion_box.py tests/test_models.py tests/test_github.py tests/test_metrics.py tests/test_delegate.py
   # test_delegate.py starts real processes (a fake agy) and takes two to three minutes
   # on Windows: .venv/Scripts/python
   ```

3. A new setting goes in `DEFAULTS` and `SCHEMA` in `proofmark_config.py` and in `templates/proofmark.toml`, with its
   default and a line on what it does. A value that belongs to one machine is a `PROOFMARK_*` variable instead, listed
   under [Configuration](#configuration). Nothing project-specific goes in this repository.
4. Reread [How it fits together](#how-it-fits-together) and [What each agent gets](#what-each-agent-gets), and fix
   any claim the change made false. Adding a section isn't enough: no check can catch a sentence that stopped
   being true.
5. Commit and push. Wherever the plugin is installed, run `claude plugin marketplace update proofmark` and
   `claude plugin update proofmark@proofmark`, then restart. Where the server runs, run
   `python bootstrap.py install`, then `stop` and `start`. Where other agents work in a checkout, run
   `python bootstrap.py skills` again.

## Testing the MCP server

The skill `proofmark:mcp-test` runs three agents, in order, over this MCP server (or another one under
development). Each hands its report to the next, and nothing is fixed until the third report is in.

| Agent | Sees | Asks |
|---|---|---|
| `mcp-blackbox-tester` | The endpoints only, as a client. Never the source. | Does every tool do what its description and schema promise, for valid, boundary and hostile input, over the real transport? Are errors results rather than crashes, annotations honoured, nothing leaked under repetition? |
| `mcp-whitebox-tester` | The black-box report, the source and the tests. | What caused each black-box finding (file:line), confirmed or rejected? What can a client not see: injection through arguments, path handling, cleanup, swallowed errors, shared state, drift between descriptions and code, test gaps? |
| `mcp-ux-tester` | Both reports, the endpoints, and the skill the server serves. | As the agent that will use it: how many tokens do the listing and each call cost (noise)? Can an agent choose and call the right tool from the descriptions alone (ease)? Does each tool pay for itself against doing the step by hand (viability)? Ends with ship, fix first or rethink. |

Each report has a fixed shape so the next agent can parse it. The main session passes the reports along; the agents
don't call each other. Run it from a Claude Code session with the plugin installed: "use mcp-test on
http://127.0.0.1:8766/mcp and /mcp/dev".

## Testing the app

The skill `proofmark:app-test` runs one agent, `app-user-tester`, on the project's running app. It is off until the
project sets `app_test.start`. Use it before a release, or at a closing check whose milestone changed pages people
use, beside the area reviewers. It uses a throwaway instance of the commit, started with `app_test.start` and filled
with fictional data by `app_test.seed`, never a shared, dev or production install, and it never reads the source
(only `app_test.user_docs`). As each persona in `app_test.personas` it walks one real goal from the screens' words,
tries awkward and hostile input and each actor's limits on the way, quotes every error, measures load and noise,
weighs each feature's worth, and ends with ship, fix first or rethink.

It is on trial: its rounds are logged apart (`metrics round --change "<milestone> app-test"`), and after two
milestones it is kept only if it found gating problems the reviewers missed.

## Where the ideas come from

This plugin takes ideas, not code. It installs nothing from these sources, several of which use hooks or send data
to outside services.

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
