---
name: dev-workflow
description: Drive ragforge development through the lifecycle spec → plan → build → test → constraints → review → webperf → a11y → simplify → ship, one gated stage at a time. Use when the user runs /dev-workflow, asks "what's next", or starts, resumes or finishes a task from tasks/todo.md. It works out the current stage from the repo, runs the matching agent-skills skill and agent, and stops at each human gate. agent-skills comes first; a few superpowers and mattpocock-skills skills fill its gaps.
argument-hint: "[status | next | <stage>]   stages: spec plan build test constraints review webperf a11y simplify ship"
---

# Dev workflow

A wrapper over the agent-skills lifecycle. Each stage delegates to the skill or
agent named below. This file adds three things: the **order**, the **gates**
between stages, and the **ragforge rules** that apply at every stage.

Each stage has a main skill, which always runs, and "when …" skills, which run
only when their trigger matches the task. Say which conditional skills you used.
agent-skills (Addy Osmani) is the primary provider. A few superpowers and
mattpocock-skills skills fill gaps it leaves (see *Skill priority* below). The
full map of every skill, including the ones deliberately not used, is under
*Skill coverage* at the end.

```
 1 spec ─▶ 2 plan ─▶ 3 build ─▶ 4 test ─▶ 5 constraints ─▶ 6 review
                        ▲                                      │
                        └──── next task (loop per task) ◀──────┤
                                                               ▼
                    10 ship ◀─ 9 simplify ◀─ 8 a11y* ◀─ 7 webperf*
```
`*` Conditional. Ragforge has no web UI until Task 37 (admin UI), so stages 7–8
are skipped unless the change touches HTML, JS, CSS or an HTTP response a browser
renders. Say "skipped: no UI in this change"; don't run them silently.

## Arguments

- **none / `next`:** detect the current stage, say which it is and why, then run it.
- **`status`:** report the detected stage, the current task and the open gates, then stop. Change nothing.
- **`<stage>`:** run that stage. If an earlier gate is still open (say, `build`
  before the plan is approved), name the open gate and ask before skipping it.

## Step 0: Detect the stage (read only)

Check these in order. The first one that matches gives the stage.

