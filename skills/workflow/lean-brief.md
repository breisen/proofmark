# Lean brief for a Sanguity agent

One self-contained page per agent: no chains of briefs, and no "see the earlier brief". Fill in the angle
brackets, delete what doesn't apply, and give it to an agent working in its own git worktree (in Claude Code,
`isolation: "worktree"`). Without subagents, work through it yourself in that worktree, one brief at a time.

```
TASK: <issue #N, its title>. Done when: <the issue's Done when, copied>.
BASE: <full sha of the base>   BRANCH: <name>   SCHEMA: <number reserved for you, or "no schema change">
SHARED FILES other agents also edit: <db.py SCHEMA, browser_check.py, check.yml, atrest.FIELDS, app.css ...>
  Keep your changes to them small and contiguous so the combine is easy.
START FROM: <files and functions likely involved; what's already been ruled out>

RULES: load the Sanguity workflow skill (ratchet:workflow in Claude Code, ratchet in
.agents/skills) and follow §3–§4: the firm rules, prove-it for bugs (the test fails on BASE first), the
self-check classes, revert proof for every fix and guard. If your worktree has no
.agents/skills/ratchet, read it in the main checkout (the folder above
`git rev-parse --git-common-dir`), or run `python bootstrap.py skills --repo <worktree>` from the
ratchet repository.
- Fictional data only. Don't read .env files or real records.
- Run only the tests your change touches, plus your own new browser checks (a small script against a
  demo server). Don't run the full browser_check; the lead does that once for the combined branch.
- Commit on your branch, ending each message with this trailer: `<the Co-Authored-By line from the lead's own
  session instructions; an agent outside Claude Code has none of its own>`.
- Don't push, open PRs, redeploy dev, tag, or start subagents.

REPORT (under about 40 lines):
STATUS: done | partly done | blocked
HEAD: <sha>   COMMITS: <subjects>
RAN: <command> exit=<n>: pass | fail | not run | blocked, with the reason   (one line each;
  "fails before" shown on BASE for each new test)
REVERT PROOF: <test> red with <fix> reverted, green restored; tree clean
SELF-CHECK: ACC ENC IN OUT NET CFG FAIL DATA A11Y DESIGN DOC TEST, each CLEAR file:line | FIXED | N/A (why)
DEVIATIONS: <from the brief, with the reason>
NOTICED, NOT FIXED: <one line each, for the backlog>
NEEDS: <anything the lead must decide>
```
