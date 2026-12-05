# Giving work out

Part of the proofmark workflow ([SKILL.md](SKILL.md)). Read it before you start an agent, a Workflow script or an
Antigravity job.

Delegate only really parallel work, or a wide search where you need the answer and not the files. Never a lookup
you could do in three tool calls. Every agent gets its model and effort from the `models` tool, passed into its
options ([models.md](models.md)), and goes in the ledger while it runs ([handoff.md](handoff.md)).

## Briefs and role agents

**Experiment `role_agents`** (in Claude Code with the plugin): start the role agents instead of general ones:
`proofmark:implementer` for a slice or a batch issue, `proofmark:fixer` for gating findings, `proofmark:reviewer` for
a review round, `proofmark:verifier` for a batch of findings, `proofmark:check-runner` for a slow check. Name it as
the agent type (`subagent_type` on the Agent tool, `agentType` in a Workflow script). Each carries its role prompt
and the firm rules it needs in its own body, so its brief carries only the task: render it with the `brief` tool
(`brief(role="implementer", task=<the issue and its Done when>, repo=..., base=<full sha>, branch=<name>,
trailer=<your Co-Authored-By line, as in land.md>)`), or `<this skill's folder>/scripts/brief --role <role>
--task-file <file>`, and pass it as is. Give `base`, `branch` and `trailer` every time: without `base` the agent
uses the base the task text names (and has none if it names none), and without `trailer` it commits with no
Co-Authored-By line and says so under DEVIATIONS. The brief carries the
task, the base and branch, the approved commands (only when the file is trusted) and the project's firm rules, from
config and trust state; the role agent's own body carries the report shape. So the brief is no use alone in a
general agent. When parallel agents of one role start together, start the first a few seconds ahead of the rest, so they
share its cached prefix.

Otherwise, and in any agent without plugin agents: brief a general agent with [lean-brief.md](lean-brief.md) for a
change, or [review-round.md](review-round.md) for a review or a verifier, filled in by hand.

## Lanes in a batch

**Experiment `lane_review`**: group a batch's issues into lanes (one agent and one worktree per lane, issues that
touch the same files in the same lane). Each lane implements its issues in turn, one commit series per issue. Then
the lane gets one review of its whole diff, capped in size: when the lane's package passes about 1,500 changed
lines, split it into two reviews by area. Then one fixer for all the lane's gating findings, and one scoped
re-review. Record each lane's round with `--change <lane branch>`. Watch the gating findings that escape to the
closing check: they say whether the cap holds.

Otherwise, each issue's branch is reviewed and fixed on its own before the combine.

## Without subagents

Do a batch's tasks one after another, each from the lean brief in its own worktree and branch, then combine. Run
reviewers and verifiers as a fresh session or agent if you can; if not, as a separate pass that rereads only the
review package and the brief, not your own notes or verdict.

## Handing a brief to Antigravity

When the project sets `delegate.enabled` and its `.proofmark.toml` is trusted ("delegation is on" means both),
where the MCP server has `delegate_start` and agy is signed in, a brief can go to the Antigravity CLI instead of a
subagent, on the model the `models` tool names for the role ([models.md](models.md)):
`delegate_start(brief, base, branch, model=...)`. Then wait for it as [handoff.md](handoff.md) says, and read
`delegate_status(job)` when it is done or when you need it, not on a timer. A lean brief makes a change
(`kind="change"`, the default); a [review-round.md](review-round.md) prompt with `kind="review"` and `base` at the
commit under review gets a review that changes nothing. One job at a time, so never as part of a parallel fan-out.
Its `verification` checks the report, not the work: review the diff, or verify the findings, as you would any
agent's. agy is not sandboxed: it can run any command the owner could. It runs with its own permission prompts, so
a job may stall with no one to answer them (`delegate_status` reports it); only when the owner sets
`PROOFMARK_AGY_SKIP_PERMISSIONS=1` on their machine does it skip them. `read_paths` must be inside the repository,
its worktrees, the jobs folder or the system temp folder.

## Ultracode (Claude Code's Workflow tool)

With it off, run a workflow script only when the owner asks. With it on, script only a Batch or a closing check;
questions, lookups, Small tasks and a Feature's build stay with you, and a Feature's review gets plain agents. The
owner's time counts too:
- Before each launch, say how many agents and how long. Keep a launch to about 15 agents. If a stage runs past the
  time you gave, stop it and finish here.
- End the script wherever your judgment is needed: combining, sorting findings, settling CANNOT VERIFY,
  `metrics round`. So a Batch's agents are one launch, its closing check another, fix and re-review a third.
- Closing check: one finder per area, plus one for grouping and navigation when the project sets `ui.paths`; in a
  deep-pass area, a second finder split by actor. Verifiers take findings in batches of about 8 (with
  **Experiment `verify_plan`**, the batches `verify_plan` gives); a second verifier only for blocking or important
  gating findings. Round 2 and later check only what the fixes touched.
- Set each stage's model and effort from the `models` tool. No judge panels or extra critics: the gating rule and
  the reviewers' COVERED / NOT COVERED lists do that job. Antigravity stays outside the script. A script's cache
  isn't the ledger.

## Skills in a worktree

Outside Claude Code (which loads this skill from the plugin), the installed copy in `.agents/skills` is untracked,
so a new worktree lacks it. Read it in the main checkout (the folder above `git rev-parse --git-common-dir`), or run
`python bootstrap.py skills --repo <worktree>` from the proofmark repository. `.proofmark.toml` is tracked, so every
worktree has its own.
