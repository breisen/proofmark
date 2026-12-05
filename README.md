# ratchet

How Claude, and other coding agents, work on [Sanguity](https://github.com/sanguity/sanguity): taking an issue to a
merged change with as few wasted tokens and review rounds as possible, without shipping the kinds of bugs Sanguity's
reviews have found before.

It is a Claude Code plugin with skills and agents, plus an MCP server that any MCP-capable agent can use. To get
started, clone it, open it in your agent and say *"set this project up"*. See [Getting started](#getting-started).

## How it fits together

There are four parts. Each feeds the next.

```mermaid
flowchart LR
  S["Skills<br/>how the work is done"] --> T["MCP server<br/>does the mechanical steps"]
  T --> M["Metrics<br/>does it pay?"]
  S --> P["Post-mortem<br/>what got in the way"]
  M --> R["Owner review"]
  P --> R
  R -->|"changes to skills, tools, settings"| S
```

- **Skills** are instructions an agent loads when a task matches. The [workflow skill](skills/workflow/SKILL.md) is
  the path from issue to merge: sizing, firm rules, a self-check, tests that bite, review rounds that converge, and
  landing. They guide, but they don't enforce: the checks that must always hold live in Sanguity's own tests and CI.
- **The MCP server** does the steps that need no judgment, so an agent calls a tool instead of reading a passage and
  running a command. The [determinism audit](DeterminismAudit.md) decided which steps those are. It says which
  model takes which job, can hand a brief or a review to the Antigravity CLI (`agy`, on a Google AI Pro plan) and
  check what comes back, and sets the issues a pull request closes against its milestone.
- **Metrics** read Claude Code's transcripts (its workflow agents' too), delegated Antigravity jobs' results and a log
  of review rounds to show whether the workflow makes changes cheaper without letting more bugs through, per agent
  and per change.
- **The post-mortem** runs after every task. It records what got in the agent's way in the suggestion box, which the
  owner reviews with an agent after a run of work.

Nothing here changes the Sanguity repository's tracked files. The tools read its git history, and `revert_proof`
works in a temporary worktree it removes afterwards. `delegate_start` adds a branch and a worktree for each job (see
[Handing a brief to Antigravity](#handing-a-brief-to-antigravity)). Outside this repository's own folder, the tools
write only a review file in the temp folder, the metrics log, the suggestion-box database, and delegated jobs' state
and the models cache. `github_issues` reads GitHub and changes nothing there.
For agents other than Claude Code, `bootstrap.py` also puts the skills and MCP configs in the checkout as untracked
files, and lists the ones it creates in the checkout's `.git/info/exclude` (see
[Setup in detail](#setup-in-detail)). `delegate_start` does the same in each job's worktree.

## Getting started

**Any agent.** Clone this repository, open it in your coding agent and say *"set this project up"*. The agent reads
[`AGENTS.md`](AGENTS.md), or [`CLAUDE.md`](CLAUDE.md) in Claude Code, and runs [`bootstrap.py`](bootstrap.py)
naming itself. By hand:

```sh
python bootstrap.py setup --client claude --repo ~/work/sanguity    # or antigravity, copilot, codex, gemini, cursor
```

The Antigravity CLI (`agy`) is the client for a Google AI Pro plan: name it `antigravity`, even though it runs
Gemini. `gemini` is Gemini CLI, for a Gemini API key or Gemini Code Assist.

Setup needs Python 3.11 or later, git and `sh`. On Windows, Git for Windows provides `sh`. Setup creates `.venv`,
installs the server and its dependencies from PyPI, starts the server in the background on http://127.0.0.1:8765,
connects to it the way an agent would, and wires up each `--client`. It is safe to run again.

**Claude Code: also install the plugin.** Setup gives you the server. The skills and the testing agents reach Claude
Code sessions in other folders, such as a Sanguity checkout, only through the plugin:

```sh
claude plugin marketplace add sanguity/ratchet
claude plugin install ratchet@ratchet
```

The repository is private, so fetching it needs GitHub access (`gh auth login` or a git credential). Restart Claude
Code afterwards. The plugin's `.mcp.json` points at the server setup started, so keep it running.

### What each agent gets

| | Claude Code, plugin installed | Claude Code in this folder, no plugin | Antigravity, Codex, Gemini CLI, Cursor, Copilot |
|---|---|---|---|
| MCP tools | Yes, over HTTP while the server runs | Yes, from the project's `.mcp.json` | Yes. Copilot reads `.mcp.json` here. Setup writes the others' configs here and in the Sanguity checkout. |
| Workflow skill | Loaded when a Sanguity task matches | Read as a file when the task calls for it | Copied to the checkout's `.agents/skills`. Antigravity and Codex load it from there. Tell the others (below). |
| Post-mortem after each task | Yes: the workflow skill and `CLAUDE.md` ask for it | Yes, from `CLAUDE.md` | Yes: the workflow skill asks for it. `sanguity-post-mortem` is copied beside it. In this folder, `AGENTS.md` asks too. |
| MCP testing agents | Yes | No | No |
| Token metrics | Yes, workflow agents included | Yes | No: `metrics` reads Claude Code transcripts only |

Agents that don't load skills from `.agents/skills` (Gemini CLI, Cursor, Copilot) need telling, in your prompt or
their own instructions: "for Sanguity work, read `.agents/skills/ratchet/SKILL.md`".

How setup copies the skills and writes the configs is under [Setup in detail](#setup-in-detail).

## Setup in detail

### Skill copies in the checkout

`AGENTS.md` and `CLAUDE.md` are read only by agents opened in this folder. In a Sanguity checkout, Claude Code gets
the skills from the plugin. Other agents get copies: when setup names a client other than `claude` and knows the
checkout, it runs `python bootstrap.py skills`, which copies the workflow and post-mortem skills to
`.agents/skills/ratchet` and `.agents/skills/sanguity-post-mortem` there. The copies are untracked, listed
in the checkout's `.git/info/exclude`, and marked with the version they came from, so `status` can say when they
are stale. Run `skills` again after updating this repository, and never edit a copy: the next run replaces it. A
folder of that name that bootstrap didn't write, or that git tracks, is left alone.

### Worktrees

New git worktrees of the checkout start without the copies and configs, because both are untracked. Run
`python bootstrap.py skills --all-worktrees` (or `--repo <worktree>`), and copy the agent's config file into the
worktree or put its entries in the agent's user-level config. Either way the config names the main checkout as
`RATCHET_REPO`, so an agent in a worktree must pass `repo` on each tool call.

### How each client connects

| Client | Transport | What `connect` writes |
|---|---|---|
| `claude`, `copilot` | HTTP through the project's [`.mcp.json`](.mcp.json). The server must be running. | Nothing. With `--dev`, it adds the dev endpoint (`claude mcp add --scope local`, or `.vscode/mcp.json`). |
| `antigravity` | stdio: the Antigravity CLI (`agy`, Google AI Pro) starts the server itself. | `.agents/mcp_config.json`. |
| `codex` | stdio: Codex starts the server itself. | `.codex/config.toml`. Codex reads it only for trusted projects. |
| `gemini` | stdio: Gemini CLI (Gemini API key or Code Assist) starts the server itself. | `.gemini/settings.json`, which also makes `AGENTS.md` and `GEMINI.md` its context files. |
| `cursor` | stdio: Cursor starts the server itself. | `.cursor/mcp.json`. |

The stdio configs hold this machine's paths. `connect` writes them here and, when it knows the Sanguity checkout,
there too, since that is where an agent doing Sanguity work opens.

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
| `python bootstrap.py check` | Checks Python 3.11+, git and `sh`, and lists the agent CLIs on PATH. |
| `python bootstrap.py install` | Creates `.venv` and installs the server into it. Run it again after updating this repository. |
| `python bootstrap.py status` | Says whether the server is running and installed, and which Sanguity checkout it uses. |
| `python bootstrap.py start` / `stop` | Starts or stops the background HTTP server. Run `start` again after a reboot. The log is `.ratchet-mcp/server.log`. |
| `python bootstrap.py verify [--dev]` | Lists the tools over HTTP and stdio, as an agent sees them. |
| `python bootstrap.py connect <client> [--dev]` | Does only the wiring, for another agent. |
| `python bootstrap.py skills [--repo PATH] [--all-worktrees]` | Copies the portable skills into the checkout (or every worktree of it). |

`--port N` on setup or `start` serves on another port than 8765. Set `RATCHET_MCP_PORT=N` where your agent runs too,
since `.mcp.json` reads it.

Setup and `start` remember the checkout and port in `.ratchet-mcp/state.json`. Without `--repo`, a command uses
`RATCHET_REPO`, then the checkout remembered, then a sibling folder named `sanguity` if it is a git checkout.
`status --repo PATH` reports on another checkout.

## The workflow

The workflow is [`skills/workflow/SKILL.md`](skills/workflow/SKILL.md). The agent loads it for any Sanguity
fix, feature, batch of issues, review or closing check, or a brief for an agent doing one. The agent decides when to
load it, so a session can miss it. Asking for it by name ("use the Sanguity workflow") settles that. The section
numbers below are the skill's.

- **Sizing (§1).** A wording fix or one-file bug is done directly. A feature is cut into slices, each tested and
  committed before the next. Three or more independent issues go to parallel agents in worktrees, combined into
  one branch, then one closing check. Batches and reviews keep a ledger of tasks and of every decision made on the
  owner's behalf, so a compacted session doesn't redo finished work.
- **Building (§3).** Sanguity's firm rules from CONTRIBUTING.md, repeated as reminders. Bugs are proved first: a
  test that fails on the base commit before any fix. A twelve-class self-check (access, encryption, input, output,
  outside requests, settings, failing closed, data safety, accessibility, design, words, tests) is answered class
  by class before anyone reviews.
- **Verifying (§4).** Only the tests the change touches, with exit codes captured. Every fix gets revert proof:
  the fix comes out and its test fails, the fix goes back and the test passes. `check-weakened` runs before any
  combine or merge, and every hit needs a reason. A long browser check runs in a detached worktree, so edits made
  while it runs can't fail it.
- **Reviewing (§6).** One review file per round, depth that follows risk, every finding naming its actor, a
  second agent trying to disprove each finding before the lead sees it, one fixer for the whole list, repeated bugs
  turned into tests, and a stop rule: after three rounds cut code, and tell the owner if round five still gates.
- **Landing (§5).** Commits without asking, each ending with the session's co-author trailer, a changelog entry for user-visible changes, pull requests and dev
  redeploys only when the owner says, never a tag without telling the owner, a handoff note when a session ends
  mid-task (it names the memory or skill section holding a standing rule instead of restating it), and a post-mortem when it ends done. Issues and milestones: every issue the work does is named with
  `Closes #N`, the pull request sits on its milestone, and what GitHub doesn't close is closed after the merge.
- **Models.** Each job has a role (closing check, verifier, implementer, search, and so on) and
  [`models.json`](skills/workflow/models.json) names its Claude Code model and effort, and an Antigravity model where
  one helps. The pick follows the job: a small change takes less effort, a security risk the security-review
  model, and a class failing twice climbs a ladder. Fable is never picked, only offered (`ask_first`) for the owner
  to approve. Each PR review or closing check gets a second opinion from another model family through Antigravity,
  and `metrics_round` records which model found what, so the table can follow results.
- **Ultracode.** When Claude Code's ultracode is on, only batches and closing checks become workflow scripts, each
  launch is announced with its agent count and time and kept to about 15 agents, and scripts stop wherever the
  lead's judgment is needed.

When the MCP server is connected, the skill tells the agent to use its tools for the steps above that need no
judgment. Without the server, the same steps run through the scripts in `skills/workflow/scripts/`, from a Sanguity
checkout (where `skills` has run, they are also in `.agents/skills/ratchet/scripts/`):

```sh
sh <ratchet>/skills/workflow/scripts/check-weakened origin/main HEAD
sh <ratchet>/skills/workflow/scripts/review-package origin/main HEAD /tmp/review.md
```

The skill tells agents to end each commit with the co-author trailer their session's instructions give, and to
tell the agents they brief to do the same; the trailer's text comes from those instructions, not from this plugin. Decisions the owner
makes over time go in the agent's memory for the project, where it has one. Where memory and a skill disagree,
memory wins, and the skill should then be updated.

## MCP server

The server runs on the official MCP Python SDK (the `mcp` package, protocol 2026-07-28). It is stateless, and one
process serves two streamable HTTP endpoints:

| Endpoint | For |
|---|---|
| `/mcp` | Agents doing Sanguity work. Subagents inherit it. |
| `/mcp/dev` | Developing and testing this plugin. |

### Tools on /mcp

- `review_package`: §6 step 1, with risk lines and deleted guards.
- `check_weakened`: §4. A hit with `weakened: <reason>` beside it is excused.
- `select_tests`: §4, the lookup table.
- `revert_proof`: §4, in a temporary worktree.
- `self_check`: §3, the twelve-class template with N/A filled in.
- `verify_report`: an agent's report against `git log` and `check-weakened`.
- `metrics_round`: takes the findings and derives the counts, with who reviewed and which model found each one.
- `metrics_escaped`
- `metrics_report`: per agent and period, or `by="change"` for what each branch or pull request cost.
- `metrics_next`: what §6 step 8 says to do now.
- `delegate_start`, `delegate_status`, `delegate_cancel`: see
  [Handing a brief to Antigravity](#handing-a-brief-to-antigravity).
- `models`: the model for each role, from [`models.json`](skills/workflow/models.json), checked against what agy
  offers now and how much quota it has left. `size`, `risk` and `escalate` shift the pick for the job at hand, and
  a model under `ask_first` is offered, never picked. Antigravity is asked at most every ten minutes unless
  `refresh=true`, and never while a delegated job runs.
- `github_issues`: for a pull request or a branch, which issues it will close, which open issues on its milestone
  it won't, and which it closes from another milestone. After the merge, the `gh` commands that close what is
  left and the milestone. It reads GitHub through `gh` and changes nothing.

### Tools on /mcp/dev

All of /mcp, plus:

- `fixture_repo`: a throwaway repository with a base and head commit, in four scenarios.
- `run_script`: the scripts raw.
- `plugin_check`: the checks under [Changing it](#changing-it).
- `metrics_log`
- `audit_status`: each audit candidate and what implements it.
- `server_info`

### How it behaves

- Every repository tool takes `repo`, the checkout or worktree to work in. Without it, the tool uses `RATCHET_REPO`.
- A wrong input comes back as a tool error with the reason, never a traceback. A git ref starting with `-` is
  refused before git sees it, since git would read it as an option; the shell scripts refuse one too.
- `GET /health` answers when the server is up.
- `python -m ratchet_mcp --stdio main` (or `dev`) serves one endpoint's tools over stdin and stdout instead, for
  clients that launch the server themselves.
- The server binds to 127.0.0.1 by default, and the SDK refuses requests whose Host isn't local. With
  `RATCHET_MCP_HOST` set to another address, any Host is accepted: put a reverse proxy in front.

### Handing a brief to Antigravity

`delegate_start` gives a [lean brief](skills/workflow/lean-brief.md) to the Antigravity CLI (`agy -p`, Gemini on
your Google AI Pro plan) and returns a job id straight away. It needs agy: Gemini CLI can't take a job. It makes a
branch and a worktree for the job, beside the checkout in `<checkout>-delegate/`, and puts the skills and an MCP
config for that worktree in it, so agy works the way the brief says. agy runs in the background with its permission
prompts approved, in that worktree only, for up to `timeout_minutes` (60 by default, at most 1440). `model` and
`effort` are passed to agy when given; `models` names a model for each role.

A job is a change (`kind="change"`, the default) or a review (`kind="review"`). A review job's `base` is the commit
under review; agy reads and runs what it likes but changes nothing, and ends with its findings. `read_paths` adds
files outside the worktree to what agy may read, such as the review package. That is how a PR
review or closing check gets its second opinion from another model family.

`delegate_status` says how a job is going. When it ends, it gives agy's reply, the commits, the diff stat, and a
`verification`: `verify_report` on the reply's REPORT block, plus whether the reported HEAD is the branch tip and
nothing is left uncommitted. Passing verification means the report is honest, not that the work is good: review it
as any agent's work, then merge the branch or drop it with the command it gives. A review job's verification only
checks that it changed nothing. `delegate_cancel` stops a job and
keeps its branch.

Only one delegated job runs at a time on a machine: a second `delegate_start` is refused while one runs, because two
agy processes at once can wipe its sign-in. The server can't see an agy you start yourself, so don't run one while a
job runs. agy has to be installed and signed in, with a Google AI Pro plan, where the server runs. Jobs are kept in
`~/.cache/ratchet/delegate/`; `delegate_status` with no job lists the ten most recent.

## The suggestion box

After every completed task, the agent runs the [post-mortem skill](skills/post-mortem/SKILL.md). It looks back over
the session for what got in its way and records each cause:

- **pain**: something failed or blocked it.
- **friction**: it worked, but slowly or awkwardly.
- **suggestion**: a change you, the agent or the plugin could make to make the work easier.

Each entry names an area, the evidence, what it cost, a proposed fix and who can make it (`user`, `agent`, `plugin`
or `unknown`). When the same thing happens again, the agent adds a sighting to the existing entry instead of a new
one. A task with nothing to report is recorded too, so the review shows how often work runs clean. Entries never hold
secrets or real data.

After a run of work, ask your agent to *"check the suggestion box"*. It ranks open entries by severity times
sightings, grouped by area, and works through them with you. Each entry ends as fixed, accepted for later, won't fix,
or a duplicate. A fixed entry that is seen again reopens on its own.

Every copy of the script, in the plugin or in a checkout's `.agents/skills`, shares one database. If a copy refuses
to open it, that copy is older than the database: update the plugin and run `bootstrap.py skills` again. An agent in
a sandbox may need you to allow the database's path. By hand:

```sh
python3 skills/post-mortem/scripts/suggestion-box summary
python3 skills/post-mortem/scripts/suggestion-box export --format md     # a table for an issue
```

## Configuration

Values that belong to one machine aren't in this repository. All are optional.

- The skill's variables (`RATCHET_DEV_DEPLOY`, `RATCHET_DEV_URL`) go where your agent runs, for example under
  `"env"` in `~/.claude/settings.json` for Claude Code. Without them, the workflow skill treats the machine as having
  no dev install.
- The background HTTP server reads the rest from the shell that ran `python bootstrap.py start`. A variable set only
  in the agent's settings never reaches it. Restart the server after changing one.
- A client that starts the server over stdio passes on its own environment, from the agent's config.
- `RATCHET_MCP_PORT` belongs in both places, since `.mcp.json` reads it too.

| Variable | What it is | Default |
|---|---|---|
| `RATCHET_DEV_DEPLOY` | The command that redeploys the shared dev install. The skill adds the branch name. | none |
| `RATCHET_DEV_URL` | Where the dev install can be reached after a deploy. | none |
| `RATCHET_REPO` | The Sanguity checkout the MCP tools work in when a call names no `repo`. Setup's `--repo` sets it. | none |
| `RATCHET_MCP_PORT`, `RATCHET_MCP_HOST` | Where the MCP server listens. `.mcp.json` reads the port too. | `8765`, `127.0.0.1` |
| `RATCHET_METRICS_LOG` | Where `metrics` keeps logged review rounds and escaped bugs. | `~/.claude/sanguity-metrics.jsonl` |
| `RATCHET_TRANSCRIPTS` | A glob of the Claude Code project folders that hold Sanguity's transcripts. | `~/.claude/projects/-work-sanguity*` |
| `RATCHET_SUGGESTIONS_DB` | The suggestion box's SQLite database. | `~/.claude/ratchet-suggestions.db` |
| `RATCHET_CLAUDE_CLI` | The Claude Code CLI `plugin_check` validates with. | `claude` on PATH, else the desktop app's newest bundled copy |
| `RATCHET_AGY_CLI` | The Antigravity CLI `delegate_start` and `models` run. | `agy` on PATH, else `~/.local/bin/agy` |
| `RATCHET_CLAUDE_MODELS` | The Claude Code models `models` may pick or offer, e.g. `opus,sonnet,haiku` to stop it even offering Fable. | `fable,opus,sonnet,haiku` |
| `RATCHET_CLAUDE_SHORT` | Set (e.g. `1`) while Claude usage is short: `models` puts Antigravity first for `implement` and `fix`. | unset |
| `RATCHET_GH_CLI` | The GitHub CLI `github_issues` and `metrics report --github` run. | `gh` on PATH |
| `RATCHET_DELEGATE_DIR` | Where delegated jobs keep their state and logs, and `models` its cache. `metrics report --by change` reads the jobs from here too. | `~/.cache/ratchet/delegate` |
| `RATCHET_DELEGATE_WORKTREES` | Where delegated jobs' worktrees go. | `<checkout>-delegate/` beside the checkout |

## Outcomes, and how they're measured

The plugin should make Sanguity work cheaper per change **without letting more bugs through**. A faster workflow
that misses more safety or privacy bugs has failed, whatever its other numbers say.

| Outcome | Measured by | Before the plugin | Target |
|---|---|---|---|
| Fewer review rounds | `metrics round`, logged after each round | Redesign 6 took 14 rounds and Redesign 7 took 11, against 3 to 7 earlier (from memory; not logged) | Median 3 or fewer; none past 5 without the owner told |
| Fixes don't cause new bugs | `--fix-induced` per round after the first | not recorded | 0.5 or fewer per round |
| Less noise reaching the lead | `--rejected` against all verified findings | one closing check returned 77 gating and 256 other findings, all checked by hand | none set: watch that the verifier rejects false alarms, and that few relayed findings turn out wrong |
| Repeated bugs become tests | `--tests-added` | not recorded | rising while the same classes stop recurring |
| Nothing slips past merge | `metrics escaped`; GitHub `bug` issues as a rough proxy | 370 issues labelled `bug` by 2026-12-04 | falling |
| Cheaper changes | `metrics report --by change`: each branch or pull request's lead and agent tokens, from the transcripts | 30 changes from 2026-11-23 to 2026-12-04: median 7.5M fresh tokens per change, 458k per 100 lines changed, median 6 agents | falling per change and per 100 lines, with review rounds and escaped bugs no worse |
| Cheaper agents | Claude Code transcripts, read automatically | 1,283 agents from 2026-11-17 to 2026-12-04. Median peak context 159k tokens, 18% of agents above 300k. Median fresh tokens 168k. 0.51 full browser-check runs per agent | 5% or fewer above 300k; fewer fresh tokens per agent; about no full browser-check runs by agents (the lead runs it once per combined branch) |

The targets are proposals to test, not facts. They live in `TARGETS` at the top of the `metrics` script, and the
report marks each number against them. After a milestone, or about ten changes, compare the numbers with the
baseline. Keep the steps that paid off and remove the ones that didn't.

```sh
python3 skills/workflow/scripts/metrics report --split 2026-12-05 --github   # before and after the plugin
python3 skills/workflow/scripts/metrics report --since 2026-11-17            # week by week
python3 skills/workflow/scripts/metrics report --by change --split 2026-12-05 --github --limit 20   # cost per change
python3 skills/workflow/scripts/metrics report --json                        # for other tools
```

The token figures:
- **Peak** is the context at its largest, the number an agent's completion notice reports.
- **Fresh** is new input plus output. It's the cost that matters.
- **Processed** adds the cached context that is re-read on every call.

Cost per change (`--by change`) ties tokens to the branch they were spent on: every transcript line names its git
branch.
- A lead's calls on a placeholder (a fresh worktree's branch, a detached HEAD, main) go to the next branch the
  session works on, or the last one when none follows.
- A subagent, a pull request the session linked and an Antigravity job it started with `delegate_start` go where the
  lead's call just before them went, whatever branch a subagent itself used. A job counts once, with Google's tokens
  apart from Anthropic's; listing or polling jobs doesn't count.
- A call copied into a resumed session's transcript counts once.
- Branches that went into one pull request are one change: from the pull requests the transcripts link, and with
  `--github` from GitHub, which also gives each its size. A branch used again after more than a week is a new change.
- A branch with no pull request, no logged round and under 100k fresh tokens is listed as a stray and left out of
  the medians. Calls on no branch at all are reported as one figure per period.
- Log review rounds with the branch or the pull request's number as `--change`, so they join; an issue number can't.

## Files

| Part | Files |
|---|---|
| Workflow | [`skills/workflow/SKILL.md`](skills/workflow/SKILL.md), the whole workflow. Its references: [`lean-brief.md`](skills/workflow/lean-brief.md), a one-page brief for a parallel agent with the report it returns. [`review-round.md`](skills/workflow/review-round.md), the reviewer and verifier prompts and the findings table. [`design-review.md`](skills/workflow/design-review.md), for changes that touch pages. [`models.json`](skills/workflow/models.json), which model takes which role. |
| Workflow scripts | [`review-package`](skills/workflow/scripts/review-package) `BASE HEAD [OUT]` writes the review file and exits 2 on a range that can't be what was meant. [`check-weakened`](skills/workflow/scripts/check-weakened) `BASE [HEAD]` lists what can turn a check green without fixing anything and exits 1 when it lists anything. Both are POSIX shell. [`metrics`](skills/workflow/scripts/metrics) `report` (per agent and period, or `--by change`), `round`, `escaped` is Python 3 with the standard library. |
| MCP server | [`ratchet_mcp/tools.py`](ratchet_mcp/tools.py) holds the tools as plain functions. [`server.py`](ratchet_mcp/server.py) serves them. [`selfcheck.py`](ratchet_mcp/selfcheck.py) connects as an agent would. [`delegate.py`](ratchet_mcp/delegate.py) and [`delegate_runner.py`](ratchet_mcp/delegate_runner.py) hand briefs to the Antigravity CLI. [`models.py`](ratchet_mcp/models.py) picks a model for a role. [`github.py`](ratchet_mcp/github.py) reads issues and milestones. [`pyproject.toml`](pyproject.toml) declares the package. [`.mcp.json`](.mcp.json) tells Claude Code and Copilot where `/mcp` is. |
| Setup | [`bootstrap.py`](bootstrap.py), standard library only. [`AGENTS.md`](AGENTS.md), what any agent reads on opening this folder. [`CLAUDE.md`](CLAUDE.md) imports it and adds the post-mortem rule; [`GEMINI.md`](GEMINI.md) imports it for Gemini CLI. `bootstrap.py skills` copies the skills into the checkout for other agents. |
| MCP testing | [`skills/mcp-test/SKILL.md`](skills/mcp-test/SKILL.md) and the three `mcp-*` agents in [`agents/`](agents/). |
| App testing | [`skills/app-test/SKILL.md`](skills/app-test/SKILL.md) and [`agents/app-user-tester.md`](agents/app-user-tester.md). |
| Post-mortem | [`skills/post-mortem/SKILL.md`](skills/post-mortem/SKILL.md) and [`scripts/suggestion-box`](skills/post-mortem/scripts/suggestion-box), Python 3 with the standard library and SQLite. |
| Audit | [`DeterminismAudit.md`](DeterminismAudit.md): which instructions a machine could do, and what became of each. |
| Tests | [`tests/`](tests/): the server's tools against fixture repositories and both endpoints over HTTP, the configs setup writes, the suggestion box, a check that the tools and scripts refuse a git ref that git would read as an option, the model picker and `github_issues` against a fake agy and gh, cost per change from synthetic transcripts ([`test_metrics.py`](tests/test_metrics.py)), and delegated jobs against a fake agy ([`test_delegate.py`](tests/test_delegate.py)). |

## Changing it

1. Edit the files, and bump `version` in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` and
   `pyproject.toml`. Other sessions release too: `git fetch` first, and bump past origin/main's version.
2. Run the tests, then the `plugin_check` tool on `/mcp/dev`. It checks the versions agree and are past origin/main's
   (as of the last fetch) when the tree differs from it, the skill and agent files
   have their frontmatter, links to files and to headings (`#section`) resolve, the shell scripts parse, the Python
   compiles, every file is LF, and `.mcp.json` parses. Then it runs `claude plugin validate` with `RATCHET_CLAUDE_CLI`,
   else the `claude` on PATH, else the newest copy the Claude desktop app bundles. A failed validation, or a warning not
   on its list of expected ones, is a problem. Findings that only matter for the public plugin directory are listed, not
   counted. If it finds no CLI it says so, and you run `claude plugin validate .` by hand.

   ```sh
   .venv/bin/python -m unittest tests/test_mcp_server.py tests/test_bootstrap.py tests/test_suggestion_box.py tests/test_models.py tests/test_github.py tests/test_metrics.py tests/test_delegate.py
   # test_delegate.py starts real processes (a fake agy) and takes about a minute and a half
   # on Windows: .venv/Scripts/python
   ```

3. Reread [How it fits together](#how-it-fits-together) and [What each agent gets](#what-each-agent-gets), and fix
   any claim the change made false. Adding a section isn't enough: no check can catch a sentence that stopped
   being true.
4. Commit and push. Wherever the plugin is installed, run `claude plugin marketplace update ratchet` and
   `claude plugin update ratchet@ratchet`, then restart. Where the server runs, run
   `python bootstrap.py install`, then `stop` and `start`. Where other agents work in a checkout, run
   `python bootstrap.py skills` again.

Keep machine-specific values out: add a variable to [Configuration](#configuration) instead.

## Testing the MCP server

The skill `ratchet:mcp-test` runs three agents, in order, over this MCP server (or another one under
development). Each hands its report to the next, and nothing is fixed until the third report is in.

| Agent | Sees | Asks |
|---|---|---|
| `mcp-blackbox-tester` | The endpoints only, as a client. Never the source. | Does every tool do what its description and schema promise, for valid, boundary and hostile input, over the real transport? Are errors results rather than crashes, annotations honoured, nothing leaked under repetition? |
| `mcp-whitebox-tester` | The black-box report, the source and the tests. | What caused each black-box finding (file:line), confirmed or rejected? What can a client not see: injection through arguments, path handling, cleanup, swallowed errors, shared state, drift between descriptions and code, test gaps? |
| `mcp-ux-tester` | Both reports, the endpoints, and the skill the server serves. | As the agent that will use it: how many tokens do the listing and each call cost (noise)? Can an agent choose and call the right tool from the descriptions alone (ease)? Does each tool pay for itself against doing the step by hand (viability)? Ends with ship, fix first or rethink. |

Each report has a fixed shape so the next agent can parse it. The main session passes the reports along; the agents
don't call each other. Run it from a Claude Code session with the plugin installed: "use mcp-test on
http://127.0.0.1:8765/mcp and /mcp/dev".

## Testing the app

The skill `ratchet:app-test` runs one agent, `app-user-tester`, on Sanguity itself: before a release, or at
a closing check whose milestone changed pages people use, beside the area reviewers. It uses a throwaway install of
the commit on fictional data, never the shared dev install, and never reads the source. As five kinds of user (a
patient, a caregiver, a first-time user, someone on a phone with large text, a clinician with a share link) it walks
one real goal each from the screens' words, tries awkward and hostile input and each actor's limits on the way,
quotes every error, measures load and noise, weighs each feature's worth, and ends with ship, fix first or rethink.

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
