# Antigravity as a worker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Superpowers' implementer tasks run on Antigravity's Claude models when Antigravity can take them, through a
new `proofmark:agy-implementer` agent the routing hook picks, with a fallback to Claude that never loses a task; plus
Gemini CLI and Antigravity manifests.

**Architecture:** A standard-library check (`hooks/agy_ready.py`) tells the routing hook whether Antigravity can take
an implementer task. The hook then names `proofmark:agy-implementer`, an agent that starts a delegated `change` job,
waits with `watch_step`, fast-forwards the job's commits onto the lead's branch and answers in Superpowers' report
format, or does the task itself. Manifests sit beside `.claude-plugin/`.

**Tech Stack:** Python 3.11+ standard library (hooks, scripts), the `mcp` SDK (server), Markdown agents, JSON
manifests; tests with `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-08-antigravity-worker-design.md`

## Global Constraints

- Hooks are standard library only and run on the system `python3`; they never import `proofmark_mcp` (it needs `mcp`).
  They may load `skills/gates/scripts/proofmark_config.py` the way `route_agent.py` does.
- Never check a pid with `os.kill(pid, 0)`: on Windows it terminates the process.
- Any error in the hook's checks routes to `proofmark:sp-implementer` (today's behaviour); a call is never left
  unrouted or stuck.
- Routing to Antigravity requires `PROOFMARK_AGY_SKIP_PERMISSIONS` exactly `1`; `PROOFMARK_OFF` containing `agy_worker`
  turns it off.
- Implementer jobs: `timeout_minutes=30`.
- Models cache accepted when under 3,600 s old; Claude usage group at or above 20% (`MIN_LEFT`).
- Commit trailer on Antigravity commits: `Implemented-by: antigravity/<model>`.
- Run everything with `env -u PROOFMARK_REPO`; tests use temporary `PROOFMARK_DELEGATE_DIR`, `PROOFMARK_TRUST_FILE`,
  `PROOFMARK_RECEIPTS_DIR`, `PROOFMARK_METRICS_LOG`.
- Full suite: `env -u PROOFMARK_REPO .venv/bin/python -m unittest discover -s tests -p "test_*.py"` (498 pass at start).
- AGENTS.md's rules apply: edits via a script that checks each replacement once, LF, CHANGELOG lines under Unreleased,
  reread README's "How it works", "What each agent gets" and "Security model" before committing; no version bump.

## Review Focus

1. A job that fails, times out or partly commits: the lead's branch must be exactly where it was before the fallback
   starts (no job commits merged, no job worktree left behind). Test in Task 5.
2. The lead's branch moved while the job ran, so the fast-forward fails: fall back, don't rebase or force. Test in
   Task 5.
3. A stale `delegate.lock` (runner crashed, no `result.json`): the hook must not treat it as busy forever. Rule: busy
   only while the lock's job folder has no `result.json`/`cancelled.json` and the lock is younger than the job's
   timeout plus 5 minutes. Test in Task 3.
4. A missing, corrupt, future-dated or old models cache: route to `sp-implementer`. Test in Task 3.
5. The lead resends `sp-implementer` after a refusal in a loop: the refusal must only happen when Antigravity can take
   the task, and a resend naming `agy-implementer` is always let through. Test in Task 4.

---

### Task 1: Gemini CLI and Antigravity manifests

**Files:**
- Create: `gemini-extension.json`, `gemini/proofmark.md`, `.antigravity-plugin/plugin.json` (plus whatever MCP config
  file `agy plugin validate` asks for)
