# Antigravity as a worker, and manifests for Gemini CLI and Antigravity

Status: design, 2026-12-08. Owner's decisions in **bold**; everything else is a proposal the builder may refine.

## Intent

The owner wants proofmark to be platform agnostic, with refinements per platform, and **for their own use first**.
They chose **Antigravity (`agy`) as a worker, not a lead**: Claude Code sessions stay the lead (so the push gate,
model routing, implementer guardrails and metrics keep working as they do), and more of the work runs on Antigravity,
on Google's quota, beside the second opinion it already does.

Two parts, independent of each other:

1. **Worker:** Superpowers' implementer tasks run on Antigravity when it can take them, without changing Superpowers'
   loop. **Approach C, chosen by the owner** (below).
2. **Manifests:** a Gemini CLI extension manifest and an Antigravity plugin manifest beside the Claude one, so anyone on
   those tools installs proofmark's MCP tools and skills with one command.

## Why

- The roles table (`skills/gates/models.json`) already says `implement` and `fix` should prefer Antigravity's Claude
  models while they have quota (`prefer_antigravity_claude`). In practice it never happens: all 7 delegated jobs on
  the owner's machine were second-opinion reviews. Superpowers dispatches implementers as Claude Code subagents, and
  nothing sends one to Antigravity; the `models` tool's note to prefer it is advice, and advice gets skipped.
- Antigravity as a lead would need porting the hooks (different event names and input), lose per-stage model routing
  (its subagents pick only `flash`, `pro` or `inherit`) and most cost metrics (its transcripts' token data is
  undocumented). As a worker, none of that is needed.

## Goals

- When Antigravity can take an implementer task, Superpowers' "Implement Task N" runs there, with no change to how
  Superpowers dispatches, reviews or re-reviews it.
- When it can't (delegation off or untrusted, no quota, a job already running, agy missing or failing), the task runs on
  Claude exactly as today. No task is ever lost or stuck because of Antigravity.
- The lead stays in Claude Code; every gate still applies to the work, which lands on the lead's branch as commits.
- Metrics can compare Antigravity-implemented and Claude-implemented changes (cost, review rounds, escaped bugs).
- Gemini CLI and Antigravity users can install proofmark from the GitHub repository in one command each, and the
  README says honestly what each platform gets.

## Non-goals

- Antigravity or Gemini CLI as a lead (hooks, routing, metrics ported there). Revisit with metrics evidence.
- Reviewers on Antigravity. Task reviews stay on Claude (the owner keeps them on Opus or `PROOFMARK_REVIEW_FLOOR`);
  the second opinion already runs there.
- Ports of the routing hook or the Bash guard to Gemini CLI or Antigravity.
- Gemini models implementing by default. The `implement` role prefers Antigravity's **Claude** models; a Gemini model
  only when the table and the owner's settings say so (as today, `PROOFMARK_CLAUDE_SHORT`).
- Unattended agy without the owner's say-so. **The owner chose to let implementer jobs run without agy's permission
  prompts** (`PROOFMARK_AGY_SKIP_PERMISSIONS=1`, which they set on the machine), **with a shorter timeout**; without the
  variable, nothing is routed to Antigravity.

## Anti-goals (failure even if it works)

- Superpowers' loop has to be told about Antigravity, or a lead has to carry a delegated job through by hand.
- A task silently disappears, waits forever, or lands unreviewed because a delegated job failed or timed out.
- Work from Antigravity reaches the lead's branch without the same tests, proofs and review a Claude implementer's
  would get.
- Agents start more than one `agy` at a time while that still risks losing the sign-in.

## Constraints

- Delegation runs only where the project's `.proofmark.toml` sets `delegate.enabled` and the owner has trusted it.
- Only one `agy` job may run at a time on a machine today (`delegate.lock`), because two `agy` processes at once were
  seen to lose its sign-in token.
- A delegated `change` job runs in its own worktree on a new branch from `base`, commits there, and ends with the REPORT
  block (`delegate.FOOTER`); `delegate_status` verifies the report against git and says how to merge.
