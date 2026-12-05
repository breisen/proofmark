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

You need git 2.29 or later (the repository uses SHA-256 object names), Python 3.11 or later, and `sh` (on Windows,
from Git for Windows). Use `python3` where `python` is Python 2 or missing.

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
Claude Code loads it as a plugin. In this folder, use the installed plugin or `connect`, not that file.

## Layout

| Part | Files |
|---|---|
| Settings | [proofmark_config.py](skills/workflow/scripts/proofmark_config.py): the keys, defaults, types, checks, the trust store, and a CLI (`show`, `get`, `check`, `trust`); standard library only. [proofmark_mcp/config.py](proofmark_mcp/config.py) loads that same file into the server. [templates/proofmark.toml](templates/proofmark.toml) lists every key, commented out, with its default. |
| Workflow | [skills/workflow/SKILL.md](skills/workflow/SKILL.md), the core (kept under 8,000 characters by `tests/test_skill.py`): the firm rules and a table of steps, each pointing to its section file. The sections: [settings.md](skills/workflow/settings.md), [delegation.md](skills/workflow/delegation.md), [models.md](skills/workflow/models.md), [build.md](skills/workflow/build.md), [self-check.md](skills/workflow/self-check.md), [verify.md](skills/workflow/verify.md), [land.md](skills/workflow/land.md), [review-rounds.md](skills/workflow/review-rounds.md), [handoff.md](skills/workflow/handoff.md), [measuring.md](skills/workflow/measuring.md). The prompts and data: [lean-brief.md](skills/workflow/lean-brief.md), [review-round.md](skills/workflow/review-round.md), [design-review.md](skills/workflow/design-review.md), [models.json](skills/workflow/models.json). Detail goes in a section file, not the core. |
| Workflow scripts | [review-package](skills/workflow/scripts/review-package) and [check-weakened](skills/workflow/scripts/check-weakened) (POSIX shell), [metrics](skills/workflow/scripts/metrics) and [brief](skills/workflow/scripts/brief) (Python, standard library). |
| MCP server | [tools.py](proofmark_mcp/tools.py) holds most tools as plain functions; [server.py](proofmark_mcp/server.py) registers and serves them, with the token and Host checks; [delegate.py](proofmark_mcp/delegate.py) and [delegate_runner.py](proofmark_mcp/delegate_runner.py) hand briefs to agy; [models.py](proofmark_mcp/models.py) picks a model for a role; [github.py](proofmark_mcp/github.py) reads issues and milestones; [planning.py](proofmark_mcp/planning.py) holds `verify_plan` and `status_digest`; [briefs.py](proofmark_mcp/briefs.py) serves `brief` from scripts/brief; [selfcheck.py](proofmark_mcp/selfcheck.py) connects as an agent would. |
| Packaging | [pyproject.toml](pyproject.toml), the plugin manifests in [.claude-plugin/](.claude-plugin/), and [.mcp.json](.mcp.json). The server reads `skills/`, `templates/` and the manifests from the folder above the package, so it runs from a checkout or an editable install, not from a built wheel. |
| Setup | [bootstrap.py](bootstrap.py), standard library only. [AGENTS.md](AGENTS.md) is what an agent reads on opening this folder; [CLAUDE.md](CLAUDE.md) and [GEMINI.md](GEMINI.md) import it. |
| Post-mortem | [skills/post-mortem/SKILL.md](skills/post-mortem/SKILL.md) and its `suggestion-box` script (Python, SQLite). |
| App testing | [skills/app-test/SKILL.md](skills/app-test/SKILL.md) and [agents/app-user-tester.md](agents/app-user-tester.md). |
| MCP testing (maintainers) | [skills/mcp-test/SKILL.md](skills/mcp-test/SKILL.md) and the three `mcp-*` agents in [agents/](agents/). |
| Tests | [tests/](tests/), described below. |

## Tests

Run them with the `.venv` Python from the repository root:

```sh
.venv/bin/python -m unittest tests/test_config.py tests/test_mcp_server.py tests/test_features.py tests/test_server_security.py tests/test_bootstrap.py tests/test_suggestion_box.py tests/test_models.py tests/test_github.py tests/test_metrics.py tests/test_delegate.py
# on Windows: .venv/Scripts/python
```

