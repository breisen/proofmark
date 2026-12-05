# Measuring

Part of the proofmark workflow ([SKILL.md](SKILL.md)).

Whether this workflow pays is measured, not assumed. Claude Code agents' token use and full long-check runs (the
commands `long_check.run_pattern` matches) come from their transcripts on their own; other agents' runs aren't
measured. Each record carries `project.name`, and reports show only this project unless asked for all. Each record
also stores the `[experiments]` switches that were on when it was written. Two things only you can record, with
`python3 <this skill's folder>/scripts/metrics` or the `metrics_*` tools:
- **After each review round's fixes** (or after sorting, when nothing gates): `metrics round --change <branch or
  PR number> --round <n> --gating <n> --other <n> --confirmed <n> --rejected <n> --unresolved <n> --fix-induced <n>
  --fixed <n> --tests-added <n> --classes <ids> --tier <none|light|standard|deep>
  --action <stop|re-review|escalate|tell-owner>`.
  `--fix-induced` counts gating findings in code the previous round's fixes added; `--fixed` the round's gating
  findings that were fixed and checked (with the `metrics_round` tool, mark each such finding `fixed`). The tier and
  action are the round's, as [review-rounds.md](review-rounds.md) gives them: `stop` only on a round that found
  nothing that gates. Add how findings were verified: `--verified <n>`
  (checked by a verifier), `--auto-accepted <n>` (accepted on an artifact, no verifier), `--audited <n>` and
  `--audit-rejected <n>` (the backlog audit, with **Experiment `verify_plan`**: every backlog finding until 50 have
  been audited for the reviewer model, then one in five). Add who reviewed, as
  the `models` tool picked it: `--role pr-review --model opus --effort high`. With the `metrics_round` tool, give
  `findings` with each one's `found_by` (the model or models that reported it, the second opinion included) and the
  per-model counts are worked out. The report's Models section then shows what each model found, and what only it
  found; reorder models.json from that, not from guesses.
  `metrics_round` refuses a record that doesn't add up (more fix-induced or fixed findings than gating ones, a round
  out of order or repeated, a tier lower than an earlier round's, `stop` on a round with gating findings, even fixed
  ones): correct the
  numbers, don't work around it.
- **When a bug turns up in merged code:** `metrics escaped --change <the change it got through, or unknown>
  --found-by owner|dev|review|ci|user --class <id> --issue <n>`.

At the end of a milestone, or every ten changes or so, run `metrics report --github` and
`metrics report --by change --github --limit 20` (cost per change; it needs the branch or PR as `--change` above).
Both split before and after `metrics.adopted` when the project sets it; `--split <date>` splits elsewhere. Put their
numbers in the status comment (on `github.tracking_issue`, when the project sets it). They are judged against
`metrics.targets`. A step that shows no gain after a fair trial gets proposed for removal: a step nobody can show
helps costs tokens on every load.

- **Weighted cost** is the figure to compare: cache reads are cheap and output is dear, so a raw token count
  misleads. The report's experiments comparison gives weighted cost per change and gating findings per round, by
  tier, for each set of switches, with how many changes stand behind each number. Propose turning a switch on by
  default only when its cost falls and its gating findings, escaped bugs and audit rejections don't rise, over
  enough changes to say so.
- **Drift:** `metrics drift` shows which model and effort each agent actually ran with, against what the models
  table says for its role. An agent on the wrong model is a brief that left its options out
  ([models.md](models.md)).