| Signal | Stage |
|---|---|
| No `SPEC.md`, or the request is new work that `SPEC.md` doesn't describe | 1 spec (a delta spec, `SPEC-<change>.md`, if `SPEC.md` exists) |
| `SPEC.md` says `Status: proposed` | 1 spec, waiting for approval |
| No `tasks/plan.md`, or its `Source spec:` line doesn't match | 2 plan |
| On `main` with a clean tree, and `tasks/todo.md` has an unchecked task | 3 build, for the first unchecked task whose dependencies are done |
| Feature branch with uncommitted changes | 4 test, then on to 5–6 |
| Feature branch, committed, with no open PR | 10 ship (review must already have run: CLAUDE.md requires it before committing; if it didn't, run 6 review first) |
| Open PR for this branch | 10 ship (CI, then merge when the user asks) |
| A checkpoint in `tasks/todo.md` is unticked and all its tasks are done | Run the checkpoint before the next task |

Useful commands: `git status --short`, `git branch --show-current`,
`gh pr list --head "$(git branch --show-current)"`, `grep -n 'Status' SPEC.md`,
`grep -nE '^### Task|^- \[ \]' tasks/todo.md`.

Open every run with one line: `Stage: <n name>. Task: <id or none>. Why: <signal>.`

## Rules that apply at every stage

These come from CLAUDE.md, and they override anything in a delegated skill.

- **Plan before code.** Before writing code for a task, propose a short plan
  (files, approach, new dependencies) and wait for an explicit "yes". Hedges such
  as "looks fine I guess" don't count.
- **Ask first:** new dependencies, CI or branch-protection changes, schema
  changes, anything outside the current task's listed files.
- **uv only:** `uv add` / `uv run`. Never `pip`, never edit `uv.lock` by hand,
  and torch stays CPU-only.
- **Git:** one branch per task, named `<type>/<desc>`, never commit to `main`.
  Conventional Commits, signed off with `git commit -s`. **No Claude attribution**
  in commits, PR bodies or comments. Never delete merged branches.
- **Merging** happens only when the user says so in this session. `--admin`
  bypasses the review rule, so it needs the user's explicit OK.
- **Stop at every gate** marked ⛔ below. Finish the turn there and resume when the user replies.
- **Ask interactively.** Every gate, ask-first item and approval (plan, spec,
  dependencies, commit and PR, merge, `--admin`) goes through the
  `AskUserQuestion` tool, never as a question typed at the end of a reply.
  - Give 2–4 concrete options. Put the recommended one first, with
    "(Recommended)" at the end of its label.
  - Make each question stand alone. Name the action and its target, such as
    "Commit and push `docs/tick-task-3b`, then open a PR?", because the dialog
    may hide the rest of the reply.
  - Ask related decisions together in one call (up to 4 questions).
  - Options carry a label and a description only; this client rejects `preview`.
    Put what is being approved (a commit message, a plan outline) in the reply
    text above the question.
  - Only an option the user picks, or what they type in "Other", counts as
    approval. A dismissed dialog is not a yes.
- **Skill priority.** agent-skills comes first. A `superpowers:*` or
  `mattpocock-skills:*` skill runs only where this file names it, and only for
  what no agent-skills skill covers:
  - Same job as an agent-skills skill → the agent-skills one runs and the other
    doesn't (the "not used" rows under *Skill coverage*).
  - Partial overlap → run the agent-skills skill first, then use the other one
    only for the part it adds.
  - The ragforge rules above override every provider: no worktrees, extra
    commits, branch deletion or files outside the task because a skill suggests
    them, unless the user agrees.
  - Inside this workflow, superpowers' session-start instruction to invoke a
    skill for every task gives way to this routing.

## The stages

### 1 spec: what to build
- Skill: `agent-skills:spec-driven-development`.
- `SPEC.md` exists and the work changes it → write a delta spec `SPEC-<slug>.md`; never overwrite `SPEC.md`.
- List your assumptions first. The spec needs Objective, Commands, Structure,
  Code Style, Testing, Boundaries, Success Criteria and Out of Scope.
- When the idea is still vague (no clear user or problem): `agent-skills:idea-refine` first.
- When the request is underspecified (no "for whom" or "why"): `agent-skills:interview-me`,
  one question at a time, before writing the spec.
- When a design question is easier to settle by building than by arguing (a
  state model, a request flow): `mattpocock-skills:prototype`. Building one is
  an ask-first item, because it is code before the spec and plan gates. The
  prototype stays out of `main`: scratchpad, or a throwaway branch if the user
  wants it kept. No pushes and no issue or PR comments.
- ⛔ Present the spec and its open questions. On approval, set `Status: approved (<date>)`.

### 2 plan: how to build it
- Skill: `agent-skills:planning-and-task-breakdown`. Output goes to `tasks/plan.md` and `tasks/todo.md`.
- Use vertical slices: each task touches at most about 5 files, has acceptance
  criteria and a verification step, and a checkpoint follows every 2–3 tasks.
- If `tasks/todo.md` has unchecked tasks for *different* work, stop and ask. Never overwrite it.
- When the plan makes an architecture decision (a store, a protocol, a deploy
  shape): record it with `agent-skills:documentation-and-adrs` in `tasks/plan.md`
  (or `docs/adr/` if the user wants ADR files).
- When a decision needs several primary sources read and compared (a reranker,
  a queue, a protocol), not one library call: `mattpocock-skills:research`.
  Writing its findings file into the repo is an ask-first item.
- When the plan introduces or renames domain terms: `mattpocock-skills:domain-modeling`,
  for the glossary only. ADRs stay with `agent-skills:documentation-and-adrs`,
  and a new `GLOSSARY.md` is an ask-first item.
- ⛔ The user approves the plan.

### 3 build: one slice at a time
- Skills: `agent-skills:incremental-implementation` and `agent-skills:test-driven-development`.
- Take the next unchecked task whose dependencies are done.
- ⛔ Propose the per-task plan (see the rules above), then wait for a "yes".
- Then create a branch from an up-to-date `main` (`git pull` first).
- Work RED → GREEN → refactor in thin increments, and run
  `uv run pytest <file> -q` after each one.
- Tests never load a real model: monkeypatch `ragforge.make_embedder` with
  `FakeEmbedder`, as in `tests/unit/test_embedded.py`.
- Keep to the task. Note anything else you spot under "follow-ups"; don't fix it here.
- Conditional skills, by what the task touches:
  - A new endpoint, Protocol, CLI command or config field (e.g. Task 2b's
    FastAPI routes): `agent-skills:api-and-interface-design`. For a new or
    reshaped module, follow it with `mattpocock-skills:codebase-design` for
    module depth and seams, which api-and-interface-design doesn't cover.
  - A library API you haven't verified (Qdrant, FastAPI, pydantic-settings,
    sentence-transformers): `agent-skills:source-driven-development`. Check the
    official docs for the pinned version before writing the call.
  - A risky or hard-to-reverse decision (auth, migrations, data deletion):
    `agent-skills:doubt-driven-development`, as `/build` does.
  - A database schema change (from Task 3b): `agent-skills:deprecation-and-migration`
    (expand/contract). Schema changes are an ask-first item.
  - Logging, metrics or tracing: `agent-skills:observability-and-instrumentation`.
  - `.github/workflows`, Dependabot or the Dockerfile: `agent-skills:ci-cd-and-automation`.
    CI changes are an ask-first item.
  - HTML, JS or CSS (Task 37 admin UI): `agent-skills:frontend-ui-engineering`.
  - A test fails, or something behaves unexpectedly: `agent-skills:debugging-and-error-recovery`.
    Find the root cause before changing code.

