# Workers: running agents' steps away from the engine

A worker is a program that runs agents' steps for a Foreman server
(ADR-0047 §4). The engine, the workflows, the gates and the records stay on
the server. The worker connects out to the server over HTTP, takes a step,
starts the harness (Claude Code or Codex) on its own machine, and sends back
what the harness does.

**What works today, and what does not.** The protocol is built and a project
can send its agents' steps through it. The worker still has to see the
server's disk: the step names the task's worktree by its path on the server,
and nothing yet carries the repository to another machine. So today a worker
runs on the server's own machine. A worker on another machine (Linux, then
Windows) needs the next step of ADR-0047's build order: the repository sent
as a bundle and model keys kept on the server.

## Setting one up

On the server:

    foreman worker add <name> [--label LABEL]... [--project PROJECT]...

It prints a one-time token, shown once and good for an hour. Labels say what
the machine offers (`windows`, `gpu`). `--project` limits the worker to those
projects; without it the worker serves every project.

On the worker's machine:

    foreman worker enrol --server <the server's address> --token <the token>
    foreman worker run

`enrol` exchanges the token for the worker's own credential and keeps it in
`~/.config/foreman/worker.toml` (or `$XDG_CONFIG_HOME/foreman/`), readable by
that user alone. `run` waits for steps until it is stopped; `run --once` runs
one step and ends. `foreman worker forget` removes the credential from the
machine.

| Command | Where | What it does |
|---|---|---|
| `foreman worker add <name>` | server | makes the worker, prints its one-time token |
| `foreman worker list [--json]` | server | the workers, their labels and when each was last seen |
| `foreman worker revoke <name>` | server | ends it: no more steps, and the step it runs is lost |
| `foreman worker enrol --server URL --token T` | worker | exchanges the token for the credential |
| `foreman worker run [--once]` | worker | takes steps and runs them |
| `foreman worker forget` | worker | removes the credential from this machine |

## Sending a project's steps to a worker

Two host-level settings, set at the server's terminal:

    foreman config <project> --set steps_run_on=worker
    foreman config <project> --set worker_labels=windows,cad

- **`steps_run_on`** is `engine` (the default: the engine starts the harness
  itself) or `worker`.
- **`worker_labels`** are the labels a worker must have to take this
  project's steps. Empty: any worker that serves the project.

With `steps_run_on=worker` and no worker running, a step waits. The task's
activity says so after 15 seconds, and a person's Stop still ends it.

## How a step travels

| Call | What it does |
|---|---|
| `POST /worker/enrol` | the one-time token for the worker's credential (`fmw_...`) |
| `POST /worker/poll` | held open up to 50 seconds; answers with a step the worker may take, or nothing |
| `POST /worker/steps/{id}/acquire` | takes the step under a lease; answers with what to run, a fencing number and the step's own credential (`fms_...`) |
| `POST /worker/steps/{id}/renew` | every 15 seconds; the answer says when to stop the step |
| `POST /worker/steps/{id}/events` | numbered batches of what the harness did |
| `POST /worker/steps/{id}/finish` | how the run ended |

- **A worker's secrets open these routes and nothing else.** A person's
  session does not open them, and a worker's credential is refused
  everywhere else.
- **One worker holds a step.** The fencing number rises each time a step is
  taken or declared lost, and a call that carries an older one is refused.
- **No event is lost or kept twice.** Events are numbered from 1. The worker
  keeps each until the server acknowledges it and sends again from the last
  acknowledged number; the server skips what it already holds and takes none
  that would leave a gap.
- **A task stays on its worker.** Its later steps go only to the worker its
  earlier steps ran on, where its session is. If that worker is revoked, the
  next step goes to any worker that can take it.
- **A worker that stops renewing loses the step** after 3 minutes. The step
  ends with an error that names the worker, and the workflow's route for a
  failed step decides what the task does next. It is not counted against the
  step's own work.
- **Stopping a step stops the harness.** When the engine stops reading (a
  person's Stop, a shutdown), the worker is told at its next renewal or batch
  of events and ends the harness's process.
- **Retries stay on the server.** The worker runs one attempt and reports how
  it failed; the server decides to retry, to wait for a usage limit, or to
  give up, as it does for a harness it starts itself.
- **What a step ran with is not kept.** When the server has read a step's
  events they are its own records, and the step's row keeps only who ran it
  and how it ended.

## What is not built yet

- **The repository does not travel:** the worker needs the server's disk.
- **Model keys are not kept from the worker:** the step carries the
  environment the server would have given the harness.
- **Only agents' steps go to a worker.** Tests, builds and the merge run on
  the server.
- **A worker's events are held in memory,** not on disk: a worker that is
  killed loses what it had not sent, and its step is lost with it.
- **There is no short-lived session token:** a worker polls with its
  credential.
- **The dashboard has no page for workers.** `GET /api/v1/workers` lists them
  for an administrator.
