# §6 Review rounds that converge

Part of the proofmark workflow ([SKILL.md](SKILL.md)). The prompts for reviewers and verifiers are in
[review-round.md](review-round.md).

## Steps

1. **Package:** `sh <this skill's folder>/scripts/review-package BASE HEAD [OUT]` writes the commits, files and
   diff to one file. Reviewers read that file, and look outside the diff only for a named risk. `OUT` (and the
   `review_package` tool's `out`) must be a `.md` file under the system temp folder and outside the repository,
   and may already exist only as an earlier `review-*.md`.
2. **Pick the depth, then brief** with [review-round.md](review-round.md): the package, the issue's *Done when*, the
   self-check, but not your verdict. Depth scales with risk, not size: a path in `review.risks` (by default auth,
   data and schema, CI, test helpers, and untrusted input: parsers, importers, uploads), a change touching a class
   in `review.risk_classes`, data mutation, or a deleted check gets the deep pass. A "small refactor" in those paths
   counts as risky until shown otherwise. For a deleted guard, run `git log -S` to see whether a fix added it. The
   tier this gives is under [Review tiers](#review-tiers).
3. **Every finding names its actor**, one of `review.actors`. A finding where that actor already has the power the
   exploit grants is dropped.
4. **Verify before relaying:** a fresh agent per batch of about 8 findings runs the verifier prompt in
   [review-round.md](review-round.md), on the `closing-verifier` model ([models.md](models.md); without subagents: a
   separate pass, as in [delegation.md](delegation.md)). With **Experiment `cheap_fix`**, a PR round's verifiers
   take the `pr-verifier` role instead. With **Experiment `verify_plan`**, verify only what
   [Verify plan](#verify-plan) says. Only confirmed and unresolved findings reach you, and you still check each one
   you relay.
5. **Sort:** gating means a regression in a path the round changed, data safety, privacy, security, or an
   accessibility blocker. Everything else gets one issue each in the backlog (on the `github.backlog_milestone`
   milestone when the project sets `github.milestones`), labelled with one of `github.backlog_labels`, or with the
   privacy entry of `github.severity_labels` for a trade-off needing the owner. A data-safety fault that predates
   the round, in a path the round didn't change, goes to the backlog labelled with the pre-existing entry of
   `github.backlog_labels` and the data-safety entry of `github.severity_labels`. Where the project has no such
   entry, use the closest label `gh label list` shows, and say so. Findings bundled into one issue (a closing
   check's issue per area) take the most serious label of any of them (the first that applies in
   `github.severity_labels`), or those items get their own issue: the release bar reads labels. Requirements the
   reviewer could not verify from the diff come back as their own list, and the lead settles each. When nothing
   gates, log the round now with its tier and action `stop` ([measuring.md](measuring.md)).
6. **Fix with one agent** given the whole list of gating findings, not one agent per finding, on the `fix` role.
   With **Experiment `cheap_fix`**, the fixer gets only the gating findings (backlog findings go to issues, not to
   the fixer) and starts from each one's verifier output: the three cites (where the input enters, the harmful
   operation, the missing defence) and the repro, so it doesn't search again. Once the fixes are checked, log the
   round with its tier, its action and `--fixed` ([measuring.md](measuring.md)). Then run one scoped re-review as
   the next round: each fix checked, and the code it added attacked.
7. **Make it a check:** for a confirmed gating bug, write a pattern that matches it and show that it hits the
   original. Widen it one step at a time, stopping when most matches are noise. Keep it as a test in `tests.dirs`.
   The same class turning up in two rounds always becomes a test.
8. **Stop** when a round finds nothing that gates. After round `review.remove_surface_round` (3 by default), do a
   remove-surface pass before the next round; tell the owner if round `review.tell_owner_round` still gates; never
   go past `review.max_rounds`. The same class failing two rounds in a row means changing approach or model: ask
   `models` again with `escalate` one higher, and at the top of the ladder ask the owner. `metrics_next` says which
   of these applies now.
9. **Before a release**, or at a closing check whose milestone changed pages people use, also run the `app-test`
   skill when the project sets `app_test.start`: one tester using the app as each of `app_test.personas`. Its
   findings are sorted as in step 5.

## Each round's action

Every round ends in one action, logged with the round (`metrics_round`'s `action`). `metrics_round` refuses `stop`
on a round with gating findings, fixed or not (and, given `findings`, while an unresolved one gates); the other
actions are yours to get right:
- `stop`: the round found nothing that gates. A round with gating findings never logs `stop`, even once they are
  fixed: its re-review is the next round, and that round logs `stop` when it finds nothing.
- `re-review`: the round's gating findings were fixed (give how many with `--fixed`); a scoped re-review follows as
  the next round.
- `escalate`: the same class failed two rounds in a row; the next round runs one step up the role's ladder.
- `tell-owner`: round `review.tell_owner_round` still gates, `review.max_rounds` is reached, or the ladder is at
  its top.

## Review tiers

Every round logs a tier: `none`, `light`, `standard` or `deep`. Within one change the tier only goes up: a fix that
touches a risk path raises the next round's tier, and nothing lowers it (`metrics_round` refuses a lower one).

Without the experiment, the depth rule in step 2 gives the tier: `deep` for the deep pass, `standard` otherwise.

**Experiment `review_tiers`**: pick the tier from `review_package`'s risks and deleted guards, and the diff:
- `none`: the diff changes no behaviour and lists no risk or deleted guard (wording, comments, docs that describe
  the code as it is). No reviewer; `check-weakened` and the tests still run. Still log it, as round 1 with tier
  `none`, gating 0 and action `stop`, so the change counts under its switches in the experiments comparison.
- `light`: a Small task (§1) with no risk line. One reviewer on `models(role="pr-review", size="small")`, the classes
  the self-check didn't mark N/A; verify gating findings only.
- `standard`: anything else without a risk line. The round as in the steps above.
- `deep`: a risk line, a class in `review.risk_classes`, data mutation or a deleted check. `risk=True` for the
  reviewer's model, the deep pass, and the second opinion below in round 1.

## A second opinion

When delegation is on ([delegation.md](delegation.md)), hand the same review prompt to Antigravity as a review job
on the `second-opinion` model, with the package in `read_paths` so agy can open it. Another model family misses
different things. Verify its findings like any others, and record them with `found_by` so the metrics show what it
found. With **Experiment `review_tiers`**, only on `deep` changes, in round 1, and never blocking: the round goes on
without it, and its findings join the next round when it is late. Otherwise, beside each PR review or closing-check
round.

## Verify plan

**Experiment `verify_plan`**: once the reviewers have reported, call `verify_plan(findings, repo=...,
salt="<change>#<round>", model=<the reviewers' model, as the models tool gave it>)`. The salt makes each round audit
a fresh sample (reviewers number findings 1..N every round); the model makes the warm-up and the rejection rate that
model's own, so a model new to the project is warmed up from scratch. Give each finding its `id`, `file`, `line`,
`severity` (`gating` or `backlog`, from the reviewer's gates column), `category` (the finding's class id, as the
reviewer gave it), `confidence` (`high` for 100, `medium` for 75, `low` for 50), `artifact` (the repro test, script or
screenshot in the reviewer's `repro` column, if any; `none` means there is none) and `will_fix` (whether a fixer will act on it this round). The
tool counts a class as security when it is in the project's `review.risk_classes` (by default ACC, IN, OUT, NET,
ENC) or is CFG; a gating, low-confidence security finding gets a verifier of its own. Then:
- send each of its `batches` to one verifier (a gating, low-confidence security finding always comes alone);
- take its `auto_accepted` findings as confirmed on their artifact; confidence alone never accepts one;
- send each of its `audit_batches` (the `audit` findings, at most 8 each) to one verifier as well, and leave its
  `skipped` backlog findings unverified, filed as the reviewer gave them;
- while `warming_up` is true (fewer than 50 findings audited so far, for that model), every backlog finding is in
  `audit`, not one in five: that is the plan, not a mistake;
- when `mode` is `full` (the audited rejection rate is above 10% over at least 10 audited findings, or the history
  couldn't be read: `mode_why` says which), every finding is batched: verify them all.

Without the MCP server there is no `verify_plan`: verify every finding as step 4 says.

Log `verified`, `auto_accepted`, `audited` and `audit_rejected` with the round ([measuring.md](measuring.md)). The
audit is what shows whether skipping holds.
