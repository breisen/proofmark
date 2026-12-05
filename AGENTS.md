# Agent instructions: ratchet

This repository is a Claude Code plugin (skills, agents) plus an MCP server that does the Sanguity workflow's
deterministic steps as tools. Any MCP-capable agent can use the server.

## "Set this project up"

When the user asks you to set up, install, wire up or connect this project, run this from the repository root,
naming yourself as the client:

```sh
python bootstrap.py setup --client <claude|antigravity|copilot|codex|gemini|cursor>
```

The Antigravity CLI (`agy`) is `antigravity`, even though it runs Gemini. `gemini` is Gemini CLI, used with a Gemini
API key or Gemini Code Assist.

Use `python3` where `python` is Python 2 or missing. Add `--repo <path>` when the user names their Sanguity
checkout. Without it, setup uses `RATCHET_REPO`, then the checkout saved by an earlier run, then a sibling folder
named `sanguity` if it is a git checkout. Add `--dev` only when the user wants the development endpoint as well.

The command is safe to run again. It checks prerequisites, creates `.venv`, installs the server, starts it in the
background on http://127.0.0.1:8765, connects to it the way an agent would, and writes your client's MCP config.
For antigravity, codex, gemini and cursor it writes that config into the Sanguity checkout too. For any client but
claude it copies the skills there. It lists the files it creates there in the checkout's `.git/info/exclude`.

Then tell the user, in a sentence each:

- what it printed under step 4 (the endpoints and tool counts, or what failed),
- what your client needs before the tools appear: usually a restart or approving the `ratchet` server,
- that `python bootstrap.py start` brings the HTTP server back after a reboot. Clients that got a stdio config
  (antigravity, codex, gemini, cursor) start the server themselves and don't need it,
- for clients other than claude: what it put in the Sanguity checkout (steps 5 and 6), or why it didn't.

If a step prints FAIL, fix what it names when it is in this repository, or tell the user what to install. Don't
edit the user's global agent config unless they ask; `connect` writes project-level files only and prints the rest.

## Other commands

| Command | Does |
|---|---|
| `python bootstrap.py check` | Prerequisites, and which agent CLIs are on PATH. |
| `python bootstrap.py install` | Creates `.venv` and installs the server, without starting it. |
| `python bootstrap.py status` | Is the server running, is it installed, which Sanguity checkout it uses. |
| `python bootstrap.py verify [--dev]` | Lists the tools over HTTP and stdio, as a client would see them. |
| `python bootstrap.py start` / `stop` | The background HTTP server. Its log is `.ratchet-mcp/server.log`. |
| `python bootstrap.py connect <client> [--dev]` | Only the config step, for another client. |
| `python bootstrap.py skills [--repo PATH] [--all-worktrees]` | Copies the workflow and post-mortem skills into the checkout's `.agents/skills`. |

## Doing the work

- For Sanguity work, or when asked to follow the Sanguity workflow, read `skills/workflow/SKILL.md` and follow it.
  In a Sanguity checkout the same skill is `.agents/skills/ratchet` once `skills` has run.
  Where it names a tool, the `ratchet` MCP server provides it.
- After each completed task, follow `skills/post-mortem/SKILL.md`: record what got in your way with its
  `suggestion-box` script, before your final message.

## Working on this repository

- The plugin is described in README.md; the workflow is `skills/workflow/SKILL.md`.
- Server code is `ratchet_mcp/`; tests are `.venv` python
  `-m unittest tests/test_mcp_server.py tests/test_bootstrap.py tests/test_suggestion_box.py tests/test_models.py tests/test_github.py tests/test_metrics.py tests/test_delegate.py`
  (test_delegate.py starts real processes and takes about a minute and a half).
- To test the MCP server itself, use the skill `skills/mcp-test/SKILL.md` and the three `mcp-*` agents in `agents/`.
- To test the Sanguity app as its users, use the skill `skills/app-test/SKILL.md` and `agents/app-user-tester.md`.
- A change to the plugin bumps `version` in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` and
  `pyproject.toml` together, past origin/main's: other sessions release too, so `git fetch` first. The `plugin_check`
  tool on `/mcp/dev` checks they agree and are past origin/main's, and runs `claude plugin validate` when it can find
  the CLI.
- Machine-specific values go in environment variables (README, Configuration), never in committed files.
- When you edit through a script rather than an edit tool, write the script to a temp file with your file-writing
  tool and run it, even where your harness says to prefer the shell. Git Bash heredocs here mangle backslashes, quoted
  ones (`<<'EOF'`) included: `\\` becomes `\`, and `\n` can become a real newline, so an escape in the script silently
  changes. Have the script check that each replacement happened exactly once.
- Before committing a change, reread README's "How it fits together" and "What each agent gets", and fix any
  claim the change made false. Adding a new section doesn't do it.
