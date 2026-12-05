---
name: app-test
description: Test the running Sanguity app with one agent, app-user-tester, that uses it as five kinds of user with no source: real goals walked from the screens' words, awkward and hostile input and each actor's limits along the way, errors quoted, load and noise measured, each feature's worth weighed, and a verdict. Use before a release, or at a closing check whose milestone changed pages people use, beside the area reviewers. Not for every pull request, and not for MCP servers (that is mcp-test). On trial: its rounds are logged apart and it is kept only if it finds what the reviewers miss.
---

# Testing the app as its users

One agent, `ratchet:app-user-tester`, beside the area reviewers of a closing check (the workflow skill's
§6): they read the code, it uses the app. It doesn't replace them and they don't brief it.

## Before you start

- **Install**: a throwaway install from the commit under test, on fictional data (`demo/generate.py`'s), on this
  machine. Never the shared dev install: it holds the owner's real records. Start it yourself.
- **Accounts**: an admin, a member and a viewer, a share link and a phone secret made for the tester, and a profile
  shared with the admin alone, for the not-found checks.
- **Scope**: the areas and pages the milestone changed, with their neighbours, and the README sections that describe
  them for users.
- **Model**: from the `models` tool, role `app-test`.

## Run

`Agent` with `subagent_type` `ratchet:app-user-tester`. The brief gives the address, the accounts, the
scope and the README sections, nothing about the implementation, and says "report in the format your instructions
give". Save the report in the scratchpad. Stop the install when it's in.

## After

- Its findings go through the verifier (§6 step 4) and are sorted with the area reviewers' (§6 step 5): gating to
  the fix agent, the rest one issue each in the Redesign backlog. A confirmed bug becomes a test before its fix is
  done.
- Its VIABILITY verdicts of trim, fold or remove go to the owner as one list: removing a feature is their decision.
- Log it apart: `metrics round --change "<milestone> app-test" --round 1 …`. After two milestones that ran it, tell
  the owner how many gating findings it found that the reviewers didn't, and propose keeping or dropping it.
