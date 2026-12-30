# Contributing to proofmark

Thanks for helping. This file covers working on proofmark itself: setting up, the layout, the tests, the checks
before a pull request, testing the MCP server, and how releases are made. Using proofmark in your own project is in
the [README](README.md).

## Before you start

- For anything bigger than a small fix, open an issue first (Problem / Proposal / Done when), so the approach is
  agreed before the work.
- One change per pull request.
- Security problems go through [SECURITY.md](SECURITY.md), never a public issue.
- Nothing project-specific goes in this repository: no paths, URLs, commands or names from one project or machine. A
  project's values go in its `.proofmark.toml`; a machine's go in `PROOFMARK_*` environment variables.

## Setup

You need git, Python 3.11 or later, and `sh` (on Windows, from Git for Windows). Use `python3` where `python` is
Python 2 or missing.

```sh
git clone https://github.com/breisen/proofmark.git
cd proofmark
python bootstrap.py install          # creates .venv and installs the server into it, editable
```

To use your working copy from an agent while you change it:

- `python bootstrap.py start`, then `python bootstrap.py connect claude --dev --http` (or another client) for the
  shared HTTP server with both `/mcp` and `/mcp/dev`. Restart the server (`stop`, `start`) after changing server
  code.
- Or `python bootstrap.py connect claude --dev` for a stdio entry in Claude Code's local scope.

The root [.mcp.json](.mcp.json) is the plugin's own file: it uses `${CLAUDE_PLUGIN_ROOT}`, which is set only when
Claude Code loads it as a plugin. In this folder, use the installed plugin or `connect`, not that file;
[.claude/settings.json](.claude/settings.json) turns it off for sessions opened here, where it can't start.

## Layout

| Part | Files |
|---|---|
| Settings | [proofmark_config.py](skills/gates/scripts/proofmark_config.py): the keys, defaults, types, checks, the trust store, and a CLI (`show`, `get`, `check`, `trust`); standard library only. [proofmark_mcp/config.py](proofmark_mcp/config.py) loads that same file into the server. [templates/proofmark.toml](templates/proofmark.toml) lists every key, commented out, with its default. |
| Gates | [skills/gates/SKILL.md](skills/gates/SKILL.md) (kept under 6,000 characters by `tests/test_skill.py`): which tools to run at Superpowers' "verification before completion" and "finishing a development branch", and what blocks. [models.json](skills/gates/models.json): the roles' models. |
| Scripts | [review-package](skills/gates/scripts/review-package) and [check-weakened](skills/gates/scripts/check-weakened) (POSIX shell), [metrics](skills/gates/scripts/metrics) (Python, standard library). |
| MCP server | [tools.py](proofmark_mcp/tools.py) holds most tools as plain functions; [server.py](proofmark_mcp/server.py) registers and serves them, with the token and Host checks; [delegate.py](proofmark_mcp/delegate.py) and [delegate_runner.py](proofmark_mcp/delegate_runner.py) hand briefs to agy; [models.py](proofmark_mcp/models.py) picks a model for a role; [github.py](proofmark_mcp/github.py) reads issues and milestones; [trust.py](proofmark_mcp/trust.py) asks the user to trust a project's file, and [approve.py](proofmark_mcp/approve.py) to approve a change to it, in the pages [ask.py](proofmark_mcp/ask.py) makes; [selfcheck.py](proofmark_mcp/selfcheck.py) connects as an agent would. |
| Packaging | [pyproject.toml](pyproject.toml), the plugin manifests in [.claude-plugin/](.claude-plugin/), and [.mcp.json](.mcp.json). The server reads `skills/`, `templates/` and the manifests from the folder above the package, so it runs from a checkout or an editable install, not from a built wheel. |
| Hooks | [hooks/route_agent.py](hooks/route_agent.py) and [hooks/routing.json](hooks/routing.json): the model-routing hook. |
| Maintainer tooling | [.claude/skills/mcp-test](.claude/skills/mcp-test/SKILL.md) and the three MCP testers in [.claude/agents/](.claude/agents/), for this repository only. |
| Setup | [bootstrap.py](bootstrap.py), standard library only. [AGENTS.md](AGENTS.md) is what an agent reads on opening this folder; [CLAUDE.md](CLAUDE.md) and [GEMINI.md](GEMINI.md) import it. |
| Post-mortem | [skills/post-mortem/SKILL.md](skills/post-mortem/SKILL.md) and its `suggestion-box` script (Python, SQLite). |
| App testing | [skills/app-test/SKILL.md](skills/app-test/SKILL.md) and [agents/app-user-tester.md](agents/app-user-tester.md). |
| Tests | [tests/](tests/), described below. |

## Tests

Run them with the `.venv` Python from the repository root:

```sh
.venv/bin/python tests/parallel.py                 # every test, several processes at a time
.venv/bin/python -m unittest discover -s tests     # the same tests in one process: slower
# on Windows: .venv/Scripts/python
```

The one-process run also shows a test that breaks on what another class left behind. CI does it on Linux, and the
parallel one on Windows.

