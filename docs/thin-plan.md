# Thin proofmark: plan

Status: in progress on branch `thin` (2026-12-06). Merged into `main` only after the Superpowers trial week ends
(2026-12-13), so Sanguity's trial runs on 0.6.0 unchanged.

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
