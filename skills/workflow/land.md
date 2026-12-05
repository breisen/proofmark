# §5 Land

Part of the proofmark workflow ([SKILL.md](SKILL.md)).

- Commit verified work without asking. Subjects say what changed. Put `Closes #N` in the body. End each message
  with the Co-Authored-By trailer your session's instructions give, and tell every agent you brief to do the same.
  Where the project's memory says otherwise about attribution, memory wins.
- **Raise the coverage baseline with the change** (when the project sets `coverage.command`): on the branch about
  to merge, once its last code commit is in, run `check_coverage(update=True)` and commit `coverage.baseline_file`
  in the same pull request, so the merge carries the new baseline. It only ever rises; a run that isn't higher keeps
  it. In a Batch only the lead does this, once, on the combined branch: agents' baselines would conflict.
- A user-visible change gets an entry under `changelog.section` in `changelog.file`, unless the project sets
  `changelog.file = ""` (no changelog).
- A structural edit of a large shared file (re-indenting or moving blocks of one in `shared_files`) conflicts with
  every open PR touching it. Check them first (`gh pr list --json number,files --jq '.[] | select(any(.files[];
  .path == "<path>")) | .number'`; a `--search` matches text, not changed files), then land the structural commit
  first and alone, or keep it last in a stack and redo it on the new default branch rather than rebase it.
- Pull requests: with `git.open_prs = "ask"` (the default), only when the owner says so; with `"auto"`, open one
  when a stack is tested. A tested stack is one PR, merged by `git.merge_method` after one CI run. Merge-commit
  subjects name the PR and any conflict decisions.
- **Watch CI after every PR you open or push to**, without being asked, and without polling it yourself: run
  `gh pr checks <N> --watch` in the background, or in Claude Code a Monitor that waits until nothing is pending, and
  act when it reports ([handoff.md](handoff.md), Waiting). Fix each failure on the branch, push, and watch again.
  Report when it's green or blocked on something real; the merge is still the owner's.
- **After every merge to `project.default_branch`, redeploy dev from it**, when the project sets
  `deploy.dev_after_merge`: run `deploy.dev_command` (`$PROOFMARK_DEV_DEPLOY` wins) with the branch name; dev then
  answers at `deploy.dev_url` (`$PROOFMARK_DEV_URL` wins). Do it without asking only when `project_config` says the
  file is trusted, or the command comes from `$PROOFMARK_DEV_DEPLOY`; otherwise show the owner the command and ask
  first. Check it answers, and say so in the report. Deploying a branch before its merge changes a shared install:
  ask first unless the owner asked. With no command set, this machine has no dev install.
- **Never tag or release without stopping to tell the owner**, even when the release bar is met (when the project
  sets `github.milestones`: nothing open on the milestone carries a label in `github.severity_labels`).
- When the task is done, and the project's instructions (AGENTS.md or CLAUDE.md) or the owner ask for a
  post-mortem, run the post-mortem skill before your final message (`proofmark:post-mortem` in Claude Code,
  `proofmark-post-mortem` where it is installed in `.agents/skills`).

## Issues and milestones

Changes on GitHub are seen by everyone watching the repository. Beyond what this skill tells you to file or post
(backlog issues in §6 step 5, the hand-off comment), make them when the owner asked, or ask first.
- A new issue gets *Problem / Proposal / Done when*, a label from `gh label list` (`github.bug_label` for a bug),
  and, when the project sets `github.milestones`, the milestone of the feature group or batch it belongs to.
  Findings that don't gate go to the backlog ([review-rounds.md](review-rounds.md), step 5).
- Only a closing keyword closes an issue: `(#N)` in a subject doesn't. Each commit body says `Closes #N`, and the
  pull request body lists every issue it does, one `Closes #N` each. With milestones, put the pull request on the
  milestone.
- Before opening the pull request, run `github_issues(branch=...)`, and `github_issues(pr=N)` before asking for the
  merge. Each issue the work did must be in `will_close`. One in `will_not_close` is added to the body, or stays open
  on purpose and the body says why. Move each `not_on_milestone` issue, or say why it stays where it is.
- After the merge, run `github_issues(pr=N)` again. Close each `still_open` issue the work really did, with the
  commands it gives, and close the milestone once nothing on it is open.
