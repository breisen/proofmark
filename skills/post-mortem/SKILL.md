---
name: post-mortem
description: Proofmark's post-mortem. After finishing a task, record what got in your way (pain points, friction, and what the owner could change to make the work easier) in the suggestion box, a database the owner reviews after a run of work. Use only when the project's own instructions (its AGENTS.md or CLAUDE.md) ask for a post-mortem, or when the user asks for one or asks to check, review or work through the suggestion box. Then run it once per completed task, after the work is verified and before your final message.
---

# Post-mortem and the suggestion box

The owner can't see what slowed you down unless you say so, and a final message is the wrong place: it is read
once and lost. The suggestion box keeps it. After a run of work, the owner reads the box with you and fixes the
causes. Your entries are the only input, so make them specific enough to act on months later, by someone who never
saw the session.

It runs only where it was asked for: the project's AGENTS.md or CLAUDE.md asks for a post-mortem after each task, or
the owner asks. Without either, skip it and say nothing about it. "The owner" is the person who directs your work.

The script is `scripts/suggestion-box` inside this skill's folder, wherever the skill is installed: in the
proofmark plugin, or in `.agents/skills/proofmark-post-mortem/` of a checkout. Run it as
`python3 <this skill's folder>/scripts/suggestion-box` (use `python` where there is no `python3`), with `--help` for
every option.

The database is `$PROOFMARK_SUGGESTIONS_DB`, or `~/.claude/proofmark-suggestions.db` when that isn't set, for every
agent, not only Claude Code. Every installed copy of the script, plugin or `.agents/skills`, writes to that one
database, so the box shows all agents' entries together, from every project that uses proofmark. Each entry carries
its project: pass `--project <project.name>` (from the `project_config` tool) to `add`, `seen` and `none`. Without
it, the script uses project.name from the repository's .proofmark.toml, which by default is the main checkout's
folder name, so entries from a worktree go to its project.
`summary` and `list` take `--project` too, to show one project.

When one copy is newer and has upgraded the database, an older copy refuses to open it until it is updated: update the plugin, or run `python bootstrap.py skills` again in the
proofmark repository for the copies in `.agents/skills`. A sandboxed agent (Codex in `workspace-write`,
Antigravity run with `--sandbox`, Gemini CLI with its sandbox on) may be refused writes outside the workspace; then
ask the owner to allow that path or to set `PROOFMARK_SUGGESTIONS_DB` to one the sandbox can write.

## After each completed task

Do this once the work is verified, before your final message. It takes a minute, not a second review.

1. **Look back over the session** for moments that cost something: a retry, a wrong turn, a search that took several
   tries, a missing permission, an instruction that was unclear or contradicted another, a tool or script that
   failed or said too little, a test that was slow or flaky, context you had to rebuild, a step you did by hand that a
   script could do, a question you had to guess the answer to.
2. **Keep only what is real and would recur.** Zero to three entries is normal. A task that went smoothly gets
   `none`, which is useful data too: the owner sees how often work hits nothing. No praise, no entries about the
   task's own bugs (those go in the issue tracker), and nothing you already fixed in this session unless the cause is
   still there.
3. **Search first.** `suggestion-box search "<a few words>"`. If an open entry matches, run
   `suggestion-box seen <id> --task "<task>" --note "<what was different this time>"` instead of adding one. Sightings
   are how the owner sees what keeps happening.
4. **Add the rest**, one entry per cause:

```sh
python3 <this skill's folder>/scripts/suggestion-box add --kind friction --area script:check-weakened \
  --summary "check-weakened flags every '|| true' in .github/, including the ones a comment explains" \
  --evidence ".github/workflows/ci.yml:88, run on 4f2a91c" --cost "2 extra report lines, 1 owner question" \
  --proposal "skip a hit whose line carries '# weakened: <reason>'" --fixer plugin --severity 1 \
  --task "#123 short title" --project <project.name> --agent "<your model>"
```

| Field | What goes in it |
|---|---|
| `--kind` | `pain`: something failed or blocked you. `friction`: it worked, but slowly or awkwardly. `suggestion`: nothing failed, but a change would make the work easier. |
| `--area` | Where the cause lives: `skill:<name>`, `tool:<name>`, `script:<name>`, `mcp`, `docs`, `repo`, `tests`, `environment`, `permissions`, `instructions` (an AGENTS.md or CLAUDE.md, memory or brief), `other`. Reuse an area that `search` shows. |
| `--summary` | One line a stranger can understand. What got in the way, not how you felt. |
| `--evidence` | What proves it: a command and its exit code, `file:line`, the error text, a commit. |
| `--cost` | What it cost this time: tokens, minutes, retries, a wrong turn, a question to the owner. |
| `--proposal` | The change that would remove the cause. Concrete: a sentence to add, a flag, a permission rule, a test. |
| `--fixer` | Who can make that change: `user` (the owner: a setting, a permission, an answer, a decision), `agent` (you, the agent reporting it, in a later session, with the owner's go-ahead; `claude` is the old name and is stored as `agent`), `plugin` (the proofmark plugin's skills, scripts or server), `unknown`. |
| `--severity` | `1` minor, `2` costly (it cost real time or tokens), `3` blocking (you couldn't finish, or nearly shipped something wrong). |

Never put secrets, personal or sensitive user data, real names or anything from real records in an entry. Describe
the shape of the problem, not the data.

Then mention it in one line of your final message, for example "Suggestion box: 2 entries (#14, #15), 1 sighting
of #9." If there was nothing, say nothing.

## When the owner checks the box

When the owner asks to check, review or go through the suggestion box:

1. Run `suggestion-box summary`. It ranks open entries by severity times sightings and groups them by area.
2. Present the top of it briefly: the few areas that cost most, and for each the entries, how often they recurred,
   and the proposal. Note which are the owner's to fix (`fixer: user`) and which you could fix (`fixer: agent`).
3. Work through them with the owner, one area at a time. For each, the owner decides: fix it now, accept it for later,
   won't fix, or a duplicate. Don't fix anything before they decide.
4. Record each decision: `suggestion-box resolve <id> --status fixed|accepted|wontfix|duplicate --note "<what was
   done, with a commit or file>"`; for a duplicate, add `--dup-of <id>` so its sightings move over.
5. A fix that changes the proofmark plugin follows its CONTRIBUTING.md → Before a pull request (and Releases
   for the version bump). A fixed entry that is seen again reopens on its own, so a fix that didn't hold shows up.

`suggestion-box export --format md` gives a table to paste into an issue or a status comment.
