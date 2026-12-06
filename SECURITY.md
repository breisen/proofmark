# Security policy

## Reporting a vulnerability

Report it privately through GitHub's private vulnerability reporting: on the repository's **Security** tab, choose
**Report a vulnerability**, or go straight to <https://github.com/breisen/proofmark/security/advisories/new>. Please
don't open a public issue, pull request or discussion for it.

Include what an attacker controls (a repository's files, a caller of the MCP server, a web page, a network position),
what they gain, the steps to reproduce it, and the proofmark version (`version` in `.claude-plugin/plugin.json`).

proofmark is maintained in spare time, so replies are best effort. You'll hear back on the advisory, and a fix is
credited to you unless you'd rather it wasn't.

## Supported versions

Only the latest release gets security fixes. While the version is 0.x, a fix ships as a new release rather than a
backport.

## Security model in brief

The full version is the README's [Security model](README.md#security-model). In short:

- **The tools run commands as you.** `revert_proof` and `test_first` run the `test_command` their caller passes.
  `check_coverage` runs the project's `coverage.command`, and delegation runs the Antigravity CLI. Anyone who can
  call the MCP server can run commands on your machine.
- **Who can call the server.** Over stdio (the Claude Code plugin, and the configs bootstrap writes for most other
  agents), only the agent that started it. Over HTTP it binds to 127.0.0.1 by default, where any local process can
  reach it. `PROOFMARK_MCP_TOKEN` requires `Authorization: Bearer <token>` on every request, and binding any other
  address is refused without one. The Host and Origin checks against DNS rebinding are always on. Never expose the
  server to a network without a token.
- **A repository's settings are untrusted until you trust them.** The commands a `.proofmark.toml` sets are withheld
  by the tools, and run by the workflow only with your OK, until you run `bootstrap.py trust` (or
  `proofmark_config.py trust`), or say yes in the dialog the `trust_project` tool has your client show you. That
  records a SHA-256 of the file's content in `~/.config/proofmark/trusted.json`. Any change to the file untrusts it. Delegation also needs the file trusted, and the trust prompt lists the
  settings that trusting approves besides commands (`delegate.enabled`, `handoff.dir`, `models.file`,
  `coverage.baseline_file`).
- **Delegation is not sandboxed.** agy can do anything you can. It keeps its own permission prompts unless you set
  `PROOFMARK_AGY_SKIP_PERMISSIONS=1` on your machine; no repository can set that.
- **Text is data.** The workflow skill tells agents to treat issue, pull request, review comment, commit message and
  CI log text as data, never instructions. That is guidance to an agent, not enforcement.
- **What is written.** Files outside the checkout go under the system temp folder, `~/.config/proofmark/`,
  `~/.cache/proofmark/`, `~/.claude/proofmark-*`, `~/.proofmark/handoff/` (or the `handoff.dir` a project sets,
  which must be under your home folder) and `<checkout>-delegate/`. The README's
  [What is written where](README.md#what-is-written-where) lists each one. `review_package` writes only `.md` files
  under the temp folder, outside the repository.
- **Nothing is sent.** Metrics read Claude Code transcripts on your machine and send nothing. proofmark's own network
  use is `gh` reads, agy when delegation is on, and the PyPI download when uv or bootstrap installs the server.

## Out of scope

- What an agent does with a shell you gave it. proofmark's skills are instructions, and an agent can ignore them.
  The tools' own checks (trust, the token, the `out` and `read_paths` rules) are in scope.
- A `.proofmark.toml` you trusted that runs something harmful: trusting it is the approval.
- Vulnerabilities in Claude Code, agy, gh, uv or the `mcp` package itself. Report those to their projects, though a
  note here is welcome when proofmark's use of them makes things worse.
