# ADR-XXXX: agy, The Antigravity CLI, As A Third Backend

- **Status:** accepted (owner, 2026-12-15: "implement agy support on foreman")
- **Date:** 2026-12-15
- **Direction:** `docs/directions/agy-backend.md`
- **Builds on:** ADR-0001 (native backends), ADR-0040 (agent processes never
  wait for input), ADR-0041 (what a role may run and change), ADR-0044 (a
  sandboxed step), ADR-0051 (a spent usage window)

## Context

The owner asked for agy, Google's Antigravity CLI, as a backend. agy runs
Gemini models and some Claude models. Foreman has two backends, Claude Code
and Codex, each a runner in `foreman/runner/` that starts a headless agent
program and turns its output into Foreman's events.

What agy offers, checked live with agy 1.5.27 on 2026-12-15:

- A print mode (`-p`) that writes `stream-json` events (`init`, then a
  `step_update` per step as it starts and ends, then `result`) and reads the
  prompt as a `stream-json` message on standard input.
- `--conversation <id>` resumes a conversation. The `result` line counts the
  whole conversation's tokens and turns; each step's `usage` is its own.
- `--settings <json>` sets agy's settings for one run: its mode, its tool
  permission policy and permission rules (`allow` / `deny` over `command`,
  `read_file`, `write_file`, `read_url`, `execute_url`, `download_url`, `mcp`).
- Unpinned, headless print mode runs in agy's `auto` mode, which approves
  commands by itself. Pinned to the default mode, a permission that no rule
  allows is refused (print mode cannot ask), and the run goes on.
- A deny rule is kept: a denied write ends as a tool error and changes nothing.
- agy's web search runs whatever the rules say (it was not stopped by the
  `strict` policy with every rule denied), and a working copy's
  `.agents/hooks.json` runs with the step. Its terminal sandbox
  (`--sandbox`) blocks the network and the home folder, but leaves `/tmp`
  writable.
- `agy usage --json` reports each model group's weekly and 5-hour windows;
  `agy models` lists the models; `agy login --status` says whether it is
  signed in.
- agy reads a repository's `AGENTS.md` by itself (checked: a rule in it was
  followed with no prompt naming it).

## Decision

1. **agy is a third backend, `agy`** (`foreman/runner/agy.py`). One run is one
   print-mode turn with `--output-format stream-json`. The prompt goes on
   standard input as one message, so its size is not limited by the command
   line. A role's session resumes with `--conversation`.

2. **What the agent may do is set for the run with `--settings`, never left to
   agy's defaults.** The mode is pinned to agy's default (`agentMode` empty,
   `toolPermission` `request-review`) and slash commands are off. The role's
   tools become rules:
   - commands are allowed when the role has `Bash` and runs with
     `bypassPermissions`, refused without `Bash` or in `plan` mode, and
     otherwise asked, which print mode refuses;
   - edits are allowed when the role has every edit tool and runs with
     `bypassPermissions`, and refused without them or in `plan` mode (left to
     agy's default, a write was asked, so refused, and the developer's turn
     ended on it: seen in Foreman's first agy step, 2026-12-15); a role
     without `Read` reads no file;
   - an agy step's edits are not kept to the working copy, as a Claude Code
     developer's are not: Foreman sets `allowNonWorkspaceAccess` off, and agy
     1.5.27 still wrote a file outside it (checked 2026-12-15);
   - fetching a page is allowed only with `WebFetch` and
     `bypassPermissions`; a browser and downloads are never allowed; MCP
     servers are refused unless the role sets `strict_mcp_config = false`.
   A role's `[agent.flags]` passes only `effort`, `agent` and `add_dir`; any
   other flag (another backend's, or one that would change the mode, the
   settings or the sandbox) is not passed.

3. **What agy cannot keep is refused, at load and again before a run.** A role
   on agy may not ask for `run_scope = "sandbox"` (agy's web search reaches the
   network, the working copy's hooks run, and `/tmp` is shared), for no tools,
   or keep `WebSearch` from the agent. Such a role is refused when it is
   loaded, with the reason; the runner refuses such a step before agy starts.
   The shipped code reviewer is sandboxed, so it stays on Claude Code (or
   Codex); a reviewer on agy is a role written to run in the task's checkout,
   with no write to the branch (`run_scope = "branch"`, `write_scope = "none"`)
   and no edit tool.

4. **Events.** `init` gives the session; a `run_command` tool step gives
   `agent.command` and `agent.command_result` (its exit code read from agy's
   output); an edit tool step that ends without error gives
   `agent.file_change`; every tool step gives `agent.tool_use` and
   `agent.tool_result`. A response is kept whole when its step ends, and its
   signals are read then. A run's tokens are its steps' own, summed, so a
   resumed conversation is not counted again. agy gives no price: cost is
   zero, and a dollar limit cannot stop an agy run.

5. **A spent window pauses the step** (ADR-0051). When a turn ends in an
   error, `agy usage --json` is read: a spent window of the model's group
   raises a usage pause until its reset time. A refusal that says it is a
   limit pauses without one. Not being signed in, and a model agy does not
   offer, stop the step for a person. A conversation agy does not know is
   started afresh by the shared retry.

6. **Checking a machine.** `foreman worker check-agy [--model ID]` says
   whether agy is signed in and lists its models, spending no turn.
   `tests/live_agy_worker.py`, run by hand with `FOREMAN_LIVE_AGY_MODEL`,
   develops and reviews a task with agy on a worker.

## Consequences

- A role can run on Gemini models through agy, from the dashboard or with
  `foreman role use <project> <role> --backend agy --model <id>`.
- A sandboxed reviewer cannot move to agy. If agy's web search or hooks can be
  turned off in a later version, decision 3 can be revisited.
- agy's ACP server (`agy acp`) asks Foreman for each command's permission and
  would let a run answer per command; it is not used: print mode with pinned
  rules gives the same limits with one process per turn, as the other runners.
- The gateway (ADR-0047) does not relay agy: an agy step uses the machine's own
  sign-in. `GEMINI_API_KEY` is among the model keys the server never sends a
  worker, and the `GEMINI_` variables are kept from a sandboxed command.
