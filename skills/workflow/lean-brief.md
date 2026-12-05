# Lean brief for an agent

One self-contained page per agent: no chains of briefs, and no "see the earlier brief". Fill in the angle
brackets from the project's settings (§0 of the workflow skill), delete what doesn't apply (a line whose feature
the project doesn't set goes), and give it to an agent working in its own git worktree (in Claude Code,
`isolation: "worktree"`). Without subagents, work through it yourself in that worktree, one brief at a time.

```
TASK: <issue #N, its title>. Done when: <the issue's Done when, copied>.
BASE: <full sha of the base>   BRANCH: <name>
SCHEMA: <step number reserved for you, or "no schema change">   (only when the project sets schema.numbered_steps)
SHARED FILES other agents also edit: <those in shared_files this task touches, and any others you know of>
  Keep your changes to them small and contiguous so the combine is easy.
START FROM: <files and functions likely involved; what's already been ruled out>

RULES: load the proofmark workflow skill (proofmark:workflow in Claude Code, proofmark in
.agents/skills) and follow §3–§4: the firm rules in <rules.file> and <rules.extra, one per line>,
prove-it for bugs (the test fails on BASE first), the self-check classes, revert proof for every fix and
guard. If your worktree has no .agents/skills/proofmark, read it in the main checkout (the folder above
`git rev-parse --git-common-dir`), or run `python bootstrap.py skills --repo <worktree>` from the
proofmark repository.
- Fictional data only. Don't read .env files or real user data.   (unless rules.fictional_data is false)
- Run tests with: <tests.run_one>. Run only the tests your change touches, plus the ones select_tests adds.
- Long check (only when the project sets long_check.command): run only your own new checks; don't run the
  full <long_check.command>. The lead does that once for the combined branch.
- Commit on your branch, ending each message with this trailer: `<the Co-Authored-By line from the lead's own
  session instructions; an agent outside Claude Code has none of its own>`.
- Don't push, open PRs, redeploy dev, tag, or start subagents.

REPORT (under about 40 lines):
STATUS: done | partly done | blocked
HEAD: <sha>   COMMITS: <subjects>
RAN: <command> exit=<n>: pass | fail | not run | blocked, with the reason   (one line each;
  "fails before" shown on BASE for each new test)
REVERT PROOF: <test> red with <fix> reverted, green restored; tree clean
SELF-CHECK: <each class in selfcheck.classes>, each CLEAR file:line | FIXED | N/A (why)
DEVIATIONS: <from the brief, with the reason>
NOTICED, NOT FIXED: <one line each, for the backlog>
NEEDS: <anything the lead must decide>
```
