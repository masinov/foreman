# Running roles on agy, the Antigravity CLI

agy is Google's Antigravity CLI. Foreman can run a role on it with any model
agy offers: Gemini's, and the Claude models agy serves. The decision and its
limits are in `docs/adr/new-agy-backend.md`.

## Set up a machine

1. Install agy and sign in as the user that runs the worker (or the engine,
   for steps on the server): `agy login`. `agy login --status` should say it
   is signed in.
2. Check it from a Foreman checkout:

       foreman worker check-agy
       foreman worker check-agy --model gemini-4-neon-high

   The first lists the models agy offers; the second checks one. No turn is
   spent.

## Put a role on agy

In **Settings → Roles**, edit the role, choose **Antigravity (agy)** under
**Runs on** and type one of the listed model ids. Or from the server:

    foreman role use "$PROJECT" developer --backend agy --model gemini-4-neon-high

The developer and the planner move as they are. Their tools become agy's
permission rules for each run: commands and page fetches are allowed, a
browser, downloads and MCP servers are not.

## What cannot run on agy

agy's web search cannot be turned off, and a working copy's own agy hooks
(`.agents/hooks.json`) run with the step. So Foreman refuses, when the role is
loaded:

- a sandboxed role (`run_scope = "sandbox"`), such as the shipped code
  reviewer;
- a role with no tools (`[agent.tools] none = true`), such as the frontier and
  triage reviewers;
- a role that leaves out `WebSearch`, such as the security reviewer.

Keep these on Claude Code or Codex. A code reviewer on agy is a role of your
own that runs in the task's checkout and changes nothing:

    [agent]
    backend = "agy"
    model = "gemini-4-neon-high"
    run_scope = "branch"
    write_scope = "none"

    [agent.tools]
    allowed = ["Read", "Grep", "Glob", "Bash", "WebSearch"]
    disallowed = ["Write", "Edit", "NotebookEdit"]

It can still read anything the machine's user can read, and run commands
there: put it on a machine you trust with that.

## Usage limits and cost

agy reports tokens, not dollars: a role's dollar limit cannot stop an agy run.
Use the time limit. When agy's 5-hour or weekly window for the model's group is
spent, the step waits until the reset time agy reports, as for Claude Code and
Codex (`foreman engine retry <project> --backend agy` tries it sooner).

## Run a complete task on agy

This spends real quota. With a throwaway Postgres as in `docs/TESTING.md`:

    FOREMAN_LIVE_AGY_MODEL=gemini-4-neon-low FOREMAN_REQUIRE_POSTGRES=1 \
        ./venv/bin/python -m pytest -q tests/live_agy_worker.py

A worker enrols, agy develops the change on it, the test step passes, agy
reviews it in the task's checkout, and the task merges. The file is outside
default test discovery; without a model it skips.