| File | Covers |
|---|---|
| `test_config.py` | Loading and checking `.proofmark.toml`, the trust store and the `trust` CLI, the coverage keys. |
| `test_mcp_server.py` | The tools against fixture repositories with different settings, both endpoints over HTTP, the git-ref guard, tool annotations. About a minute and a half. |
| `test_verify_runs.py` | How `verify` runs tests: side by side, a failure again alone, progress, and stopping when the call is given up. |
| `test_approve_settings.py` | The owner's approval of one settings change: what needs it, who can give it, what it covers, and attempts to get past it. |
| `test_features.py` | `test_first`, `check_coverage`, and check-weakened's coverage-baseline hit. |
| `test_server_security.py` | The bearer token, the Host and Origin checks, and refusing a non-loopback bind without a token. |
| `test_bootstrap.py` | The configs setup writes, `init`, `trust`, and the plugin's `.mcp.json`. Two stdio-launch tests skip without uv or a `.venv`. |
| `test_suggestion_box.py`, `test_metrics.py` | The suggestion box, and cost per change from synthetic transcripts. |
| `test_manifests.py` | The Gemini CLI and Antigravity manifests: the same server, the plugin's version. |
| `test_skill.py` | The gates skill's size, rules and tool names, the plugin agents' settings and rules, and these test instructions. |
| `test_routing.py`, `test_agy_ready.py` | The hook that picks a subagent's model and agent, and whether Antigravity can take a task now. |
| `test_bash_guard.py` | The push and pull request gate with its verify receipts, and the implementers' git guard. |
| `test_weakened_ast.py` | check-weakened's Python pass and its scans of CI files. |
| `test_models.py`, `test_github.py` | The model picker and `github_issues` against a fake agy and gh. |
| `test_delegate.py` | Delegated jobs against a fake agy. It starts real processes and takes about three minutes. |

Tests point `PROOFMARK_TRUST_FILE` at a temporary store and never touch yours. The trust store keys on content, so two
tests that write the same `.proofmark.toml` text share trust: give a file meant to be untrusted its own content.

CI ([.github/workflows/tests.yml](.github/workflows/tests.yml)) runs the suite on Linux and Windows, on Python 3.11
and 3.13, for every pull request and every push to main. macOS is untested; reports of failures on it are
welcome.

## Before a pull request

1. Run the tests above.
2. Run the `plugin_check` tool on `/mcp/dev`. It checks that the three versions agree, that skill and agent files have
   their frontmatter (in a form strict YAML parsers such as Codex's accept), that links to files and headings resolve
   in the skills, agents, README and AGENTS.md, that the shell scripts parse and the Python compiles, that every file
   is LF, and that `.mcp.json` parses. Then it runs `claude plugin validate` with `PROOFMARK_CLAUDE_CLI`, else the
   `claude` on PATH, else the newest copy the Claude desktop app bundles. If it finds no CLI it says so; run `claude
   plugin validate .` by hand. Findings that only matter for the public plugin directory are listed, not counted.
3. Leave the version alone. `plugin_check` says under `release` when the version isn't past origin/main's; in a pull
   request that is expected, since the version is bumped at release. At release, `plugin_check` with `release=True`
   makes it a problem.
4. A new setting goes in `DEFAULTS` and `SCHEMA` in `proofmark_config.py` and in `templates/proofmark.toml`, with its
   default and a line on what it does. A key whose value is run as a command also goes in `COMMAND_KEYS`, so it is
   withheld until the file is trusted. A machine-specific value is a `PROOFMARK_*` variable instead, listed in the
   README's environment variables table.
5. Reread the README's [How it works](README.md#how-it-works), [What each agent gets](README.md#what-each-agent-gets)
   and [Security model](README.md#security-model), and fix any claim the change made false. Adding a section isn't
   enough: no check catches a sentence that stopped being true.
6. Add a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md) for anything a user would notice.

Every text file is LF ([.gitattributes](.gitattributes) enforces it), so the shell and Python scripts run anywhere.

## Testing the MCP server

This repository's own skill `mcp-test` runs three agents, in order, over this server (or another one under development).
Each hands its report to the next, and nothing is fixed until the third report is in.

| Agent | Sees | Asks |
|---|---|---|
| `mcp-blackbox-tester` | The endpoints only, as a client. Never the source. | Does every tool do what its description and schema promise, for valid, boundary and hostile input, over the real transport? Are errors results rather than crashes, annotations honoured, nothing leaked under repetition? |
| `mcp-whitebox-tester` | The black-box report, the source and the tests. | What caused each black-box finding (file:line)? What can a client not see: injection through arguments, path handling, cleanup, swallowed errors, shared state, drift between descriptions and code, test gaps? |
| `mcp-ux-tester` | Both reports, the endpoints, and the skill the server serves. | As the agent that will use it: how many tokens do the listing and each call cost? Can an agent choose and call the right tool from the descriptions alone? Does each tool pay for itself? Ends with ship, fix first or rethink. |

Run it from a Claude Code session in this repository, with the HTTP server running: "use mcp-test on
http://127.0.0.1:8766/mcp and /mcp/dev". A repository `fixture_repo` makes is untrusted. To test the trusted path,
start the server with `PROOFMARK_TRUST_FILE` pointing at a scratch store and trust the fixture there; never use your
own store. Test the untrusted path too.

## Releases

Maintainers release; contributors don't need to.

1. `git fetch`, then bump `version` in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `gemini-extension.json`,
   `.antigravity-plugin/plugin.json` and `pyproject.toml` together, past origin/main's. `plugin_check` checks they agree and are past it.
2. Move CHANGELOG.md's "Unreleased" lines under the new version, with the date.
3. Run the tests and `plugin_check` with `release=True`, commit, push, and tag `vX.Y.Z`.
4. Wherever the plugin is installed: `claude plugin marketplace update proofmark`, then
   `claude plugin update proofmark@proofmark`, then restart Claude Code. Where the HTTP server runs:
   `python bootstrap.py install`, then `stop` and `start`. Where other agents work in a checkout:
   `python bootstrap.py skills` again.

Semantic versioning applies to `.proofmark.toml` keys, tool names and parameters, and `PROOFMARK_*` variables. While
the version is 0.x, a minor version may break them, and the changelog says how.
