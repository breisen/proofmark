---
name: mcp-test
description: Maintainer-only, for proofmark's own MCP server. Tests it with three testers in order, each handing its report to the next: mcp-blackbox-tester (the server as a client sees it), mcp-whitebox-tester (the source, and each black-box finding settled), mcp-ux-tester (noise, ease of use and viability for the agent that will use it, and the final verdict). Use only when working in the proofmark repository itself, when a tool or endpoint is new or changed, before it is pushed. Not for a project that uses proofmark, and not for MCP servers you only use.
---

# Testing an MCP server

For maintainers of proofmark, in the proofmark repository. It ships with the plugin but has no use in a project
that only uses proofmark.

Three agents, in this order, one at a time. Each returns a report; you paste it, whole, into the next brief. Nobody
fixes anything until the third report is in: a tester who edits the code is no longer testing it.

## Before you start

Collect, so each brief is one self-contained page:

- **Endpoints**: every URL under test, and which audience each is for.
- **Start**: the exact command that starts the server, and the folder to run it from. Start it yourself if it isn't up.
- **Source and tests**: the folders the white-box tester may read, and the test command.
- **What it serves**: the skill or workflow whose steps the tools do, so the UX tester can walk real tasks.
- **Fixtures**: throwaway repositories or data the testers may point tools at. Never a real checkout or real records.
  A new fixture's `.proofmark.toml` is untrusted, so `select_tests` gives it no command. To test the trusted path,
  start the server with `PROOFMARK_TRUST_FILE` set to a store in the scratchpad and trust the fixture in that store
  (`proofmark_config.py trust --repo <fixture> --yes` with the same variable set). Never the owner's own store.
  Test the untrusted path too.
- **Report folder**: a folder in the session's scratchpad where each report is saved as it arrives.

## Run

1. **Black box.** `Agent` with `subagent_type` `proofmark:mcp-blackbox-tester`. The brief gives the
   endpoints, the start command and the fixtures, and nothing about the implementation. Save the report as
   `1-blackbox.md`.
2. **White box.** `subagent_type` `proofmark:mcp-whitebox-tester`. The brief gives the source and test
   paths, the test command, and the black-box report in full. Save as `2-whitebox.md`.
3. **UX.** `subagent_type` `proofmark:mcp-ux-tester`. The brief gives the endpoints, where the descriptions
   live, the skill or workflow the server serves, and both earlier reports in full. Save as `3-ux.md`.

Run them in sequence, not in parallel: the second tester's job is to settle the first's findings, and the third's
is to weigh all of them. Each brief says "report in the format your instructions give", and you check that it did.

## After

- The UX report's CONSOLIDATED list is the work list, ranked. Its VERDICT says whether to ship, fix first or rethink.
- **Fix with one agent** given the whole list, not one per finding. Then run the black-box tester again on the tools
  that changed, with the first black-box report so it can say what is now different.
- A CONFIRMED white-box finding becomes a test in the server's suite before the fix is called done.
- Findings about descriptions or the skill text (class DESC, aspect ease) are edits to words, and ship with the fix.
- Log nothing to the project's metrics; these rounds measure the MCP server under test, not the project's work.
