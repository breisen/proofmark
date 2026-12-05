# The lead's state: ledger, digest, waiting, handing off

Part of the proofmark workflow ([SKILL.md](SKILL.md)). "The lead" is the session that sizes the task, gives work
out and combines it.

## The ledger

In a Batch or a Review, keep `ledger.md` in a temp folder outside the repo (your session's scratchpad, where your
agent has one; call that folder `$SCRATCH`), never in the repo. Add one line per task as it changes (issue, branch,
head SHA, status), and one per running job (an agent, a background command, a delegated Antigravity job, a CI
watch) with how its result will reach you. Record every decision you make for the owner as
`Ruling: <what> — <why> — <cost if wrong>`. When your context is summarised or reset, trust the ledger and
`git log`, not your recollection, and never re-dispatch a task the ledger lists as done. The final report lists
every Ruling.

## Read the digest, don't rebuild the state

To learn where things stand, call `status_digest(repo=...)` (about 500 tokens): the branch, ahead and behind
origin, how many files are dirty, the worktrees, running delegated jobs, the last metrics round logged for the
current change, and which experiment switches are on. It looks the round up under the current branch; when you log
rounds under another id (a PR number), pass it: `status_digest(repo=..., change="42")`. Read it, with the ledger, instead of rerunning `git status`,
`git worktree list`, `git log` and `delegate_status` one by one, and instead of rereading agents' reports to work out
what is done. Without the MCP server there is no digest: run `git status -sb` and `git worktree list` once, and
read the ledger.

## Waiting

Never sleep, and never poll in a loop: no `sleep` between checks, no calling a status command again and again in
your own turns. Each poll costs a full turn of context. Start long work so that its end reaches you:
- an agent or a Workflow script reports when it finishes;
- a slow command runs in the background (in Claude Code, `run_in_background`), and you are told when it exits;
- for a condition with no notification of its own (CI on a pull request, a delegated job), use a watcher that waits
  for you: `gh pr checks <N> --watch` in the background, or in Claude Code a Monitor with an until-condition.

Do other work meanwhile, or end your turn. A delegated Antigravity job is checked with `delegate_status(job)` when
its watcher fires or when you next need its result, not on a timer.

## Handing off

Hand off once your context passes about 250k tokens: a fresh session that reads the note costs less than carrying
the context on. First make sure every running job is in the ledger with how its result will arrive; while one is
missing, record it (or stop it) before you hand off, never after. Hand off too when a session ends mid-work.

Leave a short note where the next session will find it: the status comment on the tracking issue
(`github.tracking_issue`, when the project sets it), or the ledger. Without either, write it to
`<handoff.dir>/<branch>.md` (`{project}` in it is `project.name`; by default `~/.proofmark/handoff/<project.name>`),
outside the repository, and say where in your last message. Include the state, links to the issues, branches and
SHAs (link, don't copy), the running jobs from the ledger, the open Rulings, the next step and the skills and
section files to load. Never include secrets. For a standing rule (commit attribution, when to ask), name the memory
note or skill section that holds it rather than paraphrasing it. When the next session may not have that memory
(another machine, another agent), quote the rule exactly, with its date.
