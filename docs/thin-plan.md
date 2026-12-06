# Thin proofmark: plan

Status: done and merged as 0.7.0 (2026-12-06). The owner dropped the planned trial week: day 1 showed Superpowers
and the gates working together, and a week couldn't measure quality anyway. 2026-12-13 is a checkpoint on the first
week's numbers. Reviewed before merging by a correctness reviewer and a security reviewer; their gating findings are
fixed with tests and revert proof.

proofmark becomes a thin layer on top of Superpowers (`superpowers@anthropic-plugin-directory`): the deterministic
gates and the measurement Superpowers doesn't have, in Python, interfacing with Superpowers and never forking it.
Superpowers does the process (plans, test first, subagents per task, reviews, finishing a branch). The parked Rust
design (branch `rust-design`, docs/design.md) is the record of the analysis; its suggestion-box mapping and token
levers inform what is kept here.

## Keep

| Part | Why |
|---|---|
| Tools: `select_tests`, `revert_proof`, `test_first`, `check_weakened`, `check_coverage`, `self_check`, `project_config` | The gates: proofs checked against git, nothing quietly weakened, the project's tests and self-check classes. Superpowers has none of these. |
| Tools: `models`, `delegate_start`, `delegate_status`, `delegate_cancel` (with `review_package` behind them) | Gemini second opinions through agy, and agy's Claude quota later. |
| Tools: `metrics_report`, `metrics_escaped`, `github_issues` | Cost and escapes per change; issues a branch closes. |
| The model-routing hook (`hooks/`) | Subagent models without forking Superpowers. |
| Skills: `post-mortem`, `app-test`; agent: `app-user-tester` | Used; Superpowers has no equivalent. |
| The dev endpoint's tools and the stdio server | Developing proofmark itself. |
| `.proofmark.toml` and its config module | Sanguity's rules live there. |

## Cut

| Part | Replaced by |
|---|---|
| The `workflow` skill and its section files | Superpowers, plus a short `gates` skill naming when to call proofmark's tools |
| Role agents: implementer, fixer, reviewer, verifier, check-runner; `brief` (tool and script) | Superpowers' subagents |
| `verify_plan`, `status_digest`, `verify_report`, `metrics_round`, `metrics_next` (planning.py) | Superpowers' review loop and ledger |
| The `[experiments]` table and its switches | Nothing: the behaviours they switched belonged to the cut workflow |
| The mcp-test skill and three MCP-tester agents in the plugin | Kept, but moved into this repository's own `.claude/` (maintainer-only, not shipped to every session) |

Decided later, with the trial's numbers: the HTTP server and multi-client setup in `bootstrap.py` (agy delegation
still needs its `.agents` setup), and which config keys go with the cut parts.

## Add

- A short `gates` skill: at Superpowers' "verification before completion" and "finishing a development branch",
  which tools to call and what blocks (what Sanguity's memory note says during the trial, moved into the plugin).
- `proofmark verify`: one call bundling select_tests and its run, revert_proof or test_first, and check_weakened,
  with a one-line verdict.
- The two set-aside fixes: `tests.mentions` in select_tests (#19) and `trust_project` (#24).
- check_weakened flags any change to `.proofmark.toml`.

## Slices

1. Skills and agents: remove the workflow skill and role agents, move mcp-test into `.claude/`, add the gates skill.
2. Tools: remove brief, planning (verify_plan, status_digest), verify_report, metrics_round and metrics_next, and
   `[experiments]`, with their tests.
3. Bring in `tests.mentions` and `trust_project`; check_weakened flags `.proofmark.toml` changes.
4. `proofmark verify`.
5. Docs (README, AGENTS.md, CONTRIBUTING, SECURITY, CHANGELOG), sizes compared, version 0.7.0.

Each slice ends with the full suite green, check-weakened clean, and the README's claims rechecked.

## Status (2026-12-06)

Slices 1 to 5 are done on `thin`; the full suite passes (361 tests, test_delegate.py included) and `claude plugin
validate` passes. Proofs: test_first for `verify` (6f92209 red, 7de5738 green); revert_proof for the settings-file
flag (bc3cefd..e546ea5).

check-weakened from origin/main reports three hits, each with its reason: `tests/test_roles.py` and
`tests/test_planning.py` deleted (they tested the role agents, `brief`, `verify_plan` and `status_digest`, all
removed), and more assertions removed than added (-438 +73), from those two files, the old workflow skill's tests in
test_skill.py and the round, next-step and experiment tests whose tools were removed.

Sizes, origin/main to `thin`: skill and agent text that loads into agents' context 1,610 to 280 lines; code 9,131 to
8,199; tests 7,704 to 6,359.

**Left for later**, decided with the first weeks' numbers:
- The HTTP server, the dev endpoint's transport, and `bootstrap.py`'s setup for six clients (about 1,500 lines);
  agy delegation still needs its `.agents` setup.
- The metrics script's `round` and `next` subcommands and its experiment-switch reading, now used only for records
  from before 0.7.0; their direct tests went with the tools.
- Whether `self_check` earns its place beside Superpowers' reviews.
