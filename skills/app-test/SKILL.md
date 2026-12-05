---
name: app-test
description: Test the project's running app with one agent, app-user-tester, that uses it as each of the project's personas (app_test.personas in .proofmark.toml) with no source: real goals walked from the screens' words, awkward and hostile input and each actor's limits along the way, errors quoted, load and noise measured, each feature's worth weighed, and a verdict. Only for a project that sets app_test.start. Use before a release, or at a closing check whose milestone changed pages people use, beside the area reviewers. Not for every pull request, and not for MCP servers (that is mcp-test). On trial: its rounds are logged apart and it is kept only if it finds what the reviewers miss.
---

# Testing the app as its users

One agent, `proofmark:app-user-tester`, beside the area reviewers of a closing check (the workflow skill's
§6): they read the code, it uses the app. It doesn't replace them and they don't brief it.

Only when the project sets `app_test.start`; read the `app_test` values with the `project_config` tool (the
workflow skill's §0). `app_test.start` and `app_test.seed` are commands from `.proofmark.toml`: run them without
asking only when `project_config` says the file is trusted. Otherwise show them to the owner and run them only with
their OK (the workflow skill's §0, Trust).

## Before you start

- **Install**: a throwaway instance from the commit under test, on this machine, started with `app_test.start`
  (`{port}` filled in with a free port) and filled with fictional data by `app_test.seed`. It answers at
  `app_test.url` with `{port}` filled in the same way, or at http://127.0.0.1:{port} when url is empty. Give the
  tester that exact address. Never a shared, dev or production install: those may hold real
  people's data. Start it yourself.
- **Accounts**: one for each of `app_test.accounts`, made for the tester on that instance, plus whatever the
  project's limits need (a resource another account owns, a link or token that can be revoked), so the tester can
  check that one account can't reach another's data.
- **Scope**: the areas and pages the milestone changed, with their neighbours, and the parts of
  `app_test.user_docs` that describe them for users.
- **Hidden**: `app_test.hidden_paths`, or, when it is empty, the whole repository except `app_test.user_docs`. The
  brief says so.
- **Model**: from the `models` tool, role `app-test`.

## Run

`Agent` with `subagent_type` `proofmark:app-user-tester`. The brief gives the address, the accounts, the personas
(`app_test.personas`), the scope, the user docs and what is hidden, the actors (`review.actors`), the widths
(`ui.viewports`, when the project sets `ui.paths`), `project.description`, and any firm rule about what the app
must never say to its users (from `rules.file` and `rules.extra`), nothing about the implementation, and says
"report in the format your instructions give". Save the report in the scratchpad. Stop the instance when it's in.

## After

- Its findings go through the verifier (§6 step 4) and are sorted with the area reviewers' (§6 step 5): gating to
  the fix agent, the rest one issue each in the backlog. A confirmed bug becomes a test before its fix is done.
- Its VIABILITY verdicts of trim, fold or remove go to the owner as one list: removing a feature is their decision.
- Log it apart: `metrics round --change "<milestone> app-test" --round 1 …`. After two milestones that ran it, tell
  the owner how many gating findings it found that the reviewers didn't, and propose keeping or dropping it.
