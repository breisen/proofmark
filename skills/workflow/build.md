# §2 Find the code, §3 Build

Part of the proofmark workflow ([SKILL.md](SKILL.md)).

## §2 Find the code

- The map is in the files `docs.map` names: what lives where, how to run things, and which test file covers what.
- When the project sets `docs.code_graph_dir` and that folder exists, ask the code-graph tool that built it first
  (for example graphify's MCP server: `query_graph`, `affected`). Proofmark doesn't provide these tools; without them,
  read the folder's report directly. Don't build a graph for a single task.
- Read the code a change calls, not only the lines it edits.

## §3 Build

**Firm rules** are in the project's rules file (`rules.file`), plus any stated in `rules.extra`. Read them before
you build. Tests enforce most of them, so they are a reminder, not the guard. In every project:
- Test and demo data is fictional, never real people's (unless the project sets `rules.fictional_data = false`).
- Prefer removing surface to adding guards.
- When the project sets `schema.numbered_steps`, a schema change is a new numbered step, described in
  `schema.doc`, with numbers assigned up front for parallel sessions.

**Bugs are prove-it:** the test fails on the base commit before you fix anything. Unit and integration tests
always; slow checks (the long check, browser steps) only when they guard a bug. Then revert proof
([verify.md](verify.md)).

**Features are test-first:** commit the failing test on its own first, then the code. The tests-only commit
changes nothing but test files (`tests.dirs` or `tests.files`); a docs line, a fixture outside them or a
one-line stub makes it a code commit. Commit the test red, not skipped. Then build the feature in the commits after
it, and prove the order with `test_first` ([verify.md](verify.md)). A Feature sliced as in §1 does this for each
slice that adds behaviour.

**Neither:** a pure refactor (behaviour unchanged) adds no test: the existing tests stay green before and after, and
the report says so instead of giving a TEST FIRST or REVERT PROOF line. A change that alters behaviour isn't a
refactor, however small.

**Hard bugs:** build a fast, deterministic pass/fail signal before forming any theory. That signal is the main
work. In order of preference: a failing test at the right seam; a replay of a minimal fictional file or payload;
a loop that feeds malformed input; `git bisect run`. Pin the time and seeds. Find the root cause before changing
code; when it's unclear, log at each component boundary rather than guessing.

**Self-check before review:** answer every class that applies to the diff, as [self-check.md](self-check.md) says.