| File | Covers |
|---|---|
| `test_config.py` | Loading and checking `.proofmark.toml`, the trust store and the `trust` CLI, the coverage keys. |
| `test_mcp_server.py` | The tools against fixture repositories with different settings, both endpoints over HTTP, the git-ref guard, tool annotations. About a minute and a half. |
| `test_features.py` | `test_first`, `check_coverage`, and check-weakened's coverage-baseline hit. |
| `test_server_security.py` | The bearer token, the Host and Origin checks, and refusing a non-loopback bind without a token. |
| `test_bootstrap.py` | The configs setup writes, `init`, `trust`, and the plugin's `.mcp.json`. Two stdio-launch tests skip without uv or a `.venv`. |
| `test_suggestion_box.py`, `test_metrics.py` | The suggestion box, and cost per change from synthetic transcripts. |
| `test_models.py`, `test_github.py` | The model picker and `github_issues` against a fake agy and gh. |
| `test_delegate.py` | Delegated jobs against a fake agy. It starts real processes and takes about three minutes. |

Tests point `PROOFMARK_TRUST_FILE` at a temporary store and never touch yours. The trust store keys on content, so two
tests that write the same `.proofmark.toml` text share trust: give a file meant to be untrusted its own content.

The suite runs on Windows today. Linux and macOS are untested until CI runs there; reports of failures on them are
welcome.

## Before a pull request

1. Run the tests above.
2. Run the `plugin_check` tool on `/mcp/dev`. It checks that the three versions agree, that skill and agent files
   have their frontmatter, that links to files and headings resolve in the skills, agents, README and AGENTS.md,
   that the shell scripts parse and the Python compiles, that every file is LF, and that `.mcp.json` parses. Then it
   runs `claude plugin validate` with `PROOFMARK_CLAUDE_CLI`, else the `claude` on PATH, else the newest copy the
   Claude desktop app bundles. If it finds no CLI it says so; run `claude plugin validate .` by hand. Findings that
   only matter for the public plugin directory are listed, not counted.
3. Leave the version alone. `plugin_check` also reports when the version isn't past origin/main's; in a pull request
   that one is expected, since the version is bumped at release.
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

The skill `proofmark:mcp-test` runs three agents, in order, over this server (or another one under development).
Each hands its report to the next, and nothing is fixed until the third report is in.

| Agent | Sees | Asks |
|---|---|---|
| `mcp-blackbox-tester` | The endpoints only, as a client. Never the source. | Does every tool do what its description and schema promise, for valid, boundary and hostile input, over the real transport? Are errors results rather than crashes, annotations honoured, nothing leaked under repetition? |
| `mcp-whitebox-tester` | The black-box report, the source and the tests. | What caused each black-box finding (file:line)? What can a client not see: injection through arguments, path handling, cleanup, swallowed errors, shared state, drift between descriptions and code, test gaps? |
| `mcp-ux-tester` | Both reports, the endpoints, and the skill the server serves. | As the agent that will use it: how many tokens do the listing and each call cost? Can an agent choose and call the right tool from the descriptions alone? Does each tool pay for itself? Ends with ship, fix first or rethink. |

Run it from a Claude Code session with the plugin installed and the HTTP server running: "use mcp-test on
http://127.0.0.1:8766/mcp and /mcp/dev". A repository `fixture_repo` makes is untrusted. To test the trusted path,
start the server with `PROOFMARK_TRUST_FILE` pointing at a scratch store and trust the fixture there; never use your
own store. Test the untrusted path too.

## Releases

Maintainers release; contributors don't need to.

1. `git fetch`, then bump `version` in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` and
   `pyproject.toml` together, past origin/main's. `plugin_check` checks they agree and are past it.
2. Move CHANGELOG.md's "Unreleased" lines under the new version, with the date.
3. Run the tests and `plugin_check`, commit, push, and tag `vX.Y.Z`.
4. Wherever the plugin is installed: `claude plugin marketplace update proofmark`, then
   `claude plugin update proofmark@proofmark`, then restart Claude Code. Where the HTTP server runs:
   `python bootstrap.py install`, then `stop` and `start`. Where other agents work in a checkout:
   `python bootstrap.py skills` again.

Semantic versioning applies to `.proofmark.toml` keys, tool names and parameters, and `PROOFMARK_*` variables. While
the version is 0.x, a minor version may break them, and the changelog says how.