### 4 test: prove it works
- Skill: `agent-skills:test-driven-development`. Agent: `test-engineer`, for a coverage-gap pass on a medium or larger change.
- Run `/verify` (ruff check, ruff format --check, mypy, pytest), which matches `make lint test`.
- When the change renders in a browser: `agent-skills:browser-testing-with-devtools`
  (needs the chrome-devtools MCP server), as `/test` does.
- Tick each acceptance criterion in `tasks/todo.md` only with evidence (a test
  name or command output). Manual checks are reported to the user as
  "needs your check", never ticked on their behalf.
- Before ticking a criterion or saying anything passes: `superpowers:verification-before-completion`.
  Run the command in this turn and quote its result; an earlier run doesn't count.

### 5 constraints: the quality bar
- Skill: `agent-skills:constraint-driven-development`.
- If `CONSTRAINTS.md` is missing, set it up once, interviewing the user with
  `agent-skills:interview-me`. ⛔ That interview is a gate.
- Otherwise, run a **guard** on the diff: no new `# type: ignore` or `noqa`,
  no skipped or deleted tests, no weaker assertions, no lowered thresholds
  (including the 300-line embedded-mode budget), and no unfinished stubs.
- Any finding blocks the task until it's fixed or the user accepts it as a recorded exception.

### 6 review: improve code health
- Skill: `agent-skills:code-review-and-quality`. Agent: `code-reviewer` (CLAUDE.md requires it before committing).
- When the diff touches auth, config or secrets, input from users or documents,
  network calls, or dependencies: also apply `agent-skills:security-and-hardening`
  and run the `security-auditor` agent, as `/review` does.
- When the diff is on a hot path (embedding, retrieval, `/v1/query`): check it
  with `agent-skills:performance-optimization`, as `/review` does. Flag a
  regression only with a measurement.
- Fix Critical and Required findings. List Optional findings and nits for the user; don't apply them unasked.
- When acting on the findings: `superpowers:receiving-code-review`. Check each
  one against the code before fixing it, and push back with evidence when it's wrong.
- Re-run `/verify` after any fixes.

### 7 webperf: measure before you optimize (only when a UI is touched)
- Skill: `agent-skills:performance-optimization`. Agent: `web-performance-auditor`.
- For backend latency (`/v1/query` p95), measure first with a timing or k6
  run. Don't optimize without a number.