- Superpowers' implementer contract (`subagent-driven-development/implementer-prompt.md`): the implementer works in the
  lead's checkout, writes its full report to `[REPORT_FILE]`, and replies with a short status: `DONE |
  DONE_WITH_CONCERNS | BLOCKED | NEEDS_CONTEXT`, under 15 lines.
- The routing hook already refuses an "Implement Task" call that isn't on the lean agent, naming the fields to resend;
  it reads only local files (routing.json, `.proofmark.toml`), never the network.
- Claude Code subagents can't start subagents; a foreground Bash call waits at most 10 minutes.

## Approaches considered

- **A. Tell the lead** (the gates skill says to use `delegate_start` for implement tasks). Cheap, but instruction-only,
  which is what has failed so far.
- **B. The hook refuses and the lead delegates by hand.** Enforced, but the lead must carry the job through Superpowers'
  loop itself (watch, read the report, merge, hand it to the reviewer), and the loop doesn't expect that.
- **C. An Antigravity-backed implementer agent (chosen by the owner).** A new lean agent, `proofmark:agy-implementer`,
  takes Superpowers' implementer prompt, hands it to Antigravity, waits, brings the commits onto the lead's branch, and
  answers in Superpowers' own report format. The routing hook names it instead of `sp-implementer` when Antigravity can
  take the task. Superpowers sees an ordinary implementer.

## Design

### The agent: `agents/agy-implementer.md`

- Tools: the same short list as `sp-implementer` (Bash, Read, Edit, Write, Grep, Glob) plus proofmark's
  `delegate_start`, `delegate_status`, `delegate_cancel` and `models` MCP tools. Model: `sonnet` (it mostly waits and
  checks; it implements only on fallback).
- Steps:
  1. Note the branch and HEAD it was given (the same branch rule as `sp-implementer`: never switch branches).
  2. Start the job: `delegate_start(kind="change", base=HEAD, branch=<a fresh name derived from the task>, brief=<the
     implementer prompt it received, minus Superpowers' report instructions>, model=<see "Which model">,
     timeout_minutes=30)`. The brief keeps the task text, the plan context and the files (Superpowers' brief file sits
     in the git-ignored `.superpowers/sdd/`, so its text is inlined or the file passed in `read_paths`); the delegate
     FOOTER adds the REPORT block. **Implementer jobs time out after 30 minutes (owner's choice: shorter than the
     project's `delegate.timeout_minutes`), so a stuck job falls back sooner.**
  3. Wait without polling in a loop: run the returned `watch` command in repeated foreground calls of up to about 9
     minutes each until it prints that the job ended (or the job's own timeout passes).
  4. Read `delegate_status`. If the job is `done` and its `verification` is ok, bring the job branch's commits onto the
     lead's branch with a fast-forward merge (the job branch starts at the lead's HEAD, so it fast-forwards unless the
     lead's branch moved; if not, rebase is not attempted: fall back). Remove the job's worktree as `delegate_status`
     says.
  5. Write Superpowers' full report to `[REPORT_FILE]`, built from the REPORT block (RAN lines, proofs, self-check,
     deviations, noticed-not-fixed, needs) and the commits, with a first line "Implemented on Antigravity (<model>),
     job <id>". Reply with the short status: `done` and verified gives `DONE` (or `DONE_WITH_CONCERNS` when DEVIATIONS
     or NOTICED lines aren't empty); `partly done` gives `DONE_WITH_CONCERNS`; `blocked` with NEEDS gives
     `NEEDS_CONTEXT`.
- **Fallback, never lose the task:** if the job can't start (refused, lock held, quota spent, agy missing), fails, times
  out, fails verification, or can't fast-forward, the agent cancels or cleans up the job and does the task itself,
  exactly as `sp-implementer` would (same prompt, same rules), in the lead's checkout. Its report's first line then says
  why Antigravity wasn't used. Superpowers sees one implementer either way.
- **Resumed for a fix round (my call):** Superpowers resumes the same implementer for review fix rounds 1-3 and after
  answering `NEEDS_CONTEXT`. Each such round is a new Antigravity job from the lead's current HEAD with the findings as
  the brief, when Antigravity can take it (the same checks as the hook's); otherwise the agent fixes it itself. Rounds
  4-5, which Superpowers dispatches as a new implementer one tier higher, go through the hook like any dispatch.
- **Which model (my call):** the lead's choice of tier is kept. The agent maps the model it was started on to the
  implement role's Antigravity Claude model of the same tier (Sonnet to `claude-sonnet-*`, Opus to `claude-opus-*`,
  from `agy models`); if that tier isn't on offer with quota, the job isn't started and the agent falls back. The
  fallback runs on the model the agent was started on, which the routing hook fills and floors as it does for
  `sp-implementer`. The agent's frontmatter model is only the default when the call names none.
- **Attribution (my call):** commits that come from an Antigravity job carry a trailer
  `Implemented-by: antigravity/<model>, job <id>` (added by the agent when it brings them over, or asked of agy in the
  brief), so metrics can compare Antigravity and Claude implementers per task, not only per branch.
- The Bash guard's implementer guardrails apply to `proofmark:agy-implementer` too (add it to `IMPLEMENTER_TYPES`),
  except that a `git merge --ff-only <job branch>` and `git worktree remove` of the delegate's worktree must be allowed
  for this agent.

### The routing hook (`hooks/route_agent.py`, `hooks/routing.json`)

- For the `sp-implement` stage, the hook picks `proofmark:agy-implementer` instead of `proofmark:sp-implementer` when
  all of these hold, using only local files:
  - the project's `.proofmark.toml` sets `delegate.enabled` and is trusted (the hook already loads the settings);
  - no delegate job is running (`delegate.lock` in the jobs folder, `PROOFMARK_DELEGATE_DIR`, is absent or stale);
  - the models cache (`models-cache.json` in the jobs folder) is under an hour old and shows a Claude model of the
    implement role with its usage group at or above 20%. **(My call:)** the hook does not require the cache to be
    newer than the last job: after one Antigravity task the cache would otherwise be stale for every later task, and
    refreshing it per task means an extra `agy` process each time. `delegate_start`'s own quota refusal and the
    agent's fallback catch a quota that ran out since;
  - `PROOFMARK_AGY_SKIP_PERMISSIONS` is exactly `1` (owner's choice);
  - `PROOFMARK_OFF` doesn't contain `agy_worker`.
- Otherwise it routes to `sp-implementer` as today. Any error reading those files means `sp-implementer`.
- **The hook decides, not the lead (my call):** a call that names `proofmark:sp-implementer` while all the conditions
  hold is refused, naming `proofmark:agy-implementer` to resend; a call that names `agy-implementer` while they don't
  hold is let through (the agent falls back by itself). Without this, no task would reach Antigravity, because the
  gates skill tells leads to name `sp-implementer`. The gates skill's sentence names both and says the hook picks.
- A cold or stale models cache means `sp-implementer`. The gates skill tells the lead to call `models` once at the start
  of a session where delegation is on, which refreshes the cache.

### One job at a time: an experiment first

- Before relaxing the lock, a spike (throwaway, not shipped) tests two `agy -p` jobs at once with separate state folders
  if `agy` supports one (an environment variable or flag for its config dir), and with the shared default. Record the
  result in this document.
- If separate state folders keep both sign-ins working, the jobs folder gets a pool of N slots (N from a machine
  setting, default 1) instead of one lock; otherwise the lock stays and extra implementer tasks run on Claude.

### Metrics

- Delegated jobs are already logged with their kind, model, timing and usage (`usage` from agy's JSON output). The
  builder makes sure `metrics report --by change` attributes an `agy-implementer` task's Antigravity usage to the
  change, beside the Claude tokens the waiting agent spent, and can split a change by the `Implemented-by` trailer, so
  the two kinds of implementer can be compared per task. Jobs started by a subagent are recorded in its own transcript
  (`subagents/agent-*.jsonl`); metrics must find them there.

### Manifests

- `gemini-extension.json` at the repository root: `name`, `version` (kept equal to the plugin's; `plugin_check`
  checks it), `mcpServers.proofmark` starting the server over stdio from `${extensionPath}` (the same command the
  Claude `.mcp.json` uses, with the path variable swapped), and a `contextFileName` pointing to a short context file
  that names the gates skill. Skills come from the existing `skills/` folder.
- An Antigravity plugin manifest (`.antigravity-plugin/plugin.json`: `name`, `displayName`, `version`) with its MCP
  config; check the layout with `agy plugin validate`.
- No hooks or agents in either manifest for now.
- README: install lines for both, and the "What each agent gets" table updated (MCP tools and skills: yes on both;
  hooks, routing, lean agents and metrics: Claude Code only; Antigravity as a worker: yes, from a Claude Code lead).
- `plugin_check` checks the new manifests parse and their versions match.

## Left to the builder

- The fresh branch name scheme for delegated tasks, and how the brief is cut from Superpowers' prompt.
- Exact wording of the agent's prompt and fallback reasons.
- How `delegate_wait`'s maximum is set for the repeated foreground waits.
- Test design. Expectations: the hook's choice is unit-tested against fake lock, cache and settings files; the agent's
  report mapping and fallback paths are tested with the fake agy the delegate tests already use; the manifests parse
  and match the version.
- Whether the spike's result needs a follow-up change; it may stay "one job at a time".
