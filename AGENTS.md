# Agent instructions: proofmark

This repository is a Claude Code plugin (skills, agents) plus an MCP server that does the proofmark workflow's
deterministic steps as tools, for any project that has a `.proofmark.toml`. Any MCP-capable agent can use the server.

## "Set this project up"

When the user asks you to set up, install, wire up or connect this project, run this from the repository root,
naming yourself as the client:

```sh
python bootstrap.py setup --client <claude|antigravity|copilot|codex|gemini|cursor>
```

The Antigravity CLI (`agy`) is `antigravity`, even though it runs Gemini. `gemini` is Gemini CLI, used with a Gemini
API key or Gemini Code Assist.

Use `python3` where `python` is Python 2 or missing. Add `--repo <path>` when the user names their project
checkout. Without it, setup uses `PROOFMARK_REPO`, then the checkout saved by an earlier run. Add `--dev` only when the
user wants the development endpoint as well.

The command is safe to run again. It checks prerequisites, creates `.venv`, installs the server, starts it in the
background on http://127.0.0.1:8766, connects to it the way an agent would, and writes your client's MCP config.
For antigravity, codex, gemini and cursor it writes that config into the project checkout too. For any client but
claude it copies the skills there. It lists the files it creates there in the checkout's `.git/info/exclude`.

Then tell the user, in a sentence each:

- what it printed under step 4 (the endpoints and tool counts, or what failed),
- what your client needs before the tools appear: usually a restart or approving the `proofmark` server,
- that `python bootstrap.py start` brings the HTTP server back after a reboot. Clients that got a stdio config
  (antigravity, codex, gemini, cursor) start the server themselves and don't need it,
- for clients other than claude: what it put in the project checkout (steps 5 and 6), or why it didn't,
- whether the project has a `.proofmark.toml`. If setup says it has none, run
  `python bootstrap.py init --repo <path>` and ask the user to fill in the test commands and rules, then commit it.

If a step prints FAIL, fix what it names when it is in this repository, or tell the user what to install. Don't
edit the user's global agent config unless they ask; `connect` writes project-level files only and prints the rest.

## Other commands

| Command | Does |
|---|---|
| `python bootstrap.py check` | Prerequisites, which agent CLIs are on PATH, and whether the project's `.proofmark.toml` is there and valid. |
| `python bootstrap.py install` | Creates `.venv` and installs the server, without starting it. |
| `python bootstrap.py status` | Is the server running, is it installed, which project checkout it uses. |
| `python bootstrap.py verify [--dev]` | Lists the tools over HTTP and stdio, as a client would see them. |
| `python bootstrap.py start` / `stop` | The background HTTP server. Its log is `.proofmark-mcp/server.log`. |
| `python bootstrap.py connect <client> [--dev]` | Only the config step, for another client. |
| `python bootstrap.py skills [--repo PATH] [--all-worktrees]` | Copies the workflow and post-mortem skills into the checkout's `.agents/skills` (as `proofmark` and `proofmark-post-mortem`). |
| `python bootstrap.py init [--repo PATH]` | Writes `templates/proofmark.toml` to the checkout's `.proofmark.toml`, never over one that is there, and says what to fill in. |

## Doing the work

- For work in a project that has a `.proofmark.toml`, or when asked to follow the proofmark workflow, read
  `skills/workflow/SKILL.md` and follow it. In such a checkout the same skill is `.agents/skills/proofmark` once
  `skills` has run. Where it names a tool, the `proofmark` MCP server provides it.
- The project's settings (test commands, rules, optional features) are in its `.proofmark.toml`. The `project_config`
  tool, or `python skills/workflow/scripts/proofmark_config.py show --repo <path>`, prints them resolved.
- After each completed task, follow `skills/post-mortem/SKILL.md`: record what got in your way with its
  `suggestion-box` script, before your final message.

## Working on this repository

- The plugin is described in README.md; the workflow is `skills/workflow/SKILL.md`. A project's settings are
  defined once, in `skills/workflow/scripts/proofmark_config.py`; `templates/proofmark.toml` lists every key.
- Server code is `proofmark_mcp/`; tests are `.venv` python
  `-m unittest tests/test_mcp_server.py tests/test_bootstrap.py tests/test_config.py tests/test_suggestion_box.py tests/test_models.py tests/test_github.py tests/test_metrics.py tests/test_delegate.py`
  (test_delegate.py starts real processes and takes two to three minutes).
- To test the MCP server itself, use the skill `skills/mcp-test/SKILL.md` and the three `mcp-*` agents in `agents/`.
- To test a project's app as its users, use the skill `skills/app-test/SKILL.md` and `agents/app-user-tester.md`.
  They read `[app_test]` from the project's `.proofmark.toml` and stay off until it sets `start`.
- A change to the plugin bumps `version` in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` and
  `pyproject.toml` together, past origin/main's: other sessions release too, so `git fetch` first. The `plugin_check`
  tool on `/mcp/dev` checks they agree and are past origin/main's, and runs `claude plugin validate` when it can find
  the CLI.
- Machine-specific values go in `PROOFMARK_*` environment variables (README, Configuration), never in committed files.
  Project values go in the project's `.proofmark.toml`, never in this repository's code.
- When you edit through a script rather than an edit tool, write the script to a temp file with your file-writing
  tool and run it, even where your harness says to prefer the shell. Git Bash heredocs mangle backslashes, quoted
  ones (`<<'EOF'`) included: `\\` becomes `\`, and `\n` can become a real newline, so an escape in the script silently
  changes. Have the script check that each replacement happened exactly once.
- Before committing a change, reread README's "How it fits together" and "What each agent gets", and fix any
  claim the change made false. Adding a new section doesn't do it.