- Modify: `proofmark_mcp/tools.py` (`manifests()`, `plugin_check`), `README.md` (Quick start install lines, "What each
  agent gets"), `CHANGELOG.md`
- Test: `tests/test_manifests.py` (new)

**Interfaces:**
- Produces: `manifests()` returns keys `plugin`, `marketplace`, `gemini`, `antigravity`; `plugin_check` reports a
  problem when any manifest's `version` differs from `plugin.json`'s.

- [ ] **Step 1: Write the failing tests** in `tests/test_manifests.py`:
  - `test_gemini_extension_starts_the_server`: `gemini-extension.json` parses; `name == "proofmark"`;
    `mcpServers["proofmark"]["command"] == "uv"` and `args == ["run", "--project", "${extensionPath}", "proofmark-mcp",
    "--stdio", "main"]`; `contextFileName == "gemini/proofmark.md"` and that file exists and names `proofmark:gates`
    / `skills/gates/SKILL.md`.
  - `test_antigravity_plugin_manifest`: `.antigravity-plugin/plugin.json` parses with `name == "proofmark"`.
  - `test_every_manifest_has_the_plugin_version`: the gemini and antigravity `version` equal `plugin.json`'s.
  - `test_plugin_check_flags_a_manifest_version_mismatch`: with `manifests()` patched to return a gemini version
    `"0.0.1"`, `plugin_check(validate=False)["problems"]` contains a line naming `gemini-extension.json`.
- [ ] **Step 2: Run** `env -u PROOFMARK_REPO .venv/bin/python -m unittest tests/test_manifests.py` — expect failures
  (files missing).
- [ ] **Step 3: Create the manifests and the context file.** `gemini/proofmark.md` is a few lines: what proofmark is, that
  its tools are the `proofmark` MCP server, and to follow `skills/gates/SKILL.md` at "verification before completion"
  and "finishing a development branch". Run `agy plugin validate .` and add the MCP config file it expects for the
  Antigravity plugin (same command, the plugin root variable agy documents); keep `--strict` clean or note why not.
- [ ] **Step 4: Extend `manifests()` and `plugin_check`** for the two new files (version equality).
- [ ] **Step 5: README:** install lines (`gemini extensions install https://github.com/breisen/proofmark`, `agy plugin
  install https://github.com/breisen/proofmark`) and the "What each agent gets" table: MCP tools and skills yes on both;
  hooks, routing, lean agents and metrics Claude Code only. CHANGELOG line.
- [ ] **Step 6: Run the new tests and the full suite** — expect all pass.
- [ ] **Step 7: Commit** ("Manifests for Gemini CLI and Antigravity").

### Task 2: A model per tier, and a bounded wait

**Files:**
- Modify: `proofmark_mcp/models.py` (`models`, `pick`), `proofmark_mcp/delegate.py` (`delegate_start` return)
- Test: `tests/test_models.py`, `tests/test_delegate.py`

**Interfaces:**
- Produces: `models(role="implement", tier="sonnet" | "opus" | None, ...)`: with `tier`, the role's Antigravity pick is
  the first model `agy models` lists whose id starts with `claude-<tier>-` and ends with `-high`, if its usage group
  has quota; otherwise `antigravity` is null with the reason in `passed_over`. `tier=None` is today's behaviour.
- Produces: `delegate_start(...)` result gains `watch_step`: the `watch` command with its last argument (seconds) set
  to `540`, so one foreground call returns within 9 minutes; `delegate_wait` prints "is still running" when it gives
  up, "ended (<state>)" when the job ends (unchanged).

- [ ] **Step 1: Failing tests:** `test_models.Tool.test_a_tier_picks_that_claude_model` (fake agy listing
  `claude-sonnet-5-5-high` and `claude-opus-5-5-high`: `tier="sonnet"` picks the sonnet id, `tier="opus"` the opus id,
  `tier="haiku"` gives `antigravity` None); `test_delegate.Delegate.test_start_gives_a_bounded_watch_step` (`watch_step`
  ends with ` 540` and otherwise equals `watch` but for that argument).
- [ ] **Step 2: Run them** — expect failures.
- [ ] **Step 3: Implement** the `tier` parameter (an `Annotated[... , Field(description=...)]` like the other
  parameters; keep the listing-size test passing) and `watch_step`.
- [ ] **Step 4: Run them and the full suite** — expect pass.
- [ ] **Step 5: Commit.**

### Task 3: Can Antigravity take an implementer task? (`hooks/agy_ready.py`)

**Files:**
- Create: `hooks/agy_ready.py`
- Test: `tests/test_agy_ready.py`

**Interfaces:**
- Produces: `agy_can_take(cwd: str, now: float | None = None) -> tuple[bool, str]` — `(True, "")` or `(False,
  <reason>)`. Standard library only. Reasons are short phrases used in the routing log.

Conditions, all required (from the spec): the project's `.proofmark.toml` (via `proofmark_config.load(cwd)`) sets
`delegate.enabled` and `cfg.trusted`; `PROOFMARK_AGY_SKIP_PERMISSIONS == "1"`; `PROOFMARK_OFF` lacks `agy_worker`; no
busy lock in `$PROOFMARK_DELEGATE_DIR` (default `~/.cache/proofmark/delegate`) `delegate.lock` (busy = its job folder
exists without `result.json`/`cancelled.json` and the lock file's mtime is within the job's `timeout_seconds` from
`job.json` plus 300 s; a lock with no job id is busy only if under 600 s old); `models-cache.json` there has
`available: true`, a numeric `checked` within `[now - 3600, now + 60]`, and a usage row of group `Claude and GPT
models` in every window with `left_percent >= 20` (no row for the group counts as available, as `quota_left` does).

- [ ] **Step 1: Failing tests**, one per condition, each building temp files: `test_ready_when_everything_holds`;
  `test_not_without_delegation_or_trust`; `test_not_without_skip_permissions`; `test_not_when_turned_off`;
  `test_not_while_a_job_runs`; `test_a_stale_lock_doesnt_block` (Review Focus 3: lock older than timeout + 300 s, and a
  lock whose job has `result.json`); `test_not_with_a_missing_corrupt_future_or_old_cache` (Review Focus 4);
  `test_not_when_claude_quota_is_low`; `test_any_error_is_a_no` (unreadable files give `(False, ...)`, never raise).
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement** `agy_can_take` (mtime and file existence only; no pid checks).
- [ ] **Step 4: Run them and the full suite** — expect pass.
- [ ] **Step 5: Commit.**

### Task 4: The routing hook picks the Antigravity implementer

**Files:**
- Modify: `hooks/route_agent.py` (`decide`/`main`), `hooks/routing.json` (`sp-implement` gains
  `"agy_agent": "proofmark:agy-implementer"`), `skills/gates/SKILL.md`, `README.md` ("How it works" routing
  paragraph; environment variables: `PROOFMARK_OFF` value `agy_worker`), `CHANGELOG.md`
- Test: `tests/test_routing.py`, `tests/test_skill.py`

**Interfaces:**
- Consumes: `agy_can_take(cwd)` from Task 3 (imported by path like `proofmark_config`).
- Produces: for the `sp-implement` stage, the hook's target agent is `routing.json`'s `agy_agent` when
  `agy_can_take(cwd)[0]`, else `agent`. A call naming `proofmark:agy-implementer` is a stage call
  (`stage_of` accepts it) and is never refused for its type. Model fill and floor are unchanged for both agents.
  Log entries gain `"agy": "<reason or 'ready'>"` for `sp-implement` calls.

- [ ] **Step 1: Failing tests** in `test_routing.py` (patch readiness through temp settings, lock and cache files, or
  an env var the test helper sets for `agy_ready`): `test_an_implementer_goes_to_antigravity_when_it_can_take_it`
  (general-purpose and `sp-implementer` calls are refused naming `"subagent_type": "proofmark:agy-implementer"`);
  `test_an_implementer_stays_on_claude_when_it_cant` (refused or kept exactly as today);
  `test_an_agy_implementer_call_is_always_let_through` (Review Focus 5: with readiness false, a call naming
  `agy-implementer` gets no output); `test_reviews_are_never_sent_to_antigravity`. In `test_skill.py`:
  `test_the_skill_says_the_hook_picks_the_implementer` (SKILL.md names both agents and that the hook picks).
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement** in `route_agent.py`; update SKILL.md (one sentence; stay under 6,000 characters), README
  and CHANGELOG.
- [ ] **Step 4: Run them and the full suite** — expect pass.
- [ ] **Step 5: Commit.**

### Task 5: The `agy-implementer` agent and its guardrails

**Files:**
- Create: `agents/agy-implementer.md`
- Modify: `hooks/bash_guard.py` (`IMPLEMENTER_TYPES` gains `proofmark:agy-implementer` and `agy-implementer`; that
  agent alone may run `git worktree remove <path>`, `git worktree prune` and `git branch -d <name>`), `README.md`
  ("Security model": what the agent may run), `CHANGELOG.md`
- Test: `tests/test_skill.py`, `tests/test_bash_guard.py`, `tests/test_delegate.py`

**Interfaces:**
- Consumes: `models(role="implement", tier=...)` and `watch_step` (Task 2); `delegate_start`, `delegate_status`,
  `delegate_cancel`.
- Produces: the agent file. Frontmatter: `name: agy-implementer`, `model: sonnet`, `tools: Bash, Read, Edit, Write,
  Grep, Glob, mcp__plugin_proofmark_proofmark__delegate_start, mcp__plugin_proofmark_proofmark__delegate_status,
  mcp__plugin_proofmark_proofmark__delegate_cancel, mcp__plugin_proofmark_proofmark__models`.

The prompt carries the spec's steps: note branch and HEAD; tier = the model it runs on (sonnet or opus; otherwise
sonnet); `models(role="implement", tier=<tier>)`; if it names an Antigravity model, `delegate_start(kind="change",
base=<HEAD>, branch="agy/<short task slug>-<HEAD short sha>", brief=<the received prompt without Superpowers' report
instructions, with the brief file's text inlined>, model=<pick>, timeout_minutes=30)`, the brief asking for the
`Implemented-by: antigravity/<model>` trailer on every commit; repeat `watch_step` until "ended"; on `done` with
verification ok and `git merge --ff-only <job branch>` succeeding, remove the job worktree and branch; write the
report file (first line "Implemented on Antigravity (<model>), job <id>") and reply with the status mapping from the
spec. Every other outcome: `delegate_cancel` if running, remove the job worktree and branch, confirm `HEAD` is the
noted commit, then do the task itself exactly as `sp-implementer` would, with the first report line saying why
Antigravity wasn't used. Resumed for a fix round: the same, with the findings as the brief and the current HEAD as
base. Same branch rule as `sp-implementer`.