### 8 a11y: automation is only a smoke test (only when a UI is touched)
- Skill: `agent-skills:accessibility-engineering`. Agent: `accessibility-auditor`.
- Report the manual checks (keyboard, screen reader) as "needs your check".

### 9 simplify: clarity over cleverness
- Skill: `agent-skills:code-simplification`, scoped to this branch's diff only.
- Behaviour stays the same: run the tests after each simplification, and revert any that breaks them.
- Re-run `/verify` when done; stage 10's fan-out re-reviews the simplified code.
- Skip it when the diff is docs or config only.

### 10 ship: faster is safer
- Skill: `agent-skills:shipping-and-launch`.
- **Fan-out:** run `code-reviewer`, `security-auditor` and `test-engineer` in
  parallel, in one turn. Skip the fan-out only when the change touches 2 files or
  fewer, is under 50 lines, and touches no config or auth. Merge the results into
  a GO / NO-GO with a rollback note. For a library or CLI change, the rollback is
  `git revert <sha>`. Write the agents' prompts as `superpowers:dispatching-parallel-agents`
  describes: one independent scope per agent, with all the context it needs.
- Before the commit and PR question: `superpowers:verification-before-completion`
  (fresh `/verify` output in this turn).
- ⛔ Ask before committing and opening the PR. On a yes:
  - Commit: `git add <only this task's files>`, then `git commit -s -m "<type>: <summary> (Task <id>)"`, then `git push -u origin <branch>`.
  - PR: `gh pr create`. The body has a Summary that references the task and
    spec section, and a Test plan. No Claude attribution.
- Follow `agent-skills:git-workflow-and-versioning` for commit messages, PR
  scope and, at release time, the version bump and changelog.
- When the change adds or alters a command, endpoint, setting or make target:
  update the README and CLAUDE.md with `agent-skills:documentation-and-adrs`.
  The README still describes planned features, so mark what is now real.
- Watch CI with `gh pr checks <n> --watch`. If it fails, or a reviewer asks for
  changes, run `/pr-fix <n>`. It finds the root cause
  (`agent-skills:debugging-and-error-recovery`) and asks before pushing. For
  review comments, also apply `superpowers:receiving-code-review`.
- When a "needs your check" item takes several manual steps (credentials, a live
  Ollama run, provisioning): `mattpocock-skills:wizard` to script them for the
  user. The script stays in the scratchpad unless the user wants it committed.
- ⛔ Merge only when the user says to (squash). Then `git checkout main && git pull`,
  tick the task in `tasks/todo.md` and `tasks/plan.md` if the PR didn't, and keep the branch.
- This is the agent-skills ship stage. It is not Claude Code's built-in
  `/ship` command, which only the user can start.

## End of each run

Report in at most 5 lines:
- the stage you finished
- the evidence (checks run and their results)
- what's waiting on the user (the gate)
- the next stage

Finish the turn by asking the gate's question with `AskUserQuestion` (see
"Ask interactively" above), not as text.

## Skill coverage

### agent-skills

Every agent-skills skill (v0.6.19) and agent, and where it runs. Stages 1–10
match the plugin's commands `/spec`, `/plan`, `/build`, `/test`,
`/constraints`, `/review`, `/webperf`, `/a11y`, `/code-simplify`, `/ship`.

