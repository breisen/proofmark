# Where a subagent's starting context goes

Measured 2026-12-05 for the efficiency batch (docs/rust-port.md, item 3) on one development machine, from Claude
Code's own subagent transcripts (`~/.claude/projects/<project>/<session>/subagents/**/agent-*.jsonl` and the
`.meta.json` beside each). The earlier figure of about 60k tokens per agent came from two machines working on one
larger project; this machine's agents start at about 49k. The parts below are what to cut; their sizes differ by
project and by what the user has installed.

## How it was measured

- **Total:** the first assistant message's `usage` in each subagent transcript: `input_tokens +
  cache_creation_input_tokens + cache_read_input_tokens`. That is everything the model read before its first word.
- **Visible parts:** every transcript line before that message (the task prompt, `<system-reminder>` blocks and
  `attachment` records), by kind, in characters divided by 4.
- **The rest:** total minus the visible parts. Transcripts don't store the system prompt or the tool definitions, so
  this residual is them: Claude Code's system prompt, the built-in tools' schemas and the MCP servers' instructions.
- The `.meta.json` gives `agentType`, `model`, `pickedEffortModel` and whether the agent ran in a workflow.

## Totals by agent type

| Agent type | Agents | Median start (tokens) | Range |
|---|---|---|---|
| workflow-subagent (a Workflow script's default agent) | 666 | 48,900 | 46,400 to 134,600 (p10 47,000, p90 51,100) |
| general-purpose (Agent tool) | 12 | 43,900 | 43,600 to 51,000 |
| claude-code-guide (built-in, small tool set) | 2 | 23,900 | |
| web-fetch (built-in, no CLAUDE.md, one tool) | 8 | 4,500 | 4,100 to 4,700 |

web-fetch shows the floor: an agent with its own short prompt, one tool and no CLAUDE.md starts under 5k. The median
workflow agent read about 34k of its 49k from the prompt cache (billed at 0.1 of input).

## The parts of a 49k start (workflow-subagent, medians)

| Part | Tokens | Notes |
|---|---|---|
| System prompt, built-in tool schemas, MCP server instructions | ~26,800 | The residual. The largest part, and the same for every task. |
| Task prompt, with the harness's framing | ~8,900 | Varies with the task. A proofmark brief rendered by `brief` is about 300 to 800 tokens plus the task. |
| Skill list (every installed skill's name and description) | ~5,000 | Grows with each plugin installed; sent whether or not the agent can use a skill. |
| Deferred tool names (every connected MCP server's tools, names only) | ~4,100 | Claude Code defers MCP schemas behind ToolSearch, so a server costs its tool names here, not its schemas. |
| CLAUDE.md and AGENTS.md, and the auto memory index | ~700 to 1,400 | Small on the projects measured; a long CLAUDE.md lands here in full. |
| Session details (git status, environment, model, date, attribution, prompt snapshot) | ~1,300 | |

Each connected MCP server: Claude Code sends its instructions with the system prompt and its tool names in the
deferred list. proofmark's `/mcp` endpoint is about 6,500 tokens of definitions plus about 480 of instructions
(rust-port.md, "Context cost"), but in Claude Code only the names and the instructions (under 1k) reach each agent;
clients that don't defer tools pay all of it.

## What the role agents change

A plugin agent (`agents/<role>.md`) replaces Claude Code's system prompt with its own body plus environment details
(Claude Code docs, "Subagents"), and its `tools:` list replaces the full built-in tool set. So for a role agent:

- the residual's system prompt drops to the role body (1,000 to 1,500 tokens, held under 6,000 characters by
  `tests/test_roles.py`), and the tool schemas to its six to eight tools;
- the deferred-names list should shrink to the MCP servers its `tools:` list names (proofmark's), and the skill list
  should drop out, since no role agent has the Skill tool; both are to be confirmed by measurement;
- CLAUDE.md still loads (the project's own rules belong there; `omitClaudeMd` exists but would drop them);
- the brief replaces the hand-written lean brief and the rules it repeated, which now live in the agent's body.

Expected start: about 12 to 20k instead of 49k. That is an estimate until `metrics drift` and the metrics report show
real role-agent starts; the plan's live budget test (a no-op agent of each role starts under about 15k) needs a real
Claude Code session to spawn agents and is not in the unit tests.

Agents in one stage with the same model, effort, agent type, tools and working folder share a cached prefix: Claude
Code holds the rest of a fan-out until the first agent's response begins (Workflow docs, "Prompt caching in a
fan-out"), so identical role bodies also make every agent after the first cheaper.