- [ ] **Step 1: Failing tests:** `test_skill.py::test_the_agy_implementer_exists_with_its_tools_and_fallback` (the
  frontmatter's tools are exactly the list above; the body names `watch_step`, `--ff-only`, `Implemented-by:`,
  `timeout_minutes=30`, and says it does the task itself when Antigravity can't); `test_bash_guard.py`:
  `test_agy_implementer_has_the_implementer_guardrails_plus_cleanup` (`git checkout main` denied, `git worktree remove
  /x` and `git branch -d agy/x` allowed for it but still denied for `sp-implementer`, `git branch -D x` denied);
  `test_delegate.py::test_a_failed_job_leaves_the_lead_branch_where_it_was` (Review Focus 1: fake agy commits then
  fails; after `delegate_status` and the cleanup the agent does — `delegate_cancel`, worktree removal — the lead's
  checkout `HEAD` and branch list are unchanged) and `test_a_moved_lead_branch_cannot_fast_forward` (Review Focus 2:
  lead commits during the job; `git merge --ff-only` of the job branch fails and leaves the lead's HEAD unchanged).
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Write the agent and the guard change**; README and CHANGELOG.
- [ ] **Step 4: Run them and the full suite** — expect pass.
- [ ] **Step 5: Commit.**

### Task 6: Metrics see Antigravity-implemented tasks

**Files:**
- Modify: `skills/gates/scripts/metrics` (the change report), `README.md` ("Measuring"), `CHANGELOG.md`
- Test: `tests/test_metrics.py`

**Interfaces:**
- Produces: `metrics report --by change --json` rows gain `antigravity_commits` (commits in the change whose message has
  an `Implemented-by: antigravity/` trailer) and `antigravity_jobs` (delegated `change` jobs attributed to the change,
  including those started from a subagent's transcript `subagents/agent-*.jsonl`).

- [ ] **Step 1: Failing tests:** `test_a_change_counts_its_antigravity_commits` (a branch with two commits, one with the
  trailer: `antigravity_commits == 1`); `test_a_job_started_by_a_subagent_counts_for_the_change` (a synthetic
  subagent transcript under `subagents/` with a `delegate_start` call: the job is attributed).
- [ ] **Step 2: Run** — expect failures.
- [ ] **Step 3: Implement** in the metrics script.
- [ ] **Step 4: Run them and the full suite** — expect pass.
- [ ] **Step 5: Commit.**

### Task 7: Spike — two `agy` jobs at once (throwaway)

**Files:**
- Modify: `docs/superpowers/specs/2026-12-08-antigravity-worker-design.md` ("One job at a time" section: the result)

- [ ] **Step 1:** From `agy --help` and its docs, find whether agy takes a config/state folder (env var or flag).
- [ ] **Step 2:** In scratch folders under `/tmp`, run two `agy -p "reply OK" --output-format json` at once, first with
  the shared default state, then (if Step 1 found a way) each with its own copy of the state folder; after each, run
  `agy models` to check the sign-in still works. If the shared run breaks the sign-in, stop and tell the owner (they
  may need to sign in again) before trying anything else.
- [ ] **Step 3:** Record what happened in the design's "One job at a time" section: the commands, the result, and the
  recommendation (keep the lock, or a follow-up to replace it with N slots). No product code in this task.
- [ ] **Step 4: Commit** ("Spike: two agy jobs at once").
