# Models

Part of the proofmark workflow ([SKILL.md](SKILL.md)). Read it before you give any work out.

Each job has a role, and [models.json](models.json) (or the project's `models.file`) says which model takes it. Ask
the `models` tool (`models(role="closing-check")`) before giving work out: it returns the Claude Code `model` and
`effort` for the agent or workflow stage, an `agent_options` line (`{"model": ..., "effort": ...}`) to pass into the
agent call as it is, and, when the project sets `delegate.enabled`, the Antigravity model to pass to `delegate_start`
when the role uses one, from what agy offers now and with quota left. Without the tool, read models.json as its
`about` says. Tell it about the job:
- `size="small"` for a Small task (§1) with no risk line: PR review drops to medium effort, implementation to
  Sonnet. Most changes are small, so this is where most of the saving is.
- `risk=True` when `review_package` lists a risk (a path in `review.risks`), or the change touches a class in
  `review.risk_classes`: PR and closing-check reviewers take the `security-review` model. Risk overrides size.
- `escalate=1`, then 2, when the same class fails two rounds in a row (§6 step 8): it climbs the role's ladder
  (e.g. Opus high, xhigh, max). Past the top it tells you to ask the owner.

## Always pass the model in

Every agent and every workflow stage gets its model and effort from the tool, set on the call itself
(`model: 'opus'`, `effort: 'high'`, or the `agent_options` line), never left out. An agent started without them
inherits your session's model, which is how fixes meant for Sonnet ran on Opus. Don't switch your session's model to
change an agent's. If the owner switched the session's model for a check, tell them when it's done so they can
switch back. The drift report (`metrics drift`, [measuring.md](measuring.md)) shows what each agent really ran with.

Which role each kind of agent asks for:

| Agent | Role |
|---|---|
| implementer (a slice, a batch issue) | `implement` |
| fixer (findings, rebases, CI failures, merges), check-runner | `fix` |
| reviewer of a change | `pr-review` (`security-review` with `risk=True`) |
| reviewer at a closing check | `closing-check` |
| verifier at a closing check | `closing-verifier` |
| verifier of a PR round | `closing-verifier`; with **Experiment `cheap_fix`**, `pr-verifier` |
| wide read-only search | `search` |
| choosing a design that is hard to undo | `design-judge` |
| app user tester | `app-test` |

## Which models, and which never

- **A model in `models.ask_first` is never picked** (by default Fable: not unless absolutely necessary, and ask
  first). Where it would help most (closing checks, security re-reviews, design judging) the tool offers it under
  `ask_first`; use it only when the owner approves it for that job. Opus for you, implementation, reviews and
  verifiers (but Sonnet first for `pr-verifier`, on trial with **Experiment `cheap_fix`**); Sonnet for fixes,
  rebases and CI; Haiku for wide searches. Nothing that must run a check goes below
  medium.
- **A second opinion** from Antigravity on the `second-opinion` model: when and how is in
  [review-rounds.md](review-rounds.md).
- Claude models through Antigravity use Google's quota, not the owner's Anthropic plan. So when `models` answers
  `prefer: "antigravity"` for `implement` or `fix` (their `prefer_antigravity_claude`), it has a Claude model there
  with quota: send one self-contained brief to it with `delegate_start` ([delegation.md](delegation.md)). An
  escalated job (`escalate` above 0) doesn't get that answer, unless `PROOFMARK_CLAUDE_SHORT` is set: it takes the
  stronger Claude pick. Only one
  job runs at a time, so other slices of a batch, a brief that needs this session's context, and any brief while
  `delegate_start` says busy take the Claude pick. Review its diff like any agent's. With
  `PROOFMARK_CLAUDE_SHORT=1` set, those roles prefer Antigravity even when its pick is a Gemini model, so the owner
  needn't tell every session when Claude usage is short. Antigravity is asked only when the project sets
  `delegate.enabled`.
- The owner can leave a model out with `PROOFMARK_CLAUDE_MODELS` (e.g. `opus,sonnet,haiku` where Fable costs credits).
- Reorder models.json from what the metrics show each model found ([measuring.md](measuring.md)), not from guesses.
