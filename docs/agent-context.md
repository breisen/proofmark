# Where a subagent's starting context goes

> **Historical (0.7.0):** the role agents this describes were removed when proofmark became a thin layer on
> Superpowers ([thin-plan.md](thin-plan.md)). Kept for its measurements of what a subagent loads.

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
  `tests/test_roles.py`), and the tool schemas to its five to seven built-in tools plus the proofmark tools it names;
- the deferred-names list should shrink to the proofmark tools its `tools:` list names, and the skill list should drop
  out, since no role agent has the Skill tool; both are to be confirmed by measurement;
- CLAUDE.md still loads (the project's own rules belong there; `omitClaudeMd` exists but would drop them);
- the brief replaces the hand-written lean brief: the agent's body carries the role's rules, and the brief carries the
  project's settings and the full check for each self-check class the project lists.

Expected start: about 12 to 20k instead of 49k. That is an estimate until `metrics drift` and the metrics report show
real role-agent starts.

## The role agents' tools, and what is still open

- **MCP tools in `tools:`.** The Subagents docs ("Available tools") say subagents inherit the session's MCP tools when
  `tools:` is omitted, that an entry `mcp__<server>__*` grants every tool of one server, and that MCP tools are named
  `mcp__<server>__<tool>`. A wildcard would give every role `delegate_start`, `metrics_round` and the rest, so each
  role agent names its proofmark tools one by one, under the plugin's server name
  (`mcp__plugin_proofmark_proofmark__<tool>`: plugin proofmark, server proofmark from `.mcp.json`), and
  `tests/test_roles.py` holds each role to its list. The docs don't say whether a subagent's MCP tools are deferred
  behind ToolSearch, so every role agent also has ToolSearch and its body says to load a proofmark tool with it.
- **Naming a role agent.** The docs give plugin agents a scoped name, `<plugin>:<agent>` (`proofmark:implementer`),
  for `@`-mentions and `claude --agent`, and reserve `:` for that. They show no example of the Agent tool's
  `subagent_type` or a Workflow script's `agentType` with a scoped name: that `proofmark:<role>` works there is
  expected, not documented.
- **Open, needs a real Claude Code session:** spawn one role agent of each kind and check (1) it can call a proofmark
  tool it names, (2) `subagent_type` / `agentType` accept `proofmark:<role>`, and (3) a no-op agent of each role starts
  under about 15k tokens (the plan's live budget test, item 3). None of the three is in the unit tests; until they
  are measured, treat item 3's 15k budget as unenforced.

Agents in one stage with the same model, effort, agent type, tools and working folder share a cached prefix: Claude
Code holds the rest of a fan-out until the first agent's response begins (Workflow docs, "Prompt caching in a
fan-out"), so identical role bodies also make every agent after the first cheaper.