| Skill or agent | Stage | When |
|---|---|---|
| spec-driven-development | 1 | always |
| idea-refine | 1 | the idea is vague |
| interview-me | 1, 5 | the request is underspecified; the CONSTRAINTS.md setup |
| planning-and-task-breakdown | 2 | always |
| documentation-and-adrs | 2, 10 | an architecture decision; a user-facing change |
| incremental-implementation | 3 | always |
| test-driven-development | 3, 4 | always |
| api-and-interface-design | 3 | a new endpoint, Protocol, CLI command or config field |
| source-driven-development | 3 | an unverified library API |
| doubt-driven-development | 3 | a risky or hard-to-reverse decision |
| deprecation-and-migration | 3 | a schema change or removing a feature |
| observability-and-instrumentation | 3 | logging, metrics or tracing |
| ci-cd-and-automation | 3 | CI, Dependabot or Docker build files |
| frontend-ui-engineering | 3 | HTML, JS or CSS |
| debugging-and-error-recovery | 3, 10 | a failing test or CI job |
| browser-testing-with-devtools | 4 | the change renders in a browser |
| constraint-driven-development | 5 | always |
| code-review-and-quality | 6 | always |
| security-and-hardening | 6 | auth, config, secrets, input, network, dependencies |
| performance-optimization | 6, 7 | a hot path; any UI change |
| accessibility-engineering | 8 | any UI change |
| code-simplification | 9 | the diff has code |
| shipping-and-launch | 10 | always |
| git-workflow-and-versioning | 10 | always |
| context-engineering | — | not a stage: use it when a session's context gets stale or after a long compaction |
| using-agent-skills | — | not used: this file replaces it as the router |
| code-reviewer (agent) | 6, 10 | always |
| security-auditor (agent) | 6, 10 | 6 conditional; 10 always (fan-out) |
| test-engineer (agent) | 4, 10 | 4 for medium or larger changes; 10 always |
| web-performance-auditor (agent) | 7 | any UI change |
| accessibility-auditor (agent) | 8 | any UI change |

### Other providers

superpowers and mattpocock-skills (v1.3.1) skills, as loaded in this repo's
sessions. "Not used" means an agent-skills skill does the same job and wins
(*Skill priority*); the right column names it.

| Skill | Stage | When, or what replaces it |
|---|---|---|
| superpowers:verification-before-completion | 4, 10 | before ticking a criterion, claiming a pass, or asking to commit |
| superpowers:receiving-code-review | 6, 10 | acting on reviewer or auditor findings and PR comments |
| superpowers:dispatching-parallel-agents | 10 | writing the fan-out agents' prompts |
| superpowers:writing-skills | — | not a stage: editing a skill in `.claude/skills/` |
| superpowers:diagnosing-superpowers | — | not a stage: only when the user asks why a superpowers session went wrong |
| superpowers:brainstorming | — | not used: idea-refine, interview-me, spec-driven-development |
| superpowers:writing-plans | — | not used: planning-and-task-breakdown |
| superpowers:executing-plans | — | not used: incremental-implementation |
| superpowers:subagent-driven-development | — | not used: incremental-implementation (agents run only where a stage names one) |
| superpowers:test-driven-development | — | not used: test-driven-development |
| superpowers:systematic-debugging | — | not used: debugging-and-error-recovery |
| superpowers:requesting-code-review | — | not used: code-review-and-quality and the code-reviewer agent |
| superpowers:finishing-a-development-branch | — | not used: shipping-and-launch, git-workflow-and-versioning |
| superpowers:using-git-worktrees | — | not used: git-workflow-and-versioning (one branch per task in this checkout) |
| superpowers:using-superpowers | — | not used: this file is the router |
| mattpocock-skills:prototype | 1 | a design question is easier to settle by building |
| mattpocock-skills:research | 2 | a decision needs several primary sources compared |
| mattpocock-skills:domain-modeling | 2 | new or renamed domain terms (glossary only) |
| mattpocock-skills:codebase-design | 3 | a new or reshaped module, after api-and-interface-design |
| mattpocock-skills:wizard | 10 | a multi-step "needs your check" item |
| mattpocock-skills:writing-for-agents | — | not a stage: editing CLAUDE.md or a skill, after documentation-and-adrs |
| mattpocock-skills:tdd | — | not used: test-driven-development |
| mattpocock-skills:diagnosing-bugs | — | not used: debugging-and-error-recovery |
| mattpocock-skills:code-review | — | not used: code-review-and-quality |
| mattpocock-skills:pr | — | not used: git-workflow-and-versioning and stage 10's PR body rules |
| mattpocock-skills:grilling | — | not used: interview-me, doubt-driven-development |
